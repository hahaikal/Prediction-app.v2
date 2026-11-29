"""
Offline unit & integration test suite for WIB (`UTC+7`) Day-Type stratification,
Simpson's Paradox confounder controls (Kitagawa + Mantel-Haenszel), 4-tier
strategy classification, and updated QA anti-overfitting guardrails in
`src/analysis/prematch_drop.py` (`03_validasi_qa.md` §8.5 Mandates 1–6).

Zero Supabase queries: all integration assertions execute strictly offline
against `pipeline_state/dataset_prematch_daytype.json` and verify exact parity
(0 discrepancies) with `pipeline_state/quant_daytype_results.json`.
"""

from __future__ import annotations

import contextlib
import io
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import src.analysis as analysis_pkg
from src.analysis.prematch_drop import (
    BALANCED_MARKET_EFFICIENCY_WARNING,
    CALENDAR_COVERAGE_CAVEAT_PREFIX,
    DAY_TYPE_NORMAL_DAY,
    DAY_TYPE_WEEKEND,
    DEDUPE_OVERLAP_GROUP_BALANCED_FADE,
    DEPRECATED_FAILED_OOS_BADGE,
    MIN_OOS_VALIDATION_SAMPLE,
    NORMAL_DAY_GIVING_AWAY_WARNING,
    OVERFIT_RISK_WARNING_BADGE,
    SIGNAL_CLASS_DEPRECATED_FAILED_OOS,
    SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
    SIGNAL_CLASS_EXPLORATORY_GRID,
    SIGNAL_CLASS_STRUCTURAL,
    SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED,
    V2_COLLAPSED_OOS_V3_IDS,
    VALID_DAY_TYPES,
    WIB_TZ,
    analyze_prematch_drops,
    analyze_prematch_trajectories,
    build_prematch_match_record,
    build_trajectory_match_record,
    classify_day_type_wib,
    compare_day_types_trajectories,
    compute_kitagawa_and_mantel_haenszel,
    evaluate_calendar_coverage_guardrail,
    evaluate_market_efficiency_guardrail,
    evaluate_normal_day_giving_away_guardrail,
    evaluate_overfit_risk_guardrail,
    extract_wib_schedule_fields,
    format_day_type_comparison_report,
    format_terminal_report,
    format_trajectory_terminal_report,
    load_trajectory_dataset_from_json,
    main as cli_main,
)


class TestDayTypeWibBoundariesAndGuardrails(unittest.TestCase):
    """Unit tests covering 25 WIB edge cases, N=0 safety, and all QA guardrails."""

    # ------------------------------------------------------------------
    # 1. All 25 Edge Cases of classify_day_type_wib() (UTC+7, 0-gap)
    # ------------------------------------------------------------------

    def test_classify_day_type_wib_25_edge_cases_and_formats(self) -> None:
        """Verify all 25 WIB boundary, timezone format, rollover, and leap-year edge cases."""
        est_tz = timezone(timedelta(hours=-5))
        jst_tz = timezone(timedelta(hours=9))

        cases: List[tuple[str, Any, str]] = [
            # Friday 12:00:00 WIB transition (04:59:59Z -> 05:00:00Z)
            ("01_fri_115959_utc_z", "2026-11-27T04:59:59Z", DAY_TYPE_NORMAL_DAY),
            ("02_fri_115959_999999_utc_z", "2026-11-27T04:59:59.999999Z", DAY_TYPE_NORMAL_DAY),
            ("03_fri_120000_utc_z", "2026-11-27T05:00:00Z", DAY_TYPE_WEEKEND),
            ("04_fri_120000_000001_utc_z", "2026-11-27T05:00:00.000001Z", DAY_TYPE_WEEKEND),
            ("05_fri_120000_offset_0000", "2026-11-27T05:00:00+00:00", DAY_TYPE_WEEKEND),
            ("06_fri_115959_wib_offset", "2026-11-27T11:59:59+07:00", DAY_TYPE_NORMAL_DAY),
            ("07_fri_120000_wib_offset", "2026-11-27T12:00:00+07:00", DAY_TYPE_WEEKEND),
            # Saturday & Sunday full weekend
            ("08_sat_000000_wib", "2026-11-27T17:00:00Z", DAY_TYPE_WEEKEND),
            ("09_sat_235959_wib", "2026-11-28T16:59:59Z", DAY_TYPE_WEEKEND),
            ("10_sun_120000_wib", "2026-11-29T05:00:00Z", DAY_TYPE_WEEKEND),
            # Monday 12:00:00 WIB transition (inclusive <= 12:00:00 vs strict > 12:00:00)
            ("11_mon_000000_wib", "2026-11-22T17:00:00Z", DAY_TYPE_WEEKEND),
            ("12_mon_120000_utc_z", "2026-11-23T05:00:00Z", DAY_TYPE_WEEKEND),
            ("13_mon_120000_000001_utc_z", "2026-11-23T05:00:00.000001Z", DAY_TYPE_NORMAL_DAY),
            ("14_mon_120001_utc_z", "2026-11-23T05:00:01Z", DAY_TYPE_NORMAL_DAY),
            ("15_mon_120100_utc_z", "2026-11-23T05:01:00Z", DAY_TYPE_NORMAL_DAY),
            # Negative & non-WIB offsets (-05:00, +09:00)
            ("16_fri_115959_from_est", "2026-11-26T23:59:59-05:00", DAY_TYPE_NORMAL_DAY),
            ("17_fri_120000_from_est", "2026-11-27T00:00:00-05:00", DAY_TYPE_WEEKEND),
            ("18_mon_120000_from_jst_dt", datetime(2026, 11, 23, 14, 0, 0, tzinfo=jst_tz), DAY_TYPE_WEEKEND),
            # Naive & aware datetime objects (naive assumed UTC)
            ("19_naive_dt_fri_1200_wib", datetime(2026, 11, 27, 5, 0, 0), DAY_TYPE_WEEKEND),
            ("20_aware_est_dt_mon_120001_wib", datetime(2026, 11, 23, 0, 0, 1, tzinfo=est_tz), DAY_TYPE_NORMAL_DAY),
            # Month rollover (Nov 30 -> Dec 1) & Year rollover (Dec 31 -> Jan 1)
            ("21_month_rollover_mon_to_tue_wib", "2026-11-30T17:00:00Z", DAY_TYPE_NORMAL_DAY),
            ("22_year_rollover_thu_to_fri_0000_wib", "2026-12-31T17:00:00Z", DAY_TYPE_NORMAL_DAY),
            ("23_year_new_fri_1200_wib", "2027-01-01T05:00:00+00:00", DAY_TYPE_WEEKEND),
            # Leap-year Feb 29 (2020=Sat -> weekend; 2024=Thu -> normal_day; 2028=Tue -> normal_day)
            ("24_leap_2020_feb29_sat_wib", "2020-02-28T17:00:00Z", DAY_TYPE_WEEKEND),
            ("25_leap_2024_feb29_thu_wib", "2024-02-29T05:00:00Z", DAY_TYPE_NORMAL_DAY),
        ]
        self.assertEqual(len(cases), 25)
        for label, ts_input, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(classify_day_type_wib(ts_input), expected)

        # Extra leap year 2028 (Tue -> normal_day) & lowercase 'z'
        self.assertEqual(classify_day_type_wib("2028-02-29T10:00:00z"), DAY_TYPE_NORMAL_DAY)

        # Verify exact 72h weekend + 96h normal_day = 168h exhaustive partition across full week
        # Week starting Mon 2026-11-23 00:00:00+07:00 (00:00 .. +167h)
        start_wib = datetime(2026, 11, 23, 0, 0, 0, tzinfo=WIB_TZ)
        wk_hours = 0
        nd_hours = 0
        for h in range(168):
            # Sample midpoint of each hour (h:30:00) to verify exact 72h vs 96h
            sample = start_wib + timedelta(hours=h, minutes=30)
            if classify_day_type_wib(sample) == DAY_TYPE_WEEKEND:
                wk_hours += 1
            else:
                nd_hours += 1
        self.assertEqual(wk_hours, 72)
        self.assertEqual(nd_hours, 96)
        self.assertEqual(wk_hours + nd_hours, 168)

        # Invalid inputs must raise ValueError cleanly
        for bad in (None, "", "   ", "not-a-timestamp", 12345):
            with self.assertRaises(ValueError):
                classify_day_type_wib(bad)

        # Package lazy re-export verification
        self.assertIs(analysis_pkg.classify_day_type_wib, classify_day_type_wib)
        self.assertEqual(analysis_pkg.VALID_DAY_TYPES, VALID_DAY_TYPES)
        self.assertEqual(analysis_pkg.WIB_TZ, WIB_TZ)

    def test_builder_day_type_and_metadata_enrichment(self) -> None:
        """Verify builders populate day_type, kickoff_wib, weekday_wib, and is_oos_new."""
        match = {
            "const_id": 88001,
            "home_team": "Team A",
            "away_team": "Team B",
            "league_name": "Test League",
            "kickoff_ts": "2026-11-23T05:00:00Z",  # Mon 12:00:00 WIB -> weekend (boundary)
            "status": "finished",
            "final_score_home": 2,
            "final_score_away": 1,
            "score_source": "external_api",
            "events_count": 450,
            "is_oos_new": True,
            "tracking_state": {"dataset_completeness": "full_complete"},
        }
        r5 = [
            {
                "handicap_line": -0.5, "odds_home": 1.98, "odds_away": 1.86,
                "is_main_balanced": True, "market_balance_label": "skewed",
                "market_source": "asian_hdp", "captured_at": "2026-11-23T00:00:00Z",
            }
        ]
        r1 = [
            {
                "handicap_line": -0.5, "odds_home": 1.95, "odds_away": 1.89,
                "is_main_balanced": True, "market_balance_label": "skewed",
                "market_source": "asian_hdp", "captured_at": "2026-11-23T04:00:00Z",
            }
        ]
        r10 = [
            {
                "handicap_line": -0.5, "odds_home": 1.90, "odds_away": 1.94,
                "is_main_balanced": True, "market_balance_label": "skewed",
                "market_source": "asian_hdp", "captured_at": "2026-11-23T04:50:00Z",
            }
        ]
        rec_2pt = build_prematch_match_record(match, r5, r10)
        rec_3pt = build_trajectory_match_record(match, r5, r1, r10)
        for rec in (rec_2pt, rec_3pt):
            self.assertEqual(rec["day_type"], DAY_TYPE_WEEKEND)
            self.assertEqual(rec["kickoff_wib"], "2026-11-23T12:00:00+07:00")
            self.assertEqual(rec["weekday_wib"], "Monday")
            self.assertEqual(rec["weekday_wib_num"], 0)
            self.assertTrue(rec["is_boundary_window_wib"])
            self.assertFalse(rec["is_in_1200_1201_gap"])
            self.assertTrue(rec["is_oos_new"])
            self.assertEqual(rec["dataset_completeness"], "full_complete")
            self.assertEqual(rec["events_count"], 450)

    # ------------------------------------------------------------------
    # 2. N = 0 & Empty Subset Safety (ZeroDivisionError Guard)
    # ------------------------------------------------------------------

    def test_empty_dataset_and_empty_daytype_subset_safety(self) -> None:
        """Verify N=0, weekend=[], normal_day=[], and empty strata never raise ZeroDivisionError."""
        # Complete N=0
        rep_drop_0 = analyze_prematch_drops([], score_source="external_api", day_type="all")
        self.assertEqual(rep_drop_0["n_comparable"], 0)
        self.assertTrue(rep_drop_0["calendar_coverage_caveat"])
        self.assertEqual(rep_drop_0["calendar_coverage"]["missing_wib_weekdays"], [0, 1, 2, 3, 4, 5, 6])
        self.assertIn(CALENDAR_COVERAGE_CAVEAT_PREFIX, format_terminal_report(rep_drop_0))

        rep_traj_0 = analyze_prematch_trajectories([], score_source="external_api", day_type="weekend")
        self.assertEqual(rep_traj_0["n_all_3pt"], 0)
        self.assertEqual(rep_traj_0["n_comparable_3pt"], 0)
        self.assertIn(CALENDAR_COVERAGE_CAVEAT_PREFIX, format_trajectory_terminal_report(rep_traj_0))

        cmp_0 = compare_day_types_trajectories([], score_source="external_api")
        self.assertEqual(cmp_0["n_all_overall"], 0)
        self.assertEqual(cmp_0["n_all_weekend"], 0)
        self.assertEqual(cmp_0["n_all_normal_day"], 0)
        self.assertFalse(
            cmp_0["confounder_control"]["kitagawa_decomposition_by_completeness"]["cum_giving_drop"]["valid"]
        )
        self.assertIn(CALENDAR_COVERAGE_CAVEAT_PREFIX, format_day_type_comparison_report(cmp_0))

        # Kitagawa + MH with empty normal_day, empty weekend, or single empty stratum
        empty_m = {"effective_wins": 0.0, "n_non_push": 0}
        nonempty_m = {"effective_wins": 6.0, "n_non_push": 10}
        k_empty_nd = compute_kitagawa_and_mantel_haenszel(
            [("full_complete", empty_m, nonempty_m)],
            raw_normal_day=empty_m,
            raw_weekend=nonempty_m,
        )
        self.assertFalse(k_empty_nd["valid"])
        self.assertIsNone(k_empty_nd["raw_diff_normal_minus_weekend_pp"])
        self.assertIsNone(k_empty_nd["mh_z_score"])

        # One overlapping stratum + one stratum empty on normal_day -> MH still valid, Kitagawa safely None
        k_partial = compute_kitagawa_and_mantel_haenszel(
            [
                ("full_complete", {"effective_wins": 6.0, "n_non_push": 10}, {"effective_wins": 5.0, "n_non_push": 10}),
                ("prematch_only", empty_m, {"effective_wins": 4.0, "n_non_push": 10}),
            ],
            raw_normal_day={"effective_wins": 6.0, "n_non_push": 10},
            raw_weekend={"effective_wins": 9.0, "n_non_push": 20},
        )
        self.assertFalse(k_partial["valid"])
        self.assertIsNone(k_partial["kitagawa_pure_calendar_effect_pp"])
        self.assertEqual(k_partial["mh_stratified_diff_normal_minus_weekend_pp"], 10.0)
        self.assertIsNotNone(k_partial["mh_p_value"])

        # Invalid day_type must raise ValueError
        with self.assertRaises(ValueError):
            analyze_prematch_trajectories([], day_type="invalid_day")
        with self.assertRaises(ValueError):
            analyze_prematch_drops([], day_type="invalid_day")

    # ------------------------------------------------------------------
    # 3. All Mandatory Guardrails (Mandates 2, 3, 4, 5)
    # ------------------------------------------------------------------

    def test_mandatory_guardrails_overfit_calendar_market_antisignal_4tier(self) -> None:
        """Verify Mandates 2, 3, 4, and 5 guardrails activate and clear at exact conditions."""
        # Mandat 2: Hard-lock overfit_risk_warning=True on EXPLORATORY_GRID_RANGE even at N >= 1,000
        for n_ext in (100, 426, MIN_OOS_VALIDATION_SAMPLE, 1366, 5000):
            g = evaluate_overfit_risk_guardrail(SIGNAL_CLASS_EXPLORATORY_GRID, total_external_api_count=n_ext)
            self.assertTrue(g["overfit_risk_warning"], f"Must stay hard-locked at N={n_ext}")
            self.assertEqual(g["overfit_risk_warning_badge"], OVERFIT_RISK_WARNING_BADGE)
            self.assertTrue(g["prospective_multiweek_oos_required"])

        # Clears ONLY when prospective_multiweek_oos_validated=True AND N >= 1,000
        g_cleared = evaluate_overfit_risk_guardrail(
            SIGNAL_CLASS_EXPLORATORY_GRID,
            total_external_api_count=1366,
            prospective_multiweek_oos_validated=True,
        )
        self.assertFalse(g_cleared["overfit_risk_warning"])
        self.assertIsNone(g_cleared["overfit_risk_warning_badge"])

        # Still warns if prospective flag True but N < 1,000
        g_small_prosp = evaluate_overfit_risk_guardrail(
            SIGNAL_CLASS_EXPLORATORY_GRID,
            total_external_api_count=500,
            prospective_multiweek_oos_validated=True,
        )
        self.assertTrue(g_small_prosp["overfit_risk_warning"])

        # Mandat 5: All 4 signal classes supported cleanly
        g_oos_conf = evaluate_overfit_risk_guardrail(SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED, 1366)
        self.assertFalse(g_oos_conf["overfit_risk_warning"])
        g_struct = evaluate_overfit_risk_guardrail(SIGNAL_CLASS_STRUCTURAL, 1366)
        self.assertFalse(g_struct["overfit_risk_warning"])
        g_dep = evaluate_overfit_risk_guardrail(SIGNAL_CLASS_DEPRECATED_FAILED_OOS, 1366)
        self.assertTrue(g_dep["overfit_risk_warning"])
        self.assertEqual(g_dep["overfit_risk_warning_badge"], DEPRECATED_FAILED_OOS_BADGE)
        with self.assertRaises(ValueError):
            evaluate_overfit_risk_guardrail("UNKNOWN_CLASS", 1366)

        # Mandat 3: Dynamic CALENDAR_COVERAGE_CAVEAT detection
        # 7 consecutive days covering Mon..Sun WIB -> caveat clears
        full_week = [
            {"kickoff_ts": f"2026-11-{day:02d}T10:00:00Z"}  # 17:00 WIB each day 23..29 (Mon..Sun)
            for day in range(23, 30)
        ]
        cov_full = evaluate_calendar_coverage_guardrail(full_week)
        self.assertFalse(cov_full["calendar_coverage_caveat"])
        self.assertEqual(cov_full["missing_wib_weekdays"], [])
        self.assertIsNone(cov_full["calendar_coverage_caveat_banner"])

        # Missing Friday (Nov 27) & Saturday (Nov 28) -> caveat active with missing_wib_weekdays=[4, 5]
        missing_fri_sat = [
            {"kickoff_ts": f"2026-11-{day:02d}T10:00:00Z"}
            for day in (22, 23, 24, 25, 26)
        ]
        cov_partial = evaluate_calendar_coverage_guardrail(missing_fri_sat)
        self.assertTrue(cov_partial["calendar_coverage_caveat"])
        self.assertEqual(cov_partial["missing_wib_weekdays"], [4, 5])
        self.assertEqual(cov_partial["missing_wib_weekday_names"], ["Friday", "Saturday"])
        self.assertIn(CALENDAR_COVERAGE_CAVEAT_PREFIX, cov_partial["calendar_coverage_caveat_banner"])

        # Missing only Wednesday (wd=2) -> < 7 days still triggers caveat
        missing_wed = [r for r in full_week if extract_wib_schedule_fields(r["kickoff_ts"])["weekday_wib_num"] != 2]
        cov_no_wed = evaluate_calendar_coverage_guardrail(missing_wed)
        self.assertTrue(cov_no_wed["calendar_coverage_caveat"])
        self.assertEqual(cov_no_wed["missing_wib_weekdays"], [2])

        # Mandat 4: Expanded BALANCED_MARKET_EFFICIENCY_WARNING (BOTH giving_drop & receiving_drop)
        for strat in ("follow_giving_drop", "follow_receiving_drop", "follow_any_drop"):
            self.assertEqual(
                evaluate_market_efficiency_guardrail("balanced->balanced", strat),
                BALANCED_MARKET_EFFICIENCY_WARNING,
            )
            self.assertEqual(
                evaluate_market_efficiency_guardrail("balanced->balanced->balanced", strat),
                BALANCED_MARKET_EFFICIENCY_WARNING,
            )
            self.assertEqual(
                evaluate_market_efficiency_guardrail(None, strat, pre_5h_balance_label="balanced"),
                BALANCED_MARKET_EFFICIENCY_WARNING,
            )
            self.assertIsNone(
                evaluate_market_efficiency_guardrail("skewed->skewed", strat, pre_5h_balance_label="skewed")
            )
        for fade_strat in ("fade_giving_drop", "fade_receiving_drop", "fade_any_drop"):
            self.assertIsNone(
                evaluate_market_efficiency_guardrail("balanced->balanced", fade_strat, pre_5h_balance_label="balanced")
            )

        # Mandat 4: NORMAL_DAY_GIVING_AWAY_WARNING
        self.assertEqual(
            evaluate_normal_day_giving_away_guardrail(DAY_TYPE_NORMAL_DAY, "giving_drop", "away", "FOLLOW"),
            NORMAL_DAY_GIVING_AWAY_WARNING,
        )
        self.assertIsNone(
            evaluate_normal_day_giving_away_guardrail(DAY_TYPE_WEEKEND, "giving_drop", "away", "FOLLOW")
        )
        self.assertIsNone(
            evaluate_normal_day_giving_away_guardrail(DAY_TYPE_NORMAL_DAY, "giving_drop", "home", "FOLLOW")
        )
        self.assertIsNone(
            evaluate_normal_day_giving_away_guardrail(DAY_TYPE_NORMAL_DAY, "receiving_drop", "away", "FOLLOW")
        )
        self.assertIsNone(
            evaluate_normal_day_giving_away_guardrail(DAY_TYPE_NORMAL_DAY, "giving_drop", "away", "FADE")
        )


class TestDayTypeOfflineIntegrationParity(unittest.TestCase):
    """Offline integration verification against `dataset_prematch_daytype.json` & `quant_daytype_results.json`."""

    @classmethod
    def setUpClass(cls) -> None:
        root = Path(__file__).resolve().parent.parent
        cls.dataset_path = root / "pipeline_state" / "dataset_prematch_daytype.json"
        cls.quant_path = root / "pipeline_state" / "quant_daytype_results.json"
        cls.records, cls.meta = load_trajectory_dataset_from_json(cls.dataset_path)
        cls.quant = json.loads(cls.quant_path.read_text(encoding="utf-8"))
        cls.comparison = compare_day_types_trajectories(
            cls.records, score_source="external_api", min_n_non_push=20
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

    def test_all_1366_records_day_type_classification_zero_mismatch(self) -> None:
        """Verify classify_day_type_wib() matches all 1,366 records in dataset_prematch_daytype.json."""
        raw = json.loads(self.dataset_path.read_text(encoding="utf-8"))["matches"]
        self.assertEqual(len(raw), 1366)
        for m in raw:
            got = classify_day_type_wib(m["kickoff_ts"])
            self.assertEqual(got, m["day_type"], f"const_id={m['const_id']} mismatch")
            fields = extract_wib_schedule_fields(m["kickoff_ts"])
            self.assertEqual(fields["kickoff_wib"], m["kickoff_wib"])
            self.assertEqual(fields["weekday_wib"], m["weekday_wib"])
            self.assertEqual(fields["weekday_wib_num"], m["weekday_wib_num"])

    def test_exact_parity_population_perspectives_oos_and_daytypes(self) -> None:
        """Verify 0 discrepancies on population cross-tab, Part A (IS vs OOS), and Part B (WK vs ND)."""
        cmp = self.comparison
        q = self.quant

        # Metadata counts & population cross-tab
        self.assertEqual(cmp["n_all_overall"], q["metadata"]["n_all_3pt"])
        self.assertEqual(cmp["n_comparable_overall"], q["metadata"]["n_comparable_3pt"])
        self.assertEqual(cmp["n_all_weekend"], 870)
        self.assertEqual(cmp["n_comparable_weekend"], 859)
        self.assertEqual(cmp["n_all_normal_day"], 496)
        self.assertEqual(cmp["n_comparable_normal_day"], 478)
        self.assertEqual(cmp["population_cross_tab"], q["metadata"]["population_cross_tab"])

        # Calendar coverage caveat active on dataset_prematch_daytype.json (Fri/Sat missing)
        self.assertTrue(cmp["calendar_coverage_caveat"])
        self.assertEqual(cmp["calendar_coverage"]["missing_wib_weekdays"], [4, 5])
        self.assertIn(CALENDAR_COVERAGE_CAVEAT_PREFIX, cmp["calendar_coverage_caveat_banner"])

        # Hard-locked overfit_risk_warning STILL True even though N = 1,366 >= 1,000!
        self.assertTrue(cmp["overfit_risk_warning"])
        self.assertTrue(cmp["overall"]["overfit_risk_warning"])
        opt_cum_giv = cmp["overall"]["point2_bins_and_optimal_ranges"]["cumulative_5h_10m"]["giving_drop"]["optimal_delta_odds"]
        self.assertTrue(opt_cum_giv["overfit_risk_warning"])

        # Part A: Overall, In-Sample (404), True OOS (933), oos_weekend (455), oos_normal_day (478)
        p_by_split = q["part_a_rebenchmark_and_oos_validation"]["perspectives_by_split"]
        split_pairs = [
            ("all_combined", cmp["overall"]["point1_perspectives"]),
            ("in_sample_prev", cmp["oos_validation"]["in_sample_prev"]),
            ("out_of_sample_new", cmp["oos_validation"]["true_oos"]),
            ("oos_weekend", cmp["oos_validation"]["oos_weekend"]),
            ("oos_normal_day", cmp["oos_validation"]["oos_normal_day"]),
        ]
        persp_key_map = (
            ("cumulative_5h_10m", "cumulative_5h_10m"),
            ("segment1_5h_1h_at_10m_odds", "segment1_5h_1h_at_10m"),
            ("segment2_1h_10m", "segment2_1h_10m"),
        )
        for q_split_key, act_node in split_pairs:
            for act_pk, q_pk in persp_key_map:
                for grp_k in ("giving_drop", "receiving_drop", "giving_drop_fade", "receiving_drop_fade"):
                    self._assert_metric_dict_matches(
                        act_node[act_pk][grp_k],
                        p_by_split[q_split_key][q_pk][grp_k],
                        f"PartA.{q_split_key}.{act_pk}.{grp_k}",
                    )

        # Part B: Weekend (859) vs Normal Day (478) & giving_drop Away interaction (p = 0.0460)
        part_b1 = q["part_b_weekend_vs_normal_day"]["1_three_perspectives"]
        for dt in (DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
            for act_pk, q_pk in persp_key_map:
                for grp_k in (
                    "giving_drop",
                    "receiving_drop",
                    "giving_drop_away",
                    "receiving_drop_home",
                ):
                    self._assert_metric_dict_matches(
                        cmp[dt]["point1_perspectives"][act_pk][grp_k],
                        part_b1[dt][q_pk][grp_k],
                        f"PartB.{dt}.{act_pk}.{grp_k}",
                    )

        # Verify critical calendar x side interaction (giving_drop Away: 60.00% vs 42.16%, -17.84 pp, p=0.0460)
        giv_away_diff = cmp["normal_day_minus_weekend_perspectives"]["cumulative_5h_10m"]["giving_drop_away"]
        self.assertEqual(giv_away_diff["effective_win_rate_test"]["diff_pp"], -17.84)
        self.assertEqual(giv_away_diff["effective_win_rate_test"]["p_value"], 0.046)

        # Verify PRE_5H balanced & balanced->balanced carry expanded BALANCED_MARKET_EFFICIENCY_WARNING
        p3_ovr = cmp["overall"]["point3_balance_segmentation"]
        self.assertEqual(
            p3_ovr["pre_5h"]["balanced"]["market_efficiency_warning"],
            BALANCED_MARKET_EFFICIENCY_WARNING,
        )
        self.assertIsNone(p3_ovr["pre_5h"]["skewed"]["market_efficiency_warning"])
        self.assertEqual(
            p3_ovr["transition_2pt"]["balanced->balanced"]["market_efficiency_warning"],
            BALANCED_MARKET_EFFICIENCY_WARNING,
        )

    def test_exact_parity_part_c_confounders_kitagawa_mh_and_daily_audit(self) -> None:
        """Verify 0 discrepancies across all 7 strata, 30 Kitagawa+MH decompositions, and 6 daily buckets."""
        cc_act = self.comparison["confounder_control"]
        cc_exp = self.quant["part_c_confounder_simpsons_paradox_control"]

        # 7 strata comparisons
        for st_name, exp_st in cc_exp["strata_comparisons"].items():
            act_st = cc_act["strata_comparisons"][st_name]
            self.assertEqual(act_st["n_all_total"], exp_st["n_all_total"], f"{st_name}.n_all_total")
            self.assertEqual(act_st["n_comp_weekend"], exp_st["n_comp_weekend"], f"{st_name}.n_comp_wk")
            self.assertEqual(act_st["n_comp_normal_day"], exp_st["n_comp_normal_day"], f"{st_name}.n_comp_nd")
            for dt in (DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
                self._assert_metric_dict_matches(
                    act_st[dt]["cumulative_5h_10m"]["giving_drop"],
                    exp_st[dt]["cumulative_5h_10m"]["giving_drop"],
                    f"strata.{st_name}.{dt}.cum_giving",
                )
                self._assert_metric_dict_matches(
                    act_st[dt]["cumulative_5h_10m"]["giving_drop_away"],
                    exp_st[dt]["cumulative_5h_10m"]["giving_drop_away"],
                    f"strata.{st_name}.{dt}.cum_giving_away",
                )

        # All 15 Kitagawa + Mantel-Haenszel decompositions x 2 stratifiers
        for blk_key in (
            "kitagawa_decomposition_by_completeness",
            "kitagawa_decomposition_by_events_200",
        ):
            for metric_name, exp_kd in cc_exp[blk_key].items():
                act_kd = cc_act[blk_key][metric_name]
                self.assertTrue(act_kd["valid"], f"{blk_key}.{metric_name} must be valid")
                for field in (
                    "normal_day_raw_eff_wr_pct",
                    "weekend_raw_eff_wr_pct",
                    "raw_diff_normal_minus_weekend_pp",
                    "kitagawa_pure_calendar_effect_pp",
                    "kitagawa_composition_effect_pp",
                    "check_sum_pp",
                    "mh_stratified_diff_normal_minus_weekend_pp",
                    "mh_z_score",
                    "mh_p_value",
                ):
                    self.assertEqual(
                        act_kd[field],
                        exp_kd[field],
                        f"{blk_key}.{metric_name}.{field} mismatch",
                    )

        # Per-calendar-day WIB audit (6 buckets)
        self.assertEqual(
            list(cc_act["per_calendar_day_audit"].keys()),
            list(cc_exp["per_calendar_day_audit"].keys()),
        )
        for bkey, exp_b in cc_exp["per_calendar_day_audit"].items():
            act_b = cc_act["per_calendar_day_audit"][bkey]
            self.assertEqual(act_b["n_all"], exp_b["n_all"])
            self.assertEqual(act_b["n_comp"], exp_b["n_comp"])
            for mk in ("cum_giving", "cum_receiving", "seg2_giving", "seg2_receiving", "cum_giving_active_late"):
                self._assert_metric_dict_matches(act_b[mk], exp_b[mk], f"daily.{bkey}.{mk}")

    def test_exact_parity_part_d_33_strategies_and_5tier_v3_downgrade_guardrails(self) -> None:
        """
        Verify 0 discrepancies across all 33 Part-D v2 strategies + 10 legacy scorecard,
        plus QA §9.6 Mandate 1 & 7 Prospective OOS v3 downgrade of OVR_S1/S2/S3 & 20 other
        collapsed v2 strategies to DEPRECATED_FAILED_OOS (`0` strategies in Tier 1).
        """
        sr = self.comparison["strategy_ranking"]

        # Map all 33 v2 benchmark strategies from `legacy_v2_33_strategy_scorecard`
        all_33_by_id: Dict[str, Dict[str, Any]] = {
            cand["id"]: cand for cand in sr["legacy_v2_33_strategy_scorecard"]
        }
        self.assertEqual(len(all_33_by_id), 33)

        # Verify 0 discrepancies vs quant_daytype_results.json Part D (all 33 v2 strategies)
        pd_exp = self.quant["part_d_updated_strategy_ranking_1337"]
        for scope_k in ("overall_1337", "weekend_859", "normal_day_478"):
            for cls_k in ("structural_candidates", "exploratory_grid_ranges"):
                for exp_item in pd_exp[scope_k][cls_k]:
                    sid = exp_item["id"]
                    self.assertIn(sid, all_33_by_id, f"Missing strategy {sid}")
                    self._assert_metric_dict_matches(
                        all_33_by_id[sid]["metrics"],
                        exp_item["primary_metrics"],
                        f"PartD.{sid}",
                    )

        # Tier 1: STRUCTURAL_CANDIDATE_OOS_CONFIRMED is now EMPTY (0 strategies) post-OOS v3 collapse
        tier1 = sr["structural_oos_confirmed_candidates"]
        self.assertEqual(tier1, [])

        # Former Tier-1 champions (OVR_S1, OVR_S2, OVR_S3) + 20 other collapsed v2 strategies
        # MUST be downgraded to DEPRECATED_FAILED_OOS (`03_validasi_qa.md` §9.6 Mandat 1)
        for sid in V2_COLLAPSED_OOS_V3_IDS:
            cand = all_33_by_id[sid]
            self.assertEqual(cand["signal_class"], SIGNAL_CLASS_DEPRECATED_FAILED_OOS, f"{sid} must be deprecated")
            self.assertEqual(cand["status"], SIGNAL_CLASS_DEPRECATED_FAILED_OOS)
            self.assertTrue(cand["overfit_risk_warning"])
            self.assertTrue(cand["calendar_coverage_caveat"])

        ovr_s2 = all_33_by_id["OVR_S2_fade_pre5h_bal_seg2_any_drop"]
        ovr_s1 = all_33_by_id["OVR_S1_fade_bal_bal_any_drop"]
        ovr_s3 = all_33_by_id["OVR_S3_fade_bal_bal_receiving_drop"]
        for c in (ovr_s2, ovr_s1, ovr_s3):
            self.assertEqual(c["dedupe_overlap_group"], DEDUPE_OVERLAP_GROUP_BALANCED_FADE)
        self.assertFalse(ovr_s2["sample_size_warning"])  # OVR_S2 N_dec=62 >= 30 on v2 dataset
        self.assertFalse(ovr_s1["sample_size_warning"])  # OVR_S1 N_dec=57 >= 30 on v2 dataset
        self.assertTrue(ovr_s3["sample_size_warning"])   # OVR_S3 N_dec=23 < 30 on v2 dataset

        # Automatic league concentration guardrail still triggers on ND_S1 (HHI=0.1589) and stays False on OVR_S2
        nd_s1 = all_33_by_id["ND_S1_fade_pre5h_bal_seg2_any_drop"]
        self.assertTrue(nd_s1["league_concentration_warning"])
        self.assertFalse(ovr_s2["league_concentration_warning"])

        # Surviving Master v3 EXPLORATORY_GRID_RANGE & EXPLORATORY_DATA_MINED carry hard-locked overfit/snooping flags
        self.assertEqual(len(sr["master_v3_25_strategies"]), 25)
        for c in sr["exploratory_grid_candidates"]:
            self.assertEqual(c["signal_class"], SIGNAL_CLASS_EXPLORATORY_GRID)
            self.assertTrue(c["overfit_risk_warning"], f"{c['id']} must stay overfit-locked at N=1366")
        for c in sr["exploratory_data_mined_candidates"]:
            self.assertEqual(c["signal_class"], SIGNAL_CLASS_EXPLORATORY_DATA_MINED)
            self.assertTrue(c["overfit_risk_warning"])
            self.assertTrue(c["data_snooping_warning"])

        # Tier 5: Exact 8 collapsed legacy v1 strategies + 23 collapsed v2 strategies = 31 DEPRECATED_FAILED_OOS
        dep_v1 = sr["deprecated_v1_8_candidates"]
        self.assertEqual(
            [c["id"] for c in dep_v1],
            [
                "S01_seg2_giving_delta_008_018",
                "S03_seg2_giving_away_follow",
                "S05_seg2_giving_novig_3_6",
                "S06_cum_giving_active_late_broad",
                "S07_fade_cum_receiving_late_lineup_away",
                "S08_fade_cum_receiving_overdrop_010_035",
                "S09_fade_cum_giving_early_drop_hold",
                "S10_fade_seg2_receiving_away",
            ],
        )
        dep_all = sr["deprecated_failed_oos_candidates"]
        self.assertEqual(len(dep_all), 31)
        for c in dep_all:
            self.assertEqual(c["signal_class"], SIGNAL_CLASS_DEPRECATED_FAILED_OOS)
            self.assertEqual(c["status"], SIGNAL_CLASS_DEPRECATED_FAILED_OOS)
            self.assertTrue(c["overfit_risk_warning"])

        # Verify legacy 10-strategy scorecard parity (full, IS, OOS) vs Part A
        sc_by_id = {c["id"]: c for c in self.comparison["oos_validation"]["legacy_10_strategy_scorecard"]}
        for exp_sc in self.quant["part_a_rebenchmark_and_oos_validation"]["official_10_strategy_scorecard"]:
            act_sc = sc_by_id[exp_sc["id"]]
            self._assert_metric_dict_matches(act_sc["metrics"], exp_sc["full_combined_1337"], f"SC.{exp_sc['id']}.full")
            self._assert_metric_dict_matches(act_sc["in_sample_prev"], exp_sc["in_sample_prev_404"], f"SC.{exp_sc['id']}.is")
            self._assert_metric_dict_matches(act_sc["true_oos"], exp_sc["true_oos_933"], f"SC.{exp_sc['id']}.oos")

    def test_empty_single_daytype_subset_on_real_dataset(self) -> None:
        """Verify compare_day_types_trajectories stays safe when weekend=[] or normal_day=[]."""
        only_wk = [r for r in self.records if r.get("day_type") == DAY_TYPE_WEEKEND]
        only_nd = [r for r in self.records if r.get("day_type") == DAY_TYPE_NORMAL_DAY]

        cmp_wk_only = compare_day_types_trajectories(only_wk, score_source="external_api")
        self.assertEqual(cmp_wk_only["n_all_weekend"], 870)
        self.assertEqual(cmp_wk_only["n_all_normal_day"], 0)
        self.assertFalse(
            cmp_wk_only["confounder_control"]["kitagawa_decomposition_by_completeness"]["cum_giving_drop"]["valid"]
        )
        txt_wk = format_day_type_comparison_report(cmp_wk_only, source_label="WeekendOnly")
        self.assertIn(CALENDAR_COVERAGE_CAVEAT_PREFIX, txt_wk)

        cmp_nd_only = compare_day_types_trajectories(only_nd, score_source="external_api")
        self.assertEqual(cmp_nd_only["n_all_weekend"], 0)
        self.assertEqual(cmp_nd_only["n_all_normal_day"], 496)
        self.assertFalse(
            cmp_nd_only["confounder_control"]["kitagawa_decomposition_by_completeness"]["cum_giving_drop"]["valid"]
        )
        txt_nd = format_day_type_comparison_report(cmp_nd_only, source_label="NormalDayOnly")
        self.assertIn(CALENDAR_COVERAGE_CAVEAT_PREFIX, txt_nd)

    def test_cli_offline_compare_day_types_and_day_type_filters(self) -> None:
        """Verify offline CLI runs cleanly for --compare-day-types and --day-type filters."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(
                [
                    "--mode",
                    "trajectory",
                    "--json-file",
                    str(self.dataset_path),
                    "--compare-day-types",
                ]
            )
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn(CALENDAR_COVERAGE_CAVEAT_PREFIX, out)
        self.assertIn("STRUCTURAL_CANDIDATE_OOS_CONFIRMED", out)
        self.assertIn("DEPRECATED_FAILED_OOS", out)
        self.assertIn("NORMAL_DAY_GIVING_AWAY_WARNING", out)
        self.assertIn("OVR_S2_fade_pre5h_bal_seg2_any_drop", out)

        for dt in (DAY_TYPE_WEEKEND, DAY_TYPE_NORMAL_DAY):
            buf_dt = io.StringIO()
            with contextlib.redirect_stdout(buf_dt):
                rc_dt = cli_main(
                    [
                        "--mode",
                        "trajectory",
                        "--json-file",
                        str(self.dataset_path),
                        "--day-type",
                        dt,
                    ]
                )
            self.assertEqual(rc_dt, 0)
            self.assertIn(f"day_type = {dt}", buf_dt.getvalue())
            self.assertIn(CALENDAR_COVERAGE_CAVEAT_PREFIX, buf_dt.getvalue())


if __name__ == "__main__":
    unittest.main()
