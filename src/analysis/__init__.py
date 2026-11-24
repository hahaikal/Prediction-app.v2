"""Statistical analysis package for Football Odds Movement Tracker."""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = [
    "BALANCED_MARKET_EFFICIENCY_WARNING",
    "DELTA_NOVIG_PP_BINS",
    "DELTA_ODDS_BINS",
    "LOW_SAMPLE_WARNING_BADGE",
    "M50_BIAS_WARNING_BANNER",
    "MAIN_LINE_SHIFT_PATTERNS",
    "MIN_DECIDED_SAMPLE_PER_BUCKET",
    "MIN_EXTERNAL_API_TOTAL_SAMPLE",
    "MIN_OOS_VALIDATION_SAMPLE",
    "OVERFIT_RISK_WARNING_BADGE",
    "PCT_DROP_BINS",
    "SIGNAL_CLASS_EXPLORATORY_GRID",
    "SIGNAL_CLASS_STRUCTURAL",
    "TRAJECTORY_CHECKPOINT_TAGS",
    "TRAJECTORY_DELTA_NOVIG_PP_BINS",
    "TRAJECTORY_DELTA_ODDS_GRID",
    "TRAJECTORY_NOVIG_PP_GRID",
    "TRAJECTORY_PATTERNS",
    "TRAJECTORY_PCT_DROP_GRID",
    "VALID_ANALYSIS_MODES",
    "analyze_prematch_drops",
    "analyze_prematch_trajectories",
    "build_prematch_match_record",
    "build_records_from_raw_tables",
    "build_trajectory_match_record",
    "build_trajectory_records_from_raw_tables",
    "classify_main_line_shift_pattern",
    "classify_movement_group",
    "classify_trajectory_pattern",
    "compute_drop_bins",
    "compute_flat_stake_pnl",
    "compute_novig_and_margin",
    "deduplicate_snapshot_rows",
    "evaluate_market_efficiency_guardrail",
    "evaluate_overfit_risk_guardrail",
    "evaluate_records",
    "evaluate_sample_size_guardrail",
    "find_optimal_drop_range",
    "format_terminal_report",
    "format_trajectory_terminal_report",
    "load_dataset_from_json",
    "load_dataset_from_repository",
    "load_dataset_from_supabase",
    "load_trajectory_dataset_from_json",
    "load_trajectory_dataset_from_repository",
    "load_trajectory_dataset_from_supabase",
    "two_proportion_z_test",
    "wilson_ci_95",
]


def __getattr__(name: str) -> Any:
    """Lazily re-export `prematch_drop` symbols so `python3 -m src.analysis.prematch_drop` emits no runpy warning."""
    if name in __all__:
        module = import_module("src.analysis.prematch_drop")
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
