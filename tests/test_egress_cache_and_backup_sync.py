"""
Unit tests for 99.5% Egress Optimization (`Prefer: return=minimal`, `CachedDatabaseRepository`
with `threading.RLock`, `PrematchScannerWorker` upsert deduplication) and `SUPABASE_URL_BACKUP`
support (`AsyncSupabaseMirror` + `src.workers.sync_backup_supabase`).
"""

from __future__ import annotations

import json
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from typing import Any, Dict, List
from unittest.mock import patch

from src.config import AppConfig
from src.db.repository import (
    AsyncSupabaseMirror,
    CachedDatabaseRepository,
    InMemoryRepository,
    SupabaseRepository,
    build_repository,
)
from src.workers.prematch_scanner import PrematchScannerWorker
from src.workers.sync_backup_supabase import main as sync_cli_main
from src.workers.sync_backup_supabase import sync_primary_to_backup


class _Empty204Response:
    """Simulated PostgREST HTTP 204 No Content (`0 byte` body) for `Prefer: return=minimal`."""

    status = 204

    def __init__(self, body: str = "") -> None:
        self._raw = body.encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_Empty204Response":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        return False


class TestEgressCacheAndBackupSync(unittest.TestCase):
    def test_supabase_repository_all_writes_use_return_minimal_zero_egress(self) -> None:
        """All 8 write methods must send `Prefer: return=minimal` and succeed on 0-byte HTTP 204."""
        repo = SupabaseRepository("https://primary.supabase.co", "sb_secret_primary")
        repo.client = None

        captured: List[Any] = []

        def fake_urlopen(req: Any, timeout: float = 20.0) -> _Empty204Response:
            _ = timeout
            captured.append(req)
            return _Empty204Response("")

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            one = repo.upsert_match({"const_id": 101, "home_team": "Arsenal", "away_team": "Chelsea"})
            self.assertEqual(one["const_id"], 101)

            batch = repo.upsert_matches_batch(
                [
                    {"const_id": 102, "home_team": "Milan", "away_team": "Inter"},
                    {"const_id": 103, "home_team": "Roma", "away_team": "Lazio"},
                ]
            )
            self.assertEqual([m["const_id"] for m in batch], [102, 103])

            repo.update_match_state(
                const_id=101,
                status="live",
                tracking_state={"completed_checkpoints": ["PRE_5H"]},
                live_game_id=99901,
            )
            repo.save_odds_snapshot_rows(
                [{"const_id": 101, "checkpoint_tag": "LIVE_M1", "phase": "live", "handicap_line": -0.5}]
            )
            repo.insert_goal_event(
                {
                    "const_id": 101,
                    "goal_number": 1,
                    "scoring_side": "home",
                    "minute_scored": 12,
                    "score_after": "1-0",
                }
            )
            repo.update_final_score(
                const_id=101,
                final_score_home=2,
                final_score_away=1,
                score_source="external_api",
                tracking_state={"dataset_completeness": "full_complete"},
            )
            repo.insert_rule_evaluation(
                {
                    "const_id": 101,
                    "rule_name": "drop_rule",
                    "rule_version": "1.0",
                    "triggered_checkpoint": "PRE_10M",
                    "predicted_side": "home",
                    "line_at_trigger": -0.5,
                    "odds_at_trigger": 1.90,
                }
            )
            deleted = repo.delete_matches_by_const_ids([102, 103])
            self.assertEqual(deleted, 2)

        self.assertEqual(len(captured), 8)
        for req in captured:
            prefer_hdr = req.get_header("Prefer") or ""
            self.assertIn("return=minimal", prefer_hdr)
            self.assertNotIn("return=representation", prefer_hdr)

    def test_cached_repository_warmup_once_and_zero_extra_selects_across_thousands_of_reads(self) -> None:
        """
        Verify `CachedDatabaseRepository`:
          1. Executes ONLY 2 initial warmup SELECTs (full active + lightweight `const_id,status` terminal).
          2. Performs ZERO additional SELECT queries across 2,500+ concurrent `list_matches_by_status`
             and `get_match` calls.
          3. Keeps RAM state 100% synchronized across `upsert_match`, `upsert_matches_batch`,
             `update_match_state`, `update_final_score`, and `delete_matches`.
        """
        primary = SupabaseRepository("https://primary.supabase.co", "sb_secret_primary")
        primary.client = None

        select_requests: List[str] = []
        write_requests: List[str] = []

        initial_active = [
            {
                "const_id": 2001,
                "prematch_game_id": 5001,
                "league_id": 88,
                "league_name": "LaLiga",
                "home_team": "Real Madrid",
                "away_team": "Barcelona",
                "kickoff_ts": "2026-11-25T20:00:00+00:00",
                "status": "scheduled",
                "tracking_state": {"completed_checkpoints": ["PRE_5H"]},
            },
            {
                "const_id": 2002,
                "prematch_game_id": 5002,
                "live_game_id": 8002,
                "league_id": 88,
                "league_name": "LaLiga",
                "home_team": "Sevilla",
                "away_team": "Valencia",
                "kickoff_ts": "2026-11-24T18:00:00+00:00",
                "status": "live",
                "tracking_state": {"completed_checkpoints": ["PRE_5H", "LIVE_M1"]},
            },
        ]
        initial_terminal_lightweight = [
            {"const_id": 1001, "status": "finished"},
            {"const_id": 1002, "status": "cancelled"},
        ]

        def fake_urlopen(req: Any, timeout: float = 20.0) -> _Empty204Response:
            _ = timeout
            method = req.get_method()
            url = req.full_url
            if method == "GET":
                select_requests.append(url)
                if "select=const_id%2Cstatus" in url or "select=const_id,status" in url:
                    return _Empty204Response(json.dumps(initial_terminal_lightweight))
                return _Empty204Response(json.dumps(initial_active))
            write_requests.append(f"{method} {url}")
            return _Empty204Response("")

        cached_repo = CachedDatabaseRepository(primary=primary)

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            # Before first access: lazy warmup has not run yet
            self.assertEqual(len(select_requests), 0)

            # First access triggers one-time warmup (1 active full GET + 1 terminal lightweight GET)
            active_now = cached_repo.list_matches_by_status(["scheduled", "live"])
            self.assertEqual(len(active_now), 2)
            self.assertEqual(len(select_requests), 2)

            # Mutating returned dict from caller MUST NOT corrupt internal RAM cache
            active_now[0]["status"] = "corrupted"
            active_now[0]["tracking_state"]["completed_checkpoints"].append("CORRUPT")
            clean_2001 = cached_repo.get_match(2001)
            assert clean_2001 is not None
            self.assertEqual(clean_2001["status"], "scheduled")
            self.assertEqual(clean_2001["tracking_state"]["completed_checkpoints"], ["PRE_5H"])

            # 2,500 concurrent reads across 8 threads (simulating hours of 22s/30s/5m daemon loops)
            def worker_read(idx: int) -> int:
                rows_a = cached_repo.list_matches_by_status(["scheduled", "live"])
                rows_all = cached_repo.list_matches_by_status(
                    ["scheduled", "live", "awaiting_ft", "finished", "cancelled"]
                )
                m_hit = cached_repo.get_match(2001 if idx % 2 == 0 else 1001)
                m_miss = cached_repo.get_match(999999)
                assert m_hit is not None and m_miss is None
                return len(rows_a) + len(rows_all)

            with ThreadPoolExecutor(max_workers=8) as pool:
                totals = list(pool.map(worker_read, range(650)))  # 650 * 4 = 2,600 repository reads

            self.assertTrue(all(t == 6 for t in totals))
            # ZERO additional SELECT queries after warmup!
            self.assertEqual(len(select_requests), 2)

            # Verify mutations keep RAM cache 100% accurate with 0 extra SELECTs
            cached_repo.upsert_match(
                {
                    "const_id": 2003,
                    "prematch_game_id": 5003,
                    "league_name": "Premier League",
                    "home_team": "Liverpool",
                    "away_team": "Everton",
                    "kickoff_ts": "2026-11-26T20:00:00+00:00",
                    "status": "scheduled",
                }
            )
            cached_repo.upsert_matches_batch(
                [
                    {
                        "const_id": 2004,
                        "prematch_game_id": 5004,
                        "league_name": "Serie A",
                        "home_team": "Juventus",
                        "away_team": "Napoli",
                        "kickoff_ts": "2026-11-26T21:00:00+00:00",
                        "status": "scheduled",
                    }
                ]
            )
            self.assertEqual(len(cached_repo.list_matches_by_status(["scheduled"])), 3)

            cached_repo.update_match_state(
                const_id=2002,
                status="awaiting_ft",
                tracking_state={"dataset_completeness": "full_complete"},
                live_game_id=8888,
            )
            m2002 = cached_repo.get_match(2002)
            assert m2002 is not None
            self.assertEqual(m2002["status"], "awaiting_ft")
            self.assertEqual(m2002["live_game_id"], 8888)

            cached_repo.update_final_score(
                const_id=2002,
                final_score_home=3,
                final_score_away=1,
                score_source="external_api",
                tracking_state={"dataset_completeness": "full_complete", "ft_provider": "flashscore"},
            )
            m2002_ft = cached_repo.get_match(2002)
            assert m2002_ft is not None
            self.assertEqual(m2002_ft["status"], "finished")
            self.assertEqual((m2002_ft["final_score_home"], m2002_ft["final_score_away"]), (3, 1))
            self.assertEqual(len(cached_repo.list_matches_by_status(["awaiting_ft"])), 0)
            self.assertEqual(len(cached_repo.list_matches_by_status(["finished"])), 2)  # 1001 + 2002

            deleted_cnt = cached_repo.delete_matches([2004])
            self.assertEqual(deleted_cnt, 1)
            self.assertIsNone(cached_repo.get_match(2004))

            # Still ONLY the initial 2 warmup SELECTs!
            self.assertEqual(len(select_requests), 2)
            self.assertEqual(len(write_requests), 5)

    def test_prematch_scanner_skips_unchanged_and_non_scheduled_matches(self) -> None:
        """Repeated 5-minute scans must send 0 writes when matches are unchanged or already live/finished."""
        primary = InMemoryRepository()
        now_dt = datetime(2026, 11, 24, 10, 0, tzinfo=timezone.utc)
        ko_ts = int((now_dt + timedelta(hours=8)).timestamp())

        # Seed finished & live matches (must never be overwritten even if feed still lists them)
        primary.upsert_match(
            {
                "const_id": 3001,
                "prematch_game_id": 41,
                "league_name": "EPL",
                "home_team": "A",
                "away_team": "B",
                "kickoff_ts": datetime.fromtimestamp(ko_ts, tz=timezone.utc).isoformat(),
                "status": "finished",
                "final_score_home": 2,
                "final_score_away": 0,
                "tracking_state": {"dataset_completeness": "full_complete"},
            }
        )
        primary.upsert_match(
            {
                "const_id": 3002,
                "prematch_game_id": 42,
                "league_name": "EPL",
                "home_team": "C",
                "away_team": "D",
                "kickoff_ts": datetime.fromtimestamp(ko_ts, tz=timezone.utc).isoformat(),
                "status": "live",
                "tracking_state": {"completed_checkpoints": ["LIVE_M10"]},
            }
        )

        cached = CachedDatabaseRepository(primary=primary)
        scanner = PrematchScannerWorker(
            config=AppConfig(min_events_count=200, min_prematch_lead_minutes=300),
            session=None,  # type: ignore[arg-type]
            repository=cached,
        )

        feed = [
            {
                "id": 9991,  # Even with a different id, finished match 3001 MUST be skipped!
                "constId": 3001,
                "kind": 3,
                "startTs": ko_ts,
                "gameTypeName": "",
                "homeAwayFlag": False,
                "eventsCount": 900,
                "sport": {"id": 1},
                "liga": {"id": 1, "name": "EPL"},
                "opponent1": {"fullName": "A"},
                "opponent2": {"fullName": "B"},
            },
            {
                "id": 9992,  # Live match 3002 MUST be skipped!
                "constId": 3002,
                "kind": 3,
                "startTs": ko_ts,
                "gameTypeName": "",
                "homeAwayFlag": False,
                "eventsCount": 900,
                "sport": {"id": 1},
                "liga": {"id": 1, "name": "EPL"},
                "opponent1": {"fullName": "C"},
                "opponent2": {"fullName": "D"},
            },
            {
                "id": 43,  # Brand new match 3003 -> inserted once on scan #1, skipped on scan #2!
                "constId": 3003,
                "kind": 3,
                "startTs": ko_ts,
                "gameTypeName": "",
                "homeAwayFlag": False,
                "eventsCount": 500,
                "sport": {"id": 1},
                "liga": {"id": 1, "name": "EPL"},
                "opponent1": {"fullName": "E"},
                "opponent2": {"fullName": "F"},
            },
        ]

        first_scan = scanner.process_feed_payload(feed, now=now_dt)
        self.assertEqual([m["const_id"] for m in first_scan], [3003])

        # Verify finished match in Primary was NOT overwritten
        self.assertEqual(primary.get_match(3001)["status"], "finished")
        self.assertEqual(primary.get_match(3001)["final_score_home"], 2)

        # Second scan 5 minutes later with identical feed -> 0 upserts!
        with patch.object(primary, "upsert_matches_batch", wraps=primary.upsert_matches_batch) as spy_batch:
            second_scan = scanner.process_feed_payload(feed, now=now_dt + timedelta(minutes=5))
            self.assertEqual(second_scan, [])
            spy_batch.assert_not_called()

    def test_async_backup_mirror_and_bigserial_sequence_lag_recovery(self) -> None:
        """Verify non-blocking dual-write mirroring and automatic recovery from `23505` pkey sequence lag."""
        primary = InMemoryRepository()
        backup = InMemoryRepository()
        mirror = AsyncSupabaseMirror(backup)
        repo = CachedDatabaseRepository(primary=primary, backup_mirror=mirror)

        try:
            repo.upsert_match(
                {
                    "const_id": 8801,
                    "league_name": "Bundesliga",
                    "home_team": "Bayern",
                    "away_team": "Dortmund",
                    "kickoff_ts": "2026-11-25T19:30:00+00:00",
                    "status": "scheduled",
                }
            )
            repo.update_match_state(
                const_id=8801,
                status="live",
                tracking_state={"completed_checkpoints": ["PRE_10M"]},
                live_game_id=77001,
            )
            repo.save_odds_snapshot_rows(
                [{"const_id": 8801, "checkpoint_tag": "LIVE_M1", "phase": "live", "handicap_line": -0.75}]
            )
            repo.insert_goal_event(
                {
                    "const_id": 8801,
                    "goal_number": 1,
                    "scoring_side": "home",
                    "minute_scored": 19,
                    "score_after": "1-0",
                }
            )
            repo.update_final_score(
                const_id=8801,
                final_score_home=2,
                final_score_away=2,
                score_source="external_api",
                tracking_state={"dataset_completeness": "full_complete"},
            )
            self.assertTrue(repo.flush_mirror(timeout=3.0))

            mirrored = backup.get_match(8801)
            assert mirrored is not None
            self.assertEqual(mirrored["status"], "finished")
            self.assertEqual((mirrored["final_score_home"], mirrored["final_score_away"]), (2, 2))
            self.assertEqual(len(backup.odds_snapshots), 1)
            self.assertEqual(len(backup.goal_events), 1)
        finally:
            repo.close()

        # Verify BIGSERIAL sequence lag auto-recovery when Backup throws 23505 on insert
        lagging_backup = SupabaseRepository("https://backup.supabase.co", "sb_secret_backup")
        lagging_backup.client = None
        recovered_payloads: List[Any] = []
        first_insert_failed = False

        def fake_lagging_urlopen(req: Any, timeout: float = 20.0) -> _Empty204Response:
            nonlocal first_insert_failed
            _ = timeout
            url = req.full_url
            if req.get_method() == "POST" and "/odds_snapshots" in url and "on_conflict=id" not in url:
                first_insert_failed = True
                err_json = '{"code":"23505","message":"duplicate key value violates unique constraint \\"odds_snapshots_pkey\\""}'
                raise urllib.error.HTTPError(
                    url, 409, "Conflict", hdrs=None, fp=BytesIO(err_json.encode("utf-8"))  # type: ignore[arg-type]
                )
            if req.get_method() == "GET" and "order=id.desc" in url:
                return _Empty204Response(json.dumps([{"id": 500}]))
            if req.get_method() == "POST" and "on_conflict=id" in url:
                recovered_payloads.append(json.loads(req.data.decode("utf-8")))
                return _Empty204Response("")
            return _Empty204Response("")

        with patch("urllib.request.urlopen", side_effect=fake_lagging_urlopen):
            seq_mirror = AsyncSupabaseMirror(lagging_backup)
            try:
                seq_mirror.enqueue(
                    "save_odds_snapshot_rows",
                    [
                        {"const_id": 8801, "checkpoint_tag": "LIVE_M10", "phase": "live"},
                        {"const_id": 8801, "checkpoint_tag": "LIVE_M10", "phase": "live"},
                    ],
                )
                self.assertTrue(seq_mirror.flush(timeout=3.0))
            finally:
                seq_mirror.close()

        self.assertTrue(first_insert_failed)
        self.assertEqual(len(recovered_payloads), 1)
        self.assertEqual([r["id"] for r in recovered_payloads[0]], [501, 502])

    def test_build_repository_graceful_when_backup_tables_missing_404(self) -> None:
        """If Backup returns HTTP 404 onstartup, `build_repository(..., enable_cache=True)` runs Primary-only."""
        cfg = AppConfig(
            supabase_url="https://primary.supabase.co",
            supabase_key="sb_secret_primary",
            supabase_url_backup="https://backup.supabase.co",
            supabase_key_backup="sb_secret_backup",
        )

        def fake_404_urlopen(req: Any, timeout: float = 20.0) -> _Empty204Response:
            _ = timeout
            if "backup.supabase.co" in req.full_url:
                raise urllib.error.HTTPError(
                    req.full_url,
                    404,
                    "Not Found",
                    hdrs=None,  # type: ignore[arg-type]
                    fp=BytesIO(b'{"code":"PGRST205","message":"Could not find the table"}'),
                )
            return _Empty204Response("[]")

        with patch("urllib.request.urlopen", side_effect=fake_404_urlopen):
            # Default: manual-only backup (no automatic mirror thread in daemon)
            default_repo = build_repository(cfg, enable_cache=True)
            self.assertIsInstance(default_repo, CachedDatabaseRepository)
            assert isinstance(default_repo, CachedDatabaseRepository)
            self.assertIsNone(default_repo.backup_mirror)

            # Explicit opt-in: graceful fallback to Primary-only when Backup returns 404
            repo = build_repository(cfg, enable_cache=True, enable_backup_mirror=True)
            self.assertIsInstance(repo, CachedDatabaseRepository)
            assert isinstance(repo, CachedDatabaseRepository)
            self.assertIsNone(repo.backup_mirror)

    def test_sync_backup_supabase_missing_tables_and_full_chunked_sync(self) -> None:
        """Verify `sync_backup_supabase` prints `schema.sql` instructions on 404 and syncs 4 tables when ready."""
        primary = SupabaseRepository("https://primary.supabase.co", "sb_secret_primary")
        backup = SupabaseRepository("https://backup.supabase.co", "sb_secret_backup")
        primary.client = None
        backup.client = None

        # Case 1: Backup returns HTTP 404 -> ready=False + instructions mentioning schema.sql
        with patch.object(
            backup,
            "check_tables_status",
            return_value={
                t: {"exists": False, "accessible": False, "sample_count": 0, "error": "HTTP 404"}
                for t in ("matches", "odds_snapshots", "goal_events", "rule_evaluations")
            },
        ):
            not_ready = sync_primary_to_backup(primary, backup)
            self.assertFalse(not_ready["ready"])
            self.assertIn("schema.sql", not_ready["instructions"])
            self.assertIn("SQL Editor", not_ready["instructions"])

        # Case 2: All 4 tables accessible -> copies matches, odds_snapshots, goal_events, rule_evaluations
        dataset: Dict[str, List[Dict[str, Any]]] = {
            "matches": [
                {"const_id": 1, "league_name": "L1", "home_team": "H1", "away_team": "A1", "kickoff_ts": "2026-11-24T12:00:00Z"},
                {"const_id": 2, "league_name": "L1", "home_team": "H2", "away_team": "A2", "kickoff_ts": "2026-11-24T14:00:00Z"},
                {"const_id": 3, "league_name": "L1", "home_team": "H3", "away_team": "A3", "kickoff_ts": "2026-11-24T16:00:00Z"},
            ],
            "odds_snapshots": [
                {"id": 10, "const_id": 1, "checkpoint_tag": "PRE_5H", "phase": "pre_match"},
                {"id": 11, "const_id": 1, "checkpoint_tag": "PRE_1H", "phase": "pre_match"},
            ],
            "goal_events": [
                {"id": 20, "const_id": 1, "goal_number": 1, "scoring_side": "home", "minute_scored": 33, "score_after": "1-0"},
            ],
            "rule_evaluations": [],
        }
        upserted_to_backup: Dict[str, List[Dict[str, Any]]] = {k: [] for k in dataset}
        conflict_cols: Dict[str, str] = {}

        def fake_fetch_page(table: str, order_by: str, offset: int, limit: int = 1000, select: str = "*") -> List[Dict[str, Any]]:
            _ = (order_by, select)
            return dataset[table][offset : offset + limit]

        def fake_upsert_batch(table: str, rows: List[Dict[str, Any]], on_conflict: str, chunk_size: int = 250) -> int:
            _ = chunk_size
            conflict_cols[table] = on_conflict
            upserted_to_backup[table].extend(rows)
            return len(rows)

        with (
            patch.object(
                backup,
                "check_tables_status",
                return_value={
                    t: {"exists": True, "accessible": True, "sample_count": 0, "error": None}
                    for t in ("matches", "odds_snapshots", "goal_events", "rule_evaluations")
                },
            ),
            patch.object(primary, "fetch_table_page", side_effect=fake_fetch_page),
            patch.object(backup, "upsert_table_batch", side_effect=fake_upsert_batch),
        ):
            res = sync_primary_to_backup(primary, backup, page_size=2, chunk_size=2)

        self.assertTrue(res["ready"])
        self.assertEqual(
            res["synced_counts"],
            {"matches": 3, "odds_snapshots": 2, "goal_events": 1, "rule_evaluations": 0},
        )
        self.assertEqual(conflict_cols["matches"], "const_id")
        self.assertEqual(conflict_cols["odds_snapshots"], "id")
        self.assertEqual(conflict_cols["goal_events"], "id")
        self.assertEqual([r["const_id"] for r in upserted_to_backup["matches"]], [1, 2, 3])
        self.assertEqual([r["id"] for r in upserted_to_backup["odds_snapshots"]], [10, 11])

        # Also verify CLI exit code 2 when tables are missing
        with (
            patch(
                "src.workers.sync_backup_supabase.AppConfig.from_env",
                return_value=AppConfig(
                    supabase_url="https://primary.supabase.co",
                    supabase_key="k1",
                    supabase_url_backup="https://backup.supabase.co",
                    supabase_key_backup="k2",
                ),
            ),
            patch.object(
                SupabaseRepository,
                "check_tables_status",
                return_value={
                    t: {"exists": False, "accessible": False, "sample_count": 0, "error": "404"}
                    for t in ("matches", "odds_snapshots", "goal_events", "rule_evaluations")
                },
            ),
        ):
            exit_code = sync_cli_main([])
            self.assertEqual(exit_code, 2)


if __name__ == "__main__":
    unittest.main()
