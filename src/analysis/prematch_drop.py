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
    python3 -m src.analysis.prematch_drop --mode trajectory --json-file pipeline_state/dataset_prematch_daytype.json --day-type weekend
    python3 -m src.analysis.prematch_drop --mode trajectory --json-file pipeline_state/dataset_prematch_daytype.json --compare-day-types
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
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
# Statistical, Day-Type WIB & QA Guardrail Constants
# =============================================================================

Z_95: float = 1.959963984540054
EPSILON: float = 1e-9

MIN_DECIDED_SAMPLE_PER_BUCKET: int = 30
MIN_EXTERNAL_API_TOTAL_SAMPLE: int = 150
MIN_OOS_VALIDATION_SAMPLE: int = 1000
MIN_EVENTS_LIQUIDITY_THRESHOLD: int = 200

VALID_SCORE_SOURCES: Tuple[str, ...] = ("external_api", "all", "1xbet_fallback")
VALID_ANALYSIS_MODES: Tuple[str, ...] = ("trajectory", "cumulative")

# WIB (Asia/Jakarta, fixed UTC+07:00, no Daylight Saving Time) Day-Type Specification
WIB_TZ: timezone = timezone(timedelta(hours=7))
DAY_TYPE_WEEKEND: str = "weekend"
DAY_TYPE_NORMAL_DAY: str = "normal_day"
VALID_DAY_TYPES: Tuple[str, ...] = ("all", DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY)

WIB_WEEKDAY_NAMES_EN: Tuple[str, ...] = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
WIB_WEEKDAY_NAMES_SHORT: Tuple[str, ...] = (
    "Mon",
    "Tue",
    "Wed",
    "Thu",
    "Fri",
    "Sat",
    "Sun",
)
WIB_WEEKDAY_NAMES_ID: Tuple[str, ...] = (
    "Senin",
    "Selasa",
    "Rabu",
    "Kamis",
    "Jumat",
    "Sabtu",
    "Minggu",
)
CRITICAL_WEEKEND_WIB_WEEKDAYS: Tuple[int, ...] = (4, 5)  # Friday=4, Saturday=5

# 5-Tier Strategy Classification Constants (`03_validasi_qa.md` §9.6)
SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED: str = "STRUCTURAL_CANDIDATE_OOS_CONFIRMED"
SIGNAL_CLASS_STRUCTURAL: str = "STRUCTURAL_CANDIDATE"
SIGNAL_CLASS_EXPLORATORY_GRID: str = "EXPLORATORY_GRID_RANGE"
SIGNAL_CLASS_EXPLORATORY_DATA_MINED: str = "EXPLORATORY_DATA_MINED"
SIGNAL_CLASS_DEPRECATED_FAILED_OOS: str = "DEPRECATED_FAILED_OOS"
VALID_SIGNAL_CLASSES: Tuple[str, ...] = (
    SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED,
    SIGNAL_CLASS_STRUCTURAL,
    SIGNAL_CLASS_EXPLORATORY_GRID,
    SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
    SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
)

DEDUPE_OVERLAP_GROUP_BALANCED_FADE: str = "balanced_market_fade"

# Drop-vs-Rise (Poin 4) & League Concentration Threshold Constants
DROP_RISE_PATTERNS: Tuple[str, ...] = ("equal_sym", "drop_gt_rise", "rise_gt_drop")
DROP_RISE_EPSILON_GRID: Tuple[float, ...] = (0.005, 0.010, 0.020)
ISO_MARGIN_DENOM_MIN: float = 1e-12
LEAGUE_CONCENTRATION_HHI_THRESHOLD: float = 0.10
LEAGUE_CONCENTRATION_TOP2_PROFIT_SHARE_PCT: float = 75.0
LATE_LINEUP_SUBTYPES: Tuple[str, ...] = (
    "late_lineup_drop_from_flat",
    "late_lineup_drop_after_early_rise",
)

LOW_SAMPLE_WARNING_BADGE: str = "LOW SAMPLE SIZE — DO NOT DEPLOY FOR LIVE STAKING"

OVERFIT_RISK_WARNING_BADGE: str = (
    "EXPLORATORY — PROSPECTIVE MULTI-WEEK OOS REQUIRED "
    "(incl. Fri-Sat; total N >= 1,000 alone is insufficient)"
)

DATA_SNOOPING_WARNING_BADGE: str = (
    "EXPLORATORY_DATA_MINED — FAILED WHITE'S REALITY CHECK "
    "(p_WRC=0.149-0.243; EffWR >= 80% NOT statistically validated across 103k rules; "
    "HARD-LOCKED DO NOT DEPLOY FOR LIVE STAKING)"
)

DEPRECATED_FAILED_OOS_BADGE: str = (
    "DEPRECATED_FAILED_OOS — COLLAPSED ON TRUE OOS VALIDATION (DO NOT DEPLOY)"
)

BALANCED_MARKET_EFFICIENCY_WARNING: str = (
    "BALANCED_MARKET_EFFICIENCY_WARNING: Efficient top-tier market "
    "(`balanced->balanced` / `PRE_5H balanced` / `PRE_10M balanced`) exhibits "
    "regime duality and reversal risk — DO NOT blindly Follow or Fade. "
    "Follow loses heavily when vig is flat (`margin_delta_pp in [-0.50, +0.50]`: "
    "-19.73% ROI, N=66) yet turns positive under vig compression "
    "(`margin_delta_pp < -0.50 pp`: +10.00% ROI All / +17.94% ROI giving_drop), "
    "while blind Fade (`OVR_S1`/`OVR_S2`/`OVR_S3`) collapsed in Prospective OOS v3 "
    "(-19.67% / -19.41% / -32.55% ROI) and is now DEPRECATED_FAILED_OOS."
)

NORMAL_DAY_GIVING_AWAY_WARNING: str = (
    "NORMAL_DAY_GIVING_AWAY_WARNING: Confirmed OOS anti-signal avoidance guardrail — "
    "Follow `giving_drop Away` on `normal_day` (Mon >12:00 WIB to Fri <12:00 WIB) "
    "lost -21.98% ROI (-14.29u, 41.27% EffWR, N=65, Boot95 [-41.51%, -2.25%], "
    "losing 4/5 normal days; consistent across v2 -21.43% & Prospective OOS v3 -24.40%; "
    "2x2 calendar x side interaction confirmed p=0.030-0.039). "
    "Avoid Follow `giving_drop Away` on `normal_day`."
)

EQUAL_SYM_LOW_EDGE_WARNING: str = (
    "EQUAL_SYM_LOW_EDGE_WARNING: Confirmed anti-signal avoidance guardrail — "
    "Symmetric single-side drops (`drop_rise_pattern == 'equal_sym'`, "
    "|delta_opp_rise - delta_drop| <= 0.01; 50.8% of drops) consistently lose on "
    "Follow (-10.03% ROI, 46.49% EffWR, N=591, Boot95 [-16.68%, -3.34%], only "
    "1/8 calendar days positive; underperforms `rise_gt_drop` by -6.63 pp "
    "Mantel-Haenszel p=0.0404 overall and -9.57 pp Perm p=0.0099 on weekend). "
    "Avoid blind Follow on symmetric `equal_sym` drops."
)

# 23 v2 strategies that collapsed on Prospective OOS v3 (N_comp=683) -> DEPRECATED_FAILED_OOS
V2_COLLAPSED_OOS_V3_IDS: Tuple[str, ...] = (
    "OVR_S1_fade_bal_bal_any_drop",
    "OVR_S2_fade_pre5h_bal_seg2_any_drop",
    "OVR_S3_fade_bal_bal_receiving_drop",
    "OVR_E1_follow_cum_giving_bin_005_010",
    "OVR_E2_follow_cum_giving_active_late_000_010",
    "OVR_E4_fade_cum_giving_overdrop_010_020",
    "OVR_E5_follow_cum_giving_late_lineup_000_009",
    "WK_S1_follow_cum_giving_away",
    "WK_S2_follow_seg1_shifted_giving",
    "WK_S3_fade_bal_bal_any_drop",
    "WK_E1_follow_cum_giving_active_late_003_009",
    "WK_E2_follow_cum_giving_bin_005_010",
    "WK_E4_fade_cum_giving_overdrop_010_020",
    "WK_E5_follow_seg1_receiving_010_020",
    "ND_S1_fade_pre5h_bal_seg2_any_drop",
    "ND_S2_fade_bal_bal_any_drop",
    "ND_S3_follow_receiving_home_seg2",
    "ND_E1_follow_cum_giving_active_late_002_010",
    "ND_E2_follow_cum_giving_bin_005_010",
    "ND_E3_follow_seg2_giving_004_008",
    "ND_E4_fade_cum_giving_overdrop_010_020",
    "ND_E5_follow_cum_giving_active_late_000_010",
    "ND_E6_follow_seg2_receiving_002_010",
)

CALENDAR_COVERAGE_CAVEAT_PREFIX: str = "CALENDAR_COVERAGE_CAVEAT"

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

# Fine-grained drop bins (Poin 3: step 0.02, step 0.03, step 0.05, pct 2%, novig 1pp)
FINE_DELTA_ODDS_BINS_002: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0.00, 0.02]", 0.00, 0.02),
    ("(0.02, 0.04]", 0.02, 0.04),
    ("(0.04, 0.06]", 0.04, 0.06),
    ("(0.06, 0.08]", 0.06, 0.08),
    ("(0.08, 0.10]", 0.08, 0.10),
    ("(0.10, 0.12]", 0.10, 0.12),
    ("(0.12, 0.14]", 0.12, 0.14),
    ("(0.14, 0.16]", 0.14, 0.16),
    ("(0.16, 0.18]", 0.16, 0.18),
    ("(0.18, 0.20]", 0.18, 0.20),
    ("(0.20, 0.25]", 0.20, 0.25),
    ("(0.25, 0.35]", 0.25, 0.35),
    ("> 0.35", 0.35, None),
)

FINE_DELTA_ODDS_BINS_003: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0.00, 0.03]", 0.00, 0.03),
    ("(0.03, 0.06]", 0.03, 0.06),
    ("(0.06, 0.09]", 0.06, 0.09),
    ("(0.09, 0.12]", 0.09, 0.12),
    ("(0.12, 0.15]", 0.12, 0.15),
    ("(0.15, 0.18]", 0.15, 0.18),
    ("(0.18, 0.24]", 0.18, 0.24),
    ("> 0.24", 0.24, None),
)

FINE_DELTA_ODDS_BINS_005: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0.00, 0.05]", 0.00, 0.05),
    ("(0.05, 0.10]", 0.05, 0.10),
    ("(0.10, 0.15]", 0.10, 0.15),
    ("(0.15, 0.20]", 0.15, 0.20),
    ("(0.20, 0.25]", 0.20, 0.25),
    ("(0.25, 0.35]", 0.25, 0.35),
    ("> 0.35", 0.35, None),
)

FINE_PCT_DROP_BINS: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0%, 2%]", 0.0, 2.0),
    ("(2%, 4%]", 2.0, 4.0),
    ("(4%, 6%]", 4.0, 6.0),
    ("(6%, 8%]", 6.0, 8.0),
    ("(8%, 10%]", 8.0, 10.0),
    ("(10%, 12%]", 10.0, 12.0),
    ("(12%, 15%]", 12.0, 15.0),
    ("> 15%", 15.0, None),
)

FINE_NOVIG_PP_BINS: Tuple[Tuple[str, float, Optional[float]], ...] = (
    ("(0, 1] pp", 0.0, 1.0),
    ("(1, 2] pp", 1.0, 2.0),
    ("(2, 3] pp", 2.0, 3.0),
    ("(3, 4] pp", 3.0, 4.0),
    ("(4, 5] pp", 4.0, 5.0),
    ("(5, 7] pp", 5.0, 7.0),
    ("> 7 pp", 7.0, None),
)

FINE_DELTA_ODDS_GRID_001: Tuple[float, ...] = tuple(round(i * 0.01, 2) for i in range(41))

# Asymmetry axis bin specifications (Poin 4):
# (label, lo_or_None, hi_or_None, lo_inclusive, hi_inclusive)
OPP_RISE_BINS: Tuple[Tuple[str, Optional[float], Optional[float], bool, bool], ...] = (
    ("<= 0.00", None, 0.00, False, True),
    ("(0.00, 0.03]", 0.00, 0.03, False, True),
    ("(0.03, 0.06]", 0.03, 0.06, False, True),
    ("(0.06, 0.09]", 0.06, 0.09, False, True),
    ("(0.09, 0.12]", 0.09, 0.12, False, True),
    ("(0.12, 0.18]", 0.12, 0.18, False, True),
    ("> 0.18", 0.18, None, False, False),
)

ASYMMETRY_DIFF_BINS: Tuple[Tuple[str, Optional[float], Optional[float], bool, bool], ...] = (
    ("< -0.05", None, -0.05, False, False),
    ("[-0.05, -0.02)", -0.05, -0.02, True, False),
    ("[-0.02, -0.01)", -0.02, -0.01, True, False),
    ("[-0.01, +0.01]", -0.01, 0.01, True, True),
    ("(+0.01, +0.02]", 0.01, 0.02, False, True),
    ("(+0.02, +0.05]", 0.02, 0.05, False, True),
    ("> +0.05", 0.05, None, False, False),
)

ASYMMETRY_RATIO_BINS: Tuple[Tuple[str, Optional[float], Optional[float], bool, bool], ...] = (
    ("< 0.50", None, 0.50, False, False),
    ("[0.50, 0.85)", 0.50, 0.85, True, False),
    ("[0.85, 1.15]", 0.85, 1.15, True, True),
    ("(1.15, 1.50]", 1.15, 1.50, False, True),
    ("> 1.50", 1.50, None, False, False),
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
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def classify_day_type_wib(kickoff_ts: Any) -> str:
    """
    Classify a match kickoff timestamp into `'weekend'` or `'normal_day'` in
    WIB (`Asia/Jakarta`, fixed offset `UTC+07:00`, no Daylight Saving Time).

    Accepts ISO-8601 strings (`"Z"`, `"+00:00"`, `"+07:00"`, `"-05:00"`, or
    arbitrary offsets; naive ISO strings are assumed UTC) or `datetime` objects
    (naive `datetime` is assumed UTC; aware `datetime` is converted to `UTC+7`).

    Exact 0-gap partition (72h weekend + 96h normal_day = 168h/week):
      - `weekend`: `(wd == 4 and t >= (12, 0, 0, 0))` OR `wd in (5, 6)`
                   OR `(wd == 0 and t <= (12, 0, 0, 0))`
      - `normal_day`: exact complement:
                   `(wd == 0 and t > (12, 0, 0, 0))` OR `wd in (1, 2, 3)`
                   OR `(wd == 4 and t < (12, 0, 0, 0))`

    Raises:
        ValueError: If `kickoff_ts` is `None`, empty, or cannot be parsed.
    """
    utc_dt = _parse_iso_datetime(kickoff_ts)
    if utc_dt is None:
        raise ValueError(f"Invalid kickoff_ts for WIB day_type classification: {kickoff_ts!r}")
    wib_dt = utc_dt.astimezone(WIB_TZ)
    wd = wib_dt.weekday()
    t = (wib_dt.hour, wib_dt.minute, wib_dt.second, wib_dt.microsecond)
    is_weekend = (
        (wd == 4 and t >= (12, 0, 0, 0))
        or wd in (5, 6)
        or (wd == 0 and t <= (12, 0, 0, 0))
    )
    return DAY_TYPE_WEEKEND if is_weekend else DAY_TYPE_NORMAL_DAY


def extract_wib_schedule_fields(kickoff_ts: Any) -> Dict[str, Any]:
    """
    Extract canonical WIB (`UTC+7`) schedule fields and `day_type` from `kickoff_ts`.

    Returns `None` / `False` fields gracefully when `kickoff_ts` is missing or
    unparseable (for synthetic unit-test records without timestamps).
    """
    utc_dt = _parse_iso_datetime(kickoff_ts)
    if utc_dt is None:
        return {
            "kickoff_wib": None,
            "kickoff_date_wib": None,
            "kickoff_hour_wib": None,
            "kickoff_minute_wib": None,
            "weekday_wib": None,
            "weekday_wib_id": None,
            "weekday_wib_num": None,
            "day_type": None,
            "is_boundary_window_wib": False,
            "is_in_1200_1201_gap": False,
        }

    wib_dt = utc_dt.astimezone(WIB_TZ)
    wd = wib_dt.weekday()
    t = (wib_dt.hour, wib_dt.minute, wib_dt.second, wib_dt.microsecond)
    day_type = classify_day_type_wib(utc_dt)
    is_boundary = wd in (0, 4) and (11, 30, 0, 0) <= t <= (12, 30, 0, 0)
    is_gap = wd in (0, 4) and (12, 0, 0, 0) < t < (12, 1, 0, 0)
    return {
        "kickoff_wib": wib_dt.isoformat(),
        "kickoff_date_wib": wib_dt.strftime("%Y-%m-%d"),
        "kickoff_hour_wib": wib_dt.hour,
        "kickoff_minute_wib": wib_dt.minute,
        "weekday_wib": WIB_WEEKDAY_NAMES_EN[wd],
        "weekday_wib_id": WIB_WEEKDAY_NAMES_ID[wd],
        "weekday_wib_num": wd,
        "day_type": day_type,
        "is_boundary_window_wib": is_boundary,
        "is_in_1200_1201_gap": is_gap,
    }


def _enrich_record_with_day_type(
    record: Mapping[str, Any],
    match: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Return a shallow copy of `record` enriched with canonical WIB `day_type`,
    `kickoff_wib`, `weekday_wib`, `weekday_wib_num`, and optional `is_oos_new`,
    `dataset_completeness`, and `events_count` metadata.
    """
    out = dict(record)
    source = match if match is not None else record
    tracking = (
        source.get("tracking_state")
        if isinstance(source.get("tracking_state"), Mapping)
        else {}
    )

    kickoff_ts = out.get("kickoff_ts") if out.get("kickoff_ts") is not None else source.get("kickoff_ts")
    wib_fields = extract_wib_schedule_fields(kickoff_ts)
    if wib_fields["day_type"] is not None:
        out.update(wib_fields)
    else:
        for k, default_val in wib_fields.items():
            out.setdefault(k, default_val)

    # Preserve dataset_completeness, events_count, is_oos_new, and sample_split if available
    if out.get("dataset_completeness") is None:
        dc = tracking.get("dataset_completeness", source.get("dataset_completeness"))
        if dc is not None:
            out["dataset_completeness"] = dc
    if out.get("events_count") is None:
        ev = source.get("events_count", tracking.get("events_count"))
        if ev is not None:
            try:
                out["events_count"] = int(ev)
            except (TypeError, ValueError):
                out["events_count"] = None
    if "is_oos_new" not in out or out.get("is_oos_new") is None:
        if "is_oos_new" in source and source.get("is_oos_new") is not None:
            out["is_oos_new"] = bool(source["is_oos_new"])
        elif "is_oos_new" in tracking and tracking.get("is_oos_new") is not None:
            out["is_oos_new"] = bool(tracking["is_oos_new"])
        else:
            out.setdefault("is_oos_new", None)
    if out.get("sample_split") is None:
        sp = source.get("sample_split", tracking.get("sample_split"))
        if sp is not None:
            out["sample_split"] = sp

    return _enrich_record_with_drop_vs_rise(out)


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


def classify_drop_rise_pattern(
    asymmetry_diff: Optional[float],
    eps: float = 0.01,
) -> Optional[str]:
    """
    Classify single-side drop vs opposite-side rise asymmetry into 3 exhaustive
    patterns (`01_analisis.md` §10.D, `03_validasi_qa.md` §9.6 Mandat 2):
      - `equal_sym`   : `|delta_opp_rise - delta_drop| <= eps + 1e-9`
      - `drop_gt_rise`: `delta_drop - delta_opp_rise > eps` (`asymmetry_diff < -(eps + 1e-9)`)
      - `rise_gt_drop`: `delta_opp_rise - delta_drop > eps` (`asymmetry_diff > +(eps + 1e-9)`)

    Uses `EPSILON = 1e-9` float guard so exact boundary cases such as IEEE-754
    `0.09 - 0.08 = 0.010000000000000009` always classify deterministically to
    `equal_sym`.
    """
    if asymmetry_diff is None:
        return None
    diff = float(asymmetry_diff)
    if not math.isfinite(diff):
        return None
    eps_f = float(eps)
    if not math.isfinite(eps_f) or eps_f < 0.0:
        raise ValueError(f"eps must be finite and >= 0, got {eps!r}")
    if abs(diff) <= eps_f + EPSILON:
        return "equal_sym"
    return "rise_gt_drop" if diff > 0.0 else "drop_gt_rise"


def compute_drop_vs_rise(
    odds_drop_start: Optional[float],
    odds_drop_end: Optional[float],
    odds_opp_start: Optional[float],
    odds_opp_end: Optional[float],
    movement_group: Optional[str] = None,
    eps: float = 0.01,
    segment: Optional[str] = None,
    dropped_side: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Compute exact algebraic drop-vs-rise asymmetry metrics and harmonic vs
    bookmaker-margin decomposition (`02_model_matematika.md` §9.3,
    `03_validasi_qa.md` §9.6 Mandat 2).

    Strict isolations & numerical guards:
      1. Only eligible when `movement_group` (if provided) is in
         `('giving_drop', 'receiving_drop')` (isolates `both_drop_*`, `dnb_*`,
         `unchanged`, `both_rose`, and non-comparable records), all four odds
         are finite and `> 0`, `delta_drop > EPSILON` (prevents `ZeroDivisionError`
         in `asymmetry_ratio`), and `delta_opp_rise >= -EPSILON` (isolates any
         unlabeled both-side drop).
      2. Iso-margin singularity guard (`denom_iso <= 1e-12 -> None`): when
         `1/O_{d,0} + 1/O_{u,0} - 1/O_{d,1} <= 1e-12` (e.g., extreme odds
         `1.05 -> 1.01` vs `50.00`), returns `expected_opp_rise_iso_margin = None`,
         `harmonic_asymmetry_diff = None`, and `margin_driven_asymmetry_diff = None`
         safely without negative odds or division-by-zero.
      3. Exact algebraic identities on all finite non-singular eligible rows:
         - `asymmetry_diff == delta_opp_rise - delta_drop`
         - `asymmetry_diff == harmonic_asymmetry_diff + margin_driven_asymmetry_diff`
         - `margin_driven_asymmetry_diff == -O_{u,1} * O_{u,1}^{iso} * (m_1 - m_0)`
    """
    eps_f = float(eps)
    if not math.isfinite(eps_f) or eps_f < 0.0:
        raise ValueError(f"eps must be finite and >= 0, got {eps!r}")

    def _valid_pos_odds(val: Optional[float]) -> Optional[float]:
        if val is None:
            return None
        try:
            f = float(val)
        except (TypeError, ValueError):
            return None
        return f if (math.isfinite(f) and f > 0.0) else None

    od0 = _valid_pos_odds(odds_drop_start)
    od1 = _valid_pos_odds(odds_drop_end)
    ou0 = _valid_pos_odds(odds_opp_start)
    ou1 = _valid_pos_odds(odds_opp_end)

    m_start_pct: Optional[float] = None
    m_end_pct: Optional[float] = None
    margin_delta_pp: Optional[float] = None
    if od0 is not None and ou0 is not None:
        m_start_pct = round(((1.0 / od0) + (1.0 / ou0) - 1.0) * 100.0, 2)
    if od1 is not None and ou1 is not None:
        m_end_pct = round(((1.0 / od1) + (1.0 / ou1) - 1.0) * 100.0, 2)
    if m_start_pct is not None and m_end_pct is not None:
        margin_delta_pp = round(m_end_pct - m_start_pct, 2)

    base_ineligible: Dict[str, Any] = {
        "segment": segment,
        "movement_group": movement_group,
        "dropped_side": dropped_side,
        "is_eligible_single_side_drop": False,
        "delta_drop": None,
        "delta_opp_rise": None,
        "asymmetry_diff": None,
        "asymmetry_ratio": None,
        "margin_pct_start": m_start_pct,
        "margin_pct_end": m_end_pct,
        "margin_delta_pp": margin_delta_pp,
        "dropped_side_odds_start": None,
        "dropped_side_odds_end": None,
        "opp_side_odds_start": None,
        "opp_side_odds_end": None,
        "odds_start_gap_opp_minus_drop": None,
        "expected_opp_rise_iso_margin": None,
        "harmonic_asymmetry_diff": None,
        "margin_driven_asymmetry_diff": None,
        "drop_rise_pattern": None,
        "drop_rise_pattern_eps005": None,
        "drop_rise_pattern_eps010": None,
        "drop_rise_pattern_eps020": None,
    }

    if movement_group is not None and movement_group not in ("giving_drop", "receiving_drop"):
        return base_ineligible

    if od0 is None or od1 is None or ou0 is None or ou1 is None:
        return base_ineligible

    delta_drop_raw = od0 - od1
    delta_opp_rise_raw = ou1 - ou0

    # Strict isolation: require strictly positive drop and non-negative opposite rise
    if delta_drop_raw <= EPSILON or delta_opp_rise_raw < -EPSILON:
        return base_ineligible

    if abs(delta_opp_rise_raw) <= EPSILON:
        delta_opp_rise_raw = 0.0

    asym_diff_raw = delta_opp_rise_raw - delta_drop_raw
    asym_ratio_raw = delta_opp_rise_raw / delta_drop_raw
    odds_start_gap_raw = ou0 - od0

    # Guard iso-margin pole: denom_iso = 1/O_{d,0} + 1/O_{u,0} - 1/O_{d,1}
    denom_iso = (1.0 / od0) + (1.0 / ou0) - (1.0 / od1)
    if not math.isfinite(denom_iso) or denom_iso <= ISO_MARGIN_DENOM_MIN:
        exp_opp_rise_iso: Optional[float] = None
        harmonic_asym: Optional[float] = None
        margin_driven_asym: Optional[float] = None
    else:
        ou1_iso = 1.0 / denom_iso
        exp_iso_raw = ou1_iso - ou0
        harmonic_raw = exp_iso_raw - delta_drop_raw
        margin_driven_raw = delta_opp_rise_raw - exp_iso_raw
        exp_opp_rise_iso = round(exp_iso_raw, 4)
        harmonic_asym = round(harmonic_raw, 4)
        margin_driven_asym = round(margin_driven_raw, 4)

    pat_main = classify_drop_rise_pattern(asym_diff_raw, eps=eps_f)
    pat_005 = classify_drop_rise_pattern(asym_diff_raw, eps=0.005)
    pat_010 = classify_drop_rise_pattern(asym_diff_raw, eps=0.010)
    pat_020 = classify_drop_rise_pattern(asym_diff_raw, eps=0.020)

    return {
        "segment": segment,
        "movement_group": movement_group,
        "dropped_side": dropped_side,
        "is_eligible_single_side_drop": True,
        "delta_drop": round(delta_drop_raw, 4),
        "delta_opp_rise": round(delta_opp_rise_raw, 4),
        "asymmetry_diff": round(asym_diff_raw, 4),
        "asymmetry_ratio": round(asym_ratio_raw, 4),
        "margin_pct_start": m_start_pct,
        "margin_pct_end": m_end_pct,
        "margin_delta_pp": margin_delta_pp,
        "dropped_side_odds_start": round(od0, 4),
        "dropped_side_odds_end": round(od1, 4),
        "opp_side_odds_start": round(ou0, 4),
        "opp_side_odds_end": round(ou1, 4),
        "odds_start_gap_opp_minus_drop": round(odds_start_gap_raw, 4),
        "expected_opp_rise_iso_margin": exp_opp_rise_iso,
        "harmonic_asymmetry_diff": harmonic_asym,
        "margin_driven_asymmetry_diff": margin_driven_asym,
        "drop_rise_pattern": pat_main,
        "drop_rise_pattern_eps005": pat_005,
        "drop_rise_pattern_eps010": pat_010,
        "drop_rise_pattern_eps020": pat_020,
    }


def _compute_segment_drop_vs_rise_from_record(
    record: Mapping[str, Any],
    segment_key: str,
) -> Dict[str, Any]:
    """Compute `compute_drop_vs_rise` for `'cum'`, `'seg1'`, or `'seg2'` of a match record."""
    if segment_key == "cum":
        mv = record.get("movement_group")
        side = record.get("dropped_side")
        oh0, oa0 = record.get("odds_home_5h"), record.get("odds_away_5h")
        oh1, oa1 = record.get("odds_home_10m"), record.get("odds_away_10m")
    elif segment_key == "seg1":
        mv = record.get("movement_group_5h_1h")
        side = record.get("dropped_side_5h_1h")
        oh0, oa0 = record.get("odds_home_5h"), record.get("odds_away_5h")
        oh1, oa1 = record.get("odds_home_1h"), record.get("odds_away_1h")
    elif segment_key == "seg2":
        mv = record.get("movement_group_1h_10m")
        side = record.get("dropped_side_1h_10m")
        oh0, oa0 = record.get("odds_home_1h"), record.get("odds_away_1h")
        oh1, oa1 = record.get("odds_home_10m"), record.get("odds_away_10m")
    else:
        raise ValueError(f"Unsupported drop_vs_rise segment_key: {segment_key!r}")

    if side == "away":
        od0, od1, ou0, ou1 = oa0, oa1, oh0, oh1
    else:
        # For side == 'home' or non-eligible groups, pass (home, away) so margin_pct_start/end still compute cleanly
        od0, od1, ou0, ou1 = oh0, oh1, oa0, oa1

    return compute_drop_vs_rise(
        odds_drop_start=od0,
        odds_drop_end=od1,
        odds_opp_start=ou0,
        odds_opp_end=ou1,
        movement_group=mv,
        eps=0.01,
        segment=segment_key,
        dropped_side=side if isinstance(side, str) else None,
    )


def _enrich_record_with_drop_vs_rise(record: Dict[str, Any]) -> Dict[str, Any]:
    """
    Auto-enrich a match record (in-place on copy) with nested `drop_vs_rise`
    (`cum`, and `seg1`/`seg2` when 3-point odds are present) plus flat convenience
    fields (`01_analisis.md` §10.E, `03_validasi_qa.md` §9.6 Mandat 2).
    """
    existing = record.get("drop_vs_rise")
    has_1h = (
        record.get("odds_home_1h") is not None
        or "movement_group_5h_1h" in record
        or "movement_group_1h_10m" in record
    )
    if (
        isinstance(existing, Mapping)
        and isinstance(existing.get("cum"), Mapping)
        and (not has_1h or (isinstance(existing.get("seg1"), Mapping) and isinstance(existing.get("seg2"), Mapping)))
        and "drop_rise_pattern" in record
    ):
        return record

    dvr_map: Dict[str, Dict[str, Any]] = {}
    if isinstance(existing, Mapping):
        for sk in ("cum", "seg1", "seg2"):
            if isinstance(existing.get(sk), Mapping):
                dvr_map[sk] = dict(existing[sk])

    if "cum" not in dvr_map:
        dvr_map["cum"] = _compute_segment_drop_vs_rise_from_record(record, "cum")
    if has_1h:
        if "seg1" not in dvr_map:
            dvr_map["seg1"] = _compute_segment_drop_vs_rise_from_record(record, "seg1")
        if "seg2" not in dvr_map:
            dvr_map["seg2"] = _compute_segment_drop_vs_rise_from_record(record, "seg2")

    record["drop_vs_rise"] = dvr_map

    cum = dvr_map["cum"]
    record.setdefault("delta_drop", cum["delta_drop"])
    record.setdefault("delta_opp_rise", cum["delta_opp_rise"])
    record.setdefault("asymmetry_diff", cum["asymmetry_diff"])
    record.setdefault("asymmetry_ratio", cum["asymmetry_ratio"])
    record.setdefault("margin_delta_pp", cum["margin_delta_pp"])
    record.setdefault("margin_delta_5h_10m_pp", cum["margin_delta_pp"])
    record.setdefault("expected_opp_rise_iso_margin", cum["expected_opp_rise_iso_margin"])
    record.setdefault("harmonic_asymmetry_diff", cum["harmonic_asymmetry_diff"])
    record.setdefault("margin_driven_asymmetry_diff", cum["margin_driven_asymmetry_diff"])
    record.setdefault("odds_start_gap_opp_minus_drop", cum["odds_start_gap_opp_minus_drop"])
    record.setdefault("drop_rise_pattern", cum["drop_rise_pattern"])
    record.setdefault("drop_rise_pattern_eps005", cum["drop_rise_pattern_eps005"])
    record.setdefault("drop_rise_pattern_eps010", cum["drop_rise_pattern_eps010"])
    record.setdefault("drop_rise_pattern_eps020", cum["drop_rise_pattern_eps020"])

    if "seg1" in dvr_map:
        s1 = dvr_map["seg1"]
        record.setdefault("margin_delta_5h_1h_pp", s1["margin_delta_pp"])
        record.setdefault("margin_delta_seg1_pp", s1["margin_delta_pp"])
        record.setdefault("delta_opp_rise_seg1", s1["delta_opp_rise"])
        record.setdefault("asymmetry_diff_seg1", s1["asymmetry_diff"])
        record.setdefault("asymmetry_ratio_seg1", s1["asymmetry_ratio"])
        record.setdefault("drop_rise_pattern_seg1", s1["drop_rise_pattern"])
        record.setdefault("drop_rise_pattern_seg1_eps005", s1["drop_rise_pattern_eps005"])
        record.setdefault("drop_rise_pattern_seg1_eps020", s1["drop_rise_pattern_eps020"])
    if "seg2" in dvr_map:
        s2 = dvr_map["seg2"]
        record.setdefault("margin_delta_1h_10m_pp", s2["margin_delta_pp"])
        record.setdefault("margin_delta_seg2_pp", s2["margin_delta_pp"])
        record.setdefault("delta_opp_rise_seg2", s2["delta_opp_rise"])
        record.setdefault("asymmetry_diff_seg2", s2["asymmetry_diff"])
        record.setdefault("asymmetry_ratio_seg2", s2["asymmetry_ratio"])
        record.setdefault("drop_rise_pattern_seg2", s2["drop_rise_pattern"])
        record.setdefault("drop_rise_pattern_seg2_eps005", s2["drop_rise_pattern_eps005"])
        record.setdefault("drop_rise_pattern_seg2_eps020", s2["drop_rise_pattern_eps020"])

    return record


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


def compute_kitagawa_and_mantel_haenszel(
    strata_metrics: Sequence[Tuple[str, Mapping[str, Any], Mapping[str, Any]]],
    raw_normal_day: Optional[Mapping[str, Any]] = None,
    raw_weekend: Optional[Mapping[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Compute exact Kitagawa decomposition (`pure_calendar_effect` +
    `composition_effect`) and Cochran-Mantel-Haenszel stratified difference
    (`normal_day - weekend`) across confounder strata (e.g., `full_complete` vs
    `prematch_only`, or `events_ge_200` vs `events_lt_200`).

    100% safe when `N = 0`, either `normal_day` or `weekend` is empty, or any
    stratum has zero decided samples (`n_non_push == 0`).
    """
    if raw_normal_day is not None and raw_weekend is not None:
        k1_tot = float(raw_normal_day.get("effective_wins") or 0.0)
        n1_tot = int(raw_normal_day.get("n_non_push") or 0)
        k2_tot = float(raw_weekend.get("effective_wins") or 0.0)
        n2_tot = int(raw_weekend.get("n_non_push") or 0)
    else:
        k1_tot = sum(float(m1.get("effective_wins") or 0.0) for _, m1, _ in strata_metrics)
        n1_tot = sum(int(m1.get("n_non_push") or 0) for _, m1, _ in strata_metrics)
        k2_tot = sum(float(m2.get("effective_wins") or 0.0) for _, _, m2 in strata_metrics)
        n2_tot = sum(int(m2.get("n_non_push") or 0) for _, _, m2 in strata_metrics)

    if n1_tot <= 0 or n2_tot <= 0 or not strata_metrics:
        return {
            "valid": False,
            "normal_day_raw_eff_wr_pct": (
                round((k1_tot / n1_tot) * 100.0, 2) if n1_tot > 0 else None
            ),
            "weekend_raw_eff_wr_pct": (
                round((k2_tot / n2_tot) * 100.0, 2) if n2_tot > 0 else None
            ),
            "raw_diff_normal_minus_weekend_pp": None,
            "kitagawa_pure_calendar_effect_pp": None,
            "kitagawa_composition_effect_pp": None,
            "check_sum_pp": None,
            "mh_stratified_diff_normal_minus_weekend_pp": None,
            "mh_z_score": None,
            "mh_p_value": None,
            "strata_detail": [],
        }

    p1_raw = k1_tot / float(n1_tot)
    p2_raw = k2_tot / float(n2_tot)
    raw_diff_pp = round((p1_raw - p2_raw) * 100.0, 2)

    kitagawa_valid = True
    cal_sum = 0.0
    comp_sum = 0.0
    mh_w_sum = 0.0
    mh_num = 0.0
    mh_var = 0.0
    strata_detail: List[Dict[str, Any]] = []

    for stratum_name, m_nd, m_wk in strata_metrics:
        k1 = float(m_nd.get("effective_wins") or 0.0)
        n1 = int(m_nd.get("n_non_push") or 0)
        k2 = float(m_wk.get("effective_wins") or 0.0)
        n2 = int(m_wk.get("n_non_push") or 0)

        w1 = float(n1) / float(n1_tot)
        w2 = float(n2) / float(n2_tot)

        if n1 > 0 and n2 > 0:
            p1 = k1 / float(n1)
            p2 = k2 / float(n2)
            cal_c = 0.5 * (w1 + w2) * (p1 - p2)
            comp_c = (w1 - w2) * 0.5 * (p1 + p2)
            cal_sum += cal_c
            comp_sum += comp_c

            n_both = float(n1 + n2)
            w_mh = (float(n1) * float(n2)) / n_both
            p_pool = (k1 + k2) / n_both
            mh_w_sum += w_mh
            mh_num += w_mh * (p1 - p2)
            mh_var += w_mh * p_pool * (1.0 - p_pool)

            strata_detail.append(
                {
                    "stratum": stratum_name,
                    "normal_day_eff_wr_pct": round(p1 * 100.0, 2),
                    "normal_day_n_dec": n1,
                    "normal_day_weight_pct": round(w1 * 100.0, 2),
                    "weekend_eff_wr_pct": round(p2 * 100.0, 2),
                    "weekend_n_dec": n2,
                    "weekend_weight_pct": round(w2 * 100.0, 2),
                    "within_stratum_diff_pp": round((p1 - p2) * 100.0, 2),
                    "kitagawa_calendar_contrib_pp": round(cal_c * 100.0, 2),
                    "kitagawa_composition_contrib_pp": round(comp_c * 100.0, 2),
                }
            )
        else:
            if n1 > 0 or n2 > 0:
                kitagawa_valid = False
            strata_detail.append(
                {
                    "stratum": stratum_name,
                    "normal_day_eff_wr_pct": round((k1 / float(n1)) * 100.0, 2) if n1 > 0 else None,
                    "normal_day_n_dec": n1,
                    "normal_day_weight_pct": round(w1 * 100.0, 2),
                    "weekend_eff_wr_pct": round((k2 / float(n2)) * 100.0, 2) if n2 > 0 else None,
                    "weekend_n_dec": n2,
                    "weekend_weight_pct": round(w2 * 100.0, 2),
                    "within_stratum_diff_pp": None,
                    "kitagawa_calendar_contrib_pp": None,
                    "kitagawa_composition_contrib_pp": None,
                }
            )

    if mh_w_sum > 0.0:
        mh_diff_pp: Optional[float] = round((mh_num / mh_w_sum) * 100.0, 2)
        if mh_var > 0.0:
            mh_z = mh_num / math.sqrt(mh_var)
            mh_z_out: Optional[float] = round(mh_z, 4)
            mh_p_out: Optional[float] = round(math.erfc(abs(mh_z) / math.sqrt(2.0)), 4)
        else:
            mh_z_out = 0.0
            mh_p_out = 1.0
    else:
        mh_diff_pp = None
        mh_z_out = None
        mh_p_out = None

    return {
        "valid": kitagawa_valid and mh_w_sum > 0.0,
        "normal_day_raw_eff_wr_pct": round(p1_raw * 100.0, 2),
        "weekend_raw_eff_wr_pct": round(p2_raw * 100.0, 2),
        "raw_diff_normal_minus_weekend_pp": raw_diff_pp,
        "kitagawa_pure_calendar_effect_pp": round(cal_sum * 100.0, 2) if kitagawa_valid else None,
        "kitagawa_composition_effect_pp": round(comp_sum * 100.0, 2) if kitagawa_valid else None,
        "check_sum_pp": round((cal_sum + comp_sum) * 100.0, 2) if kitagawa_valid else None,
        "mh_stratified_diff_normal_minus_weekend_pp": mh_diff_pp,
        "mh_z_score": mh_z_out,
        "mh_p_value": mh_p_out,
        "strata_detail": strata_detail,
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
    prospective_multiweek_oos_validated: bool = False,
) -> Dict[str, Any]:
    """
    Evaluate QA Guardrail #2 (Anti-Overfitting / Grid-Scan & White's Reality Check
    Data-Snooping Guardrail, updated per `03_validasi_qa.md` §9.6 Mandat 5).

    Supports all 5 canonical signal classes:
      - `STRUCTURAL_CANDIDATE_OOS_CONFIRMED`: `overfit_risk_warning = False`,
        `data_snooping_warning = False` (currently 0 strategies post-v3 OOS).
      - `STRUCTURAL_CANDIDATE`: `overfit_risk_warning = False`,
        `data_snooping_warning = False`.
      - `EXPLORATORY_GRID_RANGE`: **HARD-LOCKED `overfit_risk_warning = True`**
        even when `total_external_api_count >= 1,000` or `>= 2,000`, until explicit
        `prospective_multiweek_oos_validated=True` AND `total_external_api_count >= 1,000`.
      - `EXPLORATORY_DATA_MINED`: **PERMANENTLY HARD-LOCKED `overfit_risk_warning = True`
        AND `data_snooping_warning = True`** (immune to `N >= 1,000`, `N >= 2,000`, and
        `prospective_multiweek_oos_validated=True`), flagging failure of White's Reality
        Check (`p_WRC = 0.149-0.243`) for combinatorial search / `EffWR >= 80%` artifacts.
      - `DEPRECATED_FAILED_OOS`: `overfit_risk_warning = True` with deprecation badge.
    """
    if signal_class not in VALID_SIGNAL_CLASSES:
        raise ValueError(
            f"signal_class must be one of {VALID_SIGNAL_CLASSES}, got {signal_class!r}"
        )

    n_insufficient = (
        total_external_api_count is None
        or total_external_api_count < MIN_OOS_VALIDATION_SAMPLE
    )

    data_snooping_warning = False
    data_snooping_badge: Optional[str] = None

    if signal_class == SIGNAL_CLASS_EXPLORATORY_DATA_MINED:
        prospective_required = True
        overfit_warning = True
        data_snooping_warning = True
        badge: Optional[str] = DATA_SNOOPING_WARNING_BADGE
        data_snooping_badge = DATA_SNOOPING_WARNING_BADGE
    elif signal_class == SIGNAL_CLASS_EXPLORATORY_GRID:
        prospective_required = not bool(prospective_multiweek_oos_validated)
        overfit_warning = prospective_required or n_insufficient
        badge = OVERFIT_RISK_WARNING_BADGE if overfit_warning else None
    elif signal_class == SIGNAL_CLASS_DEPRECATED_FAILED_OOS:
        prospective_required = True
        overfit_warning = True
        badge = DEPRECATED_FAILED_OOS_BADGE
    else:
        prospective_required = False
        overfit_warning = False
        badge = None

    return {
        "signal_class": signal_class,
        "overfit_risk_warning": overfit_warning,
        "overfit_risk_warning_badge": badge,
        "data_snooping_warning": data_snooping_warning,
        "data_snooping_warning_badge": data_snooping_badge,
        "oos_validation_target_n": MIN_OOS_VALIDATION_SAMPLE,
        "multi_week_oos_required": prospective_required or n_insufficient,
        "prospective_multiweek_oos_required": prospective_required,
        "prospective_multiweek_oos_validated": (
            False
            if signal_class == SIGNAL_CLASS_EXPLORATORY_DATA_MINED
            else bool(prospective_multiweek_oos_validated)
        ),
    }


def evaluate_market_efficiency_guardrail(
    balance_transition: Optional[str],
    strategy: str = "follow_giving_drop",
    pre_5h_balance_label: Optional[str] = None,
    pre_10m_balance_label: Optional[str] = None,
    margin_delta_pp: Optional[float] = None,
) -> Optional[str]:
    """
    Evaluate QA Guardrail #3 (Revised Market Efficiency & Regime Duality Warning,
    updated per `03_validasi_qa.md` §9.6 Mandat 1).

    Emits `BALANCED_MARKET_EFFICIENCY_WARNING` when evaluating Follow on
    EITHER direction (`follow_giving_drop`, `follow_receiving_drop`, or
    `follow_any_drop`) in efficient top-tier markets (`balanced->balanced`,
    `balanced->balanced->balanced`, `PRE_5H balanced`, or `PRE_10M balanced`).
    Does NOT blindly recommend Fade `OVR_S1`/`OVR_S2`/`OVR_S3` (all collapsed in
    Prospective OOS v3 and downgraded to `DEPRECATED_FAILED_OOS`).
    """
    del margin_delta_pp  # Kept for forward-compatible caller inspection of vig-duality context.
    follow_strategies = ("follow_giving_drop", "follow_receiving_drop", "follow_any_drop")
    balanced_tiers = (
        "balanced->balanced",
        "balanced->balanced->balanced",
        "pre_5h_balanced",
        "pre_10m_balanced",
        "balanced",
    )
    if strategy in follow_strategies and (
        balance_transition in balanced_tiers
        or pre_5h_balance_label == "balanced"
        or pre_10m_balance_label == "balanced"
    ):
        return BALANCED_MARKET_EFFICIENCY_WARNING
    return None


def evaluate_normal_day_giving_away_guardrail(
    day_type: Optional[str],
    movement_group: Optional[str] = None,
    dropped_side: Optional[str] = None,
    direction: str = "FOLLOW",
) -> Optional[str]:
    """
    Evaluate Confirmed OOS Anti-Signal Avoidance Guardrail (`NORMAL_DAY_GIVING_AWAY_WARNING`,
    updated per `03_validasi_qa.md` §9.6 Mandat 4).

    Emits `NORMAL_DAY_GIVING_AWAY_WARNING` when following `giving_drop Away` on
    `day_type == "normal_day"` (7-day full-week confirmed `-21.98%` ROI, `N=65`,
    `Boot95 [-41.51%, -2.25%]`, consistent v2 `-21.43%` & OOS v3 `-24.40%`,
    2x2 calendar x side interaction `p = 0.030-0.039`).
    """
    if (
        day_type == DAY_TYPE_NORMAL_DAY
        and movement_group == "giving_drop"
        and dropped_side == "away"
        and str(direction).upper() == "FOLLOW"
    ):
        return NORMAL_DAY_GIVING_AWAY_WARNING
    return None


def evaluate_equal_sym_guardrail(
    drop_rise_pattern: Optional[str],
    direction: str = "FOLLOW",
    asymmetry_diff: Optional[float] = None,
    eps: float = 0.01,
) -> Optional[str]:
    """
    Evaluate Confirmed Anti-Signal Avoidance Guardrail (`EQUAL_SYM_LOW_EDGE_WARNING`,
    `03_validasi_qa.md` §9.6 Mandat 4).

    Emits `EQUAL_SYM_LOW_EDGE_WARNING` when evaluating FOLLOW on symmetric
    single-side drops (`drop_rise_pattern == 'equal_sym'`, or inferred from
    `asymmetry_diff` using `classify_drop_rise_pattern(asymmetry_diff, eps)`),
    which lost `-10.03%` ROI across `N=591` (`Boot95 [-16.68%, -3.34%]`, only
    `1/8` calendar days positive).
    """
    resolved_pattern = drop_rise_pattern
    if resolved_pattern is None and asymmetry_diff is not None:
        resolved_pattern = classify_drop_rise_pattern(asymmetry_diff, eps=eps)
    if resolved_pattern == "equal_sym" and str(direction).upper() == "FOLLOW":
        return EQUAL_SYM_LOW_EDGE_WARNING
    return None


def evaluate_league_concentration_guardrail(
    records: Sequence[Mapping[str, Any]],
    side_resolver: Optional[Callable[[Mapping[str, Any]], Optional[str]]] = None,
    segment: str = "5h_10m",
    odds_checkpoint: str = "10m",
    fade: bool = False,
    use_m50_score: bool = False,
    hhi_threshold: float = LEAGUE_CONCENTRATION_HHI_THRESHOLD,
    top2_profit_share_threshold_pct: float = LEAGUE_CONCENTRATION_TOP2_PROFIT_SHARE_PCT,
) -> Dict[str, Any]:
    """
    Evaluate automatic League Concentration Guardrail (`03_validasi_qa.md` §9.6 Mandat 5).

    Automatically activates `league_concentration_warning = True` whenever:
      1. League Herfindahl-Hirschman Index `HHI >= hhi_threshold` (default `0.10`), OR
      2. Total flat-stake profit is positive (`> 0`) AND the top-2 most profitable
         leagues contribute `> top2_profit_share_threshold_pct` (default `75.0%`)
         of total profit (e.g., `V3_ND_S2` with `HHI = 0.1319` & `90.27%` UEL+UECL,
         or `V3_OVR_S1` with `128.31%` top-2 profit share & Leave-Top-2-Out `-2.75%`).

    100% safe when `records` is empty (`N = 0`).
    """
    n_total = len(records)
    if n_total == 0:
        return {
            "league_concentration_warning": False,
            "n_matches": 0,
            "n_unique_leagues": 0,
            "hhi": None,
            "hhi_threshold": hhi_threshold,
            "total_profit_units": 0.0,
            "top2_leagues": [],
            "top2_profit_units": 0.0,
            "top2_profit_share_pct": None,
            "top2_profit_share_threshold_pct": top2_profit_share_threshold_pct,
            "leave_top2_out_n_total": 0,
            "leave_top2_out_roi_pct": None,
            "leave_top2_out_eff_wr_pct": None,
            "reasons": [],
        }

    resolver = side_resolver if side_resolver is not None else _resolve_dropped_or_novig_side
    by_league: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
    for rec in records:
        lg = str(rec.get("league_name") or "unknown")
        by_league[lg].append(rec)

    hhi_raw = sum((len(recs) / float(n_total)) ** 2 for recs in by_league.values())
    hhi = round(hhi_raw, 4)

    total_metrics = evaluate_records(
        records,
        side_resolver=resolver,
        use_m50_score=use_m50_score,
        segment=segment,
        odds_checkpoint=odds_checkpoint,
        fade=fade,
    )
    total_profit = float(total_metrics["flat_stake_profit_units"])

    league_rows: List[Tuple[float, int, str]] = []
    for lg, lg_recs in by_league.items():
        lg_m = evaluate_records(
            lg_recs,
            side_resolver=resolver,
            use_m50_score=use_m50_score,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
            fade=fade,
        )
        league_rows.append((float(lg_m["flat_stake_profit_units"]), len(lg_recs), lg))
    # Sort deterministically: highest profit first, then highest count, then league name asc
    league_rows.sort(key=lambda item: (-item[0], -item[1], item[2]))

    top2 = league_rows[:2]
    top2_profit = round(sum(item[0] for item in top2), 4)
    top2_names = {item[2] for item in top2}
    top2_share_pct: Optional[float] = (
        round((top2_profit / total_profit) * 100.0, 2) if total_profit > EPSILON else None
    )

    l2o_records = [r for r in records if str(r.get("league_name") or "unknown") not in top2_names]
    l2o_metrics = evaluate_records(
        l2o_records,
        side_resolver=resolver,
        use_m50_score=use_m50_score,
        segment=segment,
        odds_checkpoint=odds_checkpoint,
        fade=fade,
    )

    reasons: List[str] = []
    if hhi_raw >= hhi_threshold - EPSILON:
        reasons.append(f"HHI ({hhi:.4f}) >= {hhi_threshold:.2f}")
    if (
        total_profit > EPSILON
        and top2_share_pct is not None
        and top2_share_pct > top2_profit_share_threshold_pct + EPSILON
    ):
        reasons.append(
            f"top2_league_profit_share ({top2_share_pct:.2f}%) > {top2_profit_share_threshold_pct:.1f}%"
        )

    return {
        "league_concentration_warning": len(reasons) > 0,
        "n_matches": n_total,
        "n_unique_leagues": len(by_league),
        "hhi": hhi,
        "hhi_threshold": hhi_threshold,
        "total_profit_units": total_profit,
        "top2_leagues": [
            {
                "league_name": lg,
                "n_matches": cnt,
                "profit_units": round(prof, 4),
            }
            for prof, cnt, lg in top2
        ],
        "top2_profit_units": top2_profit,
        "top2_profit_share_pct": top2_share_pct,
        "top2_profit_share_threshold_pct": top2_profit_share_threshold_pct,
        "leave_top2_out_n_total": int(l2o_metrics["n_total"]),
        "leave_top2_out_roi_pct": l2o_metrics["roi_yield_pct"],
        "leave_top2_out_eff_wr_pct": l2o_metrics["effective_win_rate_pct"],
        "reasons": reasons,
    }


def evaluate_calendar_coverage_guardrail(
    records: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """
    Dynamically audit observed WIB (`UTC+7`) weekdays across `records` and emit
    `CALENDAR_COVERAGE_CAVEAT` whenever Friday (`4`) or Saturday (`5`) WIB is
    absent or total observed weekday coverage is `< 7` days (`03_validasi_qa.md` §8.5.B Mandat 3).
    """
    weekday_counts: Counter[int] = Counter()
    day_type_counts: Counter[str] = Counter()
    kickoff_wib_values: List[str] = []

    for rec in records:
        wd_num = rec.get("weekday_wib_num")
        dt_lbl = rec.get("day_type")
        kw = rec.get("kickoff_wib")
        if wd_num is None or dt_lbl is None:
            wib_fields = extract_wib_schedule_fields(rec.get("kickoff_ts"))
            if wd_num is None:
                wd_num = wib_fields["weekday_wib_num"]
            if dt_lbl is None:
                dt_lbl = wib_fields["day_type"]
            if kw is None:
                kw = wib_fields["kickoff_wib"]
        if wd_num is not None:
            try:
                wd_int = int(wd_num)
                if 0 <= wd_int <= 6:
                    weekday_counts[wd_int] += 1
            except (TypeError, ValueError):
                pass
        if dt_lbl in (DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
            day_type_counts[str(dt_lbl)] += 1
        if isinstance(kw, str) and kw:
            kickoff_wib_values.append(kw)

    observed_nums = sorted(weekday_counts.keys())
    observed_set = set(observed_nums)
    missing_nums = [d for d in range(7) if d not in observed_set]
    missing_critical = [d for d in CRITICAL_WEEKEND_WIB_WEEKDAYS if d not in observed_set]
    caveat_active = bool(missing_critical) or (len(observed_nums) < 7)

    observed_names = [WIB_WEEKDAY_NAMES_EN[d] for d in observed_nums]
    missing_names = [WIB_WEEKDAY_NAMES_EN[d] for d in missing_nums]
    missing_names_id = [WIB_WEEKDAY_NAMES_ID[d] for d in missing_nums]

    banner: Optional[str] = None
    if caveat_active:
        obs_desc = ", ".join(observed_names) if observed_names else "none"
        miss_desc = ", ".join(missing_names) if missing_names else "none"
        banner = (
            f"{CALENDAR_COVERAGE_CAVEAT_PREFIX}: Dataset covers only "
            f"{len(observed_nums)}/7 WIB weekdays ({obs_desc}); unobserved WIB "
            f"weekdays: {miss_desc} (missing_wib_weekdays={missing_nums}). "
            "Weekend/day-type generalizations require prospective multi-week "
            "validation including Friday & Saturday."
        )

    return {
        "calendar_coverage_caveat": caveat_active,
        "calendar_coverage_caveat_banner": banner,
        "observed_wib_weekdays": observed_nums,
        "observed_wib_weekday_names": observed_names,
        "missing_wib_weekdays": missing_nums,
        "missing_wib_weekday_names": missing_names,
        "missing_wib_weekday_names_id": missing_names_id,
        "missing_friday_or_saturday": bool(missing_critical),
        "observed_weekday_counts": {
            WIB_WEEKDAY_NAMES_EN[d]: weekday_counts[d] for d in observed_nums
        },
        "day_type_counts": {
            DAY_TYPE_WEEKEND: day_type_counts[DAY_TYPE_WEEKEND],
            DAY_TYPE_NORMAL_DAY: day_type_counts[DAY_TYPE_NORMAL_DAY],
        },
        "kickoff_wib_min": min(kickoff_wib_values) if kickoff_wib_values else None,
        "kickoff_wib_max": max(kickoff_wib_values) if kickoff_wib_values else None,
    }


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

    return _enrich_record_with_day_type(record, match)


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

    cal_cov = evaluate_calendar_coverage_guardrail(records)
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
        "day_type_counts": cal_cov["day_type_counts"],
        "calendar_coverage": cal_cov,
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

    return _enrich_record_with_day_type(record, match)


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

    cal_cov = evaluate_calendar_coverage_guardrail(records)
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
        "day_type_counts": cal_cov["day_type_counts"],
        "calendar_coverage": cal_cov,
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
        return [_enrich_record_with_day_type(item) for item in payload], {"source": str(file_path)}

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
        return [_enrich_record_with_day_type(item) for item in payload["matches"]], meta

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
        return [_enrich_record_with_day_type(item) for item in payload], {"source": str(file_path)}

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
        records = [_enrich_record_with_day_type(item) for item in payload["matches"]]
        if include_excluded_fallback and isinstance(
            payload.get("excluded_1xbet_fallback_matches"), list
        ):
            records.extend(
                _enrich_record_with_day_type(item)
                for item in payload["excluded_1xbet_fallback_matches"]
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


def compute_interval_bins(
    records: Sequence[Mapping[str, Any]],
    bins: Sequence[Tuple[str, Optional[float], Optional[float], bool, bool]],
    value_extractor: Callable[[Mapping[str, Any]], Optional[float]],
    total_external_api_count: Optional[int] = None,
    use_m50_score: bool = False,
    side_resolver: SideResolver = _resolve_dropped_or_novig_side,
    segment: str = "5h_10m",
    odds_checkpoint: str = "10m",
) -> List[Dict[str, Any]]:
    """
    Partition records across arbitrary open/closed/half-open interval bins
    `(label, lo_or_None, hi_or_None, lo_inclusive, hi_inclusive)` with IEEE-754
    boundary guard `EPSILON = 1e-9`, returning both `follow` and `fade` metrics.
    """
    output: List[Dict[str, Any]] = []
    for label, lo, hi, lo_inc, hi_inc in bins:
        bucket: List[Mapping[str, Any]] = []
        for rec in records:
            val = value_extractor(rec)
            if val is None:
                continue
            v = float(val)
            if not math.isfinite(v):
                continue
            if lo is not None:
                if lo_inc:
                    if v < lo - EPSILON:
                        continue
                else:
                    if v <= lo + EPSILON:
                        continue
            if hi is not None:
                if hi_inc:
                    if v > hi + EPSILON:
                        continue
                else:
                    if v >= hi - EPSILON:
                        continue
            bucket.append(rec)

        flw = evaluate_records(
            bucket,
            side_resolver=side_resolver,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
            fade=False,
        )
        fad = evaluate_records(
            bucket,
            side_resolver=side_resolver,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            segment=segment,
            odds_checkpoint=odds_checkpoint,
            fade=True,
        )
        output.append(
            {
                "bin_label": label,
                "lo": lo,
                "hi": hi,
                "lo_inclusive": lo_inc,
                "hi_inclusive": hi_inc,
                "follow": flw,
                "fade": fad,
            }
        )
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
    day_type: str = "all",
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
        day_type: WIB day-type filter: `"all"` (default), `"weekend"`, or
            `"normal_day"`.

    Returns:
        Structured report dictionary with explicit QA guardrail flags and warning banners.
    """
    if score_source not in VALID_SCORE_SOURCES:
        raise ValueError(
            f"score_source must be one of {VALID_SCORE_SOURCES}, got {score_source!r}"
        )
    if day_type not in VALID_DAY_TYPES:
        raise ValueError(
            f"day_type must be one of {VALID_DAY_TYPES}, got {day_type!r}"
        )

    enriched = [_enrich_record_with_day_type(m) for m in matches]

    ext_all_in_input = sum(1 for m in enriched if m.get("score_source") == "external_api")
    total_external_api_count = (
        total_external_api_override
        if total_external_api_override is not None
        else (ext_all_in_input if score_source != "1xbet_fallback" else None)
    )

    if score_source == "all":
        source_filtered = enriched
    else:
        source_filtered = [m for m in enriched if m.get("score_source") == score_source]

    calendar_coverage = evaluate_calendar_coverage_guardrail(source_filtered)

    if day_type == "all":
        filtered = source_filtered
    else:
        filtered = [m for m in source_filtered if m.get("day_type") == day_type]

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

    if calendar_coverage["calendar_coverage_caveat_banner"]:
        warnings.append(calendar_coverage["calendar_coverage_caveat_banner"])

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
    by_pre_5h: Dict[str, Any] = {}
    for label in ("balanced", "skewed"):
        seg_data = _analyze_balance_segment(
            [r for r in comparable if r.get("pre_5h_main_balance_label") == label],
            min_n_non_push=seg_min_n,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
        )
        seg_data["market_efficiency_warning"] = evaluate_market_efficiency_guardrail(
            None, strategy="follow_any_drop", pre_5h_balance_label=label
        )
        by_pre_5h[label] = seg_data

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
            trans, strategy="follow_any_drop"
        )
        by_transition[trans] = seg_data

    overfit_meta = evaluate_overfit_risk_guardrail(
        signal_class=SIGNAL_CLASS_EXPLORATORY_GRID,
        total_external_api_count=total_external_api_count,
    )
    if overfit_meta["overfit_risk_warning"]:
        warnings.append(
            f"{OVERFIT_RISK_WARNING_BADGE} (current external_api={total_external_api_count})."
        )
    warnings.append(BALANCED_MARKET_EFFICIENCY_WARNING)
    normal_day_present = day_type == DAY_TYPE_NORMAL_DAY or (
        day_type == "all" and calendar_coverage["day_type_counts"][DAY_TYPE_NORMAL_DAY] > 0
    )
    if normal_day_present:
        warnings.append(NORMAL_DAY_GIVING_AWAY_WARNING)

    return {
        "mode": "cumulative",
        "score_source": score_source,
        "day_type": day_type,
        "use_m50_score": use_m50_score,
        "n_total_paired": len(filtered),
        "n_comparable": len(comparable),
        "n_comparable_on_L5h": sum(1 for r in comparable if r.get("is_comparable_on_L5h")),
        "n_non_comparable_shifted_far": len(non_comparable),
        "total_external_api_count": total_external_api_count,
        "day_type_counts": calendar_coverage["day_type_counts"],
        "calendar_coverage": calendar_coverage,
        "calendar_coverage_caveat": calendar_coverage["calendar_coverage_caveat"],
        "calendar_coverage_caveat_banner": calendar_coverage["calendar_coverage_caveat_banner"],
        "line_match_categories": dict(Counter(r.get("line_match_category") for r in filtered)),
        "movement_group_counts": dict(Counter(r.get("movement_group") for r in filtered)),
        "m50_truncation_bias_warning": M50_BIAS_WARNING_BANNER if m50_warning_active else None,
        "low_sample_warning_badge": LOW_SAMPLE_WARNING_BADGE if low_sample_active else None,
        "sample_size_warning": low_sample_active,
        "overfit_risk_warning": overfit_meta["overfit_risk_warning"],
        "overfit_risk_warning_badge": overfit_meta["overfit_risk_warning_badge"],
        "balanced_market_efficiency_warning": BALANCED_MARKET_EFFICIENCY_WARNING,
        "normal_day_giving_away_warning": NORMAL_DAY_GIVING_AWAY_WARNING if normal_day_present else None,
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
    *,
    strategy_id: Optional[str] = None,
    scope: str = "overall",
    status: Optional[str] = None,
    priority_tier: Optional[str] = None,
    calendar_coverage_caveat: bool = False,
    dedupe_overlap_group: Optional[str] = None,
    league_concentration_warning: bool = False,
    league_concentration: Optional[Mapping[str, Any]] = None,
    standalone_edge_unconfirmed: Optional[bool] = None,
    normal_day_giving_away_warning: Optional[str] = None,
    equal_sym_low_edge_warning: Optional[str] = None,
    prospective_multiweek_oos_validated: bool = False,
    notes: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Attach mandatory 5-tier QA guardrail metadata (`STRUCTURAL_CANDIDATE_OOS_CONFIRMED`,
    `STRUCTURAL_CANDIDATE`, `EXPLORATORY_GRID_RANGE`, `EXPLORATORY_DATA_MINED`,
    `DEPRECATED_FAILED_OOS`), overlap deduplication tags, calendar coverage caveats,
    data-snooping lock, and automatic league concentration warnings (`03_validasi_qa.md` §9.6).
    """
    guardrail = evaluate_overfit_risk_guardrail(
        signal_class=signal_class,
        total_external_api_count=total_external_api_count,
        prospective_multiweek_oos_validated=prospective_multiweek_oos_validated,
    )
    default_unconfirmed = signal_class != SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED
    auto_lc_warn = (
        bool(league_concentration.get("league_concentration_warning", False))
        if isinstance(league_concentration, Mapping)
        else False
    )
    lc_warn = bool(league_concentration_warning) or auto_lc_warn
    sample_warn = bool(metrics.get("sample_size_warning", False))
    return {
        "id": strategy_id or name,
        "name": name,
        "scope": scope,
        "direction": direction,
        "rule_description": rule_description,
        "status": status or signal_class,
        "priority_tier": priority_tier,
        **guardrail,
        "sample_size_warning": sample_warn,
        "low_sample_warning": sample_warn,
        "calendar_coverage_caveat": bool(calendar_coverage_caveat),
        "dedupe_overlap_group": dedupe_overlap_group,
        "league_concentration_warning": lc_warn,
        "league_concentration": dict(league_concentration) if isinstance(league_concentration, Mapping) else None,
        "standalone_edge_unconfirmed": (
            default_unconfirmed
            if standalone_edge_unconfirmed is None
            else bool(standalone_edge_unconfirmed)
        ),
        "market_efficiency_warning": market_efficiency_warning,
        "normal_day_giving_away_warning": normal_day_giving_away_warning,
        "equal_sym_low_edge_warning": equal_sym_low_edge_warning,
        "notes": notes,
        "metrics": dict(metrics),
    }


def _evaluate_legacy_10_scorecard(
    comparable: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
    use_m50_score: bool,
    calendar_coverage_caveat: bool,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Evaluate all 10 legacy strategies from `02_model_matematika.md` §6.6.D.

    Returns:
      - `deprecated_failed_oos_candidates`: the 8 legacy strategies that collapsed
        in True OOS validation (`S01, S03, S05, S06, S07, S08, S09, S10`), tagged
        explicitly with `SIGNAL_CLASS_DEPRECATED_FAILED_OOS`.
      - `full_10_scorecard`: all 10 strategies (`S01`..`S10`) with optional
        `in_sample_prev` / `true_oos` splits when `is_oos_new` is present.
    """
    res_cum = _resolve_dropped_or_novig_side
    res_s2 = _make_segment_side_resolver("1h_10m")
    ex_cum = _make_segment_metric_extractor("5h_10m", "delta")
    ex_s2 = _make_segment_metric_extractor("1h_10m", "delta")
    ex_s2_nv = _make_segment_metric_extractor("1h_10m", "novig")

    def _is_active_late(r: Mapping[str, Any]) -> bool:
        return r.get("trajectory_pattern") in ("monotonic_drop", "late_lineup_drop")

    def _gt_le(val: Optional[float], lo: float, hi: float) -> bool:
        return val is not None and (val > lo + EPSILON and val <= hi + EPSILON)

    def _ge_le(val: Optional[float], lo: float, hi: float) -> bool:
        return val is not None and (lo - EPSILON <= val <= hi + EPSILON)

    has_oos_flag = any(r.get("is_oos_new") is not None for r in comparable)
    is_recs = [r for r in comparable if r.get("is_oos_new") is False] if has_oos_flag else []
    oos_recs = [r for r in comparable if r.get("is_oos_new") is True] if has_oos_flag else []

    specs: List[Tuple[int, str, str, str, str, str, bool, Callable[[Mapping[str, Any]], bool], SideResolver, str, bool, Optional[str]]] = [
        (
            1,
            "S01_seg2_giving_delta_008_018",
            "seg2_giving_delta_008_018",
            "FOLLOW",
            SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
            "movement_group_1h_10m == 'giving_drop' & delta_1h_10m in [0.08, 0.18]",
            True,
            lambda r: r.get("movement_group_1h_10m") == "giving_drop" and _ge_le(ex_s2(r), 0.08, 0.18),
            res_s2,
            "1h_10m",
            False,
            BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        (
            2,
            "S02_cum_giving_active_late_delta_000_010",
            "cum_giving_active_late_delta_000_010",
            "FOLLOW",
            SIGNAL_CLASS_EXPLORATORY_GRID,
            "movement_group == 'giving_drop' & trajectory in {monotonic_drop, late_lineup_drop} & delta_5h_10m in (0.00, 0.10]",
            False,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r) and _gt_le(ex_cum(r), 0.0, 0.10),
            res_cum,
            "5h_10m",
            False,
            BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        (
            3,
            "S03_seg2_giving_away_follow",
            "seg2_giving_away_follow",
            "FOLLOW",
            SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
            "movement_group_1h_10m == 'giving_drop' & dropped_side_1h_10m == 'away'",
            True,
            lambda r: r.get("movement_group_1h_10m") == "giving_drop" and r.get("dropped_side_1h_10m") == "away",
            res_s2,
            "1h_10m",
            False,
            BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        (
            4,
            "S04_cum_giving_late_lineup_delta_000_009",
            "cum_giving_late_lineup_delta_000_009",
            "FOLLOW",
            SIGNAL_CLASS_EXPLORATORY_GRID,
            "movement_group == 'giving_drop' & trajectory == 'late_lineup_drop' & delta_5h_10m in [0.00, 0.09]",
            False,
            lambda r: r.get("movement_group") == "giving_drop" and r.get("trajectory_pattern") == "late_lineup_drop" and _ge_le(ex_cum(r), 0.0, 0.09),
            res_cum,
            "5h_10m",
            False,
            BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        (
            5,
            "S05_seg2_giving_novig_3_6",
            "seg2_giving_novig_3_6",
            "FOLLOW",
            SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
            "movement_group_1h_10m == 'giving_drop' & delta_novig_1h_10m_pp in [3.0, 6.0]",
            True,
            lambda r: r.get("movement_group_1h_10m") == "giving_drop" and _ge_le(ex_s2_nv(r), 3.0, 6.0),
            res_s2,
            "1h_10m",
            False,
            BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        (
            6,
            "S06_cum_giving_active_late_broad",
            "giving_active_late",
            "FOLLOW",
            SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
            "movement_group == 'giving_drop' & trajectory in {monotonic_drop, late_lineup_drop}",
            True,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r),
            res_cum,
            "5h_10m",
            False,
            BALANCED_MARKET_EFFICIENCY_WARNING,
        ),
        (
            7,
            "S07_fade_cum_receiving_late_lineup_away",
            "cum_receiving_late_lineup_away_fade",
            "FADE",
            SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
            "Fade (bet Home) when movement_group == 'receiving_drop' & trajectory == 'late_lineup_drop' & dropped_side == 'away'",
            True,
            lambda r: r.get("movement_group") == "receiving_drop" and r.get("trajectory_pattern") == "late_lineup_drop" and r.get("dropped_side") == "away",
            res_cum,
            "5h_10m",
            True,
            None,
        ),
        (
            8,
            "S08_fade_cum_receiving_overdrop_010_035",
            "cum_receiving_delta_010_035_fade",
            "FADE",
            SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
            "Fade when movement_group == 'receiving_drop' & delta_5h_10m in (0.10, 0.35]",
            True,
            lambda r: r.get("movement_group") == "receiving_drop" and _gt_le(ex_cum(r), 0.10, 0.35),
            res_cum,
            "5h_10m",
            True,
            None,
        ),
        (
            9,
            "S09_fade_cum_giving_early_drop_hold",
            "cum_giving_early_hold_fade",
            "FADE",
            SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
            "Fade opposite side when movement_group == 'giving_drop' & trajectory == 'early_drop_hold'",
            True,
            lambda r: r.get("movement_group") == "giving_drop" and r.get("trajectory_pattern") == "early_drop_hold",
            res_cum,
            "5h_10m",
            True,
            None,
        ),
        (
            10,
            "S10_fade_seg2_receiving_away",
            "seg2_receiving_away_fade",
            "FADE",
            SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
            "Fade (bet Home) when movement_group_1h_10m == 'receiving_drop' & dropped_side_1h_10m == 'away'",
            True,
            lambda r: r.get("movement_group_1h_10m") == "receiving_drop" and r.get("dropped_side_1h_10m") == "away",
            res_s2,
            "1h_10m",
            True,
            None,
        ),
    ]

    deprecated_list: List[Dict[str, Any]] = []
    scorecard_list: List[Dict[str, Any]] = []
    for (
        rank_prev,
        sid,
        legacy_name,
        direction,
        sig_class,
        rule_desc,
        is_deprecated,
        pred,
        resolver,
        seg,
        fade,
        eff_warn,
    ) in specs:
        full_m = evaluate_records(
            [r for r in comparable if pred(r)],
            resolver,
            total_external_api_count,
            use_m50_score,
            segment=seg,
            fade=fade,
        )
        cand = _build_strategy_candidate(
            name=legacy_name,
            strategy_id=sid,
            scope="overall",
            direction=direction,
            rule_description=rule_desc,
            signal_class=sig_class,
            status=SIGNAL_CLASS_DEPRECATED_FAILED_OOS if is_deprecated else SIGNAL_CLASS_EXPLORATORY_GRID,
            metrics=full_m,
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=eff_warn,
            calendar_coverage_caveat=calendar_coverage_caveat,
            notes=(
                "Collapsed to negative ROI in True OOS validation (N=933); deprecated per QA §8.5."
                if is_deprecated
                else "Survived True OOS (dominant on normal_day); remains EXPLORATORY_GRID_RANGE."
            ),
        )
        cand["rank_prev"] = rank_prev
        if has_oos_flag:
            cand["in_sample_prev"] = evaluate_records(
                [r for r in is_recs if pred(r)],
                resolver,
                total_external_api_count,
                use_m50_score,
                segment=seg,
                fade=fade,
            )
            cand["true_oos"] = evaluate_records(
                [r for r in oos_recs if pred(r)],
                resolver,
                total_external_api_count,
                use_m50_score,
                segment=seg,
                fade=fade,
            )
        scorecard_list.append(cand)
        if is_deprecated:
            deprecated_list.append(cand)

    return deprecated_list, scorecard_list


def _get_record_dvr(record: Mapping[str, Any], seg_key: str) -> Mapping[str, Any]:
    """Safely fetch nested `drop_vs_rise[seg_key]` mapping (or empty dict)."""
    dvr = record.get("drop_vs_rise")
    if isinstance(dvr, Mapping):
        seg_val = dvr.get(seg_key)
        if isinstance(seg_val, Mapping):
            return seg_val
    return {}


def _evaluate_v2_33_strategy_scorecard(
    comparable: Sequence[Mapping[str, Any]],
    non_comparable: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
    use_m50_score: bool,
    calendar_coverage_caveat: bool,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, Dict[str, List[Dict[str, Any]]]]]:
    """
    Evaluate all 33 benchmark strategies from v2 (`02_model_matematika.md` §8.4)
    with mandatory Prospective OOS v3 downgrade (`03_validasi_qa.md` §9.6 Mandat 1):

      - All 23 v2 strategies that collapsed in Prospective OOS v3 (`V2_COLLAPSED_OOS_V3_IDS`,
        including former Tier-1 leaders `OVR_S1`, `OVR_S2`, `OVR_S3`, plus `ND_S1`, `ND_S2`,
        `WK_S1`, `OVR_E1`, `OVR_E4`, `OVR_E5`, etc.) are forcibly downgraded to
        `SIGNAL_CLASS_DEPRECATED_FAILED_OOS`.
      - The 10 surviving/non-collapsed v2 strategies remain `STRUCTURAL_CANDIDATE`
        (`OVR_S4/S5/S6`, `WK_S4/S5`, `ND_S4/S5`) or `EXPLORATORY_GRID_RANGE`
        (`OVR_E3`, `OVR_E6`, `WK_E3`).
    """
    res_cum = _resolve_dropped_or_novig_side
    res_s1 = _make_segment_side_resolver("5h_1h")
    res_s2 = _make_segment_side_resolver("1h_10m")
    ex_cum = _make_segment_metric_extractor("5h_10m", "delta")
    ex_s1 = _make_segment_metric_extractor("5h_1h", "delta")
    ex_s2 = _make_segment_metric_extractor("1h_10m", "delta")

    def _is_active_late(r: Mapping[str, Any]) -> bool:
        return r.get("trajectory_pattern") in ("monotonic_drop", "late_lineup_drop")

    def _gt_le(val: Optional[float], lo: float, hi: float) -> bool:
        return val is not None and (val > lo + EPSILON and val <= hi + EPSILON)

    def _ge_le(val: Optional[float], lo: float, hi: float) -> bool:
        return val is not None and (lo - EPSILON <= val <= hi + EPSILON)

    wk_comp = [r for r in comparable if r.get("day_type") == DAY_TYPE_WEEKEND]
    nd_comp = [r for r in comparable if r.get("day_type") == DAY_TYPE_NORMAL_DAY]
    nd_non_comp = [r for r in non_comparable if r.get("day_type") == DAY_TYPE_NORMAL_DAY]
    collapsed_set = set(V2_COLLAPSED_OOS_V3_IDS)

    # (id, scope, direction, base_class, rule_desc, pool, pred, resolver, seg, fade, dedupe, eff_warn, nd_warn, note)
    specs: List[Tuple[
        str, str, str, str, str,
        Sequence[Mapping[str, Any]],
        Optional[Callable[[Mapping[str, Any]], bool]],
        SideResolver, str, bool,
        Optional[str], Optional[str], Optional[str], Optional[str],
    ]] = [
        # Overall Structural (6)
        (
            "OVR_S2_fade_pre5h_bal_seg2_any_drop", "overall", "FADE", SIGNAL_CLASS_STRUCTURAL,
            "pre_5h_main_balance_label == 'balanced' & movement_group_1h_10m in {'giving_drop', 'receiving_drop'} (Fade)",
            comparable,
            lambda r: r.get("pre_5h_main_balance_label") == "balanced" and r.get("movement_group_1h_10m") in ("giving_drop", "receiving_drop"),
            res_s2, "1h_10m", True, DEDUPE_OVERLAP_GROUP_BALANCED_FADE, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to 36.44% EffWR / -19.41% ROI in Prospective OOS v3 (N=63); MaxDD 18.02u, L2O -4.66%.",
        ),
        (
            "OVR_S1_fade_bal_bal_any_drop", "overall", "FADE", SIGNAL_CLASS_STRUCTURAL,
            "balance_transition == 'balanced->balanced' & movement_group in {'giving_drop', 'receiving_drop'} (Fade)",
            comparable,
            lambda r: r.get("balance_transition") == "balanced->balanced" and r.get("movement_group") in ("giving_drop", "receiving_drop"),
            res_cum, "5h_10m", True, DEDUPE_OVERLAP_GROUP_BALANCED_FADE, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to 35.45% EffWR / -19.67% ROI in Prospective OOS v3 (N=59); MaxDD 17.83u, L2O -5.29%.",
        ),
        (
            "OVR_S3_fade_bal_bal_receiving_drop", "overall", "FADE", SIGNAL_CLASS_STRUCTURAL,
            "balance_transition == 'balanced->balanced' & movement_group == 'receiving_drop' (Fade)",
            comparable,
            lambda r: r.get("balance_transition") == "balanced->balanced" and r.get("movement_group") == "receiving_drop",
            res_cum, "5h_10m", True, DEDUPE_OVERLAP_GROUP_BALANCED_FADE, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to 27.42% EffWR / -32.55% ROI in Prospective OOS v3 (N=33); Full 7d ROI -1.45%, L2O -11.71%.",
        ),
        (
            "OVR_S4_follow_receiving_home_active_late", "overall", "FOLLOW", SIGNAL_CLASS_STRUCTURAL,
            "movement_group == 'receiving_drop' & dropped_side == 'home' & trajectory in {'monotonic_drop', 'late_lineup_drop'}",
            comparable,
            lambda r: r.get("movement_group") == "receiving_drop" and r.get("dropped_side") == "home" and _is_active_late(r),
            res_cum, "5h_10m", False, None, None, None, None,
        ),
        (
            "OVR_S5_follow_receiving_home_seg2", "overall", "FOLLOW", SIGNAL_CLASS_STRUCTURAL,
            "movement_group_1h_10m == 'receiving_drop' & dropped_side_1h_10m == 'home'",
            comparable,
            lambda r: r.get("movement_group_1h_10m") == "receiving_drop" and r.get("dropped_side_1h_10m") == "home",
            res_s2, "1h_10m", False, None, None, None, None,
        ),
        (
            "OVR_S6_follow_skew_to_bal_giving", "overall", "FOLLOW", SIGNAL_CLASS_STRUCTURAL,
            "balance_transition == 'skewed->balanced' & movement_group == 'giving_drop'",
            comparable,
            lambda r: r.get("balance_transition") == "skewed->balanced" and r.get("movement_group") == "giving_drop",
            res_cum, "5h_10m", False, None, None, None, None,
        ),
        # Overall Exploratory (6)
        (
            "OVR_E1_follow_cum_giving_bin_005_010", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "movement_group == 'giving_drop' & delta_5h_10m in (0.05, 0.10]",
            comparable,
            lambda r: r.get("movement_group") == "giving_drop" and _gt_le(ex_cum(r), 0.05, 0.10),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -12.40% ROI in Prospective OOS v3.",
        ),
        (
            "OVR_E2_follow_cum_giving_active_late_000_010", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "movement_group == 'giving_drop' & trajectory in {'monotonic_drop', 'late_lineup_drop'} & delta_5h_10m in (0.00, 0.10]",
            comparable,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r) and _gt_le(ex_cum(r), 0.0, 0.10),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -6.12% ROI in Prospective OOS v3.",
        ),
        (
            "OVR_E3_follow_cum_giving_active_late_005_010", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "movement_group == 'giving_drop' & trajectory in {'monotonic_drop', 'late_lineup_drop'} & delta_5h_10m in [0.05, 0.10]",
            comparable,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r) and _ge_le(ex_cum(r), 0.05, 0.10),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "Breakeven in Prospective OOS v3 (-1.06% ROI); remains EXPLORATORY_GRID_RANGE.",
        ),
        (
            "OVR_E4_fade_cum_giving_overdrop_010_020", "overall", "FADE", SIGNAL_CLASS_EXPLORATORY_GRID,
            "movement_group == 'giving_drop' & delta_5h_10m in (0.10, 0.20] (Fade)",
            comparable,
            lambda r: r.get("movement_group") == "giving_drop" and _gt_le(ex_cum(r), 0.10, 0.20),
            res_cum, "5h_10m", True, None, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -19.95% ROI in Prospective OOS v3.",
        ),
        (
            "OVR_E5_follow_cum_giving_late_lineup_000_009", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "movement_group == 'giving_drop' & trajectory == 'late_lineup_drop' & delta_5h_10m in [0.00, 0.09]",
            comparable,
            lambda r: r.get("movement_group") == "giving_drop" and r.get("trajectory_pattern") == "late_lineup_drop" and _ge_le(ex_cum(r), 0.0, 0.09),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -18.89% ROI in Prospective OOS v3.",
        ),
        (
            "OVR_E6_follow_cum_giving_active_late_grid_007_009", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "movement_group == 'giving_drop' & trajectory in {'monotonic_drop', 'late_lineup_drop'} & delta_5h_10m in [0.07, 0.09]",
            comparable,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r) and _ge_le(ex_cum(r), 0.07, 0.09),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "v2 Survivor #1 (Prospective OOS v3 +3.74% ROI); narrow 0.02 grid remains hard-locked EXPLORATORY_GRID_RANGE.",
        ),
        # Weekend Structural (5)
        (
            "WK_S1_follow_cum_giving_away", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'weekend' & movement_group == 'giving_drop' & dropped_side == 'away'",
            wk_comp,
            lambda r: r.get("movement_group") == "giving_drop" and r.get("dropped_side") == "away",
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -9.91% ROI in Prospective OOS v3.",
        ),
        (
            "WK_S2_follow_seg1_shifted_giving", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'weekend' & movement_group_5h_1h == 'giving_drop' & abs(main_line_shift_5h_1h) > 0",
            wk_comp,
            lambda r: r.get("movement_group_5h_1h") == "giving_drop" and abs(float(r.get("main_line_shift_5h_1h") or 0.0)) > EPSILON,
            res_s1, "5h_1h", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -5.52% ROI in Prospective OOS v3.",
        ),
        (
            "WK_S3_fade_bal_bal_any_drop", DAY_TYPE_WEEKEND, "FADE", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'weekend' & balance_transition == 'balanced->balanced' & movement_group in {'giving_drop', 'receiving_drop'} (Fade)",
            wk_comp,
            lambda r: r.get("balance_transition") == "balanced->balanced" and r.get("movement_group") in ("giving_drop", "receiving_drop"),
            res_cum, "5h_10m", True, DEDUPE_OVERLAP_GROUP_BALANCED_FADE, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -13.44% ROI in Prospective OOS v3.",
        ),
        (
            "WK_S4_follow_receiving_home_active_late", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'weekend' & movement_group == 'receiving_drop' & dropped_side == 'home' & trajectory in {'monotonic_drop', 'late_lineup_drop'}",
            wk_comp,
            lambda r: r.get("movement_group") == "receiving_drop" and r.get("dropped_side") == "home" and _is_active_late(r),
            res_cum, "5h_10m", False, None, None, None, None,
        ),
        (
            "WK_S5_follow_seg2_giving_away", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'weekend' & movement_group_1h_10m == 'giving_drop' & dropped_side_1h_10m == 'away'",
            wk_comp,
            lambda r: r.get("movement_group_1h_10m") == "giving_drop" and r.get("dropped_side_1h_10m") == "away",
            res_s2, "1h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "v2 Survivor (Prospective OOS v3 +2.27% ROI); standalone Boot95 still crosses zero.",
        ),
        # Weekend Exploratory (5)
        (
            "WK_E1_follow_cum_giving_active_late_003_009", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'weekend' & movement_group == 'giving_drop' & active_late & delta_5h_10m in [0.03, 0.09]",
            wk_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r) and _ge_le(ex_cum(r), 0.03, 0.09),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -5.97% ROI in Prospective OOS v3.",
        ),
        (
            "WK_E2_follow_cum_giving_bin_005_010", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'weekend' & movement_group == 'giving_drop' & delta_5h_10m in (0.05, 0.10]",
            wk_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _gt_le(ex_cum(r), 0.05, 0.10),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -11.30% ROI in Prospective OOS v3.",
        ),
        (
            "WK_E3_fade_cum_receiving_002_004", DAY_TYPE_WEEKEND, "FADE", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'weekend' & movement_group == 'receiving_drop' & delta_5h_10m in [0.02, 0.04] (Fade)",
            wk_comp,
            lambda r: r.get("movement_group") == "receiving_drop" and _ge_le(ex_cum(r), 0.02, 0.04),
            res_cum, "5h_10m", True, None, None, None,
            "v2 Survivor (Prospective OOS v3 +3.88% ROI); remains hard-locked EXPLORATORY_GRID_RANGE.",
        ),
        (
            "WK_E4_fade_cum_giving_overdrop_010_020", DAY_TYPE_WEEKEND, "FADE", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'weekend' & movement_group == 'giving_drop' & delta_5h_10m in (0.10, 0.20] (Fade)",
            wk_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _gt_le(ex_cum(r), 0.10, 0.20),
            res_cum, "5h_10m", True, None, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -22.55% ROI in Prospective OOS v3.",
        ),
        (
            "WK_E5_follow_seg1_receiving_010_020", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'weekend' & movement_group_5h_1h == 'receiving_drop' & delta_5h_1h in (0.10, 0.20]",
            wk_comp,
            lambda r: r.get("movement_group_5h_1h") == "receiving_drop" and _gt_le(ex_s1(r), 0.10, 0.20),
            res_s1, "5h_1h", False, None, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -5.17% ROI in Prospective OOS v3.",
        ),
        # Normal Day Structural (5)
        (
            "ND_S1_fade_pre5h_bal_seg2_any_drop", DAY_TYPE_NORMAL_DAY, "FADE", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'normal_day' & pre_5h_main_balance_label == 'balanced' & movement_group_1h_10m in {'giving_drop', 'receiving_drop'} (Fade)",
            nd_comp,
            lambda r: r.get("pre_5h_main_balance_label") == "balanced" and r.get("movement_group_1h_10m") in ("giving_drop", "receiving_drop"),
            res_s2, "1h_10m", True, DEDUPE_OVERLAP_GROUP_BALANCED_FADE, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -26.06% ROI in Prospective OOS v3 (high league concentration HHI=0.1589 in v2).",
        ),
        (
            "ND_S2_fade_bal_bal_any_drop", DAY_TYPE_NORMAL_DAY, "FADE", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'normal_day' & balance_transition == 'balanced->balanced' & movement_group in {'giving_drop', 'receiving_drop'} (Fade)",
            nd_comp,
            lambda r: r.get("balance_transition") == "balanced->balanced" and r.get("movement_group") in ("giving_drop", "receiving_drop"),
            res_cum, "5h_10m", True, DEDUPE_OVERLAP_GROUP_BALANCED_FADE, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -26.56% ROI in Prospective OOS v3.",
        ),
        (
            "ND_S3_follow_receiving_home_seg2", DAY_TYPE_NORMAL_DAY, "FOLLOW", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'normal_day' & movement_group_1h_10m == 'receiving_drop' & dropped_side_1h_10m == 'home'",
            nd_comp,
            lambda r: r.get("movement_group_1h_10m") == "receiving_drop" and r.get("dropped_side_1h_10m") == "home",
            res_s2, "1h_10m", False, None, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -11.73% ROI in Prospective OOS v3.",
        ),
        (
            "ND_S4_fade_cum_giving_away", DAY_TYPE_NORMAL_DAY, "FADE", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'normal_day' & movement_group == 'giving_drop' & dropped_side == 'away' (Fade)",
            nd_comp,
            lambda r: r.get("movement_group") == "giving_drop" and r.get("dropped_side") == "away",
            res_cum, "5h_10m", True, None, None, NORMAL_DAY_GIVING_AWAY_WARNING,
            "v2 Survivor & confirmed guardrail pair (Follow lost -21.98% ROI, Boot95 [-41.51%, -2.25%], p=0.030-0.039).",
        ),
        (
            "ND_S5_fade_extreme_shift_non_comp", DAY_TYPE_NORMAL_DAY, "FADE", SIGNAL_CLASS_STRUCTURAL,
            "day_type == 'normal_day' & line_match_category_3pt == 'no_3pt_overlap_shifted_far' (Fade strengthened on PRE_10M main line)",
            nd_non_comp,
            None,
            res_cum, "5h_10m", True, None, None, None,
            "Low-N non-comparable extreme shift watchlist.",
        ),
        # Normal Day Exploratory (6)
        (
            "ND_E1_follow_cum_giving_active_late_002_010", DAY_TYPE_NORMAL_DAY, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'normal_day' & movement_group == 'giving_drop' & active_late & delta_5h_10m in [0.02, 0.10]",
            nd_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r) and _ge_le(ex_cum(r), 0.02, 0.10),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -8.36% ROI in Prospective OOS v3.",
        ),
        (
            "ND_E2_follow_cum_giving_bin_005_010", DAY_TYPE_NORMAL_DAY, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'normal_day' & movement_group == 'giving_drop' & delta_5h_10m in (0.05, 0.10]",
            nd_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _gt_le(ex_cum(r), 0.05, 0.10),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -18.41% ROI in Prospective OOS v3.",
        ),
        (
            "ND_E3_follow_seg2_giving_004_008", DAY_TYPE_NORMAL_DAY, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'normal_day' & movement_group_1h_10m == 'giving_drop' & delta_1h_10m in [0.04, 0.08]",
            nd_comp,
            lambda r: r.get("movement_group_1h_10m") == "giving_drop" and _ge_le(ex_s2(r), 0.04, 0.08),
            res_s2, "1h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -17.08% ROI in Prospective OOS v3.",
        ),
        (
            "ND_E4_fade_cum_giving_overdrop_010_020", DAY_TYPE_NORMAL_DAY, "FADE", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'normal_day' & movement_group == 'giving_drop' & delta_5h_10m in (0.10, 0.20] (Fade)",
            nd_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _gt_le(ex_cum(r), 0.10, 0.20),
            res_cum, "5h_10m", True, None, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -8.09% ROI in Prospective OOS v3.",
        ),
        (
            "ND_E5_follow_cum_giving_active_late_000_010", DAY_TYPE_NORMAL_DAY, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'normal_day' & movement_group == 'giving_drop' & active_late & delta_5h_10m in (0.00, 0.10]",
            nd_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r) and _gt_le(ex_cum(r), 0.0, 0.10),
            res_cum, "5h_10m", False, None, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -8.36% ROI in Prospective OOS v3.",
        ),
        (
            "ND_E6_follow_seg2_receiving_002_010", DAY_TYPE_NORMAL_DAY, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID,
            "day_type == 'normal_day' & movement_group_1h_10m == 'receiving_drop' & delta_1h_10m in [0.02, 0.10]",
            nd_comp,
            lambda r: r.get("movement_group_1h_10m") == "receiving_drop" and _ge_le(ex_s2(r), 0.02, 0.10),
            res_s2, "1h_10m", False, None, None, None,
            "DOWNGRADED TO DEPRECATED_FAILED_OOS: Collapsed to -16.97% ROI in Prospective OOS v3.",
        ),
    ]

    v2_all_33: List[Dict[str, Any]] = []
    v2_deprecated_23: List[Dict[str, Any]] = []
    v2_by_scope: Dict[str, Dict[str, List[Dict[str, Any]]]] = {
        "overall": {"structural_candidates": [], "exploratory_grid_ranges": [], "deprecated_failed_oos": []},
        DAY_TYPE_WEEKEND: {"structural_candidates": [], "exploratory_grid_ranges": [], "deprecated_failed_oos": []},
        DAY_TYPE_NORMAL_DAY: {"structural_candidates": [], "exploratory_grid_ranges": [], "deprecated_failed_oos": []},
    }

    for (
        sid, scope, direction, base_cls, rule_desc, pool, pred,
        resolver, seg, fade, dedupe_grp, eff_warn, nd_warn, note,
    ) in specs:
        if pred is None:
            metrics = _evaluate_non_comparable_extreme_shift(
                pool, total_external_api_count, use_m50_score
            )["fade_strengthened_on_10m_line"]
            lc_info = None
        else:
            matched = [r for r in pool if pred(r)]
            metrics = evaluate_records(
                matched,
                resolver,
                total_external_api_count,
                use_m50_score,
                segment=seg,
                fade=fade,
            )
            lc_info = evaluate_league_concentration_guardrail(
                matched,
                side_resolver=resolver,
                segment=seg,
                fade=fade,
                use_m50_score=use_m50_score,
            )

        is_collapsed = sid in collapsed_set
        final_cls = SIGNAL_CLASS_DEPRECATED_FAILED_OOS if is_collapsed else base_cls
        cand = _build_strategy_candidate(
            name=sid,
            strategy_id=sid,
            scope=scope,
            direction=direction,
            rule_description=rule_desc,
            signal_class=final_cls,
            status=final_cls,
            metrics=metrics,
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=eff_warn,
            calendar_coverage_caveat=calendar_coverage_caveat,
            dedupe_overlap_group=dedupe_grp,
            league_concentration=lc_info,
            standalone_edge_unconfirmed=True,
            normal_day_giving_away_warning=nd_warn,
            notes=note,
        )
        v2_all_33.append(cand)
        if is_collapsed:
            v2_deprecated_23.append(cand)
            v2_by_scope[scope]["deprecated_failed_oos"].append(cand)
        elif final_cls == SIGNAL_CLASS_STRUCTURAL:
            v2_by_scope[scope]["structural_candidates"].append(cand)
        else:
            v2_by_scope[scope]["exploratory_grid_ranges"].append(cand)

    return v2_deprecated_23, v2_all_33, v2_by_scope


def _evaluate_master_v3_25_strategies(
    comparable: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
    use_m50_score: bool,
    calendar_coverage_caveat: bool,
) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, List[Dict[str, Any]]]]]:
    """
    Evaluate all 25 Master v3 strategies (`02_model_matematika.md` §9.4 D.3) with
    final QA 5-tier classification (`03_validasi_qa.md` §9.6 Mandat 5 & 6):

      - `STRUCTURAL_CANDIDATE_OOS_CONFIRMED`: `0` strategies (empty).
      - `STRUCTURAL_CANDIDATE` (12): `V3_OVR_S1..S6`, `V3_WK_S1..S4`, `V3_ND_S1..S2`.
      - `EXPLORATORY_GRID_RANGE` (8): `V3_OVR_E1..E4`, `V3_WK_E1`, `V3_WK_E4`, `V3_ND_E1..E2`.
      - `EXPLORATORY_DATA_MINED` (5, hard-locked `overfit_risk_warning=True` &
        `data_snooping_warning=True`): `V3_OVR_E5`, `V3_OVR_E6`, `V3_OVR_E7`,
        `V3_WK_E2`, `V3_WK_E3`.

    Automatically computes `evaluate_league_concentration_guardrail()` for every
    strategy (`V3_ND_S2` and `V3_OVR_S1` auto-trigger `league_concentration_warning=True`).
    """
    res_cum = _resolve_dropped_or_novig_side
    res_s1 = _make_segment_side_resolver("5h_1h")
    res_s2 = _make_segment_side_resolver("1h_10m")
    ex_cum = _make_segment_metric_extractor("5h_10m", "delta")
    ex_s1 = _make_segment_metric_extractor("5h_1h", "delta")
    ex_s2 = _make_segment_metric_extractor("1h_10m", "delta")

    def _is_active_late(r: Mapping[str, Any]) -> bool:
        return r.get("trajectory_pattern") in ("monotonic_drop", "late_lineup_drop")

    def _gt_le(val: Optional[float], lo: float, hi: float) -> bool:
        return val is not None and (val > lo + EPSILON and val <= hi + EPSILON)

    def _ge_le(val: Optional[float], lo: float, hi: float) -> bool:
        return val is not None and (lo - EPSILON <= val <= hi + EPSILON)

    wk_comp = [r for r in comparable if r.get("day_type") == DAY_TYPE_WEEKEND]
    nd_comp = [r for r in comparable if r.get("day_type") == DAY_TYPE_NORMAL_DAY]

    # (id, scope, direction, sig_class, priority, rule_desc, pool, pred, resolver, seg, fade, eff_warn, nd_warn, note)
    specs: List[Tuple[
        str, str, str, str, Optional[str], str,
        Sequence[Mapping[str, Any]],
        Callable[[Mapping[str, Any]], bool],
        SideResolver, str, bool,
        Optional[str], Optional[str], Optional[str],
    ]] = [
        # --- Overall Structural (6) ---
        (
            "V3_OVR_S1_follow_cum_rec_drop_gt_rise", "overall", "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "movement_group == 'receiving_drop' & drop_vs_rise.cum.drop_rise_pattern == 'drop_gt_rise' (eps=0.01)",
            comparable,
            lambda r: r.get("movement_group") == "receiving_drop" and _get_record_dvr(r, "cum").get("drop_rise_pattern") == "drop_gt_rise",
            res_cum, "5h_10m", False, None, None,
            "Vulnerable to single-night European league concentration (L2O ROI drops negative); check league_concentration_warning.",
        ),
        (
            "V3_OVR_S2_follow_seg1_rec_drop_gt_rise", "overall", "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "movement_group_5h_1h == 'receiving_drop' & drop_vs_rise.seg1.drop_rise_pattern == 'drop_gt_rise' (eps=0.01)",
            comparable,
            lambda r: r.get("movement_group_5h_1h") == "receiving_drop" and _get_record_dvr(r, "seg1").get("drop_rise_pattern") == "drop_gt_rise",
            res_s1, "5h_1h", False, None, None,
            "Cleanest drop_gt_rise watchlist (v2 +22.1% & v3 +4.3%), but N=30 & wide Boot95 CI.",
        ),
        (
            "V3_OVR_S3_follow_cum_giv_vig_compressed", "overall", "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "movement_group == 'giving_drop' & drop_vs_rise.cum.margin_delta_pp < -0.50",
            comparable,
            lambda r: (
                r.get("movement_group") == "giving_drop"
                and _get_record_dvr(r, "cum").get("margin_delta_pp") is not None
                and float(_get_record_dvr(r, "cum")["margin_delta_pp"]) < -0.50 - EPSILON
            ),
            res_cum, "5h_10m", False, None, None,
            "Vig compression mechanism explains balanced market regime duality; v3 n=8 watchlist.",
        ),
        (
            "V3_OVR_S4_follow_cum_rec_home_active_late", "overall", "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "movement_group == 'receiving_drop' & dropped_side == 'home' & trajectory in {'monotonic_drop', 'late_lineup_drop'}",
            comparable,
            lambda r: r.get("movement_group") == "receiving_drop" and r.get("dropped_side") == "home" and _is_active_late(r),
            res_cum, "5h_10m", False, None, None,
            "Carried from v2 OVR_S4; thin standalone edge (+2.56% ROI, Boot95 crosses zero).",
        ),
        (
            "V3_OVR_S5_follow_seg2_rec_home", "overall", "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "movement_group_1h_10m == 'receiving_drop' & dropped_side_1h_10m == 'home'",
            comparable,
            lambda r: r.get("movement_group_1h_10m") == "receiving_drop" and r.get("dropped_side_1h_10m") == "home",
            res_s2, "1h_10m", False, None, None,
            "Carried from v2 OVR_S5; thin standalone edge (+2.57% ROI, Boot95 crosses zero).",
        ),
        (
            "V3_OVR_S6_follow_cum_skew_to_bal_giv", "overall", "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "balance_transition == 'skewed->balanced' & movement_group == 'giving_drop'",
            comparable,
            lambda r: r.get("balance_transition") == "skewed->balanced" and r.get("movement_group") == "giving_drop",
            res_cum, "5h_10m", False, None, None,
            "Low-N watchlist (N_dec < 30); sample_size_warning=True.",
        ),
        # --- Overall Exploratory Grid (4) ---
        (
            "V3_OVR_E1_follow_cum_giv_bin002_008_010", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID, None,
            "movement_group == 'giving_drop' & delta_5h_10m in (0.08, 0.10]",
            comparable,
            lambda r: r.get("movement_group") == "giving_drop" and _gt_le(ex_cum(r), 0.08, 0.10),
            res_cum, "5h_10m", False, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "Stable v2/v3 (67.2%/65.6%) but sharp right-side cliff at (0.10, 0.12] (31.71%); failed 5k grid-scan (p=0.186).",
        ),
        (
            "V3_OVR_E2_follow_cum_giv_active_late_007_009", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID, None,
            "movement_group == 'giving_drop' & active_late & delta_5h_10m in [0.07, 0.09]",
            comparable,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r) and _ge_le(ex_cum(r), 0.07, 0.09),
            res_cum, "5h_10m", False, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "v2 OVR_E6 survivor; failed grid-scan (p=0.193), shrunk to +3.74% in v3 OOS.",
        ),
        (
            "V3_OVR_E3_follow_cum_giv_rise_gt_drop_005_010", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID, None,
            "movement_group == 'giving_drop' & drop_rise_pattern == 'rise_gt_drop' & delta_5h_10m in (0.05, 0.10]",
            comparable,
            lambda r: r.get("movement_group") == "giving_drop" and _get_record_dvr(r, "cum").get("drop_rise_pattern") == "rise_gt_drop" and _gt_le(ex_cum(r), 0.05, 0.10),
            res_cum, "5h_10m", False, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "Exploratory grid combining rise_gt_drop + (0.05, 0.10]; shrunk to +0.69% ROI in v3 OOS.",
        ),
        (
            "V3_OVR_E4_follow_seg1_rec_012_018", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID, None,
            "movement_group_5h_1h == 'receiving_drop' & delta_5h_1h in [0.12, 0.18]",
            comparable,
            lambda r: r.get("movement_group_5h_1h") == "receiving_drop" and _ge_le(ex_s1(r), 0.12, 0.18),
            res_s1, "5h_1h", False, None, None,
            "Global parent of Top Tracker V3_WK_E1 (borderline grid-scan p=0.068, 6/8 days positive).",
        ),
        # --- Overall Exploratory Data-Mined (3 — HARD-LOCKED) ---
        (
            "V3_OVR_E5_follow_seg2_rec_rise_gt_drop_gt015", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_DATA_MINED, "MONOTONIC_TAIL_TRACKER",
            "movement_group_1h_10m == 'receiving_drop' & drop_vs_rise.seg2.drop_rise_pattern == 'rise_gt_drop' & delta_1h_10m > 0.15",
            comparable,
            lambda r: (
                r.get("movement_group_1h_10m") == "receiving_drop"
                and _get_record_dvr(r, "seg2").get("drop_rise_pattern") == "rise_gt_drop"
                and (ex_s2(r) is not None and float(ex_s2(r)) > 0.15 + EPSILON)
            ),
            res_s2, "1h_10m", False, None, None,
            "Top monotonic open-tail passive tracker from 103k search (7/8 days+, L2O +21.62%), HARD-LOCKED EXPLORATORY_DATA_MINED (WRC p=0.149).",
        ),
        (
            "V3_OVR_E6_follow_seg1_any_away_opp_rise_012_018", "overall", "FOLLOW", SIGNAL_CLASS_EXPLORATORY_DATA_MINED, "DOUBLE_CLIFF_ARTIFACT_WARNING",
            "movement_group_5h_1h in {'giving_drop', 'receiving_drop'} & dropped_side_5h_1h == 'away' & delta_opp_rise_seg1 in (0.12, 0.18]",
            comparable,
            lambda r: (
                r.get("movement_group_5h_1h") in ("giving_drop", "receiving_drop")
                and r.get("dropped_side_5h_1h") == "away"
                and _gt_le(_get_record_dvr(r, "seg1").get("delta_opp_rise"), 0.12, 0.18)
            ),
            res_s1, "5h_1h", False, None, None,
            "DOUBLE-CLIFF ARTIFACT WARNING: Neighbors (0.08,0.12] 45.8% & (0.18,0.25] 40.0% collapse; failed White's Reality Check (WRC p=0.149).",
        ),
        (
            "V3_OVR_E7_fade_seg2_rec_sym_008_012", "overall", "FADE", SIGNAL_CLASS_EXPLORATORY_DATA_MINED, None,
            "movement_group_1h_10m == 'receiving_drop' & delta_1h_10m in (0.08, 0.12] & delta_opp_rise_seg2 in (0.08, 0.12] (Fade)",
            comparable,
            lambda r: (
                r.get("movement_group_1h_10m") == "receiving_drop"
                and _gt_le(ex_s2(r), 0.08, 0.12)
                and _gt_le(_get_record_dvr(r, "seg2").get("delta_opp_rise"), 0.08, 0.12)
            ),
            res_s2, "1h_10m", True, None, None,
            "2D cell data-mined artifact with N_dec=29 < 30; HARD-LOCKED EXPLORATORY_DATA_MINED.",
        ),
        # --- Weekend Structural (4) ---
        (
            "V3_WK_S1_follow_seg2_giv_away", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "day_type == 'weekend' & movement_group_1h_10m == 'giving_drop' & dropped_side_1h_10m == 'away'",
            wk_comp,
            lambda r: r.get("movement_group_1h_10m") == "giving_drop" and r.get("dropped_side_1h_10m") == "away",
            res_s2, "1h_10m", False, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "v2 WK_S5 survivor (v3 +2.27% ROI); standalone Boot95 [-8.19%, +23.28%] still unconfirmed.",
        ),
        (
            "V3_WK_S2_follow_cum_giv_rise_gt_drop", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "day_type == 'weekend' & movement_group == 'giving_drop' & drop_vs_rise.cum.drop_rise_pattern == 'rise_gt_drop'",
            wk_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _get_record_dvr(r, "cum").get("drop_rise_pattern") == "rise_gt_drop",
            res_cum, "5h_10m", False, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "Relative filter vs equal_sym confirmed (p=0.038-0.040, stable v2 57.4% & v3 56.7%), but standalone ROI (+2.54%) too thin.",
        ),
        (
            "V3_WK_S3_follow_seg1_any_drop_gt_rise", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "day_type == 'weekend' & movement_group_5h_1h in {'giving_drop', 'receiving_drop'} & drop_vs_rise.seg1.drop_rise_pattern == 'drop_gt_rise'",
            wk_comp,
            lambda r: r.get("movement_group_5h_1h") in ("giving_drop", "receiving_drop") and _get_record_dvr(r, "seg1").get("drop_rise_pattern") == "drop_gt_rise",
            res_s1, "5h_1h", False, None, None,
            "Consistent v2/v3 (60.9%/59.4%), but only 2/5 positive days & Perm p=0.166.",
        ),
        (
            "V3_WK_S4_fade_cum_giv_early_rebound", DAY_TYPE_WEEKEND, "FADE", SIGNAL_CLASS_STRUCTURAL, None,
            "day_type == 'weekend' & movement_group == 'giving_drop' & trajectory_pattern == 'early_drop_rebound' (Fade)",
            wk_comp,
            lambda r: r.get("movement_group") == "giving_drop" and r.get("trajectory_pattern") == "early_drop_rebound",
            res_cum, "5h_10m", True, None, None,
            "Unstable across eras (v2 44.4% / -13.8% vs v3 80.8% / +60.4%); watchlist only.",
        ),
        # --- Weekend Exploratory Grid (2) ---
        (
            "V3_WK_E1_follow_seg1_rec_012_018", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID, "TOP_PROSPECTIVE_TRACKER",
            "day_type == 'weekend' & movement_group_5h_1h == 'receiving_drop' & delta_5h_1h in [0.12, 0.18]",
            wk_comp,
            lambda r: r.get("movement_group_5h_1h") == "receiving_drop" and _ge_le(ex_s1(r), 0.12, 0.18),
            res_s1, "5h_1h", False, None, None,
            "Top Prospective Tracker Pilar B #1: ONLY narrow 1-var band passing all 3 metrics of 5k grid-scan (p_LCB=0.0050, p_ROI=0.0388, smooth ridge); requires Week-2+ OOS.",
        ),
        (
            "V3_WK_E4_fade_cum_rec_002_004", DAY_TYPE_WEEKEND, "FADE", SIGNAL_CLASS_EXPLORATORY_GRID, None,
            "day_type == 'weekend' & movement_group == 'receiving_drop' & delta_5h_10m in [0.02, 0.04] (Fade)",
            wk_comp,
            lambda r: r.get("movement_group") == "receiving_drop" and _ge_le(ex_cum(r), 0.02, 0.04),
            res_cum, "5h_10m", True, None, None,
            "v2 WK_E3 survivor (+3.88% in v3 OOS); Boot95 [-6.34%, +33.42%] still crosses zero.",
        ),
        # --- Weekend Exploratory Data-Mined (2 — HARD-LOCKED) ---
        (
            "V3_WK_E2_follow_seg2_giv_shifted_012_018", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_DATA_MINED, None,
            "day_type == 'weekend' & movement_group_1h_10m == 'giving_drop' & abs(main_line_shift_1h_10m) > 0 & delta_1h_10m in (0.12, 0.18]",
            wk_comp,
            lambda r: r.get("movement_group_1h_10m") == "giving_drop" and abs(float(r.get("main_line_shift_1h_10m") or 0.0)) > EPSILON and _gt_le(ex_s2(r), 0.12, 0.18),
            res_s2, "1h_10m", False, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "Multi-filter combinatorial rule (5/5 days+ in sample) from 103k search; HARD-LOCKED EXPLORATORY_DATA_MINED.",
        ),
        (
            "V3_WK_E3_follow_cum_giv_skew10m_active_006_010", DAY_TYPE_WEEKEND, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_DATA_MINED, None,
            "day_type == 'weekend' & movement_group == 'giving_drop' & pre_10m_main_balance_label == 'skewed' & active_late & delta_5h_10m in (0.06, 0.10]",
            wk_comp,
            lambda r: r.get("movement_group") == "giving_drop" and r.get("pre_10m_main_balance_label") == "skewed" and _is_active_late(r) and _gt_le(ex_cum(r), 0.06, 0.10),
            res_cum, "5h_10m", False, None, None,
            "Multi-filter combinatorial rule from 103k search; HARD-LOCKED EXPLORATORY_DATA_MINED.",
        ),
        # --- Normal Day Structural (2) ---
        (
            "V3_ND_S1_fade_cum_giv_away", DAY_TYPE_NORMAL_DAY, "FADE", SIGNAL_CLASS_STRUCTURAL, None,
            "day_type == 'normal_day' & movement_group == 'giving_drop' & dropped_side == 'away' (Fade)",
            nd_comp,
            lambda r: r.get("movement_group") == "giving_drop" and r.get("dropped_side") == "away",
            res_cum, "5h_10m", True, None, NORMAL_DAY_GIVING_AWAY_WARNING,
            "v2 ND_S4 survivor & primary pair of NORMAL_DAY_GIVING_AWAY_WARNING (Follow -21.98% ROI, Boot95 [-41.51%, -2.25%]).",
        ),
        (
            "V3_ND_S2_follow_cum_rec_drop_gt_rise", DAY_TYPE_NORMAL_DAY, "FOLLOW", SIGNAL_CLASS_STRUCTURAL, None,
            "day_type == 'normal_day' & movement_group == 'receiving_drop' & drop_vs_rise.cum.drop_rise_pattern == 'drop_gt_rise'",
            nd_comp,
            lambda r: r.get("movement_group") == "receiving_drop" and _get_record_dvr(r, "cum").get("drop_rise_pattern") == "drop_gt_rise",
            res_cum, "5h_10m", False, None, None,
            "SEVERE LEAGUE CONCENTRATION (HHI=0.1319; 90.2% profit from UEL+UECL single night 2026-11-27, L2O +5.09%) + N_dec=24 < 30.",
        ),
        # --- Normal Day Exploratory Grid (2) ---
        (
            "V3_ND_E1_follow_cum_giv_active_late_005_010", DAY_TYPE_NORMAL_DAY, "FOLLOW", SIGNAL_CLASS_EXPLORATORY_GRID, None,
            "day_type == 'normal_day' & movement_group == 'giving_drop' & active_late & delta_5h_10m in [0.05, 0.10]",
            nd_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r) and _ge_le(ex_cum(r), 0.05, 0.10),
            res_cum, "5h_10m", False, BALANCED_MARKET_EFFICIENCY_WARNING, None,
            "Passed p_grid_ROI=0.0186, but v3 OOS n=7 only (57.1%); hard-locked EXPLORATORY_GRID_RANGE.",
        ),
        (
            "V3_ND_E2_fade_cum_giv_011_015", DAY_TYPE_NORMAL_DAY, "FADE", SIGNAL_CLASS_EXPLORATORY_GRID, None,
            "day_type == 'normal_day' & movement_group == 'giving_drop' & delta_5h_10m in [0.11, 0.15] (Fade)",
            nd_comp,
            lambda r: r.get("movement_group") == "giving_drop" and _ge_le(ex_cum(r), 0.11, 0.15),
            res_cum, "5h_10m", True, None, None,
            "Normal-day over-drop fade range (v3 n=6); hard-locked EXPLORATORY_GRID_RANGE.",
        ),
    ]

    all_25: List[Dict[str, Any]] = []
    by_scope: Dict[str, Dict[str, List[Dict[str, Any]]]] = {
        "overall": {
            "structural_oos_confirmed": [],
            "structural_candidates": [],
            "exploratory_grid_ranges": [],
            "exploratory_data_mined": [],
        },
        DAY_TYPE_WEEKEND: {
            "structural_candidates": [],
            "exploratory_grid_ranges": [],
            "exploratory_data_mined": [],
        },
        DAY_TYPE_NORMAL_DAY: {
            "structural_candidates": [],
            "exploratory_grid_ranges": [],
            "exploratory_data_mined": [],
        },
    }

    for (
        sid, scope, direction, sig_class, priority, rule_desc, pool, pred,
        resolver, seg, fade, eff_warn, nd_warn, note,
    ) in specs:
        matched = [r for r in pool if pred(r)]
        metrics = evaluate_records(
            matched,
            resolver,
            total_external_api_count,
            use_m50_score,
            segment=seg,
            fade=fade,
        )
        lc_info = evaluate_league_concentration_guardrail(
            matched,
            side_resolver=resolver,
            segment=seg,
            fade=fade,
            use_m50_score=use_m50_score,
        )
        cand = _build_strategy_candidate(
            name=sid,
            strategy_id=sid,
            scope=scope,
            direction=direction,
            rule_description=rule_desc,
            signal_class=sig_class,
            priority_tier=priority,
            metrics=metrics,
            total_external_api_count=total_external_api_count,
            market_efficiency_warning=eff_warn,
            calendar_coverage_caveat=calendar_coverage_caveat,
            league_concentration=lc_info,
            standalone_edge_unconfirmed=True,
            normal_day_giving_away_warning=nd_warn,
            notes=note,
        )
        all_25.append(cand)
        if sig_class == SIGNAL_CLASS_STRUCTURAL:
            by_scope[scope]["structural_candidates"].append(cand)
        elif sig_class == SIGNAL_CLASS_EXPLORATORY_GRID:
            by_scope[scope]["exploratory_grid_ranges"].append(cand)
        elif sig_class == SIGNAL_CLASS_EXPLORATORY_DATA_MINED:
            by_scope[scope]["exploratory_data_mined"].append(cand)

    return all_25, by_scope


def _build_five_tier_strategy_registry(
    comparable: Sequence[Mapping[str, Any]],
    non_comparable: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
    use_m50_score: bool,
    calendar_coverage_caveat: bool,
    day_type_scope: str = "all",
) -> Dict[str, Any]:
    """
    Build the complete 5-tier QA strategy registry (`03_validasi_qa.md` §9.6):
      1. `structural_oos_confirmed_candidates` (`STRUCTURAL_CANDIDATE_OOS_CONFIRMED`):
         **EMPTY (`0` strategies)** post Prospective OOS v3 collapse of `OVR_S1`/`S2`/`S3`.
      2. `structural_candidates` (`STRUCTURAL_CANDIDATE`):
         12 Master v3 structural watchlist/filter candidates (`V3_OVR_S1..S6`,
         `V3_WK_S1..S4`, `V3_ND_S1..S2`), with automatic `league_concentration_warning`.
      3. `exploratory_grid_candidates` (`EXPLORATORY_GRID_RANGE`):
         8 Master v3 fine-grained/grid candidates (`V3_OVR_E1..E4`, `V3_WK_E1`,
         `V3_WK_E4`, `V3_ND_E1..E2`), hard-locked `overfit_risk_warning=True`.
      4. `exploratory_data_mined_candidates` (`EXPLORATORY_DATA_MINED`):
         5 Master v3 combinatorial search candidates (`V3_OVR_E5..E7`, `V3_WK_E2..E3`),
         permanently hard-locked `overfit_risk_warning=True` & `data_snooping_warning=True`.
      5. `deprecated_failed_oos_candidates` (`DEPRECATED_FAILED_OOS`):
         8 collapsed legacy v1 strategies (`S01, S03, S05..S10`) PLUS 23 collapsed
         v2 strategies (`OVR_S1`, `OVR_S2`, `OVR_S3`, `ND_S1`, `ND_S2`, `WK_S1`, etc.)
         = 31 total deprecated strategies.
    """
    deprecated_v1_8, legacy_10_scorecard = _evaluate_legacy_10_scorecard(
        comparable=comparable,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
        calendar_coverage_caveat=calendar_coverage_caveat,
    )
    deprecated_v2_23, legacy_v2_33, v2_by_scope = _evaluate_v2_33_strategy_scorecard(
        comparable=comparable,
        non_comparable=non_comparable,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
        calendar_coverage_caveat=calendar_coverage_caveat,
    )
    master_v3_25, master_v3_by_scope = _evaluate_master_v3_25_strategies(
        comparable=comparable,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
        calendar_coverage_caveat=calendar_coverage_caveat,
    )

    structural_oos_confirmed: List[Dict[str, Any]] = []
    ovr_s = master_v3_by_scope["overall"]["structural_candidates"]
    wk_s = master_v3_by_scope[DAY_TYPE_WEEKEND]["structural_candidates"]
    nd_s = master_v3_by_scope[DAY_TYPE_NORMAL_DAY]["structural_candidates"]

    ovr_g = master_v3_by_scope["overall"]["exploratory_grid_ranges"]
    wk_g = master_v3_by_scope[DAY_TYPE_WEEKEND]["exploratory_grid_ranges"]
    nd_g = master_v3_by_scope[DAY_TYPE_NORMAL_DAY]["exploratory_grid_ranges"]

    ovr_dm = master_v3_by_scope["overall"]["exploratory_data_mined"]
    wk_dm = master_v3_by_scope[DAY_TYPE_WEEKEND]["exploratory_data_mined"]
    nd_dm = master_v3_by_scope[DAY_TYPE_NORMAL_DAY]["exploratory_data_mined"]

    if day_type_scope == DAY_TYPE_WEEKEND:
        active_structural = list(ovr_s) + list(wk_s)
        active_exploratory_grid = list(wk_g)
        active_exploratory_dm = list(wk_dm)
    elif day_type_scope == DAY_TYPE_NORMAL_DAY:
        active_structural = list(ovr_s) + list(nd_s)
        active_exploratory_grid = list(nd_g)
        active_exploratory_dm = list(nd_dm)
    else:
        active_structural = list(ovr_s) + list(wk_s) + list(nd_s)
        active_exploratory_grid = list(ovr_g) + list(wk_g) + list(nd_g)
        active_exploratory_dm = list(ovr_dm) + list(wk_dm) + list(nd_dm)

    deprecated_all = list(deprecated_v1_8) + list(deprecated_v2_23)

    by_scope: Dict[str, Dict[str, List[Dict[str, Any]]]] = {
        "overall": {
            "structural_oos_confirmed": structural_oos_confirmed,
            "structural_candidates": ovr_s,
            "exploratory_grid_ranges": ovr_g,
            "exploratory_data_mined": ovr_dm,
            "deprecated_failed_oos": list(v2_by_scope["overall"]["deprecated_failed_oos"]),
        },
        DAY_TYPE_WEEKEND: {
            "structural_candidates": wk_s,
            "exploratory_grid_ranges": wk_g,
            "exploratory_data_mined": wk_dm,
            "deprecated_failed_oos": list(v2_by_scope[DAY_TYPE_WEEKEND]["deprecated_failed_oos"]),
        },
        DAY_TYPE_NORMAL_DAY: {
            "structural_candidates": nd_s,
            "exploratory_grid_ranges": nd_g,
            "exploratory_data_mined": nd_dm,
            "deprecated_failed_oos": list(v2_by_scope[DAY_TYPE_NORMAL_DAY]["deprecated_failed_oos"]),
        },
    }

    return {
        "structural_oos_confirmed_candidates": structural_oos_confirmed,
        "structural_candidates": active_structural,
        "exploratory_grid_candidates": active_exploratory_grid,
        "exploratory_data_mined_candidates": active_exploratory_dm,
        "deprecated_failed_oos_candidates": deprecated_all,
        "deprecated_v1_8_candidates": deprecated_v1_8,
        "deprecated_v2_23_candidates": deprecated_v2_23,
        "master_v3_25_strategies": master_v3_25,
        "legacy_10_strategy_scorecard": legacy_10_scorecard,
        "legacy_v2_33_strategy_scorecard": legacy_v2_33,
        "master_v3_by_scope": master_v3_by_scope,
        "v2_by_scope": v2_by_scope,
        "by_scope": by_scope,
    }


def _build_four_tier_strategy_registry(
    comparable: Sequence[Mapping[str, Any]],
    non_comparable: Sequence[Mapping[str, Any]],
    total_external_api_count: Optional[int],
    use_m50_score: bool,
    calendar_coverage_caveat: bool,
    day_type_scope: str = "all",
) -> Dict[str, Any]:
    """Backward-compatible alias delegating to the QA §9.6 5-tier strategy registry."""
    return _build_five_tier_strategy_registry(
        comparable=comparable,
        non_comparable=non_comparable,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
        calendar_coverage_caveat=calendar_coverage_caveat,
        day_type_scope=day_type_scope,
    )


def analyze_prematch_trajectories(
    matches: Sequence[Mapping[str, Any]],
    score_source: str = "external_api",
    min_n_non_push: Optional[int] = None,
    use_m50_score: bool = False,
    total_external_api_override: Optional[int] = None,
    day_type: str = "all",
    include_day_type_comparison: bool = False,
    include_fine_and_symmetry: bool = False,
) -> Dict[str, Any]:
    """
    Execute the full 3-Point Pre-Match Trajectory Analysis (`PRE_5H -> PRE_1H -> PRE_10M`).

    Implements all Mandatory QA Guardrails (`03_validasi_qa.md` §6.5, §8.5 & §9.6):
      1. Strict `score_source = "external_api"` default (True FT 90'); explicit
         `M50 TRUNCATION BIAS WARNING` when `all` / `1xbet_fallback` / M50 is used.
      2. 5-Tier Strategy Classification (`STRUCTURAL_CANDIDATE_OOS_CONFIRMED`,
         `STRUCTURAL_CANDIDATE`, `EXPLORATORY_GRID_RANGE`, `EXPLORATORY_DATA_MINED`,
         `DEPRECATED_FAILED_OOS`) with **hard-locked `overfit_risk_warning = True`**
         on `EXPLORATORY_GRID_RANGE` and permanent **hard-locked `overfit_risk_warning = True`
         + `data_snooping_warning = True`** on `EXPLORATORY_DATA_MINED`, plus automatic
         `league_concentration_warning`.
      3. Dynamic `CALENDAR_COVERAGE_CAVEAT` banner whenever Friday (`4`) or
         Saturday (`5`) WIB is unobserved (or observed WIB weekdays < 7); automatically
         clears (`False`) on full 7/7-day WIB datasets.
      4. Revised `BALANCED_MARKET_EFFICIENCY_WARNING` (regime duality: flat vig vs
         vig compression; no blind Fade), `NORMAL_DAY_GIVING_AWAY_WARNING` (7-day
         OOS confirmed), and `EQUAL_SYM_LOW_EDGE_WARNING` (Poin 4 symmetric-drop filter).
      5. WIB (`UTC+7`, 0-gap) `day_type` filtering (`all` / `weekend` / `normal_day`),
         optional `day_type_comparison`, and optional `include_fine_and_symmetry`
         (Poin 3 fine-grained `0.02`/`0.03`/`pct`/`novig` + `0.01` grid and
         Poin 4 `drop_vs_rise` symmetry & Mantel-Haenszel confounder controls).
    """
    if score_source not in VALID_SCORE_SOURCES:
        raise ValueError(
            f"score_source must be one of {VALID_SCORE_SOURCES}, got {score_source!r}"
        )
    if day_type not in VALID_DAY_TYPES:
        raise ValueError(
            f"day_type must be one of {VALID_DAY_TYPES}, got {day_type!r}"
        )

    enriched = [_enrich_record_with_day_type(m) for m in matches]

    ext_all_in_input = sum(1 for m in enriched if m.get("score_source") == "external_api")
    total_external_api_count = (
        total_external_api_override
        if total_external_api_override is not None
        else (ext_all_in_input if score_source != "1xbet_fallback" else None)
    )

    if score_source == "all":
        source_filtered = enriched
    else:
        source_filtered = [m for m in enriched if m.get("score_source") == score_source]

    calendar_coverage = evaluate_calendar_coverage_guardrail(source_filtered)

    if day_type == "all":
        filtered = source_filtered
    else:
        filtered = [m for m in source_filtered if m.get("day_type") == day_type]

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

    if calendar_coverage["calendar_coverage_caveat_banner"]:
        warnings.append(calendar_coverage["calendar_coverage_caveat_banner"])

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
    warnings.append(EQUAL_SYM_LOW_EDGE_WARNING)

    normal_day_present = day_type == DAY_TYPE_NORMAL_DAY or (
        day_type == "all" and calendar_coverage["day_type_counts"][DAY_TYPE_NORMAL_DAY] > 0
    )
    if normal_day_present:
        warnings.append(NORMAL_DAY_GIVING_AWAY_WARNING)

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
        pre_5h_label: Optional[str] = None,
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
                transition_label,
                strategy="follow_any_drop",
                pre_5h_balance_label=pre_5h_label,
            ),
        }
        if include_trajectories:
            out["trajectories"] = _evaluate_trajectories_3pt(
                sub, total_external_api_count, use_m50_score
            )
        return out

    p3_pre_5h = {
        lbl: _eval_bal_bucket(
            [r for r in comparable if r.get("pre_5h_main_balance_label") == lbl],
            pre_5h_label=lbl,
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

    # Point 4: Additional Signal Factors (Home/Away + Fade, Main Line Shift, 4-Tier Strategy Registry)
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
                nd_warn = evaluate_normal_day_giving_away_guardrail(
                    day_type=day_type if day_type != "all" else None,
                    movement_group=grp,
                    dropped_side=side,
                    direction="FOLLOW",
                )
                out[f"{grp}_{side}"] = {
                    "follow": flw,
                    "fade": fad,
                    "fade_eff_win_rate_pct": fad["effective_win_rate_pct"],
                    "fade_roi_pct": fad["roi_yield_pct"],
                    "normal_day_giving_away_warning": nd_warn,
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

    registry = _build_four_tier_strategy_registry(
        comparable=comparable,
        non_comparable=non_comparable,
        total_external_api_count=total_external_api_count,
        use_m50_score=use_m50_score,
        calendar_coverage_caveat=calendar_coverage["calendar_coverage_caveat"],
        day_type_scope=day_type,
    )

    report: Dict[str, Any] = {
        "mode": "trajectory",
        "score_source": score_source,
        "day_type": day_type,
        "use_m50_score": use_m50_score,
        "n_all_3pt": len(filtered),
        "n_comparable_3pt": len(comparable),
        "n_comparable_on_L5h": len(comparable_l5h),
        "n_non_comparable_extreme_shift": len(non_comparable),
        "total_external_api_count": total_external_api_count,
        "day_type_counts": calendar_coverage["day_type_counts"],
        "calendar_coverage": calendar_coverage,
        "calendar_coverage_caveat": calendar_coverage["calendar_coverage_caveat"],
        "calendar_coverage_caveat_banner": calendar_coverage["calendar_coverage_caveat_banner"],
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
        "equal_sym_low_edge_warning": EQUAL_SYM_LOW_EDGE_WARNING,
        "normal_day_giving_away_warning": NORMAL_DAY_GIVING_AWAY_WARNING if normal_day_present else None,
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
            "structural_oos_confirmed_candidates": registry["structural_oos_confirmed_candidates"],
            "structural_candidates": registry["structural_candidates"],
            "exploratory_grid_candidates": registry["exploratory_grid_candidates"],
            "exploratory_data_mined_candidates": registry["exploratory_data_mined_candidates"],
            "deprecated_failed_oos_candidates": registry["deprecated_failed_oos_candidates"],
            "deprecated_v1_8_candidates": registry["deprecated_v1_8_candidates"],
            "deprecated_v2_23_candidates": registry["deprecated_v2_23_candidates"],
            "master_v3_25_strategies": registry["master_v3_25_strategies"],
            "legacy_10_strategy_scorecard": registry["legacy_10_strategy_scorecard"],
            "legacy_v2_33_strategy_scorecard": registry["legacy_v2_33_strategy_scorecard"],
            "master_v3_by_scope": registry["master_v3_by_scope"],
            "v2_by_scope": registry["v2_by_scope"],
            "strategy_ranking_by_scope": registry["by_scope"],
        },
    }

    if include_fine_and_symmetry:
        report["fine_grained_drops"] = analyze_fine_grained_drops(
            matches=enriched,
            score_source=score_source,
            day_type=day_type,
            include_day_type_scopes=(day_type == "all"),
            use_m50_score=use_m50_score,
            total_external_api_override=total_external_api_count,
        )
        report["drop_vs_rise_symmetry"] = analyze_drop_vs_rise_symmetry(
            matches=enriched,
            score_source=score_source,
            day_type=day_type,
            include_day_type_scopes=(day_type == "all"),
            use_m50_score=use_m50_score,
            total_external_api_override=total_external_api_count,
        )

    if include_day_type_comparison:
        report["day_type_comparison"] = compare_day_types_trajectories(
            matches=enriched,
            score_source=score_source,
            min_n_non_push=min_n_non_push,
            use_m50_score=use_m50_score,
            total_external_api_override=total_external_api_count,
            include_fine_and_symmetry=include_fine_and_symmetry,
        )

    return report


def _wib_calendar_bucket_key(rec: Mapping[str, Any]) -> Optional[str]:
    """Build chronological WIB calendar audit bucket key (splitting Mon/Fri at 12:00 WIB)."""
    date_str = rec.get("kickoff_date_wib")
    wd = rec.get("weekday_wib_num")
    dt = rec.get("day_type")
    if not date_str or wd is None or dt not in (DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
        return None
    wd_int = int(wd)
    short = WIB_WEEKDAY_NAMES_SHORT[wd_int]
    if wd_int == 0:
        suffix = "AM_weekend" if dt == DAY_TYPE_WEEKEND else "PM_normal"
    elif wd_int == 4:
        suffix = "AM_normal" if dt == DAY_TYPE_NORMAL_DAY else "PM_weekend"
    else:
        suffix = "weekend" if dt == DAY_TYPE_WEEKEND else "normal"
    return f"{date_str}_{short}_{suffix}"


def compare_day_types_trajectories(
    matches: Sequence[Mapping[str, Any]],
    score_source: str = "external_api",
    min_n_non_push: Optional[int] = None,
    use_m50_score: bool = False,
    total_external_api_override: Optional[int] = None,
    include_fine_and_symmetry: bool = False,
) -> Dict[str, Any]:
    """
    Execute stratified `overall` vs `weekend` vs `normal_day` (WIB `UTC+7`)
    trajectory comparison with Simpson's Paradox confounder controls
    (`full_complete`, `prematch_only`, `events_count >= 200`, Kitagawa
    decomposition, and Mantel-Haenszel stratified test), per-calendar-day WIB
    audit, True OOS vs In-Sample split audit, 5-tier QA strategy ranking
    (25 Master v3 + 33 v2 scorecard + 8 legacy v1 deprecated), and optional
    fine-grained drop + `drop_vs_rise` symmetry analytics.

    100% safe when `matches` is empty (`N = 0`) or either `weekend` or
    `normal_day` subset is empty.
    """
    if score_source not in VALID_SCORE_SOURCES:
        raise ValueError(
            f"score_source must be one of {VALID_SCORE_SOURCES}, got {score_source!r}"
        )

    enriched = [_enrich_record_with_day_type(m) for m in matches]
    ext_all_in_input = sum(1 for m in enriched if m.get("score_source") == "external_api")
    total_external_api_count = (
        total_external_api_override
        if total_external_api_override is not None
        else (ext_all_in_input if score_source != "1xbet_fallback" else None)
    )

    if score_source == "all":
        source_filtered = enriched
    else:
        source_filtered = [m for m in enriched if m.get("score_source") == score_source]

    calendar_coverage = evaluate_calendar_coverage_guardrail(source_filtered)

    overall_report = analyze_prematch_trajectories(
        matches=source_filtered,
        score_source=score_source,
        min_n_non_push=min_n_non_push,
        use_m50_score=use_m50_score,
        total_external_api_override=total_external_api_count,
        day_type="all",
        include_day_type_comparison=False,
    )
    weekend_report = analyze_prematch_trajectories(
        matches=source_filtered,
        score_source=score_source,
        min_n_non_push=min_n_non_push,
        use_m50_score=use_m50_score,
        total_external_api_override=total_external_api_count,
        day_type=DAY_TYPE_WEEKEND,
        include_day_type_comparison=False,
    )
    normal_day_report = analyze_prematch_trajectories(
        matches=source_filtered,
        score_source=score_source,
        min_n_non_push=min_n_non_push,
        use_m50_score=use_m50_score,
        total_external_api_override=total_external_api_count,
        day_type=DAY_TYPE_NORMAL_DAY,
        include_day_type_comparison=False,
    )

    comparable_all = [
        m
        for m in source_filtered
        if (m.get("is_comparable_3pt", m.get("is_comparable_apple_to_apple")))
        and m.get("ref_handicap_line") is not None
    ]

    # Population cross-tab (`day_type` x `dataset_completeness` x `sample_split`)
    population_cross_tab: Dict[str, Dict[str, int]] = {}
    for dt in (DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
        for dc in (DATASET_COMPLETENESS_FULL, DATASET_COMPLETENESS_PREMATCH_ONLY):
            for split_lbl, oos_val in (("in_sample_prev", False), ("out_of_sample_new", True)):
                cell = [
                    r
                    for r in source_filtered
                    if r.get("day_type") == dt
                    and r.get("dataset_completeness") == dc
                    and r.get("is_oos_new") is oos_val
                ]
                cell_comp = [
                    r
                    for r in cell
                    if (r.get("is_comparable_3pt", r.get("is_comparable_apple_to_apple")))
                    and r.get("ref_handicap_line") is not None
                ]
                cell_ev200 = [
                    r
                    for r in cell
                    if r.get("events_count") is not None
                    and int(r["events_count"]) >= MIN_EVENTS_LIQUIDITY_THRESHOLD
                ]
                population_cross_tab[f"{dt}__{dc}__{split_lbl}"] = {
                    "n_all": len(cell),
                    "n_comp": len(cell_comp),
                    "n_ev_ge_200": len(cell_ev200),
                }

    # Direct `normal_day - weekend` statistical comparisons across perspectives & Home/Away
    nd_vs_wk_perspectives: Dict[str, Dict[str, Any]] = {}
    for p_key in ("cumulative_5h_10m", "segment1_5h_1h_at_10m_odds", "segment2_1h_10m"):
        nd_p = normal_day_report["point1_perspectives"][p_key]
        wk_p = weekend_report["point1_perspectives"][p_key]
        nd_vs_wk_perspectives[p_key] = {
            grp: _compare_metric_dicts(nd_p[grp], wk_p[grp])
            for grp in (
                "giving_drop",
                "receiving_drop",
                "giving_drop_fade",
                "receiving_drop_fade",
                "giving_drop_home",
                "giving_drop_away",
                "receiving_drop_home",
                "receiving_drop_away",
                "dnb_drop",
                "both_drop_novig_up",
                "unchanged_as_favorite",
                "unchanged_as_underdog",
            )
        }

    # In-Sample vs True OOS validation slices (when `is_oos_new` is present)
    is_comp = [r for r in comparable_all if r.get("is_oos_new") is False]
    oos_comp = [r for r in comparable_all if r.get("is_oos_new") is True]
    oos_wk_comp = [r for r in oos_comp if r.get("day_type") == DAY_TYPE_WEEKEND]
    oos_nd_comp = [r for r in oos_comp if r.get("day_type") == DAY_TYPE_NORMAL_DAY]

    def _split_perspectives(sub: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        return {
            "n_comparable": len(sub),
            "cumulative_5h_10m": _evaluate_segment_perspective(
                sub, "5h_10m", "10m", total_external_api_count, use_m50_score
            ),
            "segment1_5h_1h_at_10m_odds": _evaluate_segment_perspective(
                sub, "5h_1h", "10m", total_external_api_count, use_m50_score
            ),
            "segment2_1h_10m": _evaluate_segment_perspective(
                sub, "1h_10m", "10m", total_external_api_count, use_m50_score
            ),
        }

    oos_validation = {
        "has_oos_split": bool(is_comp or oos_comp),
        "in_sample_prev": _split_perspectives(is_comp),
        "true_oos": _split_perspectives(oos_comp),
        "oos_weekend": _split_perspectives(oos_wk_comp),
        "oos_normal_day": _split_perspectives(oos_nd_comp),
        "legacy_10_strategy_scorecard": overall_report["point4_additional_signal_factors"][
            "legacy_10_strategy_scorecard"
        ],
    }

    # Confounder Controls (Part C): 7 Strata Comparisons
    def _has_ev_ge_200(r: Mapping[str, Any]) -> bool:
        return (
            r.get("events_count") is not None
            and int(r["events_count"]) >= MIN_EVENTS_LIQUIDITY_THRESHOLD
        )

    def _has_ev_lt_200(r: Mapping[str, Any]) -> bool:
        return (
            r.get("events_count") is not None
            and int(r["events_count"]) < MIN_EVENTS_LIQUIDITY_THRESHOLD
        )

    strata_predicates: Dict[str, Callable[[Mapping[str, Any]], bool]] = {
        "full_complete_only": lambda r: r.get("dataset_completeness") == DATASET_COMPLETENESS_FULL,
        "prematch_only": lambda r: r.get("dataset_completeness") == DATASET_COMPLETENESS_PREMATCH_ONLY,
        "events_ge_200": _has_ev_ge_200,
        "events_lt_200": _has_ev_lt_200,
        "full_complete_and_ev_ge_200": lambda r: (
            r.get("dataset_completeness") == DATASET_COMPLETENESS_FULL and _has_ev_ge_200(r)
        ),
        "pre5h_skewed_only": lambda r: r.get("pre_5h_main_balance_label") == "skewed",
        "pre5h_balanced_only": lambda r: r.get("pre_5h_main_balance_label") == "balanced",
    }

    strata_comparisons: Dict[str, Any] = {}
    for st_name, st_pred in strata_predicates.items():
        st_all = [r for r in source_filtered if st_pred(r)]
        st_wk_all = [r for r in st_all if r.get("day_type") == DAY_TYPE_WEEKEND]
        st_nd_all = [r for r in st_all if r.get("day_type") == DAY_TYPE_NORMAL_DAY]
        st_wk_comp = [
            r
            for r in st_wk_all
            if (r.get("is_comparable_3pt", r.get("is_comparable_apple_to_apple")))
            and r.get("ref_handicap_line") is not None
        ]
        st_nd_comp = [
            r
            for r in st_nd_all
            if (r.get("is_comparable_3pt", r.get("is_comparable_apple_to_apple")))
            and r.get("ref_handicap_line") is not None
        ]
        wk_cum = _evaluate_segment_perspective(
            st_wk_comp, "5h_10m", "10m", total_external_api_count, use_m50_score
        )
        nd_cum = _evaluate_segment_perspective(
            st_nd_comp, "5h_10m", "10m", total_external_api_count, use_m50_score
        )
        wk_s2 = _evaluate_segment_perspective(
            st_wk_comp, "1h_10m", "10m", total_external_api_count, use_m50_score
        )
        nd_s2 = _evaluate_segment_perspective(
            st_nd_comp, "1h_10m", "10m", total_external_api_count, use_m50_score
        )
        strata_comparisons[st_name] = {
            "stratum": st_name,
            "n_all_total": len(st_all),
            "n_all_weekend": len(st_wk_all),
            "n_all_normal_day": len(st_nd_all),
            "n_comp_weekend": len(st_wk_comp),
            "n_comp_normal_day": len(st_nd_comp),
            DAY_TYPE_WEEKEND: {
                "n_all": len(st_wk_all),
                "n_comparable": len(st_wk_comp),
                "cumulative_5h_10m": wk_cum,
                "segment2_1h_10m": wk_s2,
            },
            DAY_TYPE_NORMAL_DAY: {
                "n_all": len(st_nd_all),
                "n_comparable": len(st_nd_comp),
                "cumulative_5h_10m": nd_cum,
                "segment2_1h_10m": nd_s2,
            },
            "diff_normal_minus_weekend": {
                "cum_giving_drop": _compare_metric_dicts(
                    nd_cum["giving_drop"], wk_cum["giving_drop"]
                ),
                "cum_receiving_drop": _compare_metric_dicts(
                    nd_cum["receiving_drop"], wk_cum["receiving_drop"]
                ),
                "seg2_giving_drop": _compare_metric_dicts(
                    nd_s2["giving_drop"], wk_s2["giving_drop"]
                ),
                "seg2_receiving_drop": _compare_metric_dicts(
                    nd_s2["receiving_drop"], wk_s2["receiving_drop"]
                ),
                "cum_giving_away": _compare_metric_dicts(
                    nd_cum["giving_drop_away"], wk_cum["giving_drop_away"]
                ),
            },
        }

    # Within-daytype completeness effect (`full_complete` vs `prematch_only`)
    res_cum = _resolve_dropped_or_novig_side
    res_s1 = _make_segment_side_resolver("5h_1h")
    res_s2 = _make_segment_side_resolver("1h_10m")

    def _is_active_late(r: Mapping[str, Any]) -> bool:
        return r.get("trajectory_pattern") in ("monotonic_drop", "late_lineup_drop")

    within_daytype_completeness: Dict[str, Any] = {}
    for dt in (DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
        dt_fc = [
            r
            for r in comparable_all
            if r.get("day_type") == dt
            and r.get("dataset_completeness") == DATASET_COMPLETENESS_FULL
        ]
        dt_po = [
            r
            for r in comparable_all
            if r.get("day_type") == dt
            and r.get("dataset_completeness") == DATASET_COMPLETENESS_PREMATCH_ONLY
        ]
        fc_cum = _evaluate_segment_perspective(
            dt_fc, "5h_10m", "10m", total_external_api_count, use_m50_score
        )
        po_cum = _evaluate_segment_perspective(
            dt_po, "5h_10m", "10m", total_external_api_count, use_m50_score
        )
        fc_s2 = _evaluate_segment_perspective(
            dt_fc, "1h_10m", "10m", total_external_api_count, use_m50_score
        )
        po_s2 = _evaluate_segment_perspective(
            dt_po, "1h_10m", "10m", total_external_api_count, use_m50_score
        )
        fc_traj = _evaluate_trajectories_3pt(dt_fc, total_external_api_count, use_m50_score)
        po_traj = _evaluate_trajectories_3pt(dt_po, total_external_api_count, use_m50_score)
        within_daytype_completeness[dt] = {
            "n_comp_full_complete": len(dt_fc),
            "n_comp_prematch_only": len(dt_po),
            "cum_giving_drop": {
                "full_complete": fc_cum["giving_drop"],
                "prematch_only": po_cum["giving_drop"],
                "diff_fc_minus_po": _compare_metric_dicts(fc_cum["giving_drop"], po_cum["giving_drop"]),
            },
            "cum_receiving_drop": {
                "full_complete": fc_cum["receiving_drop"],
                "prematch_only": po_cum["receiving_drop"],
                "diff_fc_minus_po": _compare_metric_dicts(fc_cum["receiving_drop"], po_cum["receiving_drop"]),
            },
            "seg2_giving_drop": {
                "full_complete": fc_s2["giving_drop"],
                "prematch_only": po_s2["giving_drop"],
                "diff_fc_minus_po": _compare_metric_dicts(fc_s2["giving_drop"], po_s2["giving_drop"]),
            },
            "seg2_receiving_drop": {
                "full_complete": fc_s2["receiving_drop"],
                "prematch_only": po_s2["receiving_drop"],
                "diff_fc_minus_po": _compare_metric_dicts(fc_s2["receiving_drop"], po_s2["receiving_drop"]),
            },
            "traj_giving_active_late": {
                "full_complete": fc_traj["giving_drop"]["active_late"]["follow"],
                "prematch_only": po_traj["giving_drop"]["active_late"]["follow"],
                "diff_fc_minus_po": _compare_metric_dicts(
                    fc_traj["giving_drop"]["active_late"]["follow"],
                    po_traj["giving_drop"]["active_late"]["follow"],
                ),
            },
            "traj_giving_early_drop_hold": {
                "full_complete": fc_traj["giving_drop"]["early_drop_hold"]["follow"],
                "prematch_only": po_traj["giving_drop"]["early_drop_hold"]["follow"],
                "diff_fc_minus_po": _compare_metric_dicts(
                    fc_traj["giving_drop"]["early_drop_hold"]["follow"],
                    po_traj["giving_drop"]["early_drop_hold"]["follow"],
                ),
            },
            "traj_receiving_late_lineup": {
                "full_complete": fc_traj["receiving_drop"]["late_lineup_drop"]["follow"],
                "prematch_only": po_traj["receiving_drop"]["late_lineup_drop"]["follow"],
                "diff_fc_minus_po": _compare_metric_dicts(
                    fc_traj["receiving_drop"]["late_lineup_drop"]["follow"],
                    po_traj["receiving_drop"]["late_lineup_drop"]["follow"],
                ),
            },
        }

    # Exact Kitagawa Decomposition + Mantel-Haenszel Stratified Test (15 targets x 2 stratifiers)
    kitagawa_targets: Dict[
        str, Tuple[Callable[[Mapping[str, Any]], bool], SideResolver, str, bool]
    ] = {
        "cum_giving_drop": (lambda r: r.get("movement_group") == "giving_drop", res_cum, "5h_10m", False),
        "cum_receiving_drop": (lambda r: r.get("movement_group") == "receiving_drop", res_cum, "5h_10m", False),
        "seg1_giving_drop": (lambda r: r.get("movement_group_5h_1h") == "giving_drop", res_s1, "5h_1h", False),
        "seg1_receiving_drop": (lambda r: r.get("movement_group_5h_1h") == "receiving_drop", res_s1, "5h_1h", False),
        "seg2_giving_drop": (lambda r: r.get("movement_group_1h_10m") == "giving_drop", res_s2, "1h_10m", False),
        "seg2_receiving_drop": (lambda r: r.get("movement_group_1h_10m") == "receiving_drop", res_s2, "1h_10m", False),
        "cum_giving_active_late": (lambda r: r.get("movement_group") == "giving_drop" and _is_active_late(r), res_cum, "5h_10m", False),
        "cum_giving_late_lineup": (lambda r: r.get("movement_group") == "giving_drop" and r.get("trajectory_pattern") == "late_lineup_drop", res_cum, "5h_10m", False),
        "cum_giving_monotonic": (lambda r: r.get("movement_group") == "giving_drop" and r.get("trajectory_pattern") == "monotonic_drop", res_cum, "5h_10m", False),
        "cum_giving_early_hold_fade": (lambda r: r.get("movement_group") == "giving_drop" and r.get("trajectory_pattern") == "early_drop_hold", res_cum, "5h_10m", True),
        "cum_giving_away": (lambda r: r.get("movement_group") == "giving_drop" and r.get("dropped_side") == "away", res_cum, "5h_10m", False),
        "seg2_giving_away": (lambda r: r.get("movement_group_1h_10m") == "giving_drop" and r.get("dropped_side_1h_10m") == "away", res_s2, "1h_10m", False),
        "seg2_receiving_away_fade": (lambda r: r.get("movement_group_1h_10m") == "receiving_drop" and r.get("dropped_side_1h_10m") == "away", res_s2, "1h_10m", True),
        "cum_unchanged_fav": (lambda r: r.get("movement_group") == "unchanged", _resolve_favorite_side, "5h_10m", False),
        "cum_unchanged_dog": (lambda r: r.get("movement_group") == "unchanged", _resolve_underdog_side, "5h_10m", False),
    }

    def _run_kitagawa_suite(
        stratum_extractor: Callable[[Mapping[str, Any]], Optional[str]],
        stratum_order: Sequence[str],
    ) -> Dict[str, Any]:
        suite_out: Dict[str, Any] = {}
        for m_name, (pred, resolver, seg, fade) in kitagawa_targets.items():
            sub = [r for r in comparable_all if pred(r)]
            nd_raw = evaluate_records(
                [r for r in sub if r.get("day_type") == DAY_TYPE_NORMAL_DAY],
                resolver,
                total_external_api_count,
                use_m50_score,
                segment=seg,
                fade=fade,
            )
            wk_raw = evaluate_records(
                [r for r in sub if r.get("day_type") == DAY_TYPE_WEEKEND],
                resolver,
                total_external_api_count,
                use_m50_score,
                segment=seg,
                fade=fade,
            )
            strata_pairs: List[Tuple[str, Dict[str, Any], Dict[str, Any]]] = []
            for st_lbl in stratum_order:
                m_nd = evaluate_records(
                    [
                        r
                        for r in sub
                        if r.get("day_type") == DAY_TYPE_NORMAL_DAY
                        and stratum_extractor(r) == st_lbl
                    ],
                    resolver,
                    total_external_api_count,
                    use_m50_score,
                    segment=seg,
                    fade=fade,
                )
                m_wk = evaluate_records(
                    [
                        r
                        for r in sub
                        if r.get("day_type") == DAY_TYPE_WEEKEND
                        and stratum_extractor(r) == st_lbl
                    ],
                    resolver,
                    total_external_api_count,
                    use_m50_score,
                    segment=seg,
                    fade=fade,
                )
                strata_pairs.append((st_lbl, m_nd, m_wk))
            suite_out[m_name] = compute_kitagawa_and_mantel_haenszel(
                strata_pairs, raw_normal_day=nd_raw, raw_weekend=wk_raw
            )
        return suite_out

    kitagawa_by_completeness = _run_kitagawa_suite(
        lambda r: str(r.get("dataset_completeness")) if r.get("dataset_completeness") is not None else None,
        (DATASET_COMPLETENESS_FULL, DATASET_COMPLETENESS_PREMATCH_ONLY),
    )
    kitagawa_by_events_200 = _run_kitagawa_suite(
        lambda r: (
            "events_ge_200"
            if (r.get("events_count") is not None and int(r["events_count"]) >= MIN_EVENTS_LIQUIDITY_THRESHOLD)
            else ("events_lt_200" if r.get("events_count") is not None else None)
        ),
        ("events_ge_200", "events_lt_200"),
    )

    # Per-Calendar-Day WIB Audit
    day_buckets_all: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for rec in source_filtered:
        bkey = _wib_calendar_bucket_key(rec)
        if bkey is not None:
            day_buckets_all[bkey].append(rec)

    per_calendar_day_audit: Dict[str, Any] = {}
    for bkey in sorted(day_buckets_all.keys()):
        b_all = day_buckets_all[bkey]
        b_comp = [
            r
            for r in b_all
            if (r.get("is_comparable_3pt", r.get("is_comparable_apple_to_apple")))
            and r.get("ref_handicap_line") is not None
        ]
        per_calendar_day_audit[bkey] = {
            "n_all": len(b_all),
            "n_comp": len(b_comp),
            "cum_giving": evaluate_records(
                [r for r in b_comp if r.get("movement_group") == "giving_drop"],
                res_cum,
                total_external_api_count,
                use_m50_score,
            ),
            "cum_receiving": evaluate_records(
                [r for r in b_comp if r.get("movement_group") == "receiving_drop"],
                res_cum,
                total_external_api_count,
                use_m50_score,
            ),
            "seg2_giving": evaluate_records(
                [r for r in b_comp if r.get("movement_group_1h_10m") == "giving_drop"],
                res_s2,
                total_external_api_count,
                use_m50_score,
                segment="1h_10m",
            ),
            "seg2_receiving": evaluate_records(
                [r for r in b_comp if r.get("movement_group_1h_10m") == "receiving_drop"],
                res_s2,
                total_external_api_count,
                use_m50_score,
                segment="1h_10m",
            ),
            "cum_giving_active_late": evaluate_records(
                [
                    r
                    for r in b_comp
                    if r.get("movement_group") == "giving_drop" and _is_active_late(r)
                ],
                res_cum,
                total_external_api_count,
                use_m50_score,
            ),
            "seg2_receiving_away_fade": evaluate_records(
                [
                    r
                    for r in b_comp
                    if r.get("movement_group_1h_10m") == "receiving_drop"
                    and r.get("dropped_side_1h_10m") == "away"
                ],
                res_s2,
                total_external_api_count,
                use_m50_score,
                segment="1h_10m",
                fade=True,
            ),
        }

    p4_ovr = overall_report["point4_additional_signal_factors"]
    result: Dict[str, Any] = {
        "mode": "trajectory_day_type_comparison",
        "score_source": score_source,
        "use_m50_score": use_m50_score,
        "total_external_api_count": total_external_api_count,
        "n_all_overall": overall_report["n_all_3pt"],
        "n_comparable_overall": overall_report["n_comparable_3pt"],
        "n_all_weekend": weekend_report["n_all_3pt"],
        "n_comparable_weekend": weekend_report["n_comparable_3pt"],
        "n_all_normal_day": normal_day_report["n_all_3pt"],
        "n_comparable_normal_day": normal_day_report["n_comparable_3pt"],
        "population_cross_tab": population_cross_tab,
        "calendar_coverage": calendar_coverage,
        "calendar_coverage_caveat": calendar_coverage["calendar_coverage_caveat"],
        "calendar_coverage_caveat_banner": calendar_coverage["calendar_coverage_caveat_banner"],
        "m50_truncation_bias_warning": overall_report["m50_truncation_bias_warning"],
        "low_sample_warning_badge": overall_report["low_sample_warning_badge"],
        "overfit_risk_warning": overall_report["overfit_risk_warning"],
        "overfit_risk_warning_badge": overall_report["overfit_risk_warning_badge"],
        "balanced_market_efficiency_warning": BALANCED_MARKET_EFFICIENCY_WARNING,
        "equal_sym_low_edge_warning": EQUAL_SYM_LOW_EDGE_WARNING,
        "normal_day_giving_away_warning": NORMAL_DAY_GIVING_AWAY_WARNING,
        "warnings": overall_report["warnings"],
        "overall": overall_report,
        DAY_TYPE_WEEKEND: weekend_report,
        DAY_TYPE_NORMAL_DAY: normal_day_report,
        "normal_day_minus_weekend_perspectives": nd_vs_wk_perspectives,
        "oos_validation": oos_validation,
        "confounder_control": {
            "strata_comparisons": strata_comparisons,
            "within_daytype_completeness_effect": within_daytype_completeness,
            "kitagawa_decomposition_by_completeness": kitagawa_by_completeness,
            "kitagawa_decomposition_by_events_200": kitagawa_by_events_200,
            "per_calendar_day_audit": per_calendar_day_audit,
        },
        "strategy_ranking": {
            "structural_oos_confirmed_candidates": p4_ovr["structural_oos_confirmed_candidates"],
            "structural_candidates": p4_ovr["structural_candidates"],
            "exploratory_grid_candidates": p4_ovr["exploratory_grid_candidates"],
            "exploratory_data_mined_candidates": p4_ovr["exploratory_data_mined_candidates"],
            "deprecated_failed_oos_candidates": p4_ovr["deprecated_failed_oos_candidates"],
            "deprecated_v1_8_candidates": p4_ovr["deprecated_v1_8_candidates"],
            "deprecated_v2_23_candidates": p4_ovr["deprecated_v2_23_candidates"],
            "master_v3_25_strategies": p4_ovr["master_v3_25_strategies"],
            "legacy_v2_33_strategy_scorecard": p4_ovr["legacy_v2_33_strategy_scorecard"],
            "master_v3_by_scope": p4_ovr["master_v3_by_scope"],
            "v2_by_scope": p4_ovr["v2_by_scope"],
            "by_scope": p4_ovr["strategy_ranking_by_scope"],
        },
    }

    if include_fine_and_symmetry:
        result["fine_grained_drops"] = analyze_fine_grained_drops(
            matches=source_filtered,
            score_source=score_source,
            day_type="all",
            include_day_type_scopes=True,
            use_m50_score=use_m50_score,
            total_external_api_override=total_external_api_count,
        )
        result["drop_vs_rise_symmetry"] = analyze_drop_vs_rise_symmetry(
            matches=source_filtered,
            score_source=score_source,
            day_type="all",
            include_day_type_scopes=True,
            use_m50_score=use_m50_score,
            total_external_api_override=total_external_api_count,
        )

    return result


# =============================================================================
# Poin 3 (Fine-Grained Drops) & Poin 4 (drop_vs_rise Symmetry & MH Controls)
# =============================================================================


def _scan_fine_grid_001_for_subset(
    subset: Sequence[Mapping[str, Any]],
    value_extractor: Callable[[Mapping[str, Any]], Optional[float]],
    side_resolver: SideResolver,
    segment: str,
    fade: bool,
    min_n_thresholds: Sequence[int],
    total_external_api_count: Optional[int],
    use_m50_score: bool,
    grid: Sequence[float] = FINE_DELTA_ODDS_GRID_001,
) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """
    Fast, exact 0.01-resolution inclusive interval `[lo, hi]` scan separating
    `narrow_002_008` (`width in [0.02, 0.08]`) vs `unrestricted` (`width >= 0.02`)
    across `min_n_thresholds` (default `(15, 20, 30)`). All outputs are hard-locked
    `EXPLORATORY_GRID_RANGE` (`overfit_risk_warning = True`).
    """
    # Pre-extract per-record settlement stats once so 780 windows run in milliseconds
    pre_rows: List[Tuple[float, Mapping[str, Any], int, float, float]] = []
    for rec in subset:
        v = value_extractor(rec)
        if v is None:
            continue
        vf = float(v)
        if not math.isfinite(vf):
            continue
        base_side = side_resolver(rec)
        if base_side not in ("home", "away"):
            continue
        eval_side = _opposite_side(base_side) if fade else base_side
        feats = _extract_side_features(
            rec,
            side=eval_side,
            use_m50_score=use_m50_score,
            segment=segment,
            odds_checkpoint="10m",
        )
        outcome = str(feats["outcome"])
        pnl = float(feats["pnl"])
        if outcome == "win":
            is_dec, ew = 1, 1.0
        elif outcome == "half_win":
            is_dec, ew = 1, 0.5
        elif outcome == "push":
            is_dec, ew = 0, 0.0
        elif outcome == "half_lose":
            is_dec, ew = 1, 0.0
        else:
            is_dec, ew = 1, 0.0
        pre_rows.append((vf, rec, is_dec, ew, pnl))

    pre_rows.sort(key=lambda item: item[0])
    vals = [item[0] for item in pre_rows]
    n_rows = len(pre_rows)

    # Prefix sums for O(1) window evaluation
    pref_dec = [0] * (n_rows + 1)
    pref_ew = [0.0] * (n_rows + 1)
    pref_pnl = [0.0] * (n_rows + 1)
    for idx, (_v, _r, is_dec, ew, pnl) in enumerate(pre_rows):
        pref_dec[idx + 1] = pref_dec[idx] + is_dec
        pref_ew[idx + 1] = pref_ew[idx] + ew
        pref_pnl[idx + 1] = pref_pnl[idx] + pnl

    import bisect

    has_v3_split = any(r.get("is_oos_vs_v2") is not None for r in subset)
    grid_list = [round(float(g), 2) for g in grid]

    # Collect raw candidate summaries per mode
    candidates_narrow: List[Tuple[float, float, float, int, int, int, float, float]] = []
    candidates_unr: List[Tuple[float, float, float, int, int, int, float, float]] = []

    min_any = min(min_n_thresholds) if min_n_thresholds else 15
    for i in range(len(grid_list)):
        lo = grid_list[i]
        left_idx = bisect.bisect_left(vals, lo - EPSILON)
        for j in range(i + 1, len(grid_list)):
            hi = grid_list[j]
            width = round(hi - lo, 2)
            if width < 0.02 - EPSILON:
                continue
            right_idx = bisect.bisect_right(vals, hi + EPSILON)
            n_tot = right_idx - left_idx
            n_dec = pref_dec[right_idx] - pref_dec[left_idx]
            if n_dec < min_any:
                continue
            ew_sum = pref_ew[right_idx] - pref_ew[left_idx]
            pnl_sum = pref_pnl[right_idx] - pref_pnl[left_idx]
            eff_wr = round((ew_sum / float(n_dec)) * 100.0, 2)
            ci_lo, _ci_hi = wilson_ci_95(ew_sum, n_dec)
            lcb = round(ci_lo, 2) if ci_lo is not None else -1.0
            roi = round((pnl_sum / float(n_tot)) * 100.0, 2) if n_tot > 0 else -999.0
            entry = (lcb, eff_wr, roi, n_dec, left_idx, right_idx, lo, hi)
            candidates_unr.append(entry)
            if width <= 0.08 + EPSILON:
                candidates_narrow.append(entry)

    def _materialize(entry: Tuple[float, float, float, int, int, int, float, float]) -> Dict[str, Any]:
        _lcb, _ewr, _roi, _ndec, l_idx, r_idx, lo, hi = entry
        win_recs = [pre_rows[k][1] for k in range(l_idx, r_idx)]
        m_full = evaluate_records(
            win_recs,
            side_resolver=side_resolver,
            total_external_api_count=total_external_api_count,
            use_m50_score=use_m50_score,
            segment=segment,
            odds_checkpoint="10m",
            fade=fade,
        )
        out_item: Dict[str, Any] = {
            "range": [lo, hi],
            "width": round(hi - lo, 2),
            "metrics": m_full,
            "signal_class": SIGNAL_CLASS_EXPLORATORY_GRID,
            "overfit_risk_warning": True,
        }
        if has_v3_split:
            v2_recs = [r for r in win_recs if r.get("is_oos_vs_v2") is False]
            v3_recs = [r for r in win_recs if r.get("is_oos_vs_v2") is True]
            out_item["v2_prev"] = evaluate_records(
                v2_recs,
                side_resolver=side_resolver,
                total_external_api_count=total_external_api_count,
                use_m50_score=use_m50_score,
                segment=segment,
                odds_checkpoint="10m",
                fade=fade,
            )
            out_item["v3_oos"] = evaluate_records(
                v3_recs,
                side_resolver=side_resolver,
                total_external_api_count=total_external_api_count,
                use_m50_score=use_m50_score,
                segment=segment,
                odds_checkpoint="10m",
                fade=fade,
            )
        return out_item

    def _pack_mode(
        cands: Sequence[Tuple[float, float, float, int, int, int, float, float]],
    ) -> Dict[str, Dict[str, Any]]:
        mode_out: Dict[str, Dict[str, Any]] = {}
        for thr in min_n_thresholds:
            eligible = [c for c in cands if c[3] >= thr]
            key = f"n_dec_ge_{thr}"
            if not eligible:
                mode_out[key] = {
                    "best_by_eff_wr": None,
                    "best_by_wilson_lcb": None,
                    "top5_by_wilson_lcb": [],
                }
                continue
            by_lcb = sorted(
                eligible,
                key=lambda c: (-c[0], -c[1], -c[2], -c[3], round(c[7] - c[6], 2), c[6], c[7]),
            )
            by_ewr = sorted(
                eligible,
                key=lambda c: (-c[1], -c[0], -c[2], -c[3], round(c[7] - c[6], 2), c[6], c[7]),
            )
            mode_out[key] = {
                "best_by_eff_wr": _materialize(by_ewr[0]),
                "best_by_wilson_lcb": _materialize(by_lcb[0]),
                "top5_by_wilson_lcb": [_materialize(c) for c in by_lcb[:5]],
            }
        return mode_out

    return {
        "narrow_002_008": _pack_mode(candidates_narrow),
        "unrestricted": _pack_mode(candidates_unr),
    }


def analyze_fine_grained_drops(
    matches: Sequence[Mapping[str, Any]],
    score_source: str = "external_api",
    day_type: str = "all",
    min_n_thresholds: Sequence[int] = (15, 20, 30),
    include_day_type_scopes: bool = True,
    include_fine_grid_001: bool = True,
    use_m50_score: bool = False,
    total_external_api_override: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Execute Poin 3 Fine-Grained Drop Magnitude Analysis (`02_model_matematika.md` §9.2,
    `03_validasi_qa.md` §9.6 Mandat 3):
      - Narrow bin distributions (`step_002` = 0.02, `step_003` = 0.03, `step_005` = 0.05,
        `pct_thin` = 2%, `novig_thin` = 1 pp) across `cum` (`5H->10M`), `seg1` (`5H->1H`),
        and `seg2` (`1H->10M`) for both `giving_drop` and `receiving_drop` (Follow & Fade).
      - Optional 0.01-resolution fine grid-scan (`narrow_002_008` & `unrestricted`) across
        `cum`, `seg1`, `seg2`, `cum_active_late`, and `cum_late_lineup` with hard-locked
        `overfit_risk_warning = True`.
      - 100% safe on `N = 0` and empty subsets.
    """
    if score_source not in VALID_SCORE_SOURCES:
        raise ValueError(
            f"score_source must be one of {VALID_SCORE_SOURCES}, got {score_source!r}"
        )
    if day_type not in VALID_DAY_TYPES:
        raise ValueError(
            f"day_type must be one of {VALID_DAY_TYPES}, got {day_type!r}"
        )

    enriched = [_enrich_record_with_day_type(m) for m in matches]
    ext_all = sum(1 for m in enriched if m.get("score_source") == "external_api")
    total_ext = (
        total_external_api_override
        if total_external_api_override is not None
        else (ext_all if score_source != "1xbet_fallback" else None)
    )
    source_filtered = enriched if score_source == "all" else [m for m in enriched if m.get("score_source") == score_source]
    calendar_coverage = evaluate_calendar_coverage_guardrail(source_filtered)

    comp_all = [
        m
        for m in source_filtered
        if (m.get("is_comparable_3pt", m.get("is_comparable_apple_to_apple")))
        and m.get("ref_handicap_line") is not None
    ]

    if include_day_type_scopes and day_type == "all":
        scopes: Dict[str, List[Mapping[str, Any]]] = {
            "overall": comp_all,
            DAY_TYPE_WEEKEND: [r for r in comp_all if r.get("day_type") == DAY_TYPE_WEEKEND],
            DAY_TYPE_NORMAL_DAY: [r for r in comp_all if r.get("day_type") == DAY_TYPE_NORMAL_DAY],
        }
        if any(r.get("is_oos_vs_v2") is True for r in comp_all):
            scopes["v3_prospective_oos"] = [r for r in comp_all if r.get("is_oos_vs_v2") is True]
    else:
        scope_key = "overall" if day_type == "all" else day_type
        scopes = {
            scope_key: comp_all if day_type == "all" else [r for r in comp_all if r.get("day_type") == day_type]
        }

    persp_specs = (
        ("cum", "5h_10m", "movement_group"),
        ("seg1", "5h_1h", "movement_group_5h_1h"),
        ("seg2", "1h_10m", "movement_group_1h_10m"),
    )

    def _pack_follow_fade_bins(
        sub: Sequence[Mapping[str, Any]],
        bins: Sequence[Tuple[str, float, Optional[float]]],
        extractor: Callable[[Mapping[str, Any]], Optional[float]],
        resolver: SideResolver,
        seg_name: str,
    ) -> List[Dict[str, Any]]:
        flw_bins = compute_drop_bins(
            sub,
            bins=bins,
            total_external_api_count=total_ext,
            use_m50_score=use_m50_score,
            side_resolver=resolver,
            value_extractor=extractor,
            segment=seg_name,
            fade=False,
        )
        fad_bins = compute_drop_bins(
            sub,
            bins=bins,
            total_external_api_count=total_ext,
            use_m50_score=use_m50_score,
            side_resolver=resolver,
            value_extractor=extractor,
            segment=seg_name,
            fade=True,
        )
        return [
            {
                "bin_label": fb["bin_label"],
                "min_exclusive": fb["min_exclusive"],
                "max_inclusive": fb["max_inclusive"],
                "follow": fb,
                "fade": db,
            }
            for fb, db in zip(flw_bins, fad_bins)
        ]

    bins_by_scope: Dict[str, Any] = {}
    for sc_name, sc_recs in scopes.items():
        sc_out: Dict[str, Any] = {}
        for p_short, seg_name, mv_key in persp_specs:
            res = _make_segment_side_resolver(seg_name)
            ex_d = _make_segment_metric_extractor(seg_name, "delta")
            ex_p = _make_segment_metric_extractor(seg_name, "pct")
            ex_n = _make_segment_metric_extractor(seg_name, "novig")
            p_out: Dict[str, Any] = {}
            for grp in ("giving_drop", "receiving_drop"):
                g_recs = [r for r in sc_recs if r.get(mv_key) == grp]
                p_out[grp] = {
                    "step_002": _pack_follow_fade_bins(g_recs, FINE_DELTA_ODDS_BINS_002, ex_d, res, seg_name),
                    "step_003": _pack_follow_fade_bins(g_recs, FINE_DELTA_ODDS_BINS_003, ex_d, res, seg_name),
                    "step_005": _pack_follow_fade_bins(g_recs, FINE_DELTA_ODDS_BINS_005, ex_d, res, seg_name),
                    "pct_thin": _pack_follow_fade_bins(g_recs, FINE_PCT_DROP_BINS, ex_p, res, seg_name),
                    "novig_thin": _pack_follow_fade_bins(g_recs, FINE_NOVIG_PP_BINS, ex_n, res, seg_name),
                }
            sc_out[p_short] = p_out
        bins_by_scope[sc_name] = sc_out

    fine_grid_scan: Dict[str, Any] = {}
    if include_fine_grid_001:
        grid_scopes = [k for k in scopes.keys() if k in ("overall", DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY)]
        grid_persps = (
            ("cum", "5h_10m", "movement_group", None),
            ("seg1", "5h_1h", "movement_group_5h_1h", None),
            ("seg2", "1h_10m", "movement_group_1h_10m", None),
            ("cum_active_late", "5h_10m", "movement_group", lambda r: r.get("trajectory_pattern") in ("monotonic_drop", "late_lineup_drop")),
            ("cum_late_lineup", "5h_10m", "movement_group", lambda r: r.get("trajectory_pattern") == "late_lineup_drop"),
        )
        for sc_name in grid_scopes:
            sc_recs = scopes[sc_name]
            sc_grid: Dict[str, Any] = {}
            for p_lbl, seg_name, mv_key, extra_pred in grid_persps:
                res = _make_segment_side_resolver(seg_name)
                ex_d = _make_segment_metric_extractor(seg_name, "delta")
                p_grid: Dict[str, Any] = {}
                for grp in ("giving_drop", "receiving_drop"):
                    g_recs = [
                        r
                        for r in sc_recs
                        if r.get(mv_key) == grp and (extra_pred is None or extra_pred(r))
                    ]
                    p_grid[grp] = {
                        "follow": _scan_fine_grid_001_for_subset(
                            g_recs, ex_d, res, seg_name, False, min_n_thresholds, total_ext, use_m50_score
                        ),
                        "fade": _scan_fine_grid_001_for_subset(
                            g_recs, ex_d, res, seg_name, True, min_n_thresholds, total_ext, use_m50_score
                        ),
                    }
                sc_grid[p_lbl] = p_grid
            fine_grid_scan[sc_name] = sc_grid

    return {
        "mode": "fine_grained_drops",
        "score_source": score_source,
        "day_type": day_type,
        "n_comparable": len(comp_all),
        "total_external_api_count": total_ext,
        "calendar_coverage": calendar_coverage,
        "calendar_coverage_caveat": calendar_coverage["calendar_coverage_caveat"],
        "overfit_risk_warning": True,
        "overfit_risk_warning_badge": OVERFIT_RISK_WARNING_BADGE,
        "bins_by_scope": bins_by_scope,
        "fine_grid_scan_001_resolution": fine_grid_scan,
    }


def analyze_drop_vs_rise_symmetry(
    matches: Sequence[Mapping[str, Any]],
    score_source: str = "external_api",
    day_type: str = "all",
    include_day_type_scopes: bool = True,
    use_m50_score: bool = False,
    total_external_api_override: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Execute Poin 4 Drop-vs-Rise Symmetry & Asymmetry Analysis
    (`02_model_matematika.md` §9.3, `03_validasi_qa.md` §9.6 Mandat 3 & 4):
      - 3 perspectives (`cum`, `seg1`, `seg2`) × 3 groups (`all_single_drop`,
        `giving_drop`, `receiving_drop`) × 3 epsilon tolerances (`0.010`, `0.005`,
        `0.020`) × `Overall` / `Weekend` / `Normal Day` (+ `v2_prev` & `v3_prospective_oos`
        when split metadata is present).
      - Asymmetry axis bins (`OPP_RISE_BINS`, `ASYMMETRY_DIFF_BINS`, `ASYMMETRY_RATIO_BINS`)
        and within-pattern `delta_drop` bins.
      - Microstructure confounder controls: `by_pre5h_balance`, `by_pre10m_balance`,
        `by_delta_drop_band`, `by_margin_delta_pp` (with `PRE_10M balanced` vs `skewed`
        duality), `by_harmonic_asymmetry_diff`, `by_margin_driven_asymmetry_diff`, and
        stratified Mantel-Haenszel tests controlling `PRE_5H balance`, `PRE_10M balance`,
        and `delta_drop` bands.
      - Emits `EQUAL_SYM_LOW_EDGE_WARNING` on `equal_sym` Follow nodes.
      - 100% safe on `N = 0` and empty subsets.
    """
    if score_source not in VALID_SCORE_SOURCES:
        raise ValueError(
            f"score_source must be one of {VALID_SCORE_SOURCES}, got {score_source!r}"
        )
    if day_type not in VALID_DAY_TYPES:
        raise ValueError(
            f"day_type must be one of {VALID_DAY_TYPES}, got {day_type!r}"
        )

    enriched = [_enrich_record_with_day_type(m) for m in matches]
    ext_all = sum(1 for m in enriched if m.get("score_source") == "external_api")
    total_ext = (
        total_external_api_override
        if total_external_api_override is not None
        else (ext_all if score_source != "1xbet_fallback" else None)
    )
    source_filtered = enriched if score_source == "all" else [m for m in enriched if m.get("score_source") == score_source]
    calendar_coverage = evaluate_calendar_coverage_guardrail(source_filtered)

    comp_all = [
        m
        for m in source_filtered
        if (m.get("is_comparable_3pt", m.get("is_comparable_apple_to_apple")))
        and m.get("ref_handicap_line") is not None
    ]

    if include_day_type_scopes and day_type == "all":
        primary_scopes: Dict[str, List[Mapping[str, Any]]] = {
            "overall": comp_all,
            DAY_TYPE_WEEKEND: [r for r in comp_all if r.get("day_type") == DAY_TYPE_WEEKEND],
            DAY_TYPE_NORMAL_DAY: [r for r in comp_all if r.get("day_type") == DAY_TYPE_NORMAL_DAY],
        }
        pattern_scopes: Dict[str, List[Mapping[str, Any]]] = dict(primary_scopes)
        if any(r.get("is_oos_vs_v2") is not None for r in comp_all):
            pattern_scopes["v2_prev_1337"] = [r for r in comp_all if r.get("is_oos_vs_v2") is False]
            pattern_scopes["v3_prospective_oos"] = [r for r in comp_all if r.get("is_oos_vs_v2") is True]
    else:
        sc_k = "overall" if day_type == "all" else day_type
        scoped = comp_all if day_type == "all" else [r for r in comp_all if r.get("day_type") == day_type]
        primary_scopes = {sc_k: scoped}
        pattern_scopes = {sc_k: scoped}

    persp_specs = (
        ("cum", "5h_10m", "movement_group"),
        ("seg1", "5h_1h", "movement_group_5h_1h"),
        ("seg2", "1h_10m", "movement_group_1h_10m"),
    )
    eps_specs = (
        ("eps010", "drop_rise_pattern_eps010", 0.010),
        ("eps005", "drop_rise_pattern_eps005", 0.005),
        ("eps020", "drop_rise_pattern_eps020", 0.020),
    )

    def _eligible_group_records(
        sc_recs: Sequence[Mapping[str, Any]],
        p_short: str,
        mv_key: str,
        grp: str,
    ) -> List[Mapping[str, Any]]:
        out_recs: List[Mapping[str, Any]] = []
        for r in sc_recs:
            mv = r.get(mv_key)
            if grp == "all_single_drop":
                if mv not in ("giving_drop", "receiving_drop"):
                    continue
            elif mv != grp:
                continue
            dvr = _get_record_dvr(r, p_short)
            if dvr.get("is_eligible_single_side_drop"):
                out_recs.append(r)
        return out_recs

    def _pattern_of(rec: Mapping[str, Any], p_short: str, eps_field: str, eps_val: float) -> Optional[str]:
        dvr = _get_record_dvr(rec, p_short)
        pat = dvr.get(eps_field)
        if pat is None and dvr.get("asymmetry_diff") is not None:
            pat = classify_drop_rise_pattern(dvr.get("asymmetry_diff"), eps=eps_val)
        return pat

    def _eval_pair(
        sub: Sequence[Mapping[str, Any]],
        resolver: SideResolver,
        seg_name: str,
    ) -> Dict[str, Any]:
        return {
            "follow": evaluate_records(
                sub, resolver, total_ext, use_m50_score, segment=seg_name, fade=False
            ),
            "fade": evaluate_records(
                sub, resolver, total_ext, use_m50_score, segment=seg_name, fade=True
            ),
        }

    # 1. Three-Pattern Comparison across Scopes x Perspectives x Groups x 3 Epsilons
    three_patterns_comparison: Dict[str, Any] = {}
    for sc_name, sc_recs in pattern_scopes.items():
        sc_out: Dict[str, Any] = {}
        for p_short, seg_name, mv_key in persp_specs:
            res = _make_segment_side_resolver(seg_name)
            p_out: Dict[str, Any] = {}
            for grp in ("all_single_drop", "giving_drop", "receiving_drop"):
                elig = _eligible_group_records(sc_recs, p_short, mv_key, grp)
                g_out: Dict[str, Any] = {}
                for eps_key, eps_field, eps_val in eps_specs:
                    pat_bundles: Dict[str, Any] = {}
                    for pat in DROP_RISE_PATTERNS:
                        p_recs = [r for r in elig if _pattern_of(r, p_short, eps_field, eps_val) == pat]
                        bundle = _eval_pair(p_recs, res, seg_name)
                        if pat == "equal_sym":
                            bundle["equal_sym_low_edge_warning"] = evaluate_equal_sym_guardrail(
                                "equal_sym", direction="FOLLOW"
                            )
                        pat_bundles[pat] = bundle
                    g_out[eps_key] = {
                        **pat_bundles,
                        "pairwise_ztests_follow": {
                            "drop_gt_rise_vs_equal_sym": _compare_metric_dicts(
                                pat_bundles["drop_gt_rise"]["follow"],
                                pat_bundles["equal_sym"]["follow"],
                            ),
                            "rise_gt_drop_vs_equal_sym": _compare_metric_dicts(
                                pat_bundles["rise_gt_drop"]["follow"],
                                pat_bundles["equal_sym"]["follow"],
                            ),
                            "drop_gt_rise_vs_rise_gt_drop": _compare_metric_dicts(
                                pat_bundles["drop_gt_rise"]["follow"],
                                pat_bundles["rise_gt_drop"]["follow"],
                            ),
                        },
                        "pairwise_ztests_fade": {
                            "drop_gt_rise_vs_equal_sym": _compare_metric_dicts(
                                pat_bundles["drop_gt_rise"]["fade"],
                                pat_bundles["equal_sym"]["fade"],
                            ),
                            "rise_gt_drop_vs_equal_sym": _compare_metric_dicts(
                                pat_bundles["rise_gt_drop"]["fade"],
                                pat_bundles["equal_sym"]["fade"],
                            ),
                            "drop_gt_rise_vs_rise_gt_drop": _compare_metric_dicts(
                                pat_bundles["drop_gt_rise"]["fade"],
                                pat_bundles["rise_gt_drop"]["fade"],
                            ),
                        },
                    }
                p_out[grp] = g_out
            sc_out[p_short] = p_out
        three_patterns_comparison[sc_name] = sc_out

    # 2. Asymmetry Axis Bins & Within-Pattern delta_drop Bins
    within_pat_dd_bins: Tuple[Tuple[str, float, Optional[float]], ...] = (
        ("(0.00, 0.03]", 0.00, 0.03),
        ("(0.03, 0.06]", 0.03, 0.06),
        ("(0.06, 0.09]", 0.06, 0.09),
        ("(0.09, 0.12]", 0.09, 0.12),
        ("(0.12, 0.18]", 0.12, 0.18),
        ("> 0.18", 0.18, None),
    )

    asymmetry_axis_bins: Dict[str, Any] = {}
    within_pattern_delta_drop_bins: Dict[str, Any] = {}
    microstructure_confounder_controls: Dict[str, Any] = {}

    dd_band_specs: Tuple[Tuple[str, Callable[[float], bool]], ...] = (
        ("(0.00, 0.05]", lambda v: 0.0 < v <= 0.05 + EPSILON),
        ("(0.05, 0.10]", lambda v: 0.05 + EPSILON < v <= 0.10 + EPSILON),
        ("(0.10, 0.18]", lambda v: 0.10 + EPSILON < v <= 0.18 + EPSILON),
        ("> 0.18", lambda v: v > 0.18 + EPSILON),
        ("ge_0.08", lambda v: v >= 0.08 - EPSILON),
    )
    dd_mh_strata: Tuple[str, ...] = ("(0.00, 0.05]", "(0.05, 0.10]", "(0.10, 0.18]", "> 0.18")

    for sc_name, sc_recs in primary_scopes.items():
        ax_sc: Dict[str, Any] = {}
        wp_sc: Dict[str, Any] = {}
        mc_sc: Dict[str, Any] = {}

        for p_short, seg_name, mv_key in persp_specs:
            res = _make_segment_side_resolver(seg_name)
            ax_p: Dict[str, Any] = {}
            wp_p: Dict[str, Any] = {}
            mc_p: Dict[str, Any] = {}

            for grp in ("all_single_drop", "giving_drop", "receiving_drop"):
                elig = _eligible_group_records(sc_recs, p_short, mv_key, grp)

                def _ex_dvr_field(field_name: str, seg_k: str = p_short) -> Callable[[Mapping[str, Any]], Optional[float]]:
                    def _fn(r: Mapping[str, Any]) -> Optional[float]:
                        val = _get_record_dvr(r, seg_k).get(field_name)
                        return float(val) if val is not None else None
                    return _fn

                ax_p[grp] = {
                    "delta_opp_rise_bins": compute_interval_bins(
                        elig, OPP_RISE_BINS, _ex_dvr_field("delta_opp_rise"),
                        total_ext, use_m50_score, res, seg_name,
                    ),
                    "asymmetry_diff_bins": compute_interval_bins(
                        elig, ASYMMETRY_DIFF_BINS, _ex_dvr_field("asymmetry_diff"),
                        total_ext, use_m50_score, res, seg_name,
                    ),
                    "asymmetry_ratio_bins": compute_interval_bins(
                        elig, ASYMMETRY_RATIO_BINS, _ex_dvr_field("asymmetry_ratio"),
                        total_ext, use_m50_score, res, seg_name,
                    ),
                }

                if grp in ("giving_drop", "receiving_drop"):
                    wp_p[grp] = {
                        pat: compute_drop_bins(
                            [r for r in elig if _pattern_of(r, p_short, "drop_rise_pattern_eps010", 0.010) == pat],
                            bins=within_pat_dd_bins,
                            total_external_api_count=total_ext,
                            use_m50_score=use_m50_score,
                            side_resolver=res,
                            value_extractor=_ex_dvr_field("delta_drop"),
                            segment=seg_name,
                            fade=False,
                        )
                        for pat in DROP_RISE_PATTERNS
                    }

                # Microstructure Confounder Controls
                by_pre5h: Dict[str, Any] = {}
                by_pre10m: Dict[str, Any] = {}
                for bal_lbl in ("balanced", "skewed"):
                    b5_recs = [r for r in elig if r.get("pre_5h_main_balance_label") == bal_lbl]
                    b10_recs = [r for r in elig if r.get("pre_10m_main_balance_label") == bal_lbl]
                    by_pre5h[bal_lbl] = {
                        pat: _eval_pair(
                            [r for r in b5_recs if _pattern_of(r, p_short, "drop_rise_pattern_eps010", 0.010) == pat],
                            res, seg_name,
                        )
                        for pat in DROP_RISE_PATTERNS
                    }
                    by_pre10m[bal_lbl] = {
                        pat: _eval_pair(
                            [r for r in b10_recs if _pattern_of(r, p_short, "drop_rise_pattern_eps010", 0.010) == pat],
                            res, seg_name,
                        )
                        for pat in DROP_RISE_PATTERNS
                    }

                by_dd_band: Dict[str, Any] = {}
                for b_lbl, b_pred in dd_band_specs:
                    b_recs = [
                        r
                        for r in elig
                        if _get_record_dvr(r, p_short).get("delta_drop") is not None
                        and b_pred(float(_get_record_dvr(r, p_short)["delta_drop"]))
                    ]
                    by_dd_band[b_lbl] = {
                        pat: _eval_pair(
                            [r for r in b_recs if _pattern_of(r, p_short, "drop_rise_pattern_eps010", 0.010) == pat],
                            res, seg_name,
                        )
                        for pat in DROP_RISE_PATTERNS
                    }

                # Pure Mechanism Decomposition: margin_delta_pp, harmonic_asymmetry_diff, margin_driven_asymmetry_diff
                def _md_recs(kind: str) -> List[Mapping[str, Any]]:
                    out_md: List[Mapping[str, Any]] = []
                    for r in elig:
                        md = _get_record_dvr(r, p_short).get("margin_delta_pp")
                        if md is None:
                            continue
                        mdf = float(md)
                        if kind == "comp" and mdf < -0.50 - EPSILON:
                            out_md.append(r)
                        elif kind == "flat" and (-0.50 - EPSILON <= mdf <= 0.50 + EPSILON):
                            out_md.append(r)
                        elif kind == "exp" and mdf > 0.50 + EPSILON:
                            out_md.append(r)
                    return out_md

                by_margin_delta: Dict[str, Any] = {}
                for m_key, m_kind in (
                    ("vig_compressed_lt_-0.50pp", "comp"),
                    ("vig_flat_-0.50_to_+0.50pp", "flat"),
                    ("vig_expanded_gt_+0.50pp", "exp"),
                ):
                    m_recs = _md_recs(m_kind)
                    by_margin_delta[m_key] = {
                        "all": _eval_pair(m_recs, res, seg_name),
                        "pre10m_balanced": _eval_pair(
                            [r for r in m_recs if r.get("pre_10m_main_balance_label") == "balanced"],
                            res, seg_name,
                        ),
                        "pre10m_skewed": _eval_pair(
                            [r for r in m_recs if r.get("pre_10m_main_balance_label") == "skewed"],
                            res, seg_name,
                        ),
                    }

                def _tri_bucket(field_name: str, neg_k: str, neu_k: str, pos_k: str) -> Dict[str, Any]:
                    neg_r, neu_r, pos_r = [], [], []
                    for r in elig:
                        v = _get_record_dvr(r, p_short).get(field_name)
                        if v is None:
                            continue
                        vf = float(v)
                        if vf < -0.01 - EPSILON:
                            neg_r.append(r)
                        elif vf > 0.01 + EPSILON:
                            pos_r.append(r)
                        else:
                            neu_r.append(r)
                    return {
                        neg_k: _eval_pair(neg_r, res, seg_name),
                        neu_k: _eval_pair(neu_r, res, seg_name),
                        pos_k: _eval_pair(pos_r, res, seg_name),
                    }

                by_harmonic = _tri_bucket(
                    "harmonic_asymmetry_diff",
                    "harm_neg_lt_-0.01",
                    "harm_neutral_-0.01_to_+0.01",
                    "harm_pos_gt_+0.01",
                )
                by_margin_driven = _tri_bucket(
                    "margin_driven_asymmetry_diff",
                    "mdrv_neg_lt_-0.01",
                    "mdrv_neutral_-0.01_to_+0.01",
                    "mdrv_pos_gt_+0.01",
                )

                # Stratified Mantel-Haenszel tests (3 pairwise pattern contrasts)
                raw_pat_evals = three_patterns_comparison[sc_name][p_short][grp]["eps010"]
                mh_tests: Dict[str, Any] = {}
                for c_name, p_a, p_b in (
                    ("drop_gt_rise_vs_equal_sym", "drop_gt_rise", "equal_sym"),
                    ("rise_gt_drop_vs_equal_sym", "rise_gt_drop", "equal_sym"),
                    ("drop_gt_rise_vs_rise_gt_drop", "drop_gt_rise", "rise_gt_drop"),
                ):
                    mh_tests[c_name] = {
                        "ctrl_pre5h_balance_follow": compute_kitagawa_and_mantel_haenszel(
                            [(lbl, by_pre5h[lbl][p_a]["follow"], by_pre5h[lbl][p_b]["follow"]) for lbl in ("balanced", "skewed")],
                            raw_normal_day=raw_pat_evals[p_a]["follow"],
                            raw_weekend=raw_pat_evals[p_b]["follow"],
                        ),
                        "ctrl_pre10m_balance_follow": compute_kitagawa_and_mantel_haenszel(
                            [(lbl, by_pre10m[lbl][p_a]["follow"], by_pre10m[lbl][p_b]["follow"]) for lbl in ("balanced", "skewed")],
                            raw_normal_day=raw_pat_evals[p_a]["follow"],
                            raw_weekend=raw_pat_evals[p_b]["follow"],
                        ),
                        "ctrl_delta_drop_band_follow": compute_kitagawa_and_mantel_haenszel(
                            [(lbl, by_dd_band[lbl][p_a]["follow"], by_dd_band[lbl][p_b]["follow"]) for lbl in dd_mh_strata],
                            raw_normal_day=raw_pat_evals[p_a]["follow"],
                            raw_weekend=raw_pat_evals[p_b]["follow"],
                        ),
                        "ctrl_pre5h_balance_fade": compute_kitagawa_and_mantel_haenszel(
                            [(lbl, by_pre5h[lbl][p_a]["fade"], by_pre5h[lbl][p_b]["fade"]) for lbl in ("balanced", "skewed")],
                            raw_normal_day=raw_pat_evals[p_a]["fade"],
                            raw_weekend=raw_pat_evals[p_b]["fade"],
                        ),
                        "ctrl_pre10m_balance_fade": compute_kitagawa_and_mantel_haenszel(
                            [(lbl, by_pre10m[lbl][p_a]["fade"], by_pre10m[lbl][p_b]["fade"]) for lbl in ("balanced", "skewed")],
                            raw_normal_day=raw_pat_evals[p_a]["fade"],
                            raw_weekend=raw_pat_evals[p_b]["fade"],
                        ),
                    }

                mc_p[grp] = {
                    "by_pre5h_balance": by_pre5h,
                    "by_pre10m_balance": by_pre10m,
                    "by_delta_drop_band": by_dd_band,
                    "by_margin_delta_pp": by_margin_delta,
                    "by_harmonic_asymmetry_diff": by_harmonic,
                    "by_margin_driven_asymmetry_diff": by_margin_driven,
                    "mantel_haenszel_stratified_tests": mh_tests,
                }

            ax_sc[p_short] = ax_p
            wp_sc[p_short] = wp_p
            mc_sc[p_short] = mc_p

        asymmetry_axis_bins[sc_name] = ax_sc
        within_pattern_delta_drop_bins[sc_name] = wp_sc
        microstructure_confounder_controls[sc_name] = mc_sc

    return {
        "mode": "drop_vs_rise_symmetry",
        "score_source": score_source,
        "day_type": day_type,
        "n_comparable": len(comp_all),
        "total_external_api_count": total_ext,
        "calendar_coverage": calendar_coverage,
        "calendar_coverage_caveat": calendar_coverage["calendar_coverage_caveat"],
        "equal_sym_low_edge_warning": EQUAL_SYM_LOW_EDGE_WARNING,
        "balanced_market_efficiency_warning": BALANCED_MARKET_EFFICIENCY_WARNING,
        "three_patterns_comparison": three_patterns_comparison,
        "asymmetry_axis_bins": asymmetry_axis_bins,
        "within_pattern_delta_drop_bins": within_pattern_delta_drop_bins,
        "microstructure_confounder_controls": microstructure_confounder_controls,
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
    day_type = report.get("day_type", "all")
    lines.append(bar)
    lines.append(
        f"PRE-MATCH ODDS DROP ANALYSIS (PRE_5H -> PRE_10M) | "
        f"score_source = {report['score_source']} | day_type = {day_type}"
    )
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

    if report.get("calendar_coverage_caveat_banner"):
        lines.append("")
        lines.append("!" * 96)
        lines.append(f"  {report['calendar_coverage_caveat_banner']}")
        lines.append("!" * 96)

    if report.get("normal_day_giving_away_warning"):
        lines.append(f"  [ANTI-SIGNAL] {report['normal_day_giving_away_warning']}")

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
    day_type = report.get("day_type", "all")
    lines.append(bar)
    lines.append(
        f"PRE-MATCH 3-POINT TRAJECTORY ANALYSIS (PRE_5H -> PRE_1H -> PRE_10M) | "
        f"score_source = {report['score_source']} | day_type = {day_type}"
    )
    if source_label:
        lines.append(f"Data Source : {source_label}")
    lines.append(
        f"Sample Size : 3-pt complete={report['n_all_3pt']} | comparable_3pt={report['n_comparable_3pt']} "
        f"(on L_5h={report['n_comparable_on_L5h']}) | shifted_far={report['n_non_comparable_extreme_shift']}"
    )
    if report.get("day_type_counts"):
        dtc = report["day_type_counts"]
        lines.append(
            f"Day-Type WIB: weekend={dtc.get(DAY_TYPE_WEEKEND, 0)} | normal_day={dtc.get(DAY_TYPE_NORMAL_DAY, 0)}"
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

    if report.get("calendar_coverage_caveat_banner"):
        lines.append("")
        lines.append("!" * 112)
        lines.append(f"  [GUARDRAIL — CALENDAR COVERAGE] {report['calendar_coverage_caveat_banner']}")
        lines.append("!" * 112)

    if report.get("overfit_risk_warning_badge") or report.get("balanced_market_efficiency_warning"):
        lines.append("")
        lines.append("-" * 112)
        if report.get("overfit_risk_warning_badge"):
            lines.append(
                f"  [GUARDRAIL #2 — ANTI-OVERFITTING] {report['overfit_risk_warning_badge']} "
                f"(current external_api={report.get('total_external_api_count')})"
            )
        if report.get("balanced_market_efficiency_warning"):
            lines.append(f"  [GUARDRAIL #3 — MARKET EFFICIENCY] {report['balanced_market_efficiency_warning']}")
        if report.get("normal_day_giving_away_warning"):
            lines.append(f"  [GUARDRAIL #4 — ANTI-SIGNAL] {report['normal_day_giving_away_warning']}")
        if report.get("equal_sym_low_edge_warning"):
            lines.append(f"  [GUARDRAIL #5 — EQUAL_SYM] {report['equal_sym_low_edge_warning']}")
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

    # [6] 5-Tier Strategy Classification (`03_validasi_qa.md` §9.6)
    n_tier1 = len(p4.get("structural_oos_confirmed_candidates", ()))
    lines.append(
        f"\n[6] KANDIDAT STRATEGI 5-TIER (STRUCTURAL_CANDIDATE_OOS_CONFIRMED [{n_tier1}] | "
        "STRUCTURAL_CANDIDATE | EXPLORATORY_GRID_RANGE | EXPLORATORY_DATA_MINED | DEPRECATED_FAILED_OOS)"
    )
    headers_6 = [
        "Class", "Dir", "Candidate ID / Name", "N (Dec)", "EffWR%", "95% Wilson CI",
        "ROI%", "Profit", "Guardrails / Flags",
    ]
    rows_6: List[List[str]] = []
    all_tiered = (
        *p4.get("structural_oos_confirmed_candidates", ()),
        *p4["structural_candidates"],
        *p4["exploratory_grid_candidates"],
        *p4.get("exploratory_data_mined_candidates", ()),
        *p4.get("deprecated_failed_oos_candidates", ()),
    )
    for cand in all_tiered:
        m = cand["metrics"]
        flags: List[str] = []
        if cand.get("priority_tier"):
            flags.append(str(cand["priority_tier"]))
        if cand.get("dedupe_overlap_group"):
            flags.append(f"dedupe:{cand['dedupe_overlap_group']}")
        if cand.get("league_concentration_warning"):
            flags.append("LEAGUE_CONC_WARN")
        if cand.get("sample_size_warning"):
            flags.append("LOW_N")
        if cand["signal_class"] == SIGNAL_CLASS_DEPRECATED_FAILED_OOS:
            flags.append("DEPRECATED_FAILED_OOS")
        elif cand["signal_class"] == SIGNAL_CLASS_EXPLORATORY_DATA_MINED:
            flags.append("DATA_SNOOPING_LOCKED")
        elif cand.get("overfit_risk_warning"):
            flags.append("OVERFIT_LOCKED")
        if not flags:
            flags.append("OK")
        rows_6.append(
            [
                cand["signal_class"],
                cand["direction"],
                cand.get("id", cand["name"]),
                f"{m['n_total']} ({m['n_non_push']})",
                _fmt_num(m["effective_win_rate_pct"], "%"),
                _fmt_ci(m["effective_win_rate_ci95_pct"]),
                _fmt_num(m["roi_yield_pct"], "%", signed=True),
                _fmt_num(m["flat_stake_profit_units"], "u", signed=True),
                ", ".join(flags),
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

    if report.get("fine_grained_drops") or report.get("drop_vs_rise_symmetry"):
        lines.append("")
        lines.append(
            format_fine_and_symmetry_report(
                fine_report=report.get("fine_grained_drops"),
                symmetry_report=report.get("drop_vs_rise_symmetry"),
                source_label=source_label,
            )
        )

    return "\n".join(lines)


def format_day_type_comparison_report(
    comparison: Mapping[str, Any],
    source_label: str = "",
) -> str:
    """
    Format a stratified `overall` vs `weekend` vs `normal_day` (WIB `UTC+7`)
    comparison report with Simpson's Paradox confounder controls (Kitagawa +
    Mantel-Haenszel), 4-tier strategy registry, and mandatory QA banners.
    """
    lines: List[str] = []
    bar = "=" * 120
    lines.append(bar)
    lines.append(
        "PRE-MATCH 3-POINT TRAJECTORY DAY-TYPE COMPARISON (OVERALL vs WEEKEND vs NORMAL_DAY | WIB UTC+7) | "
        f"score_source = {comparison['score_source']}"
    )
    if source_label:
        lines.append(f"Data Source : {source_label}")
    lines.append(
        f"Population  : overall={comparison['n_all_overall']} (comp={comparison['n_comparable_overall']}) | "
        f"weekend={comparison['n_all_weekend']} (comp={comparison['n_comparable_weekend']}) | "
        f"normal_day={comparison['n_all_normal_day']} (comp={comparison['n_comparable_normal_day']})"
    )
    cal = comparison.get("calendar_coverage") or {}
    if cal.get("kickoff_wib_min") and cal.get("kickoff_wib_max"):
        lines.append(
            f"WIB Window  : {cal['kickoff_wib_min']}  ->  {cal['kickoff_wib_max']}  "
            f"(observed={len(cal.get('observed_wib_weekdays', []))}/7 weekdays)"
        )
    lines.append(bar)

    # Mandatory QA Guardrail Banners
    if comparison.get("m50_truncation_bias_warning"):
        lines.append("")
        lines.append("!" * 120)
        lines.append(f"  {comparison['m50_truncation_bias_warning']}")
        lines.append("!" * 120)

    if comparison.get("calendar_coverage_caveat_banner"):
        lines.append("")
        lines.append("!" * 120)
        lines.append(f"  {comparison['calendar_coverage_caveat_banner']}")
        lines.append("!" * 120)

    if comparison.get("low_sample_warning_badge"):
        lines.append("")
        lines.append("*" * 120)
        lines.append(
            f"  [!] {comparison['low_sample_warning_badge']} "
            f"(external_api={comparison.get('total_external_api_count')})"
        )
        lines.append("*" * 120)

    lines.append("")
    lines.append("-" * 120)
    if comparison.get("overfit_risk_warning_badge"):
        lines.append(
            f"  [GUARDRAIL — ANTI-OVERFITTING] {comparison['overfit_risk_warning_badge']} "
            f"(external_api={comparison.get('total_external_api_count')})"
        )
    lines.append(f"  [GUARDRAIL — MARKET EFFICIENCY] {comparison['balanced_market_efficiency_warning']}")
    lines.append(f"  [GUARDRAIL — ANTI-SIGNAL] {comparison['normal_day_giving_away_warning']}")
    if comparison.get("equal_sym_low_edge_warning"):
        lines.append(f"  [GUARDRAIL — EQUAL_SYM] {comparison['equal_sym_low_edge_warning']}")
    lines.append("-" * 120)

    # [1] Overall vs Weekend vs Normal Day across 3 Perspectives
    ovr = comparison["overall"]
    wk = comparison[DAY_TYPE_WEEKEND]
    nd = comparison[DAY_TYPE_NORMAL_DAY]
    diffs = comparison["normal_day_minus_weekend_perspectives"]

    lines.append("\n[1] KOMPARASI 3 PERSPEKTIF: OVERALL vs WEEKEND vs NORMAL_DAY (WIB UTC+7)")
    headers_1 = [
        "Perspective | Group",
        "Overall N(Dec) | EffWR / ROI",
        "Weekend N(Dec) | EffWR / ROI",
        "Normal Day N(Dec) | EffWR / ROI",
        "ND - WK (EffWR, p)",
    ]
    rows_1: List[List[str]] = []
    for p_key, p_lbl in (
        ("cumulative_5h_10m", "Cum 5H->10M"),
        ("segment1_5h_1h_at_10m_odds", "Seg1 5H->1H"),
        ("segment2_1h_10m", "Seg2 1H->10M"),
    ):
        for g_key in ("giving_drop", "receiving_drop", "giving_drop_away", "receiving_drop_home"):
            mo = ovr["point1_perspectives"][p_key][g_key]
            mw = wk["point1_perspectives"][p_key][g_key]
            mn = nd["point1_perspectives"][p_key][g_key]
            ew = diffs[p_key][g_key]["effective_win_rate_test"]

            def _cell(m: Mapping[str, Any]) -> str:
                return (
                    f"{m['n_total']}({m['n_non_push']}) | "
                    f"{_fmt_num(m['effective_win_rate_pct'], '%')} / "
                    f"{_fmt_num(m['roi_yield_pct'], '%', signed=True)}"
                )

            rows_1.append(
                [
                    f"{p_lbl} | {g_key}",
                    _cell(mo),
                    _cell(mw),
                    _cell(mn),
                    f"{_fmt_num(ew['diff_pp'], 'pp', signed=True)} (p={_fmt_num(ew['p_value'], '', digits=4)})",
                ]
            )
    lines.append(_render_table(headers_1, rows_1, right_align=(1, 2, 3, 4)))

    # [2] Confounder Control & Simpson's Paradox (Strata + Kitagawa + Mantel-Haenszel)
    cc = comparison["confounder_control"]
    lines.append("\n[2] KONTROL KONFOUNDER (full_complete | prematch_only | events_count >= 200)")
    headers_2 = [
        "Stratum (WK / ND N_comp)",
        "Metric",
        "Weekend EffWR / ROI",
        "Normal Day EffWR / ROI",
        "ND - WK (pp, p)",
    ]
    rows_2: List[List[str]] = []
    for st_k, st_lbl in (
        ("full_complete_only", "full_complete"),
        ("prematch_only", "prematch_only"),
        ("events_ge_200", "events >= 200"),
        ("pre5h_skewed_only", "PRE_5H skewed"),
    ):
        st = cc["strata_comparisons"][st_k]
        for m_k, seg_k, grp_k in (
            ("cum_giving_drop", "cumulative_5h_10m", "giving_drop"),
            ("cum_receiving_drop", "cumulative_5h_10m", "receiving_drop"),
            ("cum_giving_away", "cumulative_5h_10m", "giving_drop_away"),
        ):
            mw = st[DAY_TYPE_WEEKEND][seg_k][grp_k]
            mn = st[DAY_TYPE_NORMAL_DAY][seg_k][grp_k]
            ew = st["diff_normal_minus_weekend"][m_k]["effective_win_rate_test"]
            rows_2.append(
                [
                    f"{st_lbl} ({st['n_comp_weekend']}/{st['n_comp_normal_day']})",
                    m_k,
                    f"{_fmt_num(mw['effective_win_rate_pct'], '%')} / {_fmt_num(mw['roi_yield_pct'], '%', signed=True)} (n={mw['n_total']})",
                    f"{_fmt_num(mn['effective_win_rate_pct'], '%')} / {_fmt_num(mn['roi_yield_pct'], '%', signed=True)} (n={mn['n_total']})",
                    f"{_fmt_num(ew['diff_pp'], 'pp', signed=True)} (p={_fmt_num(ew['p_value'], '', digits=4)})",
                ]
            )
    lines.append(_render_table(headers_2, rows_2, right_align=(2, 3, 4)))

    lines.append("\n[3] DEKOMPOSISI KITAGAWA & UJI MANTEL-HAENSZEL (KONTROL full_complete vs prematch_only)")
    headers_3 = [
        "Target Metric", "ND Raw%", "WK Raw%", "Raw Gap", "Pure Calendar",
        "Composition", "MH Stratified (z, p)",
    ]
    rows_3: List[List[str]] = []
    kit_dc = cc["kitagawa_decomposition_by_completeness"]
    for m_k in (
        "cum_giving_drop",
        "cum_receiving_drop",
        "seg1_giving_drop",
        "seg2_giving_drop",
        "seg2_receiving_drop",
        "cum_giving_active_late",
        "cum_giving_early_hold_fade",
        "cum_giving_away",
        "seg2_giving_away",
    ):
        kd = kit_dc[m_k]
        rows_3.append(
            [
                m_k,
                _fmt_num(kd["normal_day_raw_eff_wr_pct"], "%"),
                _fmt_num(kd["weekend_raw_eff_wr_pct"], "%"),
                _fmt_num(kd["raw_diff_normal_minus_weekend_pp"], "pp", signed=True),
                _fmt_num(kd["kitagawa_pure_calendar_effect_pp"], "pp", signed=True),
                _fmt_num(kd["kitagawa_composition_effect_pp"], "pp", signed=True),
                f"{_fmt_num(kd['mh_stratified_diff_normal_minus_weekend_pp'], 'pp', signed=True)} "
                f"(z={_fmt_num(kd['mh_z_score'], '', digits=2)}, p={_fmt_num(kd['mh_p_value'], '', digits=4)})",
            ]
        )
    lines.append(_render_table(headers_3, rows_3, right_align=(1, 2, 3, 4, 5, 6)))

    # [4] 5-Tier Strategy Ranking (QA §9.6)
    sr = comparison["strategy_ranking"]
    n_t1 = len(sr.get("structural_oos_confirmed_candidates", ()))
    lines.append(
        f"\n[4] KLASIFIKASI 5-TIER STRATEGI TERBARU (QA §9.6 | STRUCTURAL_CANDIDATE_OOS_CONFIRMED={n_t1})"
    )
    headers_4 = [
        "Tier / Signal Class", "Dir", "Strategy ID", "N (Dec)", "EffWR%",
        "ROI%", "Profit", "Flags",
    ]
    rows_4: List[List[str]] = []
    for cand in (
        *sr["structural_oos_confirmed_candidates"],
        *sr["structural_candidates"],
        *sr["exploratory_grid_candidates"],
        *sr.get("exploratory_data_mined_candidates", ()),
        *sr["deprecated_failed_oos_candidates"],
    ):
        m = cand["metrics"]
        flags: List[str] = []
        if cand.get("priority_tier"):
            flags.append(str(cand["priority_tier"]))
        if cand.get("dedupe_overlap_group"):
            flags.append(f"dedupe:{cand['dedupe_overlap_group']}")
        if cand.get("league_concentration_warning"):
            flags.append("LEAGUE_CONC_WARN")
        if cand.get("sample_size_warning"):
            flags.append("LOW_N")
        if cand["signal_class"] == SIGNAL_CLASS_DEPRECATED_FAILED_OOS:
            flags.append("DEPRECATED")
        elif cand["signal_class"] == SIGNAL_CLASS_EXPLORATORY_DATA_MINED:
            flags.append("DATA_SNOOPING_LOCKED")
        elif cand.get("overfit_risk_warning"):
            flags.append("OVERFIT_LOCKED")
        rows_4.append(
            [
                cand["signal_class"],
                cand["direction"],
                cand["id"],
                f"{m['n_total']} ({m['n_non_push']})",
                _fmt_num(m["effective_win_rate_pct"], "%"),
                _fmt_num(m["roi_yield_pct"], "%", signed=True),
                _fmt_num(m["flat_stake_profit_units"], "u", signed=True),
                ", ".join(flags) if flags else "OK",
            ]
        )
    lines.append(_render_table(headers_4, rows_4, right_align=(3, 4, 5, 6)))

    # [5] Per-Calendar-Day WIB Stability Audit
    pca = cc.get("per_calendar_day_audit") or {}
    if pca:
        lines.append("\n[5] AUDIT STABILITAS PER HARI KALENDER WIB")
        headers_5 = [
            "WIB Calendar Bucket", "N_all (Comp)", "Cum Giv EffWR/ROI",
            "Cum Rec EffWR/ROI", "Seg2 Giv EffWR/ROI", "Giv ActiveLate EffWR/ROI",
        ]
        rows_5: List[List[str]] = []
        for bkey, bval in pca.items():
            def _bcell(bm: Mapping[str, Any]) -> str:
                return (
                    f"{_fmt_num(bm['effective_win_rate_pct'], '%')} / "
                    f"{_fmt_num(bm['roi_yield_pct'], '%', signed=True)} (n={bm['n_total']})"
                )

            rows_5.append(
                [
                    bkey,
                    f"{bval['n_all']} ({bval['n_comp']})",
                    _bcell(bval["cum_giving"]),
                    _bcell(bval["cum_receiving"]),
                    _bcell(bval["seg2_giving"]),
                    _bcell(bval["cum_giving_active_late"]),
                ]
            )
        lines.append(_render_table(headers_5, rows_5, right_align=(1, 2, 3, 4, 5)))

    if comparison.get("fine_grained_drops") or comparison.get("drop_vs_rise_symmetry"):
        lines.append("")
        lines.append(
            format_fine_and_symmetry_report(
                fine_report=comparison.get("fine_grained_drops"),
                symmetry_report=comparison.get("drop_vs_rise_symmetry"),
                source_label=source_label,
            )
        )

    return "\n".join(lines)


def format_fine_and_symmetry_report(
    fine_report: Optional[Mapping[str, Any]] = None,
    symmetry_report: Optional[Mapping[str, Any]] = None,
    source_label: str = "",
) -> str:
    """
    Format Poin 3 (Fine-Grained Drops `0.02`/`0.03` + `0.01` Grid) and Poin 4
    (`drop_vs_rise` Symmetry, Margin Duality, & Mantel-Haenszel Confounder
    Controls) into a clean terminal summary. 100% safe on `N = 0`.
    """
    lines: List[str] = []
    bar = "=" * 120
    lines.append(bar)
    lines.append("POIN 3 (FINE-GRAINED DROPS 0.02/0.03) & POIN 4 (DROP-VS-RISE SYMMETRY + MH CONTROLS)")
    if source_label:
        lines.append(f"Data Source : {source_label}")
    lines.append(bar)

    if symmetry_report:
        if symmetry_report.get("equal_sym_low_edge_warning"):
            lines.append(f"  [GUARDRAIL — EQUAL_SYM] {symmetry_report['equal_sym_low_edge_warning']}")
        tpc = symmetry_report.get("three_patterns_comparison") or {}
        scope_order = [s for s in ("overall", DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY) if s in tpc]
        if not scope_order:
            scope_order = list(tpc.keys())[:3]

        lines.append("\n[P4.1] POLA SIMETRI vs ASIMETRI NAIK-TURUN ODDS (eps = 0.010 | Follow & Fade)")
        headers_p4 = [
            "Scope | Persp | Group",
            "equal_sym N(Dec) EffWR/ROI",
            "drop_gt_rise N(Dec) EffWR/ROI",
            "rise_gt_drop N(Dec) EffWR/ROI",
            "R>D vs EQ (pp, p)",
        ]
        rows_p4: List[List[str]] = []

        def _pcell(m: Mapping[str, Any]) -> str:
            return (
                f"{m['n_total']}({m['n_non_push']}) "
                f"{_fmt_num(m['effective_win_rate_pct'], '%')} / {_fmt_num(m['roi_yield_pct'], '%', signed=True)}"
            )

        for sc in scope_order:
            for p_k in ("cum", "seg1", "seg2"):
                if p_k not in tpc[sc]:
                    continue
                for g_k in ("all_single_drop", "giving_drop", "receiving_drop"):
                    if g_k not in tpc[sc][p_k]:
                        continue
                    blk = tpc[sc][p_k][g_k]["eps010"]
                    zt = blk["pairwise_ztests_follow"]["rise_gt_drop_vs_equal_sym"]["effective_win_rate_test"]
                    rows_p4.append(
                        [
                            f"{sc} | {p_k} | {g_k}",
                            _pcell(blk["equal_sym"]["follow"]),
                            _pcell(blk["drop_gt_rise"]["follow"]),
                            _pcell(blk["rise_gt_drop"]["follow"]),
                            f"{_fmt_num(zt['diff_pp'], 'pp', signed=True)} (p={_fmt_num(zt['p_value'], '', digits=4)})",
                        ]
                    )
        if rows_p4:
            lines.append(_render_table(headers_p4, rows_p4, right_align=(1, 2, 3, 4)))

        # Margin duality & MH summary on primary scope
        mc_root = symmetry_report.get("microstructure_confounder_controls") or {}
        prim_sc = "overall" if "overall" in mc_root else (next(iter(mc_root.keys()), None))
        if prim_sc and "cum" in mc_root[prim_sc] and "all_single_drop" in mc_root[prim_sc]["cum"]:
            mc = mc_root[prim_sc]["cum"]["all_single_drop"]
            lines.append(f"\n[P4.2] DEKOMPOSISI MARGIN (`margin_delta_pp`) & DUALISME PASAR `PRE_10M balanced` ({prim_sc} cum)")
            headers_m = ["Vig Bucket", "All N(Dec) EffWR/ROI", "PRE_10M Balanced EffWR/ROI", "PRE_10M Skewed EffWR/ROI"]
            rows_m: List[List[str]] = []
            for mk, mlbl in (
                ("vig_compressed_lt_-0.50pp", "Vig Compressed (< -0.50pp)"),
                ("vig_flat_-0.50_to_+0.50pp", "Vig Flat ([-0.50, +0.50]pp)"),
                ("vig_expanded_gt_+0.50pp", "Vig Expanded (> +0.50pp)"),
            ):
                mb = mc["by_margin_delta_pp"][mk]
                rows_m.append(
                    [
                        mlbl,
                        _pcell(mb["all"]["follow"]),
                        _pcell(mb["pre10m_balanced"]["follow"]),
                        _pcell(mb["pre10m_skewed"]["follow"]),
                    ]
                )
            lines.append(_render_table(headers_m, rows_m, right_align=(1, 2, 3)))

            mh = mc["mantel_haenszel_stratified_tests"]["rise_gt_drop_vs_equal_sym"]
            lines.append(f"\n[P4.3] UJI MANTEL-HAENSZEL TERSTRATIFIKASI: `rise_gt_drop` vs `equal_sym` ({prim_sc} cum all_single_drop)")
            for ctrl_k, ctrl_lbl in (
                ("ctrl_pre5h_balance_follow", "Control PRE_5H balance"),
                ("ctrl_pre10m_balance_follow", "Control PRE_10M balance"),
                ("ctrl_delta_drop_band_follow", "Control delta_drop band"),
            ):
                kd = mh[ctrl_k]
                lines.append(
                    f"  {ctrl_lbl:26s}: MH diff = {_fmt_num(kd['mh_stratified_diff_normal_minus_weekend_pp'], ' pp', signed=True)} "
                    f"(z={_fmt_num(kd['mh_z_score'], '', digits=3)}, p={_fmt_num(kd['mh_p_value'], '', digits=4)})"
                )

    if fine_report:
        bbs = fine_report.get("bins_by_scope") or {}
        prim_sc = "overall" if "overall" in bbs else (next(iter(bbs.keys()), None))
        if prim_sc and "cum" in bbs[prim_sc]:
            lines.append(f"\n[P3.1] BIN GRANULARITAS TIPIS STEP 0.02 ({prim_sc} | Cum 5H->10M)")
            headers_f = [
                "delta_drop Bin (0.02)",
                "Giv N(Dec) | FLW EffWR/ROI",
                "Giv FAD ROI%",
                "Rec N(Dec) | FLW EffWR/ROI",
                "Rec FAD ROI%",
            ]
            rows_f: List[List[str]] = []
            g_bins = bbs[prim_sc]["cum"]["giving_drop"]["step_002"]
            r_bins = bbs[prim_sc]["cum"]["receiving_drop"]["step_002"]
            for gb, rb in zip(g_bins, r_bins):
                gf, gd = gb["follow"], gb["fade"]
                rf, rd = rb["follow"], rb["fade"]
                rows_f.append(
                    [
                        gb["bin_label"],
                        f"{gf['n_total']}({gf['n_non_push']}) | {_fmt_num(gf['effective_win_rate_pct'], '%')} / {_fmt_num(gf['roi_yield_pct'], '%', signed=True)}",
                        _fmt_num(gd["roi_yield_pct"], "%", signed=True),
                        f"{rf['n_total']}({rf['n_non_push']}) | {_fmt_num(rf['effective_win_rate_pct'], '%')} / {_fmt_num(rf['roi_yield_pct'], '%', signed=True)}",
                        _fmt_num(rd["roi_yield_pct"], "%", signed=True),
                    ]
                )
            lines.append(_render_table(headers_f, rows_f, right_align=(1, 2, 3, 4)))

        fgs = fine_report.get("fine_grid_scan_001_resolution") or {}
        if fgs:
            lines.append("\n[P3.2] FINE GRID-SCAN 0.01 NARROW [0.02..0.08] (N_dec >= 30 | EXPLORATORY OVERFIT_LOCKED)")
            headers_g = ["Scope | Persp | Group", "Range", "N (Dec)", "EffWR%", "95% Wilson CI", "ROI%", "Guardrail"]
            rows_g: List[List[str]] = []
            for sc in [s for s in ("overall", DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY) if s in fgs]:
                for p_k in ("cum", "seg1", "seg2", "cum_active_late"):
                    if p_k not in fgs[sc]:
                        continue
                    for g_k in ("giving_drop", "receiving_drop"):
                        best = fgs[sc][p_k][g_k]["follow"]["narrow_002_008"].get("n_dec_ge_30", {}).get("best_by_wilson_lcb")
                        if not best:
                            continue
                        bm = best["metrics"]
                        rows_g.append(
                            [
                                f"{sc} | {p_k} | {g_k}",
                                f"[{best['range'][0]:.2f}, {best['range'][1]:.2f}]",
                                f"{bm['n_total']} ({bm['n_non_push']})",
                                _fmt_num(bm["effective_win_rate_pct"], "%"),
                                _fmt_ci(bm["effective_win_rate_ci95_pct"]),
                                _fmt_num(bm["roi_yield_pct"], "%", signed=True),
                                "OVERFIT_LOCKED",
                            ]
                        )
            if rows_g:
                lines.append(_render_table(headers_g, rows_g, right_align=(2, 3, 5)))
            else:
                lines.append("  (No narrow 0.01 grid windows reached N_dec >= 30 in this dataset.)")

    return "\n".join(lines)


# =============================================================================
# 2-Regime Handicap Stratification (`<= +0.50` vs `>= +0.75`) &
# Pre-Match Line-Shift Counterfactual (`L_ref` vs `pre_10m_main_line`)
# =============================================================================

HANDICAP_REGIME_LE_PLUS050: str = "le_plus_050"
HANDICAP_REGIME_GE_PLUS075: str = "ge_plus_075"
HANDICAP_REGIME_BOUNDARY_LE: float = 0.50
HANDICAP_REGIME_BOUNDARY_GE: float = 0.75


def classify_picked_handicap_regime(picked_line: float) -> str:
    """
    Classify a picked-team Asian Handicap line into one of two MECE regimes:
      - `le_plus_050`: `picked_line <= +0.50 + EPSILON` (giving handicap, DNB, +0.25, +0.50)
      - `ge_plus_075`: `picked_line > +0.50 + EPSILON` (+0.75, +1.00, +1.25, ...)
    """
    if isinstance(picked_line, bool) or picked_line is None:
        raise ValueError(f"picked_line must be a finite float, got {picked_line!r}")
    val = float(picked_line)
    if not math.isfinite(val):
        raise ValueError(f"picked_line must be finite, got {picked_line!r}")
    if val <= HANDICAP_REGIME_BOUNDARY_LE + EPSILON:
        return HANDICAP_REGIME_LE_PLUS050
    return HANDICAP_REGIME_GE_PLUS075


def classify_picked_handicap_sub_bucket(picked_line: float) -> str:
    """Split picked-team Asian Handicap line into `le_plus_050`, `eq_plus_075`, or `ge_plus_100`."""
    if classify_picked_handicap_regime(picked_line) == HANDICAP_REGIME_LE_PLUS050:
        return HANDICAP_REGIME_LE_PLUS050
    if abs(float(picked_line) - HANDICAP_REGIME_BOUNDARY_GE) <= EPSILON:
        return "eq_plus_075"
    return "ge_plus_100"


def _resolve_picked_line_from_bet(bet: Mapping[str, Any], line_key: str) -> float:
    """Resolve signed picked-team handicap from an explicit `line_key` or `(line, side)` pair."""
    if bet.get(line_key) is not None:
        return round(float(bet[line_key]), 2)
    raw_home = bet.get("line", bet.get("ref_handicap_line", bet.get("line_at_trigger")))
    side = str(bet.get("side", bet.get("predicted_side", ""))).lower().strip()
    if raw_home is None or side not in ("home", "away"):
        raise ValueError(f"Cannot resolve picked_line from bet missing {line_key!r} or (line, side)")
    val = float(raw_home) if side == "home" else -float(raw_home)
    return round(val, 2)


def _summarize_prematch_bet_slice(bets: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """Compute zero-division-safe summary metrics over pre-settled bet dictionaries."""
    n_total = len(bets)
    counts = Counter(str(b["outcome"]) for b in bets)
    w = counts["win"]
    hw = counts["half_win"]
    p = counts["push"]
    hl = counts["half_lose"]
    l = counts["lose"]
    n_non_push = w + hw + hl + l
    eff_wins = float(w) + 0.5 * float(hw)

    if n_total == 0:
        return {
            "n_total": 0,
            "n_non_push": 0,
            "win": 0,
            "half_win": 0,
            "push": 0,
            "half_lose": 0,
            "lose": 0,
            "effective_wins": 0.0,
            "effective_win_rate_pct": None,
            "effective_win_rate_ci95_pct": [None, None],
            "flat_stake_profit_units": 0.0,
            "roi_yield_pct": None,
            "avg_odds": None,
            "brier_score_decided": None,
        }

    profit = sum(float(b["pnl"]) for b in bets)
    odds_vals = [float(b.get("odds", b.get("odds_10m", 0.0))) for b in bets]
    valid_odds = [o for o in odds_vals if o > 1.0]
    avg_odds = round(sum(valid_odds) / len(valid_odds), 4) if valid_odds else None

    dec_wt = 0.0
    dec_err = 0.0
    for b in bets:
        prob = b.get("prob_novig", b.get("prob_10m"))
        if prob is None:
            continue
        wt, tgt = DECIDED_AH_WEIGHT_AND_TARGET[str(b["outcome"])]
        if wt > 0.0:
            dec_wt += wt
            dec_err += wt * ((float(prob) - tgt) ** 2)
    brier_dec = round(dec_err / dec_wt, 4) if dec_wt > 0.0 else None

    if n_non_push > 0:
        eff_wr = round((eff_wins / n_non_push) * 100.0, 2)
        eff_ci = list(wilson_ci_95(eff_wins, n_non_push))
    else:
        eff_wr = None
        eff_ci = [None, None]

    return {
        "n_total": n_total,
        "n_non_push": n_non_push,
        "win": w,
        "half_win": hw,
        "push": p,
        "half_lose": hl,
        "lose": l,
        "effective_wins": round(eff_wins, 2),
        "effective_win_rate_pct": eff_wr,
        "effective_win_rate_ci95_pct": eff_ci,
        "flat_stake_profit_units": round(profit, 4),
        "roi_yield_pct": round((profit / n_total) * 100.0, 2),
        "avg_odds": avg_odds,
        "brier_score_decided": brier_dec,
    }


def split_bets_by_handicap_regime(
    bets: Sequence[Mapping[str, Any]],
    *,
    line_key: str = "picked_line",
) -> Dict[str, Any]:
    """
    Partition a collection of settled bets into two MECE picked-team handicap regimes
    (`le_plus_050` for `<= +0.50` vs `ge_plus_075` for `>= +0.75`), plus `+0.75` vs
    `>= +1.00` diagnostic sub-buckets and a two-proportion Z-test comparing regimes.
    """
    le050: List[Mapping[str, Any]] = []
    ge075: List[Mapping[str, Any]] = []
    eq075: List[Mapping[str, Any]] = []
    ge100: List[Mapping[str, Any]] = []

    for bet in bets:
        pk = _resolve_picked_line_from_bet(bet, line_key)
        sub = classify_picked_handicap_sub_bucket(pk)
        if sub == HANDICAP_REGIME_LE_PLUS050:
            le050.append(bet)
        elif sub == "eq_plus_075":
            ge075.append(bet)
            eq075.append(bet)
        else:
            ge075.append(bet)
            ge100.append(bet)

    all_s = _summarize_prematch_bet_slice(bets)
    le_s = _summarize_prematch_bet_slice(le050)
    ge_s = _summarize_prematch_bet_slice(ge075)
    eq075_s = _summarize_prematch_bet_slice(eq075)
    ge100_s = _summarize_prematch_bet_slice(ge100)

    mece_ok = (
        all_s["n_total"] == le_s["n_total"] + ge_s["n_total"]
        and all_s["n_non_push"] == le_s["n_non_push"] + ge_s["n_non_push"]
        and abs(all_s["flat_stake_profit_units"] - (le_s["flat_stake_profit_units"] + ge_s["flat_stake_profit_units"])) <= 1e-3
    )

    z_cmp = (
        two_proportion_z_test(le_s["effective_wins"], le_s["n_non_push"], ge_s["effective_wins"], ge_s["n_non_push"])
        if le_s["n_non_push"] > 0 and ge_s["n_non_push"] > 0
        else None
    )

    return {
        "all": all_s,
        HANDICAP_REGIME_LE_PLUS050: le_s,
        HANDICAP_REGIME_GE_PLUS075: ge_s,
        "sub_buckets": {
            "eq_plus_075": eq075_s,
            "ge_plus_100": ge100_s,
        },
        "z_test_le050_vs_ge075": z_cmp,
        "mece_invariant_ok": mece_ok,
    }


def _summarize_paired_shift_slice(
    pairs: Sequence[Tuple[Dict[str, Any], Dict[str, Any], str, str]],
) -> Dict[str, Any]:
    """Summarize paired before-shift (`L_ref`) vs after-shift (`pre_10m_main_line`) bets."""
    bef = _summarize_prematch_bet_slice([p[0] for p in pairs])
    aft = _summarize_prematch_bet_slice([p[1] for p in pairs])
    n_p = len(pairs)
    eff_delta = (
        round(aft["effective_win_rate_pct"] - bef["effective_win_rate_pct"], 2)
        if aft["effective_win_rate_pct"] is not None and bef["effective_win_rate_pct"] is not None
        else None
    )
    roi_delta = (
        round(aft["roi_yield_pct"] - bef["roi_yield_pct"], 2)
        if aft["roi_yield_pct"] is not None and bef["roi_yield_pct"] is not None
        else None
    )
    avg_odds_delta = (
        round(aft["avg_odds"] - bef["avg_odds"], 4)
        if aft["avg_odds"] is not None and bef["avg_odds"] is not None
        else None
    )
    return {
        "n_shifted_bets": n_p,
        "before_shift_ref_line": bef,
        "after_shift_pre10m_main_line": aft,
        "delta_after_minus_before": {
            "effective_win_rate_pp": eff_delta,
            "roi_yield_pp": roi_delta,
            "flat_stake_profit_units": round(aft["flat_stake_profit_units"] - bef["flat_stake_profit_units"], 4),
            "avg_odds": avg_odds_delta,
        },
    }


def evaluate_line_shift_execution_counterfactual(
    records: Sequence[Mapping[str, Any]],
    *,
    side_resolver: SideResolver = _resolve_dropped_or_novig_side,
    fade: bool = False,
    slippage_odds: float = 0.0,
    use_m50_score: bool = False,
) -> Dict[str, Any]:
    """
    Zero-leakage paired counterfactual comparing execution on `ref_handicap_line`
    (before main-line shift) versus `pre_10m_main_line` (balanced line at `PRE_10M`)
    for comparable Pre-Match records where `abs(pre_10m_main_line - ref_handicap_line) > EPSILON`.
    """
    if slippage_odds < -EPSILON or not math.isfinite(float(slippage_odds)):
        raise ValueError(f"slippage_odds must be non-negative and finite, got {slippage_odds!r}")

    pairs: List[Tuple[Dict[str, Any], Dict[str, Any], str, str]] = []
    skipped_missing_10m_row = 0

    for rec in records:
        is_c = rec.get("is_comparable_3pt")
        if is_c is None:
            is_c = rec.get("is_comparable_apple_to_apple")
        ref_raw = rec.get("ref_handicap_line")
        l10_raw = rec.get("pre_10m_main_line")
        win10 = rec.get("pre_10m_window")
        if not is_c or ref_raw is None or l10_raw is None or not isinstance(win10, Sequence):
            continue

        l_ref = round(float(ref_raw), 2)
        l_10m = round(float(l10_raw), 2)
        if abs(l_10m - l_ref) <= EPSILON:
            continue

        raw_side = side_resolver(rec)
        if raw_side not in ("home", "away"):
            continue
        bet_side = _opposite_side(raw_side) if fade else raw_side
        if bet_side not in ("home", "away"):
            continue

        row_10m = next(
            (r for r in win10 if bool(r.get("is_main_balanced")) and abs(float(r["handicap_line"]) - l_10m) <= EPSILON),
            None,
        ) or next((r for r in win10 if abs(float(r["handicap_line"]) - l_10m) <= EPSILON), None)
        if row_10m is None:
            skipped_missing_10m_row += 1
            continue

        sh = rec.get("tracking_last_score_home" if use_m50_score else "final_score_home")
        sa = rec.get("tracking_last_score_away" if use_m50_score else "final_score_away")
        if sh is None or sa is None:
            continue

        raw_odds_bef = rec.get(f"odds_{bet_side}_10m")
        raw_odds_aft = row_10m.get(f"odds_{bet_side}")
        if raw_odds_bef is None or raw_odds_aft is None:
            continue
        odds_bef = max(1.01, float(raw_odds_bef) - float(slippage_odds)) if slippage_odds > 0 else float(raw_odds_bef)
        odds_aft = max(1.01, float(raw_odds_aft) - float(slippage_odds)) if slippage_odds > 0 else float(raw_odds_aft)

        prob_bef = rec.get(f"prob_{bet_side}_novig_10m")
        ph_aft = row_10m.get("prob_home_novig")
        prob_aft = (
            (float(ph_aft) if bet_side == "home" else (1.0 - float(ph_aft)))
            if ph_aft is not None
            else None
        )

        out_bef = settle_asian_handicap_outcome(bet_side, l_ref, int(sh), int(sa))
        out_aft = settle_asian_handicap_outcome(bet_side, l_10m, int(sh), int(sa))
        pnl_bef = compute_flat_stake_pnl(out_bef, odds_bef)
        pnl_aft = compute_flat_stake_pnl(out_aft, odds_aft)

        pk_bef = round(l_ref if bet_side == "home" else -l_ref, 2)
        pk_aft = round(l_10m if bet_side == "home" else -l_10m, 2)
        shift_dir = "toward_picked" if (pk_aft - pk_bef) < -EPSILON else "against_picked"
        before_regime = classify_picked_handicap_regime(pk_bef)

        pairs.append(
            (
                {
                    "outcome": out_bef,
                    "pnl": pnl_bef,
                    "odds": odds_bef,
                    "prob_novig": prob_bef,
                    "picked_line": pk_bef,
                },
                {
                    "outcome": out_aft,
                    "pnl": pnl_aft,
                    "odds": odds_aft,
                    "prob_novig": prob_aft,
                    "picked_line": pk_aft,
                },
                shift_dir,
                before_regime,
            )
        )

    return {
        "slippage_odds": float(slippage_odds),
        "skipped_missing_10m_row": skipped_missing_10m_row,
        "overall": _summarize_paired_shift_slice(pairs),
        "by_shift_direction": {
            d: _summarize_paired_shift_slice([p for p in pairs if p[2] == d])
            for d in ("toward_picked", "against_picked")
        },
        "by_before_regime": {
            rg: _summarize_paired_shift_slice([p for p in pairs if p[3] == rg])
            for rg in (HANDICAP_REGIME_LE_PLUS050, HANDICAP_REGIME_GE_PLUS075)
        },
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m src.analysis.prematch_drop",
        description=(
            "Analyze Pre-Match Asian Handicap odds drops in 3-point trajectory mode "
            "(PRE_5H -> PRE_1H -> PRE_10M, default) or 2-point cumulative mode "
            "(PRE_5H -> PRE_10M) with WIB (UTC+7) day_type stratification, fine-grained "
            "0.02/0.03 bins, and Poin 4 drop_vs_rise symmetry audit from Supabase or a local JSON dataset."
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
        "--day-type",
        choices=VALID_DAY_TYPES,
        default="all",
        help=(
            "WIB (UTC+7) day-type filter: 'all' (default), 'weekend' "
            "(Fri 12:00 - Mon 12:00 WIB), or 'normal_day' (Mon >12:00 - Fri <12:00 WIB)."
        ),
    )
    parser.add_argument(
        "--compare-day-types",
        action="store_true",
        help=(
            "Run full stratified overall vs weekend vs normal_day comparison with "
            "confounder controls (full_complete, prematch_only, events_count >= 200, "
            "Kitagawa decomposition, and Mantel-Haenszel test)."
        ),
    )
    parser.add_argument(
        "--include-fine-and-symmetry",
        action="store_true",
        help=(
            "Include Poin 3 fine-grained drop bins (0.02/0.03/pct/novig + 0.01 grid) "
            "and Poin 4 drop_vs_rise symmetry + Mantel-Haenszel confounder controls."
        ),
    )
    parser.add_argument(
        "--fine-bins",
        action="store_true",
        help="Include Poin 3 fine-grained drop bins (0.02/0.03/pct/novig + 0.01 grid).",
    )
    parser.add_argument(
        "--drop-rise-audit",
        action="store_true",
        help="Include Poin 4 drop_vs_rise symmetry analysis and Mantel-Haenszel confounder controls.",
    )
    parser.add_argument(
        "--completeness",
        choices=("prematch_eligible", "full_complete", "prematch_only", "all"),
        default="prematch_eligible",
        help=(
            "Dataset completeness filter when querying Supabase or filtering offline JSON: "
            "'prematch_eligible' (default: full_complete + prematch_only), "
            "'full_complete', 'prematch_only', or 'all'."
        ),
    )
    parser.add_argument(
        "--json-file",
        type=str,
        default=None,
        help="Optional local JSON file path (e.g., pipeline_state/dataset_prematch_fullweek.json). "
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
    want_fine = bool(args.include_fine_and_symmetry or args.fine_bins)
    want_sym = bool(args.include_fine_and_symmetry or args.drop_rise_audit)

    try:
        if args.mode == "trajectory":
            if args.json_file:
                include_fb = args.source in ("all", "1xbet_fallback")
                records, meta = load_trajectory_dataset_from_json(
                    args.json_file,
                    include_excluded_fallback=include_fb,
                )
                if args.completeness in ("full_complete", "prematch_only"):
                    records = [
                        r for r in records if r.get("dataset_completeness") == args.completeness
                    ]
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

            if args.compare_day_types:
                report = compare_day_types_trajectories(
                    matches=records,
                    score_source=args.source,
                    min_n_non_push=args.min_n,
                    total_external_api_override=ext_override,
                    include_fine_and_symmetry=(want_fine and want_sym),
                )
                if want_fine and "fine_grained_drops" not in report:
                    report["fine_grained_drops"] = analyze_fine_grained_drops(
                        matches=records,
                        score_source=args.source,
                        day_type="all",
                        include_day_type_scopes=True,
                        total_external_api_override=ext_override,
                    )
                if want_sym and "drop_vs_rise_symmetry" not in report:
                    report["drop_vs_rise_symmetry"] = analyze_drop_vs_rise_symmetry(
                        matches=records,
                        score_source=args.source,
                        day_type="all",
                        include_day_type_scopes=True,
                        total_external_api_override=ext_override,
                    )
                print(format_day_type_comparison_report(report, source_label=source_label))
            else:
                report = analyze_prematch_trajectories(
                    matches=records,
                    score_source=args.source,
                    min_n_non_push=args.min_n,
                    total_external_api_override=ext_override,
                    day_type=args.day_type,
                    include_fine_and_symmetry=(want_fine and want_sym),
                )
                if want_fine and "fine_grained_drops" not in report:
                    report["fine_grained_drops"] = analyze_fine_grained_drops(
                        matches=records,
                        score_source=args.source,
                        day_type=args.day_type,
                        include_day_type_scopes=(args.day_type == "all"),
                        total_external_api_override=ext_override,
                    )
                if want_sym and "drop_vs_rise_symmetry" not in report:
                    report["drop_vs_rise_symmetry"] = analyze_drop_vs_rise_symmetry(
                        matches=records,
                        score_source=args.source,
                        day_type=args.day_type,
                        include_day_type_scopes=(args.day_type == "all"),
                        total_external_api_override=ext_override,
                    )
                print(format_trajectory_terminal_report(report, source_label=source_label))
        else:
            if args.json_file:
                records, meta = load_dataset_from_json(args.json_file)
                if args.completeness in ("full_complete", "prematch_only"):
                    records = [
                        r for r in records if r.get("dataset_completeness") == args.completeness
                    ]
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

            if args.compare_day_types:
                report = {
                    "mode": "cumulative_day_type_comparison",
                    "score_source": args.source,
                    "overall": analyze_prematch_drops(
                        matches=records,
                        score_source=args.source,
                        min_n_non_push=args.min_n,
                        total_external_api_override=ext_override,
                        day_type="all",
                    ),
                    DAY_TYPE_WEEKEND: analyze_prematch_drops(
                        matches=records,
                        score_source=args.source,
                        min_n_non_push=args.min_n,
                        total_external_api_override=ext_override,
                        day_type=DAY_TYPE_WEEKEND,
                    ),
                    DAY_TYPE_NORMAL_DAY: analyze_prematch_drops(
                        matches=records,
                        score_source=args.source,
                        min_n_non_push=args.min_n,
                        total_external_api_override=ext_override,
                        day_type=DAY_TYPE_NORMAL_DAY,
                    ),
                }
                for scope_lbl, sub_rep in (
                    ("OVERALL", report["overall"]),
                    ("WEEKEND (WIB)", report[DAY_TYPE_WEEKEND]),
                    ("NORMAL_DAY (WIB)", report[DAY_TYPE_NORMAL_DAY]),
                ):
                    print(format_terminal_report(sub_rep, source_label=f"{source_label} [{scope_lbl}]"))
            else:
                report = analyze_prematch_drops(
                    matches=records,
                    score_source=args.source,
                    min_n_non_push=args.min_n,
                    total_external_api_override=ext_override,
                    day_type=args.day_type,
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
