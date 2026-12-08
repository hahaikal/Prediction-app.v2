"""
Unit tests for `src/scraper/parser.py`, `src/rules/base.py`, and `src/workers/*`.
"""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.config import AppConfig, parse_proxy_url, redact_proxy_url
from src.db.repository import InMemoryRepository, SupabaseRepository
from src.rules.base import settle_asian_handicap_outcome
from src.scraper.parser import (
    extract_all_handicap_candidates,
    extract_live_score_and_minute,
    is_valid_football_match,
    parse_game_events_snapshot,
    parse_match_discovery,
    unwrap_games_feed,
)
from src.scraper.session import OneXBetSessionManager
from src.workers.ft_settlement_worker import (
    FTSettlementWorker,
    fetch_1xbet_results_by_champs,
    search_1xbet_result_for_match,
)
from src.workers.prematch_scanner import PrematchScannerWorker


class DummySession:
    """Stub session for testing workers without network calls."""

    def __init__(self, payloads: dict) -> None:
        self.payloads = payloads


class TestParserAndWorkers(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sample_path = (
            Path(__file__).resolve().parent.parent
            / "pipeline_state"
            / "dummy_1xbet_payloads.json"
        )
        cls.samples = json.loads(sample_path.read_text(encoding="utf-8"))
        cls.config = AppConfig()

    def test_match_filtering_rules(self) -> None:
        """Verify the 6 mandatory filtering criteria in Section 3.B."""
        games = self.samples["games1x2_feed_sample"]["data"]["games"]
        self.assertTrue(is_valid_football_match(games[0]))  # Premier League
        self.assertTrue(is_valid_football_match(games[1]))  # Algeria Ligue 1
        self.assertFalse(is_valid_football_match(games[2]))  # Short Football 4x4 + matchFormat 2x10 + " +"

        # Additional individual filter rejections
        base_valid = dict(games[0])
        self.assertFalse(is_valid_football_match({**base_valid, "gameTypeName": "Accumulator Outcomes"}))
        self.assertFalse(is_valid_football_match({**base_valid, "homeAwayFlag": True}))
        self.assertFalse(is_valid_football_match({**base_valid, "sport": {"id": 2}}))

    def test_balanced_market_parsing_and_synthetic_05(self) -> None:
        """
        Verify:
        - Default parameter 0.0 when 'parameter' key is missing in groupId 2
        - Rejection of 'blocked': true (-2.0 line)
        - Synthesis of +/- 0.5 from 1X2 (groupId 1) and Double Chance (groupId 8)
        - Selection of 3 rows centered on main_balanced_line (-0.75, -0.50, -0.25)
        - 'balanced' label on -0.50 (odds_diff=0.13 <= 0.25 and margin=4.56% <= 7.0%)
        """
        payload = self.samples["game_events_balanced_sample"]
        candidates = extract_all_handicap_candidates(payload, config=self.config)
        lines = [c.handicap_line for c in candidates]

        # -2.0 must be excluded because blocked=True; 0.0 and +/-0.5 must be present
        self.assertNotIn(-2.0, lines)
        self.assertIn(0.0, lines)
        self.assertIn(-0.5, lines)
        self.assertIn(0.5, lines)

        rows, meta = parse_game_events_snapshot(
            payload,
            const_id=9900112233,
            checkpoint_tag="PRE_1H",
            phase="pre_match",
            config=self.config,
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["handicap_line"] for r in rows], [-0.75, -0.50, -0.25])

        main_row = next(r for r in rows if r["is_main_balanced"])
        self.assertEqual(main_row["handicap_line"], -0.50)
        self.assertEqual(main_row["market_source"], "synthetic_0.5")
        self.assertEqual(main_row["market_balance_label"], "balanced")
        self.assertAlmostEqual(main_row["odds_diff"], 0.13, places=4)
        self.assertAlmostEqual(main_row["margin_pct"], 4.56, places=2)
        self.assertAlmostEqual(main_row["prob_home_novig"], 0.5170, places=4)
        self.assertEqual(meta["events_count"], 1245)

    def test_skewed_live_market_parsing_and_tablostats(self) -> None:
        """
        Verify skewed labeling when odds_diff > 0.25 or margin_pct > 7.0%,
        and verify live tabloStats metadata extraction.
        """
        payload = self.samples["game_events_skewed_sample"]
        rows, meta = parse_game_events_snapshot(
            payload,
            const_id=9900112244,
            checkpoint_tag="LIVE_M20",
            phase="live",
            config=self.config,
        )
        self.assertEqual(len(rows), 3)
        main_row = next(r for r in rows if r["is_main_balanced"])
        self.assertEqual(main_row["handicap_line"], -1.25)
        self.assertEqual(main_row["market_balance_label"], "skewed")
        self.assertEqual(main_row["score_home"], 1)
        self.assertEqual(main_row["score_away"], 0)
        self.assertEqual(main_row["match_minute"], 20)
        self.assertIsNotNone(main_row["live_stats"])
        self.assertIn("tabloStats", main_row["live_stats"])
        self.assertEqual(meta["score_home"], 1)

    def test_prematch_scanner_and_ft_settlement_workers(self) -> None:
        """Verify PrematchScanner enforces >=300m lead time & upserts valid matches, and FTSettlement resolves scores."""
        repo = InMemoryRepository()
        scanner = PrematchScannerWorker(
            config=AppConfig(min_events_count=200),
            session=DummySession(self.samples),  # type: ignore[arg-type]
            repository=repo,
        )
        # If now is only 60 minutes before kickoff (1763744400), new matches (< 300m) are skipped
        too_close_now = datetime.fromtimestamp(1763744400, tz=timezone.utc) - timedelta(minutes=60)
        skipped = scanner.process_feed_payload(self.samples["games1x2_feed_sample"], now=too_close_now)
        self.assertEqual(len(skipped), 0)

        # If now is 6 hours (360 minutes >= 300m) before kickoff, both valid matches are registered
        valid_lead_now = datetime.fromtimestamp(1763744400, tz=timezone.utc) - timedelta(minutes=360)
        upserted = scanner.process_feed_payload(self.samples["games1x2_feed_sample"], now=valid_lead_now)
        self.assertEqual(len(upserted), 2)

        # Move both matches to awaiting_ft
        repo.update_match_state(
            9900112233,
            status="awaiting_ft",
            tracking_state={"last_score_home": 1, "last_score_away": 1},
        )
        repo.update_match_state(
            9900112244,
            status="awaiting_ft",
            tracking_state={"last_score_home": 1, "last_score_away": 0},
        )

        # Mock external scoreboard API returning Arsenal vs Chelsea (2-1), but missing Algeria Ligue 1
        def mock_external_fetcher(_date_str: str):
            return [
                {
                    "home_team": "Arsenal FC",
                    "away_team": "Chelsea FC",
                    "kickoff_ts": repo.get_match(9900112233)["kickoff_ts"],
                    "score_home": 2,
                    "score_away": 1,
                }
            ]

        settler = FTSettlementWorker(
            config=self.config,
            repository=repo,
            external_fetcher=mock_external_fetcher,
        )
        future_time = datetime.fromtimestamp(1763744400, tz=timezone.utc) + timedelta(minutes=150)
        settled = settler.settle_awaiting_matches(now=future_time)
        self.assertEqual(settled, 2)

        m1 = repo.get_match(9900112233)
        self.assertEqual(m1["status"], "finished")
        self.assertEqual(m1["final_score_home"], 2)
        self.assertEqual(m1["final_score_away"], 1)
        self.assertEqual(m1["score_source"], "external_api")

        m2 = repo.get_match(9900112244)
        self.assertEqual(m2["status"], "finished")
        self.assertEqual(m2["final_score_home"], 1)
        self.assertEqual(m2["final_score_away"], 0)
        self.assertEqual(m2["score_source"], "1xbet_fallback")

    def test_asian_handicap_settlement_outcomes(self) -> None:
        """Verify Phase 2 Asian Handicap outcome calculations."""
        self.assertEqual(settle_asian_handicap_outcome("home", -0.5, 2, 1), "win")
        self.assertEqual(settle_asian_handicap_outcome("home", -0.75, 2, 1), "half_win")
        self.assertEqual(settle_asian_handicap_outcome("home", -1.0, 2, 1), "push")
        self.assertEqual(settle_asian_handicap_outcome("home", -1.25, 2, 1), "half_lose")
        self.assertEqual(settle_asian_handicap_outcome("home", -1.5, 2, 1), "lose")
        self.assertEqual(settle_asian_handicap_outcome("away", -0.75, 2, 1), "half_lose")

    def test_real_1xbet_v3_cf_and_timer_format(self) -> None:
        """Verify compatibility with real 1xBet v3 'cf' odds key, top-level list feed, and timer.timeSec."""
        raw_list_feed = self.samples["games1x2_feed_sample"]["data"]["games"]
        unwrapped = unwrap_games_feed(raw_list_feed)
        self.assertEqual(len(unwrapped), 3)

        scores_v3 = {
            "fullScore": "1-0",
            "currentPeriodName": "2nd half",
            "timer": {"timeSec": 2880, "timeRun": True},
            "fullScoreDetail": {"scoreOpp1": 1, "scoreOpp2": 0},
        }
        sh, sa, mm, is_ht = extract_live_score_and_minute(scores_v3)
        self.assertEqual((sh, sa, mm, is_ht), (1, 0, 48, False))

        v3_event_payload = {
            "eventsCount": 668,
            "scores": scores_v3,
            "eventGroups": [
                {
                    "groupId": 1,
                    "events": [
                        [{"type": 1, "cf": 2.10}],
                        [{"type": 2, "cf": 3.40}],
                        [{"type": 3, "cf": 3.50}],
                    ],
                },
                {
                    "groupId": 8,
                    "events": [
                        [{"type": 4, "cf": 1.30}],
                        [{"type": 5, "cf": 1.31}],
                        [{"type": 6, "cf": 1.72}],
                    ],
                },
                {
                    "groupId": 2854,
                    "events": [
                        [{"type": 3829, "parameter": -0.25, "cf": 1.915}],
                        [{"type": 3830, "parameter": 0.25, "cf": 1.885}],
                    ],
                },
                {
                    "groupId": 2,
                    "events": [
                        [{"type": 7, "cf": 1.58}],
                        [{"type": 8, "cf": 2.38}],
                    ],
                },
            ],
        }
        rows, meta = parse_game_events_snapshot(
            v3_event_payload,
            const_id=395382857,
            checkpoint_tag="LIVE_M50",
            phase="live",
            config=self.config,
        )
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["handicap_line"] for r in rows], [-0.5, -0.25, 0.0])
        main_row = next(r for r in rows if r["is_main_balanced"])
        self.assertEqual(main_row["handicap_line"], -0.25)
        self.assertEqual(main_row["market_balance_label"], "balanced")
        self.assertEqual(meta["match_minute"], 48)

    def test_supabase_repository_postgrest_http_fallback(self) -> None:
        """Verify SupabaseRepository PostgREST HTTP client builds valid requests via urllib."""
        repo = SupabaseRepository("https://example.supabase.co", "sb_secret_test_key")
        repo.client = None  # Force PostgREST HTTP fallback

        captured_requests = []

        class DummyHTTPResponse:
            status = 200

            def __init__(self, body: str) -> None:
                self._body = body.encode("utf-8")

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                return False

        def fake_urlopen(req, timeout=20):
            captured_requests.append(req)
            return DummyHTTPResponse(json.dumps([{"const_id": 12345, "status": "scheduled"}]))

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = repo.upsert_match({"const_id": 12345, "home_team": "A", "away_team": "B"})
            self.assertEqual(res["const_id"], 12345)
            fetched = repo.get_match(12345)
            self.assertIsNotNone(fetched)
            listed = repo.list_matches_by_status(["scheduled", "live"])
            self.assertEqual(len(listed), 1)

        self.assertEqual(len(captured_requests), 3)
        post_req = captured_requests[0]
        self.assertEqual(post_req.get_method(), "POST")
        self.assertIn("/rest/v1/matches?on_conflict=const_id", post_req.full_url)
        self.assertEqual(post_req.get_header("Apikey"), "sb_secret_test_key")
        self.assertEqual(post_req.get_header("Authorization"), "Bearer sb_secret_test_key")
        self.assertIn("return=minimal", post_req.get_header("Prefer"))
        self.assertIn("resolution=merge-duplicates", post_req.get_header("Prefer"))

    def test_linefeed_vzip_full_schedule_format_and_sorted_champs(self) -> None:
        """Verify LineFeed/Get1x2_VZip compact item parsing, filtering, and ascending champs URL sorting."""
        vzip_valid = {
            "I": 768962741,
            "CI": 388081722,
            "SI": 1,
            "SN": "Football",
            "LI": 105759,
            "L": "England. Championship",
            "CN": "England",
            "O1": "Burnley",
            "O2": "Blackburn Rovers",
            "S": 1795350000,
            "EC": 1168,
            "TG": "",
            "KI": 3,
            "MIS": [{"K": 9, "V": "+10°C"}, {"K": 21, "V": "Clear"}],
        }
        self.assertTrue(is_valid_football_match(vzip_valid))
        disc = parse_match_discovery(vzip_valid)
        self.assertEqual(disc["const_id"], 388081722)
        self.assertEqual(disc["prematch_game_id"], 768962741)
        self.assertEqual(disc["home_team"], "Burnley")
        self.assertEqual(disc["away_team"], "Blackburn Rovers")
        self.assertEqual(disc["weather_summary"]["temperature"], "+10°C")

        # Alternative matches and Duel between Players must be rejected
        self.assertFalse(is_valid_football_match({**vzip_valid, "TG": "Duel between Players (Goals)"}))
        self.assertFalse(is_valid_football_match({**vzip_valid, "L": "Italy. Serie A. Alternative Matches"}))

        mgr = OneXBetSessionManager(self.config)
        batch_url = mgr.build_prematch_vzip_batch_url([109313, 88637, 105759, 96463])
        self.assertIn("champs=88637,96463,105759,109313", batch_url)

    def test_prematch_scanner_min_events_count_gate_preserves_existing(self) -> None:
        """Verify MIN_EVENTS_COUNT=200 filters new matches <200 while preserving existing <200 matches."""
        repo = InMemoryRepository()
        now_dt = datetime(2026, 11, 24, 8, 0, tzinfo=timezone.utc)
        ko_ts = int((now_dt + timedelta(hours=7)).timestamp())

        # Existing historical/scheduled match with events_count = 45 (< 200) must remain intact
        repo.upsert_match(
            {
                "const_id": 777001,
                "prematch_game_id": 111001,
                "league_id": 10,
                "league_name": "Regional League",
                "home_team": "Alpha",
                "away_team": "Beta",
                "kickoff_ts": datetime.fromtimestamp(ko_ts, tz=timezone.utc).isoformat(),
                "events_count": 45,
                "status": "scheduled",
                "tracking_state": {"completed_checkpoints": ["PRE_5H"]},
            }
        )

        feed = [
            # 1. Existing match (ec=45 < 200) -> MUST still be updated/preserved
            {
                "id": 111001,
                "constId": 777001,
                "kind": 3,
                "startTs": ko_ts,
                "gameTypeName": "",
                "homeAwayFlag": False,
                "eventsCount": 45,
                "sport": {"id": 1},
                "liga": {"id": 10, "name": "Regional League"},
                "opponent1": {"fullName": "Alpha"},
                "opponent2": {"fullName": "Beta"},
            },
            # 2. New match with eventsCount = 199 (< 200) -> MUST be rejected
            {
                "id": 111002,
                "constId": 777002,
                "kind": 3,
                "startTs": ko_ts,
                "gameTypeName": "",
                "homeAwayFlag": False,
                "eventsCount": 199,
                "sport": {"id": 1},
                "liga": {"id": 11, "name": "Minor Division"},
                "opponent1": {"fullName": "Gamma"},
                "opponent2": {"fullName": "Delta"},
            },
            # 3. New match with eventsCount = 200 (>= 200) -> MUST be accepted
            {
                "id": 111003,
                "constId": 777003,
                "kind": 3,
                "startTs": ko_ts,
                "gameTypeName": "",
                "homeAwayFlag": False,
                "eventsCount": 200,
                "sport": {"id": 1},
                "liga": {"id": 12, "name": "Pro League"},
                "opponent1": {"fullName": "Epsilon"},
                "opponent2": {"fullName": "Zeta"},
            },
        ]

        scanner = PrematchScannerWorker(
            config=AppConfig(min_events_count=200),
            session=DummySession({}),  # type: ignore[arg-type]
            repository=repo,
        )
        upserted = scanner.process_feed_payload(feed, now=now_dt)
        # Only new valid match 777003 is sent to DB; 777001 is unchanged (`prematch_game_id=111001`) so redundant upsert is skipped!
        self.assertEqual({m["const_id"] for m in upserted}, {777003})
        self.assertIsNone(repo.get_match(777002))
        self.assertEqual(repo.get_match(777001)["tracking_state"]["completed_checkpoints"], ["PRE_5H"])

        # If existing <200 match 777001 gets a rotated prematch_game_id (111999), it IS updated while preserving tracking_state
        feed[0]["id"] = 111999
        upserted_rotated = scanner.process_feed_payload(feed, now=now_dt)
        self.assertEqual({m["const_id"] for m in upserted_rotated}, {777001})
        self.assertEqual(repo.get_match(777001)["prematch_game_id"], 111999)
        self.assertEqual(repo.get_match(777001)["tracking_state"]["completed_checkpoints"], ["PRE_5H"])

    def test_prematch_scanner_default_min_events_count_350(self) -> None:
        """Verify default AppConfig().min_events_count is 350 (rejects 349, accepts 350)."""
        default_cfg = AppConfig()
        self.assertEqual(default_cfg.min_events_count, 350)

        repo = InMemoryRepository()
        now_dt = datetime(2026, 12, 3, 0, 0, tzinfo=timezone.utc)
        ko_ts = int((now_dt + timedelta(hours=7)).timestamp())
        feed = [
            {
                "id": 222001,
                "constId": 888001,
                "kind": 3,
                "startTs": ko_ts,
                "gameTypeName": "",
                "homeAwayFlag": False,
                "eventsCount": 349,
                "sport": {"id": 1},
                "liga": {"id": 21, "name": "Lower League"},
                "opponent1": {"fullName": "Team A"},
                "opponent2": {"fullName": "Team B"},
            },
            {
                "id": 222002,
                "constId": 888002,
                "kind": 3,
                "startTs": ko_ts,
                "gameTypeName": "",
                "homeAwayFlag": False,
                "eventsCount": 350,
                "sport": {"id": 1},
                "liga": {"id": 22, "name": "Top League"},
                "opponent1": {"fullName": "Team C"},
                "opponent2": {"fullName": "Team D"},
            },
        ]

        scanner = PrematchScannerWorker(
            config=default_cfg,
            session=DummySession({}),  # type: ignore[arg-type]
            repository=repo,
        )
        upserted = scanner.process_feed_payload(feed, now=now_dt)
        self.assertEqual({m["const_id"] for m in upserted}, {888002})
        self.assertIsNone(repo.get_match(888001))
        self.assertIsNotNone(repo.get_match(888002))

    def test_daemon_single_instance_lock_blocks_second_instance(self) -> None:
        """Ensure `acquire_daemon_lock` prevents duplicate `src.main` processes from running."""
        import tempfile
        from pathlib import Path
        from src.main import acquire_daemon_lock, release_daemon_lock

        with tempfile.TemporaryDirectory() as tmpdir:
            lock_file = Path(tmpdir) / ".daemon.lock"
            first = acquire_daemon_lock(lock_file)
            self.assertIsNotNone(first)
            try:
                second = acquire_daemon_lock(lock_file)
                self.assertIsNone(second)
            finally:
                release_daemon_lock(first)

            reacquired = acquire_daemon_lock(lock_file)
            self.assertIsNotNone(reacquired)
            release_daemon_lock(reacquired)

    def test_proxy_url_parsing_redaction_and_ft_worker_routing(self) -> None:
        """Verify PROXY_URL normalization, redaction, and 1xBet FT settlement proxy routing."""
        self.assertIsNone(parse_proxy_url(None))
        self.assertIsNone(parse_proxy_url("   "))
        self.assertEqual(
            parse_proxy_url("PROXY_URL=http://user1:pass1:198.23.243.226:6361"),
            "http://user1:pass1@198.23.243.226:6361",
        )
        self.assertEqual(
            parse_proxy_url("http://198.23.243.226:6361:user1:pass1"),
            "http://user1:pass1@198.23.243.226:6361",
        )
        self.assertEqual(
            parse_proxy_url("http://user1:pass1@198.23.243.226:6361"),
            "http://user1:pass1@198.23.243.226:6361",
        )
        self.assertEqual(
            redact_proxy_url("http://user1:pass1@198.23.243.226:6361"),
            "http://***@198.23.243.226:6361",
        )

        proxy_handlers_used = []

        class _DummyResp:
            def __init__(self, body: str) -> None:
                self._b = body.encode("utf-8")

            def read(self) -> bytes:
                return self._b

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                return False

        class _DummyOpener:
            def open(self, req, timeout=15):
                if "result1xzone" in req.full_url:
                    return _DummyResp(json.dumps({"items": []}))
                return _DummyResp(json.dumps({"sport": []}))

        def fake_build_opener(*handlers):
            for h in handlers:
                proxies = getattr(h, "proxies", None)
                if proxies is not None:
                    proxy_handlers_used.append(dict(proxies))
            return _DummyOpener()

        proxy = "http://user1:pass1@198.23.243.226:6361"
        with patch("src.workers.ft_settlement_worker.build_opener", side_effect=fake_build_opener):
            fetch_1xbet_results_by_champs(
                domain="https://1xlite-80041.com",
                date_yyyymmdd="20261205",
                champ_ids=[88637],
                proxy_url=proxy,
            )
            search_1xbet_result_for_match(
                domain="https://1xlite-80041.com",
                home_team="Arsenal",
                away_team="Chelsea",
                kickoff_dt=datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc),
                proxy_url=proxy,
            )

        self.assertEqual(len(proxy_handlers_used), 3)  # 1x result1xzone + 2x v1/search (home/away)
        for pdict in proxy_handlers_used:
            self.assertEqual(pdict.get("http"), proxy)
            self.assertEqual(pdict.get("https"), proxy)

    def test_urllib_fetch_gzip_and_deflate_decompression(self) -> None:
        """Verify `_urllib_fetch` sends `Accept-Encoding: gzip, deflate` and decodes compressed payloads."""
        import gzip
        import zlib
        from io import BytesIO
        import urllib.error

        cfg = AppConfig(onexbet_domain="https://1xlite-80041.com")
        sess = OneXBetSessionManager(cfg)
        self.assertEqual(
            sess._captured_headers.get("Accept-Encoding"),
            "gzip, deflate",
        )

        payload_obj = {"Value": [{"I": 123, "O1": "Home", "O2": "Away"}]}
        raw_json = json.dumps(payload_obj).encode("utf-8")
        gz_bytes = gzip.compress(raw_json)
        df_bytes = zlib.compress(raw_json)

        seen_headers = []

        class _MockResp:
            def __init__(self, status: int, body: bytes, headers: dict) -> None:
                self.status = status
                self._body = body
                self.headers = headers

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                return False

        responses = [
            _MockResp(200, gz_bytes, {"Content-Encoding": "gzip"}),
            _MockResp(200, df_bytes, {"Content-Encoding": "deflate"}),
        ]

        class _FakeOpener:
            def open(self, req, timeout=20):
                seen_headers.append({k.lower(): v for k, v in req.header_items()})
                return responses.pop(0)

        sess._urllib_opener = _FakeOpener()  # type: ignore[assignment]

        st1, body1 = sess._urllib_fetch("https://1xlite-80041.com/test1")
        self.assertEqual(st1, 200)
        self.assertEqual(json.loads(body1), payload_obj)
        self.assertIn("gzip", seen_headers[0].get("accept-encoding", ""))

        st2, body2 = sess._urllib_fetch("https://1xlite-80041.com/test2")
        self.assertEqual(st2, 200)
        self.assertEqual(json.loads(body2), payload_obj)

        # Gzip-encoded HTTP error body also decodes cleanly
        class _ErrOpener:
            def open(self, req, timeout=20):
                raise urllib.error.HTTPError(
                    req.full_url,
                    403,
                    "Forbidden",
                    {"Content-Encoding": "gzip"},  # type: ignore[arg-type]
                    BytesIO(gzip.compress(b"Blocked by CF")),
                )

        sess._urllib_opener = _ErrOpener()  # type: ignore[assignment]
        st_err, body_err = sess._urllib_fetch("https://1xlite-80041.com/test3")
        self.assertEqual(st_err, 403)
        self.assertEqual(body_err, "Blocked by CF")


if __name__ == "__main__":
    unittest.main()
