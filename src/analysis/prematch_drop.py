"""
Pre-Match Odds Drop & 3-Point Trajectory Analysis Module
(`PRE_5H` -> `PRE_1H` -> `PRE_10M`, plus backward-compatible `PRE_5H` -> `PRE_10M`).

Production statistical engine for evaluating pre-match Asian Handicap odds
movements from 5 hours before kickoff (`PRE_5H`), through 1 hour before kickoff
(`PRE_1H`, pre-lineup vs post-lineup split), to 10 minutes before kickoff
(`PRE_10M`), with optional `PRE_30M` checkpoint support. Implements:

- Deterministic `odds_snapshots` deduplication per `(const_id, checkpoint_tag)`.
- Strict apple-to-apple handicap line matching across 2 points (`PRE_5H`, `PRE_10M`)
  and 3 points (`PRE_5H`, `PRE_1H`, `PRE_10M`):
  `exact_same_main_line_all_3`, `main_shifted_but_L5h_in_all_3`,
  `main_shifted_other_3pt_overlap_line`, `no_3pt_overlap_shifted_far`.
- Additive 3-segment movement decomposition (`PRE_5H -> PRE_1H`, `PRE_1H -> PRE_10M`,
  and cumulative `PRE_5H -> PRE_10M`) with exact additivity invariants:
  `delta_5h_1h + delta_1h_10m == delta_5h_10m` and
  `delta_novig_5h_1h_pp + delta_novig_1h_10m_pp == delta_novig_5h_10m_pp`.
- Exhaustive 4-pattern 3-point trajectory partitioning (`monotonic_drop`,
  `early_drop_hold`, `late_lineup_drop` with 2 subtypes, `early_drop_rebound`),
  plus `active_late` (`monotonic_drop + late_lineup_drop`) vs `early_only`
  (`early_drop_hold + early_drop_rebound`).
- Strict `movement_group` classification with hard isolation of `both_drop`
  and Draw No Bet (`L = 0.00`).
- Asian Handicap settlement & statistical metrics powered by the canonical
  `src.rules.base.settle_asian_handicap_outcome` function (Effective Win Rate,
  Strict Win Rate, Any-Win Rate, flat-stake ROI/Yield, Brier Score, 95% Wilson
  Score CI, one- and two-proportion Z-tests), including Home vs Away asymmetry
  and Fading evaluation (`fade_eff_win_rate_pct`, `fade_roi_pct`).
- 4 Mandatory QA Anti-Overfitting & Data Integrity Guardrails:
  1. Strict `score_source = "external_api"` default (True FT 90'); explicit
     `M50 TRUNCATION BIAS WARNING` banner for `all` / `1xbet_fallback` / M50
     counterfactual diagnostic.
  2. Explicit separation of `STRUCTURAL_CANDIDATE` vs `EXPLORATORY_GRID_RANGE`
     with `overfit_risk_warning = True` on all grid-scanned optimal ranges until
     out-of-sample `external_api` sample reaches `N >= 1,000`.
  3. Market efficiency guardrail (`BALANCED_MARKET_EFFICIENCY_WARNING`) on
     `balanced->balanced` / `balanced->balanced->balanced` when evaluating
     Follow `giving_drop`.
  4. Home vs Away segmentation and Fading metrics (`fade_roi_pct`,
     `fade_eff_win_rate_pct`) across perspectives, trajectories, and transitions.

CLI usage:
    python3 -m src.analysis.prematch_drop --mode trajectory --source external_api
    python3 -m src.analysis.prematch_drop --mode cumulative --source external_api
    python3 -m src.analysis.prematch_drop --mode trajectory --json-file pipeline_state/dataset_prematch_trajectory.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from src.config import AppConfig
from src.db.repository import (
    DATASET_COMPLETENESS_FULL,
    DATASET_COMPLETENESS_PARTIAL,
    DATASET_COMPLETENESS_PREMATCH_ONLY,
    LIVE_ALLOWED_COMPLETENESS,
    PREMATCH_ALLOWED_COMPLETENESS,
    DatabaseRepository,
    SupabaseRepository,
    filter_matches_by_completeness,
    filter_matches_for_live_analysis,
    filter_matches_for_prematch_analysis,
)
from src.rules.base import settle_asian_handicap_outcome

# =============================================================================
# Statistical & QA Guardrail Constants
# =============================================================================

Z_95: float = 1.959963984540054
EPSILON: float = 1e-9

MIN_DECIDED_SAMPLE_PER_BUCKET: int = 30
MIN_EXTERNAL_API_TOTAL_SAMPLE: int = 150
MIN_OOS_VALIDATION_SAMPLE: int = 1000

VALID_SCORE_SOURCES: Tuple[str, ...] = ("external_api", "all", "1xbet_fallback")
VALID_ANALYSIS_MODES: Tuple[str, ...] = ("trajectory", "cumulative")

SIGNAL_CLASS_STRUCTURAL: str = "STRUCTURAL_CANDIDATE"
SIGNAL_CLASS_EXPLORATORY_GRID: str = "EXPLORATORY_GRID_RANGE"

LOW_SAMPLE_WARNING_BADGE: str = "LOW SAMPLE SIZE — DO NOT DEPLOY FOR LIVE STAKING"

OVERFIT_RISK_WARNING_BADGE: str = (
    "EXPLORATORY — MULTI-WEEK OOS REQUIRED (N >= 1,000 external_api)"
)

BALANCED_MARKET_EFFICIENCY_WARNING: str = (
    "BALANCED_MARKET_EFFICIENCY_WARNING: Efficient top-tier market "
    "(`balanced->balanced`). Historical Follow `giving_drop` loses here "
    "(-12.75% to -24.96% ROI); avoid blind Follow `giving_drop` or evaluate "
    "Fade `receiving_drop` instead."
)

M50_BIAS_WARNING_BANNER: str = (
    "M50 TRUNCATION BIAS WARNING: Subset includes `1xbet_fallback` scores "
    "captured around HARD_CUTOFF_MINUTE=50 (NOT Full-Time 90'). "
    "M50 truncation introduces severe systematic bias against Favorites "
    "(`giving_drop`) and artificially inflates Underdogs (`receiving_drop`). "
    "Use `--source external_api` for True FT 90' ground-truth evaluation."
)

TRAJECTORY_CHECKPOINT_TAGS: Tuple[str, ...] = ("PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M")

TRAJECTORY_PATTERNS: Tuple[str, ...] = (
    "monotonic_drop",
    "early_drop_hold",
    "late_lineup_drop",
    "early_drop_rebound",
)

MAIN_LINE_SHIFT_PATTERNS: Tuple[str, ...] = (
    "no_shift",
    "early_shift_only",
    "late_shift_only",
    "shift_rebound_opposite",
    "two_stage_same_dir",
)

# Bin specifications: (label, min_exclusive, max_inclusive_or_None)
DELTA_ODDS_BINS: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0.00, 0.05]", 0.00, 0.05),
    ("(0.05, 0.10]", 0.05, 0.10),
    ("(0.10, 0.20]", 0.10, 0.20),
    ("(0.20, 0.35]", 0.20, 0.35),
    ("> 0.35", 0.35, None),
)

PCT_DROP_BINS: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0%, 3%]", 0.0, 3.0),
    ("(3%, 6%]", 3.0, 6.0),
    ("(6%, 10%]", 6.0, 10.0),
    ("(10%, 15%]", 10.0, 15.0),
    ("> 15%", 15.0, None),
)

DELTA_NOVIG_PP_BINS: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0, 2] pp", 0.0, 2.0),
    ("(2, 4] pp", 2.0, 4.0),
    ("(4, 7] pp", 4.0, 7.0),
    ("> 7 pp", 7.0, None),
)

TRAJECTORY_DELTA_NOVIG_PP_BINS: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0.0, 1.5] pp", 0.0, 1.5),
    ("(1.5, 3.0] pp", 1.5, 3.0),
    ("(3.0, 5.0] pp", 3.0, 5.0),
    ("> 5.0 pp", 5.0, None),
)

DEFAULT_DELTA_ODDS_GRID: Tuple[float, ...] = (
    0.00, 0.02, 0.03, 0.04, 0.05, 0.06, 0.08, 0.10, 0.12,
    0.15, 0.18, 0.20, 0.25, 0.30, 0.35, 0.50, 1.00,
)

DEFAULT_PCT_DROP_GRID: Tuple[float, ...] = (
    0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0,
    10.0, 12.0, 15.0, 20.0, 30.0,
)

TRAJECTORY_DELTA_ODDS_GRID: Tuple[float, ...] = (
    0.00, 0.01, 0.02, 0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09, 0.10,
    0.12, 0.14, 0.15, 0.16, 0.18, 0.20, 0.22, 0.25, 0.30, 0.35, 0.40,
    0.50, 1.00,
)

TRAJECTORY_PCT_DROP_GRID: Tuple[float, ...] = (
    0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0,
    12.0, 15.0, 18.0, 20.0, 30.0, 40.0,
)

TRAJECTORY_NOVIG_PP_GRID: Tuple[float, ...] = (
    0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0,
    8.0, 10.0, 15.0, 20.0,
)

BALANCE_TRANSITIONS: Tuple[str, ...] = (
    "balanced->balanced",
    "skewed->balanced",
    "balanced->skewed",
    "skewed->skewed",
)

CONTINUOUS_AH_OUTCOME_TARGET: Dict[str, float] = {
    "win": 1.00,
    "half_win": 0.75,
    "push": 0.50,
    "half_lose": 0.25,
    "lose": 0.00,
}

DECIDED_AH_WEIGHT_AND_TARGET: Dict[str, Tuple[float, float]] = {
    "win": (1.0, 1.0),
    "half_win": (0.5, 1.0),
    "push": (0.0, 0.5),
    "half_lose": (0.5, 0.0),
    "lose": (1.0, 0.0),
}


# =============================================================================
# Core Mathematical & Statistical Primitives
# =============================================================================


def _parse_iso_datetime(value: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp (or datetime) into a timezone-aware UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def compute_novig_and_margin(odds_home: float, odds_away: float) -> Tuple[float, float, float]:
    """
    Compute fair no-vig probabilities and bookmaker overround margin (%).

    Returns:
        `(prob_home_novig, prob_away_novig, margin_pct)` where
        `prob_home_novig + prob_away_novig == 1.0` strictly.

    Raises:
        ValueError: If either decimal odds is `<= 1.0` or non-finite.
    """
    oh = float(odds_home)
    oa = float(odds_away)
    if not (math.isfinite(oh) and math.isfinite(oa)) or oh <= 1.0 or oa <= 1.0:
        raise ValueError(f"Decimal odds must be finite and > 1.0, got home={odds_home!r}, away={odds_away!r}")

    raw_h = 1.0 / oh
    raw_a = 1.0 / oa
    raw_sum = raw_h + raw_a
    prob_h = raw_h / raw_sum
    prob_a = 1.0 - prob_h
    margin_pct = (raw_sum - 1.0) * 100.0
    return prob_h, prob_a, margin_pct


def wilson_ci_95(
    successes: float,
    trials: int,
    z: float = Z_95,
) -> Tuple[Optional[float], Optional[float]]:
    """
    Compute the 95% Wilson Score confidence interval in percentage points `[low, high]`.

    Safely returns `(None, None)` when `trials <= 0` to prevent division by zero.
    """
    if trials <= 0:
        return (None, None)
    p = max(0.0, min(1.0, float(successes) / float(trials)))
    z2 = z * z
    denom = 1.0 + z2 / trials
    center = (p + z2 / (2.0 * trials)) / denom
    half_width = (z * math.sqrt((p * (1.0 - p)) / trials + z2 / (4.0 * trials * trials))) / denom
    low = max(0.0, center - half_width) * 100.0
    high = min(1.0, center + half_width) * 100.0
    return (round(low, 2), round(high, 2))


def two_proportion_z_test(
    k1: float,
    n1: int,
    k2: float,
    n2: int,
) -> Dict[str, Optional[float]]:
    """
    Two-sided two-proportion Z-test comparing `p1 = k1/n1` against `p2 = k2/n2`.

    Returns dict with `diff_pp`, `z_score`, and `p_value` (or `None` when undefined).
    """
    if n1 <= 0 or n2 <= 0:
        return {"diff_pp": None, "z_score": None, "p_value": None}
    p1 = max(0.0, min(1.0, float(k1) / float(n1)))
    p2 = max(0.0, min(1.0, float(k2) / float(n2)))
    diff_pp = round((p1 - p2) * 100.0, 2)
    p_pool = max(0.0, min(1.0, (float(k1) + float(k2)) / float(n1 + n2)))
    var = p_pool * (1.0 - p_pool) * (1.0 / n1 + 1.0 / n2)
    if var <= 0.0:
        return {"diff_pp": diff_pp, "z_score": 0.0, "p_value": 1.0}
    z_score = (p1 - p2) / math.sqrt(var)
    p_value = math.erfc(abs(z_score) / math.sqrt(2.0))
    return {
        "diff_pp": diff_pp,
        "z_score": round(z_score, 4),
        "p_value": round(p_value, 4),
    }


def compute_flat_stake_pnl(outcome: str, odds_10m: float) -> float:
    """
    Compute 1.0-unit flat-stake profit/loss for an Asian Handicap settlement outcome.

    Raises:
        ValueError: If `outcome` is invalid or `odds_10m <= 1.0`.
    """
    odds = float(odds_10m)
    if not math.isfinite(odds) or odds <= 1.0:
        raise ValueError(f"odds_10m must be finite and > 1.0, got {odds_10m!r}")
    if outcome == "win":
        return odds - 1.0
    if outcome == "half_win":
        return 0.5 * (odds - 1.0)
    if outcome == "push":
        return 0.0
    if outcome == "half_lose":
        return -0.5
    if outcome == "lose":
        return -1.0
    raise ValueError(f"Unsupported Asian Handicap outcome: {outcome!r}")


def evaluate_sample_size_guardrail(
    n_non_push: int,
    total_external_api_count: Optional[int] = None,
) -> Tuple[bool, List[str]]:
    """
    Evaluate mandatory QA sample-size guardrails.

    Warning is active if:
      - `n_non_push < 30` (insufficient decided samples in the bucket/group), OR
      - `total_external_api_count is not None and total_external_api_count < 150`.
    """
    reasons: List[str] = []
    if n_non_push < MIN_DECIDED_SAMPLE_PER_BUCKET:
        reasons.append(f"n_non_push ({n_non_push}) < {MIN_DECIDED_SAMPLE_PER_BUCKET}")
    if (
        total_external_api_count is not None
        and total_external_api_count < MIN_EXTERNAL_API_TOTAL_SAMPLE
    ):
        reasons.append(
            f"total_external_api ({total_external_api_count}) < {MIN_EXTERNAL_API_TOTAL_SAMPLE}"
        )
    return (len(reasons) > 0, reasons)


def evaluate_overfit_risk_guardrail(
    signal_class: str,
    total_external_api_count: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Evaluate QA Guardrail #2 (Anti-Overfitting / Grid-Scan Data-Snooping).

    Separates structural hypotheses (`STRUCTURAL_CANDIDATE`) from grid-scanned
    interval cutoffs (`EXPLORATORY_GRID_RANGE`). All `EXPLORATORY_GRID_RANGE`
    outputs carry `overfit_risk_warning = True` until out-of-sample `external_api`
    volume reaches `MIN_OOS_VALIDATION_SAMPLE` (`N >= 1,000`).
    """
    if signal_class not in (SIGNAL_CLASS_STRUCTURAL, SIGNAL_CLASS_EXPLORATORY_GRID):
        raise ValueError(
            f"signal_class must be {SIGNAL_CLASS_STRUCTURAL!r} or "
            f"{SIGNAL_CLASS_EXPLORATORY_GRID!r}, got {signal_class!r}"
        )

    is_grid = signal_class == SIGNAL_CLASS_EXPLORATORY_GRID
    oos_insufficient = (
        total_external_api_count is None
        or total_external_api_count < MIN_OOS_VALIDATION_SAMPLE
    )
    overfit_warning = is_grid and oos_insufficient
    return {
        "signal_class": signal_class,
        "overfit_risk_warning": overfit_warning,
        "overfit_risk_warning_badge": OVERFIT_RISK_WARNING_BADGE if overfit_warning else None,
        "oos_validation_target_n": MIN_OOS_VALIDATION_SAMPLE,
        "multi_week_oos_required": oos_insufficient,
    }


def evaluate_market_efficiency_guardrail(
    balance_transition: Optional[str],
    strategy: str = "follow_giving_drop",
) -> Optional[str]:
    """
    Evaluate QA Guardrail #3 (Market Efficiency Tier Warning).

    Emits `BALANCED_MARKET_EFFICIENCY_WARNING` when evaluating Follow
    `giving_drop` on efficient top-tier markets (`balanced->balanced` or
    `balanced->balanced->balanced`).
    """
    if (
        strategy == "follow_giving_drop"
        and balance_transition in ("balanced->balanced", "balanced->balanced->balanced")
    ):
        return BALANCED_MARKET_EFFICIENCY_WARNING
    return None


# =============================================================================
# Snapshot Deduplication, Line Matching & Movement Classification
# =============================================================================


def deduplicate_snapshot_rows(
    rows: Sequence[Mapping[str, Any]],
) -> Dict[Tuple[int, str], List[Dict[str, Any]]]:
    """
    Deterministically deduplicate raw `odds_snapshots` per `(const_id, checkpoint_tag)`.

    Rule (from `pipeline_state/01_analisis.md` Section 6.A):
      1. Group rows by `(const_id, checkpoint_tag)`.
      2. Within each group, group by `captured_at` timestamp (UTC) and select
         the batch with the latest `captured_at`.
      3. Within that latest batch, ensure uniqueness per `handicap_line`
         (rounded to 2 dp) by retaining the row with the highest `id`
         (falling back to the last occurrence if `id` is absent).
      4. Sort rows ascending by `handicap_line`.
    """
    grouped: Dict[Tuple[int, str], List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)
    for idx, raw_row in enumerate(rows):
        if raw_row.get("const_id") is None or raw_row.get("checkpoint_tag") is None:
            continue
        key = (int(raw_row["const_id"]), str(raw_row["checkpoint_tag"]))
        grouped[key].append((idx, dict(raw_row)))

    deduped: Dict[Tuple[int, str], List[Dict[str, Any]]] = {}
    epoch_min = datetime.min.replace(tzinfo=timezone.utc)

    for key, indexed_rows in grouped.items():
        by_batch: Dict[datetime, List[Tuple[int, Dict[str, Any]]]] = defaultdict(list)
        for idx, row in indexed_rows:
            ts = _parse_iso_datetime(row.get("captured_at")) or epoch_min
            by_batch[ts].append((idx, row))

        latest_ts = max(by_batch.keys())
        latest_batch = by_batch[latest_ts]

        by_line: Dict[float, Tuple[int, int, Dict[str, Any]]] = {}
        for idx, row in latest_batch:
            if row.get("handicap_line") is None:
                continue
            line_val = round(float(row["handicap_line"]), 2)
            row_id = int(row["id"]) if row.get("id") is not None else -1
            existing = by_line.get(line_val)
            if existing is None or (row_id, idx) > (existing[0], existing[1]):
                by_line[line_val] = (row_id, idx, row)

        cleaned = [item[2] for _, item in sorted(by_line.items(), key=lambda kv: kv[0])]
        if cleaned:
            deduped[key] = cleaned

    return deduped


def _select_main_row(window_rows: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Identify the single main balanced row in a deduplicated snapshot window."""
    if not window_rows:
        raise ValueError("Snapshot window cannot be empty.")
    flagged = [dict(r) for r in window_rows if bool(r.get("is_main_balanced"))]
    candidates = flagged if flagged else [dict(r) for r in window_rows]
    return min(
        candidates,
        key=lambda r: (
            abs(float(r["odds_home"]) - float(r["odds_away"])),
            abs(float(r["handicap_line"])),
        ),
    )


def _normalize_window_row(row: Mapping[str, Any]) -> Dict[str, Any]:
    """Normalize a snapshot row into canonical numeric types."""
    oh = float(row["odds_home"])
    oa = float(row["odds_away"])
    prob_h, _, margin = compute_novig_and_margin(oh, oa)
    line = round(float(row["handicap_line"]), 2)
    odds_diff = round(abs(oh - oa), 4)
    label = row.get("market_balance_label")
    if not label:
        label = "balanced" if (odds_diff <= 0.25 and margin <= 7.0) else "skewed"
    return {
        "handicap_line": line,
        "market_source": str(row.get("market_source") or "unknown"),
        "odds_home": round(oh, 4),
        "odds_away": round(oa, 4),
        "odds_diff": odds_diff,
        "margin_pct": round(float(row.get("margin_pct", margin)), 2),
        "prob_home_novig": round(prob_h, 4),
        "is_main_balanced": bool(row.get("is_main_balanced", False)),
        "market_balance_label": str(label),
    }


def classify_movement_group(
    ref_handicap_line: float,
    odds_home_5h: float,
    odds_away_5h: float,
    odds_home_10m: float,
    odds_away_10m: float,
) -> Dict[str, Any]:
    """
    Classify the pre-match odds movement on an identical `ref_handicap_line` (Home perspective).

    Guarantees strict isolation:
      - `both_drop_*` NEVER leaks into `giving_drop` or `receiving_drop`.
      - Draw No Bet (`ref_handicap_line == 0.0`) NEVER leaks into `giving_drop` or `receiving_drop`.
    """
    prob_h_5h, _, margin_5h = compute_novig_and_margin(odds_home_5h, odds_away_5h)
    prob_h_10m, _, margin_10m = compute_novig_and_margin(odds_home_10m, odds_away_10m)

    prob_h_5h_r = round(prob_h_5h, 4)
    prob_a_5h_r = round(1.0 - prob_h_5h_r, 4)
    prob_h_10m_r = round(prob_h_10m, 4)
    prob_a_10m_r = round(1.0 - prob_h_10m_r, 4)

    delta_h = round(float(odds_home_5h) - float(odds_home_10m), 4)
    delta_a = round(float(odds_away_5h) - float(odds_away_10m), 4)
    pct_h = round((delta_h / float(odds_home_5h)) * 100.0, 4)
    pct_a = round((delta_a / float(odds_away_5h)) * 100.0, 4)
    dn_h_pp = round((prob_h_10m_r - prob_h_5h_r) * 100.0, 2)
    dn_a_pp = round((prob_a_10m_r - prob_a_5h_r) * 100.0, 2)

    line = round(float(ref_handicap_line), 2)
    home_dropped = delta_h > EPSILON
    away_dropped = delta_a > EPSILON
    home_rose = delta_h < -EPSILON
    away_rose = delta_a < -EPSILON

    if dn_h_pp > EPSILON:
        novig_side: Optional[str] = "home"
    elif dn_a_pp > EPSILON:
        novig_side = "away"
    else:
        novig_side = None

    def _role_for_side(side: Optional[str]) -> Optional[str]:
        if side is None:
            return None
        if abs(line) <= EPSILON:
            return "dnb"
        if side == "home":
            return "giving_handicap" if line < 0.0 else "receiving_handicap"
        return "giving_handicap" if line > 0.0 else "receiving_handicap"

    novig_role = _role_for_side(novig_side)

    dropped_side: Optional[str] = None
    dropped_role: Optional[str] = None
    movement_group: str

    if abs(line) <= EPSILON:
        # Draw No Bet (L = 0.00): strictly separated from giving/receiving
        if home_dropped and away_dropped:
            dropped_side = "both"
            dropped_role = "dnb" if novig_side is not None else None
            movement_group = "both_drop_dnb_novig_up" if novig_side is not None else "both_drop_novig_flat"
        elif home_dropped:
            dropped_side = "home"
            dropped_role = "dnb"
            movement_group = "dnb_home_drop"
        elif away_dropped:
            dropped_side = "away"
            dropped_role = "dnb"
            movement_group = "dnb_away_drop"
        elif home_rose or away_rose:
            movement_group = "dnb_both_rose"
        else:
            movement_group = "dnb_unchanged"
    else:
        # Handicap line != 0.00
        if home_dropped and away_dropped:
            # Strict both_drop isolation: never enters giving_drop / receiving_drop
            dropped_side = "both"
            if novig_role == "giving_handicap":
                dropped_role = "giving_handicap"
                movement_group = "both_drop_giving_novig_up"
            elif novig_role == "receiving_handicap":
                dropped_role = "receiving_handicap"
                movement_group = "both_drop_receiving_novig_up"
            else:
                dropped_role = None
                movement_group = "both_drop_novig_flat"
        elif home_dropped:
            dropped_side = "home"
            dropped_role = "giving_handicap" if line < 0.0 else "receiving_handicap"
            movement_group = "giving_drop" if line < 0.0 else "receiving_drop"
        elif away_dropped:
            dropped_side = "away"
            dropped_role = "giving_handicap" if line > 0.0 else "receiving_handicap"
            movement_group = "giving_drop" if line > 0.0 else "receiving_drop"
        elif home_rose or away_rose:
            movement_group = "both_rose"
        else:
            movement_group = "unchanged"

    # Extract convenience dropped-side metrics (for single-side drops or novig-strengthened both_drop)
    focus_side: Optional[str] = (
        dropped_side if dropped_side in ("home", "away") else (novig_side if dropped_side == "both" else None)
    )
    if focus_side == "home":
        ds_delta: Optional[float] = delta_h
        ds_pct: Optional[float] = pct_h
        ds_dn: Optional[float] = dn_h_pp
        ds_o5: Optional[float] = round(float(odds_home_5h), 4)
        ds_o10: Optional[float] = round(float(odds_home_10m), 4)
        ds_hdp: Optional[float] = line
    elif focus_side == "away":
        ds_delta = delta_a
        ds_pct = pct_a
        ds_dn = dn_a_pp
        ds_o5 = round(float(odds_away_5h), 4)
        ds_o10 = round(float(odds_away_10m), 4)
        ds_hdp = round(-line, 2) if abs(line) > EPSILON else 0.0
    else:
        ds_delta = None
        ds_pct = None
        ds_dn = None
        ds_o5 = None
        ds_o10 = None
        ds_hdp = None

    return {
        "odds_home_5h": round(float(odds_home_5h), 4),
        "odds_away_5h": round(float(odds_away_5h), 4),
        "odds_home_10m": round(float(odds_home_10m), 4),
        "odds_away_10m": round(float(odds_away_10m), 4),
        "margin_pct_5h": round(margin_5h, 2),
        "margin_pct_10m": round(margin_10m, 2),
        "prob_home_novig_5h": prob_h_5h_r,
        "prob_away_novig_5h": prob_a_5h_r,
        "prob_home_novig_10m": prob_h_10m_r,
        "prob_away_novig_10m": prob_a_10m_r,
        "delta_odds_home": delta_h,
        "delta_odds_away": delta_a,
        "pct_drop_home": pct_h,
        "pct_drop_away": pct_a,
        "delta_novig_home_pp": dn_h_pp,
        "delta_novig_away_pp": dn_a_pp,
        "movement_group": movement_group,
        "dropped_side": dropped_side,
        "dropped_role": dropped_role,
        "novig_strengthened_side": novig_side,
        "novig_strengthened_role": novig_role,
        "dropped_side_delta_odds": ds_delta,
        "dropped_side_pct_drop": ds_pct,
        "dropped_side_delta_novig_pp": ds_dn,
        "dropped_side_odds_5h": ds_o5,
        "dropped_side_odds_10m": ds_o10,
        "dropped_side_handicap": ds_hdp,
    }


def build_prematch_match_record(
    match: Mapping[str, Any],
    pre_5h_rows: Sequence[Mapping[str, Any]],
    pre_10m_rows: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """
    Build a standardized apple-to-apple analysis record for a finished match
    given its deduplicated `PRE_5H` and `PRE_10M` snapshot windows.
    """
    if not pre_5h_rows or not pre_10m_rows:
        raise ValueError("Both pre_5h_rows and pre_10m_rows must be non-empty.")

    main_5h = _select_main_row(pre_5h_rows)
    main_10m = _select_main_row(pre_10m_rows)

    win_5h = [_normalize_window_row(r) for r in pre_5h_rows]
    win_10m = [_normalize_window_row(r) for r in pre_10m_rows]

    map_5h = {r["handicap_line"]: r for r in win_5h}
    map_10m = {r["handicap_line"]: r for r in win_10m}

    l_5h = round(float(main_5h["handicap_line"]), 2)
    l_10m = round(float(main_10m["handicap_line"]), 2)
    main_line_shift = round(l_10m - l_5h, 2)

    lbl_5h = map_5h[l_5h]["market_balance_label"]
    lbl_10m = map_10m[l_10m]["market_balance_label"]
    balance_transition = f"{lbl_5h}->{lbl_10m}"

    # Timing calculations
    kickoff_dt = _parse_iso_datetime(match.get("kickoff_ts"))
    cap_5h_dt = _parse_iso_datetime(main_5h.get("captured_at"))
    cap_10m_dt = _parse_iso_datetime(main_10m.get("captured_at"))

    lead_5h_min = (
        round((kickoff_dt - cap_5h_dt).total_seconds() / 60.0, 2)
        if (kickoff_dt and cap_5h_dt)
        else None
    )
    lead_10m_min = (
        round((kickoff_dt - cap_10m_dt).total_seconds() / 60.0, 2)
        if (kickoff_dt and cap_10m_dt)
        else None
    )
    gap_minutes = (
        round((cap_10m_dt - cap_5h_dt).total_seconds() / 60.0, 2)
        if (cap_5h_dt and cap_10m_dt)
        else None
    )

    # Apple-to-apple line matching priority
    ref_line: Optional[float] = None
    ref_line_source: Optional[str] = None
    is_comparable_on_l5h = False

    if l_5h == l_10m and l_5h in map_10m:
        line_match_category = "exact_same_main_line"
        ref_line = l_5h
        ref_line_source = "L_5h_main"
        is_comparable_on_l5h = True
    elif l_5h in map_10m:
        line_match_category = "main_shifted_but_L5h_in_10m_window"
        ref_line = l_5h
        ref_line_source = "L_5h_in_10m_window"
        is_comparable_on_l5h = True
    else:
        common_lines = sorted(set(map_5h.keys()) & set(map_10m.keys()))
        if common_lines:
            ref_line = min(
                common_lines,
                key=lambda x: (abs(x - l_5h), abs(x - l_10m), abs(x)),
            )
            line_match_category = "main_shifted_other_overlap_line"
            ref_line_source = "common_neighbor_line"
            is_comparable_on_l5h = False
        else:
            line_match_category = "no_overlap_shifted_far"
            ref_line = None
            ref_line_source = None
            is_comparable_on_l5h = False

    tracking = match.get("tracking_state") if isinstance(match.get("tracking_state"), Mapping) else {}
    score_source = str(match.get("score_source") or "unknown")

    record: Dict[str, Any] = {
        "const_id": int(match["const_id"]),
        "league_id": match.get("league_id"),
        "league_name": match.get("league_name"),
        "country_name": match.get("country_name"),
        "home_team": match.get("home_team"),
        "away_team": match.get("away_team"),
        "kickoff_ts": match.get("kickoff_ts"),
        "score_source": score_source,
        "is_reliable_ft_score": score_source == "external_api",
        "final_score_home": match.get("final_score_home"),
        "final_score_away": match.get("final_score_away"),
        "tracking_last_score_home": tracking.get("last_score_home", match.get("tracking_last_score_home")),
        "tracking_last_score_away": tracking.get("last_score_away", match.get("tracking_last_score_away")),
        "pre_5h_captured_at": main_5h.get("captured_at"),
        "pre_10m_captured_at": main_10m.get("captured_at"),
        "lead_5h_minutes": lead_5h_min,
        "lead_10m_minutes": lead_10m_min,
        "gap_minutes": gap_minutes,
        "pre_5h_main_line": l_5h,
        "pre_10m_main_line": l_10m,
        "main_line_shift": main_line_shift,
        "pre_5h_main_balance_label": lbl_5h,
        "pre_10m_main_balance_label": lbl_10m,
        "balance_transition": balance_transition,
        "line_match_category": line_match_category,
        "is_comparable_apple_to_apple": ref_line is not None,
        "is_comparable_on_L5h": is_comparable_on_l5h,
        "ref_handicap_line": ref_line,
        "ref_line_source": ref_line_source,
        "pre_5h_window": win_5h,
        "pre_10m_window": win_10m,
    }

    if ref_line is not None:
        r5 = map_5h[ref_line]
        r10 = map_10m[ref_line]
        movement = classify_movement_group(
            ref_handicap_line=ref_line,
            odds_home_5h=r5["odds_home"],
            odds_away_5h=r5["odds_away"],
            odds_home_10m=r10["odds_home"],
            odds_away_10m=r10["odds_away"],
        )
        record.update(
            {
                "ref_market_source_5h": r5["market_source"],
                "ref_market_source_10m": r10["market_source"],
                "ref_balance_label_5h": r5["market_balance_label"],
                "ref_balance_label_10m": r10["market_balance_label"],
                **movement,
            }
        )
    else:
        record.update(
            {
                "ref_market_source_5h": None,
                "ref_market_source_10m": None,
                "ref_balance_label_5h": None,
                "ref_balance_label_10m": None,
                "odds_home_5h": None,
                "odds_away_5h": None,
                "odds_home_10m": None,
                "odds_away_10m": None,
                "margin_pct_5h": None,
                "margin_pct_10m": None,
                "prob_home_novig_5h": None,
                "prob_away_novig_5h": None,
                "prob_home_novig_10m": None,
                "prob_away_novig_10m": None,
                "delta_odds_home": None,
                "delta_odds_away": None,
                "pct_drop_home": None,
                "pct_drop_away": None,
                "delta_novig_home_pp": None,
                "delta_novig_away_pp": None,
                "movement_group": "no_overlap_line_shift",
                "dropped_side": None,
                "dropped_role": None,
                "novig_strengthened_side": None,
                "novig_strengthened_role": None,
                "dropped_side_delta_odds": None,
                "dropped_side_pct_drop": None,
                "dropped_side_delta_novig_pp": None,
                "dropped_side_odds_5h": None,
                "dropped_side_odds_10m": None,
                "dropped_side_handicap": None,
            }
        )

    return record


def build_records_from_raw_tables(
    matches: Sequence[Mapping[str, Any]],
    odds_snapshots: Sequence[Mapping[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Join finished matches with raw `odds_snapshots` (`PRE_5H` and `PRE_10M`),
    deduplicating snapshots deterministically and returning standardized records
    plus population audit metadata.
    """
    deduped = deduplicate_snapshot_rows(odds_snapshots)
    finished = [
        m
        for m in matches
        if m.get("status", "finished") == "finished"
        and m.get("final_score_home") is not None
        and m.get("final_score_away") is not None
    ]

    with_5h = 0
    with_10m = 0
    records: List[Dict[str, Any]] = []
    finished_by_source: Counter[str] = Counter()
    both_by_source: Counter[str] = Counter()

    for m in finished:
        cid = int(m["const_id"])
        src = str(m.get("score_source") or "unknown")
        finished_by_source[src] += 1
        rows_5h = deduped.get((cid, "PRE_5H"))
        rows_10m = deduped.get((cid, "PRE_10M"))
        if rows_5h:
            with_5h += 1
        if rows_10m:
            with_10m += 1
        if rows_5h and rows_10m:
            both_by_source[src] += 1
            records.append(build_prematch_match_record(m, rows_5h, rows_10m))

    metadata: Dict[str, Any] = {
        "total_finished_matches": len(finished),
        "finished_by_score_source": dict(finished_by_source),
        "finished_with_pre5h": with_5h,
        "finished_with_pre10m": with_10m,
        "finished_with_both_pre5h_pre10m": len(records),
        "finished_both_by_score_source": dict(both_by_source),
        "comparable_any_common_line": sum(1 for r in records if r.get("is_comparable_apple_to_apple")),
        "comparable_on_L5h": sum(1 for r in records if r.get("is_comparable_on_L5h")),
        "line_match_categories": dict(Counter(r["line_match_category"] for r in records)),
        "movement_group_counts": dict(Counter(r["movement_group"] for r in records)),
    }
    return records, metadata


# =============================================================================
# 3-Point Trajectory Builders (`PRE_5H` -> `PRE_1H` -> `PRE_10M`, opt. `PRE_30M`)
# =============================================================================


def classify_trajectory_pattern(
    odds_5h: float,
    odds_1h: float,
    odds_10m: float,
) -> Tuple[str, str]:
    """
    Partition a single side's 3-point odds trajectory `(O_5h, O_1h, O_10m)` into
    its exhaustive, mutually exclusive pattern and subtype.

    For net-drop sides (`O_10m < O_5h`):
      - `monotonic_drop`:     `O_5h > O_1h > O_10m`
      - `early_drop_hold`:    `O_5h > O_1h == O_10m`
      - `late_lineup_drop`:   `O_1h >= O_5h` and `O_10m < O_5h`
        * subtype `late_lineup_drop_from_flat` (`O_1h == O_5h`)
        * subtype `late_lineup_drop_after_early_rise` (`O_1h > O_5h`)
      - `early_drop_rebound`: `O_5h > O_10m > O_1h`

    For non-net-drop sides:
      - `net_rose`:           `O_10m > O_5h`
      - `net_unchanged`:      `O_10m == O_5h`
    """
    o5 = float(odds_5h)
    o1 = float(odds_1h)
    o10 = float(odds_10m)

    if o5 - o10 > EPSILON:
        if o5 - o1 > EPSILON:
            if o1 - o10 > EPSILON:
                return ("monotonic_drop", "monotonic_drop")
            if abs(o1 - o10) <= EPSILON:
                return ("early_drop_hold", "early_drop_hold")
            return ("early_drop_rebound", "early_drop_rebound")
        # o1 >= o5 and o10 < o5
        if abs(o1 - o5) <= EPSILON:
            return ("late_lineup_drop", "late_lineup_drop_from_flat")
        return ("late_lineup_drop", "late_lineup_drop_after_early_rise")

    if o10 - o5 > EPSILON:
        return ("net_rose", "net_rose")
    return ("net_unchanged", "net_unchanged")


def classify_main_line_shift_pattern(
    shift_5h_1h: float,
    shift_1h_10m: float,
) -> str:
    """
    Classify the 3-point `main_balanced_line` shift path `(L_5h -> L_1h -> L_10m)`
    into one of 5 mutually exclusive patterns.
    """
    s1 = float(shift_5h_1h)
    s2 = float(shift_1h_10m)
    z1 = abs(s1) <= EPSILON
    z2 = abs(s2) <= EPSILON
    if z1 and z2:
        return "no_shift"
    if not z1 and z2:
        return "early_shift_only"
    if z1 and not z2:
        return "late_shift_only"
    if s1 * s2 > 0.0:
        return "two_stage_same_dir"
    return "shift_rebound_opposite"


def _fmt_signed_line(line: float) -> str:
    """Format a handicap line with explicit sign for `main_line_path` strings."""
    if abs(line) <= EPSILON:
        return "0.00"
    return f"{line:+.2f}"


def build_trajectory_match_record(
    match: Mapping[str, Any],
    pre_5h_rows: Sequence[Mapping[str, Any]],
    pre_1h_rows: Sequence[Mapping[str, Any]],
    pre_10m_rows: Sequence[Mapping[str, Any]],
    pre_30m_rows: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Build a standardized 3-point apple-to-apple trajectory record
    (`PRE_5H` -> `PRE_1H` -> `PRE_10M`, with optional `PRE_30M`) for a finished match.

    Implements strict 3-point line matching priority:
      1. `exact_same_main_line_all_3`: `L_5h == L_1h == L_10m` (`ref_line_source="L_5h_main_all_3"`)
      2. `main_shifted_but_L5h_in_all_3`: `L_5h` present in all 3 windows (`ref_line_source="L_5h_in_all_3_windows"`)
      3. `main_shifted_other_3pt_overlap_line`: nearest common 3-point line to `(L_5h, L_1h, L_10m, 0)`
      4. `no_3pt_overlap_shifted_far`: no common line across all 3 windows (`is_comparable_3pt=False`)
    """
    if not pre_5h_rows or not pre_1h_rows or not pre_10m_rows:
        raise ValueError("pre_5h_rows, pre_1h_rows, and pre_10m_rows must all be non-empty.")

    main_5h = _select_main_row(pre_5h_rows)
    main_1h = _select_main_row(pre_1h_rows)
    main_10m = _select_main_row(pre_10m_rows)
    main_30m = _select_main_row(pre_30m_rows) if pre_30m_rows else None

    win_5h = [_normalize_window_row(r) for r in pre_5h_rows]
    win_1h = [_normalize_window_row(r) for r in pre_1h_rows]
    win_10m = [_normalize_window_row(r) for r in pre_10m_rows]
    win_30m = [_normalize_window_row(r) for r in pre_30m_rows] if pre_30m_rows else []

    map_5h = {r["handicap_line"]: r for r in win_5h}
    map_1h = {r["handicap_line"]: r for r in win_1h}
    map_10m = {r["handicap_line"]: r for r in win_10m}
    map_30m = {r["handicap_line"]: r for r in win_30m}

    l_5h = round(float(main_5h["handicap_line"]), 2)
    l_1h = round(float(main_1h["handicap_line"]), 2)
    l_10m = round(float(main_10m["handicap_line"]), 2)
    l_30m = round(float(main_30m["handicap_line"]), 2) if main_30m is not None else None

    shift_5h_1h = round(l_1h - l_5h, 2)
    shift_1h_10m = round(l_10m - l_1h, 2)
    shift_5h_10m = round(l_10m - l_5h, 2)
    shift_pattern = classify_main_line_shift_pattern(shift_5h_1h, shift_1h_10m)
    main_line_path = f"{_fmt_signed_line(l_5h)} -> {_fmt_signed_line(l_1h)} -> {_fmt_signed_line(l_10m)}"

    lbl_5h = map_5h[l_5h]["market_balance_label"]
    lbl_1h = map_1h[l_1h]["market_balance_label"]
    lbl_10m = map_10m[l_10m]["market_balance_label"]
    lbl_30m = map_30m[l_30m]["market_balance_label"] if l_30m is not None else None
    balance_transition_3pt = f"{lbl_5h}->{lbl_1h}->{lbl_10m}"
    balance_transition = f"{lbl_5h}->{lbl_10m}"

    # Timing calculations
    kickoff_dt = _parse_iso_datetime(match.get("kickoff_ts"))
    cap_5h_dt = _parse_iso_datetime(main_5h.get("captured_at"))
    cap_1h_dt = _parse_iso_datetime(main_1h.get("captured_at"))
    cap_30m_dt = _parse_iso_datetime(main_30m.get("captured_at")) if main_30m else None
    cap_10m_dt = _parse_iso_datetime(main_10m.get("captured_at"))

    def _diff_min(later: Optional[datetime], earlier: Optional[datetime]) -> Optional[float]:
        if later is None or earlier is None:
            return None
        return round((later - earlier).total_seconds() / 60.0, 2)

    # 3-Point Apple-to-Apple Line Matching Priority
    ref_line: Optional[float] = None
    ref_line_source: Optional[str] = None
    is_comparable_on_l5h = False

    if l_5h == l_1h == l_10m and l_5h in map_1h and l_5h in map_10m:
        line_match_cat_3pt = "exact_same_main_line_all_3"
        ref_line = l_5h
        ref_line_source = "L_5h_main_all_3"
        is_comparable_on_l5h = True
    elif l_5h in map_1h and l_5h in map_10m:
        line_match_cat_3pt = "main_shifted_but_L5h_in_all_3"
        ref_line = l_5h
        ref_line_source = "L_5h_in_all_3_windows"
        is_comparable_on_l5h = True
    else:
        common_3pt = sorted(set(map_5h.keys()) & set(map_1h.keys()) & set(map_10m.keys()))
        if common_3pt:
            ref_line = min(
                common_3pt,
                key=lambda x: (abs(x - l_5h), abs(x - l_1h), abs(x - l_10m), abs(x)),
            )
            line_match_cat_3pt = "main_shifted_other_3pt_overlap_line"
            ref_line_source = "common_3pt_neighbor_line"
            is_comparable_on_l5h = False
        else:
            line_match_cat_3pt = "no_3pt_overlap_shifted_far"
            ref_line = None
            ref_line_source = None
            is_comparable_on_l5h = False

    tracking = match.get("tracking_state") if isinstance(match.get("tracking_state"), Mapping) else {}
    score_source = str(match.get("score_source") or "unknown")
    ft_provider = tracking.get("ft_provider", match.get("ft_provider"))
    if score_source == "external_api" and ft_provider is None:
        ft_provider = "espn_original"

    track_sh = tracking.get("last_score_home", match.get("tracking_last_score_home"))
    track_sa = tracking.get("last_score_away", match.get("tracking_last_score_away"))
    m50_before = tracking.get("m50_score_before_backfill", match.get("m50_score_before_backfill"))
    if m50_before is None and track_sh is not None and track_sa is not None:
        m50_before = f"{track_sh}-{track_sa}"

    is_comp_3pt = ref_line is not None
    is_comp_4pt = is_comp_3pt and (ref_line in map_30m)

    record: Dict[str, Any] = {
        "const_id": int(match["const_id"]),
        "league_id": match.get("league_id"),
        "league_name": match.get("league_name"),
        "country_name": match.get("country_name"),
        "home_team": match.get("home_team"),
        "away_team": match.get("away_team"),
        "kickoff_ts": match.get("kickoff_ts"),
        "score_source": score_source,
        "is_reliable_ft_score": score_source == "external_api",
        "ft_provider": ft_provider,
        "ft_match_method": tracking.get("ft_match_method", match.get("ft_match_method")),
        "ft_similarity": tracking.get("ft_similarity", match.get("ft_similarity")),
        "went_to_extra_time_or_pens": bool(
            tracking.get("went_to_extra_time_or_pens", match.get("went_to_extra_time_or_pens", False))
        ),
        "final_score_home": match.get("final_score_home"),
        "final_score_away": match.get("final_score_away"),
        "tracking_last_score_home": track_sh,
        "tracking_last_score_away": track_sa,
        "m50_score_before_backfill": m50_before,
        "has_pre_30m": main_30m is not None,
        "pre_5h_captured_at": main_5h.get("captured_at"),
        "pre_1h_captured_at": main_1h.get("captured_at"),
        "pre_30m_captured_at": main_30m.get("captured_at") if main_30m else None,
        "pre_10m_captured_at": main_10m.get("captured_at"),
        "lead_5h_minutes": _diff_min(kickoff_dt, cap_5h_dt),
        "lead_1h_minutes": _diff_min(kickoff_dt, cap_1h_dt),
        "lead_30m_minutes": _diff_min(kickoff_dt, cap_30m_dt),
        "lead_10m_minutes": _diff_min(kickoff_dt, cap_10m_dt),
        "gap_5h_1h_minutes": _diff_min(cap_1h_dt, cap_5h_dt),
        "gap_1h_10m_minutes": _diff_min(cap_10m_dt, cap_1h_dt),
        "gap_5h_10m_minutes": _diff_min(cap_10m_dt, cap_5h_dt),
        "pre_5h_main_line": l_5h,
        "pre_1h_main_line": l_1h,
        "pre_30m_main_line": l_30m,
        "pre_10m_main_line": l_10m,
        "main_line_path": main_line_path,
        "main_line_shift_5h_1h": shift_5h_1h,
        "main_line_shift_1h_10m": shift_1h_10m,
        "main_line_shift_5h_10m": shift_5h_10m,
        "main_line_shift": shift_5h_10m,
        "main_line_shift_pattern": shift_pattern,
        "pre_5h_main_balance_label": lbl_5h,
        "pre_1h_main_balance_label": lbl_1h,
        "pre_30m_main_balance_label": lbl_30m,
        "pre_10m_main_balance_label": lbl_10m,
        "balance_transition_3pt": balance_transition_3pt,
        "balance_transition": balance_transition,
        "line_match_category_3pt": line_match_cat_3pt,
        "line_match_category": line_match_cat_3pt,
        "is_comparable_3pt": is_comp_3pt,
        "is_comparable_apple_to_apple": is_comp_3pt,
        "is_comparable_on_L5h": is_comparable_on_l5h,
        "is_comparable_4pt_with_30m": is_comp_4pt,
        "ref_handicap_line": ref_line,
        "ref_line_source": ref_line_source,
        "pre_5h_window": win_5h,
        "pre_1h_window": win_1h,
        "pre_30m_window": win_30m,
        "pre_10m_window": win_10m,
    }

    if ref_line is not None:
        r5 = map_5h[ref_line]
        r1 = map_1h[ref_line]
        r10 = map_10m[ref_line]
        r30 = map_30m.get(ref_line)

        seg1 = classify_movement_group(
            ref_handicap_line=ref_line,
            odds_home_5h=r5["odds_home"],
            odds_away_5h=r5["odds_away"],
            odds_home_10m=r1["odds_home"],
            odds_away_10m=r1["odds_away"],
        )
        seg2 = classify_movement_group(
            ref_handicap_line=ref_line,
            odds_home_5h=r1["odds_home"],
            odds_away_5h=r1["odds_away"],
            odds_home_10m=r10["odds_home"],
            odds_away_10m=r10["odds_away"],
        )
        cum = classify_movement_group(
            ref_handicap_line=ref_line,
            odds_home_5h=r5["odds_home"],
            odds_away_5h=r5["odds_away"],
            odds_home_10m=r10["odds_home"],
            odds_away_10m=r10["odds_away"],
        )

        tp_home, sub_home = classify_trajectory_pattern(
            r5["odds_home"], r1["odds_home"], r10["odds_home"]
        )
        tp_away, sub_away = classify_trajectory_pattern(
            r5["odds_away"], r1["odds_away"], r10["odds_away"]
        )

        focus_side: Optional[str] = (
            cum["dropped_side"]
            if cum["dropped_side"] in ("home", "away")
            else (cum["novig_strengthened_side"] if cum["dropped_side"] == "both" else None)
        )

        if focus_side == "home":
            ds_o5: Optional[float] = cum["odds_home_5h"]
            ds_o1: Optional[float] = seg1["odds_home_10m"]
            ds_o30: Optional[float] = r30["odds_home"] if r30 else None
            ds_o10: Optional[float] = cum["odds_home_10m"]
            ds_d1: Optional[float] = seg1["delta_odds_home"]
            ds_d2: Optional[float] = seg2["delta_odds_home"]
            ds_dc: Optional[float] = cum["delta_odds_home"]
            ds_p1: Optional[float] = seg1["pct_drop_home"]
            ds_p2: Optional[float] = seg2["pct_drop_home"]
            ds_pc: Optional[float] = cum["pct_drop_home"]
            ds_nv1: Optional[float] = seg1["delta_novig_home_pp"]
            ds_nv2: Optional[float] = seg2["delta_novig_home_pp"]
            ds_nvc: Optional[float] = cum["delta_novig_home_pp"]
            traj_pat: Optional[str] = tp_home if tp_home in TRAJECTORY_PATTERNS else None
            traj_sub: Optional[str] = sub_home if tp_home in TRAJECTORY_PATTERNS else None
        elif focus_side == "away":
            ds_o5 = cum["odds_away_5h"]
            ds_o1 = seg1["odds_away_10m"]
            ds_o30 = r30["odds_away"] if r30 else None
            ds_o10 = cum["odds_away_10m"]
            ds_d1 = seg1["delta_odds_away"]
            ds_d2 = seg2["delta_odds_away"]
            ds_dc = cum["delta_odds_away"]
            ds_p1 = seg1["pct_drop_away"]
            ds_p2 = seg2["pct_drop_away"]
            ds_pc = cum["pct_drop_away"]
            ds_nv1 = seg1["delta_novig_away_pp"]
            ds_nv2 = seg2["delta_novig_away_pp"]
            ds_nvc = cum["delta_novig_away_pp"]
            traj_pat = tp_away if tp_away in TRAJECTORY_PATTERNS else None
            traj_sub = sub_away if tp_away in TRAJECTORY_PATTERNS else None
        else:
            ds_o5 = ds_o1 = ds_o30 = ds_o10 = None
            ds_d1 = ds_d2 = ds_dc = None
            ds_p1 = ds_p2 = ds_pc = None
            ds_nv1 = ds_nv2 = ds_nvc = None
            traj_pat = traj_sub = None

        if ds_dc is not None and abs(ds_dc) > EPSILON and ds_d1 is not None and ds_d2 is not None:
            early_share: Optional[float] = round(ds_d1 / ds_dc, 4)
            late_share: Optional[float] = round(ds_d2 / ds_dc, 4)
        else:
            early_share = None
            late_share = None

        record.update(
            {
                "ref_market_source_5h": r5["market_source"],
                "ref_market_source_1h": r1["market_source"],
                "ref_market_source_10m": r10["market_source"],
                "ref_balance_label_5h": r5["market_balance_label"],
                "ref_balance_label_1h": r1["market_balance_label"],
                "ref_balance_label_10m": r10["market_balance_label"],
                "odds_home_5h": cum["odds_home_5h"],
                "odds_away_5h": cum["odds_away_5h"],
                "odds_home_1h": seg1["odds_home_10m"],
                "odds_away_1h": seg1["odds_away_10m"],
                "odds_home_30m": r30["odds_home"] if r30 else None,
                "odds_away_30m": r30["odds_away"] if r30 else None,
                "odds_home_10m": cum["odds_home_10m"],
                "odds_away_10m": cum["odds_away_10m"],
                "margin_pct_5h": cum["margin_pct_5h"],
                "margin_pct_1h": seg1["margin_pct_10m"],
                "margin_pct_10m": cum["margin_pct_10m"],
                "prob_home_novig_5h": cum["prob_home_novig_5h"],
                "prob_away_novig_5h": cum["prob_away_novig_5h"],
                "prob_home_novig_1h": seg1["prob_home_novig_10m"],
                "prob_away_novig_1h": seg1["prob_away_novig_10m"],
                "prob_home_novig_10m": cum["prob_home_novig_10m"],
                "prob_away_novig_10m": cum["prob_away_novig_10m"],
                # Segment 1: PRE_5H -> PRE_1H
                "delta_5h_1h_home": seg1["delta_odds_home"],
                "delta_5h_1h_away": seg1["delta_odds_away"],
                "pct_drop_5h_1h_home": seg1["pct_drop_home"],
                "pct_drop_5h_1h_away": seg1["pct_drop_away"],
                "delta_novig_5h_1h_home_pp": seg1["delta_novig_home_pp"],
                "delta_novig_5h_1h_away_pp": seg1["delta_novig_away_pp"],
                "movement_group_5h_1h": seg1["movement_group"],
                "dropped_side_5h_1h": seg1["dropped_side"],
                "dropped_role_5h_1h": seg1["dropped_role"],
                # Segment 2: PRE_1H -> PRE_10M
                "delta_1h_10m_home": seg2["delta_odds_home"],
                "delta_1h_10m_away": seg2["delta_odds_away"],
                "pct_drop_1h_10m_home": seg2["pct_drop_home"],
                "pct_drop_1h_10m_away": seg2["pct_drop_away"],
                "delta_novig_1h_10m_home_pp": seg2["delta_novig_home_pp"],
                "delta_novig_1h_10m_away_pp": seg2["delta_novig_away_pp"],
                "movement_group_1h_10m": seg2["movement_group"],
                "dropped_side_1h_10m": seg2["dropped_side"],
                "dropped_role_1h_10m": seg2["dropped_role"],
                # Cumulative: PRE_5H -> PRE_10M (+ 2-pt compatibility aliases)
                "delta_5h_10m_home": cum["delta_odds_home"],
                "delta_5h_10m_away": cum["delta_odds_away"],
                "pct_drop_5h_10m_home": cum["pct_drop_home"],
                "pct_drop_5h_10m_away": cum["pct_drop_away"],
                "delta_novig_5h_10m_home_pp": cum["delta_novig_home_pp"],
                "delta_novig_5h_10m_away_pp": cum["delta_novig_away_pp"],
                "delta_odds_home": cum["delta_odds_home"],
                "delta_odds_away": cum["delta_odds_away"],
                "pct_drop_home": cum["pct_drop_home"],
                "pct_drop_away": cum["pct_drop_away"],
                "delta_novig_home_pp": cum["delta_novig_home_pp"],
                "delta_novig_away_pp": cum["delta_novig_away_pp"],
                "movement_group": cum["movement_group"],
                "movement_group_5h_10m": cum["movement_group"],
                "dropped_side": cum["dropped_side"],
                "dropped_role": cum["dropped_role"],
                "novig_strengthened_side": cum["novig_strengthened_side"],
                "novig_strengthened_role": cum["novig_strengthened_role"],
                "dropped_side_handicap": cum["dropped_side_handicap"],
                "dropped_side_odds_5h": ds_o5,
                "dropped_side_odds_1h": ds_o1,
                "dropped_side_odds_30m": ds_o30,
                "dropped_side_odds_10m": ds_o10,
                "dropped_side_delta_5h_1h": ds_d1,
                "dropped_side_delta_1h_10m": ds_d2,
                "dropped_side_delta_5h_10m": ds_dc,
                "dropped_side_delta_odds": ds_dc,
                "dropped_side_pct_drop_5h_1h": ds_p1,
                "dropped_side_pct_drop_1h_10m": ds_p2,
                "dropped_side_pct_drop_5h_10m": ds_pc,
                "dropped_side_pct_drop": ds_pc,
                "dropped_side_delta_novig_5h_1h_pp": ds_nv1,
                "dropped_side_delta_novig_1h_10m_pp": ds_nv2,
                "dropped_side_delta_novig_5h_10m_pp": ds_nvc,
                "dropped_side_delta_novig_pp": ds_nvc,
                "early_share_of_total_drop": early_share,
                "late_share_of_total_drop": late_share,
                "trajectory_pattern": traj_pat,
                "trajectory_subtype": traj_sub,
                "trajectory_pattern_home": tp_home,
                "trajectory_pattern_away": tp_away,
            }
        )
    else:
        record.update(
            {
                "ref_market_source_5h": None,
                "ref_market_source_1h": None,
                "ref_market_source_10m": None,
                "ref_balance_label_5h": None,
                "ref_balance_label_1h": None,
                "ref_balance_label_10m": None,
                "odds_home_5h": None,
                "odds_away_5h": None,
                "odds_home_1h": None,
                "odds_away_1h": None,
                "odds_home_30m": None,
                "odds_away_30m": None,
                "odds_home_10m": None,
                "odds_away_10m": None,
                "margin_pct_5h": None,
                "margin_pct_1h": None,
                "margin_pct_10m": None,
                "prob_home_novig_5h": None,
                "prob_away_novig_5h": None,
                "prob_home_novig_1h": None,
                "prob_away_novig_1h": None,
                "prob_home_novig_10m": None,
                "prob_away_novig_10m": None,
                "delta_5h_1h_home": None,
                "delta_5h_1h_away": None,
                "pct_drop_5h_1h_home": None,
                "pct_drop_5h_1h_away": None,
                "delta_novig_5h_1h_home_pp": None,
                "delta_novig_5h_1h_away_pp": None,
                "movement_group_5h_1h": "no_3pt_overlap_line_shift",
                "dropped_side_5h_1h": None,
                "dropped_role_5h_1h": None,
                "delta_1h_10m_home": None,
                "delta_1h_10m_away": None,
                "pct_drop_1h_10m_home": None,
                "pct_drop_1h_10m_away": None,
                "delta_novig_1h_10m_home_pp": None,
                "delta_novig_1h_10m_away_pp": None,
                "movement_group_1h_10m": "no_3pt_overlap_line_shift",
                "dropped_side_1h_10m": None,
                "dropped_role_1h_10m": None,
                "delta_5h_10m_home": None,
                "delta_5h_10m_away": None,
                "pct_drop_5h_10m_home": None,
                "pct_drop_5h_10m_away": None,
                "delta_novig_5h_10m_home_pp": None,
                "delta_novig_5h_10m_away_pp": None,
                "delta_odds_home": None,
                "delta_odds_away": None,
                "pct_drop_home": None,
                "pct_drop_away": None,
                "delta_novig_home_pp": None,
                "delta_novig_away_pp": None,
                "movement_group": "no_3pt_overlap_line_shift",
                "movement_group_5h_10m": "no_3pt_overlap_line_shift",
                "dropped_side": None,
                "dropped_role": None,
                "novig_strengthened_side": None,
                "novig_strengthened_role": None,
                "dropped_side_handicap": None,
                "dropped_side_odds_5h": None,
                "dropped_side_odds_1h": None,
                "dropped_side_odds_30m": None,
                "dropped_side_odds_10m": None,
                "dropped_side_delta_5h_1h": None,
                "dropped_side_delta_1h_10m": None,
                "dropped_side_delta_5h_10m": None,
                "dropped_side_delta_odds": None,
                "dropped_side_pct_drop_5h_1h": None,
                "dropped_side_pct_drop_1h_10m": None,
                "dropped_side_pct_drop_5h_10m": None,
                "dropped_side_pct_drop": None,
                "dropped_side_delta_novig_5h_1h_pp": None,
                "dropped_side_delta_novig_1h_10m_pp": None,
                "dropped_side_delta_novig_5h_10m_pp": None,
                "dropped_side_delta_novig_pp": None,
                "early_share_of_total_drop": None,
                "late_share_of_total_drop": None,
                "trajectory_pattern": None,
                "trajectory_subtype": None,
                "trajectory_pattern_home": None,
                "trajectory_pattern_away": None,
            }
        )

    return record


def build_trajectory_records_from_raw_tables(
    matches: Sequence[Mapping[str, Any]],
    odds_snapshots: Sequence[Mapping[str, Any]],
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Join finished matches with raw `odds_snapshots` (`PRE_5H`, `PRE_1H`,
    optional `PRE_30M`, and `PRE_10M`), deduplicating deterministically and
    returning 3-point trajectory records plus population audit metadata.
    """
    deduped = deduplicate_snapshot_rows(odds_snapshots)
    finished = [
        m
        for m in matches
        if m.get("status", "finished") == "finished"
        and m.get("final_score_home") is not None
        and m.get("final_score_away") is not None
    ]

    with_5h = 0
    with_1h = 0
    with_30m = 0
    with_10m = 0
    records: List[Dict[str, Any]] = []
    finished_by_source: Counter[str] = Counter()
    complete_3pt_by_source: Counter[str] = Counter()

    for m in finished:
        cid = int(m["const_id"])
        src = str(m.get("score_source") or "unknown")
        finished_by_source[src] += 1
        rows_5h = deduped.get((cid, "PRE_5H"))
        rows_1h = deduped.get((cid, "PRE_1H"))
        rows_30m = deduped.get((cid, "PRE_30M"))
        rows_10m = deduped.get((cid, "PRE_10M"))
        if rows_5h:
            with_5h += 1
        if rows_1h:
            with_1h += 1
        if rows_30m:
            with_30m += 1
        if rows_10m:
            with_10m += 1
        if rows_5h and rows_1h and rows_10m:
            complete_3pt_by_source[src] += 1
            records.append(
                build_trajectory_match_record(
                    match=m,
                    pre_5h_rows=rows_5h,
                    pre_1h_rows=rows_1h,
                    pre_10m_rows=rows_10m,
                    pre_30m_rows=rows_30m,
                )
            )

    metadata: Dict[str, Any] = {
        "total_finished_matches": len(finished),
        "finished_by_score_source": dict(finished_by_source),
        "finished_with_pre5h": with_5h,
        "finished_with_pre1h": with_1h,
        "finished_with_pre30m": with_30m,
        "finished_with_pre10m": with_10m,
        "finished_with_complete_3pt": len(records),
        "finished_with_complete_4pt": sum(1 for r in records if r.get("has_pre_30m")),
        "finished_3pt_by_score_source": dict(complete_3pt_by_source),
        "comparable_3pt": sum(1 for r in records if r.get("is_comparable_3pt")),
        "comparable_on_L5h": sum(1 for r in records if r.get("is_comparable_on_L5h")),
        "line_match_categories_3pt": dict(
            Counter(r["line_match_category_3pt"] for r in records)
        ),
        "movement_group_counts_5h_10m": dict(Counter(r["movement_group"] for r in records)),
        "movement_group_counts_5h_1h": dict(
            Counter(r["movement_group_5h_1h"] for r in records)
        ),
        "movement_group_counts_1h_10m": dict(
            Counter(r["movement_group_1h_10m"] for r in records)
        ),
        "trajectory_pattern_counts": dict(
            Counter(r["trajectory_pattern"] for r in records if r.get("trajectory_pattern"))
        ),
    }
    return records, metadata


# =============================================================================
# Data Loaders (Supabase Repository & Local JSON)
# =============================================================================


def load_dataset_from_json(path: str | Path) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Load prematch drop dataset from a local JSON file.

    Supports both:
      1. Pre-extracted dataset JSON (`pipeline_state/dataset_prematch_drop.json`)
         containing `{"metadata": ..., "matches": [...]}`.
      2. Raw fixture JSON containing `{"matches": [...], "odds_snapshots": [...]}`.
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Dataset JSON file not found: {file_path}")

    payload = json.loads(file_path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return [dict(item) for item in payload], {"source": str(file_path)}

    if not isinstance(payload, dict):
        raise ValueError(f"Unexpected JSON root type in {file_path}: {type(payload).__name__}")

    if "odds_snapshots" in payload and "matches" in payload:
        records, meta = build_records_from_raw_tables(
            matches=payload["matches"],
            odds_snapshots=payload["odds_snapshots"],
        )
        meta["source"] = str(file_path)
        return records, meta

    if "matches" in payload and isinstance(payload["matches"], list):
        meta = dict(payload.get("metadata") or {})
        meta.setdefault("source", str(file_path))
        return [dict(item) for item in payload["matches"]], meta

    raise ValueError(
        f"JSON file {file_path} must contain 'matches' (and optionally 'odds_snapshots')."
    )


def load_dataset_from_repository(
    repository: DatabaseRepository,
    score_source: str = "external_api",
    dataset_completeness: Optional[Sequence[str]] = PREMATCH_ALLOWED_COMPLETENESS,
    include_unlabeled: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Load finished matches and `PRE_5H`/`PRE_10M` snapshots directly from a
    `DatabaseRepository` (`SupabaseRepository` or `InMemoryRepository`).

    Filters by `dataset_completeness` (default: `('full_complete', 'prematch_only')`
    so pre-match models combine both full-complete and prematch-only matches while
    excluding `'partial'` records).
    """
    if score_source not in VALID_SCORE_SOURCES:
        raise ValueError(
            f"score_source must be one of {VALID_SCORE_SOURCES}, got {score_source!r}"
        )

    # Fetch all finished matches so population breakdown and external_api count are exact.
    finished_matches = repository.list_finished_matches(score_source=None)
    eligible_matches = filter_matches_by_completeness(
        finished_matches,
        allowed_completeness=dataset_completeness,
        include_unlabeled=include_unlabeled,
    )
    if score_source != "all":
        target_matches = [m for m in eligible_matches if m.get("score_source") == score_source]
    else:
        target_matches = eligible_matches

    const_ids = [int(m["const_id"]) for m in target_matches if m.get("const_id") is not None]
    snapshots = (
        repository.list_odds_snapshots(
            checkpoint_tags=["PRE_5H", "PRE_10M"],
            const_ids=const_ids,
        )
        if const_ids
        else []
    )

    records, meta = build_records_from_raw_tables(target_matches, snapshots)

    # Attach full finished population breakdown across score sources and dataset_completeness
    all_finished_counts = Counter(
        str(m.get("score_source") or "unknown")
        for m in eligible_matches
        if m.get("final_score_home") is not None and m.get("final_score_away") is not None
    )
    completeness_counts = Counter(
        str((m.get("tracking_state") or {}).get("dataset_completeness") or "unlabeled")
        for m in target_matches
    )
    meta["source"] = "supabase_repository"
    meta["dataset_completeness_filter"] = (
        list(dataset_completeness) if dataset_completeness is not None else None
    )
    meta["by_dataset_completeness"] = dict(completeness_counts)
    meta["all_finished_matches_in_db"] = sum(all_finished_counts.values())
    meta["all_finished_by_score_source"] = dict(all_finished_counts)
    return records, meta


def load_dataset_from_supabase(
    config: Optional[AppConfig] = None,
    score_source: str = "external_api",
    dataset_completeness: Optional[Sequence[str]] = PREMATCH_ALLOWED_COMPLETENESS,
    include_unlabeled: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Load prematch drop dataset directly from Supabase using `.env` credentials."""
    cfg = config or AppConfig.from_env()
    if not cfg.supabase_url or not cfg.supabase_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_KEY must be set in environment or .env "
            "to load directly from Supabase (or pass --json-file for offline mode)."
        )
    repo = SupabaseRepository(cfg.supabase_url, cfg.supabase_key)
    return load_dataset_from_repository(
        repo,
        score_source=score_source,
        dataset_completeness=dataset_completeness,
        include_unlabeled=include_unlabeled,
    )


def load_trajectory_dataset_from_json(
    path: str | Path,
    include_excluded_fallback: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Load 3-point trajectory dataset (`PRE_5H -> PRE_1H -> PRE_10M`) from a local JSON file.

    Supports both:
      1. Pre-extracted trajectory JSON (`pipeline_state/dataset_prematch_trajectory.json`)
         with `{"metadata": ..., "matches": [...], "excluded_1xbet_fallback_matches": [...]}`.
      2. Raw fixture JSON with `{"matches": [...], "odds_snapshots": [...]}`.
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Trajectory dataset JSON file not found: {file_path}")

    payload = json.loads(file_path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        return [dict(item) for item in payload], {"source": str(file_path)}

    if not isinstance(payload, dict):
        raise ValueError(f"Unexpected JSON root type in {file_path}: {type(payload).__name__}")

    if "odds_snapshots" in payload and "matches" in payload:
        records, meta = build_trajectory_records_from_raw_tables(
            matches=payload["matches"],
            odds_snapshots=payload["odds_snapshots"],
        )
        meta["source"] = str(file_path)
        return records, meta

    if "matches" in payload and isinstance(payload["matches"], list):
        meta = dict(payload.get("metadata") or {})
        meta.setdefault("source", str(file_path))
        records = [dict(item) for item in payload["matches"]]
        if include_excluded_fallback and isinstance(
            payload.get("excluded_1xbet_fallback_matches"), list
        ):
            records.extend(
                dict(item) for item in payload["excluded_1xbet_fallback_matches"]
            )
        return records, meta

    raise ValueError(
        f"JSON file {file_path} must contain 'matches' (and optionally 'odds_snapshots')."
    )


def load_trajectory_dataset_from_repository(
    repository: DatabaseRepository,
    score_source: str = "external_api",
    dataset_completeness: Optional[Sequence[str]] = PREMATCH_ALLOWED_COMPLETENESS,
    include_unlabeled: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Load finished matches and 3/4-point snapshots (`PRE_5H`, `PRE_1H`, `PRE_30M`, `PRE_10M`)
    directly from a `DatabaseRepository` (`SupabaseRepository` or `InMemoryRepository`),
    filtered by `dataset_completeness` (default: `('full_complete', 'prematch_only')`).
    """
    if score_source not in VALID_SCORE_SOURCES:
        raise ValueError(
            f"score_source must be one of {VALID_SCORE_SOURCES}, got {score_source!r}"
        )

    finished_matches = repository.list_finished_matches(score_source=None)
    eligible_matches = filter_matches_by_completeness(
        finished_matches,
        allowed_completeness=dataset_completeness,
        include_unlabeled=include_unlabeled,
    )
    if score_source != "all":
        target_matches = [m for m in eligible_matches if m.get("score_source") == score_source]
    else:
        target_matches = eligible_matches

    const_ids = [int(m["const_id"]) for m in target_matches if m.get("const_id") is not None]
    snapshots = (
        repository.list_odds_snapshots(
            checkpoint_tags=list(TRAJECTORY_CHECKPOINT_TAGS),
            const_ids=const_ids,
        )
        if const_ids
        else []
    )

    records, meta = build_trajectory_records_from_raw_tables(target_matches, snapshots)

    all_finished_counts = Counter(
        str(m.get("score_source") or "unknown")
        for m in eligible_matches
        if m.get("final_score_home") is not None and m.get("final_score_away") is not None
    )
    completeness_counts = Counter(
        str((m.get("tracking_state") or {}).get("dataset_completeness") or "unlabeled")
        for m in target_matches
    )
    meta["source"] = "supabase_repository"
    meta["dataset_completeness_filter"] = (
        list(dataset_completeness) if dataset_completeness is not None else None
    )
    meta["by_dataset_completeness"] = dict(completeness_counts)
    meta["all_finished_matches_in_db"] = sum(all_finished_counts.values())
    meta["all_finished_by_score_source"] = dict(all_finished_counts)
    return records, meta


def load_trajectory_dataset_from_supabase(
    config: Optional[AppConfig] = None,
    score_source: str = "external_api",
    dataset_completeness: Optional[Sequence[str]] = PREMATCH_ALLOWED_COMPLETENESS,
    include_unlabeled: bool = True,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Load 3-point trajectory dataset directly from Supabase using `.env` credentials."""
    cfg = config or AppConfig.from_env()
    if not cfg.supabase_url or not cfg.supabase_key:
        raise RuntimeError(
            "SUPABASE_URL and SUPABASE_KEY must be set in environment or .env "
            "to load directly from Supabase (or pass --json-file for offline mode)."
        )
    repo = SupabaseRepository(cfg.supabase_url, cfg.supabase_key)
    return load_trajectory_dataset_from_repository(
        repo,
        score_source=score_source,
        dataset_completeness=dataset_completeness,
        include_unlabeled=include_unlabeled,
    )


# =============================================================================
# Core Evaluation Engine (Asian Handicap Metrics, Bins & Optimal Range)
# =============================================================================


SideResolver = Callable[[Mapping[str, Any]], Optional[str]]


def _opposite_side(side: Optional[str]) -> Optional[str]:
    if side == "home":
        return "away"
    if side == "away":
        return "home"
    return None


def _resolve_favorite_side(record: Mapping[str, Any]) -> Optional[str]:
    line = record.get("ref_handicap_line")
    if line is None:
        return None
    line_f = float(line)
    if line_f < -EPSILON:
        return "home"
    if line_f > EPSILON:
        return "away"
    return None


def _resolve_underdog_side(record: Mapping[str, Any]) -> Optional[str]:
    line = record.get("ref_handicap_line")
    if line is None:
        return None
    line_f = float(line)
    if line_f < -EPSILON:
        return "away"
    if line_f > EPSILON:
        return "home"
    return None


def _resolve_dropped_or_novig_side(record: Mapping[str, Any]) -> Optional[str]:
    side = record.get("dropped_side")
    if side in ("home", "away"):
        return str(side)
    nv = record.get("novig_strengthened_side")
    if nv in ("home", "away"):
        return str(nv)
    return None


def _make_segment_side_resolver(segment: str) -> SideResolver:
    """Return a SideResolver for `'5h_10m'`, `'5h_1h'`, or `'1h_10m'`."""
    if segment == "5h_10m":
        return _resolve_dropped_or_novig_side

    side_key = f"dropped_side_{segment}"
    dn_h_key = f"delta_novig_{segment}_home_pp"
    dn_a_key = f"delta_novig_{segment}_away_pp"

    def _resolver(record: Mapping[str, Any]) -> Optional[str]:
        side = record.get(side_key)
        if side in ("home", "away"):
            return str(side)
        if side == "both":
            dn_h = record.get(dn_h_key)
            dn_a = record.get(dn_a_key)
            if dn_h is not None and float(dn_h) > EPSILON:
                return "home"
            if dn_a is not None and float(dn_a) > EPSILON:
                return "away"
        return None

    return _resolver


def _make_segment_metric_extractor(segment: str, metric_kind: str) -> Callable[[Mapping[str, Any]], Optional[float]]:
    """
    Build a value extractor for a segment (`'5h_10m'`, `'5h_1h'`, `'1h_10m'`)
    and metric kind (`'delta'`, `'pct'`, `'novig'`).
    """
    resolver = _make_segment_side_resolver(segment)

    def _extract(record: Mapping[str, Any]) -> Optional[float]:
        side = resolver(record)
        if side not in ("home", "away"):
            return None
        if metric_kind == "delta":
            val = record.get(f"delta_{segment}_{side}")
            if val is None and segment == "5h_10m":
                val = record.get(f"delta_odds_{side}")
        elif metric_kind == "pct":
            val = record.get(f"pct_drop_{segment}_{side}")
            if val is None and segment == "5h_10m":
                val = record.get(f"pct_drop_{side}")
        elif metric_kind == "novig":
            val = record.get(f"delta_novig_{segment}_{side}_pp")
            if val is None and segment == "5h_10m":
                val = record.get(f"delta_novig_{side}_pp")
        else:
            raise ValueError(f"Unsupported metric_kind: {metric_kind!r}")
        return float(val) if val is not None else None

    return _extract


def _extract_side_features(
    record: Mapping[str, Any],
    side: str,
    use_m50_score: bool = False,
    segment: str = "5h_10m",
    odds_checkpoint: str = "10m",
) -> Dict[str, Any]:
    """Extract settlement outcome, PnL, odds, no-vig probability, and drop deltas for a side."""
    if use_m50_score:
        sh = record.get("tracking_last_score_home")
        sa = record.get("tracking_last_score_away")
    else:
        sh = record.get("final_score_home")
        sa = record.get("final_score_away")

    if sh is None or sa is None:
        raise ValueError(f"Missing score for const_id={record.get('const_id')}")

    ref_line = float(record["ref_handicap_line"])
    outcome = settle_asian_handicap_outcome(side, ref_line, int(sh), int(sa))

    odds_start_tag = "1h" if segment == "1h_10m" else "5h"
    odds_eval_tag = "1h" if odds_checkpoint == "1h" else "10m"

    odds_start = float(record[f"odds_{side}_{odds_start_tag}"])
    odds_eval = float(record[f"odds_{side}_{odds_eval_tag}"])
    prob_eval = float(record[f"prob_{side}_novig_{odds_eval_tag}"])

    if segment == "5h_10m":
        delta_odds = float(record.get(f"delta_5h_10m_{side}", record[f"delta_odds_{side}"]))
        pct_drop = float(record.get(f"pct_drop_5h_10m_{side}", record[f"pct_drop_{side}"]))
        delta_novig_pp = float(
            record.get(f"delta_novig_5h_10m_{side}_pp", record[f"delta_novig_{side}_pp"])
        )
    else:
        delta_odds = float(record[f"delta_{segment}_{side}"])
        pct_drop = float(record[f"pct_drop_{segment}_{side}"])
        delta_novig_pp = float(record[f"delta_novig_{segment}_{side}_pp"])

    pnl = compute_flat_stake_pnl(outcome, odds_eval)
    return {
        "outcome": outcome,
        "pnl": pnl,
        "odds_5h": odds_start,
        "odds_10m": odds_eval,
        "prob_10m": prob_eval,
        "delta_odds": delta_odds,
        "pct_drop": pct_drop,
        "delta_novig_pp": delta_novig_pp,
    }


def evaluate_records(
    records: Sequence[Mapping[str, Any]],
    side_resolver: SideResolver = _resolve_dropped_or_novig_side,
    total_external_api_count: Optional[int] = None,
    use_m50_score: bool = False,
    segment: str = "5h_10m",
    odds_checkpoint: str = "10m",
    fade: bool = False,
) -> Dict[str, Any]:
    """
    Evaluate a collection of comparable match records on Asian Handicap metrics.

    Supports Follow (`fade=False`) and Fade (`fade=True`, betting the opposite
    side at the same checkpoint), as well as multi-segment (`5h_10m`, `5h_1h`,
    `1h_10m`) and checkpoint odds (`10m` vs `1h`).

    Safely handles empty collections (`N = 0`) and all-push collections
    (`N > 0, N_dec = 0`) without raising `ZeroDivisionError`.
    Always attaches `sample_size_warning` per QA Section 5.3.C guardrails.
    """
    evaluated: List[Dict[str, Any]] = []
    for rec in records:
        is_comp = rec.get("is_comparable_3pt")
        if is_comp is None:
            is_comp = rec.get("is_comparable_apple_to_apple")
        if not is_comp or rec.get("ref_handicap_line") is None:
            continue
        side = side_resolver(rec)
        if side not in ("home", "away"):
            continue
        bet_side = _opposite_side(side) if fade else side
        if bet_side not in ("home", "away"):
            continue
        evaluated.append(
            _extract_side_features(
                rec,
                bet_side,
                use_m50_score=use_m50_score,
                segment=segment,
                odds_checkpoint=odds_checkpoint,
            )
        )

    n_total = len(evaluated)
    counts = Counter(item["outcome"] for item in evaluated)
    w = counts["win"]
    hw = counts["half_win"]
    p = counts["push"]
    hl = counts["half_lose"]
    l = counts["lose"]
    n_non_push = w + hw + hl + l
    eff_wins = float(w) + 0.5 * float(hw)
    subbet_denom = float(w) + 0.5 * float(hw) + 0.5 * float(hl) + float(l)

    warn_flag, warn_reasons = evaluate_sample_size_guardrail(
        n_non_push=n_non_push,
        total_external_api_count=total_external_api_count,
    )

    if n_total == 0:
        return {
            "n_total": 0,
            "win": 0,
            "half_win": 0,
            "push": 0,
            "half_lose": 0,
            "lose": 0,
            "n_non_push": 0,
            "effective_wins": 0.0,
            "effective_win_rate_pct": None,
            "effective_win_rate_ci95_pct": [None, None],
            "subbet_win_rate_pct": None,
            "strict_full_win_rate_non_push_pct": None,
            "strict_full_win_rate_total_pct": None,
            "any_win_rate_pct": None,
            "any_win_rate_ci95_pct": [None, None],
            "flat_stake_profit_units": 0.0,
            "roi_yield_pct": None,
            "roi_non_push_pct": None,
            "avg_odds_5h": None,
            "avg_odds_10m": None,
            "avg_prob_novig_10m_pct": None,
            "avg_implied_breakeven_pct": None,
            "edge_eff_vs_novig_pp": None,
            "edge_subbet_vs_novig_pp": None,
            "brier_score_all": None,
            "brier_score_decided": None,
            "z_score_vs_50": None,
            "p_value_vs_50": None,
            "avg_delta_odds": None,
            "avg_pct_drop": None,
            "avg_delta_novig_pp": None,
            "sample_size_warning": warn_flag,
            "sample_size_warning_reasons": warn_reasons,
        }

    total_profit = sum(item["pnl"] for item in evaluated)
    avg_odds_5h = sum(item["odds_5h"] for item in evaluated) / n_total
    avg_odds_10m = sum(item["odds_10m"] for item in evaluated) / n_total
    avg_prob_10m_pct = (sum(item["prob_10m"] for item in evaluated) / n_total) * 100.0
    avg_implied_be_pct = (sum(1.0 / item["odds_10m"] for item in evaluated) / n_total) * 100.0
    avg_delta_odds = sum(item["delta_odds"] for item in evaluated) / n_total
    avg_pct_drop = sum(item["pct_drop"] for item in evaluated) / n_total
    avg_delta_novig_pp = sum(item["delta_novig_pp"] for item in evaluated) / n_total

    # Brier Scores
    brier_all = (
        sum(
            (item["prob_10m"] - CONTINUOUS_AH_OUTCOME_TARGET[item["outcome"]]) ** 2
            for item in evaluated
        )
        / n_total
    )
    dec_weight_sum = 0.0
    dec_err_sum = 0.0
    for item in evaluated:
        wt, y_bin = DECIDED_AH_WEIGHT_AND_TARGET[item["outcome"]]
        if wt > 0.0:
            dec_weight_sum += wt
            dec_err_sum += wt * ((item["prob_10m"] - y_bin) ** 2)
    brier_decided = round(dec_err_sum / dec_weight_sum, 4) if dec_weight_sum > 0.0 else None

    # Win rates, CI, Z-score vs 50%
    if n_non_push > 0:
        eff_wr = (eff_wins / n_non_push) * 100.0
        eff_ci = list(wilson_ci_95(eff_wins, n_non_push))
        strict_wr_non_push: Optional[float] = round((w / n_non_push) * 100.0, 2)
        any_wr: Optional[float] = round(((w + hw) / n_non_push) * 100.0, 2)
        any_ci = list(wilson_ci_95(w + hw, n_non_push))
        roi_non_push: Optional[float] = round((total_profit / n_non_push) * 100.0, 2)
        edge_eff_vs_novig: Optional[float] = round(eff_wr - avg_prob_10m_pct, 2)
        p_hat = eff_wins / n_non_push
        z_vs_50: Optional[float] = round((p_hat - 0.5) / math.sqrt(0.25 / n_non_push), 4)
        p_vs_50: Optional[float] = round(math.erfc(abs(z_vs_50) / math.sqrt(2.0)), 4)
        eff_wr_out: Optional[float] = round(eff_wr, 2)
    else:
        eff_wr_out = None
        eff_ci = [None, None]
        strict_wr_non_push = None
        any_wr = None
        any_ci = [None, None]
        roi_non_push = None
        edge_eff_vs_novig = None
        z_vs_50 = None
        p_vs_50 = None

    if subbet_denom > 0.0:
        subbet_wr = (eff_wins / subbet_denom) * 100.0
        subbet_wr_out: Optional[float] = round(subbet_wr, 2)
        edge_subbet_vs_novig: Optional[float] = round(subbet_wr - avg_prob_10m_pct, 2)
    else:
        subbet_wr_out = None
        edge_subbet_vs_novig = None

    return {
        "n_total": n_total,
        "win": w,
        "half_win": hw,
        "push": p,
        "half_lose": hl,
        "lose": l,
        "n_non_push": n_non_push,
        "effective_wins": round(eff_wins, 2),
        "effective_win_rate_pct": eff_wr_out,
        "effective_win_rate_ci95_pct": eff_ci,
        "subbet_win_rate_pct": subbet_wr_out,
        "strict_full_win_rate_non_push_pct": strict_wr_non_push,
        "strict_full_win_rate_total_pct": round((w / n_total) * 100.0, 2),
        "any_win_rate_pct": any_wr,
        "any_win_rate_ci95_pct": any_ci,
        "flat_stake_profit_units": round(total_profit, 4),
        "roi_yield_pct": round((total_profit / n_total) * 100.0, 2),
        "roi_non_push_pct": roi_non_push,
        "avg_odds_5h": round(avg_odds_5h, 4),
        "avg_odds_10m": round(avg_odds_10m, 4),
        "avg_prob_novig_10m_pct": round(avg_prob_10m_pct, 2),
        "avg_implied_breakeven_pct": round(avg_implied_be_pct, 2),
        "edge_eff_vs_novig_pp": edge_eff_vs_novig,
        "edge_subbet_vs_novig_pp": edge_subbet_vs_novig,
        "brier_score_all": round(brier_all, 4),
        "brier_score_decided": brier_decided,
        "z_score_vs_50": z_vs_50,
        "p_value_vs_50": p_vs_50,
        "avg_delta_odds": round(avg_delta_odds, 4),
        "avg_pct_drop": round(avg_pct_drop, 2),
        "avg_delta_novig_pp": round(avg_delta_novig_pp, 2),
        "sample_size_warning": warn_flag,
        "sample_size_warning_reasons": warn_reasons,
    }


def compute_drop_bins(
    records: Sequence[Mapping[str, Any]],
    metric_field: str = "dropped_side_delta_odds",
    bins: Sequence[Tuple[str, float, Optional[float]]] = DELTA_ODDS_BINS,
    total_external_api_count: Optional[int] = None,
    use_m50_score: bool = False,
    side_resolver: SideResolver = _resolve_dropped_or_novig_side,
    value_extractor: Optional[Callable[[Mapping[str, Any]], Optional[float]]] = None,
    segment: str = "5h_10m",
    odds_checkpoint: str = "10m",
    fade: bool = False,
) -> List[Dict[str, Any]]:
    """
    Partition drop records into half-open bins `(min_exclusive, max_inclusive]`
    (or `(min_exclusive, +inf)` when `max_inclusive is None`) and compute full
    Asian Handicap metrics for every bin.
    """
    output: List[Dict[str, Any]] = []
    for label, lo, hi in bins:
        bucket: List[Mapping[str, Any]] = []
        for rec in records:
            val = value_extractor(rec) if value_extractor is not None else rec.get(metric_field)
            if val is None:
                continue
            v = float(val)
            if v > lo and (hi is None or v <= hi):
                bucket.append(rec)
        metrics = evaluate_records(
            bucket,
            side_resolver=side_resolver,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
            fade=fade,
        )
        metrics["bin_label"] = label
        metrics["min_exclusive"] = lo
        metrics["max_inclusive"] = hi
        output.append(metrics)
    return output


def find_optimal_drop_range(
    records: Sequence[Mapping[str, Any]],
    metric_field: str = "dropped_side_delta_odds",
    min_n_non_push: int = 5,
    grid: Optional[Sequence[float]] = None,
    use_exact_breakpoints: bool = False,
    top_k: int = 5,
    total_external_api_count: Optional[int] = None,
    use_m50_score: bool = False,
    side_resolver: SideResolver = _resolve_dropped_or_novig_side,
    value_extractor: Optional[Callable[[Mapping[str, Any]], Optional[float]]] = None,
    segment: str = "5h_10m",
    odds_checkpoint: str = "10m",
    fade: bool = False,
) -> Dict[str, Any]:
    """
    Scan inclusive drop intervals `[range_min, range_max]` with `n_non_push >= min_n_non_push`
    to find the optimal range primarily ranked by 95% Wilson Lower Confidence Bound
    (`wilson_lcb95_pct`).

    Enforces QA Guardrail #2: every returned range is explicitly tagged with
    `signal_class = "EXPLORATORY_GRID_RANGE"` and `overfit_risk_warning = True`
    until out-of-sample `external_api` sample reaches `N >= 1,000`.
    """
    overfit_meta = evaluate_overfit_risk_guardrail(
        signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
        total_external_api_count=total_external_api_count,
    )

    valid_items: List[Tuple[float, Mapping[str, Any]]] = []
    for rec in records:
        is_comp = rec.get("is_comparable_3pt")
        if is_comp is None:
            is_comp = rec.get("is_comparable_apple_to_apple")
        val = value_extractor(rec) if value_extractor is not None else rec.get(metric_field)
        if val is None or not is_comp:
            continue
        valid_items.append((float(val), rec))

    if not valid_items:
        return {
            "metric_field": metric_field,
            "n_input": 0,
            "observed_min": None,
            "observed_max": None,
            "min_n_non_push": min_n_non_push,
            "num_valid_windows": 0,
            **overfit_meta,
            "best_by_wilson_lcb95": None,
            "best_by_effective_win_rate": None,
            "best_by_roi_yield": None,
            "best_by_total_profit": None,
            "top_k_by_wilson_lcb95": [],
        }

    values = sorted(v for v, _ in valid_items)
    obs_min, obs_max = values[0], values[-1]

    if use_exact_breakpoints:
        boundaries = sorted(set(values))
    elif grid is not None:
        boundaries = sorted(set(float(x) for x in grid))
    elif "novig" in metric_field:
        boundaries = list(TRAJECTORY_NOVIG_PP_GRID)
    elif "pct" in metric_field:
        boundaries = list(DEFAULT_PCT_DROP_GRID)
    else:
        boundaries = list(DEFAULT_DELTA_ODDS_GRID)

    candidates: List[Dict[str, Any]] = []
    seen_subsets: Dict[Tuple[float, float], Dict[str, Any]] = {}

    for i, lo in enumerate(boundaries):
        for j in range(i, len(boundaries)):
            hi = boundaries[j]
            if not use_exact_breakpoints and lo == hi:
                continue
            subset = [rec for v, rec in valid_items if lo - EPSILON <= v <= hi + EPSILON]
            if len(subset) < min_n_non_push:
                continue
            m = evaluate_records(
                subset,
                side_resolver=side_resolver,
                total_external_api_count=total_external_api_count,
                use_m50_score=use_m50_score,
                segment=segment,
                odds_checkpoint=odds_checkpoint,
                fade=fade,
            )
            if m["n_non_push"] < min_n_non_push:
                continue
            lcb, ucb = m["effective_win_rate_ci95_pct"]
            entry = {
                "range_min": round(lo, 4),
                "range_max": round(hi, 4),
                "n_total": m["n_total"],
                "n_non_push": m["n_non_push"],
                "win": m["win"],
                "half_win": m["half_win"],
                "push": m["push"],
                "half_lose": m["half_lose"],
                "lose": m["lose"],
                "effective_win_rate_pct": m["effective_win_rate_pct"],
                "effective_win_rate_ci95_pct": m["effective_win_rate_ci95_pct"],
                "wilson_lcb95_pct": lcb,
                "wilson_ucb95_pct": ucb,
                "any_win_rate_pct": m["any_win_rate_pct"],
                "roi_yield_pct": m["roi_yield_pct"],
                "flat_stake_profit_units": m["flat_stake_profit_units"],
                "avg_odds_10m": m["avg_odds_10m"],
                "sample_size_warning": m["sample_size_warning"],
                "sample_size_warning_reasons": m["sample_size_warning_reasons"],
                **overfit_meta,
            }
            seen_subsets[(lo, hi)] = entry
            candidates.append(entry)

    if not candidates:
        return {
            "metric_field": metric_field,
            "n_input": len(valid_items),
            "observed_min": round(obs_min, 4),
            "observed_max": round(obs_max, 4),
            "min_n_non_push": min_n_non_push,
            "num_valid_windows": 0,
            **overfit_meta,
            "best_by_wilson_lcb95": None,
            "best_by_effective_win_rate": None,
            "best_by_roi_yield": None,
            "best_by_total_profit": None,
            "top_k_by_wilson_lcb95": [],
        }

    def _lcb_key(c: Dict[str, Any]) -> Tuple[float, float, float, int, float]:
        return (
            float(c["wilson_lcb95_pct"] if c["wilson_lcb95_pct"] is not None else -1.0),
            float(c["roi_yield_pct"] if c["roi_yield_pct"] is not None else -999.0),
            float(c["effective_win_rate_pct"] if c["effective_win_rate_pct"] is not None else -1.0),
            int(c["n_non_push"]),
            -(float(c["range_max"]) - float(c["range_min"])),
        )

    def _wr_key(c: Dict[str, Any]) -> Tuple[float, float, int, float]:
        return (
            float(c["effective_win_rate_pct"] if c["effective_win_rate_pct"] is not None else -1.0),
            float(c["wilson_lcb95_pct"] if c["wilson_lcb95_pct"] is not None else -1.0),
            int(c["n_non_push"]),
            float(c["roi_yield_pct"] if c["roi_yield_pct"] is not None else -999.0),
        )

    def _roi_key(c: Dict[str, Any]) -> Tuple[float, float, int]:
        return (
            float(c["roi_yield_pct"] if c["roi_yield_pct"] is not None else -999.0),
            float(c["wilson_lcb95_pct"] if c["wilson_lcb95_pct"] is not None else -1.0),
            int(c["n_non_push"]),
        )

    def _profit_key(c: Dict[str, Any]) -> Tuple[float, float, int]:
        return (
            float(c["flat_stake_profit_units"]),
            float(c["wilson_lcb95_pct"] if c["wilson_lcb95_pct"] is not None else -1.0),
            int(c["n_non_push"]),
        )

    ranked_lcb = sorted(candidates, key=_lcb_key, reverse=True)
    return {
        "metric_field": metric_field,
        "n_input": len(valid_items),
        "observed_min": round(obs_min, 4),
        "observed_max": round(obs_max, 4),
        "min_n_non_push": min_n_non_push,
        "num_valid_windows": len(candidates),
        **overfit_meta,
        "best_by_wilson_lcb95": ranked_lcb[0],
        "best_by_effective_win_rate": max(candidates, key=_wr_key),
        "best_by_roi_yield": max(candidates, key=_roi_key),
        "best_by_total_profit": max(candidates, key=_profit_key),
        "top_k_by_wilson_lcb95": ranked_lcb[: max(1, int(top_k))],
    }


# =============================================================================
# Full Analysis Orchestrator (Poin 1, 2, 3 & M50 Counterfactual Audit)
# =============================================================================


def _analyze_movement_groups(
    comparable: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
    use_m50_score: bool = False,
) -> Dict[str, Any]:
    """Compute Poin 1 movement group metrics and Giving vs Receiving significance tests."""
    giving = [r for r in comparable if r.get("movement_group") == "giving_drop"]
    receiving = [r for r in comparable if r.get("movement_group") == "receiving_drop"]
    dnb_home = [r for r in comparable if r.get("movement_group") == "dnb_home_drop"]
    dnb_away = [r for r in comparable if r.get("movement_group") == "dnb_away_drop"]
    dnb_all = dnb_home + dnb_away
    both_drop_giv = [r for r in comparable if r.get("movement_group") == "both_drop_giving_novig_up"]
    both_drop_rec = [r for r in comparable if r.get("movement_group") == "both_drop_receiving_novig_up"]
    both_drop_nv = both_drop_giv + both_drop_rec
    both_drop_flat = [r for r in comparable if r.get("movement_group") == "both_drop_novig_flat"]
    unchanged = [r for r in comparable if r.get("movement_group") == "unchanged"]
    both_rose = [r for r in comparable if r.get("movement_group") == "both_rose"]
    dnb_unchanged = [r for r in comparable if r.get("movement_group") == "dnb_unchanged"]
    dnb_both_rose = [r for r in comparable if r.get("movement_group") == "dnb_both_rose"]

    giving_m = evaluate_records(giving, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score)
    receiving_m = evaluate_records(receiving, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score)

    roi_diff_pp: Optional[float] = None
    if giving_m["roi_yield_pct"] is not None and receiving_m["roi_yield_pct"] is not None:
        roi_diff_pp = round(giving_m["roi_yield_pct"] - receiving_m["roi_yield_pct"], 2)

    return {
        "giving_drop": giving_m,
        "giving_drop_by_side": {
            "home_giving": evaluate_records(
                [r for r in giving if r.get("dropped_side") == "home"],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
            ),
            "away_giving": evaluate_records(
                [r for r in giving if r.get("dropped_side") == "away"],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
            ),
        },
        "receiving_drop": receiving_m,
        "receiving_drop_by_side": {
            "home_receiving": evaluate_records(
                [r for r in receiving if r.get("dropped_side") == "home"],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
            ),
            "away_receiving": evaluate_records(
                [r for r in receiving if r.get("dropped_side") == "away"],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
            ),
        },
        "comparison_giving_vs_receiving": {
            "effective_win_rate_test": two_proportion_z_test(
                giving_m["effective_wins"],
                giving_m["n_non_push"],
                receiving_m["effective_wins"],
                receiving_m["n_non_push"],
            ),
            "any_win_rate_test": two_proportion_z_test(
                giving_m["win"] + giving_m["half_win"],
                giving_m["n_non_push"],
                receiving_m["win"] + receiving_m["half_win"],
                receiving_m["n_non_push"],
            ),
            "roi_diff_pp": roi_diff_pp,
        },
        "comparators": {
            "dnb_drop_combined": evaluate_records(dnb_all, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score),
            "dnb_home_drop": evaluate_records(dnb_home, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score),
            "dnb_away_drop": evaluate_records(dnb_away, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score),
            "both_drop_novig_strengthened": evaluate_records(both_drop_nv, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score),
            "both_drop_giving_novig_up": evaluate_records(both_drop_giv, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score),
            "both_drop_receiving_novig_up": evaluate_records(both_drop_rec, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score),
            "both_drop_novig_flat_count": len(both_drop_flat),
            "unchanged_as_favorite": evaluate_records(unchanged, _resolve_favorite_side, total_external_api_count, use_m50_score),
            "unchanged_as_underdog": evaluate_records(unchanged, _resolve_underdog_side, total_external_api_count, use_m50_score),
            "both_rose_as_favorite": evaluate_records(both_rose, _resolve_favorite_side, total_external_api_count, use_m50_score),
            "both_rose_as_underdog": evaluate_records(both_rose, _resolve_underdog_side, total_external_api_count, use_m50_score),
            "dnb_unchanged_as_home": evaluate_records(dnb_unchanged, lambda _: "home", total_external_api_count, use_m50_score),
            "dnb_both_rose_as_home": evaluate_records(dnb_both_rose, lambda _: "home", total_external_api_count, use_m50_score),
        },
    }


def _analyze_balance_segment(
    segment_records: Sequence[Mapping[str, Any]],
    min_n_non_push: int,
    total_external_api_count: Optional[int],
    use_m50_score: bool = False,
) -> Dict[str, Any]:
    """Evaluate `giving_drop`, `receiving_drop`, bins, and optimal ranges inside a balance segment."""
    giving = [r for r in segment_records if r.get("movement_group") == "giving_drop"]
    receiving = [r for r in segment_records if r.get("movement_group") == "receiving_drop"]
    dnb = [r for r in segment_records if r.get("movement_group") in ("dnb_home_drop", "dnb_away_drop")]
    unchanged = [r for r in segment_records if r.get("movement_group") == "unchanged"]

    giving_m = evaluate_records(giving, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score)
    receiving_m = evaluate_records(receiving, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score)

    return {
        "n_comparable_in_segment": len(segment_records),
        "giving_drop": giving_m,
        "receiving_drop": receiving_m,
        "giving_vs_receiving_test": two_proportion_z_test(
            giving_m["effective_wins"],
            giving_m["n_non_push"],
            receiving_m["effective_wins"],
            receiving_m["n_non_push"],
        ),
        "dnb_drop": evaluate_records(dnb, _resolve_dropped_or_novig_side, total_external_api_count, use_m50_score),
        "unchanged_as_favorite": evaluate_records(unchanged, _resolve_favorite_side, total_external_api_count, use_m50_score),
        "unchanged_as_underdog": evaluate_records(unchanged, _resolve_underdog_side, total_external_api_count, use_m50_score),
        "giving_drop_bins_delta_odds": compute_drop_bins(
            giving, "dropped_side_delta_odds", DELTA_ODDS_BINS, total_external_api_count, use_m50_score
        ),
        "giving_drop_bins_pct_drop": compute_drop_bins(
            giving, "dropped_side_pct_drop", PCT_DROP_BINS, total_external_api_count, use_m50_score
        ),
        "receiving_drop_bins_delta_odds": compute_drop_bins(
            receiving, "dropped_side_delta_odds", DELTA_ODDS_BINS, total_external_api_count, use_m50_score
        ),
        "receiving_drop_bins_pct_drop": compute_drop_bins(
            receiving, "dropped_side_pct_drop", PCT_DROP_BINS, total_external_api_count, use_m50_score
        ),
        "giving_drop_optimal_delta_odds": find_optimal_drop_range(
            giving,
            metric_field="dropped_side_delta_odds",
            min_n_non_push=min_n_non_push,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        ),
        "giving_drop_optimal_pct_drop": find_optimal_drop_range(
            giving,
            metric_field="dropped_side_pct_drop",
            min_n_non_push=min_n_non_push,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        ),
        "receiving_drop_optimal_delta_odds": find_optimal_drop_range(
            receiving,
            metric_field="dropped_side_delta_odds",
            min_n_non_push=min_n_non_push,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        ),
        "receiving_drop_optimal_pct_drop": find_optimal_drop_range(
            receiving,
            metric_field="dropped_side_pct_drop",
            min_n_non_push=min_n_non_push,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        ),
    }


def analyze_prematch_drops(
    matches: Sequence[Mapping[str, Any]],
    score_source: str = "external_api",
    min_n_non_push: Optional[int] = None,
    use_m50_score: bool = False,
    total_external_api_override: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Execute the complete Pre-Match Odds Drop (`PRE_5H` -> `PRE_10M`) statistical report.

    Args:
        matches: Sequence of standardized prematch match records.
        score_source: One of `"external_api"` (default, True FT 90'), `"all"`,
            or `"1xbet_fallback"`.
        min_n_non_push: Minimum decided matches for `find_optimal_drop_range()`.
            Defaults to `5` for `external_api` (or small subsets < 100) and `15`
            for larger datasets.
        use_m50_score: If True, evaluates outcomes against `tracking_last_score`
            (used for paired M50 truncation bias counterfactual checks).
        total_external_api_override: Optional override for total `external_api`
            match count when caller pre-filtered matches before invoking.

    Returns:
        Structured report dictionary with explicit QA guardrail flags and warning banners.
    """
    if score_source not in VALID_SCORE_SOURCES:
        raise ValueError(
            f"score_source must be one of {VALID_SCORE_SOURCES}, got {score_source!r}"
        )

    ext_all_in_input = sum(1 for m in matches if m.get("score_source") == "external_api")
    total_external_api_count = (
        total_external_api_override
        if total_external_api_override is not None
        else (ext_all_in_input if score_source != "1xbet_fallback" else None)
    )

    if score_source == "all":
        filtered = list(matches)
    else:
        filtered = [m for m in matches if m.get("score_source") == score_source]

    comparable = [
        m for m in filtered if m.get("is_comparable_apple_to_apple") and m.get("ref_handicap_line") is not None
    ]
    non_comparable = [m for m in filtered if not m.get("is_comparable_apple_to_apple")]

    eff_min_n = (
        int(min_n_non_push)
        if min_n_non_push is not None
        else (5 if len(comparable) < 100 else 15)
    )
    seg_min_n = min(eff_min_n, 4 if len(comparable) < 100 else 8)

    # Mandatory QA Warnings & Guardrail Banners
    warnings: List[str] = []
    m50_warning_active = score_source in ("all", "1xbet_fallback") or use_m50_score
    if m50_warning_active:
        warnings.append(M50_BIAS_WARNING_BANNER)

    low_sample_active = (
        total_external_api_count is not None
        and total_external_api_count < MIN_EXTERNAL_API_TOTAL_SAMPLE
    ) or (len(comparable) < MIN_DECIDED_SAMPLE_PER_BUCKET)
    if low_sample_active:
        warnings.append(
            f"{LOW_SAMPLE_WARNING_BADGE}: external_api={total_external_api_count}, "
            f"comparable={len(comparable)} (minimum exploratory threshold: "
            f"{MIN_EXTERNAL_API_TOTAL_SAMPLE} external_api matches, "
            f">= {MIN_DECIDED_SAMPLE_PER_BUCKET} decided matches per bucket)."
        )

    poin1 = _analyze_movement_groups(
        comparable,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
    )

    giving_recs = [r for r in comparable if r.get("movement_group") == "giving_drop"]
    receiving_recs = [r for r in comparable if r.get("movement_group") == "receiving_drop"]

    poin2: Dict[str, Any] = {}
    for group_name, group_recs in (("giving_drop", giving_recs), ("receiving_drop", receiving_recs)):
        poin2[group_name] = {
            "bins_delta_odds": compute_drop_bins(
                group_recs,
                metric_field="dropped_side_delta_odds",
                bins=DELTA_ODDS_BINS,
                total_external_api_count=total_external_api_count,
                use_m50_score=use_m50_score,
            ),
            "bins_pct_drop": compute_drop_bins(
                group_recs,
                metric_field="dropped_side_pct_drop",
                bins=PCT_DROP_BINS,
                total_external_api_count=total_external_api_count,
                use_m50_score=use_m50_score,
            ),
            "bins_delta_novig_pp": compute_drop_bins(
                group_recs,
                metric_field="dropped_side_delta_novig_pp",
                bins=DELTA_NOVIG_PP_BINS,
                total_external_api_count=total_external_api_count,
                use_m50_score=use_m50_score,
            ),
            "optimal_range_delta_odds": find_optimal_drop_range(
                group_recs,
                metric_field="dropped_side_delta_odds",
                min_n_non_push=eff_min_n,
                total_external_api_count=total_external_api_count,
                use_m50_score=use_m50_score,
            ),
            "optimal_range_pct_drop": find_optimal_drop_range(
                group_recs,
                metric_field="dropped_side_pct_drop",
                min_n_non_push=eff_min_n,
                total_external_api_count=total_external_api_count,
                use_m50_score=use_m50_score,
            ),
        }

    # Poin 3: Balance segmentation (PRE_5H, PRE_10M, and balance_transition)
    by_pre_5h = {
        label: _analyze_balance_segment(
            [r for r in comparable if r.get("pre_5h_main_balance_label") == label],
            min_n_non_push=seg_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        )
        for label in ("balanced", "skewed")
    }
    by_pre_10m = {
        label: _analyze_balance_segment(
            [r for r in comparable if r.get("pre_10m_main_balance_label") == label],
            min_n_non_push=seg_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        )
        for label in ("balanced", "skewed")
    }
    by_transition = {}
    for trans in BALANCE_TRANSITIONS:
        seg_data = _analyze_balance_segment(
            [r for r in comparable if r.get("balance_transition") == trans],
            min_n_non_push=seg_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        )
        seg_data["market_efficiency_warning"] = evaluate_market_efficiency_guardrail(
            trans, strategy="follow_giving_drop"
        )
        by_transition[trans] = seg_data

    overfit_meta = evaluate_overfit_risk_guardrail(
        signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
        total_external_api_count=total_external_api_count,
    )

    return {
        "mode": "cumulative",
        "score_source": score_source,
        "use_m50_score": use_m50_score,
        "n_total_paired": len(filtered),
        "n_comparable": len(comparable),
        "n_comparable_on_L5h": sum(1 for r in comparable if r.get("is_comparable_on_L5h")),
        "n_non_comparable_shifted_far": len(non_comparable),
        "total_external_api_count": total_external_api_count,
        "line_match_categories": dict(Counter(r.get("line_match_category") for r in filtered)),
        "movement_group_counts": dict(Counter(r.get("movement_group") for r in filtered)),
        "m50_truncation_bias_warning": M50_BIAS_WARNING_BANNER if m50_warning_active else None,
        "low_sample_warning_badge": LOW_SAMPLE_WARNING_BADGE if low_sample_active else None,
        "sample_size_warning": low_sample_active,
        "overfit_risk_warning": overfit_meta["overfit_risk_warning"],
        "overfit_risk_warning_badge": overfit_meta["overfit_risk_warning_badge"],
        "balanced_market_efficiency_warning": BALANCED_MARKET_EFFICIENCY_WARNING,
        "warnings": warnings,
        "poin1_movement_groups": poin1,
        "poin2_drop_magnitude_and_optimal_ranges": poin2,
        "poin3_balance_segmentation": {
            "by_pre_5h_main_balance_label": by_pre_5h,
            "by_pre_10m_main_balance_label": by_pre_10m,
            "by_balance_transition": by_transition,
        },
    }


# =============================================================================
# 3-Point Trajectory Analysis Engine (`PRE_5H` -> `PRE_1H` -> `PRE_10M`)
# =============================================================================


def _compare_metric_dicts(
    m1: Mapping[str, Any],
    m2: Mapping[str, Any],
) -> Dict[str, Any]:
    """Compare two `evaluate_records` dicts on EffWR, AnyWR, and ROI."""
    roi_diff: Optional[float] = None
    if m1.get("roi_yield_pct") is not None and m2.get("roi_yield_pct") is not None:
        roi_diff = round(float(m1["roi_yield_pct"]) - float(m2["roi_yield_pct"]), 2)
    return {
        "effective_win_rate_test": two_proportion_z_test(
            m1["effective_wins"],
            m1["n_non_push"],
            m2["effective_wins"],
            m2["n_non_push"],
        ),
        "any_win_rate_test": two_proportion_z_test(
            m1["win"] + m1["half_win"],
            m1["n_non_push"],
            m2["win"] + m2["half_win"],
            m2["n_non_push"],
        ),
        "roi_diff_pp": roi_diff,
    }


def _evaluate_segment_perspective(
    comparable: Sequence[Mapping[str, Any]],
    segment: str,
    odds_checkpoint: str,
    total_external_api_count: Optional[int],
    use_m50_score: bool = False,
) -> Dict[str, Any]:
    """Evaluate Follow, Home/Away, Fade, and Comparators for a single trajectory segment."""
    mv_key = "movement_group" if segment == "5h_10m" else f"movement_group_{segment}"
    side_key = "dropped_side" if segment == "5h_10m" else f"dropped_side_{segment}"
    resolver = _make_segment_side_resolver(segment)

    giving = [r for r in comparable if r.get(mv_key) == "giving_drop"]
    receiving = [r for r in comparable if r.get(mv_key) == "receiving_drop"]
    dnb_home = [r for r in comparable if r.get(mv_key) == "dnb_home_drop"]
    dnb_away = [r for r in comparable if r.get(mv_key) == "dnb_away_drop"]
    dnb_all = dnb_home + dnb_away
    both_drop_nv = [
        r
        for r in comparable
        if r.get(mv_key)
        in ("both_drop_giving_novig_up", "both_drop_receiving_novig_up", "both_drop_dnb_novig_up")
    ]
    both_drop_all = [r for r in comparable if str(r.get(mv_key) or "").startswith("both_drop_")]
    unchanged = [r for r in comparable if r.get(mv_key) == "unchanged"]
    both_rose = [r for r in comparable if r.get(mv_key) == "both_rose"]
    dnb_unchanged = [r for r in comparable if r.get(mv_key) == "dnb_unchanged"]
    dnb_both_rose = [r for r in comparable if r.get(mv_key) == "dnb_both_rose"]

    def _ev(
        recs: Sequence[Mapping[str, Any]],
        sr: SideResolver = resolver,
        fade: bool = False,
    ) -> Dict[str, Any]:
        return evaluate_records(
            recs,
            side_resolver=sr,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
            fade=fade,
        )

    giv_m = _ev(giving, fade=False)
    giv_fade = _ev(giving, fade=True)
    rec_m = _ev(receiving, fade=False)
    rec_fade = _ev(receiving, fade=True)
    unch_fav = _ev(unchanged, sr=_resolve_favorite_side)
    unch_dog = _ev(unchanged, sr=_resolve_underdog_side)

    return {
        "segment": segment,
        "odds_checkpoint": odds_checkpoint,
        "giving_drop": giv_m,
        "giving_drop_home": _ev([r for r in giving if r.get(side_key) == "home"], fade=False),
        "giving_drop_away": _ev([r for r in giving if r.get(side_key) == "away"], fade=False),
        "giving_drop_fade": giv_fade,
        "giving_drop_fade_eff_win_rate_pct": giv_fade["effective_win_rate_pct"],
        "giving_drop_fade_roi_pct": giv_fade["roi_yield_pct"],
        "receiving_drop": rec_m,
        "receiving_drop_home": _ev([r for r in receiving if r.get(side_key) == "home"], fade=False),
        "receiving_drop_away": _ev([r for r in receiving if r.get(side_key) == "away"], fade=False),
        "receiving_drop_fade": rec_fade,
        "receiving_drop_fade_eff_win_rate_pct": rec_fade["effective_win_rate_pct"],
        "receiving_drop_fade_roi_pct": rec_fade["roi_yield_pct"],
        "dnb_drop": _ev(dnb_all),
        "dnb_home_drop": _ev(dnb_home),
        "dnb_away_drop": _ev(dnb_away),
        "both_drop_novig_up": _ev(both_drop_nv),
        "both_drop_total_matches": len(both_drop_all),
        "unchanged_as_favorite": unch_fav,
        "unchanged_as_underdog": unch_dog,
        "both_rose_as_favorite": _ev(both_rose, sr=_resolve_favorite_side),
        "both_rose_as_underdog": _ev(both_rose, sr=_resolve_underdog_side),
        "dnb_unchanged_as_home": _ev(dnb_unchanged, sr=lambda _: "home"),
        "dnb_both_rose_as_home": _ev(dnb_both_rose, sr=lambda _: "home"),
        "diff_giving_minus_receiving": _compare_metric_dicts(giv_m, rec_m),
        "diff_giving_vs_unchanged_fav": _compare_metric_dicts(giv_m, unch_fav),
        "diff_receiving_vs_unchanged_dog": _compare_metric_dicts(rec_m, unch_dog),
    }


def _evaluate_pattern_bundle(
    recs: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
    use_m50_score: bool = False,
) -> Dict[str, Any]:
    """Evaluate Follow, Fade, Home, and Away metrics for a trajectory pattern subset."""
    follow = evaluate_records(
        recs,
        side_resolver=_resolve_dropped_or_novig_side,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
    )
    fade = evaluate_records(
        recs,
        side_resolver=_resolve_dropped_or_novig_side,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
        fade=True,
    )
    home = evaluate_records(
        [r for r in recs if _resolve_dropped_or_novig_side(r) == "home"],
        side_resolver=_resolve_dropped_or_novig_side,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
    )
    away = evaluate_records(
        [r for r in recs if _resolve_dropped_or_novig_side(r) == "away"],
        side_resolver=_resolve_dropped_or_novig_side,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
    )
    return {
        "follow": follow,
        "fade": fade,
        "home": home,
        "away": away,
        "fade_eff_win_rate_pct": fade["effective_win_rate_pct"],
        "fade_roi_pct": fade["roi_yield_pct"],
        "fade_profit_units": fade["flat_stake_profit_units"],
    }


def _evaluate_trajectories_3pt(
    comparable: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
    use_m50_score: bool = False,
) -> Dict[str, Any]:
    """Evaluate the exhaustive 4-pattern partition plus `active_late` vs `early_only`."""
    groups: Dict[str, List[Mapping[str, Any]]] = {
        "giving_drop": [r for r in comparable if r.get("movement_group") == "giving_drop"],
        "receiving_drop": [r for r in comparable if r.get("movement_group") == "receiving_drop"],
        "dnb_drop": [
            r for r in comparable if r.get("movement_group") in ("dnb_home_drop", "dnb_away_drop")
        ],
    }

    result: Dict[str, Any] = {}
    for gname, grecs in groups.items():
        per_group: Dict[str, Any] = {}
        for pat in TRAJECTORY_PATTERNS:
            sub = [r for r in grecs if r.get("trajectory_pattern") == pat]
            per_group[pat] = _evaluate_pattern_bundle(sub, total_external_api_count, use_m50_score)

        # Subtypes of late_lineup_drop
        for sub_name in ("late_lineup_drop_from_flat", "late_lineup_drop_after_early_rise"):
            sub = [r for r in grecs if r.get("trajectory_subtype") == sub_name]
            per_group[sub_name] = _evaluate_pattern_bundle(
                sub, total_external_api_count, use_m50_score
            )

        # Diagnostic aggregates
        active_late = [
            r for r in grecs if r.get("trajectory_pattern") in ("monotonic_drop", "late_lineup_drop")
        ]
        early_only = [
            r for r in grecs if r.get("trajectory_pattern") in ("early_drop_hold", "early_drop_rebound")
        ]
        non_reb = [
            r
            for r in grecs
            if r.get("trajectory_pattern")
            in ("monotonic_drop", "early_drop_hold", "late_lineup_drop")
        ]

        per_group["active_late"] = _evaluate_pattern_bundle(
            active_late, total_external_api_count, use_m50_score
        )
        per_group["early_only"] = _evaluate_pattern_bundle(
            early_only, total_external_api_count, use_m50_score
        )
        per_group["non_rebounding_drop"] = _evaluate_pattern_bundle(
            non_reb, total_external_api_count, use_m50_score
        )
        per_group["diff_active_late_vs_early_only"] = _compare_metric_dicts(
            per_group["active_late"]["follow"],
            per_group["early_only"]["follow"],
        )
        per_group["diff_non_rebounding_vs_rebound"] = _compare_metric_dicts(
            per_group["non_rebounding_drop"]["follow"],
            per_group["early_drop_rebound"]["follow"],
        )
        result[gname] = per_group

    diff_by_pat: Dict[str, Any] = {}
    for pat in (
        *TRAJECTORY_PATTERNS,
        "late_lineup_drop_from_flat",
        "late_lineup_drop_after_early_rise",
        "active_late",
        "early_only",
        "non_rebounding_drop",
    ):
        diff_by_pat[pat] = _compare_metric_dicts(
            result["giving_drop"][pat]["follow"],
            result["receiving_drop"][pat]["follow"],
        )
    result["diff_giving_minus_receiving_by_pattern"] = diff_by_pat
    return result


def _evaluate_non_comparable_extreme_shift(
    non_comparable: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
    use_m50_score: bool = False,
) -> Dict[str, Any]:
    """Evaluate matches with extreme line shift (`no_3pt_overlap_shifted_far`) on `PRE_10M` main line."""
    synth_records: List[Dict[str, Any]] = []
    details: List[Dict[str, Any]] = []

    for rec in non_comparable:
        shift = rec.get("main_line_shift_5h_10m", rec.get("main_line_shift"))
        win_10m = rec.get("pre_10m_window") or []
        l_10m = rec.get("pre_10m_main_line")
        if shift is None or l_10m is None or not win_10m:
            continue
        main_10m = next(
            (w for w in win_10m if abs(float(w["handicap_line"]) - float(l_10m)) <= EPSILON),
            None,
        )
        if main_10m is None:
            continue
        strengthened = "home" if float(shift) < 0.0 else "away"
        sh = rec.get("tracking_last_score_home" if use_m50_score else "final_score_home")
        sa = rec.get("tracking_last_score_away" if use_m50_score else "final_score_away")
        if sh is None or sa is None:
            continue

        oh = float(main_10m["odds_home"])
        oa = float(main_10m["odds_away"])
        ph, pa, _ = compute_novig_and_margin(oh, oa)
        outcome = settle_asian_handicap_outcome(strengthened, float(l_10m), int(sh), int(sa))

        synth_records.append(
            {
                "const_id": rec.get("const_id"),
                "is_comparable_3pt": True,
                "is_comparable_apple_to_apple": True,
                "ref_handicap_line": float(l_10m),
                "final_score_home": rec.get("final_score_home"),
                "final_score_away": rec.get("final_score_away"),
                "tracking_last_score_home": rec.get("tracking_last_score_home"),
                "tracking_last_score_away": rec.get("tracking_last_score_away"),
                "odds_home_5h": oh,
                "odds_away_5h": oa,
                "odds_home_10m": oh,
                "odds_away_10m": oa,
                "prob_home_novig_10m": round(ph, 4),
                "prob_away_novig_10m": round(pa, 4),
                "delta_odds_home": 0.0,
                "delta_odds_away": 0.0,
                "pct_drop_home": 0.0,
                "pct_drop_away": 0.0,
                "delta_novig_home_pp": 0.0,
                "delta_novig_away_pp": 0.0,
                "dropped_side": strengthened,
            }
        )
        details.append(
            {
                "const_id": rec.get("const_id"),
                "match": f"{rec.get('home_team')} vs {rec.get('away_team')}",
                "main_line_path": rec.get("main_line_path"),
                "shift": shift,
                "strengthened_side": strengthened,
                "score_ft": f"{sh}-{sa}",
                "outcome_on_10m_main_line": outcome,
            }
        )

    follow = evaluate_records(
        synth_records,
        side_resolver=_resolve_dropped_or_novig_side,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
    )
    fade = evaluate_records(
        synth_records,
        side_resolver=_resolve_dropped_or_novig_side,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
        fade=True,
    )
    return {
        "n_matches": len(synth_records),
        "follow_strengthened_on_10m_line": follow,
        "fade_strengthened_on_10m_line": fade,
        "fade_eff_win_rate_pct": fade["effective_win_rate_pct"],
        "fade_roi_pct": fade["roi_yield_pct"],
        "details": details,
    }


def _evaluate_counterfactual_m50_vs_ft(
    comparable: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
) -> Dict[str, Any]:
    """
    Paired diagnostic counterfactual comparing True FT 90' (`final_score`) vs
    M50 (`tracking_last_score`) on the same matches. Always labeled with
    `M50 TRUNCATION BIAS WARNING`.
    """
    paired = [
        r
        for r in comparable
        if r.get("final_score_home") is not None
        and r.get("final_score_away") is not None
        and r.get("tracking_last_score_home") is not None
        and r.get("tracking_last_score_away") is not None
    ]

    outcome_rank = {"lose": 0, "half_lose": 1, "push": 2, "half_win": 3, "win": 4}

    def _pair_summary(
        subset: Sequence[Mapping[str, Any]],
        side_resolver: SideResolver,
    ) -> Dict[str, Any]:
        ft = evaluate_records(
            subset,
            side_resolver=side_resolver,
            total_external_api_count=total_external_api_count,
            use_m50_score=False,
        )
        m50 = evaluate_records(
            subset,
            side_resolver=side_resolver,
            total_external_api_count=total_external_api_count,
            use_m50_score=True,
        )
        changed = 0
        improved = 0
        worsened = 0
        for rec in subset:
            side = side_resolver(rec)
            if side not in ("home", "away") or rec.get("ref_handicap_line") is None:
                continue
            line = float(rec["ref_handicap_line"])
            o_ft = settle_asian_handicap_outcome(
                side, line, int(rec["final_score_home"]), int(rec["final_score_away"])
            )
            o_m50 = settle_asian_handicap_outcome(
                side,
                line,
                int(rec["tracking_last_score_home"]),
                int(rec["tracking_last_score_away"]),
            )
            if o_ft != o_m50:
                changed += 1
                if outcome_rank[o_ft] > outcome_rank[o_m50]:
                    improved += 1
                else:
                    worsened += 1

        n = ft["n_total"]
        bias_wr: Optional[float] = None
        if ft["effective_win_rate_pct"] is not None and m50["effective_win_rate_pct"] is not None:
            bias_wr = round(m50["effective_win_rate_pct"] - ft["effective_win_rate_pct"], 2)
        bias_roi: Optional[float] = None
        if ft["roi_yield_pct"] is not None and m50["roi_yield_pct"] is not None:
            bias_roi = round(m50["roi_yield_pct"] - ft["roi_yield_pct"], 2)

        return {
            "n_total": n,
            "n_outcome_changed": changed,
            "pct_outcome_changed": round((changed / n) * 100.0, 2) if n > 0 else None,
            "improved_m50_to_ft": improved,
            "worsened_m50_to_ft": worsened,
            "net_profit_recovery_ft_minus_m50_u": round(
                ft["flat_stake_profit_units"] - m50["flat_stake_profit_units"], 4
            ),
            "ft": ft,
            "m50": m50,
            "bias_m50_minus_ft_eff_wr_pp": bias_wr,
            "bias_m50_minus_ft_roi_pp": bias_roi,
        }

    giving = [r for r in paired if r.get("movement_group") == "giving_drop"]
    receiving = [r for r in paired if r.get("movement_group") == "receiving_drop"]
    unchanged = [r for r in paired if r.get("movement_group") == "unchanged"]

    return {
        "diagnostic_warning": M50_BIAS_WARNING_BANNER,
        "n_paired_with_m50": len(paired),
        "giving_drop": _pair_summary(giving, _resolve_dropped_or_novig_side),
        "receiving_drop": _pair_summary(receiving, _resolve_dropped_or_novig_side),
        "unchanged_as_favorite": _pair_summary(unchanged, _resolve_favorite_side),
        "unchanged_as_underdog": _pair_summary(unchanged, _resolve_underdog_side),
    }


def _evaluate_bins_and_ranges_for_segment(
    subset: Sequence[Mapping[str, Any]],
    segment: str,
    odds_checkpoint: str,
    min_n_non_push: int,
    total_external_api_count: Optional[int],
    use_m50_score: bool = False,
) -> Dict[str, Any]:
    """Compute standard bins and exploratory optimal grid ranges for a segment subset."""
    resolver = _make_segment_side_resolver(segment)
    ex_delta = _make_segment_metric_extractor(segment, "delta")
    ex_pct = _make_segment_metric_extractor(segment, "pct")
    ex_novig = _make_segment_metric_extractor(segment, "novig")

    return {
        "n_matches": len(subset),
        "overall": evaluate_records(
            subset,
            side_resolver=resolver,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
        ),
        "bins_delta_odds": compute_drop_bins(
            subset,
            metric_field=f"delta_{segment}",
            bins=DELTA_ODDS_BINS,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            side_resolver=resolver,
            value_extractor=ex_delta,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
        ),
        "bins_pct_drop": compute_drop_bins(
            subset,
            metric_field=f"pct_drop_{segment}",
            bins=PCT_DROP_BINS,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            side_resolver=resolver,
            value_extractor=ex_pct,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
        ),
        "bins_delta_novig_pp": compute_drop_bins(
            subset,
            metric_field=f"delta_novig_{segment}_pp",
            bins=TRAJECTORY_DELTA_NOVIG_PP_BINS,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            side_resolver=resolver,
            value_extractor=ex_novig,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
        ),
        "optimal_delta_odds": find_optimal_drop_range(
            subset,
            metric_field=f"delta_{segment}",
            min_n_non_push=min_n_non_push,
            grid=TRAJECTORY_DELTA_ODDS_GRID,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            side_resolver=resolver,
            value_extractor=ex_delta,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
        ),
        "optimal_pct_drop": find_optimal_drop_range(
            subset,
            metric_field=f"pct_drop_{segment}",
            min_n_non_push=min_n_non_push,
            grid=TRAJECTORY_PCT_DROP_GRID,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            side_resolver=resolver,
            value_extractor=ex_pct,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
        ),
        "optimal_delta_novig_pp": find_optimal_drop_range(
            subset,
            metric_field=f"delta_novig_{segment}_pp",
            min_n_non_push=min_n_non_push,
            grid=TRAJECTORY_NOVIG_PP_GRID,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            side_resolver=resolver,
            value_extractor=ex_novig,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
        ),
    }


def _build_strategy_candidate(
    name: str,
    rule_description: str,
    direction: str,
    signal_class: str,
    metrics: Mapping[str, Any],
    total_external_api_count: Optional[int],
    market_efficiency_warning: Optional[str] = None,
) -> Dict[str, Any]:
    """Attach mandatory QA guardrail metadata (`STRUCTURAL_CANDIDATE` vs `EXPLORATORY_GRID_RANGE`)."""
    guardrail = evaluate_overfit_risk_guardrail(
        signal_class=signal_class,
        total_external_api_count=total_external_api_count,
    )
    return {
        "name": name,
        "direction": direction,
        "rule_description": rule_description,
        **guardrail,
        "market_efficiency_warning": market_efficiency_warning,
        "metrics": dict(metrics),
    }


def analyze_prematch_trajectories(
    matches: Sequence[Mapping[str, Any]],
    score_source: str = "external_api",
    min_n_non_push: Optional[int] = None,
    use_m50_score: bool = False,
    total_external_api_override: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Execute the full 3-Point Pre-Match Trajectory Analysis (`PRE_5H -> PRE_1H -> PRE_10M`).

    Implements all 4 Mandatory QA Guardrails (from `pipeline_state/03_validasi_qa.md` §6.5):
      1. Default `score_source = "external_api"` (True FT 90'); explicit
         `M50 TRUNCATION BIAS WARNING` when `all` / `1xbet_fallback` / M50 is used.
      2. Explicit separation of `STRUCTURAL_CANDIDATE` vs `EXPLORATORY_GRID_RANGE`
         with `overfit_risk_warning = True` on grid-scanned bounds until `N >= 1,000`.
      3. `BALANCED_MARKET_EFFICIENCY_WARNING` attached to `balanced->balanced` and
         `balanced->balanced->balanced` when evaluating Follow `giving_drop`.
      4. Home vs Away asymmetry & Fading evaluation (`fade_roi_pct`,
         `fade_eff_win_rate_pct`) across perspectives, trajectories, and transitions.
    """
    if score_source not in VALID_SCORE_SOURCES:
        raise ValueError(
            f"score_source must be one of {VALID_SCORE_SOURCES}, got {score_source!r}"
        )

    ext_all_in_input = sum(1 for m in matches if m.get("score_source") == "external_api")
    total_external_api_count = (
        total_external_api_override
        if total_external_api_override is not None
        else (ext_all_in_input if score_source != "1xbet_fallback" else None)
    )

    if score_source == "all":
        filtered = list(matches)
    else:
        filtered = [m for m in matches if m.get("score_source") == score_source]

    comparable = [
        m
        for m in filtered
        if (m.get("is_comparable_3pt", m.get("is_comparable_apple_to_apple")))
        and m.get("ref_handicap_line") is not None
    ]
    comparable_l5h = [m for m in comparable if m.get("is_comparable_on_L5h")]
    non_comparable = [
        m
        for m in filtered
        if not (m.get("is_comparable_3pt", m.get("is_comparable_apple_to_apple")))
    ]

    eff_min_n = (
        int(min_n_non_push)
        if min_n_non_push is not None
        else (5 if len(comparable) < 100 else 20)
    )

    # Guardrails & Warning Banners
    warnings: List[str] = []
    m50_warning_active = score_source in ("all", "1xbet_fallback") or use_m50_score
    if m50_warning_active:
        warnings.append(M50_BIAS_WARNING_BANNER)

    low_sample_active = (
        total_external_api_count is not None
        and total_external_api_count < MIN_EXTERNAL_API_TOTAL_SAMPLE
    ) or (len(comparable) < MIN_DECIDED_SAMPLE_PER_BUCKET)
    if low_sample_active:
        warnings.append(
            f"{LOW_SAMPLE_WARNING_BADGE}: external_api={total_external_api_count}, "
            f"comparable_3pt={len(comparable)}."
        )

    overfit_guardrail = evaluate_overfit_risk_guardrail(
        signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
        total_external_api_count=total_external_api_count,
    )
    if overfit_guardrail["overfit_risk_warning"]:
        warnings.append(
            f"{OVERFIT_RISK_WARNING_BADGE} "
            f"(current external_api={total_external_api_count})."
        )
    warnings.append(BALANCED_MARKET_EFFICIENCY_WARNING)

    # Counterfactual M50 vs FT (diagnostic only)
    counterfactual = _evaluate_counterfactual_m50_vs_ft(comparable, total_external_api_count)

    # Point 1: Perspectives (Cumulative, Strict L5h, Seg1 @10m, Seg1 @1h, Seg2 @10m, 4 Trajectories, Extreme Shift)
    p1_cum = _evaluate_segment_perspective(
        comparable, "5h_10m", "10m", total_external_api_count, use_m50_score
    )
    p1_l5h = _evaluate_segment_perspective(
        comparable_l5h, "5h_10m", "10m", total_external_api_count, use_m50_score
    )
    p1_seg1_10m = _evaluate_segment_perspective(
        comparable, "5h_1h", "10m", total_external_api_count, use_m50_score
    )
    p1_seg1_1h = _evaluate_segment_perspective(
        comparable, "5h_1h", "1h", total_external_api_count, use_m50_score
    )
    p1_seg2 = _evaluate_segment_perspective(
        comparable, "1h_10m", "10m", total_external_api_count, use_m50_score
    )
    p1_traj = _evaluate_trajectories_3pt(comparable, total_external_api_count, use_m50_score)
    p1_extreme = _evaluate_non_comparable_extreme_shift(
        non_comparable, total_external_api_count, use_m50_score
    )

    # Point 2: Bins & Exploratory Optimal Grid Ranges across 3 perspectives & trajectories
    p2_cum = {
        grp: _evaluate_bins_and_ranges_for_segment(
            [r for r in comparable if r.get("movement_group") == grp],
            segment="5h_10m",
            odds_checkpoint="10m",
            min_n_non_push=eff_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        )
        for grp in ("giving_drop", "receiving_drop")
    }
    p2_seg1 = {
        grp: _evaluate_bins_and_ranges_for_segment(
            [r for r in comparable if r.get("movement_group_5h_1h") == grp],
            segment="5h_1h",
            odds_checkpoint="10m",
            min_n_non_push=eff_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        )
        for grp in ("giving_drop", "receiving_drop")
    }
    p2_seg2 = {
        grp: _evaluate_bins_and_ranges_for_segment(
            [r for r in comparable if r.get("movement_group_1h_10m") == grp],
            segment="1h_10m",
            odds_checkpoint="10m",
            min_n_non_push=eff_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        )
        for grp in ("giving_drop", "receiving_drop")
    }

    traj_min_n_small = min(eff_min_n, 15)
    p2_by_traj = {
        "giving_monotonic": _evaluate_bins_and_ranges_for_segment(
            [
                r
                for r in comparable
                if r.get("movement_group") == "giving_drop"
                and r.get("trajectory_pattern") == "monotonic_drop"
            ],
            segment="5h_10m",
            odds_checkpoint="10m",
            min_n_non_push=traj_min_n_small,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        ),
        "giving_late_lineup": _evaluate_bins_and_ranges_for_segment(
            [
                r
                for r in comparable
                if r.get("movement_group") == "giving_drop"
                and r.get("trajectory_pattern") == "late_lineup_drop"
            ],
            segment="5h_10m",
            odds_checkpoint="10m",
            min_n_non_push=eff_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        ),
        "giving_active_late": _evaluate_bins_and_ranges_for_segment(
            [
                r
                for r in comparable
                if r.get("movement_group") == "giving_drop"
                and r.get("trajectory_pattern") in ("monotonic_drop", "late_lineup_drop")
            ],
            segment="5h_10m",
            odds_checkpoint="10m",
            min_n_non_push=eff_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        ),
        "receiving_late_lineup": _evaluate_bins_and_ranges_for_segment(
            [
                r
                for r in comparable
                if r.get("movement_group") == "receiving_drop"
                and r.get("trajectory_pattern") == "late_lineup_drop"
            ],
            segment="5h_10m",
            odds_checkpoint="10m",
            min_n_non_push=eff_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        ),
    }

    # Point 3: Market Balance Segmentation (PRE_5H, PRE_1H, PRE_10M, 2-pt & 3-pt Transitions)
    def _eval_bal_bucket(
        sub: Sequence[Mapping[str, Any]],
        transition_label: Optional[str] = None,
        include_trajectories: bool = True,
    ) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "n_matches": len(sub),
            "cumulative_5h_10m": _evaluate_segment_perspective(
                sub, "5h_10m", "10m", total_external_api_count, use_m50_score
            ),
            "segment1_5h_1h": _evaluate_segment_perspective(
                sub, "5h_1h", "10m", total_external_api_count, use_m50_score
            ),
            "segment2_1h_10m": _evaluate_segment_perspective(
                sub, "1h_10m", "10m", total_external_api_count, use_m50_score
            ),
            "market_efficiency_warning": evaluate_market_efficiency_guardrail(
                transition_label, strategy="follow_giving_drop"
            ),
        }
        if include_trajectories:
            out["trajectories"] = _evaluate_trajectories_3pt(
                sub, total_external_api_count, use_m50_score
            )
        return out

    p3_pre_5h = {
        lbl: _eval_bal_bucket(
            [r for r in comparable if r.get("pre_5h_main_balance_label") == lbl]
        )
        for lbl in ("balanced", "skewed")
    }
    p3_pre_1h = {
        lbl: _eval_bal_bucket(
            [r for r in comparable if r.get("pre_1h_main_balance_label") == lbl]
        )
        for lbl in ("balanced", "skewed")
    }
    p3_pre_10m = {
        lbl: _eval_bal_bucket(
            [r for r in comparable if r.get("pre_10m_main_balance_label") == lbl]
        )
        for lbl in ("balanced", "skewed")
    }
    p3_trans_2pt = {
        tr: _eval_bal_bucket(
            [r for r in comparable if r.get("balance_transition") == tr],
            transition_label=tr,
            include_trajectories=False,
        )
        for tr in BALANCE_TRANSITIONS
    }
    trans_3pt_counts = Counter(
        str(r.get("balance_transition_3pt"))
        for r in comparable
        if r.get("balance_transition_3pt")
    )
    p3_trans_3pt = {
        tr3: _eval_bal_bucket(
            [r for r in comparable if r.get("balance_transition_3pt") == tr3],
            transition_label=tr3,
            include_trajectories=False,
        )
        for tr3, _ in trans_3pt_counts.most_common()
    }

    # Point 4: Additional Signal Factors (Home/Away + Fade, Main Line Shift, Structural vs Exploratory)
    def _home_away_block(
        sub_recs: Sequence[Mapping[str, Any]], segment: str
    ) -> Dict[str, Any]:
        mv_key = "movement_group" if segment == "5h_10m" else f"movement_group_{segment}"
        side_key = "dropped_side" if segment == "5h_10m" else f"dropped_side_{segment}"
        res = _make_segment_side_resolver(segment)
        out: Dict[str, Any] = {}
        for grp in ("giving_drop", "receiving_drop"):
            for side in ("home", "away"):
                s_recs = [
                    r
                    for r in sub_recs
                    if r.get(mv_key) == grp and r.get(side_key) == side
                ]
                flw = evaluate_records(
                    s_recs, res, total_external_api_count, use_m50_score, segment=segment, fade=False
                )
                fad = evaluate_records(
                    s_recs, res, total_external_api_count, use_m50_score, segment=segment, fade=True
                )
                out[f"{grp}_{side}"] = {
                    "follow": flw,
                    "fade": fad,
                    "fade_eff_win_rate_pct": fad["effective_win_rate_pct"],
                    "fade_roi_pct": fad["roi_yield_pct"],
                }
        return out

    home_vs_away_summary = {
        "cumulative_5h_10m": _home_away_block(comparable, "5h_10m"),
        "segment1_5h_1h": _home_away_block(comparable, "5h_1h"),
        "segment2_1h_10m": _home_away_block(comparable, "1h_10m"),
    }

    by_shift_pattern = {
        pat: {
            "n_matches": sum(1 for r in comparable if r.get("main_line_shift_pattern") == pat),
            "giving_drop": evaluate_records(
                [
                    r
                    for r in comparable
                    if r.get("main_line_shift_pattern") == pat
                    and r.get("movement_group") == "giving_drop"
                ],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
            ),
            "receiving_drop": evaluate_records(
                [
                    r
                    for r in comparable
                    if r.get("main_line_shift_pattern") == pat
                    and r.get("movement_group") == "receiving_drop"
                ],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
            ),
        }
        for pat in MAIN_LINE_SHIFT_PATTERNS
    }

    shifted_vs_noshift: Dict[str, Any] = {}
    for seg_name, seg_key, shift_field in (
        ("cumulative_5h_10m", "5h_10m", "main_line_shift_5h_10m"),
        ("segment1_5h_1h", "5h_1h", "main_line_shift_5h_1h"),
        ("segment2_1h_10m", "1h_10m", "main_line_shift_1h_10m"),
    ):
        mv_key = "movement_group" if seg_key == "5h_10m" else f"movement_group_{seg_key}"
        res = _make_segment_side_resolver(seg_key)
        seg_out: Dict[str, Any] = {}
        for grp in ("giving_drop", "receiving_drop"):
            g_recs = [r for r in comparable if r.get(mv_key) == grp]
            sh_recs = [r for r in g_recs if abs(float(r.get(shift_field) or 0.0)) > EPSILON]
            ns_recs = [r for r in g_recs if abs(float(r.get(shift_field) or 0.0)) <= EPSILON]
            seg_out[grp] = {
                "shifted": evaluate_records(
                    sh_recs, res, total_external_api_count, use_m50_score, segment=seg_key
                ),
                "no_shift": evaluate_records(
                    ns_recs, res, total_external_api_count, use_m50_score, segment=seg_key
                ),
            }
        shifted_vs_noshift[seg_name] = seg_out

    # Guardrail #2: Separated STRUCTURAL_CANDIDATE vs EXPLORATORY_GRID_RANGE strategy summaries
    res_s2 = _make_segment_side_resolver("1h_10m")
    ex_s2_delta = _make_segment_metric_extractor("1h_10m", "delta")
    ex_s2_novig = _make_segment_metric_extractor("1h_10m", "novig")
    ex_cum_delta = _make_segment_metric_extractor("5h_10m", "delta")

    seg2_giv = [r for r in comparable if r.get("movement_group_1h_10m") == "giving_drop"]
    seg2_rec = [r for r in comparable if r.get("movement_group_1h_10m") == "receiving_drop"]
    cum_giv = [r for r in comparable if r.get("movement_group") == "giving_drop"]
    cum_rec = [r for r in comparable if r.get("movement_group") == "receiving_drop"]

    structural_candidates: List[Dict[str, Any]] = [
        _build_strategy_candidate(
            name="seg2_giving_drop",
            direction="FOLLOW",
            rule_description="movement_group_1h_10m == 'giving_drop' (post-lineup segment)",
            signal_class=SIGNAL_CLASS_STRUCTURAL,
            metrics=p1_seg2["giving_drop"],
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        _build_strategy_candidate(
            name="giving_active_late",
            direction="FOLLOW",
            rule_description="giving_drop & trajectory_pattern in {'monotonic_drop', 'late_lineup_drop'}",
            signal_class=SIGNAL_CLASS_STRUCTURAL,
            metrics=p1_traj["giving_drop"]["active_late"]["follow"],
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        _build_strategy_candidate(
            name="pre5h_skewed_giving_late_lineup",
            direction="FOLLOW",
            rule_description="pre_5h_main_balance_label == 'skewed' & giving_drop & trajectory_pattern == 'late_lineup_drop'",
            signal_class=SIGNAL_CLASS_STRUCTURAL,
            metrics=p3_pre_5h["skewed"]["trajectories"]["giving_drop"]["late_lineup_drop"]["follow"],
            total_external_api_count=total_external_api_count,
        ),
        _build_strategy_candidate(
            name="seg2_giving_away_follow",
            direction="FOLLOW",
            rule_description="movement_group_1h_10m == 'giving_drop' & dropped_side_1h_10m == 'away'",
            signal_class=SIGNAL_CLASS_STRUCTURAL,
            metrics=p1_seg2["giving_drop_away"],
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        _build_strategy_candidate(
            name="seg2_receiving_away_fade",
            direction="FADE",
            rule_description="Fade (bet Home) when movement_group_1h_10m == 'receiving_drop' & dropped_side_1h_10m == 'away'",
            signal_class=SIGNAL_CLASS_STRUCTURAL,
            metrics=home_vs_away_summary["segment2_1h_10m"]["receiving_drop_away"]["fade"],
            total_external_api_count=total_external_api_count,
        ),
        _build_strategy_candidate(
            name="cum_receiving_late_lineup_away_fade",
            direction="FADE",
            rule_description="Fade (bet Home) when receiving_drop & trajectory_pattern == 'late_lineup_drop' & dropped_side == 'away'",
            signal_class=SIGNAL_CLASS_STRUCTURAL,
            metrics=evaluate_records(
                [
                    r
                    for r in cum_rec
                    if r.get("trajectory_pattern") == "late_lineup_drop"
                    and r.get("dropped_side") == "away"
                ],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
                fade=True,
            ),
            total_external_api_count=total_external_api_count,
        ),
        _build_strategy_candidate(
            name="cum_giving_early_hold_fade",
            direction="FADE",
            rule_description="Fade opposite side when giving_drop & trajectory_pattern == 'early_drop_hold'",
            signal_class=SIGNAL_CLASS_STRUCTURAL,
            metrics=p1_traj["giving_drop"]["early_drop_hold"]["fade"],
            total_external_api_count=total_external_api_count,
        ),
    ]

    exploratory_grid_candidates: List[Dict[str, Any]] = [
        _build_strategy_candidate(
            name="seg2_giving_delta_008_018",
            direction="FOLLOW",
            rule_description="movement_group_1h_10m == 'giving_drop' & delta_1h_10m in [0.08, 0.18]",
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            metrics=evaluate_records(
                [
                    r
                    for r in seg2_giv
                    if (v := ex_s2_delta(r)) is not None and 0.08 - EPSILON <= v <= 0.18 + EPSILON
                ],
                res_s2,
                total_external_api_count,
                use_m50_score,
                segment="1h_10m",
            ),
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        _build_strategy_candidate(
            name="cum_giving_active_late_delta_000_010",
            direction="FOLLOW",
            rule_description="giving_drop & active_late & delta_5h_10m in (0.00, 0.10]",
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            metrics=evaluate_records(
                [
                    r
                    for r in cum_giv
                    if r.get("trajectory_pattern") in ("monotonic_drop", "late_lineup_drop")
                    and (v := ex_cum_delta(r)) is not None
                    and 0.0 < v <= 0.10 + EPSILON
                ],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
            ),
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        _build_strategy_candidate(
            name="cum_giving_late_lineup_delta_000_009",
            direction="FOLLOW",
            rule_description="giving_drop & trajectory_pattern == 'late_lineup_drop' & delta_5h_10m in [0.00, 0.09]",
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            metrics=evaluate_records(
                [
                    r
                    for r in cum_giv
                    if r.get("trajectory_pattern") == "late_lineup_drop"
                    and (v := ex_cum_delta(r)) is not None
                    and -EPSILON <= v <= 0.09 + EPSILON
                ],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
            ),
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        _build_strategy_candidate(
            name="seg2_giving_novig_3_6",
            direction="FOLLOW",
            rule_description="movement_group_1h_10m == 'giving_drop' & delta_novig_1h_10m_pp in [3.0, 6.0]",
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            metrics=evaluate_records(
                [
                    r
                    for r in seg2_giv
                    if (v := ex_s2_novig(r)) is not None and 3.0 - EPSILON <= v <= 6.0 + EPSILON
                ],
                res_s2,
                total_external_api_count,
                use_m50_score,
                segment="1h_10m",
            ),
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        _build_strategy_candidate(
            name="cum_giving_delta_000_009",
            direction="FOLLOW",
            rule_description="giving_drop & delta_5h_10m in [0.00, 0.09]",
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            metrics=evaluate_records(
                [
                    r
                    for r in cum_giv
                    if (v := ex_cum_delta(r)) is not None and -EPSILON <= v <= 0.09 + EPSILON
                ],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
            ),
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        _build_strategy_candidate(
            name="cum_receiving_delta_010_035_fade",
            direction="FADE",
            rule_description="Fade when receiving_drop & delta_5h_10m in (0.10, 0.35]",
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            metrics=evaluate_records(
                [
                    r
                    for r in cum_rec
                    if (v := ex_cum_delta(r)) is not None and 0.10 < v <= 0.35 + EPSILON
                ],
                _resolve_dropped_or_novig_side,
                total_external_api_count,
                use_m50_score,
                fade=True,
            ),
            total_external_api_count=total_external_api_count,
        ),
        _build_strategy_candidate(
            name="seg2_receiving_delta_005_020_fade",
            direction="FADE",
            rule_description="Fade when movement_group_1h_10m == 'receiving_drop' & delta_1h_10m in (0.05, 0.20]",
            signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
            metrics=evaluate_records(
                [
                    r
                    for r in seg2_rec
                    if (v := ex_s2_delta(r)) is not None and 0.05 < v <= 0.20 + EPSILON
                ],
                res_s2,
                total_external_api_count,
                use_m50_score,
                segment="1h_10m",
                fade=True,
            ),
            total_external_api_count=total_external_api_count,
        ),
    ]

    return {
        "mode": "trajectory",
        "score_source": score_source,
        "use_m50_score": use_m50_score,
        "n_all_3pt": len(filtered),
        "n_comparable_3pt": len(comparable),
        "n_comparable_on_L5h": len(comparable_l5h),
        "n_non_comparable_extreme_shift": len(non_comparable),
        "total_external_api_count": total_external_api_count,
        "ft_provider_counts": dict(
            Counter(str(r.get("ft_provider") or "unknown") for r in filtered)
        ),
        "line_match_categories_3pt": dict(
            Counter(r.get("line_match_category_3pt", r.get("line_match_category")) for r in filtered)
        ),
        "movement_group_counts_by_segment": {
            "5h_1h": dict(Counter(r.get("movement_group_5h_1h") for r in comparable)),
            "1h_10m": dict(Counter(r.get("movement_group_1h_10m") for r in comparable)),
            "5h_10m": dict(Counter(r.get("movement_group") for r in comparable)),
        },
        "trajectory_pattern_counts": dict(
            Counter(r.get("trajectory_pattern") for r in comparable if r.get("trajectory_pattern"))
        ),
        "m50_truncation_bias_warning": M50_BIAS_WARNING_BANNER if m50_warning_active else None,
        "low_sample_warning_badge": LOW_SAMPLE_WARNING_BADGE if low_sample_active else None,
        "sample_size_warning": low_sample_active,
        "overfit_risk_warning": overfit_guardrail["overfit_risk_warning"],
        "overfit_risk_warning_badge": overfit_guardrail["overfit_risk_warning_badge"],
        "balanced_market_efficiency_warning": BALANCED_MARKET_EFFICIENCY_WARNING,
        "warnings": warnings,
        "counterfactual_m50_vs_ft": counterfactual,
        "point1_perspectives": {
            "cumulative_5h_10m": p1_cum,
            "strict_L5h_cumulative": p1_l5h,
            "segment1_5h_1h_at_10m_odds": p1_seg1_10m,
            "segment1_5h_1h_at_1h_odds": p1_seg1_1h,
            "segment2_1h_10m": p1_seg2,
            "trajectories_3pt": p1_traj,
            "non_comparable_extreme_shift": p1_extreme,
        },
        "point2_bins_and_optimal_ranges": {
            "cumulative_5h_10m": p2_cum,
            "segment1_5h_1h": p2_seg1,
            "segment2_1h_10m": p2_seg2,
            "by_trajectory_cumulative": p2_by_traj,
        },
        "point3_balance_segmentation": {
            "pre_5h": p3_pre_5h,
            "pre_1h": p3_pre_1h,
            "pre_10m": p3_pre_10m,
            "transition_2pt": p3_trans_2pt,
            "transition_3pt": p3_trans_3pt,
        },
        "point4_additional_signal_factors": {
            "home_vs_away_summary": home_vs_away_summary,
            "main_line_shift_effects": {
                "by_shift_pattern_cumulative": by_shift_pattern,
                "shifted_vs_noshift_by_segment": shifted_vs_noshift,
            },
            "structural_candidates": structural_candidates,
            "exploratory_grid_candidates": exploratory_grid_candidates,
        },
    }


# =============================================================================
# Terminal Report Formatter & CLI Entrypoint
# =============================================================================


def _fmt_num(value: Optional[float], suffix: str = "", digits: int = 2, signed: bool = False) -> str:
    if value is None:
        return "N/A"
    fmt = f"{value:+.{digits}f}" if signed else f"{value:.{digits}f}"
    return f"{fmt}{suffix}"


def _fmt_ci(ci: Sequence[Optional[float]]) -> str:
    if len(ci) != 2 or ci[0] is None or ci[1] is None:
        return "[N/A]"
    return f"[{ci[0]:.1f}%, {ci[1]:.1f}%]"


def _render_table(headers: Sequence[str], rows: Sequence[Sequence[str]], right_align: Iterable[int] = ()) -> str:
    """Render a clean ASCII table for terminal display."""
    right_set = set(right_align)
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(cell))

    def _fmt_row(cells: Sequence[str]) -> str:
        parts = []
        for i, cell in enumerate(cells):
            parts.append(cell.rjust(widths[i]) if i in right_set else cell.ljust(widths[i]))
        return "| " + " | ".join(parts) + " |"

    sep = "+-" + "-+-".join("-" * w for w in widths) + "-+"
    lines = [sep, _fmt_row(headers), sep]
    for row in rows:
        lines.append(_fmt_row(row))
    lines.append(sep)
    return "\n".join(lines)


def format_terminal_report(report: Mapping[str, Any], source_label: str = "") -> str:
    """Format an analysis report dictionary into a readable multi-table terminal report."""
    lines: List[str] = []
    bar = "=" * 96
    lines.append(bar)
    lines.append(f"PRE-MATCH ODDS DROP ANALYSIS (PRE_5H -> PRE_10M) | score_source = {report['score_source']}")
    if source_label:
        lines.append(f"Data Source : {source_label}")
    lines.append(
        f"Sample Size : paired={report['n_total_paired']} | comparable={report['n_comparable']} "
        f"(on L_5h={report['n_comparable_on_L5h']}) | shifted_far={report['n_non_comparable_shifted_far']}"
    )
    lines.append(bar)

    # Mandatory QA Guardrail Banners
    if report.get("m50_truncation_bias_warning"):
        lines.append("")
        lines.append("!" * 96)
        lines.append(f"  {report['m50_truncation_bias_warning']}")
        lines.append("!" * 96)

    if report.get("low_sample_warning_badge"):
        lines.append("")
        lines.append("*" * 96)
        lines.append(
            f"  [!] {report['low_sample_warning_badge']} "
            f"(external_api={report.get('total_external_api_count')}, min required={MIN_EXTERNAL_API_TOTAL_SAMPLE})"
        )
        lines.append("*" * 96)

    # Section 1: Movement Groups
    p1 = report["poin1_movement_groups"]
    comp = p1["comparators"]
    lines.append("\n[1] PERBANDINGAN KELOMPOK PERGERAKAN ODDS (PRE_5H -> PRE_10M)")
    headers_1 = [
        "Group", "N (Dec)", "W/HW/P/HL/L", "EffWR%", "95% Wilson CI",
        "Strict%", "AnyWR%", "ROI%", "Profit", "Brier", "Warn",
    ]
    rows_1: List[List[str]] = []
    group_entries = [
        ("giving_drop (Fav)", p1["giving_drop"]),
        ("receiving_drop (Dog)", p1["receiving_drop"]),
        ("dnb_drop (L=0.00)", comp["dnb_drop_combined"]),
        ("both_drop (novig up)", comp["both_drop_novig_strengthened"]),
        ("unchanged (as Fav)", comp["unchanged_as_favorite"]),
        ("unchanged (as Dog)", comp["unchanged_as_underdog"]),
        ("both_rose (as Fav)", comp["both_rose_as_favorite"]),
        ("both_rose (as Dog)", comp["both_rose_as_underdog"]),
    ]
    for name, m in group_entries:
        wdl = f"{m['win']}/{m['half_win']}/{m['push']}/{m['half_lose']}/{m['lose']}"
        rows_1.append(
            [
                name,
                f"{m['n_total']} ({m['n_non_push']})",
                wdl,
                _fmt_num(m["effective_win_rate_pct"], "%"),
                _fmt_ci(m["effective_win_rate_ci95_pct"]),
                _fmt_num(m["strict_full_win_rate_non_push_pct"], "%"),
                _fmt_num(m["any_win_rate_pct"], "%"),
                _fmt_num(m["roi_yield_pct"], "%", signed=True),
                _fmt_num(m["flat_stake_profit_units"], "u", signed=True),
                _fmt_num(m["brier_score_all"], "", digits=4),
                "LOW_N" if m["sample_size_warning"] else "OK",
            ]
        )
    lines.append(_render_table(headers_1, rows_1, right_align=(1, 3, 5, 6, 7, 8, 9)))

    cmp_gr = p1["comparison_giving_vs_receiving"]
    ew_test = cmp_gr["effective_win_rate_test"]
    lines.append(
        f"  Giving vs Receiving: EffWR diff = {_fmt_num(ew_test['diff_pp'], ' pp', signed=True)} "
        f"(z={_fmt_num(ew_test['z_score'], '', digits=3)}, p={_fmt_num(ew_test['p_value'], '', digits=4)}), "
        f"ROI diff = {_fmt_num(cmp_gr['roi_diff_pp'], ' pp', signed=True)}"
    )

    # Section 2: Drop Magnitude Bins & Optimal Ranges
    p2 = report["poin2_drop_magnitude_and_optimal_ranges"]
    for group_key, title in (
        ("receiving_drop", "UNDERDOG TURUN ODDS (receiving_drop)"),
        ("giving_drop", "FAVORIT TURUN ODDS (giving_drop)"),
    ):
        lines.append(f"\n[2] DISTRIBUSI BIN PENURUNAN — {title}")
        headers_2 = ["Metric / Bin", "N (Dec)", "W/HW/P/HL/L", "EffWR%", "95% Wilson CI", "ROI%", "Profit", "Warn"]
        rows_2: List[List[str]] = []
        for b in p2[group_key]["bins_delta_odds"]:
            wdl = f"{b['win']}/{b['half_win']}/{b['push']}/{b['half_lose']}/{b['lose']}"
            rows_2.append(
                [
                    f"delta {b['bin_label']}",
                    f"{b['n_total']} ({b['n_non_push']})",
                    wdl,
                    _fmt_num(b["effective_win_rate_pct"], "%"),
                    _fmt_ci(b["effective_win_rate_ci95_pct"]),
                    _fmt_num(b["roi_yield_pct"], "%", signed=True),
                    _fmt_num(b["flat_stake_profit_units"], "u", signed=True),
                    "LOW_N" if b["sample_size_warning"] else "OK",
                ]
            )
        for b in p2[group_key]["bins_pct_drop"]:
            wdl = f"{b['win']}/{b['half_win']}/{b['push']}/{b['half_lose']}/{b['lose']}"
            rows_2.append(
                [
                    f"pct   {b['bin_label']}",
                    f"{b['n_total']} ({b['n_non_push']})",
                    wdl,
                    _fmt_num(b["effective_win_rate_pct"], "%"),
                    _fmt_ci(b["effective_win_rate_ci95_pct"]),
                    _fmt_num(b["roi_yield_pct"], "%", signed=True),
                    _fmt_num(b["flat_stake_profit_units"], "u", signed=True),
                    "LOW_N" if b["sample_size_warning"] else "OK",
                ]
            )
        lines.append(_render_table(headers_2, rows_2, right_align=(1, 3, 5, 6)))

        for opt_key, label, unit in (
            ("optimal_range_delta_odds", "Optimal delta_odds (Wilson LCB 95%)", ""),
            ("optimal_range_pct_drop", "Optimal pct_drop   (Wilson LCB 95%)", "%"),
        ):
            opt = p2[group_key][opt_key]
            best = opt.get("best_by_wilson_lcb95")
            if best:
                warn_tag = " [LOW_N]" if best["sample_size_warning"] else ""
                lines.append(
                    f"  {label} (min_n={opt['min_n_non_push']}): "
                    f"[{best['range_min']:.2f}{unit}, {best['range_max']:.2f}{unit}] -> "
                    f"N={best['n_total']} (dec={best['n_non_push']}), "
                    f"EffWR={_fmt_num(best['effective_win_rate_pct'], '%')} "
                    f"{_fmt_ci(best['effective_win_rate_ci95_pct'])}, "
                    f"ROI={_fmt_num(best['roi_yield_pct'], '%', signed=True)}{warn_tag}"
                )
            else:
                lines.append(
                    f"  {label} (min_n={opt['min_n_non_push']}): no window met min_n_non_push"
                )

    # Section 3: Market Balance Segmentation
    p3 = report["poin3_balance_segmentation"]
    lines.append("\n[3] SEGMENTASI LABEL PASAR (balanced vs skewed)")
    headers_3 = [
        "Basis / Segment", "N_comp", "Giv N(Dec)", "Giv EffWR%", "Giv ROI%",
        "Rec N(Dec)", "Rec EffWR%", "Rec ROI%", "Rec Warn",
    ]
    rows_3: List[List[str]] = []
    for basis_title, seg_dict in (
        ("PRE_5H", p3["by_pre_5h_main_balance_label"]),
        ("PRE_10M", p3["by_pre_10m_main_balance_label"]),
        ("TRANS", p3["by_balance_transition"]),
    ):
        for seg_name, seg in seg_dict.items():
            gm = seg["giving_drop"]
            rm = seg["receiving_drop"]
            rows_3.append(
                [
                    f"{basis_title}: {seg_name}",
                    str(seg["n_comparable_in_segment"]),
                    f"{gm['n_total']} ({gm['n_non_push']})",
                    _fmt_num(gm["effective_win_rate_pct"], "%"),
                    _fmt_num(gm["roi_yield_pct"], "%", signed=True),
                    f"{rm['n_total']} ({rm['n_non_push']})",
                    _fmt_num(rm["effective_win_rate_pct"], "%"),
                    _fmt_num(rm["roi_yield_pct"], "%", signed=True),
                    "LOW_N" if rm["sample_size_warning"] else "OK",
                ]
            )
    lines.append(_render_table(headers_3, rows_3, right_align=(1, 2, 3, 4, 5, 6, 7)))
    return "\n".join(lines)


def format_trajectory_terminal_report(
    report: Mapping[str, Any],
    source_label: str = "",
) -> str:
    """Format a 3-point trajectory analysis report (`PRE_5H -> PRE_1H -> PRE_10M`) for terminal output."""
    lines: List[str] = []
    bar = "=" * 112
    lines.append(bar)
    lines.append(
        f"PRE-MATCH 3-POINT TRAJECTORY ANALYSIS (PRE_5H -> PRE_1H -> PRE_10M) | "
        f"score_source = {report['score_source']}"
    )
    if source_label:
        lines.append(f"Data Source : {source_label}")
    lines.append(
        f"Sample Size : 3-pt complete={report['n_all_3pt']} | comparable_3pt={report['n_comparable_3pt']} "
        f"(on L_5h={report['n_comparable_on_L5h']}) | shifted_far={report['n_non_comparable_extreme_shift']}"
    )
    if report.get("ft_provider_counts"):
        prov_str = ", ".join(
            f"{k}={v}" for k, v in sorted(report["ft_provider_counts"].items(), key=lambda kv: -kv[1])
        )
        lines.append(f"FT Providers: {prov_str}")
    lines.append(bar)

    # Mandatory QA Guardrail Banners
    if report.get("m50_truncation_bias_warning"):
        lines.append("")
        lines.append("!" * 112)
        lines.append(f"  {report['m50_truncation_bias_warning']}")
        lines.append("!" * 112)

    if report.get("low_sample_warning_badge"):
        lines.append("")
        lines.append("*" * 112)
        lines.append(
            f"  [!] {report['low_sample_warning_badge']} "
            f"(external_api={report.get('total_external_api_count')}, min required={MIN_EXTERNAL_API_TOTAL_SAMPLE})"
        )
        lines.append("*" * 112)

    if report.get("overfit_risk_warning_badge"):
        lines.append("")
        lines.append("-" * 112)
        lines.append(
            f"  [GUARDRAIL #2 — ANTI-OVERFITTING] {report['overfit_risk_warning_badge']} "
            f"(current external_api={report.get('total_external_api_count')})"
        )
        lines.append(f"  [GUARDRAIL #3 — MARKET EFFICIENCY] {report['balanced_market_efficiency_warning']}")
        lines.append("-" * 112)

    # [1] Multi-Perspective Comparison
    p1 = report["point1_perspectives"]
    lines.append("\n[1] PERBANDINGAN 3 PERSPEKTIF WAKTU (KUMULATIF 5H->10M | SEGMEN 1 5H->1H | SEGMEN 2 1H->10M)")
    headers_1 = [
        "Perspective / Group", "N (Dec)", "W/HW/P/HL/L", "EffWR%", "95% Wilson CI",
        "ROI%", "Profit", "Fade EffWR%", "Fade ROI%", "Brier", "Warn",
    ]
    rows_1: List[List[str]] = []
    for label, persp in (
        ("Cum 5H->10M", p1["cumulative_5h_10m"]),
        ("Seg1 5H->1H (@10m)", p1["segment1_5h_1h_at_10m_odds"]),
        ("Seg1 5H->1H (@1h)", p1["segment1_5h_1h_at_1h_odds"]),
        ("Seg2 1H->10M", p1["segment2_1h_10m"]),
    ):
        for g_key, g_short in (("giving_drop", "giving_drop"), ("receiving_drop", "receiving_drop")):
            m = persp[g_key]
            fm = persp[f"{g_key}_fade"]
            wdl = f"{m['win']}/{m['half_win']}/{m['push']}/{m['half_lose']}/{m['lose']}"
            rows_1.append(
                [
                    f"{label} | {g_short}",
                    f"{m['n_total']} ({m['n_non_push']})",
                    wdl,
                    _fmt_num(m["effective_win_rate_pct"], "%"),
                    _fmt_ci(m["effective_win_rate_ci95_pct"]),
                    _fmt_num(m["roi_yield_pct"], "%", signed=True),
                    _fmt_num(m["flat_stake_profit_units"], "u", signed=True),
                    _fmt_num(fm["effective_win_rate_pct"], "%"),
                    _fmt_num(fm["roi_yield_pct"], "%", signed=True),
                    _fmt_num(m["brier_score_all"], "", digits=4),
                    "LOW_N" if m["sample_size_warning"] else "OK",
                ]
            )
    lines.append(_render_table(headers_1, rows_1, right_align=(1, 3, 5, 6, 7, 8, 9)))

    for label, persp in (
        ("Cum 5H->10M", p1["cumulative_5h_10m"]),
        ("Seg1 5H->1H", p1["segment1_5h_1h_at_10m_odds"]),
        ("Seg2 1H->10M", p1["segment2_1h_10m"]),
    ):
        diff = persp["diff_giving_minus_receiving"]
        ew = diff["effective_win_rate_test"]
        lines.append(
            f"  {label} Giving vs Receiving: EffWR diff = {_fmt_num(ew['diff_pp'], ' pp', signed=True)} "
            f"(z={_fmt_num(ew['z_score'], '', digits=3)}, p={_fmt_num(ew['p_value'], '', digits=4)}), "
            f"ROI diff = {_fmt_num(diff['roi_diff_pp'], ' pp', signed=True)}"
        )

    # [2] 4-Pattern 3-Point Trajectory Partition + active_late vs early_only
    traj = p1["trajectories_3pt"]
    lines.append("\n[2] PARTISI 4 POLA TRAYEKTORI 3-TITIK & AGREGASI active_late vs early_only")
    headers_2 = [
        "Group | Trajectory Pattern", "N (Dec)", "W/HW/P/HL/L", "EffWR%", "95% Wilson CI",
        "ROI%", "Profit", "Fade EffWR%", "Fade ROI%", "Brier",
    ]
    rows_2: List[List[str]] = []
    pat_order = (
        ("monotonic_drop", "1. monotonic_drop"),
        ("early_drop_hold", "2. early_drop_hold"),
        ("late_lineup_drop", "3. late_lineup_drop"),
        ("early_drop_rebound", "4. early_drop_rebound"),
        ("active_late", "-> active_late (1+3)"),
        ("early_only", "-> early_only (2+4)"),
    )
    for g_key, g_lbl in (("giving_drop", "GIV"), ("receiving_drop", "REC")):
        for p_key, p_lbl in pat_order:
            bundle = traj[g_key][p_key]
            m = bundle["follow"]
            wdl = f"{m['win']}/{m['half_win']}/{m['push']}/{m['half_lose']}/{m['lose']}"
            rows_2.append(
                [
                    f"{g_lbl} | {p_lbl}",
                    f"{m['n_total']} ({m['n_non_push']})",
                    wdl,
                    _fmt_num(m["effective_win_rate_pct"], "%"),
                    _fmt_ci(m["effective_win_rate_ci95_pct"]),
                    _fmt_num(m["roi_yield_pct"], "%", signed=True),
                    _fmt_num(m["flat_stake_profit_units"], "u", signed=True),
                    _fmt_num(bundle["fade_eff_win_rate_pct"], "%"),
                    _fmt_num(bundle["fade_roi_pct"], "%", signed=True),
                    _fmt_num(m["brier_score_all"], "", digits=4),
                ]
            )
    lines.append(_render_table(headers_2, rows_2, right_align=(1, 3, 5, 6, 7, 8, 9)))

    d_late = traj["diff_giving_minus_receiving_by_pattern"]["late_lineup_drop"]["effective_win_rate_test"]
    d_act = traj["diff_giving_minus_receiving_by_pattern"]["active_late"]["effective_win_rate_test"]
    d_giv_ae = traj["giving_drop"]["diff_active_late_vs_early_only"]["effective_win_rate_test"]
    lines.append(
        f"  Giv vs Rec on late_lineup_drop : {_fmt_num(d_late['diff_pp'], ' pp', signed=True)} "
        f"(z={_fmt_num(d_late['z_score'], '', digits=3)}, p={_fmt_num(d_late['p_value'], '', digits=4)})"
    )
    lines.append(
        f"  Giv vs Rec on active_late      : {_fmt_num(d_act['diff_pp'], ' pp', signed=True)} "
        f"(z={_fmt_num(d_act['z_score'], '', digits=3)}, p={_fmt_num(d_act['p_value'], '', digits=4)})"
    )
    lines.append(
        f"  Giv active_late vs early_only  : {_fmt_num(d_giv_ae['diff_pp'], ' pp', signed=True)} "
        f"(z={_fmt_num(d_giv_ae['z_score'], '', digits=3)}, p={_fmt_num(d_giv_ae['p_value'], '', digits=4)})"
    )

    # [3] Drop Bins (Seg2 & Cum) & Exploratory Grid Ranges
    p2 = report["point2_bins_and_optimal_ranges"]
    lines.append("\n[3] RENTANG OPTIMAL GRID SCAN [EXPLORATORY_GRID_RANGE — OVERFIT RISK WARNING]")
    headers_3 = [
        "Perspective / Group / Metric", "Grid Range", "N (Dec)", "EffWR%",
        "95% Wilson CI", "ROI%", "Profit", "Class / Guardrail",
    ]
    rows_3: List[List[str]] = []
    opt_specs = [
        ("Cum 5H->10M | giving", p2["cumulative_5h_10m"]["giving_drop"]),
        ("Cum 5H->10M | receiving", p2["cumulative_5h_10m"]["receiving_drop"]),
        ("Seg2 1H->10M | giving", p2["segment2_1h_10m"]["giving_drop"]),
        ("Seg2 1H->10M | receiving", p2["segment2_1h_10m"]["receiving_drop"]),
        ("Traj late_lineup | giving", p2["by_trajectory_cumulative"]["giving_late_lineup"]),
        ("Traj active_late | giving", p2["by_trajectory_cumulative"]["giving_active_late"]),
    ]
    for title, blk in opt_specs:
        for opt_key, m_lbl, unit in (
            ("optimal_delta_odds", "delta", ""),
            ("optimal_pct_drop", "pct", "%"),
            ("optimal_delta_novig_pp", "novig", "pp"),
        ):
            opt = blk[opt_key]
            best = opt.get("best_by_wilson_lcb95")
            if not best:
                continue
            badge = "EXPLORATORY [OVERFIT_RISK]" if opt.get("overfit_risk_warning") else "OOS_VALIDATED"
            rows_3.append(
                [
                    f"{title} ({m_lbl})",
                    f"[{best['range_min']:.2f}{unit}, {best['range_max']:.2f}{unit}]",
                    f"{best['n_total']} ({best['n_non_push']})",
                    _fmt_num(best["effective_win_rate_pct"], "%"),
                    _fmt_ci(best["effective_win_rate_ci95_pct"]),
                    _fmt_num(best["roi_yield_pct"], "%", signed=True),
                    _fmt_num(best["flat_stake_profit_units"], "u", signed=True),
                    badge,
                ]
            )
    lines.append(_render_table(headers_3, rows_3, right_align=(2, 3, 5, 6)))

    # [4] Market Balance Segmentation & Efficiency Guardrail
    p3 = report["point3_balance_segmentation"]
    lines.append("\n[4] SEGMENTASI KUALITAS PASAR (balanced vs skewed | PRE_5H, PRE_1H, PRE_10M & TRANSISI)")
    headers_4 = [
        "Basis / Segment", "N_comp", "Seg2 Giv EffWR/ROI", "Cum Giv Follow ROI",
        "Cum Rec Follow ROI", "Cum Rec FADE ROI", "Efficiency Guardrail",
    ]
    rows_4: List[List[str]] = []
    for basis_lbl, seg_dict in (
        ("PRE_5H", p3["pre_5h"]),
        ("PRE_1H", p3["pre_1h"]),
        ("PRE_10M", p3["pre_10m"]),
        ("TRANS_2PT", p3["transition_2pt"]),
    ):
        for seg_name, seg in seg_dict.items():
            s2g = seg["segment2_1h_10m"]["giving_drop"]
            cg = seg["cumulative_5h_10m"]["giving_drop"]
            cr = seg["cumulative_5h_10m"]["receiving_drop"]
            crf = seg["cumulative_5h_10m"]["receiving_drop_fade"]
            eff_warn = "BALANCED_EFFICIENCY_WARN" if seg.get("market_efficiency_warning") else "OK"
            rows_4.append(
                [
                    f"{basis_lbl}: {seg_name}",
                    str(seg["n_matches"]),
                    f"{_fmt_num(s2g['effective_win_rate_pct'], '%')} / {_fmt_num(s2g['roi_yield_pct'], '%', signed=True)} (N={s2g['n_total']})",
                    f"{_fmt_num(cg['roi_yield_pct'], '%', signed=True)} (N={cg['n_total']})",
                    f"{_fmt_num(cr['roi_yield_pct'], '%', signed=True)} (N={cr['n_total']})",
                    f"{_fmt_num(crf['roi_yield_pct'], '%', signed=True)} ({_fmt_num(crf['effective_win_rate_pct'], '%')})",
                    eff_warn,
                ]
            )
    lines.append(_render_table(headers_4, rows_4, right_align=(1, 2, 3, 4, 5)))

    # [5] Home vs Away Asymmetry + Fade
    p4 = report["point4_additional_signal_factors"]
    ha = p4["home_vs_away_summary"]
    lines.append("\n[5] ASIMETRI HOME vs AWAY & EVALUASI FADING (KUMULATIF & SEGMEN 2)")
    headers_5 = [
        "Segment | Group & Side", "N (Dec)", "Follow EffWR%", "95% Wilson CI",
        "Follow ROI%", "Fade EffWR%", "Fade ROI%", "Fade Profit",
    ]
    rows_5: List[List[str]] = []
    for seg_k, seg_lbl in (("cumulative_5h_10m", "Cum 5H->10M"), ("segment2_1h_10m", "Seg2 1H->10M")):
        for key in ("giving_drop_home", "giving_drop_away", "receiving_drop_home", "receiving_drop_away"):
            blk = ha[seg_k][key]
            flw = blk["follow"]
            fad = blk["fade"]
            rows_5.append(
                [
                    f"{seg_lbl} | {key}",
                    f"{flw['n_total']} ({flw['n_non_push']})",
                    _fmt_num(flw["effective_win_rate_pct"], "%"),
                    _fmt_ci(flw["effective_win_rate_ci95_pct"]),
                    _fmt_num(flw["roi_yield_pct"], "%", signed=True),
                    _fmt_num(fad["effective_win_rate_pct"], "%"),
                    _fmt_num(fad["roi_yield_pct"], "%", signed=True),
                    _fmt_num(fad["flat_stake_profit_units"], "u", signed=True),
                ]
            )
    lines.append(_render_table(headers_5, rows_5, right_align=(1, 2, 4, 5, 6, 7)))

    # [6] Separated Strategy Candidates: STRUCTURAL_CANDIDATE vs EXPLORATORY_GRID_RANGE
    lines.append("\n[6] KANDIDAT STRATEGI — PEMISAHAN STRUCTURAL_CANDIDATE vs EXPLORATORY_GRID_RANGE")
    headers_6 = [
        "Class", "Dir", "Candidate Name", "N (Dec)", "EffWR%", "95% Wilson CI",
        "ROI%", "Profit", "Overfit Warn",
    ]
    rows_6: List[List[str]] = []
    for cand in (*p4["structural_candidates"], *p4["exploratory_grid_candidates"]):
        m = cand["metrics"]
        rows_6.append(
            [
                cand["signal_class"],
                cand["direction"],
                cand["name"],
                f"{m['n_total']} ({m['n_non_push']})",
                _fmt_num(m["effective_win_rate_pct"], "%"),
                _fmt_ci(m["effective_win_rate_ci95_pct"]),
                _fmt_num(m["roi_yield_pct"], "%", signed=True),
                _fmt_num(m["flat_stake_profit_units"], "u", signed=True),
                "YES (OOS<1000)" if cand["overfit_risk_warning"] else "NO",
            ]
        )
    lines.append(_render_table(headers_6, rows_6, right_align=(3, 4, 6, 7)))

    # [7] Paired Counterfactual Diagnostic (True FT 90' vs M50)
    cf = report.get("counterfactual_m50_vs_ft") or {}
    if cf.get("n_paired_with_m50", 0) > 0:
        lines.append(
            f"\n[7] DIAGNOSTIK COUNTERFACTUAL (True FT 90' vs M50 — N={cf['n_paired_with_m50']}; "
            "M50 TRUNCATION BIAS DIAGNOSTIC ONLY)"
        )
        headers_7 = [
            "Group (Cum 5H->10M)", "N", "FT EffWR% / ROI%", "M50 EffWR% / ROI%",
            "M50-FT Bias (WR / ROI)", "Outcome Changed", "FT Profit Recovery",
        ]
        rows_7: List[List[str]] = []
        for g_key in ("giving_drop", "receiving_drop", "unchanged_as_favorite", "unchanged_as_underdog"):
            blk = cf[g_key]
            ft = blk["ft"]
            m50 = blk["m50"]
            rows_7.append(
                [
                    g_key,
                    str(blk["n_total"]),
                    f"{_fmt_num(ft['effective_win_rate_pct'], '%')} / {_fmt_num(ft['roi_yield_pct'], '%', signed=True)}",
                    f"{_fmt_num(m50['effective_win_rate_pct'], '%')} / {_fmt_num(m50['roi_yield_pct'], '%', signed=True)}",
                    f"{_fmt_num(blk['bias_m50_minus_ft_eff_wr_pp'], 'pp', signed=True)} / {_fmt_num(blk['bias_m50_minus_ft_roi_pp'], 'pp', signed=True)}",
                    f"{blk['n_outcome_changed']} ({_fmt_num(blk['pct_outcome_changed'], '%')})",
                    _fmt_num(blk["net_profit_recovery_ft_minus_m50_u"], "u", signed=True),
                ]
            )
        lines.append(_render_table(headers_7, rows_7, right_align=(1, 2, 3, 4, 5, 6)))

    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m src.analysis.prematch_drop",
        description=(
            "Analyze Pre-Match Asian Handicap odds drops in 3-point trajectory mode "
            "(PRE_5H -> PRE_1H -> PRE_10M, default) or 2-point cumulative mode "
            "(PRE_5H -> PRE_10M) from Supabase or a local JSON dataset."
        ),
    )
    parser.add_argument(
        "--mode",
        choices=VALID_ANALYSIS_MODES,
        default="trajectory",
        help="Analysis mode: 'trajectory' (3-point PRE_5H->PRE_1H->PRE_10M, default) or 'cumulative' (2-point).",
    )
    parser.add_argument(
        "--source",
        choices=VALID_SCORE_SOURCES,
        default="external_api",
        help="Score source filter (default: external_api = True FT 90').",
    )
    parser.add_argument(
        "--completeness",
        choices=("prematch_eligible", "full_complete", "prematch_only", "all"),
        default="prematch_eligible",
        help=(
            "Dataset completeness filter when querying Supabase: "
            "'prematch_eligible' (default: full_complete + prematch_only), "
            "'full_complete', 'prematch_only', or 'all'."
        ),
    )
    parser.add_argument(
        "--json-file",
        type=str,
        default=None,
        help="Optional local JSON file path (e.g., pipeline_state/dataset_prematch_trajectory.json). "
        "If omitted, loads live data directly from Supabase via .env.",
    )
    parser.add_argument(
        "--min-n",
        type=int,
        default=None,
        help="Override minimum decided sample size (n_non_push) for optimal drop range scan.",
    )
    parser.add_argument(
        "--output-json",
        type=str,
        default=None,
        help="Optional output path to save the structured JSON report.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entrypoint for `python3 -m src.analysis.prematch_drop`."""
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    completeness_map: Dict[str, Optional[Tuple[str, ...]]] = {
        "prematch_eligible": PREMATCH_ALLOWED_COMPLETENESS,
        "full_complete": (DATASET_COMPLETENESS_FULL,),
        "prematch_only": (DATASET_COMPLETENESS_PREMATCH_ONLY,),
        "all": None,
    }
    selected_completeness = completeness_map[args.completeness]

    try:
        if args.mode == "trajectory":
            if args.json_file:
                include_fb = args.source in ("all", "1xbet_fallback")
                records, meta = load_trajectory_dataset_from_json(
                    args.json_file,
                    include_excluded_fallback=include_fb,
                )
                source_label = f"JSON ({args.json_file})"
                ext_override: Optional[int] = None
            else:
                records, meta = load_trajectory_dataset_from_supabase(
                    score_source=args.source,
                    dataset_completeness=selected_completeness,
                )
                source_label = (
                    f"Supabase Production (PostgREST, 3-Point Trajectory, completeness={args.completeness})"
                )
                ext_override = (
                    meta.get("all_finished_by_score_source", {}).get("external_api")
                    if args.source == "1xbet_fallback"
                    else None
                )

            report = analyze_prematch_trajectories(
                matches=records,
                score_source=args.source,
                min_n_non_push=args.min_n,
                total_external_api_override=ext_override,
            )
            print(format_trajectory_terminal_report(report, source_label=source_label))
        else:
            if args.json_file:
                records, meta = load_dataset_from_json(args.json_file)
                source_label = f"JSON ({args.json_file})"
                ext_override = None
            else:
                records, meta = load_dataset_from_supabase(
                    score_source=args.source,
                    dataset_completeness=selected_completeness,
                )
                source_label = f"Supabase Production (PostgREST, completeness={args.completeness})"
                ext_override = (
                    meta.get("all_finished_by_score_source", {}).get("external_api")
                    if args.source == "1xbet_fallback"
                    else None
                )

            report = analyze_prematch_drops(
                matches=records,
                score_source=args.source,
                min_n_non_push=args.min_n,
                total_external_api_override=ext_override,
            )
            print(format_terminal_report(report, source_label=source_label))

        if args.output_json:
            out_path = Path(args.output_json)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            print(f"\nSaved JSON report to: {out_path}")
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
