"""
Comprehensive unit & consistency tests for `src/analysis/prematch_drop.py`.

Covers:
  1. Quarter-ball Home & Away Asian Handicap settlement (`-0.25`, `-0.75`, `-1.25`,
     `+0.25`, `+0.75`), `push` exclusion, extreme scores (`0-0`, `7-0`), and
     extreme odds (`1.01` vs `50.00`).
  2. Strict isolation of `both_drop` and `dnb_drop` (`L = 0.00`) from
     `giving_drop` / `receiving_drop`.
  3. Deterministic double-insert deduplication of `odds_snapshots` and
     apple-to-apple line matching across shifted windows.
  4. Empty bin (`N = 0`) and all-push (`N_dec = 0`) safety without `ZeroDivisionError`.
  5. Mandatory QA guardrails: `sample_size_warning` (`n_non_push < 30` or
     `external_api < 150`), `LOW SAMPLE SIZE` badge, and `M50 TRUNCATION BIAS WARNING`
     on `all` / `1xbet_fallback`.
  6. Exact numerical consistency against `pipeline_state/quant_prematch_results.json`
     across Datasets A, B, and C (Poin 1, Poin 2 bins & optimal ranges, Poin 3
     balance segmentation, and paired M50 counterfactual).
"""

from __future__ import annotations

import json
import math
import unittest
from pathlib import Path
from typing import Any, Dict, List

from src.analysis.prematch_drop import (
    BALANCED_MARKET_EFFICIENCY_WARNING,
    DELTA_ODDS_BINS,
    LOW_SAMPLE_WARNING_BADGE,
    M50_BIAS_WARNING_BANNER,
    MIN_OOS_VALIDATION_SAMPLE,
    OVERFIT_RISK_WARNING_BADGE,
    PCT_DROP_BINS,
    SIGNAL_CLASS_EXPLORATORY_GRID,
    SIGNAL_CLASS_STRUCTURAL,
    TRAJECTORY_PATTERNS,
    analyze_prematch_drops,
    analyze_prematch_trajectories,
    build_prematch_match_record,
    build_trajectory_match_record,
    classify_main_line_shift_pattern,
    classify_movement_group,
    classify_trajectory_pattern,
    compute_drop_bins,
    compute_flat_stake_pnl,
    compute_novig_and_margin,
    deduplicate_snapshot_rows,
    evaluate_market_efficiency_guardrail,
    evaluate_overfit_risk_guardrail,
    evaluate_records,
    evaluate_sample_size_guardrail,
    find_optimal_drop_range,
    format_terminal_report,
    format_trajectory_terminal_report,
    load_dataset_from_json,
    load_dataset_from_repository,
    load_trajectory_dataset_from_json,
    load_trajectory_dataset_from_repository,
)
from src.db.repository import InMemoryRepository
from src.rules.base import settle_asian_handicap_outcome


def _make_record(
    const_id: int,
    ref_line: float,
    odds_h_5h: float,
    odds_a_5h: float,
    odds_h_10m: float,
    odds_a_10m: float,
    score_h: int,
    score_a: int,
    score_source: str = "external_api",
    bal_5h: str = "balanced",
    bal_10m: str = "balanced",
) -> Dict[str, Any]:
    """Helper to construct a valid comparable match record via the production classifier."""
    mv = classify_movement_group(ref_line, odds_h_5h, odds_a_5h, odds_h_10m, odds_a_10m)
    return {
        "const_id": const_id,
        "score_source": score_source,
        "is_reliable_ft_score": score_source == "external_api",
        "final_score_home": score_h,
        "final_score_away": score_a,
        "tracking_last_score_home": score_h,
        "tracking_last_score_away": score_a,
        "pre_5h_main_line": ref_line,
        "pre_10m_main_line": ref_line,
        "main_line_shift": 0.0,
        "pre_5h_main_balance_label": bal_5h,
        "pre_10m_main_balance_label": bal_10m,
        "balance_transition": f"{bal_5h}->{bal_10m}",
        "line_match_category": "exact_same_main_line",
        "is_comparable_apple_to_apple": True,
        "is_comparable_on_L5h": True,
        "ref_handicap_line": ref_line,
        "ref_line_source": "L_5h_main",
        **mv,
    }


class TestPrematchDropAnalysis(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = Path(__file__).resolve().parent.parent
        cls.dataset_path = root / "pipeline_state" / "dataset_prematch_drop.json"
        cls.quant_path = root / "pipeline_state" / "quant_prematch_results.json"
        cls.dataset_records, cls.dataset_meta = load_dataset_from_json(cls.dataset_path)
        cls.quant_expected = json.loads(cls.quant_path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # 1. Quarter-ball settlement, push exclusion, extreme scores & odds
    # ------------------------------------------------------------------

    def test_quarter_ball_settlement_and_pnl_home_and_away(self) -> None:
        """Verify Home & Away quarter-ball settlement (-0.25, -0.75, -1.25, +0.25, +0.75) & PnL."""
        cases = [
            # (side, home_line, score_h, score_a, odds_10m, expected_outcome, expected_pnl)
            ("home", -0.25, 1, 1, 1.90, "half_lose", -0.50),
            ("away", -0.25, 1, 1, 1.90, "half_win", 0.45),
            ("home", -0.75, 2, 1, 2.00, "half_win", 0.50),
            ("away", -0.75, 2, 1, 1.80, "half_lose", -0.50),
            ("home", -1.25, 2, 1, 2.10, "half_lose", -0.50),
            ("away", -1.25, 2, 1, 1.76, "half_win", 0.38),
            ("home", +0.25, 0, 0, 1.86, "half_win", 0.43),
            ("away", +0.25, 0, 0, 1.98, "half_lose", -0.50),
            ("home", +0.75, 0, 1, 1.84, "half_lose", -0.50),
            ("away", +0.75, 0, 1, 2.02, "half_win", 0.51),
            # Exact pushes
            ("home", -1.00, 2, 1, 1.95, "push", 0.00),
            ("away", +1.00, 1, 2, 1.95, "push", 0.00),
            ("home", 0.00, 1, 1, 1.85, "push", 0.00),
            ("away", 0.00, 1, 1, 1.95, "push", 0.00),
        ]
        for side, line, sh, sa, odds, exp_outcome, exp_pnl in cases:
            outcome = settle_asian_handicap_outcome(side, line, sh, sa)
            self.assertEqual(outcome, exp_outcome, f"Mismatch for {side} line={line} score={sh}-{sa}")
            pnl = compute_flat_stake_pnl(outcome, odds)
            self.assertAlmostEqual(pnl, exp_pnl, places=6)

    def test_push_exclusion_in_eff_win_rate_and_roi(self) -> None:
        """Verify pushes are excluded from EffWR denominator but included in flat-stake ROI denominator."""
        # [win, push, push, lose] at odds 1.90 on Home -1.0
        recs = [
            _make_record(1, -1.0, 2.00, 1.85, 1.90, 1.95, 3, 0),  # win (+0.90)
            _make_record(2, -1.0, 2.00, 1.85, 1.90, 1.95, 2, 1),  # push (0.00)
            _make_record(3, -1.0, 2.00, 1.85, 1.90, 1.95, 1, 0),  # push (0.00)
            _make_record(4, -1.0, 2.00, 1.85, 1.90, 1.95, 0, 0),  # lose (-1.00)
        ]
        metrics = evaluate_records(recs)
        self.assertEqual(metrics["n_total"], 4)
        self.assertEqual(metrics["push"], 2)
        self.assertEqual(metrics["n_non_push"], 2)
        self.assertEqual(metrics["effective_win_rate_pct"], 50.0)
        self.assertAlmostEqual(metrics["flat_stake_profit_units"], -0.10, places=4)
        self.assertEqual(metrics["roi_yield_pct"], -2.5)
        self.assertEqual(metrics["roi_non_push_pct"], -5.0)

    def test_extreme_scores_and_extreme_odds(self) -> None:
        """Verify 0-0 & 7-0 scores and extreme odds (1.01 vs 50.00) preserve probability conservation."""
        p_h, p_a, margin = compute_novig_and_margin(1.01, 50.00)
        self.assertAlmostEqual(p_h + p_a, 1.0, places=12)
        self.assertAlmostEqual(p_h, 0.980200, places=5)
        self.assertAlmostEqual(p_a, 0.019800, places=5)
        self.assertAlmostEqual(margin, 1.0099, places=3)

        # Invalid odds <= 1.0 must raise ValueError cleanly
        with self.assertRaises(ValueError):
            compute_novig_and_margin(1.0, 2.0)

        # Extreme scores: 0-0 on DNB 0.00 and 7-0 on -3.50 / +3.50
        self.assertEqual(settle_asian_handicap_outcome("home", 0.0, 0, 0), "push")
        self.assertEqual(settle_asian_handicap_outcome("home", -3.5, 7, 0), "win")
        self.assertEqual(settle_asian_handicap_outcome("away", -3.5, 7, 0), "lose")
        self.assertEqual(settle_asian_handicap_outcome("home", +3.5, 7, 0), "win")
        self.assertEqual(settle_asian_handicap_outcome("away", +3.5, 7, 0), "lose")

        extreme_rec = _make_record(99, -3.5, 1.05, 25.00, 1.01, 50.00, 7, 0)
        self.assertEqual(extreme_rec["movement_group"], "giving_drop")
        m = evaluate_records([extreme_rec])
        self.assertEqual(m["win"], 1)
        self.assertAlmostEqual(m["flat_stake_profit_units"], 0.01, places=4)
        self.assertTrue(math.isfinite(m["brier_score_all"]))

    # ------------------------------------------------------------------
    # 2. Strict isolation of both_drop and dnb_drop
    # ------------------------------------------------------------------

    def test_both_drop_and_dnb_drop_isolation(self) -> None:
        """Verify `both_drop` and `dnb_drop` never leak into `giving_drop` or `receiving_drop`."""
        # Both sides dropped on L = -0.50 (Home is favorite, Away drops more -> novig favors Away/receiving)
        both_rec_up = classify_movement_group(-0.50, 1.90, 1.95, 1.89, 1.88)
        self.assertEqual(both_rec_up["movement_group"], "both_drop_receiving_novig_up")
        self.assertEqual(both_rec_up["dropped_side"], "both")

        # Both sides dropped on L = +1.25 (Away is favorite, Away drops more -> novig favors Away/giving)
        both_giv_up = classify_movement_group(+1.25, 1.90, 1.92, 1.89, 1.85)
        self.assertEqual(both_giv_up["movement_group"], "both_drop_giving_novig_up")
        self.assertEqual(both_giv_up["dropped_side"], "both")

        # Both sides dropped proportionally -> novig flat
        both_flat = classify_movement_group(+0.25, 2.00, 2.00, 1.90, 1.90)
        self.assertEqual(both_flat["movement_group"], "both_drop_novig_flat")
        self.assertEqual(both_flat["dropped_side"], "both")

        # DNB (L = 0.00): Home drops -> dnb_home_drop, Away drops -> dnb_away_drop
        dnb_h = classify_movement_group(0.0, 1.95, 1.90, 1.82, 2.02)
        self.assertEqual(dnb_h["movement_group"], "dnb_home_drop")
        self.assertEqual(dnb_h["dropped_role"], "dnb")

        dnb_a = classify_movement_group(0.0, 1.90, 1.95, 2.02, 1.80)
        self.assertEqual(dnb_a["movement_group"], "dnb_away_drop")
        self.assertEqual(dnb_a["dropped_role"], "dnb")

        # Verify on full production dataset: 0 leaks across all 428 matches
        for rec in self.dataset_records:
            if not rec["is_comparable_apple_to_apple"]:
                continue
            dh = rec["delta_odds_home"]
            da = rec["delta_odds_away"]
            line = rec["ref_handicap_line"]
            mg = rec["movement_group"]
            if dh > 0 and da > 0:
                self.assertTrue(mg.startswith("both_drop_"), f"Leak in const_id={rec['const_id']}: {mg}")
                self.assertNotIn(mg, ("giving_drop", "receiving_drop"))
            if line == 0.0:
                self.assertNotIn(mg, ("giving_drop", "receiving_drop"))

    # ------------------------------------------------------------------
    # 3. Snapshot deduplication & apple-to-apple line matching
    # ------------------------------------------------------------------

    def test_double_insert_deduplication_and_line_matching(self) -> None:
        """Verify latest captured_at batch and highest row id win during deduplication."""
        raw_snapshots: List[Dict[str, Any]] = [
            # Earlier PRE_5H batch (should be discarded)
            {
                "id": 10, "const_id": 5001, "checkpoint_tag": "PRE_5H",
                "captured_at": "2026-11-22T10:00:00+00:00",
                "handicap_line": -0.5, "odds_home": 2.05, "odds_away": 1.80,
                "is_main_balanced": True, "market_balance_label": "balanced", "market_source": "synthetic_0.5",
            },
            # Later PRE_5H batch with duplicate line -0.5 (higher id=22 must win over id=21)
            {
                "id": 20, "const_id": 5001, "checkpoint_tag": "PRE_5H",
                "captured_at": "2026-11-22T10:00:08+00:00",
                "handicap_line": -0.75, "odds_home": 2.25, "odds_away": 1.65,
                "is_main_balanced": False, "market_balance_label": "skewed", "market_source": "asian_hdp",
            },
            {
                "id": 21, "const_id": 5001, "checkpoint_tag": "PRE_5H",
                "captured_at": "2026-11-22T10:00:08+00:00",
                "handicap_line": -0.5, "odds_home": 1.99, "odds_away": 1.85,
                "is_main_balanced": True, "market_balance_label": "balanced", "market_source": "synthetic_0.5",
            },
            {
                "id": 22, "const_id": 5001, "checkpoint_tag": "PRE_5H",
                "captured_at": "2026-11-22T10:00:08+00:00",
                "handicap_line": -0.5, "odds_home": 1.95, "odds_away": 1.88,
                "is_main_balanced": True, "market_balance_label": "balanced", "market_source": "synthetic_0.5",
            },
            {
                "id": 23, "const_id": 5001, "checkpoint_tag": "PRE_5H",
                "captured_at": "2026-11-22T10:00:08+00:00",
                "handicap_line": -0.25, "odds_home": 1.68, "odds_away": 2.20,
                "is_main_balanced": False, "market_balance_label": "skewed", "market_source": "asian_hdp",
            },
            # PRE_10M shifted main line to -0.75, while L_5h (-0.5) stays in window
            {
                "id": 30, "const_id": 5001, "checkpoint_tag": "PRE_10M",
                "captured_at": "2026-11-22T14:50:00+00:00",
                "handicap_line": -1.0, "odds_home": 2.30, "odds_away": 1.60,
                "is_main_balanced": False, "market_balance_label": "skewed", "market_source": "std_hdp",
            },
            {
                "id": 31, "const_id": 5001, "checkpoint_tag": "PRE_10M",
                "captured_at": "2026-11-22T14:50:00+00:00",
                "handicap_line": -0.75, "odds_home": 1.92, "odds_away": 1.90,
                "is_main_balanced": True, "market_balance_label": "balanced", "market_source": "asian_hdp",
            },
            {
                "id": 32, "const_id": 5001, "checkpoint_tag": "PRE_10M",
                "captured_at": "2026-11-22T14:50:00+00:00",
                "handicap_line": -0.5, "odds_home": 1.80, "odds_away": 2.05,
                "is_main_balanced": False, "market_balance_label": "skewed", "market_source": "synthetic_0.5",
            },
        ]

        deduped = deduplicate_snapshot_rows(raw_snapshots)
        rows_5h = deduped[(5001, "PRE_5H")]
        rows_10m = deduped[(5001, "PRE_10M")]
        self.assertEqual([r["handicap_line"] for r in rows_5h], [-0.75, -0.5, -0.25])
        row_m05 = next(r for r in rows_5h if r["handicap_line"] == -0.5)
        self.assertEqual(row_m05["id"], 22)
        self.assertEqual(row_m05["odds_home"], 1.95)

        # Load end-to-end via InMemoryRepository
        repo = InMemoryRepository()
        repo.upsert_match(
            {
                "const_id": 5001,
                "home_team": "Home FC",
                "away_team": "Away FC",
                "league_name": "Test League",
                "kickoff_ts": "2026-11-22T15:00:00+00:00",
                "status": "finished",
                "final_score_home": 2,
                "final_score_away": 0,
                "score_source": "external_api",
                "tracking_state": {"last_score_home": 1, "last_score_away": 0},
            }
        )
        repo.save_odds_snapshot_rows(raw_snapshots)

        recs, meta = load_dataset_from_repository(repo, score_source="external_api")
        self.assertEqual(len(recs), 1)
        rec = recs[0]
        self.assertEqual(rec["line_match_category"], "main_shifted_but_L5h_in_10m_window")
        self.assertEqual(rec["ref_handicap_line"], -0.5)
        self.assertEqual(rec["main_line_shift"], -0.25)
        self.assertEqual(rec["movement_group"], "giving_drop")
        self.assertAlmostEqual(rec["dropped_side_delta_odds"], 0.15, places=4)
        self.assertEqual(meta["all_finished_by_score_source"]["external_api"], 1)

        # Also test neighbor fallback & no_overlap_shifted_far
        far_10m = [
            {
                "id": 40, "const_id": 5001, "checkpoint_tag": "PRE_10M",
                "captured_at": "2026-11-22T14:50:00+00:00",
                "handicap_line": -1.5, "odds_home": 1.90, "odds_away": 1.92,
                "is_main_balanced": True, "market_balance_label": "balanced", "market_source": "std_hdp",
            }
        ]
        far_rec = build_prematch_match_record(repo.get_match(5001), rows_5h, far_10m)  # type: ignore[arg-type]
        self.assertEqual(far_rec["line_match_category"], "no_overlap_shifted_far")
        self.assertFalse(far_rec["is_comparable_apple_to_apple"])
        self.assertEqual(far_rec["movement_group"], "no_overlap_line_shift")
        self.assertEqual(far_rec["main_line_shift"], -1.0)

    # ------------------------------------------------------------------
    # 4. Empty bin (N=0) and All-Push (N_dec=0) ZeroDivisionError safety
    # ------------------------------------------------------------------

    def test_empty_bin_and_all_push_zero_division_safety(self) -> None:
        """Verify N=0 and N_dec=0 return clean None/0.0 fields without ZeroDivisionError."""
        empty = evaluate_records([])
        self.assertEqual(empty["n_total"], 0)
        self.assertEqual(empty["n_non_push"], 0)
        self.assertIsNone(empty["effective_win_rate_pct"])
        self.assertEqual(empty["effective_win_rate_ci95_pct"], [None, None])
        self.assertIsNone(empty["roi_yield_pct"])
        self.assertIsNone(empty["brier_score_all"])
        self.assertTrue(empty["sample_size_warning"])

        # All-push group: L = -1.0 and score 1-0 -> push
        all_push_recs = [
            _make_record(101, -1.0, 2.00, 1.85, 1.90, 1.95, 1, 0),
            _make_record(102, -1.0, 2.05, 1.80, 1.92, 1.92, 2, 1),
        ]
        all_push = evaluate_records(all_push_recs)
        self.assertEqual(all_push["n_total"], 2)
        self.assertEqual(all_push["push"], 2)
        self.assertEqual(all_push["n_non_push"], 0)
        self.assertIsNone(all_push["effective_win_rate_pct"])
        self.assertEqual(all_push["effective_win_rate_ci95_pct"], [None, None])
        self.assertEqual(all_push["flat_stake_profit_units"], 0.0)
        self.assertEqual(all_push["roi_yield_pct"], 0.0)
        self.assertIsNone(all_push["roi_non_push_pct"])
        self.assertIsNone(all_push["brier_score_decided"])
        self.assertIsNotNone(all_push["brier_score_all"])
        self.assertTrue(all_push["sample_size_warning"])

        # Bins on empty input & optimal range on empty input
        bins = compute_drop_bins([], "dropped_side_delta_odds", DELTA_ODDS_BINS)
        self.assertEqual(len(bins), len(DELTA_ODDS_BINS))
        self.assertTrue(all(b["n_total"] == 0 and b["effective_win_rate_pct"] is None for b in bins))

        opt_empty = find_optimal_drop_range([], "dropped_side_delta_odds", min_n_non_push=5)
        self.assertIsNone(opt_empty["best_by_wilson_lcb95"])
        self.assertEqual(opt_empty["num_valid_windows"], 0)

    # ------------------------------------------------------------------
    # 5. QA Guardrails: sample_size_warning & M50 TRUNCATION BIAS WARNING
    # ------------------------------------------------------------------

    def test_sample_size_warning_and_m50_bias_warning_guardrails(self) -> None:
        """Verify QA guardrails activate and clear at exact thresholds (30 & 150) and M50 banner rules."""
        # Threshold boundaries for sample_size_warning
        warn_low_bucket, _ = evaluate_sample_size_guardrail(n_non_push=29, total_external_api_count=200)
        self.assertTrue(warn_low_bucket)
        warn_low_ext, _ = evaluate_sample_size_guardrail(n_non_push=35, total_external_api_count=149)
        self.assertTrue(warn_low_ext)
        warn_ok, reasons_ok = evaluate_sample_size_guardrail(n_non_push=30, total_external_api_count=150)
        self.assertFalse(warn_ok)
        self.assertEqual(reasons_ok, [])

        # Report guardrail checks across all 3 score_source modes
        rep_ext = analyze_prematch_drops(self.dataset_records, score_source="external_api")
        self.assertIsNone(rep_ext["m50_truncation_bias_warning"])
        self.assertEqual(rep_ext["low_sample_warning_badge"], LOW_SAMPLE_WARNING_BADGE)
        self.assertTrue(rep_ext["sample_size_warning"])
        self.assertTrue(rep_ext["poin1_movement_groups"]["receiving_drop"]["sample_size_warning"])
        txt_ext = format_terminal_report(rep_ext)
        self.assertNotIn("M50 TRUNCATION BIAS WARNING", txt_ext)
        self.assertIn(LOW_SAMPLE_WARNING_BADGE, txt_ext)

        for biased_source in ("all", "1xbet_fallback"):
            rep_biased = analyze_prematch_drops(self.dataset_records, score_source=biased_source)
            self.assertEqual(rep_biased["m50_truncation_bias_warning"], M50_BIAS_WARNING_BANNER)
            txt_biased = format_terminal_report(rep_biased)
            self.assertIn("M50 TRUNCATION BIAS WARNING", txt_biased)

        with self.assertRaises(ValueError):
            analyze_prematch_drops(self.dataset_records, score_source="invalid_source")

    # ------------------------------------------------------------------
    # 6. Consistency verification vs pipeline_state/quant_prematch_results.json
    # ------------------------------------------------------------------

    def _assert_metrics_match_quant(self, actual: Dict[str, Any], expected: Dict[str, Any], label: str) -> None:
        """Compare all canonical quantitative metric keys against `quant_prematch_results.json`."""
        int_keys = ("n_total", "win", "half_win", "push", "half_lose", "lose", "n_non_push")
        for k in int_keys:
            self.assertEqual(actual[k], expected[k], f"{label}.{k} mismatch")

        float_keys = (
            "effective_wins",
            "effective_win_rate_pct",
            "subbet_win_rate_pct",
            "strict_full_win_rate_non_push_pct",
            "strict_full_win_rate_total_pct",
            "any_win_rate_pct",
            "flat_stake_profit_units",
            "roi_yield_pct",
            "roi_non_push_pct",
            "avg_odds_5h",
            "avg_odds_10m",
            "avg_prob_novig_10m_pct",
            "avg_implied_breakeven_pct",
            "edge_eff_vs_novig_pp",
            "edge_subbet_vs_novig_pp",
            "brier_score_all",
            "brier_score_decided",
            "z_score_vs_50",
            "p_value_vs_50",
            "avg_delta_odds",
            "avg_pct_drop",
            "avg_delta_novig_pp",
        )
        for k in float_keys:
            if expected[k] is None:
                self.assertIsNone(actual[k], f"{label}.{k} expected None")
            else:
                self.assertAlmostEqual(actual[k], expected[k], places=2, msg=f"{label}.{k} mismatch")

        self.assertEqual(actual["effective_win_rate_ci95_pct"], expected["effective_win_rate_ci95_pct"], f"{label}.ci95")
        self.assertEqual(actual["any_win_rate_ci95_pct"], expected["any_win_rate_ci95_pct"], f"{label}.any_ci95")

    def test_exact_consistency_with_quant_prematch_results_json(self) -> None:
        """Verify module output matches `pipeline_state/quant_prematch_results.json` across Datasets A, B, and C."""
        mapping = [
            ("external_api", "dataset_A_external_api_ft", 5),
            ("all", "dataset_B_all_comparable", 15),
            ("1xbet_fallback", "dataset_C_fallback_m50", 15),
        ]
        for source, json_key, min_n in mapping:
            exp_ds = self.quant_expected[json_key]
            act_ds = analyze_prematch_drops(
                self.dataset_records,
                score_source=source,
                min_n_non_push=min_n,
            )
            self.assertEqual(act_ds["n_comparable"], exp_ds["n_comparable"], f"{source}.n_comparable")

            # Poin 1: giving_drop, receiving_drop, by_side, comparators, Z-test
            exp_p1 = exp_ds["poin1_movement_groups"]
            act_p1 = act_ds["poin1_movement_groups"]
            self._assert_metrics_match_quant(act_p1["giving_drop"], exp_p1["giving_drop"], f"{source}.giving_drop")
            self._assert_metrics_match_quant(act_p1["receiving_drop"], exp_p1["receiving_drop"], f"{source}.receiving_drop")
            self._assert_metrics_match_quant(
                act_p1["giving_drop_by_side"]["home_giving"],
                exp_p1["giving_drop_by_side"]["home_giving"],
                f"{source}.home_giving",
            )
            self._assert_metrics_match_quant(
                act_p1["receiving_drop_by_side"]["home_receiving"],
                exp_p1["receiving_drop_by_side"]["home_receiving"],
                f"{source}.home_receiving",
            )
            self.assertEqual(
                act_p1["comparison_giving_vs_receiving"],
                exp_p1["comparison_giving_vs_receiving"],
                f"{source}.comparison_giving_vs_receiving",
            )
            for comp_k in (
                "dnb_drop_combined",
                "both_drop_novig_strengthened",
                "unchanged_as_favorite",
                "unchanged_as_underdog",
                "both_rose_as_favorite",
                "both_rose_as_underdog",
            ):
                self._assert_metrics_match_quant(
                    act_p1["comparators"][comp_k],
                    exp_p1["comparators"][comp_k],
                    f"{source}.{comp_k}",
                )

            # Poin 2: delta_odds bins, pct_drop bins, and optimal Wilson LCB 95% ranges
            for grp in ("giving_drop", "receiving_drop"):
                exp_p2 = exp_ds["poin2_drop_magnitude_and_optimal_ranges"][grp]
                act_p2 = act_ds["poin2_drop_magnitude_and_optimal_ranges"][grp]

                for bin_k in ("bins_delta_odds", "bins_pct_drop", "bins_delta_novig_pp"):
                    self.assertEqual(len(act_p2[bin_k]), len(exp_p2[bin_k]))
                    for ab, eb in zip(act_p2[bin_k], exp_p2[bin_k]):
                        self.assertEqual(ab["bin_label"], eb["bin_label"])
                        self._assert_metrics_match_quant(ab, eb, f"{source}.{grp}.{bin_k}.{ab['bin_label']}")

                min_n_key = f"min_n_{min_n}"
                for opt_k in ("optimal_range_delta_odds", "optimal_range_pct_drop"):
                    exp_best = exp_p2[opt_k]["grid_best_by_min_n"][min_n_key]["best_by_wilson_lcb95"]
                    act_best = act_p2[opt_k]["best_by_wilson_lcb95"]
                    self.assertEqual(act_best["range_min"], exp_best["range_min"], f"{source}.{grp}.{opt_k}.min")
                    self.assertEqual(act_best["range_max"], exp_best["range_max"], f"{source}.{grp}.{opt_k}.max")
                    self.assertEqual(act_best["n_total"], exp_best["n_total"])
                    self.assertEqual(act_best["n_non_push"], exp_best["n_non_push"])
                    self.assertEqual(act_best["wilson_lcb95_pct"], exp_best["wilson_lcb95_pct"])
                    self.assertEqual(act_best["effective_win_rate_pct"], exp_best["effective_win_rate_pct"])
                    self.assertEqual(act_best["roi_yield_pct"], exp_best["roi_yield_pct"])

            # Poin 3: balance segmentation (PRE_5H, PRE_10M, balance_transition)
            exp_p3 = exp_ds["poin3_balance_segmentation"]
            act_p3 = act_ds["poin3_balance_segmentation"]
            for basis_k in (
                "by_pre_5h_main_balance_label",
                "by_pre_10m_main_balance_label",
                "by_balance_transition",
            ):
                for seg_k, exp_seg in exp_p3[basis_k].items():
                    act_seg = act_p3[basis_k][seg_k]
                    exp_n_comp = exp_seg.get("n_comparable_in_segment", exp_seg.get("n_comparable"))
                    self.assertEqual(act_seg["n_comparable_in_segment"], exp_n_comp)
                    self._assert_metrics_match_quant(
                        act_seg["giving_drop"],
                        exp_seg["giving_drop"],
                        f"{source}.{basis_k}.{seg_k}.giving_drop",
                    )
                    self._assert_metrics_match_quant(
                        act_seg["receiving_drop"],
                        exp_seg["receiving_drop"],
                        f"{source}.{basis_k}.{seg_k}.receiving_drop",
                    )

        # Paired M50 counterfactual audit on external_api
        act_m50 = analyze_prematch_drops(
            self.dataset_records,
            score_source="external_api",
            use_m50_score=True,
        )
        exp_m50 = self.quant_expected["m50_truncation_bias_audit"]["within_sample_counterfactual_external_api_n46"]
        self._assert_metrics_match_quant(
            act_m50["poin1_movement_groups"]["giving_drop"],
            exp_m50["giving_drop_M50"],
            "m50_counterfactual.giving_drop",
        )
        self._assert_metrics_match_quant(
            act_m50["poin1_movement_groups"]["receiving_drop"],
            exp_m50["receiving_drop_M50"],
            "m50_counterfactual.receiving_drop",
        )


class TestPrematchTrajectoryAnalysis(unittest.TestCase):
    """Unit & consistency tests for 3-Point Trajectory Analysis (`PRE_5H -> PRE_1H -> PRE_10M`)."""

    @classmethod
    def setUpClass(cls) -> None:
        root = Path(__file__).resolve().parent.parent
        cls.traj_dataset_path = root / "pipeline_state" / "dataset_prematch_trajectory.json"
        cls.traj_quant_path = root / "pipeline_state" / "quant_trajectory_results.json"
        cls.traj_records, cls.traj_meta = load_trajectory_dataset_from_json(cls.traj_dataset_path)
        cls.traj_all_records, _ = load_trajectory_dataset_from_json(
            cls.traj_dataset_path, include_excluded_fallback=True
        )
        cls.traj_quant_expected = json.loads(cls.traj_quant_path.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------
    # 1. Exact 3-point additivity & 3-point apple-to-apple line matching
    # ------------------------------------------------------------------

    def test_three_point_additivity_and_line_matching(self) -> None:
        """
        Verify exact 3-point additivity (`delta_5h_1h + delta_1h_10m == delta_5h_10m`
        and `delta_novig_5h_1h_pp + delta_novig_1h_10m_pp == delta_novig_5h_10m_pp`),
        main_line_shift additivity, and all 4 `line_match_category_3pt` categories.
        """
        repo = InMemoryRepository()
        base_match = {
            "home_team": "Alpha FC",
            "away_team": "Beta FC",
            "league_name": "Trajectory League",
            "kickoff_ts": "2026-11-22T15:00:00+00:00",
            "status": "finished",
            "final_score_home": 2,
            "final_score_away": 0,
            "score_source": "external_api",
            "tracking_state": {
                "last_score_home": 1,
                "last_score_away": 0,
                "ft_provider": "1xbet_results",
            },
        }

        def _row(
            cid: int,
            tag: str,
            ts: str,
            line: float,
            oh: float,
            oa: float,
            is_main: bool,
            lbl: str = "skewed",
        ) -> Dict[str, Any]:
            return {
                "const_id": cid,
                "checkpoint_tag": tag,
                "captured_at": ts,
                "handicap_line": line,
                "odds_home": oh,
                "odds_away": oa,
                "is_main_balanced": is_main,
                "market_balance_label": lbl,
                "market_source": "asian_hdp",
            }

        # Match 9001: exact_same_main_line_all_3 (monotonic_drop on Home -0.5)
        repo.upsert_match({**base_match, "const_id": 9001})
        repo.save_odds_snapshot_rows(
            [
                _row(9001, "PRE_5H", "2026-11-22T10:00:00+00:00", -0.5, 2.00, 1.84, True),
                _row(9001, "PRE_1H", "2026-11-22T14:00:00+00:00", -0.5, 1.92, 1.92, True),
                _row(9001, "PRE_30M", "2026-11-22T14:30:00+00:00", -0.5, 1.88, 1.96, True),
                _row(9001, "PRE_10M", "2026-11-22T14:50:00+00:00", -0.5, 1.83, 2.02, True),
            ]
        )

        # Match 9002: main_shifted_but_L5h_in_all_3 (main shifts -0.5 -> -0.75 -> -0.75)
        repo.upsert_match({**base_match, "const_id": 9002})
        repo.save_odds_snapshot_rows(
            [
                _row(9002, "PRE_5H", "2026-11-22T10:00:00+00:00", -0.5, 1.95, 1.88, True),
                _row(9002, "PRE_5H", "2026-11-22T10:00:00+00:00", -0.75, 2.20, 1.68, False),
                _row(9002, "PRE_1H", "2026-11-22T14:00:00+00:00", -0.75, 1.94, 1.90, True),
                _row(9002, "PRE_1H", "2026-11-22T14:00:00+00:00", -0.5, 1.85, 1.98, False),
                _row(9002, "PRE_10M", "2026-11-22T14:50:00+00:00", -0.75, 1.90, 1.94, True),
                _row(9002, "PRE_10M", "2026-11-22T14:50:00+00:00", -0.5, 1.85, 1.98, False),
            ]
        )

        # Match 9003: main_shifted_other_3pt_overlap_line (L_5h=-0.25 leaves PRE_10M; -0.5 overlaps all 3)
        repo.upsert_match({**base_match, "const_id": 9003})
        repo.save_odds_snapshot_rows(
            [
                _row(9003, "PRE_5H", "2026-11-22T10:00:00+00:00", -0.25, 1.90, 1.92, True),
                _row(9003, "PRE_5H", "2026-11-22T10:00:00+00:00", -0.5, 2.15, 1.72, False),
                _row(9003, "PRE_1H", "2026-11-22T14:00:00+00:00", -0.5, 1.95, 1.88, True),
                _row(9003, "PRE_10M", "2026-11-22T14:50:00+00:00", -0.75, 1.92, 1.90, True),
                _row(9003, "PRE_10M", "2026-11-22T14:50:00+00:00", -0.5, 1.80, 2.04, False),
            ]
        )

        # Match 9004: no_3pt_overlap_shifted_far (no common line across all 3)
        repo.upsert_match({**base_match, "const_id": 9004})
        repo.save_odds_snapshot_rows(
            [
                _row(9004, "PRE_5H", "2026-11-22T10:00:00+00:00", -0.5, 1.90, 1.92, True),
                _row(9004, "PRE_1H", "2026-11-22T14:00:00+00:00", -1.0, 1.90, 1.92, True),
                _row(9004, "PRE_10M", "2026-11-22T14:50:00+00:00", -1.5, 1.90, 1.92, True),
            ]
        )

        recs, meta = load_trajectory_dataset_from_repository(repo, score_source="external_api")
        self.assertEqual(len(recs), 4)
        self.assertEqual(meta["comparable_3pt"], 3)
        by_id = {r["const_id"]: r for r in recs}

        self.assertEqual(by_id[9001]["line_match_category_3pt"], "exact_same_main_line_all_3")
        self.assertTrue(by_id[9001]["is_comparable_4pt_with_30m"])
        self.assertEqual(by_id[9001]["trajectory_pattern"], "monotonic_drop")

        self.assertEqual(by_id[9002]["line_match_category_3pt"], "main_shifted_but_L5h_in_all_3")
        self.assertEqual(by_id[9002]["ref_handicap_line"], -0.5)
        self.assertEqual(by_id[9002]["trajectory_pattern"], "early_drop_hold")
        self.assertEqual(by_id[9002]["main_line_shift_pattern"], "early_shift_only")

        self.assertEqual(by_id[9003]["line_match_category_3pt"], "main_shifted_other_3pt_overlap_line")
        self.assertEqual(by_id[9003]["ref_handicap_line"], -0.5)
        self.assertFalse(by_id[9003]["is_comparable_on_L5h"])
        self.assertEqual(by_id[9003]["main_line_shift_pattern"], "two_stage_same_dir")

        self.assertEqual(by_id[9004]["line_match_category_3pt"], "no_3pt_overlap_shifted_far")
        self.assertFalse(by_id[9004]["is_comparable_3pt"])
        self.assertEqual(by_id[9004]["movement_group"], "no_3pt_overlap_line_shift")
        self.assertAlmostEqual(
            by_id[9004]["main_line_shift_5h_1h"] + by_id[9004]["main_line_shift_1h_10m"],
            by_id[9004]["main_line_shift_5h_10m"],
            places=9,
        )

        # Verify exact additivity on synthetic + full 420 production comparable matches
        for rec in list(by_id.values()) + self.traj_records:
            self.assertAlmostEqual(
                rec["main_line_shift_5h_1h"] + rec["main_line_shift_1h_10m"],
                rec["main_line_shift_5h_10m"],
                places=9,
            )
            if not rec["is_comparable_3pt"]:
                continue
            for side in ("home", "away"):
                self.assertAlmostEqual(
                    rec[f"delta_5h_1h_{side}"] + rec[f"delta_1h_10m_{side}"],
                    rec[f"delta_5h_10m_{side}"],
                    places=9,
                    msg=f"delta odds additivity failed for const_id={rec['const_id']} side={side}",
                )
                self.assertAlmostEqual(
                    rec[f"delta_novig_5h_1h_{side}_pp"] + rec[f"delta_novig_1h_10m_{side}_pp"],
                    rec[f"delta_novig_5h_10m_{side}_pp"],
                    places=9,
                    msg=f"delta novig additivity failed for const_id={rec['const_id']} side={side}",
                )
            if rec.get("early_share_of_total_drop") is not None:
                self.assertAlmostEqual(
                    rec["early_share_of_total_drop"] + rec["late_share_of_total_drop"],
                    1.0,
                    places=3,
                )

    # ------------------------------------------------------------------
    # 2. Exhaustive 4-pattern trajectory partition & subtypes
    # ------------------------------------------------------------------

    def test_four_trajectory_patterns_partition_and_subtypes(self) -> None:
        """Verify 4 trajectory patterns, 2 late_lineup subtypes, and exhaustive N=420 partition."""
        self.assertEqual(classify_trajectory_pattern(2.00, 1.90, 1.80), ("monotonic_drop", "monotonic_drop"))
        self.assertEqual(classify_trajectory_pattern(2.00, 1.85, 1.85), ("early_drop_hold", "early_drop_hold"))
        self.assertEqual(
            classify_trajectory_pattern(2.00, 2.00, 1.88),
            ("late_lineup_drop", "late_lineup_drop_from_flat"),
        )
        self.assertEqual(
            classify_trajectory_pattern(2.00, 2.06, 1.92),
            ("late_lineup_drop", "late_lineup_drop_after_early_rise"),
        )
        self.assertEqual(
            classify_trajectory_pattern(2.00, 1.80, 1.88),
            ("early_drop_rebound", "early_drop_rebound"),
        )
        self.assertEqual(classify_trajectory_pattern(1.90, 1.92, 1.98), ("net_rose", "net_rose"))
        self.assertEqual(classify_trajectory_pattern(1.90, 1.85, 1.90), ("net_unchanged", "net_unchanged"))

        # Main-line shift patterns
        self.assertEqual(classify_main_line_shift_pattern(0.0, 0.0), "no_shift")
        self.assertEqual(classify_main_line_shift_pattern(-0.25, 0.0), "early_shift_only")
        self.assertEqual(classify_main_line_shift_pattern(0.0, 0.25), "late_shift_only")
        self.assertEqual(classify_main_line_shift_pattern(-0.25, -0.25), "two_stage_same_dir")
        self.assertEqual(classify_main_line_shift_pattern(-0.25, 0.25), "shift_rebound_opposite")

        # Exhaustive partition verification across production dataset (N=420)
        rep = analyze_prematch_trajectories(self.traj_records, score_source="external_api")
        traj = rep["point1_perspectives"]["trajectories_3pt"]

        # giving_drop: 29 + 25 + 51 + 14 = 119; active_late=80, early_only=39
        g_counts = [traj["giving_drop"][p]["follow"]["n_total"] for p in TRAJECTORY_PATTERNS]
        self.assertEqual(g_counts, [29, 25, 51, 14])
        self.assertEqual(sum(g_counts), 119)
        self.assertEqual(traj["giving_drop"]["active_late"]["follow"]["n_total"], 80)
        self.assertEqual(traj["giving_drop"]["early_only"]["follow"]["n_total"], 39)
        self.assertEqual(
            traj["giving_drop"]["late_lineup_drop_from_flat"]["follow"]["n_total"]
            + traj["giving_drop"]["late_lineup_drop_after_early_rise"]["follow"]["n_total"],
            51,
        )

        # receiving_drop: 20 + 26 + 55 + 16 = 117; active_late=75, early_only=42
        r_counts = [traj["receiving_drop"][p]["follow"]["n_total"] for p in TRAJECTORY_PATTERNS]
        self.assertEqual(r_counts, [20, 26, 55, 16])
        self.assertEqual(sum(r_counts), 117)
        self.assertEqual(traj["receiving_drop"]["active_late"]["follow"]["n_total"], 75)
        self.assertEqual(traj["receiving_drop"]["early_only"]["follow"]["n_total"], 42)

        # dnb_drop: 7 + 8 + 22 + 4 = 41
        d_counts = [traj["dnb_drop"][p]["follow"]["n_total"] for p in TRAJECTORY_PATTERNS]
        self.assertEqual(d_counts, [7, 8, 22, 4])
        self.assertEqual(sum(d_counts), 41)

    # ------------------------------------------------------------------
    # 3. Exact consistency vs pipeline_state/quant_trajectory_results.json
    # ------------------------------------------------------------------

    def _assert_traj_metric_matches(
        self, actual: Dict[str, Any], expected: Dict[str, Any], label: str
    ) -> None:
        self.assertEqual(actual["n_total"], expected["n_total"], f"{label}.n_total")
        self.assertEqual(actual["n_non_push"], expected["n_dec"], f"{label}.n_non_push")
        self.assertEqual(actual["win"], expected["counts"]["win"], f"{label}.win")
        self.assertEqual(actual["half_win"], expected["counts"]["half_win"], f"{label}.half_win")
        self.assertEqual(actual["push"], expected["counts"]["push"], f"{label}.push")
        self.assertEqual(actual["half_lose"], expected["counts"]["half_lose"], f"{label}.half_lose")
        self.assertEqual(actual["lose"], expected["counts"]["lose"], f"{label}.lose")
        self.assertEqual(
            actual["effective_win_rate_pct"], expected["eff_wr_pct"], f"{label}.eff_wr_pct"
        )
        self.assertEqual(
            actual["effective_win_rate_ci95_pct"], expected["wilson_ci95"], f"{label}.wilson_ci95"
        )
        self.assertEqual(actual["roi_yield_pct"], expected["roi_pct"], f"{label}.roi_pct")
        self.assertAlmostEqual(
            actual["flat_stake_profit_units"], expected["profit_u"], places=4, msg=f"{label}.profit"
        )
        self.assertEqual(actual["brier_score_all"], expected["brier_all"], f"{label}.brier_all")

    def test_exact_consistency_with_quant_trajectory_results_json(self) -> None:
        """Verify 0 discrepancies between `analyze_prematch_trajectories` and `quant_trajectory_results.json`."""
        rep = analyze_prematch_trajectories(
            self.traj_records,
            score_source="external_api",
            min_n_non_push=20,
        )
        q = self.traj_quant_expected

        self.assertEqual(rep["n_all_3pt"], q["metadata"]["n_all_3pt_external_api"])
        self.assertEqual(rep["n_comparable_3pt"], q["metadata"]["n_comparable_3pt"])
        self.assertEqual(rep["n_comparable_on_L5h"], q["metadata"]["n_comparable_on_L5h"])
        self.assertEqual(
            rep["n_non_comparable_extreme_shift"], q["metadata"]["n_non_comparable_extreme_shift"]
        )

        # Counterfactual M50 vs FT
        for grp in ("giving_drop", "receiving_drop", "unchanged_as_favorite", "unchanged_as_underdog"):
            self._assert_traj_metric_matches(
                rep["counterfactual_m50_vs_ft"][grp]["ft"],
                q["counterfactual_m50_vs_ft_420"][grp]["ft"],
                f"cf.{grp}.ft",
            )
            self._assert_traj_metric_matches(
                rep["counterfactual_m50_vs_ft"][grp]["m50"],
                q["counterfactual_m50_vs_ft_420"][grp]["m50"],
                f"cf.{grp}.m50",
            )

        # Perspectives A, strict L5h, B (@10m & @1h), C (Segmen 2)
        persp_map = [
            ("cumulative_5h_10m", "A_cumulative_5h_10m_at_10m_odds"),
            ("strict_L5h_cumulative", "A_sensitivity_strict_L5h_408"),
            ("segment1_5h_1h_at_10m_odds", "B_segment1_5h_1h_at_10m_odds"),
            ("segment1_5h_1h_at_1h_odds", "B_segment1_5h_1h_at_1h_odds"),
            ("segment2_1h_10m", "C_segment2_1h_10m_at_10m_odds"),
        ]
        for act_k, exp_k in persp_map:
            for grp in (
                "giving_drop",
                "giving_drop_home",
                "giving_drop_away",
                "giving_drop_fade",
                "receiving_drop",
                "receiving_drop_home",
                "receiving_drop_away",
                "receiving_drop_fade",
                "dnb_drop",
                "both_drop_novig_up",
                "unchanged_as_favorite",
                "unchanged_as_underdog",
            ):
                self._assert_traj_metric_matches(
                    rep["point1_perspectives"][act_k][grp],
                    q["point1_perspectives"][exp_k][grp],
                    f"{act_k}.{grp}",
                )

        # 4 Trajectory Patterns + active_late / early_only / non_rebounding
        for grp in ("giving_drop", "receiving_drop", "dnb_drop"):
            for pat_a, pat_q in (
                ("monotonic_drop", "monotonic_drop"),
                ("early_drop_hold", "early_drop_hold"),
                ("late_lineup_drop", "late_lineup_drop"),
                ("early_drop_rebound", "early_drop_rebound"),
                ("active_late", "active_late_drop_monotonic_plus_late"),
                ("early_only", "early_only_hold_plus_rebound"),
                ("non_rebounding_drop", "non_rebounding_drop"),
            ):
                qnode = q["point1_perspectives"]["D_trajectories_3pt"][grp][pat_q]
                for sub in ("follow", "fade", "home", "away"):
                    if sub in qnode:
                        self._assert_traj_metric_matches(
                            rep["point1_perspectives"]["trajectories_3pt"][grp][pat_a][sub],
                            qnode[sub],
                            f"traj.{grp}.{pat_a}.{sub}",
                        )

        # Non-comparable extreme shift (N=6)
        self._assert_traj_metric_matches(
            rep["point1_perspectives"]["non_comparable_extreme_shift"]["follow_strengthened_on_10m_line"],
            q["point1_perspectives"]["E_non_comparable_6_extreme_shift"]["follow_strengthened_on_10m_line"],
            "extreme.follow",
        )
        self._assert_traj_metric_matches(
            rep["point1_perspectives"]["non_comparable_extreme_shift"]["fade_strengthened_on_10m_line"],
            q["point1_perspectives"]["E_non_comparable_6_extreme_shift"]["fade_strengthened_on_10m_line"],
            "extreme.fade",
        )

        # Optimal grid ranges (n_min=20)
        for p_act, p_q in (
            ("cumulative_5h_10m", "cumulative_5h_10m"),
            ("segment1_5h_1h", "segment1_5h_1h_at_10m_odds"),
            ("segment2_1h_10m", "segment2_1h_10m"),
        ):
            for grp in ("giving_drop", "receiving_drop"):
                for ok, qok in (
                    ("optimal_delta_odds", "optimal_delta"),
                    ("optimal_pct_drop", "optimal_pct"),
                    ("optimal_delta_novig_pp", "optimal_novig"),
                ):
                    a_best = rep["point2_bins_and_optimal_ranges"][p_act][grp][ok]["best_by_wilson_lcb95"]
                    e_best = q["point2_bins_and_optimal_ranges"][p_q][grp][qok]["n_min_20"]["grid"]
                    self.assertEqual([a_best["range_min"], a_best["range_max"]], e_best["range"])
                    self.assertEqual(a_best["effective_win_rate_pct"], e_best["eff_wr_pct"])
                    self.assertAlmostEqual(a_best["flat_stake_profit_units"], e_best["profit_u"], places=4)
                    self.assertAlmostEqual(a_best["roi_yield_pct"], e_best["roi_pct"], delta=0.015)

        # Candidate strategies (Structural & Exploratory Grid)
        cands_by_name = {
            c["name"]: c["metrics"]
            for c in (
                rep["point4_additional_signal_factors"]["structural_candidates"]
                + rep["point4_additional_signal_factors"]["exploratory_grid_candidates"]
            )
        }
        q_cands = q["point4_additional_signal_factors"]["candidate_signals_and_fades_summary"]
        for name, exp_m in q_cands.items():
            if name in cands_by_name:
                self._assert_traj_metric_matches(cands_by_name[name], exp_m, f"cand.{name}")

    # ------------------------------------------------------------------
    # 4. Activation of all 4 Mandatory QA Guardrails
    # ------------------------------------------------------------------

    def test_four_mandatory_qa_guardrails_trajectory(self) -> None:
        """
        Verify activation of all 4 QA guardrails (`03_validasi_qa.md` §6.5):
          1. Strict FT 90' default & `M50 TRUNCATION BIAS WARNING` isolation.
          2. `STRUCTURAL_CANDIDATE` vs `EXPLORATORY_GRID_RANGE` & `overfit_risk_warning` (N < 1,000).
          3. `BALANCED_MARKET_EFFICIENCY_WARNING` on `balanced->balanced` / `b->b->b`.
          4. Home vs Away segmentation & Fading metrics (`fade_roi_pct`, `fade_eff_win_rate_pct`).
        """
        # Guardrail #2 unit thresholds
        g_grid_low = evaluate_overfit_risk_guardrail(SIGNAL_CLASS_EXPLORATORY_GRID, total_external_api_count=426)
        self.assertTrue(g_grid_low["overfit_risk_warning"])
        self.assertEqual(g_grid_low["signal_class"], SIGNAL_CLASS_EXPLORATORY_GRID)
        self.assertEqual(g_grid_low["overfit_risk_warning_badge"], OVERFIT_RISK_WARNING_BADGE)

        # QA §8.5 Mandat 2: hard-lock overfit_risk_warning=True on EXPLORATORY_GRID_RANGE
        # even when N >= 1,000, unless prospective_multiweek_oos_validated=True.
        g_grid_n1000_locked = evaluate_overfit_risk_guardrail(
            SIGNAL_CLASS_EXPLORATORY_GRID, total_external_api_count=MIN_OOS_VALIDATION_SAMPLE
        )
        self.assertTrue(g_grid_n1000_locked["overfit_risk_warning"])
        self.assertEqual(g_grid_n1000_locked["overfit_risk_warning_badge"], OVERFIT_RISK_WARNING_BADGE)

        g_grid_oos_ok = evaluate_overfit_risk_guardrail(
            SIGNAL_CLASS_EXPLORATORY_GRID,
            total_external_api_count=MIN_OOS_VALIDATION_SAMPLE,
            prospective_multiweek_oos_validated=True,
        )
        self.assertFalse(g_grid_oos_ok["overfit_risk_warning"])
        self.assertIsNone(g_grid_oos_ok["overfit_risk_warning_badge"])

        g_struct = evaluate_overfit_risk_guardrail(SIGNAL_CLASS_STRUCTURAL, total_external_api_count=426)
        self.assertFalse(g_struct["overfit_risk_warning"])
        self.assertEqual(g_struct["signal_class"], SIGNAL_CLASS_STRUCTURAL)

        # Guardrail #3 unit checks
        self.assertEqual(
            evaluate_market_efficiency_guardrail("balanced->balanced", "follow_giving_drop"),
            BALANCED_MARKET_EFFICIENCY_WARNING,
        )
        self.assertEqual(
            evaluate_market_efficiency_guardrail("balanced->balanced->balanced", "follow_giving_drop"),
            BALANCED_MARKET_EFFICIENCY_WARNING,
        )
        self.assertIsNone(evaluate_market_efficiency_guardrail("skewed->skewed", "follow_giving_drop"))
        self.assertIsNone(evaluate_market_efficiency_guardrail("balanced->balanced", "fade_receiving_drop"))

        # Full trajectory report on external_api (N=426)
        rep_ft = analyze_prematch_trajectories(self.traj_records, score_source="external_api")
        self.assertIsNone(rep_ft["m50_truncation_bias_warning"])
        self.assertFalse(rep_ft["sample_size_warning"])  # 426 >= 150
        self.assertTrue(rep_ft["overfit_risk_warning"])  # 426 < 1000
        self.assertEqual(rep_ft["overfit_risk_warning_badge"], OVERFIT_RISK_WARNING_BADGE)
        self.assertEqual(rep_ft["counterfactual_m50_vs_ft"]["diagnostic_warning"], M50_BIAS_WARNING_BANNER)

        # Verify grid-scanned optimal ranges carry EXPLORATORY_GRID_RANGE & overfit_risk_warning=True
        opt_s2 = rep_ft["point2_bins_and_optimal_ranges"]["segment2_1h_10m"]["giving_drop"]["optimal_delta_odds"]
        self.assertEqual(opt_s2["signal_class"], SIGNAL_CLASS_EXPLORATORY_GRID)
        self.assertTrue(opt_s2["overfit_risk_warning"])
        self.assertTrue(opt_s2["best_by_wilson_lcb95"]["overfit_risk_warning"])

        # Verify separated candidate classes
        p4 = rep_ft["point4_additional_signal_factors"]
        self.assertTrue(len(p4["structural_candidates"]) >= 5)
        self.assertTrue(len(p4["exploratory_grid_candidates"]) >= 5)
        for cand in p4["structural_candidates"]:
            self.assertEqual(cand["signal_class"], SIGNAL_CLASS_STRUCTURAL)
            self.assertFalse(cand["overfit_risk_warning"])
        for cand in p4["exploratory_grid_candidates"]:
            self.assertEqual(cand["signal_class"], SIGNAL_CLASS_EXPLORATORY_GRID)
            self.assertTrue(cand["overfit_risk_warning"])

        # Guardrail #3 in balance segmentation
        p3 = rep_ft["point3_balance_segmentation"]
        self.assertEqual(
            p3["transition_2pt"]["balanced->balanced"]["market_efficiency_warning"],
            BALANCED_MARKET_EFFICIENCY_WARNING,
        )
        self.assertIsNone(p3["transition_2pt"]["skewed->skewed"]["market_efficiency_warning"])
        self.assertEqual(
            p3["transition_3pt"]["balanced->balanced->balanced"]["market_efficiency_warning"],
            BALANCED_MARKET_EFFICIENCY_WARNING,
        )

        # Guardrail #4: Home vs Away & Fading metrics populated
        s2_rec_away = p4["home_vs_away_summary"]["segment2_1h_10m"]["receiving_drop_away"]
        self.assertEqual(s2_rec_away["fade_eff_win_rate_pct"], 57.69)
        self.assertEqual(s2_rec_away["fade_roi_pct"], 18.57)
        self.assertEqual(
            rep_ft["point1_perspectives"]["trajectories_3pt"]["giving_drop"]["early_drop_hold"]["fade_roi_pct"],
            21.74,
        )

        # Terminal report renders all guardrail headers cleanly
        txt_ft = format_trajectory_terminal_report(rep_ft, source_label="UnitTest")
        self.assertIn("STRUCTURAL_CANDIDATE", txt_ft)
        self.assertIn("EXPLORATORY_GRID_RANGE", txt_ft)
        self.assertIn("BALANCED_MARKET_EFFICIENCY_WARNING", txt_ft)
        self.assertIn("Fade ROI%", txt_ft)
        self.assertIn("M50 TRUNCATION BIAS DIAGNOSTIC ONLY", txt_ft)

        # Guardrail #1: M50 warning activates on `all` and `1xbet_fallback`
        for src in ("all", "1xbet_fallback"):
            rep_fb = analyze_prematch_trajectories(self.traj_all_records, score_source=src)
            self.assertEqual(rep_fb["m50_truncation_bias_warning"], M50_BIAS_WARNING_BANNER)
            txt_fb = format_trajectory_terminal_report(rep_fb)
            self.assertIn("M50 TRUNCATION BIAS WARNING", txt_fb)


if __name__ == "__main__":
    unittest.main()
