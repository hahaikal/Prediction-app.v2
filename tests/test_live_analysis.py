"""
Comprehensive 100% Offline Unit Test Suite for Live Match Asian Handicap Analysis
(`src/analysis/live_analysis.py` & `src/analysis/__init__.py`).

Verifies all 10 Mandatory QA Audit Requirements (`pipeline_state/03_validasi_qa.md`
§11.6.B) with ZERO Supabase/network calls:
  1. Formula A (`settle_asian_handicap_outcome`) parity vs independent two-half-bet
     split + side-by-side `EffWR`, unbiased `SubbetWR`, `ROI`, `Brier`, `MaxDD`, `HHI`,
     `Leave-Top-2-Out`, and `LBDO`.
  2. Strict null-guards (`match_minute = None` incl. `const_id = 396715177`, missing
     `tabloStats`/`overUnder`/`LIVE_HT`) and anomaly isolation (`40` `GOAL_1_INSTANT`
     unsynced, `15` score-reversal anomalies, iso-margin pole guard & IEEE-754 `1e-9`).
  3. 5-Tier QA classification & hard-locked warning flags (`overfit_risk_warning`,
     `data_snooping_warning`, `double_cliff_warning`, `line_shift_sensitive_warning`,
     `low_sample_warning`, `execution_profile` / `execution_latency_tier`), plus
     Pillar L4 locked strictly to `DIAGNOSTIC_RESEARCH_ONLY`.
  4. Zero-deviation offline parity against `pipeline_state/dataset_live_full.json`
     and `pipeline_state/quant_live_results.json` across all 22 Master Live v1
     strategies, 4 Avoidance Guardrails (`ANTI_L1`–`ANTI_L4`), Pillar L2 pooled
     `drop_vs_rise`, Pillar L3 dislocation calibration (`alpha* = 0.87`), 4-way
     `non_quarter_line` forensic breakdown, Pure Post-v3 OOS split (`691` matches),
     execution slippage simulator, and Core Portfolios (`P_STABLE_M20`, `P_CORE_3`,
     `P_CORE_4`, `P_CONFLUENCE_5`).
  5. Offline CLI execution (`--input-json`) exit code 0 and formatted output.
"""

from __future__ import annotations

import copy
import io
import json
import socket
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import src.analysis as analysis_pkg
from src.analysis.live_analysis import (
    EXEC_TIER_HUMAN_STABLE,
    EXEC_TIER_LATENCY_MODERATE_EVENT,
    EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL,
    LINE_STRATA_4WAY,
    LIVE_ANTI_SIGNAL_SPECS,
    LIVE_CORE_PORTFOLIO_DEFS,
    LIVE_SETTLEMENT_CONVENTION,
    LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL,
    LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED,
    LIVE_SIGNAL_CLASS_EXPLORATORY_GRID,
    LIVE_SIGNAL_CLASS_STRUCTURAL_CANDIDATE,
    LIVE_SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED,
    LIVE_STRATEGY_SPECS,
    PILLAR_L4_STATUS_DIAGNOSTIC,
    VALID_EXECUTION_LATENCY_TIERS,
    VALID_LIVE_SIGNAL_CLASSES,
    analyze_live_matches,
    analyze_non_quarter_forensic_breakdown,
    analyze_pillar_l1,
    analyze_pillar_l2,
    analyze_pillar_l3,
    audit_live_population_and_anomalies,
    build_pillar_l4_diagnostic_metadata,
    calibrate_dislocation_alpha_discovery,
    classify_handicap_line_stratum,
    compute_bh_fdr,
    compute_live_rest_of_match_line,
    compute_live_segment_drop_vs_rise,
    evaluate_live_avoidance_guardrails,
    evaluate_live_bets,
    evaluate_live_portfolio,
    evaluate_live_strategy_for_match,
    evaluate_master_live_strategies,
    format_live_terminal_report,
    get_live_strategy_spec,
    get_safe_match_minute,
    is_checkpoint_score_synced,
    is_non_quarter_line,
    is_pure_post_v3_oos_match,
    load_live_dataset_from_json,
    main as live_cli_main,
    resolve_live_match_portfolio,
    settle_live_asian_handicap_two_half_bet_split,
    settle_live_bet,
    simulate_live_execution_slippage,
)
from src.rules.base import settle_asian_handicap_outcome

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LIVE_DATASET_PATH = PROJECT_ROOT / "pipeline_state" / "dataset_live_full.json"
QUANT_LIVE_RESULTS_PATH = PROJECT_ROOT / "pipeline_state" / "quant_live_results.json"


def _forbid_network(*args, **kwargs):
    raise AssertionError("Network access is strictly forbidden in offline Live analysis tests!")


class TestLiveFormulaASettlementAndMetrics(unittest.TestCase):
    """Unit tests for Formula A settlement, metrics, and drop_vs_rise numerical guards."""

    def test_formula_a_matches_two_half_bet_split_exhaustively(self) -> None:
        lines = [round(-3.5 + 0.25 * i, 2) for i in range(29)]
        for side in ("home", "away"):
            for line in lines:
                for ft_h in range(5):
                    for ft_a in range(5):
                        canon = settle_asian_handicap_outcome(side, line, ft_h, ft_a)
                        split = settle_live_asian_handicap_two_half_bet_split(side, line, ft_h, ft_a)
                        self.assertEqual(
                            canon,
                            split,
                            f"Mismatch for side={side}, line={line}, FT={ft_h}-{ft_a}",
                        )

    def test_formula_a_full_match_vs_formula_b_reset_distinction(self) -> None:
        # At live 1-0 with L_live_home = -1.25 (Formula A), FT=1-0 means:
        # Home effective diff = (1-0) + (-1.25) = -0.25 -> half_lose (NOT lose as Formula B would give)
        # Away effective diff = (0-1) - (-1.25) = +0.25 -> half_win (NOT win as Formula B would give)
        self.assertEqual(settle_asian_handicap_outcome("home", -1.25, 1, 0), "half_lose")
        self.assertEqual(settle_asian_handicap_outcome("away", -1.25, 1, 0), "half_win")
        self.assertEqual(compute_live_rest_of_match_line(-1.25, 1, 0), -0.25)

    def test_eff_wr_vs_subbet_wr_and_empty_or_push_only_safety(self) -> None:
        empty = evaluate_live_bets([], include_concentration=True)
        self.assertEqual(empty["n_total"], 0)
        self.assertIsNone(empty["eff_wr_pct"])
        self.assertIsNone(empty["subbet_wr_pct"])
        self.assertIsNone(empty["roi_pct"])
        self.assertEqual(empty["eff_ci95_pct"], [None, None])
        self.assertIsNone(empty["league_hhi"])

        push_only = evaluate_live_bets(
            [{"outcome": "push", "pnl": 0.0, "odds": 1.90, "prob_novig": 0.50, "league_name": "L1", "kickoff_date_wib": "2026-11-29"}],
            include_concentration=True,
        )
        self.assertEqual(push_only["n_total"], 1)
        self.assertEqual(push_only["n_non_push"], 0)
        self.assertIsNone(push_only["eff_wr_pct"])
        self.assertIsNone(push_only["subbet_wr_pct"])
        self.assertEqual(push_only["roi_pct"], 0.0)

        # Quarter-line example: 1 half_win + 1 half_lose -> EffWR = 25.0%, SubbetWR = 50.0%
        q_bets = [
            {"outcome": "half_win", "pnl": 0.45, "odds": 1.90, "prob_novig": 0.50},
            {"outcome": "half_lose", "pnl": -0.50, "odds": 1.90, "prob_novig": 0.50},
        ]
        ev = evaluate_live_bets(q_bets)
        self.assertEqual(ev["eff_wr_pct"], 25.0)
        self.assertEqual(ev["subbet_wr_pct"], 50.0)
        self.assertEqual(ev["edge_subbet_vs_novig_pp"], 0.0)

    def test_live_segment_drop_vs_rise_iso_margin_guard_and_ieee754(self) -> None:
        # Exact IEEE-754 boundary: 0.09 - 0.08 = 0.010000000000000009 -> must be equal_sym
        seg_ieee = {
            "segment_key": "m1_to_m10",
            "movement_group": "giving_drop",
            "dropped_side": "home",
            "odds_home_start": 1.90,
            "odds_home_end": 1.82,
            "odds_away_start": 1.90,
            "odds_away_end": 1.99,
        }
        dvr_ieee = compute_live_segment_drop_vs_rise(seg_ieee, eps=0.01)
        self.assertTrue(dvr_ieee["is_eligible_single_side_drop"])
        self.assertEqual(dvr_ieee["drop_rise_pattern_eps010"], "equal_sym")

        # Iso-margin pole singularity: 1/1.05 + 1/50.0 - 1/1.01 < 0 -> must return None safely
        seg_pole = {
            "segment_key": "g1_inst_to_p10",
            "movement_group": "giving_drop",
            "dropped_side": "home",
            "odds_home_start": 1.05,
            "odds_home_end": 1.01,
            "odds_away_start": 50.0,
            "odds_away_end": 65.0,
        }
        dvr_pole = compute_live_segment_drop_vs_rise(seg_pole, eps=0.01)
        self.assertTrue(dvr_pole["is_eligible_single_side_drop"])
        self.assertIsNone(dvr_pole["expected_opp_rise_iso_margin"])
        self.assertIsNone(dvr_pole["harmonic_asymmetry_diff"])
        self.assertIsNone(dvr_pole["margin_driven_asymmetry_diff"])

        # Both-side drop must be strictly isolated
        seg_both = {
            "segment_key": "m1_to_m10",
            "movement_group": "both_drop",
            "dropped_side": None,
            "odds_home_start": 1.90,
            "odds_home_end": 1.85,
            "odds_away_start": 1.90,
            "odds_away_end": 1.85,
        }
        dvr_both = compute_live_segment_drop_vs_rise(seg_both, eps=0.01)
        self.assertFalse(dvr_both["is_eligible_single_side_drop"])

    def test_line_stratum_classification(self) -> None:
        self.assertEqual(classify_handicap_line_stratum(-1.0, "std_hdp"), "int_00_std_hdp")
        self.assertEqual(classify_handicap_line_stratum(0.0, "std_hdp"), "int_00_std_hdp")
        self.assertEqual(classify_handicap_line_stratum(-0.5, "std_hdp"), "half_50_std_hdp")
        self.assertEqual(classify_handicap_line_stratum(-0.5, "synthetic_0.5"), "half_50_synthetic_0.5")
        self.assertEqual(classify_handicap_line_stratum(-0.75, "asian_hdp"), "quarter_25_75_asian_hdp")
        self.assertTrue(is_non_quarter_line(-1.5))
        self.assertFalse(is_non_quarter_line(-1.25))


class TestLiveNullGuardsClassificationAndExports(unittest.TestCase):
    """Unit tests for QA Mandates 2, 3, 4, 7, 8, 9 & lazy package re-exports."""

    def test_null_guards_for_missing_minute_tablo_ou_and_ht(self) -> None:
        synthetic_dirty = {
            "const_id": 999999001,
            "league_name": "Synthetic Dirty League",
            "kickoff_wib": "2026-11-30T20:00:00+07:00",
            "kickoff_date_wib": "2026-11-30",
            "day_type": "normal_day",
            "live_split": "holdout_oos",
            "final_score_home": 1,
            "final_score_away": 1,
            "first_goal_minute": None,
            "has_live_score_reversal_anomaly": False,
            "prematch_summary": {
                "pre_10m_main_balance_label": "skewed",
                "prematch_favorite_side": "home",
                "alert_decision": "NO_SIGNAL",
                "alert_predicted_side": None,
            },
            "checkpoints": {
                "LIVE_M1": {
                    "phase": "live",
                    "match_minute": None,
                    "live_margin_tier": "std_live_5_6",
                    "main_line": {"handicap_line": -0.5, "odds_home": 1.90, "odds_away": 1.90, "prob_home_novig": 0.50, "market_source": "std_hdp"},
                    "score_context": {"leading_side": None, "match_state_role": "Fav_Drawing_0-0"},
                    "live_stats_features": {"has_tablo_stats": False, "has_over_under": False},
                },
                "GOAL_1_INSTANT": {
                    "phase": "live",
                    "match_minute": None,
                    "live_margin_tier": "elevated_6_7",
                    "main_line": {"handicap_line": -1.5, "odds_home": 1.85, "odds_away": 1.90, "prob_home_novig": 0.506, "market_source": "std_hdp"},
                    "score_context": {
                        "leading_side": "home",
                        "leading_role": "prematch_fav",
                        "is_score_synced_with_goal_tag": True,
                        "line_dislocation_home": None,
                    },
                    "live_stats_features": None,
                },
            },
            "live_segments": {},
        }
        self.assertIsNone(get_safe_match_minute(synthetic_dirty, synthetic_dirty["checkpoints"]["GOAL_1_INSTANT"]))
        self.assertEqual(get_safe_match_minute(synthetic_dirty, synthetic_dirty["checkpoints"]["GOAL_1_INSTANT"], default=0), 0)

        # Must NEVER raise TypeError / KeyError on any of the 22 strategies or 4 anti-signals
        for spec in LIVE_STRATEGY_SPECS:
            res = evaluate_live_strategy_for_match(synthetic_dirty, spec["strategy_id"])
            self.assertIsNone(res)
        self.assertEqual(evaluate_live_avoidance_guardrails(synthetic_dirty), [])

        # Unsynced GOAL_1_INSTANT must be strictly ignored even when minute >= 16
        unsynced = copy.deepcopy(synthetic_dirty)
        unsynced["checkpoints"]["GOAL_1_INSTANT"]["match_minute"] = 35
        unsynced["checkpoints"]["GOAL_1_INSTANT"]["score_context"]["is_score_synced_with_goal_tag"] = False
        self.assertFalse(is_checkpoint_score_synced(unsynced["checkpoints"]["GOAL_1_INSTANT"]))
        self.assertIsNone(evaluate_live_strategy_for_match(unsynced, "LIVE_S01"))
        self.assertIsNone(evaluate_live_strategy_for_match(unsynced, "LIVE_S03"))
        self.assertEqual(evaluate_live_avoidance_guardrails(unsynced), [])

    def test_five_tier_qa_classification_and_hard_locked_flags(self) -> None:
        self.assertEqual(len(LIVE_STRATEGY_SPECS), 22)
        self.assertEqual(len(LIVE_ANTI_SIGNAL_SPECS), 4)
        self.assertEqual(len(VALID_LIVE_SIGNAL_CLASSES), 5)

        confirmed = {s["short_id"] for s in LIVE_STRATEGY_SPECS if s["signal_class"] == LIVE_SIGNAL_CLASS_STRUCTURAL_OOS_CONFIRMED}
        self.assertEqual(confirmed, {"LIVE_S05", "LIVE_S03", "LIVE_S02", "LIVE_S06"})

        s05 = get_live_strategy_spec("LIVE_S05")
        self.assertEqual(s05["execution_profile"], EXEC_TIER_HUMAN_STABLE)
        self.assertEqual(s05["execution_latency_tier"], EXEC_TIER_HUMAN_STABLE)
        self.assertFalse(s05["overfit_risk_warning"])
        self.assertFalse(s05["line_shift_sensitive_warning"])

        s03 = get_live_strategy_spec("LIVE_S03")
        self.assertEqual(s03["execution_profile"], EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL)
        self.assertFalse(s03["line_shift_sensitive_warning"])

        s02 = get_live_strategy_spec("LIVE_S02")
        self.assertEqual(s02["execution_profile"], EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL)
        self.assertTrue(s02["line_shift_sensitive_warning"])

        s06 = get_live_strategy_spec("LIVE_S06")
        self.assertEqual(s06["execution_profile"], EXEC_TIER_LATENCY_SENSITIVE_POST_GOAL)
        self.assertTrue(s06["low_sample_warning"])
        self.assertTrue(s06["prematch_alert_dependency"])

        s08 = get_live_strategy_spec("LIVE_S08")
        self.assertEqual(s08["execution_profile"], EXEC_TIER_LATENCY_MODERATE_EVENT)
        self.assertTrue(s08["low_sample_warning"])

        # Hard-locked LIVE_EXPLORATORY_GRID & double_cliff_warning on E03/E04
        for eid in ("LIVE_E01", "LIVE_E02", "LIVE_E03", "LIVE_E04", "LIVE_E05"):
            sp = get_live_strategy_spec(eid)
            self.assertEqual(sp["signal_class"], LIVE_SIGNAL_CLASS_EXPLORATORY_GRID)
            self.assertTrue(sp["overfit_risk_warning"])
            if eid in ("LIVE_E03", "LIVE_E04"):
                self.assertTrue(sp["double_cliff_warning"])
            else:
                self.assertFalse(sp["double_cliff_warning"])

        # Hard-locked LIVE_EXPLORATORY_DATA_MINED on ALL M01..M07 (incl. M04/M06/M07!)
        for mid in ("LIVE_M01", "LIVE_M02", "LIVE_M03", "LIVE_M04", "LIVE_M05", "LIVE_M06", "LIVE_M07"):
            sp = get_live_strategy_spec(mid)
            self.assertEqual(sp["signal_class"], LIVE_SIGNAL_CLASS_EXPLORATORY_DATA_MINED)
            self.assertTrue(sp["overfit_risk_warning"])
            self.assertTrue(sp["data_snooping_warning"])
            self.assertFalse(sp["deployable_for_auto_staking"])
            if mid in ("LIVE_M04", "LIVE_M06", "LIVE_M07"):
                self.assertTrue(sp["low_sample_warning"])

        # Anti-signals
        for a in LIVE_ANTI_SIGNAL_SPECS:
            self.assertEqual(a["signal_class"], LIVE_SIGNAL_CLASS_AVOIDANCE_GUARDRAIL)
            self.assertTrue(a["guardrail_active"])
            self.assertTrue(a["avoidance_mandatory"])

        # Pillar L4 strictly locked DIAGNOSTIC_RESEARCH_ONLY
        l4 = build_pillar_l4_diagnostic_metadata()
        self.assertEqual(l4["status"], PILLAR_L4_STATUS_DIAGNOSTIC)
        self.assertFalse(l4["deployable_for_staking"])
        self.assertFalse(l4["deployable_for_alerts"])
        model_ids = {m["model_id"] for m in l4["models"]}
        self.assertIn("POOLED_ANCHORED_19F", model_ids)
        self.assertIn("POOLED_PURE_LIVE_18F", model_ids)
        for m in l4["models"]:
            self.assertEqual(m["status"], PILLAR_L4_STATUS_DIAGNOSTIC)
            self.assertFalse(m["deployable_for_staking"])
            self.assertFalse(m["deployable_for_alerts"])

    def test_portfolio_resolver_confluence_and_conflict_policies(self) -> None:
        self.assertEqual(resolve_live_match_portfolio([])["decision"], "NO_SIGNAL")

        sig_s05 = {
            "strategy_id": "LIVE_S05_m20_fade_fav_disloc030_skewed",
            "short_id": "LIVE_S05",
            "checkpoint": "LIVE_M20",
            "captured_at": "2026-11-30T10:20:00+00:00",
            "match_minute": 20,
            "side": "away",
            "odds": 1.85,
        }
        sig_s03_same = {
            "strategy_id": "LIVE_S03_g1_inst_trailing_min16_elev67",
            "short_id": "LIVE_S03",
            "checkpoint": "GOAL_1_INSTANT",
            "captured_at": "2026-11-30T10:35:00+00:00",
            "match_minute": 35,
            "side": "away",
            "odds": 1.88,
        }
        sig_s03_opp = dict(sig_s03_same, side="home")

        single = resolve_live_match_portfolio([sig_s05])
        self.assertEqual(single["decision"], "SINGLE_SIGNAL")
        self.assertEqual(single["selected_signal"]["short_id"], "LIVE_S05")

        confl = resolve_live_match_portfolio([sig_s05, sig_s03_same])
        self.assertEqual(confl["decision"], "SAME_SIDE_CONFLUENCE")
        self.assertTrue(confl["is_confluence"])
        self.assertFalse(confl["has_conflict"])
        self.assertEqual(confl["selected_signal"]["short_id"], "LIVE_S03")
        self.assertEqual(len(confl["suppressed_signals"]), 1)

        conf_keep = resolve_live_match_portfolio([sig_s05, sig_s03_opp], conflict_policy="keep_earliest_chronological")
        self.assertEqual(conf_keep["decision"], "OPPOSITE_SIDE_CONFLICT")
        self.assertTrue(conf_keep["has_conflict"])
        self.assertEqual(conf_keep["selected_signal"]["short_id"], "LIVE_S05")
        self.assertEqual(len(conf_keep["suppressed_signals"]), 1)

        conf_drop = resolve_live_match_portfolio([sig_s05, sig_s03_opp], conflict_policy="suppress_all")
        self.assertEqual(conf_drop["decision"], "OPPOSITE_SIDE_CONFLICT")
        self.assertIsNone(conf_drop["selected_signal"])
        self.assertEqual(len(conf_drop["suppressed_signals"]), 2)

    def test_lazy_exports_in_src_analysis_package(self) -> None:
        required_exports = (
            "LIVE_SETTLEMENT_CONVENTION",
            "VALID_LIVE_SIGNAL_CLASSES",
            "PILLAR_L4_STATUS_DIAGNOSTIC",
            "load_live_dataset_from_json",
            "evaluate_master_live_strategies",
            "evaluate_live_avoidance_guardrails",
            "resolve_live_match_portfolio",
            "simulate_live_execution_slippage",
            "analyze_live_matches",
            "format_live_terminal_report",
        )
        for name in required_exports:
            self.assertTrue(hasattr(analysis_pkg, name), f"Missing lazy export {name} in src.analysis")
        self.assertIs(analysis_pkg.load_live_dataset_from_json, load_live_dataset_from_json)
        self.assertEqual(analysis_pkg.VALID_EXECUTION_LATENCY_TIERS, VALID_EXECUTION_LATENCY_TIERS)


@unittest.skipUnless(
    LIVE_DATASET_PATH.exists() and QUANT_LIVE_RESULTS_PATH.exists(),
    "Offline pipeline_state live datasets not present",
)
class TestLiveOfflineFullDatasetParity(unittest.TestCase):
    """
    100% Offline Zero-Deviation Parity Suite against `pipeline_state/dataset_live_full.json`
    and `pipeline_state/quant_live_results.json` (with socket.connect blocked).
    """

    @classmethod
    def setUpClass(cls) -> None:
        with patch.object(socket.socket, "connect", side_effect=_forbid_network):
            cls.dataset = load_live_dataset_from_json(LIVE_DATASET_PATH)
            cls.matches = cls.dataset["matches"]
            with QUANT_LIVE_RESULTS_PATH.open("r", encoding="utf-8") as fh:
                cls.quant_ref = json.load(fh)
            cls.full_report = analyze_live_matches(
                cls.matches,
                exclude_score_reversal_anomaly=False,
                include_pillars=True,
                include_slippage=True,
            )

    def test_population_pure_post_v3_split_and_dirty_data_census(self) -> None:
        pop = self.full_report["population_summary"]
        self.assertEqual(pop["n_total_matches"], 2205)
        self.assertEqual(pop["n_discovery"], 1428)
        self.assertEqual(pop["n_holdout_oos"], 777)
        self.assertEqual(pop["n_oos_v3_overlap"], 86)
        self.assertEqual(pop["n_pure_post_v3_oos"], 691)
        self.assertEqual(pop["n_weekend"], 1499)
        self.assertEqual(pop["n_normal_day"], 706)

        dirty = pop["dirty_data_census"]
        self.assertEqual(dirty["n_reversal_anomaly_matches"], 15)
        self.assertEqual(dirty["n_unsynced_goal1_instant"], 40)
        self.assertEqual(dirty["n_events_lt_200"], 84)
        self.assertEqual(dirty["n_missing_live_ht"], 1529)
        self.assertEqual(dirty["n_missing_tablo_stats"], 157)
        self.assertEqual(dirty["n_missing_over_under"], 9)
        self.assertEqual(dirty["n_live_m1_match_minute_none"], 13)
        self.assertEqual(dirty["n_goal1_synced_match_minute_none"], 1)

        # Verify real match_minute=None case (const_id=396715177) & ANTI_L4 case (const_id=396230446)
        m_none = next(m for m in self.matches if m["const_id"] == 396715177)
        self.assertIsNone(m_none["checkpoints"]["GOAL_1_INSTANT"]["match_minute"])
        self.assertEqual(get_safe_match_minute(m_none, m_none["checkpoints"]["GOAL_1_INSTANT"]), 1)
        self.assertIsNone(evaluate_live_strategy_for_match(m_none, "LIVE_S01"))

        m_anti4 = next(m for m in self.matches if m["const_id"] == 396230446)
        alerts_anti4 = evaluate_live_avoidance_guardrails(m_anti4)
        self.assertIn("ANTI_L4", {a["short_id"] for a in alerts_anti4})

    def test_zero_deviation_parity_all_22_master_strategies_and_bh_fdr(self) -> None:
        got_by_id = self.full_report["master_live_v1"]["by_strategy_id"]
        ref_list = self.quant_ref["pillar_l5"]["master_live_strategy_v1"]
        self.assertEqual(len(ref_list), 22)

        core_fields = (
            "n_total",
            "n_non_push",
            "w",
            "hw",
            "p",
            "hl",
            "l",
            "eff_wins",
            "eff_wr_pct",
            "eff_ci95_pct",
            "subbet_wr_pct",
            "strict_wr_pct",
            "any_wr_pct",
            "profit_units",
            "roi_pct",
            "avg_odds",
            "avg_prob_novig_pct",
            "edge_eff_vs_novig_pp",
            "edge_subbet_vs_novig_pp",
            "brier_all",
            "brier_dec",
            "z_vs_50",
            "p_vs_50",
            "max_dd_units",
        )
        conc_fields = (
            "n_unique_leagues",
            "league_hhi",
            "top2_profit_share_pct",
            "leave_top2_out_n",
            "leave_top2_out_roi_pct",
            "leave_top2_out_eff_wr_pct",
            "positive_days",
        )

        for ref in ref_list:
            sid = ref["strategy_id"]
            got = got_by_id[sid]
            self.assertEqual(got["oos_p_one_sided_gt50"], ref["oos_p_one_sided_gt50"], f"{sid} oos_p1s")
            self.assertEqual(got["oos_bh_fdr_q_gt50"], ref["oos_bh_fdr_q_gt50"], f"{sid} q_FDR")

            for split in ("overall", "discovery", "holdout_oos", "weekend", "normal_day", "clean_no_anomaly"):
                g_m = got["metrics"][split]
                r_m = ref["metrics"][split]
                for field in core_fields:
                    self.assertEqual(g_m[field], r_m[field], f"{sid}[{split}].{field}")
                if split == "overall":
                    for field in conc_fields:
                        self.assertEqual(g_m[field], r_m[field], f"{sid}[overall].{field}")

    def test_zero_deviation_parity_all_4_anti_signals(self) -> None:
        got_by_id = self.full_report["master_live_v1"]["by_anti_signal_id"]
        ref_list = self.quant_ref["pillar_l5"]["confirmed_live_anti_signals"]
        self.assertEqual(len(ref_list), 4)

        for ref in ref_list:
            aid = ref["anti_signal_id"]
            got = got_by_id[aid]
            for split in ("overall", "discovery", "holdout_oos"):
                g_m = got["metrics"][split]
                r_m = ref["metrics"][split]
                for field in ("n_total", "n_non_push", "eff_wr_pct", "subbet_wr_pct", "roi_pct", "profit_units"):
                    self.assertEqual(g_m[field], r_m[field], f"{aid}[{split}].{field}")

    def test_zero_deviation_parity_goal1_anomaly_sensitivity_and_toggle(self) -> None:
        sens_got = self.full_report["pillar_l1"]["goal1_instant_anomaly_sensitivity"]
        sens_ref = self.quant_ref["anomaly_sensitivity_audit"]["goal1_instant_sensitivity"]
        for mode in ("raw_incl_unsynced_and_anom", "synced_incl_anom", "synced_excl_anom"):
            for strat in ("follow_home", "follow_trailing"):
                for field in ("n_total", "n_non_push", "eff_wr_pct", "subbet_wr_pct", "roi_pct", "profit_units"):
                    self.assertEqual(
                        sens_got[mode][strat][field],
                        sens_ref[mode][strat][field],
                        f"sensitivity[{mode}][{strat}].{field}",
                    )

        # Toggle exclude_score_reversal_anomaly=True must equal clean_no_anomaly exactly
        clean_master = evaluate_master_live_strategies(
            self.matches, exclude_score_reversal_anomaly=True, include_slippage=False
        )
        s01_clean = clean_master["by_short_id"]["LIVE_S01"]["metrics"]["overall"]
        s01_ref_clean = self.full_report["master_live_v1"]["by_short_id"]["LIVE_S01"]["metrics"]["clean_no_anomaly"]
        self.assertEqual(s01_clean["n_total"], 907)
        self.assertEqual(s01_clean["eff_wr_pct"], s01_ref_clean["eff_wr_pct"])
        self.assertEqual(s01_clean["roi_pct"], s01_ref_clean["roi_pct"])

    def test_zero_deviation_parity_pillar_l2_pooled_drop_vs_rise(self) -> None:
        got_follow = self.full_report["pillar_l2"]["pooled_intra_live_drop_vs_rise"]["follow"]
        ref_follow = self.quant_ref["pillar_l2"]["pooled_intra_live_drop_vs_rise"]["follow"]

        for key in (
            "eps010_equal_sym",
            "eps010_drop_gt_rise",
            "eps010_rise_gt_drop",
            "eps005_rise_gt_drop",
            "eps020_rise_gt_drop",
            "decomp_harm_pos",
            "decomp_harm_neg",
            "decomp_mdrv_pos_vig_down",
            "decomp_mdrv_neg_vig_up",
        ):
            for split in ("overall", "discovery", "holdout_oos"):
                for field in ("n_total", "n_non_push", "eff_wr_pct", "subbet_wr_pct", "roi_pct", "profit_units"):
                    self.assertEqual(
                        got_follow[key][split][field],
                        ref_follow[key][split][field],
                        f"pooled_dvr[{key}][{split}].{field}",
                    )

    def test_pillar_l3_dislocation_alpha_calibration_parity(self) -> None:
        cal = self.full_report["pillar_l3"]["dislocation"]["calibration_discovery_only"]
        ref = self.quant_ref["pillar_l3"]["dislocation"]["calibration_discovery_only"]
        self.assertEqual(cal["overall"]["n_obs_disc"], 4555)
        self.assertEqual(cal["overall"]["alpha_star"], ref["overall"]["alpha_star"])
        self.assertEqual(cal["overall"]["rmse_alpha_star"], ref["overall"]["rmse_alpha_star"])
        self.assertEqual(cal["score_level"]["alpha_star"], 0.90)
        self.assertEqual(cal["score_nonlevel"]["alpha_star"], 0.85)

    def test_pure_post_v3_oos_parity_for_prematch_alert_dependent_strategies(self) -> None:
        by_short = self.full_report["master_live_v1"]["by_short_id"]

        s06_pure = by_short["LIVE_S06"]["metrics"]["pure_post_v3_oos"]
        self.assertEqual(s06_pure["n_total"], 16)
        self.assertEqual(s06_pure["n_non_push"], 14)
        self.assertEqual(s06_pure["eff_wr_pct"], 82.14)
        self.assertEqual(s06_pure["subbet_wr_pct"], 85.19)
        self.assertEqual(s06_pure["roi_pct"], 49.29)

        m06_pure = by_short["LIVE_M06"]["metrics"]["pure_post_v3_oos"]
        self.assertEqual(m06_pure["n_total"], 14)
        self.assertEqual(m06_pure["n_non_push"], 12)
        self.assertEqual(m06_pure["eff_wr_pct"], 87.5)
        self.assertEqual(m06_pure["roi_pct"], 58.12)

        m07_pure = by_short["LIVE_M07"]["metrics"]["pure_post_v3_oos"]
        self.assertEqual(m07_pure["n_total"], 10)
        self.assertEqual(m07_pure["n_non_push"], 9)
        self.assertEqual(m07_pure["eff_wr_pct"], 88.89)
        self.assertEqual(m07_pure["roi_pct"], 59.19)

    def test_slippage_simulation_and_non_quarter_forensic_parity(self) -> None:
        by_short = self.full_report["master_live_v1"]["by_short_id"]

        # LIVE_S05 slippage & -0.25 line penalty
        s05_slip = by_short["LIVE_S05"]["slippage"]
        self.assertEqual(s05_slip["odds_slippage_roi_pct"]["-0.05"], 25.42)
        self.assertEqual(s05_slip["odds_slippage_roi_pct"]["-0.10"], 22.1)
        self.assertAlmostEqual(s05_slip["breakeven_odds_slippage"], 0.4323, places=3)
        self.assertEqual(s05_slip["quarter_line_penalty"]["roi_pct"], 17.31)

        # LIVE_S02 collapses slightly negative on -0.25 line shift (-0.59%) while LIVE_S03 survives (+6.57%)
        self.assertEqual(by_short["LIVE_S02"]["slippage"]["quarter_line_penalty"]["roi_pct"], -0.59)
        self.assertEqual(by_short["LIVE_S03"]["slippage"]["quarter_line_penalty"]["roi_pct"], 6.57)
        self.assertEqual(by_short["LIVE_S06"]["slippage"]["quarter_line_penalty"]["roi_pct"], 33.46)

        # 4-way non_quarter_line forensic breakdown on LIVE_S03 (`03_validasi_qa.md` §11.4)
        s03_for = by_short["LIVE_S03"]["non_quarter_forensic"]["strata_4way"]
        self.assertEqual(s03_for["int_00_std_hdp"]["n_total"], 67)
        self.assertEqual(s03_for["int_00_std_hdp"]["eff_wr_pct"], 67.27)
        self.assertEqual(s03_for["int_00_std_hdp"]["roi_pct"], 22.49)
        self.assertEqual(s03_for["half_50_std_hdp"]["n_total"], 42)
        self.assertEqual(s03_for["half_50_std_hdp"]["eff_wr_pct"], 83.33)
        self.assertEqual(s03_for["half_50_std_hdp"]["roi_pct"], 55.81)
        self.assertEqual(s03_for["half_50_synthetic_0.5"]["n_total"], 23)
        self.assertEqual(s03_for["half_50_synthetic_0.5"]["eff_wr_pct"], 60.87)
        self.assertEqual(s03_for["quarter_25_75_asian_hdp"]["n_total"], 134)
        self.assertEqual(s03_for["quarter_25_75_asian_hdp"]["eff_wr_pct"], 50.37)
        self.assertEqual(s03_for["quarter_25_75_asian_hdp"]["subbet_wr_pct"], 58.44)
        self.assertEqual(s03_for["quarter_25_75_asian_hdp"]["roi_pct"], 7.69)

    def test_core_portfolios_p_core_3_and_p_core_4_parity(self) -> None:
        portfolios = self.full_report["portfolios"]

        # P_CORE_3 (`LIVE_S05 + LIVE_S03 + LIVE_S06`)
        p3 = portfolios["P_CORE_3"]
        self.assertEqual(p3["n_same_side_confluence"], 18)
        self.assertEqual(p3["n_opposite_side_conflicts"], 11)
        p3_all = p3["metrics"]["overall"]
        self.assertEqual(p3_all["n_total"], 366)
        self.assertEqual(p3_all["n_non_push"], 352)
        self.assertEqual(p3_all["eff_wr_pct"], 63.92)
        self.assertEqual(p3_all["roi_pct"], 24.49)
        self.assertAlmostEqual(p3_all["profit_units"], 89.64, places=1)
        self.assertAlmostEqual(p3_all["max_dd_units"], 7.93, places=1)
        self.assertEqual(p3["metrics"]["holdout_oos"]["n_total"], 140)
        self.assertEqual(p3["metrics"]["holdout_oos"]["eff_wr_pct"], 62.69)
        self.assertEqual(p3["metrics"]["holdout_oos"]["roi_pct"], 20.9)
        self.assertEqual(p3["metrics"]["pure_post_v3_oos"]["n_total"], 127)
        self.assertEqual(p3["metrics"]["pure_post_v3_oos"]["eff_wr_pct"], 62.4)
        self.assertEqual(p3["metrics"]["pure_post_v3_oos"]["roi_pct"], 20.26)

        # P_CORE_4 (`LIVE_S05 + LIVE_S02 + LIVE_S06`)
        p4 = portfolios["P_CORE_4"]
        self.assertEqual(p4["n_same_side_confluence"], 41)
        self.assertEqual(p4["n_opposite_side_conflicts"], 14)
        self.assertEqual(p4["metrics"]["overall"]["n_total"], 730)
        self.assertEqual(p4["metrics"]["overall"]["n_non_push"], 685)
        self.assertEqual(p4["metrics"]["overall"]["eff_wr_pct"], 58.39)
        self.assertEqual(p4["metrics"]["overall"]["roi_pct"], 16.79)

        # P_CONFLUENCE_5 same-side confluence subset (`43`, `77.91%`, `+49.74%`)
        p5_conf = portfolios["P_CONFLUENCE_5"]["confluence_only_metrics"]
        self.assertEqual(p5_conf["n_total"], 43)
        self.assertEqual(p5_conf["eff_wr_pct"], 77.91)
        self.assertEqual(p5_conf["roi_pct"], 49.74)

    def test_offline_cli_runs_cleanly_without_network(self) -> None:
        buf = io.StringIO()
        with patch.object(socket.socket, "connect", side_effect=_forbid_network):
            with redirect_stdout(buf):
                rc = live_cli_main(["--input-json", str(LIVE_DATASET_PATH), "--no-pillars"])
        self.assertEqual(rc, 0)
        output = buf.getvalue()
        self.assertIn("FORMULA_A_FULL_MATCH_TOTAL_SCORE_AH", output)
        self.assertIn("P_CORE_3", output)
        self.assertIn("63.92%", output)
        self.assertIn("+24.49%", output)
        self.assertIn("DIAGNOSTIC_RESEARCH_ONLY", output)
        self.assertIn("ANTI_L4", output)

        # Subprocess smoke test verifying zero runpy warning and exit code 0
        proc = subprocess.run(
            [sys.executable, "-m", "src.analysis.live_analysis", "--input-json", str(LIVE_DATASET_PATH), "--no-pillars"],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"CLI stderr: {proc.stderr}")
        self.assertNotIn("RuntimeWarning", proc.stderr)
        self.assertIn("LIVE_S05", proc.stdout)


if __name__ == "__main__":
    unittest.main()
