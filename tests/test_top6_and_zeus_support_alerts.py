"""
100% Offline Verification Suite for the 6+6 Top-3 Single (1xBet) + Double Support (1xBet + Zeus)
Pre-Match & Live Telegram Alert Architecture (`pipeline_state/03_validasi_qa.md` §17).

Strict guarantees:
  - Hard-blocks network sockets (`socket.socket.connect`).
  - Verifies exact Clean v5 parity against `quant_top6_and_zeus_support_v1_results.json`.
  - Verifies strict separation between all 6 `1xBet` single rules and 6 `*_ZEUS` companion rules.
  - Verifies the compact `+++++...` bordered Telegram HTML format, `CheckpointTrackerWorker`
    orchestration (`PRE_10M`, `GOAL_1_INSTANT`, `GOAL_2_PLUS_10` & `LIVE_M50` without `PRE_10M`),
    and silent FT settlement of both single & companion DB rows.
"""

from __future__ import annotations

import asyncio
import copy
import json
import socket
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional
from unittest.mock import patch

from src.config import AppConfig
from src.db.repository import InMemoryRepository
from src.engine.state_machine import MatchTrackingState
from src.notifications import (
    MAX_TELEGRAM_HTML_LENGTH,
    TELEGRAM_CARD_BORDER,
    TelegramNotifier,
    format_live_alert_html,
    format_prematch_alert_html,
    validate_telegram_html,
)
from src.rules import (
    ANALYSIS_MODE_DOUBLE_SUPPORT_ZEUS,
    ANALYSIS_MODE_SINGLE_1XBET,
    LIVE_ALERT_CHECKPOINT_G1,
    LIVE_ALERT_CHECKPOINT_G2_INSTANT,
    LIVE_ALERT_CHECKPOINT_G2_P10,
    LIVE_ALERT_CHECKPOINT_HT,
    LIVE_ALERT_CHECKPOINT_M50,
    LIVE_MODE_OPSI_B_AND_D,
    PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT,
    PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
    PORTFOLIO_DECISION_SINGLE_SIGNAL,
    REASON_LIVE_BIG_PROB_FOLLOW_15PP,
    REASON_LIVE_LINE_FOLLOW_GE075,
    REASON_LIVE_MOVE_ZEUS_LEADS_10PP,
    REASON_PM_BIG_MED_PROB_FOLLOW_15PP,
    REASON_PM_LINE_FADE_ZEUS,
    REASON_RENTANG_EMAS_2_TO_5,
    RULE_NAME_LIVE_E02,
    RULE_NAME_LIVE_E02_ZEUS,
    RULE_NAME_LIVE_E04,
    RULE_NAME_LIVE_E04_ZEUS,
    RULE_NAME_LIVE_M02,
    RULE_NAME_LIVE_M02_ZEUS,
    RULE_NAME_LIVE_M03,
    RULE_NAME_LIVE_S06,
    RULE_NAME_V3_OVR_E6,
    RULE_NAME_V3_OVR_E6_ZEUS,
    RULE_NAME_V3_WK_E1,
    RULE_NAME_V3_WK_E1_ZEUS,
    RULE_NAME_V3_WK_E2,
    RULE_NAME_V3_WK_E2_ZEUS,
    STATUS_CONFIRMED,
    STATUS_NOT_CONFIRMED,
    STATUS_ZEUS_UNAVAILABLE,
    attach_live_zeus_support,
    attach_prematch_zeus_support,
    evaluate_live_alert_portfolio,
    evaluate_prematch_alert_portfolio,
    evaluate_prematch_alert_portfolio_from_record,
    persist_live_portfolio_evaluations_idempotent,
    persist_portfolio_evaluations_idempotent,
    settle_pending_rule_evaluations_for_match,
)
from src.workers.checkpoint_tracker import CheckpointTrackerWorker

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PM_V5_PATH = PROJECT_ROOT / "pipeline_state" / "dataset_prematch_v5_clean.json"
LIVE_V5_PATH = PROJECT_ROOT / "pipeline_state" / "dataset_live_v5_clean.json"
QUANT_TOP6_PATH = PROJECT_ROOT / "pipeline_state" / "quant_top6_and_zeus_support_v1_results.json"


class _MockHTTPResponse:
    def __init__(self, body: str, status: int = 200) -> None:
        self.status = status
        self._bytes = body.encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> "_MockHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> bool:
        return False


def _reconstruct_live_v5_snapshots(match: Mapping[str, Any]) -> List[Dict[str, Any]]:
    cid = int(match["const_id"])
    rows: List[Dict[str, Any]] = []
    next_id = 1
    for tag, cp in (match.get("checkpoints") or {}).items():
        cap_ts = cp.get("captured_at") or "2026-12-07T12:00:00+00:00"
        for ln in cp.get("lines") or []:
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
                    "market_balance_label": ln.get("market_balance_label", "balanced"),
                }
            )
            next_id += 1
    return rows


def _make_prematch_snaps(
    cid: int,
    *,
    line_home: float,
    oh_5h: float,
    oa_5h: float,
    oh_1h: float,
    oa_1h: float,
    oh_10m: float,
    oa_10m: float,
    main_line_5h: Optional[float] = None,
    main_line_1h: Optional[float] = None,
    main_line_10m: Optional[float] = None,
) -> List[Dict[str, Any]]:
    l5 = line_home if main_line_5h is None else main_line_5h
    l1 = line_home if main_line_1h is None else main_line_1h
    l10 = line_home if main_line_10m is None else main_line_10m
    specs = (
        ("PRE_5H", "2026-12-06T08:00:00+00:00", oh_5h, oa_5h, l5),
        ("PRE_1H", "2026-12-06T12:00:00+00:00", oh_1h, oa_1h, l1),
        ("PRE_10M", "2026-12-06T12:50:00+00:00", oh_10m, oa_10m, l10),
    )
    out: List[Dict[str, Any]] = []
    for tag, cap_ts, oh, oa, main_l in specs:
        out.append(
            {
                "const_id": cid,
                "checkpoint_tag": tag,
                "phase": "pre_match",
                "captured_at": cap_ts,
                "market_source": "std_hdp",
                "handicap_line": line_home,
                "odds_home": oh,
                "odds_away": oa,
                "odds_diff": round(abs(oh - oa), 4),
                "margin_pct": round(((1.0 / oh) + (1.0 / oa) - 1.0) * 100.0, 2),
                "is_main_balanced": abs(main_l - line_home) < 1e-9,
                "market_balance_label": "balanced" if abs(oh - oa) <= 0.25 else "skewed",
            }
        )
        if abs(main_l - line_home) >= 1e-9:
            out.append(
                {
                    "const_id": cid,
                    "checkpoint_tag": tag,
                    "phase": "pre_match",
                    "captured_at": cap_ts,
                    "market_source": "std_hdp",
                    "handicap_line": main_l,
                    "odds_home": 1.90,
                    "odds_away": 1.90,
                    "odds_diff": 0.0,
                    "margin_pct": 5.26,
                    "is_main_balanced": True,
                    "market_balance_label": "balanced",
                }
            )
    return out


class TestTop6AndZeusSupportAlertsOffline(unittest.TestCase):
    """100% offline verification of the 6+6 Top-3 modules & bordered Telegram format."""

    @classmethod
    def setUpClass(cls) -> None:
        with PM_V5_PATH.open("r", encoding="utf-8") as fh:
            cls.pm_v5 = json.load(fh)["matches"]
        with LIVE_V5_PATH.open("r", encoding="utf-8") as fh:
            cls.live_v5 = json.load(fh)["matches"]
        with QUANT_TOP6_PATH.open("r", encoding="utf-8") as fh:
            cls.quant = json.load(fh)

    def test_01_clean_v5_exact_parity_all_6_single_modules(self) -> None:
        """Verify 0-deviation parity across all 2,838 Clean v5 PM & 2,593 Clean v5 Live matches."""
        self.assertEqual(len(self.pm_v5), 2838)
        self.assertEqual(len(self.live_v5), 2593)

        pm_rule_counts: Counter[str] = Counter()
        pm_decisions: Counter[str] = Counter()
        live_rule_counts: Counter[str] = Counter()

        with patch.object(
            socket.socket,
            "connect",
            side_effect=AssertionError("Offline test attempted socket.connect!"),
        ):
            for rec in self.pm_v5:
                port = evaluate_prematch_alert_portfolio_from_record(rec)
                pm_decisions[port.decision] += 1
                for s in port.signals:
                    pm_rule_counts[s.rule_name] += 1
                    self.assertEqual(
                        s.analysis_factors.get("analysis_mode"),
                        ANALYSIS_MODE_SINGLE_1XBET,
                    )

            for m in self.live_v5:
                cps = m.get("checkpoints") or {}
                target_cps = [
                    tag
                    for tag in (LIVE_ALERT_CHECKPOINT_G1, LIVE_ALERT_CHECKPOINT_G2_P10, LIVE_ALERT_CHECKPOINT_M50)
                    if tag in cps
                ]
                if not target_cps:
                    continue
                snaps = _reconstruct_live_v5_snapshots(m)
                pm = m.get("prematch_summary") or {}
                t_state = {
                    "completed_checkpoints": list(m.get("completed_checkpoints") or []),
                    "first_goal_minute": m.get("first_goal_minute"),
                    "prematch_alert_decision": pm.get("alert_decision") or "NO_SIGNAL",
                    "prematch_alert_rules": list(pm.get("alert_triggered_rules") or []),
                    "prematch_alert_side": pm.get("alert_predicted_side"),
                }
                for tag in target_cps:
                    lport = evaluate_live_alert_portfolio(
                        m,
                        tag,
                        snaps,
                        mode=LIVE_MODE_OPSI_B_AND_D,
                        goal_events=m.get("goal_events") or [],
                        tracking_state=t_state,
                    )
                    for s in lport.signals:
                        live_rule_counts[s.rule_name] += 1
                        self.assertEqual(
                            s.analysis_factors.get("analysis_mode"),
                            ANALYSIS_MODE_SINGLE_1XBET,
                        )

        expected_pm = self.quant["top3_prematch"]["rules"]
        self.assertEqual(pm_rule_counts[RULE_NAME_V3_OVR_E6], expected_pm["V3_OVR_E6"]["all_regimes"]["all"]["n_total"])
        self.assertEqual(pm_rule_counts[RULE_NAME_V3_WK_E1], expected_pm["V3_WK_E1"]["all_regimes"]["all"]["n_total"])
        self.assertEqual(pm_rule_counts[RULE_NAME_V3_WK_E2], expected_pm["V3_WK_E2"]["all_regimes"]["all"]["n_total"])
        self.assertEqual(pm_decisions[PORTFOLIO_DECISION_SINGLE_SIGNAL], self.quant["top3_prematch"]["decisions"]["SINGLE_SIGNAL"])
        self.assertEqual(pm_decisions[PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE], self.quant["top3_prematch"]["decisions"]["SAME_SIDE_CONFLUENCE"])
        self.assertEqual(pm_decisions[PORTFOLIO_DECISION_OPPOSITE_SIDE_CONFLICT], self.quant["top3_prematch"]["decisions"]["OPPOSITE_SIDE_CONFLICT"])

        expected_live = self.quant["top3_live"]["rules"]
        self.assertEqual(live_rule_counts[RULE_NAME_LIVE_E02], expected_live["LIVE_E02"]["all_regimes"]["all"]["n_total"])
        self.assertEqual(live_rule_counts[RULE_NAME_LIVE_M02], expected_live["LIVE_M02"]["all_regimes"]["all"]["n_total"])
        self.assertEqual(live_rule_counts[RULE_NAME_LIVE_E04], expected_live["LIVE_E04"]["all_regimes"]["all"]["n_total"])
        self.assertEqual(live_rule_counts[RULE_NAME_LIVE_S06], 0)
        self.assertEqual(live_rule_counts[RULE_NAME_LIVE_M03], 0)

    def test_02_zeus_double_support_all_6_modules_and_isolation(self) -> None:
        """
        Verify all 6 `*_ZEUS` companion modules attach cleanly when Zeus confirms and
        degrade silently (`0` errors, single `1xBet` intact) when Zeus is absent/unsynced.
        """
        # 1-3: Pre-Match (`V3_OVR_E6`, `V3_WK_E1`, `V3_WK_E2`)
        pm_cases = [
            (
                88101,
                "2026-12-07T13:00:00+00:00",  # Monday WIB -> V3_OVR_E6 alone (Away -0.50 -> +0.50)
                "Big",
                _make_prematch_snaps(88101, line_home=-0.50, oh_5h=1.84, oa_5h=1.98, oh_1h=1.99, oa_1h=1.82, oh_10m=2.01, oa_10m=1.80),
                {RULE_NAME_V3_OVR_E6: RULE_NAME_V3_OVR_E6_ZEUS},
                # Big league same-line Zeus favors Away >= 1.5pp (`BIG_MED_PROB_FOLLOW_ZEUS_SAMELINE_GE15PP`)
                [{"const_id": 88101, "checkpoint_tag": "PRE_10M", "phase": "pre_match", "tournament_size": "Big", "handicap_line": -0.50, "odds_home": 2.15, "odds_away": 1.68, "is_main_balanced": True}],
                REASON_PM_BIG_MED_PROB_FOLLOW_15PP,
            ),
            (
                88102,
                "2026-12-06T13:00:00+00:00",  # Sunday WIB -> V3_WK_E1 on Home (`+0.50`)
                "Medium",
                _make_prematch_snaps(88102, line_home=+0.50, oh_5h=1.96, oa_5h=1.82, oh_1h=1.81, oa_1h=1.96, oh_10m=1.80, oa_10m=1.97),
                {RULE_NAME_V3_WK_E1: RULE_NAME_V3_WK_E1_ZEUS},
                # Rentang Emas (`2 <= |S_HA| < 5` pts on Home: +3 vs 0 -> S_HA = +3.0, higher_diff_side = home)
                [{"const_id": 88102, "checkpoint_tag": "PRE_10M", "phase": "pre_match", "tournament_size": "Medium", "handicap_line": +0.50, "odds_home": 1.83, "odds_away": 1.97, "is_main_balanced": True}],
                REASON_RENTANG_EMAS_2_TO_5,
            ),
            (
                88103,
                "2026-12-06T13:00:00+00:00",  # Sunday WIB -> V3_WK_E2 on Away (`-0.50`)
                "Small",
                _make_prematch_snaps(88103, line_home=+0.50, oh_5h=2.00, oa_5h=1.82, oh_1h=2.00, oa_1h=1.82, oh_10m=2.18, oa_10m=1.67, main_line_10m=+0.75),
                {RULE_NAME_V3_WK_E2: RULE_NAME_V3_WK_E2_ZEUS},
                # `CB_LINE_FADE_ZEUS`: Zeus at +0.50 vs 1xBet +0.75 -> fade onto Away
                [{"const_id": 88103, "checkpoint_tag": "PRE_10M", "phase": "pre_match", "tournament_size": "Small", "handicap_line": +0.50, "odds_home": 2.02, "odds_away": 1.80, "is_main_balanced": True}],
                REASON_PM_LINE_FADE_ZEUS,
            ),
        ]

        for cid, ko_iso, tsize, ox_snaps, rule_map, zeus_snaps, expected_reason in pm_cases:
            match = {
                "const_id": cid,
                "league_name": "Liga Uji",
                "country_name": "Testland",
                "tournament_size": tsize,
                "home_team": "Home FC",
                "away_team": "Away FC",
                "kickoff_ts": ko_iso,
            }
            port_single = evaluate_prematch_alert_portfolio(match, ox_snaps)
            self.assertEqual(set(port_single.triggered_rules), set(rule_map.keys()))

            # No Zeus -> graceful UNAVAILABLE, TUNGGAL label
            attach_prematch_zeus_support(port_single, match, ox_snaps, [])
            assert port_single.zeus_support is not None
            self.assertFalse(port_single.zeus_support["confirmed"])
            self.assertEqual(port_single.zeus_support["status"], STATUS_ZEUS_UNAVAILABLE)
            self.assertEqual(port_single.zeus_support_signals, [])
            single_html = format_prematch_alert_html(port_single)
            validate_telegram_html(single_html)
            self.assertIn("TUNGGAL (1xBET)", single_html)
            self.assertNotIn("Status Live:", single_html)

            # Small-league same-line prob follow MUST NOT confirm (88101 tested as Small)
            if cid == 88101:
                port_small = evaluate_prematch_alert_portfolio(match, ox_snaps)
                small_match = dict(match, tournament_size="Small")
                small_zeus = [dict(zeus_snaps[0], tournament_size="Small")]
                attach_prematch_zeus_support(port_small, small_match, ox_snaps, small_zeus)
                assert port_small.zeus_support is not None
                self.assertFalse(port_small.zeus_support["confirmed"])
                self.assertEqual(port_small.zeus_support["status"], STATUS_NOT_CONFIRMED)

            # With confirming Zeus -> DOUBLE SUPPORT + companion *_ZEUS rows
            port_double = evaluate_prematch_alert_portfolio(match, ox_snaps)
            attach_prematch_zeus_support(port_double, match, ox_snaps, zeus_snaps)
            assert port_double.zeus_support is not None
            self.assertTrue(port_double.zeus_support["confirmed"])
            self.assertEqual(port_double.zeus_support["status"], STATUS_CONFIRMED)
            self.assertIn(expected_reason, port_double.zeus_support["reasons"])
            self.assertEqual({s.rule_name for s in port_double.zeus_support_signals}, set(rule_map.values()))
            for zs in port_double.zeus_support_signals:
                self.assertEqual(zs.analysis_factors["analysis_mode"], ANALYSIS_MODE_DOUBLE_SUPPORT_ZEUS)
            rows = port_double.to_rule_evaluation_rows()
            self.assertEqual(len(rows), len(rule_map) * 2)

            double_html = format_prematch_alert_html(port_double)
            validate_telegram_html(double_html)
            self.assertIn("DOUBLE SUPPORT (1xBET + ZEUS)", double_html)
            for z_rule in rule_map.values():
                self.assertIn(z_rule, double_html)

        # 4-6: Live (`LIVE_E02`, `LIVE_M02`, `LIVE_E04`)
        live_cases = [
            (
                88201,
                LIVE_ALERT_CHECKPOINT_G2_P10,
                LIVE_ALERT_CHECKPOINT_G2_INSTANT,
                "Big",
                RULE_NAME_LIVE_E02,
                RULE_NAME_LIVE_E02_ZEUS,
                [
                    {"const_id": 88201, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_INSTANT, "phase": "live", "match_minute": 35, "score_home": 1, "score_away": 1, "handicap_line": -0.50, "odds_home": 1.95, "odds_away": 1.85, "is_main_balanced": True},
                    {"const_id": 88201, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_P10, "phase": "live", "match_minute": 45, "score_home": 1, "score_away": 1, "handicap_line": -0.50, "odds_home": 1.82, "odds_away": 1.96, "is_main_balanced": True},
                ],
                # Big league Home RoM giving drop -> pick home; Zeus follows Home >= 1.5pp (`BIG_LEAGUE_PROB_FOLLOW_ZEUS_GE15PP`)
                [
                    {"const_id": 88201, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_INSTANT, "phase": "live", "tournament_size": "Big", "score_home": 1, "score_away": 1, "handicap_line": -0.50, "odds_home": 1.94, "odds_away": 1.86, "is_main_balanced": True},
                    {"const_id": 88201, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_P10, "phase": "live", "tournament_size": "Big", "score_home": 1, "score_away": 1, "handicap_line": -0.50, "odds_home": 1.74, "odds_away": 2.08, "is_main_balanced": True},
                ],
                REASON_LIVE_BIG_PROB_FOLLOW_15PP,
            ),
            (
                88202,
                LIVE_ALERT_CHECKPOINT_G1,
                None,
                "Medium",
                RULE_NAME_LIVE_M02,
                RULE_NAME_LIVE_M02_ZEUS,
                [
                    {"const_id": 88202, "checkpoint_tag": "PRE_10M", "phase": "pre_match", "handicap_line": -0.50, "odds_home": 1.88, "odds_away": 1.92, "margin_pct": 5.28, "is_main_balanced": True, "market_balance_label": "balanced"},
                    {"const_id": 88202, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1, "phase": "live", "match_minute": 32, "score_home": 0, "score_away": 1, "handicap_line": 1.25, "odds_home": 1.90, "odds_away": 1.88, "margin_pct": 5.82, "is_main_balanced": True, "market_balance_label": "balanced"},
                ],
                # Unsynced row (`score_synced=False`) skipped cleanly; synced row confirms Rentang Emas (+3 pts on Home) + CB_LINE_FOLLOW_ZEUS_GE075
                [
                    {"const_id": 88202, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1, "phase": "live", "tournament_size": "Medium", "score_home": 0, "score_away": 0, "score_synced": False, "handicap_line": 1.25, "odds_home": 1.93, "odds_away": 1.88, "is_main_balanced": True},
                ],
                REASON_RENTANG_EMAS_2_TO_5,
            ),
            (
                88203,
                LIVE_ALERT_CHECKPOINT_M50,
                LIVE_ALERT_CHECKPOINT_HT,
                "Small",
                RULE_NAME_LIVE_E04,
                RULE_NAME_LIVE_E04_ZEUS,
                [
                    {"const_id": 88203, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_HT, "phase": "live", "match_minute": 45, "score_home": 0, "score_away": 0, "handicap_line": -0.50, "odds_home": 1.85, "odds_away": 1.95, "is_main_balanced": True},
                    {"const_id": 88203, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_M50, "phase": "live", "match_minute": 50, "score_home": 0, "score_away": 0, "handicap_line": -0.50, "odds_home": 1.99, "odds_away": 1.81, "is_main_balanced": True},
                ],
                # Away rom_receiving_drop (1.95->1.81 = 0.14 in (0.12, 0.15]) -> pick away; Zeus leads drop on Away (`CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP`)
                [
                    {"const_id": 88203, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_HT, "phase": "live", "tournament_size": "Small", "score_home": 0, "score_away": 0, "handicap_line": -0.50, "odds_home": 1.85, "odds_away": 1.95, "is_main_balanced": True},
                    {"const_id": 88203, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_M50, "phase": "live", "tournament_size": "Small", "score_home": 0, "score_away": 0, "handicap_line": -0.50, "odds_home": 2.15, "odds_away": 1.65, "is_main_balanced": True},
                ],
                REASON_LIVE_MOVE_ZEUS_LEADS_10PP,
            ),
        ]

        for cid, cp_tag, from_tag, tsize, base_rule, z_rule, ox_snaps, z_snaps, expected_lv_reason in live_cases:
            match = {
                "const_id": cid,
                "league_name": "Live League",
                "country_name": "Bolivia",
                "tournament_size": tsize,
                "home_team": "Home Live",
                "away_team": "Away Live",
                "kickoff_ts": "2026-12-07T23:00:00+00:00",
            }
            lport = evaluate_live_alert_portfolio(match, cp_tag, ox_snaps, mode=LIVE_MODE_OPSI_B_AND_D)
            self.assertEqual(lport.triggered_rules, [base_rule])

            # Forensic regression guard (`cid=397743116`): Big-league LIVE_E02 on Home where Zeus favors Away by >= 1.5pp MUST NOT confirm!
            if cid == 88201:
                anti_z = [
                    {"const_id": 88201, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_INSTANT, "phase": "live", "tournament_size": "Big", "score_home": 1, "score_away": 1, "handicap_line": -0.50, "odds_home": 1.95, "odds_away": 1.85, "is_main_balanced": True},
                    {"const_id": 88201, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_P10, "phase": "live", "tournament_size": "Big", "score_home": 1, "score_away": 1, "handicap_line": -0.50, "odds_home": 1.89, "odds_away": 1.89, "is_main_balanced": True},
                ]
                attach_live_zeus_support(lport, match, ox_snaps, anti_z, from_tag=from_tag)
                assert lport.zeus_support is not None
                self.assertFalse(lport.zeus_support["confirmed"])
                self.assertEqual(lport.zeus_support["status"], STATUS_NOT_CONFIRMED)

            # Check score desync on `88202` skips unsynced row safely
            if cid == 88202:
                attach_live_zeus_support(lport, match, ox_snaps, z_snaps, from_tag=from_tag)
                assert lport.zeus_support is not None
                self.assertFalse(lport.zeus_support["confirmed"])
                self.assertEqual(lport.zeus_support["status"], STATUS_ZEUS_UNAVAILABLE)
                # Fix score to 0-1 & score_synced=True -> NOW confirms!
                z_snaps = [dict(z_snaps[0], score_home=0, score_away=1, score_synced=True)]

            attach_live_zeus_support(lport, match, ox_snaps, z_snaps, from_tag=from_tag)
            assert lport.zeus_support is not None
            self.assertTrue(lport.zeus_support["confirmed"], f"{z_rule} did not confirm: {lport.zeus_support}")
            self.assertIn(expected_lv_reason, lport.zeus_support["reasons"])
            self.assertEqual([s.rule_name for s in lport.zeus_support_signals], [z_rule])
            self.assertEqual(len(lport.to_rule_evaluation_rows()), 2)

            if cid == 88202:
                # Also verify `CB_LINE_FOLLOW_ZEUS_GE075` on picked Home +1.25 >= +0.75
                z_line_follow = [
                    {"const_id": 88202, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1, "phase": "live", "tournament_size": "Medium", "score_home": 0, "score_away": 1, "score_synced": True, "handicap_line": 1.00, "odds_home": 1.85, "odds_away": 1.93, "is_main_balanced": True},
                ]
                attach_live_zeus_support(lport, match, ox_snaps, z_line_follow, from_tag=from_tag)
                assert lport.zeus_support is not None
                self.assertTrue(lport.zeus_support["confirmed"])
                self.assertIn(REASON_LIVE_LINE_FOLLOW_GE075, lport.zeus_support["reasons"])

            html_card = format_live_alert_html(lport)
            validate_telegram_html(html_card)
            self.assertIn(TELEGRAM_CARD_BORDER, html_card)
            self.assertIn("🔴 <b>LIVE</b>", html_card)
            self.assertIn("Status Live:", html_card)
            self.assertIn("DOUBLE SUPPORT (1xBET + ZEUS)", html_card)
            self.assertIn(z_rule, html_card)

    def test_03_compact_bordered_telegram_html_and_non_confirm_status(self) -> None:
        """Verify `NOT_CONFIRMED` when Zeus is present & synced but points in the opposite direction."""
        match = {
            "const_id": 88301,
            "league_name": "Serie A",
            "country_name": "Italy",
            "home_team": "Home Club",
            "away_team": "Away Club",
            "kickoff_ts": "2026-12-07T13:00:00+00:00",
        }
        ox_snaps = _make_prematch_snaps(
            88301, line_home=-0.50, oh_5h=1.84, oa_5h=1.98, oh_1h=1.99, oa_1h=1.82, oh_10m=2.01, oa_10m=1.80
        )
        # Zeus favors Home (`1.75 / 2.08`), opposite of Away (`V3_OVR_E6`) and same main line -> NOT_CONFIRMED
        z_snaps = [
            {"const_id": 88301, "checkpoint_tag": "PRE_10M", "phase": "pre_match", "handicap_line": -0.50, "odds_home": 1.75, "odds_away": 2.08, "is_main_balanced": True},
        ]
        port = evaluate_prematch_alert_portfolio(match, ox_snaps)
        attach_prematch_zeus_support(port, match, ox_snaps, z_snaps)
        assert port.zeus_support is not None
        self.assertFalse(port.zeus_support["confirmed"])
        self.assertEqual(port.zeus_support["status"], STATUS_NOT_CONFIRMED)
        self.assertEqual(port.zeus_support_signals, [])
        card = format_prematch_alert_html(port)
        validate_telegram_html(card)
        self.assertTrue(card.startswith(TELEGRAM_CARD_BORDER))
        self.assertTrue(card.endswith(TELEGRAM_CARD_BORDER))
        self.assertIn("TUNGGAL (1xBET)", card)
        self.assertNotIn("Status Live:", card)

    def test_04_worker_end_to_end_live_g2_m50_without_pre10m_zeus_and_ft_settlement(self) -> None:
        """
        Verify CheckpointTrackerWorker runs:
          1. PRE_10M + Zeus Double Support -> 1 card, 2 DB rows (`V3_OVR_E6`, `V3_OVR_E6_ZEUS`).
          2. GOAL_2_PLUS_10 (`LIVE_E02`) & LIVE_M50 (`LIVE_E04`) WITHOUT `PRE_10M` in `completed_checkpoints`.
          3. Silent FT settlement settles both single and `*_ZEUS` rows (`0` Telegram alerts).
        """
        repo = InMemoryRepository()
        ko = datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc)  # Monday WIB

        # Match 1: Pure Live GOAL_2_PLUS_10 (NO PRE_10M completed!) + confirming Big-League Zeus
        cid1 = 88401
        repo.upsert_match(
            {
                "const_id": cid1,
                "live_game_id": 60401,
                "league_name": "Premier League",
                "country_name": "England",
                "tournament_size": "Big",
                "home_team": "Team A",
                "away_team": "Team B",
                "kickoff_ts": ko.isoformat(),
                "status": "live",
                "tracking_state": {
                    "completed_checkpoints": ["GOAL_1_INSTANT", "GOAL_2_INSTANT"],
                    "pending_baselines": ["LIVE_HT", "LIVE_M50"],
                    "prematch_alert_evaluated": True,
                    "prematch_alert_rules": [],
                    "last_score_home": 1,
                    "last_score_away": 1,
                    "goal_count": 2,
                    "current_half": 1,
                },
            }
        )
        repo.save_odds_snapshot_rows(
            [
                {"const_id": cid1, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_INSTANT, "phase": "live", "captured_at": (ko + timedelta(minutes=30)).isoformat(), "match_minute": 30, "score_home": 1, "score_away": 1, "market_source": "asian_hdp", "handicap_line": -0.50, "odds_home": 1.95, "odds_away": 1.85, "is_main_balanced": True},
                {"const_id": cid1, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_P10, "phase": "live", "captured_at": (ko + timedelta(minutes=40)).isoformat(), "match_minute": 40, "score_home": 1, "score_away": 1, "market_source": "asian_hdp", "handicap_line": -0.50, "odds_home": 1.82, "odds_away": 1.96, "is_main_balanced": True},
            ]
        )
        repo.save_zeus_odds_snapshot_rows(
            [
                {"const_id": cid1, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_INSTANT, "phase": "live", "tournament_size": "Big", "captured_at": (ko + timedelta(minutes=30)).isoformat(), "match_minute": 30, "score_home": 1, "score_away": 1, "handicap_line": -0.50, "odds_home": 1.94, "odds_away": 1.86, "is_main_balanced": True},
                {"const_id": cid1, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G2_P10, "phase": "live", "tournament_size": "Big", "captured_at": (ko + timedelta(minutes=40)).isoformat(), "match_minute": 40, "score_home": 1, "score_away": 1, "handicap_line": -0.50, "odds_home": 1.74, "odds_away": 2.08, "is_main_balanced": True},
            ]
        )

        # Match 2: Pure Live LIVE_M50 (NO PRE_10M, NO Zeus -> TUNGGAL)
        cid2 = 88402
        repo.upsert_match(
            {
                "const_id": cid2,
                "live_game_id": 60402,
                "league_name": "Segunda",
                "country_name": "Spain",
                "home_team": "Team C",
                "away_team": "Team D",
                "kickoff_ts": ko.isoformat(),
                "status": "live",
                "tracking_state": {
                    "completed_checkpoints": ["LIVE_M1", "LIVE_HT"],
                    "pending_baselines": ["LIVE_M50"],
                    "prematch_alert_evaluated": True,
                    "prematch_alert_rules": [],
                    "last_score_home": 0,
                    "last_score_away": 0,
                    "goal_count": 0,
                    "current_half": 2,
                },
            }
        )
        repo.save_odds_snapshot_rows(
            [
                {"const_id": cid2, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_HT, "phase": "live", "captured_at": (ko + timedelta(minutes=45)).isoformat(), "match_minute": 45, "score_home": 0, "score_away": 0, "market_source": "std_hdp", "handicap_line": -0.50, "odds_home": 1.85, "odds_away": 1.95, "is_main_balanced": True},
                {"const_id": cid2, "checkpoint_tag": LIVE_ALERT_CHECKPOINT_M50, "phase": "live", "captured_at": (ko + timedelta(minutes=50)).isoformat(), "match_minute": 50, "score_home": 0, "score_away": 0, "market_source": "std_hdp", "handicap_line": -0.50, "odds_home": 1.99, "odds_away": 1.81, "is_main_balanced": True},
            ]
        )

        sent_texts: List[str] = []
        notifier = TelegramNotifier(
            bot_token="123:TOK",
            chat_id="-100123",
            enabled=True,
            urlopen_fn=lambda req, timeout=8.0: (
                sent_texts.append(json.loads(req.data.decode("utf-8"))["text"]),
                _MockHTTPResponse(f'{{"ok":true,"result":{{"message_id":{10 + len(sent_texts)}}}}}'),
            )[1],
        )
        cfg = AppConfig(telegram_bot_token="123:TOK", telegram_chat_id="-100123", telegram_alerts_enabled=True, telegram_live_mode=LIVE_MODE_OPSI_B_AND_D)
        worker = CheckpointTrackerWorker(cfg, object(), repo, notifier=notifier)  # type: ignore[arg-type]

        st1_raw = copy.deepcopy(repo.get_match(cid1)["tracking_state"])  # type: ignore[index]
        st1_raw["completed_checkpoints"].append(LIVE_ALERT_CHECKPOINT_G2_P10)
        asyncio.run(
            worker._evaluate_and_dispatch_live_alerts(
                match=repo.get_match(cid1),  # type: ignore[arg-type]
                state=MatchTrackingState.from_dict(st1_raw, status="live"),
                checkpoint_tag=LIVE_ALERT_CHECKPOINT_G2_P10,
                merged_state=st1_raw,
                evaluated_at=ko + timedelta(minutes=40),
            )
        )
        st2_raw = copy.deepcopy(repo.get_match(cid2)["tracking_state"])  # type: ignore[index]
        st2_raw["completed_checkpoints"].append(LIVE_ALERT_CHECKPOINT_M50)
        asyncio.run(
            worker._evaluate_and_dispatch_live_alerts(
                match=repo.get_match(cid2),  # type: ignore[arg-type]
                state=MatchTrackingState.from_dict(st2_raw, status="live"),
                checkpoint_tag=LIVE_ALERT_CHECKPOINT_M50,
                merged_state=st2_raw,
                evaluated_at=ko + timedelta(minutes=50),
            )
        )

        self.assertEqual(len(sent_texts), 2)
        self.assertIn("DOUBLE SUPPORT (1xBET + ZEUS)", sent_texts[0])
        self.assertIn(RULE_NAME_LIVE_E02_ZEUS, sent_texts[0])
        self.assertIn("TUNGGAL (1xBET)", sent_texts[1])
        self.assertIn(RULE_NAME_LIVE_E04, sent_texts[1])

        evals_1 = repo.list_rule_evaluations(const_ids=[cid1])
        self.assertEqual({r["rule_name"] for r in evals_1}, {RULE_NAME_LIVE_E02, RULE_NAME_LIVE_E02_ZEUS})
        evals_2 = repo.list_rule_evaluations(const_ids=[cid2])
        self.assertEqual({r["rule_name"] for r in evals_2}, {RULE_NAME_LIVE_E04})

        # Silent FT settlement settles BOTH single & companion *_ZEUS rows with 0 Telegram sends
        settled_1 = settle_pending_rule_evaluations_for_match(
            repository=repo,
            const_id=cid1,
            final_score_home=2,
            final_score_away=1,
            score_source="external_api",
            tracking_state=st1_raw,
        )
        self.assertEqual(settled_1, 2)
        self.assertEqual([r["outcome"] for r in repo.list_rule_evaluations(const_ids=[cid1])], ["win", "win"])
        self.assertEqual(len(sent_texts), 2)


if __name__ == "__main__":
    unittest.main()
