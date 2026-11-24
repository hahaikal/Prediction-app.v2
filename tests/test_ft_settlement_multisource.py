"""Unit tests for Multi-Source Official 90-Minute FT Score Resolver and Backfill Utility."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from src.config import AppConfig
from src.db.repository import InMemoryRepository
from src.workers.backfill_ft_scores import run_ft_backfill
from src.workers.ft_settlement_worker import (
    FTScoreResolution,
    FTSettlementWorker,
    MultiSourceFTResolver,
    compute_team_similarity,
    normalize_team_name,
    parse_1xbet_regular_time_score,
)


class _StubMultiSourceResolver(MultiSourceFTResolver):
    """Offline deterministic resolver stub for unit testing settlement & backfill flows."""

    def __init__(self, config: AppConfig, mapping: Dict[int, FTScoreResolution]) -> None:
        super().__init__(config=config)
        self._mapping = mapping

    def prewarm_1xbet_results(self, matches: List[Dict[str, Any]]) -> int:
        return len(matches)

    def resolve_match(
        self,
        match: Dict[str, Any],
        now: Optional[datetime] = None,
    ) -> Optional[FTScoreResolution]:
        _ = now
        return self._mapping.get(int(match["const_id"]))


class TestFTSettlementMultiSource(unittest.TestCase):
    def setUp(self) -> None:
        self.config = AppConfig()

    def test_parse_1xbet_regular_time_score_valid_and_edge_cases(self) -> None:
        """Verify 90-minute extraction for standard FT, Extra Time, Penalties, and invalid/abandoned cases."""
        # Standard 2-half finished match
        self.assertEqual(parse_1xbet_regular_time_score("2:3 (1:2,1:1)"), (2, 3, False))
        self.assertEqual(parse_1xbet_regular_time_score("0:0 (0:0,0:0)"), (0, 0, False))

        # Extra time (3 periods): must return 1st + 2nd half 90-minute regular score
        self.assertEqual(parse_1xbet_regular_time_score("4:2 (0:1,2:1,2:0)"), (2, 2, True))

        # Extra time + penalties (4 periods): must return 1st + 2nd half 90-minute regular score
        self.assertEqual(parse_1xbet_regular_time_score("1:2 (0:0,1:1,0:0,0:1)"), (1, 1, True))
        self.assertEqual(parse_1xbet_regular_time_score("2:0 (1:0,0:0,0:0,1:0)"), (1, 0, True))

        # Reject 1st-half-only / incomplete score
        self.assertIsNone(parse_1xbet_regular_time_score("1:0 (1:0)"))
        self.assertIsNone(parse_1xbet_regular_time_score("1:0"))

        # Reject cancelled / abandoned / postponed / awarded / technical matches
        self.assertIsNone(parse_1xbet_regular_time_score("3:0 (3:0,0:0)", dop_info="Technical win"))
        self.assertIsNone(parse_1xbet_regular_time_score("1:1 (1:0,0:1)", dop_info="Match abandoned"))
        self.assertIsNone(parse_1xbet_regular_time_score("0:0 (0:0,0:0)", dop_info="Postponed"))

        # Reject headline/period sum contradiction on 2-half matches
        self.assertIsNone(parse_1xbet_regular_time_score("3:1 (1:0,1:1)"))

    def test_team_normalization_and_similarity_guardrails(self) -> None:
        """Verify accent folding, Roman numeral reserves, category guardrails, and slash rejection."""
        self.assertEqual(normalize_team_name("Ñublense"), "nublense")
        self.assertEqual(normalize_team_name("BK Häcken"), "hacken")
        self.assertEqual(normalize_team_name("Shirak II"), "shirak 2")
        self.assertEqual(normalize_team_name("Internacional (Women)"), "internacional women")

        # Valid abbreviated / reserve / youth matches (including European B / C / Promesas suffixes)
        self.assertGreaterEqual(compute_team_similarity("Hellas Verona U20", "Verona U20"), 90.0)
        self.assertGreaterEqual(compute_team_similarity("Cagliari Calcio U20", "Cagliari U20"), 90.0)
        self.assertGreaterEqual(compute_team_similarity("Shirak II", "Shirak Gyumri 2"), 90.0)
        self.assertGreaterEqual(compute_team_similarity("Leganes II", "Leganes B"), 95.0)
        self.assertGreaterEqual(compute_team_similarity("Granada II", "Granada CF B"), 95.0)
        self.assertGreaterEqual(compute_team_similarity("Sevilla III", "Sevilla FC C"), 95.0)
        self.assertGreaterEqual(compute_team_similarity("Real Valladolid II", "Valladolid Promesas"), 90.0)
        self.assertGreaterEqual(compute_team_similarity("Stade de Mbour", "Mbour"), 90.0)

        # Category mismatch must be rejected (0.0)
        self.assertEqual(compute_team_similarity("Inter Miami", "Inter Miami II"), 0.0)
        self.assertEqual(compute_team_similarity("Leganes", "Leganes B"), 0.0)
        self.assertEqual(compute_team_similarity("Arsenal", "Arsenal (Women)"), 0.0)
        self.assertEqual(compute_team_similarity("Verona", "Verona U20"), 0.0)

        # Multi-team combo slash must be rejected (0.0)
        self.assertEqual(
            compute_team_similarity("Okinawa SV", "Grulla Morioka/Veertien Mie/Okinawa SV"),
            0.0,
        )

        # Generic short prefix ("Al") must NOT trigger spurious 100% match
        self.assertLess(compute_team_similarity("Al Nejmeh", "Al Ahli"), 75.0)

    def test_ft_settlement_worker_with_multisource_resolver_and_tracking_state(self) -> None:
        """Verify FTSettlementWorker writes score_source='external_api' & provenance in tracking_state."""
        repo = InMemoryRepository()
        ko = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
        repo.upsert_match(
            {
                "const_id": 1001,
                "live_game_id": 773325831,
                "league_id": 12345,
                "league_name": "Portugal. Cup",
                "home_team": "UD Leiria",
                "away_team": "Leca",
                "kickoff_ts": ko.isoformat(),
                "status": "awaiting_ft",
                "tracking_state": {"last_score_home": 0, "last_score_away": 1, "completed": ["LIVE_M50"]},
            }
        )
        repo.upsert_match(
            {
                "const_id": 1002,
                "live_game_id": 773999999,
                "league_id": 99999,
                "league_name": "Micro League",
                "home_team": "Team Alpha",
                "away_team": "Team Beta",
                "kickoff_ts": ko.isoformat(),
                "status": "awaiting_ft",
                "tracking_state": {"last_score_home": 1, "last_score_away": 0},
            }
        )

        resolver = _StubMultiSourceResolver(
            self.config,
            {
                1001: FTScoreResolution(
                    score_home=2,
                    score_away=2,
                    ft_provider="1xbet_results",
                    match_method="exact_live_id",
                    similarity=100.0,
                    raw_score="4:2 (0:1,2:1,2:0)",
                    went_to_extra_time_or_pens=True,
                )
            },
        )
        worker = FTSettlementWorker(config=self.config, repository=repo, resolver=resolver)
        settled = worker.settle_awaiting_matches(now=ko + timedelta(minutes=150))
        self.assertEqual(settled, 2)

        m1 = repo.get_match(1001)
        self.assertIsNotNone(m1)
        assert m1 is not None
        self.assertEqual(m1["score_source"], "external_api")
        self.assertEqual((m1["final_score_home"], m1["final_score_away"]), (2, 2))
        self.assertEqual(m1["tracking_state"]["ft_provider"], "1xbet_results")
        self.assertEqual(m1["tracking_state"]["ft_raw_score"], "4:2 (0:1,2:1,2:0)")
        self.assertTrue(m1["tracking_state"]["went_to_extra_time_or_pens"])
        self.assertEqual(m1["tracking_state"]["m50_score_before_ft"], "0-1")
        self.assertEqual(m1["tracking_state"]["completed"], ["LIVE_M50"])

        m2 = repo.get_match(1002)
        assert m2 is not None
        self.assertEqual(m2["score_source"], "1xbet_fallback")
        self.assertEqual((m2["final_score_home"], m2["final_score_away"]), (1, 0))
        self.assertEqual(m2["tracking_state"]["ft_provider"], "1xbet_fallback")

    def test_backfill_upgrades_fallback_and_overdue_awaiting_ft(self) -> None:
        """Verify run_ft_backfill upgrades both 1xbet_fallback and overdue awaiting_ft matches."""
        repo = InMemoryRepository()
        ko = datetime(2026, 11, 22, 10, 0, tzinfo=timezone.utc)
        now = ko + timedelta(minutes=200)

        # Match 1: finished 1xbet_fallback (M50 score 0-0 -> FT 2-1)
        repo.upsert_match(
            {
                "const_id": 2001,
                "league_id": 1410375,
                "league_name": "Mexico. Division 4",
                "home_team": "Leyendas",
                "away_team": "Cefor Promotora",
                "kickoff_ts": ko.isoformat(),
                "status": "finished",
                "final_score_home": 0,
                "final_score_away": 0,
                "score_source": "1xbet_fallback",
                "tracking_state": {"last_score_home": 0, "last_score_away": 0},
            }
        )
        # Match 2: overdue awaiting_ft (M50 score 1-0 -> FT 3-0)
        repo.upsert_match(
            {
                "const_id": 2002,
                "league_id": 93879,
                "league_name": "Italy. Primavera",
                "home_team": "Hellas Verona U20",
                "away_team": "Cagliari Calcio U20",
                "kickoff_ts": ko.isoformat(),
                "status": "awaiting_ft",
                "tracking_state": {"last_score_home": 1, "last_score_away": 0},
            }
        )
        # Match 3: already external_api (untouched)
        repo.upsert_match(
            {
                "const_id": 2003,
                "league_id": 1,
                "league_name": "Premier League",
                "home_team": "Arsenal",
                "away_team": "Chelsea",
                "kickoff_ts": ko.isoformat(),
                "status": "finished",
                "final_score_home": 2,
                "final_score_away": 1,
                "score_source": "external_api",
                "tracking_state": {},
            }
        )

        resolver = _StubMultiSourceResolver(
            self.config,
            {
                2001: FTScoreResolution(
                    score_home=2,
                    score_away=1,
                    ft_provider="1xbet_results",
                    match_method="exact_live_id",
                    raw_score="2:1 (0:0,2:1)",
                ),
                2002: FTScoreResolution(
                    score_home=3,
                    score_away=0,
                    ft_provider="flashscore",
                    match_method="fuzzy_team_match",
                ),
            },
        )

        # First verify dry_run does not mutate DB
        dry_summary = run_ft_backfill(
            config=self.config, repository=repo, resolver=resolver, dry_run=True, now=now
        )
        self.assertEqual(dry_summary["results"]["upgraded_total"], 2)
        self.assertEqual(repo.get_match(2001)["score_source"], "1xbet_fallback")
        self.assertEqual(repo.get_match(2002)["status"], "awaiting_ft")

        # Now run real backfill
        summary = run_ft_backfill(
            config=self.config, repository=repo, resolver=resolver, dry_run=False, now=now
        )
        self.assertEqual(summary["results"]["upgraded_total"], 2)
        self.assertEqual(summary["results"]["score_changed_count"], 2)
        self.assertEqual(summary["database_metrics_after"]["score_source_counts"]["external_api"], 3)

        m1 = repo.get_match(2001)
        assert m1 is not None
        self.assertEqual(m1["score_source"], "external_api")
        self.assertEqual((m1["final_score_home"], m1["final_score_away"]), (2, 1))
        self.assertEqual(m1["tracking_state"]["m50_score_before_backfill"], "0-0")
        self.assertEqual(m1["tracking_state"]["ft_provider"], "1xbet_results")

        m2 = repo.get_match(2002)
        assert m2 is not None
        self.assertEqual(m2["status"], "finished")
        self.assertEqual(m2["score_source"], "external_api")
        self.assertEqual((m2["final_score_home"], m2["final_score_away"]), (3, 0))
        self.assertEqual(m2["tracking_state"]["ft_provider"], "flashscore")


if __name__ == "__main__":
    unittest.main()
