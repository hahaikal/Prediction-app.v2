"""Offline unit tests for 2-regime handicap split (`<= +0.50` vs `>= +0.75`) and
Pre-Match line-shift counterfactual (`L_ref` vs `pre_10m_main_line`) helpers."""

from __future__ import annotations

import math
import unittest

import src.analysis as analysis_pkg
from src.analysis.live_analysis import evaluate_live_bets, evaluate_live_bets_by_handicap_regime
from src.analysis.prematch_drop import (
    HANDICAP_REGIME_GE_PLUS075,
    HANDICAP_REGIME_LE_PLUS050,
    classify_picked_handicap_regime,
    classify_picked_handicap_sub_bucket,
    evaluate_line_shift_execution_counterfactual,
    split_bets_by_handicap_regime,
)


class TestRegimeClassificationAndBounds(unittest.TestCase):
    def test_package_exports_present(self) -> None:
        for name in (
            "HANDICAP_REGIME_BOUNDARY_GE",
            "HANDICAP_REGIME_BOUNDARY_LE",
            "HANDICAP_REGIME_GE_PLUS075",
            "HANDICAP_REGIME_LE_PLUS050",
            "classify_picked_handicap_regime",
            "classify_picked_handicap_sub_bucket",
            "evaluate_line_shift_execution_counterfactual",
            "evaluate_live_bets_by_handicap_regime",
            "split_bets_by_handicap_regime",
        ):
            self.assertTrue(hasattr(analysis_pkg, name), f"Missing export {name}")

    def test_regime_boundaries_and_ieee754_fuzz(self) -> None:
        self.assertEqual(classify_picked_handicap_regime(-1.50), HANDICAP_REGIME_LE_PLUS050)
        self.assertEqual(classify_picked_handicap_regime(0.00), HANDICAP_REGIME_LE_PLUS050)
        self.assertEqual(classify_picked_handicap_regime(0.50), HANDICAP_REGIME_LE_PLUS050)
        self.assertEqual(classify_picked_handicap_regime(0.50 + 1e-12), HANDICAP_REGIME_LE_PLUS050)

        self.assertEqual(classify_picked_handicap_regime(0.75 - 1e-12), HANDICAP_REGIME_GE_PLUS075)
        self.assertEqual(classify_picked_handicap_regime(0.75), HANDICAP_REGIME_GE_PLUS075)
        self.assertEqual(classify_picked_handicap_regime(1.00), HANDICAP_REGIME_GE_PLUS075)
        self.assertEqual(classify_picked_handicap_regime(2.25), HANDICAP_REGIME_GE_PLUS075)

        self.assertEqual(classify_picked_handicap_sub_bucket(0.50), HANDICAP_REGIME_LE_PLUS050)
        self.assertEqual(classify_picked_handicap_sub_bucket(0.75), "eq_plus_075")
        self.assertEqual(classify_picked_handicap_sub_bucket(1.00), "ge_plus_100")
        self.assertEqual(classify_picked_handicap_sub_bucket(1.25), "ge_plus_100")

    def test_invalid_picked_line_rejected(self) -> None:
        for bad in (None, True, False, math.nan, math.inf, -math.inf):
            with self.assertRaises(ValueError):
                classify_picked_handicap_regime(bad)  # type: ignore[arg-type]


class TestPrematchRegimeSplitAndLineShift(unittest.TestCase):
    def test_split_empty_and_all_push_safe(self) -> None:
        empty_res = split_bets_by_handicap_regime([])
        self.assertEqual(empty_res["all"]["n_total"], 0)
        self.assertIsNone(empty_res["all"]["effective_win_rate_pct"])
        self.assertIsNone(empty_res["z_test_le050_vs_ge075"])
        self.assertTrue(empty_res["mece_invariant_ok"])

        push_only = [
            {"side": "away", "line": -1.00, "outcome": "push", "pnl": 0.0, "odds": 1.85, "prob_novig": 0.5}
        ]
        res = split_bets_by_handicap_regime(push_only)
        self.assertEqual(res["all"]["n_total"], 1)
        self.assertEqual(res["all"]["n_non_push"], 0)
        self.assertEqual(res[HANDICAP_REGIME_GE_PLUS075]["push"], 1)
        self.assertIsNone(res[HANDICAP_REGIME_GE_PLUS075]["effective_win_rate_pct"])
        self.assertTrue(res["mece_invariant_ok"])

    def test_split_mece_and_perspective_flip(self) -> None:
        bets = [
            # Away on L_home = -0.50 => picked_line = +0.50 => le_plus_050
            {"side": "away", "line": -0.50, "outcome": "win", "pnl": 0.80, "odds": 1.80, "prob_novig": 0.55},
            # Home on L_home = -0.75 => picked_line = -0.75 => le_plus_050
            {"side": "home", "line": -0.75, "outcome": "half_win", "pnl": 0.45, "odds": 1.90, "prob_novig": 0.52},
            # Away on L_home = -0.75 => picked_line = +0.75 => eq_plus_075
            {"side": "away", "line": -0.75, "outcome": "lose", "pnl": -1.0, "odds": 1.85, "prob_novig": 0.51},
            # Away on L_home = -1.25 => picked_line = +1.25 => ge_plus_100
            {"side": "away", "line": -1.25, "outcome": "lose", "pnl": -1.0, "odds": 1.78, "prob_novig": 0.54},
        ]
        res = split_bets_by_handicap_regime(bets)
        self.assertTrue(res["mece_invariant_ok"])
        self.assertEqual(res["all"]["n_total"], 4)
        self.assertEqual(res[HANDICAP_REGIME_LE_PLUS050]["n_total"], 2)
        self.assertEqual(res[HANDICAP_REGIME_GE_PLUS075]["n_total"], 2)
        self.assertEqual(res["sub_buckets"]["eq_plus_075"]["n_total"], 1)
        self.assertEqual(res["sub_buckets"]["ge_plus_100"]["n_total"], 1)
        self.assertAlmostEqual(res[HANDICAP_REGIME_LE_PLUS050]["effective_win_rate_pct"], 75.0)
        self.assertAlmostEqual(res[HANDICAP_REGIME_GE_PLUS075]["effective_win_rate_pct"], 0.0)
        self.assertIsNotNone(res["z_test_le050_vs_ge075"])

    def test_line_shift_counterfactual_toward_against_slippage_and_exclusions(self) -> None:
        records = [
            # 1) Exact user scenario: Home -0.75 -> -1.00 (toward_picked), FT 1-0: before=win, after=push
            {
                "const_id": 101,
                "is_comparable_3pt": True,
                "movement_group": "giving_drop",
                "dropped_side": "home",
                "ref_handicap_line": -0.75,
                "pre_10m_main_line": -1.00,
                "odds_home_10m": 1.65,
                "odds_away_10m": 2.20,
                "prob_home_novig_10m": 0.57,
                "prob_away_novig_10m": 0.43,
                "final_score_home": 1,
                "final_score_away": 0,
                "pre_10m_window": [
                    {
                        "handicap_line": -1.00,
                        "odds_home": 1.90,
                        "odds_away": 1.90,
                        "prob_home_novig": 0.50,
                        "is_main_balanced": True,
                    }
                ],
            },
            # 2) Away receiving shift: L_ref = -0.50 (+0.50 for away) -> L_10m = -0.75 (+0.75 for away, against_picked)
            # FT 1-0: before=lose (-1.0), after=half_lose (-0.5)
            {
                "const_id": 102,
                "is_comparable_3pt": True,
                "movement_group": "receiving_drop",
                "dropped_side": "away",
                "ref_handicap_line": -0.50,
                "pre_10m_main_line": -0.75,
                "odds_home_10m": 2.25,
                "odds_away_10m": 1.62,
                "prob_home_novig_10m": 0.42,
                "prob_away_novig_10m": 0.58,
                "final_score_home": 1,
                "final_score_away": 0,
                "pre_10m_window": [
                    {
                        "handicap_line": -0.75,
                        "odds_home": 1.88,
                        "odds_away": 1.92,
                        "prob_home_novig": 0.505,
                        "is_main_balanced": True,
                    }
                ],
            },
            # 3) Non-shifted => must be ignored
            {
                "const_id": 103,
                "is_comparable_3pt": True,
                "movement_group": "giving_drop",
                "dropped_side": "home",
                "ref_handicap_line": -0.50,
                "pre_10m_main_line": -0.50,
                "odds_home_10m": 1.90,
                "odds_away_10m": 1.90,
                "prob_home_novig_10m": 0.50,
                "prob_away_novig_10m": 0.50,
                "final_score_home": 2,
                "final_score_away": 0,
                "pre_10m_window": [{"handicap_line": -0.50, "odds_home": 1.90, "odds_away": 1.90, "is_main_balanced": True}],
            },
            # 4) Shifted but missing matching 10m row => counted in skipped_missing_10m_row
            {
                "const_id": 104,
                "is_comparable_3pt": True,
                "movement_group": "giving_drop",
                "dropped_side": "home",
                "ref_handicap_line": -0.50,
                "pre_10m_main_line": -0.75,
                "odds_home_10m": 1.70,
                "odds_away_10m": 2.10,
                "final_score_home": 1,
                "final_score_away": 0,
                "pre_10m_window": [],
            },
        ]

        cf0 = evaluate_line_shift_execution_counterfactual(records)
        self.assertEqual(cf0["skipped_missing_10m_row"], 1)
        ov = cf0["overall"]
        self.assertEqual(ov["n_shifted_bets"], 2)
        # Before: +0.325 (half_win on -0.75 at FT 1-0 @1.65) + (-1.0) (lose) = -0.675
        self.assertAlmostEqual(ov["before_shift_ref_line"]["flat_stake_profit_units"], -0.675, places=4)
        # After: 0.0 (push on -1.00) + (-0.5) (half_lose on +0.75) = -0.50
        self.assertAlmostEqual(ov["after_shift_pre10m_main_line"]["flat_stake_profit_units"], -0.50, places=4)

        tw = cf0["by_shift_direction"]["toward_picked"]
        ag = cf0["by_shift_direction"]["against_picked"]
        self.assertEqual(tw["n_shifted_bets"], 1)
        self.assertAlmostEqual(tw["before_shift_ref_line"]["flat_stake_profit_units"], 0.325, places=4)
        self.assertAlmostEqual(tw["after_shift_pre10m_main_line"]["flat_stake_profit_units"], 0.0, places=4)
        self.assertEqual(ag["n_shifted_bets"], 1)
        self.assertAlmostEqual(ag["before_shift_ref_line"]["flat_stake_profit_units"], -1.0, places=4)
        self.assertAlmostEqual(ag["after_shift_pre10m_main_line"]["flat_stake_profit_units"], -0.5, places=4)

        cf_slip = evaluate_line_shift_execution_counterfactual(records, slippage_odds=0.05)
        self.assertAlmostEqual(
            cf_slip["by_shift_direction"]["toward_picked"]["before_shift_ref_line"]["flat_stake_profit_units"],
            0.30,
            places=4,
        )

        with self.assertRaises(ValueError):
            evaluate_line_shift_execution_counterfactual(records, slippage_odds=-0.01)


class TestLiveRegimeEvaluation(unittest.TestCase):
    def test_live_regime_parity_and_mece(self) -> None:
        live_bets = [
            {
                "const_id": 1,
                "kickoff_date_wib": "2026-12-06",
                "league_name": "League A",
                "side": "home",
                "line": -0.25,
                "odds": 1.85,
                "prob_novig": 0.54,
                "outcome": "win",
                "pnl": 0.85,
            },
            {
                "const_id": 2,
                "kickoff_date_wib": "2026-12-06",
                "league_name": "League B",
                "side": "away",
                "line": -0.75,  # picked_line = +0.75 => eq_plus_075
                "odds": 1.90,
                "prob_novig": 0.51,
                "outcome": "half_win",
                "pnl": 0.45,
            },
            {
                "const_id": 3,
                "kickoff_date_wib": "2026-12-07",
                "league_name": "League C",
                "side": "away",
                "line": -1.00,  # picked_line = +1.00 => ge_plus_100
                "odds": 1.80,
                "prob_novig": 0.53,
                "outcome": "lose",
                "pnl": -1.00,
            },
        ]
        res = evaluate_live_bets_by_handicap_regime(live_bets, include_concentration=True)
        direct_all = evaluate_live_bets(live_bets, include_concentration=True)
        self.assertEqual(res["all"], direct_all)
        self.assertTrue(res["mece_invariant_ok"])
        self.assertEqual(res["le_plus_050"]["n_total"], 1)
        self.assertEqual(res["ge_plus_075"]["n_total"], 2)
        self.assertEqual(res["sub_buckets"]["eq_plus_075"]["n_total"], 1)
        self.assertEqual(res["sub_buckets"]["ge_plus_100"]["n_total"], 1)
        self.assertIsNotNone(res["z_test_le050_vs_ge075"])

        empty = evaluate_live_bets_by_handicap_regime([])
        self.assertTrue(empty["mece_invariant_ok"])
        self.assertEqual(empty["all"]["n_total"], 0)
        self.assertIsNone(empty["z_test_le050_vs_ge075"])


if __name__ == "__main__":
    unittest.main()
