"""
Live Match Asian Handicap Analysis Engine (Milestone 2 — 100% Offline Analytical Module).

Production statistical engine implementing all 5 Live Analytical Pillars (L1–L5)
and all 10 Mandatory QA Audit Guardrails (`pipeline_state/03_validasi_qa.md` §11.6.B)
for 1xBet Live Asian Handicap evaluation:

- **Canonical Settlement Convention (Formula A — Full-Match Total Score AH):**
  All 1xBet Live Asian Handicap lines (`std_hdp`, `asian_hdp`, `synthetic_0.5`)
  settle strictly via `src.rules.base.settle_asian_handicap_outcome` using Full-Time
  90' total scores (NEVER Formula B `0-0` Reset). Every metric bundle reports both
  conservative `eff_wr_pct` and unbiased quarter-line `subbet_wr_pct`, alongside
  `edge_subbet_vs_novig_pp`, `roi_pct`, `profit_units`, Wilson 95% CI, `max_dd_units`,
  `brier_all`/`brier_dec`, `league_hhi`, `leave_top2_out_roi_pct`, and `lbdo_roi_pct`.
- **Null-Guards & Strict Anomaly Isolation:**
  - Deterministic null-safe `match_minute` resolution (`cp.match_minute` ->
    `match.first_goal_minute` -> `default`) preventing `TypeError` on real feed
    rows (e.g., `const_id = 396715177` in `GOAL_1_INSTANT` and 13 `LIVE_M1` rows).
  - Mandatory `is_score_synced_with_goal_tag is True` isolation on all `GOAL_*`
    checkpoints and `g1_*`/`g2_*` segments (filtering unsynced VAR/blocked rows).
  - Optional `exclude_score_reversal_anomaly: bool = False` sensitivity toggle
    (default retains the 15 reversal matches to prevent truncation bias, while
    always computing a parallel `clean_no_anomaly` split).
  - Live `drop_vs_rise` evaluation delegates to `compute_drop_vs_rise` with the
    iso-margin singularity guard (`ISO_MARGIN_DENOM_MIN = 1e-12`) and IEEE-754
    tolerance `EPSILON = 1e-9`.
- **5-Tier QA Final Strategy Classification & Hard-Locked Guardrail Flags:**
  - `LIVE_STRUCTURAL_OOS_CONFIRMED`: `LIVE_S05` (`HUMAN_STABLE`), `LIVE_S03`
    (`LATENCY_SENSITIVE_POST_GOAL`), `LIVE_S02` (`LATENCY_SENSITIVE_POST_GOAL`,
    `line_shift_sensitive_warning = True`), `LIVE_S06` (`LATENCY_SENSITIVE_POST_GOAL`,
    `low_sample_warning = True`, `prematch_alert_dependency = True`).
  - `LIVE_CONFIRMED_AVOIDANCE_GUARDRAIL`: `ANTI_L1`, `ANTI_L2`, `ANTI_L3`, `ANTI_L4`
    (with `leading_role == 'prematch_fav'` guard).
  - `LIVE_STRUCTURAL_CANDIDATE`: `LIVE_S01`, `LIVE_S04`, `LIVE_S07`, `LIVE_S08`,
    `LIVE_S09`, `LIVE_S10`.
  - `LIVE_EXPLORATORY_GRID`: `LIVE_E01`–`LIVE_E05` (hard-locked
    `overfit_risk_warning = True`; `LIVE_E03`/`LIVE_E04` hard-locked
    `double_cliff_warning = True`).
  - `LIVE_EXPLORATORY_DATA_MINED`: `LIVE_M01`–`LIVE_M07` (hard-locked
    `overfit_risk_warning = True` and `data_snooping_warning = True`).
  - Pillar L4 logistic regression models explicitly marked `DIAGNOSTIC_RESEARCH_ONLY`.
- **Anti-Selection-Leakage Splits & Execution Slippage Simulation:**
  Reports `overall`, `discovery`, `holdout_oos` (`>= 2026-11-29T08:00:00+07:00`),
  `pure_post_v3_oos` (`>= 2026-11-29T16:30:00+07:00`, 0% overlap with Pre-Match v3),
  `weekend`, `normal_day`, and `clean_no_anomaly`, plus deterministic odds slippage
  (`-0.03`, `-0.05`, `-0.08`, `-0.10`), breakeven slippage, and `-0.25` line penalty.
- **100% Offline Execution (Zero Supabase Queries / Zero Daemon Touch):**
  CLI usage:
      python3 -m src.analysis.live_analysis --input-json pipeline_state/dataset_live_full.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from src.analysis.prematch_drop import (
    CONTINUOUS_AH_OUTCOME_TARGET,
    DAY_TYPE_NORMAL_DAY,
    DAY_TYPE_WEEKEND,
    DECIDED_AH_WEIGHT_AND_TARGET,
    EPSILON,
    HANDICAP_REGIME_GE_PLUS075,
    HANDICAP_REGIME_LE_PLUS050,
    ISO_MARGIN_DENOM_MIN,
    WIB_TZ,
    Z_95,
    _parse_iso_datetime,
    classify_day_type_wib,
    classify_drop_rise_pattern,
    classify_picked_handicap_sub_bucket,
    compute_drop_vs_rise,
    compute_flat_stake_pnl,
    compute_novig_and_margin,
    two_proportion_z_test,
    wilson_ci_95,
)
from src.rules.base import settle_asian_handicap_outcome

# =============================================================================
# Canonical Constants: Settlement, Splits, 5-Tier QA Classification & Guardrails
# =============================================================================

LIVE_SETTLEMENT_CONVENTION: str = "FORMULA_A_FULL_MATCH_TOTAL_SCORE_AH"

LIVE_SPLIT_DISCOVERY: str = "discovery"
LIVE_SPLIT_HOLDOUT_OOS: str = "holdout_oos"
LIVE_SPLIT_PURE_POST_V3_OOS: str = "pure_post_v3_oos"

LIVE_SPLIT_CUT_WIB: str = "2026-11-29T08:00:00+07:00"
LIVE_SPLIT_CUT_UTC: str = "2026-11-29T01:00:00+00:00"
PURE_POST_V3_OOS_CUT_WIB: str = "2026-11-29T16:30:00+07:00"
PURE_POST_V3_OOS_CUT_UTC: str = "2026-11-29T09:30:00+00:00"

_LIVE_SPLIT_CUT_DT: datetime = _parse_iso_datetime(LIVE_SPLIT_CUT_WIB)  # type: ignore[assignment]
_PURE_POST_V3_CUT_DT: datetime = _parse_iso_datetime(PURE_POST_V3_OOS_CUT_WIB)  # type: ignore[assignment]

# 5-Tier Final QA Classification (`pipeline_state/03_validasi_qa.md` §11.6.A & Mandat 3)
LIVE_SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED: str = "LIVE_STRUCTURAL_OOS_CONFIRMED"
LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL: str = "LIVE_CONFIRMED_AVOIDANCE_GUARDRAIL"
LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE: str = "LIVE_STRUCTURAL_CANDIDATE"
LIVE_SIGNAL_CLASS_EXPLORATORY_GRID: str = "LIVE_EXPLORATORY_GRID"
LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED: str = "LIVE_EXPLORATORY_DATA_MINED"

VALID_LIVE_SIGNAL_CLASSES: Tuple[str, ...] = (
    LIVE_SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED,
    LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL,
    LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE,
    LIVE_SIGNAL_CLASS_EXPLORATORY_GRID,
    LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
)

# Pillar L4 Diagnostic Lock (`03_validasi_qa.md` §11.2.B & Mandat 9)
PILLAR_L4_STATUS_DIAGNOSTIC: str = "DIAGNOSTIC_RESEARCH_ONLY"
PILLAR_L4_DIAGNOSTIC_WARNING: str = (
    "DIAGNOSTIC_RESEARCH_ONLY: All Pillar L4 live logistic models "
    "(POOLED_ANCHORED_19F, POOLED_PURE_LIVE_18F, POOLED_FREE_19F, "
    "GOAL_1_INSTANT_19F, GOAL_1_INSTANT_PURE_LIVE_18F) have 5,000x "
    "Match-Clustered Bootstrap 95% CIs for delta-Brier and delta-LogLoss "
    "crossing zero on both Holdout OOS (777) and Pure Post-v3 OOS (691) "
    "(p=0.148-0.416). Reference research diagnostic ONLY — NEVER deploy "
    "as standalone production staking or alert trigger."
)

# Execution Latency Tiers (`03_validasi_qa.md` §11.3 & Mandat 4)
EXEC_TIER_HUMAN_STABLE: str = "HUMAN_STABLE"
EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL: str = "LATENCY_SENSITIVE_POST_GOAL"
EXEC_TIER_LATENCY_MODERATE_EVENT: str = "LATENCY_MODERATE_EVENT"

VALID_EXECUTION_LATENCY_TIERS: Tuple[str, ...] = (
    EXEC_TIER_HUMAN_STABLE,
    EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
    EXEC_TIER_LATENCY_MODERATE_EVENT,
)

# Hard-Locked QA Warning Badges & Notes
LIVE_DATA_SNOOPING_WARNING_NOTE: str = (
    "LIVE_EXPLORATORY_DATA_MINED — FAILED PURE-LIVE WHITE'S REALITY CHECK "
    "(p_WRC=0.053-0.123 across 23.5k-106.8k rules; EffWR > 80% is NOT "
    "statistically validated; 62.9% of random null worlds hit Tier B >=80%; "
    "HARD-LOCKED DO NOT DEPLOY FOR LIVE STAKING OR AUTO-ALERT)"
)
LIVE_DOUBLE_CLIFF_WARNING_NOTE: str = (
    "DOUBLE_CLIFF_WARNING: Extreme negative left and right neighboring delta_drop "
    "ROI cliffs confirmed in QA audit — high overfitting risk, DO NOT DEPLOY."
)
LIVE_LINE_SHIFT_SENSITIVE_NOTE: str = (
    "LINE_SHIFT_SENSITIVE_WARNING: Profitable under odds slippage (-0.10), "
    "but turns negative if handicap line shifts -0.25 goals before execution — "
    "enforce strict line-shift guard."
)
LIVE_LOW_SAMPLE_WARNING_NOTE: str = (
    "LOW_SAMPLE_WARNING: Small OOS / Pure Post-v3 decided sample — requires "
    "prospective multi-week out-of-sample tracking before live sizing."
)
LIVE_NON_QUARTER_EFFWR_BIAS_NOTE: str = (
    "NON_QUARTER_EFFWR_BIAS_NOTE: EffWR penalizes quarter lines (.25/.75) by "
    "~6-8 pp relative to unbiased SubbetWR; always cross-check SubbetWR and ROI."
)
LIVE_LBDO_FRAGILE_WARNING_NOTE: str = (
    "LBDO_FRAGILE_WARNING: Leave-Best-Day-Out ROI turns negative (-0.64%); "
    "profitability depends heavily on a single calendar day."
)

# Checkpoints, Segments, Bins & Slippage Defaults
LIVE_BENCHMARK_CHECKPOINTS: Tuple[str, ...] = (
    "LIVE_M1",
    "LIVE_M10",
    "LIVE_M20",
    "LIVE_HT",
    "LIVE_M50",
    "GOAL_1_INSTANT",
    "GOAL_1_PLUS_10",
    "GOAL_1_PLUS_15",
    "GOAL_2_INSTANT",
    "GOAL_2_PLUS_10",
)

LIVE_SEGMENT_KEYS: Tuple[str, ...] = (
    "pre10m_to_m1",
    "m1_to_m10",
    "m10_to_m20",
    "m1_to_m20",
    "m20_to_ht",
    "m1_to_ht",
    "ht_to_m50",
    "m1_to_m50",
    "g1_inst_to_p10",
    "g1_inst_to_p15",
    "g1_p10_to_p15",
    "g2_inst_to_p10",
)

POOLED_INTRA_LIVE_SEGMENTS: Tuple[str, ...] = (
    "m1_to_m10",
    "m10_to_m20",
    "ht_to_m50",
    "g1_inst_to_p10",
    "g1_p10_to_p15",
)

LIVE_DISLOCATION_CALIBRATION_CHECKPOINTS: Tuple[str, ...] = (
    "LIVE_M20",
    "LIVE_HT",
    "LIVE_M50",
    "GOAL_1_INSTANT",
    "GOAL_1_PLUS_10",
    "GOAL_1_PLUS_15",
)

LIVE_DISLOCATION_ALPHA_DISCOVERY: float = 0.87
LIVE_DISLOCATION_ALPHA_LEVEL: float = 0.90
LIVE_DISLOCATION_ALPHA_NONLEVEL: float = 0.85

LIVE_THIN_DELTA_BINS_003: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0.00, 0.03]", 0.00, 0.03),
    ("(0.03, 0.06]", 0.03, 0.06),
    ("(0.06, 0.09]", 0.06, 0.09),
    ("(0.09, 0.12]", 0.09, 0.12),
    ("(0.12, 0.18]", 0.12, 0.18),
    ("> 0.18", 0.18, None),
)

LIVE_THIN_DELTA_BINS_005: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0.00, 0.05]", 0.00, 0.05),
    ("(0.05, 0.10]", 0.05, 0.10),
    ("(0.10, 0.15]", 0.10, 0.15),
    ("(0.15, 0.20]", 0.15, 0.20),
    ("(0.20, 0.25]", 0.20, 0.25),
    ("(0.25, 0.35]", 0.25, 0.35),
    ("> 0.35", 0.35, None),
)

DEFAULT_LIVE_SLIPPAGE_GRID: Tuple[float, ...] = (0.0, 0.03, 0.05, 0.08, 0.10)

LINE_STRATA_4WAY: Tuple[str, ...] = (
    "int_00_std_hdp",
    "half_50_std_hdp",
    "half_50_synthetic_0.5",
    "quarter_25_75_asian_hdp",
)

# Portfolio Definitions & Canonical Same-Side Confluence Priority (`03_validasi_qa.md` §11.5.C)
LIVE_CORE_PORTFOLIO_DEFS: Dict[str, Tuple[str, ...]] = {
    "P_STABLE_M20": (
        "LIVE_S05_m20_fade_fav_disloc030_skewed",
    ),
    "P_CORE_3": (
        "LIVE_S05_m20_fade_fav_disloc030_skewed",
        "LIVE_S03_g1_inst_trailing_min16_elev67",
        "LIVE_S06_g1_inst_pm_alert_trailing_dip",
    ),
    "P_CORE_4": (
        "LIVE_S05_m20_fade_fav_disloc030_skewed",
        "LIVE_S02_g1_inst_trailing_min16_tier57",
        "LIVE_S06_g1_inst_pm_alert_trailing_dip",
    ),
    "P_CONFLUENCE_5": (
        "LIVE_S05_m20_fade_fav_disloc030_skewed",
        "LIVE_S03_g1_inst_trailing_min16_elev67",
        "LIVE_S06_g1_inst_pm_alert_trailing_dip",
        "LIVE_S07_g1_p10_unlucky_fav_dom_trailing",
        "LIVE_S08_red_card_first_adv_trailing",
    ),
}

DEFAULT_PORTFOLIO_CONFLUENCE_PRIORITY: Tuple[str, ...] = (
    "LIVE_M07_g1_inst_pm_alert_trailing_tier57",
    "LIVE_M06_g1_inst_pm_alert_trailing_wk",
    "LIVE_S06_g1_inst_pm_alert_trailing_dip",
    "LIVE_M01_g1_inst_trailing_min16_elev67_nonq",
    "LIVE_M02_g1_inst_fade_disloc030_min16_trail_t57",
    "LIVE_S03_g1_inst_trailing_min16_elev67",
    "LIVE_S02_g1_inst_trailing_min16_tier57",
    "LIVE_S04_g1_inst_fav_trailing_min16",
    "LIVE_S01_g1_inst_trailing_min16",
    "LIVE_S07_g1_p10_unlucky_fav_dom_trailing",
    "LIVE_S08_red_card_first_adv_trailing",
    "LIVE_M04_m20_fade_sdi045_disloc025_nonq_skew",
    "LIVE_M05_m20_dog_disloc025_sdi035_nonq",
    "LIVE_M03_m20_fade_disloc030_dog_skew_t57",
    "LIVE_S05_m20_fade_fav_disloc030_skewed",
    "LIVE_S09_ht_fade_extreme_sdi050",
    "LIVE_S10_m50_fav_drawing_goals",
    "LIVE_E02_g2_p10_follow_rom_giving_drop",
    "LIVE_E03_g1_p10_follow_rec_011_013",
    "LIVE_E04_ht_m50_follow_rom_rec_012_015",
    "LIVE_E05_m10_m20_fade_giving_gt013",
    "LIVE_E01_m1_m20_fade_giving_drop",
)


def _build_strategy_spec(
    strategy_id: str,
    short_id: str,
    checkpoint: str,
    signal_class: str,
    quant_signal_class: str,
    execution_latency_tier: str,
    description: str,
    *,
    overfit_risk_warning: bool = False,
    data_snooping_warning: bool = False,
    double_cliff_warning: bool = False,
    line_shift_sensitive_warning: bool = False,
    low_sample_warning: bool = False,
    prematch_alert_dependency: bool = False,
    non_quarter_effwr_bias_note: bool = False,
    lbdo_fragile_warning: bool = False,
    standalone_edge_unconfirmed: bool = False,
    nested_parent_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build an immutable canonical strategy specification with hard-locked QA guardrails."""
    if signal_class not in VALID_LIVE_SIGNAL_CLASSES:
        raise ValueError(f"Unsupported live signal_class: {signal_class!r}")
    if execution_latency_tier not in VALID_EXECUTION_LATENCY_TIERS:
        raise ValueError(f"Unsupported execution_latency_tier: {execution_latency_tier!r}")

    # Enforce QA Hard-Locks (`03_validasi_qa.md` §11.6.B Mandat 3)
    if signal_class == LIVE_SIGNAL_CLASS_EXPLORATORY_GRID:
        overfit_risk_warning = True
    elif signal_class == LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED:
        overfit_risk_warning = True
        data_snooping_warning = True

    if short_id in ("LIVE_E03", "LIVE_E04"):
        double_cliff_warning = True
    if short_id == "LIVE_S02":
        line_shift_sensitive_warning = True
    if short_id in ("LIVE_S06", "LIVE_S08", "LIVE_M04", "LIVE_M06", "LIVE_M07"):
        low_sample_warning = True
    if short_id in ("LIVE_S06", "LIVE_M06", "LIVE_M07"):
        prematch_alert_dependency = True

    warnings: List[str] = []
    if data_snooping_warning:
        warnings.append(LIVE_DATA_SNOOPING_WARNING_NOTE)
    if double_cliff_warning:
        warnings.append(LIVE_DOUBLE_CLIFF_WARNING_NOTE)
    if line_shift_sensitive_warning:
        warnings.append(LIVE_LINE_SHIFT_SENSITIVE_NOTE)
    if low_sample_warning:
        warnings.append(LIVE_LOW_SAMPLE_WARNING_NOTE)
    if non_quarter_effwr_bias_note:
        warnings.append(LIVE_NON_QUARTER_EFFWR_BIAS_NOTE)
    if lbdo_fragile_warning:
        warnings.append(LIVE_LBDO_FRAGILE_WARNING_NOTE)

    return {
        "strategy_id": strategy_id,
        "short_id": short_id,
        "checkpoint": checkpoint,
        "signal_class": signal_class,
        "quant_signal_class": quant_signal_class,
        "execution_latency_tier": execution_latency_tier,
        "execution_profile": execution_latency_tier,
        "description": description,
        "overfit_risk_warning": overfit_risk_warning,
        "data_snooping_warning": data_snooping_warning,
        "double_cliff_warning": double_cliff_warning,
        "line_shift_sensitive_warning": line_shift_sensitive_warning,
        "low_sample_warning": low_sample_warning,
        "prematch_alert_dependency": prematch_alert_dependency,
        "non_quarter_effwr_bias_note": non_quarter_effwr_bias_note,
        "lbdo_fragile_warning": lbdo_fragile_warning,
        "standalone_edge_unconfirmed": standalone_edge_unconfirmed,
        "nested_parent_id": nested_parent_id,
        "deployable_for_auto_staking": False,
        "warning_notes": tuple(warnings),
    }


LIVE_STRATEGY_SPECS: Tuple[Dict[str, Any], ...] = (
    _build_strategy_spec(
        "LIVE_S01_g1_inst_trailing_min16",
        "LIVE_S01",
        "GOAL_1_INSTANT",
        LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "Follow Trailing Team on GOAL_1_INSTANT (synced) when minute >= 16",
        line_shift_sensitive_warning=True,
        standalone_edge_unconfirmed=True,
    ),
    _build_strategy_spec(
        "LIVE_S02_g1_inst_trailing_min16_tier57",
        "LIVE_S02",
        "GOAL_1_INSTANT",
        LIVE_SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "Follow Trailing Team on GOAL_1_INSTANT (synced) when minute >= 16 & live_margin in (5%, 7%]",
        line_shift_sensitive_warning=True,
        nested_parent_id="LIVE_S01_g1_inst_trailing_min16",
    ),
    _build_strategy_spec(
        "LIVE_S03_g1_inst_trailing_min16_elev67",
        "LIVE_S03",
        "GOAL_1_INSTANT",
        LIVE_SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "Follow Trailing Team on GOAL_1_INSTANT (synced) when minute >= 16 & live_margin in (6%, 7%]",
        nested_parent_id="LIVE_S02_g1_inst_trailing_min16_tier57",
    ),
    _build_strategy_spec(
        "LIVE_S04_g1_inst_fav_trailing_min16",
        "LIVE_S04",
        "GOAL_1_INSTANT",
        LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "Follow Pre-Match Favorite Trailing 0-1 on GOAL_1_INSTANT (synced) when minute >= 16",
        line_shift_sensitive_warning=True,
        standalone_edge_unconfirmed=True,
        nested_parent_id="LIVE_S01_g1_inst_trailing_min16",
    ),
    _build_strategy_spec(
        "LIVE_S05_m20_fade_fav_disloc030_skewed",
        "LIVE_S05",
        "LIVE_M20",
        LIVE_SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_HUMAN_STABLE,
        "Fade Favorite Dislocation >= 0.30 at LIVE_M20 (bet Pre-Match Underdog) on pre_10m skewed market",
    ),
    _build_strategy_spec(
        "LIVE_S06_g1_inst_pm_alert_trailing_dip",
        "LIVE_S06",
        "GOAL_1_INSTANT",
        LIVE_SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "Buy the Dip: Follow Pre-Match Valid Alert Side when Trailing 0-1 at GOAL_1_INSTANT (synced)",
        low_sample_warning=True,
        prematch_alert_dependency=True,
    ),
    _build_strategy_spec(
        "LIVE_S07_g1_p10_unlucky_fav_dom_trailing",
        "LIVE_S07",
        "GOAL_1_PLUS_10",
        LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_HUMAN_STABLE,
        "Follow Unlucky Pre-Match Favorite Trailing 0-1 yet Dominating Live Stats at GOAL_1_PLUS_10",
        standalone_edge_unconfirmed=True,
    ),
    _build_strategy_spec(
        "LIVE_S08_red_card_first_adv_trailing",
        "LIVE_S08",
        "FIRST_RED_CARD",
        LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_LATENCY_MODERATE_EVENT,
        "Follow Trailing Team Receiving Numerical Advantage (Red Card Opponent) at First Detection",
        low_sample_warning=True,
        standalone_edge_unconfirmed=True,
    ),
    _build_strategy_spec(
        "LIVE_S09_ht_fade_extreme_sdi050",
        "LIVE_S09",
        "LIVE_HT",
        LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_HUMAN_STABLE,
        "Fade Extreme Raw TabloStats Dominance (|stats_dominance_index| >= 0.50) at LIVE_HT",
        line_shift_sensitive_warning=True,
        standalone_edge_unconfirmed=True,
    ),
    _build_strategy_spec(
        "LIVE_S10_m50_fav_drawing_goals",
        "LIVE_S10",
        "LIVE_M50",
        LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE,
        "STRUCTURAL_CANDIDATE",
        EXEC_TIER_HUMAN_STABLE,
        "Follow Pre-Match Favorite Drawing with Goals (1-1+) at LIVE_M50",
        line_shift_sensitive_warning=True,
        lbdo_fragile_warning=True,
        standalone_edge_unconfirmed=True,
    ),
    _build_strategy_spec(
        "LIVE_E01_m1_m20_fade_giving_drop",
        "LIVE_E01",
        "LIVE_M20",
        LIVE_SIGNAL_CLASS_EXPLORATORY_GRID,
        "EXPLORATORY_GRID_RANGE",
        EXEC_TIER_HUMAN_STABLE,
        "Fade early Favorite giving_drop on segment LIVE_M1->LIVE_M20 (same score, active anti-decay overreaction)",
        overfit_risk_warning=True,
    ),
    _build_strategy_spec(
        "LIVE_E02_g2_p10_follow_rom_giving_drop",
        "LIVE_E02",
        "GOAL_2_PLUS_10",
        LIVE_SIGNAL_CLASS_EXPLORATORY_GRID,
        "EXPLORATORY_GRID_RANGE",
        EXEC_TIER_HUMAN_STABLE,
        "Follow Rest-of-Match Favorite active drop (rom_giving_drop) on segment GOAL_2_INSTANT->+10",
        overfit_risk_warning=True,
    ),
    _build_strategy_spec(
        "LIVE_E03_g1_p10_follow_rec_011_013",
        "LIVE_E03",
        "GOAL_1_PLUS_10",
        LIVE_SIGNAL_CLASS_EXPLORATORY_GRID,
        "EXPLORATORY_GRID_RANGE",
        EXEC_TIER_HUMAN_STABLE,
        "Follow receiving_drop in fine-grid delta_drop (0.11, 0.13] on GOAL_1_INSTANT->+10 (Disc-frozen)",
        overfit_risk_warning=True,
        double_cliff_warning=True,
    ),
    _build_strategy_spec(
        "LIVE_E04_ht_m50_follow_rom_rec_012_015",
        "LIVE_E04",
        "LIVE_M50",
        LIVE_SIGNAL_CLASS_EXPLORATORY_GRID,
        "EXPLORATORY_GRID_RANGE",
        EXEC_TIER_HUMAN_STABLE,
        "Follow rom_receiving_drop in fine-grid delta_drop (0.12, 0.15] on LIVE_HT->LIVE_M50 (Disc-frozen)",
        overfit_risk_warning=True,
        double_cliff_warning=True,
    ),
    _build_strategy_spec(
        "LIVE_E05_m10_m20_fade_giving_gt013",
        "LIVE_E05",
        "LIVE_M20",
        LIVE_SIGNAL_CLASS_EXPLORATORY_GRID,
        "EXPLORATORY_GRID_RANGE",
        EXEC_TIER_HUMAN_STABLE,
        "Fade giving_drop with delta_drop > 0.13 on LIVE_M10->LIVE_M20 (Disc-frozen)",
        overfit_risk_warning=True,
        low_sample_warning=True,
    ),
    _build_strategy_spec(
        "LIVE_M01_g1_inst_trailing_min16_elev67_nonq",
        "LIVE_M01",
        "GOAL_1_INSTANT",
        LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        "EXPLORATORY_DATA_MINED",
        EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "Follow Trailing on GOAL_1_INSTANT (min>=16 + elevated_6_7 + non-quarter line [std/syn0.5])",
        overfit_risk_warning=True,
        data_snooping_warning=True,
        non_quarter_effwr_bias_note=True,
        nested_parent_id="LIVE_S03_g1_inst_trailing_min16_elev67",
    ),
    _build_strategy_spec(
        "LIVE_M02_g1_inst_fade_disloc030_min16_trail_t57",
        "LIVE_M02",
        "GOAL_1_INSTANT",
        LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        "EXPLORATORY_DATA_MINED",
        EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "Fade Dislocation >= 0.30 on GOAL_1_INSTANT (min>=16 + pick_trailing + live_margin 5-7%)",
        overfit_risk_warning=True,
        data_snooping_warning=True,
        nested_parent_id="LIVE_S02_g1_inst_trailing_min16_tier57",
    ),
    _build_strategy_spec(
        "LIVE_M03_m20_fade_disloc030_dog_skew_t57",
        "LIVE_M03",
        "LIVE_M20",
        LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        "EXPLORATORY_DATA_MINED",
        EXEC_TIER_HUMAN_STABLE,
        "Fade Favorite Dislocation >= 0.30 at LIVE_M20 (pick_is_pm_dog + pre10_skewed + live_margin 5-7%)",
        overfit_risk_warning=True,
        data_snooping_warning=True,
        nested_parent_id="LIVE_S05_m20_fade_fav_disloc030_skewed",
    ),
    _build_strategy_spec(
        "LIVE_M04_m20_fade_sdi045_disloc025_nonq_skew",
        "LIVE_M04",
        "LIVE_M20",
        LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        "EXPLORATORY_DATA_MINED",
        EXEC_TIER_HUMAN_STABLE,
        "Fade Double Overreaction at LIVE_M20 (|sdi|>=0.45 + disloc>=0.25 + non-quarter line + pre10_skewed)",
        overfit_risk_warning=True,
        data_snooping_warning=True,
        non_quarter_effwr_bias_note=True,
        low_sample_warning=True,
        nested_parent_id="LIVE_S05_m20_fade_fav_disloc030_skewed",
    ),
    _build_strategy_spec(
        "LIVE_M05_m20_dog_disloc025_sdi035_nonq",
        "LIVE_M05",
        "LIVE_M20",
        LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        "EXPLORATORY_DATA_MINED",
        EXEC_TIER_HUMAN_STABLE,
        "Follow Pre-Match Underdog at LIVE_M20 fading Fav pressure (disloc>=0.25 + sdi_against>=0.35 + non-quarter)",
        overfit_risk_warning=True,
        data_snooping_warning=True,
        non_quarter_effwr_bias_note=True,
        nested_parent_id="LIVE_S05_m20_fade_fav_disloc030_skewed",
    ),
    _build_strategy_spec(
        "LIVE_M06_g1_inst_pm_alert_trailing_wk",
        "LIVE_M06",
        "GOAL_1_INSTANT",
        LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        "EXPLORATORY_DATA_MINED",
        EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "Buy the Dip Sniper: Pre-Match Valid Alert Trailing 0-1 at GOAL_1_INSTANT on Weekend WIB",
        overfit_risk_warning=True,
        data_snooping_warning=True,
        prematch_alert_dependency=True,
        low_sample_warning=True,
        nested_parent_id="LIVE_S06_g1_inst_pm_alert_trailing_dip",
    ),
    _build_strategy_spec(
        "LIVE_M07_g1_inst_pm_alert_trailing_tier57",
        "LIVE_M07",
        "GOAL_1_INSTANT",
        LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        "EXPLORATORY_DATA_MINED",
        EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "Buy the Dip Sniper (Tier B): Pre-Match Valid Alert Trailing 0-1 at GOAL_1_INSTANT (live_margin 5-7%)",
        overfit_risk_warning=True,
        data_snooping_warning=True,
        prematch_alert_dependency=True,
        low_sample_warning=True,
        nested_parent_id="LIVE_S06_g1_inst_pm_alert_trailing_dip",
    ),
)

LIVE_ANTI_SIGNAL_SPECS: Tuple[Dict[str, Any], ...] = (
    {
        "anti_signal_id": "ANTI_L1_g1_inst_follow_leading_min16",
        "short_id": "ANTI_L1",
        "checkpoint": "GOAL_1_INSTANT",
        "signal_class": LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL,
        "execution_latency_tier": EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "execution_profile": EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "guardrail_active": True,
        "avoidance_mandatory": True,
        "description": "AVOID: Blind Follow Leading Team right after Goal 1 when minute >= 16",
    },
    {
        "anti_signal_id": "ANTI_L2_m1_m20_follow_giving_drop",
        "short_id": "ANTI_L2",
        "checkpoint": "LIVE_M20",
        "signal_class": LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL,
        "execution_latency_tier": EXEC_TIER_HUMAN_STABLE,
        "execution_profile": EXEC_TIER_HUMAN_STABLE,
        "guardrail_active": True,
        "avoidance_mandatory": True,
        "description": "AVOID: Blind Follow Favorite giving_drop on LIVE_M1->LIVE_M20 (anti-decay overreaction)",
    },
    {
        "anti_signal_id": "ANTI_L3_ht_follow_extreme_sdi050",
        "short_id": "ANTI_L3",
        "checkpoint": "LIVE_HT",
        "signal_class": LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL,
        "execution_latency_tier": EXEC_TIER_HUMAN_STABLE,
        "execution_profile": EXEC_TIER_HUMAN_STABLE,
        "guardrail_active": True,
        "avoidance_mandatory": True,
        "description": "AVOID: Blind Follow Extreme Raw TabloStats Dominance (|sdi| >= 0.50) at LIVE_HT",
    },
    {
        "anti_signal_id": "ANTI_L4_g1_inst_follow_fav_leading_late",
        "short_id": "ANTI_L4",
        "checkpoint": "GOAL_1_INSTANT",
        "signal_class": LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL,
        "execution_latency_tier": EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "execution_profile": EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
        "guardrail_active": True,
        "avoidance_mandatory": True,
        "description": "AVOID: Follow Pre-Match Favorite Leading (leading_role == 'prematch_fav') at GOAL_1_INSTANT when minute >= 31",
    },
)

_STRATEGY_BY_ID: Dict[str, Dict[str, Any]] = {s["strategy_id"]: s for s in LIVE_STRATEGY_SPECS}
_STRATEGY_SHORT_TO_FULL: Dict[str, str] = {s["short_id"]: s["strategy_id"] for s in LIVE_STRATEGY_SPECS}
_ANTI_BY_ID: Dict[str, Dict[str, Any]] = {a["anti_signal_id"]: a for a in LIVE_ANTI_SIGNAL_SPECS}
_ANTI_SHORT_TO_FULL: Dict[str, str] = {a["short_id"]: a["anti_signal_id"] for a in LIVE_ANTI_SIGNAL_SPECS}


# =============================================================================
# Offline Data Loader & Safe Null-Guarded Accessors
# =============================================================================


def load_live_dataset_from_json(path: Union[str, Path]) -> Dict[str, Any]:
    """
    Load the offline Live research dataset (`pipeline_state/dataset_live_full.json`)
    without making any Supabase or network calls.

    Raises:
        FileNotFoundError: If `path` does not exist.
        ValueError: If the JSON payload does not contain a valid `matches` list.
    """
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Live dataset JSON file not found: {file_path}")
    with file_path.open("r", encoding="utf-8") as fh:
        payload = json.load(fh)
    if not isinstance(payload, dict) or not isinstance(payload.get("matches"), list):
        raise ValueError(
            f"Invalid live dataset JSON schema in {file_path}: expected object with 'matches' list."
        )
    return {
        "schema_version": payload.get("schema_version"),
        "generated_at_utc": payload.get("generated_at_utc"),
        "source_pulled_at_utc": payload.get("source_pulled_at_utc"),
        "settlement_convention": payload.get("settlement_convention", LIVE_SETTLEMENT_CONVENTION),
        "metadata": payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
        "matches": payload["matches"],
    }


def _opposite_side(side: Optional[str]) -> Optional[str]:
    """Return the opposite match side ('away' for 'home', 'home' for 'away')."""
    if side == "home":
        return "away"
    if side == "away":
        return "home"
    return None


def _safe_float(value: Any) -> Optional[float]:
    """Convert value to finite float, returning None safely if missing or invalid."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _safe_int(value: Any) -> Optional[int]:
    """Convert value to int safely, returning None if missing or non-numeric."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def is_pure_post_v3_oos_match(match: Mapping[str, Any]) -> bool:
    """
    Return True iff the match kicks off strictly at or after the Pure Post-v3 OOS
    cutoff (`2026-11-29T16:30:00+07:00 WIB`, 0% overlap with Pre-Match v1..v3).
    """
    ts = match.get("kickoff_wib") or match.get("kickoff_ts")
    dt = _parse_iso_datetime(ts)
    if dt is None:
        return False
    return dt >= _PURE_POST_V3_CUT_DT


def resolve_match_live_split(match: Mapping[str, Any]) -> str:
    """Resolve canonical `'discovery'` vs `'holdout_oos'` split for a match."""
    raw = match.get("live_split")
    if raw in (LIVE_SPLIT_DISCOVERY, LIVE_SPLIT_HOLDOUT_OOS):
        return str(raw)
    dt = _parse_iso_datetime(match.get("kickoff_wib") or match.get("kickoff_ts"))
    if dt is not None and dt >= _LIVE_SPLIT_CUT_DT:
        return LIVE_SPLIT_HOLDOUT_OOS
    return LIVE_SPLIT_DISCOVERY


def get_safe_match_minute(
    match: Mapping[str, Any],
    checkpoint: Optional[Mapping[str, Any]],
    default: Optional[int] = None,
) -> Optional[int]:
    """
    Null-safe match minute extractor (`03_validasi_qa.md` §11.6.B Mandat 2).

    Fallback order:
      1. `checkpoint["match_minute"]` if present and integer-convertible.
      2. `match["first_goal_minute"]` if present and integer-convertible
         (prevents `TypeError` on real feed records such as `const_id = 396715177`
         in `GOAL_1_INSTANT` where `match_minute` is `None` while `first_goal_minute = 1`).
      3. Caller-supplied `default` (None by default).
    """
    if isinstance(checkpoint, Mapping):
        cp_min = _safe_int(checkpoint.get("match_minute"))
        if cp_min is not None:
            return cp_min
    fg_min = _safe_int(match.get("first_goal_minute"))
    if fg_min is not None:
        return fg_min
    return default


def is_checkpoint_score_synced(checkpoint: Optional[Mapping[str, Any]]) -> bool:
    """
    Return True strictly when `checkpoint['score_context']['is_score_synced_with_goal_tag'] is True`.
    Mandated for all `GOAL_*` checkpoints and `g1_*`/`g2_*` segments to exclude unsynced rows.
    """
    if not isinstance(checkpoint, Mapping):
        return False
    sc = checkpoint.get("score_context")
    if not isinstance(sc, Mapping):
        return False
    return sc.get("is_score_synced_with_goal_tag") is True


def is_non_quarter_line(line: float) -> bool:
    """
    Return True for integer (`.00`) and half-goal (`.50`) handicap lines,
    and False for quarter-goal lines (`.25`, `.75`).
    """
    val = _safe_float(line)
    if val is None:
        return False
    rem = abs(val) % 0.5
    return rem < 1e-6 or abs(rem - 0.5) < 1e-6


def classify_handicap_line_stratum(
    line: float,
    market_source: Optional[str] = None,
) -> str:
    """
    Classify an Asian Handicap line into the 4 mutually exclusive QA Audit #4 strata:
      - `'int_00_std_hdp'`
      - `'half_50_std_hdp'`
      - `'half_50_synthetic_0.5'`
      - `'quarter_25_75_asian_hdp'`
    """
    val = _safe_float(line)
    if val is None:
        raise ValueError(f"Handicap line must be finite float, got {line!r}")
    rem = abs(val) % 1.0
    if rem < 1e-6 or abs(rem - 1.0) < 1e-6:
        return "int_00_std_hdp"
    if abs(rem - 0.5) < 1e-6:
        if market_source == "synthetic_0.5":
            return "half_50_synthetic_0.5"
        return "half_50_std_hdp"
    return "quarter_25_75_asian_hdp"


def compute_live_rest_of_match_line(
    live_line_home: float,
    score_home: int,
    score_away: int,
) -> float:
    """
    Convert a Formula A (Full-Match Total Score AH) live handicap line to its
    exact Rest-of-Match implied handicap from Home perspective:
        `L_rem_home = L_live_home + (score_home - score_away)`.
    """
    return round(float(live_line_home) + float(int(score_home) - int(score_away)), 4)


def classify_segment_rom_movement_group(segment: Mapping[str, Any]) -> Optional[str]:
    """
    Classify a live segment's single-side drop relative to the Rest-of-Match
    favorite (`L_rem = ref_handicap_line + (score_h - score_a)`):
      - `'rom_giving_drop'`    : active repricing toward the RoM favorite (anti-decay)
      - `'rom_receiving_drop'` : drift toward the RoM underdog (time-decay / correction)
      - `'rom_dnb_home_drop'` / `'rom_dnb_away_drop'` : RoM line == 0.00
    """
    if not isinstance(segment, Mapping):
        return None
    mv = segment.get("movement_group")
    if mv not in ("giving_drop", "receiving_drop", "dnb_home_drop", "dnb_away_drop"):
        return None
    dropped_side = segment.get("dropped_side")
    if dropped_side not in ("home", "away"):
        return None
    ref_line = _safe_float(segment.get("ref_handicap_line"))
    score_str = segment.get("score_start")
    if ref_line is None or not isinstance(score_str, str) or "-" not in score_str:
        return None
    parts = score_str.split("-", 1)
    sh = _safe_int(parts[0])
    sa = _safe_int(parts[1])
    if sh is None or sa is None:
        return None
    rom_line = compute_live_rest_of_match_line(ref_line, sh, sa)
    if abs(rom_line) <= EPSILON:
        return f"rom_dnb_{dropped_side}_drop"
    rom_fav = "home" if rom_line < 0.0 else "away"
    return "rom_giving_drop" if dropped_side == rom_fav else "rom_receiving_drop"


def compute_live_segment_drop_vs_rise(
    segment: Mapping[str, Any],
    eps: float = 0.01,
) -> Dict[str, Any]:
    """
    Compute live segment drop-vs-rise asymmetry and harmonic vs margin-driven
    decomposition using `src.analysis.prematch_drop.compute_drop_vs_rise`
    (with iso-margin pole guard `ISO_MARGIN_DENOM_MIN = 1e-12` and IEEE-754
    `EPSILON = 1e-9` boundary tolerance).

    Allows all 4 live single-side drop groups (`giving_drop`, `receiving_drop`,
    `dnb_home_drop`, `dnb_away_drop`) while strictly isolating `both_drop`,
    `both_rose`, and `unchanged`.
    """
    dropped_side = segment.get("dropped_side")
    mv = segment.get("movement_group")
    seg_key = segment.get("segment_key")
    oh0 = _safe_float(segment.get("odds_home_start"))
    oh1 = _safe_float(segment.get("odds_home_end"))
    oa0 = _safe_float(segment.get("odds_away_start"))
    oa1 = _safe_float(segment.get("odds_away_end"))

    if dropped_side == "home":
        od0, od1, ou0, ou1 = oh0, oh1, oa0, oa1
    elif dropped_side == "away":
        od0, od1, ou0, ou1 = oa0, oa1, oh0, oh1
    else:
        od0 = od1 = ou0 = ou1 = None

    valid_live_single_drop = mv in ("giving_drop", "receiving_drop", "dnb_home_drop", "dnb_away_drop")
    res = compute_drop_vs_rise(
        odds_drop_start=od0,
        odds_drop_end=od1,
        odds_opp_start=ou0,
        odds_opp_end=ou1,
        movement_group=None if valid_live_single_drop else (mv if isinstance(mv, str) else "ineligible"),
        eps=eps,
        segment=seg_key if isinstance(seg_key, str) else None,
        dropped_side=dropped_side if isinstance(dropped_side, str) else None,
    )
    res["movement_group"] = mv if isinstance(mv, str) else None
    return res


def settle_live_asian_handicap_two_half_bet_split(
    predicted_side: str,
    line_at_trigger_home: float,
    final_score_home: int,
    final_score_away: int,
) -> str:
    """
    Independent Formula A settlement via explicit two-half-bet decomposition:
        `L_side = +L_home` (Home) or `-L_home` (Away),
        `L_1 = floor(2 * L_side) / 2`, `L_2 = ceil(2 * L_side) / 2`.
    Used for mathematical parity verification against `settle_asian_handicap_outcome`.
    """
    side = predicted_side.lower().strip()
    if side not in ("home", "away"):
        raise ValueError(f"predicted_side must be 'home' or 'away', got {predicted_side!r}")
    score_diff = (final_score_home - final_score_away) if side == "home" else (final_score_away - final_score_home)
    l_side = float(line_at_trigger_home) if side == "home" else -float(line_at_trigger_home)
    l1 = math.floor(2.0 * l_side + EPSILON) / 2.0
    l2 = math.ceil(2.0 * l_side - EPSILON) / 2.0

    def _sub_result(sub_line: float) -> int:
        d = score_diff + sub_line
        if d > EPSILON:
            return 1
        if d < -EPSILON:
            return -1
        return 0

    total = _sub_result(l1) + _sub_result(l2)
    mapping = {2: "win", 1: "half_win", 0: "push", -1: "half_lose", -2: "lose"}
    return mapping[total]


def settle_live_bet(
    match: Mapping[str, Any],
    checkpoint_tag: str,
    side: str,
    *,
    checkpoint: Optional[Mapping[str, Any]] = None,
    line_override: Optional[float] = None,
    odds_override: Optional[float] = None,
    prob_override: Optional[float] = None,
    market_source_override: Optional[str] = None,
    strategy_id: Optional[str] = None,
    extra: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Build a settled Live Asian Handicap bet record strictly under Formula A
    (`src.rules.base.settle_asian_handicap_outcome`) and flat 1.0-unit stake PnL.
    """
    if side not in ("home", "away"):
        raise ValueError(f"side must be 'home' or 'away', got {side!r}")

    checkpoints = match.get("checkpoints") if isinstance(match.get("checkpoints"), Mapping) else {}
    cp = checkpoint if checkpoint is not None else checkpoints.get(checkpoint_tag)
    if not isinstance(cp, Mapping):
        raise ValueError(f"Checkpoint {checkpoint_tag!r} missing for const_id={match.get('const_id')!r}")

    ml = cp.get("main_line") if isinstance(cp.get("main_line"), Mapping) else {}
    line = _safe_float(line_override if line_override is not None else ml.get("handicap_line"))
    if line is None:
        raise ValueError(f"Missing handicap_line at {checkpoint_tag!r} for const_id={match.get('const_id')!r}")

    if odds_override is not None:
        odds = _safe_float(odds_override)
    else:
        odds = _safe_float(ml.get("odds_home") if side == "home" else ml.get("odds_away"))
    if odds is None or odds <= 1.0:
        raise ValueError(f"Invalid odds={odds!r} at {checkpoint_tag!r} for const_id={match.get('const_id')!r}")

    if prob_override is not None:
        prob = _safe_float(prob_override)
    else:
        p_h = _safe_float(ml.get("prob_home_novig"))
        if p_h is None:
            oh = _safe_float(ml.get("odds_home"))
            oa = _safe_float(ml.get("odds_away"))
            if oh is not None and oa is not None and oh > 1.0 and oa > 1.0:
                p_h, _, _ = compute_novig_and_margin(oh, oa)
        prob = p_h if (p_h is not None and side == "home") else ((1.0 - p_h) if p_h is not None else 0.5)

    ft_h = _safe_int(match.get("final_score_home"))
    ft_a = _safe_int(match.get("final_score_away"))
    if ft_h is None or ft_a is None:
        raise ValueError(f"Missing Full-Time scores for const_id={match.get('const_id')!r}")

    # Mandatory Formula A settlement (`03_validasi_qa.md` §11.6.B Mandat 1)
    outcome = settle_asian_handicap_outcome(side, line, ft_h, ft_a)
    pnl = compute_flat_stake_pnl(outcome, odds)
    market_source = market_source_override if market_source_override is not None else ml.get("market_source")

    day_type = match.get("day_type")
    if day_type not in (DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
        ts = match.get("kickoff_wib") or match.get("kickoff_ts")
        if ts:
            day_type = classify_day_type_wib(ts)

    rec: Dict[str, Any] = {
        "const_id": match.get("const_id"),
        "league_name": match.get("league_name") or "Unknown",
        "kickoff_wib": match.get("kickoff_wib"),
        "kickoff_date_wib": match.get("kickoff_date_wib"),
        "day_type": day_type,
        "live_split": resolve_match_live_split(match),
        "is_pure_post_v3_oos": is_pure_post_v3_oos_match(match),
        "has_live_score_reversal_anomaly": bool(match.get("has_live_score_reversal_anomaly")),
        "checkpoint": checkpoint_tag,
        "captured_at": cp.get("captured_at") or "",
        "match_minute": get_safe_match_minute(match, cp),
        "live_margin_tier": cp.get("live_margin_tier"),
        "market_source": market_source,
        "line_stratum": classify_handicap_line_stratum(line, market_source if isinstance(market_source, str) else None),
        "is_non_quarter_line": is_non_quarter_line(line),
        "side": side,
        "line": line,
        "odds": odds,
        "prob_novig": float(prob) if prob is not None else 0.5,
        "final_score_home": ft_h,
        "final_score_away": ft_a,
        "outcome": outcome,
        "pnl": pnl,
        "settlement_convention": LIVE_SETTLEMENT_CONVENTION,
    }
    if strategy_id is not None:
        rec["strategy_id"] = strategy_id
    if extra:
        rec.update(extra)
    return rec


# =============================================================================
# Core Statistical Metrics, BH-FDR, Multi-Split Evaluator & Slippage Simulator
# =============================================================================


def compute_bh_fdr(p_values: Sequence[Optional[float]]) -> List[Optional[float]]:
    """
    Compute Benjamini-Hochberg False Discovery Rate adjusted q-values (`q_FDR`).
    Preserves input order and handles `None` entries safely.
    """
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(
        enumerate(p_values),
        key=lambda item: (1.0 if item[1] is None else float(item[1]), item[0]),
    )
    q_vals: List[Optional[float]] = [None] * m
    running_min = 1.0
    for rank_idx in range(m - 1, -1, -1):
        orig_idx, p = indexed[rank_idx]
        if p is None or not math.isfinite(float(p)):
            q_vals[orig_idx] = None
            continue
        rank = rank_idx + 1
        candidate = min(running_min, float(p) * float(m) / float(rank))
        running_min = candidate
        q_vals[orig_idx] = round(min(1.0, max(0.0, candidate)), 5)
    return q_vals


def evaluate_live_bets(
    bets: Sequence[Mapping[str, Any]],
    *,
    include_concentration: bool = False,
) -> Dict[str, Any]:
    """
    Compute canonical Live AH evaluation metrics (`03_validasi_qa.md` §11.6.B Mandat 1):
    side-by-side `eff_wr_pct`, unbiased `subbet_wr_pct`, `edge_subbet_vs_novig_pp`,
    `roi_pct`, `profit_units`, Wilson 95% CI, `brier_all`/`brier_dec`, `max_dd_units`,
    and optional league/calendar concentration (`league_hhi`, `leave_top2_out_roi_pct`,
    `lbdo_roi_pct`, `positive_days`).

    100% safe when `len(bets) == 0` or `n_non_push == 0` (zero division impossible).
    """
    n = len(bets)
    if n == 0:
        empty: Dict[str, Any] = {
            "n_total": 0,
            "n_non_push": 0,
            "w": 0,
            "hw": 0,
            "p": 0,
            "hl": 0,
            "l": 0,
            "eff_wins": 0.0,
            "eff_wr_pct": None,
            "eff_ci95_pct": [None, None],
            "subbet_wr_pct": None,
            "strict_wr_pct": None,
            "any_wr_pct": None,
            "profit_units": 0.0,
            "roi_pct": None,
            "avg_odds": None,
            "avg_prob_novig_pct": None,
            "edge_eff_vs_novig_pp": None,
            "edge_subbet_vs_novig_pp": None,
            "brier_all": None,
            "brier_dec": None,
            "z_vs_50": None,
            "p_vs_50": None,
            "p_one_sided_gt50": None,
            "max_dd_units": 0.0,
        }
        if include_concentration:
            empty.update(
                {
                    "n_unique_leagues": 0,
                    "league_hhi": None,
                    "top2_leagues": [],
                    "top2_profit_share_pct": None,
                    "leave_top2_out_n": 0,
                    "leave_top2_out_roi_pct": None,
                    "leave_top2_out_eff_wr_pct": None,
                    "positive_days": "0/0",
                    "lbdo_best_day_wib": None,
                    "lbdo_roi_pct": None,
                }
            )
        return empty

    w = hw = p = hl = l = 0
    brier_dec_num = 0.0
    brier_dec_wt = 0.0
    equity = 0.0
    peak = 0.0
    max_dd = 0.0

    for b in bets:
        outc = str(b["outcome"])
        if outc == "win":
            w += 1
        elif outc == "half_win":
            hw += 1
        elif outc == "push":
            p += 1
        elif outc == "half_lose":
            hl += 1
        else:
            l += 1

        pnl = float(b["pnl"])
        prob = float(b.get("prob_novig", 0.5))

        wt, tgt = DECIDED_AH_WEIGHT_AND_TARGET[outc]
        if wt > 0.0:
            brier_dec_wt += wt
            brier_dec_num += wt * ((prob - tgt) ** 2)

        equity += pnl
        if equity > peak:
            peak = equity
        dd = peak - equity
        if dd > max_dd:
            max_dd = dd

    profit = sum(float(b["pnl"]) for b in bets)
    odds_sum = sum(float(b["odds"]) for b in bets)
    prob_sum = sum(float(b.get("prob_novig", 0.5)) for b in bets)
    brier_all_sum = sum(
        (float(b.get("prob_novig", 0.5)) - CONTINUOUS_AH_OUTCOME_TARGET[str(b["outcome"])]) ** 2
        for b in bets
    )

    n_dec = w + hw + hl + l
    eff_wins = w + 0.5 * hw
    eff_wr = (eff_wins / float(n_dec) * 100.0) if n_dec > 0 else None
    sub_denom = w + 0.5 * hw + 0.5 * hl + l
    sub_wr = (eff_wins / sub_denom * 100.0) if sub_denom > 0.0 else None
    strict_wr = (float(w) / float(n_dec) * 100.0) if n_dec > 0 else None
    any_wr = (float(w + hw) / float(n_dec) * 100.0) if n_dec > 0 else None
    ci_low, ci_high = wilson_ci_95(eff_wins, n_dec)
    roi = profit / float(n) * 100.0
    avg_odds = odds_sum / float(n)
    avg_prob_pct = prob_sum / float(n) * 100.0
    edge_eff = (eff_wr - avg_prob_pct) if eff_wr is not None else None
    edge_sub = (sub_wr - avg_prob_pct) if sub_wr is not None else None
    brier_all = brier_all_sum / float(n)
    brier_dec = (brier_dec_num / brier_dec_wt) if brier_dec_wt > 0.0 else None

    if n_dec > 0:
        z_50 = (eff_wins / float(n_dec) - 0.5) / math.sqrt(0.25 / float(n_dec))
        z_50_rounded = round(z_50, 4)
        p_50 = math.erfc(abs(z_50) / math.sqrt(2.0))
        p_1s = 0.5 * math.erfc(z_50_rounded / math.sqrt(2.0))
    else:
        z_50 = z_50_rounded = p_50 = p_1s = None

    result: Dict[str, Any] = {
        "n_total": n,
        "n_non_push": n_dec,
        "w": w,
        "hw": hw,
        "p": p,
        "hl": hl,
        "l": l,
        "eff_wins": round(eff_wins, 2),
        "eff_wr_pct": round(eff_wr, 2) if eff_wr is not None else None,
        "eff_ci95_pct": [ci_low, ci_high],
        "subbet_wr_pct": round(sub_wr, 2) if sub_wr is not None else None,
        "strict_wr_pct": round(strict_wr, 2) if strict_wr is not None else None,
        "any_wr_pct": round(any_wr, 2) if any_wr is not None else None,
        "profit_units": round(profit, 4),
        "roi_pct": round(roi, 2),
        "avg_odds": round(avg_odds, 4),
        "avg_prob_novig_pct": round(avg_prob_pct, 2),
        "edge_eff_vs_novig_pp": round(edge_eff, 2) if edge_eff is not None else None,
        "edge_subbet_vs_novig_pp": round(edge_sub, 2) if edge_sub is not None else None,
        "brier_all": round(brier_all, 4),
        "brier_dec": round(brier_dec, 4) if brier_dec is not None else None,
        "z_vs_50": round(z_50, 4) if z_50 is not None else None,
        "p_vs_50": round(p_50, 4) if p_50 is not None else None,
        "p_one_sided_gt50": round(p_1s, 5) if p_1s is not None else None,
        "max_dd_units": round(max_dd, 4),
    }

    if include_concentration:
        lg_cnt: Counter[str] = Counter()
        lg_pnl: Dict[str, float] = defaultdict(float)
        day_pnl: Dict[str, float] = defaultdict(float)
        for b in bets:
            lg = str(b.get("league_name") or "Unknown")
            lg_cnt[lg] += 1
            lg_pnl[lg] += float(b["pnl"])
            day_key = str(b.get("kickoff_date_wib") or "unknown")
            day_pnl[day_key] += float(b["pnl"])

        hhi = sum((c / float(n)) ** 2 for c in lg_cnt.values())
        top2_items = sorted(lg_pnl.items(), key=lambda kv: (-kv[1], kv[0]))[:2]
        top2_names = {k for k, _ in top2_items}
        top2_profit = sum(v for _, v in top2_items)
        top2_share = (top2_profit / profit * 100.0) if profit > 0.0 else None

        l2o_bets = [b for b in bets if str(b.get("league_name") or "Unknown") not in top2_names]
        l2o_eval = evaluate_live_bets(l2o_bets, include_concentration=False)

        pos_days = sum(1 for v in day_pnl.values() if v > 0.0)
        best_day = max(day_pnl.items(), key=lambda kv: (kv[1], kv[0]))[0] if day_pnl else None
        lbdo_bets = [b for b in bets if str(b.get("kickoff_date_wib") or "unknown") != best_day] if best_day else []
        lbdo_roi = (
            round(sum(float(b["pnl"]) for b in lbdo_bets) / float(len(lbdo_bets)) * 100.0, 2)
            if lbdo_bets
            else None
        )

        result.update(
            {
                "n_unique_leagues": len(lg_cnt),
                "league_hhi": round(hhi, 4),
                "top2_leagues": [
                    {"league": lg, "n": lg_cnt[lg], "profit": round(v, 4)}
                    for lg, v in top2_items
                ],
                "top2_profit_share_pct": round(top2_share, 2) if top2_share is not None else None,
                "leave_top2_out_n": l2o_eval["n_total"],
                "leave_top2_out_roi_pct": l2o_eval["roi_pct"],
                "leave_top2_out_eff_wr_pct": l2o_eval["eff_wr_pct"],
                "positive_days": f"{pos_days}/{len(day_pnl)}",
                "lbdo_best_day_wib": best_day,
                "lbdo_roi_pct": lbdo_roi,
            }
        )

    return result


def evaluate_live_bets_across_splits(
    bets: Sequence[Mapping[str, Any]],
    *,
    include_pure_post_v3_oos: bool = True,
    exclude_score_reversal_anomaly: bool = False,
) -> Dict[str, Any]:
    """
    Evaluate a list of settled live bets across all canonical chronological and
    calendar splits: `overall`, `discovery`, `holdout_oos`, `pure_post_v3_oos`,
    `weekend`, `normal_day`, and `clean_no_anomaly`.
    """
    clean_bets = [b for b in bets if not b.get("has_live_score_reversal_anomaly")]
    active_bets = clean_bets if exclude_score_reversal_anomaly else list(bets)

    disc_bets = [b for b in active_bets if b.get("live_split") == LIVE_SPLIT_DISCOVERY]
    oos_bets = [b for b in active_bets if b.get("live_split") == LIVE_SPLIT_HOLDOUT_OOS]
    pure_bets = [b for b in active_bets if b.get("is_pure_post_v3_oos")]
    wk_bets = [b for b in active_bets if b.get("day_type") == DAY_TYPE_WEEKEND]
    nd_bets = [b for b in active_bets if b.get("day_type") == DAY_TYPE_NORMAL_DAY]

    overall_m = evaluate_live_bets(active_bets, include_concentration=True)
    disc_m = evaluate_live_bets(disc_bets, include_concentration=False)
    oos_m = evaluate_live_bets(oos_bets, include_concentration=False)
    wk_m = evaluate_live_bets(wk_bets, include_concentration=False)
    nd_m = evaluate_live_bets(nd_bets, include_concentration=False)
    clean_m = evaluate_live_bets(clean_bets, include_concentration=False)

    out: Dict[str, Any] = {
        "overall": overall_m,
        "discovery": disc_m,
        "holdout_oos": oos_m,
        "weekend": wk_m,
        "normal_day": nd_m,
        "clean_no_anomaly": clean_m,
        "oos_vs_disc_z": two_proportion_z_test(
            oos_m["eff_wins"], oos_m["n_non_push"], disc_m["eff_wins"], disc_m["n_non_push"]
        ),
        "nd_vs_wk_z": two_proportion_z_test(
            nd_m["eff_wins"], nd_m["n_non_push"], wk_m["eff_wins"], wk_m["n_non_push"]
        ),
    }
    if include_pure_post_v3_oos:
        out["pure_post_v3_oos"] = evaluate_live_bets(pure_bets, include_concentration=True)
    return out


def evaluate_live_bets_by_handicap_regime(
    bets: Sequence[Mapping[str, Any]],
    *,
    include_concentration: bool = False,
) -> Dict[str, Any]:
    """
    Partition settled live bets into two MECE picked-team handicap regimes
    (`le_plus_050` for `<= +0.50` vs `ge_plus_075` for `>= +0.75`), plus `+0.75`
    and `>= +1.00` diagnostic sub-buckets via `evaluate_live_bets()`.
    """
    le050: List[Mapping[str, Any]] = []
    ge075: List[Mapping[str, Any]] = []
    eq075: List[Mapping[str, Any]] = []
    ge100: List[Mapping[str, Any]] = []

    for bet in bets:
        if bet.get("picked_line") is not None:
            picked_line = round(float(bet["picked_line"]), 2)
        else:
            side = str(bet.get("side", bet.get("predicted_side", ""))).lower().strip()
            raw_line = bet.get("line", bet.get("line_at_trigger"))
            if raw_line is None or side not in ("home", "away"):
                raise ValueError("Live bet must provide 'picked_line' or valid ('line', 'side')")
            picked_line = round(float(raw_line) if side == "home" else -float(raw_line), 2)

        sub = classify_picked_handicap_sub_bucket(picked_line)
        if sub == HANDICAP_REGIME_LE_PLUS050:
            le050.append(bet)
        elif sub == "eq_plus_075":
            ge075.append(bet)
            eq075.append(bet)
        else:
            ge075.append(bet)
            ge100.append(bet)

    all_m = evaluate_live_bets(bets, include_concentration=include_concentration)
    le_m = evaluate_live_bets(le050, include_concentration=include_concentration)
    ge_m = evaluate_live_bets(ge075, include_concentration=include_concentration)
    eq075_m = evaluate_live_bets(eq075, include_concentration=False)
    ge100_m = evaluate_live_bets(ge100, include_concentration=False)

    mece_ok = (
        all_m["n_total"] == le_m["n_total"] + ge_m["n_total"]
        and all_m["n_non_push"] == le_m["n_non_push"] + ge_m["n_non_push"]
        and abs(float(all_m["profit_units"]) - (float(le_m["profit_units"]) + float(ge_m["profit_units"]))) <= 1e-3
    )
    z_cmp = (
        two_proportion_z_test(le_m["eff_wins"], le_m["n_non_push"], ge_m["eff_wins"], ge_m["n_non_push"])
        if le_m["n_non_push"] > 0 and ge_m["n_non_push"] > 0
        else None
    )

    return {
        "all": all_m,
        HANDICAP_REGIME_LE_PLUS050: le_m,
        HANDICAP_REGIME_GE_PLUS075: ge_m,
        "sub_buckets": {
            "eq_plus_075": eq075_m,
            "ge_plus_100": ge100_m,
        },
        "z_test_le050_vs_ge075": z_cmp,
        "mece_invariant_ok": mece_ok,
    }


def simulate_live_execution_slippage(
    bets: Sequence[Mapping[str, Any]],
    *,
    odds_slippage_grid: Sequence[float] = DEFAULT_LIVE_SLIPPAGE_GRID,
    include_quarter_line_penalty: bool = True,
    quarter_line_shift: float = 0.25,
) -> Dict[str, Any]:
    """
    Deterministic live execution slippage & line-shift resilience simulator
    (`03_validasi_qa.md` §11.3 & §11.6.B Mandat 4).

    Computes:
      - ROI (%) and profit (units) at every `delta_odds` in `odds_slippage_grid`
        (effective odds floored at `1.01`).
      - Exact breakeven odds slippage `breakeven_odds_slippage = profit_0 / eff_wins`
        (both overall and on `holdout_oos` / `pure_post_v3_oos` when available).
      - Quarter-line penalty (`-0.25` goals against the bettor: Home line `-0.25`,
        Away line `+0.25` in Home perspective) strictly re-settled under Formula A.
    """
    def _eval_subset(sub_bets: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        n = len(sub_bets)
        if n == 0:
            return {
                "n_total": 0,
                "odds_slippage_roi_pct": {f"-{d:.2f}": None for d in odds_slippage_grid},
                "odds_slippage_profit_units": {f"-{d:.2f}": 0.0 for d in odds_slippage_grid},
                "breakeven_odds_slippage": None,
                "quarter_line_penalty": None,
            }

        roi_by_slip: Dict[str, Optional[float]] = {}
        pnl_by_slip: Dict[str, float] = {}
        for d in odds_slippage_grid:
            delta = float(d)
            if not math.isfinite(delta) or delta < 0.0:
                raise ValueError(f"Slippage delta must be finite and >= 0, got {d!r}")
            total_p = 0.0
            for b in sub_bets:
                eff_odds = max(1.01, float(b["odds"]) - delta)
                total_p += compute_flat_stake_pnl(str(b["outcome"]), eff_odds)
            key = f"-{delta:.2f}"
            pnl_by_slip[key] = round(total_p, 4)
            roi_by_slip[key] = round(total_p / float(n) * 100.0, 2)

        base_profit = sum(float(b["pnl"]) for b in sub_bets)
        eff_wins = sum(
            1.0 if b["outcome"] == "win" else (0.5 if b["outcome"] == "half_win" else 0.0)
            for b in sub_bets
        )
        be_slip = round(base_profit / eff_wins, 4) if eff_wins > 0.0 else None

        q_pen: Optional[Dict[str, Any]] = None
        if include_quarter_line_penalty:
            shift = abs(float(quarter_line_shift))
            pen_bets: List[Dict[str, Any]] = []
            for b in sub_bets:
                side = str(b["side"])
                old_line = float(b["line"])
                # Worse handicap for the bettor by `shift` goals in Home perspective:
                # Home bettor loses `shift` (line - shift); Away bettor loses `shift` (line + shift).
                pen_line = old_line - shift if side == "home" else old_line + shift
                outc = settle_asian_handicap_outcome(
                    side, pen_line, int(b["final_score_home"]), int(b["final_score_away"])
                )
                odds = float(b["odds"])
                pen_bets.append(
                    {
                        "outcome": outc,
                        "pnl": compute_flat_stake_pnl(outc, odds),
                        "odds": odds,
                        "prob_novig": float(b.get("prob_novig", 0.5)),
                    }
                )
            pen_eval = evaluate_live_bets(pen_bets, include_concentration=False)
            q_pen = {
                "line_shift_goals": -shift,
                "n_total": pen_eval["n_total"],
                "n_non_push": pen_eval["n_non_push"],
                "eff_wr_pct": pen_eval["eff_wr_pct"],
                "subbet_wr_pct": pen_eval["subbet_wr_pct"],
                "profit_units": pen_eval["profit_units"],
                "roi_pct": pen_eval["roi_pct"],
            }

        return {
            "n_total": n,
            "odds_slippage_roi_pct": roi_by_slip,
            "odds_slippage_profit_units": pnl_by_slip,
            "breakeven_odds_slippage": be_slip,
            "quarter_line_penalty": q_pen,
        }

    overall_res = _eval_subset(bets)
    oos_bets = [b for b in bets if b.get("live_split") == LIVE_SPLIT_HOLDOUT_OOS]
    pure_bets = [b for b in bets if b.get("is_pure_post_v3_oos")]
    overall_res["holdout_oos"] = _eval_subset(oos_bets)
    overall_res["pure_post_v3_oos"] = _eval_subset(pure_bets)
    return overall_res


def analyze_non_quarter_forensic_breakdown(
    bets: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """
    Decompose a bet set into the 4 mutually exclusive QA Audit #4 handicap line
    strata (`int_00_std_hdp`, `half_50_std_hdp`, `half_50_synthetic_0.5`,
    `quarter_25_75_asian_hdp`) plus aggregate `non_quarter` vs `quarter` summaries
    and explicit `eff_minus_subbet_pp` diagnostic gap.
    """
    grouped: Dict[str, List[Mapping[str, Any]]] = {k: [] for k in LINE_STRATA_4WAY}
    for b in bets:
        st = b.get("line_stratum")
        if st not in grouped:
            st = classify_handicap_line_stratum(float(b["line"]), b.get("market_source"))
        grouped[str(st)].append(b)

    non_q_bets = (
        grouped["int_00_std_hdp"]
        + grouped["half_50_std_hdp"]
        + grouped["half_50_synthetic_0.5"]
    )
    q_bets = grouped["quarter_25_75_asian_hdp"]

    def _pack(sub: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        ev = evaluate_live_bets(sub, include_concentration=False)
        n = ev["n_total"]
        push_pct = round(ev["p"] / float(n) * 100.0, 2) if n > 0 else None
        eff_minus_sub = (
            round(ev["eff_wr_pct"] - ev["subbet_wr_pct"], 2)
            if ev["eff_wr_pct"] is not None and ev["subbet_wr_pct"] is not None
            else None
        )
        oos_ev = evaluate_live_bets(
            [b for b in sub if b.get("live_split") == LIVE_SPLIT_HOLDOUT_OOS],
            include_concentration=False,
        )
        ev["push_pct"] = push_pct
        ev["eff_minus_subbet_pp"] = eff_minus_sub
        ev["holdout_oos_roi_pct"] = oos_ev["roi_pct"]
        ev["holdout_oos_eff_wr_pct"] = oos_ev["eff_wr_pct"]
        return ev

    return {
        "note": LIVE_NON_QUARTER_EFFWR_BIAS_NOTE,
        "non_quarter_aggregate": _pack(non_q_bets),
        "quarter_aggregate": _pack(q_bets),
        "strata_4way": {k: _pack(grouped[k]) for k in LINE_STRATA_4WAY},
    }


# =============================================================================
# Master Live v1 (22 Strategies) & Avoidance Guardrails (4 Anti-Signals)
# =============================================================================


def resolve_live_strategy_id(strategy_id: str) -> str:
    """Resolve either full strategy ID or short alias (e.g. `'LIVE_S05'`) to canonical ID."""
    key = strategy_id.strip()
    if key in _STRATEGY_BY_ID:
        return key
    if key in _STRATEGY_SHORT_TO_FULL:
        return _STRATEGY_SHORT_TO_FULL[key]
    raise ValueError(f"Unknown Live Master v1 strategy_id: {strategy_id!r}")


def get_live_strategy_spec(strategy_id: str) -> Dict[str, Any]:
    """Return a shallow copy of the canonical strategy spec with hard-locked QA flags."""
    full_id = resolve_live_strategy_id(strategy_id)
    return dict(_STRATEGY_BY_ID[full_id])


def find_first_red_card_checkpoint(
    match: Mapping[str, Any],
) -> Optional[Tuple[str, Dict[str, Any]]]:
    """
    Find the earliest live checkpoint (chronologically sorted by
    `(captured_at, safe_match_minute, checkpoint_tag)`) where a red card produces
    a non-zero numerical advantage (`has_any_red_card == True` and `man_advantage_home != 0`).
    """
    checkpoints = match.get("checkpoints")
    if not isinstance(checkpoints, Mapping):
        return None
    candidates: List[Tuple[str, int, str, Dict[str, Any]]] = []
    for tag, cp in checkpoints.items():
        if not isinstance(cp, Mapping) or cp.get("phase") != "live":
            continue
        ls = cp.get("live_stats_features")
        if not isinstance(ls, Mapping):
            continue
        if ls.get("has_any_red_card") and (_safe_int(ls.get("man_advantage_home")) or 0) != 0:
            minute = get_safe_match_minute(match, cp, default=999)
            candidates.append((str(cp.get("captured_at") or ""), minute if minute is not None else 999, str(tag), dict(cp)))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return candidates[0][2], candidates[0][3]


def _settle_segment_bet(
    match: Mapping[str, Any],
    segment_key: str,
    side: str,
    *,
    strategy_id: Optional[str] = None,
    extra: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """Settle a live segment-based bet at `to_tag` using `ref_handicap_line` and end odds."""
    segs = match.get("live_segments") if isinstance(match.get("live_segments"), Mapping) else {}
    seg = segs.get(segment_key)
    if not isinstance(seg, Mapping):
        raise ValueError(f"Missing live_segments[{segment_key!r}] for const_id={match.get('const_id')!r}")
    to_tag = str(seg["to_tag"])
    line = _safe_float(seg.get("ref_handicap_line"))
    if line is None:
        raise ValueError(f"Missing ref_handicap_line in segment {segment_key!r}")
    if side == "home":
        odds = _safe_float(seg.get("odds_home_end"))
        prob = _safe_float(seg.get("prob_home_novig_end"))
    else:
        odds = _safe_float(seg.get("odds_away_end"))
        p_h = _safe_float(seg.get("prob_home_novig_end"))
        prob = (1.0 - p_h) if p_h is not None else None
    ms_end = seg.get("market_source_end")
    merged_extra = {"segment_key": segment_key}
    if extra:
        merged_extra.update(extra)
    return settle_live_bet(
        match,
        to_tag,
        side,
        line_override=line,
        odds_override=odds,
        prob_override=prob,
        market_source_override=ms_end if isinstance(ms_end, str) else None,
        strategy_id=strategy_id,
        extra=merged_extra,
    )


def _attach_spec_metadata(bet: Dict[str, Any], spec: Mapping[str, Any]) -> Dict[str, Any]:
    """Attach canonical QA tier, execution profile, and hard-locked warning flags to a bet."""
    bet["strategy_id"] = spec["strategy_id"]
    bet["short_id"] = spec["short_id"]
    bet["signal_class"] = spec["signal_class"]
    bet["execution_latency_tier"] = spec["execution_latency_tier"]
    bet["execution_profile"] = spec["execution_profile"]
    bet["overfit_risk_warning"] = spec["overfit_risk_warning"]
    bet["data_snooping_warning"] = spec["data_snooping_warning"]
    bet["double_cliff_warning"] = spec["double_cliff_warning"]
    bet["line_shift_sensitive_warning"] = spec["line_shift_sensitive_warning"]
    bet["low_sample_warning"] = spec["low_sample_warning"]
    bet["prematch_alert_dependency"] = spec["prematch_alert_dependency"]
    return bet


def evaluate_live_strategy_for_match(
    match: Mapping[str, Any],
    strategy_id: str,
) -> Optional[Dict[str, Any]]:
    """
    Evaluate a single Master Live v1 strategy predicate (`LIVE_S01`..`LIVE_M07`) on
    one match record, enforcing all null-guards, `is_score_synced_with_goal_tag`,
    and `EPSILON = 1e-9` boundary guards (`03_validasi_qa.md` §11.6.B Mandat 2 & 6).

    Returns a settled bet dict enriched with QA guardrail metadata if triggered,
    or `None` otherwise.
    """
    full_id = resolve_live_strategy_id(strategy_id)
    spec = _STRATEGY_BY_ID[full_id]
    cps = match.get("checkpoints") if isinstance(match.get("checkpoints"), Mapping) else {}
    pm = match.get("prematch_summary") if isinstance(match.get("prematch_summary"), Mapping) else {}
    segs = match.get("live_segments") if isinstance(match.get("live_segments"), Mapping) else {}

    pm_skew = pm.get("pre_10m_main_balance_label") == "skewed"
    pm_fav = pm.get("prematch_favorite_side") if pm.get("prematch_favorite_side") in ("home", "away") else None
    pm_dog = _opposite_side(pm_fav)

    # --- GOAL_1_INSTANT Strategies: S01, S02, S03, S04, S06, M01, M02, M06, M07 ---
    if full_id in (
        "LIVE_S01_g1_inst_trailing_min16",
        "LIVE_S02_g1_inst_trailing_min16_tier57",
        "LIVE_S03_g1_inst_trailing_min16_elev67",
        "LIVE_S04_g1_inst_fav_trailing_min16",
        "LIVE_S06_g1_inst_pm_alert_trailing_dip",
        "LIVE_M01_g1_inst_trailing_min16_elev67_nonq",
        "LIVE_M02_g1_inst_fade_disloc030_min16_trail_t57",
        "LIVE_M06_g1_inst_pm_alert_trailing_wk",
        "LIVE_M07_g1_inst_pm_alert_trailing_tier57",
    ):
        cp = cps.get("GOAL_1_INSTANT")
        if not isinstance(cp, Mapping) or not is_checkpoint_score_synced(cp):
            return None
        sc = cp.get("score_context") if isinstance(cp.get("score_context"), Mapping) else {}
        ml = cp.get("main_line") if isinstance(cp.get("main_line"), Mapping) else {}
        lead = sc.get("leading_side")
        trail = _opposite_side(lead if isinstance(lead, str) else None)
        if trail is None:
            return None
        minute = get_safe_match_minute(match, cp)
        tier = cp.get("live_margin_tier")
        line = _safe_float(ml.get("handicap_line"))

        if full_id == "LIVE_S01_g1_inst_trailing_min16":
            if minute is not None and minute >= 16:
                return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_INSTANT", trail), spec)
            return None

        if full_id == "LIVE_S02_g1_inst_trailing_min16_tier57":
            if minute is not None and minute >= 16 and tier in ("std_live_5_6", "elevated_6_7"):
                return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_INSTANT", trail), spec)
            return None

        if full_id == "LIVE_S03_g1_inst_trailing_min16_elev67":
            if minute is not None and minute >= 16 and tier == "elevated_6_7":
                return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_INSTANT", trail), spec)
            return None

        if full_id == "LIVE_S04_g1_inst_fav_trailing_min16":
            if minute is not None and minute >= 16 and sc.get("match_state_role") == "Fav_Trailing_-1":
                return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_INSTANT", trail), spec)
            return None

        if full_id == "LIVE_M01_g1_inst_trailing_min16_elev67_nonq":
            if minute is not None and minute >= 16 and tier == "elevated_6_7" and line is not None and is_non_quarter_line(line):
                return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_INSTANT", trail), spec)
            return None

        if full_id == "LIVE_M02_g1_inst_fade_disloc030_min16_trail_t57":
            dis = _safe_float(sc.get("line_dislocation_home"))
            if (
                minute is not None
                and minute >= 16
                and tier in ("std_live_5_6", "elevated_6_7")
                and dis is not None
                and abs(dis) >= 0.30 - EPSILON
            ):
                fade_side = "away" if dis < 0.0 else "home"
                if fade_side == trail:
                    return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_INSTANT", fade_side), spec)
            return None

        # Pre-Match Alert Buy-the-Dip Family: S06, M06, M07
        alert_dec = pm.get("alert_decision")
        alert_side = pm.get("alert_predicted_side")
        if alert_dec not in ("SINGLE_SIGNAL", "SAME_SIDE_CONFLUENCE") or alert_side != trail:
            return None
        if full_id == "LIVE_S06_g1_inst_pm_alert_trailing_dip":
            return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_INSTANT", alert_side), spec)
        if full_id == "LIVE_M06_g1_inst_pm_alert_trailing_wk":
            if match.get("day_type") == DAY_TYPE_WEEKEND:
                return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_INSTANT", alert_side), spec)
            return None
        if full_id == "LIVE_M07_g1_inst_pm_alert_trailing_tier57":
            if tier in ("std_live_5_6", "elevated_6_7"):
                return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_INSTANT", alert_side), spec)
            return None
        return None

    # --- LIVE_M20 Checkpoint Strategies: S05, M03, M04, M05 ---
    if full_id in (
        "LIVE_S05_m20_fade_fav_disloc030_skewed",
        "LIVE_M03_m20_fade_disloc030_dog_skew_t57",
        "LIVE_M04_m20_fade_sdi045_disloc025_nonq_skew",
        "LIVE_M05_m20_dog_disloc025_sdi035_nonq",
    ):
        cp = cps.get("LIVE_M20")
        if not isinstance(cp, Mapping):
            return None
        sc = cp.get("score_context") if isinstance(cp.get("score_context"), Mapping) else {}
        ls = cp.get("live_stats_features") if isinstance(cp.get("live_stats_features"), Mapping) else {}
        ml = cp.get("main_line") if isinstance(cp.get("main_line"), Mapping) else {}
        dis = _safe_float(sc.get("line_dislocation_home"))
        sdi = _safe_float(ls.get("stats_dominance_index_home"))
        tier = cp.get("live_margin_tier")
        line = _safe_float(ml.get("handicap_line"))

        if full_id == "LIVE_S05_m20_fade_fav_disloc030_skewed":
            if dis is not None and abs(dis) >= 0.30 - EPSILON and pm_dog is not None and pm_skew:
                fade_side = "away" if dis < 0.0 else "home"
                if fade_side == pm_dog:
                    return _attach_spec_metadata(settle_live_bet(match, "LIVE_M20", fade_side), spec)
            return None

        if full_id == "LIVE_M03_m20_fade_disloc030_dog_skew_t57":
            if (
                dis is not None
                and abs(dis) >= 0.30 - EPSILON
                and pm_dog is not None
                and pm_skew
                and tier in ("std_live_5_6", "elevated_6_7")
            ):
                fade_side = "away" if dis < 0.0 else "home"
                if fade_side == pm_dog:
                    return _attach_spec_metadata(settle_live_bet(match, "LIVE_M20", fade_side), spec)
            return None

        if full_id == "LIVE_M04_m20_fade_sdi045_disloc025_nonq_skew":
            if (
                dis is not None
                and sdi is not None
                and line is not None
                and abs(sdi) >= 0.45 - EPSILON
                and abs(dis) >= 0.25 - EPSILON
                and is_non_quarter_line(line)
                and pm_skew
            ):
                fade_sdi = "away" if sdi > 0.0 else "home"
                fade_dis = "away" if dis < 0.0 else "home"
                if fade_sdi == fade_dis:
                    return _attach_spec_metadata(settle_live_bet(match, "LIVE_M20", fade_sdi), spec)
            return None

        if full_id == "LIVE_M05_m20_dog_disloc025_sdi035_nonq":
            if (
                pm_dog is not None
                and dis is not None
                and sdi is not None
                and line is not None
                and is_non_quarter_line(line)
                and abs(dis) >= 0.25 - EPSILON
            ):
                fade_dis = "away" if dis < 0.0 else "home"
                sdi_against = sdi if pm_dog == "away" else -sdi
                if fade_dis == pm_dog and sdi_against >= 0.35 - EPSILON:
                    return _attach_spec_metadata(settle_live_bet(match, "LIVE_M20", pm_dog), spec)
            return None

    # --- GOAL_1_PLUS_10: LIVE_S07 ---
    if full_id == "LIVE_S07_g1_p10_unlucky_fav_dom_trailing":
        cp = cps.get("GOAL_1_PLUS_10")
        if not isinstance(cp, Mapping) or not is_checkpoint_score_synced(cp):
            return None
        sc = cp.get("score_context") if isinstance(cp.get("score_context"), Mapping) else {}
        ls = cp.get("live_stats_features") if isinstance(cp.get("live_stats_features"), Mapping) else {}
        if sc.get("match_state_role") != "Fav_Trailing_-1" or pm_fav is None:
            return None
        st = ls.get("stats_vs_score_state")
        if (pm_fav == "home" and st == "away_leads_but_home_dominates") or (
            pm_fav == "away" and st == "home_leads_but_away_dominates"
        ):
            return _attach_spec_metadata(settle_live_bet(match, "GOAL_1_PLUS_10", pm_fav), spec)
        return None

    # --- FIRST_RED_CARD: LIVE_S08 ---
    if full_id == "LIVE_S08_red_card_first_adv_trailing":
        rc = find_first_red_card_checkpoint(match)
        if rc is None:
            return None
        rc_tag, rc_cp = rc
        sc = rc_cp.get("score_context") if isinstance(rc_cp.get("score_context"), Mapping) else {}
        ls = rc_cp.get("live_stats_features") if isinstance(rc_cp.get("live_stats_features"), Mapping) else {}
        adv = _safe_int(ls.get("man_advantage_home")) or 0
        if adv == 0:
            return None
        adv_side = "home" if adv > 0 else "away"
        lead = sc.get("leading_side")
        trail = _opposite_side(lead if isinstance(lead, str) else None)
        if trail == adv_side:
            return _attach_spec_metadata(
                settle_live_bet(match, rc_tag, adv_side, checkpoint=rc_cp), spec
            )
        return None

    # --- LIVE_HT: LIVE_S09 ---
    if full_id == "LIVE_S09_ht_fade_extreme_sdi050":
        cp = cps.get("LIVE_HT")
        if not isinstance(cp, Mapping):
            return None
        ls = cp.get("live_stats_features") if isinstance(cp.get("live_stats_features"), Mapping) else {}
        sdi = _safe_float(ls.get("stats_dominance_index_home"))
        if sdi is not None and abs(sdi) >= 0.50 - EPSILON:
            fade_side = "away" if sdi > 0.0 else "home"
            return _attach_spec_metadata(settle_live_bet(match, "LIVE_HT", fade_side), spec)
        return None

    # --- LIVE_M50: LIVE_S10 ---
    if full_id == "LIVE_S10_m50_fav_drawing_goals":
        cp = cps.get("LIVE_M50")
        if not isinstance(cp, Mapping) or pm_fav is None:
            return None
        sc = cp.get("score_context") if isinstance(cp.get("score_context"), Mapping) else {}
        if sc.get("match_state_role") == "Fav_Drawing_Goals":
            return _attach_spec_metadata(settle_live_bet(match, "LIVE_M50", pm_fav), spec)
        return None

    # --- Segment Exploratory Grid Strategies: LIVE_E01..E05 ---
    if full_id == "LIVE_E01_m1_m20_fade_giving_drop":
        seg = segs.get("m1_to_m20")
        if (
            isinstance(seg, Mapping)
            and seg.get("is_comparable") is True
            and seg.get("score_unchanged") is True
            and seg.get("movement_group") == "giving_drop"
        ):
            fade_side = _opposite_side(seg.get("dropped_side"))
            if fade_side is not None:
                return _attach_spec_metadata(_settle_segment_bet(match, "m1_to_m20", fade_side), spec)
        return None

    if full_id == "LIVE_E02_g2_p10_follow_rom_giving_drop":
        seg = segs.get("g2_inst_to_p10")
        if (
            isinstance(seg, Mapping)
            and seg.get("is_comparable") is True
            and seg.get("score_unchanged") is True
            and is_checkpoint_score_synced(cps.get("GOAL_2_INSTANT"))
            and classify_segment_rom_movement_group(seg) == "rom_giving_drop"
        ):
            ds = seg.get("dropped_side")
            if ds in ("home", "away"):
                return _attach_spec_metadata(_settle_segment_bet(match, "g2_inst_to_p10", ds), spec)
        return None

    if full_id == "LIVE_E03_g1_p10_follow_rec_011_013":
        seg = segs.get("g1_inst_to_p10")
        if (
            isinstance(seg, Mapping)
            and seg.get("is_comparable") is True
            and seg.get("score_unchanged") is True
            and is_checkpoint_score_synced(cps.get("GOAL_1_INSTANT"))
            and seg.get("movement_group") == "receiving_drop"
        ):
            dd = _safe_float(seg.get("delta_drop"))
            ds = seg.get("dropped_side")
            if dd is not None and (0.11 + EPSILON) < dd <= (0.13 + EPSILON) and ds in ("home", "away"):
                return _attach_spec_metadata(_settle_segment_bet(match, "g1_inst_to_p10", ds), spec)
        return None

    if full_id == "LIVE_E04_ht_m50_follow_rom_rec_012_015":
        seg = segs.get("ht_to_m50")
        if (
            isinstance(seg, Mapping)
            and seg.get("is_comparable") is True
            and seg.get("score_unchanged") is True
            and classify_segment_rom_movement_group(seg) == "rom_receiving_drop"
        ):
            dd = _safe_float(seg.get("delta_drop"))
            ds = seg.get("dropped_side")
            if dd is not None and (0.12 + EPSILON) < dd <= (0.15 + EPSILON) and ds in ("home", "away"):
                return _attach_spec_metadata(_settle_segment_bet(match, "ht_to_m50", ds), spec)
        return None

    if full_id == "LIVE_E05_m10_m20_fade_giving_gt013":
        seg = segs.get("m10_to_m20")
        if (
            isinstance(seg, Mapping)
            and seg.get("is_comparable") is True
            and seg.get("score_unchanged") is True
            and seg.get("movement_group") == "giving_drop"
        ):
            dd = _safe_float(seg.get("delta_drop"))
            fade_side = _opposite_side(seg.get("dropped_side"))
            if dd is not None and dd > (0.13 + EPSILON) and fade_side is not None:
                return _attach_spec_metadata(_settle_segment_bet(match, "m10_to_m20", fade_side), spec)
        return None

    return None


def evaluate_live_avoidance_guardrails(
    match: Mapping[str, Any],
) -> List[Dict[str, Any]]:
    """
    Evaluate all 4 QA-confirmed mandatory live avoidance guardrails (`ANTI_L1`–`ANTI_L4`)
    for a single match (`03_validasi_qa.md` §11.6.B Mandat 8):

      - `ANTI_L1`: Follow Leading Team on `GOAL_1_INSTANT` (synced) when `minute >= 16`.
      - `ANTI_L2`: Follow `giving_drop` on `m1_to_m20` (same score, comparable).
      - `ANTI_L3`: Follow extreme raw `tabloStats` dominance (`|sdi| >= 0.50`) at `LIVE_HT`.
      - `ANTI_L4`: Follow `leading_role == 'prematch_fav'` on `GOAL_1_INSTANT` (synced)
        when `minute >= 31` (exact QA contract capturing `const_id = 396230446`, `N = 249`).

    Returns a list of active guardrail alert dicts (settled if FT scores exist).
    """
    alerts: List[Dict[str, Any]] = []
    cps = match.get("checkpoints") if isinstance(match.get("checkpoints"), Mapping) else {}
    segs = match.get("live_segments") if isinstance(match.get("live_segments"), Mapping) else {}
    has_ft = _safe_int(match.get("final_score_home")) is not None and _safe_int(match.get("final_score_away")) is not None

    def _build_alert(
        spec: Mapping[str, Any],
        checkpoint_tag: str,
        avoid_side: str,
        *,
        segment_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        meta: Dict[str, Any] = {
            "anti_signal_id": spec["anti_signal_id"],
            "short_id": spec["short_id"],
            "signal_class": LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL,
            "execution_latency_tier": spec["execution_latency_tier"],
            "execution_profile": spec["execution_profile"],
            "guardrail_active": True,
            "avoidance_mandatory": True,
            "avoid_side": avoid_side,
            "description": spec["description"],
        }
        if has_ft:
            if segment_key is not None:
                bet = _settle_segment_bet(match, segment_key, avoid_side, extra=meta)
            else:
                bet = settle_live_bet(match, checkpoint_tag, avoid_side, extra=meta)
            return bet
        cp = cps.get(checkpoint_tag) if isinstance(cps.get(checkpoint_tag), Mapping) else {}
        return {
            "const_id": match.get("const_id"),
            "checkpoint": checkpoint_tag,
            "match_minute": get_safe_match_minute(match, cp),
            "side": avoid_side,
            **meta,
        }

    # ANTI_L1 & ANTI_L4 on GOAL_1_INSTANT (synced)
    g1_cp = cps.get("GOAL_1_INSTANT")
    if isinstance(g1_cp, Mapping) and is_checkpoint_score_synced(g1_cp):
        sc = g1_cp.get("score_context") if isinstance(g1_cp.get("score_context"), Mapping) else {}
        lead = sc.get("leading_side")
        minute = get_safe_match_minute(match, g1_cp)
        if lead in ("home", "away") and minute is not None:
            if minute >= 16:
                alerts.append(
                    _build_alert(_ANTI_BY_ID["ANTI_L1_g1_inst_follow_leading_min16"], "GOAL_1_INSTANT", lead)
                )
            if minute >= 31 and sc.get("leading_role") == "prematch_fav":
                alerts.append(
                    _build_alert(_ANTI_BY_ID["ANTI_L4_g1_inst_follow_fav_leading_late"], "GOAL_1_INSTANT", lead)
                )

    # ANTI_L2 on m1_to_m20 giving_drop
    seg_m1_m20 = segs.get("m1_to_m20")
    if (
        isinstance(seg_m1_m20, Mapping)
        and seg_m1_m20.get("is_comparable") is True
        and seg_m1_m20.get("score_unchanged") is True
        and seg_m1_m20.get("movement_group") == "giving_drop"
    ):
        ds = seg_m1_m20.get("dropped_side")
        if ds in ("home", "away"):
            alerts.append(
                _build_alert(
                    _ANTI_BY_ID["ANTI_L2_m1_m20_follow_giving_drop"],
                    "LIVE_M20",
                    ds,
                    segment_key="m1_to_m20",
                )
            )

    # ANTI_L3 on LIVE_HT |sdi| >= 0.50
    ht_cp = cps.get("LIVE_HT")
    if isinstance(ht_cp, Mapping):
        ls = ht_cp.get("live_stats_features") if isinstance(ht_cp.get("live_stats_features"), Mapping) else {}
        sdi = _safe_float(ls.get("stats_dominance_index_home"))
        if sdi is not None and abs(sdi) >= 0.50 - EPSILON:
            dom_side = "home" if sdi > 0.0 else "away"
            alerts.append(
                _build_alert(_ANTI_BY_ID["ANTI_L3_ht_follow_extreme_sdi050"], "LIVE_HT", dom_side)
            )

    return alerts


def evaluate_master_live_strategies(
    matches: Sequence[Mapping[str, Any]],
    *,
    exclude_score_reversal_anomaly: bool = False,
    include_slippage: bool = True,
) -> Dict[str, Any]:
    """
    Evaluate all 22 Master Live v1 strategies + BH-FDR OOS adjustments + 4 Confirmed
    Avoidance Guardrails (`ANTI_L1`–`ANTI_L4`) across all splits (`overall`,
    `discovery`, `holdout_oos`, `pure_post_v3_oos`, `weekend`, `normal_day`,
    `clean_no_anomaly`) and organize them into the 5-Tier QA Registry.
    """
    strat_bets: Dict[str, List[Dict[str, Any]]] = {s["strategy_id"]: [] for s in LIVE_STRATEGY_SPECS}
    anti_bets: Dict[str, List[Dict[str, Any]]] = {a["anti_signal_id"]: [] for a in LIVE_ANTI_SIGNAL_SPECS}

    for match in matches:
        for spec in LIVE_STRATEGY_SPECS:
            sid = spec["strategy_id"]
            bet = evaluate_live_strategy_for_match(match, sid)
            if bet is not None:
                strat_bets[sid].append(bet)
        for alert in evaluate_live_avoidance_guardrails(match):
            aid = alert["anti_signal_id"]
            if aid in anti_bets:
                anti_bets[aid].append(alert)

    # Evaluate strategies & collect OOS one-sided p-values for BH-FDR
    raw_rows: List[Dict[str, Any]] = []
    oos_p_list: List[Optional[float]] = []

    for spec in LIVE_STRATEGY_SPECS:
        sid = spec["strategy_id"]
        bets = strat_bets[sid]
        split_metrics = evaluate_live_bets_across_splits(
            bets,
            include_pure_post_v3_oos=True,
            exclude_score_reversal_anomaly=exclude_score_reversal_anomaly,
        )
        oos_p1s = split_metrics["holdout_oos"].get("p_one_sided_gt50")
        oos_p_list.append(oos_p1s)

        active_bets = (
            [b for b in bets if not b.get("has_live_score_reversal_anomaly")]
            if exclude_score_reversal_anomaly
            else bets
        )
        row: Dict[str, Any] = {
            **dict(spec),
            "metrics": split_metrics,
            "oos_p_one_sided_gt50": oos_p1s,
            "oos_bh_fdr_q_gt50": None,
            "non_quarter_forensic": analyze_non_quarter_forensic_breakdown(active_bets),
        }
        if include_slippage:
            row["slippage"] = simulate_live_execution_slippage(active_bets)
        raw_rows.append(row)

    q_vals = compute_bh_fdr(oos_p_list)
    for row, q_v in zip(raw_rows, q_vals):
        row["oos_bh_fdr_q_gt50"] = q_v

    anti_rows: List[Dict[str, Any]] = []
    for spec in LIVE_ANTI_SIGNAL_SPECS:
        aid = spec["anti_signal_id"]
        bets = anti_bets[aid]
        split_metrics = evaluate_live_bets_across_splits(
            bets,
            include_pure_post_v3_oos=True,
            exclude_score_reversal_anomaly=exclude_score_reversal_anomaly,
        )
        anti_rows.append({**dict(spec), "metrics": split_metrics})

    tier_registry: Dict[str, List[str]] = {cls: [] for cls in VALID_LIVE_SIGNAL_CLASSES}
    for row in raw_rows:
        tier_registry[row["signal_class"]].append(row["strategy_id"])
    for arow in anti_rows:
        tier_registry[LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL].append(arow["anti_signal_id"])

    return {
        "strategies": raw_rows,
        "by_strategy_id": {r["strategy_id"]: r for r in raw_rows},
        "by_short_id": {r["short_id"]: r for r in raw_rows},
        "anti_signals": anti_rows,
        "by_anti_signal_id": {r["anti_signal_id"]: r for r in anti_rows},
        "by_anti_short_id": {r["short_id"]: r for r in anti_rows},
        "tier_registry": tier_registry,
        "exclude_score_reversal_anomaly": exclude_score_reversal_anomaly,
    }


# =============================================================================
# Live Match Portfolio Operator (Confluence & Conflict Suppression)
# =============================================================================


def resolve_live_match_portfolio(
    signals_for_match: Sequence[Mapping[str, Any]],
    *,
    confluence_priority: Optional[Sequence[str]] = None,
    conflict_policy: str = "keep_earliest_chronological",
) -> Dict[str, Any]:
    """
    Resolve multiple Live signals firing on the same match into a single 1-bet/match
    portfolio decision (`03_validasi_qa.md` §11.5.C & §11.6.B Mandat 7):

      - `0` signals  -> `decision = "NO_SIGNAL"`, `selected_signal = None`.
      - `1` signal   -> `decision = "SINGLE_SIGNAL"`, `selected_signal = sig`.
      - `>1` signals, all same side -> `decision = "SAME_SIDE_CONFLUENCE"`:
        deduplicates nested clusters (`S03 ⊂ S02`, `M01 ⊂ S03`, `M06/M07 ⊂ S06`,
        `M03 ⊂ S05`) and cross-checkpoint agreeing signals by `confluence_priority`
        (default `DEFAULT_PORTFOLIO_CONFLUENCE_PRIORITY`).
      - `>1` signals, opposing sides -> `decision = "OPPOSITE_SIDE_CONFLICT"`:
        - `conflict_policy == "keep_earliest_chronological"` (default, matching QA
          §11.5.C `P_CORE_3` / `P_CORE_4` simulation): retains the earliest
          chronological position `(captured_at, match_minute, priority)` and
          suppresses later conflicting signals without double-exposure.
        - `conflict_policy == "suppress_all"`: suppresses all bets on the match
          (`selected_signal = None`).
    """
    if conflict_policy not in ("keep_earliest_chronological", "suppress_all"):
        raise ValueError(
            f"conflict_policy must be 'keep_earliest_chronological' or 'suppress_all', got {conflict_policy!r}"
        )

    sigs = [dict(s) for s in signals_for_match if isinstance(s, Mapping) and s.get("side") in ("home", "away")]
    if not sigs:
        return {
            "decision": "NO_SIGNAL",
            "selected_signal": None,
            "is_confluence": False,
            "has_conflict": False,
            "contributing_strategy_ids": [],
            "suppressed_signals": [],
            "n_raw_signals": 0,
        }

    if len(sigs) == 1:
        only = sigs[0]
        return {
            "decision": "SINGLE_SIGNAL",
            "selected_signal": only,
            "is_confluence": False,
            "has_conflict": False,
            "contributing_strategy_ids": [only.get("strategy_id")],
            "suppressed_signals": [],
            "n_raw_signals": 1,
        }

    prio_seq = tuple(confluence_priority) if confluence_priority is not None else DEFAULT_PORTFOLIO_CONFLUENCE_PRIORITY
    prio_rank: Dict[str, int] = {}
    for idx, sid in enumerate(prio_seq):
        try:
            full_id = resolve_live_strategy_id(sid)
        except ValueError:
            full_id = sid
        prio_rank[full_id] = idx
        prio_rank[sid] = idx

    def _prio(sig: Mapping[str, Any]) -> int:
        sid = str(sig.get("strategy_id") or sig.get("short_id") or "")
        return prio_rank.get(sid, len(prio_rank) + 1)

    sides = {str(s["side"]) for s in sigs}
    if len(sides) == 1:
        ordered = sorted(
            sigs,
            key=lambda s: (_prio(s), str(s.get("captured_at") or ""), int(s.get("match_minute") or 999)),
        )
        chosen = ordered[0]
        return {
            "decision": "SAME_SIDE_CONFLUENCE",
            "selected_signal": chosen,
            "is_confluence": True,
            "has_conflict": False,
            "contributing_strategy_ids": [s.get("strategy_id") for s in ordered],
            "suppressed_signals": ordered[1:],
            "n_raw_signals": len(ordered),
        }

    # Opposite-side conflict across checkpoints
    chrono_ordered = sorted(
        sigs,
        key=lambda s: (str(s.get("captured_at") or ""), int(s.get("match_minute") or 999), _prio(s)),
    )
    if conflict_policy == "suppress_all":
        return {
            "decision": "OPPOSITE_SIDE_CONFLICT",
            "selected_signal": None,
            "is_confluence": False,
            "has_conflict": True,
            "contributing_strategy_ids": [s.get("strategy_id") for s in chrono_ordered],
            "suppressed_signals": chrono_ordered,
            "n_raw_signals": len(chrono_ordered),
        }

    chosen = chrono_ordered[0]
    return {
        "decision": "OPPOSITE_SIDE_CONFLICT",
        "selected_signal": chosen,
        "is_confluence": False,
        "has_conflict": True,
        "contributing_strategy_ids": [chosen.get("strategy_id")],
        "suppressed_signals": chrono_ordered[1:],
        "n_raw_signals": len(chrono_ordered),
    }


def evaluate_live_portfolio(
    matches: Sequence[Mapping[str, Any]],
    strategy_ids: Sequence[str],
    *,
    portfolio_name: str = "CUSTOM",
    confluence_priority: Optional[Sequence[str]] = None,
    conflict_policy: str = "keep_earliest_chronological",
    exclude_score_reversal_anomaly: bool = False,
    include_slippage: bool = True,
) -> Dict[str, Any]:
    """
    Evaluate a 1-bet/match Live portfolio across all matches, with exact tracking of
    single signals, same-side confluence, and opposite-side conflict suppression.
    """
    canonical_ids = [resolve_live_strategy_id(s) for s in strategy_ids]
    selected_bets: List[Dict[str, Any]] = []
    confluence_bets: List[Dict[str, Any]] = []
    n_single = 0
    n_confluence = 0
    n_conflicts = 0
    n_conflicts_suppressed_bets = 0

    for match in matches:
        match_sigs: List[Dict[str, Any]] = []
        for sid in canonical_ids:
            sig = evaluate_live_strategy_for_match(match, sid)
            if sig is not None:
                match_sigs.append(sig)
        if not match_sigs:
            continue
        resolved = resolve_live_match_portfolio(
            match_sigs,
            confluence_priority=confluence_priority,
            conflict_policy=conflict_policy,
        )
        decision = resolved["decision"]
        if decision == "SINGLE_SIGNAL":
            n_single += 1
        elif decision == "SAME_SIDE_CONFLUENCE":
            n_confluence += 1
        elif decision == "OPPOSITE_SIDE_CONFLICT":
            n_conflicts += 1
            n_conflicts_suppressed_bets += len(resolved["suppressed_signals"])

        chosen = resolved["selected_signal"]
        if chosen is not None:
            bet_copy = dict(chosen)
            bet_copy["portfolio_decision"] = decision
            bet_copy["contributing_strategy_ids"] = resolved["contributing_strategy_ids"]
            selected_bets.append(bet_copy)
            if decision == "SAME_SIDE_CONFLUENCE":
                confluence_bets.append(bet_copy)

    split_metrics = evaluate_live_bets_across_splits(
        selected_bets,
        include_pure_post_v3_oos=True,
        exclude_score_reversal_anomaly=exclude_score_reversal_anomaly,
    )
    active_bets = (
        [b for b in selected_bets if not b.get("has_live_score_reversal_anomaly")]
        if exclude_score_reversal_anomaly
        else selected_bets
    )
    out: Dict[str, Any] = {
        "portfolio_name": portfolio_name,
        "strategy_ids": canonical_ids,
        "conflict_policy": conflict_policy,
        "n_unique_matches_bet": len(active_bets),
        "n_single_signals": n_single,
        "n_same_side_confluence": n_confluence,
        "n_opposite_side_conflicts": n_conflicts,
        "n_suppressed_conflicting_signals": n_conflicts_suppressed_bets,
        "metrics": split_metrics,
        "confluence_only_metrics": evaluate_live_bets(
            [b for b in confluence_bets if (not exclude_score_reversal_anomaly or not b.get("has_live_score_reversal_anomaly"))],
            include_concentration=False,
        ),
    }
    if include_slippage:
        out["slippage"] = simulate_live_execution_slippage(active_bets)
    return out


# =============================================================================
# Modular Pillar Evaluators: L1, L2, L3, L4 (Diagnostic Only) & Population Audit
# =============================================================================


def audit_live_population_and_anomalies(
    matches: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Audit live match population counts, splits, day types, and dirty-data census."""
    n_total = len(matches)
    n_disc = sum(1 for m in matches if resolve_match_live_split(m) == LIVE_SPLIT_DISCOVERY)
    n_oos = sum(1 for m in matches if resolve_match_live_split(m) == LIVE_SPLIT_HOLDOUT_OOS)
    n_pure = sum(1 for m in matches if is_pure_post_v3_oos_match(m))
    n_overlap_v3 = sum(
        1 for m in matches if resolve_match_live_split(m) == LIVE_SPLIT_HOLDOUT_OOS and not is_pure_post_v3_oos_match(m)
    )
    n_wk = sum(1 for m in matches if m.get("day_type") == DAY_TYPE_WEEKEND)
    n_nd = sum(1 for m in matches if m.get("day_type") == DAY_TYPE_NORMAL_DAY)

    n_reversal = sum(1 for m in matches if m.get("has_live_score_reversal_anomaly"))
    n_ev_lt200 = sum(1 for m in matches if m.get("events_count_ge_200") is False)
    n_missing_ht = 0
    n_g1_unsynced = 0
    n_g1_min_none = 0
    n_m1_min_none = 0
    n_missing_tablo = 0
    n_missing_ou = 0
    n_live_cps = 0

    for m in matches:
        cps = m.get("checkpoints") if isinstance(m.get("checkpoints"), Mapping) else {}
        if "LIVE_HT" not in cps:
            n_missing_ht += 1
        g1 = cps.get("GOAL_1_INSTANT")
        if isinstance(g1, Mapping):
            if not is_checkpoint_score_synced(g1):
                n_g1_unsynced += 1
            elif g1.get("match_minute") is None:
                n_g1_min_none += 1
        m1 = cps.get("LIVE_M1")
        if isinstance(m1, Mapping) and m1.get("match_minute") is None:
            n_m1_min_none += 1
        for cp in cps.values():
            if isinstance(cp, Mapping) and cp.get("phase") == "live":
                n_live_cps += 1
                ls = cp.get("live_stats_features") if isinstance(cp.get("live_stats_features"), Mapping) else {}
                if not ls.get("has_tablo_stats"):
                    n_missing_tablo += 1
                if not ls.get("has_over_under"):
                    n_missing_ou += 1

    return {
        "n_total_matches": n_total,
        "n_discovery": n_disc,
        "n_holdout_oos": n_oos,
        "n_oos_v3_overlap": n_overlap_v3,
        "n_pure_post_v3_oos": n_pure,
        "n_weekend": n_wk,
        "n_normal_day": n_nd,
        "split_cut_wib": LIVE_SPLIT_CUT_WIB,
        "pure_post_v3_cut_wib": PURE_POST_V3_OOS_CUT_WIB,
        "settlement_convention": LIVE_SETTLEMENT_CONVENTION,
        "dirty_data_census": {
            "n_reversal_anomaly_matches": n_reversal,
            "n_unsynced_goal1_instant": n_g1_unsynced,
            "n_events_lt_200": n_ev_lt200,
            "n_missing_live_ht": n_missing_ht,
            "n_live_checkpoints_total": n_live_cps,
            "n_missing_tablo_stats": n_missing_tablo,
            "n_missing_over_under": n_missing_ou,
            "n_live_m1_match_minute_none": n_m1_min_none,
            "n_goal1_synced_match_minute_none": n_g1_min_none,
        },
    }


def analyze_pillar_l1(
    matches: Sequence[Mapping[str, Any]],
    *,
    exclude_score_reversal_anomaly: bool = False,
) -> Dict[str, Any]:
    """
    Pillar L1: Checkpoint baselines, Score × Pre-Match Role matrix, `first_goal_time_bucket`
    monotonic decay, `live_margin_tier` / `pre_10m_balance` efficiency, and `GOAL_1_INSTANT`
    anomaly sensitivity audit (`Raw` vs `Synced Only` vs `Clean Strict`).
    """
    cp_baselines: Dict[str, Dict[str, Any]] = {}
    for cp_tag in LIVE_BENCHMARK_CHECKPOINTS:
        buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for m in matches:
            cps = m.get("checkpoints") if isinstance(m.get("checkpoints"), Mapping) else {}
            cp = cps.get(cp_tag)
            if not isinstance(cp, Mapping):
                continue
            if cp_tag.startswith("GOAL_") and not is_checkpoint_score_synced(cp):
                continue
            sc = cp.get("score_context") if isinstance(cp.get("score_context"), Mapping) else {}
            pm = m.get("prematch_summary") if isinstance(m.get("prematch_summary"), Mapping) else {}
            pm_fav = pm.get("prematch_favorite_side")

            buckets["follow_home"].append(settle_live_bet(m, cp_tag, "home"))
            buckets["follow_away"].append(settle_live_bet(m, cp_tag, "away"))
            if pm_fav in ("home", "away"):
                buckets["follow_prematch_fav"].append(settle_live_bet(m, cp_tag, pm_fav))
                buckets["follow_prematch_dog"].append(settle_live_bet(m, cp_tag, _opposite_side(pm_fav)))  # type: ignore[arg-type]
            lead = sc.get("leading_side")
            if lead in ("home", "away"):
                buckets["follow_leading_team"].append(settle_live_bet(m, cp_tag, lead))
                buckets["follow_trailing_team"].append(settle_live_bet(m, cp_tag, _opposite_side(lead)))  # type: ignore[arg-type]

        cp_baselines[cp_tag] = {
            k: evaluate_live_bets_across_splits(
                v,
                include_pure_post_v3_oos=True,
                exclude_score_reversal_anomaly=exclude_score_reversal_anomaly,
            )
            for k, v in buckets.items()
        }

    # GOAL_1_INSTANT Raw vs Synced vs Clean sensitivity audit + Score x Role + Time Bucket + Margin Tier
    g1_raw_home: List[Dict[str, Any]] = []
    g1_raw_trail: List[Dict[str, Any]] = []
    g1_synced_home: List[Dict[str, Any]] = []
    g1_synced_trail: List[Dict[str, Any]] = []
    score_role_bets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    time_bucket_bets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    margin_tier_bets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    pre10_balance_bets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for m in matches:
        cps = m.get("checkpoints") if isinstance(m.get("checkpoints"), Mapping) else {}
        g1 = cps.get("GOAL_1_INSTANT")
        if not isinstance(g1, Mapping):
            continue
        sc = g1.get("score_context") if isinstance(g1.get("score_context"), Mapping) else {}
        lead = sc.get("leading_side")
        trail = _opposite_side(lead if isinstance(lead, str) else None)
        g1_raw_home.append(settle_live_bet(m, "GOAL_1_INSTANT", "home"))
        if trail is not None:
            g1_raw_trail.append(settle_live_bet(m, "GOAL_1_INSTANT", trail))
        if not is_checkpoint_score_synced(g1):
            continue
        g1_synced_home.append(settle_live_bet(m, "GOAL_1_INSTANT", "home"))
        if trail is None:
            continue
        trail_bet = settle_live_bet(m, "GOAL_1_INSTANT", trail)
        lead_bet = settle_live_bet(m, "GOAL_1_INSTANT", lead)  # type: ignore[arg-type]
        g1_synced_trail.append(trail_bet)

        role = str(sc.get("match_state_role") or "unknown")
        score_role_bets[f"G1_{role}__follow_trailing"].append(trail_bet)
        score_role_bets[f"G1_{role}__follow_leading"].append(lead_bet)

        tb = str(m.get("first_goal_time_bucket") or "unknown")
        time_bucket_bets[f"{tb}__follow_trailing"].append(trail_bet)
        time_bucket_bets[f"{tb}__follow_leading"].append(lead_bet)

        tier = str(g1.get("live_margin_tier") or "unknown")
        margin_tier_bets[tier].append(trail_bet)
        pm_bal = str((m.get("prematch_summary") or {}).get("pre_10m_main_balance_label") or "unknown")
        pre10_balance_bets[pm_bal].append(trail_bet)

    g1_clean_home = [b for b in g1_synced_home if not b.get("has_live_score_reversal_anomaly")]
    g1_clean_trail = [b for b in g1_synced_trail if not b.get("has_live_score_reversal_anomaly")]

    return {
        "checkpoint_baselines": cp_baselines,
        "goal1_instant_anomaly_sensitivity": {
            "raw_incl_unsynced_and_anom": {
                "follow_home": evaluate_live_bets(g1_raw_home),
                "follow_trailing": evaluate_live_bets(g1_raw_trail),
            },
            "synced_incl_anom": {
                "follow_home": evaluate_live_bets(g1_synced_home),
                "follow_trailing": evaluate_live_bets(g1_synced_trail),
            },
            "synced_excl_anom": {
                "follow_home": evaluate_live_bets(g1_clean_home),
                "follow_trailing": evaluate_live_bets(g1_clean_trail),
            },
        },
        "goal1_score_x_role": {
            k: evaluate_live_bets_across_splits(v, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly)
            for k, v in sorted(score_role_bets.items())
        },
        "goal1_first_goal_time_bucket": {
            k: evaluate_live_bets_across_splits(v, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly)
            for k, v in sorted(time_bucket_bets.items())
        },
        "goal1_market_efficiency": {
            "by_live_margin_tier": {
                k: evaluate_live_bets_across_splits(v, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly)
                for k, v in sorted(margin_tier_bets.items())
            },
            "by_pre10m_balance": {
                k: evaluate_live_bets_across_splits(v, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly)
                for k, v in sorted(pre10_balance_bets.items())
            },
            "non_quarter_forensic_all_trailing": analyze_non_quarter_forensic_breakdown(
                g1_clean_trail if exclude_score_reversal_anomaly else g1_synced_trail
            ),
        },
    }


def analyze_pillar_l2(
    matches: Sequence[Mapping[str, Any]],
    *,
    exclude_score_reversal_anomaly: bool = False,
) -> Dict[str, Any]:
    """
    Pillar L2: 12 Live odds-movement segments (separating Time-Decay vs Active
    Repricing via Formula A & Rest-of-Match roles), thin `delta_drop` bins (`0.03`/`0.05`),
    and exact Pooled Intra-Live `drop_vs_rise` analysis (`m1_to_m10`, `m10_to_m20`,
    `ht_to_m50`, `g1_inst_to_p10`, `g1_p10_to_p15` with `from_tag` synced guard).
    """
    segments_out: Dict[str, Any] = {}
    pooled_follow: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    for seg_key in LIVE_SEGMENT_KEYS:
        grp_follow: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        grp_fade: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        dvr_follow: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        thin_003: Dict[str, List[Dict[str, Any]]] = {label: [] for label, _, _ in LIVE_THIN_DELTA_BINS_003}
        thin_005: Dict[str, List[Dict[str, Any]]] = {label: [] for label, _, _ in LIVE_THIN_DELTA_BINS_005}

        for m in matches:
            segs = m.get("live_segments") if isinstance(m.get("live_segments"), Mapping) else {}
            cps = m.get("checkpoints") if isinstance(m.get("checkpoints"), Mapping) else {}
            seg = segs.get(seg_key)
            if not isinstance(seg, Mapping):
                continue
            if seg.get("is_comparable") is not True or seg.get("score_unchanged") is not True:
                continue
            from_tag = str(seg.get("from_tag") or "")
            if from_tag.startswith("GOAL_") and not is_checkpoint_score_synced(cps.get(from_tag)):
                continue

            mv = seg.get("movement_group")
            ds = seg.get("dropped_side")
            if mv not in ("giving_drop", "receiving_drop", "dnb_home_drop", "dnb_away_drop") or ds not in ("home", "away"):
                continue

            follow_bet = _settle_segment_bet(m, seg_key, ds)
            fade_bet = _settle_segment_bet(m, seg_key, _opposite_side(ds))  # type: ignore[arg-type]

            grp_follow[mv].append(follow_bet)
            grp_fade[mv].append(fade_bet)
            grp_follow["any_single_drop"].append(follow_bet)
            grp_fade["any_single_drop"].append(fade_bet)

            rom_grp = classify_segment_rom_movement_group(seg)
            if rom_grp is not None:
                grp_follow[rom_grp].append(follow_bet)
                grp_fade[rom_grp].append(fade_bet)

            dd = _safe_float(seg.get("delta_drop"))
            if dd is not None and dd > EPSILON:
                for label, lo, hi in LIVE_THIN_DELTA_BINS_003:
                    if dd > lo + EPSILON and (hi is None or dd <= hi + EPSILON):
                        thin_003[label].append(follow_bet)
                        break
                for label, lo, hi in LIVE_THIN_DELTA_BINS_005:
                    if dd > lo + EPSILON and (hi is None or dd <= hi + EPSILON):
                        thin_005[label].append(follow_bet)
                        break

            # Drop-vs-Rise via canonical `compute_drop_vs_rise` (iso-margin & EPSILON guarded)
            dvr = compute_live_segment_drop_vs_rise(seg, eps=0.01)
            if not dvr.get("is_eligible_single_side_drop"):
                continue
            for eps_key in ("drop_rise_pattern_eps005", "drop_rise_pattern_eps010", "drop_rise_pattern_eps020"):
                pat = dvr.get(eps_key)
                if pat:
                    tag_name = eps_key.replace("drop_rise_pattern_", "") + "_" + pat
                    dvr_follow[tag_name].append(follow_bet)
                    if seg_key in POOLED_INTRA_LIVE_SEGMENTS:
                        pooled_follow[tag_name].append(follow_bet)

            if seg_key in POOLED_INTRA_LIVE_SEGMENTS:
                harm = _safe_float(dvr.get("harmonic_asymmetry_diff"))
                mdrv = _safe_float(dvr.get("margin_driven_asymmetry_diff"))
                if harm is not None:
                    if harm > 0.01 + EPSILON:
                        pooled_follow["decomp_harm_pos"].append(follow_bet)
                    elif harm < -(0.01 + EPSILON):
                        pooled_follow["decomp_harm_neg"].append(follow_bet)
                    else:
                        pooled_follow["decomp_harm_neutral"].append(follow_bet)
                if mdrv is not None:
                    if mdrv > 0.01 + EPSILON:
                        pooled_follow["decomp_mdrv_pos_vig_down"].append(follow_bet)
                    elif mdrv < -(0.01 + EPSILON):
                        pooled_follow["decomp_mdrv_neg_vig_up"].append(follow_bet)
                    else:
                        pooled_follow["decomp_mdrv_neutral"].append(follow_bet)

        segments_out[seg_key] = {
            "groups_follow": {
                k: evaluate_live_bets_across_splits(v, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly)
                for k, v in sorted(grp_follow.items())
            },
            "groups_fade": {
                k: evaluate_live_bets_across_splits(v, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly)
                for k, v in sorted(grp_fade.items())
            },
            "drop_vs_rise_follow": {
                k: evaluate_live_bets_across_splits(v, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly)
                for k, v in sorted(dvr_follow.items())
            },
            "thin_bins_003_follow": {
                k: evaluate_live_bets(
                    [b for b in v if not exclude_score_reversal_anomaly or not b.get("has_live_score_reversal_anomaly")]
                )
                for k, v in thin_003.items()
            },
            "thin_bins_005_follow": {
                k: evaluate_live_bets(
                    [b for b in v if not exclude_score_reversal_anomaly or not b.get("has_live_score_reversal_anomaly")]
                )
                for k, v in thin_005.items()
            },
        }

    pooled_eval = {
        k: evaluate_live_bets_across_splits(v, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly)
        for k, v in sorted(pooled_follow.items())
    }
    r_gt_d = pooled_eval.get("eps010_rise_gt_drop", {}).get("overall")
    eq_sym = pooled_eval.get("eps010_equal_sym", {}).get("overall")
    r_gt_d_oos = pooled_eval.get("eps010_rise_gt_drop", {}).get("holdout_oos")
    eq_sym_oos = pooled_eval.get("eps010_equal_sym", {}).get("holdout_oos")

    return {
        "segments": segments_out,
        "pooled_intra_live_drop_vs_rise": {
            "segments_included": list(POOLED_INTRA_LIVE_SEGMENTS),
            "follow": pooled_eval,
            "rise_gt_drop_vs_equal_sym_z_overall": (
                two_proportion_z_test(
                    r_gt_d["eff_wins"], r_gt_d["n_non_push"], eq_sym["eff_wins"], eq_sym["n_non_push"]
                )
                if r_gt_d and eq_sym
                else None
            ),
            "rise_gt_drop_vs_equal_sym_z_oos": (
                two_proportion_z_test(
                    r_gt_d_oos["eff_wins"], r_gt_d_oos["n_non_push"], eq_sym_oos["eff_wins"], eq_sym_oos["n_non_push"]
                )
                if r_gt_d_oos and eq_sym_oos
                else None
            ),
        },
    }


def calibrate_dislocation_alpha_discovery(
    matches: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """
    Calibrate the Rest-of-Match handicap decay exponent `alpha*` strictly on
    `live_split == 'discovery'` across the 6 mid-game checkpoints (`LIVE_M20`,
    `LIVE_HT`, `LIVE_M50`, `GOAL_1_INSTANT`, `GOAL_1_PLUS_10`, `GOAL_1_PLUS_15`)
    with `GOAL_*` synced guard (`02_model_matematika.md` §11.4.1).
    """
    obs: List[Tuple[float, float, float, int]] = []
    for m in matches:
        if resolve_match_live_split(m) != LIVE_SPLIT_DISCOVERY:
            continue
        pm = m.get("prematch_summary") if isinstance(m.get("prematch_summary"), Mapping) else {}
        pre10 = _safe_float(pm.get("pre_10m_main_line"))
        if pre10 is None:
            continue
        cps = m.get("checkpoints") if isinstance(m.get("checkpoints"), Mapping) else {}
        for tag in LIVE_DISLOCATION_CALIBRATION_CHECKPOINTS:
            cp = cps.get(tag)
            if not isinstance(cp, Mapping):
                continue
            if tag.startswith("GOAL_") and not is_checkpoint_score_synced(cp):
                continue
            sc = cp.get("score_context") if isinstance(cp.get("score_context"), Mapping) else {}
            tau = _safe_float(sc.get("rem_time_fraction"))
            l_rem = _safe_float(sc.get("live_rest_of_match_line_home"))
            sd = _safe_int(sc.get("score_diff_home"))
            if tau is not None and tau > 0.0 and l_rem is not None and sd is not None:
                obs.append((pre10, tau, l_rem, sd))

    def _fit_alpha(rows: Sequence[Tuple[float, float, float, int]]) -> Dict[str, Any]:
        if not rows:
            return {"n_obs_disc": 0, "alpha_star": None, "rmse_alpha_star": None, "rmse_alpha_1": None}
        n_r = float(len(rows))
        best_a = 1.0
        best_mse = float("inf")
        for idx in range(10, 201):
            a = round(idx * 0.01, 2)
            mse = sum((l_rem - pre10 * (tau ** a)) ** 2 for pre10, tau, l_rem, _ in rows) / n_r
            if mse < best_mse:
                best_mse = mse
                best_a = a
        mse_1 = sum((l_rem - pre10 * tau) ** 2 for pre10, tau, l_rem, _ in rows) / n_r
        return {
            "n_obs_disc": len(rows),
            "alpha_star": best_a,
            "mse_alpha_star": round(best_mse, 5),
            "rmse_alpha_star": round(math.sqrt(best_mse), 4),
            "mse_alpha_1": round(mse_1, 5),
            "rmse_alpha_1": round(math.sqrt(mse_1), 4),
        }

    return {
        "overall": _fit_alpha(obs),
        "score_level": _fit_alpha([r for r in obs if r[3] == 0]),
        "score_nonlevel": _fit_alpha([r for r in obs if r[3] != 0]),
    }


def analyze_pillar_l3(
    matches: Sequence[Mapping[str, Any]],
    *,
    exclude_score_reversal_anomaly: bool = False,
) -> Dict[str, Any]:
    """
    Pillar L3: Five Live-specific alpha factor families — calibrated dislocation
    (`alpha* = 0.87`), `live_stats` momentum & `xG`, first-detected red-card man
    advantage, Over/Under `ou_expected_rem_goals` tempo, and Pre-Match carryover.
    """
    disloc_cal = calibrate_dislocation_alpha_discovery(matches)
    disloc_m20_fade_035: List[Dict[str, Any]] = []
    disloc_m20_fade_dog_030: List[Dict[str, Any]] = []
    disloc_g1_fade_035: List[Dict[str, Any]] = []

    rc_all: List[Dict[str, Any]] = []
    rc_trailing: List[Dict[str, Any]] = []

    stats_g1p10_unlucky_fav: List[Dict[str, Any]] = []
    stats_g1p10_xg_050: List[Dict[str, Any]] = []
    stats_ht_fade_sdi050: List[Dict[str, Any]] = []

    ou_g1_buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)

    pm_m1_alert: List[Dict[str, Any]] = []
    pm_g1_alert_trailing: List[Dict[str, Any]] = []
    pm_g1_alert_leading: List[Dict[str, Any]] = []

    for m in matches:
        cps = m.get("checkpoints") if isinstance(m.get("checkpoints"), Mapping) else {}
        pm = m.get("prematch_summary") if isinstance(m.get("prematch_summary"), Mapping) else {}
        pm_fav = pm.get("prematch_favorite_side") if pm.get("prematch_favorite_side") in ("home", "away") else None
        pm_dog = _opposite_side(pm_fav)
        alert_valid = pm.get("alert_decision") in ("SINGLE_SIGNAL", "SAME_SIDE_CONFLUENCE")
        alert_side = pm.get("alert_predicted_side") if pm.get("alert_predicted_side") in ("home", "away") else None

        # LIVE_M1 carryover
        if alert_valid and alert_side is not None and "LIVE_M1" in cps:
            pm_m1_alert.append(settle_live_bet(m, "LIVE_M1", alert_side))

        # LIVE_M20 dislocation
        m20 = cps.get("LIVE_M20")
        if isinstance(m20, Mapping):
            dis = _safe_float((m20.get("score_context") or {}).get("line_dislocation_home"))
            if dis is not None:
                fade_side = "away" if dis < 0.0 else "home"
                if abs(dis) >= 0.35 - EPSILON:
                    disloc_m20_fade_035.append(settle_live_bet(m, "LIVE_M20", fade_side))
                if abs(dis) >= 0.30 - EPSILON and pm_dog is not None and fade_side == pm_dog:
                    disloc_m20_fade_dog_030.append(settle_live_bet(m, "LIVE_M20", fade_side))

        # GOAL_1_INSTANT synced: dislocation, O/U rem goals, Pre-Match alert dip
        g1 = cps.get("GOAL_1_INSTANT")
        if isinstance(g1, Mapping) and is_checkpoint_score_synced(g1):
            sc = g1.get("score_context") if isinstance(g1.get("score_context"), Mapping) else {}
            ls = g1.get("live_stats_features") if isinstance(g1.get("live_stats_features"), Mapping) else {}
            lead = sc.get("leading_side")
            trail = _opposite_side(lead if isinstance(lead, str) else None)
            dis = _safe_float(sc.get("line_dislocation_home"))
            if dis is not None and abs(dis) >= 0.35 - EPSILON:
                fade_side = "away" if dis < 0.0 else "home"
                disloc_g1_fade_035.append(settle_live_bet(m, "GOAL_1_INSTANT", fade_side))
            if trail is not None:
                ou_rem = _safe_float(ls.get("ou_expected_rem_goals"))
                if ou_rem is not None:
                    if ou_rem <= 1.25 + EPSILON:
                        ou_g1_buckets["ou_rem_le_1.25"].append(settle_live_bet(m, "GOAL_1_INSTANT", trail))
                    elif ou_rem < 2.25 - EPSILON:
                        ou_g1_buckets["ou_rem_1.25_to_2.25"].append(settle_live_bet(m, "GOAL_1_INSTANT", trail))
                    else:
                        ou_g1_buckets["ou_rem_ge_2.25"].append(settle_live_bet(m, "GOAL_1_INSTANT", trail))
                if alert_valid and alert_side is not None:
                    if alert_side == trail:
                        pm_g1_alert_trailing.append(settle_live_bet(m, "GOAL_1_INSTANT", alert_side))
                    elif alert_side == lead:
                        pm_g1_alert_leading.append(settle_live_bet(m, "GOAL_1_INSTANT", alert_side))

        # GOAL_1_PLUS_10 live_stats & xG
        g1p10 = cps.get("GOAL_1_PLUS_10")
        if isinstance(g1p10, Mapping) and is_checkpoint_score_synced(g1p10):
            sc = g1p10.get("score_context") if isinstance(g1p10.get("score_context"), Mapping) else {}
            ls = g1p10.get("live_stats_features") if isinstance(g1p10.get("live_stats_features"), Mapping) else {}
            st = ls.get("stats_vs_score_state")
            if sc.get("match_state_role") == "Fav_Trailing_-1" and pm_fav is not None:
                if (pm_fav == "home" and st == "away_leads_but_home_dominates") or (
                    pm_fav == "away" and st == "home_leads_but_away_dominates"
                ):
                    stats_g1p10_unlucky_fav.append(settle_live_bet(m, "GOAL_1_PLUS_10", pm_fav))
            xg_diff = _safe_float(ls.get("xg_diff"))
            if xg_diff is not None and abs(xg_diff) >= 0.50 - EPSILON:
                xg_side = "home" if xg_diff > 0.0 else "away"
                stats_g1p10_xg_050.append(settle_live_bet(m, "GOAL_1_PLUS_10", xg_side))

        # LIVE_HT fade extreme SDI
        ht = cps.get("LIVE_HT")
        if isinstance(ht, Mapping):
            ls = ht.get("live_stats_features") if isinstance(ht.get("live_stats_features"), Mapping) else {}
            sdi = _safe_float(ls.get("stats_dominance_index_home"))
            if sdi is not None and abs(sdi) >= 0.50 - EPSILON:
                stats_ht_fade_sdi050.append(settle_live_bet(m, "LIVE_HT", "away" if sdi > 0.0 else "home"))

        # FIRST_RED_CARD
        rc = find_first_red_card_checkpoint(m)
        if rc is not None:
            rc_tag, rc_cp = rc
            sc = rc_cp.get("score_context") if isinstance(rc_cp.get("score_context"), Mapping) else {}
            ls = rc_cp.get("live_stats_features") if isinstance(rc_cp.get("live_stats_features"), Mapping) else {}
            adv = _safe_int(ls.get("man_advantage_home")) or 0
            if adv != 0:
                adv_side = "home" if adv > 0 else "away"
                bet_rc = settle_live_bet(m, rc_tag, adv_side, checkpoint=rc_cp)
                rc_all.append(bet_rc)
                lead = sc.get("leading_side")
                if _opposite_side(lead if isinstance(lead, str) else None) == adv_side:
                    rc_trailing.append(bet_rc)

    def _ev(bl: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        return evaluate_live_bets_across_splits(bl, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly)

    return {
        "dislocation": {
            "calibration_discovery_only": disloc_cal,
            "m20_fade_linear_ge_035": _ev(disloc_m20_fade_035),
            "m20_fade_dog_ge_030": _ev(disloc_m20_fade_dog_030),
            "g1_inst_fade_linear_ge_035": _ev(disloc_g1_fade_035),
        },
        "red_cards": {
            "first_detected_man_advantage_all": _ev(rc_all),
            "first_detected_man_advantage_trailing": _ev(rc_trailing),
        },
        "live_stats_momentum": {
            "g1_p10_unlucky_fav_dominant_trailing": _ev(stats_g1p10_unlucky_fav),
            "g1_p10_xg_diff_ge_050_follow": _ev(stats_g1p10_xg_050),
            "ht_fade_extreme_sdi_ge_050": _ev(stats_ht_fade_sdi050),
        },
        "ou_expected_rem_goals_g1_trailing": {k: _ev(v) for k, v in sorted(ou_g1_buckets.items())},
        "prematch_carryover": {
            "live_m1_pm_alert_valid": _ev(pm_m1_alert),
            "g1_inst_pm_alert_trailing_dip": _ev(pm_g1_alert_trailing),
            "g1_inst_pm_alert_leading": _ev(pm_g1_alert_leading),
        },
    }


def build_pillar_l4_diagnostic_metadata() -> Dict[str, Any]:
    """
    Explicitly publish Pillar L4 probabilistic model registry locked to
    `DIAGNOSTIC_RESEARCH_ONLY` (`03_validasi_qa.md` §11.2.B & §11.6.B Mandat 9).
    """
    models = (
        {
            "model_id": "POOLED_ANCHORED_19F",
            "status": PILLAR_L4_STATUS_DIAGNOSTIC,
            "deployable_for_staking": False,
            "deployable_for_alerts": False,
            "qa_pure_post_v3_delta_brier": -0.00111,
            "qa_pure_post_v3_boot95_p": 0.273,
            "qa_note": "39% of raw OOS Brier gain originated from 86 v3 overlap matches; Boot95 CI crosses 0.",
        },
        {
            "model_id": "POOLED_PURE_LIVE_18F",
            "status": PILLAR_L4_STATUS_DIAGNOSTIC,
            "deployable_for_staking": False,
            "deployable_for_alerts": False,
            "qa_pure_post_v3_delta_brier": -0.00022,
            "qa_pure_post_v3_boot95_p": 0.348,
            "qa_note": "Near-zero feature shrinkage (lambda=3000); Edge >= +5pp has only N=2 (-0.25% ROI).",
        },
        {
            "model_id": "POOLED_FREE_19F",
            "status": PILLAR_L4_STATUS_DIAGNOSTIC,
            "deployable_for_staking": False,
            "deployable_for_alerts": False,
            "qa_pure_post_v3_delta_brier": -0.00115,
            "qa_pure_post_v3_boot95_p": 0.270,
            "qa_note": "Boot95 CI crosses 0 on Holdout OOS and Pure Post-v3 OOS.",
        },
        {
            "model_id": "GOAL_1_INSTANT_19F",
            "status": PILLAR_L4_STATUS_DIAGNOSTIC,
            "deployable_for_staking": False,
            "deployable_for_alerts": False,
            "qa_pure_post_v3_delta_brier": -0.00102,
            "qa_pure_post_v3_boot95_p": 0.352,
            "qa_note": "p>=0.58 curve loses -0.82% ROI in Pure Post-v3 OOS.",
        },
        {
            "model_id": "GOAL_1_INSTANT_PURE_LIVE_18F",
            "status": PILLAR_L4_STATUS_DIAGNOSTIC,
            "deployable_for_staking": False,
            "deployable_for_alerts": False,
            "qa_pure_post_v3_delta_brier": -0.00039,
            "qa_pure_post_v3_boot95_p": 0.412,
            "qa_note": "72% of raw OOS Brier gain vanished post-v3; Edge >= +5pp loses -4.00% ROI.",
        },
    )
    return {
        "status": PILLAR_L4_STATUS_DIAGNOSTIC,
        "deployable_for_staking": False,
        "deployable_for_alerts": False,
        "warning": PILLAR_L4_DIAGNOSTIC_WARNING,
        "models": list(models),
    }


def analyze_live_matches(
    matches: Sequence[Mapping[str, Any]],
    *,
    exclude_score_reversal_anomaly: bool = False,
    include_pillars: bool = True,
    include_slippage: bool = True,
) -> Dict[str, Any]:
    """
    Master offline Live analysis orchestrator across all 5 Pillars, 22 Master Live v1
    strategies, 4 Avoidance Guardrails, and Core Portfolios (`P_STABLE_M20`,
    `P_CORE_3`, `P_CORE_4`, `P_CONFLUENCE_5`).
    """
    pop = audit_live_population_and_anomalies(matches)
    master = evaluate_master_live_strategies(
        matches,
        exclude_score_reversal_anomaly=exclude_score_reversal_anomaly,
        include_slippage=include_slippage,
    )
    portfolios: Dict[str, Any] = {}
    for pname, sids in LIVE_CORE_PORTFOLIO_DEFS.items():
        portfolios[pname] = evaluate_live_portfolio(
            matches,
            sids,
            portfolio_name=pname,
            exclude_score_reversal_anomaly=exclude_score_reversal_anomaly,
            include_slippage=include_slippage,
        )

    report: Dict[str, Any] = {
        "settlement_convention": LIVE_SETTLEMENT_CONVENTION,
        "exclude_score_reversal_anomaly": exclude_score_reversal_anomaly,
        "population_summary": pop,
        "master_live_v1": master,
        "portfolios": portfolios,
        "pillar_l4_diagnostic": build_pillar_l4_diagnostic_metadata(),
    }
    if include_pillars:
        report["pillar_l1"] = analyze_pillar_l1(
            matches, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly
        )
        report["pillar_l2"] = analyze_pillar_l2(
            matches, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly
        )
        report["pillar_l3"] = analyze_pillar_l3(
            matches, exclude_score_reversal_anomaly=exclude_score_reversal_anomaly
        )
    return report


# =============================================================================
# Formatted Offline Terminal Report & CLI (`python3 -m src.analysis.live_analysis`)
# =============================================================================


def _fmt_pct(val: Optional[float], signed: bool = False) -> str:
    if val is None:
        return "-"
    return f"{val:+.2f}%" if signed else f"{val:.2f}%"


def _fmt_num(val: Optional[float], digits: int = 2, signed: bool = False) -> str:
    if val is None:
        return "-"
    return f"{val:+.{digits}f}" if signed else f"{val:.{digits}f}"


def _render_ascii_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    right_align: Optional[Sequence[int]] = None,
) -> str:
    r_set = set(right_align or ())
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def _fmt_row(cells: Sequence[str]) -> str:
        parts = []
        for i, cell in enumerate(cells):
            parts.append(cell.rjust(widths[i]) if i in r_set else cell.ljust(widths[i]))
        return " | ".join(parts)

    sep = "-+-".join("-" * w for w in widths)
    lines = [_fmt_row(headers), sep]
    for row in rows:
        lines.append(_fmt_row(row))
    return "\n".join(lines)


def format_live_terminal_report(
    report: Mapping[str, Any],
    source_label: str = "pipeline_state/dataset_live_full.json",
    *,
    tier_filter: Optional[str] = None,
) -> str:
    """Format a comprehensive, readable offline terminal summary report."""
    lines: List[str] = []
    pop = report["population_summary"]
    dirty = pop["dirty_data_census"]
    master = report["master_live_v1"]
    portfolios = report["portfolios"]
    l4 = report["pillar_l4_diagnostic"]

    lines.append("=" * 116)
    lines.append("LIVE ASIAN HANDICAP ANALYSIS REPORT (MILESTONE 2 — 100% OFFLINE)")
    lines.append(f"Source: {source_label} | Convention: {report['settlement_convention']}")
    lines.append(
        f"Population: N={pop['n_total_matches']} (Discovery={pop['n_discovery']} | "
        f"Holdout OOS={pop['n_holdout_oos']} | Pure Post-v3 OOS={pop['n_pure_post_v3_oos']} "
        f"[0% v3 overlap] | Weekend={pop['n_weekend']} / NormalDay={pop['n_normal_day']})"
    )
    lines.append(
        f"Anomalies: reversal={dirty['n_reversal_anomaly_matches']} "
        f"(excluded={report['exclude_score_reversal_anomaly']}) | "
        f"G1_unsynced={dirty['n_unsynced_goal1_instant']} (strictly isolated) | "
        f"match_minute=None(M1={dirty['n_live_m1_match_minute_none']}, G1_sync={dirty['n_goal1_synced_match_minute_none']}) | "
        f"missing_tablo={dirty['n_missing_tablo_stats']} | missing_ou={dirty['n_missing_over_under']}"
    )
    lines.append("=" * 116)

    # 1. Master Live v1 5-Tier Strategy Table
    lines.append("\n[1] MASTER LIVE v1 STRATEGIES (22 CURATED STRATEGIES — 5-TIER QA CLASSIFICATION)")
    strat_rows: List[List[str]] = []
    for s in master["strategies"]:
        if tier_filter and s["signal_class"] != tier_filter:
            continue
        m_all = s["metrics"]["overall"]
        m_disc = s["metrics"]["discovery"]
        m_oos = s["metrics"]["holdout_oos"]
        m_pure = s["metrics"]["pure_post_v3_oos"]
        slip = s.get("slippage") or {}
        slip_10 = (slip.get("odds_slippage_roi_pct") or {}).get("-0.10")
        q_pen = (slip.get("quarter_line_penalty") or {}).get("roi_pct")

        flags: List[str] = []
        if s["data_snooping_warning"]:
            flags.append("SNOOP")
        if s["overfit_risk_warning"] and not s["data_snooping_warning"]:
            flags.append("OVERFIT")
        if s["double_cliff_warning"]:
            flags.append("2xCLIFF")
        if s["line_shift_sensitive_warning"]:
            flags.append("LINE-0.25")
        if s["low_sample_warning"]:
            flags.append("LOW-N")
        if s["prematch_alert_dependency"]:
            flags.append("PM-ALERT")
        if s["lbdo_fragile_warning"]:
            flags.append("LBDO<0")

        tier_short = {
            LIVE_SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED: "CONFIRMED",
            LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE: "CANDIDATE",
            LIVE_SIGNAL_CLASS_EXPLORATORY_GRID: "EXP_GRID",
            LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED: "DATA_MINED",
        }.get(s["signal_class"], s["signal_class"])
        exec_short = {
            EXEC_TIER_HUMAN_STABLE: "HUMAN",
            EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL: "FAST_G1",
            EXEC_TIER_LATENCY_MODERATE_EVENT: "MOD_RED",
        }.get(s["execution_latency_tier"], s["execution_latency_tier"])

        strat_rows.append(
            [
                s["short_id"],
                tier_short,
                exec_short,
                f"{m_all['n_total']}({m_all['n_non_push']})",
                _fmt_pct(m_all["eff_wr_pct"]),
                _fmt_pct(m_all["subbet_wr_pct"]),
                _fmt_pct(m_all["roi_pct"], signed=True),
                _fmt_pct(m_disc["roi_pct"], signed=True),
                _fmt_pct(m_oos["roi_pct"], signed=True),
                _fmt_pct(m_pure["roi_pct"], signed=True),
                _fmt_num(s["oos_bh_fdr_q_gt50"], 3),
                _fmt_pct(slip_10, signed=True),
                _fmt_pct(q_pen, signed=True),
                ",".join(flags) if flags else "OK",
            ]
        )

    lines.append(
        _render_ascii_table(
            [
                "ID", "QA Tier", "Exec", "N(Dec)", "EffWR", "SubWR", "ALL ROI",
                "DISC", "OOS", "PureV3", "q_FDR", "Slp-0.10", "Ln-0.25", "Guardrails",
            ],
            strat_rows,
            right_align=[3, 4, 5, 6, 7, 8, 9, 10, 11, 12],
        )
    )

    # 2. Confirmed Avoidance Guardrails (ANTI_L1..L4)
    lines.append("\n[2] CONFIRMED AVOIDANCE GUARDRAILS (LIVE_CONFIRMED_AVOIDANCE_GUARDRAIL — MANDATORY AVOID)")
    anti_rows: List[List[str]] = []
    for a in master["anti_signals"]:
        ma = a["metrics"]["overall"]
        md = a["metrics"]["discovery"]
        mo = a["metrics"]["holdout_oos"]
        anti_rows.append(
            [
                a["short_id"],
                a["checkpoint"],
                f"{ma['n_total']}({ma['n_non_push']})",
                _fmt_pct(ma["eff_wr_pct"]),
                _fmt_pct(ma["roi_pct"], signed=True),
                _fmt_num(ma["profit_units"], 2, signed=True) + "u",
                _fmt_pct(md["roi_pct"], signed=True),
                _fmt_pct(mo["roi_pct"], signed=True),
                str(ma.get("positive_days", "-")),
                a["description"],
            ]
        )
    lines.append(
        _render_ascii_table(
            ["ID", "CP", "N(Dec)", "EffWR", "ALL ROI", "Profit", "DISC", "OOS", "+Days", "Mandatory Rule"],
            anti_rows,
            right_align=[2, 3, 4, 5, 6, 7, 8],
        )
    )

    # 3. Core Live Portfolios (1-Bet / Match)
    lines.append("\n[3] CORE LIVE PORTFOLIOS (1-BET/MATCH DEDUP + SAME-SIDE CONFLUENCE + CONFLICT SUPPRESSION)")
    p_rows: List[List[str]] = []
    for pname in ("P_STABLE_M20", "P_CORE_3", "P_CORE_4", "P_CONFLUENCE_5"):
        if pname not in portfolios:
            continue
        p = portfolios[pname]
        ma = p["metrics"]["overall"]
        mo = p["metrics"]["holdout_oos"]
        mp = p["metrics"]["pure_post_v3_oos"]
        slip_10 = ((p.get("slippage") or {}).get("odds_slippage_roi_pct") or {}).get("-0.10")
        p_rows.append(
            [
                pname,
                f"{ma['n_total']}({ma['n_non_push']})",
                str(p["n_same_side_confluence"]),
                str(p["n_opposite_side_conflicts"]),
                _fmt_pct(ma["eff_wr_pct"]),
                _fmt_pct(ma["roi_pct"], signed=True),
                _fmt_num(ma["profit_units"], 2, signed=True) + "u",
                _fmt_num(ma["max_dd_units"], 2) + "u",
                f"{mo['n_total']} | {_fmt_pct(mo['eff_wr_pct'])} | {_fmt_pct(mo['roi_pct'], signed=True)}",
                f"{mp['n_total']} | {_fmt_pct(mp['eff_wr_pct'])} | {_fmt_pct(mp['roi_pct'], signed=True)}",
                _fmt_pct(slip_10, signed=True),
            ]
        )
    lines.append(
        _render_ascii_table(
            ["Portfolio", "N(Dec)", "Confl", "Conf", "EffWR", "ALL ROI", "Profit", "MaxDD", "Holdout OOS", "Pure Post-v3 OOS", "Slp-0.10"],
            p_rows,
            right_align=[1, 2, 3, 4, 5, 6, 7, 10],
        )
    )

    # 4. Pillar L2 Pooled drop_vs_rise & Pillar L3 Summary (if computed)
    if "pillar_l2" in report:
        l2_pool = report["pillar_l2"]["pooled_intra_live_drop_vs_rise"]
        lines.append("\n[4] PILLAR L2 — POOLED INTRA-LIVE DROP-VS-RISE (5 NON-OVERLAPPING SEGMENTS, eps=0.01)")
        dvr_rows: List[List[str]] = []
        for pat_key, label in (
            ("eps010_equal_sym", "equal_sym"),
            ("eps010_drop_gt_rise", "drop_gt_rise"),
            ("eps010_rise_gt_drop", "rise_gt_drop"),
            ("decomp_mdrv_pos_vig_down", "mdrv_pos (vig down)"),
            ("decomp_mdrv_neg_vig_up", "mdrv_neg (vig up)"),
        ):
            item = l2_pool["follow"].get(pat_key)
            if not item:
                continue
            ma = item["overall"]
            mo = item["holdout_oos"]
            dvr_rows.append(
                [
                    label,
                    f"{ma['n_total']}({ma['n_non_push']})",
                    _fmt_num(ma["avg_odds"], 3),
                    _fmt_pct(ma["eff_wr_pct"]),
                    _fmt_pct(ma["subbet_wr_pct"]),
                    _fmt_num(ma["edge_subbet_vs_novig_pp"], 2, signed=True) + " pp",
                    _fmt_pct(ma["roi_pct"], signed=True),
                    _fmt_pct(mo["roi_pct"], signed=True),
                ]
            )
        lines.append(
            _render_ascii_table(
                ["Pattern / Decomp", "N(Dec)", "AvgO", "EffWR", "SubWR", "Edge_sub", "ALL ROI", "OOS ROI"],
                dvr_rows,
                right_align=[1, 2, 3, 4, 5, 6, 7],
            )
        )
        z_all = l2_pool.get("rise_gt_drop_vs_equal_sym_z_overall") or {}
        z_oos = l2_pool.get("rise_gt_drop_vs_equal_sym_z_oos") or {}
        lines.append(
            f"  rise_gt_drop vs equal_sym: ALL diff={_fmt_num(z_all.get('diff_pp'), 2, signed=True)}pp "
            f"(z={z_all.get('z_score')}, p={z_all.get('p_value')}) | "
            f"OOS diff={_fmt_num(z_oos.get('diff_pp'), 2, signed=True)}pp "
            f"(z={z_oos.get('z_score')}, p={z_oos.get('p_value')})"
        )

    if "pillar_l3" in report:
        cal = report["pillar_l3"]["dislocation"]["calibration_discovery_only"]
        lines.append(
            f"\n[5] PILLAR L3 — DISLOCATION CALIBRATION (Discovery N={cal['overall']['n_obs_disc']}): "
            f"alpha*={cal['overall']['alpha_star']} (RMSE={cal['overall']['rmse_alpha_star']} vs lin {cal['overall']['rmse_alpha_1']}) | "
            f"level={cal['score_level']['alpha_star']} | non_level={cal['score_nonlevel']['alpha_star']}"
        )

    # 5. Pillar L4 Diagnostic Lock Notice
    lines.append(f"\n[6] PILLAR L4 STATUS: {l4['status']} (deployable_for_staking={l4['deployable_for_staking']})")
    lines.append(f"  {l4['warning']}")
    lines.append("=" * 116)
    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m src.analysis.live_analysis",
        description="Offline Live Match Asian Handicap Analysis Engine (Milestone 2 — 0 Supabase queries).",
    )
    parser.add_argument(
        "--input-json",
        type=str,
        default="pipeline_state/dataset_live_full.json",
        help="Path to offline dataset_live_full.json (default: pipeline_state/dataset_live_full.json).",
    )
    parser.add_argument(
        "--exclude-reversal-anomalies",
        action="store_true",
        help="Exclude the 15 score-reversal anomaly matches from primary split metrics (default: False).",
    )
    parser.add_argument(
        "--tier",
        type=str,
        default=None,
        choices=list(VALID_LIVE_SIGNAL_CLASSES),
        help="Optional QA tier filter for the Master Live v1 strategy table.",
    )
    parser.add_argument(
        "--no-pillars",
        action="store_true",
        help="Skip full Pillar L1/L2/L3 breakdowns for faster Master v1 + Portfolio reporting.",
    )
    parser.add_argument(
        "--json-out",
        type=str,
        default=None,
        help="Optional output path to write the full structured JSON report.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Offline CLI entry point for Live Match analysis."""
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    dataset = load_live_dataset_from_json(args.input_json)
    report = analyze_live_matches(
        dataset["matches"],
        exclude_score_reversal_anomaly=bool(args.exclude_reversal_anomalies),
        include_pillars=not bool(args.no_pillars),
        include_slippage=True,
    )
    print(format_live_terminal_report(report, source_label=args.input_json, tier_filter=args.tier))
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
