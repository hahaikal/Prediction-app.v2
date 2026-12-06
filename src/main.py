"""Main daemon entry point running all 3 concurrent workers (with OS single-instance lock)."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path
from typing import IO, Optional

from src.config import AppConfig
from src.db.repository import build_repository
from src.scraper.session import OneXBetSessionManager
from src.scraper.zeus_client import ZeusClient
from src.workers.checkpoint_tracker import CheckpointTrackerWorker
from src.workers.ft_settlement_worker import FTSettlementWorker
from src.workers.prematch_scanner import PrematchScannerWorker

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)
DEFAULT_LOCK_PATH = Path(__file__).resolve().parent.parent / ".daemon.lock"


def acquire_daemon_lock(lock_path: Path = DEFAULT_LOCK_PATH) -> Optional[IO[str]]:
    """
    Acquire a non-blocking exclusive OS file lock so only ONE collector daemon
    process can ever run at a time (preventing duplicate `odds_snapshots` rows
    across container/server restarts). Returns the open lock file handle if
    acquired, or `None` if another instance already holds the lock.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+", encoding="utf-8")
    if fcntl is not None:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            return None
    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    return handle


def release_daemon_lock(handle: Optional[IO[str]]) -> None:
    """Release and close the OS daemon lock file handle cleanly."""
    if handle is None:
        return
    try:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        handle.close()


async def run_daemon(lock_path: Path = DEFAULT_LOCK_PATH) -> None:
    """Start Playwright session and run the 3 concurrent workers with RAM-cached repository."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    lock_handle = acquire_daemon_lock(lock_path)
    if lock_handle is None:
        logger.error(
            "Another collector daemon instance is already running (lock held on %s). Exiting to prevent duplicate writes.",
            lock_path,
        )
        sys.exit(1)

    config = AppConfig.from_env()
    repository = build_repository(config, enable_cache=True, enable_backup_mirror=False)
    session = OneXBetSessionManager(config)
    zeus_client: Optional[ZeusClient] = ZeusClient(config) if config.is_zeus_ready else None
    if zeus_client is not None:
        hb_status = (
            f"heartbeat=active ({int(config.zeus_heartbeat_interval_sec)}s)"
            if config.is_zeus_heartbeat_ready
            else "heartbeat=standby (no ZEUS_HEARTBEAT_COOKIE/AUTH_HEADER)"
        )
        refresh_status = (
            f"auto_refresh=active ({int(config.zeus_token_refresh_interval_sec)}s)"
            if config.is_zeus_token_refresh_ready
            else "auto_refresh=standby"
        )
        logger.info(
            "Zeus cross-bookmaker collector enabled (Opsi A, priceStyle=%s, %s, %s) -> %s",
            config.zeus_price_style,
            hb_status,
            refresh_status,
            config.zeus_api_url,
        )
    else:
        logger.info("Zeus cross-bookmaker collector disabled (ZEUS_ENABLED=false or empty ZEUS_TOKEN).")

    scanner = PrematchScannerWorker(config=config, session=session, repository=repository)
    tracker = CheckpointTrackerWorker(
        config=config,
        session=session,
        repository=repository,
        zeus_client=zeus_client,
    )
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
        release_daemon_lock(lock_handle)


if __name__ == "__main__":
    asyncio.run(run_daemon())
