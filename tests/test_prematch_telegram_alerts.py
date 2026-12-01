"""
Comprehensive 100% Offline Unit & Parity Test Suite for Pre-Match Alert Rules (`PRE_10M`),
Portfolio Aggregator (`P2`), Telegram HTML Notifier & CLI, 2-Layer Anti-42P10 Idempotency,
and Silent Full-Time Settlement (`FTSettlementWorker` + `backfill_ft_scores`).

Covers all QA mandates (`pipeline_state/03_validasi_qa.md` §10.3 & §10.4) with zero network access.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import io
import json
import socket
import unittest
import urllib.error
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence
from unittest.mock import patch

from src.analysis.prematch_drop import classify_day_type_wib, compute_flat_stake_pnl
from src.config import AppConfig
from src.db.repository import (
    CachedDatabaseRepository,
    CachedSupabaseRepository,
    InMemoryRepository,
    SupabaseRepository,
)
from src.engine.state_machine import MatchTrackingState
from src.notifications import (
    MAX_TELEGRAM_HTML_LENGTH,
    TelegramNotifier,
    format_prematch_alert_html,
    validate_telegram_html,
)
from src.notifications.telegram_notifier import main as telegram_cli_main
from src.rules import (
    CAUTION_SHIFT_REBOUND_WHIPSAW,
    PORTFOLIO_DECISION_NO_SIGNAL,
    PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT,
    PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
    PORTFOLIO_DECISION_SINGLE_SIGNAL,
    RULE_1_LATE_ASYM_UNDERDOG,
    RULE_2_WK_EARLY_UNDERDOG_RIDGE,
    RULE_3_WK_LATE_SHIFT_FAVORITE,
    RULE_4_HOME_SHARP_VIG_SNIPER,
    RULE_NAME_SNIPER_TB02_TB01,
    RULE_NAME_V3_OVR_E5,
    RULE_NAME_V3_WK_E1,
    RULE_NAME_V3_WK_E2,
    TIER_BADGE_MAIN_STAR,
    TIER_BADGE_MAIN_SUPER_GT020,
    TIER_BADGE_SNIPER_EXPERIMENTAL,
    build_3pt_record_from_snapshots,
    compute_picked_side_handicap,
    evaluate_prematch_alert_portfolio,
    evaluate_prematch_alert_portfolio_from_record,
    persist_portfolio_evaluations_idempotent,
    resolve_match_portfolio_decision,
    settle_asian_handicap_outcome,
    settle_pending_rule_evaluations_for_match,
)
from src.workers.backfill_ft_scores import run_ft_backfill
from src.workers.checkpoint_tracker import CheckpointTrackerWorker
from src.workers.ft_settlement_worker import FTScoreResolution, FTSettlementWorker, MultiSourceFTResolver

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATASET_V4_PATH = PROJECT_ROOT / "pipeline_state" / "dataset_prematch_alert_v4.json"
QUANT_V4_PATH = PROJECT_ROOT / "pipeline_state" / "quant_alert_v4_results.json"


def _reconstruct_raw_snapshots_from_record(
    rec: Mapping[str, Any],
    *,
    inject_older_duplicates: bool = False,
    omit_tags: Sequence[str] = (),
) -> List[Dict[str, Any]]:
    """Reconstruct raw `public.odds_snapshots` rows from a 3-point trajectory record."""
    cid = int(rec["const_id"])
    omit_set = set(omit_tags)
    tag_specs = (
        ("PRE_5H", "pre_5h_window", rec.get("pre_5h_captured_at") or "2026-11-29T08:00:00+00:00"),
        ("PRE_1H", "pre_1h_window", rec.get("pre_1h_captured_at") or "2026-11-29T12:00:00+00:00"),
        ("PRE_30M", "pre_30m_window", rec.get("pre_30m_captured_at") or "2026-11-29T12:30:00+00:00"),
        ("PRE_10M", "pre_10m_window", rec.get("pre_10m_captured_at") or "2026-11-29T12:50:00+00:00"),
    )
    rows: List[Dict[str, Any]] = []
    next_id = 100
    for tag, win_key, cap_ts in tag_specs:
        if tag in omit_set:
            continue
        win = rec.get(win_key) or []
        if not win:
            continue
        if inject_older_duplicates:
            for item in win:
                rows.append(
                    {
                        "id": next_id,
                        "const_id": cid,
                        "checkpoint_tag": tag,
                        "phase": "pre_match",
                        "captured_at": "2020-01-01T00:00:00+00:00",
                        "market_source": item.get("market_source", "std_hdp"),
                        "handicap_line": float(item["handicap_line"]),
                        "odds_home": round(float(item["odds_home"]) + 0.35, 4),
                        "odds_away": round(float(item["odds_away"]) + 0.35, 4),
                        "odds_diff": float(item.get("odds_diff", 0.1)),
                        "margin_pct": float(item.get("margin_pct", 5.0)),
                        "prob_home_novig": float(item.get("prob_home_novig", 0.5)),
                        "is_main_balanced": bool(item.get("is_main_balanced", False)),
                        "market_balance_label": item.get("market_balance_label", "skewed"),
                    }
                )
                next_id += 1
        for item in reversed(list(win)):
            rows.append(
                {
                    "id": next_id,
                    "const_id": cid,
                    "checkpoint_tag": tag,
                    "phase": "pre_match",
                    "captured_at": cap_ts,
                    "market_source": item.get("market_source", "std_hdp"),
                    "handicap_line": float(item["handicap_line"]),
                    "odds_home": float(item["odds_home"]),
                    "odds_away": float(item["odds_away"]),
                    "odds_diff": float(item.get("odds_diff", 0.1)),
                    "margin_pct": float(item.get("margin_pct", 5.0)),
                    "prob_home_novig": float(item.get("prob_home_novig", 0.5)),
                    "is_main_balanced": bool(item.get("is_main_balanced", False)),
                    "market_balance_label": item.get("market_balance_label", "skewed"),
                }
            )
            next_id += 1
    return rows


def _make_3pt_snapshots(
    const_id: int,
    line_home: float,
    oh_5h: float,
    oa_5h: float,
    oh_1h: float,
    oa_1h: float,
    oh_10m: float,
    oa_10m: float,
    *,
    main_line_5h: Optional[float] = None,
    main_line_1h: Optional[float] = None,
    main_line_10m: Optional[float] = None,
    bal_10m: str = "skewed",
) -> List[Dict[str, Any]]:
    """Build synthetic 3-point `odds_snapshots` for boundary & edge-case tests."""
    m5 = line_home if main_line_5h is None else main_line_5h
    m1 = line_home if main_line_1h is None else main_line_1h
    m10 = line_home if main_line_10m is None else main_line_10m

    out: List[Dict[str, Any]] = []
    row_id = 1
    for tag, cap_ts, oh, oa, main_ln in (
        ("PRE_5H", "2026-11-29T08:00:00+00:00", oh_5h, oa_5h, m5),
        ("PRE_1H", "2026-11-29T12:00:00+00:00", oh_1h, oa_1h, m1),
        ("PRE_10M", "2026-11-29T12:50:00+00:00", oh_10m, oa_10m, m10),
    ):
        lbl = bal_10m if tag == "PRE_10M" else "skewed"
        out.append(
            {
                "id": row_id,
                "const_id": const_id,
                "checkpoint_tag": tag,
                "phase": "pre_match",
                "captured_at": cap_ts,
                "market_source": "std_hdp",
                "handicap_line": line_home,
                "odds_home": oh,
                "odds_away": oa,
                "odds_diff": round(abs(oh - oa), 4),
                "margin_pct": round(((1.0 / oh) + (1.0 / oa) - 1.0) * 100.0, 2),
                "prob_home_novig": round((1.0 / oh) / ((1.0 / oh) + (1.0 / oa)), 4),
                "is_main_balanced": abs(main_ln - line_home) < 1e-9,
                "market_balance_label": lbl if abs(main_ln - line_home) < 1e-9 else "skewed",
            }
        )
        row_id += 1
        if abs(main_ln - line_home) > 1e-9:
            out.append(
                {
                    "id": row_id,
                    "const_id": const_id,
                    "checkpoint_tag": tag,
                    "phase": "pre_match",
                    "captured_at": cap_ts,
                    "market_source": "std_hdp",
                    "handicap_line": main_ln,
                    "odds_home": 1.88,
                    "odds_away": 1.88,
                    "odds_diff": 0.0,
                    "margin_pct": 6.38,
                    "prob_home_novig": 0.5,
                    "is_main_balanced": True,
                    "market_balance_label": lbl,
                }
            )
            row_id += 1
    return out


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


class TestPrematchTelegramAlerts(unittest.TestCase):
    """Full offline QA test suite for `PRE_10M` rules, portfolio `P2`, Telegram notifier, and workers."""

    records_v4: List[Dict[str, Any]] = []
    quant_v4: Dict[str, Any] = {}

    @classmethod
    def setUpClass(cls) -> None:
        with DATASET_V4_PATH.open("r", encoding="utf-8") as fh:
            payload = json.load(fh)
        cls.records_v4 = payload["matches"]
        with QUANT_V4_PATH.open("r", encoding="utf-8") as fh:
            cls.quant_v4 = json.load(fh)

    def test_01_full_offline_parity_against_v4_dataset_and_quant_results(self) -> None:
        """
        Verify 100% parity against `dataset_prematch_alert_v4.json` & `quant_alert_v4_results.json`
        with `socket.socket.connect` hard-blocked to guarantee 0 external network queries.
        """
        self.assertEqual(len(self.records_v4), 2593)

        rule_counts: Counter[str] = Counter()
        sub_counts: Counter[str] = Counter()
        decision_counts: Counter[str] = Counter()
        p0_rows = 0
        p0_profit = 0.0
        p2_count = 0
        p2_profit = 0.0
        confluence_ids: List[int] = []
        confluence_profit = 0.0
        conflict_ids: List[int] = []

        with patch.object(
            socket.socket,
            "connect",
            side_effect=AssertionError("Offline test attempted network socket.connect!"),
        ):
            for rec in self.records_v4:
                portfolio = evaluate_prematch_alert_portfolio_from_record(rec)
                decision_counts[portfolio.decision] += 1
                p0_rows += len(portfolio.signals)

                sh = int(rec["final_score_home"])
                sa = int(rec["final_score_away"])

                for sig in portfolio.signals:
                    rule_counts[sig.rule_name] += 1
                    for st in sig.analysis_factors.get("sub_triggers") or []:
                        sub_counts[f"{sig.rule_name}:{st}"] += 1
                    # Verify DB line_at_trigger is ALWAYS Home perspective
                    self.assertAlmostEqual(
                        sig.line_at_trigger, float(rec["ref_handicap_line"]), places=4
                    )
                    out_sig = settle_asian_handicap_outcome(
                        sig.predicted_side, sig.line_at_trigger, sh, sa
                    )
                    p0_profit += compute_flat_stake_pnl(out_sig, sig.odds_at_trigger)

                if portfolio.should_send_telegram:
                    p2_count += 1
                    assert portfolio.primary_signal is not None
                    assert portfolio.predicted_side is not None
                    assert portfolio.line_at_trigger_home is not None
                    assert portfolio.odds_at_trigger is not None
                    out_p2 = settle_asian_handicap_outcome(
                        portfolio.predicted_side,
                        portfolio.line_at_trigger_home,
                        sh,
                        sa,
                    )
                    pnl_p2 = compute_flat_stake_pnl(out_p2, portfolio.odds_at_trigger)
                    p2_profit += pnl_p2
                    if portfolio.is_confluence:
                        confluence_ids.append(portfolio.const_id)
                        self.assertEqual(out_p2, "win")
                        confluence_profit += pnl_p2
                elif portfolio.conflict_suppressed:
                    conflict_ids.append(portfolio.const_id)

        # Per-rule exact counts
        self.assertEqual(rule_counts[RULE_NAME_V3_OVR_E5], 48)
        self.assertEqual(rule_counts[RULE_NAME_V3_WK_E1], 46)
        self.assertEqual(rule_counts[RULE_NAME_V3_WK_E2], 48)
        self.assertEqual(rule_counts[RULE_NAME_SNIPER_TB02_TB01], 33)

        # Sub-trigger exact counts
        self.assertEqual(sub_counts["V3_OVR_E5:SUPER_DD_GT_020"], 20)
        self.assertEqual(sub_counts["V3_OVR_E5:STD_DD_015_020"], 28)
        self.assertEqual(sub_counts["SNIPER_TB02_TB01:TB#02"], 26)
        self.assertEqual(sub_counts["SNIPER_TB02_TB01:TB#01"], 23)

        # Portfolio exact accounting identities (`175 = 163 + 6 + 2*3`)
        self.assertEqual(p0_rows, 175)
        self.assertEqual(p2_count, 163)
        self.assertEqual(decision_counts[PORTFOLIO_DECISION_SINGLE_SIGNAL], 157)
        self.assertEqual(decision_counts[PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE], 6)
        self.assertEqual(decision_counts[PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT], 3)
        self.assertEqual(decision_counts[PORTFOLIO_DECISION_NO_SIGNAL], 2427)
        self.assertEqual(len(confluence_ids), 6)
        self.assertEqual(sorted(conflict_ids), sorted([388675082, 397354294, 397376514]))

        # Exact PnL parity against quant_alert_v4_results.json
        modes = self.quant_v4["portfolio_aggregation"]["portfolio_modes_by_era_and_scope"]
        expected_p0_profit = modes["P0_raw_rule_evaluations"]["all_v1_v4"]["overall"]["profit_units"]
        expected_p2_profit = modes["P2_canonical_telegram_portfolio"]["all_v1_v4"]["overall"]["profit_units"]
        self.assertAlmostEqual(round(p0_profit, 4), expected_p0_profit, places=3)
        self.assertAlmostEqual(round(p2_profit, 4), expected_p2_profit, places=3)
        self.assertAlmostEqual(round(confluence_profit, 4), 4.2360, places=4)
        # Accounting identity: Profit(P0) = Profit(P2) + Profit(Confluence) + (-0.5600u Conflict_2u)
        self.assertAlmostEqual(p0_profit, p2_profit + confluence_profit - 0.5600, places=4)

    def test_02_zero_train_serve_skew_on_scheduled_matches_without_scores(self) -> None:
        """
        Reconstruct raw snapshots for all 2,593 matches (including reversed order and older
        duplicate batches on triggered matches) with `status='scheduled'` and `None` FT scores,
        verifying 0 train-serve skew against post-FT offline records.
        """
        for idx, rec in enumerate(self.records_v4):
            offline_res = evaluate_prematch_alert_portfolio_from_record(rec)
            inject_dups = bool(offline_res.signals) or (idx % 50 == 0)
            raw_snaps = _reconstruct_raw_snapshots_from_record(
                rec, inject_older_duplicates=inject_dups
            )
            scheduled_match = {
                "const_id": rec["const_id"],
                "league_id": rec.get("league_id"),
                "league_name": rec.get("league_name"),
                "country_name": rec.get("country_name"),
                "home_team": rec.get("home_team"),
                "away_team": rec.get("away_team"),
                "kickoff_ts": rec.get("kickoff_ts"),
                "events_count": rec.get("events_count"),
                "status": "scheduled",
                "final_score_home": None,
                "final_score_away": None,
                "score_source": None,
                "tracking_state": {
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"]
                },
            }
            live_res = evaluate_prematch_alert_portfolio(scheduled_match, raw_snaps)
            self.assertEqual(live_res.decision, offline_res.decision)
            self.assertEqual(live_res.triggered_rules, offline_res.triggered_rules)
            self.assertEqual(live_res.predicted_side, offline_res.predicted_side)
            self.assertEqual(live_res.line_at_trigger_home, offline_res.line_at_trigger_home)
            self.assertEqual(live_res.picked_side_handicap, offline_res.picked_side_handicap)
            self.assertEqual(live_res.odds_at_trigger, offline_res.odds_at_trigger)

    def test_03_incomplete_checkpoints_vs_optional_pre30m(self) -> None:
        """Verify missing PRE_5H/PRE_1H/PRE_10M skips cleanly while missing PRE_30M succeeds."""
        triggered_rec = next(
            r
            for r in self.records_v4
            if evaluate_prematch_alert_portfolio_from_record(r).should_send_telegram
        )
        base_match = {
            "const_id": triggered_rec["const_id"],
            "league_name": triggered_rec["league_name"],
            "home_team": triggered_rec["home_team"],
            "away_team": triggered_rec["away_team"],
            "kickoff_ts": triggered_rec["kickoff_ts"],
            "status": "scheduled",
        }

        for missing_tag in ("PRE_5H", "PRE_1H", "PRE_10M"):
            snaps_missing = _reconstruct_raw_snapshots_from_record(
                triggered_rec, omit_tags=(missing_tag,)
            )
            self.assertIsNone(build_3pt_record_from_snapshots(base_match, snaps_missing))
            res = evaluate_prematch_alert_portfolio(base_match, snaps_missing)
            self.assertEqual(res.decision, PORTFOLIO_DECISION_NO_SIGNAL)
            self.assertFalse(res.should_send_telegram)

        # Empty snapshots
        self.assertEqual(
            evaluate_prematch_alert_portfolio(base_match, []).decision,
            PORTFOLIO_DECISION_NO_SIGNAL,
        )

        # Missing PRE_30M ONLY -> must still trigger identically and render valid HTML!
        snaps_no_30m = _reconstruct_raw_snapshots_from_record(
            triggered_rec, omit_tags=("PRE_30M",)
        )
        res_no_30m = evaluate_prematch_alert_portfolio(base_match, snaps_no_30m)
        expected = evaluate_prematch_alert_portfolio_from_record(triggered_rec)
        self.assertEqual(res_no_30m.decision, expected.decision)
        self.assertEqual(res_no_30m.triggered_rules, expected.triggered_rules)
        assert res_no_30m.primary_signal is not None
        self.assertIsNone(
            res_no_30m.primary_signal.analysis_factors["odds_trajectory_picked"]["30m"]
        )
        html_no_30m = format_prematch_alert_html(res_no_30m)
        validate_telegram_html(html_no_30m)

    def test_04_dnb_both_drop_and_non_comparable_strict_isolation(self) -> None:
        """Verify 0 leakage on DNB (`L_ref == 0.0`), `both_drop`, and non-comparable matches."""
        ko_wk = "2026-11-29T13:00:00+00:00"  # Sunday 20:00 WIB (weekend)
        base_match = {
            "const_id": 800001,
            "league_name": "Test League",
            "home_team": "Home Club",
            "away_team": "Away Club",
            "kickoff_ts": ko_wk,
        }

        # 1. Extreme DNB (`L_ref = 0.00`) with sharp drop, >0.18 opp rise, balanced, vig compression
        dnb_snaps = _make_3pt_snapshots(
            800001,
            line_home=0.0,
            oh_5h=2.15,
            oa_5h=1.65,
            oh_1h=2.00,
            oa_1h=1.78,
            oh_10m=1.75,
            oa_10m=2.08,
            bal_10m="balanced",
        )
        self.assertEqual(
            evaluate_prematch_alert_portfolio(base_match, dnb_snaps).decision,
            PORTFOLIO_DECISION_NO_SIGNAL,
        )

        # 2. Extreme `both_drop` on `-0.50` with massive vig compression (both sides drop!)
        both_drop_snaps = _make_3pt_snapshots(
            800001,
            line_home=-0.50,
            oh_5h=1.98,
            oa_5h=1.98,
            oh_1h=1.82,
            oa_1h=1.95,
            oh_10m=1.62,
            oa_10m=1.92,
            bal_10m="balanced",
        )
        self.assertEqual(
            evaluate_prematch_alert_portfolio(base_match, both_drop_snaps).decision,
            PORTFOLIO_DECISION_NO_SIGNAL,
        )

        # 3. Non-comparable 3-point shift (no common line across 5H, 1H, 10M)
        non_comp_snaps = [
            {
                "id": 1,
                "const_id": 800001,
                "checkpoint_tag": "PRE_5H",
                "phase": "pre_match",
                "captured_at": "2026-11-29T08:00:00Z",
                "handicap_line": -0.25,
                "odds_home": 1.90,
                "odds_away": 1.90,
                "is_main_balanced": True,
                "market_balance_label": "balanced",
            },
            {
                "id": 2,
                "const_id": 800001,
                "checkpoint_tag": "PRE_1H",
                "phase": "pre_match",
                "captured_at": "2026-11-29T12:00:00Z",
                "handicap_line": -0.75,
                "odds_home": 1.85,
                "odds_away": 1.95,
                "is_main_balanced": True,
                "market_balance_label": "balanced",
            },
            {
                "id": 3,
                "const_id": 800001,
                "checkpoint_tag": "PRE_10M",
                "phase": "pre_match",
                "captured_at": "2026-11-29T12:50:00Z",
                "handicap_line": -1.50,
                "odds_home": 1.65,
                "odds_away": 2.20,
                "is_main_balanced": True,
                "market_balance_label": "skewed",
            },
        ]
        self.assertEqual(
            evaluate_prematch_alert_portfolio(base_match, non_comp_snaps).decision,
            PORTFOLIO_DECISION_NO_SIGNAL,
        )

    def test_05_ieee754_floating_point_and_wib_calendar_boundaries(self) -> None:
        """Verify exact IEEE-754 threshold boundaries (`EPSILON = 1e-9`) across all 4 rules & WIB."""
        r1 = RULE_1_LATE_ASYM_UNDERDOG()
        r2 = RULE_2_WK_EARLY_UNDERDOG_RIDGE()
        r3 = RULE_3_WK_LATE_SHIFT_FAVORITE()
        r4 = RULE_4_HOME_SHARP_VIG_SNIPER()

        ko_wk = "2026-11-29T13:00:00+00:00"  # Sunday 20:00 WIB (weekend)
        ko_nd = "2026-11-25T13:00:00+00:00"  # Wednesday 20:00 WIB (normal_day)
        match_wk = {"const_id": 9101, "home_team": "H", "away_team": "A", "kickoff_ts": ko_wk}
        match_nd = {"const_id": 9102, "home_team": "H", "away_team": "A", "kickoff_ts": ko_nd}

        # Rule #1 (`> 0.15` strict, `asym > 0.01`, `> 0.20` super):
        # IEEE-754 `1.85 - 1.70 = 0.15000000000000013` -> MUST BE FALSE!
        s_r1_015 = _make_3pt_snapshots(9101, +0.50, 1.85, 1.90, 1.85, 1.90, 1.70, 2.10)
        self.assertIsNone(r1.evaluate(match_wk, s_r1_015))
        # `1.851 - 1.70 = 0.151` with `asym = 0.20 - 0.151 = 0.049 > 0.01` -> TRUE (STD)
        s_r1_0151 = _make_3pt_snapshots(9101, +0.50, 1.851, 1.90, 1.851, 1.90, 1.70, 2.10)
        sig_std = r1.evaluate(match_wk, s_r1_0151)
        self.assertIsNotNone(sig_std)
        assert sig_std is not None
        self.assertEqual(sig_std.analysis_factors["sub_triggers"], ["STD_DD_015_020"])
        self.assertEqual(sig_std.analysis_factors["tier_label"], TIER_BADGE_MAIN_STAR)
        # Exact `0.20` (`1.90 - 1.70`) -> still STD; `0.201` -> SUPER!
        s_r1_020 = _make_3pt_snapshots(9101, +0.50, 1.90, 1.85, 1.90, 1.85, 1.70, 2.10)
        sig_020 = r1.evaluate(match_wk, s_r1_020)
        assert sig_020 is not None
        self.assertEqual(sig_020.analysis_factors["sub_triggers"], ["STD_DD_015_020"])
        s_r1_0201 = _make_3pt_snapshots(9101, +0.50, 1.901, 1.85, 1.901, 1.85, 1.70, 2.10)
        sig_sup = r1.evaluate(match_wk, s_r1_0201)
        assert sig_sup is not None
        self.assertEqual(sig_sup.analysis_factors["sub_triggers"], ["SUPER_DD_GT_020"])
        self.assertEqual(sig_sup.analysis_factors["tier_label"], TIER_BADGE_MAIN_SUPER_GT020)
        # Exact `asym == 0.01` (`drop=0.16`, `opp_rise=0.17` -> `diff=0.01`) -> MUST BE FALSE!
        s_r1_asym01 = _make_3pt_snapshots(9101, +0.50, 1.86, 1.90, 1.86, 1.90, 1.70, 2.07)
        self.assertIsNone(r1.evaluate(match_wk, s_r1_asym01))

        # Rule #2 (`[0.12, 0.18]` inclusive on weekend):
        # IEEE-754 `1.92 - 1.80 = 0.11999999999999988` -> MUST BE TRUE!
        s_r2_lo = _make_3pt_snapshots(9101, +0.50, 1.92, 1.80, 1.80, 1.92, 1.80, 1.92)
        self.assertIsNotNone(r2.evaluate(match_wk, s_r2_lo))
        self.assertIsNone(r2.evaluate(match_nd, s_r2_lo))  # Inactive on normal_day!
        # IEEE-754 `1.86 - 1.68 = 0.18000000000000016` -> MUST BE TRUE!
        s_r2_hi = _make_3pt_snapshots(9101, +0.50, 1.86, 1.85, 1.68, 2.03, 1.68, 2.03)
        self.assertIsNotNone(r2.evaluate(match_wk, s_r2_hi))
        # Outside bounds (`0.119` & `0.181`) -> FALSE
        self.assertIsNone(
            r2.evaluate(match_wk, _make_3pt_snapshots(9101, +0.50, 1.919, 1.80, 1.80, 1.92, 1.80, 1.92))
        )
        self.assertIsNone(
            r2.evaluate(match_wk, _make_3pt_snapshots(9101, +0.50, 1.861, 1.85, 1.68, 2.03, 1.68, 2.03))
        )

        # Rule #3 (`(0.12, 0.18]` left-strict right-inclusive, `abs(shift_1h_10m) > 0`, weekend):
        # `1.80 - 1.68 = 0.1200000000000001` -> MUST BE FALSE!
        s_r3_012 = _make_3pt_snapshots(
            9101, -0.50, 1.80, 1.95, 1.80, 1.95, 1.68, 2.10, main_line_10m=-0.75
        )
        self.assertIsNone(r3.evaluate(match_wk, s_r3_012))
        # `1.801 - 1.68 = 0.121` with `shift_1h_10m = -0.25` -> TRUE!
        s_r3_0121 = _make_3pt_snapshots(
            9101, -0.50, 1.801, 1.95, 1.801, 1.95, 1.68, 2.10, main_line_10m=-0.75
        )
        self.assertIsNotNone(r3.evaluate(match_wk, s_r3_0121))
        # Shift ONLY in Seg1 (`shift_5h_1h = -0.25`, `shift_1h_10m = 0.0`) -> MUST BE FALSE!
        s_r3_seg1_shift_only = _make_3pt_snapshots(
            9101,
            -0.50,
            1.85,
            1.90,
            1.83,
            1.92,
            1.68,
            2.10,
            main_line_5h=-0.50,
            main_line_1h=-0.75,
            main_line_10m=-0.75,
        )
        self.assertIsNone(r3.evaluate(match_wk, s_r3_seg1_shift_only))
        # `1.86 - 1.68 = 0.18` -> TRUE; `1.861 - 1.68 = 0.181` -> FALSE!
        self.assertIsNotNone(
            r3.evaluate(
                match_wk,
                _make_3pt_snapshots(
                    9101, -0.50, 1.86, 1.90, 1.86, 1.90, 1.68, 2.10, main_line_10m=-0.75
                ),
            )
        )
        self.assertIsNone(
            r3.evaluate(
                match_wk,
                _make_3pt_snapshots(
                    9101, -0.50, 1.861, 1.90, 1.861, 1.90, 1.68, 2.10, main_line_10m=-0.75
                ),
            )
        )

        # Rule #4 (`opp_rise > 0.18`, `TB#02 balanced OR TB#01 margin_delta_pp < -0.50`):
        # `opp_rise == 0.18` (`1.80 -> 1.98`) -> FALSE!
        self.assertIsNone(
            r4.evaluate(
                match_nd,
                _make_3pt_snapshots(
                    9102, -0.50, 1.90, 1.80, 1.82, 1.88, 1.75, 1.98, bal_10m="balanced"
                ),
            )
        )
        # `opp_rise == 0.19` + `balanced` -> TRUE (`TB#02`)
        sig_r4 = r4.evaluate(
            match_nd,
            _make_3pt_snapshots(
                9102, -0.50, 1.90, 1.80, 1.82, 1.88, 1.80, 1.99, bal_10m="balanced"
            ),
        )
        assert sig_r4 is not None
        self.assertEqual(sig_r4.analysis_factors["tier_label"], TIER_BADGE_SNIPER_EXPERIMENTAL)
        self.assertTrue(sig_r4.analysis_factors["experimental_low_sample"])

        # Exact WIB Friday/Monday 12:00:00 boundaries
        self.assertEqual(classify_day_type_wib("2026-11-27T04:59:59+00:00"), "normal_day")
        self.assertEqual(classify_day_type_wib("2026-11-27T05:00:00+00:00"), "weekend")
        self.assertEqual(classify_day_type_wib("2026-11-30T05:00:00+00:00"), "weekend")
        self.assertEqual(classify_day_type_wib("2026-11-30T05:00:01+00:00"), "normal_day")

    def test_06_handicap_sign_perspective_db_home_vs_telegram_picked_side(self) -> None:
        """
        Verify DB `line_at_trigger` is strictly Home perspective while Telegram card &
        `picked_side_handicap` show the picked team's own handicap sign (`-L_ref` for Away).
        """
        # Away Favorite (-0.50): Home is +0.50 (`L_ref = +0.50`). Score 0-0 -> Away MUST lose!
        self.assertEqual(compute_picked_side_handicap(+0.50, "away"), -0.50)
        self.assertEqual(compute_picked_side_handicap(+0.50, "home"), +0.50)
        self.assertEqual(settle_asian_handicap_outcome("away", +0.50, 0, 0), "lose")

        ko_wk = "2026-11-29T13:00:00+00:00"
        match = {
            "const_id": 9200,
            "league_name": "Serie A",
            "country_name": "Italy",
            "home_team": "Lecce",
            "away_team": "Inter Milan",
            "kickoff_ts": ko_wk,
        }
        # Trigger Rule #3 on Away Favorite (`L_ref = +0.50` -> Away `-0.50`, Seg2 drop `0.15`, shift to `+0.75`)
        snaps = _make_3pt_snapshots(
            9200,
            line_home=+0.50,
            oh_5h=2.00,
            oa_5h=1.82,
            oh_1h=2.00,
            oa_1h=1.82,
            oh_10m=2.18,
            oa_10m=1.67,
            main_line_10m=+0.75,
        )
        portfolio = evaluate_prematch_alert_portfolio(match, snaps)
        self.assertEqual(portfolio.decision, PORTFOLIO_DECISION_SINGLE_SIGNAL)
        self.assertEqual(portfolio.predicted_side, "away")
        self.assertEqual(portfolio.line_at_trigger_home, +0.50)
        self.assertEqual(portfolio.picked_side_handicap, -0.50)

        db_rows = portfolio.to_rule_evaluation_rows()
        self.assertEqual(db_rows[0]["line_at_trigger"], +0.50)
        self.assertEqual(db_rows[0]["analysis_factors"]["picked_side_handicap"], -0.50)

        card_html = format_prematch_alert_html(portfolio)
        validate_telegram_html(card_html)
        self.assertIn("FOLLOW <b>Inter Milan (-0.50)</b>", card_html)
        self.assertIn("Home <code>+0.50</code>", card_html)

        # Also verify across all 175 real signals in dataset_v4:
        # Underdog rules (#1, #2) always have `picked_side_handicap > 0`, Favorite rule (#3) `< 0`!
        for rec in self.records_v4:
            res = evaluate_prematch_alert_portfolio_from_record(rec)
            for sig in res.signals:
                p_hdp = sig.analysis_factors["picked_side_handicap"]
                if sig.rule_name in (RULE_NAME_V3_OVR_E5, RULE_NAME_V3_WK_E1):
                    self.assertGreater(p_hdp, 0.0)
                elif sig.rule_name == RULE_NAME_V3_WK_E2:
                    self.assertLess(p_hdp, 0.0)

    def test_07_html_sanitization_all_163_cards_whipsaw_caution_and_triple_confluence(self) -> None:
        """Validate all 163 real HTML cards + adversarial special chars, length cap, & cautions."""
        rendered_count = 0
        whipsaw_cards = 0
        for rec in self.records_v4:
            res = evaluate_prematch_alert_portfolio_from_record(rec)
            if res.should_send_telegram:
                card = format_prematch_alert_html(res)
                validate_telegram_html(card)
                self.assertLessEqual(len(card), MAX_TELEGRAM_HTML_LENGTH)
                rendered_count += 1
                if rec.get("main_line_shift_pattern") == "shift_rebound_opposite":
                    whipsaw_cards += 1
                    self.assertIn(CAUTION_SHIFT_REBOUND_WHIPSAW, card)

        self.assertEqual(rendered_count, 163)
        self.assertGreater(whipsaw_cards, 0)

        # Adversarial special characters `& < > " '` + overlong 3,500-char league/team names
        adv_match = {
            "const_id": 9300,
            "league_name": "Liga < Super & \"Elite\" > " + ("X" * 3500),
            "country_name": "Côte d'Ivoire & <Test>",
            "home_team": 'Atlético <U21> & "Co." * [B] _Test_',
            "away_team": "St. Pauli's > Rangers & Sons",
            "kickoff_ts": "2026-11-29T13:00:00+00:00",
        }
        adv_snaps = _make_3pt_snapshots(
            9300,
            line_home=+0.50,
            oh_5h=1.95,
            oa_5h=1.82,
            oh_1h=1.80,
            oa_1h=1.96,
            oh_10m=1.62,
            oa_10m=2.16,
            main_line_5h=+0.50,
            main_line_1h=+0.25,
            main_line_10m=+0.50,  # `shift_rebound_opposite` -> triggers whipsaw caution AND R1 + R2 + R4 TRIPLE CONFLUENCE!
            bal_10m="balanced",
        )
        adv_portfolio = evaluate_prematch_alert_portfolio(adv_match, adv_snaps)
        self.assertEqual(adv_portfolio.decision, PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE)
        self.assertEqual(len(adv_portfolio.signals), 3)  # V3_OVR_E5 + V3_WK_E1 + SNIPER_TB02_TB01
        self.assertIn("TRIPLE CONFLUENCE", adv_portfolio.tier_badge or "")
        self.assertTrue(adv_portfolio.shift_rebound_whipsaw_caution)

        adv_html = format_prematch_alert_html(adv_portfolio, is_test_alert=True)
        validate_telegram_html(adv_html)
        self.assertLessEqual(len(adv_html), MAX_TELEGRAM_HTML_LENGTH)
        self.assertIn("Atlético &lt;U21&gt; &amp; &quot;Co.&quot;", adv_html)
        self.assertIn("St. Pauli&#x27;s &gt; Rangers &amp; Sons", adv_html)
        self.assertIn("[PESAN UJI COBA / TEST ALERT]", adv_html)
        self.assertIn("[EXPERIMENTAL - LOW SAMPLE]", adv_html)
        self.assertIn(CAUTION_SHIFT_REBOUND_WHIPSAW, adv_html)

    def test_08_telegram_notifier_dry_run_retry_policy_token_redaction_and_cli(self) -> None:
        """Verify dry-run, 0 retries on 400/401, max 1 bounded retry on 429/5xx/timeout, and CLI."""
        secret_token = "123456789:AAH_SUPER_SECRET_BOT_TOKEN_XYZ"

        # 1. Empty token or disabled -> graceful dry-run, 0 HTTP calls
        calls = 0

        def fail_if_called(*_args: Any, **_kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            raise AssertionError("HTTP should not be called in dry-run mode")

        dry_notifier = TelegramNotifier(bot_token="", chat_id="", urlopen_fn=fail_if_called)
        dry_res = dry_notifier.send_html_message("<b>Halo</b>")
        self.assertFalse(dry_res.sent)
        self.assertTrue(dry_res.dry_run)
        self.assertEqual(calls, 0)

        # 2. HTTP 400 / 401 -> strictly 0 retries (`attempts == 1`) & token redacted!
        for bad_code in (400, 401):
            attempt_counter = 0

            def raise_4xx(req: Any, timeout: float = 8.0) -> Any:
                nonlocal attempt_counter
                _ = timeout
                attempt_counter += 1
                err_msg = f'{{"ok":false,"description":"Unauthorized for {secret_token}"}}'
                raise urllib.error.HTTPError(
                    req.full_url,
                    bad_code,
                    "Client Error",
                    hdrs=None,  # type: ignore[arg-type]
                    fp=io.BytesIO(err_msg.encode("utf-8")),
                )

            n_4xx = TelegramNotifier(
                bot_token=secret_token,
                chat_id="-100999",
                urlopen_fn=raise_4xx,
                sleep_fn=lambda _s: None,
            )
            res_4xx = n_4xx.send_html_message("<b>Halo</b>")
            self.assertFalse(res_4xx.sent)
            self.assertEqual(res_4xx.status_code, bad_code)
            self.assertEqual(res_4xx.attempts, 1)
            self.assertEqual(attempt_counter, 1)
            self.assertNotIn(secret_token, res_4xx.error or "")

        # 3. HTTP 429 (`retry_after: 25` clamped to `<= 1.5s`) -> 1 retry -> succeeds on attempt #2
        sleeps_recorded: List[float] = []
        seq_429 = [0]

        def flaky_429_then_ok(req: Any, timeout: float = 8.0) -> Any:
            self.assertLessEqual(timeout, 8.0)
            seq_429[0] += 1
            if seq_429[0] == 1:
                body = '{"ok":false,"error_code":429,"parameters":{"retry_after":25}}'
                raise urllib.error.HTTPError(
                    req.full_url,
                    429,
                    "Too Many Requests",
                    hdrs=None,  # type: ignore[arg-type]
                    fp=io.BytesIO(body.encode("utf-8")),
                )
            return _MockHTTPResponse('{"ok":true,"result":{"message_id":7788}}', status=200)

        n_429 = TelegramNotifier(
            bot_token=secret_token,
            chat_id="-100999",
            thread_id=42,
            timeout_sec=99.0,  # Must be clamped to <= 8.0s
            urlopen_fn=flaky_429_then_ok,
            sleep_fn=lambda s: sleeps_recorded.append(s),
        )
        res_ok = n_429.send_html_message("<b>Uji Retry</b>")
        self.assertTrue(res_ok.sent)
        self.assertEqual(res_ok.message_id, 7788)
        self.assertEqual(res_ok.attempts, 2)
        self.assertEqual(len(sleeps_recorded), 1)
        self.assertLessEqual(sleeps_recorded[0], 1.5)

        # 4. Persistent timeout -> max 2 attempts (`1` retry), returns `sent=False` cleanly
        timeout_attempts = 0

        def always_timeout(_req: Any, timeout: float = 8.0) -> Any:
            nonlocal timeout_attempts
            _ = timeout
            timeout_attempts += 1
            raise socket.timeout("timed out")

        n_to = TelegramNotifier(
            bot_token=secret_token,
            chat_id="-100999",
            urlopen_fn=always_timeout,
            sleep_fn=lambda _s: None,
        )
        res_to = n_to.send_html_message("<b>Timeout</b>")
        self.assertFalse(res_to.sent)
        self.assertEqual(res_to.attempts, 2)
        self.assertEqual(timeout_attempts, 2)

        # 5. CLI `--get-chat-id` and `--send-test` offline mock test
        def fake_cli_urlopen(req: Any, timeout: float = 8.0) -> _MockHTTPResponse:
            _ = timeout
            url = req.full_url
            if "/getMe" in url:
                return _MockHTTPResponse(
                    '{"ok":true,"result":{"id":1,"first_name":"PrediksiBot","username":"prediksi_bola_bot"}}'
                )
            if "/getUpdates" in url:
                return _MockHTTPResponse(
                    json.dumps(
                        {
                            "ok": True,
                            "result": [
                                {
                                    "update_id": 101,
                                    "message": {
                                        "message_id": 5,
                                        "chat": {
                                            "id": -1001234567890,
                                            "type": "supergroup",
                                            "title": "Grup Sinyal Bola",
                                        },
                                        "message_thread_id": 9,
                                        "text": "/start",
                                    },
                                }
                            ],
                        }
                    )
                )
            if "/sendMessage" in url:
                body_json = json.loads(req.data.decode("utf-8"))
                self.assertIn("[PESAN UJI COBA / TEST ALERT]", body_json["text"])
                return _MockHTTPResponse('{"ok":true,"result":{"message_id":9001}}')
            raise AssertionError(f"Unexpected URL: {url}")

        stdout_buf = io.StringIO()
        with (
            patch("urllib.request.urlopen", side_effect=fake_cli_urlopen),
            contextlib.redirect_stdout(stdout_buf),
        ):
            rc = telegram_cli_main(
                [
                    "--get-chat-id",
                    "--send-test",
                    "--token",
                    "999:TEST_TOKEN",
                    "--chat-id",
                    "-1001234567890",
                    "--thread-id",
                    "9",
                ]
            )
        self.assertEqual(rc, 0)
        cli_out = stdout_buf.getvalue()
        self.assertIn("TELEGRAM_CHAT_ID=-1001234567890", cli_out)
        self.assertIn("TELEGRAM_THREAD_ID=9", cli_out)
        self.assertIn("9001", cli_out)

    def test_09_worker_pre10m_hook_atomic_piggyback_2layer_idempotency_and_anti_42p10(self) -> None:
        """
        Verify:
        1. `SupabaseRepository` NEVER passes `on_conflict=const_id,rule_name` (preventing SQL `42P10`).
        2. `CheckpointTrackerWorker` evaluates `PRE_10M`, piggybacks flags onto `1` `PATCH /matches`,
           enforces 2-layer idempotency (even across simulated mid-flight crash), suppresses
           opposite-side conflict alerts (`G0`), and isolates Telegram network errors.
        """
        # Part A: Verify PostgREST requests for `rule_evaluations`
        supa = SupabaseRepository("https://example.supabase.co", "sb_secret_test")
        supa.client = None
        captured_reqs: List[Any] = []

        def spy_urlopen(req: Any, timeout: float = 20.0) -> _MockHTTPResponse:
            _ = timeout
            captured_reqs.append(req)
            if req.get_method() == "GET":
                return _MockHTTPResponse("[]", status=200)
            return _MockHTTPResponse("", status=204)

        with patch("urllib.request.urlopen", side_effect=spy_urlopen):
            supa.insert_rule_evaluations(
                [
                    {
                        "const_id": 501,
                        "rule_name": RULE_NAME_V3_OVR_E5,
                        "rule_version": "4.0.0",
                        "triggered_checkpoint": "PRE_10M",
                        "predicted_side": "home",
                        "line_at_trigger": 0.50,
                        "odds_at_trigger": 1.68,
                        "outcome": "pending",
                    }
                ]
            )
            supa.list_rule_evaluations(const_ids=[501], outcome="pending")
            supa.update_rule_evaluation_outcome(
                evaluation_id=10,
                outcome="win",
                analysis_factors={"pnl_units": 0.68},
            )

        self.assertEqual(len(captured_reqs), 3)
        post_req, get_req, patch_req = captured_reqs
        self.assertEqual(post_req.get_method(), "POST")
        self.assertNotIn("on_conflict", post_req.full_url)
        self.assertIn("return=minimal", post_req.get_header("Prefer") or "")
        self.assertEqual(get_req.get_method(), "GET")
        self.assertIn("const_id=in.%28501%29", get_req.full_url)
        self.assertEqual(patch_req.get_method(), "PATCH")
        self.assertIn("id=eq.10", patch_req.full_url)
        self.assertIn("return=minimal", patch_req.get_header("Prefer") or "")

        # Verify `CachedSupabaseRepository` alias
        self.assertIs(CachedSupabaseRepository, CachedDatabaseRepository)

        # Part B: End-to-end `CheckpointTrackerWorker._process_single_prematch`
        primary_mem = InMemoryRepository()
        cached_repo = CachedDatabaseRepository(primary=primary_mem)
        ko = datetime(2026, 11, 29, 13, 0, tzinfo=timezone.utc)  # Sunday 20:00 WIB
        now_10m = ko - timedelta(minutes=9, seconds=30)

        # Seed match 6001 with PRE_5H & PRE_1H already completed; PRE_10M is due now!
        st_init = MatchTrackingState(
            status="scheduled",
            completed_checkpoints=["PRE_5H", "PRE_1H", "PRE_30M"],
            pending_baselines=["PRE_10M", "LIVE_M1", "LIVE_M10", "LIVE_M20", "LIVE_HT", "LIVE_M50"],
        )
        cached_repo.upsert_match(
            {
                "const_id": 6001,
                "prematch_game_id": 77001,
                "league_name": "EPL",
                "country_name": "England",
                "home_team": "Brighton",
                "away_team": "Arsenal",
                "kickoff_ts": ko.isoformat(),
                "events_count": 950,
                "status": "scheduled",
                "tracking_state": st_init.to_dict(),
            }
        )
        # Seed PRE_5H and PRE_1H snapshots (+0.50 Home Underdog)
        cached_repo.save_odds_snapshot_rows(
            [
                {
                    "id": 1,
                    "const_id": 6001,
                    "checkpoint_tag": "PRE_5H",
                    "phase": "pre_match",
                    "captured_at": (ko - timedelta(hours=5)).isoformat(),
                    "market_source": "std_hdp",
                    "handicap_line": 0.50,
                    "odds_home": 1.92,
                    "odds_away": 1.88,
                    "odds_diff": 0.04,
                    "margin_pct": 5.26,
                    "prob_home_novig": 0.4947,
                    "is_main_balanced": True,
                    "market_balance_label": "balanced",
                },
                {
                    "id": 2,
                    "const_id": 6001,
                    "checkpoint_tag": "PRE_1H",
                    "phase": "pre_match",
                    "captured_at": (ko - timedelta(hours=1)).isoformat(),
                    "market_source": "std_hdp",
                    "handicap_line": 0.50,
                    "odds_home": 1.90,
                    "odds_away": 1.90,
                    "odds_diff": 0.00,
                    "margin_pct": 5.26,
                    "prob_home_novig": 0.5000,
                    "is_main_balanced": True,
                    "market_balance_label": "balanced",
                },
            ]
        )

        # Also seed match 6002 missing PRE_5H (late discovery) -> MUST skip with 0 snapshot queries!
        st_incomplete = MatchTrackingState(
            status="scheduled",
            completed_checkpoints=["PRE_1H"],
            cancelled_checkpoints=["PRE_5H", "PRE_30M"],
            pending_baselines=["PRE_10M"],
        )
        cached_repo.upsert_match(
            {
                "const_id": 6002,
                "prematch_game_id": 77002,
                "league_name": "EPL",
                "home_team": "Everton",
                "away_team": "Fulham",
                "kickoff_ts": ko.isoformat(),
                "status": "scheduled",
                "tracking_state": st_incomplete.to_dict(),
            }
        )

        sent_payloads: List[Dict[str, Any]] = []

        def mock_tg_ok(req: Any, timeout: float = 8.0) -> _MockHTTPResponse:
            _ = timeout
            sent_payloads.append(json.loads(req.data.decode("utf-8")))
            return _MockHTTPResponse('{"ok":true,"result":{"message_id":3001}}', status=200)

        notifier = TelegramNotifier(
            bot_token="111:BOT_TOK",
            chat_id="-100555",
            urlopen_fn=mock_tg_ok,
        )

        class _StubSession:
            async def fetch_game_events(self, game_id: int, is_live: bool = False) -> Dict[str, Any]:
                _ = (game_id, is_live)
                return {}

        worker = CheckpointTrackerWorker(
            config=AppConfig(),
            session=_StubSession(),  # type: ignore[arg-type]
            repository=cached_repo,
            notifier=notifier,
        )

        async def fake_capture(
            const_id: int,
            game_id: int,
            checkpoint_tag: str,
            phase: str,
            is_instant_goal: bool = False,
        ) -> bool:
            _ = (game_id, phase, is_instant_goal)
            if const_id == 6001 and checkpoint_tag == "PRE_10M":
                cached_repo.save_odds_snapshot_rows(
                    [
                        {
                            "id": 3,
                            "const_id": 6001,
                            "checkpoint_tag": "PRE_10M",
                            "phase": "pre_match",
                            "captured_at": now_10m.isoformat(),
                            "market_source": "std_hdp",
                            "handicap_line": 0.50,
                            "odds_home": 1.68,
                            "odds_away": 2.18,
                            "odds_diff": 0.50,
                            "margin_pct": 5.39,
                            "prob_home_novig": 0.5647,
                            "is_main_balanced": True,
                            "market_balance_label": "skewed",
                        }
                    ]
                )
            return True

        update_state_calls: List[int] = []
        snapshot_query_cids: List[List[int]] = []
        orig_update_state = cached_repo.update_match_state
        orig_list_snaps = cached_repo.list_odds_snapshots

        def spy_update_state(const_id: int, status: str, tracking_state: Dict[str, Any], live_game_id: Optional[int] = None) -> None:
            update_state_calls.append(const_id)
            orig_update_state(const_id, status, tracking_state, live_game_id)

        def spy_list_snaps(checkpoint_tags: Optional[List[str]] = None, const_ids: Optional[List[int]] = None, page_size: int = 1000) -> List[Dict[str, Any]]:
            if const_ids is not None:
                snapshot_query_cids.append(list(const_ids))
            return orig_list_snaps(checkpoint_tags=checkpoint_tags, const_ids=const_ids, page_size=page_size)

        with (
            patch.object(worker, "capture_checkpoint_snapshot", side_effect=fake_capture),
            patch.object(cached_repo, "update_match_state", side_effect=spy_update_state),
            patch.object(cached_repo, "list_odds_snapshots", side_effect=spy_list_snaps),
        ):
            triggered_total = asyncio.run(worker.process_prematch_checkpoints(now=now_10m))

        self.assertEqual(triggered_total, 2)
        # Atomic piggybacking: ONLY 1 update_match_state call per match!
        self.assertEqual(Counter(update_state_calls), {6001: 1, 6002: 1})
        # Incomplete match 6002 performed ZERO snapshot SELECTs!
        self.assertEqual(snapshot_query_cids, [[6001]])
        m6002 = cached_repo.get_match(6002)
        assert m6002 is not None
        self.assertEqual(m6002["tracking_state"]["prematch_alert_decision"], "SKIPPED_INCOMPLETE_3PT")

        # Match 6001 sent 1 merged confluence alert (`V3_OVR_E5` + `SNIPER`? Note bal_10m=skewed, vig=+0.13pp -> ONLY `V3_OVR_E5`!)
        self.assertEqual(len(sent_payloads), 1)
        evals_6001 = cached_repo.list_rule_evaluations(const_ids=[6001])
        self.assertEqual(len(evals_6001), 1)
        self.assertEqual(evals_6001[0]["rule_name"], RULE_NAME_V3_OVR_E5)
        self.assertTrue(evals_6001[0]["analysis_factors"]["telegram_sent"])
        self.assertEqual(evals_6001[0]["analysis_factors"]["telegram_message_id"], 3001)

        m6001 = cached_repo.get_match(6001)
        assert m6001 is not None
        self.assertTrue(m6001["tracking_state"]["prematch_alert_evaluated"])
        self.assertTrue(m6001["tracking_state"]["prematch_telegram_sent"])

        # Simulate crash recovery: wipe `prematch_alert_evaluated` from RAM/DB match state while `rule_evaluations` row already exists!
        wiped_state = copy.deepcopy(m6001["tracking_state"])
        wiped_state.pop("prematch_alert_evaluated", None)
        recovered_merged = copy.deepcopy(wiped_state)
        asyncio.run(
            worker._evaluate_and_dispatch_pre10m_alerts(
                match={**m6001, "tracking_state": wiped_state},
                state=MatchTrackingState.from_dict(wiped_state, status="scheduled"),
                existing_raw=wiped_state,
                merged_state=recovered_merged,
                evaluated_at=now_10m,
            )
        )
        # Layer-2 idempotency MUST prevent duplicate Telegram send AND duplicate DB row!
        self.assertEqual(len(sent_payloads), 1)
        self.assertEqual(len(cached_repo.list_rule_evaluations(const_ids=[6001])), 1)
        self.assertTrue(recovered_merged["prematch_alert_evaluated"])
        self.assertTrue(recovered_merged["prematch_telegram_sent"])

        # Part C: Verify Opposite-Side Conflict (`397376514` Brito vs Vinhais) writes 2 DB rows & sends 0 Telegram alerts!
        conflict_rec = next(r for r in self.records_v4 if int(r["const_id"]) == 397376514)
        conflict_snaps = _reconstruct_raw_snapshots_from_record(conflict_rec)
        cached_repo.save_odds_snapshot_rows(conflict_snaps)
        conflict_state = MatchTrackingState(
            status="scheduled",
            completed_checkpoints=["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"],
        )
        conflict_merged = conflict_state.to_dict()
        asyncio.run(
            worker._evaluate_and_dispatch_pre10m_alerts(
                match={
                    "const_id": 397376514,
                    "league_name": conflict_rec["league_name"],
                    "home_team": conflict_rec["home_team"],
                    "away_team": conflict_rec["away_team"],
                    "kickoff_ts": conflict_rec["kickoff_ts"],
                    "status": "scheduled",
                },
                state=conflict_state,
                existing_raw={},
                merged_state=conflict_merged,
                evaluated_at=now_10m,
            )
        )
        # Still only 1 Telegram message sent (0 sent for conflict match!)
        self.assertEqual(len(sent_payloads), 1)
        conflict_evals = cached_repo.list_rule_evaluations(const_ids=[397376514])
        self.assertEqual(len(conflict_evals), 2)
        self.assertTrue(all(r["analysis_factors"]["conflict_suppressed"] for r in conflict_evals))
        self.assertFalse(conflict_merged["prematch_telegram_sent"])
        self.assertTrue(conflict_merged["prematch_conflict_suppressed"])

    def test_10_silent_ft_settlement_and_backfill_upgrade_zero_telegram_messages(self) -> None:
        """
        Verify:
        1. `FTSettlementWorker` leaves `rule_evaluations.outcome = 'pending'` when `score_source == '1xbet_fallback'`.
        2. `run_ft_backfill` silently settles `'pending'` rows once upgraded to `'external_api'` (`0` Telegram sends).
        3. `FTSettlementWorker` settles `'external_api'` matches immediately and skips DB queries on `prematch_alert_rules=[]`.
        """
        repo = InMemoryRepository()
        ko = datetime(2026, 11, 29, 13, 0, tzinfo=timezone.utc)
        settle_time = ko + timedelta(minutes=150)

        # Match 7001: Has pending rule evaluation (`home`, line `+0.50`, odds `1.70`) -> initially falls back to M50 `0-1`
        repo.upsert_match(
            {
                "const_id": 7001,
                "league_id": 100,
                "league_name": "Liga Test",
                "home_team": "Alpha FC",
                "away_team": "Beta FC",
                "kickoff_ts": ko.isoformat(),
                "status": "awaiting_ft",
                "tracking_state": {
                    "last_score_home": 0,
                    "last_score_away": 1,
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M50"],
                    "prematch_alert_evaluated": True,
                    "prematch_alert_rules": [RULE_NAME_V3_OVR_E5],
                },
            }
        )
        repo.insert_rule_evaluation(
            {
                "const_id": 7001,
                "rule_name": RULE_NAME_V3_OVR_E5,
                "rule_version": "4.0.0",
                "triggered_checkpoint": "PRE_10M",
                "predicted_side": "home",
                "line_at_trigger": 0.50,
                "odds_at_trigger": 1.70,
                "outcome": "pending",
                "analysis_factors": {"picked_side_handicap": 0.50, "telegram_sent": True},
            }
        )

        # Match 7002: Has pending rule evaluation (`away`, line `+0.50` Home => Away `-0.50`, odds `1.85`) -> settles via `external_api` `0-2` (`win`)
        repo.upsert_match(
            {
                "const_id": 7002,
                "league_id": 100,
                "league_name": "Liga Test",
                "home_team": "Gamma FC",
                "away_team": "Delta FC",
                "kickoff_ts": ko.isoformat(),
                "status": "awaiting_ft",
                "tracking_state": {
                    "last_score_home": 0,
                    "last_score_away": 1,
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M50"],
                    "prematch_alert_evaluated": True,
                    "prematch_alert_rules": [RULE_NAME_V3_WK_E2],
                },
            }
        )
        repo.insert_rule_evaluation(
            {
                "const_id": 7002,
                "rule_name": RULE_NAME_V3_WK_E2,
                "rule_version": "4.0.0",
                "triggered_checkpoint": "PRE_10M",
                "predicted_side": "away",
                "line_at_trigger": 0.50,
                "odds_at_trigger": 1.85,
                "outcome": "pending",
                "analysis_factors": {"picked_side_handicap": -0.50, "telegram_sent": True},
            }
        )

        # Match 7003: No-signal match (`prematch_alert_rules: []`) -> settles via `external_api`, MUST perform 0 rule_evaluations queries!
        repo.upsert_match(
            {
                "const_id": 7003,
                "league_id": 100,
                "league_name": "Liga Test",
                "home_team": "Epsilon FC",
                "away_team": "Zeta FC",
                "kickoff_ts": ko.isoformat(),
                "status": "awaiting_ft",
                "tracking_state": {
                    "last_score_home": 1,
                    "last_score_away": 1,
                    "completed_checkpoints": ["PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M", "LIVE_M50"],
                    "prematch_alert_evaluated": True,
                    "prematch_alert_rules": [],
                },
            }
        )

        class _PartialResolver(MultiSourceFTResolver):
            def prewarm_1xbet_results(self, matches: List[Dict[str, Any]]) -> int:
                return len(matches)

            def resolve_match(self, match: Dict[str, Any], now: Any = None) -> Optional[FTScoreResolution]:
                _ = now
                cid = int(match["const_id"])
                if cid == 7002:
                    return FTScoreResolution(0, 2, "flashscore", "fuzzy_team_match")
                if cid == 7003:
                    return FTScoreResolution(1, 1, "flashscore", "fuzzy_team_match")
                return None  # 7001 unresolved -> `1xbet_fallback`!

        queried_rule_cids: List[int] = []
        orig_list_evals = repo.list_rule_evaluations

        def spy_list_evals(const_ids: Optional[Sequence[int]] = None, outcome: Optional[str] = None, page_size: int = 1000) -> List[Dict[str, Any]]:
            if const_ids:
                queried_rule_cids.extend(int(c) for c in const_ids)
            return orig_list_evals(const_ids=const_ids, outcome=outcome, page_size=page_size)

        cfg = AppConfig()
        settler = FTSettlementWorker(config=cfg, repository=repo, resolver=_PartialResolver(cfg))

        with (
            patch.object(repo, "list_rule_evaluations", side_effect=spy_list_evals),
            patch(
                "src.notifications.telegram_notifier.TelegramNotifier.send_html_message",
                side_effect=AssertionError("FT settlement MUST NEVER send Telegram messages!"),
            ),
        ):
            settled_cnt = settler.settle_awaiting_matches(now=settle_time)

        self.assertEqual(settled_cnt, 3)
        # ONLY 7002 queried `rule_evaluations`! (7001 skipped because `1xbet_fallback`, 7003 skipped because `prematch_alert_rules=[]`!)
        self.assertEqual(queried_rule_cids, [7002])

        # Verify 7001 is still strictly `'pending'` (zero M50 truncation bias!)
        ev_7001 = repo.list_rule_evaluations(const_ids=[7001])[0]
        self.assertEqual(ev_7001["outcome"], "pending")
        m7001 = repo.get_match(7001)
        assert m7001 is not None
        self.assertEqual(
            m7001["tracking_state"].get("rule_settlement_deferred"),
            "awaiting_verified_external_api_ft",
        )

        # Verify 7002 settled silently to `'win'` with `pnl_units == +0.85`
        ev_7002 = repo.list_rule_evaluations(const_ids=[7002])[0]
        self.assertEqual(ev_7002["outcome"], "win")
        self.assertEqual(ev_7002["analysis_factors"]["pnl_units"], 0.85)
        self.assertEqual(ev_7002["analysis_factors"]["ft_provider"], "flashscore")

        # Now upgrade 7001 (`1xbet_fallback` M50 `0-1` -> true FT 90' `1-1` via `backfill_ft_scores`!)
        # Note: at M50 `0-1`, Home (+0.50) would have falsely been `'lose'`; at true FT `1-1`, Home (+0.50) is `'win'` (`+0.70u`)!
        class _BackfillResolver(MultiSourceFTResolver):
            def prewarm_1xbet_results(self, matches: List[Dict[str, Any]]) -> int:
                return len(matches)

            def resolve_match(self, match: Dict[str, Any], now: Any = None) -> Optional[FTScoreResolution]:
                _ = now
                if int(match["const_id"]) == 7001:
                    return FTScoreResolution(1, 1, "1xbet_results", "exact_live_id")
                return None

        # Dry-run backfill must NOT settle rule_evaluations
        dry_bf = run_ft_backfill(
            config=cfg,
            repository=repo,
            resolver=_BackfillResolver(cfg),
            dry_run=True,
            now=settle_time + timedelta(minutes=30),
        )
        self.assertEqual(dry_bf["results"]["rule_evaluations_settled_count"], 0)
        self.assertEqual(repo.list_rule_evaluations(const_ids=[7001])[0]["outcome"], "pending")

        # Real backfill upgrades 7001 to `external_api` AND settles `rule_evaluations` silently (`0` Telegram sends!)
        with patch(
            "src.notifications.telegram_notifier.TelegramNotifier.send_html_message",
            side_effect=AssertionError("FT backfill MUST NEVER send Telegram messages!"),
        ):
            real_bf = run_ft_backfill(
                config=cfg,
                repository=repo,
                resolver=_BackfillResolver(cfg),
                dry_run=False,
                now=settle_time + timedelta(minutes=30),
            )
        self.assertEqual(real_bf["results"]["upgraded_total"], 1)
        self.assertEqual(real_bf["results"]["rule_evaluations_settled_count"], 1)

        ev_7001_after = repo.list_rule_evaluations(const_ids=[7001])[0]
        self.assertEqual(ev_7001_after["outcome"], "win")
        self.assertEqual(ev_7001_after["analysis_factors"]["pnl_units"], 0.70)
        self.assertEqual(ev_7001_after["analysis_factors"]["final_score_home"], 1)
        self.assertEqual(ev_7001_after["analysis_factors"]["final_score_away"], 1)
        m7001_after = repo.get_match(7001)
        assert m7001_after is not None
        self.assertNotIn("rule_settlement_deferred", m7001_after["tracking_state"])


if __name__ == "__main__":
    unittest.main()
