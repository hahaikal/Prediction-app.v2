"""
Offline unit & integration test suite for Full-Week 7/7-day WIB (`N = 2,059`),
Fine-Grained Drops (`0.02`/`0.03`/`pct`/`novig` + `0.01` grid), Drop-vs-Rise
Symmetry & Algebraic Decomposition (`compute_drop_vs_rise`), 5-Tier QA Strategy
Classification (25 Master v3 + 23 downgraded v2 strategies), and all Mandatory
QA Guardrails (`03_validasi_qa.md` §9.6 Mandates 1–8).

Zero Supabase queries: all integration assertions execute strictly offline
against `pipeline_state/dataset_prematch_fullweek.json` and verify exact parity
(0 discrepancies) with `pipeline_state/quant_fullweek_results.json`.
"""

from __future__ import annotations

import contextlib
import io
import json
import math
import unittest
from pathlib import Path
from typing import Any, Dict, List

import src.analysis as analysis_pkg
from src.analysis.prematch_drop import (
    ASYMMETRY_DIFF_BINS,
    ASYMMETRY_RATIO_BINS,
    BALANCED_MARKET_EFFICIENCY_WARNING,
    DATA_SNOOPING_WARNING_BADGE,
    DAY_TYPE_NORMAL_DAY,
    DAY_TYPE_WEEKEND,
    DROP_RISE_EPSILON_GRID,
    DROP_RISE_PATTERNS,
    EQUAL_SYM_LOW_EDGE_WARNING,
    FINE_DELTA_ODDS_BINS_002,
    FINE_DELTA_ODDS_BINS_003,
    FINE_NOVIG_PP_BINS,
    FINE_PCT_DROP_BINS,
    ISO_MARGIN_DENOM_MIN,
    LATE_LINEUP_SUBTYPES,
    MIN_OOS_VALIDATION_SAMPLE,
    NORMAL_DAY_GIVING_AWAY_WARNING,
    OPP_RISE_BINS,
    SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
    SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
    SIGNAL_CLASS_EXPLORATORY_GRID,
    SIGNAL_CLASS_STRUCTURAL,
    SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED,
    V2_COLLAPSED_OOS_V3_IDS,
    VALID_SIGNAL_CLASSES,
    analyze_drop_vs_rise_symmetry,
    analyze_fine_grained_drops,
    analyze_prematch_trajectories,
    build_prematch_match_record,
    build_trajectory_match_record,
    classify_drop_rise_pattern,
    compare_day_types_trajectories,
    compute_drop_vs_rise,
    evaluate_calendar_coverage_guardrail,
    evaluate_equal_sym_guardrail,
    evaluate_league_concentration_guardrail,
    evaluate_market_efficiency_guardrail,
    evaluate_normal_day_giving_away_guardrail,
    evaluate_overfit_risk_guardrail,
    format_fine_and_symmetry_report,
    load_trajectory_dataset_from_json,
    main as cli_main,
)


class TestDropVsRiseAlgebraAndEdgeCases(unittest.TestCase):
    """Exhaustive unit tests for `compute_drop_vs_rise()` algebraic identities & 12+ edge cases."""

    def test_exact_algebraic_and_differential_identities(self) -> None:
        """Verify asymmetry_diff == harmonic + margin_driven and -O_{u,1}*O_{u,1}^{iso}*dm."""
        test_vectors = [
            # (od0, od1, ou0, ou1, mg)
            (1.90, 1.80, 1.85, 1.96, "giving_drop"),
            (1.79, 1.71, 1.83, 1.92, "receiving_drop"),
            (2.20, 2.00, 1.65, 1.78, "receiving_drop"),
            (1.55, 1.45, 2.40, 2.68, "giving_drop"),
            (1.95, 1.80, 1.88, 1.93, "receiving_drop"),
        ]
        for od0, od1, ou0, ou1, mg in test_vectors:
            with self.subTest(vec=(od0, od1, ou0, ou1)):
                res = compute_drop_vs_rise(od0, od1, ou0, ou1, movement_group=mg)
                self.assertTrue(res["is_eligible_single_side_drop"])
                # Identity 1: asymmetry_diff == delta_opp_rise - delta_drop
                self.assertAlmostEqual(
                    res["asymmetry_diff"],
                    res["delta_opp_rise"] - res["delta_drop"],
                    places=4,
                )
                # Identity 2: asymmetry_diff == harmonic + margin_driven
                self.assertAlmostEqual(
                    res["asymmetry_diff"],
                    res["harmonic_asymmetry_diff"] + res["margin_driven_asymmetry_diff"],
                    places=3,
                )
                # Identity 3 (exact differential form): margin_driven == -O_{u,1} * O_{u,1}^{iso} * dm
                m0 = (1.0 / od0) + (1.0 / ou0) - 1.0
                m1 = (1.0 / od1) + (1.0 / ou1) - 1.0
                ou1_iso = 1.0 / ((1.0 / od0) + (1.0 / ou0) - (1.0 / od1))
                expected_mdrv = -ou1 * ou1_iso * (m1 - m0)
                self.assertAlmostEqual(res["margin_driven_asymmetry_diff"], expected_mdrv, places=3)

    def test_exact_symmetry_and_ieee754_boundary_001_guards(self) -> None:
        """Verify 0.00 exact symmetry and IEEE-754 boundary 0.09 - 0.08 == 0.01 -> equal_sym."""
        # Exact 0.00 symmetry
        sym0 = compute_drop_vs_rise(1.90, 1.85, 1.85, 1.90, movement_group="giving_drop")
        self.assertTrue(sym0["is_eligible_single_side_drop"])
        self.assertEqual(sym0["asymmetry_diff"], 0.0)
        self.assertEqual(sym0["asymmetry_ratio"], 1.0)
        self.assertEqual(sym0["drop_rise_pattern"], "equal_sym")
        self.assertEqual(sym0["drop_rise_pattern_eps005"], "equal_sym")
        self.assertEqual(sym0["drop_rise_pattern_eps010"], "equal_sym")
        self.assertEqual(sym0["drop_rise_pattern_eps020"], "equal_sym")

        # IEEE-754 trap: 0.09 - 0.08 == 0.010000000000000009 -> MUST classify to equal_sym at eps=0.010
        b_pos = compute_drop_vs_rise(1.79, 1.71, 1.83, 1.92, movement_group="receiving_drop")
        self.assertEqual(b_pos["delta_drop"], 0.08)
        self.assertEqual(b_pos["delta_opp_rise"], 0.09)
        self.assertEqual(b_pos["asymmetry_diff"], 0.01)
        self.assertEqual(b_pos["drop_rise_pattern"], "equal_sym")
        self.assertEqual(b_pos["drop_rise_pattern_eps010"], "equal_sym")
        self.assertEqual(b_pos["drop_rise_pattern_eps005"], "rise_gt_drop")
        self.assertEqual(b_pos["drop_rise_pattern_eps020"], "equal_sym")

        # Symmetric negative IEEE-754 boundary: 0.08 - 0.09 == -0.010000000000000009 -> equal_sym
        b_neg = compute_drop_vs_rise(1.92, 1.83, 1.71, 1.79, movement_group="giving_drop")
        self.assertEqual(b_neg["asymmetry_diff"], -0.01)
        self.assertEqual(b_neg["drop_rise_pattern"], "equal_sym")
        self.assertEqual(b_neg["drop_rise_pattern_eps005"], "drop_gt_rise")
        self.assertEqual(b_neg["drop_rise_pattern_eps020"], "equal_sym")

        # Just beyond boundary (+0.0101 / -0.0101)
        self.assertEqual(classify_drop_rise_pattern(0.0101, eps=0.01), "rise_gt_drop")
        self.assertEqual(classify_drop_rise_pattern(-0.0101, eps=0.01), "drop_gt_rise")
        self.assertEqual(classify_drop_rise_pattern(0.01, eps=0.01), "equal_sym")
        self.assertEqual(classify_drop_rise_pattern(-0.01, eps=0.01), "equal_sym")

    def test_frozen_opponent_zero_drop_and_strict_isolations(self) -> None:
        """Verify delta_opp_rise==0, delta_drop<=0, both_drop, dnb_*, unchanged, both_rose isolation."""
        # Opponent frozen (delta_opp_rise == 0.0)
        frozen = compute_drop_vs_rise(1.90, 1.80, 1.85, 1.85, movement_group="giving_drop")
        self.assertTrue(frozen["is_eligible_single_side_drop"])
        self.assertEqual(frozen["delta_drop"], 0.10)
        self.assertEqual(frozen["delta_opp_rise"], 0.0)
        self.assertEqual(frozen["asymmetry_diff"], -0.10)
        self.assertEqual(frozen["asymmetry_ratio"], 0.0)
        self.assertEqual(frozen["drop_rise_pattern"], "drop_gt_rise")
        self.assertGreater(frozen["margin_delta_pp"], 0.0)

        # delta_drop == 0 (no ZeroDivisionError on asymmetry_ratio)
        zero_drop = compute_drop_vs_rise(1.90, 1.90, 1.85, 1.90, movement_group="giving_drop")
        self.assertFalse(zero_drop["is_eligible_single_side_drop"])
        self.assertIsNone(zero_drop["asymmetry_ratio"])
        self.assertIsNone(zero_drop["drop_rise_pattern"])

        # delta_drop < 0 (side rose)
        neg_drop = compute_drop_vs_rise(1.80, 1.90, 1.90, 1.95, movement_group="giving_drop")
        self.assertFalse(neg_drop["is_eligible_single_side_drop"])

        # Strict isolation of both_drop (both labeled and unlabeled!)
        both_labeled = compute_drop_vs_rise(1.90, 1.80, 1.90, 1.85, movement_group="both_drop_novig_up")
        self.assertFalse(both_labeled["is_eligible_single_side_drop"])
        self.assertIsNone(both_labeled["drop_rise_pattern"])

        both_unlabeled = compute_drop_vs_rise(1.90, 1.80, 1.90, 1.85, movement_group="giving_drop")
        self.assertFalse(both_unlabeled["is_eligible_single_side_drop"])
        self.assertIsNone(both_unlabeled["drop_rise_pattern"])

        # Strict isolation of dnb_*, unchanged, both_rose, non-comparable
        for non_elig_mg in ("dnb_home_drop", "dnb_away_drop", "unchanged", "both_rose", "no_3pt_overlap_line_shift"):
            r = compute_drop_vs_rise(1.90, 1.80, 1.85, 1.95, movement_group=non_elig_mg)
            self.assertFalse(r["is_eligible_single_side_drop"], f"{non_elig_mg} must be isolated")
            self.assertIsNone(r["drop_rise_pattern"])
            self.assertIsNotNone(r["margin_delta_pp"])  # Margin still tracked cleanly when odds valid

    def test_iso_margin_singularity_pole_guard_and_invalid_inputs(self) -> None:
        """
        Verify iso-margin pole guard (`denom_iso <= 1e-12 -> None`) on extreme odds
        `1.05 -> 1.01` vs `50.00 -> 60.00` (where denom_iso = -0.017718 <= 0).
        """
        pole = compute_drop_vs_rise(1.05, 1.01, 50.00, 60.00, movement_group="giving_drop")
        self.assertTrue(pole["is_eligible_single_side_drop"])
        self.assertEqual(pole["delta_drop"], 0.04)
        self.assertEqual(pole["delta_opp_rise"], 10.0)
        self.assertEqual(pole["asymmetry_diff"], 9.96)
        self.assertEqual(pole["asymmetry_ratio"], 250.0)
        self.assertEqual(pole["drop_rise_pattern"], "rise_gt_drop")
        # Iso-margin pole MUST safely return None (never negative odds or ZeroDivisionError)
        self.assertIsNone(pole["expected_opp_rise_iso_margin"])
        self.assertIsNone(pole["harmonic_asymmetry_diff"])
        self.assertIsNone(pole["margin_driven_asymmetry_diff"])

        # Non-singular extreme odds still compute finite decomposition
        ok_ext = compute_drop_vs_rise(1.05, 1.04, 50.00, 55.00, movement_group="giving_drop")
        self.assertTrue(ok_ext["is_eligible_single_side_drop"])
        self.assertIsNotNone(ok_ext["expected_opp_rise_iso_margin"])
        self.assertGreater(ok_ext["expected_opp_rise_iso_margin"], 0.0)
        self.assertAlmostEqual(
            ok_ext["asymmetry_diff"],
            ok_ext["harmonic_asymmetry_diff"] + ok_ext["margin_driven_asymmetry_diff"],
            places=3,
        )

        # Invalid odds / NaN / inf / None return clean ineligible dict
        for bad in (
            (None, 1.80, 1.85, 1.95),
            (0.0, 1.80, 1.85, 1.95),
            (-1.5, 1.80, 1.85, 1.95),
            (float("nan"), 1.80, 1.85, 1.95),
            (float("inf"), 1.80, 1.85, 1.95),
        ):
            r = compute_drop_vs_rise(*bad, movement_group="giving_drop")
            self.assertFalse(r["is_eligible_single_side_drop"])
            self.assertIsNone(r["drop_rise_pattern"])

        with self.assertRaises(ValueError):
            compute_drop_vs_rise(1.90, 1.80, 1.85, 1.95, eps=-0.01)
        with self.assertRaises(ValueError):
            classify_drop_rise_pattern(0.01, eps=-0.01)

    def test_builders_auto_enrich_drop_vs_rise_metrics(self) -> None:
        """Verify both 2-pt and 3-pt builders automatically attach `drop_vs_rise` & flat fields."""
        match = {
            "const_id": 99001,
            "home_team": "Alpha FC",
            "away_team": "Beta Utd",
            "league_name": "Unit League",
            "kickoff_ts": "2026-11-28T10:00:00Z",  # Sat 17:00 WIB -> weekend
            "status": "finished",
            "final_score_home": 2,
            "final_score_away": 0,
            "score_source": "external_api",
            "events_count": 500,
        }
        r5 = [{"handicap_line": -0.5, "odds_home": 1.95, "odds_away": 1.85, "is_main_balanced": True, "market_balance_label": "skewed", "market_source": "asian_hdp", "captured_at": "2026-11-28T05:00:00Z"}]
        r1 = [{"handicap_line": -0.5, "odds_home": 1.90, "odds_away": 1.90, "is_main_balanced": True, "market_balance_label": "skewed", "market_source": "asian_hdp", "captured_at": "2026-11-28T09:00:00Z"}]
        r10 = [{"handicap_line": -0.5, "odds_home": 1.82, "odds_away": 2.02, "is_main_balanced": True, "market_balance_label": "skewed", "market_source": "asian_hdp", "captured_at": "2026-11-28T09:50:00Z"}]

        rec_2pt = build_prematch_match_record(match, r5, r10)
        self.assertIn("drop_vs_rise", rec_2pt)
        self.assertTrue(rec_2pt["drop_vs_rise"]["cum"]["is_eligible_single_side_drop"])
        self.assertEqual(rec_2pt["drop_rise_pattern"], "rise_gt_drop")
        self.assertAlmostEqual(rec_2pt["asymmetry_diff"], 0.04, places=4)

        rec_3pt = build_trajectory_match_record(match, r5, r1, r10)
        self.assertEqual(set(rec_3pt["drop_vs_rise"].keys()), {"cum", "seg1", "seg2"})
        self.assertEqual(rec_3pt["drop_rise_pattern"], "rise_gt_drop")
        self.assertEqual(rec_3pt["drop_rise_pattern_seg1"], "equal_sym")
        self.assertEqual(rec_3pt["drop_rise_pattern_seg2"], "rise_gt_drop")
        self.assertEqual(rec_3pt["delta_opp_rise_seg2"], 0.12)


class TestV3GuardrailsAndEmptySafety(unittest.TestCase):
    """Verify all new QA §9.6 guardrails, 5-tier locks, exports, and N=0 safety."""

    def test_all_new_guardrails_and_five_tier_locks(self) -> None:
        """Verify Mandate 1, 4, 5 guardrails activate & hard-lock exactly as mandated."""
        # Mandat 1: BALANCED_MARKET_EFFICIENCY_WARNING must NOT recommend Fade OVR_S1/S2 blindly
        self.assertNotIn("evaluate Fade", BALANCED_MARKET_EFFICIENCY_WARNING)
        self.assertIn("-19.73%", BALANCED_MARKET_EFFICIENCY_WARNING)
        self.assertIn("+10.00%", BALANCED_MARKET_EFFICIENCY_WARNING)
        self.assertIn("DEPRECATED_FAILED_OOS", BALANCED_MARKET_EFFICIENCY_WARNING)
        self.assertEqual(
            evaluate_market_efficiency_guardrail("balanced->balanced", "follow_giving_drop"),
            BALANCED_MARKET_EFFICIENCY_WARNING,
        )
        self.assertEqual(
            evaluate_market_efficiency_guardrail(None, "follow_receiving_drop", pre_10m_balance_label="balanced"),
            BALANCED_MARKET_EFFICIENCY_WARNING,
        )

        # Mandat 4: EQUAL_SYM_LOW_EDGE_WARNING & evaluate_equal_sym_guardrail()
        self.assertIn("-10.03%", EQUAL_SYM_LOW_EDGE_WARNING)
        self.assertEqual(
            evaluate_equal_sym_guardrail("equal_sym", "FOLLOW"),
            EQUAL_SYM_LOW_EDGE_WARNING,
        )
        self.assertEqual(
            evaluate_equal_sym_guardrail(None, "FOLLOW", asymmetry_diff=0.01),
            EQUAL_SYM_LOW_EDGE_WARNING,
        )
        self.assertIsNone(evaluate_equal_sym_guardrail("rise_gt_drop", "FOLLOW"))
        self.assertIsNone(evaluate_equal_sym_guardrail("drop_gt_rise", "FOLLOW"))
        self.assertIsNone(evaluate_equal_sym_guardrail("equal_sym", "FADE"))
        self.assertIsNone(evaluate_equal_sym_guardrail(None, "FOLLOW"))

        # Mandat 4: Updated NORMAL_DAY_GIVING_AWAY_WARNING 7-day OOS confirmed stats
        self.assertIn("-21.98%", NORMAL_DAY_GIVING_AWAY_WARNING)
        self.assertIn("N=65", NORMAL_DAY_GIVING_AWAY_WARNING)
        self.assertIn("-41.51%", NORMAL_DAY_GIVING_AWAY_WARNING)
        self.assertIn("0.030-0.039", NORMAL_DAY_GIVING_AWAY_WARNING)
        self.assertEqual(
            evaluate_normal_day_giving_away_guardrail(DAY_TYPE_NORMAL_DAY, "giving_drop", "away", "FOLLOW"),
            NORMAL_DAY_GIVING_AWAY_WARNING,
        )

        # Mandat 5: SIGNAL_CLASS_EXPLORATORY_DATA_MINED permanent hard-lock
        self.assertIn(SIGNAL_CLASS_EXPLORATORY_DATA_MINED, VALID_SIGNAL_CLASSES)
        self.assertEqual(len(VALID_SIGNAL_CLASSES), 5)
        for n_ext in (100, MIN_OOS_VALIDATION_SAMPLE, 2059, 5000):
            for prosp in (False, True):
                g = evaluate_overfit_risk_guardrail(
                    SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
                    total_external_api_count=n_ext,
                    prospective_multiweek_oos_validated=prosp,
                )
                self.assertTrue(g["overfit_risk_warning"], f"Must stay hard-locked at N={n_ext}, prosp={prosp}")
                self.assertTrue(g["data_snooping_warning"], f"data_snooping_warning must stay True at N={n_ext}")
                self.assertEqual(g["data_snooping_warning_badge"], DATA_SNOOPING_WARNING_BADGE)
                self.assertFalse(g["prospective_multiweek_oos_validated"])

        # Other classes report data_snooping_warning=False
        self.assertFalse(evaluate_overfit_risk_guardrail(SIGNAL_CLASS_STRUCTURAL, 2059)["data_snooping_warning"])
        self.assertFalse(evaluate_overfit_risk_guardrail(SIGNAL_CLASS_EXPLORATORY_GRID, 2059)["data_snooping_warning"])

        # Mandat 5: evaluate_league_concentration_guardrail() unit behavior
        lc_empty = evaluate_league_concentration_guardrail([])
        self.assertFalse(lc_empty["league_concentration_warning"])
        self.assertIsNone(lc_empty["hhi"])

        # Synthetic high-HHI (single league -> HHI = 1.0 >= 0.10)
        syn_rec = {
            "const_id": 1,
            "league_name": "Dominant League",
            "is_comparable_3pt": True,
            "movement_group": "giving_drop",
            "ref_handicap_line": -0.5,
            "final_score_home": 2,
            "final_score_away": 0,
            "dropped_side": "home",
            "odds_home_5h": 1.95,
            "odds_away_5h": 1.85,
            "odds_home_10m": 1.85,
            "odds_away_10m": 1.95,
            "prob_home_novig_10m": 0.52,
            "prob_away_novig_10m": 0.48,
            "delta_odds_home": 0.10,
            "delta_odds_away": -0.10,
            "pct_drop_home": 5.13,
            "pct_drop_away": -5.41,
            "delta_novig_home_pp": 2.5,
            "delta_novig_away_pp": -2.5,
        }
        lc_high = evaluate_league_concentration_guardrail([syn_rec, dict(syn_rec, const_id=2)])
        self.assertTrue(lc_high["league_concentration_warning"])
        self.assertEqual(lc_high["hhi"], 1.0)
        self.assertEqual(lc_high["top2_profit_share_pct"], 100.0)

        # Spread evenly across 12 leagues -> HHI = 1/12 = 0.0833 < 0.10, top2 share = 2/12 = 16.67% < 75%
        spread_recs = [dict(syn_rec, const_id=i, league_name=f"League_{i:02d}") for i in range(12)]
        lc_spread = evaluate_league_concentration_guardrail(spread_recs)
        self.assertFalse(lc_spread["league_concentration_warning"])
        self.assertAlmostEqual(lc_spread["hhi"], 1.0 / 12.0, places=4)
        self.assertAlmostEqual(lc_spread["top2_profit_share_pct"], 16.67, places=2)

        # Package lazy re-exports verification
        for name in (
            "compute_drop_vs_rise",
            "classify_drop_rise_pattern",
            "analyze_fine_grained_drops",
            "analyze_drop_vs_rise_symmetry",
            "evaluate_equal_sym_guardrail",
            "evaluate_league_concentration_guardrail",
            "format_fine_and_symmetry_report",
            "EQUAL_SYM_LOW_EDGE_WARNING",
            "SIGNAL_CLASS_EXPLORATORY_DATA_MINED",
            "FINE_DELTA_ODDS_BINS_002",
            "FINE_DELTA_ODDS_BINS_003",
            "FINE_PCT_DROP_BINS",
            "FINE_NOVIG_PP_BINS",
            "OPP_RISE_BINS",
            "ASYMMETRY_DIFF_BINS",
            "ASYMMETRY_RATIO_BINS",
        ):
            self.assertTrue(hasattr(analysis_pkg, name), f"Missing lazy export {name}")

    def test_empty_dataset_n0_safety_for_fine_and_symmetry(self) -> None:
        """Verify N=0 & empty day-type subsets never raise ZeroDivisionError."""
        fine_0 = analyze_fine_grained_drops([], score_source="external_api")
        self.assertEqual(fine_0["n_comparable"], 0)
        self.assertTrue(fine_0["calendar_coverage_caveat"])
        self.assertEqual(len(fine_0["bins_by_scope"]["overall"]["cum"]["giving_drop"]["step_002"]), len(FINE_DELTA_ODDS_BINS_002))
        self.assertIsNone(
            fine_0["fine_grid_scan_001_resolution"]["overall"]["cum"]["giving_drop"]["follow"]["narrow_002_008"]["n_dec_ge_30"]["best_by_wilson_lcb"]
        )

        sym_0 = analyze_drop_vs_rise_symmetry([], score_source="external_api")
        self.assertEqual(sym_0["n_comparable"], 0)
        self.assertEqual(sym_0["equal_sym_low_edge_warning"], EQUAL_SYM_LOW_EDGE_WARNING)
        self.assertEqual(
            sym_0["three_patterns_comparison"]["overall"]["cum"]["all_single_drop"]["eps010"]["equal_sym"]["follow"]["n_total"],
            0,
        )
        mh_0 = sym_0["microstructure_confounder_controls"]["overall"]["cum"]["all_single_drop"]["mantel_haenszel_stratified_tests"]["rise_gt_drop_vs_equal_sym"]["ctrl_pre5h_balance_follow"]
        self.assertFalse(mh_0["valid"])

        txt_0 = format_fine_and_symmetry_report(fine_0, sym_0, source_label="EmptyTest")
        self.assertIn("EQUAL_SYM_LOW_EDGE_WARNING", txt_0)
        self.assertIn("No narrow 0.01 grid windows", txt_0)


class TestFullWeekOfflineIntegrationParity(unittest.TestCase):
    """
    100% offline integration parity tests against `pipeline_state/dataset_prematch_fullweek.json`
    and `pipeline_state/quant_fullweek_results.json` (`0` discrepancies).
    """

    @classmethod
    def setUpClass(cls) -> None:
        root = Path(__file__).resolve().parent.parent
        cls.dataset_path = root / "pipeline_state" / "dataset_prematch_fullweek.json"
        cls.quant_path = root / "pipeline_state" / "quant_fullweek_results.json"
        cls.records, cls.meta = load_trajectory_dataset_from_json(cls.dataset_path)
        cls.quant = json.loads(cls.quant_path.read_text(encoding="utf-8"))
        cls.comparison = compare_day_types_trajectories(
            cls.records,
            score_source="external_api",
            min_n_non_push=20,
            include_fine_and_symmetry=True,
        )

    def _assert_metric_dict_matches(
        self,
        actual: Dict[str, Any],
        expected: Dict[str, Any],
        label: str,
    ) -> None:
        for k in ("n_total", "win", "half_win", "push", "half_lose", "lose", "n_non_push"):
            self.assertEqual(actual[k], expected[k], f"{label}.{k} mismatch")
        for k in (
            "effective_wins",
            "effective_win_rate_pct",
            "roi_yield_pct",
            "flat_stake_profit_units",
            "brier_score_all",
            "p_value_vs_50",
        ):
            if expected.get(k) is None:
                self.assertIsNone(actual.get(k), f"{label}.{k} expected None")
            else:
                self.assertAlmostEqual(
                    actual[k], expected[k], places=4, msg=f"{label}.{k} mismatch"
                )
        self.assertEqual(
            actual["effective_win_rate_ci95_pct"],
            expected["effective_win_rate_ci95_pct"],
            f"{label}.ci95 mismatch",
        )

    def test_calendar_coverage_7_of_7_days_and_drop_vs_rise_all_2059_records(self) -> None:
        """Verify calendar_coverage_caveat==False on 7/7 WIB days & 0 mismatches on 2,059 records."""
        cmp = self.comparison
        self.assertEqual(cmp["n_all_overall"], 2059)
        self.assertEqual(cmp["n_comparable_overall"], 2020)
        self.assertEqual(cmp["n_all_weekend"], 1452)
        self.assertEqual(cmp["n_comparable_weekend"], 1432)
        self.assertEqual(cmp["n_all_normal_day"], 607)
        self.assertEqual(cmp["n_comparable_normal_day"], 588)

        # Dynamic calendar coverage caveat MUST clear on full 7/7 WIB dataset
        self.assertFalse(cmp["calendar_coverage_caveat"])
        self.assertIsNone(cmp["calendar_coverage_caveat_banner"])
        self.assertEqual(cmp["calendar_coverage"]["observed_wib_weekdays"], [0, 1, 2, 3, 4, 5, 6])
        self.assertEqual(cmp["calendar_coverage"]["missing_wib_weekdays"], [])

        # Recompute compute_drop_vs_rise() from raw odds across ALL 2,059 records x 3 segments
        elig_counts = {"cum": 0, "seg1": 0, "seg2": 0}
        for rec in self.records:
            for seg_k, mv_k, side_k, oh0_k, oa0_k, oh1_k, oa1_k in (
                ("cum", "movement_group", "dropped_side", "odds_home_5h", "odds_away_5h", "odds_home_10m", "odds_away_10m"),
                ("seg1", "movement_group_5h_1h", "dropped_side_5h_1h", "odds_home_5h", "odds_away_5h", "odds_home_1h", "odds_away_1h"),
                ("seg2", "movement_group_1h_10m", "dropped_side_1h_10m", "odds_home_1h", "odds_away_1h", "odds_home_10m", "odds_away_10m"),
            ):
                mv = rec.get(mv_k)
                side = rec.get(side_k)
                oh0, oa0, oh1, oa1 = rec.get(oh0_k), rec.get(oa0_k), rec.get(oh1_k), rec.get(oa1_k)
                od0, od1, ou0, ou1 = (oa0, oa1, oh0, oh1) if side == "away" else (oh0, oh1, oa0, oa1)
                recomp = compute_drop_vs_rise(od0, od1, ou0, ou1, movement_group=mv, segment=seg_k, dropped_side=side)
                stored = rec["drop_vs_rise"][seg_k]
                self.assertEqual(recomp["is_eligible_single_side_drop"], stored["is_eligible_single_side_drop"])
                self.assertEqual(recomp["drop_rise_pattern"], stored["drop_rise_pattern"])
                self.assertEqual(recomp["drop_rise_pattern_eps005"], stored["drop_rise_pattern_eps005"])
                self.assertEqual(recomp["drop_rise_pattern_eps010"], stored["drop_rise_pattern_eps010"])
                self.assertEqual(recomp["drop_rise_pattern_eps020"], stored["drop_rise_pattern_eps020"])
                self.assertEqual(recomp["margin_delta_pp"], stored["margin_delta_pp"])
                if recomp["is_eligible_single_side_drop"]:
                    elig_counts[seg_k] += 1
                    self.assertIn(mv, ("giving_drop", "receiving_drop"))
                    self.assertEqual(recomp["asymmetry_diff"], stored["asymmetry_diff"])
                    self.assertEqual(recomp["harmonic_asymmetry_diff"], stored["harmonic_asymmetry_diff"])
                    self.assertEqual(recomp["margin_driven_asymmetry_diff"], stored["margin_driven_asymmetry_diff"])
                else:
                    self.assertIsNone(recomp["drop_rise_pattern"])

        self.assertEqual(elig_counts, {"cum": 1163, "seg1": 850, "seg2": 848})

    def test_late_lineup_canonical_subtypes_fix_and_pillar_a_parity(self) -> None:
        """Verify Errata #1 fix (`late_lineup_drop_from_flat` N=175, NOT 0) & Pillar A parity."""
        traj_ovr = self.comparison["overall"]["point1_perspectives"]["trajectories_3pt"]
        giv_flat = traj_ovr["giving_drop"][LATE_LINEUP_SUBTYPES[0]]["follow"]
        giv_rise = traj_ovr["giving_drop"][LATE_LINEUP_SUBTYPES[1]]["follow"]
        rec_flat = traj_ovr["receiving_drop"][LATE_LINEUP_SUBTYPES[0]]["follow"]
        rec_rise = traj_ovr["receiving_drop"][LATE_LINEUP_SUBTYPES[1]]["follow"]

        self.assertEqual((giv_flat["n_total"], giv_flat["n_non_push"]), (175, 170))
        self.assertEqual(giv_flat["effective_win_rate_pct"], 49.41)
        self.assertEqual(giv_flat["roi_yield_pct"], -7.87)

        self.assertEqual((giv_rise["n_total"], giv_rise["n_non_push"]), (70, 66))
        self.assertEqual(giv_rise["effective_win_rate_pct"], 56.06)
        self.assertEqual(giv_rise["roi_yield_pct"], 0.56)

        self.assertEqual((rec_flat["n_total"], rec_flat["n_non_push"]), (175, 171))
        self.assertEqual(rec_flat["effective_win_rate_pct"], 48.25)
        self.assertEqual(rec_flat["roi_yield_pct"], -7.74)

        self.assertEqual((rec_rise["n_total"], rec_rise["n_non_push"]), (68, 67))
        self.assertEqual(rec_rise["effective_win_rate_pct"], 48.51)
        self.assertEqual(rec_rise["roi_yield_pct"], -7.23)

        # Pillar A perspectives parity across overall, weekend, normal_day
        p_exp = self.quant["pillar_a_rebenchmark_and_prospective_oos_v3"]["perspectives_by_scope"]
        for sc_act, sc_exp in (
            (self.comparison["overall"]["point1_perspectives"], p_exp["overall"]),
            (self.comparison[DAY_TYPE_WEEKEND]["point1_perspectives"], p_exp[DAY_TYPE_WEEKEND]),
            (self.comparison[DAY_TYPE_NORMAL_DAY]["point1_perspectives"], p_exp[DAY_TYPE_NORMAL_DAY]),
        ):
            for pk_act, pk_exp in (
                ("cumulative_5h_10m", "cumulative_5h_10m"),
                ("strict_L5h_cumulative", "cumulative_strict_L5h"),
                ("segment1_5h_1h_at_10m_odds", "segment1_5h_1h_at_10m"),
                ("segment1_5h_1h_at_1h_odds", "segment1_5h_1h_at_1h"),
                ("segment2_1h_10m", "segment2_1h_10m"),
            ):
                for gk in ("giving_drop", "receiving_drop", "giving_drop_fade", "receiving_drop_fade"):
                    self._assert_metric_dict_matches(sc_act[pk_act][gk], sc_exp[pk_exp][gk], f"PillarA.{pk_exp}.{gk}")

    def test_exact_parity_pillar_b_fine_bins_and_001_grid(self) -> None:
        """Verify 0 discrepancies across Pillar B narrow bins (0.02/0.03/0.05/pct/novig) & 0.01 grid."""
        fine = self.comparison["fine_grained_drops"]
        exp_b = self.quant["pillar_b_fine_grained_drop_ranges"]["bins_by_scope"]
        for sc in ("overall", DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY, "v3_prospective_oos"):
            for p in ("cum", "seg1", "seg2"):
                for g in ("giving_drop", "receiving_drop"):
                    for bk in ("step_002", "step_003", "step_005", "pct_thin", "novig_thin"):
                        for a, e in zip(fine["bins_by_scope"][sc][p][g][bk], exp_b[sc][p][g][bk]):
                            for d in ("follow", "fade"):
                                self._assert_metric_dict_matches(a[d], e[d], f"PillarB.{sc}.{p}.{g}.{bk}.{a['bin_label']}.{d}")

        # Verify 0.01 fine grid-scan parity including V3_WK_E1 [0.12, 0.18]
        exp_g = self.quant["pillar_b_fine_grained_drop_ranges"]["fine_grid_scan_001_resolution"]
        for sc in ("overall", DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
            for p in ("cum", "seg1", "seg2", "cum_active_late", "cum_late_lineup"):
                for g in ("giving_drop", "receiving_drop"):
                    for d in ("follow", "fade"):
                        for mode in ("narrow_002_008", "unrestricted"):
                            for thr in ("n_dec_ge_15", "n_dec_ge_20", "n_dec_ge_30"):
                                for bestk in ("best_by_wilson_lcb", "best_by_eff_wr"):
                                    a = fine["fine_grid_scan_001_resolution"][sc][p][g][d][mode][thr][bestk]
                                    e = exp_g[sc][p][g][d][mode][thr][bestk]
                                    if e is None:
                                        self.assertIsNone(a)
                                    else:
                                        self.assertEqual(a["range"], e["range"])
                                        self.assertTrue(a["overfit_risk_warning"])
                                        self._assert_metric_dict_matches(a["metrics"], e["metrics"], f"Grid.{sc}.{p}.{g}.{d}.{mode}.{thr}.{bestk}")

    def test_exact_parity_pillar_c_symmetry_margin_duality_and_mh(self) -> None:
        """Verify 0 discrepancies across Pillar C 3-patterns, axis bins, vig duality, & MH controls."""
        sym = self.comparison["drop_vs_rise_symmetry"]
        exp_c = self.quant["pillar_c_drop_vs_rise_asymmetry"]

        for sc in ("overall", DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY, "v2_prev_1337", "v3_prospective_oos"):
            for p in ("cum", "seg1", "seg2"):
                for g in ("all_single_drop", "giving_drop", "receiving_drop"):
                    for ek in ("eps010", "eps005", "eps020"):
                        node_a = sym["three_patterns_comparison"][sc][p][g][ek]
                        node_e = exp_c["three_patterns_comparison"][sc][p][g][ek]
                        self.assertEqual(node_a["equal_sym"]["equal_sym_low_edge_warning"], EQUAL_SYM_LOW_EDGE_WARNING)
                        for pat in DROP_RISE_PATTERNS:
                            for d in ("follow", "fade"):
                                self._assert_metric_dict_matches(node_a[pat][d], node_e[pat][d], f"PillarC.{sc}.{p}.{g}.{ek}.{pat}.{d}")

        # Verify axis bins & microstructure controls + Mantel-Haenszel parity
        for sc in ("overall", DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
            for p in ("cum", "seg1", "seg2"):
                for g in ("all_single_drop", "giving_drop", "receiving_drop"):
                    for axk in ("delta_opp_rise_bins", "asymmetry_diff_bins", "asymmetry_ratio_bins"):
                        for a, e in zip(
                            sym["asymmetry_axis_bins"][sc][p][g][axk],
                            exp_c["asymmetry_axis_bins"][sc][p][g][axk],
                        ):
                            for d in ("follow", "fade"):
                                self._assert_metric_dict_matches(a[d], e[d], f"Axis.{sc}.{p}.{g}.{axk}.{a['bin_label']}.{d}")

                    amc = sym["microstructure_confounder_controls"][sc][p][g]
                    emc = exp_c["microstructure_confounder_controls"][sc][p][g]
                    for mk in ("vig_compressed_lt_-0.50pp", "vig_flat_-0.50_to_+0.50pp", "vig_expanded_gt_+0.50pp"):
                        for subk in ("all", "pre10m_balanced", "pre10m_skewed"):
                            for d in ("follow", "fade"):
                                self._assert_metric_dict_matches(
                                    amc["by_margin_delta_pp"][mk][subk][d],
                                    emc["by_margin_delta_pp"][mk][subk][d],
                                    f"Vig.{sc}.{p}.{g}.{mk}.{subk}.{d}",
                                )
                    for ck in ("drop_gt_rise_vs_equal_sym", "rise_gt_drop_vs_equal_sym", "drop_gt_rise_vs_rise_gt_drop"):
                        for ctrlk in ("ctrl_pre5h_balance_follow", "ctrl_pre10m_balance_follow", "ctrl_delta_drop_band_follow", "ctrl_pre5h_balance_fade", "ctrl_pre10m_balance_fade"):
                            a_mh = amc["mantel_haenszel_stratified_tests"][ck][ctrlk]
                            e_mh = emc["mantel_haenszel_stratified_tests"][ck][ctrlk]
                            self.assertEqual(a_mh["mh_stratified_diff_normal_minus_weekend_pp"], e_mh["mh_stratified_diff_normal_minus_weekend_pp"])
                            self.assertEqual(a_mh["mh_p_value"], e_mh["mh_p_value"])

        # Highlight key confirmed QA findings:
        ovr_mc = sym["microstructure_confounder_controls"]["overall"]["cum"]["all_single_drop"]
        # 1. Balanced regime duality: vig flat -19.73% vs vig compressed +10.00%
        self.assertEqual(ovr_mc["by_margin_delta_pp"]["vig_flat_-0.50_to_+0.50pp"]["pre10m_balanced"]["follow"]["roi_yield_pct"], -19.73)
        self.assertEqual(ovr_mc["by_margin_delta_pp"]["vig_compressed_lt_-0.50pp"]["pre10m_balanced"]["follow"]["roi_yield_pct"], 10.0)
        # 2. MH rise_gt_drop vs equal_sym controlling PRE_5H balance: +6.63 pp, p = 0.0404
        mh_r_eq = ovr_mc["mantel_haenszel_stratified_tests"]["rise_gt_drop_vs_equal_sym"]["ctrl_pre5h_balance_follow"]
        self.assertEqual(mh_r_eq["mh_stratified_diff_normal_minus_weekend_pp"], 6.63)
        self.assertEqual(mh_r_eq["mh_p_value"], 0.0404)

    def test_exact_parity_pillar_d_25_master_v3_and_5tier_guardrails(self) -> None:
        """Verify 0 discrepancies across all 25 Master v3 strategies, 33 v2 scorecard, & 5-tier locks."""
        sr = self.comparison["strategy_ranking"]

        # Tier 1 MUST be empty (0 strategies)
        self.assertEqual(sr["structural_oos_confirmed_candidates"], [])

        # All 25 Master v3 strategies match quant_fullweek_results.json with 0 discrepancies
        m25_by_id = {c["id"]: c for c in sr["master_v3_25_strategies"]}
        self.assertEqual(len(m25_by_id), 25)
        exp_m25 = self.quant["pillar_d_target_80pct_audit"]["updated_master_strategy_ranking_v3"]
        for sc_dict in exp_m25.values():
            for items in sc_dict.values():
                for exp_item in items:
                    sid = exp_item["id"]
                    self.assertIn(sid, m25_by_id)
                    self._assert_metric_dict_matches(
                        m25_by_id[sid]["metrics"],
                        exp_item["fullweek_2020"],
                        f"MasterV3.{sid}",
                    )

        # Verify 5-tier counts: 0 Tier-1, 12 Structural, 8 Exploratory Grid, 5 Exploratory Data-Mined, 31 Deprecated
        self.assertEqual(len(sr["structural_candidates"]), 12)
        self.assertEqual(len(sr["exploratory_grid_candidates"]), 8)
        self.assertEqual(len(sr["exploratory_data_mined_candidates"]), 5)
        self.assertEqual(len(sr["deprecated_failed_oos_candidates"]), 31)

        # Automatic league_concentration_warning on V3_ND_S2 (HHI=0.1319, 90.27% UEL+UECL) & V3_OVR_S1 (L2O -2.75%)
        nd_s2 = m25_by_id["V3_ND_S2_follow_cum_rec_drop_gt_rise"]
        self.assertTrue(nd_s2["league_concentration_warning"])
        self.assertTrue(nd_s2["sample_size_warning"])
        self.assertAlmostEqual(nd_s2["league_concentration"]["hhi"], 0.1319, places=4)
        self.assertGreater(nd_s2["league_concentration"]["top2_profit_share_pct"], 75.0)
        self.assertEqual(nd_s2["league_concentration"]["leave_top2_out_roi_pct"], 5.09)

        ovr_s1_v3 = m25_by_id["V3_OVR_S1_follow_cum_rec_drop_gt_rise"]
        self.assertTrue(ovr_s1_v3["league_concentration_warning"])
        self.assertEqual(ovr_s1_v3["league_concentration"]["leave_top2_out_roi_pct"], -2.75)

        # All 5 EXPLORATORY_DATA_MINED candidates hard-locked even with N=2,059 & 7/7 days
        for dm in sr["exploratory_data_mined_candidates"]:
            self.assertEqual(dm["signal_class"], SIGNAL_CLASS_EXPLORATORY_DATA_MINED)
            self.assertTrue(dm["overfit_risk_warning"])
            self.assertTrue(dm["data_snooping_warning"])
            self.assertFalse(dm["calendar_coverage_caveat"])

        # All 23 collapsed v2 strategies (incl. OVR_S1/S2/S3) are DEPRECATED_FAILED_OOS and match fullweek_2020
        v2_by_id = {c["id"]: c for c in sr["legacy_v2_33_strategy_scorecard"]}
        self.assertEqual(len(v2_by_id), 33)
        for exp_sc in self.quant["pillar_a_rebenchmark_and_prospective_oos_v3"]["prospective_oos_v3_strategy_scorecard"]:
            self._assert_metric_dict_matches(v2_by_id[exp_sc["id"]]["metrics"], exp_sc["fullweek_2020"], f"V2Full.{exp_sc['id']}")
        for sid in V2_COLLAPSED_OOS_V3_IDS:
            self.assertEqual(v2_by_id[sid]["signal_class"], SIGNAL_CLASS_DEPRECATED_FAILED_OOS)
            self.assertEqual(v2_by_id[sid]["status"], SIGNAL_CLASS_DEPRECATED_FAILED_OOS)

    def test_cli_offline_fullweek_with_fine_and_symmetry_flags(self) -> None:
        """Verify CLI exits 0 on fullweek JSON with --compare-day-types --include-fine-and-symmetry."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(
                [
                    "--mode",
                    "trajectory",
                    "--json-file",
                    str(self.dataset_path),
                    "--compare-day-types",
                    "--include-fine-and-symmetry",
                ]
            )
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertNotIn("CALENDAR_COVERAGE_CAVEAT:", out)
        self.assertIn("EQUAL_SYM_LOW_EDGE_WARNING", out)
        self.assertIn("NORMAL_DAY_GIVING_AWAY_WARNING", out)
        self.assertIn("BALANCED_MARKET_EFFICIENCY_WARNING", out)
        self.assertIn("EXPLORATORY_DATA_MINED", out)
        self.assertIn("STRUCTURAL_CANDIDATE_OOS_CONFIRMED=0", out)
        self.assertIn("V3_WK_E1_follow_seg1_rec_012_018", out)
        self.assertIn("V3_ND_S2_follow_cum_rec_drop_gt_rise", out)
        self.assertIn("POIN 3 (FINE-GRAINED DROPS", out)
        self.assertIn("UJI MANTEL-HAENSZEL TERSTRATIFIKASI", out)

        # Also test individual --drop-rise-audit and --fine-bins flags
        for extra_flag in ("--fine-bins", "--drop-rise-audit"):
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                rc2 = cli_main(
                    [
                        "--mode",
                        "trajectory",
                        "--json-file",
                        str(self.dataset_path),
                        "--day-type",
                        DAY_TYPE_WEEKEND,
                        extra_flag,
                    ]
                )
            self.assertEqual(rc2, 0)
            self.assertIn("POIN 3 (FINE-GRAINED DROPS", buf2.getvalue())


if __name__ == "__main__":
    unittest.main()
