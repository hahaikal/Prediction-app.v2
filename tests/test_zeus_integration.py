"""Offline unit & integration tests for Cross-Bookmaker Zeus vs 1xBet Collector (Opsi A)."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import patch

from src.config import AppConfig
from src.db.repository import CachedDatabaseRepository, InMemoryRepository, SupabaseRepository
from src.notifications.telegram_notifier import (
    TelegramNotifier,
    format_zeus_token_alert_html,
    validate_telegram_html,
)
from src.scraper.zeus_client import (
    ZeusClient,
    ZeusUnauthenticatedError,
    clean_zeus_team_name,
    estimate_zeus_live_minute,
    indo_to_decimal,
    parse_zeus_kickoff_utc,
    parse_zeus_odds_snapshot,
    redact_zeus_token,
)
from src.workers.checkpoint_tracker import CheckpointTrackerWorker


class _MockHTTPResponse:
    def __init__(self, payload: Any, status: int = 200) -> None:
        self.status = status
        self._body = json.dumps(payload).encode("utf-8") if not isinstance(payload, str) else payload.encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_MockHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        return False


def _make_1xbet_game_events(lines: List[tuple]) -> Dict[str, Any]:
    """Build valid 1xBet `gameEvents` payload for testing synchronized alignment."""
    std_events = []
    asian_events = []
    for line_h, oh, oa in lines:
        if abs((line_h * 2) - round(line_h * 2)) < 1e-6:
            std_events.append({"type": 7, "parameter": line_h, "coef": oh, "blocked": False})
            std_events.append({"type": 8, "parameter": round(-line_h, 2), "coef": oa, "blocked": False})
        else:
            asian_events.append({"type": 3829, "parameter": line_h, "coef": oh, "blocked": False})
            asian_events.append({"type": 3830, "parameter": round(-line_h, 2), "coef": oa, "blocked": False})
    return {
        "eventsCount": 520,
        "scores": {"scoreOpp1": 0, "scoreOpp2": 0, "timer": {"timeSec": 0}},
        "eventGroups": [
            {"groupId": 2, "events": std_events},
            {"groupId": 2854, "events": asian_events},
        ],
    }


def _make_zeus_odds_item(
    odds_id: int,
    point: float,
    odds_home: float,
    odds_away: float,
    *,
    market_type: str = "Handicap",
    mg_id: int = 0,
    status: str = "Running",
    hdp_type: str = "Home",
    is_live: bool = False,
) -> Dict[str, Any]:
    return {
        "id": odds_id,
        "isLive": is_live,
        "point": point,
        "status": status,
        "sortOrder": 1000,
        "marketType": market_type,
        "prices": [
            {"option": "h", "price": odds_home},
            {"option": "a", "price": odds_away},
        ],
        "eventResult": {
            "liveHandicapType": hdp_type if is_live else "Unknown",
            "nonLiveHandicapType": "Unknown" if is_live else hdp_type,
            "marketGroup": {"id": mg_id, "marketGroupName": "" if mg_id == 0 else "Corner"},
        },
    }


class _StubOneXBetSession:
    def __init__(self, payloads_by_key: Dict[tuple, Dict[str, Any]]) -> None:
        self.payloads_by_key = payloads_by_key
        self.calls: List[tuple] = []

    async def fetch_game_events(self, game_id: int, is_live: bool = False) -> Dict[str, Any]:
        self.calls.append((int(game_id), bool(is_live)))
        return self.payloads_by_key[(int(game_id), bool(is_live))]


class TestZeusCrossBookmakerIntegration(unittest.TestCase):
    def test_01_config_parsing_redaction_and_helpers(self) -> None:
        secret_tok = "abc/def+ghi=="
        hb_cookie = "sb_session=XYZ_SECRET_COOKIE"
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "ZEUS_ENABLED=true",
                        "ZEUS_API_URL=https://queennew-prod.llkkbbzz22.com/api/",
                        f"ZEUS_TOKEN='{secret_tok}'",
                        "ZEUS_PRICE_STYLE=Indo",
                        f"ZEUS_HEARTBEAT_COOKIE='{hb_cookie}'",
                        "ZEUS_CATALOG_TTL_LIVE_SEC=60",
                    ]
                ),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                cfg = AppConfig.from_env(env_path)

        self.assertTrue(cfg.is_zeus_ready)
        self.assertTrue(cfg.is_zeus_heartbeat_ready)
        self.assertEqual(cfg.zeus_api_url, "https://queennew-prod.llkkbbzz22.com/api")
        self.assertEqual(cfg.zeus_token, secret_tok)
        self.assertEqual(cfg.zeus_price_style, "Indo")
        self.assertEqual(cfg.zeus_catalog_ttl_live_sec, 60.0)

        self.assertFalse(AppConfig(zeus_enabled=True, zeus_token=secret_tok).is_zeus_heartbeat_ready)
        self.assertFalse(AppConfig(zeus_enabled=False, zeus_token=secret_tok).is_zeus_ready)
        self.assertFalse(AppConfig(zeus_enabled=True, zeus_token="").is_zeus_ready)

        encoded_tok = urllib.parse.quote(secret_tok, safe="")
        redacted = redact_zeus_token(
            f"err token={secret_tok} enc={encoded_tok} ck={hb_cookie}",
            secret_tok,
            hb_cookie,
        )
        self.assertNotIn(secret_tok, redacted)
        self.assertNotIn(encoded_tok, redacted)
        self.assertNotIn(hb_cookie, redacted)
        self.assertEqual(clean_zeus_team_name("Shanghai Port (n)"), "Shanghai Port")

        # Exact Indo -> Decimal conversion & invalid domain checks
        self.assertAlmostEqual(indo_to_decimal(-1.12), 1.8929, places=4)  # type: ignore[arg-type]
        self.assertAlmostEqual(indo_to_decimal(-1.03), 1.9709, places=4)  # type: ignore[arg-type]
        self.assertAlmostEqual(indo_to_decimal(1.21), 2.2100, places=4)   # type: ignore[arg-type]
        self.assertAlmostEqual(indo_to_decimal(-1.42), 1.7042, places=4)  # type: ignore[arg-type]
        self.assertAlmostEqual(indo_to_decimal(-1.00), 2.0000, places=4)  # type: ignore[arg-type]
        self.assertAlmostEqual(indo_to_decimal(1.00), 2.0000, places=4)   # type: ignore[arg-type]
        for invalid in (0.0, 0.5, -0.5, 0.99, -0.99):
            self.assertIsNone(indo_to_decimal(invalid))

        ko_utc = parse_zeus_kickoff_utc("2026-12-06T03:00:00.1")
        self.assertEqual(ko_utc, datetime(2026, 12, 6, 7, 0, tzinfo=timezone.utc))

        now_ref = datetime(2026, 12, 6, 8, 34, 0, tzinfo=timezone.utc)
        ev_2h = {
            "mainMarketEventResult": {
                "extraInfo": {"period": 2, "periodStartTime": "2026-12-06T04:03:00.1"}
            }
        }
        # 04:03 UTC-4 == 08:03 UTC -> elapsed 31 min in 2H -> minute 46 + 31 = 77
        self.assertEqual(estimate_zeus_live_minute(ev_2h, now=now_ref), 77)
        ev_ht = {"mainMarketEventResult": {"extraInfo": {"period": 5}}}
        self.assertEqual(estimate_zeus_live_minute(ev_ht, now=now_ref), 45)

    def test_02_zeus_client_catalog_ttl_matching_guards_and_unauth(self) -> None:
        secret = "SECRET_ZEUS_TOK+123="
        cfg = AppConfig(
            zeus_enabled=True,
            zeus_api_url="https://queennew-prod.llkkbbzz22.com/api",
            zeus_token=secret,
            proxy_url="http://user:pass@127.0.0.1:9999",  # Must NOT block Zeus direct calls
            zeus_catalog_ttl_prematch_sec=300.0,
        )

        ko_utc4 = "2026-12-06T06:00:00.1"  # 10:00 UTC
        events_payload = {
            "data": {
                "events": [
                    {
                        "id": 10568383,
                        "realKickoffTime": ko_utc4,
                        "homeTeam": {"teamName": "Persebaya Surabaya"},
                        "awayTeam": {"teamName": "Persib Bandung"},
                        "tournament": {"tournamentSize": "Medium", "sport": {"sportType": "Soccer"}},
                    },
                    {
                        "id": 999001,
                        "realKickoffTime": ko_utc4,
                        "homeTeam": {"teamName": "Shanghai Port (n)"},
                        "awayTeam": {"teamName": "Yunnan Yukun"},
                        "tournament": {"tournamentSize": "Medium", "sport": {"sportType": "Soccer"}},
                    },
                ]
            }
        }
        calls: List[str] = []

        def fake_urlopen(req: Any, timeout: float = 12.0) -> _MockHTTPResponse:
            _ = timeout
            calls.append(req.full_url)
            return _MockHTTPResponse(events_payload)

        client = ZeusClient(cfg, urlopen_fn=fake_urlopen)

        async def _run_match_checks() -> None:
            m_ok = {
                "const_id": 111,
                "home_team": "Persebaya 1927",
                "away_team": "Persib Bandung",
                "kickoff_ts": "2026-12-06T10:00:00+00:00",
            }
            m_neutral = {
                "const_id": 222,
                "home_team": "Shanghai Port",
                "away_team": "Yunnan Yukun",
                "kickoff_ts": "2026-12-06T10:00:00+00:00",
            }
            m_swapped = {
                "const_id": 333,
                "home_team": "Persib Bandung",
                "away_team": "Persebaya 1927",
                "kickoff_ts": "2026-12-06T10:00:00+00:00",
            }
            m_far_ko = {
                "const_id": 444,
                "home_team": "Persebaya 1927",
                "away_team": "Persib Bandung",
                "kickoff_ts": "2026-12-06T14:00:00+00:00",
            }

            r1, r2, r3, r4 = await asyncio.gather(
                client.resolve_event_for_match(m_ok, is_live=False),
                client.resolve_event_for_match(m_neutral, is_live=False),
                client.resolve_event_for_match(m_swapped, is_live=False),
                client.resolve_event_for_match(m_far_ko, is_live=False),
            )
            self.assertIsNotNone(r1)
            self.assertEqual(r1[0]["id"], 10568383)  # type: ignore[index]
            self.assertGreaterEqual(r1[1], 75.0)       # type: ignore[index]
            self.assertIsNotNone(r2)
            self.assertEqual(r2[0]["id"], 999001)    # type: ignore[index]
            self.assertIsNone(r3)  # Anti-swap orientation guard!
            self.assertIsNone(r4)  # Kickoff > 90m rejected!

            # Cached ID fast-path produces zero extra network calls
            r_fast = await client.resolve_event_for_match(
                m_ok, is_live=False, cached_zeus_id=10568383
            )
            self.assertIsNotNone(r_fast)
            self.assertEqual(len(calls), 1)

        asyncio.run(_run_match_checks())

        # UNAUTHENTICATED GraphQL detection + HTTP 401 detection + zero secret leak
        unauth_client = ZeusClient(
            cfg,
            urlopen_fn=lambda req, timeout=12: _MockHTTPResponse(
                {"errors": [{"message": f"UNAUTHENTICATED {secret}"}], "data": None}
            ),
        )
        with self.assertRaises(ZeusUnauthenticatedError) as ctx:
            asyncio.run(unauth_client.fetch_event_odds(10568383, is_live=False))
        self.assertNotIn(secret, str(ctx.exception))

        def http_401(req: Any, timeout: float = 12.0) -> Any:
            raise urllib.error.HTTPError(
                req.full_url, 401, "Unauthorized", None, BytesIO(b"UNAUTHENTICATED")  # type: ignore[arg-type]
            )

        unauth_http = ZeusClient(cfg, urlopen_fn=http_401)
        with self.assertRaises(ZeusUnauthenticatedError):
            asyncio.run(unauth_http.get_catalog(is_live=True))

        # Heartbeat ping success (Authorization + Cookie + x-sb-sid + empty POST body) & HTTP 401 secret redaction
        hb_cookie = "sid=HB_SECRET_123"
        hb_auth = "Bearer HB_JWT_SECRET_456"
        hb_sid = "HB_SID_SECRET_789"
        cfg_hb = AppConfig(
            zeus_enabled=True,
            zeus_api_url="https://queennew-prod.llkkbbzz22.com/api",
            zeus_token=secret,
            zeus_heartbeat_cookie=hb_cookie,
            zeus_heartbeat_auth_header=hb_auth,
            zeus_heartbeat_sid=hb_sid,
        )
        seen_hb_reqs: List[Tuple[Dict[str, str], Any]] = []

        def fake_hb_ok(req: Any, timeout: float = 12.0) -> _MockHTTPResponse:
            _ = timeout
            norm_headers = {k.lower(): v for k, v in req.header_items()}
            seen_hb_reqs.append((norm_headers, req.data))
            return _MockHTTPResponse({"errorCode": 0, "message": "Success", "result": True})

        hb_res = asyncio.run(ZeusClient(cfg_hb, urlopen_fn=fake_hb_ok).send_heartbeat())
        self.assertTrue(hb_res.get("result"))
        self.assertEqual(seen_hb_reqs[0][0].get("cookie"), hb_cookie)
        self.assertEqual(seen_hb_reqs[0][0].get("authorization"), hb_auth)
        self.assertEqual(seen_hb_reqs[0][0].get("x-sb-sid"), hb_sid)
        self.assertEqual(seen_hb_reqs[0][1], b"")

        def hb_http_401(req: Any, timeout: float = 12.0) -> Any:
            _ = timeout
            body = f"UNAUTHENTICATED {hb_cookie} {hb_auth} {hb_sid}".encode("utf-8")
            raise urllib.error.HTTPError(
                req.full_url, 401, "Unauthorized", None, BytesIO(body)  # type: ignore[arg-type]
            )

        with self.assertRaises(ZeusUnauthenticatedError) as hb_ctx:
            asyncio.run(ZeusClient(cfg_hb, urlopen_fn=hb_http_401).send_heartbeat())
        self.assertNotIn(hb_cookie, str(hb_ctx.exception))
        self.assertNotIn(hb_auth, str(hb_ctx.exception))
        self.assertNotIn(hb_sid, str(hb_ctx.exception))

    def test_03_parse_zeus_odds_snapshot_prematch_live_reset_and_score_desync(self) -> None:
        # A. Pre-Match PSS Sleman in native Indo (-1.16/-1.05 ~ 1.8621/1.9524; +1.04/-1.61 ~ 2.04/-1.61->1.6211)
        ev_pss = {
            "id": 10888001,
            "tournament": {"tournamentSize": "Medium"},
            "mainMarketEventResult": {"liveHomeScore": 0, "liveAwayScore": 0},
        }
        ox_pss = [
            {"handicap_line": 0.25, "odds_home": 2.24, "odds_away": 1.52, "margin_pct": 10.43, "prob_home_novig": 0.4043, "is_main_balanced": False},
            {"handicap_line": 0.50, "odds_home": 1.87, "odds_away": 1.73, "margin_pct": 11.28, "prob_home_novig": 0.4806, "is_main_balanced": True},
            {"handicap_line": 0.75, "odds_home": 1.70, "odds_away": 1.94, "margin_pct": 10.37, "prob_home_novig": 0.5330, "is_main_balanced": False},
        ]
        z_odds_pss_indo = [
            _make_zeus_odds_item(1, -0.75, -1.16, -1.05, hdp_type="Away"),   # 1.8621 / 1.9524 (diff=0.0903, margin=4.93%)
            _make_zeus_odds_item(2, -0.50, -1.04, -1.61, hdp_type="Away"),   # 1.9615 / 1.6211
            _make_zeus_odds_item(3, -1.00, -2.00, 1.60, hdp_type="Away"),    # 1.5000 / 2.6000
            _make_zeus_odds_item(4, -1.25, -2.85, 2.10, hdp_type="Away"),
            _make_zeus_odds_item(5, -1.50, -4.00, 2.60, hdp_type="Away"),
            # Invalid Indo value inside (-1, 1) and non-target markets MUST be ignored
            _make_zeus_odds_item(9, -0.25, 0.50, -1.10, hdp_type="Away"),
            _make_zeus_odds_item(6, 2.5, -1.15, -1.05, market_type="OverUnder", mg_id=0),
            _make_zeus_odds_item(7, 1.5, -1.11, -1.11, market_type="Handicap", mg_id=126),
            _make_zeus_odds_item(8, -0.75, -1.25, -1.10, market_type="Handicap", status="Suspended"),
        ]
        rows_pss = parse_zeus_odds_snapshot(
            const_id=5001,
            zeus_event=ev_pss,
            event_odds=z_odds_pss_indo,
            checkpoint_tag="PRE_1H",
            phase="pre_match",
            ox_rows=ox_pss,
            match_similarity=100.0,
            capture_delta_ms=42,
        )
        self.assertEqual([r["handicap_line_full"] for r in rows_pss], [0.50, 0.75, 1.00])
        r050 = next(r for r in rows_pss if r["handicap_line_full"] == 0.50)
        r075 = next(r for r in rows_pss if r["handicap_line_full"] == 0.75)
        self.assertTrue(r075["is_main_balanced"])
        self.assertEqual(r075["odds_home_indo"], -1.16)
        self.assertEqual(r075["odds_away_indo"], -1.05)
        self.assertAlmostEqual(r075["odds_home"], 1.8621, places=4)
        self.assertAlmostEqual(r075["odds_away"], 1.9524, places=4)
        self.assertEqual(r075["voor_diff_main"], 0.25)
        self.assertAlmostEqual(r050["odds_home_diff"], 0.0915, places=4)

        # Euro compatibility check keeps `odds_home_indo=None` and reads direct decimal odds
        rows_euro = parse_zeus_odds_snapshot(
            const_id=5001,
            zeus_event=ev_pss,
            event_odds=[_make_zeus_odds_item(1, -0.75, 1.86, 1.95, hdp_type="Away")],
            checkpoint_tag="PRE_1H",
            phase="pre_match",
            ox_rows=ox_pss,
            price_style="Euro",
        )
        self.assertIsNone(rows_euro[0]["odds_home_indo"])
        self.assertAlmostEqual(rows_euro[0]["odds_home"], 1.86, places=4)

        # B. Guaranteed retention of ox_main line (+0.25) even outside Zeus 3-line centered window!
        z_odds_5lines = [
            _make_zeus_odds_item(11, -0.25, 1.50, -2.00, hdp_type="Away"),   # 2.50 / 1.50
            _make_zeus_odds_item(12, -0.50, 1.20, -1.47, hdp_type="Away"),   # 2.20 / 1.6803
            _make_zeus_odds_item(13, -0.75, 1.02, -1.18, hdp_type="Away"),   # 2.02 / 1.8475
            _make_zeus_odds_item(14, -1.00, -1.16, -1.06, hdp_type="Away"),  # Main Zeus (+1.00: 1.8621/1.9434)
            _make_zeus_odds_item(15, -1.25, -1.54, 1.20, hdp_type="Away"),
        ]
        ox_only_025 = [{"handicap_line": 0.25, "odds_home": 2.40, "odds_away": 1.55, "is_main_balanced": True}]
        rows_extra = parse_zeus_odds_snapshot(
            const_id=5002,
            zeus_event=ev_pss,
            event_odds=z_odds_5lines,
            checkpoint_tag="PRE_10M",
            phase="pre_match",
            ox_rows=ox_only_025,
        )
        self.assertEqual([r["handicap_line_full"] for r in rows_extra], [0.25, 0.75, 1.00, 1.25])
        self.assertAlmostEqual(rows_extra[0]["odds_home_diff"], 0.10, places=4)

        # C. Live 1-0 Reset-to-0:0 equivalence in native Indo (1.14 / -1.32 -> 2.14 / 1.7576)
        ev_live = {
            "id": 10904376,
            "tournament": {"tournamentSize": "Medium"},
            "mainMarketEventResult": {
                "liveHomeScore": 1,
                "liveAwayScore": 0,
                "extraInfo": {"period": 2, "periodStartTime": "2026-12-06T04:05:00.1"},
            },
        }
        ox_live = [
            {"handicap_line": -1.25, "odds_home": 2.045, "odds_away": 1.792, "is_main_balanced": True}
        ]
        z_live_odds = [
            _make_zeus_odds_item(21, 0.50, 1.78, -2.22, is_live=True),
            _make_zeus_odds_item(22, 0.25, 1.14, -1.32, is_live=True),
            _make_zeus_odds_item(23, 0.00, -2.94, 2.22, is_live=True),
        ]
        rows_live = parse_zeus_odds_snapshot(
            const_id=5003,
            zeus_event=ev_live,
            event_odds=z_live_odds,
            checkpoint_tag="LIVE_M50",
            phase="live",
            ox_rows=ox_live,
            ox_score_home=1,
            ox_score_away=0,
        )
        main_live = next(r for r in rows_live if r["is_main_balanced"])
        self.assertTrue(main_live["score_synced"])
        self.assertEqual(main_live["handicap_line_remaining"], -0.25)
        self.assertEqual(main_live["handicap_line_full"], -1.25)
        self.assertEqual(main_live["odds_home_indo"], 1.14)
        self.assertEqual(main_live["odds_away_indo"], -1.32)
        self.assertEqual(main_live["voor_diff_main"], 0.0)
        self.assertAlmostEqual(main_live["odds_home_diff"], 0.095, places=4)

        # D. Live Score-Desync Suppression (Zeus 1-0 vs 1xBet 0-0 -> score_synced=False, diffs=None)
        rows_desync = parse_zeus_odds_snapshot(
            const_id=5003,
            zeus_event=ev_live,
            event_odds=z_live_odds,
            checkpoint_tag="LIVE_M20",
            phase="live",
            ox_rows=ox_live,
            ox_score_home=0,
            ox_score_away=0,
        )
        for r in rows_desync:
            self.assertFalse(r["score_synced"])
            self.assertEqual(r["zeus_score_home"], 1)
            self.assertEqual(r["ox_score_home"], 0)
            self.assertIsNone(r["voor_diff_main"])
            self.assertIsNone(r["odds_home_diff"])
            self.assertIsNone(r["same_line_ox_odds_home"])

    def test_04_repository_404_resilience_and_inmemory_cascade(self) -> None:
        inmem = InMemoryRepository()
        inmem.upsert_match({"const_id": 7001, "home_team": "A", "away_team": "B", "kickoff_ts": "2026-12-06T12:00:00Z"})
        inmem.save_zeus_odds_snapshot_rows([{"const_id": 7001, "zeus_event_id": 888, "checkpoint_tag": "PRE_5H", "handicap_line_full": -0.5}])
        self.assertEqual(len(inmem.list_zeus_odds_snapshots(const_ids=[7001])), 1)
        inmem.delete_matches_by_const_ids([7001])
        self.assertEqual(len(inmem.list_zeus_odds_snapshots(const_ids=[7001])), 0)

        # SupabaseRepository gracefully suppresses HTTP 404 pause for 60s without crashing
        supa = SupabaseRepository("https://example.supabase.co", "sb_test_key")
        supa.client = None
        calls = 0

        def fake_404_request(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            raise RuntimeError("Supabase PostgREST HTTP 404 on POST /zeus_odds_snapshots: PGRST205")

        with patch.object(supa, "_postgrest_request", side_effect=fake_404_request):
            supa.save_zeus_odds_snapshot_rows([{"const_id": 7001, "checkpoint_tag": "PRE_5H"}])
            supa.save_zeus_odds_snapshot_rows([{"const_id": 7001, "checkpoint_tag": "PRE_1H"}])
        self.assertEqual(calls, 1)  # Second call skipped gracefully inside 60s cooldown

    def test_05_worker_sync_capture_piggyback_and_token_alert_debounce(self) -> None:
        secret = "TOP_SECRET_ZEUS_TOKEN=="
        now_dt = datetime(2026, 12, 6, 10, 0, tzinfo=timezone.utc)
        ko_iso = (now_dt + timedelta(hours=5)).isoformat()
        rk_utc4 = (now_dt + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S.1")

        repo = InMemoryRepository()
        repo.upsert_match(
            {
                "const_id": 9001,
                "prematch_game_id": 19001,
                "league_id": 88,
                "league_name": "Indonesia. Liga 1",
                "home_team": "Persebaya 1927",
                "away_team": "Persib Bandung",
                "kickoff_ts": ko_iso,
                "events_count": 462,
                "status": "scheduled",
                "tracking_state": {"pending_baselines": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"]},
            }
        )

        ox_session = _StubOneXBetSession(
            {
                (19001, False): _make_1xbet_game_events([(0.25, 2.24, 1.52), (0.50, 1.87, 1.73), (0.75, 1.70, 1.94)]),
                (29001, True): {
                    **_make_1xbet_game_events([(0.25, 1.92, 1.88), (0.50, 1.67, 2.13)]),
                    "scores": {"scoreOpp1": 1, "scoreOpp2": 0, "timer": {"timeSec": 900}},
                },
            }
        )

        fail_zeus = False

        def fake_zeus_urlopen(req: Any, timeout: float = 12.0) -> _MockHTTPResponse:
            _ = timeout
            if fail_zeus:
                return _MockHTTPResponse(
                    {"errors": [{"message": f"UNAUTHENTICATED token={secret}"}], "data": None}
                )
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            op = qs["operationName"][0]
            vars_q = json.loads(qs["variables"][0])["query"]
            if op == "EventsQuery":
                is_l = vars_q["filter"]["presetFilter"] == "Live"
                return _MockHTTPResponse(
                    {
                        "data": {
                            "events": [
                                {
                                    "id": 10568383,
                                    "realKickoffTime": rk_utc4,
                                    "homeTeam": {"teamName": "Persebaya Surabaya"},
                                    "awayTeam": {"teamName": "Persib Bandung"},
                                    "tournament": {"tournamentSize": "Medium", "sport": {"sportType": "Soccer"}},
                                    "mainMarketEventResult": {
                                        "liveHomeScore": 1 if is_l else 0,
                                        "liveAwayScore": 0,
                                        "extraInfo": {"period": 1, "periodStartTime": rk_utc4} if is_l else None,
                                    },
                                }
                            ]
                        }
                    }
                )
            # OddsQuery (verify native priceStyle="Indo")
            is_l = vars_q["filter"] == "Live"
            self.assertEqual(vars_q.get("priceStyle"), "Indo")
            if is_l:
                return _MockHTTPResponse(
                    {
                        "data": {
                            "eventOdds": [
                                _make_zeus_odds_item(91, 0.75, -1.08, -1.14, is_live=True),
                                _make_zeus_odds_item(92, -1.25, -1.04, -1.19, is_live=True),
                            ]
                        }
                    }
                )
            return _MockHTTPResponse(
                {
                    "data": {
                        "eventOdds": [
                            _make_zeus_odds_item(1, -0.75, -1.16, -1.05, hdp_type="Away"),
                            _make_zeus_odds_item(2, -0.50, -1.04, -1.61, hdp_type="Away"),
                        ]
                    }
                }
            )

        tg_sent: List[str] = []

        def fake_tg_urlopen(req: Any, timeout: float = 8.0) -> _MockHTTPResponse:
            _ = timeout
            body = json.loads(req.data.decode("utf-8"))
            tg_sent.append(body["text"])
            validate_telegram_html(body["text"])
            return _MockHTTPResponse({"ok": True, "result": {"message_id": len(tg_sent)}})

        cfg = AppConfig(
            zeus_enabled=True,
            zeus_api_url="https://queennew-prod.llkkbbzz22.com/api",
            zeus_token=secret,
            zeus_token_alert_cooldown_sec=3600.0,
            telegram_bot_token="123:TG_BOT_TOK",
            telegram_chat_id="999999",
            telegram_alerts_enabled=True,
        )
        notifier = TelegramNotifier.from_config(cfg)
        notifier._urlopen = fake_tg_urlopen  # type: ignore[method-assign]
        zeus_client = ZeusClient(cfg, urlopen_fn=fake_zeus_urlopen)
        cached_repo = CachedDatabaseRepository(primary=repo)

        worker = CheckpointTrackerWorker(
            config=cfg,
            session=ox_session,  # type: ignore[arg-type]
            repository=cached_repo,
            notifier=notifier,
            zeus_client=zeus_client,
        )

        # 1. Pre-Match PRE_5H synchronized capture + zeus_event_id piggyback
        triggered_pre = asyncio.run(worker.process_prematch_checkpoints(now=now_dt))
        self.assertEqual(triggered_pre, 1)
        self.assertEqual(len(cached_repo.list_odds_snapshots(["PRE_5H"], [9001])), 3)
        z_pre = cached_repo.list_zeus_odds_snapshots(["PRE_5H"], [9001])
        self.assertEqual(len(z_pre), 2)
        self.assertEqual(z_pre[0]["voor_diff_main"], 0.25)
        self.assertEqual(z_pre[0]["odds_home_indo"], -1.04)
        self.assertAlmostEqual(z_pre[0]["odds_home"], 1.9615, places=4)
        match_after_pre = cached_repo.get_match(9001)
        assert match_after_pre is not None
        self.assertEqual(match_after_pre["tracking_state"]["zeus_event_id"], 10568383)
        self.assertEqual(len(tg_sent), 0)

        # 2. Live GOAL_1_INSTANT synchronized capture (post-unlock -> Zeus -> score_synced=True)
        live_feed = [
            {
                "id": 29001,
                "constId": 9001,
                "kind": 1,
                "sport": {"id": 1},
                "liga": {"id": 88, "name": "Indonesia. Liga 1"},
                "opponent1": {"fullName": "Persebaya 1927"},
                "opponent2": {"fullName": "Persib Bandung"},
                "scores": {"scoreOpp1": 1, "scoreOpp2": 0, "timer": {"timeSec": 900}},
                "periodName": "1st half",
            }
        ]
        triggered_live = asyncio.run(worker.process_live_feed_payload(live_feed))
        self.assertGreaterEqual(triggered_live, 1)
        z_g1 = cached_repo.list_zeus_odds_snapshots(["GOAL_1_INSTANT"], [9001])
        self.assertEqual(len(z_g1), 2)
        g1_match_line = next(r for r in z_g1 if r["handicap_line_full"] == 0.25)
        self.assertTrue(g1_match_line["score_synced"])
        self.assertEqual(g1_match_line["handicap_line_remaining"], 1.25)

        # 3. UNAUTHENTICATED fires EXACTLY 1 Telegram alert inside cooldown without token leak,
        #    and resets cleanly after Zeus recovers!
        fail_zeus = True
        for cid_unauth in (9002, 9003):
            repo.upsert_match(
                {
                    "const_id": cid_unauth,
                    "prematch_game_id": 19001,
                    "league_id": 88,
                    "league_name": "Indonesia. Liga 1",
                    "home_team": "Persebaya 1927",
                    "away_team": "Persib Bandung",
                    "kickoff_ts": ko_iso,
                    "events_count": 462,
                    "status": "scheduled",
                    "tracking_state": {
                        "pending_baselines": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"],
                        "zeus_event_id": 10568383,
                    },
                }
            )
        cached_repo._warmed_up = False
        triggered_unauth = asyncio.run(worker.process_prematch_checkpoints(now=now_dt))
        self.assertEqual(triggered_unauth, 2)  # 1xBet MUST keep saving snapshots for BOTH!
        self.assertEqual(len(tg_sent), 1)      # Only 1 debounced Telegram token alert!
        self.assertIn("ZEUS_TOKEN PUTUS", tg_sent[0])
        self.assertNotIn(secret, tg_sent[0])

        # Verify recovery resets `_zeus_unauthenticated_active`, so a subsequent outage re-alerts
        fail_zeus = False
        repo.upsert_match(
            {
                "const_id": 9004,
                "prematch_game_id": 19001,
                "league_id": 88,
                "league_name": "Indonesia. Liga 1",
                "home_team": "Persebaya 1927",
                "away_team": "Persib Bandung",
                "kickoff_ts": ko_iso,
                "events_count": 462,
                "status": "scheduled",
                "tracking_state": {"pending_baselines": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"]},
            }
        )
        cached_repo._warmed_up = False
        asyncio.run(worker.process_prematch_checkpoints(now=now_dt))
        self.assertFalse(worker._zeus_unauthenticated_active)

        fail_zeus = True
        repo.upsert_match(
            {
                "const_id": 9005,
                "prematch_game_id": 19001,
                "league_id": 88,
                "league_name": "Indonesia. Liga 1",
                "home_team": "Persebaya 1927",
                "away_team": "Persib Bandung",
                "kickoff_ts": ko_iso,
                "events_count": 462,
                "status": "scheduled",
                "tracking_state": {"pending_baselines": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"]},
            }
        )
        cached_repo._warmed_up = False
        asyncio.run(worker.process_prematch_checkpoints(now=now_dt))
        self.assertEqual(len(tg_sent), 2)

        # HTML formatter smoke test
        sample_html = format_zeus_token_alert_html(cfg.zeus_api_url, f"UNAUTHENTICATED {redact_zeus_token(secret, secret)}")
        validate_telegram_html(sample_html)
        self.assertNotIn(secret, sample_html)

    def test_06_env_hot_reload_and_heartbeat_401_isolation(self) -> None:
        """Verify `.env` hot-reload updates ZEUS_TOKEN & clears catalog cache without restart,
        and heartbeat 401 pauses heartbeat without flipping `_zeus_unauthenticated_active`."""
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "ZEUS_ENABLED=true",
                        "ZEUS_API_URL=https://queennew-prod.llkkbbzz22.com/api",
                        "ZEUS_TOKEN='TOKEN_V1'",
                        "ZEUS_HEARTBEAT_AUTH_HEADER='Bearer HB_V1'",
                        "ZEUS_HEARTBEAT_SID='SID_V1'",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                cfg = AppConfig.from_env(env_path)

            seen_tokens: List[str] = []

            def fake_urlopen(req: Any, timeout: float = 12.0) -> _MockHTTPResponse:
                _ = timeout
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
                vars_q = json.loads(qs["variables"][0])["query"]
                seen_tokens.append(str(vars_q.get("token") or ""))
                return _MockHTTPResponse({"data": {"events": []}})

            client = ZeusClient(cfg, urlopen_fn=fake_urlopen, env_path=env_path)
            asyncio.run(client.get_catalog(is_live=True))
            self.assertEqual(seen_tokens, ["TOKEN_V1"])
            self.assertIn(True, client._catalog_cache)

            # Unchanged .env -> no reload & cache stays warm
            self.assertFalse(client.maybe_reload_env_credentials())
            self.assertIn(True, client._catalog_cache)

            # Update .env mtime + contents -> token & heartbeat reload cleanly and cache clears
            old_stat = env_path.stat()
            env_path.write_text(
                "\n".join(
                    [
                        "ZEUS_ENABLED=true",
                        "ZEUS_API_URL=https://queennew-prod.llkkbbzz22.com/api",
                        "ZEUS_TOKEN='TOKEN_V2'",
                        "ZEUS_HEARTBEAT_AUTH_HEADER='Bearer HB_V2'",
                        "ZEUS_HEARTBEAT_SID='SID_V2'",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            os.utime(env_path, (old_stat.st_mtime + 2.0, old_stat.st_mtime + 2.0))

            self.assertTrue(client.maybe_reload_env_credentials())
            self.assertEqual(client.config.zeus_token, "TOKEN_V2")
            self.assertEqual(client.config.zeus_heartbeat_auth_header, "Bearer HB_V2")
            self.assertEqual(client.config.zeus_heartbeat_sid, "SID_V2")
            self.assertEqual(client._catalog_cache, {})

            asyncio.run(client.get_catalog(is_live=True))
            self.assertEqual(seen_tokens, ["TOKEN_V1", "TOKEN_V2"])

        # Heartbeat 200 OK must NOT clear GraphQL UNAUTHENTICATED status
        cfg_hb = AppConfig(
            zeus_enabled=True,
            zeus_token="TOK",
            zeus_heartbeat_auth_header="Bearer JWT",
            zeus_token_refresh_url="",
        )
        worker = CheckpointTrackerWorker(
            config=cfg_hb,
            session=_StubOneXBetSession({}),  # type: ignore[arg-type]
            repository=InMemoryRepository(),
            notifier=TelegramNotifier.from_config(cfg_hb),
            zeus_client=ZeusClient(
                cfg_hb,
                urlopen_fn=lambda req, timeout=12: _MockHTTPResponse({"errorCode": 0, "result": True}),
            ),
        )
        worker._zeus_unauthenticated_active = True

        async def _run_one_hb_tick() -> None:
            task = asyncio.create_task(worker._run_zeus_heartbeat_loop())
            await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        asyncio.run(_run_one_hb_tick())
        self.assertTrue(worker._zeus_unauthenticated_active)

    def test_07_auto_refresh_odds_api_token_and_retry_on_unauth(self) -> None:
        """Verify `getOddsApiToken` mints fresh ZEUS_TOKEN, persists `.env`, deduplicates locks, and retries 1x."""
        old_tok = "OLD_EXPIRED_ZEUS_TOKEN=="
        fresh_tok = "NEW_MINTED_ZEUS_TOKEN_460=="
        hb_auth = "Bearer SECRET_JWT_FOR_REFRESH"
        hb_sid = "8f849937-fd90-4c2d-99cb-fd52de1dfbf0"

        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "ZEUS_ENABLED=true",
                        "ZEUS_API_URL=https://queennew-prod.llkkbbzz22.com/api",
                        f"ZEUS_TOKEN={old_tok}",
                        f"ZEUS_HEARTBEAT_AUTH_HEADER={hb_auth}",
                        f"ZEUS_HEARTBEAT_SID={hb_sid}",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                cfg = AppConfig.from_env(env_path)

            refresh_calls = 0
            seen_refresh_headers: List[Dict[str, str]] = []
            seen_gql_tokens: List[str] = []

            def fake_urlopen(req: Any, timeout: float = 12.0) -> _MockHTTPResponse:
                _ = timeout
                nonlocal refresh_calls
                url = req.full_url
                if "getOddsApiToken" in url:
                    refresh_calls += 1
                    seen_refresh_headers.append({k.lower(): v for k, v in req.header_items()})
                    return _MockHTTPResponse({"errorCode": 0, "message": "Success", "result": fresh_tok})
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
                vars_q = json.loads(qs["variables"][0])["query"]
                tok_used = str(vars_q.get("token") or "")
                seen_gql_tokens.append(tok_used)
                if tok_used == old_tok:
                    return _MockHTTPResponse({"errors": [{"message": "UNAUTHENTICATED"}], "data": None})
                op = qs["operationName"][0]
                if op == "OddsQuery":
                    return _MockHTTPResponse({"data": {"eventOdds": [_make_zeus_odds_item(1, -0.5, -1.10, -1.10)]}})
                return _MockHTTPResponse(
                    {
                        "data": {
                            "events": [
                                {
                                    "id": 999,
                                    "realKickoffTime": "2026-12-06T12:00:00",
                                    "homeTeam": {"teamName": "Team A"},
                                    "awayTeam": {"teamName": "Team B"},
                                    "tournament": {"sport": {"sportType": "Soccer"}},
                                }
                            ]
                        }
                    }
                )

            client = ZeusClient(cfg, urlopen_fn=fake_urlopen, env_path=env_path)

            async def _run_concurrent_retries() -> None:
                cat, odds = await asyncio.gather(
                    client.get_catalog(is_live=True),
                    client.fetch_event_odds(999, is_live=True),
                )
                self.assertIn(999, cat)
                self.assertEqual(len(odds), 1)

            asyncio.run(_run_concurrent_retries())
            # Both queries hit UNAUTHENTICATED with old_tok, refreshed ONCE under lock, and succeeded with fresh_tok
            self.assertEqual(refresh_calls, 1)
            self.assertEqual(seen_refresh_headers[0].get("authorization"), hb_auth)
            self.assertEqual(seen_refresh_headers[0].get("x-sb-sid"), hb_sid)
            self.assertEqual(seen_refresh_headers[0].get("origin"), "https://sports-sbomaind-play.llkkbbzz22.com")
            self.assertEqual(client.config.zeus_token, fresh_tok)
            self.assertIn(fresh_tok, seen_gql_tokens)
            self.assertIn(f"ZEUS_TOKEN={fresh_tok}", env_path.read_text(encoding="utf-8"))
            # Verify `_env_mtime` stayed synced so immediate check doesn't spuriously re-read
            self.assertFalse(client.maybe_reload_env_credentials())

            # Verify HTTP 401 on getOddsApiToken raises ZeusUnauthenticatedError and redacts secrets
            def fail_401(req: Any, timeout: float = 12.0) -> Any:
                _ = timeout
                body = f"Unauthorized {hb_auth} {hb_sid}".encode("utf-8")
                raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", None, BytesIO(body))  # type: ignore[arg-type]

            fail_client = ZeusClient(cfg, urlopen_fn=fail_401, env_path=env_path)
            with self.assertRaises(ZeusUnauthenticatedError) as ctx:
                asyncio.run(fail_client.refresh_odds_token(force=True))
            self.assertNotIn(hb_auth, str(ctx.exception))
            self.assertNotIn(hb_sid, str(ctx.exception))

    def test_08_http_403_geo_block_is_transient_not_unauthenticated(self) -> None:
        """Verify HTTP 403 HTML geo/WAF block raises RuntimeError (not ZeusUnauthenticatedError) and heartbeat recovers automatically."""
        hb_auth = "Bearer SECRET_JWT_FOR_403"
        hb_sid = "03eaa0aa-d7fc-47bb-8c4a-714f5ce7b1ee"
        fresh_tok = "RECOVERED_ZEUS_TOKEN_AFTER_403=="
        html_403 = (
            f"<html><head><title>403 Forbidden</title></head><body>nginx {hb_auth} {hb_sid}</body></html>"
        ).encode("utf-8")

        cfg = AppConfig(
            zeus_enabled=True,
            zeus_token="OLD_TOK",
            zeus_heartbeat_auth_header=hb_auth,
            zeus_heartbeat_sid=hb_sid,
            zeus_heartbeat_interval_sec=30.0,
            zeus_token_refresh_interval_sec=60.0,
        )

        def always_403(req: Any, timeout: float = 12.0) -> Any:
            _ = timeout
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", None, BytesIO(html_403))  # type: ignore[arg-type]

        client_403 = ZeusClient(cfg, urlopen_fn=always_403)
        with self.assertRaises(RuntimeError) as hb_ctx:
            asyncio.run(client_403.send_heartbeat())
        self.assertNotIsInstance(hb_ctx.exception, ZeusUnauthenticatedError)
        self.assertNotIn(hb_auth, str(hb_ctx.exception))
        self.assertNotIn(hb_sid, str(hb_ctx.exception))

        with self.assertRaises(RuntimeError) as ref_ctx:
            asyncio.run(client_403.refresh_odds_token(force=True))
        self.assertNotIsInstance(ref_ctx.exception, ZeusUnauthenticatedError)
        self.assertNotIn(hb_auth, str(ref_ctx.exception))
        self.assertNotIn(hb_sid, str(ref_ctx.exception))

        with self.assertRaises(RuntimeError) as gql_ctx:
            asyncio.run(client_403.get_catalog(is_live=True))
        self.assertNotIsInstance(gql_ctx.exception, ZeusUnauthenticatedError)
        self.assertNotIn("OLD_TOK", str(gql_ctx.exception))

        # Verify `_run_zeus_heartbeat_loop` retries after HTTP 403 without pausing permanently
        hb_calls = 0
        refresh_calls = 0
        done_evt = asyncio.Event()

        def recover_after_403(req: Any, timeout: float = 12.0) -> Any:
            _ = timeout
            nonlocal hb_calls, refresh_calls
            if "heartbeat" in req.full_url:
                hb_calls += 1
                if hb_calls == 1:
                    raise urllib.error.HTTPError(
                        req.full_url, 403, "Forbidden", None, BytesIO(html_403)  # type: ignore[arg-type]
                    )
                return _MockHTTPResponse({"errorCode": 0, "result": True})
            refresh_calls += 1
            done_evt.set()
            return _MockHTTPResponse({"errorCode": 0, "message": "Success", "result": fresh_tok})

        worker = CheckpointTrackerWorker(
            config=cfg,
            session=_StubOneXBetSession({}),  # type: ignore[arg-type]
            repository=InMemoryRepository(),
            notifier=TelegramNotifier.from_config(cfg),
            zeus_client=ZeusClient(cfg, urlopen_fn=recover_after_403),
        )

        real_sleep = asyncio.sleep

        async def _fast_sleep(_sec: float) -> None:
            await real_sleep(0)

        async def _run_recovery() -> None:
            with patch("src.workers.checkpoint_tracker.asyncio.sleep", side_effect=_fast_sleep):
                task = asyncio.create_task(worker._run_zeus_heartbeat_loop())
                await asyncio.wait_for(done_evt.wait(), timeout=2.0)
                for _ in range(50):
                    if worker.zeus_client is not None and worker.zeus_client.config.zeus_token == fresh_tok:
                        break
                    await real_sleep(0.01)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        asyncio.run(_run_recovery())
        self.assertGreaterEqual(hb_calls, 2)
        self.assertEqual(refresh_calls, 1)
        self.assertEqual(worker.zeus_client.config.zeus_token, fresh_tok)


if __name__ == "__main__":
    unittest.main()
