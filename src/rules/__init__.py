"""Modular Rule Engine foundation for Phase 2 prediction rules and Pre-Match Telegram alerts."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from src.rules.base import BasePredictionRule, RuleSignal, settle_asian_handicap_outcome

if TYPE_CHECKING:
    from src.rules.prematch_alert_rules import (
        CANONICAL_PREMATCH_RULES_IN_PRIORITY_ORDER,
        CAUTION_BALANCED_FLAT_VIG,
        CAUTION_EQUAL_SYM_TRIGGER,
        CAUTION_SHIFT_REBOUND_WHIPSAW,
        HISTORICAL_RULE_BENCHMARKS,
        PORTFOLIO_DECISION_NO_SIGNAL,
        PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT,
        PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
        PORTFOLIO_DECISION_SINGLE_SIGNAL,
        PREMATCH_ALERT_RULE_VERSION,
        PREMATCH_ALERT_TRIGGER_CHECKPOINT,
        PREMATCH_SNAPSHOT_QUERY_TAGS,
        REQUIRED_3PT_PREMATCH_CHECKPOINTS,
        RULE_1_LATE_ASYM_UNDERDOG,
        RULE_2_WK_EARLY_UNDERDOG_RIDGE,
        RULE_3_WK_LATE_SHIFT_FAVORITE,
        RULE_4_HOME_SHARP_VIG_SNIPER,
        RULE_NAME_SNIPER_TB02_TB01,
        RULE_NAME_V3_OVR_E5,
        RULE_NAME_V3_WK_E1,
        RULE_NAME_V3_WK_E2,
        RULE_PRIORITY_ORDER,
        TIER_BADGE_MAIN_STAR,
        TIER_BADGE_MAIN_SUPER_GT020,
        TIER_BADGE_SNIPER_EXPERIMENTAL,
        PortfolioEvaluationResult,
        build_3pt_record_from_snapshots,
        compute_picked_side_handicap,
        evaluate_prematch_alert_portfolio,
        evaluate_prematch_alert_portfolio_from_record,
        persist_portfolio_evaluations_idempotent,
        resolve_match_portfolio_decision,
        settle_pending_rule_evaluations_for_match,
    )

_PREMATCH_ALERT_EXPORTS: frozenset[str] = frozenset(
    {
        "RULE_1_LATE_ASYM_UNDERDOG",
        "RULE_2_WK_EARLY_UNDERDOG_RIDGE",
        "RULE_3_WK_LATE_SHIFT_FAVORITE",
        "RULE_4_HOME_SHARP_VIG_SNIPER",
        "CANONICAL_PREMATCH_RULES_IN_PRIORITY_ORDER",
        "RULE_NAME_V3_OVR_E5",
        "RULE_NAME_V3_WK_E1",
        "RULE_NAME_V3_WK_E2",
        "RULE_NAME_SNIPER_TB02_TB01",
        "RULE_PRIORITY_ORDER",
        "PREMATCH_ALERT_RULE_VERSION",
        "PREMATCH_ALERT_TRIGGER_CHECKPOINT",
        "REQUIRED_3PT_PREMATCH_CHECKPOINTS",
        "PREMATCH_SNAPSHOT_QUERY_TAGS",
        "PORTFOLIO_DECISION_NO_SIGNAL",
        "PORTFOLIO_DECISION_SINGLE_SIGNAL",
        "PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE",
        "PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT",
        "TIER_BADGE_MAIN_STAR",
        "TIER_BADGE_MAIN_SUPER_GT020",
        "TIER_BADGE_SNIPER_EXPERIMENTAL",
        "CAUTION_SHIFT_REBOUND_WHIPSAW",
        "CAUTION_BALANCED_FLAT_VIG",
        "CAUTION_EQUAL_SYM_TRIGGER",
        "HISTORICAL_RULE_BENCHMARKS",
        "PortfolioEvaluationResult",
        "compute_picked_side_handicap",
        "build_3pt_record_from_snapshots",
        "resolve_match_portfolio_decision",
        "evaluate_prematch_alert_portfolio_from_record",
        "evaluate_prematch_alert_portfolio",
        "persist_portfolio_evaluations_idempotent",
        "settle_pending_rule_evaluations_for_match",
    }
)

__all__ = [
    "BasePredictionRule",
    "RuleSignal",
    "settle_asian_handicap_outcome",
    *sorted(_PREMATCH_ALERT_EXPORTS),
]


def __getattr__(name: str) -> Any:
    if name in _PREMATCH_ALERT_EXPORTS:
        from src.rules import prematch_alert_rules as _mod

        return getattr(_mod, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
