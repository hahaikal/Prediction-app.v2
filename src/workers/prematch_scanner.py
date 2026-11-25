"""Worker (a): Pre-match Football Feed Scanner (`prematch_scanner`)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from src.config import AppConfig
from src.db.repository import DatabaseRepository
from src.engine.state_machine import MatchTrackingState
from src.scraper.parser import (
    is_valid_football_match,
    parse_match_discovery,
    unwrap_games_feed,
)
from src.scraper.session import OneXBetSessionManager

logger = logging.getLogger(__name__)


class PrematchScannerWorker:
    """
    Periodically polls 1xBet Pre-match Football Feed (`games1x2` / `Get1x2_VZip`),
    applies the 6 mandatory filtering criteria, and registers valid matches
    in the `matches` table using `constId` (`const_id`) as Primary Key.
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

    def process_feed_payload(
        self,
        feed_payload: Any,
        now: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Filter and upsert valid pre-match games from a `games1x2` JSON payload.
        - Newly discovered matches (`existing is None`) must have kickoff >=
          `config.min_prematch_lead_minutes` (default 300m / 5h) and `eventsCount >= min_events_count`.
        - Existing matches in `live`, `awaiting_ft`, `finished`, or `cancelled` are skipped
          immediately so historical/active states are never overwritten.
        - Existing `scheduled` matches are only re-upserted if `prematch_game_id` changed,
          eliminating redundant 5-minute batch writes to Supabase.
        """
        current_time = now or datetime.now(timezone.utc)
        games = unwrap_games_feed(feed_payload)

        # Prefetch existing tracked matches (served from RAM when CachedDatabaseRepository is active)
        existing_rows = self.repository.list_matches_by_status(
            ["scheduled", "live", "awaiting_ft", "finished", "cancelled"]
        )
        existing_map: Dict[int, Dict[str, Any]] = {
            int(row["const_id"]): row for row in existing_rows if "const_id" in row
        }

        to_upsert_by_const: Dict[int, Dict[str, Any]] = {}
        skipped_lead_time = 0
        skipped_low_events = 0
        skipped_unchanged = 0
        skipped_non_scheduled = 0

        for game in games:
            if not is_valid_football_match(game):
                continue

            parsed = parse_match_discovery(game)
            const_id = int(parsed["const_id"])
            existing = existing_map.get(const_id)

            if existing is None:
                kickoff_str = str(parsed["kickoff_ts"]).replace("Z", "+00:00")
                kickoff_dt = datetime.fromisoformat(kickoff_str)
                if kickoff_dt.tzinfo is None:
                    kickoff_dt = kickoff_dt.replace(tzinfo=timezone.utc)
                minutes_until_kickoff = (kickoff_dt - current_time).total_seconds() / 60.0
                if minutes_until_kickoff < self.config.min_prematch_lead_minutes:
                    skipped_lead_time += 1
                    continue

                if int(parsed.get("events_count") or 0) < self.config.min_events_count:
                    skipped_low_events += 1
                    continue

                initial_state = MatchTrackingState(status="scheduled")
                parsed["status"] = "scheduled"
                parsed["tracking_state"] = initial_state.to_dict()
            else:
                existing_status = str(existing.get("status") or "scheduled")
                if existing_status != "scheduled":
                    skipped_non_scheduled += 1
                    continue

                new_prematch_id = parsed.get("prematch_game_id")
                old_prematch_id = existing.get("prematch_game_id")
                if new_prematch_id is None or old_prematch_id == new_prematch_id:
                    skipped_unchanged += 1
                    continue

                parsed["status"] = "scheduled"
                parsed["tracking_state"] = existing.get("tracking_state") or MatchTrackingState(
                    status="scheduled"
                ).to_dict()

            to_upsert_by_const[const_id] = parsed

        batch_records = list(to_upsert_by_const.values())
        registered = (
            self.repository.upsert_matches_batch(batch_records, chunk_size=100)
            if batch_records
            else []
        )

        logger.info(
            "PrematchScanner processed %d raw games -> %d upserted "
            "(skipped %d unchanged scheduled, %d active/finished, %d kickoff < %d min, %d eventsCount < %d).",
            len(games),
            len(registered),
            skipped_unchanged,
            skipped_non_scheduled,
            skipped_lead_time,
            self.config.min_prematch_lead_minutes,
            skipped_low_events,
            self.config.min_events_count,
        )
        return registered

    async def run_once(self) -> List[Dict[str, Any]]:
        """Fetch pre-match feed once and upsert valid matches."""
        payload = await self.session.fetch_prematch_feed(count=self.config.feed_count)
        return self.process_feed_payload(payload)

    async def run_forever(self, interval_sec: float = 300.0) -> None:
        """Continuously scan pre-match feed every `interval_sec` seconds."""
        while True:
            try:
                await self.run_once()
            except Exception as exc:
                logger.error("PrematchScannerWorker error: %s", exc)
            await asyncio.sleep(interval_sec)
