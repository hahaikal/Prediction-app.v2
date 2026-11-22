"""Worker (b): Pre-match & Live Checkpoint Tracker with Goal-Trigger Polling."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.config import AppConfig
from src.db.repository import DatabaseRepository
from src.engine.state_machine import MatchTrackingState
from src.scraper.parser import (
    extract_live_score_and_minute,
    is_handicap_market_blocked,
    is_valid_football_match,
    parse_game_events_snapshot,
    unwrap_games_feed,
)
from src.scraper.session import OneXBetSessionManager

logger = logging.getLogger(__name__)


class CheckpointTrackerWorker:
    """
    Executes scheduled pre-match checkpoints (`PRE_5H`, `PRE_1H`, `PRE_30M`, `PRE_10M`)
    and live checkpoints (`LIVE_M1`, `LIVE_M10`, `LIVE_M20`, `LIVE_HT`, `LIVE_M50`, plus
    `GOAL_{N}_INSTANT`, `GOAL_{N}_PLUS_10`, `GOAL_{N}_PLUS_15` up to minute 50).
    """

    def __init__(
        self,
        config: AppConfig,
        session: OneXBetSessionManager,
        repository: DatabaseRepository,
    ) -> None:
        self.config = config
        self.session = session
        self.repository = repository

    @staticmethod
    def _parse_kickoff(kickoff_ts: str | datetime) -> datetime:
        if isinstance(kickoff_ts, datetime):
            return kickoff_ts if kickoff_ts.tzinfo else kickoff_ts.replace(tzinfo=timezone.utc)
        text = str(kickoff_ts).replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    async def capture_checkpoint_snapshot(
        self,
        const_id: int,
        game_id: int,
        checkpoint_tag: str,
        phase: str,
        is_instant_goal: bool = False,
    ) -> bool:
        """
        Fetch `gameEvents` for `game_id` and save the 3 balanced handicap rows.
        For `GOAL_{N}_INSTANT`, retries every `instant_goal_retry_sec` (5-10s) up to
        `instant_goal_max_wait_sec` (2-3 min) while the bookmaker locks markets (`blocked: true`).
        """
        is_live = phase == "live"
        elapsed = 0.0
        retry_step = self.config.instant_goal_retry_sec
        max_wait = self.config.instant_goal_max_wait_sec if is_instant_goal else 0.0

        while True:
            payload = await self.session.fetch_game_events(game_id=game_id, is_live=is_live)
            if is_instant_goal and is_handicap_market_blocked(payload) and elapsed < max_wait:
                logger.info(
                    "Market blocked after goal for const_id=%d (%s). Retrying in %.1fs...",
                    const_id,
                    checkpoint_tag,
                    retry_step,
                )
                await asyncio.sleep(retry_step)
                elapsed += retry_step
                continue

            rows, _ = parse_game_events_snapshot(
                payload,
                const_id=const_id,
                checkpoint_tag=checkpoint_tag,
                phase=phase,
                config=self.config,
            )
            if not rows:
                logger.warning(
                    "No valid unblocked handicap lines found for const_id=%d at %s",
                    const_id,
                    checkpoint_tag,
                )
                return False

            self.repository.save_odds_snapshot_rows(rows)
            logger.info(
                "Saved %d snapshot rows for const_id=%d at checkpoint=%s",
                len(rows),
                const_id,
                checkpoint_tag,
            )
            return True

    async def process_prematch_checkpoints(self, now: Optional[datetime] = None) -> int:
        """Check all `scheduled` matches and trigger any due `PRE_*` checkpoints."""
        current_time = now or datetime.now(timezone.utc)
        scheduled_matches = self.repository.list_matches_by_status(["scheduled"])
        triggered_count = 0

        for match in scheduled_matches:
            const_id = int(match["const_id"])
            game_id = match.get("prematch_game_id")
            if not game_id:
                continue

            kickoff_dt = self._parse_kickoff(match["kickoff_ts"])
            minutes_until_kickoff = (kickoff_dt - current_time).total_seconds() / 60.0
            state = MatchTrackingState.from_dict(
                match.get("tracking_state"), status=match.get("status", "scheduled")
            )

            due_tags = state.get_due_prematch_checkpoints(minutes_until_kickoff)
            if not due_tags:
                continue

            for tag in due_tags:
                try:
                    saved = await self.capture_checkpoint_snapshot(
                        const_id=const_id,
                        game_id=int(game_id),
                        checkpoint_tag=tag,
                        phase="pre_match",
                        is_instant_goal=False,
                    )
                    if saved:
                        state.mark_checkpoint_completed(tag)
                        triggered_count += 1
                    else:
                        state._cancel_checkpoint(tag)
                except Exception as exc:
                    logger.warning(
                        "Error capturing pre-match checkpoint %s for const_id=%d: %s",
                        tag,
                        const_id,
                        exc,
                    )

            self.repository.update_match_state(
                const_id=const_id,
                status=state.status,
                tracking_state=state.to_dict(),
            )

        return triggered_count

    async def process_live_feed_payload(self, live_feed_payload: Any) -> int:
        """
        Process a 1xBet Live Football Feed (`games1x2` live) tick:
        - Links `live_game_id` via `constId` (`const_id`).
        - Stores fallback live score (`last_score_home`, `last_score_away`) in `tracking_state`.
        - Evaluates live checkpoints & Goal-Trigger state machine up to minute 50.
        """
        games = unwrap_games_feed(live_feed_payload)
        triggered_count = 0

        for game in games:
            if not is_valid_football_match(game):
                continue

            const_id = int(game.get("constId") or game.get("mainConstId"))
            live_game_id = int(game["id"])
            match = self.repository.get_match(const_id)
            if match is None:
                continue

            if match.get("status") in ("awaiting_ft", "finished", "cancelled"):
                continue

            if game.get("nonStarted") is True:
                continue

            scores = game.get("scores") if isinstance(game.get("scores"), dict) else {}
            if str(scores.get("info") or "").lower().startswith("pre-match"):
                continue

            score_home, score_away, raw_minute, is_halftime = extract_live_score_and_minute(
                scores, str(game.get("periodName") or "")
            )
            match_minute = raw_minute if raw_minute is not None else 1

            state = MatchTrackingState.from_dict(
                match.get("tracking_state"), status=match.get("status", "live")
            )
            due_tags, goal_events = state.evaluate_live_tick(
                match_minute=match_minute,
                score_home=score_home,
                score_away=score_away,
                is_halftime=is_halftime,
            )

            for ge in goal_events:
                self.repository.insert_goal_event({"const_id": const_id, **ge})

            for tag in due_tags:
                is_instant = tag.endswith("_INSTANT")
                try:
                    saved = await self.capture_checkpoint_snapshot(
                        const_id=const_id,
                        game_id=live_game_id,
                        checkpoint_tag=tag,
                        phase="live",
                        is_instant_goal=is_instant,
                    )
                    if saved:
                        state.mark_checkpoint_completed(tag)
                        triggered_count += 1
                    else:
                        state._cancel_checkpoint(tag)
                except Exception as exc:
                    logger.warning(
                        "Error capturing live checkpoint %s for const_id=%d: %s",
                        tag,
                        const_id,
                        exc,
                    )

            state.check_and_finalize_cutoff(match_minute)
            self.repository.update_match_state(
                const_id=const_id,
                status=state.status,
                tracking_state=state.to_dict(),
                live_game_id=live_game_id,
            )

        return triggered_count

    async def run_forever(self) -> None:
        """Continuously monitor pre-match and live checkpoints every 20-30 seconds."""
        while True:
            try:
                await self.process_prematch_checkpoints()
                live_payload = await self.session.fetch_live_feed(count=self.config.feed_count)
                await self.process_live_feed_payload(live_payload)
            except Exception as exc:
                logger.error("CheckpointTrackerWorker error: %s", exc)
            await asyncio.sleep(self.config.live_poll_interval_sec)
