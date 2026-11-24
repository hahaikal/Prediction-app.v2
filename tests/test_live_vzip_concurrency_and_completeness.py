"""
Unit tests for Full Live Feed (`LiveFeed/Get1x2_VZip`), concurrent `CheckpointTrackerWorker`
(`Semaphore(8)` + independent loops + 130m safety timeout), and `dataset_completeness` filtering.
"""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List
from unittest.mock import AsyncMock, patch

from src.analysis.prematch_drop import (
    load_dataset_from_repository,
    load_trajectory_dataset_from_repository,
)
from src.config import AppConfig
from src.db.repository import (
    DATASET_COMPLETENESS_FULL,
    DATASET_COMPLETENESS_PARTIAL,
    DATASET_COMPLETENESS_PREMATCH_ONLY,
    InMemoryRepository,
    compute_dataset_completeness_metadata,
    filter_matches_for_live_analysis,
    filter_matches_for_prematch_analysis,
)
from src.engine.state_machine import MatchTrackingState
from src.scraper.parser import (
    extract_live_score_and_minute,
    is_live_match_started,
    is_valid_football_match,
    unwrap_games_feed,
)
from src.scraper.session import OneXBetSessionManager
from src.workers.checkpoint_tracker import CheckpointTrackerWorker
from src.workers.ft_settlement_worker import FTScoreResolution, FTSettlementWorker, MultiSourceFTResolver


def _sample_balanced_game_events(score_h: int = 0, score_a: int = 0, minute: int = 10) -> Dict[str, Any]:
    """Minimal valid 1xBet v3 `gameEvents` payload producing 3 unblocked handicap rows."""
    return {
        "eventsCount": 520,
        "scores": {
            "scoreOpp1": score_h,
            "scoreOpp2": score_a,
            "timer": {"timeSec": minute * 60},
            "currentPeriod": 1 if minute <= 45 else 2,
            "currentPeriodName": "1st half" if minute <= 45 else "2nd half",
        },
        "eventGroups": [
            {
                "groupId": 2,
                "events": [
                    [{"type": 7, "parameter": -1.0, "cf": 2.40}, {"type": 8, "parameter": 1.0, "cf": 1.56}],
                    [{"type": 7, "cf": 1.42}, {"type": 8, "cf": 2.85}],
                ],
            },
            {
                "groupId": 2854,
                "events": [
                    [{"type": 3829, "parameter": -0.75, "cf": 2.10}, {"type": 3830, "parameter": 0.75, "cf": 1.74}],
                    [{"type": 3829, "parameter": -0.25, "cf": 1.62}, {"type": 3830, "parameter": 0.25, "cf": 2.28}],
                ],
            },
            {
                "groupId": 1,
                "events": [
                    [{"type": 1, "cf": 1.88}],
                    [{"type": 2, "cf": 3.50}],
                    [{"type": 3, "cf": 4.10}],
                ],
            },
            {
                "groupId": 8,
                "events": [
                    [{"type": 4, "cf": 1.24}],
                    [{"type": 5, "cf": 1.30}],
                    [{"type": 6, "cf": 1.94}],
                ],
            },
        ],
    }


class TestLiveVZipConcurrencyAndCompleteness(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.config = AppConfig(
            worker_concurrency=8,
            request_jitter_min_sec=0.0,
            request_jitter_max_sec=0.0,
            live_poll_interval_sec=22.0,
            prematch_poll_interval_sec=30.0,
            ft_settlement_delay_minutes=130,
        )

    def test_livefeed_vzip_url_omits_gr_and_parses_sc_accurately(self) -> None:
        """Verify LiveFeed URLs omit `gr` (avoiding HTTP 406) and VZip `SC` parses scores/minutes/HT."""
        mgr = OneXBetSessionManager(self.config)
        vzip_url = mgr.build_live_vzip_url(count=500)
        self.assertIn("/service-api/LiveFeed/Get1x2_VZip?", vzip_url)
        self.assertIn("count=500", vzip_url)
        self.assertNotIn("gr=", vzip_url)

        batch_url = mgr.build_live_vzip_url(count=100, champ_ids=[828065, 214149, 415883])
        self.assertIn("champs=214149,415883,828065", batch_url)
        self.assertNotIn("gr=", batch_url)

        champs_url = mgr.build_live_champs_url()
        self.assertIn("/service-api/LiveFeed/GetChampsZip?", champs_url)
        self.assertNotIn("gr=", champs_url)

        # Case 1: Live VZip game without "CI" and empty FS={} (0-0 at 22 min)
        vzip_live_0_0 = {
            "I": 773634185,
            "SI": 1,
            "SN": "Football",
            "LI": 828065,
            "LE": "USA. MLS",
            "O1": "St. Louis City",
            "O2": "Los Angeles",
            "O1E": "St. Louis City",
            "O2E": "Los Angeles",
            "S": 1795482000,
            "TG": "",
            "KI": 1,
            "MIO": {"TSt": "Play-off. Round of 16"},
            "SC": {"FS": {}, "CP": 1, "CPS": "1st half", "TS": 1326, "I": "", "SLS": "22 minutes"},
        }
        wrapped = {"Id": 0, "Success": True, "Value": [vzip_live_0_0]}
        games = unwrap_games_feed(wrapped)
        self.assertEqual(len(games), 1)
        self.assertTrue(is_valid_football_match(games[0]))
        self.assertTrue(is_live_match_started(games[0]))
        self.assertEqual(extract_live_score_and_minute(games[0]["SC"]), (0, 0, 22, False))

        # Case 2: Away leads 0-2 where FS omits S1 (`{"S2": 2}`) at minute 79
        sc_0_2 = {"FS": {"S2": 2}, "CP": 2, "CPS": "2nd half", "TS": 4774, "I": ""}
        self.assertEqual(extract_live_score_and_minute(sc_0_2), (0, 2, 79, False))

        # Case 3: Halftime break in VZip
        sc_ht = {"FS": {"S1": 1, "S2": 1}, "CP": 1, "CPS": "Half time", "TS": 2700, "I": "Break"}
        self.assertEqual(extract_live_score_and_minute(sc_ht), (1, 1, 45, True))

        # Case 4: Non-2x45 format (`2 halves of 40 minutes`) & Pre-match lobby placeholder rejected
        self.assertFalse(
            is_valid_football_match({**vzip_live_0_0, "MIO": {"MaF": "2 halves of 40 minutes"}})
        )
        self.assertFalse(
            is_live_match_started({**vzip_live_0_0, "SC": {"FS": {}, "I": "Pre-match bets"}})
        )
        self.assertFalse(
            is_live_match_started({**vzip_live_0_0, "SC": {"FS": {}}})
        )

    async def test_fetch_full_live_feed_deduplication_and_missing_champs_batch(self) -> None:
        """Verify fetch_full_live_feed merges v3 + VZip + missing champs without duplicates."""
        mgr = OneXBetSessionManager(self.config)

        async def fake_fetch_json(url: str, max_retries: int = 3) -> Any:
            _ = max_retries
            if "main-live-feed/v3/games1x2" in url:
                return [
                    {"id": 7001, "constId": 3001, "sport": {"id": 1}, "opponent1": {"name": "A"}, "opponent2": {"name": "B"}, "gameTypeName": "", "kind": 1},
                ]
            if "LiveFeed/GetChampsZip" in url:
                return {
                    "Value": [
                        {"LI": 100, "L": "England. Premier League", "GC": 1},
                        {"LI": 200, "L": "Japan. J1 League", "GC": 1},
                        {"LI": 999, "L": "Short Football 3x3", "GC": 5},  # Blacklisted -> ignored
                    ]
                }
            if "LiveFeed/Get1x2_VZip" in url and "champs=200" in url:
                return {
                    "Value": [
                        {"I": 7003, "CI": 3003, "LI": 200, "SI": 1, "O1": "E", "O2": "F", "TG": "", "KI": 1},
                    ]
                }
            if "LiveFeed/Get1x2_VZip" in url:
                return {
                    "Value": [
                        # Duplicate of v3 id=7001 (must not duplicate)
                        {"I": 7001, "LI": 100, "SI": 1, "O1": "A", "O2": "B", "TG": "", "KI": 1},
                        # VZip-only match in league 100
                        {"I": 7002, "LI": 100, "SI": 1, "O1": "C", "O2": "D", "TG": "", "KI": 1},
                    ]
                }
            return {}

        with patch.object(mgr, "fetch_json", side_effect=fake_fetch_json):
            merged = await mgr.fetch_full_live_feed(count=500)

        ids = [int(g.get("id") or g.get("I")) for g in merged]
        self.assertEqual(ids, [7001, 7002, 7003])
        # First entry came from v3 and preserved explicit constId=3001
        self.assertEqual(merged[0]["constId"], 3001)

    async def test_concurrent_worker_semaphore_and_vzip_live_linking_and_completeness(self) -> None:
        """
        Verify:
        1. Semaphore(8) bounds concurrent `fetch_game_events` calls to <= 8 while running in parallel.
        2. VZip live items lacking `CI` link to DB matches via `(league_id, kickoff_ts, Home/Away)`.
        3. Reaching `LIVE_M50` marks `dataset_completeness = 'full_complete'` when 4 PRE tags exist,
           and `'partial'` when PRE tags are incomplete.
        """
        repo = InMemoryRepository()
        ko = datetime(2026, 11, 24, 1, 0, tzinfo=timezone.utc)

        # Register 16 live matches: 15 with all 4 PRE tags, 1 (cid=4015) missing PRE_5H
        for i in range(16):
            cid = 4000 + i
            completed = ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M1", "LIVE_M10", "LIVE_M20", "LIVE_HT"]
            if i == 15:
                completed = ["PRE_10M", "LIVE_M1", "LIVE_M10", "LIVE_M20", "LIVE_HT"]
            st = MatchTrackingState(
                status="live",
                completed_checkpoints=completed,
                pending_baselines=["LIVE_M50"],
                current_half=2,
            )
            repo.upsert_match(
                {
                    "const_id": cid,
                    "prematch_game_id": 6000 + i,
                    "league_id": 828065,
                    "league_name": "Test League",
                    "home_team": f"Club Alpha {i}",
                    "away_team": f"Club Bravo {i}",
                    "kickoff_ts": ko.isoformat(),
                    "status": "live",
                    "tracking_state": st.to_dict(),
                }
            )

        in_flight = 0
        max_in_flight = 0

        class ConcurrentDummySession:
            async def fetch_game_events(self, game_id: int, is_live: bool = False) -> Dict[str, Any]:
                nonlocal in_flight, max_in_flight
                _ = (game_id, is_live)
                in_flight += 1
                max_in_flight = max(max_in_flight, in_flight)
                await asyncio.sleep(0.03)
                in_flight -= 1
                return _sample_balanced_game_events(score_h=0, score_a=0, minute=51)

        worker = CheckpointTrackerWorker(
            config=self.config,
            session=ConcurrentDummySession(),  # type: ignore[arg-type]
            repository=repo,
        )

        # Feed 16 VZip live items WITHOUT "CI" at minute 51 (TS=3060) -> triggers LIVE_M50 + awaiting_ft
        vzip_feed = {
            "Value": [
                {
                    "I": 9000 + i,
                    "SI": 1,
                    "LI": 828065,
                    "LE": "Test League",
                    "O1E": f"Club Alpha {i}",
                    "O2E": f"Club Bravo {i}",
                    "S": int(ko.timestamp()),
                    "TG": "",
                    "KI": 1,
                    "SC": {"FS": {}, "CP": 2, "CPS": "2nd half", "TS": 3060, "I": ""},
                }
                for i in range(16)
            ]
        }

        triggered = await worker.process_live_feed_payload(vzip_feed)
        self.assertEqual(triggered, 16)
        self.assertGreater(max_in_flight, 1, "Expected parallel execution across Semaphore(8)")
        self.assertLessEqual(max_in_flight, 8, "Concurrency must never exceed Semaphore(8)")

        # First 15 had all 4 PRE tags + LIVE_M50 -> full_complete
        m0 = repo.get_match(4000)
        assert m0 is not None
        self.assertEqual(m0["status"], "awaiting_ft")
        self.assertEqual(m0["live_game_id"], 9000)
        self.assertEqual(m0["tracking_state"]["dataset_completeness"], DATASET_COMPLETENESS_FULL)
        self.assertFalse(m0["tracking_state"]["exclude_from_live_models"])

        # Match 4015 missed PRE_5H -> partial
        m15 = repo.get_match(4015)
        assert m15 is not None
        self.assertEqual(m15["status"], "awaiting_ft")
        self.assertEqual(m15["tracking_state"]["dataset_completeness"], DATASET_COMPLETENESS_PARTIAL)
        self.assertTrue(m15["tracking_state"]["exclude_from_live_models"])

    def test_safety_timeout_and_completeness_filters_and_cascade_delete(self) -> None:
        """
        Verify:
        1. 130m Safety Timeout moves overdue `scheduled` (4 PRE -> prematch_only) and overdue
           cut-off `live` (LIVE_M1 only -> partial) matches to `awaiting_ft` without touching `<130m`.
        2. `filter_matches_for_prematch_analysis` allows `('full_complete', 'prematch_only')` while
           `filter_matches_for_live_analysis` strictly requires `'full_complete'`.
        3. `delete_matches_by_const_ids` cascades deletions across snapshots and goals.
        """
        repo = InMemoryRepository()
        now = datetime(2026, 11, 24, 3, 0, tzinfo=timezone.utc)
        old_ko = now - timedelta(minutes=140)
        recent_ko = now - timedelta(minutes=60)

        # 5001: Overdue scheduled with all 4 PRE -> should become prematch_only
        repo.upsert_match(
            {
                "const_id": 5001,
                "league_id": 10,
                "league_name": "League A",
                "home_team": "Home 1",
                "away_team": "Away 1",
                "kickoff_ts": old_ko.isoformat(),
                "status": "scheduled",
                "tracking_state": MatchTrackingState(
                    status="scheduled",
                    completed_checkpoints=["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"],
                    pending_baselines=["LIVE_M1", "LIVE_M10", "LIVE_M20", "LIVE_HT", "LIVE_M50"],
                ).to_dict(),
            }
        )
        # 5002: Overdue live cut off at LIVE_M10 -> should become partial
        repo.upsert_match(
            {
                "const_id": 5002,
                "league_id": 10,
                "league_name": "League A",
                "home_team": "Home 2",
                "away_team": "Away 2",
                "kickoff_ts": old_ko.isoformat(),
                "status": "live",
                "tracking_state": MatchTrackingState(
                    status="live",
                    completed_checkpoints=["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M1", "LIVE_M10"],
                    pending_baselines=["LIVE_M20", "LIVE_HT", "LIVE_M50"],
                ).to_dict(),
            }
        )
        # 5003: Recent live (<130m) -> MUST NOT be touched by safety timeout
        repo.upsert_match(
            {
                "const_id": 5003,
                "league_id": 10,
                "league_name": "League A",
                "home_team": "Home 3",
                "away_team": "Away 3",
                "kickoff_ts": recent_ko.isoformat(),
                "status": "live",
                "tracking_state": MatchTrackingState(status="live").to_dict(),
            }
        )

        class StubResolver(MultiSourceFTResolver):
            def prewarm_1xbet_results(self, matches: List[Dict[str, Any]]) -> int:
                return len(matches)

            def resolve_match(self, match: Dict[str, Any], now: Any = None) -> FTScoreResolution:
                _ = (match, now)
                return FTScoreResolution(
                    score_home=2,
                    score_away=1,
                    ft_provider="1xbet_results",
                    match_method="exact_prematch_id",
                )

        settler = FTSettlementWorker(
            config=self.config, repository=repo, resolver=StubResolver(self.config)
        )
        settled = settler.settle_awaiting_matches(now=now)
        self.assertEqual(settled, 2)

        m5001 = repo.get_match(5001)
        m5002 = repo.get_match(5002)
        m5003 = repo.get_match(5003)
        assert m5001 and m5002 and m5003
        self.assertEqual(m5001["status"], "finished")
        self.assertEqual(m5001["tracking_state"]["dataset_completeness"], DATASET_COMPLETENESS_PREMATCH_ONLY)
        self.assertTrue(m5001["tracking_state"]["exclude_from_live_models"])

        self.assertEqual(m5002["status"], "finished")
        self.assertEqual(m5002["tracking_state"]["dataset_completeness"], DATASET_COMPLETENESS_PARTIAL)

        self.assertEqual(m5003["status"], "live")

        # Add a full_complete match 5004
        repo.upsert_match(
            {
                "const_id": 5004,
                "league_id": 10,
                "league_name": "League A",
                "home_team": "Home 4",
                "away_team": "Away 4",
                "kickoff_ts": old_ko.isoformat(),
                "status": "finished",
                "final_score_home": 1,
                "final_score_away": 0,
                "score_source": "external_api",
                "tracking_state": compute_dataset_completeness_metadata(
                    ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M50"]
                ),
            }
        )

        all_fin = repo.list_finished_matches()
        pre_eligible = filter_matches_for_prematch_analysis(all_fin, include_unlabeled=False)
        live_eligible = filter_matches_for_live_analysis(all_fin, include_unlabeled=False)
        self.assertEqual(sorted(m["const_id"] for m in pre_eligible), [5001, 5004])
        self.assertEqual([m["const_id"] for m in live_eligible], [5004])

        # Verify repository completeness filter in prematch_drop loaders excludes partial (5002)
        _, meta_2pt = load_dataset_from_repository(repo, score_source="external_api")
        self.assertEqual(meta_2pt["all_finished_matches_in_db"], 2)  # 5001 + 5004 only!
        _, meta_3pt = load_trajectory_dataset_from_repository(repo, score_source="external_api")
        self.assertEqual(meta_3pt["all_finished_matches_in_db"], 2)

        # Verify cascading delete on 5002
        repo.save_odds_snapshot_rows([{"const_id": 5002, "checkpoint_tag": "LIVE_M1", "phase": "live"}])
        repo.insert_goal_event({"const_id": 5002, "goal_number": 1, "scoring_side": "home", "minute_scored": 5, "score_after": "1-0"})
        deleted = repo.delete_matches_by_const_ids([5002])
        self.assertEqual(deleted, 1)
        self.assertIsNone(repo.get_match(5002))
        self.assertEqual(len(repo.list_odds_snapshots(const_ids=[5002])), 0)
        self.assertEqual(len(repo.goal_events), 0)


if __name__ == "__main__":
    unittest.main()
