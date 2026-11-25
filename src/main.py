"""Main daemon entry point running all 3 concurrent workers."""

from __future__ import annotations

import asyncio
import logging

from src.config import AppConfig
from src.db.repository import build_repository
from src.scraper.session import OneXBetSessionManager
from src.workers.checkpoint_tracker import CheckpointTrackerWorker
from src.workers.ft_settlement_worker import FTSettlementWorker
from src.workers.prematch_scanner import PrematchScannerWorker


async def run_daemon() -> None:
    """Start Playwright session and run the 3 concurrent workers with RAM-cached repository."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = AppConfig.from_env()
    repository = build_repository(config, enable_cache=True, enable_backup_mirror=False)
    session = OneXBetSessionManager(config)

    scanner = PrematchScannerWorker(config=config, session=session, repository=repository)
    tracker = CheckpointTrackerWorker(config=config, session=session, repository=repository)
    settler = FTSettlementWorker(config=config, repository=repository)

    try:
        await session.start()
        await asyncio.gather(
            scanner.run_forever(interval_sec=300.0),
            tracker.run_forever(),
            settler.run_forever(interval_sec=300.0),
        )
    finally:
        await session.close()
        close_fn = getattr(repository, "close", None)
        if callable(close_fn):
            close_fn()


if __name__ == "__main__":
    asyncio.run(run_daemon())
