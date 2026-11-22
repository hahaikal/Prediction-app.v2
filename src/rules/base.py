"""
Base Interface for Phase 2 Custom Prediction Rules & Asian Handicap Settlement.
Allows adding custom rule evaluators on top of historical Supabase `odds_snapshots`
without modifying the Phase 1 data collector.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class RuleSignal:
    """Output signal emitted when a custom prediction rule triggers at a checkpoint."""

    rule_name: str
    rule_version: str
    triggered_checkpoint: str
    predicted_side: str  # 'home' or 'away'
    line_at_trigger: float
    odds_at_trigger: float
    analysis_factors: Dict[str, Any] = field(default_factory=dict)


class BasePredictionRule(ABC):
    """Abstract base interface for Phase 2 prediction rules."""

    rule_name: str = "base_rule"
    rule_version: str = "1.0.0"

    @abstractmethod
    def evaluate(
        self,
        match: Dict[str, Any],
        snapshots: List[Dict[str, Any]],
        goal_events: List[Dict[str, Any]],
    ) -> Optional[RuleSignal]:
        """
        Inspect a match's recorded `odds_snapshots` and `goal_events` up to the
        current checkpoint and return a `RuleSignal` if the rule criteria are met.
        """
        raise NotImplementedError


def settle_asian_handicap_outcome(
    predicted_side: str,
    line_at_trigger_home: float,
    final_score_home: int,
    final_score_away: int,
) -> str:
    """
    Compute the Asian Handicap settlement outcome ('win', 'half_win', 'push',
    'half_lose', 'lose') given the predicted side ('home' or 'away'), the
    handicap line normalized to Home perspective, and final Full-Time scores.
    """
    side = predicted_side.lower().strip()
    if side not in ("home", "away"):
        raise ValueError(f"predicted_side must be 'home' or 'away', got {predicted_side!r}")

    if side == "home":
        effective_diff = (final_score_home - final_score_away) + float(line_at_trigger_home)
    else:
        effective_diff = (final_score_away - final_score_home) - float(line_at_trigger_home)

    effective_diff = round(effective_diff, 2)
    if effective_diff > 0.25:
        return "win"
    if effective_diff == 0.25:
        return "half_win"
    if effective_diff == 0.0:
        return "push"
    if effective_diff == -0.25:
        return "half_lose"
    return "lose"
