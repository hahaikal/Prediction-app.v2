"""
Companion Zeus Double Support Rules (`1xBet + Zeus` — `*_ZEUS`) with Strict Separation.

Implements the 6 strictly separated Double Support companion modules matching the
6 active single `1xBet` Top-3 rules (`V3_OVR_E6`, `V3_WK_E1`, `V3_WK_E2` for Pre-Match;
`LIVE_E02`, `LIVE_M02`, `LIVE_E04` for Live):

  - Pre-Match : `V3_OVR_E6_ZEUS`, `V3_WK_E1_ZEUS`, `V3_WK_E2_ZEUS`
  - Live      : `LIVE_E02_ZEUS`, `LIVE_M02_ZEUS`, `LIVE_E04_ZEUS`

Refined v2 Criteria (`pipeline_state/quant_zeus_support_v2_refinement.json`):
  - Pre-Match (`PRE_10M`):
      1. `RENTANG_EMAS_ODDS_DIFF_2_TO_5_HIGHER` (`2 <= |S_HA| < 5` pts on `is_1x_main`)
      2. `BIG_MED_PROB_FOLLOW_ZEUS_SAMELINE_GE15PP` (`tournament_size in {'Big', 'Medium'}`)
      3. `CB_LINE_FADE_ZEUS` (fade Zeus line overreaction on different main lines)
  - Live (`GOAL_2_PLUS_10`, `GOAL_1_INSTANT`, `LIVE_M50`):
      1. `RENTANG_EMAS_ODDS_DIFF_2_TO_5_HIGHER` (`2 <= |S_HA| < 5` pts on `is_1x_main`)
      2. `BIG_LEAGUE_PROB_FOLLOW_ZEUS_GE15PP` (`tournament_size == 'Big'`, `|dP| >= 1.5pp`, FOLLOW Zeus)
      3. `CB_LINE_FOLLOW_ZEUS_GE075` (follow Zeus line discrepancy when `picked_hdp >= +0.75`)
      4. `CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP` & `CB_LINE_SHIFT_ZEUS_FIRST_FOLLOW` (score unchanged)

Strict isolation contract:
  - Base `1xBet` rules NEVER depend on Zeus snapshots or `ZEUS_TOKEN`.
  - When Zeus is disconnected, empty, unsynced, or does not confirm, these modules
    quietly return `confirmed=False` (`0` exceptions, `0` mutations to base signals),
    allowing the alert to fire cleanly as `TUNGGAL (1xBET)`.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from src.analysis.cross_bookmaker import (
    build_crossbook_checkpoint_pair,
    build_crossbook_movement_segment,
    compute_odds_diff_points_features,
)
from src.analysis.prematch_drop import EPSILON
from src.rules.base import RuleSignal
from src.rules.live_alert_rules import (
    LIVE_ALERT_CHECKPOINT_G1,
    LIVE_ALERT_CHECKPOINT_G2_INSTANT,
    LIVE_ALERT_CHECKPOINT_G2_P10,
    LIVE_ALERT_CHECKPOINT_HT,
    LIVE_ALERT_CHECKPOINT_M50,
    RULE_NAME_LIVE_E02,
    RULE_NAME_LIVE_E04,
    RULE_NAME_LIVE_M02,
)
from src.rules.prematch_alert_rules import (
    ANALYSIS_MODE_DOUBLE_SUPPORT_ZEUS,
    PREMATCH_ALERT_TRIGGER_CHECKPOINT,
    RULE_NAME_V3_OVR_E6,
    RULE_NAME_V3_WK_E1,
    RULE_NAME_V3_WK_E2,
)

# =============================================================================
# Constants
# =============================================================================

ZEUS_SUPPORT_RULE_SUFFIX: str = "_ZEUS"
ZEUS_SUPPORT_RULE_VERSION: str = "1.1.0-zeus-refined"

RULE_NAME_V3_OVR_E6_ZEUS: str = f"{RULE_NAME_V3_OVR_E6}{ZEUS_SUPPORT_RULE_SUFFIX}"
RULE_NAME_V3_WK_E1_ZEUS: str = f"{RULE_NAME_V3_WK_E1}{ZEUS_SUPPORT_RULE_SUFFIX}"
RULE_NAME_V3_WK_E2_ZEUS: str = f"{RULE_NAME_V3_WK_E2}{ZEUS_SUPPORT_RULE_SUFFIX}"
RULE_NAME_LIVE_E02_ZEUS: str = f"{RULE_NAME_LIVE_E02}{ZEUS_SUPPORT_RULE_SUFFIX}"
RULE_NAME_LIVE_M02_ZEUS: str = f"{RULE_NAME_LIVE_M02}{ZEUS_SUPPORT_RULE_SUFFIX}"
RULE_NAME_LIVE_E04_ZEUS: str = f"{RULE_NAME_LIVE_E04}{ZEUS_SUPPORT_RULE_SUFFIX}"

ZEUS_COMPANION_RULE_MAP: Dict[str, str] = {
    RULE_NAME_V3_OVR_E6: RULE_NAME_V3_OVR_E6_ZEUS,
    RULE_NAME_V3_WK_E1: RULE_NAME_V3_WK_E1_ZEUS,
    RULE_NAME_V3_WK_E2: RULE_NAME_V3_WK_E2_ZEUS,
    RULE_NAME_LIVE_E02: RULE_NAME_LIVE_E02_ZEUS,
    RULE_NAME_LIVE_M02: RULE_NAME_LIVE_M02_ZEUS,
    RULE_NAME_LIVE_E04: RULE_NAME_LIVE_E04_ZEUS,
}

REASON_RENTANG_EMAS_2_TO_5: str = "RENTANG_EMAS_ODDS_DIFF_2_TO_5_HIGHER"
REASON_PM_BIG_MED_PROB_FOLLOW_15PP: str = "BIG_MED_PROB_FOLLOW_ZEUS_SAMELINE_GE15PP"
REASON_PM_LINE_FADE_ZEUS: str = "CB_LINE_FADE_ZEUS"
REASON_LIVE_BIG_PROB_FOLLOW_15PP: str = "BIG_LEAGUE_PROB_FOLLOW_ZEUS_GE15PP"
REASON_LIVE_LINE_FOLLOW_GE075: str = "CB_LINE_FOLLOW_ZEUS_GE075"
REASON_LIVE_MOVE_ZEUS_LEADS_10PP: str = "CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP"
REASON_LIVE_LINE_SHIFT_ZEUS_FIRST: str = "CB_LINE_SHIFT_ZEUS_FIRST_FOLLOW"

STATUS_CONFIRMED: str = "CONFIRMED"
STATUS_NOT_CONFIRMED: str = "NOT_CONFIRMED"
STATUS_ZEUS_UNAVAILABLE: str = "ZEUS_UNAVAILABLE"

ZEUS_DEFAULT_FROM_TAG_BY_CHECKPOINT: Dict[str, Tuple[str, ...]] = {
    LIVE_ALERT_CHECKPOINT_G2_P10: (LIVE_ALERT_CHECKPOINT_G2_INSTANT,),
    LIVE_ALERT_CHECKPOINT_M50: (LIVE_ALERT_CHECKPOINT_HT,),
    LIVE_ALERT_CHECKPOINT_G1: ("LIVE_M20", "LIVE_M10", "LIVE_M1"),
}

_ODDS_KEY_BY_SIDE: Dict[str, str] = {"home": "odds_home", "away": "odds_away"}


@dataclass(frozen=True)
class ZeusSupportAssessment:
    """Structured outcome of evaluating Zeus cross-bookmaker confirmation on 1 checkpoint."""

    confirmed: bool
    phase: str
    checkpoint_tag: str
    predicted_side: str
    status: str = STATUS_ZEUS_UNAVAILABLE
    reasons: List[str] = field(default_factory=list)
    tournament_size: Optional[str] = None
    zeus_main_line_home: Optional[float] = None
    zeus_odds_picked: Optional[float] = None
    ox_odds_picked: Optional[float] = None
    voor_diff_main: Optional[float] = None
    prob_diff_pp: Optional[float] = None
    odds_diff_spread_ha_pts: Optional[float] = None
    odds_diff_quadrant: Optional[str] = None
    from_tag_used: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "confirmed": bool(self.confirmed),
            "phase": self.phase,
            "checkpoint_tag": self.checkpoint_tag,
            "predicted_side": self.predicted_side,
            "status": self.status,
            "reasons": list(self.reasons),
            "tournament_size": self.tournament_size,
            "zeus_main_line_home": self.zeus_main_line_home,
            "zeus_odds_picked": self.zeus_odds_picked,
            "ox_odds_picked": self.ox_odds_picked,
            "voor_diff_main": self.voor_diff_main,
            "prob_diff_pp": self.prob_diff_pp,
            "odds_diff_spread_ha_pts": self.odds_diff_spread_ha_pts,
            "odds_diff_quadrant": self.odds_diff_quadrant,
            "from_tag_used": self.from_tag_used,
        }


# =============================================================================
# Shared Cross-Bookmaker Helpers
# =============================================================================


def _opposite_side(side: str) -> str:
    return "away" if side == "home" else "home"


def _resolve_tournament_size(
    pair: Mapping[str, Any],
    match: Mapping[str, Any],
    zeus_snapshots: Sequence[Mapping[str, Any]],
) -> Optional[str]:
    raw = pair.get("tournament_size") or match.get("tournament_size")
    if not raw:
        raw = next(
            (r.get("tournament_size") for r in zeus_snapshots if r.get("tournament_size")),
            None,
        )
    return str(raw).strip() if raw else None


def _extract_pair_crossbook_metrics(
    pair: Mapping[str, Any],
    predicted_side: str,
) -> Tuple[
    Optional[float],
    Optional[float],
    Optional[float],
    Optional[float],
    Optional[float],
    Optional[float],
    Optional[str],
    bool,
    Optional[float],
]:
    """
    Extract shared Zeus vs 1xBet metrics from a synchronized pair:
      `(z_line, z_odds_pick, ox_odds_pick, voor_diff_main, max_prob_diff_pp,
        spread_ha_pts, quadrant, abs_2_to_5_higher_matches_side, sl_dp_pp_signed)`.
    """
    z_main = pair.get("zeus_main") or {}
    ox_main = pair.get("ox_main") or {}
    odds_key = _ODDS_KEY_BY_SIDE[predicted_side]

    z_line = float(z_main["handicap_line"]) if z_main.get("handicap_line") is not None else None
    z_odds_pick = round(float(z_main[odds_key]), 4) if z_main.get(odds_key) is not None else None
    ox_odds_pick = round(float(ox_main[odds_key]), 4) if ox_main.get(odds_key) is not None else None
    voor_diff = float(pair["voor_diff_main"]) if pair.get("voor_diff_main") is not None else None

    same_lines = list(pair.get("same_line_pairs") or [])
    sl_dp_pp: Optional[float] = None
    if same_lines:
        top_sl = max(same_lines, key=lambda r: abs(float(r.get("prob_home_novig_diff") or 0.0)))
        sl_dp_pp = round(float(top_sl["prob_home_novig_diff"]) * 100.0, 2)

    ox_line = ox_main.get("handicap_line")
    anchor_row = next((r for r in same_lines if bool(r.get("is_1x_main"))), None)
    if anchor_row is None and ox_line is not None:
        anchor_row = next(
            (r for r in same_lines if abs(float(r.get("handicap_line", 999.0)) - float(ox_line)) <= EPSILON),
            None,
        )

    spread_ha_pts: Optional[float] = None
    quadrant: Optional[str] = None
    abs_2_to_5_confirmed = False
    if anchor_row is not None:
        od_feat = compute_odds_diff_points_features(
            anchor_row["odds_home_1x"],
            anchor_row["odds_away_1x"],
            anchor_row["odds_home_zeus"],
            anchor_row["odds_away_zeus"],
        )
        if od_feat is not None:
            spread_ha_pts = float(od_feat["spread_ha_pts"])
            quadrant = str(od_feat["quadrant"])
            if (
                od_feat["abs_spread_bin"] == "abs_2_to_5"
                and od_feat["higher_diff_side"] == predicted_side
            ):
                abs_2_to_5_confirmed = True

    return (
        z_line,
        z_odds_pick,
        ox_odds_pick,
        voor_diff,
        sl_dp_pp,
        spread_ha_pts,
        quadrant,
        abs_2_to_5_confirmed,
        sl_dp_pp,
    )


def _check_live_zeus_movement_confirmation(
    pair_t0: Mapping[str, Any],
    pair_t1: Mapping[str, Any],
    *,
    predicted_side: str,
    segment_key: str,
) -> List[str]:
    """Evaluate score-unchanged Live movement confirmation (`t0 -> t1`) cleanly."""
    seg = build_crossbook_movement_segment(pair_t0, pair_t1, segment_key=segment_key)
    if seg is None or not bool(seg.get("score_unchanged")):
        return []

    hits: List[str] = []
    dz = float(seg["delta_prob_zeus_pp"])
    dx = float(seg["delta_prob_1x_pp"])
    if abs(dz) > abs(dx) + EPSILON and abs(dz - dx) >= 1.0 - EPSILON:
        z_dir = "home" if dz > 0.0 else "away"
        if z_dir == predicted_side:
            hits.append(REASON_LIVE_MOVE_ZEUS_LEADS_10PP)

    zs = float(seg["zeus_main_shift"])
    xs = float(seg["ox_main_shift"])
    if abs(zs) > EPSILON and abs(xs) <= EPSILON:
        shift_dir = "home" if zs < 0.0 else "away"
        if shift_dir == predicted_side:
            hits.append(REASON_LIVE_LINE_SHIFT_ZEUS_FIRST)

    return hits


# =============================================================================
# Pre-Match & Live Double Support Evaluators (`1xBet + Zeus` — Refined v2)
# =============================================================================


def evaluate_prematch_zeus_support(
    match: Mapping[str, Any],
    ox_snapshots: Sequence[Mapping[str, Any]],
    zeus_snapshots: Optional[Sequence[Mapping[str, Any]]],
    predicted_side: str,
    *,
    checkpoint_tag: str = PREMATCH_ALERT_TRIGGER_CHECKPOINT,
) -> ZeusSupportAssessment:
    """
    Evaluate refined Pre-Match Zeus Double Support confirmation at `PRE_10M` relative
    to an already-triggered `1xBet` Pre-Match `predicted_side` (`'home'` or `'away'`).
    """
    side = predicted_side.lower().strip()
    if side not in ("home", "away") or not zeus_snapshots or match.get("const_id") is None:
        return ZeusSupportAssessment(
            confirmed=False,
            phase="pre_match",
            checkpoint_tag=checkpoint_tag,
            predicted_side=side,
            status=STATUS_ZEUS_UNAVAILABLE,
        )

    cid = int(match["const_id"])
    pair_10m = build_crossbook_checkpoint_pair(
        const_id=cid,
        checkpoint_tag=checkpoint_tag,
        phase="pre_match",
        zeus_rows=zeus_snapshots,
        ox_rows=ox_snapshots,
        metadata=match,
    )
    if pair_10m is None:
        return ZeusSupportAssessment(
            confirmed=False,
            phase="pre_match",
            checkpoint_tag=checkpoint_tag,
            predicted_side=side,
            status=STATUS_ZEUS_UNAVAILABLE,
        )

    tsize = _resolve_tournament_size(pair_10m, match, zeus_snapshots)
    (
        z_line,
        z_odds,
        ox_odds,
        voor_diff,
        prob_diff_pp,
        spread_pts,
        quadrant,
        abs_2_to_5_ok,
        sl_dp_pp,
    ) = _extract_pair_crossbook_metrics(pair_10m, side)

    reasons: List[str] = []

    # 1. Rentang Emas (`2 <= |S_HA| < 5` pts on `is_1x_main`, higher diff side == side)
    if abs_2_to_5_ok:
        reasons.append(REASON_RENTANG_EMAS_2_TO_5)

    # 2. Same main line: Zeus implies higher novig prob >= 1.5pp in Big/Medium leagues
    if (
        tsize in ("Big", "Medium")
        and voor_diff is not None
        and abs(voor_diff) <= EPSILON
        and sl_dp_pp is not None
        and abs(sl_dp_pp) >= 1.5 - EPSILON
    ):
        z_dir = "home" if sl_dp_pp > 0.0 else "away"
        if z_dir == side:
            reasons.append(REASON_PM_BIG_MED_PROB_FOLLOW_15PP)

    # 3. Different main lines: fade Zeus overreaction onto 1xBet's line (`CB_LINE_FADE_ZEUS`)
    if voor_diff is not None and abs(voor_diff) > EPSILON:
        z_fav = "home" if voor_diff < -EPSILON else "away"
        if _opposite_side(z_fav) == side:
            reasons.append(REASON_PM_LINE_FADE_ZEUS)

    confirmed = len(reasons) > 0
    return ZeusSupportAssessment(
        confirmed=confirmed,
        phase="pre_match",
        checkpoint_tag=checkpoint_tag,
        predicted_side=side,
        status=STATUS_CONFIRMED if confirmed else STATUS_NOT_CONFIRMED,
        reasons=reasons,
        tournament_size=tsize,
        zeus_main_line_home=z_line,
        zeus_odds_picked=z_odds,
        ox_odds_picked=ox_odds,
        voor_diff_main=voor_diff,
        prob_diff_pp=prob_diff_pp,
        odds_diff_spread_ha_pts=spread_pts,
        odds_diff_quadrant=quadrant,
        from_tag_used=None,
    )


def evaluate_live_zeus_support(
    match: Mapping[str, Any],
    ox_snapshots: Sequence[Mapping[str, Any]],
    zeus_snapshots: Optional[Sequence[Mapping[str, Any]]],
    checkpoint_tag: str,
    predicted_side: str,
    *,
    from_tag: Optional[str] = None,
    picked_side_handicap: Optional[float] = None,
) -> ZeusSupportAssessment:
    """
    Evaluate refined Live Zeus Double Support confirmation at `checkpoint_tag` relative
    to an already-triggered `1xBet` Live `predicted_side` (`'home'` or `'away'`).
    """
    side = predicted_side.lower().strip()
    if side not in ("home", "away") or not zeus_snapshots or match.get("const_id") is None:
        return ZeusSupportAssessment(
            confirmed=False,
            phase="live",
            checkpoint_tag=checkpoint_tag,
            predicted_side=side,
            status=STATUS_ZEUS_UNAVAILABLE,
        )

    cid = int(match["const_id"])
    pair_t1 = build_crossbook_checkpoint_pair(
        const_id=cid,
        checkpoint_tag=checkpoint_tag,
        phase="live",
        zeus_rows=zeus_snapshots,
        ox_rows=ox_snapshots,
        metadata=match,
    )
    if pair_t1 is None:
        return ZeusSupportAssessment(
            confirmed=False,
            phase="live",
            checkpoint_tag=checkpoint_tag,
            predicted_side=side,
            status=STATUS_ZEUS_UNAVAILABLE,
        )

    tsize = _resolve_tournament_size(pair_t1, match, zeus_snapshots)
    (
        z_line,
        z_odds,
        ox_odds,
        voor_diff,
        prob_diff_pp,
        spread_pts,
        quadrant,
        abs_2_to_5_ok,
        sl_dp_pp,
    ) = _extract_pair_crossbook_metrics(pair_t1, side)

    resolved_picked_hdp = picked_side_handicap
    if resolved_picked_hdp is None:
        ox_line_raw = (pair_t1.get("ox_main") or {}).get("handicap_line")
        if ox_line_raw is not None:
            resolved_picked_hdp = float(ox_line_raw) if side == "home" else -float(ox_line_raw)

    reasons: List[str] = []

    # 1. Dynamic movement lead >= 1.0pp & Zeus-first line shift on score-unchanged segment
    candidate_from_tags = (
        (from_tag,)
        if from_tag
        else ZEUS_DEFAULT_FROM_TAG_BY_CHECKPOINT.get(checkpoint_tag, ())
    )
    from_tag_used: Optional[str] = None
    for ftag in candidate_from_tags:
        pair_t0 = build_crossbook_checkpoint_pair(
            const_id=cid,
            checkpoint_tag=ftag,
            phase="live",
            zeus_rows=zeus_snapshots,
            ox_rows=ox_snapshots,
            metadata=match,
        )
        if pair_t0 is not None:
            from_tag_used = ftag
            reasons.extend(
                _check_live_zeus_movement_confirmation(
                    pair_t0,
                    pair_t1,
                    predicted_side=side,
                    segment_key=f"{ftag.lower()}__to__{checkpoint_tag.lower()}",
                )
            )
            break

    # 2. Rentang Emas (`2 <= |S_HA| < 5` pts on `is_1x_main`, higher diff side == side)
    if abs_2_to_5_ok:
        reasons.append(REASON_RENTANG_EMAS_2_TO_5)

    # 3. Pooled Big-League confirmation: follow Zeus probability lead >= 1.5pp
    if tsize == "Big" and sl_dp_pp is not None and abs(sl_dp_pp) >= 1.5 - EPSILON:
        z_side = "home" if sl_dp_pp > 0.0 else "away"
        if z_side == side:
            reasons.append(REASON_LIVE_BIG_PROB_FOLLOW_15PP)

    # 4. Line disagreement follow Zeus specifically on >= +0.75 underdog spots
    if (
        voor_diff is not None
        and abs(voor_diff) > EPSILON
        and resolved_picked_hdp is not None
        and float(resolved_picked_hdp) >= 0.75 - EPSILON
    ):
        z_fav = "home" if voor_diff < -EPSILON else "away"
        if z_fav == side:
            reasons.append(REASON_LIVE_LINE_FOLLOW_GE075)

    confirmed = len(reasons) > 0
    return ZeusSupportAssessment(
        confirmed=confirmed,
        phase="live",
        checkpoint_tag=checkpoint_tag,
        predicted_side=side,
        status=STATUS_CONFIRMED if confirmed else STATUS_NOT_CONFIRMED,
        reasons=reasons,
        tournament_size=tsize,
        zeus_main_line_home=z_line,
        zeus_odds_picked=z_odds,
        ox_odds_picked=ox_odds,
        voor_diff_main=voor_diff,
        prob_diff_pp=prob_diff_pp,
        odds_diff_spread_ha_pts=spread_pts,
        odds_diff_quadrant=quadrant,
        from_tag_used=from_tag_used,
    )


# =============================================================================
# Non-Intrusive Portfolio Attachment (`*_ZEUS` Companion Rows)
# =============================================================================


def _build_companion_signals(
    base_signals: Sequence[RuleSignal],
    assessment: ZeusSupportAssessment,
) -> List[RuleSignal]:
    """Construct `*_ZEUS` companion `RuleSignal` objects without mutating base signals."""
    z_dict = assessment.to_dict()
    companions: List[RuleSignal] = []
    for base_sig in base_signals:
        comp_name = ZEUS_COMPANION_RULE_MAP.get(
            base_sig.rule_name,
            f"{base_sig.rule_name}{ZEUS_SUPPORT_RULE_SUFFIX}",
        )
        comp_factors = copy.deepcopy(base_sig.analysis_factors)
        comp_factors["analysis_mode"] = ANALYSIS_MODE_DOUBLE_SUPPORT_ZEUS
        comp_factors["base_rule_name"] = base_sig.rule_name
        comp_factors["zeus_support"] = z_dict
        comp_factors["zeus_support_reasons"] = list(assessment.reasons)
        companions.append(
            RuleSignal(
                rule_name=comp_name,
                rule_version=ZEUS_SUPPORT_RULE_VERSION,
                triggered_checkpoint=base_sig.triggered_checkpoint,
                predicted_side=base_sig.predicted_side,
                line_at_trigger=base_sig.line_at_trigger,
                odds_at_trigger=base_sig.odds_at_trigger,
                analysis_factors=comp_factors,
            )
        )
    return companions


def _apply_assessment_to_portfolio(
    portfolio: Any,
    assessment: ZeusSupportAssessment,
) -> ZeusSupportAssessment:
    z_dict = assessment.to_dict()
    portfolio.zeus_support = z_dict
    portfolio.zeus_support_signals = (
        _build_companion_signals(portfolio.signals, assessment)
        if assessment.confirmed
        else []
    )
    return assessment


def attach_prematch_zeus_support(
    portfolio: Any,
    match: Mapping[str, Any],
    ox_snapshots: Sequence[Mapping[str, Any]],
    zeus_snapshots: Optional[Sequence[Mapping[str, Any]]],
) -> Optional[ZeusSupportAssessment]:
    """
    Safely attach Pre-Match Zeus Double Support evaluation onto a `PortfolioEvaluationResult`.
    Leaves single `1xBet` signals untouched if Zeus is missing, disabled, or disagrees.
    """
    if (
        not portfolio.should_send_telegram
        or not portfolio.signals
        or portfolio.predicted_side not in ("home", "away")
    ):
        return None
    try:
        assessment = evaluate_prematch_zeus_support(
            match=match,
            ox_snapshots=ox_snapshots,
            zeus_snapshots=zeus_snapshots,
            predicted_side=str(portfolio.predicted_side),
        )
    except Exception:
        assessment = ZeusSupportAssessment(
            confirmed=False,
            phase="pre_match",
            checkpoint_tag=PREMATCH_ALERT_TRIGGER_CHECKPOINT,
            predicted_side=str(portfolio.predicted_side),
            status=STATUS_ZEUS_UNAVAILABLE,
        )
    return _apply_assessment_to_portfolio(portfolio, assessment)


def attach_live_zeus_support(
    portfolio: Any,
    match: Mapping[str, Any],
    ox_snapshots: Sequence[Mapping[str, Any]],
    zeus_snapshots: Optional[Sequence[Mapping[str, Any]]],
    *,
    from_tag: Optional[str] = None,
) -> Optional[ZeusSupportAssessment]:
    """
    Safely attach Live Zeus Double Support evaluation onto a `LivePortfolioEvaluationResult`.
    Leaves single `1xBet` signals untouched if Zeus is missing, disabled, or disagrees.
    """
    if (
        not portfolio.should_send_telegram
        or not portfolio.signals
        or portfolio.predicted_side not in ("home", "away")
    ):
        return None
    try:
        assessment = evaluate_live_zeus_support(
            match=match,
            ox_snapshots=ox_snapshots,
            zeus_snapshots=zeus_snapshots,
            checkpoint_tag=str(portfolio.checkpoint_tag),
            predicted_side=str(portfolio.predicted_side),
            from_tag=from_tag,
            picked_side_handicap=portfolio.picked_side_handicap,
        )
    except Exception:
        assessment = ZeusSupportAssessment(
            confirmed=False,
            phase="live",
            checkpoint_tag=str(portfolio.checkpoint_tag),
            predicted_side=str(portfolio.predicted_side),
            status=STATUS_ZEUS_UNAVAILABLE,
        )
    return _apply_assessment_to_portfolio(portfolio, assessment)
