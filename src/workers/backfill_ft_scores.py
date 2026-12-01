"""Backfill utility for upgrading `1xbet_fallback` (M50) & overdue `awaiting_ft` matches
to official 90-minute Full-Time scores via `MultiSourceFTResolver`.

Usage:
    python3 -m src.workers.backfill_ft_scores --dry-run
    python3 -m src.workers.backfill_ft_scores
"""

from __future__ import annotations

import argparse
import json
import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from src.config import AppConfig
from src.db.repository import DatabaseRepository, build_repository
from src.rules.prematch_alert_rules import settle_pending_rule_evaluations_for_match
from src.workers.ft_settlement_worker import (
    MultiSourceFTResolver,
    _parse_kickoff_utc,
    build_updated_tracking_state,
)

logger = logging.getLogger(__name__)


def _compute_finished_score_metrics(matches: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute goal distribution metrics (avg goals/match, 0-0 count & rate) for finished matches."""
    total = len(matches)
    if total == 0:
        return {
            "count": 0,
            "avg_goals_per_match": 0.0,
            "zero_zero_count": 0,
            "zero_zero_pct": 0.0,
        }
    total_goals = sum(
        int(m.get("final_score_home") or 0) + int(m.get("final_score_away") or 0)
        for m in matches
    )
    zero_zero = sum(
        1
        for m in matches
        if int(m.get("final_score_home") or 0) == 0 and int(m.get("final_score_away") or 0) == 0
    )
    return {
        "count": total,
        "avg_goals_per_match": round(total_goals / total, 4),
        "zero_zero_count": zero_zero,
        "zero_zero_pct": round(100.0 * zero_zero / total, 2),
    }


def run_ft_backfill(
    config: AppConfig,
    repository: DatabaseRepository,
    resolver: Optional[MultiSourceFTResolver] = None,
    dry_run: bool = False,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Backfill official 90-minute Full-Time scores for:
      1. All `finished` matches currently marked `score_source = '1xbet_fallback'`, AND
      2. All `awaiting_ft` matches whose `kickoff_ts + ft_settlement_delay_minutes <= now`.

    Updates Supabase with `score_source = 'external_api'` (satisfying the DB CHECK constraint)
    and preserves provenance (`ft_provider`, `m50_score_before_backfill`, `ft_backfilled_at`,
    `ft_match_method`, `ft_raw_score`) in `tracking_state` JSONB.
    """
    current_time = now or datetime.now(timezone.utc)

    finished_before = repository.list_finished_matches()
    fallback_targets = [
        m for m in finished_before if m.get("score_source") == "1xbet_fallback"
    ]
    awaiting_all = repository.list_matches_by_status(["awaiting_ft"])
    awaiting_overdue: List[Dict[str, Any]] = []
    for m in awaiting_all:
        ko_dt = _parse_kickoff_utc(m["kickoff_ts"])
        if current_time >= ko_dt + timedelta(minutes=config.ft_settlement_delay_minutes):
            awaiting_overdue.append(m)

    targets: List[Tuple[Dict[str, Any], str]] = (
        [(m, "1xbet_fallback") for m in fallback_targets]
        + [(m, "awaiting_ft_overdue") for m in awaiting_overdue]
    )

    metrics_before_all = _compute_finished_score_metrics(finished_before)
    metrics_before_fallback = _compute_finished_score_metrics(fallback_targets)

    active_resolver = resolver or MultiSourceFTResolver(config)
    prewarmed = active_resolver.prewarm_1xbet_results([m for m, _ in targets])
    logger.info(
        "FT Backfill starting: %d fallback + %d overdue awaiting_ft targets (prewarmed %d 1xBet results, dry_run=%s).",
        len(fallback_targets),
        len(awaiting_overdue),
        prewarmed,
        dry_run,
    )

    provider_counts: Counter[str] = Counter()
    method_counts: Counter[str] = Counter()
    upgraded_count = 0
    upgraded_from_fallback = 0
    upgraded_from_awaiting = 0
    score_changed_count = 0
    score_unchanged_count = 0
    extra_time_trimmed_count = 0
    rule_evaluations_settled_count = 0
    unresolved_matches: List[Dict[str, Any]] = []
    sample_changes: List[Dict[str, Any]] = []

    # Track simulated post-backfill state for dry-run reporting
    simulated_by_id: Dict[int, Dict[str, Any]] = {
        int(m["const_id"]): dict(m) for m in finished_before
    }

    for match, origin in targets:
        const_id = int(match["const_id"])
        tracking_state = match.get("tracking_state") or {}
        if origin == "1xbet_fallback":
            old_h = int(match.get("final_score_home") or 0)
            old_a = int(match.get("final_score_away") or 0)
        else:
            old_h = int(tracking_state.get("last_score_home", 0))
            old_a = int(tracking_state.get("last_score_away", 0))

        resolution = active_resolver.resolve_match(match, now=current_time)
        if resolution is None:
            unresolved_matches.append(
                {
                    "const_id": const_id,
                    "origin": origin,
                    "kickoff_ts": match.get("kickoff_ts"),
                    "league_name": match.get("league_name"),
                    "home_team": match.get("home_team"),
                    "away_team": match.get("away_team"),
                    "current_score": f"{old_h}-{old_a}",
                }
            )
            continue

        new_h, new_a = resolution.score_home, resolution.score_away
        changed = (new_h, new_a) != (old_h, old_a)
        if changed:
            score_changed_count += 1
            if len(sample_changes) < 20:
                sample_changes.append(
                    {
                        "const_id": const_id,
                        "match": f"{match['home_team']} vs {match['away_team']}",
                        "league": match.get("league_name"),
                        "old_m50": f"{old_h}-{old_a}",
                        "new_ft90": f"{new_h}-{new_a}",
                        "provider": resolution.ft_provider,
                        "raw_score": resolution.raw_score,
                    }
                )
        else:
            score_unchanged_count += 1

        if resolution.went_to_extra_time_or_pens:
            extra_time_trimmed_count += 1

        updated_state = build_updated_tracking_state(
            existing_state=tracking_state,
            resolution=resolution,
            previous_score=(old_h, old_a),
            resolved_at=current_time,
            is_backfill=True,
        )
        updated_state.pop("rule_settlement_deferred", None)

        if not dry_run:
            repository.update_final_score(
                const_id=const_id,
                final_score_home=new_h,
                final_score_away=new_a,
                score_source="external_api",
                tracking_state=updated_state,
            )
            try:
                rule_evaluations_settled_count += settle_pending_rule_evaluations_for_match(
                    repository=repository,
                    const_id=const_id,
                    final_score_home=new_h,
                    final_score_away=new_a,
                    score_source="external_api",
                    tracking_state=updated_state,
                    ft_provider=resolution.ft_provider,
                    settled_at=current_time,
                )
            except Exception as rule_exc:
                logger.warning(
                    "Backfill silent rule settlement error for const_id=%d: %s",
                    const_id,
                    rule_exc,
                )

        provider_counts[resolution.ft_provider] += 1
        method_counts[resolution.match_method] += 1
        upgraded_count += 1
        if origin == "1xbet_fallback":
            upgraded_from_fallback += 1
        else:
            upgraded_from_awaiting += 1

        sim_rec = dict(match)
        sim_rec["final_score_home"] = new_h
        sim_rec["final_score_away"] = new_a
        sim_rec["score_source"] = "external_api"
        sim_rec["status"] = "finished"
        sim_rec["tracking_state"] = updated_state
        simulated_by_id[const_id] = sim_rec

    if dry_run:
        finished_after = list(simulated_by_id.values())
    else:
        finished_after = repository.list_finished_matches()

    source_counts_after = dict(Counter(m.get("score_source") for m in finished_after))
    metrics_after_all = _compute_finished_score_metrics(finished_after)
    metrics_after_external = _compute_finished_score_metrics(
        [m for m in finished_after if m.get("score_source") == "external_api"]
    )

    summary: Dict[str, Any] = {
        "dry_run": dry_run,
        "executed_at": current_time.astimezone(timezone.utc).isoformat(),
        "targets": {
            "fallback_count": len(fallback_targets),
            "awaiting_ft_overdue_count": len(awaiting_overdue),
            "total_targets": len(targets),
        },
        "results": {
            "upgraded_total": upgraded_count,
            "upgraded_from_fallback": upgraded_from_fallback,
            "upgraded_from_awaiting": upgraded_from_awaiting,
            "unresolved_count": len(unresolved_matches),
            "coverage_pct_of_targets": round(
                100.0 * upgraded_count / len(targets), 2
            )
            if targets
            else 100.0,
            "score_changed_count": score_changed_count,
            "score_unchanged_count": score_unchanged_count,
            "score_changed_pct_of_upgraded": round(
                100.0 * score_changed_count / upgraded_count, 2
            )
            if upgraded_count
            else 0.0,
            "extra_time_trimmed_to_90m_count": extra_time_trimmed_count,
            "rule_evaluations_settled_count": rule_evaluations_settled_count,
            "by_provider": dict(provider_counts),
            "by_match_method": dict(method_counts),
        },
        "database_metrics_before": {
            "all_finished": metrics_before_all,
            "fallback_subset": metrics_before_fallback,
        },
        "database_metrics_after": {
            "score_source_counts": source_counts_after,
            "all_finished": metrics_after_all,
            "external_api_subset": metrics_after_external,
        },
        "sample_score_changes": sample_changes,
        "unresolved_matches": unresolved_matches,
    }
    return summary


def main() -> None:
    """CLI entry point for FT score backfill."""
    parser = argparse.ArgumentParser(
        description="Backfill official 90-minute Full-Time scores for 1xbet_fallback matches."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve matches and print summary without writing changes to Supabase.",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = AppConfig.from_env()
    repository = build_repository(config)
    summary = run_ft_backfill(config=config, repository=repository, dry_run=args.dry_run)
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
