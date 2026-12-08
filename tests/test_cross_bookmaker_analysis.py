"""Offline unit tests for `src.analysis.cross_bookmaker` and lazy `src.analysis` exports."""

from __future__ import annotations

import unittest

import src.analysis as analysis_pkg
from src.analysis.cross_bookmaker import (
    CROSS_BOOK_LOW_SAMPLE_DECIDED_MIN,
    CROSS_BOOK_MIN_MATCH_POPULATION,
    CROSS_BOOK_SIGNAL_CLASS_EXPLORATORY,
    CROSS_BOOK_SIGNAL_CLASS_VALIDATED,
    adapt_zeus_snapshots_for_analysis,
    analyze_crossbook_live,
    analyze_crossbook_prematch,
    build_crossbook_checkpoint_pair,
    build_crossbook_movement_segment,
    compare_bookmaker_sharpness_brier,
    compute_lead_lag_and_reversion_metrics,
    evaluate_crossbook_signal_both_venues,
    format_crossbook_terminal_report,
)


def _z_row(
    *,
    const_id: int = 101,
    cp: str = "PRE_1H",
    phase: str = "pre_match",
    line: float = -0.25,
    oh: float = 1.90,
    oa: float = 1.95,
    is_main: bool = True,
    score_h: int = 0,
    score_a: int = 0,
    score_synced: bool = True,
) -> dict:
    return {
        "id": 1,
        "const_id": const_id,
        "checkpoint_tag": cp,
        "phase": phase,
        "handicap_line_full": line,
        "odds_home": oh,
        "odds_away": oa,
        "is_main_balanced": is_main,
        "zeus_score_home": score_h,
        "zeus_score_away": score_a,
        "score_synced": score_synced,
        "tournament_size": "Medium",
    }


def _ox_row(
    *,
    cp: str = "PRE_1H",
    phase: str = "pre_match",
    line: float = -0.25,
    oh: float = 1.85,
    oa: float = 1.90,
    is_main: bool = True,
) -> dict:
    return {
        "checkpoint_tag": cp,
        "phase": phase,
        "handicap_line": line,
        "odds_home": oh,
        "odds_away": oa,
        "is_main_balanced": is_main,
        "market_balance_label": "balanced",
    }


class TestCrossBookmakerAnalysis(unittest.TestCase):
    def test_adapt_zeus_snapshots_filters_unsynced_and_bad_odds(self) -> None:
        rows = [
            _z_row(cp="PRE_1H", line=-0.25, oh=1.92, oa=1.94, is_main=False, score_synced=True),
            _z_row(cp="PRE_1H", line=-0.50, oh=2.20, oa=1.70, is_main=False, score_synced=True),
            _z_row(cp="PRE_1H", line=0.00, oh=1.60, oa=2.30, is_main=True, score_synced=False),
            _z_row(cp="PRE_10M", line=-0.25, oh=0.95, oa=2.10, is_main=True, score_synced=True),
            {
                "const_id": 101,
                "checkpoint_tag": "PRE_10M",
                "phase": "pre_match",
                "handicap_line": -0.75,
                "odds_home": 1.88,
                "odds_away": 1.96,
                "is_main_balanced": False,
                "score_synced": True,
            },
        ]
        adapted = adapt_zeus_snapshots_for_analysis(rows, require_score_synced=True)
        # Only valid rows from PRE_1H (2 rows) and PRE_10M (1 row) remain
        self.assertEqual(len(adapted), 3)
        pre_1h_rows = [r for r in adapted if r["checkpoint_tag"] == "PRE_1H"]
        self.assertEqual(sum(1 for r in pre_1h_rows if r["is_main_balanced"]), 1)
        # Closest odds_diff in PRE_1H is line -0.25 (|1.92 - 1.94| = 0.02)
        main_1h = next(r for r in pre_1h_rows if r["is_main_balanced"])
        self.assertEqual(main_1h["handicap_line"], -0.25)
        self.assertGreater(main_1h["prob_home_novig"], 0.5)
        self.assertGreater(main_1h["margin_pct"], 0.0)

    def test_pair_and_segment_arbitrage_and_score_unchanged(self) -> None:
        # Both offer high odds -> negative-hold arbitrage (< 0%)
        p0 = build_crossbook_checkpoint_pair(
            const_id=2001,
            checkpoint_tag="LIVE_M1",
            phase="live",
            zeus_rows=[_z_row(const_id=2001, cp="LIVE_M1", phase="live", line=-0.25, oh=2.12, oa=1.80, score_h=0, score_a=0)],
            ox_rows=[_ox_row(cp="LIVE_M1", phase="live", line=-0.25, oh=1.80, oa=2.15)],
            final_score_home=1,
            final_score_away=0,
            metadata={"league_name": "Test Cup", "tournament_size": "Big", "kickoff_ts": "2026-12-07T10:00:00+00:00"},
        )
        self.assertIsNotNone(p0)
        assert p0 is not None
        self.assertEqual(p0["voor_diff_main"], 0.0)
        sl0 = p0["same_line_pairs"][0]
        # Best-of-two odds = (2.12, 2.15) -> 1/2.12 + 1/2.15 < 1 -> negative margin
        self.assertLess(sl0["best_of_two_margin_pct"], 0.0)

        p1_same_score = build_crossbook_checkpoint_pair(
            const_id=2001,
            checkpoint_tag="LIVE_M10",
            phase="live",
            zeus_rows=[_z_row(const_id=2001, cp="LIVE_M10", phase="live", line=-0.25, oh=1.78, oa=2.10, score_h=0, score_a=0)],
            ox_rows=[_ox_row(cp="LIVE_M10", phase="live", line=-0.25, oh=1.83, oa=1.92)],
            final_score_home=1,
            final_score_away=0,
            metadata={"league_name": "Test Cup", "tournament_size": "Big", "kickoff_ts": "2026-12-07T10:00:00+00:00"},
        )
        p1_goal = build_crossbook_checkpoint_pair(
            const_id=2001,
            checkpoint_tag="GOAL_1_INSTANT",
            phase="live",
            zeus_rows=[_z_row(const_id=2001, cp="GOAL_1_INSTANT", phase="live", line=-0.25, oh=1.70, oa=2.20, score_h=1, score_a=0)],
            ox_rows=[_ox_row(cp="GOAL_1_INSTANT", phase="live", line=-0.25, oh=1.72, oa=2.05)],
            final_score_home=1,
            final_score_away=0,
        )
        assert p1_same_score is not None and p1_goal is not None
        seg_clean = build_crossbook_movement_segment(p0, p1_same_score, segment_key="m1_to_m10")
        seg_goal = build_crossbook_movement_segment(p0, p1_goal, segment_key="m1_to_g1")
        assert seg_clean is not None and seg_goal is not None
        self.assertTrue(seg_clean["score_unchanged"])
        self.assertFalse(seg_goal["score_unchanged"])
        self.assertGreater(seg_clean["delta_prob_zeus_pp"], 0.0)

    def test_compare_sharpness_brier_empty_and_weighted_ah(self) -> None:
        empty = compare_bookmaker_sharpness_brier([])
        self.assertIsNone(empty["brier_sharpness"]["all_same_line_pairs"]["brier_zeus"])
        self.assertIsNone(empty["margin_and_price_shopping"]["mean_margin_zeus_main_pct"])

        # Home wins 1-0 on -0.25 line -> target = 1.0 -> Zeus gives higher P(home) so lower Brier
        pair = build_crossbook_checkpoint_pair(
            const_id=3001,
            checkpoint_tag="PRE_10M",
            phase="pre_match",
            zeus_rows=[_z_row(const_id=3001, cp="PRE_10M", line=-0.25, oh=1.75, oa=2.15)],
            ox_rows=[_ox_row(cp="PRE_10M", line=-0.25, oh=1.95, oa=1.80)],
            final_score_home=1,
            final_score_away=0,
        )
        assert pair is not None
        res = compare_bookmaker_sharpness_brier([pair])
        b_all = res["brier_sharpness"]["all_same_line_pairs"]
        self.assertEqual(b_all["n_decided_pairs"], 1)
        self.assertEqual(b_all["sharper_book"], "ZEUS")
        self.assertLess(b_all["brier_zeus"], b_all["brier_1xbet"])

    def test_lead_lag_zero_variance_and_positive_corr(self) -> None:
        # < 3 chains or zero variance returns None safely
        zero_var_chains = [
            {"chain_key": "chain_pm_1h_30m_10m", "score_unchanged": True, "dp_zeus_1_pp": 1.0, "dp_ox_1_pp": 0.0, "dp_zeus_2_pp": 0.5, "dp_ox_2_pp": 0.5},
            {"chain_key": "chain_pm_1h_30m_10m", "score_unchanged": True, "dp_zeus_1_pp": 1.0, "dp_ox_1_pp": 0.0, "dp_zeus_2_pp": 0.5, "dp_ox_2_pp": 0.5},
            {"chain_key": "chain_pm_1h_30m_10m", "score_unchanged": True, "dp_zeus_1_pp": 1.0, "dp_ox_1_pp": 0.0, "dp_zeus_2_pp": 0.5, "dp_ox_2_pp": 0.5},
        ]
        ll_zv = compute_lead_lag_and_reversion_metrics(zero_var_chains)
        self.assertIsNone(ll_zv["prematch_1h_30m_10m"]["corr_zeus1_to_1x2"])

        chains = [
            {"chain_key": "chain_pm_1h_30m_10m", "score_unchanged": True, "dp_zeus_1_pp": 2.0, "dp_ox_1_pp": 0.2, "dp_zeus_2_pp": -0.8, "dp_ox_2_pp": 1.4},
            {"chain_key": "chain_pm_1h_30m_10m", "score_unchanged": True, "dp_zeus_1_pp": -1.8, "dp_ox_1_pp": -0.1, "dp_zeus_2_pp": 0.5, "dp_ox_2_pp": -1.2},
            {"chain_key": "chain_pm_1h_30m_10m", "score_unchanged": True, "dp_zeus_1_pp": 0.5, "dp_ox_1_pp": 0.4, "dp_zeus_2_pp": 0.1, "dp_ox_2_pp": 0.2},
            {"chain_key": "chain_live_m1_m10_m20", "score_unchanged": True, "dp_zeus_1_pp": 1.6, "dp_ox_1_pp": 0.3, "dp_zeus_2_pp": 0.4, "dp_ox_2_pp": 1.1},
        ]
        ll = compute_lead_lag_and_reversion_metrics(chains)
        pm = ll["prematch_1h_30m_10m"]
        self.assertGreater(pm["corr_zeus1_to_1x2"], 0.9)
        self.assertEqual(pm["zeus_move_ge1pp_1x_catchup"]["catchup_pct"], 100.0)
        self.assertEqual(pm["overreaction_reversion_ge15pp"]["zeus_reversion_pct"], 100.0)

    def test_prematch_and_live_models_mece_dedup_and_guardrails(self) -> None:
        # Build Pre-Match pairs triggering:
        # 1) Match 501 (PRE_1H + PRE_10M) -> CB_LINE_FADE_ZEUS (both checkpoints, tests latest dedup picks PRE_10M)
        # 2) Match 502 (PRE_10M, same line) -> CB_PROB_FOLLOW_ZEUS_SAMELINE_GE15PP
        #    Here Home gets +0.75 (picked_line = +0.75) to populate ge_plus_075 while Match 501 away gets -0.50 (le_plus_050)
        p501_1h = build_crossbook_checkpoint_pair(
            const_id=501,
            checkpoint_tag="PRE_1H",
            phase="pre_match",
            zeus_rows=[_z_row(const_id=501, cp="PRE_1H", line=-0.25, oh=1.90, oa=1.95)],
            ox_rows=[_ox_row(cp="PRE_1H", line=0.00, oh=1.82, oa=1.95)],
            final_score_home=0,
            final_score_away=1,
            metadata={"kickoff_ts": "2026-12-07T08:00:00+00:00", "tournament_size": "Medium"},
        )
        p501_10m = build_crossbook_checkpoint_pair(
            const_id=501,
            checkpoint_tag="PRE_10M",
            phase="pre_match",
            zeus_rows=[_z_row(const_id=501, cp="PRE_10M", line=-0.25, oh=1.90, oa=1.95)],
            ox_rows=[_ox_row(cp="PRE_10M", line=0.00, oh=1.85, oa=1.92)],
            final_score_home=0,
            final_score_away=1,
            metadata={"kickoff_ts": "2026-12-07T08:00:00+00:00", "tournament_size": "Medium"},
        )
        p502_10m = build_crossbook_checkpoint_pair(
            const_id=502,
            checkpoint_tag="PRE_10M",
            phase="pre_match",
            zeus_rows=[_z_row(const_id=502, cp="PRE_10M", line=0.75, oh=1.75, oa=2.12)],
            ox_rows=[_ox_row(cp="PRE_10M", line=0.75, oh=1.86, oa=1.88)],
            final_score_home=2,
            final_score_away=1,
            metadata={"kickoff_ts": "2026-12-07T09:00:00+00:00", "tournament_size": "Big"},
        )
        assert p501_1h and p501_10m and p502_10m
        pm_res = analyze_crossbook_prematch([p501_1h, p501_10m, p502_10m], [], total_match_population=2)
        self.assertEqual(pm_res["signal_class"], CROSS_BOOK_SIGNAL_CLASS_EXPLORATORY)

        fade_line = pm_res["models"]["CB_LINE_FADE_ZEUS"]
        # Pooled has 2 checkpoints for match 501; deduped has 1 (PRE_10M -> away odds 1.92 -> pnl +0.92)
        self.assertEqual(fade_line["pooled_checkpoints"]["exec_1xbet"]["all"]["n_total"], 2)
        ded_ox = fade_line["deduped_1_per_match"]["exec_1xbet"]
        self.assertEqual(ded_ox["all"]["n_total"], 1)
        self.assertAlmostEqual(ded_ox["all"]["profit_units"], 0.92, places=4)
        self.assertTrue(ded_ox["mece_invariant_ok"])
        self.assertTrue(ded_ox["all"]["low_sample_warning"])

        sameline_prob = pm_res["models"]["CB_PROB_FOLLOW_ZEUS_SAMELINE_GE15PP"]["deduped_1_per_match"]["exec_1xbet"]
        self.assertEqual(sameline_prob["all"]["n_total"], 1)
        self.assertEqual(sameline_prob["ge_plus_075"]["n_total"], 1)
        self.assertEqual(sameline_prob["le_plus_050"]["n_total"], 0)
        self.assertEqual(sameline_prob["all"]["w"], 1)

        # Live test with dynamic Zeus Leads + Line Shift First
        lp0 = build_crossbook_checkpoint_pair(
            const_id=601,
            checkpoint_tag="LIVE_M1",
            phase="live",
            zeus_rows=[_z_row(const_id=601, cp="LIVE_M1", phase="live", line=-0.25, oh=1.95, oa=1.88)],
            ox_rows=[_ox_row(cp="LIVE_M1", phase="live", line=-0.25, oh=1.88, oa=1.86)],
            final_score_home=2,
            final_score_away=0,
            metadata={"kickoff_ts": "2026-12-07T11:00:00+00:00"},
        )
        lp1 = build_crossbook_checkpoint_pair(
            const_id=601,
            checkpoint_tag="LIVE_M10",
            phase="live",
            zeus_rows=[
                _z_row(const_id=601, cp="LIVE_M10", phase="live", line=-0.50, oh=1.92, oa=1.92, is_main=True),
                _z_row(const_id=601, cp="LIVE_M10", phase="live", line=-0.25, oh=1.70, oa=2.18, is_main=False),
            ],
            ox_rows=[_ox_row(cp="LIVE_M10", phase="live", line=-0.25, oh=1.85, oa=1.89, is_main=True)],
            final_score_home=2,
            final_score_away=0,
            metadata={"kickoff_ts": "2026-12-07T11:00:00+00:00"},
        )
        assert lp0 and lp1
        lseg = build_crossbook_movement_segment(lp0, lp1, segment_key="m1_to_m10")
        assert lseg is not None
        live_res = analyze_crossbook_live([lp0, lp1], [lseg], total_match_population=CROSS_BOOK_MIN_MATCH_POPULATION)
        z_leads = live_res["models"]["CB_MOVE_ZEUS_LEADS_FOLLOW_GE20PP"]["deduped_1_per_match"]["exec_1xbet"]["all"]
        self.assertEqual(z_leads["n_total"], 1)
        self.assertEqual(z_leads["w"], 1)
        z_shift = live_res["models"]["CB_LINE_SHIFT_ZEUS_FIRST_FOLLOW"]["deduped_1_per_match"]["exec_1xbet"]["all"]
        self.assertEqual(z_shift["n_total"], 1)

        # Validated vs exploratory threshold boundary when n_decided >= 30 and pop >= 500
        bulk_bets = [
            {
                "const_id": i,
                "side": "home",
                "line": -0.25,
                "picked_line": -0.25,
                "odds": 1.90,
                "prob_novig": 0.5,
                "outcome": "win",
                "pnl": 0.90,
            }
            for i in range(CROSS_BOOK_LOW_SAMPLE_DECIDED_MIN)
        ]
        bulk_eval = evaluate_crossbook_signal_both_venues(
            bulk_bets, bulk_bets, total_match_population=CROSS_BOOK_MIN_MATCH_POPULATION
        )
        self.assertEqual(
            bulk_eval["deduped_1_per_match"]["exec_1xbet"]["all"]["signal_class"],
            CROSS_BOOK_SIGNAL_CLASS_VALIDATED,
        )

        report_txt = format_crossbook_terminal_report(pm_res, live_res)
        self.assertIn("CB_LINE_FADE_ZEUS", report_txt)
        self.assertIn("CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP", report_txt)

    def test_anchored_odds_diff_point_features_mece_and_conservation(self) -> None:
        # User example 1: 1xBet 1.87/1.80 vs Zeus 1.80/1.82 -> dH = -7.0, dA = +2.0, spread = -9.0
        ex1 = analysis_pkg.compute_odds_diff_points_features(1.87, 1.80, 1.80, 1.82)
        assert ex1 is not None
        self.assertEqual(ex1["diff_home_pts"], -7.0)
        self.assertEqual(ex1["diff_away_pts"], 2.0)
        self.assertEqual(ex1["spread_ha_pts"], -9.0)
        self.assertEqual(ex1["quadrant"], "Q1_NEG_POS")
        self.assertEqual(ex1["spread_sign_bin"], "m10_to_m5")
        self.assertEqual(ex1["abs_spread_bin"], "abs_5_to_10")
        self.assertEqual(ex1["lower_diff_side"], "home")
        self.assertEqual(ex1["higher_diff_side"], "away")

        # User example 2: dH = +5.0, dA = +3.0 -> spread = +2.0, Q3B_BOTH_POS_H_GT_A
        ex2 = analysis_pkg.compute_odds_diff_points_features(1.85, 1.85, 1.90, 1.88)
        assert ex2 is not None
        self.assertEqual(ex2["diff_home_pts"], 5.0)
        self.assertEqual(ex2["diff_away_pts"], 3.0)
        self.assertEqual(ex2["spread_ha_pts"], 2.0)
        self.assertEqual(ex2["quadrant"], "Q3B_BOTH_POS_H_GT_A")
        self.assertEqual(ex2["spread_sign_bin"], "p2_to_p5")
        self.assertEqual(ex2["abs_spread_bin"], "abs_2_to_5")
        self.assertEqual(ex2["higher_diff_side"], "home")
        self.assertEqual(ex2["lower_diff_side"], "away")

        # Invalid odds <= 1.0 returns None cleanly
        self.assertIsNone(analysis_pkg.compute_odds_diff_points_features(1.0, 1.9, 1.8, 1.8))

        # Empty input safety
        empty = analysis_pkg.analyze_odds_diff_patterns([])
        self.assertEqual(empty["n_rows"], 0)
        self.assertIsNone(empty["pooled_all"]["overall"]["best_eff_wr_pct"])

        # Synthetic multi-match + dual-line test verifying only_1x_main, dedup, MECE & half-win conservation
        p1_1h = build_crossbook_checkpoint_pair(
            const_id=701,
            checkpoint_tag="PRE_1H",
            phase="pre_match",
            zeus_rows=[_z_row(const_id=701, cp="PRE_1H", line=-0.25, oh=1.80, oa=1.82)],
            ox_rows=[_ox_row(cp="PRE_1H", line=-0.25, oh=1.87, oa=1.80)],
            final_score_home=0,
            final_score_away=1,
            metadata={"kickoff_ts": "2026-12-07T08:00:00+00:00"},
        )
        p1_10m = build_crossbook_checkpoint_pair(
            const_id=701,
            checkpoint_tag="PRE_10M",
            phase="pre_match",
            zeus_rows=[
                _z_row(const_id=701, cp="PRE_10M", line=-0.25, oh=1.90, oa=1.88, is_main=True),
                _z_row(const_id=701, cp="PRE_10M", line=-0.50, oh=2.15, oa=1.70, is_main=False),
            ],
            ox_rows=[
                _ox_row(cp="PRE_10M", line=-0.25, oh=1.85, oa=1.85, is_main=True),
                _ox_row(cp="PRE_10M", line=-0.50, oh=2.05, oa=1.68, is_main=False),
            ],
            final_score_home=1,
            final_score_away=0,  # full win home on -0.25
            metadata={"kickoff_ts": "2026-12-07T08:00:00+00:00"},
        )
        p2_10m = build_crossbook_checkpoint_pair(
            const_id=702,
            checkpoint_tag="PRE_10M",
            phase="pre_match",
            zeus_rows=[_z_row(const_id=702, cp="PRE_10M", line=0.75, oh=1.88, oa=1.90)],
            ox_rows=[_ox_row(cp="PRE_10M", line=0.75, oh=1.82, oa=1.88)],
            final_score_home=0,
            final_score_away=1,  # half_lose home / half_win away on +0.75
            metadata={"kickoff_ts": "2026-12-07T09:00:00+00:00"},
        )
        assert p1_1h and p1_10m and p2_10m
        res_main = analysis_pkg.analyze_odds_diff_patterns([p1_1h, p1_10m, p2_10m], only_1x_main=True, total_match_population=2)
        self.assertEqual(res_main["n_rows"], 3)
        self.assertEqual(res_main["deduped_1_per_match"]["overall"]["n_rows"], 2)
        # Match 701 picked PRE_10M (+5,+3 -> Q3B_BOTH_POS_H_GT_A), Match 702 picked PRE_10M (+6,+2 -> Q3B)
        q3b = res_main["deduped_1_per_match"]["quadrants"]["Q3B_BOTH_POS_H_GT_A"]
        self.assertEqual(q3b["n_decided"], 2)
        h_all = q3b["home_exec_1x"]["all"]
        a_all = q3b["away_exec_1x"]["all"]
        self.assertAlmostEqual(h_all["eff_wins"] + a_all["eff_wins"] + 0.5 * (h_all["hw"] + h_all["hl"]), 2.0)

        res_all_lines = analysis_pkg.analyze_odds_diff_patterns([p1_1h, p1_10m, p2_10m], only_1x_main=False)
        self.assertEqual(res_all_lines["n_rows"], 4)

        txt = analysis_pkg.format_odds_diff_terminal_report(res_main, res_main)
        self.assertIn("1xBet-Anchored Odds-Difference", txt)

    def test_lazy_exports_from_src_analysis(self) -> None:
        self.assertIs(analysis_pkg.analyze_crossbook_prematch, analyze_crossbook_prematch)
        self.assertIs(analysis_pkg.analyze_crossbook_live, analyze_crossbook_live)
        self.assertIs(
            analysis_pkg.adapt_zeus_snapshots_for_analysis,
            adapt_zeus_snapshots_for_analysis,
        )
        self.assertTrue(callable(analysis_pkg.compute_odds_diff_points_features))
        self.assertTrue(callable(analysis_pkg.analyze_odds_diff_patterns))
        with self.assertRaises(AttributeError):
            _ = analysis_pkg.nonexistent_crossbook_symbol  # type: ignore[attr-defined]


if __name__ == "__main__":
    unittest.main()
