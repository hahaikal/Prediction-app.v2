"""
Canonical Live Alert Rules (`LIVE_M20` & `GOAL_1_INSTANT`), Portfolio Aggregator (`P_LIVE_BD`),
3-Zone Execution Price Guardrails, Orthogonality Guardrails (`ANTI_L1`–`ANTI_L4`),
and Layer-2 Idempotent Persistence (Anti-`42P10`).

Implements the QA-validated Live Telegram Alert engine (`pipeline_state/02_model_matematika.md` §12
& `pipeline_state/03_validasi_qa.md` §12) with strict zero train-serve skew:

  1. `LIVE_S06` (`GOAL_1_INSTANT`, `["OPSI_D", "OPSI_B"]`) — *Pre-Match Valid Alert Buy-the-Dip*
     - Class: `LIVE_STRUCTURAL_OOS_CONFIRMED` · `LATENCY_SENSITIVE_POST_GOAL`
     - Nested sub-badges stored on ONE DB row (`analysis_factors.sub_triggers`):
       * `LIVE_M07_TIER_5_7` (`live_margin_tier in ('std_live_5_6', 'elevated_6_7')`)
       * `LIVE_M06_WEEKEND` (`day_type == 'weekend'`)
  2. `LIVE_M03` (`LIVE_M20`, `["OPSI_B"]`) — *Fade Sterile Favorite Dislocation >= 0.30*
     - Class: `LIVE_EXPLORATORY_DATA_MINED` · `HUMAN_STABLE`
     - Requires `abs(L_pre10) > EPSILON` (blocks DNB `0.00`), `skewed`, `tier_5_7`, `fade_side == pm_dog`.
  3. `LIVE_M02` (`GOAL_1_INSTANT`, `["OPSI_B"]`) — *Post-Goal Scorer Overreaction Dislocation >= 0.30*
     - Class: `LIVE_EXPLORATORY_DATA_MINED` · `LATENCY_SENSITIVE_POST_GOAL`
     - Requires `L_pre10 is not None` (ALLOWS DNB `0.00`!), `safe_minute >= 16`, `tier_5_7`, `fade_side == trail`.

Mode switches (`TELEGRAM_LIVE_MODE`):
  - `"OPSI_B_AND_D"` (default): evaluates `LIVE_M20` (`LIVE_M03`) + `GOAL_1_INSTANT` (`LIVE_S06`, `LIVE_M02`)
  - `"OPSI_D_ONLY"`           : skips `LIVE_M20` (`0` DB queries), evaluates `GOAL_1_INSTANT` (`LIVE_S06`)
  - `"DISABLED"`              : disables all live alert evaluation & Telegram dispatch (`0` DB queries)
"""

from __future__ import annotations

import copy
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from src.analysis.live_analysis import (
    classify_segment_rom_movement_group,
    compute_live_segment_drop_vs_rise,
)
from src.analysis.prematch_drop import (
    DAY_TYPE_WEEKEND,
    EPSILON,
    classify_day_type_wib,
    deduplicate_snapshot_rows,
    extract_wib_schedule_fields,
)
from src.config import parse_telegram_live_mode
from src.db.repository import DatabaseRepository
from src.rules.base import RuleSignal
from src.rules.prematch_alert_rules import (
    ANALYSIS_MODE_SINGLE_1XBET,
    PORTFOLIO_DECISION_NO_SIGNAL,
    PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT,
    PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
    PORTFOLIO_DECISION_SINGLE_SIGNAL,
    PREMATCH_ALERT_TRIGGER_CHECKPOINT,
    compute_picked_side_handicap,
)

# =============================================================================
# Canonical Live Rule, Mode, & Portfolio Constants
# =============================================================================

LIVE_ALERT_RULE_VERSION: str = "2.0.0-top3"
LIVE_ALERT_CHECKPOINT_M20: str = "LIVE_M20"
LIVE_ALERT_CHECKPOINT_G1: str = "GOAL_1_INSTANT"
LIVE_ALERT_CHECKPOINT_G2_INSTANT: str = "GOAL_2_INSTANT"
LIVE_ALERT_CHECKPOINT_G2_P10: str = "GOAL_2_PLUS_10"
LIVE_ALERT_CHECKPOINT_HT: str = "LIVE_HT"
LIVE_ALERT_CHECKPOINT_M50: str = "LIVE_M50"
LIVE_ALERT_EVAL_CHECKPOINTS: frozenset[str] = frozenset(
    {
        LIVE_ALERT_CHECKPOINT_G1,
        LIVE_ALERT_CHECKPOINT_G2_P10,
        LIVE_ALERT_CHECKPOINT_M50,
    }
)

LIVE_MODE_OPSI_B_AND_D: str = "OPSI_B_AND_D"
LIVE_MODE_OPSI_D_ONLY: str = "OPSI_D_ONLY"
LIVE_MODE_DISABLED: str = "DISABLED"

RULE_NAME_LIVE_E02: str = "LIVE_E02"
RULE_NAME_LIVE_M02: str = "LIVE_M02"
RULE_NAME_LIVE_E04: str = "LIVE_E04"
RULE_NAME_LIVE_S06: str = "LIVE_S06"
RULE_NAME_LIVE_M03: str = "LIVE_M03"

SUB_TRIGGER_LIVE_M07: str = "LIVE_M07_TIER_5_7"
SUB_TRIGGER_LIVE_M06: str = "LIVE_M06_WEEKEND"

LIVE_RULE_PRIORITY_ORDER: Tuple[str, ...] = (
    RULE_NAME_LIVE_E02,
    RULE_NAME_LIVE_M02,
    RULE_NAME_LIVE_E04,
)

OPTION_OPSI_D: str = "OPSI_D"
OPTION_OPSI_B: str = "OPSI_B"

LIVE_TIER_ULTRA_TIGHT: str = "ultra_tight_le5"
LIVE_TIER_STD_5_6: str = "std_live_5_6"
LIVE_TIER_ELEVATED_6_7: str = "elevated_6_7"
LIVE_TIER_SKEWED_GT7: str = "skewed_gt7"
LIVE_TIER_5_7_SET: frozenset[str] = frozenset({LIVE_TIER_STD_5_6, LIVE_TIER_ELEVATED_6_7})

LIVE_DISLOCATION_THRESHOLD: float = 0.30
LIVE_M02_MIN_MINUTE: int = 16

QA_SIGNAL_CLASS_STRUCTURAL_OOS: str = "LIVE_STRUCTURAL_OOS_CONFIRMED"
QA_SIGNAL_CLASS_EXPLORATORY_DATA_MINED: str = "LIVE_EXPLORATORY_DATA_MINED"
QA_SIGNAL_CLASS_EXPLORATORY_GRID: str = "LIVE_EXPLORATORY_GRID"

LATENCY_TIER_HUMAN_STABLE: str = "HUMAN_STABLE"
LATENCY_TIER_POST_GOAL: str = "LATENCY_SENSITIVE_POST_GOAL"

CAUTION_OPPOSITE_TO_PREMATCH_ALERT: str = "OPPOSITE_TO_PREMATCH_ALERT_CAUTION"
CAUTION_OPPOSITE_TO_PRIOR_M20: str = "OPPOSITE_TO_PRIOR_LIVE_M20_CAUTION"
CAUTION_TRIGGER_BELOW_IDEAL_FLOOR: str = "TRIGGER_BELOW_IDEAL_ODDS_FLOOR"

EXECUTION_ACTION_IDEAL: str = "AMBIL_IDEAL"
EXECUTION_ACTION_TOLERANSI_025: str = "AMBIL_TOLERANSI_025"
EXECUTION_ACTION_HARD_STOP: str = "HARD_STOP_SKIP"

_RULE_GUARDRAIL_PARAMS: Dict[str, Tuple[float, float]] = {
    RULE_NAME_LIVE_E02: (1.65, 0.10),
    RULE_NAME_LIVE_M02: (1.68, 0.10),
    RULE_NAME_LIVE_E04: (1.62, 0.08),
    RULE_NAME_LIVE_S06: (1.65, 0.10),
    RULE_NAME_LIVE_M03: (1.68, 0.08),
}
SHIFT_025_ODDS_FLOOR: float = 1.80
SHIFT_025_MAX_ODDS_DROP: float = 0.05

_GOAL_TAG_NUM_RE = re.compile(r"^GOAL_(\d+)_(INSTANT|PLUS_10|PLUS_15)$")

_DEFAULT_NULL_MINUTE_BY_TAG: Dict[str, float] = {
    "LIVE_M1": 1.0,
    "LIVE_M10": 10.0,
    "LIVE_M20": 20.0,
    "LIVE_HT": 45.0,
    "LIVE_M50": 50.0,
}

# =============================================================================
# Honest Historical Reference Benchmarks (`N = 2,205`, `02_model_matematika.md` §12.5)
# =============================================================================

HISTORICAL_LIVE_RULE_BENCHMARKS: Dict[str, Dict[str, Any]] = {
    RULE_NAME_LIVE_S06: {
        "benchmark_key": RULE_NAME_LIVE_S06,
        "rule_name": RULE_NAME_LIVE_S06,
        "sub_variant": None,
        "alias": "BUY_THE_DIP_PM_ALERT_G1",
        "qa_signal_class": QA_SIGNAL_CLASS_STRUCTURAL_OOS,
        "execution_latency_tier": LATENCY_TIER_POST_GOAL,
        "n_total_all": 39,
        "n_decided_all": 37,
        "eff_wr_all_pct": 78.38,
        "subbet_wr_all_pct": 80.56,
        "roi_all_pct": 47.35,
        "profit_all_units": 18.47,
        "wilson_95_ci_all_pct": [62.80, 88.61],
        "conservative_lcb_95_pct": 62.80,
        "max_drawdown_all_units": 2.00,
        "breakeven_odds_slip_all": 0.6368,
        "discovery": {
            "n_total": 21,
            "n_decided": 21,
            "eff_wr_pct": 78.57,
            "roi_pct": 50.74,
        },
        "holdout_oos": {
            "n_total": 18,
            "n_decided": 16,
            "eff_wr_pct": 78.12,
            "roi_pct": 43.40,
            "wilson_95_ci_pct": [53.69, 91.67],
        },
        "pure_post_v3_oos": {
            "n_total": 16,
            "n_decided": 14,
            "eff_wr_pct": 82.14,
            "roi_pct": 49.29,
            "wilson_95_ci_pct": [56.15, 94.29],
        },
        "warnings": {
            "low_sample_warning": True,
            "overfit_risk_warning": False,
            "data_snooping_warning": False,
            "refined_filter_caution": False,
        },
        "note_id": (
            "Induk Opsi D & B: Pre-Match Valid Alert tertinggal 0-1 di GOAL_1_INSTANT "
            "(Pure Post-v3 OOS 82.14%, n=14 dec; sampel kecil)."
        ),
    },
    "LIVE_S06_M07": {
        "benchmark_key": "LIVE_S06_M07",
        "rule_name": RULE_NAME_LIVE_S06,
        "sub_variant": SUB_TRIGGER_LIVE_M07,
        "alias": "BUY_THE_DIP_PM_ALERT_G1_TIER57",
        "qa_signal_class": QA_SIGNAL_CLASS_STRUCTURAL_OOS,
        "execution_latency_tier": LATENCY_TIER_POST_GOAL,
        "n_total_all": 24,
        "n_decided_all": 23,
        "eff_wr_all_pct": 84.78,
        "subbet_wr_all_pct": 86.67,
        "roi_all_pct": 59.24,
        "profit_all_units": 14.22,
        "wilson_95_ci_all_pct": [65.33, 94.28],
        "conservative_lcb_95_pct": 65.33,
        "max_drawdown_all_units": 1.00,
        "breakeven_odds_slip_all": 0.7291,
        "discovery": {
            "n_total": 13,
            "n_decided": 13,
            "eff_wr_pct": 80.77,
            "roi_pct": 56.72,
        },
        "holdout_oos": {
            "n_total": 11,
            "n_decided": 10,
            "eff_wr_pct": 90.00,
            "roi_pct": 62.22,
            "wilson_95_ci_pct": [59.58, 98.21],
        },
        "pure_post_v3_oos": {
            "n_total": 10,
            "n_decided": 9,
            "eff_wr_pct": 88.89,
            "roi_pct": 59.19,
            "wilson_95_ci_pct": [56.50, 98.01],
        },
        "warnings": {
            "low_sample_warning": True,
            "overfit_risk_warning": False,
            "data_snooping_warning": False,
            "refined_filter_caution": True,
        },
        "parent_rule_name": RULE_NAME_LIVE_S06,
        "parent_eff_wr_all_pct": 78.38,
        "parent_n_decided_all": 37,
        "parent_wilson_95_ci_all_pct": [62.80, 88.61],
        "note_id": (
            "Sub-tier M07 (margin live 5-7%): n=23 dec (OOS 90.00%, n=10); "
            "induk LIVE_S06 78.38% (n=37)."
        ),
    },
    "LIVE_S06_M06": {
        "benchmark_key": "LIVE_S06_M06",
        "rule_name": RULE_NAME_LIVE_S06,
        "sub_variant": SUB_TRIGGER_LIVE_M06,
        "alias": "BUY_THE_DIP_PM_ALERT_G1_WEEKEND",
        "qa_signal_class": QA_SIGNAL_CLASS_STRUCTURAL_OOS,
        "execution_latency_tier": LATENCY_TIER_POST_GOAL,
        "n_total_all": 33,
        "n_decided_all": 31,
        "eff_wr_all_pct": 82.26,
        "subbet_wr_all_pct": 83.61,
        "roi_all_pct": 53.49,
        "profit_all_units": 17.65,
        "wilson_95_ci_all_pct": [65.53, 91.88],
        "conservative_lcb_95_pct": 65.53,
        "max_drawdown_all_units": 2.00,
        "breakeven_odds_slip_all": 0.6922,
        "discovery": {
            "n_total": 17,
            "n_decided": 17,
            "eff_wr_pct": 82.35,
            "roi_pct": 56.41,
        },
        "holdout_oos": {
            "n_total": 16,
            "n_decided": 14,
            "eff_wr_pct": 82.14,
            "roi_pct": 50.38,
            "wilson_95_ci_pct": [56.15, 94.29],
        },
        "pure_post_v3_oos": {
            "n_total": 14,
            "n_decided": 12,
            "eff_wr_pct": 87.50,
            "roi_pct": 58.12,
            "wilson_95_ci_pct": [59.75, 97.06],
        },
        "warnings": {
            "low_sample_warning": True,
            "overfit_risk_warning": False,
            "data_snooping_warning": False,
            "refined_filter_caution": True,
        },
        "parent_rule_name": RULE_NAME_LIVE_S06,
        "parent_eff_wr_all_pct": 78.38,
        "parent_n_decided_all": 37,
        "parent_wilson_95_ci_all_pct": [62.80, 88.61],
        "note_id": (
            "Sub-tier M06 (Akhir Pekan WIB): n=31 dec (OOS 82.14%, n=14); "
            "induk LIVE_S06 78.38% (n=37)."
        ),
    },
    "LIVE_S06_M06_M07": {
        "benchmark_key": "LIVE_S06_M06_M07",
        "rule_name": RULE_NAME_LIVE_S06,
        "sub_variant": f"{SUB_TRIGGER_LIVE_M07}+{SUB_TRIGGER_LIVE_M06}",
        "alias": "BUY_THE_DIP_PM_ALERT_G1_WK_TIER57",
        "qa_signal_class": QA_SIGNAL_CLASS_STRUCTURAL_OOS,
        "execution_latency_tier": LATENCY_TIER_POST_GOAL,
        "n_total_all": 19,
        "n_decided_all": 18,
        "eff_wr_all_pct": 94.44,
        "subbet_wr_all_pct": 94.44,
        "roi_all_pct": 75.07,
        "profit_all_units": 14.26,
        "wilson_95_ci_all_pct": [74.24, 99.01],
        "conservative_lcb_95_pct": 74.24,
        "max_drawdown_all_units": 1.00,
        "breakeven_odds_slip_all": 0.8390,
        "discovery": {
            "n_total": 10,
            "n_decided": 10,
            "eff_wr_pct": 90.00,
            "roi_pct": 71.69,
        },
        "holdout_oos": {
            "n_total": 9,
            "n_decided": 8,
            "eff_wr_pct": 100.00,
            "roi_pct": 78.82,
            "wilson_95_ci_pct": [67.56, 100.00],
        },
        "pure_post_v3_oos": {
            "n_total": 8,
            "n_decided": 7,
            "eff_wr_pct": 100.00,
            "roi_pct": 77.11,
            "wilson_95_ci_pct": [64.57, 100.00],
        },
        "warnings": {
            "low_sample_warning": True,
            "overfit_risk_warning": False,
            "data_snooping_warning": False,
            "refined_filter_caution": True,
        },
        "parent_rule_name": RULE_NAME_LIVE_S06,
        "parent_eff_wr_all_pct": 78.38,
        "parent_n_decided_all": 37,
        "parent_wilson_95_ci_all_pct": [62.80, 88.61],
        "note_id": (
            "Sub-tier ganda M06+M07 (Weekend + margin 5-7%): 94.44% (n=18 dec, OOS 8/8); "
            "sampel kecil, induk LIVE_S06 78.38%."
        ),
    },
    RULE_NAME_LIVE_M03: {
        "benchmark_key": RULE_NAME_LIVE_M03,
        "rule_name": RULE_NAME_LIVE_M03,
        "sub_variant": None,
        "alias": "M20_FADE_FAV_DISLOC030_SKEW_T57",
        "qa_signal_class": QA_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        "execution_latency_tier": LATENCY_TIER_HUMAN_STABLE,
        "n_total_all": 65,
        "n_decided_all": 63,
        "eff_wr_all_pct": 73.02,
        "subbet_wr_all_pct": 75.41,
        "roi_all_pct": 37.17,
        "profit_all_units": 24.16,
        "wilson_95_ci_all_pct": [60.97, 82.42],
        "conservative_lcb_95_pct": 60.97,
        "max_drawdown_all_units": 2.00,
        "breakeven_odds_slip_all": 0.5252,
        "discovery": {
            "n_total": 38,
            "n_decided": 36,
            "eff_wr_pct": 73.61,
            "roi_pct": 38.82,
        },
        "holdout_oos": {
            "n_total": 27,
            "n_decided": 27,
            "eff_wr_pct": 72.22,
            "roi_pct": 34.84,
            "wilson_95_ci_pct": [53.41, 85.50],
        },
        "pure_post_v3_oos": {
            "n_total": 23,
            "n_decided": 23,
            "eff_wr_pct": 67.39,
            "roi_pct": 25.89,
            "wilson_95_ci_pct": [46.99, 82.81],
        },
        "warnings": {
            "low_sample_warning": False,
            "overfit_risk_warning": True,
            "data_snooping_warning": True,
            "refined_filter_caution": True,
        },
        "parent_rule_name": "LIVE_S05",
        "parent_eff_wr_all_pct": 67.98,
        "parent_n_decided_all": 89,
        "note_id": (
            "Opsi B (Menit 20 Stabil): subset tier_5_7 dari induk struktural "
            "LIVE_S05 (67.98%, n=89); filter eksplorasi."
        ),
    },
    RULE_NAME_LIVE_E02: {
        "benchmark_key": RULE_NAME_LIVE_E02,
        "rule_name": RULE_NAME_LIVE_E02,
        "sub_variant": None,
        "alias": "LIVE_E02_g2_p10_follow_rom_giving_drop",
        "dataset_n_matches": 2593,
        "qa_signal_class": QA_SIGNAL_CLASS_EXPLORATORY_GRID,
        "execution_latency_tier": LATENCY_TIER_POST_GOAL,
        "n_total_all": 86,
        "n_decided_all": 83,
        "eff_wr_all_pct": 65.66,
        "roi_all_pct": 29.62,
        "profit_all_units": 25.474,
        "wilson_95_ci_all_pct": [54.96, 74.98],
        "conservative_lcb_95_pct": 54.96,
        "le_plus_050": {"n_decided": 70, "eff_wr_pct": 65.00, "roi_pct": 27.42},
        "ge_plus_075": {"n_decided": 13, "eff_wr_pct": 69.23, "roi_pct": 41.98},
        "discovery": {
            "n_total": 37,
            "n_decided": 37,
            "eff_wr_pct": 66.22,
            "roi_pct": 27.43,
        },
        "holdout_oos": {
            "n_total": 49,
            "n_decided": 46,
            "eff_wr_pct": 65.22,
            "roi_pct": 31.28,
            "wilson_95_ci_pct": [50.77, 77.32],
        },
        "pure_post_v3_oos": {
            "n_total": 44,
            "n_decided": 41,
            "eff_wr_pct": 67.07,
            "roi_pct": 32.94,
            "wilson_95_ci_pct": [51.78, 79.44],
        },
        "warnings": {
            "low_sample_warning": False,
            "overfit_risk_warning": True,
            "data_snooping_warning": True,
            "refined_filter_caution": True,
        },
        "note_id": (
            "Top-1 Live Clean v5 (GOAL_2_PLUS_10): follow rom_giving_drop di G2->G2+10 "
            "(Pure Post-v3 OOS 67.07% n=41; +32.94% ROI)."
        ),
    },
    RULE_NAME_LIVE_E04: {
        "benchmark_key": RULE_NAME_LIVE_E04,
        "rule_name": RULE_NAME_LIVE_E04,
        "sub_variant": None,
        "alias": "LIVE_E04_ht_m50_follow_rom_rec_012_015",
        "dataset_n_matches": 2593,
        "qa_signal_class": QA_SIGNAL_CLASS_EXPLORATORY_GRID,
        "execution_latency_tier": LATENCY_TIER_HUMAN_STABLE,
        "n_total_all": 35,
        "n_decided_all": 35,
        "eff_wr_all_pct": 67.14,
        "roi_all_pct": 35.98,
        "profit_all_units": 12.5935,
        "wilson_95_ci_all_pct": [50.58, 80.32],
        "conservative_lcb_95_pct": 50.58,
        "le_plus_050": {"n_decided": 12, "eff_wr_pct": 58.33, "roi_pct": 21.05},
        "ge_plus_075": {"n_decided": 23, "eff_wr_pct": 71.74, "roi_pct": 43.77},
        "discovery": {
            "n_total": 14,
            "n_decided": 14,
            "eff_wr_pct": 71.43,
            "roi_pct": 39.05,
        },
        "holdout_oos": {
            "n_total": 21,
            "n_decided": 21,
            "eff_wr_pct": 64.29,
            "roi_pct": 33.94,
            "wilson_95_ci_pct": [43.11, 81.05],
        },
        "pure_post_v3_oos": {
            "n_total": 21,
            "n_decided": 21,
            "eff_wr_pct": 64.29,
            "roi_pct": 33.94,
            "wilson_95_ci_pct": [43.11, 81.05],
        },
        "warnings": {
            "low_sample_warning": False,
            "overfit_risk_warning": True,
            "data_snooping_warning": True,
            "refined_filter_caution": True,
        },
        "note_id": (
            "Top-3 Live Clean v5 (LIVE_M50): follow rom_receiving_drop (0.12, 0.15] di HT->M50 "
            "(OOS 64.29% n=21; +33.94% ROI)."
        ),
    },
    RULE_NAME_LIVE_M02: {
        "benchmark_key": RULE_NAME_LIVE_M02,
        "rule_name": RULE_NAME_LIVE_M02,
        "sub_variant": None,
        "alias": "G1_FADE_DISLOC030_MIN16_TRAIL_T57",
        "dataset_n_matches": 2593,
        "qa_signal_class": QA_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        "execution_latency_tier": LATENCY_TIER_POST_GOAL,
        "n_total_all": 59,
        "n_decided_all": 57,
        "eff_wr_all_pct": 64.91,
        "subbet_wr_all_pct": 67.86,
        "roi_all_pct": 23.21,
        "profit_all_units": 13.6935,
        "wilson_95_ci_all_pct": [51.94, 76.00],
        "conservative_lcb_95_pct": 51.94,
        "max_drawdown_all_units": 2.06,
        "breakeven_odds_slip_all": 0.5775,
        "le_plus_050": {"n_decided": 3, "eff_wr_pct": 100.00, "roi_pct": 84.63},
        "ge_plus_075": {"n_decided": 54, "eff_wr_pct": 62.96, "roi_pct": 19.92},
        "discovery": {
            "n_total": 19,
            "n_decided": 19,
            "eff_wr_pct": 68.42,
            "roi_pct": 27.43,
        },
        "holdout_oos": {
            "n_total": 40,
            "n_decided": 38,
            "eff_wr_pct": 63.16,
            "roi_pct": 21.21,
            "wilson_95_ci_pct": [47.28, 76.62],
        },
        "pure_post_v3_oos": {
            "n_total": 38,
            "n_decided": 36,
            "eff_wr_pct": 61.11,
            "roi_pct": 17.47,
            "wilson_95_ci_pct": [44.86, 75.22],
        },
        "warnings": {
            "low_sample_warning": False,
            "overfit_risk_warning": True,
            "data_snooping_warning": True,
            "refined_filter_caution": True,
        },
        "parent_rule_name": "LIVE_S02",
        "parent_eff_wr_all_pct": 56.21,
        "parent_n_decided_all": 612,
        "note_id": (
            "Top-2 Live Clean v5 (GOAL_1_INSTANT min>=16 tier 5-7%): fade disloc>=0.30 ke sisi tertinggal "
            "(ALL 64.91% n=57; OOS 63.16% n=38)."
        ),
    },
    "LIVE_CONFLUENCE_S06_M02": {
        "benchmark_key": "LIVE_CONFLUENCE_S06_M02",
        "rule_name": PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
        "sub_variant": None,
        "alias": "G1_DOUBLE_CONFLUENCE_S06_M02",
        "qa_signal_class": QA_SIGNAL_CLASS_STRUCTURAL_OOS,
        "execution_latency_tier": LATENCY_TIER_POST_GOAL,
        "n_total_all": 2,
        "n_decided_all": 2,
        "eff_wr_all_pct": 100.00,
        "subbet_wr_all_pct": 100.00,
        "roi_all_pct": 89.50,
        "profit_all_units": 1.79,
        "wilson_95_ci_all_pct": [34.24, 100.00],
        "conservative_lcb_95_pct": 34.24,
        "max_drawdown_all_units": 0.00,
        "breakeven_odds_slip_all": 0.8950,
        "discovery": {
            "n_total": 2,
            "n_decided": 2,
            "eff_wr_pct": 100.00,
            "roi_pct": 89.50,
        },
        "holdout_oos": {
            "n_total": 0,
            "n_decided": 0,
            "eff_wr_pct": 0.0,
            "roi_pct": 0.0,
            "wilson_95_ci_pct": [0.0, 0.0],
        },
        "pure_post_v3_oos": {
            "n_total": 0,
            "n_decided": 0,
            "eff_wr_pct": 0.0,
            "roi_pct": 0.0,
            "wilson_95_ci_pct": [0.0, 0.0],
        },
        "warnings": {
            "low_sample_warning": True,
            "overfit_risk_warning": False,
            "data_snooping_warning": False,
            "refined_filter_caution": True,
        },
        "parent_rule_name": f"{RULE_NAME_LIVE_S06}+{RULE_NAME_LIVE_M02}",
        "note_id": (
            "Konfluensi searah LIVE_S06 + LIVE_M02 di GOAL_1_INSTANT "
            "(historis 2/2 menang, +89.50% ROI; sampel mikro N=2)."
        ),
    },
}


# =============================================================================
# Mode Normalization & Primitive Utilities
# =============================================================================


def parse_live_alert_mode(
    raw_mode: Optional[str],
    default: str = LIVE_MODE_OPSI_B_AND_D,
) -> str:
    """
    Normalize `TELEGRAM_LIVE_MODE` case-insensitively to one of:
      - `"OPSI_B_AND_D"` (default)
      - `"OPSI_D_ONLY"`
      - `"DISABLED"`
    """
    return parse_telegram_live_mode(raw_mode, default=default)


def _normalize_zero(val: float, digits: int = 2) -> float:
    rounded = round(float(val), digits)
    return 0.0 if abs(rounded) <= EPSILON else rounded


def _safe_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _safe_float(val: Any) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _opposite_side(side: Optional[str]) -> Optional[str]:
    if side == "home":
        return "away"
    if side == "away":
        return "home"
    return None


def classify_live_margin_tier(margin_pct: float) -> str:
    """
    Classify live bookmaker vig/margin percentage using IEEE-754 `EPSILON = 1e-9`:
      - `m <= 5.0 + EPSILON`              -> `'ultra_tight_le5'`
      - `5.0 + EPSILON < m <= 6.0 + EPS`  -> `'std_live_5_6'`
      - `6.0 + EPSILON < m <= 7.0 + EPS`  -> `'elevated_6_7'`
      - `m > 7.0 + EPSILON`               -> `'skewed_gt7'`
    """
    m = float(margin_pct)
    if m <= 5.0 + EPSILON:
        return LIVE_TIER_ULTRA_TIGHT
    if m <= 6.0 + EPSILON:
        return LIVE_TIER_STD_5_6
    if m <= 7.0 + EPSILON:
        return LIVE_TIER_ELEVATED_6_7
    return LIVE_TIER_SKEWED_GT7


def _row_odds_diff(row: Mapping[str, Any]) -> float:
    raw = _safe_float(row.get("odds_diff"))
    if raw is not None:
        return raw
    oh = _safe_float(row.get("odds_home"))
    oa = _safe_float(row.get("odds_away"))
    if oh is not None and oa is not None:
        return abs(oh - oa)
    return 999.0


def select_deduped_main_line_row(
    snapshots: Sequence[Mapping[str, Any]],
    const_id: int,
    checkpoint_tag: str,
) -> Optional[Dict[str, Any]]:
    """
    Deterministically deduplicate `odds_snapshots` for `(const_id, checkpoint_tag)` by
    picking the latest `captured_at` batch and selecting the `main_balanced_line` row:
      1. Unique row with `is_main_balanced == True` (tie-broken by `(odds_diff, abs(handicap_line))`).
      2. Deterministic fallback: `min(batch, key=lambda r: (odds_diff, abs(handicap_line)))`.
    """
    if not snapshots:
        return None
    cid = int(const_id)
    normalized_rows: List[Dict[str, Any]] = []
    for raw in snapshots:
        row_tag = str(raw.get("checkpoint_tag") or "")
        if row_tag != checkpoint_tag:
            continue
        row_cid = raw.get("const_id")
        if row_cid is not None and int(row_cid) != cid:
            continue
        copied = dict(raw)
        copied.setdefault("const_id", cid)
        normalized_rows.append(copied)

    if not normalized_rows:
        return None

    deduped_map = deduplicate_snapshot_rows(normalized_rows)
    batch = deduped_map.get((cid, checkpoint_tag))
    if not batch:
        return None

    flagged = [r for r in batch if bool(r.get("is_main_balanced"))]
    candidates = flagged if flagged else batch
    selected = min(
        candidates,
        key=lambda r: (_row_odds_diff(r), abs(float(r["handicap_line"]))),
    )
    return dict(selected)


# =============================================================================
# 3-Zone Execution Price Guardrails (`02_model_matematika.md` §12.3 & QA §12.3)
# =============================================================================


@dataclass(frozen=True)
class ExecutionPriceGuardrails:
    """Closed-form 3-zone live execution price guardrails with anti-contradiction floor flag."""

    rule_name: str
    picked_side_handicap: float
    odds_at_trigger: float
    min_acceptable_picked_handicap: float
    hard_stop_picked_handicap: float
    min_acceptable_odds: float
    min_odds_at_min_line: float
    hard_odds_floor: float
    max_odds_drop_same_line: float
    trigger_below_ideal_floor: bool

    def evaluate_market_quote(
        self,
        market_picked_handicap: float,
        market_odds: float,
    ) -> str:
        """
        Evaluate a live market quote `(h_pick_mkt, O_mkt)` against the 3-zone policy:
          - `'AMBIL_IDEAL'`         : `h >= h_0 - eps` AND `O >= min_acceptable_odds - eps`
          - `'AMBIL_TOLERANSI_025'` : `|h - (h_0 - 0.25)| <= eps` AND `O >= min_odds_at_min_line - eps`
          - `'HARD_STOP_SKIP'`      : otherwise (line shifted >= 0.50 or odds below floor)
        """
        h_mkt = float(market_picked_handicap)
        o_mkt = float(market_odds)
        if (
            h_mkt >= self.picked_side_handicap - EPSILON
            and o_mkt >= self.min_acceptable_odds - EPSILON
        ):
            return EXECUTION_ACTION_IDEAL
        if (
            abs(h_mkt - self.min_acceptable_picked_handicap) <= EPSILON
            and o_mkt >= self.min_odds_at_min_line - EPSILON
        ):
            return EXECUTION_ACTION_TOLERANSI_025
        return EXECUTION_ACTION_HARD_STOP

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_name": self.rule_name,
            "picked_side_handicap": self.picked_side_handicap,
            "odds_at_trigger": self.odds_at_trigger,
            "min_acceptable_picked_handicap": self.min_acceptable_picked_handicap,
            "hard_stop_picked_handicap": self.hard_stop_picked_handicap,
            "min_acceptable_odds": self.min_acceptable_odds,
            "min_odds_at_min_line": self.min_odds_at_min_line,
            "hard_odds_floor": self.hard_odds_floor,
            "max_odds_drop_same_line": self.max_odds_drop_same_line,
            "trigger_below_ideal_floor": self.trigger_below_ideal_floor,
        }


def compute_execution_price_guardrails(
    picked_side_handicap: float,
    odds_at_trigger: float,
    primary_rule_name: str,
) -> ExecutionPriceGuardrails:
    """
    Compute deterministic 3-zone execution price guardrails (`02_model_matematika.md` §12.3.B):
      - `min_acceptable_picked_handicap = round(picked_hdp - 0.25, 2)`
      - `hard_stop_picked_handicap      = round(picked_hdp - 0.50, 2)`
      - `min_acceptable_odds            = round(max(O_floor(r), O_0 - dO_max(r)), 2)`
      - `min_odds_at_min_line           = round(max(1.80, O_0 - 0.05), 2)`
      - `trigger_below_ideal_floor      = (O_0 < min_acceptable_odds - EPSILON)`
    """
    h0 = _normalize_zero(picked_side_handicap, 2)
    o0 = round(float(odds_at_trigger), 4)
    hard_floor, max_drop = _RULE_GUARDRAIL_PARAMS.get(primary_rule_name, (1.68, 0.10))

    min_hdp = _normalize_zero(h0 - 0.25, 2)
    stop_hdp = _normalize_zero(h0 - 0.50, 2)
    min_odds_ideal = round(max(hard_floor, o0 - max_drop), 2)
    min_odds_shift = round(max(SHIFT_025_ODDS_FLOOR, o0 - SHIFT_025_MAX_ODDS_DROP), 2)
    below_floor = bool(o0 < min_odds_ideal - EPSILON)

    return ExecutionPriceGuardrails(
        rule_name=primary_rule_name,
        picked_side_handicap=h0,
        odds_at_trigger=o0,
        min_acceptable_picked_handicap=min_hdp,
        hard_stop_picked_handicap=stop_hdp,
        min_acceptable_odds=min_odds_ideal,
        min_odds_at_min_line=min_odds_shift,
        hard_odds_floor=hard_floor,
        max_odds_drop_same_line=max_drop,
        trigger_below_ideal_floor=below_floor,
    )


# =============================================================================
# 2-Layer Pre-Match Alert Context Lookup & Prior LIVE_M20 Recovery
# =============================================================================


def resolve_prematch_alert_context(
    tracking_state: Optional[Mapping[str, Any]] = None,
    existing_rule_evaluations: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    2-Layer O(1) lookup for Pre-Match Alert (`PRE_10M`) validity without re-evaluating Pre-Match rules:
      - Layer 1 (RAM `tracking_state`): reads `prematch_alert_decision`, `prematch_alert_side`,
        `prematch_alert_rules`, `prematch_line_at_trigger_home`, `prematch_odds_at_trigger`.
      - Layer 2 (In-flight pre-upgrade fallback): ONLY when `tracking_state` indicates a valid
        Pre-Match alert (`SINGLE_SIGNAL` / `SAME_SIDE_CONFLUENCE`) without `prematch_alert_side`
        (or when `tracking_state` has no `prematch_alert_decision` key and `existing_rule_evaluations`
        is supplied), reads `predicted_side` from non-suppressed `triggered_checkpoint == 'PRE_10M'`
        rows in `public.rule_evaluations`.
    """
    state = tracking_state if isinstance(tracking_state, Mapping) else {}
    raw_dec = state.get("prematch_alert_decision")
    raw_rules = [str(r) for r in (state.get("prematch_alert_rules") or []) if r]
    raw_side = state.get("prematch_alert_side")
    side_str = str(raw_side).lower().strip() if isinstance(raw_side, str) else None
    if side_str not in ("home", "away"):
        side_str = None

    line_home = _safe_float(state.get("prematch_line_at_trigger_home"))
    odds_trig = _safe_float(state.get("prematch_odds_at_trigger"))

    valid_decisions = (
        PORTFOLIO_DECISION_SINGLE_SIGNAL,
        PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
    )

    # Layer 1 fast path: explicitly non-valid decision in RAM (`~93.7%` of matches)
    if raw_dec is not None and str(raw_dec) not in valid_decisions:
        return {
            "is_valid": False,
            "decision": str(raw_dec),
            "rules": raw_rules,
            "side": None,
            "line_at_trigger_home": line_home,
            "odds_at_trigger": odds_trig,
            "resolved_via": "tracking_state",
        }

    # Layer 1 fast path: valid decision AND side already recorded in RAM
    if raw_dec in valid_decisions and side_str in ("home", "away"):
        return {
            "is_valid": True,
            "decision": str(raw_dec),
            "rules": raw_rules,
            "side": side_str,
            "line_at_trigger_home": line_home,
            "odds_at_trigger": odds_trig,
            "resolved_via": "tracking_state",
        }

    # Layer 2 fallback: inspect non-suppressed `PRE_10M` rows in `rule_evaluations`
    if existing_rule_evaluations:
        pm_rows = [
            row
            for row in existing_rule_evaluations
            if str(row.get("triggered_checkpoint") or "") == PREMATCH_ALERT_TRIGGER_CHECKPOINT
            and not bool((row.get("analysis_factors") or {}).get("conflict_suppressed"))
            and str(row.get("predicted_side") or "").lower().strip() in ("home", "away")
        ]
        if pm_rows:
            unique_sides = {
                str(r["predicted_side"]).lower().strip() for r in pm_rows
            }
            if len(unique_sides) == 1:
                resolved_side = next(iter(unique_sides))
                resolved_rules = [str(r.get("rule_name") or "") for r in pm_rows if r.get("rule_name")]
                resolved_dec = (
                    str(raw_dec)
                    if raw_dec in valid_decisions
                    else (
                        PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE
                        if len(pm_rows) >= 2
                        else PORTFOLIO_DECISION_SINGLE_SIGNAL
                    )
                )
                first_row = pm_rows[0]
                return {
                    "is_valid": True,
                    "decision": resolved_dec,
                    "rules": resolved_rules or raw_rules,
                    "side": resolved_side,
                    "line_at_trigger_home": (
                        line_home
                        if line_home is not None
                        else _safe_float(first_row.get("line_at_trigger"))
                    ),
                    "odds_at_trigger": (
                        odds_trig
                        if odds_trig is not None
                        else _safe_float(first_row.get("odds_at_trigger"))
                    ),
                    "resolved_via": "rule_evaluations_fallback",
                }

    return {
        "is_valid": False,
        "decision": str(raw_dec) if raw_dec is not None else PORTFOLIO_DECISION_NO_SIGNAL,
        "rules": raw_rules,
        "side": None,
        "line_at_trigger_home": line_home,
        "odds_at_trigger": odds_trig,
        "resolved_via": "none",
    }


def recover_prior_live_m20_summary(
    tracking_state: Optional[Mapping[str, Any]] = None,
    existing_rule_evaluations: Optional[Sequence[Mapping[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Read prior `LIVE_M20` alert summary from `tracking_state['live_alert_summary_m20']`
    with crash-recovery fallback to `rule_evaluations` (`triggered_checkpoint == 'LIVE_M20'`).
    """
    if isinstance(tracking_state, Mapping):
        raw_sum = tracking_state.get("live_alert_summary_m20")
        if isinstance(raw_sum, Mapping) and raw_sum.get("predicted_side") in ("home", "away"):
            return dict(raw_sum)

    if existing_rule_evaluations:
        m20_rows = [
            row
            for row in existing_rule_evaluations
            if str(row.get("triggered_checkpoint") or "") == LIVE_ALERT_CHECKPOINT_M20
            and not bool((row.get("analysis_factors") or {}).get("conflict_suppressed"))
            and str(row.get("predicted_side") or "").lower().strip() in ("home", "away")
        ]
        if m20_rows:
            unique_sides = {str(r["predicted_side"]).lower().strip() for r in m20_rows}
            if len(unique_sides) == 1:
                first = m20_rows[0]
                side = next(iter(unique_sides))
                line_h = float(first["line_at_trigger"])
                af = first.get("analysis_factors") if isinstance(first.get("analysis_factors"), Mapping) else {}
                return {
                    "rules": [str(r.get("rule_name") or "") for r in m20_rows if r.get("rule_name")],
                    "predicted_side": side,
                    "line_at_trigger_home": round(line_h, 2),
                    "picked_side_handicap": compute_picked_side_handicap(line_h, side),
                    "odds_at_trigger": round(float(first["odds_at_trigger"]), 4),
                    "match_minute": _safe_int(af.get("match_minute")),
                    "score_str": str(af.get("score_str") or "0-0"),
                    "matched_options": list(af.get("matched_options") or [OPTION_OPSI_B]),
                    "telegram_sent": bool(af.get("telegram_sent", False)),
                }
    return None


# =============================================================================
# Zero Train-Serve Skew Feature Derivation (`02_model_matematika.md` §12.1)
# =============================================================================


def _extract_first_goal_minute(
    match: Mapping[str, Any],
    goal_events: Optional[Sequence[Mapping[str, Any]]] = None,
    tracking_state: Optional[Mapping[str, Any]] = None,
) -> Optional[int]:
    const_id = _safe_int(match.get("const_id"))
    if goal_events:
        for ge in goal_events:
            ge_cid = _safe_int(ge.get("const_id"))
            if const_id is not None and ge_cid is not None and ge_cid != const_id:
                continue
            if _safe_int(ge.get("goal_number")) == 1:
                m_val = _safe_int(ge.get("minute_scored"))
                if m_val is not None:
                    return m_val
    if isinstance(tracking_state, Mapping):
        m_val = _safe_int(tracking_state.get("first_goal_minute"))
        if m_val is not None:
            return m_val
    return _safe_int(match.get("first_goal_minute"))


def _compute_m_eff_for_tau(
    checkpoint_tag: str,
    cp_match_minute: Optional[int],
    first_goal_minute: Optional[int],
) -> float:
    """Resolve effective minute `m_eff` strictly matching `dataset_live_full.json`."""
    if cp_match_minute is not None:
        return float(cp_match_minute)
    if checkpoint_tag in _DEFAULT_NULL_MINUTE_BY_TAG:
        return _DEFAULT_NULL_MINUTE_BY_TAG[checkpoint_tag]
    m_goal = _GOAL_TAG_NUM_RE.match(checkpoint_tag)
    if m_goal:
        suffix = m_goal.group(2)
        base_g = float(first_goal_minute) if first_goal_minute is not None else 1.0
        if suffix == "INSTANT":
            return base_g
        if suffix == "PLUS_10":
            return base_g + 10.0
        if suffix == "PLUS_15":
            return base_g + 15.0
    return 1.0


def _compute_is_score_synced(
    checkpoint_tag: str,
    score_home: int,
    score_away: int,
) -> Optional[bool]:
    m_goal = _GOAL_TAG_NUM_RE.match(checkpoint_tag)
    if not m_goal:
        return None
    goal_num = int(m_goal.group(1))
    return (int(score_home) + int(score_away)) >= goal_num


def derive_live_checkpoint_features(
    match: Mapping[str, Any],
    checkpoint_tag: str,
    snapshots: Sequence[Mapping[str, Any]],
    *,
    goal_events: Optional[Sequence[Mapping[str, Any]]] = None,
    tracking_state: Optional[Mapping[str, Any]] = None,
    existing_rule_evaluations: Optional[Sequence[Mapping[str, Any]]] = None,
    prematch_context: Optional[Mapping[str, Any]] = None,
    prior_live_m20_alert: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Derive all live checkpoint features directly from raw `odds_snapshots` (`PRE_10M` &
    `checkpoint_tag`), `goal_events`, and `tracking_state` with ZERO train-serve skew:

      - Anti-VAR-leak guarantee (`cid = 397207802`): `(score_home, score_away, match_minute)`
        are read STRICTLY from the saved `odds_snapshots` row (`gameEvents` post-retry),
        NEVER from pre-retry `LiveFeed` variables.
      - Null-safe `match_minute` (`cid = 396715177`): separates `safe_minute: Optional[int]`
        (used for `M02` `safe_minute >= 16`) from `m_eff: float` (used for `tau_t`).
      - Rounding parity (`0 / 13,645` mismatches): `tau_t = round(max(0.05, (90 - min(m_eff, 85)) / 90), 4)`
        is rounded to 4 decimals BEFORE multiplying by `L_pre10`.
    """
    if match.get("const_id") is None:
        return None
    const_id = int(match["const_id"])

    live_main = select_deduped_main_line_row(snapshots, const_id, checkpoint_tag)
    if live_main is None:
        return None

    pre10_main = select_deduped_main_line_row(snapshots, const_id, PREMATCH_ALERT_TRIGGER_CHECKPOINT)

    # Strictly from `odds_snapshots` post-retry row (Mandate #4 Anti-VAR-Leak)
    score_home = _safe_int(live_main.get("score_home"))
    score_away = _safe_int(live_main.get("score_away"))
    if score_home is None:
        score_home = 0
    if score_away is None:
        score_away = 0
    cp_match_minute = _safe_int(live_main.get("match_minute"))
    first_goal_minute = _extract_first_goal_minute(
        match=match,
        goal_events=goal_events,
        tracking_state=tracking_state,
    )

    safe_minute: Optional[int] = (
        cp_match_minute if cp_match_minute is not None else first_goal_minute
    )
    m_eff = _compute_m_eff_for_tau(checkpoint_tag, cp_match_minute, first_goal_minute)
    rem_time_fraction = round(max(0.05, (90.0 - min(m_eff, 85.0)) / 90.0), 4)

    live_line_home = _safe_float(live_main.get("handicap_line"))
    odds_home = _safe_float(live_main.get("odds_home"))
    odds_away = _safe_float(live_main.get("odds_away"))
    margin_pct = _safe_float(live_main.get("margin_pct"))
    if live_line_home is None or odds_home is None or odds_away is None:
        return None
    if margin_pct is None:
        margin_pct = round(((1.0 / odds_home) + (1.0 / odds_away) - 1.0) * 100.0, 4)

    live_margin_tier = classify_live_margin_tier(margin_pct)
    live_rom_line_home = round(live_line_home + float(score_home - score_away), 4)
    if abs(live_rom_line_home) <= EPSILON:
        live_rom_line_home = 0.0

    # Pre-Match `PRE_10M` anchor
    pre_10m_line_home: Optional[float] = None
    pre_10m_balance_label: Optional[str] = None
    prematch_favorite_side: Optional[str] = None
    prematch_underdog_side: Optional[str] = None
    expected_rem_line_home: Optional[float] = None
    line_dislocation_home: Optional[float] = None
    fade_side: Optional[str] = None

    if pre10_main is not None:
        pre_10m_line_home = _safe_float(pre10_main.get("handicap_line"))
        raw_bal = pre10_main.get("market_balance_label")
        pre_10m_balance_label = str(raw_bal) if raw_bal is not None else None
        if pre_10m_line_home is not None:
            if abs(pre_10m_line_home) <= EPSILON:
                pre_10m_line_home = 0.0
                prematch_favorite_side = "dnb"
                prematch_underdog_side = None
            elif pre_10m_line_home < 0.0:
                prematch_favorite_side = "home"
                prematch_underdog_side = "away"
            else:
                prematch_favorite_side = "away"
                prematch_underdog_side = "home"

            expected_rem_line_home = round(rem_time_fraction * pre_10m_line_home, 4)
            if abs(expected_rem_line_home) <= EPSILON:
                expected_rem_line_home = 0.0
            line_dislocation_home = round(live_rom_line_home - expected_rem_line_home, 4)
            if abs(line_dislocation_home) <= EPSILON:
                line_dislocation_home = 0.0
                fade_side = None
            elif line_dislocation_home < 0.0:
                fade_side = "away"
            else:
                fade_side = "home"

    # Goal-sync & leading/trailing side
    is_score_synced = _compute_is_score_synced(checkpoint_tag, score_home, score_away)
    if score_home > score_away:
        leading_side: Optional[str] = "home"
        trailing_side: Optional[str] = "away"
    elif score_away > score_home:
        leading_side = "away"
        trailing_side = "home"
    else:
        leading_side = None
        trailing_side = None

    # WIB calendar regime
    wib_fields = extract_wib_schedule_fields(match.get("kickoff_ts"))
    day_type = wib_fields.get("day_type") or match.get("day_type")
    if day_type is None and match.get("kickoff_ts"):
        try:
            day_type = classify_day_type_wib(match["kickoff_ts"])
        except ValueError:
            day_type = None

    # Pre-Match alert context (Layer 1 RAM + optional Layer 2 fallback)
    if prematch_context is not None:
        pm_ctx = dict(prematch_context)
    else:
        pm_ctx = resolve_prematch_alert_context(
            tracking_state=tracking_state,
            existing_rule_evaluations=existing_rule_evaluations,
        )

    # Prior LIVE_M20 summary if relevant
    m20_summary = (
        dict(prior_live_m20_alert)
        if isinstance(prior_live_m20_alert, Mapping)
        else recover_prior_live_m20_summary(
            tracking_state=tracking_state,
            existing_rule_evaluations=existing_rule_evaluations,
        )
    )

    return {
        "const_id": const_id,
        "checkpoint_tag": checkpoint_tag,
        "captured_at": live_main.get("captured_at"),
        "league_name": match.get("league_name"),
        "country_name": match.get("country_name"),
        "home_team": str(match.get("home_team") or ""),
        "away_team": str(match.get("away_team") or ""),
        "kickoff_ts": match.get("kickoff_ts"),
        "kickoff_wib": wib_fields.get("kickoff_wib") or match.get("kickoff_wib"),
        "weekday_wib_id": wib_fields.get("weekday_wib_id") or match.get("weekday_wib_id"),
        "day_type": day_type,
        "events_count": match.get("events_count"),
        "score_home": score_home,
        "score_away": score_away,
        "score_str": f"{score_home}-{score_away}",
        "cp_match_minute": cp_match_minute,
        "first_goal_minute": first_goal_minute,
        "safe_minute": safe_minute,
        "m_eff": m_eff,
        "rem_time_fraction": rem_time_fraction,
        "is_score_synced_with_goal_tag": is_score_synced,
        "leading_side": leading_side,
        "trailing_side": trailing_side,
        "live_main_line_home": _normalize_zero(live_line_home, 2),
        "live_odds_home": round(odds_home, 4),
        "live_odds_away": round(odds_away, 4),
        "live_margin_pct": round(margin_pct, 4),
        "live_margin_tier": live_margin_tier,
        "live_market_balance_label": live_main.get("market_balance_label"),
        "market_source": str(live_main.get("market_source") or "std_hdp"),
        "live_rest_of_match_line_home": live_rom_line_home,
        "pre_10m_main_line_home": pre_10m_line_home,
        "pre_10m_main_balance_label": pre_10m_balance_label,
        "prematch_favorite_side": prematch_favorite_side,
        "prematch_underdog_side": prematch_underdog_side,
        "expected_rem_line_linear_home": expected_rem_line_home,
        "line_dislocation_home": line_dislocation_home,
        "fade_side": fade_side,
        "prematch_alert_context": pm_ctx,
        "prior_live_m20_alert": m20_summary if checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1 else None,
    }


def _deduped_tag_batch(
    snapshots: Sequence[Mapping[str, Any]],
    const_id: int,
    checkpoint_tag: str,
) -> Optional[List[Dict[str, Any]]]:
    rows = [
        dict(r, const_id=const_id)
        for r in snapshots
        if str(r.get("checkpoint_tag") or "") == checkpoint_tag
        and (r.get("const_id") is None or int(r["const_id"]) == const_id)
    ]
    if not rows:
        return None
    return deduplicate_snapshot_rows(rows).get((const_id, checkpoint_tag))


def derive_live_segment_features(
    match: Mapping[str, Any],
    from_tag: str,
    to_tag: str,
    snapshots: Sequence[Mapping[str, Any]],
    *,
    goal_events: Optional[Sequence[Mapping[str, Any]]] = None,
    tracking_state: Optional[Mapping[str, Any]] = None,
    existing_rule_evaluations: Optional[Sequence[Mapping[str, Any]]] = None,
    prematch_context: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Derive live comparable-line segment features (`from_tag -> to_tag`) directly from
    raw `odds_snapshots` without requiring `PRE_10M`.
    """
    _ = goal_events
    if match.get("const_id") is None or not snapshots:
        return None
    const_id = int(match["const_id"])

    t0_batch = _deduped_tag_batch(snapshots, const_id, from_tag)
    t1_batch = _deduped_tag_batch(snapshots, const_id, to_tag)
    if not t0_batch or not t1_batch:
        return None

    t0_main = select_deduped_main_line_row(t0_batch, const_id, from_tag)
    t1_main = select_deduped_main_line_row(t1_batch, const_id, to_tag)
    if t0_main is None or t1_main is None:
        return None

    t0_by_line = {round(float(r["handicap_line"]), 2): r for r in t0_batch}
    t1_by_line = {round(float(r["handicap_line"]), 2): r for r in t1_batch}
    l0_main = round(float(t0_main["handicap_line"]), 2)
    l1_main = round(float(t1_main["handicap_line"]), 2)

    ref_line: Optional[float] = None
    if l0_main in t1_by_line:
        ref_line = l0_main
    elif l1_main in t0_by_line:
        ref_line = l1_main
    else:
        common_lines = sorted(set(t0_by_line.keys()) & set(t1_by_line.keys()))
        if common_lines:
            ref_line = min(
                common_lines,
                key=lambda ln: (_row_odds_diff(t0_by_line[ln]) + _row_odds_diff(t1_by_line[ln]), abs(ln)),
            )

    if ref_line is None:
        return None

    r0 = t0_by_line[ref_line]
    r1 = t1_by_line[ref_line]
    oh0, oa0 = _safe_float(r0.get("odds_home")), _safe_float(r0.get("odds_away"))
    oh1, oa1 = _safe_float(r1.get("odds_home")), _safe_float(r1.get("odds_away"))
    if None in (oh0, oa0, oh1, oa1):
        return None
    assert oh0 is not None and oa0 is not None and oh1 is not None and oa1 is not None

    sh0 = _safe_int(t0_main.get("score_home")) or 0
    sa0 = _safe_int(t0_main.get("score_away")) or 0
    sh1 = _safe_int(t1_main.get("score_home")) or 0
    sa1 = _safe_int(t1_main.get("score_away")) or 0
    score_unchanged = (sh0 == sh1) and (sa0 == sa1)

    dh = float(oh0) - float(oh1)
    da = float(oa0) - float(oa1)
    dropped_side: Optional[str] = None
    movement_group: str = "unchanged"
    if dh > EPSILON and da <= EPSILON:
        dropped_side = "home"
        if abs(ref_line) <= EPSILON:
            movement_group = "dnb_home_drop"
        else:
            movement_group = "giving_drop" if ref_line < 0.0 else "receiving_drop"
    elif da > EPSILON and dh <= EPSILON:
        dropped_side = "away"
        if abs(ref_line) <= EPSILON:
            movement_group = "dnb_away_drop"
        else:
            movement_group = "giving_drop" if ref_line > 0.0 else "receiving_drop"
    elif dh > EPSILON and da > EPSILON:
        movement_group = "both_drop"
    elif dh < -EPSILON and da < -EPSILON:
        movement_group = "both_rose"

    seg_key = f"{from_tag.lower()}__to__{to_tag.lower()}"
    segment_dict: Dict[str, Any] = {
        "segment_key": seg_key,
        "from_tag": from_tag,
        "to_tag": to_tag,
        "is_comparable": True,
        "score_start": f"{sh0}-{sa0}",
        "score_end": f"{sh1}-{sa1}",
        "score_unchanged": score_unchanged,
        "ref_handicap_line": _normalize_zero(ref_line, 2),
        "movement_group": movement_group,
        "dropped_side": dropped_side,
        "odds_home_start": round(oh0, 4),
        "odds_away_start": round(oa0, 4),
        "odds_home_end": round(oh1, 4),
        "odds_away_end": round(oa1, 4),
    }
    rom_group = classify_segment_rom_movement_group(segment_dict)
    dvr = compute_live_segment_drop_vs_rise(segment_dict)
    segment_dict["rom_movement_group"] = rom_group
    segment_dict["delta_drop"] = dvr.get("delta_drop")
    segment_dict["delta_opp_rise"] = dvr.get("delta_opp_rise")

    cp_min = _safe_int(t1_main.get("match_minute"))
    m_eff = _compute_m_eff_for_tau(to_tag, cp_min, None)
    rem_time_fraction = round(max(0.05, (90.0 - min(m_eff, 85.0)) / 90.0), 4)
    margin_pct = _safe_float(r1.get("margin_pct"))
    if margin_pct is None:
        margin_pct = round(((1.0 / oh1) + (1.0 / oa1) - 1.0) * 100.0, 4)

    live_rom_line = round(float(ref_line) + float(sh1 - sa1), 4)
    if abs(live_rom_line) <= EPSILON:
        live_rom_line = 0.0

    wib_fields = extract_wib_schedule_fields(match.get("kickoff_ts"))
    day_type = wib_fields.get("day_type") or match.get("day_type")
    if day_type is None and match.get("kickoff_ts"):
        try:
            day_type = classify_day_type_wib(match["kickoff_ts"])
        except ValueError:
            day_type = None

    pm_ctx = (
        dict(prematch_context)
        if prematch_context is not None
        else resolve_prematch_alert_context(
            tracking_state=tracking_state,
            existing_rule_evaluations=existing_rule_evaluations,
        )
    )

    is_synced_start = _compute_is_score_synced(from_tag, sh0, sa0)
    is_synced_end = _compute_is_score_synced(to_tag, sh1, sa1)

    return {
        "const_id": const_id,
        "checkpoint_tag": to_tag,
        "from_tag": from_tag,
        "to_tag": to_tag,
        "is_comparable": True,
        "score_unchanged": score_unchanged,
        "is_score_synced_start": is_synced_start,
        "is_score_synced_with_goal_tag": is_synced_end,
        "rom_movement_group": rom_group,
        "movement_group": movement_group,
        "dropped_side": dropped_side,
        "delta_drop": dvr.get("delta_drop"),
        "delta_opp_rise": dvr.get("delta_opp_rise"),
        "segment": segment_dict,
        "captured_at": t1_main.get("captured_at"),
        "league_name": match.get("league_name"),
        "country_name": match.get("country_name"),
        "home_team": str(match.get("home_team") or ""),
        "away_team": str(match.get("away_team") or ""),
        "kickoff_ts": match.get("kickoff_ts"),
        "kickoff_wib": wib_fields.get("kickoff_wib") or match.get("kickoff_wib"),
        "weekday_wib_id": wib_fields.get("weekday_wib_id") or match.get("weekday_wib_id"),
        "day_type": day_type,
        "events_count": match.get("events_count"),
        "score_home": sh1,
        "score_away": sa1,
        "score_str": f"{sh1}-{sa1}",
        "cp_match_minute": cp_min,
        "first_goal_minute": None,
        "safe_minute": cp_min if cp_min is not None else int(_DEFAULT_NULL_MINUTE_BY_TAG.get(to_tag, m_eff)),
        "m_eff": m_eff,
        "rem_time_fraction": rem_time_fraction,
        "live_main_line_home": _normalize_zero(ref_line, 2),
        "live_odds_home": round(oh1, 4),
        "live_odds_away": round(oa1, 4),
        "live_margin_pct": round(margin_pct, 4),
        "live_margin_tier": classify_live_margin_tier(margin_pct),
        "live_market_balance_label": r1.get("market_balance_label"),
        "market_source": str(r1.get("market_source") or "std_hdp"),
        "live_rest_of_match_line_home": live_rom_line,
        "pre_10m_main_line_home": None,
        "pre_10m_main_balance_label": None,
        "prematch_favorite_side": None,
        "prematch_underdog_side": None,
        "expected_rem_line_linear_home": None,
        "line_dislocation_home": None,
        "fade_side": None,
        "prematch_alert_context": pm_ctx,
        "prior_live_m20_alert": None,
    }


# =============================================================================
# Defensive Orthogonality Guardrails (`ANTI_L1`–`ANTI_L4`)
# =============================================================================


def _detect_anti_l2_m1_to_m20_avoid_side(
    const_id: int,
    snapshots: Optional[Sequence[Mapping[str, Any]]],
) -> Optional[str]:
    """
    Detect `ANTI_L2` (`m1_to_m20` same-score comparable `giving_drop`) from raw `odds_snapshots`
    when both `LIVE_M1` and `LIVE_M20` snapshots are supplied.

    Uses the full comparable-line cascade (`M1 main in M20` -> `M20 main in M1` ->
    `other common overlap line`) so parity matches `dataset_live_full.json` 100%.
    """
    if not snapshots:
        return None
    m1_rows_raw = [
        dict(r, const_id=const_id)
        for r in snapshots
        if str(r.get("checkpoint_tag") or "") == "LIVE_M1"
        and (r.get("const_id") is None or int(r["const_id"]) == const_id)
    ]
    m20_rows_raw = [
        dict(r, const_id=const_id)
        for r in snapshots
        if str(r.get("checkpoint_tag") or "") == LIVE_ALERT_CHECKPOINT_M20
        and (r.get("const_id") is None or int(r["const_id"]) == const_id)
    ]
    if not m1_rows_raw or not m20_rows_raw:
        return None

    m1_batch = deduplicate_snapshot_rows(m1_rows_raw).get((const_id, "LIVE_M1"))
    m20_batch = deduplicate_snapshot_rows(m20_rows_raw).get((const_id, LIVE_ALERT_CHECKPOINT_M20))
    if not m1_batch or not m20_batch:
        return None

    m1_main = select_deduped_main_line_row(m1_batch, const_id, "LIVE_M1")
    m20_main = select_deduped_main_line_row(m20_batch, const_id, LIVE_ALERT_CHECKPOINT_M20)
    if m1_main is None or m20_main is None:
        return None

    sh1 = _safe_int(m1_main.get("score_home")) or 0
    sa1 = _safe_int(m1_main.get("score_away")) or 0
    sh2 = _safe_int(m20_main.get("score_home")) or 0
    sa2 = _safe_int(m20_main.get("score_away")) or 0
    if sh1 != sh2 or sa1 != sa2:
        return None

    m1_by_line: Dict[float, Dict[str, Any]] = {
        round(float(r["handicap_line"]), 2): r for r in m1_batch
    }
    m20_by_line: Dict[float, Dict[str, Any]] = {
        round(float(r["handicap_line"]), 2): r for r in m20_batch
    }

    l1_main = round(float(m1_main["handicap_line"]), 2)
    l20_main = round(float(m20_main["handicap_line"]), 2)

    ref_line: Optional[float] = None
    if l1_main in m20_by_line:
        ref_line = l1_main
    elif l20_main in m1_by_line:
        ref_line = l20_main
    else:
        common_lines = sorted(set(m1_by_line.keys()) & set(m20_by_line.keys()))
        if common_lines:
            ref_line = min(
                common_lines,
                key=lambda ln: (
                    _row_odds_diff(m1_by_line[ln]) + _row_odds_diff(m20_by_line[ln]),
                    abs(ln),
                ),
            )

    if ref_line is None or abs(ref_line) <= EPSILON:
        return None

    r_start = m1_by_line[ref_line]
    r_end = m20_by_line[ref_line]
    oh1 = _safe_float(r_start.get("odds_home"))
    oa1 = _safe_float(r_start.get("odds_away"))
    oh2 = _safe_float(r_end.get("odds_home"))
    oa2 = _safe_float(r_end.get("odds_away"))
    if None in (oh1, oa1, oh2, oa2):
        return None

    dh = float(oh1) - float(oh2)  # type: ignore[arg-type]
    da = float(oa1) - float(oa2)  # type: ignore[arg-type]
    dropped_side: Optional[str] = None
    if dh > EPSILON and da <= EPSILON:
        dropped_side = "home"
    elif da > EPSILON and dh <= EPSILON:
        dropped_side = "away"
    else:
        return None

    giving_side = "home" if ref_line < 0.0 else "away"
    if dropped_side == giving_side:
        return dropped_side
    return None


def detect_live_anti_signal_avoid_sides(
    features: Mapping[str, Any],
    snapshots: Optional[Sequence[Mapping[str, Any]]] = None,
) -> List[Dict[str, str]]:
    """
    Identify active live avoidance guardrails (`ANTI_L1`, `ANTI_L2`, `ANTI_L4`) at the
    current checkpoint (`ANTI_L3` lives on disjoint checkpoint `LIVE_HT`).
    """
    cp = str(features.get("checkpoint_tag") or "")
    active: List[Dict[str, str]] = []

    if cp == LIVE_ALERT_CHECKPOINT_G1:
        if (
            features.get("is_score_synced_with_goal_tag") is True
            and features.get("leading_side") in ("home", "away")
        ):
            lead = str(features["leading_side"])
            minute = _safe_int(features.get("safe_minute"))
            if minute is not None and minute >= 16:
                active.append({"code": "ANTI_L1", "avoid_side": lead})
            if (
                minute is not None
                and minute >= 31
                and features.get("prematch_favorite_side") == lead
            ):
                active.append({"code": "ANTI_L4", "avoid_side": lead})

    elif cp == LIVE_ALERT_CHECKPOINT_M20:
        cid = _safe_int(features.get("const_id"))
        if cid is not None:
            l2_side = _detect_anti_l2_m1_to_m20_avoid_side(cid, snapshots)
            if l2_side in ("home", "away"):
                active.append({"code": "ANTI_L2", "avoid_side": l2_side})

    return active


# =============================================================================
# Three Canonical Live Rule Evaluators (`LIVE_S06`, `LIVE_M03`, `LIVE_M02`)
# =============================================================================


def _build_live_rule_signal(
    *,
    features: Mapping[str, Any],
    rule_name: str,
    rule_alias: str,
    predicted_side: str,
    matched_options: List[str],
    sub_triggers: List[str],
    benchmark_key: str,
    qa_signal_class: str,
    execution_latency_tier: str,
    tier_label: str,
    prematch_alert_dependency: bool,
    anti_signals: Sequence[Mapping[str, str]],
) -> RuleSignal:
    side = predicted_side.lower().strip()
    line_home = float(features["live_main_line_home"])
    picked_hdp = compute_picked_side_handicap(line_home, side)
    odds_trig = float(
        features["live_odds_home"] if side == "home" else features["live_odds_away"]
    )
    guardrails = compute_execution_price_guardrails(
        picked_side_handicap=picked_hdp,
        odds_at_trigger=odds_trig,
        primary_rule_name=rule_name,
    )

    hist_ref = copy.deepcopy(HISTORICAL_LIVE_RULE_BENCHMARKS[benchmark_key])
    warnings_map = dict(hist_ref.get("warnings") or {})
    home_team = str(features.get("home_team") or "")
    away_team = str(features.get("away_team") or "")
    picked_team = home_team if side == "home" else away_team
    opp_team = away_team if side == "home" else home_team

    pm_ctx = dict(features.get("prematch_alert_context") or {})
    faded_antis = [
        str(a["code"])
        for a in anti_signals
        if a.get("avoid_side") in ("home", "away") and a.get("avoid_side") != side
    ]
    cautions: List[str] = []
    if guardrails.trigger_below_ideal_floor:
        cautions.append(CAUTION_TRIGGER_BELOW_IDEAL_FLOOR)

    factors: Dict[str, Any] = {
        "signal_phase": "live",
        "rule_alias": rule_alias,
        "matched_options": list(matched_options),
        "sub_triggers": list(sub_triggers),
        "sub_variant_key": benchmark_key,
        "qa_signal_class": qa_signal_class,
        "execution_latency_tier": execution_latency_tier,
        "tier_label": tier_label,
        "overfit_risk_warning": bool(warnings_map.get("overfit_risk_warning", False)),
        "data_snooping_warning": bool(warnings_map.get("data_snooping_warning", False)),
        "low_sample_warning": bool(warnings_map.get("low_sample_warning", False)),
        "refined_filter_caution": bool(warnings_map.get("refined_filter_caution", False)),
        "prematch_alert_dependency": bool(prematch_alert_dependency),
        "day_type": features.get("day_type"),
        "kickoff_ts": features.get("kickoff_ts"),
        "kickoff_wib": features.get("kickoff_wib"),
        "weekday_wib_id": features.get("weekday_wib_id"),
        "league_name": features.get("league_name"),
        "country_name": features.get("country_name"),
        "home_team": home_team,
        "away_team": away_team,
        "picked_team_name": picked_team,
        "opponent_team_name": opp_team,
        "picked_side_handicap": picked_hdp,
        "live_main_line_home": _normalize_zero(line_home, 2),
        "live_odds_home": features.get("live_odds_home"),
        "live_odds_away": features.get("live_odds_away"),
        "score_home": features.get("score_home"),
        "score_away": features.get("score_away"),
        "score_str": features.get("score_str"),
        "match_minute": features.get("safe_minute"),
        "cp_match_minute": features.get("cp_match_minute"),
        "first_goal_minute": features.get("first_goal_minute"),
        "rem_time_fraction": features.get("rem_time_fraction"),
        "live_rest_of_match_line_home": features.get("live_rest_of_match_line_home"),
        "expected_rem_line_linear_home": features.get("expected_rem_line_linear_home"),
        "line_dislocation_home": features.get("line_dislocation_home"),
        "live_margin_pct": features.get("live_margin_pct"),
        "live_margin_tier": features.get("live_margin_tier"),
        "live_market_balance_label": features.get("live_market_balance_label"),
        "market_source": features.get("market_source"),
        "analysis_mode": ANALYSIS_MODE_SINGLE_1XBET,
        "pre_10m_main_line_home": features.get("pre_10m_main_line_home"),
        "pre_10m_main_balance_label": features.get("pre_10m_main_balance_label"),
        "prematch_favorite_side": features.get("prematch_favorite_side"),
        "prematch_alert_decision": pm_ctx.get("decision"),
        "prematch_alert_rules": list(pm_ctx.get("rules") or []),
        "prematch_alert_side": pm_ctx.get("side"),
        "prematch_line_at_trigger_home": pm_ctx.get("line_at_trigger_home"),
        "prematch_odds_at_trigger": pm_ctx.get("odds_at_trigger"),
        "prior_live_alert": copy.deepcopy(features.get("prior_live_m20_alert")),
        "execution_guardrails": guardrails.to_dict(),
        "historical_reference": hist_ref,
        "active_guardrails_passed": ["CLEAR_OF_LIVE_ANTI_SIGNALS"],
        "anti_signals_faded": faded_antis,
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
        rule_version=LIVE_ALERT_RULE_VERSION,
        triggered_checkpoint=str(features["checkpoint_tag"]),
        predicted_side=side,
        line_at_trigger=_normalize_zero(line_home, 2),  # MANDATE #6: Strictly Home perspective!
        odds_at_trigger=round(odds_trig, 4),
        analysis_factors=factors,
    )


def evaluate_live_e02(
    features: Mapping[str, Any],
    *,
    anti_signals: Optional[Sequence[Mapping[str, str]]] = None,
) -> Optional[RuleSignal]:
    """
    Evaluate Top-1 Live Clean v5 (`LIVE_E02`): `GOAL_2_INSTANT -> GOAL_2_PLUS_10`
    same-score comparable `rom_giving_drop`, follow `dropped_side` (`ALL 65.66%, Pure Post-v3 67.07%`).
    """
    if str(features.get("from_tag") or "") != LIVE_ALERT_CHECKPOINT_G2_INSTANT:
        return None
    if str(features.get("to_tag") or "") != LIVE_ALERT_CHECKPOINT_G2_P10:
        return None
    if features.get("is_comparable") is not True or features.get("score_unchanged") is not True:
        return None
    if features.get("is_score_synced_start") is not True:
        return None
    if features.get("rom_movement_group") != "rom_giving_drop":
        return None
    side = features.get("dropped_side")
    if side not in ("home", "away"):
        return None

    antis = list(anti_signals) if anti_signals is not None else []
    if any(a.get("avoid_side") == side for a in antis):
        return None

    sig = _build_live_rule_signal(
        features=features,
        rule_name=RULE_NAME_LIVE_E02,
        rule_alias="LIVE_E02_g2_p10_follow_rom_giving_drop",
        predicted_side=str(side),
        matched_options=[OPTION_OPSI_B],
        sub_triggers=[],
        benchmark_key=RULE_NAME_LIVE_E02,
        qa_signal_class=QA_SIGNAL_CLASS_EXPLORATORY_GRID,
        execution_latency_tier=LATENCY_TIER_POST_GOAL,
        tier_label="🔥 TOP-1 LIVE [GOAL_2_PLUS_10 · RoM Giving Drop]",
        prematch_alert_dependency=False,
        anti_signals=antis,
    )
    sig.analysis_factors["segment_from_tag"] = features.get("from_tag")
    sig.analysis_factors["segment_rom_movement_group"] = features.get("rom_movement_group")
    sig.analysis_factors["segment_delta_drop"] = features.get("delta_drop")
    return sig


def evaluate_live_e04(
    features: Mapping[str, Any],
    *,
    anti_signals: Optional[Sequence[Mapping[str, str]]] = None,
) -> Optional[RuleSignal]:
    """
    Evaluate Top-3 Live Clean v5 (`LIVE_E04`): `LIVE_HT -> LIVE_M50`
    same-score comparable `rom_receiving_drop` with `delta_drop in (0.12, 0.15]`,
    follow `dropped_side` (`ALL 67.14%, OOS 64.29%`).
    """
    if str(features.get("from_tag") or "") != LIVE_ALERT_CHECKPOINT_HT:
        return None
    if str(features.get("to_tag") or "") != LIVE_ALERT_CHECKPOINT_M50:
        return None
    if features.get("is_comparable") is not True or features.get("score_unchanged") is not True:
        return None
    if features.get("rom_movement_group") != "rom_receiving_drop":
        return None
    side = features.get("dropped_side")
    if side not in ("home", "away"):
        return None
    dd = _safe_float(features.get("delta_drop"))
    if dd is None or not ((0.12 + EPSILON) < dd <= (0.15 + EPSILON)):
        return None

    antis = list(anti_signals) if anti_signals is not None else []
    if any(a.get("avoid_side") == side for a in antis):
        return None

    sig = _build_live_rule_signal(
        features=features,
        rule_name=RULE_NAME_LIVE_E04,
        rule_alias="LIVE_E04_ht_m50_follow_rom_rec_012_015",
        predicted_side=str(side),
        matched_options=[OPTION_OPSI_B],
        sub_triggers=[],
        benchmark_key=RULE_NAME_LIVE_E04,
        qa_signal_class=QA_SIGNAL_CLASS_EXPLORATORY_GRID,
        execution_latency_tier=LATENCY_TIER_HUMAN_STABLE,
        tier_label="🔥 TOP-3 LIVE [LIVE_M50 · RoM Rec Drop (0.12,0.15]]",
        prematch_alert_dependency=False,
        anti_signals=antis,
    )
    sig.analysis_factors["segment_from_tag"] = features.get("from_tag")
    sig.analysis_factors["segment_rom_movement_group"] = features.get("rom_movement_group")
    sig.analysis_factors["segment_delta_drop"] = features.get("delta_drop")
    return sig


def evaluate_live_s06(
    features: Mapping[str, Any],
    *,
    anti_signals: Optional[Sequence[Mapping[str, str]]] = None,
) -> Optional[RuleSignal]:
    """
    Evaluate `LIVE_S06` (`GOAL_1_INSTANT` synced — *Pre-Match Valid Alert Buy-the-Dip*,
    `["OPSI_D", "OPSI_B"]`) with nested sub-badges `LIVE_M07_TIER_5_7` and `LIVE_M06_WEEKEND`
    emitted on a SINGLE `RuleSignal` / DB row.
    """
    if str(features.get("checkpoint_tag") or "") != LIVE_ALERT_CHECKPOINT_G1:
        return None
    if features.get("is_score_synced_with_goal_tag") is not True:
        return None
    trail = features.get("trailing_side")
    if trail not in ("home", "away"):
        return None

    pm_ctx = features.get("prematch_alert_context") or {}
    if not bool(pm_ctx.get("is_valid")):
        return None
    if pm_ctx.get("side") != trail:
        return None

    antis = (
        list(anti_signals)
        if anti_signals is not None
        else detect_live_anti_signal_avoid_sides(features)
    )
    if any(a.get("avoid_side") == trail for a in antis):
        return None

    is_m07 = features.get("live_margin_tier") in LIVE_TIER_5_7_SET
    is_m06 = features.get("day_type") == DAY_TYPE_WEEKEND

    sub_triggers: List[str] = []
    if is_m07:
        sub_triggers.append(SUB_TRIGGER_LIVE_M07)
    if is_m06:
        sub_triggers.append(SUB_TRIGGER_LIVE_M06)

    if is_m07 and is_m06:
        benchmark_key = "LIVE_S06_M06_M07"
        tier_label = "💎 LIVE ULTRA-SNIPER [BUY THE DIP + ⭐ M07 TIER 5-7% + ⭐ M06 WEEKEND]"
    elif is_m07:
        benchmark_key = "LIVE_S06_M07"
        tier_label = "💎 LIVE ULTRA-SNIPER [BUY THE DIP + ⭐ M07 TIER 5-7%]"
    elif is_m06:
        benchmark_key = "LIVE_S06_M06"
        tier_label = "💎 LIVE ULTRA-SNIPER [BUY THE DIP + ⭐ M06 WEEKEND]"
    else:
        benchmark_key = RULE_NAME_LIVE_S06
        tier_label = "💎 LIVE ULTRA-SNIPER [BUY THE DIP · STRUKTURAL OOS]"

    return _build_live_rule_signal(
        features=features,
        rule_name=RULE_NAME_LIVE_S06,
        rule_alias="LIVE_S06_g1_inst_pm_alert_trailing_dip",
        predicted_side=str(trail),
        matched_options=[OPTION_OPSI_D, OPTION_OPSI_B],
        sub_triggers=sub_triggers,
        benchmark_key=benchmark_key,
        qa_signal_class=QA_SIGNAL_CLASS_STRUCTURAL_OOS,
        execution_latency_tier=LATENCY_TIER_POST_GOAL,
        tier_label=tier_label,
        prematch_alert_dependency=True,
        anti_signals=antis,
    )


def evaluate_live_m03(
    features: Mapping[str, Any],
    *,
    snapshots: Optional[Sequence[Mapping[str, Any]]] = None,
    anti_signals: Optional[Sequence[Mapping[str, str]]] = None,
) -> Optional[RuleSignal]:
    """
    Evaluate `LIVE_M03` (`LIVE_M20` — *Fade Sterile Favorite Dislocation >= 0.30*, `["OPSI_B"]`).

    MANDATE #1: Strictly requires `abs(L_pre10) > EPSILON` (blocks DNB `0.00`).
    """
    if str(features.get("checkpoint_tag") or "") != LIVE_ALERT_CHECKPOINT_M20:
        return None
    l_pre10 = _safe_float(features.get("pre_10m_main_line_home"))
    if l_pre10 is None or abs(l_pre10) <= EPSILON:
        return None
    if features.get("pre_10m_main_balance_label") != "skewed":
        return None
    if features.get("live_margin_tier") not in LIVE_TIER_5_7_SET:
        return None

    pm_dog = features.get("prematch_underdog_side")
    if pm_dog not in ("home", "away"):
        return None

    disloc = _safe_float(features.get("line_dislocation_home"))
    if disloc is None or abs(disloc) < LIVE_DISLOCATION_THRESHOLD - EPSILON:
        return None

    fade_side = features.get("fade_side")
    if fade_side != pm_dog:
        return None

    antis = (
        list(anti_signals)
        if anti_signals is not None
        else detect_live_anti_signal_avoid_sides(features, snapshots=snapshots)
    )
    if any(a.get("avoid_side") == fade_side for a in antis):
        return None

    return _build_live_rule_signal(
        features=features,
        rule_name=RULE_NAME_LIVE_M03,
        rule_alias="LIVE_M03_m20_fade_disloc030_dog_skew_t57",
        predicted_side=str(fade_side),
        matched_options=[OPTION_OPSI_B],
        sub_triggers=[],
        benchmark_key=RULE_NAME_LIVE_M03,
        qa_signal_class=QA_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        execution_latency_tier=LATENCY_TIER_HUMAN_STABLE,
        tier_label="🔥 LIVE ELITE SNIPER [LIVE_M20 · TIER 5-7% · HUMAN-STABLE]",
        prematch_alert_dependency=False,
        anti_signals=antis,
    )


def evaluate_live_m02(
    features: Mapping[str, Any],
    *,
    anti_signals: Optional[Sequence[Mapping[str, str]]] = None,
) -> Optional[RuleSignal]:
    """
    Evaluate `LIVE_M02` (`GOAL_1_INSTANT` synced — *Post-Goal Scorer Overreaction Dislocation >= 0.30*,
    `["OPSI_B"]`).

    MANDATE #1: Requires `L_pre10 is not None` and EXPLICITLY ALLOWS `L_pre10 == 0.00` (DNB)
    to maintain exact `57/57` parity with historical dataset (`4` DNB matches).
    """
    if str(features.get("checkpoint_tag") or "") != LIVE_ALERT_CHECKPOINT_G1:
        return None
    if features.get("is_score_synced_with_goal_tag") is not True:
        return None
    trail = features.get("trailing_side")
    if trail not in ("home", "away"):
        return None

    safe_min = _safe_int(features.get("safe_minute"))
    if safe_min is None or safe_min < LIVE_M02_MIN_MINUTE:
        return None

    # MANDATE #1: Do NOT block DNB `L_pre10 == 0.00`!
    l_pre10 = _safe_float(features.get("pre_10m_main_line_home"))
    if l_pre10 is None:
        return None

    if features.get("live_margin_tier") not in LIVE_TIER_5_7_SET:
        return None

    disloc = _safe_float(features.get("line_dislocation_home"))
    if disloc is None or abs(disloc) < LIVE_DISLOCATION_THRESHOLD - EPSILON:
        return None

    fade_side = features.get("fade_side")
    if fade_side != trail:
        return None

    antis = (
        list(anti_signals)
        if anti_signals is not None
        else detect_live_anti_signal_avoid_sides(features)
    )
    if any(a.get("avoid_side") == fade_side for a in antis):
        return None

    return _build_live_rule_signal(
        features=features,
        rule_name=RULE_NAME_LIVE_M02,
        rule_alias="LIVE_M02_g1_inst_fade_disloc030_min16_trail_t57",
        predicted_side=str(fade_side),
        matched_options=[OPTION_OPSI_B],
        sub_triggers=[],
        benchmark_key=RULE_NAME_LIVE_M02,
        qa_signal_class=QA_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
        execution_latency_tier=LATENCY_TIER_POST_GOAL,
        tier_label="🔥 LIVE ELITE SNIPER [GOAL_1_INSTANT · TIER 5-7%]",
        prematch_alert_dependency=False,
        anti_signals=antis,
    )


# =============================================================================
# Per-Checkpoint Portfolio Aggregator (`P_LIVE_BD`)
# =============================================================================


@dataclass
class LivePortfolioEvaluationResult:
    """Per-checkpoint live portfolio decision (`P_LIVE_BD`) for `LIVE_M20` or `GOAL_1_INSTANT`."""

    const_id: int
    checkpoint_tag: str
    mode: str = LIVE_MODE_OPSI_B_AND_D
    decision: str = PORTFOLIO_DECISION_NO_SIGNAL
    signals: List[RuleSignal] = field(default_factory=list)
    triggered_rules: List[str] = field(default_factory=list)
    matched_options: List[str] = field(default_factory=list)
    primary_signal: Optional[RuleSignal] = None
    predicted_side: Optional[str] = None
    line_at_trigger_home: Optional[float] = None
    picked_side_handicap: Optional[float] = None
    odds_at_trigger: Optional[float] = None
    should_send_telegram: bool = False
    is_confluence: bool = False
    conflict_suppressed: bool = False
    tier_badge: Optional[str] = None
    sub_triggers: List[str] = field(default_factory=list)
    execution_guardrails: Optional[ExecutionPriceGuardrails] = None
    score_home: Optional[int] = None
    score_away: Optional[int] = None
    score_str: Optional[str] = None
    match_minute: Optional[int] = None
    prematch_continuity: Optional[str] = None
    prematch_alert_context: Dict[str, Any] = field(default_factory=dict)
    prior_live_m20_alert: Optional[Dict[str, Any]] = None
    prior_live_m20_continuity: Optional[str] = None
    advisory_cautions: List[str] = field(default_factory=list)
    historical_reference: Dict[str, Any] = field(default_factory=dict)
    features: Optional[Dict[str, Any]] = None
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
        """Stamp Telegram delivery metadata onto every triggered live `RuleSignal.analysis_factors`."""
        for sig in [*self.signals, *self.zeus_support_signals]:
            sig.analysis_factors["telegram_sent"] = bool(telegram_sent)
            sig.analysis_factors["telegram_message_id"] = telegram_message_id
            sig.analysis_factors["telegram_chat_id"] = telegram_chat_id
            sig.analysis_factors["telegram_sent_at"] = telegram_sent_at
            sig.analysis_factors["telegram_error"] = telegram_error

    def attach_prior_live_m20_alert(
        self,
        prior_m20: Optional[Mapping[str, Any]],
    ) -> None:
        """Attach recovered `LIVE_M20` alert context onto a `GOAL_1_INSTANT` portfolio."""
        if (
            self.checkpoint_tag != LIVE_ALERT_CHECKPOINT_G1
            or not isinstance(prior_m20, Mapping)
            or prior_m20.get("predicted_side") not in ("home", "away")
        ):
            return
        m20_copy = copy.deepcopy(dict(prior_m20))
        self.prior_live_m20_alert = m20_copy
        if self.predicted_side in ("home", "away"):
            if m20_copy["predicted_side"] == self.predicted_side:
                self.prior_live_m20_continuity = "SAME_SIDE"
            else:
                self.prior_live_m20_continuity = "OPPOSITE_SIDE"
                if CAUTION_OPPOSITE_TO_PRIOR_M20 not in self.advisory_cautions:
                    self.advisory_cautions.append(CAUTION_OPPOSITE_TO_PRIOR_M20)
        for sig in self.signals:
            sig.analysis_factors["prior_live_alert"] = copy.deepcopy(m20_copy)
            sig.analysis_factors["prior_live_m20_continuity"] = self.prior_live_m20_continuity
            if (
                self.prior_live_m20_continuity == "OPPOSITE_SIDE"
                and CAUTION_OPPOSITE_TO_PRIOR_M20 not in sig.analysis_factors.get("advisory_cautions", [])
            ):
                sig.analysis_factors.setdefault("advisory_cautions", []).append(
                    CAUTION_OPPOSITE_TO_PRIOR_M20
                )

    def to_m20_summary_dict(self, *, telegram_sent: Optional[bool] = None) -> Optional[Dict[str, Any]]:
        """Build compact `tracking_state['live_alert_summary_m20']` dict for cross-checkpoint continuity."""
        if (
            self.checkpoint_tag != LIVE_ALERT_CHECKPOINT_M20
            or self.predicted_side not in ("home", "away")
            or self.conflict_suppressed
            or not self.triggered_rules
        ):
            return None
        tg_flag = (
            bool(telegram_sent)
            if telegram_sent is not None
            else any(bool(s.analysis_factors.get("telegram_sent")) for s in self.signals)
        )
        return {
            "rules": list(self.triggered_rules),
            "predicted_side": self.predicted_side,
            "line_at_trigger_home": self.line_at_trigger_home,
            "picked_side_handicap": self.picked_side_handicap,
            "odds_at_trigger": self.odds_at_trigger,
            "match_minute": self.match_minute,
            "score_str": self.score_str or "0-0",
            "matched_options": list(self.matched_options),
            "telegram_sent": tg_flag,
        }

    def to_rule_evaluation_rows(
        self,
        evaluated_at: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Convert triggered live `RuleSignal` items into `public.rule_evaluations` row dicts
        with `outcome = 'pending'` and `line_at_trigger` strictly in Home perspective.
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
                    "line_at_trigger": _normalize_zero(sig.line_at_trigger, 2),
                    "odds_at_trigger": round(float(sig.odds_at_trigger), 4),
                    "outcome": "pending",
                    "analysis_factors": copy.deepcopy(sig.analysis_factors),
                    "evaluated_at": ts_iso,
                }
            )
        return rows


def resolve_live_checkpoint_portfolio(
    signals: Sequence[RuleSignal],
    *,
    const_id: int,
    checkpoint_tag: str,
    mode: str = LIVE_MODE_OPSI_B_AND_D,
    features: Optional[Mapping[str, Any]] = None,
    prior_live_m20_alert: Optional[Mapping[str, Any]] = None,
) -> LivePortfolioEvaluationResult:
    """
    Apply canonical per-checkpoint live portfolio operator (`P_LIVE_BD`):
      - `len == 0`                 -> `NO_SIGNAL` (`DB: 0, TG: 0`)
      - `len == 1`                 -> `SINGLE_SIGNAL` (`DB: 1, TG: 1`)
      - `len >= 2` & `1` side      -> `SAME_SIDE_CONFLUENCE` (`DB: k, TG: 1`)
      - `len >= 2` & `2` sides     -> `OPPOSITE_SIDE_CONFLICT` (`DB: k audit, TG: 0` suppressed)
    """
    resolved_mode = parse_live_alert_mode(mode)
    feat_dict = dict(features) if isinstance(features, Mapping) else {}
    pm_ctx = dict(feat_dict.get("prematch_alert_context") or {})
    m20_ctx = (
        dict(prior_live_m20_alert)
        if isinstance(prior_live_m20_alert, Mapping)
        else (
            dict(feat_dict["prior_live_m20_alert"])
            if isinstance(feat_dict.get("prior_live_m20_alert"), Mapping)
            else None
        )
    )

    sh = _safe_int(feat_dict.get("score_home"))
    sa = _safe_int(feat_dict.get("score_away"))
    score_str = feat_dict.get("score_str") or (f"{sh}-{sa}" if sh is not None and sa is not None else None)
    safe_min = _safe_int(feat_dict.get("safe_minute"))

    if not signals:
        return LivePortfolioEvaluationResult(
            const_id=int(const_id),
            checkpoint_tag=checkpoint_tag,
            mode=resolved_mode,
            decision=PORTFOLIO_DECISION_NO_SIGNAL,
            score_home=sh,
            score_away=sa,
            score_str=score_str,
            match_minute=safe_min,
            prematch_alert_context=pm_ctx,
            prior_live_m20_alert=m20_ctx if checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1 else None,
            features=feat_dict or None,
        )

    priority_rank = {name: idx for idx, name in enumerate(LIVE_RULE_PRIORITY_ORDER)}
    ordered_signals = [
        copy.deepcopy(s)
        for s in sorted(signals, key=lambda item: priority_rank.get(item.rule_name, 999))
    ]
    rule_names = [s.rule_name for s in ordered_signals]
    unique_sides = {s.predicted_side for s in ordered_signals}

    # Defensive Opposite-Side Conflict Suppression (Theorem 10.1 / 12.1)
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

        return LivePortfolioEvaluationResult(
            const_id=int(const_id),
            checkpoint_tag=checkpoint_tag,
            mode=resolved_mode,
            decision=PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT,
            signals=ordered_signals,
            triggered_rules=rule_names,
            matched_options=(
                [OPTION_OPSI_D, OPTION_OPSI_B]
                if RULE_NAME_LIVE_S06 in rule_names
                else [OPTION_OPSI_B]
            ),
            primary_signal=None,
            predicted_side=None,
            line_at_trigger_home=_normalize_zero(ordered_signals[0].line_at_trigger, 2),
            picked_side_handicap=None,
            odds_at_trigger=None,
            should_send_telegram=False,
            is_confluence=False,
            conflict_suppressed=True,
            score_home=sh,
            score_away=sa,
            score_str=score_str,
            match_minute=safe_min,
            prematch_alert_context=pm_ctx,
            prior_live_m20_alert=m20_ctx if checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1 else None,
            features=feat_dict or None,
        )

    # Non-conflicting (`SINGLE_SIGNAL` or `SAME_SIDE_CONFLUENCE`)
    primary = ordered_signals[0]
    side = primary.predicted_side
    line_home = _normalize_zero(primary.line_at_trigger, 2)
    picked_hdp = compute_picked_side_handicap(line_home, side)
    odds_trig = round(float(primary.odds_at_trigger), 4)

    is_confluence = len(ordered_signals) >= 2
    decision = (
        PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE
        if is_confluence
        else PORTFOLIO_DECISION_SINGLE_SIGNAL
    )

    matched_options = (
        [OPTION_OPSI_D, OPTION_OPSI_B]
        if RULE_NAME_LIVE_S06 in rule_names
        else [OPTION_OPSI_B]
    )

    guardrails = compute_execution_price_guardrails(
        picked_side_handicap=picked_hdp,
        odds_at_trigger=odds_trig,
        primary_rule_name=primary.rule_name,
    )

    # Aggregate sub_triggers (preserving priority order)
    sub_triggers_union: List[str] = []
    for sig in ordered_signals:
        for st in sig.analysis_factors.get("sub_triggers") or []:
            if st not in sub_triggers_union:
                sub_triggers_union.append(str(st))

    # Continuity vs Pre-Match Alert (`PRE_10M`)
    prematch_continuity: Optional[str] = None
    cautions_union: List[str] = []
    if bool(pm_ctx.get("is_valid")) and pm_ctx.get("side") in ("home", "away"):
        if pm_ctx["side"] == side:
            prematch_continuity = (
                "SAME_SIDE_BUY_THE_DIP"
                if RULE_NAME_LIVE_S06 in rule_names
                else "SAME_SIDE"
            )
        else:
            prematch_continuity = "OPPOSITE_SIDE"
            cautions_union.append(CAUTION_OPPOSITE_TO_PREMATCH_ALERT)

    # Continuity vs Prior LIVE_M20 Alert (only on GOAL_1_INSTANT)
    prior_m20_continuity: Optional[str] = None
    active_m20_ctx = m20_ctx if checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1 else None
    if (
        active_m20_ctx is not None
        and active_m20_ctx.get("predicted_side") in ("home", "away")
    ):
        if active_m20_ctx["predicted_side"] == side:
            prior_m20_continuity = "SAME_SIDE"
        else:
            prior_m20_continuity = "OPPOSITE_SIDE"
            cautions_union.append(CAUTION_OPPOSITE_TO_PRIOR_M20)

    if guardrails.trigger_below_ideal_floor:
        cautions_union.append(CAUTION_TRIGGER_BELOW_IDEAL_FLOOR)

    for sig in ordered_signals:
        for c in sig.analysis_factors.get("advisory_cautions") or []:
            if c not in cautions_union:
                cautions_union.append(str(c))
        guardrails_list = sig.analysis_factors.setdefault("active_guardrails_passed", [])
        if "NO_OPPOSITE_SIDE_CONFLICT" not in guardrails_list:
            guardrails_list.append("NO_OPPOSITE_SIDE_CONFLICT")
        sig.analysis_factors["matched_options"] = list(matched_options)
        sig.analysis_factors["is_confluence"] = is_confluence
        sig.analysis_factors["confluence_rules"] = list(rule_names)
        sig.analysis_factors["conflict_suppressed"] = False
        sig.analysis_factors["conflict_with_rules"] = []
        sig.analysis_factors["prematch_continuity"] = prematch_continuity
        sig.analysis_factors["prior_live_alert"] = copy.deepcopy(active_m20_ctx)
        sig.analysis_factors["prior_live_m20_continuity"] = prior_m20_continuity
        sig.analysis_factors["execution_guardrails"] = guardrails.to_dict()
        sig.analysis_factors["advisory_cautions"] = list(cautions_union)

    if is_confluence:
        sub_suffix = ""
        if SUB_TRIGGER_LIVE_M07 in sub_triggers_union and SUB_TRIGGER_LIVE_M06 in sub_triggers_union:
            sub_suffix = " + ⭐ M07 + ⭐ M06"
        elif SUB_TRIGGER_LIVE_M07 in sub_triggers_union:
            sub_suffix = " + ⭐ M07"
        elif SUB_TRIGGER_LIVE_M06 in sub_triggers_union:
            sub_suffix = " + ⭐ M06"
        tier_badge = f"✨ LIVE DOUBLE CONFLUENCE ({' + '.join(rule_names)}{sub_suffix})"
        hist_ref = copy.deepcopy(HISTORICAL_LIVE_RULE_BENCHMARKS["LIVE_CONFLUENCE_S06_M02"])
    else:
        tier_badge = str(primary.analysis_factors.get("tier_label") or primary.rule_name)
        hist_ref = copy.deepcopy(primary.analysis_factors.get("historical_reference") or {})

    return LivePortfolioEvaluationResult(
        const_id=int(const_id),
        checkpoint_tag=checkpoint_tag,
        mode=resolved_mode,
        decision=decision,
        signals=ordered_signals,
        triggered_rules=rule_names,
        matched_options=matched_options,
        primary_signal=primary,
        predicted_side=side,
        line_at_trigger_home=line_home,
        picked_side_handicap=picked_hdp,
        odds_at_trigger=odds_trig,
        should_send_telegram=True,
        is_confluence=is_confluence,
        conflict_suppressed=False,
        tier_badge=tier_badge,
        sub_triggers=sub_triggers_union,
        execution_guardrails=guardrails,
        score_home=sh if sh is not None else _safe_int(primary.analysis_factors.get("score_home")),
        score_away=sa if sa is not None else _safe_int(primary.analysis_factors.get("score_away")),
        score_str=score_str or primary.analysis_factors.get("score_str"),
        match_minute=(
            safe_min if safe_min is not None else _safe_int(primary.analysis_factors.get("match_minute"))
        ),
        prematch_continuity=prematch_continuity,
        prematch_alert_context=pm_ctx,
        prior_live_m20_alert=active_m20_ctx,
        prior_live_m20_continuity=prior_m20_continuity,
        advisory_cautions=cautions_union,
        historical_reference=hist_ref,
        features=feat_dict or None,
    )


def evaluate_live_alert_portfolio(
    match: Mapping[str, Any],
    checkpoint_tag: str,
    snapshots: Sequence[Mapping[str, Any]],
    *,
    mode: str = LIVE_MODE_OPSI_B_AND_D,
    goal_events: Optional[Sequence[Mapping[str, Any]]] = None,
    tracking_state: Optional[Mapping[str, Any]] = None,
    existing_rule_evaluations: Optional[Sequence[Mapping[str, Any]]] = None,
    prematch_context: Optional[Mapping[str, Any]] = None,
    prior_live_m20_alert: Optional[Mapping[str, Any]] = None,
) -> LivePortfolioEvaluationResult:
    """
    Canonical runtime live checkpoint evaluator for the Top-3 Live Clean v5 portfolio:
      - `GOAL_2_PLUS_10` -> `LIVE_E02` (from `GOAL_2_INSTANT -> GOAL_2_PLUS_10`, no `PRE_10M` needed)
      - `GOAL_1_INSTANT` -> `LIVE_M02` (from `PRE_10M` & `GOAL_1_INSTANT`)
      - `LIVE_M50`       -> `LIVE_E04` (from `LIVE_HT -> LIVE_M50`, no `PRE_10M` needed)
    """
    cid = int(match.get("const_id", 0))
    resolved_mode = parse_live_alert_mode(mode)

    if resolved_mode == LIVE_MODE_DISABLED or checkpoint_tag not in LIVE_ALERT_EVAL_CHECKPOINTS:
        return LivePortfolioEvaluationResult(
            const_id=cid,
            checkpoint_tag=checkpoint_tag,
            mode=resolved_mode,
            decision=PORTFOLIO_DECISION_NO_SIGNAL,
        )

    if resolved_mode == LIVE_MODE_OPSI_D_ONLY and checkpoint_tag != LIVE_ALERT_CHECKPOINT_G1:
        return LivePortfolioEvaluationResult(
            const_id=cid,
            checkpoint_tag=checkpoint_tag,
            mode=resolved_mode,
            decision=PORTFOLIO_DECISION_NO_SIGNAL,
        )

    triggered: List[RuleSignal] = []
    features: Optional[Dict[str, Any]] = None

    if checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1:
        features = derive_live_checkpoint_features(
            match=match,
            checkpoint_tag=checkpoint_tag,
            snapshots=snapshots,
            goal_events=goal_events,
            tracking_state=tracking_state,
            existing_rule_evaluations=existing_rule_evaluations,
            prematch_context=prematch_context,
            prior_live_m20_alert=prior_live_m20_alert,
        )
        if features is None:
            return LivePortfolioEvaluationResult(
                const_id=cid,
                checkpoint_tag=checkpoint_tag,
                mode=resolved_mode,
                decision=PORTFOLIO_DECISION_NO_SIGNAL,
            )
        antis = detect_live_anti_signal_avoid_sides(features, snapshots=snapshots)
        if resolved_mode == LIVE_MODE_OPSI_D_ONLY:
            sig_s06 = evaluate_live_s06(features, anti_signals=antis)
            if sig_s06 is not None:
                triggered.append(sig_s06)
        else:
            sig_m02 = evaluate_live_m02(features, anti_signals=antis)
            if sig_m02 is not None:
                triggered.append(sig_m02)
    elif checkpoint_tag == LIVE_ALERT_CHECKPOINT_G2_P10:
        features = derive_live_segment_features(
            match=match,
            from_tag=LIVE_ALERT_CHECKPOINT_G2_INSTANT,
            to_tag=LIVE_ALERT_CHECKPOINT_G2_P10,
            snapshots=snapshots,
            goal_events=goal_events,
            tracking_state=tracking_state,
            existing_rule_evaluations=existing_rule_evaluations,
            prematch_context=prematch_context,
        )
        if features is None:
            return LivePortfolioEvaluationResult(
                const_id=cid,
                checkpoint_tag=checkpoint_tag,
                mode=resolved_mode,
                decision=PORTFOLIO_DECISION_NO_SIGNAL,
            )
        sig_e02 = evaluate_live_e02(features)
        if sig_e02 is not None:
            triggered.append(sig_e02)
    elif checkpoint_tag == LIVE_ALERT_CHECKPOINT_M50:
        features = derive_live_segment_features(
            match=match,
            from_tag=LIVE_ALERT_CHECKPOINT_HT,
            to_tag=LIVE_ALERT_CHECKPOINT_M50,
            snapshots=snapshots,
            goal_events=goal_events,
            tracking_state=tracking_state,
            existing_rule_evaluations=existing_rule_evaluations,
            prematch_context=prematch_context,
        )
        if features is None:
            return LivePortfolioEvaluationResult(
                const_id=cid,
                checkpoint_tag=checkpoint_tag,
                mode=resolved_mode,
                decision=PORTFOLIO_DECISION_NO_SIGNAL,
            )
        sig_e04 = evaluate_live_e04(features)
        if sig_e04 is not None:
            triggered.append(sig_e04)

    return resolve_live_checkpoint_portfolio(
        signals=triggered,
        const_id=cid,
        checkpoint_tag=checkpoint_tag,
        mode=resolved_mode,
        features=features,
        prior_live_m20_alert=features.get("prior_live_m20_alert") if features else None,
    )


# =============================================================================
# Layer-2 Idempotent Persistence for Live Evaluations (Anti-42P10)
# =============================================================================


def persist_live_portfolio_evaluations_idempotent(
    repository: DatabaseRepository,
    portfolio: LivePortfolioEvaluationResult,
    existing_rows: Optional[Sequence[Mapping[str, Any]]] = None,
    evaluated_at: Optional[datetime] = None,
) -> int:
    """
    Persist triggered live `rule_evaluations` rows idempotently WITHOUT `ON CONFLICT`
    (Mandate #5: `idx_rule_evaluations_const_rule` in `schema.sql` is non-unique!).

    Deduplicates strictly on `(rule_name, triggered_checkpoint)` and plain-inserts
    missing rows (`Prefer: return=minimal`).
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
            str(r.get("triggered_checkpoint") or ""),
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
