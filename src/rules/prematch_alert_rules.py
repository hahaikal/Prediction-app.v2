"""
Canonical Pre-Match Alert Rules (`PRE_10M`), Portfolio Aggregator (`P2`),
Idempotent Persistence, and Silent Full-Time Settlement Engine.

Implements the 4 QA-validated pre-match Asian Handicap alert rules evaluated
exclusively at `PRE_10M` on a single canonical 3-point trajectory record
(`PRE_5H` -> `PRE_1H` -> `PRE_10M`, optional `PRE_30M`) with zero train-serve skew:

1. `RULE_1_LATE_ASYM_UNDERDOG` (`V3_OVR_E5`) — Overall Late Asymmetric Underdog Drop
2. `RULE_2_WK_EARLY_UNDERDOG_RIDGE` (`V3_WK_E1`) — Weekend Early Underdog Ridge `[0.12, 0.18]`
3. `RULE_3_WK_LATE_SHIFT_FAVORITE` (`V3_WK_E2`) — Weekend Post-Lineup Shifted Favorite `(0.12, 0.18]`
4. `RULE_4_HOME_SHARP_VIG_SNIPER` (`SNIPER_TB02_TB01`) — Home Sharp Vig/Balance Sniper Union (`TB#02 OR TB#01`)

Portfolio decision operator (`P2`):
- `NO_SIGNAL`              -> 0 DB rows, 0 Telegram alerts
- `SINGLE_SIGNAL`          -> 1 DB row,  1 Telegram alert
- `SAME_SIDE_CONFLUENCE`   -> k DB rows, 1 merged Telegram alert (`✨ DOUBLE/TRIPLE CONFLUENCE`)
- `OPPOSITE_SIDE_CONFLICT` -> k DB audit rows, 0 Telegram alerts (`conflict_suppressed=True`, Theorem 10.1)
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from src.analysis.prematch_drop import (
    DAY_TYPE_WEEKEND,
    EPSILON,
    MIN_EVENTS_LIQUIDITY_THRESHOLD,
    SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
    SIGNAL_CLASS_EXPLORATORY_GRID,
    _enrich_record_with_day_type,
    build_trajectory_match_record,
    compute_flat_stake_pnl,
    deduplicate_snapshot_rows,
)
from src.db.repository import DatabaseRepository
from src.rules.base import BasePredictionRule, RuleSignal, settle_asian_handicap_outcome

# =============================================================================
# Canonical Rule & Portfolio Constants
# =============================================================================

PREMATCH_ALERT_RULE_VERSION: str = "5.0.0-top3"
PREMATCH_ALERT_TRIGGER_CHECKPOINT: str = "PRE_10M"

ANALYSIS_MODE_SINGLE_1XBET: str = "SINGLE_1XBET"
ANALYSIS_MODE_DOUBLE_SUPPORT_ZEUS: str = "DOUBLE_SUPPORT_1XBET_ZEUS"

REQUIRED_3PT_PREMATCH_CHECKPOINTS: frozenset[str] = frozenset(
    {"PRE_5H", "PRE_1H", "PRE_10M"}
)
PREMATCH_SNAPSHOT_QUERY_TAGS: Tuple[str, ...] = (
    "PRE_5H",
    "PRE_1H",
    "PRE_30M",
    "PRE_10M",
)

RULE_NAME_V3_OVR_E6: str = "V3_OVR_E6"
RULE_NAME_V3_OVR_E5: str = "V3_OVR_E5"
RULE_NAME_V3_WK_E1: str = "V3_WK_E1"
RULE_NAME_V3_WK_E2: str = "V3_WK_E2"
RULE_NAME_SNIPER_TB02_TB01: str = "SNIPER_TB02_TB01"

RULE_PRIORITY_ORDER: Tuple[str, ...] = (
    RULE_NAME_V3_OVR_E6,
    RULE_NAME_V3_WK_E1,
    RULE_NAME_V3_WK_E2,
)

PORTFOLIO_DECISION_NO_SIGNAL: str = "NO_SIGNAL"
PORTFOLIO_DECISION_SINGLE_SIGNAL: str = "SINGLE_SIGNAL"
PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE: str = "SAME_SIDE_CONFLUENCE"
PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT: str = "OPPOSITE_SIDE_CONFLICT"

TIER_CODE_MAIN_STAR: str = "MAIN_STAR"
TIER_CODE_SNIPER_EXPERIMENTAL: str = "SNIPER_80_EXPERIMENTAL"

TIER_BADGE_MAIN_STAR: str = "⭐ UTAMA"
TIER_BADGE_MAIN_SUPER_GT020: str = "⭐ UTAMA [SUPER >0.20]"
TIER_BADGE_SNIPER_EXPERIMENTAL: str = "🔥 SNIPER [EXPERIMENTAL - LOW SAMPLE]"

CAUTION_SHIFT_REBOUND_WHIPSAW: str = "SHIFT_REBOUND_WHIPSAW_CAUTION"
CAUTION_BALANCED_FLAT_VIG: str = "BALANCED_MARKET_FLAT_VIG_CAUTION"
CAUTION_EQUAL_SYM_TRIGGER: str = "EQUAL_SYM_TRIGGER_SEGMENT"

# Honest empirical reference benchmarks on Clean v5 (`ALL N = 2,838`, `pipeline_state/02_model_matematika.md` §17)
HISTORICAL_RULE_BENCHMARKS: Dict[str, Dict[str, Any]] = {
    RULE_NAME_V3_OVR_E6: {
        "rule_name": RULE_NAME_V3_OVR_E6,
        "alias": "V3_OVR_E6_follow_seg1_any_away_opp_rise_012_018",
        "dataset_n_matches": 2838,
        "n_total_all": 71,
        "n_decided_all": 66,
        "eff_wr_all_pct": 67.42,
        "roi_all_pct": 20.44,
        "profit_all_units": 14.5135,
        "wilson_95_ci_all_pct": [55.43, 77.50],
        "eff_wr_v1_v4_pct": 67.42,
        "eff_wr_v1_v3_pct": 71.74,
        "roi_v1_v4_pct": 20.44,
        "profit_v1_v4_units": 14.5135,
        "n_total_v1_v4": 71,
        "n_decided_v1_v4": 66,
        "wilson_95_ci_v1_v4_pct": [55.43, 77.50],
        "conservative_lcb_95_pct": 55.43,
        "le_plus_050": {"n_decided": 33, "eff_wr_pct": 59.09, "roi_pct": 8.28},
        "ge_plus_075": {"n_decided": 33, "eff_wr_pct": 75.76, "roi_pct": 32.95},
        "holdout_oos": {"n_decided": 43, "eff_wr_pct": 65.12, "roi_pct": 16.20},
        "pure_post_v4_oos": {"n_decided": 38, "eff_wr_pct": 63.16, "roi_pct": 13.96},
        "note_id": (
            "Top-1 Pre-Match Clean v5: Away drop Seg1 (5H->1H) dgn rise lawan (0.12, 0.18] "
            "(<=+0.50: 59.09% n=33; >=+0.75: 75.76% n=33)."
        ),
    },
    RULE_NAME_V3_OVR_E5: {
        "rule_name": RULE_NAME_V3_OVR_E5,
        "alias": "RULE_1_LATE_ASYM_UNDERDOG",
        "eff_wr_v1_v4_pct": 70.83,
        "eff_wr_v1_v3_pct": 75.00,
        "roi_v1_v4_pct": 21.17,
        "profit_v1_v4_units": 10.16,
        "n_total_v1_v4": 48,
        "n_decided_v1_v4": 48,
        "wilson_95_ci_v1_v4_pct": [56.82, 81.76],
        "conservative_lcb_95_pct": 56.82,
        "max_drawdown_v1_v4_units": 2.00,
        "note_id": "Legacy rule (v4 baseline).",
    },
    "V3_OVR_E5_SUPER_GT020": {
        "rule_name": RULE_NAME_V3_OVR_E5,
        "sub_variant": "SUPER_DD_GT_020",
        "alias": "RULE_1_LATE_ASYM_UNDERDOG_SUPER",
        "eff_wr_v1_v4_pct": 82.50,
        "eff_wr_v1_v3_pct": 80.56,
        "parent_eff_wr_v1_v4_pct": 70.83,
        "parent_n_decided_v1_v4": 48,
        "parent_wilson_95_ci_v1_v4_pct": [56.82, 81.76],
        "roi_v1_v4_pct": 36.48,
        "profit_v1_v4_units": 7.30,
        "n_total_v1_v4": 20,
        "n_decided_v1_v4": 20,
        "wilson_95_ci_v1_v4_pct": [61.14, 93.39],
        "conservative_lcb_95_pct": 56.82,
        "max_drawdown_v1_v4_units": 1.00,
        "note_id": "Legacy sub-tier Super Drop >0.20 (n=20 sub / n=48 induk V3_OVR_E5 70.83%).",
    },
    RULE_NAME_V3_WK_E1: {
        "rule_name": RULE_NAME_V3_WK_E1,
        "alias": "RULE_2_WK_EARLY_UNDERDOG_RIDGE",
        "dataset_n_matches": 2838,
        "n_total_all": 59,
        "n_decided_all": 56,
        "eff_wr_all_pct": 62.50,
        "roi_all_pct": 9.81,
        "profit_all_units": 5.787,
        "wilson_95_ci_all_pct": [49.41, 73.99],
        "eff_wr_v1_v4_pct": 62.50,
        "eff_wr_v1_v3_pct": 76.47,
        "roi_v1_v4_pct": 9.81,
        "profit_v1_v4_units": 5.787,
        "n_total_v1_v4": 59,
        "n_decided_v1_v4": 56,
        "wilson_95_ci_v1_v4_pct": [49.41, 73.99],
        "conservative_lcb_95_pct": 49.41,
        "le_plus_050": {"n_decided": 23, "eff_wr_pct": 56.52, "roi_pct": -1.18},
        "ge_plus_075": {"n_decided": 33, "eff_wr_pct": 66.67, "roi_pct": 16.83},
        "holdout_oos": {"n_decided": 39, "eff_wr_pct": 56.41, "roi_pct": 1.29},
        "pure_post_v4_oos": {"n_decided": 35, "eff_wr_pct": 61.43, "roi_pct": 7.63},
        "note_id": "Top-2 Pre-Match Clean v5: Underdog drop Seg1 [0.12, 0.18] Akhir Pekan.",
    },
    RULE_NAME_V3_WK_E2: {
        "rule_name": RULE_NAME_V3_WK_E2,
        "alias": "RULE_3_WK_LATE_SHIFT_FAVORITE",
        "dataset_n_matches": 2838,
        "n_total_all": 46,
        "n_decided_all": 42,
        "eff_wr_all_pct": 63.10,
        "roi_all_pct": 12.99,
        "profit_all_units": 5.9765,
        "wilson_95_ci_all_pct": [47.99, 76.01],
        "eff_wr_v1_v4_pct": 63.10,
        "eff_wr_v1_v3_pct": 75.00,
        "roi_v1_v4_pct": 12.99,
        "profit_v1_v4_units": 5.9765,
        "n_total_v1_v4": 46,
        "n_decided_v1_v4": 42,
        "wilson_95_ci_v1_v4_pct": [47.99, 76.01],
        "conservative_lcb_95_pct": 47.99,
        "le_plus_050": {"n_decided": 42, "eff_wr_pct": 63.10, "roi_pct": 12.99},
        "ge_plus_075": {"n_decided": 0, "eff_wr_pct": None, "roi_pct": None},
        "holdout_oos": {"n_decided": 22, "eff_wr_pct": 52.27, "roi_pct": -6.11},
        "pure_post_v4_oos": {"n_decided": 17, "eff_wr_pct": 50.00, "roi_pct": -7.21},
        "note_id": "Top-3 Pre-Match Clean v5: Favorite giving_drop Seg2 (0.12, 0.18] Akhir Pekan.",
    },
    RULE_NAME_SNIPER_TB02_TB01: {
        "rule_name": RULE_NAME_SNIPER_TB02_TB01,
        "alias": "RULE_4_HOME_SHARP_VIG_SNIPER",
        "eff_wr_v1_v4_pct": 82.81,
        "eff_wr_v1_v3_pct": 84.48,
        "roi_v1_v4_pct": 44.44,
        "profit_v1_v4_units": 14.66,
        "n_total_v1_v4": 33,
        "n_decided_v1_v4": 32,
        "wilson_95_ci_v1_v4_pct": [66.45, 92.14],
        "conservative_lcb_95_pct": 66.45,
        "max_drawdown_v1_v4_units": 1.09,
        "note_id": "Legacy Klaster Sniper Home.",
    },
    PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE: {
        "rule_name": PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
        "alias": "SAME_SIDE_CONFLUENCE",
        "dataset_n_matches": 2838,
        "n_total_all": 28,
        "n_decided_all": 27,
        "eff_wr_all_pct": 64.81,
        "roi_all_pct": 14.06,
        "profit_all_units": 3.938,
        "wilson_95_ci_all_pct": [46.02, 79.92],
        "eff_wr_v1_v4_pct": 64.81,
        "eff_wr_v1_v3_pct": 100.00,
        "roi_v1_v4_pct": 14.06,
        "profit_v1_v4_units": 3.938,
        "n_total_v1_v4": 28,
        "n_decided_v1_v4": 27,
        "wilson_95_ci_v1_v4_pct": [46.02, 79.92],
        "conservative_lcb_95_pct": 46.02,
        "le_plus_050": {"n_decided": 8, "eff_wr_pct": 43.75, "roi_pct": -16.68},
        "ge_plus_075": {"n_decided": 19, "eff_wr_pct": 73.68, "roi_pct": 26.36},
        "holdout_oos": {"n_decided": 20, "eff_wr_pct": 52.50, "roi_pct": -5.86},
        "pure_post_v4_oos": {"n_decided": 19, "eff_wr_pct": 55.26, "roi_pct": -0.91},
        "note_id": "Konfluensi searah Top-3 Pre-Match Clean v5 (28 total / 27 decided).",
    },
}


# =============================================================================
# Helper Functions & 3-Point Trajectory Record Builder
# =============================================================================


def compute_picked_side_handicap(ref_handicap_line_home: float, predicted_side: str) -> float:
    """
    Convert a Home-perspective `ref_handicap_line` into the picked team's perspective:
      - `predicted_side == 'home'` -> `+L_ref`
      - `predicted_side == 'away'` -> `-L_ref`
    """
    side = predicted_side.lower().strip()
    if side not in ("home", "away"):
        raise ValueError(f"predicted_side must be 'home' or 'away', got {predicted_side!r}")
    line_home = float(ref_handicap_line_home)
    if abs(line_home) <= EPSILON:
        return 0.0
    val = line_home if side == "home" else -line_home
    return round(val, 2)


def build_3pt_record_from_snapshots(
    match: Mapping[str, Any],
    snapshots: Sequence[Mapping[str, Any]],
) -> Optional[Dict[str, Any]]:
    """
    Deterministically deduplicate raw `odds_snapshots` and build a single canonical
    3-point trajectory record (`PRE_5H` -> `PRE_1H` -> `PRE_10M`, optional `PRE_30M`).

    Returns `None` gracefully when any of the 3 mandatory checkpoints (`PRE_5H`, `PRE_1H`,
    `PRE_10M`) is absent or empty. Absence of `PRE_30M` NEVER aborts evaluation.
    """
    if match.get("const_id") is None or not snapshots:
        return None
    const_id = int(match["const_id"])
    deduped = deduplicate_snapshot_rows(snapshots)

    rows_5h = deduped.get((const_id, "PRE_5H"))
    rows_1h = deduped.get((const_id, "PRE_1H"))
    rows_10m = deduped.get((const_id, "PRE_10M"))
    rows_30m = deduped.get((const_id, "PRE_30M"))

    if not rows_5h or not rows_1h or not rows_10m:
        return None

    return build_trajectory_match_record(
        match=match,
        pre_5h_rows=rows_5h,
        pre_1h_rows=rows_1h,
        pre_10m_rows=rows_10m,
        pre_30m_rows=rows_30m,
    )


def _ensure_enriched_3pt_record(record: Mapping[str, Any]) -> Dict[str, Any]:
    """Ensure `record` has canonical WIB `day_type` and `drop_vs_rise` (`cum`, `seg1`, `seg2`)."""
    dvr = record.get("drop_vs_rise")
    if (
        record.get("day_type") is not None
        and isinstance(dvr, Mapping)
        and isinstance(dvr.get("cum"), Mapping)
        and isinstance(dvr.get("seg1"), Mapping)
        and isinstance(dvr.get("seg2"), Mapping)
    ):
        return dict(record)
    return _enrich_record_with_day_type(record)


def _is_eligible_3pt_non_dnb(record: Mapping[str, Any]) -> Tuple[bool, Optional[float]]:
    """
    Enforce mandatory QA Edge Case #2 guard:
    `is_comparable_3pt is True` AND `ref_handicap_line is not None` AND `abs(L_ref) > EPSILON`
    (strictly isolating non-comparable matches and Draw No Bet `0.00`).
    """
    if not bool(record.get("is_comparable_3pt")):
        return (False, None)
    raw_line = record.get("ref_handicap_line")
    if raw_line is None:
        return (False, None)
    try:
        line_val = float(raw_line)
    except (TypeError, ValueError):
        return (False, None)
    if not math.isfinite(line_val) or abs(line_val) <= EPSILON:
        return (False, None)
    return (True, round(line_val, 2))


def _compute_guardrails_and_cautions(
    record: Mapping[str, Any],
    predicted_side: str,
    movement_role: str,
    trigger_dvr: Mapping[str, Any],
) -> Tuple[List[str], List[str]]:
    """Compute deterministic `active_guardrails_passed` and `advisory_cautions` lists."""
    guardrails: List[str] = [
        "COMPARABLE_3PT_APPLE_TO_APPLE",
        "NON_DNB_NON_BOTH_DROP_ISOLATION",
    ]
    cautions: List[str] = []

    events_count = record.get("events_count")
    if events_count is not None:
        try:
            if int(events_count) >= MIN_EVENTS_LIQUIDITY_THRESHOLD:
                guardrails.append("LIQUIDITY_EVENTS_GE_200")
        except (TypeError, ValueError):
            pass

    if not (
        record.get("day_type") == "normal_day"
        and movement_role == "giving_drop"
        and predicted_side == "away"
    ):
        guardrails.append("CLEAR_OF_NORMAL_DAY_GIVING_AWAY_ANTI_SIGNAL")

    trig_pat = trigger_dvr.get("drop_rise_pattern")
    if trig_pat != "equal_sym":
        guardrails.append("ASYMMETRIC_MOVEMENT_NOT_EQUAL_SYM")
    else:
        cautions.append(CAUTION_EQUAL_SYM_TRIGGER)

    shift_pat = record.get("main_line_shift_pattern")
    if shift_pat != "shift_rebound_opposite":
        guardrails.append("NO_MAIN_LINE_WHIPSAW_REBOUND")
    else:
        cautions.append(CAUTION_SHIFT_REBOUND_WHIPSAW)

    dvr_cum = (record.get("drop_vs_rise") or {}).get("cum") or {}
    margin_delta_cum = dvr_cum.get("margin_delta_pp")
    if record.get("pre_10m_main_balance_label") == "balanced":
        if margin_delta_cum is None or float(margin_delta_cum) >= -0.50 - EPSILON:
            cautions.append(CAUTION_BALANCED_FLAT_VIG)

    return guardrails, cautions


def _build_rule_signal_from_record(
    *,
    record: Mapping[str, Any],
    rule_name: str,
    rule_alias: str,
    predicted_side: str,
    ref_line_home: float,
    tier_code: str,
    tier_label: str,
    experimental_low_sample: bool,
    signal_class: str,
    sub_triggers: List[str],
    segment_evaluated: str,
    movement_role: str,
    trigger_dvr: Mapping[str, Any],
    historical_ref_key: str,
) -> RuleSignal:
    """Construct a standardized `RuleSignal` with full JSONB `analysis_factors` contract."""
    side = predicted_side.lower().strip()
    opp = "away" if side == "home" else "home"

    o_pick_5h = float(record[f"odds_{side}_5h"])
    o_pick_1h = float(record[f"odds_{side}_1h"])
    o_pick_30m_raw = record.get(f"odds_{side}_30m")
    o_pick_30m = round(float(o_pick_30m_raw), 4) if o_pick_30m_raw is not None else None
    o_pick_10m = round(float(record[f"odds_{side}_10m"]), 4)

    o_opp_5h = float(record[f"odds_{opp}_5h"])
    o_opp_1h = float(record[f"odds_{opp}_1h"])
    o_opp_30m_raw = record.get(f"odds_{opp}_30m")
    o_opp_30m = round(float(o_opp_30m_raw), 4) if o_opp_30m_raw is not None else None
    o_opp_10m = round(float(record[f"odds_{opp}_10m"]), 4)

    picked_hdp = compute_picked_side_handicap(ref_line_home, side)
    home_team = str(record.get("home_team") or "")
    away_team = str(record.get("away_team") or "")
    picked_team = home_team if side == "home" else away_team
    opp_team = away_team if side == "home" else home_team

    dvr_cum = (record.get("drop_vs_rise") or {}).get("cum") or {}
    guardrails, cautions = _compute_guardrails_and_cautions(
        record=record,
        predicted_side=side,
        movement_role=movement_role,
        trigger_dvr=trigger_dvr,
    )
    hist_ref = copy.deepcopy(HISTORICAL_RULE_BENCHMARKS[historical_ref_key])

    factors: Dict[str, Any] = {
        "rule_alias": rule_alias,
        "tier_code": tier_code,
        "tier_label": tier_label,
        "experimental_low_sample": bool(experimental_low_sample),
        "signal_class": signal_class,
        "sub_triggers": list(sub_triggers),
        "is_super_drop_gt_020": "SUPER_DD_GT_020" in sub_triggers,
        "segment_evaluated": segment_evaluated,
        "movement_role": movement_role,
        "day_type": record.get("day_type"),
        "kickoff_ts": record.get("kickoff_ts"),
        "kickoff_wib": record.get("kickoff_wib"),
        "weekday_wib_id": record.get("weekday_wib_id"),
        "league_name": record.get("league_name"),
        "country_name": record.get("country_name"),
        "home_team": home_team,
        "away_team": away_team,
        "picked_team_name": picked_team,
        "opponent_team_name": opp_team,
        "picked_side_handicap": picked_hdp,
        "ref_handicap_line_home": round(float(ref_line_home), 2),
        "line_match_category_3pt": record.get("line_match_category_3pt"),
        "pre_5h_main_line_home": record.get("pre_5h_main_line"),
        "pre_1h_main_line_home": record.get("pre_1h_main_line"),
        "pre_10m_main_line_home": record.get("pre_10m_main_line"),
        "pre_10m_main_balance_label": record.get("pre_10m_main_balance_label"),
        "main_line_path": record.get("main_line_path"),
        "main_line_shift_5h_1h": record.get("main_line_shift_5h_1h"),
        "main_line_shift_1h_10m": record.get("main_line_shift_1h_10m"),
        "main_line_shift_5h_10m": record.get("main_line_shift_5h_10m"),
        "main_line_shift_pattern": record.get("main_line_shift_pattern"),
        "shift_rebound_whipsaw_caution": CAUTION_SHIFT_REBOUND_WHIPSAW in cautions,
        "odds_trajectory_picked": {
            "5h": round(o_pick_5h, 4),
            "1h": round(o_pick_1h, 4),
            "30m": o_pick_30m,
            "10m": o_pick_10m,
        },
        "odds_trajectory_opp": {
            "5h": round(o_opp_5h, 4),
            "1h": round(o_opp_1h, 4),
            "30m": o_opp_30m,
            "10m": o_opp_10m,
        },
        "delta_5h_1h_picked": round(o_pick_5h - o_pick_1h, 4),
        "delta_1h_10m_picked": round(o_pick_1h - o_pick_10m, 4),
        "delta_5h_10m_picked": round(o_pick_5h - o_pick_10m, 4),
        "delta_opp_rise_5h_1h": round(o_opp_1h - o_opp_5h, 4),
        "delta_opp_rise_1h_10m": round(o_opp_10m - o_opp_1h, 4),
        "delta_opp_rise_5h_10m": round(o_opp_10m - o_opp_5h, 4),
        "delta_drop_trigger": trigger_dvr.get("delta_drop"),
        "delta_opp_rise_trigger": trigger_dvr.get("delta_opp_rise"),
        "asymmetry_diff_trigger": trigger_dvr.get("asymmetry_diff"),
        "drop_rise_pattern_trigger": trigger_dvr.get("drop_rise_pattern"),
        "margin_pct_5h": record.get("margin_pct_5h"),
        "margin_pct_1h": record.get("margin_pct_1h"),
        "margin_pct_10m": record.get("margin_pct_10m"),
        "margin_delta_pp_cum": dvr_cum.get("margin_delta_pp"),
        "events_count": record.get("events_count"),
        "analysis_mode": ANALYSIS_MODE_SINGLE_1XBET,
        "historical_reference": hist_ref,
        "active_guardrails_passed": guardrails,
        "advisory_cautions": cautions,
        "is_confluence": False,
        "confluence_rules": [rule_name],
        "conflict_suppressed": False,
        "conflict_with_rules": [],
        "telegram_sent": False,
        "telegram_message_id": None,
        "telegram_chat_id": None,
        "telegram_sent_at": None,
        "telegram_error": None,
    }

    return RuleSignal(
        rule_name=rule_name,
        rule_version=PREMATCH_ALERT_RULE_VERSION,
        triggered_checkpoint=PREMATCH_ALERT_TRIGGER_CHECKPOINT,
        predicted_side=side,
        line_at_trigger=round(float(ref_line_home), 2),  # MANDATE #5: Strictly Home perspective!
        odds_at_trigger=o_pick_10m,
        analysis_factors=factors,
    )


# =============================================================================
# Four Canonical Pre-Match Prediction Rule Classes (`BasePredictionRule`)
# =============================================================================


class RULE_PM_OVR_E6(BasePredictionRule):
    """
    Top-1 Pre-Match Clean v5 (`V3_OVR_E6`): Early Away Drop w/ Opponent Rise `(0.12, 0.18]` (`PRE_5H -> PRE_1H`).

    Canonical Boolean Predicate (`EPSILON = 1e-9`):
      `is_comparable_3pt` AND `abs(ref_handicap_line) > EPSILON`
      AND `movement_group_5h_1h in {'giving_drop', 'receiving_drop'}`
      AND `dropped_side_5h_1h == 'away'`
      AND `0.12 + EPSILON < drop_vs_rise['seg1']['delta_opp_rise'] <= 0.18 + EPSILON`
    """

    rule_name: str = RULE_NAME_V3_OVR_E6
    rule_version: str = PREMATCH_ALERT_RULE_VERSION
    rule_alias: str = "V3_OVR_E6_follow_seg1_any_away_opp_rise_012_018"

    def evaluate_trajectory_record(self, record: Mapping[str, Any]) -> Optional[RuleSignal]:
        rec = _ensure_enriched_3pt_record(record)
        eligible, ref_line = _is_eligible_3pt_non_dnb(rec)
        if not eligible or ref_line is None:
            return None

        mov_role = rec.get("movement_group_5h_1h")
        if mov_role not in ("giving_drop", "receiving_drop"):
            return None
        if rec.get("dropped_side_5h_1h") != "away":
            return None

        seg1_dvr = (rec.get("drop_vs_rise") or {}).get("seg1") or {}
        opp_rise_raw = seg1_dvr.get("delta_opp_rise")
        if opp_rise_raw is None:
            return None
        opp_rise = float(opp_rise_raw)
        if not (0.12 + EPSILON < opp_rise <= 0.18 + EPSILON):
            return None

        return _build_rule_signal_from_record(
            record=rec,
            rule_name=RULE_NAME_V3_OVR_E6,
            rule_alias=self.rule_alias,
            predicted_side="away",
            ref_line_home=ref_line,
            tier_code=TIER_CODE_MAIN_STAR,
            tier_label=TIER_BADGE_MAIN_STAR,
            experimental_low_sample=False,
            signal_class=SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
            sub_triggers=[],
            segment_evaluated="seg1",
            movement_role=str(mov_role),
            trigger_dvr=seg1_dvr,
            historical_ref_key=RULE_NAME_V3_OVR_E6,
        )

    def evaluate(
        self,
        match: Dict[str, Any],
        snapshots: List[Dict[str, Any]],
        goal_events: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[RuleSignal]:
        _ = goal_events
        rec = build_3pt_record_from_snapshots(match, snapshots)
        if rec is None:
            return None
        return self.evaluate_trajectory_record(rec)


class RULE_1_LATE_ASYM_UNDERDOG(BasePredictionRule):
    """
    Rule #1 (`V3_OVR_E5`): Overall Late Asymmetric Underdog Drop (`PRE_1H -> PRE_10M`).

    Canonical Boolean Predicate (`EPSILON = 1e-9`):
      `is_comparable_3pt` AND `abs(ref_handicap_line) > EPSILON`
      AND `movement_group_1h_10m == 'receiving_drop'`
      AND `drop_vs_rise['seg2']['is_eligible_single_side_drop'] is True`
      AND `drop_vs_rise['seg2']['drop_rise_pattern'] == 'rise_gt_drop'` (`asymmetry_diff > 0.01 + EPSILON`)
      AND `delta_1h_10m_{side} > 0.15 + EPSILON`
    """

    rule_name: str = RULE_NAME_V3_OVR_E5
    rule_version: str = PREMATCH_ALERT_RULE_VERSION
    rule_alias: str = "RULE_1_LATE_ASYM_UNDERDOG"

    def evaluate_trajectory_record(self, record: Mapping[str, Any]) -> Optional[RuleSignal]:
        rec = _ensure_enriched_3pt_record(record)
        eligible, ref_line = _is_eligible_3pt_non_dnb(rec)
        if not eligible or ref_line is None:
            return None

        if rec.get("movement_group_1h_10m") != "receiving_drop":
            return None
        side = rec.get("dropped_side_1h_10m")
        if side not in ("home", "away"):
            return None

        seg2_dvr = (rec.get("drop_vs_rise") or {}).get("seg2") or {}
        if not bool(seg2_dvr.get("is_eligible_single_side_drop")):
            return None
        asym_diff = seg2_dvr.get("asymmetry_diff")
        if (
            seg2_dvr.get("drop_rise_pattern") != "rise_gt_drop"
            or asym_diff is None
            or float(asym_diff) <= 0.01 + EPSILON
        ):
            return None

        raw_delta = rec.get(f"delta_1h_10m_{side}")
        if raw_delta is None:
            return None
        delta_seg2 = float(raw_delta)
        if delta_seg2 <= 0.15 + EPSILON:
            return None

        is_super = delta_seg2 > 0.20 + EPSILON
        sub_triggers = ["SUPER_DD_GT_020"] if is_super else ["STD_DD_015_020"]
        tier_label = TIER_BADGE_MAIN_SUPER_GT020 if is_super else TIER_BADGE_MAIN_STAR
        hist_key = "V3_OVR_E5_SUPER_GT020" if is_super else RULE_NAME_V3_OVR_E5

        return _build_rule_signal_from_record(
            record=rec,
            rule_name=self.rule_name,
            rule_alias=self.rule_alias,
            predicted_side=str(side),
            ref_line_home=ref_line,
            tier_code=TIER_CODE_MAIN_STAR,
            tier_label=tier_label,
            experimental_low_sample=False,
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            sub_triggers=sub_triggers,
            segment_evaluated="1h_10m",
            movement_role="receiving_drop",
            trigger_dvr=seg2_dvr,
            historical_ref_key=hist_key,
        )

    def evaluate(
        self,
        match: Dict[str, Any],
        snapshots: List[Dict[str, Any]],
        goal_events: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[RuleSignal]:
        _ = goal_events
        rec = build_3pt_record_from_snapshots(match, snapshots)
        if rec is None:
            return None
        return self.evaluate_trajectory_record(rec)


class RULE_2_WK_EARLY_UNDERDOG_RIDGE(BasePredictionRule):
    """
    Rule #2 (`V3_WK_E1`): Weekend Early Underdog Ridge (`PRE_5H -> PRE_1H`).

    Canonical Boolean Predicate (`EPSILON = 1e-9`):
      `is_comparable_3pt` AND `abs(ref_handicap_line) > EPSILON`
      AND `day_type == 'weekend'`
      AND `movement_group_5h_1h == 'receiving_drop'`
      AND `drop_vs_rise['seg1']['is_eligible_single_side_drop'] is True`
      AND `0.12 - EPSILON <= delta_5h_1h_{side} <= 0.18 + EPSILON`
    """

    rule_name: str = RULE_NAME_V3_WK_E1
    rule_version: str = PREMATCH_ALERT_RULE_VERSION
    rule_alias: str = "RULE_2_WK_EARLY_UNDERDOG_RIDGE"

    def evaluate_trajectory_record(self, record: Mapping[str, Any]) -> Optional[RuleSignal]:
        rec = _ensure_enriched_3pt_record(record)
        eligible, ref_line = _is_eligible_3pt_non_dnb(rec)
        if not eligible or ref_line is None:
            return None

        if rec.get("day_type") != DAY_TYPE_WEEKEND:
            return None
        if rec.get("movement_group_5h_1h") != "receiving_drop":
            return None
        side = rec.get("dropped_side_5h_1h")
        if side not in ("home", "away"):
            return None

        seg1_dvr = (rec.get("drop_vs_rise") or {}).get("seg1") or {}
        if not bool(seg1_dvr.get("is_eligible_single_side_drop")):
            return None

        raw_delta = rec.get(f"delta_5h_1h_{side}")
        if raw_delta is None:
            return None
        delta_seg1 = float(raw_delta)
        if not (0.12 - EPSILON <= delta_seg1 <= 0.18 + EPSILON):
            return None

        return _build_rule_signal_from_record(
            record=rec,
            rule_name=self.rule_name,
            rule_alias=self.rule_alias,
            predicted_side=str(side),
            ref_line_home=ref_line,
            tier_code=TIER_CODE_MAIN_STAR,
            tier_label=TIER_BADGE_MAIN_STAR,
            experimental_low_sample=False,
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            sub_triggers=["WK_SEG1_REC_012_018"],
            segment_evaluated="5h_1h",
            movement_role="receiving_drop",
            trigger_dvr=seg1_dvr,
            historical_ref_key=RULE_NAME_V3_WK_E1,
        )

    def evaluate(
        self,
        match: Dict[str, Any],
        snapshots: List[Dict[str, Any]],
        goal_events: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[RuleSignal]:
        _ = goal_events
        rec = build_3pt_record_from_snapshots(match, snapshots)
        if rec is None:
            return None
        return self.evaluate_trajectory_record(rec)


class RULE_3_WK_LATE_SHIFT_FAVORITE(BasePredictionRule):
    """
    Rule #3 (`V3_WK_E2`): Weekend Post-Lineup Shifted Favorite (`PRE_1H -> PRE_10M`).

    Canonical Boolean Predicate (`EPSILON = 1e-9`):
      `is_comparable_3pt` AND `abs(ref_handicap_line) > EPSILON`
      AND `day_type == 'weekend'`
      AND `movement_group_1h_10m == 'giving_drop'`
      AND `abs(main_line_shift_1h_10m) > EPSILON`
      AND `drop_vs_rise['seg2']['is_eligible_single_side_drop'] is True`
      AND `0.12 + EPSILON < delta_1h_10m_{side} <= 0.18 + EPSILON`
    """

    rule_name: str = RULE_NAME_V3_WK_E2
    rule_version: str = PREMATCH_ALERT_RULE_VERSION
    rule_alias: str = "RULE_3_WK_LATE_SHIFT_FAVORITE"

    def evaluate_trajectory_record(self, record: Mapping[str, Any]) -> Optional[RuleSignal]:
        rec = _ensure_enriched_3pt_record(record)
        eligible, ref_line = _is_eligible_3pt_non_dnb(rec)
        if not eligible or ref_line is None:
            return None

        if rec.get("day_type") != DAY_TYPE_WEEKEND:
            return None
        if rec.get("movement_group_1h_10m") != "giving_drop":
            return None

        shift_seg2 = rec.get("main_line_shift_1h_10m")
        if shift_seg2 is None or abs(float(shift_seg2)) <= EPSILON:
            return None

        side = rec.get("dropped_side_1h_10m")
        if side not in ("home", "away"):
            return None

        seg2_dvr = (rec.get("drop_vs_rise") or {}).get("seg2") or {}
        if not bool(seg2_dvr.get("is_eligible_single_side_drop")):
            return None

        raw_delta = rec.get(f"delta_1h_10m_{side}")
        if raw_delta is None:
            return None
        delta_seg2 = float(raw_delta)
        if not (0.12 + EPSILON < delta_seg2 <= 0.18 + EPSILON):
            return None

        return _build_rule_signal_from_record(
            record=rec,
            rule_name=self.rule_name,
            rule_alias=self.rule_alias,
            predicted_side=str(side),
            ref_line_home=ref_line,
            tier_code=TIER_CODE_MAIN_STAR,
            tier_label=TIER_BADGE_MAIN_STAR,
            experimental_low_sample=False,
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            sub_triggers=["WK_SEG2_GIV_SHIFT_012_018"],
            segment_evaluated="1h_10m",
            movement_role="giving_drop",
            trigger_dvr=seg2_dvr,
            historical_ref_key=RULE_NAME_V3_WK_E2,
        )

    def evaluate(
        self,
        match: Dict[str, Any],
        snapshots: List[Dict[str, Any]],
        goal_events: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[RuleSignal]:
        _ = goal_events
        rec = build_3pt_record_from_snapshots(match, snapshots)
        if rec is None:
            return None
        return self.evaluate_trajectory_record(rec)


class RULE_4_HOME_SHARP_VIG_SNIPER(BasePredictionRule):
    """
    Rule #4 (`SNIPER_TB02_TB01`): Cluster A Home Sharp Vig/Balance Sniper Union (`PRE_5H -> PRE_10M`).

    Canonical Boolean Predicate (`EPSILON = 1e-9`):
      `is_comparable_3pt` AND `abs(ref_handicap_line) > EPSILON`
      AND `movement_group in ('giving_drop', 'receiving_drop')`
      AND `dropped_side == 'home'`
      AND `drop_vs_rise['cum']['is_eligible_single_side_drop'] is True`
      AND `drop_vs_rise['cum']['delta_opp_rise'] > 0.18 + EPSILON`
      AND `(pre_10m_main_balance_label == 'balanced' OR drop_vs_rise['cum']['margin_delta_pp'] < -0.50 - EPSILON)`
    """

    rule_name: str = RULE_NAME_SNIPER_TB02_TB01
    rule_version: str = PREMATCH_ALERT_RULE_VERSION
    rule_alias: str = "RULE_4_HOME_SHARP_VIG_SNIPER"

    def evaluate_trajectory_record(self, record: Mapping[str, Any]) -> Optional[RuleSignal]:
        rec = _ensure_enriched_3pt_record(record)
        eligible, ref_line = _is_eligible_3pt_non_dnb(rec)
        if not eligible or ref_line is None:
            return None

        mv_cum = rec.get("movement_group")
        if mv_cum not in ("giving_drop", "receiving_drop"):
            return None
        if rec.get("dropped_side") != "home":
            return None

        cum_dvr = (rec.get("drop_vs_rise") or {}).get("cum") or {}
        if not bool(cum_dvr.get("is_eligible_single_side_drop")):
            return None

        opp_rise = cum_dvr.get("delta_opp_rise")
        if opp_rise is None or float(opp_rise) <= 0.18 + EPSILON:
            return None

        is_tb02 = rec.get("pre_10m_main_balance_label") == "balanced"
        margin_delta = cum_dvr.get("margin_delta_pp")
        is_tb01 = margin_delta is not None and float(margin_delta) < -0.50 - EPSILON
        if not (is_tb02 or is_tb01):
            return None

        sub_triggers: List[str] = []
        if is_tb02:
            sub_triggers.append("TB#02")
        if is_tb01:
            sub_triggers.append("TB#01")

        return _build_rule_signal_from_record(
            record=rec,
            rule_name=self.rule_name,
            rule_alias=self.rule_alias,
            predicted_side="home",
            ref_line_home=ref_line,
            tier_code=TIER_CODE_SNIPER_EXPERIMENTAL,
            tier_label=TIER_BADGE_SNIPER_EXPERIMENTAL,
            experimental_low_sample=True,
            signal_class=SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
            sub_triggers=sub_triggers,
            segment_evaluated="5h_10m",
            movement_role=str(mv_cum),
            trigger_dvr=cum_dvr,
            historical_ref_key=RULE_NAME_SNIPER_TB02_TB01,
        )

    def evaluate(
        self,
        match: Dict[str, Any],
        snapshots: List[Dict[str, Any]],
        goal_events: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[RuleSignal]:
        _ = goal_events
        rec = build_3pt_record_from_snapshots(match, snapshots)
        if rec is None:
            return None
        return self.evaluate_trajectory_record(rec)


CANONICAL_PREMATCH_RULES_IN_PRIORITY_ORDER: Tuple[BasePredictionRule, ...] = (
    RULE_PM_OVR_E6(),
    RULE_2_WK_EARLY_UNDERDOG_RIDGE(),
    RULE_3_WK_LATE_SHIFT_FAVORITE(),
)


# =============================================================================
# Portfolio Aggregator (`P2`: Same-Side Confluence Merge + Conflict Suppression)
# =============================================================================


@dataclass
class PortfolioEvaluationResult:
    """Match-level `P2` portfolio evaluation result across all 4 canonical rules."""

    const_id: int
    decision: str
    signals: List[RuleSignal] = field(default_factory=list)
    triggered_rules: List[str] = field(default_factory=list)
    primary_signal: Optional[RuleSignal] = None
    predicted_side: Optional[str] = None
    line_at_trigger_home: Optional[float] = None
    picked_side_handicap: Optional[float] = None
    odds_at_trigger: Optional[float] = None
    should_send_telegram: bool = False
    is_confluence: bool = False
    conflict_suppressed: bool = False
    tier_badge: Optional[str] = None
    experimental_warning: bool = False
    shift_rebound_whipsaw_caution: bool = False
    advisory_cautions: List[str] = field(default_factory=list)
    historical_reference: Dict[str, Any] = field(default_factory=dict)
    trajectory_record: Optional[Dict[str, Any]] = None
    zeus_support: Optional[Dict[str, Any]] = None
    zeus_support_signals: List[RuleSignal] = field(default_factory=list)

    def apply_telegram_delivery_metadata(
        self,
        *,
        telegram_sent: bool,
        telegram_message_id: Optional[int] = None,
        telegram_chat_id: Optional[str] = None,
        telegram_sent_at: Optional[str] = None,
        telegram_error: Optional[str] = None,
    ) -> None:
        """Stamp Telegram delivery audit fields onto every triggered `RuleSignal.analysis_factors`."""
        for sig in [*self.signals, *self.zeus_support_signals]:
            sig.analysis_factors["telegram_sent"] = bool(telegram_sent)
            sig.analysis_factors["telegram_message_id"] = telegram_message_id
            sig.analysis_factors["telegram_chat_id"] = telegram_chat_id
            sig.analysis_factors["telegram_sent_at"] = telegram_sent_at
            sig.analysis_factors["telegram_error"] = telegram_error

    def to_rule_evaluation_rows(
        self,
        evaluated_at: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Convert triggered `RuleSignal` items into `public.rule_evaluations` row dicts
        with `outcome = 'pending'` and `line_at_trigger = ref_handicap_line` (Home perspective).
        """
        ts_iso = (evaluated_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        rows: List[Dict[str, Any]] = []
        for sig in [*self.signals, *self.zeus_support_signals]:
            rows.append(
                {
                    "const_id": int(self.const_id),
                    "rule_name": sig.rule_name,
                    "rule_version": sig.rule_version,
                    "triggered_checkpoint": sig.triggered_checkpoint,
                    "predicted_side": sig.predicted_side,
                    "line_at_trigger": round(float(sig.line_at_trigger), 2),
                    "odds_at_trigger": round(float(sig.odds_at_trigger), 4),
                    "outcome": "pending",
                    "analysis_factors": copy.deepcopy(sig.analysis_factors),
                    "evaluated_at": ts_iso,
                }
            )
        return rows


def resolve_match_portfolio_decision(
    signals: Sequence[RuleSignal],
    record: Optional[Mapping[str, Any]] = None,
    const_id: Optional[int] = None,
) -> PortfolioEvaluationResult:
    """
    Apply canonical `P2` match-level portfolio decision operator (`02_model_matematika.md` §10.4):
      - `len(signals) == 0`                -> `NO_SIGNAL`
      - `len(signals) == 1`                -> `SINGLE_SIGNAL` (`should_send_telegram = True`)
      - `len(signals) >= 2` & `1` side     -> `SAME_SIDE_CONFLUENCE` (`should_send_telegram = True`)
      - `len(signals) >= 2` & `2` sides    -> `OPPOSITE_SIDE_CONFLICT` (`should_send_telegram = False`, `G0`)
    """
    resolved_cid = int(
        const_id
        if const_id is not None
        else (record.get("const_id", 0) if isinstance(record, Mapping) else 0)
    )

    if not signals:
        return PortfolioEvaluationResult(
            const_id=resolved_cid,
            decision=PORTFOLIO_DECISION_NO_SIGNAL,
            trajectory_record=dict(record) if isinstance(record, Mapping) else None,
        )

    priority_rank = {name: idx for idx, name in enumerate(RULE_PRIORITY_ORDER)}
    ordered_signals = [
        copy.deepcopy(s)
        for s in sorted(signals, key=lambda item: priority_rank.get(item.rule_name, 999))
    ]
    rule_names = [s.rule_name for s in ordered_signals]
    unique_sides = {s.predicted_side for s in ordered_signals}

    # Case 4: Opposite-Side Conflict Suppression (`G0`, Theorem 10.1)
    if len(unique_sides) > 1:
        for sig in ordered_signals:
            conflicting = [
                other.rule_name
                for other in ordered_signals
                if other.predicted_side != sig.predicted_side
            ]
            sig.analysis_factors["is_confluence"] = False
            sig.analysis_factors["confluence_rules"] = [sig.rule_name]
            sig.analysis_factors["conflict_suppressed"] = True
            sig.analysis_factors["conflict_with_rules"] = conflicting
            sig.analysis_factors["telegram_sent"] = False

        whipsaw = any(
            bool(s.analysis_factors.get("shift_rebound_whipsaw_caution"))
            for s in ordered_signals
        )
        return PortfolioEvaluationResult(
            const_id=resolved_cid,
            decision=PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT,
            signals=ordered_signals,
            triggered_rules=rule_names,
            primary_signal=None,
            predicted_side=None,
            line_at_trigger_home=round(float(ordered_signals[0].line_at_trigger), 2),
            picked_side_handicap=None,
            odds_at_trigger=None,
            should_send_telegram=False,
            is_confluence=False,
            conflict_suppressed=True,
            tier_badge=None,
            experimental_warning=False,
            shift_rebound_whipsaw_caution=whipsaw,
            advisory_cautions=[CAUTION_SHIFT_REBOUND_WHIPSAW] if whipsaw else [],
            historical_reference={},
            trajectory_record=dict(record) if isinstance(record, Mapping) else None,
        )

    # Non-conflicting (`SINGLE_SIGNAL` or `SAME_SIDE_CONFLUENCE`)
    primary = ordered_signals[0]
    side = primary.predicted_side
    line_home = round(float(primary.line_at_trigger), 2)
    picked_hdp = compute_picked_side_handicap(line_home, side)
    odds_10m = round(float(primary.odds_at_trigger), 4)

    is_confluence = len(ordered_signals) >= 2
    decision = (
        PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE
        if is_confluence
        else PORTFOLIO_DECISION_SINGLE_SIGNAL
    )

    cautions_union: List[str] = []
    for sig in ordered_signals:
        guardrails = sig.analysis_factors.setdefault("active_guardrails_passed", [])
        if "NO_OPPOSITE_SIDE_CONFLICT" not in guardrails:
            guardrails.append("NO_OPPOSITE_SIDE_CONFLICT")
        sig.analysis_factors["is_confluence"] = is_confluence
        sig.analysis_factors["confluence_rules"] = list(rule_names)
        sig.analysis_factors["conflict_suppressed"] = False
        sig.analysis_factors["conflict_with_rules"] = []
        for c in sig.analysis_factors.get("advisory_cautions") or []:
            if c not in cautions_union:
                cautions_union.append(c)

    if is_confluence:
        label_prefix = "DOUBLE CONFLUENCE" if len(ordered_signals) == 2 else "TRIPLE CONFLUENCE"
        tier_badge = f"✨ {label_prefix} ({' + '.join(rule_names)})"
        experimental = True
        hist_ref = copy.deepcopy(
            HISTORICAL_RULE_BENCHMARKS[PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE]
        )
    else:
        tier_badge = str(primary.analysis_factors.get("tier_label") or TIER_BADGE_MAIN_STAR)
        experimental = bool(primary.analysis_factors.get("experimental_low_sample", False))
        hist_ref = copy.deepcopy(primary.analysis_factors.get("historical_reference") or {})

    whipsaw = CAUTION_SHIFT_REBOUND_WHIPSAW in cautions_union

    return PortfolioEvaluationResult(
        const_id=resolved_cid,
        decision=decision,
        signals=ordered_signals,
        triggered_rules=rule_names,
        primary_signal=primary,
        predicted_side=side,
        line_at_trigger_home=line_home,
        picked_side_handicap=picked_hdp,
        odds_at_trigger=odds_10m,
        should_send_telegram=True,
        is_confluence=is_confluence,
        conflict_suppressed=False,
        tier_badge=tier_badge,
        experimental_warning=experimental,
        shift_rebound_whipsaw_caution=whipsaw,
        advisory_cautions=cautions_union,
        historical_reference=hist_ref,
        trajectory_record=dict(record) if isinstance(record, Mapping) else None,
    )


def evaluate_prematch_alert_portfolio_from_record(
    record: Mapping[str, Any],
) -> PortfolioEvaluationResult:
    """
    Evaluate all 4 canonical pre-match alert rules on a single pre-built 3-point
    trajectory record and return the resolved `P2` `PortfolioEvaluationResult`.
    """
    enriched = _ensure_enriched_3pt_record(record)
    triggered: List[RuleSignal] = []
    for rule in CANONICAL_PREMATCH_RULES_IN_PRIORITY_ORDER:
        sig = rule.evaluate_trajectory_record(enriched)  # type: ignore[attr-defined]
        if sig is not None:
            triggered.append(sig)
    return resolve_match_portfolio_decision(
        signals=triggered,
        record=enriched,
        const_id=int(enriched.get("const_id", 0)),
    )


def evaluate_prematch_alert_portfolio(
    match: Mapping[str, Any],
    snapshots: Sequence[Mapping[str, Any]],
) -> PortfolioEvaluationResult:
    """
    Canonical runtime portfolio evaluator (`03_validasi_qa.md` §10.4 Mandate 4):
      1. Deduplicates `snapshots` via `deduplicate_snapshot_rows`.
      2. Builds ONE canonical 3-point record via `build_trajectory_match_record`
         (strictly zero train-serve skew; returns `NO_SIGNAL` gracefully if any of
         `PRE_5H`, `PRE_1H`, or `PRE_10M` is missing).
      3. Evaluates all 4 rules and resolves `P2` confluence/conflict decision.
    """
    cid = int(match.get("const_id", 0))
    record = build_3pt_record_from_snapshots(match, snapshots)
    if record is None:
        return PortfolioEvaluationResult(
            const_id=cid,
            decision=PORTFOLIO_DECISION_NO_SIGNAL,
            trajectory_record=None,
        )
    return evaluate_prematch_alert_portfolio_from_record(record)


# =============================================================================
# Layer-2 Idempotent Persistence (Anti-42P10) & Silent Full-Time Settlement
# =============================================================================


def persist_portfolio_evaluations_idempotent(
    repository: DatabaseRepository,
    portfolio: PortfolioEvaluationResult,
    existing_rows: Optional[Sequence[Mapping[str, Any]]] = None,
    evaluated_at: Optional[datetime] = None,
) -> int:
    """
    Persist triggered `rule_evaluations` rows idempotently WITHOUT `ON CONFLICT (const_id, rule_name)`
    (Mandate #3 & #7: `idx_rule_evaluations_const_rule` in `schema.sql` is a non-unique index!).

    Checks existing rows for `portfolio.const_id` and plain-inserts (`Prefer: return=minimal`)
    only missing `(rule_name, triggered_checkpoint)` evaluations.
    """
    if not portfolio.signals:
        return 0

    prior_rows = (
        list(existing_rows)
        if existing_rows is not None
        else repository.list_rule_evaluations(const_ids=[int(portfolio.const_id)])
    )
    existing_keys = {
        (
            str(r.get("rule_name") or ""),
            str(r.get("triggered_checkpoint") or PREMATCH_ALERT_TRIGGER_CHECKPOINT),
        )
        for r in prior_rows
    }

    candidate_rows = portfolio.to_rule_evaluation_rows(evaluated_at=evaluated_at)
    new_rows = [
        row
        for row in candidate_rows
        if (str(row["rule_name"]), str(row["triggered_checkpoint"])) not in existing_keys
    ]
    if not new_rows:
        return 0

    if hasattr(repository, "insert_rule_evaluations"):
        return int(repository.insert_rule_evaluations(new_rows))

    for row in new_rows:
        repository.insert_rule_evaluation(row)
    return len(new_rows)


def settle_pending_rule_evaluations_for_match(
    repository: DatabaseRepository,
    const_id: int,
    final_score_home: int,
    final_score_away: int,
    score_source: str,
    tracking_state: Optional[Mapping[str, Any]] = None,
    ft_provider: Optional[str] = None,
    settled_at: Optional[datetime] = None,
) -> int:
    """
    Silently settle `'pending'` `public.rule_evaluations` rows for `const_id` at Full-Time
    (`0` Telegram messages sent — covers `PRE_10M`, `LIVE_M20`, & `GOAL_1_INSTANT` rows):

      1. STRICT M50 GUARD: Settles ONLY when `score_source == 'external_api'`.
         When `score_source == '1xbet_fallback'`, leaves `outcome = 'pending'` untouched (`0` queries).
      2. CRASH-SAFE ZERO-EGRESS FAST SKIP (`03_validasi_qa.md` §12.5 Mandate #7):
         Skips DB query (`return 0`) ONLY when ALL three conditions hold:
           a. `tracking_state['prematch_alert_rules']` is explicitly `[]`, AND
           b. Every completed live candidate checkpoint
              `(completed_checkpoints ∩ {'LIVE_M20', 'GOAL_1_INSTANT'})` is present in
              `tracking_state['live_alert_evaluated_checkpoints']`, AND
           c. `not tracking_state.get('live_alert_rules')`.
         This guarantees `0` DB queries for no-signal matches (`~89%` of matches), while
         settling 100% of pure-Live matches (`prematch_alert_rules == []` with active Live signals)
         AND recovering any orphaned mid-flight crash rows!
      3. Computes exact Asian Handicap outcome on Home-perspective `line_at_trigger` via
         `settle_asian_handicap_outcome` and enriches `analysis_factors` with `pnl_units`.
    """
    if str(score_source or "").strip() != "external_api":
        return 0

    if isinstance(tracking_state, Mapping) and "prematch_alert_rules" in tracking_state:
        recorded_rules = tracking_state.get("prematch_alert_rules")
        pm_empty = isinstance(recorded_rules, list) and len(recorded_rules) == 0
        if pm_empty:
            completed_live_candidates = {
                str(tag)
                for tag in (tracking_state.get("completed_checkpoints") or [])
                if str(tag) in ("LIVE_M50", "GOAL_1_INSTANT", "GOAL_2_PLUS_10")
            }
            evaluated_live_cps = {
                str(tag)
                for tag in (tracking_state.get("live_alert_evaluated_checkpoints") or [])
            }
            recorded_live_rules = tracking_state.get("live_alert_rules")
            live_empty = not recorded_live_rules
            if completed_live_candidates.issubset(evaluated_live_cps) and live_empty:
                return 0

    pending_rows = repository.list_rule_evaluations(
        const_ids=[int(const_id)],
        outcome="pending",
    )
    if not pending_rows:
        return 0

    resolved_ts = (settled_at or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    provider = (
        ft_provider
        or (str(tracking_state.get("ft_provider")) if isinstance(tracking_state, Mapping) and tracking_state.get("ft_provider") else None)
        or "external_api"
    )

    settled_count = 0
    sh = int(final_score_home)
    sa = int(final_score_away)

    for row in pending_rows:
        eval_id = row.get("id")
        if eval_id is None:
            continue
        side = str(row["predicted_side"])
        line_home = float(row["line_at_trigger"])
        odds_trig = float(row["odds_at_trigger"])

        outcome = settle_asian_handicap_outcome(
            predicted_side=side,
            line_at_trigger_home=line_home,
            final_score_home=sh,
            final_score_away=sa,
        )
        pnl_units = round(compute_flat_stake_pnl(outcome, odds_trig), 4)

        factors = copy.deepcopy(dict(row.get("analysis_factors") or {}))
        factors.pop("settlement_deferred", None)
        factors.update(
            {
                "settled_at": resolved_ts,
                "final_score_home": sh,
                "final_score_away": sa,
                "score_source": "external_api",
                "ft_provider": provider,
                "pnl_units": pnl_units,
            }
        )
        repository.update_rule_evaluation_outcome(
            evaluation_id=int(eval_id),
            outcome=outcome,
            analysis_factors=factors,
        )
        settled_count += 1

    return settled_count
