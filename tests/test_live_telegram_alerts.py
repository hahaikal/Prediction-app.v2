"""
Comprehensive 100% Offline Unit, Forensic Edge-Case, & Full-Lifecycle Test Suite
for Live Telegram Alerts — Opsi B & Opsi D (`P_LIVE_BD`).

Strict Guarantees (`pipeline_state/03_validasi_qa.md` §12.5 Mandates 1–12):
  - 100% offline: `socket.socket.connect`, `socket.socket.connect_ex`, and
    `socket.create_connection` are hard-blocked throughout the suite (`0` Supabase/network calls).
  - Uses ONLY the frozen historical artifacts `pipeline_state/dataset_live_full.json` (`N = 2,205`)
    and `pipeline_state/quant_live_alert_bd_results.json`.
  - Verifies 0-deviation parity across all 13,645 live checkpoints, 161 DB rows, 159 Telegram cards,
    all forensic edge cases (DNB, anti-VAR-leak `397207802`, null minute `396715177`, reversal
    `397631038`, continuity `397949747`, 40 unsynced `0-0`), 3-zone guardrails, HTML validation,
    CLI `--send-test-live`, and full Pre-Match + Live coexistence & silent FT settlement.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import io
import json
import os
import random
import socket
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence
from unittest.mock import patch

from src.analysis.prematch_drop import compute_flat_stake_pnl
from src.config import AppConfig, parse_telegram_live_mode
from src.db.repository import CachedDatabaseRepository, InMemoryRepository
from src.notifications import (
    MAX_TELEGRAM_HTML_LENGTH,
    TelegramNotifier,
    build_sample_test_live_portfolio_result,
    format_live_alert_html,
    format_live_portfolio_telegram_html,
    validate_telegram_html,
)
from src.notifications.telegram_notifier import main as telegram_cli_main
from src.rules import (
    CAUTION_OPPOSITE_TO_PREMATCH_ALERT,
    CAUTION_OPPOSITE_TO_PRIOR_M20,
    CAUTION_TRIGGER_BELOW_IDEAL_FLOOR,
    EXECUTION_ACTION_HARD_STOP,
    EXECUTION_ACTION_IDEAL,
    EXECUTION_ACTION_TOLERANSI_025,
    HISTORICAL_LIVE_RULE_BENCHMARKS,
    LIVE_ALERT_CHECKPOINT_G1,
    LIVE_ALERT_CHECKPOINT_M20,
    LIVE_MODE_DISABLED,
    LIVE_MODE_OPSI_B_AND_D,
    LIVE_MODE_OPSI_D_ONLY,
    OPTION_OPSI_B,
    OPTION_OPSI_D,
    PORTFOLIO_DECISION_NO_SIGNAL,
    PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT,
    PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
    PORTFOLIO_DECISION_SINGLE_SIGNAL,
    RULE_NAME_LIVE_M02,
    RULE_NAME_LIVE_M03,
    RULE_NAME_LIVE_S06,
    SUB_TRIGGER_LIVE_M06,
    SUB_TRIGGER_LIVE_M07,
    RuleSignal,
    classify_live_margin_tier,
    compute_execution_price_guardrails,
    compute_picked_side_handicap,
    derive_live_checkpoint_features,
    detect_live_anti_signal_avoid_sides,
    evaluate_live_alert_portfolio,
    evaluate_live_m02,
    evaluate_live_m03,
    evaluate_live_s06,
    parse_live_alert_mode,
    persist_live_portfolio_evaluations_idempotent,
    resolve_live_checkpoint_portfolio,
    resolve_prematch_alert_context,
    select_deduped_main_line_row,
    settle_asian_handicap_outcome,
    settle_pending_rule_evaluations_for_match,
)
from src.workers.backfill_ft_scores import run_ft_backfill
from src.workers.checkpoint_tracker import CheckpointTrackerWorker
from src.workers.ft_settlement_worker import (
    FTScoreResolution,
    FTSettlementWorker,
    MultiSourceFTResolver,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATASET_LIVE_PATH = PROJECT_ROOT / "pipeline_state" / "dataset_live_full.json"
QUANT_LIVE_BD_PATH = PROJECT_ROOT / "pipeline_state" / "quant_live_alert_bd_results.json"


def _blocked_network(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError(f"Offline test suite MUST NOT open network sockets: {args!r} {kwargs!r}")


class _MockHTTPResponse:
    """In-memory `urllib.request.urlopen` response stub."""

    def __init__(self, body: str, status: int = 200) -> None:
        self.status = status
        self._bytes = body.encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> "_MockHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        return False


def _reconstruct_live_raw_snapshots(
    match: Mapping[str, Any],
    *,
    inject_older_duplicates: bool = False,
    shuffle_seed: Optional[int] = None,
) -> List[Dict[str, Any]]:
    """Reconstruct raw `public.odds_snapshots` rows from a `dataset_live_full.json` match."""
    cid = int(match["const_id"])
    rows: List[Dict[str, Any]] = []
    next_id = 1
    for tag, cp in (match.get("checkpoints") or {}).items():
        cap_ts = cp.get("captured_at") or "2026-11-29T13:00:00+00:00"
        lines = cp.get("lines") or []
        if inject_older_duplicates:
            for ln in lines:
                rows.append(
                    {
                        "id": next_id,
                        "const_id": cid,
                        "checkpoint_tag": tag,
                        "phase": cp.get("phase") or ("pre_match" if tag.startswith("PRE_") else "live"),
                        "captured_at": "2020-01-01T00:00:00+00:00",
                        "match_minute": 99,
                        "score_home": 5,
                        "score_away": 5,
                        "market_source": ln.get("market_source", "std_hdp"),
                        "handicap_line": float(ln["handicap_line"]),
                        "odds_home": float(ln["odds_away"]),  # deliberately inverted
                        "odds_away": float(ln["odds_home"]),
                        "odds_diff": float(ln.get("odds_diff", 0.1)),
                        "margin_pct": 9.50,
                        "prob_home_novig": 0.5,
                        "is_main_balanced": bool(ln.get("is_main_balanced", False)),
                        "market_balance_label": "balanced",
                    }
                )
                next_id += 1
        for ln in lines:
            rows.append(
                {
                    "id": next_id,
                    "const_id": cid,
                    "checkpoint_tag": tag,
                    "phase": cp.get("phase") or ("pre_match" if tag.startswith("PRE_") else "live"),
                    "captured_at": cap_ts,
                    "match_minute": cp.get("match_minute"),
                    "score_home": cp.get("score_home"),
                    "score_away": cp.get("score_away"),
                    "market_source": ln.get("market_source", "std_hdp"),
                    "handicap_line": float(ln["handicap_line"]),
                    "odds_home": float(ln["odds_home"]),
                    "odds_away": float(ln["odds_away"]),
                    "odds_diff": float(ln.get("odds_diff", 0.1)),
                    "margin_pct": float(ln.get("margin_pct", 5.5)),
                    "prob_home_novig": float(ln.get("prob_home_novig", 0.5)),
                    "is_main_balanced": bool(ln.get("is_main_balanced", False)),
                    "market_balance_label": ln.get("market_balance_label", "skewed"),
                }
            )
            next_id += 1
    if shuffle_seed is not None:
        rng = random.Random(shuffle_seed + cid)
        rng.shuffle(rows)
    return rows


def _make_live_tracking_state_from_dataset(match: Mapping[str, Any]) -> Dict[str, Any]:
    pm = match.get("prematch_summary") or {}
    return {
        "completed_checkpoints": list(match.get("completed_checkpoints") or []),
        "prematch_alert_evaluated": True,
        "prematch_alert_decision": pm.get("alert_decision"),
        "prematch_alert_rules": list(pm.get("alert_triggered_rules") or []),
        "prematch_alert_side": pm.get("alert_predicted_side"),
        "prematch_line_at_trigger_home": pm.get("ref_handicap_line_3pt"),
    }


def _compute_bet_summary_metrics(bets: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    counts: Counter[str] = Counter()
    profit = 0.0
    for b in bets:
        out = settle_asian_handicap_outcome(
            predicted_side=str(b["predicted_side"]),
            line_at_trigger_home=float(b["line_at_trigger"]),
            final_score_home=int(b["final_score_home"]),
            final_score_away=int(b["final_score_away"]),
        )
        counts[out] += 1
        profit += compute_flat_stake_pnl(out, float(b["odds_at_trigger"]))
    n_total = len(bets)
    n_dec = n_total - counts["push"]
    eff_wins = counts["win"] + 0.5 * counts["half_win"]
    eff_wr = round(100.0 * eff_wins / n_dec, 2) if n_dec else 0.0
    roi = round(100.0 * profit / n_total, 2) if n_total else 0.0
    return {
        "n_total": n_total,
        "n_decided": n_dec,
        "w": counts["win"],
        "hw": counts["half_win"],
        "p": counts["push"],
        "hl": counts["half_lose"],
        "l": counts["lose"],
        "eff_wr_pct": eff_wr,
        "roi_pct": roi,
        "profit_units": round(profit, 4),
    }


class TestLiveTelegramAlertsOffline(unittest.TestCase):
    """100% Offline QA verification suite for Live Telegram Alerts (Opsi B & Opsi D)."""

    matches_live: List[Dict[str, Any]] = []
    matches_by_id: Dict[int, Dict[str, Any]] = {}
    quant_bd: Dict[str, Any] = {}
    _socket_patchers: List[Any] = []

    @classmethod
    def setUpClass(cls) -> None:
        # Hard-block all network sockets for the entire test class!
        cls._socket_patchers = [
            patch.object(socket.socket, "connect", side_effect=_blocked_network),
            patch.object(socket.socket, "connect_ex", side_effect=_blocked_network),
            patch.object(socket, "create_connection", side_effect=_blocked_network),
        ]
        for p in cls._socket_patchers:
            p.start()

        with DATASET_LIVE_PATH.open("r", encoding="utf-8") as fh:
            cls.matches_live = json.load(fh)["matches"]
        cls.matches_by_id = {int(m["const_id"]): m for m in cls.matches_live}
        with QUANT_LIVE_BD_PATH.open("r", encoding="utf-8") as fh:
            cls.quant_bd = json.load(fh)

    @classmethod
    def tearDownClass(cls) -> None:
        for p in reversed(cls._socket_patchers):
            p.stop()
        cls._socket_patchers = []

    # -------------------------------------------------------------------------
    # Test 1: Full Offline Zero-Skew Parity (N = 2,205, 13,645 Live Checkpoints)
    # -------------------------------------------------------------------------

    def test_01_full_offline_zero_skew_parity_opsi_bd_and_opsi_d(self) -> None:
        """
        Verify 0-deviation parity across all 2,205 matches & 13,645 live checkpoints against
        `dataset_live_full.json` & `quant_live_alert_bd_results.json` (including injected older
        duplicate batches + shuffled row order).
        """
        self.assertEqual(len(self.matches_live), 2205)

        n_live_cps = 0
        feature_mismatches = 0

        m20_decisions: Counter[str] = Counter()
        g1_bd_decisions: Counter[str] = Counter()
        g1_d_decisions: Counter[str] = Counter()

        db_rows_bd: List[Dict[str, Any]] = []
        cards_bd: List[Dict[str, Any]] = []
        cards_d: List[Dict[str, Any]] = []
        cards_disabled = 0

        rules_per_match: Dict[int, set[str]] = {}
        confluences_found: List[int] = []
        m20_to_g1_pairs: List[Dict[str, Any]] = []
        pm_to_live_status: Dict[int, str] = {}
        anti_same_side_collisions = 0
        anti_opposite_hits: Counter[str] = Counter()

        s06_sub_partition: Counter[str] = Counter()
        s06_bets: List[Dict[str, Any]] = []
        m07_bets: List[Dict[str, Any]] = []
        m06_bets: List[Dict[str, Any]] = []
        m06_m07_bets: List[Dict[str, Any]] = []
        m03_bets: List[Dict[str, Any]] = []
        m02_bets: List[Dict[str, Any]] = []

        for m in self.matches_live:
            cid = int(m["const_id"])
            # Inject older duplicate batches + shuffle order to stress deduplication determinism
            raw_snaps = _reconstruct_live_raw_snapshots(
                m,
                inject_older_duplicates=True,
                shuffle_seed=42,
            )
            t_state = _make_live_tracking_state_from_dataset(m)
            ges = m.get("goal_events") or []

            # 1. Verify ALL 13,645 live checkpoints have 0 feature mismatch
            for tag, cp in (m.get("checkpoints") or {}).items():
                if tag.startswith("PRE_"):
                    continue
                n_live_cps += 1
                feat = derive_live_checkpoint_features(
                    m, tag, raw_snaps, goal_events=ges, tracking_state=t_state
                )
                self.assertIsNotNone(feat, f"Feature derivation failed for cid={cid} {tag}")
                assert feat is not None
                sc = cp.get("score_context") or {}
                if (
                    feat["rem_time_fraction"] != sc.get("rem_time_fraction")
                    or feat["live_rest_of_match_line_home"] != sc.get("live_rest_of_match_line_home")
                    or feat["expected_rem_line_linear_home"] != sc.get("expected_rem_line_linear_home")
                    or feat["line_dislocation_home"] != sc.get("line_dislocation_home")
                    or feat["live_margin_tier"] != cp.get("live_margin_tier")
                    or feat["is_score_synced_with_goal_tag"] != sc.get("is_score_synced_with_goal_tag")
                ):
                    feature_mismatches += 1

            # 2. Evaluate LIVE_M20
            m20_portfolio = None
            if LIVE_ALERT_CHECKPOINT_M20 in (m.get("checkpoints") or {}):
                p20 = evaluate_live_alert_portfolio(
                    m,
                    LIVE_ALERT_CHECKPOINT_M20,
                    raw_snaps,
                    mode=LIVE_MODE_OPSI_B_AND_D,
                    goal_events=ges,
                    tracking_state=t_state,
                )
                m20_decisions[p20.decision] += 1

                # OPSI_D_ONLY & DISABLED must emit 0 signals on LIVE_M20
                p20_d = evaluate_live_alert_portfolio(
                    m, LIVE_ALERT_CHECKPOINT_M20, raw_snaps, mode=LIVE_MODE_OPSI_D_ONLY, goal_events=ges, tracking_state=t_state
                )
                self.assertEqual(p20_d.decision, PORTFOLIO_DECISION_NO_SIGNAL)
                p20_off = evaluate_live_alert_portfolio(
                    m, LIVE_ALERT_CHECKPOINT_M20, raw_snaps, mode=LIVE_MODE_DISABLED, goal_events=ges, tracking_state=t_state
                )
                self.assertEqual(p20_off.decision, PORTFOLIO_DECISION_NO_SIGNAL)

                if p20.signals:
                    m20_portfolio = p20
                    rules_per_match.setdefault(cid, set()).update(p20.triggered_rules)
                    t_state["live_alert_summary_m20"] = p20.to_m20_summary_dict(telegram_sent=True)
                    antis_m20 = detect_live_anti_signal_avoid_sides(p20.features or {}, snapshots=raw_snaps)
                    for sig in p20.signals:
                        for a in antis_m20:
                            if a["avoid_side"] == sig.predicted_side:
                                anti_same_side_collisions += 1
                            else:
                                anti_opposite_hits[f"{sig.rule_name}_vs_{a['code']}"] += 1
                        row = {
                            "const_id": cid,
                            "rule_name": sig.rule_name,
                            "predicted_side": sig.predicted_side,
                            "line_at_trigger": sig.line_at_trigger,
                            "odds_at_trigger": sig.odds_at_trigger,
                            "final_score_home": m["final_score_home"],
                            "final_score_away": m["final_score_away"],
                        }
                        db_rows_bd.append(row)
                        m03_bets.append(row)
                    cards_bd.append(
                        {
                            "const_id": cid,
                            "checkpoint": LIVE_ALERT_CHECKPOINT_M20,
                            "portfolio": p20,
                            "predicted_side": p20.predicted_side,
                            "line_at_trigger": p20.line_at_trigger_home,
                            "odds_at_trigger": p20.odds_at_trigger,
                            "final_score_home": m["final_score_home"],
                            "final_score_away": m["final_score_away"],
                        }
                    )
                    if p20.prematch_continuity == "OPPOSITE_SIDE":
                        pm_to_live_status[cid] = "PM_VALID_OPPOSITE_SIDE"
                    elif p20.prematch_continuity in ("SAME_SIDE", "SAME_SIDE_BUY_THE_DIP"):
                        pm_to_live_status[cid] = "PM_VALID_SAME_SIDE"
                    else:
                        pm_to_live_status.setdefault(cid, "PM_NO_SIGNAL_NEW_LIVE")

            # 3. Evaluate GOAL_1_INSTANT
            if LIVE_ALERT_CHECKPOINT_G1 in (m.get("checkpoints") or {}):
                pg1 = evaluate_live_alert_portfolio(
                    m,
                    LIVE_ALERT_CHECKPOINT_G1,
                    raw_snaps,
                    mode=LIVE_MODE_OPSI_B_AND_D,
                    goal_events=ges,
                    tracking_state=t_state,
                )
                g1_bd_decisions[pg1.decision] += 1

                pg1_d = evaluate_live_alert_portfolio(
                    m,
                    LIVE_ALERT_CHECKPOINT_G1,
                    raw_snaps,
                    mode=LIVE_MODE_OPSI_D_ONLY,
                    goal_events=ges,
                    tracking_state=t_state,
                )
                g1_d_decisions[pg1_d.decision] += 1
                if pg1_d.should_send_telegram:
                    self.assertEqual(len(pg1_d.signals), 1)
                    self.assertEqual(pg1_d.triggered_rules, [RULE_NAME_LIVE_S06])
                    self.assertEqual(pg1_d.matched_options, [OPTION_OPSI_D, OPTION_OPSI_B])
                    cards_d.append(
                        {
                            "const_id": cid,
                            "predicted_side": pg1_d.predicted_side,
                            "line_at_trigger": pg1_d.line_at_trigger_home,
                            "odds_at_trigger": pg1_d.odds_at_trigger,
                            "final_score_home": m["final_score_home"],
                            "final_score_away": m["final_score_away"],
                        }
                    )

                pg1_off = evaluate_live_alert_portfolio(
                    m, LIVE_ALERT_CHECKPOINT_G1, raw_snaps, mode=LIVE_MODE_DISABLED, goal_events=ges, tracking_state=t_state
                )
                if pg1_off.should_send_telegram:
                    cards_disabled += 1

                if pg1.signals:
                    rules_per_match.setdefault(cid, set()).update(pg1.triggered_rules)
                    if pg1.is_confluence:
                        confluences_found.append(cid)
                    if pg1.prior_live_m20_alert is not None:
                        self.assertIsNotNone(m20_portfolio)
                        m20_to_g1_pairs.append(
                            {
                                "const_id": cid,
                                "same_side": pg1.prior_live_m20_continuity == "SAME_SIDE",
                                "g1_rules": list(pg1.triggered_rules),
                            }
                        )
                    antis_g1 = detect_live_anti_signal_avoid_sides(pg1.features or {}, snapshots=raw_snaps)
                    for sig in pg1.signals:
                        for a in antis_g1:
                            if a["avoid_side"] == sig.predicted_side:
                                anti_same_side_collisions += 1
                            else:
                                anti_opposite_hits[f"{sig.rule_name}_vs_{a['code']}"] += 1
                        row = {
                            "const_id": cid,
                            "rule_name": sig.rule_name,
                            "predicted_side": sig.predicted_side,
                            "line_at_trigger": sig.line_at_trigger,
                            "odds_at_trigger": sig.odds_at_trigger,
                            "final_score_home": m["final_score_home"],
                            "final_score_away": m["final_score_away"],
                        }
                        db_rows_bd.append(row)
                        if sig.rule_name == RULE_NAME_LIVE_S06:
                            s06_bets.append(row)
                            subs = set(sig.analysis_factors.get("sub_triggers") or [])
                            has_m07 = SUB_TRIGGER_LIVE_M07 in subs
                            has_m06 = SUB_TRIGGER_LIVE_M06 in subs
                            if has_m07:
                                m07_bets.append(row)
                            if has_m06:
                                m06_bets.append(row)
                            if has_m07 and has_m06:
                                m06_m07_bets.append(row)
                                s06_sub_partition["M06_AND_M07"] += 1
                            elif has_m06:
                                s06_sub_partition["M06_ONLY"] += 1
                            elif has_m07:
                                s06_sub_partition["M07_ONLY"] += 1
                            else:
                                s06_sub_partition["S06_BASE"] += 1
                        elif sig.rule_name == RULE_NAME_LIVE_M02:
                            m02_bets.append(row)

                    cards_bd.append(
                        {
                            "const_id": cid,
                            "checkpoint": LIVE_ALERT_CHECKPOINT_G1,
                            "portfolio": pg1,
                            "predicted_side": pg1.predicted_side,
                            "line_at_trigger": pg1.line_at_trigger_home,
                            "odds_at_trigger": pg1.odds_at_trigger,
                            "final_score_home": m["final_score_home"],
                            "final_score_away": m["final_score_away"],
                        }
                    )
                    if pg1.prematch_continuity == "OPPOSITE_SIDE":
                        pm_to_live_status[cid] = "PM_VALID_OPPOSITE_SIDE"
                    elif pg1.prematch_continuity in ("SAME_SIDE", "SAME_SIDE_BUY_THE_DIP"):
                        pm_to_live_status[cid] = "PM_VALID_SAME_SIDE"
                    else:
                        pm_to_live_status.setdefault(cid, "PM_NO_SIGNAL_NEW_LIVE")

        # Exact zero-skew & accounting assertions against `quant_live_alert_bd_results.json`
        self.assertEqual(n_live_cps, self.quant_bd["n_live_checkpoints_verified"])
        self.assertEqual(feature_mismatches, 0)
        self.assertEqual(anti_same_side_collisions, 0)
        self.assertEqual(
            dict(anti_opposite_hits),
            {
                "LIVE_M03_vs_ANTI_L2": self.quant_bd["anti_signal_opposite_hits"]["M03_vs_ANTI_L2"],
                "LIVE_M02_vs_ANTI_L1": self.quant_bd["anti_signal_opposite_hits"]["M02_vs_ANTI_L1"],
                "LIVE_M02_vs_ANTI_L4": self.quant_bd["anti_signal_opposite_hits"]["M02_vs_ANTI_L4"],
                "LIVE_S06_vs_ANTI_L1": self.quant_bd["anti_signal_opposite_hits"]["S06_vs_ANTI_L1"],
                "LIVE_S06_vs_ANTI_L4": self.quant_bd["anti_signal_opposite_hits"]["S06_vs_ANTI_L4"],
            },
        )

        # Accounting identities: 161 DB rows, 159 cards, 142 unique matches, 39 Opsi D, 0 Disabled
        self.assertEqual(len(db_rows_bd), 161)
        self.assertEqual(len(cards_bd), 159)
        self.assertEqual(len(rules_per_match), 142)
        self.assertEqual(len(cards_d), 39)
        self.assertEqual(cards_disabled, 0)

        # Checkpoint decisions match quant JSON verbatim
        self.assertEqual(dict(m20_decisions), self.quant_bd["checkpoint_decisions"]["LIVE_M20_opsi_b"])
        self.assertEqual(dict(g1_d_decisions), self.quant_bd["checkpoint_decisions"]["GOAL_1_INSTANT_opsi_d"])
        self.assertEqual(dict(g1_bd_decisions), self.quant_bd["checkpoint_decisions"]["GOAL_1_INSTANT_opsi_b"])

        # Exact Venn diagram across 142 unique matches
        venn_counts: Counter[str] = Counter()
        for rset in rules_per_match.values():
            key = "+".join(
                short
                for full, short in (
                    (RULE_NAME_LIVE_M03, "M03"),
                    (RULE_NAME_LIVE_S06, "S06"),
                    (RULE_NAME_LIVE_M02, "M02"),
                )
                if full in rset
            )
            venn_counts[key] += 1
        self.assertEqual(dict(venn_counts), self.quant_bd["venn_opsi_b_142_matches"])

        # Exact confluences (`395676312`, `396877505`) & 17 M20->G1 continuities (including `397949747`)
        self.assertEqual(sorted(confluences_found), [395676312, 396877505])
        self.assertEqual(len(m20_to_g1_pairs), 17)
        self.assertTrue(all(p["same_side"] for p in m20_to_g1_pairs))
        s06_cont = [p for p in m20_to_g1_pairs if RULE_NAME_LIVE_S06 in p["g1_rules"]]
        self.assertEqual(len(s06_cont), 1)
        self.assertEqual(s06_cont[0]["const_id"], 397949747)

        # Exact Pre-Match -> Live continuity counts (101 new, 40 same-side, 1 opposite `397631038`)
        pm_summary = Counter(pm_to_live_status.values())
        self.assertEqual(dict(pm_summary), self.quant_bd["prematch_to_live_continuity"]["summary_142_matches"])
        opp_cids = [cid for cid, st in pm_to_live_status.items() if st == "PM_VALID_OPPOSITE_SIDE"]
        self.assertEqual(opp_cids, [397631038])

        # Exact Opsi D sub-trigger partition (`19 + 14 + 5 + 1 = 39`)
        self.assertEqual(
            dict(s06_sub_partition),
            {"M06_AND_M07": 19, "M06_ONLY": 14, "M07_ONLY": 5, "S06_BASE": 1},
        )

        # Verify exact FT settlement metrics against `HISTORICAL_LIVE_RULE_BENCHMARKS` & `quant_live_alert_bd_results.json`
        for label, bets_list, ref_key in (
            ("LIVE_S06", s06_bets, RULE_NAME_LIVE_S06),
            ("LIVE_S06_M07", m07_bets, "LIVE_S06_M07"),
            ("LIVE_S06_M06", m06_bets, "LIVE_S06_M06"),
            ("LIVE_S06_M06_M07", m06_m07_bets, "LIVE_S06_M06_M07"),
            ("LIVE_M03", m03_bets, RULE_NAME_LIVE_M03),
            ("LIVE_M02", m02_bets, RULE_NAME_LIVE_M02),
        ):
            got = _compute_bet_summary_metrics(bets_list)
            ref = HISTORICAL_LIVE_RULE_BENCHMARKS[ref_key]
            self.assertEqual(got["n_total"], ref["n_total_all"], label)
            self.assertEqual(got["n_decided"], ref["n_decided_all"], label)
            self.assertEqual(got["eff_wr_pct"], ref["eff_wr_all_pct"], label)
            self.assertEqual(got["roi_pct"], ref["roi_all_pct"], label)

        # Verify OPSI_B per-checkpoint (`159(154)`, `74.68%`, `+40.94%`) & OPSI_D (`39(37)`, `78.38%`, `+47.35%`)
        p_bd_got = _compute_bet_summary_metrics(cards_bd)
        p_bd_ref = self.quant_bd["portfolio_modes_by_split"]["OPSI_B_PER_ALERT_159"]["overall"]
        self.assertEqual(p_bd_got["n_total"], p_bd_ref["n_total"])
        self.assertEqual(p_bd_got["n_decided"], p_bd_ref["n_decided"])
        self.assertEqual(p_bd_got["eff_wr_pct"], p_bd_ref["eff_wr_pct"])
        self.assertEqual(p_bd_got["roi_pct"], p_bd_ref["roi_pct"])

        p_d_got = _compute_bet_summary_metrics(cards_d)
        p_d_ref = self.quant_bd["portfolio_modes_by_split"]["OPSI_D_PER_ALERT"]["overall"]
        self.assertEqual(p_d_got["n_total"], p_d_ref["n_total"])
        self.assertEqual(p_d_got["n_decided"], p_d_ref["n_decided"])
        self.assertEqual(p_d_got["eff_wr_pct"], p_d_ref["eff_wr_pct"])
        self.assertEqual(p_d_got["roi_pct"], p_d_ref["roi_pct"])

    # -------------------------------------------------------------------------
    # Test 2: AppConfig `TELEGRAM_LIVE_MODE` Normalization & Backward Compatibility
    # -------------------------------------------------------------------------

    def test_02_config_telegram_live_mode_parsing_and_env_aliases(self) -> None:
        """Verify `telegram_live_mode` normalization, env fallback alias, and `MIN_EVENTS_COUNT=350` preservation."""
        default_cfg = AppConfig()
        self.assertEqual(default_cfg.telegram_live_mode, LIVE_MODE_OPSI_B_AND_D)
        self.assertTrue(default_cfg.is_telegram_live_enabled)
        self.assertEqual(default_cfg.min_events_count, 350)

        for raw in ("OPSI_B_AND_D", "opsi_b", "BOTH", "b_and_d", "bd", "B+D", "all", "", "   ", None):
            self.assertEqual(parse_live_alert_mode(raw), LIVE_MODE_OPSI_B_AND_D, f"raw={raw!r}")
            self.assertEqual(parse_telegram_live_mode(raw), LIVE_MODE_OPSI_B_AND_D, f"raw={raw!r}")

        for raw in ("OPSI_D_ONLY", "opsi_d", "D_ONLY", "d", "s06_only", "LIVE_S06"):
            self.assertEqual(parse_live_alert_mode(raw), LIVE_MODE_OPSI_D_ONLY, f"raw={raw!r}")

        for raw in ("DISABLED", "off", "FALSE", "none", "0", "no"):
            self.assertEqual(parse_live_alert_mode(raw), LIVE_MODE_DISABLED, f"raw={raw!r}")

        # Typo/unrecognized string falls back safely to OPSI_B_AND_D
        self.assertEqual(parse_live_alert_mode("UNKNOWN_TYPO_MODE"), LIVE_MODE_OPSI_B_AND_D)

        # AppConfig.from_env with fallback alias `LIVE_TELEGRAM_ALERT_MODE`
        with patch.dict(
            os.environ,
            {"TELEGRAM_LIVE_MODE": "", "LIVE_TELEGRAM_ALERT_MODE": "opsi_d"},
            clear=False,
        ):
            cfg_alias = AppConfig.from_env(env_file=PROJECT_ROOT / ".nonexistent_env_for_test")
            self.assertEqual(cfg_alias.telegram_live_mode, LIVE_MODE_OPSI_D_ONLY)
            self.assertTrue(cfg_alias.is_telegram_live_enabled)

        with patch.dict(
            os.environ,
            {"TELEGRAM_LIVE_MODE": "off", "LIVE_TELEGRAM_ALERT_MODE": "opsi_b"},
            clear=False,
        ):
            cfg_off = AppConfig.from_env(env_file=PROJECT_ROOT / ".nonexistent_env_for_test")
            self.assertEqual(cfg_off.telegram_live_mode, LIVE_MODE_DISABLED)
            self.assertFalse(cfg_off.is_telegram_live_enabled)

    # -------------------------------------------------------------------------
    # Test 3: Forensic QA Edge Cases (DNB, Anti-VAR-Leak, Null Minute, IEEE-754, Anti-Signals)
    # -------------------------------------------------------------------------

    def test_03_forensic_edge_cases_dnb_var_leak_null_minute_ieee754_and_anti_signals(self) -> None:
        """Verify all forensic QA edge cases (`03_validasi_qa.md` §12.2)."""
        # 3a. Missing PRE_10M -> graceful NO_SIGNAL, 0 exception
        m_sample = self.matches_by_id[397949747]
        snaps_no_p10 = [
            r
            for r in _reconstruct_live_raw_snapshots(m_sample)
            if r["checkpoint_tag"] != "PRE_10M"
        ]
        res_m20_no_p10 = evaluate_live_alert_portfolio(
            m_sample, LIVE_ALERT_CHECKPOINT_M20, snaps_no_p10, mode=LIVE_MODE_OPSI_B_AND_D
        )
        self.assertEqual(res_m20_no_p10.decision, PORTFOLIO_DECISION_NO_SIGNAL)
        res_g1_no_p10 = evaluate_live_alert_portfolio(
            m_sample, LIVE_ALERT_CHECKPOINT_G1, snaps_no_p10, mode=LIVE_MODE_OPSI_B_AND_D
        )
        self.assertEqual(res_g1_no_p10.decision, PORTFOLIO_DECISION_NO_SIGNAL)

        # 3b. DNB (`L_pre10 == 0.00`): M03 MUST block, M02 MUST accept all 4 historical DNB matches!
        dnb_m02_cids = (396709556, 396918049, 396735685, 396736471)
        for cid in dnb_m02_cids:
            m = self.matches_by_id[cid]
            snaps = _reconstruct_live_raw_snapshots(m)
            t_state = _make_live_tracking_state_from_dataset(m)
            feat = derive_live_checkpoint_features(
                m, LIVE_ALERT_CHECKPOINT_G1, snaps, goal_events=m.get("goal_events"), tracking_state=t_state
            )
            assert feat is not None
            self.assertEqual(feat["pre_10m_main_line_home"], 0.0)
            self.assertEqual(feat["prematch_favorite_side"], "dnb")
            res = evaluate_live_alert_portfolio(
                m, LIVE_ALERT_CHECKPOINT_G1, snaps, mode=LIVE_MODE_OPSI_B_AND_D, goal_events=m.get("goal_events"), tracking_state=t_state
            )
            self.assertEqual(res.triggered_rules, [RULE_NAME_LIVE_M02], f"DNB M02 failed for cid={cid}")

        # Synthetic DNB at LIVE_M20 with huge dislocation >= 0.50 -> M03 MUST return None!
        syn_match = {
            "const_id": 880001,
            "league_name": "Test League",
            "country_name": "Testland",
            "home_team": "DNB Home",
            "away_team": "DNB Away",
            "kickoff_ts": "2026-11-29T13:00:00+00:00",
        }
        syn_dnb_m20_snaps = [
            {
                "const_id": 880001,
                "checkpoint_tag": "PRE_10M",
                "captured_at": "2026-11-29T12:50:00+00:00",
                "handicap_line": 0.0,
                "odds_home": 1.88,
                "odds_away": 1.88,
                "odds_diff": 0.0,
                "margin_pct": 6.38,
                "is_main_balanced": True,
                "market_balance_label": "skewed",
            },
            {
                "const_id": 880001,
                "checkpoint_tag": LIVE_ALERT_CHECKPOINT_M20,
                "captured_at": "2026-11-29T13:20:00+00:00",
                "match_minute": 20,
                "score_home": 0,
                "score_away": 0,
                "handicap_line": -0.50,
                "odds_home": 1.88,
                "odds_away": 1.88,
                "odds_diff": 0.0,
                "margin_pct": 6.38,
                "is_main_balanced": True,
                "market_balance_label": "skewed",
            },
        ]
        res_dnb_m20 = evaluate_live_alert_portfolio(
            syn_match, LIVE_ALERT_CHECKPOINT_M20, syn_dnb_m20_snaps, mode=LIVE_MODE_OPSI_B_AND_D
        )
        self.assertEqual(res_dnb_m20.decision, PORTFOLIO_DECISION_NO_SIGNAL)

        # 3c. All 40 unsynced `GOAL_1_INSTANT` (0-0) matches -> 0 signals!
        unsynced_count = 0
        for m in self.matches_live:
            g1 = (m.get("checkpoints") or {}).get(LIVE_ALERT_CHECKPOINT_G1)
            if not g1:
                continue
            if (g1.get("score_home") or 0) + (g1.get("score_away") or 0) == 0:
                unsynced_count += 1
                snaps = _reconstruct_live_raw_snapshots(m)
                t_state = _make_live_tracking_state_from_dataset(m)
                res = evaluate_live_alert_portfolio(
                    m, LIVE_ALERT_CHECKPOINT_G1, snaps, mode=LIVE_MODE_OPSI_B_AND_D, goal_events=m.get("goal_events"), tracking_state=t_state
                )
                self.assertEqual(res.decision, PORTFOLIO_DECISION_NO_SIGNAL, f"Unsynced cid={m['const_id']} leaked!")
        self.assertEqual(unsynced_count, 40)

        # 3d. Fast equalized 1-1 at GOAL_1_INSTANT -> synced=True, trailing_side=None -> 0 signals
        syn_11_snaps = [
            syn_dnb_m20_snaps[0],
            {
                **syn_dnb_m20_snaps[1],
                "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1,
                "match_minute": 28,
                "score_home": 1,
                "score_away": 1,
                "handicap_line": -0.75,
            },
        ]
        feat_11 = derive_live_checkpoint_features(
            syn_match,
            LIVE_ALERT_CHECKPOINT_G1,
            syn_11_snaps,
            tracking_state={"prematch_alert_decision": "SINGLE_SIGNAL", "prematch_alert_side": "away"},
        )
        assert feat_11 is not None
        self.assertTrue(feat_11["is_score_synced_with_goal_tag"])
        self.assertIsNone(feat_11["trailing_side"])
        self.assertIsNone(evaluate_live_s06(feat_11))
        self.assertIsNone(evaluate_live_m02(feat_11))

        # 3e. Anti-VAR-Leak (`cid = 397207802`): LiveFeed reports 1-0 at min 2, post-retry gameEvents returns 0-0
        m_var = self.matches_by_id[397207802]
        repo_var = InMemoryRepository()
        repo_var.upsert_match(
            {
                "const_id": 397207802,
                "live_game_id": 999397207,
                "league_name": m_var["league_name"],
                "country_name": m_var["country_name"],
                "home_team": m_var["home_team"],
                "away_team": m_var["away_team"],
                "kickoff_ts": m_var["kickoff_ts"],
                "status": "live",
                "tracking_state": {
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"],
                    "pending_baselines": ["LIVE_M10", "LIVE_M20", "LIVE_HT", "LIVE_M50"],
                    "last_score_home": 0,
                    "last_score_away": 0,
                    "goal_count": 0,
                    "current_half": 1,
                    "prematch_alert_evaluated": True,
                    "prematch_alert_decision": "SINGLE_SIGNAL",
                    "prematch_alert_rules": ["V3_OVR_E5"],
                    "prematch_alert_side": "away",
                },
            }
        )
        # Seed PRE_10M + post-retry GOAL_1_INSTANT (0-0 after VAR annulment!)
        var_snaps = _reconstruct_live_raw_snapshots(m_var)
        repo_var.save_odds_snapshot_rows(
            [r for r in var_snaps if r["checkpoint_tag"] == "PRE_10M"]
        )
        g1_var_rows = [r for r in var_snaps if r["checkpoint_tag"] == LIVE_ALERT_CHECKPOINT_G1]
        self.assertEqual(g1_var_rows[0]["score_home"], 0)
        self.assertEqual(g1_var_rows[0]["score_away"], 0)

        cfg_var = AppConfig(telegram_bot_token="123:TOK", telegram_chat_id="-1001", telegram_live_mode=LIVE_MODE_OPSI_B_AND_D)
        sent_var_cards: List[str] = []
        notifier_var = TelegramNotifier(
            bot_token="123:TOK",
            chat_id="-1001",
            enabled=True,
            urlopen_fn=lambda req, timeout=8.0: (
                sent_var_cards.append(json.loads(req.data.decode("utf-8"))["text"]),
                _MockHTTPResponse('{"ok":true,"result":{"message_id":77}}'),
            )[1],
        )

        class _DummySession:
            pass

        worker_var = CheckpointTrackerWorker(cfg_var, _DummySession(), repo_var, notifier=notifier_var)  # type: ignore[arg-type]

        async def _fake_capture_var(const_id: int, game_id: int, checkpoint_tag: str, phase: str, is_instant_goal: bool = False) -> bool:
            _ = (const_id, game_id, phase, is_instant_goal)
            if checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1:
                repo_var.save_odds_snapshot_rows(g1_var_rows)
                return True
            return False

        # LiveFeed payload shows pre-retry 1-0 at minute 2 (Home scored vs Pre-Match Alert 'away')!
        live_game_var = {
            "id": 999397207,
            "constId": 397207802,
            "scores": {"scoreOpp1": 1, "scoreOpp2": 0, "timer": {"timeSec": 120}},
            "periodName": "1st half",
        }
        with patch.object(worker_var, "capture_checkpoint_snapshot", side_effect=_fake_capture_var):
            asyncio.run(worker_var._process_single_live_game(live_game_var, repo_var.get_match(397207802)))  # type: ignore[arg-type]

        # MUST NOT leak a false LIVE_S06 alert!
        self.assertEqual(len(sent_var_cards), 0)
        self.assertEqual(len(repo_var.list_rule_evaluations(const_ids=[397207802])), 0)
        m_var_state = repo_var.get_match(397207802)["tracking_state"]  # type: ignore[index]
        self.assertIn(LIVE_ALERT_CHECKPOINT_G1, m_var_state["live_alert_evaluated_checkpoints"])
        self.assertEqual(m_var_state["live_alert_rules"], [])

        # 3f. Null `match_minute` (`cid = 396715177` + both `None`) and minute boundaries (`15` vs `16`, `92`)
        m_null = self.matches_by_id[396715177]
        snaps_null = _reconstruct_live_raw_snapshots(m_null)
        feat_null = derive_live_checkpoint_features(
            m_null, LIVE_ALERT_CHECKPOINT_G1, snaps_null, goal_events=m_null.get("goal_events")
        )
        assert feat_null is not None
        self.assertIsNone(feat_null["cp_match_minute"])
        self.assertEqual(feat_null["first_goal_minute"], 1)
        self.assertEqual(feat_null["safe_minute"], 1)
        self.assertEqual(feat_null["rem_time_fraction"], 0.9889)

        # Both cp_match_minute=None AND first_goal_minute=None -> M02 safely False, S06 still works!
        m_both_none = {**syn_match, "const_id": 880002}
        snaps_both_none = [
            {**syn_dnb_m20_snaps[0], "const_id": 880002, "handicap_line": -0.50},
            {
                **syn_dnb_m20_snaps[1],
                "const_id": 880002,
                "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1,
                "match_minute": None,
                "score_home": 0,
                "score_away": 1,
                "handicap_line": 0.25,
                "margin_pct": 5.50,
            },
        ]
        feat_both_none = derive_live_checkpoint_features(
            m_both_none,
            LIVE_ALERT_CHECKPOINT_G1,
            snaps_both_none,
            tracking_state={"prematch_alert_decision": "SINGLE_SIGNAL", "prematch_alert_side": "home"},
        )
        assert feat_both_none is not None
        self.assertIsNone(feat_both_none["safe_minute"])
        self.assertEqual(feat_both_none["rem_time_fraction"], 0.9889)
        self.assertIsNone(evaluate_live_m02(feat_both_none))
        sig_s06_none = evaluate_live_s06(feat_both_none)
        self.assertIsNotNone(sig_s06_none)

        # Minute 15 vs 16 on LIVE_M02 & minute 92 clamp (`tau = 0.0556 >= 0.05`)
        for test_min, expect_m02 in ((15, False), (16, True)):
            snaps_min = [
                {**syn_dnb_m20_snaps[0], "const_id": 880003, "handicap_line": 0.0},
                {
                    **syn_dnb_m20_snaps[1],
                    "const_id": 880003,
                    "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1,
                    "match_minute": test_min,
                    "score_home": 1,
                    "score_away": 0,
                    "handicap_line": -1.50,
                    "margin_pct": 5.50,
                },
            ]
            f_min = derive_live_checkpoint_features(
                {**syn_match, "const_id": 880003}, LIVE_ALERT_CHECKPOINT_G1, snaps_min
            )
            assert f_min is not None
            self.assertEqual(evaluate_live_m02(f_min) is not None, expect_m02, f"min={test_min}")

        snaps_m92 = [
            {**syn_dnb_m20_snaps[0], "const_id": 880004, "handicap_line": -1.0},
            {
                **syn_dnb_m20_snaps[1],
                "const_id": 880004,
                "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1,
                "match_minute": 92,
                "score_home": 1,
                "score_away": 0,
                "handicap_line": -1.50,
                "margin_pct": 5.50,
            },
        ]
        f_m92 = derive_live_checkpoint_features(
            {**syn_match, "const_id": 880004}, LIVE_ALERT_CHECKPOINT_G1, snaps_m92
        )
        assert f_m92 is not None
        self.assertEqual(f_m92["rem_time_fraction"], 0.0556)

        # 3g. IEEE-754 floating-point precision (`1.2 - 0.9 = 0.29999999999999993`) & margin tier boundaries
        self.assertEqual(classify_live_margin_tier(5.00), "ultra_tight_le5")
        self.assertEqual(classify_live_margin_tier(5.0000000001), "ultra_tight_le5")
        self.assertEqual(classify_live_margin_tier(5.01), "std_live_5_6")
        self.assertEqual(classify_live_margin_tier(6.00), "std_live_5_6")
        self.assertEqual(classify_live_margin_tier(6.01), "elevated_6_7")
        self.assertEqual(classify_live_margin_tier(7.00), "elevated_6_7")
        self.assertEqual(classify_live_margin_tier(7.01), "skewed_gt7")

        feat_ieee = {
            "const_id": 880005,
            "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1,
            "is_score_synced_with_goal_tag": True,
            "trailing_side": "away",
            "leading_side": "home",
            "safe_minute": 25,
            "pre_10m_main_line_home": 0.0,
            "live_margin_tier": "std_live_5_6",
            "line_dislocation_home": -(1.2 - 0.9),  # -0.29999999999999993 in IEEE-754!
            "fade_side": "away",
            "live_main_line_home": -1.30,
            "live_odds_home": 1.88,
            "live_odds_away": 1.90,
            "live_margin_pct": 5.50,
            "score_home": 1,
            "score_away": 0,
            "score_str": "1-0",
            "home_team": "A",
            "away_team": "B",
        }
        self.assertIsNotNone(evaluate_live_m02(feat_ieee))

        # 3h. Defensive OPPOSITE_SIDE_CONFLICT suppression & ANTI_L2 collision rejection
        sig_h = RuleSignal(
            rule_name=RULE_NAME_LIVE_S06,
            rule_version="1.0.0-live",
            triggered_checkpoint=LIVE_ALERT_CHECKPOINT_G1,
            predicted_side="home",
            line_at_trigger=0.25,
            odds_at_trigger=1.90,
            analysis_factors={"score_home": 0, "score_away": 1},
        )
        sig_a = RuleSignal(
            rule_name=RULE_NAME_LIVE_M02,
            rule_version="1.0.0-live",
            triggered_checkpoint=LIVE_ALERT_CHECKPOINT_G1,
            predicted_side="away",
            line_at_trigger=0.25,
            odds_at_trigger=1.90,
            analysis_factors={"score_home": 0, "score_away": 1},
        )
        conflict_res = resolve_live_checkpoint_portfolio(
            [sig_h, sig_a], const_id=880006, checkpoint_tag=LIVE_ALERT_CHECKPOINT_G1
        )
        self.assertEqual(conflict_res.decision, PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT)
        self.assertTrue(conflict_res.conflict_suppressed)
        self.assertFalse(conflict_res.should_send_telegram)
        self.assertEqual(len(conflict_res.to_rule_evaluation_rows()), 2)
        self.assertTrue(all(s.analysis_factors["conflict_suppressed"] for s in conflict_res.signals))

        # Defensive ANTI_L2 rejection if avoid_side matches M03 predicted_side
        feat_m20_anti = {
            "const_id": 880007,
            "checkpoint_tag": LIVE_ALERT_CHECKPOINT_M20,
            "pre_10m_main_line_home": -1.0,
            "pre_10m_main_balance_label": "skewed",
            "live_margin_tier": "std_live_5_6",
            "prematch_underdog_side": "away",
            "line_dislocation_home": -0.35,
            "fade_side": "away",
            "live_main_line_home": -1.25,
            "live_odds_home": 1.85,
            "live_odds_away": 1.92,
            "live_margin_pct": 5.80,
            "score_home": 0,
            "score_away": 0,
            "score_str": "0-0",
        }
        self.assertIsNone(
            evaluate_live_m03(
                feat_m20_anti,
                anti_signals=[{"code": "ANTI_L2", "avoid_side": "away"}],
            )
        )

    # -------------------------------------------------------------------------
    # Test 4: 3-Zone Execution Price Guardrails & Anti-Contradiction Floor
    # -------------------------------------------------------------------------

    def test_04_three_zone_execution_price_guardrails_and_anti_contradiction_floor(self) -> None:
        """Verify 3-zone price guardrails on all 161 historical signals + synthetic extreme matrix."""
        checked = 0
        for m in self.matches_live:
            snaps = _reconstruct_live_raw_snapshots(m)
            t_state = _make_live_tracking_state_from_dataset(m)
            ges = m.get("goal_events") or []
            for tag in (LIVE_ALERT_CHECKPOINT_M20, LIVE_ALERT_CHECKPOINT_G1):
                if tag not in (m.get("checkpoints") or {}):
                    continue
                port = evaluate_live_alert_portfolio(
                    m, tag, snaps, mode=LIVE_MODE_OPSI_B_AND_D, goal_events=ges, tracking_state=t_state
                )
                for sig in port.signals:
                    checked += 1
                    g = compute_execution_price_guardrails(
                        picked_side_handicap=sig.analysis_factors["picked_side_handicap"],
                        odds_at_trigger=sig.odds_at_trigger,
                        primary_rule_name=sig.rule_name,
                    )
                    # Zero self-contradiction across all 161 historical triggers!
                    self.assertFalse(g.trigger_below_ideal_floor)
                    self.assertLessEqual(g.min_acceptable_odds, sig.odds_at_trigger + 1e-9)
                    expected_pick = (
                        sig.line_at_trigger if sig.predicted_side == "home" else -sig.line_at_trigger
                    )
                    self.assertAlmostEqual(
                        sig.analysis_factors["picked_side_handicap"], expected_pick, places=2
                    )
        self.assertEqual(checked, 161)

        # Synthetic low-odds & extreme line matrix (`1.55`, `1.66`, `2.35`; lines `0.00`, `-0.25`, `+0.25`, `-3.25`)
        g_s06_155 = compute_execution_price_guardrails(0.25, 1.55, RULE_NAME_LIVE_S06)
        self.assertTrue(g_s06_155.trigger_below_ideal_floor)
        self.assertEqual(g_s06_155.min_acceptable_odds, 1.65)
        self.assertEqual(g_s06_155.min_acceptable_picked_handicap, 0.0)
        self.assertEqual(g_s06_155.hard_stop_picked_handicap, -0.25)
        self.assertEqual(g_s06_155.min_odds_at_min_line, 1.80)

        # 1.66: OK for LIVE_S06 (floor 1.65), BELOW floor for LIVE_M03 & LIVE_M02 (floor 1.68)
        self.assertFalse(compute_execution_price_guardrails(-0.25, 1.66, RULE_NAME_LIVE_S06).trigger_below_ideal_floor)
        self.assertTrue(compute_execution_price_guardrails(-0.25, 1.66, RULE_NAME_LIVE_M03).trigger_below_ideal_floor)
        self.assertTrue(compute_execution_price_guardrails(-3.25, 1.66, RULE_NAME_LIVE_M02).trigger_below_ideal_floor)

        # High odds 2.35 on M03 (`max_drop = 0.08` -> `2.27`; shift `-0.25` -> `2.30`)
        g_m03_235 = compute_execution_price_guardrails(0.00, 2.35, RULE_NAME_LIVE_M03)
        self.assertFalse(g_m03_235.trigger_below_ideal_floor)
        self.assertEqual(g_m03_235.min_acceptable_odds, 2.27)
        self.assertEqual(g_m03_235.min_odds_at_min_line, 2.30)
        self.assertEqual(g_m03_235.min_acceptable_picked_handicap, -0.25)
        self.assertEqual(g_m03_235.hard_stop_picked_handicap, -0.50)

        # 3-zone action evaluation
        self.assertEqual(g_m03_235.evaluate_market_quote(0.00, 2.27), EXECUTION_ACTION_IDEAL)
        self.assertEqual(g_m03_235.evaluate_market_quote(0.25, 2.27), EXECUTION_ACTION_IDEAL)
        self.assertEqual(g_m03_235.evaluate_market_quote(0.00, 2.26), EXECUTION_ACTION_HARD_STOP)
        self.assertEqual(g_m03_235.evaluate_market_quote(-0.25, 2.30), EXECUTION_ACTION_TOLERANSI_025)
        self.assertEqual(g_m03_235.evaluate_market_quote(-0.25, 2.29), EXECUTION_ACTION_HARD_STOP)
        self.assertEqual(g_m03_235.evaluate_market_quote(-0.50, 2.80), EXECUTION_ACTION_HARD_STOP)

    # -------------------------------------------------------------------------
    # Test 5: Strict Telegram HTML Validation (All 159 Cards + Adversarial + CLI)
    # -------------------------------------------------------------------------

    def test_05_telegram_html_validation_all_159_historical_cards_adversarial_and_cli(self) -> None:
        """Validate all 159 historical live cards, extreme adversarial characters, and `--send-test-live` CLI."""
        self.assertIs(format_live_portfolio_telegram_html, format_live_alert_html)

        total_cards = 0
        d_badge_cards = 0
        b_only_cards = 0
        confluence_cards = 0
        m20_cont_cards = 0
        reversal_card_seen = False

        for m in self.matches_live:
            cid = int(m["const_id"])
            snaps = _reconstruct_live_raw_snapshots(m)
            t_state = _make_live_tracking_state_from_dataset(m)
            ges = m.get("goal_events") or []

            if LIVE_ALERT_CHECKPOINT_M20 in (m.get("checkpoints") or {}):
                p20 = evaluate_live_alert_portfolio(
                    m, LIVE_ALERT_CHECKPOINT_M20, snaps, mode=LIVE_MODE_OPSI_B_AND_D, goal_events=ges, tracking_state=t_state
                )
                if p20.should_send_telegram:
                    total_cards += 1
                    b_only_cards += 1
                    card = format_live_alert_html(p20)
                    validate_telegram_html(card)
                    self.assertLessEqual(len(card), MAX_TELEGRAM_HTML_LENGTH)
                    self.assertIn("🔥", card)
                    self.assertIn("[OPSI B]", card)
                    self.assertIn("kompensasi odds", card)
                    self.assertIn("HARD STOP", card)
                    self.assertNotIn("+0.00", card)
                    self.assertNotIn("-0.00", card)
                    t_state["live_alert_summary_m20"] = p20.to_m20_summary_dict(telegram_sent=True)

            if LIVE_ALERT_CHECKPOINT_G1 in (m.get("checkpoints") or {}):
                pg1 = evaluate_live_alert_portfolio(
                    m, LIVE_ALERT_CHECKPOINT_G1, snaps, mode=LIVE_MODE_OPSI_B_AND_D, goal_events=ges, tracking_state=t_state
                )
                if pg1.should_send_telegram:
                    total_cards += 1
                    card = format_live_alert_html(pg1)
                    validate_telegram_html(card)
                    self.assertLessEqual(len(card), MAX_TELEGRAM_HTML_LENGTH)
                    self.assertIn("kompensasi odds", card)
                    self.assertIn("HARD STOP", card)
                    self.assertNotIn("+0.00", card)
                    self.assertNotIn("-0.00", card)
                    if RULE_NAME_LIVE_S06 in pg1.triggered_rules:
                        d_badge_cards += 1
                        self.assertIn("💎", card)
                        self.assertIn("[OPSI D &amp; B]", card)
                    else:
                        b_only_cards += 1
                        self.assertIn("🔥", card)
                        self.assertIn("[OPSI B]", card)
                    if pg1.is_confluence:
                        confluence_cards += 1
                        self.assertIn("✨", card)
                        self.assertIn("LIVE DOUBLE CONFLUENCE", card)
                    if pg1.prior_live_m20_alert is not None:
                        m20_cont_cards += 1
                        self.assertIn("Konteks Lintas-Checkpoint", card)
                        self.assertIn("+0.5u", card)
                    if cid == 397631038:
                        reversal_card_seen = True
                        self.assertIn(CAUTION_OPPOSITE_TO_PREMATCH_ALERT, card)
                        self.assertIn("PERINGATAN BERLAWANAN ARAH PRE-MATCH ALERT", card)

        self.assertEqual(total_cards, 159)
        self.assertEqual(d_badge_cards, 39)
        self.assertEqual(b_only_cards, 120)
        self.assertEqual(confluence_cards, 2)
        self.assertEqual(m20_cont_cards, 17)
        self.assertTrue(reversal_card_seen)

        # Adversarial extreme card: >150-char names with `& < > " '`, test banner, wait floor,
        # opposite Pre-Match warning, AND opposite LIVE_M20 warning simultaneously!
        adv_match = {
            "const_id": 999888,
            "league_name": 'Super <League> & "Elite" \'Cup\' ' + ("X" * 150),
            "country_name": "North & <South> Land",
            "home_team": 'Brighton & <Hove> "Albion" \'U21\' ' + ("H" * 150),
            "away_team": 'A<B>C & "D\'E" Athletic ' + ("A" * 150),
            "kickoff_ts": "2026-11-29T13:00:00+00:00",
        }
        adv_snaps = [
            {
                "const_id": 999888,
                "checkpoint_tag": "PRE_10M",
                "captured_at": "2026-11-29T12:50:00+00:00",
                "handicap_line": 0.00,
                "odds_home": 1.88,
                "odds_away": 1.88,
                "odds_diff": 0.0,
                "margin_pct": 6.38,
                "is_main_balanced": True,
                "market_balance_label": "skewed",
            },
            {
                "const_id": 999888,
                "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1,
                "captured_at": "2026-11-29T13:30:00+00:00",
                "match_minute": 30,
                "score_home": 1,
                "score_away": 0,
                "handicap_line": -0.25,
                "odds_home": 2.40,
                "odds_away": 1.55,  # BELOW 1.68 ideal floor -> TUNGGU ODDS NAIK!
                "odds_diff": 0.85,
                "margin_pct": 6.18,
                "is_main_balanced": True,
                "market_balance_label": "skewed",
            },
        ]
        # Note: L_live = -0.25, score 1-0 -> L_rem = +0.75, L_exp = 0 -> disloc = +0.75 -> wait, we want away fade so L_live = -1.50 (picked away +1.50) or L_live = -0.25 with score 0-0; let's set L_live = -1.50 so L_rem = -0.50 -> fade_side = 'away' = trail!
        adv_snaps[1]["handicap_line"] = -1.50
        adv_state = {
            "prematch_alert_decision": "SINGLE_SIGNAL",
            "prematch_alert_rules": ["SNIPER_TB02_TB01"],
            "prematch_alert_side": "home",  # Opposite to 'away'
            "live_alert_summary_m20": {
                "rules": [RULE_NAME_LIVE_M03],
                "predicted_side": "home",  # Opposite to 'away'
                "line_at_trigger_home": -0.25,
                "picked_side_handicap": -0.25,
                "odds_at_trigger": 1.88,
            },
        }
        adv_port = evaluate_live_alert_portfolio(
            adv_match, LIVE_ALERT_CHECKPOINT_G1, adv_snaps, mode=LIVE_MODE_OPSI_B_AND_D, tracking_state=adv_state
        )
        self.assertEqual(adv_port.triggered_rules, [RULE_NAME_LIVE_M02])
        self.assertTrue(adv_port.execution_guardrails.trigger_below_ideal_floor)  # type: ignore[union-attr]
        self.assertIn(CAUTION_TRIGGER_BELOW_IDEAL_FLOOR, adv_port.advisory_cautions)
        self.assertIn(CAUTION_OPPOSITE_TO_PREMATCH_ALERT, adv_port.advisory_cautions)
        self.assertIn(CAUTION_OPPOSITE_TO_PRIOR_M20, adv_port.advisory_cautions)

        adv_html = format_live_alert_html(adv_port, is_test_alert=True)
        validate_telegram_html(adv_html)
        self.assertLessEqual(len(adv_html), MAX_TELEGRAM_HTML_LENGTH)
        self.assertIn("[PESAN UJI COBA LIVE / TEST ALERT]", adv_html)
        self.assertIn("⏸️", adv_html)
        self.assertIn("TUNGGU ODDS NAIK", adv_html)
        self.assertIn(CAUTION_OPPOSITE_TO_PREMATCH_ALERT, adv_html)
        self.assertIn(CAUTION_OPPOSITE_TO_PRIOR_M20, adv_html)
        self.assertIn("&amp;", adv_html)
        self.assertIn("&lt;Hove&gt;", adv_html)

        # CLI `--send-test-live` dry-run when credentials empty (MUST return 0 & make 0 network calls!)
        sample_live = build_sample_test_live_portfolio_result()
        self.assertEqual(sample_live.triggered_rules, [RULE_NAME_LIVE_S06])
        self.assertIn(SUB_TRIGGER_LIVE_M07, sample_live.sub_triggers)
        self.assertIn(SUB_TRIGGER_LIVE_M06, sample_live.sub_triggers)

        buf_dry = io.StringIO()
        with (
            patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""}, clear=False),
            patch("src.config.AppConfig.from_env", return_value=AppConfig(telegram_bot_token="", telegram_chat_id="")),
            contextlib.redirect_stdout(buf_dry),
        ):
            rc_dry = telegram_cli_main(["--send-test-live"])
        self.assertEqual(rc_dry, 0)
        self.assertIn("[PESAN UJI COBA LIVE / TEST ALERT]", buf_dry.getvalue())
        self.assertIn("SAFE DRY-RUN", buf_dry.getvalue())

        # CLI `--send-test-live` with credentials & mocked HTTP POST
        captured_cli_posts: List[Dict[str, Any]] = []

        def _fake_cli_post(req: Any, timeout: float = 8.0) -> _MockHTTPResponse:
            _ = timeout
            captured_cli_posts.append(json.loads(req.data.decode("utf-8")))
            return _MockHTTPResponse('{"ok":true,"result":{"message_id":9902}}')

        buf_live = io.StringIO()
        with (
            patch("urllib.request.urlopen", side_effect=_fake_cli_post),
            contextlib.redirect_stdout(buf_live),
        ):
            rc_live = telegram_cli_main(
                ["--send-test-live", "--token", "999:LIVE_TOK", "--chat-id", "-100999"]
            )
        self.assertEqual(rc_live, 0)
        self.assertEqual(len(captured_cli_posts), 1)
        self.assertIn("[PESAN UJI COBA LIVE / TEST ALERT]", captured_cli_posts[0]["text"])
        validate_telegram_html(captured_cli_posts[0]["text"])

    # -------------------------------------------------------------------------
    # Test 6: Full Worker Lifecycle Coexistence, Idempotency, Crash Recovery, & FT Settlement
    # -------------------------------------------------------------------------

    def test_06_worker_full_lifecycle_coexistence_idempotency_crash_recovery_and_ft_settlement(self) -> None:
        """
        Verify complete Pre-Match + Live coexistence inside `CheckpointTrackerWorker` +
        `FTSettlementWorker` + `run_ft_backfill`:
          - PRE_10M (`telegram_sent=True`) NEVER blocks LIVE_M20 or GOAL_1_INSTANT.
          - LIVE_M20 (`telegram_sent=True`) NEVER blocks GOAL_1_INSTANT (`cid = 397949747`).
          - In-flight Layer-2 fallback resolves `prematch_alert_side` from `rule_evaluations`.
          - Crash mid-flight before `update_match_state` sends 0 duplicate Telegrams & inserts 0 duplicate DB rows.
          - Pure Live match (`prematch_alert_rules == []`) defers on `1xbet_fallback` and settles on `external_api` backfill.
          - No-signal match + `OPSI_D_ONLY` `LIVE_M20` perform `0` DB queries.
          - Orphan crash row at FT is recovered and settled silently (`0` Telegram sends at FT).
          - Telegram error isolation never breaks `update_match_state`.
        """
        raw_repo = InMemoryRepository()
        cached_repo = CachedDatabaseRepository(primary=raw_repo)

        sent_messages: List[str] = []

        def _mock_tg_urlopen(req: Any, timeout: float = 8.0) -> _MockHTTPResponse:
            _ = timeout
            body = json.loads(req.data.decode("utf-8"))
            sent_messages.append(body["text"])
            return _MockHTTPResponse(f'{{"ok":true,"result":{{"message_id":{1000 + len(sent_messages)}}}}}')

        class _DummySession:
            pass

        cfg = AppConfig(
            telegram_bot_token="777:BOT_TOKEN",
            telegram_chat_id="-100777",
            telegram_alerts_enabled=True,
            telegram_live_mode=LIVE_MODE_OPSI_B_AND_D,
            ft_settlement_delay_minutes=120,
        )
        notifier = TelegramNotifier(
            bot_token=cfg.telegram_bot_token,
            chat_id=cfg.telegram_chat_id,
            enabled=True,
            urlopen_fn=_mock_tg_urlopen,
        )
        worker = CheckpointTrackerWorker(cfg, _DummySession(), cached_repo, notifier=notifier)  # type: ignore[arg-type]

        # ---- Match A: Continuity M03 -> S06 (`cid = 397949747`) with PRE_10M already sent! ----
        m_a = self.matches_by_id[397949747]
        snaps_a = _reconstruct_live_raw_snapshots(m_a)
        ko_a = datetime(2026, 11, 30, 11, 0, tzinfo=timezone.utc)
        cached_repo.upsert_match(
            {
                "const_id": 397949747,
                "live_game_id": 500001,
                "league_name": m_a["league_name"],
                "country_name": m_a["country_name"],
                "home_team": m_a["home_team"],
                "away_team": m_a["away_team"],
                "kickoff_ts": ko_a.isoformat(),
                "status": "live",
                "tracking_state": {
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M1", "LIVE_M10"],
                    "pending_baselines": ["LIVE_M20", "LIVE_HT", "LIVE_M50"],
                    "last_score_home": 0,
                    "last_score_away": 0,
                    "goal_count": 0,
                    "current_half": 1,
                    "prematch_alert_evaluated": True,
                    "prematch_alert_decision": "SINGLE_SIGNAL",
                    "prematch_alert_rules": ["V3_OVR_E5"],
                    "prematch_alert_side": "home",
                    "prematch_line_at_trigger_home": 2.00,
                    "prematch_odds_at_trigger": 1.72,
                    "prematch_telegram_sent": True,
                },
            }
        )
        # Seed PRE_10M snapshot + PRE_10M rule_evaluation with `telegram_sent=True`
        cached_repo.save_odds_snapshot_rows([r for r in snaps_a if r["checkpoint_tag"] == "PRE_10M"])
        cached_repo.insert_rule_evaluation(
            {
                "const_id": 397949747,
                "rule_name": "V3_OVR_E5",
                "rule_version": "4.0.0",
                "triggered_checkpoint": "PRE_10M",
                "predicted_side": "home",
                "line_at_trigger": 2.00,
                "odds_at_trigger": 1.72,
                "outcome": "pending",
                "analysis_factors": {"telegram_sent": True, "telegram_message_id": 500},
            }
        )

        async def _capture_a(const_id: int, game_id: int, checkpoint_tag: str, phase: str, is_instant_goal: bool = False) -> bool:
            _ = (game_id, phase, is_instant_goal)
            rows = [r for r in snaps_a if r["checkpoint_tag"] == checkpoint_tag]
            if rows:
                cached_repo.save_odds_snapshot_rows(rows)
                return True
            return False

        # Tick 1: minute 20 (0-0) -> LIVE_M20 triggers LIVE_M03 despite PRE_10M telegram_sent=True!
        game_a_m20 = {"id": 500001, "constId": 397949747, "scores": {"scoreOpp1": 0, "scoreOpp2": 0, "timer": {"timeSec": 1200}}, "periodName": "1st half"}
        with patch.object(worker, "capture_checkpoint_snapshot", side_effect=_capture_a):
            asyncio.run(worker._process_single_live_game(game_a_m20, cached_repo.get_match(397949747)))  # type: ignore[arg-type]

        self.assertEqual(len(sent_messages), 1)
        self.assertIn("LIVE_M03", sent_messages[0])
        st_a1 = cached_repo.get_match(397949747)["tracking_state"]  # type: ignore[index]
        self.assertEqual(st_a1["prematch_alert_rules"], ["V3_OVR_E5"])  # untouched!
        self.assertEqual(st_a1["prematch_alert_side"], "home")          # untouched!
        self.assertEqual(st_a1["live_alert_rules"], [RULE_NAME_LIVE_M03])
        self.assertEqual(st_a1["live_alert_evaluated_checkpoints"], [LIVE_ALERT_CHECKPOINT_M20])
        self.assertIsNotNone(st_a1.get("live_alert_summary_m20"))

        # Tick 2: minute 49 (0-1) -> GOAL_1_INSTANT triggers LIVE_S06 despite PRE_10M & LIVE_M20 telegram_sent=True!
        game_a_g1 = {"id": 500001, "constId": 397949747, "scores": {"scoreOpp1": 0, "scoreOpp2": 1, "timer": {"timeSec": 2940}}, "periodName": "2nd half"}
        with patch.object(worker, "capture_checkpoint_snapshot", side_effect=_capture_a):
            asyncio.run(worker._process_single_live_game(game_a_g1, cached_repo.get_match(397949747)))  # type: ignore[arg-type]

        self.assertEqual(len(sent_messages), 2)
        self.assertIn("LIVE_S06", sent_messages[1])
        self.assertIn("💎", sent_messages[1])
        self.assertIn("Konteks Lintas-Checkpoint", sent_messages[1])
        st_a2 = cached_repo.get_match(397949747)["tracking_state"]  # type: ignore[index]
        self.assertEqual(st_a2["live_alert_rules"], [RULE_NAME_LIVE_M03, RULE_NAME_LIVE_S06])
        self.assertEqual(
            st_a2["live_alert_evaluated_checkpoints"],
            [LIVE_ALERT_CHECKPOINT_M20, LIVE_ALERT_CHECKPOINT_G1],
        )
        self.assertEqual(len(cached_repo.list_rule_evaluations(const_ids=[397949747])), 3)  # PRE_10M + M03 + S06

        # Crash recovery test on Match A: wipe `live_alert_evaluated_checkpoints` & re-run GOAL_1_INSTANT hook
        st_crash = copy.deepcopy(st_a2)
        st_crash["live_alert_evaluated_checkpoints"] = [LIVE_ALERT_CHECKPOINT_M20]
        from src.engine.state_machine import MatchTrackingState
        asyncio.run(
            worker._evaluate_and_dispatch_live_alerts(
                match=cached_repo.get_match(397949747),  # type: ignore[arg-type]
                state=MatchTrackingState.from_dict(st_crash, status="live"),
                checkpoint_tag=LIVE_ALERT_CHECKPOINT_G1,
                merged_state=st_crash,
                evaluated_at=datetime.now(timezone.utc),
                first_goal_minute=49,
            )
        )
        # Layer-2 idempotency MUST block duplicate Telegram send AND duplicate DB insert!
        self.assertEqual(len(sent_messages), 2)
        self.assertEqual(len(cached_repo.list_rule_evaluations(const_ids=[397949747])), 3)

        # ---- Match B: In-Flight Pre-Upgrade Fallback (`prematch_alert_side` missing in RAM!) ----
        m_b = self.matches_by_id[395676312]  # Confluence S06 + M02!
        snaps_b = _reconstruct_live_raw_snapshots(m_b)
        cached_repo.upsert_match(
            {
                "const_id": 395676312,
                "live_game_id": 500002,
                "league_name": m_b["league_name"],
                "country_name": m_b["country_name"],
                "home_team": m_b["home_team"],
                "away_team": m_b["away_team"],
                "kickoff_ts": ko_a.isoformat(),
                "status": "live",
                "tracking_state": {
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M1", "LIVE_M10", "LIVE_M20", "LIVE_HT"],
                    "pending_baselines": ["LIVE_M50"],
                    "last_score_home": 0,
                    "last_score_away": 0,
                    "goal_count": 0,
                    "current_half": 2,
                    "prematch_alert_evaluated": True,
                    "prematch_alert_decision": "SINGLE_SIGNAL",
                    "prematch_alert_rules": ["V3_WK_E1"],
                    # Intentionally OMIT `prematch_alert_side` to test Layer-2 in-flight fallback!
                    "prematch_telegram_sent": True,
                    "live_alert_evaluated_checkpoints": [LIVE_ALERT_CHECKPOINT_M20],
                    "live_alert_rules": [],
                },
            }
        )
        cached_repo.save_odds_snapshot_rows([r for r in snaps_b if r["checkpoint_tag"] == "PRE_10M"])
        cached_repo.insert_rule_evaluation(
            {
                "const_id": 395676312,
                "rule_name": "V3_WK_E1",
                "rule_version": "4.0.0",
                "triggered_checkpoint": "PRE_10M",
                "predicted_side": "away",
                "line_at_trigger": -1.50,
                "odds_at_trigger": 1.85,
                "outcome": "pending",
                "analysis_factors": {"telegram_sent": True},
            }
        )
        # Note: in dataset, 395676312 goal is at min 51 (in real live tick <=50; use min 48 to schedule GOAL_1_INSTANT cleanly while saved snapshot has actual min 51)
        async def _capture_b(const_id: int, game_id: int, checkpoint_tag: str, phase: str, is_instant_goal: bool = False) -> bool:
            _ = (const_id, game_id, phase, is_instant_goal)
            rows = [r for r in snaps_b if r["checkpoint_tag"] == checkpoint_tag]
            if rows:
                cached_repo.save_odds_snapshot_rows(rows)
                return True
            return False

        game_b_g1 = {"id": 500002, "constId": 395676312, "scores": {"scoreOpp1": 1, "scoreOpp2": 0, "timer": {"timeSec": 2880}}, "periodName": "2nd half"}
        with patch.object(worker, "capture_checkpoint_snapshot", side_effect=_capture_b):
            asyncio.run(worker._process_single_live_game(game_b_g1, cached_repo.get_match(395676312)))  # type: ignore[arg-type]

        # Must send 1 merged confluence card (`LIVE_S06 + LIVE_M02`) & write 2 live DB rows!
        self.assertEqual(len(sent_messages), 3)
        self.assertIn("LIVE DOUBLE CONFLUENCE", sent_messages[2])
        b_evals = cached_repo.list_rule_evaluations(const_ids=[395676312])
        self.assertEqual(len(b_evals), 3)  # PRE_10M + LIVE_S06 + LIVE_M02
        self.assertEqual(
            {r["rule_name"] for r in b_evals if r["triggered_checkpoint"] == LIVE_ALERT_CHECKPOINT_G1},
            {RULE_NAME_LIVE_S06, RULE_NAME_LIVE_M02},
        )

        # ---- Match C: Pure Live Match (`prematch_alert_rules == []`) -> 1xbet_fallback then backfill upgrade ----
        cached_repo.upsert_match(
            {
                "const_id": 900101,
                "league_name": "Pure Live League",
                "home_team": "Pure Home",
                "away_team": "Pure Away",
                "kickoff_ts": ko_a.isoformat(),
                "status": "awaiting_ft",
                "tracking_state": {
                    "last_score_home": 0,
                    "last_score_away": 0,
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M20", "LIVE_M50"],
                    "prematch_alert_evaluated": True,
                    "prematch_alert_rules": [],
                    "live_alert_evaluated_checkpoints": [LIVE_ALERT_CHECKPOINT_M20],
                    "live_alert_rules": [RULE_NAME_LIVE_M03],
                },
            }
        )
        cached_repo.insert_rule_evaluation(
            {
                "const_id": 900101,
                "rule_name": RULE_NAME_LIVE_M03,
                "rule_version": "1.0.0-live",
                "triggered_checkpoint": LIVE_ALERT_CHECKPOINT_M20,
                "predicted_side": "away",
                "line_at_trigger": -1.25,  # Away +1.25
                "odds_at_trigger": 1.90,
                "outcome": "pending",
                "analysis_factors": {"signal_phase": "live", "picked_side_handicap": 1.25},
            }
        )

        # ---- Match D: No-signal match -> MUST perform 0 DB queries at FT! ----
        cached_repo.upsert_match(
            {
                "const_id": 900102,
                "league_name": "Quiet League",
                "home_team": "Quiet Home",
                "away_team": "Quiet Away",
                "kickoff_ts": ko_a.isoformat(),
                "status": "awaiting_ft",
                "tracking_state": {
                    "last_score_home": 1,
                    "last_score_away": 0,
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M20", "GOAL_1_INSTANT"],
                    "prematch_alert_evaluated": True,
                    "prematch_alert_rules": [],
                    "live_alert_evaluated_checkpoints": [LIVE_ALERT_CHECKPOINT_M20, LIVE_ALERT_CHECKPOINT_G1],
                    "live_alert_rules": [],
                },
            }
        )

        # ---- Match E: Crash-safe orphan live row (completed GOAL_1_INSTANT NOT in evaluated list!) ----
        cached_repo.upsert_match(
            {
                "const_id": 900103,
                "league_name": "Orphan League",
                "home_team": "Orphan Home",
                "away_team": "Orphan Away",
                "kickoff_ts": ko_a.isoformat(),
                "status": "awaiting_ft",
                "tracking_state": {
                    "last_score_home": 1,
                    "last_score_away": 0,
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "GOAL_1_INSTANT"],
                    "prematch_alert_evaluated": True,
                    "prematch_alert_rules": [],
                    # Crash happened before `live_alert_evaluated_checkpoints` & `live_alert_rules` were written!
                },
            }
        )
        cached_repo.insert_rule_evaluation(
            {
                "const_id": 900103,
                "rule_name": RULE_NAME_LIVE_M02,
                "rule_version": "1.0.0-live",
                "triggered_checkpoint": LIVE_ALERT_CHECKPOINT_G1,
                "predicted_side": "away",
                "line_at_trigger": -1.50,  # Away +1.50
                "odds_at_trigger": 1.85,
                "outcome": "pending",
                "analysis_factors": {"signal_phase": "live"},
            }
        )

        # Move Match A to awaiting_ft for FT settlement
        cached_repo.update_match_state(397949747, "awaiting_ft", st_a2)

        class _TestResolver(MultiSourceFTResolver):
            def prewarm_1xbet_results(self, matches: List[Dict[str, Any]]) -> int:
                return len(matches)

            def resolve_match(self, match: Dict[str, Any], now: Any = None) -> Optional[FTScoreResolution]:
                _ = now
                cid = int(match["const_id"])
                if cid == 397949747:
                    return FTScoreResolution(1, 2, "flashscore", "fuzzy_team_match")
                if cid == 900101:
                    return None  # -> 1xbet_fallback!
                if cid == 900102:
                    return FTScoreResolution(1, 0, "flashscore", "fuzzy_team_match")
                if cid == 900103:
                    return FTScoreResolution(2, 1, "flashscore", "fuzzy_team_match")
                return None

        queried_eval_cids: List[int] = []
        orig_list = cached_repo.list_rule_evaluations

        def _spy_list_evals(const_ids: Optional[Sequence[int]] = None, outcome: Optional[str] = None, page_size: int = 1000) -> List[Dict[str, Any]]:
            if const_ids:
                queried_eval_cids.extend(int(c) for c in const_ids)
            return orig_list(const_ids=const_ids, outcome=outcome, page_size=page_size)

        settler = FTSettlementWorker(config=cfg, repository=cached_repo, resolver=_TestResolver(cfg))
        settle_time = ko_a + timedelta(minutes=150)

        with (
            patch.object(cached_repo, "list_rule_evaluations", side_effect=_spy_list_evals),
            patch(
                "src.notifications.telegram_notifier.TelegramNotifier.send_html_message",
                side_effect=AssertionError("FT settlement MUST NEVER send Telegram messages!"),
            ),
        ):
            settler.settle_awaiting_matches(now=settle_time)

        # 900102 (no-signal) MUST have performed 0 DB queries; 900101 skipped because 1xbet_fallback!
        self.assertNotIn(900102, queried_eval_cids)
        self.assertNotIn(900101, queried_eval_cids)
        self.assertIn(397949747, queried_eval_cids)
        self.assertIn(900103, queried_eval_cids)

        # Match A: ALL 3 rows (PRE_10M + LIVE_M20 + GOAL_1_INSTANT) settled to `'win'` at FT 1-2!
        a_evals_after = cached_repo.list_rule_evaluations(const_ids=[397949747])
        self.assertEqual([r["outcome"] for r in a_evals_after], ["win", "win", "win"])

        # Match E (orphan crash row): recovered and settled to `'win'` at FT 2-1 (Away +1.50)!
        e_eval_after = cached_repo.list_rule_evaluations(const_ids=[900103])[0]
        self.assertEqual(e_eval_after["outcome"], "win")
        self.assertEqual(e_eval_after["analysis_factors"]["pnl_units"], 0.85)

        # Match C (pure Live match on 1xbet_fallback): deferred & still `'pending'`!
        c_eval_fb = cached_repo.list_rule_evaluations(const_ids=[900101])[0]
        self.assertEqual(c_eval_fb["outcome"], "pending")
        self.assertEqual(
            cached_repo.get_match(900101)["tracking_state"].get("rule_settlement_deferred"),  # type: ignore[index]
            "awaiting_verified_external_api_ft",
        )

        # Backfill Match C to `external_api` FT 1-1 -> settles silently to `'win'` (`+0.90u`)!
        class _BackfillC(MultiSourceFTResolver):
            def prewarm_1xbet_results(self, matches: List[Dict[str, Any]]) -> int:
                return len(matches)

            def resolve_match(self, match: Dict[str, Any], now: Any = None) -> Optional[FTScoreResolution]:
                _ = now
                if int(match["const_id"]) == 900101:
                    return FTScoreResolution(1, 1, "1xbet_results", "exact_live_id")
                return None

        with patch(
            "src.notifications.telegram_notifier.TelegramNotifier.send_html_message",
            side_effect=AssertionError("FT backfill MUST NEVER send Telegram messages!"),
        ):
            bf_res = run_ft_backfill(
                config=cfg, repository=cached_repo, resolver=_BackfillC(cfg), dry_run=False, now=settle_time + timedelta(minutes=30)
            )
        self.assertEqual(bf_res["results"]["rule_evaluations_settled_count"], 1)
        c_eval_final = cached_repo.list_rule_evaluations(const_ids=[900101])[0]
        self.assertEqual(c_eval_final["outcome"], "win")
        self.assertEqual(c_eval_final["analysis_factors"]["pnl_units"], 0.90)
        self.assertNotIn("rule_settlement_deferred", cached_repo.get_match(900101)["tracking_state"])  # type: ignore[index]

        # ---- Match F: OPSI_D_ONLY mode -> 0 DB queries on LIVE_M20 & no-signal GOAL_1_INSTANT ----
        cfg_d_only = AppConfig(telegram_live_mode=LIVE_MODE_OPSI_D_ONLY)
        repo_d = InMemoryRepository()
        repo_d.upsert_match(
            {
                "const_id": 900201,
                "live_game_id": 500201,
                "home_team": "D Home",
                "away_team": "D Away",
                "kickoff_ts": ko_a.isoformat(),
                "status": "live",
                "tracking_state": {
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M20"],
                    "prematch_alert_decision": "NO_SIGNAL",
                    "prematch_alert_rules": [],
                },
            }
        )
        worker_d = CheckpointTrackerWorker(cfg_d_only, _DummySession(), repo_d, notifier=TelegramNotifier(enabled=False))  # type: ignore[arg-type]
        with (
            patch.object(repo_d, "list_odds_snapshots", side_effect=AssertionError("OPSI_D_ONLY must perform 0 snapshot queries on LIVE_M20/NO_SIGNAL G1!")),
            patch.object(repo_d, "list_rule_evaluations", side_effect=AssertionError("OPSI_D_ONLY must perform 0 rule queries!")),
        ):
            st_d = copy.deepcopy(repo_d.get_match(900201)["tracking_state"])  # type: ignore[index]
            asyncio.run(
                worker_d._evaluate_and_dispatch_live_alerts(
                    match=repo_d.get_match(900201),  # type: ignore[arg-type]
                    state=MatchTrackingState.from_dict(st_d, status="live"),
                    checkpoint_tag=LIVE_ALERT_CHECKPOINT_M20,
                    merged_state=st_d,
                    evaluated_at=datetime.now(timezone.utc),
                )
            )
            st_d["completed_checkpoints"].append(LIVE_ALERT_CHECKPOINT_G1)
            asyncio.run(
                worker_d._evaluate_and_dispatch_live_alerts(
                    match=repo_d.get_match(900201),  # type: ignore[arg-type]
                    state=MatchTrackingState.from_dict(st_d, status="live"),
                    checkpoint_tag=LIVE_ALERT_CHECKPOINT_G1,
                    merged_state=st_d,
                    evaluated_at=datetime.now(timezone.utc),
                )
            )
            # And FT settlement MUST ALSO perform 0 DB queries!
            settled_d = settle_pending_rule_evaluations_for_match(
                repository=repo_d,
                const_id=900201,
                final_score_home=1,
                final_score_away=0,
                score_source="external_api",
                tracking_state=st_d,
            )
            self.assertEqual(settled_d, 0)
        self.assertEqual(
            st_d["live_alert_evaluated_checkpoints"],
            [LIVE_ALERT_CHECKPOINT_M20, LIVE_ALERT_CHECKPOINT_G1],
        )

        # ---- Match G: Error isolation — Telegram raising unexpected exception NEVER blocks update_match_state ----
        repo_err = InMemoryRepository()
        repo_err.upsert_match(
            {
                "const_id": 397949747,
                "live_game_id": 500301,
                "league_name": m_a["league_name"],
                "country_name": m_a["country_name"],
                "home_team": m_a["home_team"],
                "away_team": m_a["away_team"],
                "kickoff_ts": ko_a.isoformat(),
                "status": "live",
                "tracking_state": {
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"],
                    "pending_baselines": ["LIVE_M20", "LIVE_HT", "LIVE_M50"],
                    "last_score_home": 0,
                    "last_score_away": 0,
                    "goal_count": 0,
                    "current_half": 1,
                },
            }
        )
        repo_err.save_odds_snapshot_rows([r for r in snaps_a if r["checkpoint_tag"] == "PRE_10M"])
        worker_err = CheckpointTrackerWorker(cfg, _DummySession(), repo_err, notifier=notifier)  # type: ignore[arg-type]

        async def _capture_err(const_id: int, game_id: int, checkpoint_tag: str, phase: str, is_instant_goal: bool = False) -> bool:
            _ = (const_id, game_id, phase, is_instant_goal)
            rows = [r for r in snaps_a if r["checkpoint_tag"] == checkpoint_tag]
            if rows:
                repo_err.save_odds_snapshot_rows(rows)
                return True
            return False

        with (
            patch.object(worker_err, "capture_checkpoint_snapshot", side_effect=_capture_err),
            patch.object(notifier, "send_live_portfolio_alert_async", side_effect=RuntimeError("Simulated fatal Telegram crash")),
        ):
            trig_err = asyncio.run(
                worker_err._process_single_live_game(
                    {"id": 500301, "constId": 397949747, "scores": {"scoreOpp1": 0, "scoreOpp2": 0, "timer": {"timeSec": 1200}}, "periodName": "1st half"},
                    repo_err.get_match(397949747),  # type: ignore[arg-type]
                )
            )
        # Live checkpoint tracking MUST succeed cleanly despite Telegram exception!
        self.assertEqual(trig_err, 1)
        self.assertIn(LIVE_ALERT_CHECKPOINT_M20, repo_err.get_match(397949747)["tracking_state"]["completed_checkpoints"])  # type: ignore[index]

    # -------------------------------------------------------------------------
    # Test 7: Full 2,205-Match Population Settlement Audit (311/311 Settled, 1,963 Zero-Query)
    # -------------------------------------------------------------------------

    def test_07_full_2205_population_coexistence_settlement_zero_egress_audit(self) -> None:
        """
        Replay all 2,205 historical matches through Pre-Match + Live persistence + FT settlement
        and verify:
          - 100% of pending rows (`150` Pre-Match + `161` Live = `311` rows, including all `101`
            pure-Live matches with `prematch_alert_rules == []`) settle to `0` remaining `'pending'`.
          - Exact `1,963 / 2,205` (`89.02%`) no-signal matches perform `0` `list_rule_evaluations` DB queries!
        """
        repo = InMemoryRepository()
        pm_rows_inserted = 0
        live_rows_inserted = 0

        for m in self.matches_live:
            cid = int(m["const_id"])
            snaps = _reconstruct_live_raw_snapshots(m)
            t_state = _make_live_tracking_state_from_dataset(m)
            ges = m.get("goal_events") or []

            # Insert Pre-Match rows (138 valid + 3 conflict = 150 rows across 141 matches)
            pm = m["prematch_summary"]
            pm_rules = list(pm.get("alert_triggered_rules") or [])
            pm_dec = pm.get("alert_decision")
            if pm_rules:
                for r_name in pm_rules:
                    side = pm.get("alert_predicted_side") or "home"
                    repo.insert_rule_evaluation(
                        {
                            "const_id": cid,
                            "rule_name": r_name,
                            "rule_version": "4.0.0",
                            "triggered_checkpoint": "PRE_10M",
                            "predicted_side": side,
                            "line_at_trigger": float(pm.get("ref_handicap_line_3pt") or 0.0),
                            "odds_at_trigger": 1.85,
                            "outcome": "pending",
                            "analysis_factors": {
                                "conflict_suppressed": pm_dec == PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT,
                                "telegram_sent": pm_dec in (PORTFOLIO_DECISION_SINGLE_SIGNAL, PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE),
                            },
                        }
                    )
                    pm_rows_inserted += 1

            eval_cps: List[str] = []
            live_rules: List[str] = []
            for tag in (LIVE_ALERT_CHECKPOINT_M20, LIVE_ALERT_CHECKPOINT_G1):
                if tag not in (m.get("checkpoints") or {}):
                    continue
                port = evaluate_live_alert_portfolio(
                    m, tag, snaps, mode=LIVE_MODE_OPSI_B_AND_D, goal_events=ges, tracking_state=t_state
                )
                eval_cps.append(tag)
                if port.signals:
                    live_rows_inserted += persist_live_portfolio_evaluations_idempotent(repo, port)
                    for r_name in port.triggered_rules:
                        if r_name not in live_rules:
                            live_rules.append(r_name)
                    if tag == LIVE_ALERT_CHECKPOINT_M20:
                        t_state["live_alert_summary_m20"] = port.to_m20_summary_dict(telegram_sent=True)

            t_state["live_alert_evaluated_checkpoints"] = eval_cps
            t_state["live_alert_rules"] = live_rules
            repo.upsert_match(
                {
                    "const_id": cid,
                    "home_team": m["home_team"],
                    "away_team": m["away_team"],
                    "kickoff_ts": m["kickoff_ts"],
                    "status": "awaiting_ft",
                    "tracking_state": t_state,
                }
            )

        self.assertEqual(pm_rows_inserted, 150)
        self.assertEqual(live_rows_inserted, 161)
        self.assertEqual(len(repo.rule_evaluations), 311)

        # Spy on DB queries during FT settlement across all 2,205 matches
        query_count = 0
        orig_list = repo.list_rule_evaluations

        def _counting_list(*args: Any, **kwargs: Any) -> List[Dict[str, Any]]:
            nonlocal query_count
            query_count += 1
            return orig_list(*args, **kwargs)

        total_settled = 0
        with patch.object(repo, "list_rule_evaluations", side_effect=_counting_list):
            for m in self.matches_live:
                cid = int(m["const_id"])
                stored = repo.get_match(cid)
                assert stored is not None
                total_settled += settle_pending_rule_evaluations_for_match(
                    repository=repo,
                    const_id=cid,
                    final_score_home=int(m["final_score_home"]),
                    final_score_away=int(m["final_score_away"]),
                    score_source="external_api",
                    tracking_state=stored["tracking_state"],
                )

        # 311 / 311 settled (0 remaining pending!), and 1,963 / 2,205 zero-query fast-skips!
        self.assertEqual(total_settled, 311)
        self.assertEqual(len(repo.list_rule_evaluations(outcome="pending")), 0)
        zero_query_matches = len(self.matches_live) - query_count
        self.assertEqual(zero_query_matches, 1963)
        self.assertEqual(query_count, 242)  # 141 PM matches (138 valid + 3 conflict) + 101 pure-Live matches!

    # -------------------------------------------------------------------------
    # Test 8: Real `PRE_10M -> GOAL_1_INSTANT` State Handoff & Anti-42P10 Plain INSERT
    # -------------------------------------------------------------------------

    def test_08_pre10m_to_live_state_handoff_and_supabase_anti_42p10_plain_insert(self) -> None:
        """
        Verify:
          1. `_evaluate_and_dispatch_pre10m_alerts` automatically writes `prematch_alert_side`,
             `prematch_line_at_trigger_home`, and `prematch_odds_at_trigger` into `tracking_state`.
          2. Subsequent `GOAL_1_INSTANT` reads `prematch_alert_side` directly from RAM (`0` fallback
             query needed to resolve Pre-Match side) and fires `LIVE_S06`.
          3. `persist_live_portfolio_evaluations_idempotent` on `SupabaseRepository` sends plain
             `POST /rest/v1/rule_evaluations` with `Prefer: return=minimal` and ZERO `on_conflict`
             query param (strict anti-PostgreSQL-`42P10` guarantee).
        """
        from src.db.repository import SupabaseRepository
        from src.engine.state_machine import MatchTrackingState

        repo = InMemoryRepository()
        ko = datetime(2026, 11, 29, 13, 0, tzinfo=timezone.utc)  # Sunday WIB (weekend)
        cid = 995501
        match_rec = {
            "const_id": cid,
            "prematch_game_id": 70001,
            "live_game_id": 70002,
            "league_name": "Premier League",
            "country_name": "England",
            "home_team": "Brighton & Hove Albion",
            "away_team": "Arsenal FC",
            "kickoff_ts": ko.isoformat(),
            "events_count": 900,
            "status": "scheduled",
            "tracking_state": {
                "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"],
                "pending_baselines": ["LIVE_M1", "LIVE_M10", "LIVE_M20", "LIVE_HT", "LIVE_M50"],
                "last_score_home": 0,
                "last_score_away": 0,
                "goal_count": 0,
                "current_half": 1,
            },
        }
        repo.upsert_match(match_rec)
        # Seed 3-point Pre-Match snapshots triggering V3_OVR_E5 on Home (+0.50)
        for tag, cap_ts, oh, oa in (
            ("PRE_5H", "2026-11-29T08:00:00+00:00", 1.92, 1.88),
            ("PRE_1H", "2026-11-29T12:00:00+00:00", 1.90, 1.90),
            ("PRE_10M", "2026-11-29T12:50:00+00:00", 1.68, 2.18),
        ):
            repo.save_odds_snapshot_rows(
                [
                    {
                        "const_id": cid,
                        "checkpoint_tag": tag,
                        "phase": "pre_match",
                        "captured_at": cap_ts,
                        "market_source": "std_hdp",
                        "handicap_line": 0.50,
                        "odds_home": oh,
                        "odds_away": oa,
                        "odds_diff": round(abs(oh - oa), 4),
                        "margin_pct": round(((1.0 / oh) + (1.0 / oa) - 1.0) * 100.0, 2),
                        "prob_home_novig": round((1.0 / oh) / ((1.0 / oh) + (1.0 / oa)), 4),
                        "is_main_balanced": True,
                        "market_balance_label": "skewed",
                    }
                ]
            )

        sent_cards: List[str] = []
        notifier = TelegramNotifier(
            bot_token="888:TOK",
            chat_id="-100888",
            enabled=True,
            urlopen_fn=lambda req, timeout=8.0: (
                sent_cards.append(json.loads(req.data.decode("utf-8"))["text"]),
                _MockHTTPResponse(f'{{"ok":true,"result":{{"message_id":{2000 + len(sent_cards)}}}}}'),
            )[1],
        )

        class _DummySession:
            pass

        cfg = AppConfig(
            telegram_bot_token="888:TOK",
            telegram_chat_id="-100888",
            telegram_alerts_enabled=True,
            telegram_live_mode=LIVE_MODE_OPSI_B_AND_D,
        )
        worker = CheckpointTrackerWorker(cfg, _DummySession(), repo, notifier=notifier)  # type: ignore[arg-type]

        # 1. Run PRE_10M hook -> verify `prematch_alert_side`, `prematch_line_at_trigger_home`, `prematch_odds_at_trigger` stored!
        existing_raw = copy.deepcopy(match_rec["tracking_state"])
        merged_pm = copy.deepcopy(existing_raw)
        asyncio.run(
            worker._evaluate_and_dispatch_pre10m_alerts(
                match=match_rec,
                state=MatchTrackingState.from_dict(existing_raw, status="scheduled"),
                existing_raw=existing_raw,
                merged_state=merged_pm,
                evaluated_at=ko - timedelta(minutes=10),
            )
        )
        self.assertEqual(merged_pm["prematch_alert_decision"], PORTFOLIO_DECISION_SINGLE_SIGNAL)
        self.assertEqual(merged_pm["prematch_alert_side"], "home")
        self.assertEqual(merged_pm["prematch_line_at_trigger_home"], 0.50)
        self.assertEqual(merged_pm["prematch_odds_at_trigger"], 1.68)
        self.assertEqual(len(sent_cards), 1)
        repo.update_match_state(cid, "live", merged_pm, live_game_id=70002)

        # 2. Home concedes 0-1 at minute 28 -> GOAL_1_INSTANT fires LIVE_S06[M07+M06] directly from RAM!
        g1_row = {
            "const_id": cid,
            "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1,
            "phase": "live",
            "captured_at": "2026-11-29T13:28:00+00:00",
            "match_minute": 28,
            "score_home": 0,
            "score_away": 1,
            "market_source": "asian_hdp",
            "handicap_line": 1.25,
            "odds_home": 1.91,
            "odds_away": 1.87,
            "odds_diff": 0.04,
            "margin_pct": 5.83,
            "is_main_balanced": True,
            "market_balance_label": "balanced",
        }

        async def _capture_g1(const_id: int, game_id: int, checkpoint_tag: str, phase: str, is_instant_goal: bool = False) -> bool:
            _ = (const_id, game_id, phase, is_instant_goal)
            if checkpoint_tag == LIVE_ALERT_CHECKPOINT_G1:
                repo.save_odds_snapshot_rows([g1_row])
                return True
            return False

        live_game = {"id": 70002, "constId": cid, "scores": {"scoreOpp1": 0, "scoreOpp2": 1, "timer": {"timeSec": 1680}}, "periodName": "1st half"}
        with patch.object(worker, "capture_checkpoint_snapshot", side_effect=_capture_g1):
            asyncio.run(worker._process_single_live_game(live_game, repo.get_match(cid)))  # type: ignore[arg-type]

        self.assertEqual(len(sent_cards), 2)
        self.assertIn("💎", sent_cards[1])
        self.assertIn("LIVE_S06[LIVE_M07_TIER_5_7+LIVE_M06_WEEKEND]", sent_cards[1])
        self.assertIn("Buy the Dip", sent_cards[1])

        # 3. Verify `persist_live_portfolio_evaluations_idempotent` on `SupabaseRepository` uses plain INSERT (ZERO `on_conflict`!)
        supa_repo = SupabaseRepository("https://example.supabase.co", "sb_test_key")
        supa_repo.client = None  # Force PostgREST HTTP path
        postgrest_calls: List[Dict[str, Any]] = []

        def _spy_postgrest(
            method: str,
            table: str,
            query_params: Optional[Dict[str, str]] = None,
            payload: Optional[Any] = None,
            prefer: str = "return=minimal",
            extra_headers: Optional[Dict[str, str]] = None,
        ) -> Any:
            postgrest_calls.append(
                {
                    "method": method,
                    "table": table,
                    "query_params": dict(query_params or {}),
                    "payload": payload,
                    "prefer": prefer,
                    "extra_headers": extra_headers,
                }
            )
            if method == "GET":
                return []
            return None

        sample_live_port = build_sample_test_live_portfolio_result()
        with patch.object(supa_repo, "_postgrest_request", side_effect=_spy_postgrest):
            inserted = persist_live_portfolio_evaluations_idempotent(supa_repo, sample_live_port)
        self.assertEqual(inserted, 1)
        post_calls = [c for c in postgrest_calls if c["method"] == "POST"]
        self.assertEqual(len(post_calls), 1)
        self.assertEqual(post_calls[0]["table"], "rule_evaluations")
        self.assertEqual(post_calls[0]["prefer"], "return=minimal")
        self.assertNotIn("on_conflict", post_calls[0]["query_params"])


if __name__ == "__main__":
    unittest.main()
