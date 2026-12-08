"""
Cross-Bookmaker (Zeus vs 1xBet) Offline Analysis Module.

Implements the QA-validated mathematical framework comparing synchronized Zeus and
1xBet handicap snapshots across two strictly separated phases (`pre_match` and
`live`), plus empirical diagnostics (paired AH Brier sharpness, overround &
price-shopping margin, volatility ratios, and 3-step lead-lag / overreaction
mean-reversion).

All metrics are strictly offline analysis outputs; any model evaluated below
`CROSS_BOOK_MIN_MATCH_POPULATION` (500) finished matches or fewer than
`CROSS_BOOK_LOW_SAMPLE_DECIDED_MIN` (30) decided bets is explicitly tagged
`CROSS_BOOK_LOW_SAMPLE_EXPLORATORY`.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import statistics
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from src.analysis.live_analysis import evaluate_live_bets_by_handicap_regime
from src.analysis.prematch_drop import (
    DECIDED_AH_WEIGHT_AND_TARGET,
    EPSILON,
    _opposite_side,
    compute_flat_stake_pnl,
    compute_novig_and_margin,
)
from src.rules.base import settle_asian_handicap_outcome
from src.rules.prematch_alert_rules import compute_picked_side_handicap


CROSS_BOOK_LOW_SAMPLE_DECIDED_MIN: int = 30
CROSS_BOOK_MIN_MATCH_POPULATION: int = 500
CROSS_BOOK_PROB_DIFF_THRESHOLDS_PP: Tuple[float, ...] = (1.0, 1.5, 2.0, 2.5)
CROSS_BOOK_MOVE_THRESHOLDS_PP: Tuple[float, ...] = (1.0, 1.5, 2.0)
CROSS_BOOK_SIGNAL_CLASS_EXPLORATORY: str = "CROSS_BOOK_LOW_SAMPLE_EXPLORATORY"
CROSS_BOOK_SIGNAL_CLASS_VALIDATED: str = "CROSS_BOOK_VALIDATED_CANDIDATE"

ODDS_DIFF_NEAR_EQUAL_TOL_PTS: float = 2.0
ODDS_DIFF_SPREAD_BINS: Tuple[str, ...] = (
    "le_m10",
    "m10_to_m5",
    "m5_to_m2",
    "near_zero",
    "p2_to_p5",
    "p5_to_p10",
    "ge_p10",
)
ODDS_DIFF_ABS_SPREAD_BINS: Tuple[str, ...] = (
    "abs_0_to_2",
    "abs_2_to_5",
    "abs_5_to_10",
    "abs_ge_10",
)
ODDS_DIFF_QUADRANT_ORDER: Tuple[str, ...] = (
    "Q1_NEG_POS",
    "Q2_POS_NEG",
    "Q3A_BOTH_POS_H_LT_A",
    "Q3B_BOTH_POS_H_GT_A",
    "Q3C_BOTH_POS_NEAR_EQ",
    "Q4_BOTH_NEG",
)
ODDS_DIFF_GRID_EDGES: Tuple[str, ...] = (
    "lt_m5",
    "m5_to_0",
    "p0_to_p5",
    "p5_to_p10",
    "p10_to_p15",
    "ge_p15",
)

_PREMATCH_CHECKPOINT_PRIORITY: Dict[str, int] = {
    "PRE_10M": 4,
    "PRE_30M": 3,
    "PRE_1H": 2,
    "PRE_5H": 1,
}


def _safe_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(parsed) or math.isinf(parsed):
        return None
    return parsed


def _pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    """Compute Pearson correlation safely, returning None when variance or length is insufficient."""
    if len(xs) != len(ys) or len(xs) < 3:
        return None
    mean_x = sum(xs) / float(len(xs))
    mean_y = sum(ys) / float(len(ys))
    num = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    var_x = sum((x - mean_x) ** 2 for x in xs)
    var_y = sum((y - mean_y) ** 2 for y in ys)
    denom = math.sqrt(var_x * var_y)
    if denom <= 1e-12:
        return None
    return round(num / denom, 4)


def _compact_regime_view(
    regime_eval: Mapping[str, Any],
    *,
    total_match_population: Optional[int] = None,
) -> Dict[str, Any]:
    """Normalize `evaluate_live_bets_by_handicap_regime` output with sample guardrails."""
    pop_low = (
        total_match_population is None
        or int(total_match_population) < CROSS_BOOK_MIN_MATCH_POPULATION
    )

    def _slice(node: Mapping[str, Any]) -> Dict[str, Any]:
        n_dec = int(node.get("n_non_push") or 0)
        low_sample = n_dec < CROSS_BOOK_LOW_SAMPLE_DECIDED_MIN
        sig_class = (
            CROSS_BOOK_SIGNAL_CLASS_EXPLORATORY
            if (pop_low or low_sample)
            else CROSS_BOOK_SIGNAL_CLASS_VALIDATED
        )
        return {
            "n_total": int(node.get("n_total") or 0),
            "n_decided": n_dec,
            "w": int(node.get("w") or 0),
            "hw": int(node.get("hw") or 0),
            "p": int(node.get("p") or 0),
            "hl": int(node.get("hl") or 0),
            "l": int(node.get("l") or 0),
            "eff_wins": float(node.get("eff_wins") or 0.0),
            "eff_wr_pct": node.get("eff_wr_pct"),
            "eff_ci95_pct": node.get("eff_ci95_pct"),
            "profit_units": float(node.get("profit_units") or 0.0),
            "roi_pct": node.get("roi_pct"),
            "avg_odds": node.get("avg_odds"),
            "brier_dec": node.get("brier_dec"),
            "low_sample_warning": low_sample,
            "signal_class": sig_class,
        }

    return {
        "all": _slice(regime_eval["all"]),
        "le_plus_050": _slice(regime_eval["le_plus_050"]),
        "ge_plus_075": _slice(regime_eval["ge_plus_075"]),
        "sub_buckets": {
            "eq_plus_075": _slice(regime_eval["sub_buckets"]["eq_plus_075"]),
            "ge_plus_100": _slice(regime_eval["sub_buckets"]["ge_plus_100"]),
        },
        "mece_invariant_ok": bool(regime_eval.get("mece_invariant_ok")),
    }


def _make_settled_crossbook_bet(
    *,
    const_id: int,
    side: str,
    line_home: float,
    odds: float,
    prob_novig: float,
    final_score_home: int,
    final_score_away: int,
    kickoff_ts: str = "",
    kickoff_date_wib: str = "",
    league_name: str = "Unknown",
    checkpoint_tag: str = "",
    tournament_size: Optional[str] = None,
) -> Dict[str, Any]:
    lh = round(float(line_home), 2)
    outcome = settle_asian_handicap_outcome(side, lh, final_score_home, final_score_away)
    pnl = compute_flat_stake_pnl(outcome, float(odds))
    return {
        "const_id": int(const_id),
        "kickoff_ts": kickoff_ts,
        "kickoff_date_wib": kickoff_date_wib,
        "league_name": league_name,
        "checkpoint": checkpoint_tag,
        "tournament_size": tournament_size,
        "side": side,
        "line": lh,
        "picked_line": compute_picked_side_handicap(lh, side),
        "odds": float(odds),
        "prob_novig": float(prob_novig),
        "outcome": outcome,
        "pnl": float(pnl),
    }


def _dedupe_first_per_match(bets: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    seen: set[int] = set()
    out: List[Dict[str, Any]] = []
    ordered = sorted(
        bets,
        key=lambda x: (
            str(x.get("kickoff_ts") or ""),
            int(x["const_id"]),
            str(x.get("checkpoint") or ""),
        ),
    )
    for bet in ordered:
        cid = int(bet["const_id"])
        if cid not in seen:
            seen.add(cid)
            out.append(dict(bet))
    return out


def _dedupe_latest_prematch_per_match(bets: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    chosen: Dict[int, Mapping[str, Any]] = {}
    for bet in bets:
        cid = int(bet["const_id"])
        prev = chosen.get(cid)
        cur_prio = _PREMATCH_CHECKPOINT_PRIORITY.get(str(bet.get("checkpoint") or ""), 0)
        prev_prio = _PREMATCH_CHECKPOINT_PRIORITY.get(str(prev.get("checkpoint") or ""), 0) if prev else -1
        if prev is None or cur_prio > prev_prio:
            chosen[cid] = bet
    return [
        dict(v)
        for v in sorted(chosen.values(), key=lambda x: (str(x.get("kickoff_ts") or ""), int(x["const_id"])))
    ]


def adapt_zeus_snapshots_for_analysis(
    zeus_rows: Sequence[Mapping[str, Any]],
    *,
    require_score_synced: bool = True,
    ox_stats_by_cp: Optional[Mapping[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Normalize raw `zeus_odds_snapshots` records into canonical `odds_snapshots`-compatible
    dictionaries usable by Pre-Match and Live analysis pipelines.

    Filters out invalid odds (`<= 1.0`), missing full-match handicap lines, and unsynced
    score rows (`score_synced is False`) when `require_score_synced=True`. Guarantees
    exactly one `is_main_balanced=True` row per checkpoint tag.
    """
    adapted: List[Dict[str, Any]] = []
    for row in zeus_rows:
        if require_score_synced and row.get("score_synced") is False:
            continue
        oh = _safe_float(row.get("odds_home"))
        oa = _safe_float(row.get("odds_away"))
        raw_line = row.get(
            "handicap_line_full",
            row.get("handicap_line", row.get("handicap_line_remaining")),
        )
        hf = _safe_float(raw_line)
        if oh is None or oa is None or hf is None or oh <= 1.0 or oa <= 1.0:
            continue
        novig = compute_novig_and_margin(oh, oa)
        if novig is None:
            continue
        ph_calc, _, mg_calc = novig
        hf_round = round(hf, 2)
        cp_tag = str(row.get("checkpoint_tag") or "")
        ph_val = _safe_float(row.get("prob_home_novig"))
        mg_val = _safe_float(row.get("margin_pct"))
        ph_final = ph_val if (ph_val is not None and 0.0 < ph_val < 1.0) else ph_calc
        mg_final = mg_val if mg_val is not None else mg_calc

        bal_lbl = row.get("market_balance_label") or (
            "balanced" if (abs(oh - oa) <= 0.25 + EPSILON and mg_final <= 7.0 + EPSILON) else "skewed"
        )
        score_h = row.get("zeus_score_home", row.get("score_home"))
        score_a = row.get("zeus_score_away", row.get("score_away"))
        minute_val = row.get("zeus_match_minute", row.get("match_minute"))

        adapted.append(
            {
                "id": int(row["id"]) if row.get("id") is not None else None,
                "const_id": int(row["const_id"]) if row.get("const_id") is not None else 0,
                "venue": "zeus",
                "captured_at": row.get("captured_at"),
                "checkpoint_tag": cp_tag,
                "phase": str(row.get("phase") or "unknown"),
                "handicap_line": hf_round,
                "handicap_line_full": hf_round,
                "market_source": "zeus_hdp",
                "odds_home": round(oh, 4),
                "odds_away": round(oa, 4),
                "odds_diff": round(abs(oh - oa), 4),
                "margin_pct": round(mg_final, 2),
                "prob_home_novig": round(ph_final, 4),
                "is_main_balanced": bool(row.get("is_main_balanced")),
                "market_balance_label": str(bal_lbl),
                "score_home": int(score_h) if score_h is not None else 0,
                "score_away": int(score_a) if score_a is not None else 0,
                "match_minute": int(minute_val) if minute_val is not None else None,
                "score_synced": row.get("score_synced", True),
                "live_stats": ox_stats_by_cp.get(cp_tag) if ox_stats_by_cp else row.get("live_stats"),
                "odds_home_indo": _safe_float(row.get("odds_home_indo")),
                "odds_away_indo": _safe_float(row.get("odds_away_indo")),
                "capture_delta_ms": row.get("capture_delta_ms"),
                "match_similarity": row.get("match_similarity"),
                "tournament_size": row.get("tournament_size"),
                "zeus_event_id": row.get("zeus_event_id"),
            }
        )

    # Deduplicate (checkpoint_tag, handicap_line) preferring is_main_balanced=True
    dedup_by_cp_line: Dict[Tuple[str, float], Dict[str, Any]] = {}
    for item in adapted:
        key = (item["checkpoint_tag"], float(item["handicap_line"]))
        prev = dedup_by_cp_line.get(key)
        if prev is None or (item["is_main_balanced"] and not prev["is_main_balanced"]):
            dedup_by_cp_line[key] = item

    # Guarantee exactly one `is_main_balanced=True` per checkpoint tag
    by_cp: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for item in dedup_by_cp_line.values():
        by_cp[item["checkpoint_tag"]].append(item)

    final_rows: List[Dict[str, Any]] = []
    for cp in sorted(by_cp):
        rows = sorted(by_cp[cp], key=lambda r: float(r["handicap_line"]))
        if sum(1 for r in rows if r["is_main_balanced"]) != 1:
            best = min(rows, key=lambda r: (float(r["odds_diff"]), abs(float(r["handicap_line"]))))
            for r in rows:
                r["is_main_balanced"] = r is best
        final_rows.extend(rows)
    return final_rows


def _normalize_ox_rows(ox_rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    normalized: List[Dict[str, Any]] = []
    for row in ox_rows:
        oh = _safe_float(row.get("odds_home"))
        oa = _safe_float(row.get("odds_away"))
        hl = _safe_float(row.get("handicap_line"))
        if oh is None or oa is None or hl is None or oh <= 1.0 or oa <= 1.0:
            continue
        novig = compute_novig_and_margin(oh, oa)
        if novig is None:
            continue
        ph_calc, _, mg_calc = novig
        ph_val = _safe_float(row.get("prob_home_novig"))
        mg_val = _safe_float(row.get("margin_pct"))
        ph_final = ph_val if (ph_val is not None and 0.0 < ph_val < 1.0) else ph_calc
        mg_final = mg_val if mg_val is not None else mg_calc
        normalized.append(
            {
                **dict(row),
                "handicap_line": round(hl, 2),
                "odds_home": round(oh, 4),
                "odds_away": round(oa, 4),
                "odds_diff": round(abs(oh - oa), 4),
                "prob_home_novig": round(ph_final, 4),
                "margin_pct": round(mg_final, 2),
                "is_main_balanced": bool(row.get("is_main_balanced")),
            }
        )
    if normalized and sum(1 for r in normalized if r["is_main_balanced"]) != 1:
        best = min(normalized, key=lambda r: (float(r["odds_diff"]), abs(float(r["handicap_line"]))))
        for r in normalized:
            r["is_main_balanced"] = r is best
    return normalized


def build_crossbook_checkpoint_pair(
    *,
    const_id: int,
    checkpoint_tag: str,
    phase: str,
    zeus_rows: Sequence[Mapping[str, Any]],
    ox_rows: Sequence[Mapping[str, Any]],
    final_score_home: Optional[int] = None,
    final_score_away: Optional[int] = None,
    metadata: Optional[Mapping[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """
    Build a synchronized Zeus vs 1xBet cross-bookmaker checkpoint pair record.

    Aligns both bookmakers' main balanced lines (computing `voor_diff_main` and
    `margin_diff_main_pct`) and all overlapping same-line handicap markets (computing
    `prob_home_novig_diff`, `best_odds_*`, and `best_of_two_margin_pct`).
    """
    z_clean = [
        r for r in adapt_zeus_snapshots_for_analysis(zeus_rows, require_score_synced=True)
        if not checkpoint_tag or str(r["checkpoint_tag"]) == checkpoint_tag
    ]
    ox_clean = _normalize_ox_rows(
        [r for r in ox_rows if not checkpoint_tag or not r.get("checkpoint_tag") or str(r["checkpoint_tag"]) == checkpoint_tag]
    )
    if not z_clean or not ox_clean:
        return None

    z_main = next((r for r in z_clean if r["is_main_balanced"]), z_clean[0])
    ox_main = next((r for r in ox_clean if r["is_main_balanced"]), ox_clean[0])

    z_line = float(z_main["handicap_line"])
    ox_line = float(ox_main["handicap_line"])
    ox_by_line = {float(r["handicap_line"]): r for r in ox_clean}

    same_line_pairs: List[Dict[str, Any]] = []
    for zr in z_clean:
        hl = float(zr["handicap_line"])
        oxr = ox_by_line.get(hl)
        if oxr is None:
            continue
        zoh, zoa = float(zr["odds_home"]), float(zr["odds_away"])
        xoh, xoa = float(oxr["odds_home"]), float(oxr["odds_away"])
        best_h = max(zoh, xoh)
        best_a = max(zoa, xoa)
        best_nv = compute_novig_and_margin(best_h, best_a)
        best_mg = round(best_nv[2], 2) if best_nv else 0.0
        z_p = float(zr["prob_home_novig"])
        x_p = float(oxr["prob_home_novig"])
        z_m = float(zr["margin_pct"])
        x_m = float(oxr["margin_pct"])
        same_line_pairs.append(
            {
                "handicap_line": hl,
                "odds_home_zeus": round(zoh, 4),
                "odds_away_zeus": round(zoa, 4),
                "odds_home_1x": round(xoh, 4),
                "odds_away_1x": round(xoa, 4),
                "odds_home_indo": zr.get("odds_home_indo"),
                "odds_away_indo": zr.get("odds_away_indo"),
                "prob_home_novig_zeus": round(z_p, 4),
                "prob_home_novig_1x": round(x_p, 4),
                "prob_home_novig_diff": round(z_p - x_p, 4),
                "odds_home_diff": round(zoh - xoh, 4),
                "odds_away_diff": round(zoa - xoa, 4),
                "margin_zeus": round(z_m, 2),
                "margin_1x": round(x_m, 2),
                "margin_diff_pct": round(z_m - x_m, 2),
                "best_odds_home": round(best_h, 4),
                "best_odds_away": round(best_a, 4),
                "best_of_two_margin_pct": best_mg,
                "is_zeus_main": bool(zr["is_main_balanced"]),
                "is_1x_main": bool(oxr["is_main_balanced"]),
            }
        )

    meta = dict(metadata or {})
    return {
        "const_id": int(const_id),
        "checkpoint_tag": checkpoint_tag,
        "phase": phase,
        "captured_at_zeus": z_main.get("captured_at"),
        "captured_at_1x": ox_main.get("captured_at"),
        "capture_delta_ms": z_main.get("capture_delta_ms"),
        "match_similarity": z_main.get("match_similarity"),
        "tournament_size": meta.get("tournament_size", z_main.get("tournament_size")),
        "league_name": meta.get("league_name", "Unknown"),
        "home_team": meta.get("home_team"),
        "away_team": meta.get("away_team"),
        "kickoff_ts": meta.get("kickoff_ts", ""),
        "kickoff_date_wib": meta.get("kickoff_date_wib", ""),
        "day_type": meta.get("day_type"),
        "score_home": int(z_main["score_home"]),
        "score_away": int(z_main["score_away"]),
        "match_minute": z_main.get("match_minute"),
        "final_score_home": final_score_home,
        "final_score_away": final_score_away,
        "zeus_main": {
            "handicap_line": z_line,
            "odds_home": z_main["odds_home"],
            "odds_away": z_main["odds_away"],
            "odds_home_indo": z_main.get("odds_home_indo"),
            "odds_away_indo": z_main.get("odds_away_indo"),
            "prob_home_novig": z_main["prob_home_novig"],
            "margin_pct": z_main["margin_pct"],
            "market_balance_label": z_main["market_balance_label"],
        },
        "ox_main": {
            "handicap_line": ox_line,
            "odds_home": ox_main["odds_home"],
            "odds_away": ox_main["odds_away"],
            "prob_home_novig": ox_main["prob_home_novig"],
            "margin_pct": ox_main["margin_pct"],
            "market_balance_label": str(ox_main.get("market_balance_label") or ""),
        },
        "voor_diff_main": round(z_line - ox_line, 2),
        "margin_diff_main_pct": round(float(z_main["margin_pct"]) - float(ox_main["margin_pct"]), 2),
        "same_line_pairs": same_line_pairs,
    }


def build_crossbook_movement_segment(
    pair_t0: Mapping[str, Any],
    pair_t1: Mapping[str, Any],
    *,
    segment_key: str,
) -> Optional[Dict[str, Any]]:
    """
    Build a paired movement segment (`t0 -> t1`) on an overlapping constant handicap
    line across both bookmakers, detecting main-line shifts and score-unchanged state.
    """
    map0 = {round(float(r["handicap_line"]), 2): r for r in pair_t0.get("same_line_pairs", [])}
    map1 = {round(float(r["handicap_line"]), 2): r for r in pair_t1.get("same_line_pairs", [])}
    common = set(map0.keys()) & set(map1.keys())
    if not common:
        return None

    ox1_line = float(pair_t1["ox_main"]["handicap_line"])
    z1_line = float(pair_t1["zeus_main"]["handicap_line"])
    if ox1_line in common:
        ref_line = ox1_line
    elif z1_line in common:
        ref_line = z1_line
    else:
        ref_line = min(common, key=lambda x: abs(x - ox1_line))

    r0, r1 = map0[ref_line], map1[ref_line]
    dp_z = round((float(r1["prob_home_novig_zeus"]) - float(r0["prob_home_novig_zeus"])) * 100.0, 2)
    dp_x = round((float(r1["prob_home_novig_1x"]) - float(r0["prob_home_novig_1x"])) * 100.0, 2)
    z_shift = round(z1_line - float(pair_t0["zeus_main"]["handicap_line"]), 2)
    ox_shift = round(ox1_line - float(pair_t0["ox_main"]["handicap_line"]), 2)
    score_unchanged = (pair_t0.get("score_home") == pair_t1.get("score_home")) and (
        pair_t0.get("score_away") == pair_t1.get("score_away")
    )

    return {
        "const_id": int(pair_t0["const_id"]),
        "segment_key": segment_key,
        "from_tag": pair_t0["checkpoint_tag"],
        "to_tag": pair_t1["checkpoint_tag"],
        "phase_to": pair_t1["phase"],
        "kickoff_ts": pair_t0.get("kickoff_ts", ""),
        "kickoff_date_wib": pair_t0.get("kickoff_date_wib", ""),
        "day_type": pair_t0.get("day_type"),
        "league_name": pair_t0.get("league_name", "Unknown"),
        "tournament_size": pair_t1.get("tournament_size"),
        "final_score_home": pair_t0.get("final_score_home"),
        "final_score_away": pair_t0.get("final_score_away"),
        "score_home_t0": pair_t0.get("score_home"),
        "score_away_t0": pair_t0.get("score_away"),
        "score_home_t1": pair_t1.get("score_home"),
        "score_away_t1": pair_t1.get("score_away"),
        "score_unchanged": score_unchanged,
        "ref_handicap_line": ref_line,
        "ox_main_line_t1": ox1_line,
        "zeus_main_line_t1": z1_line,
        "ox_main_shift": ox_shift,
        "zeus_main_shift": z_shift,
        "delta_prob_zeus_pp": dp_z,
        "delta_prob_1x_pp": dp_x,
        "delta_prob_diff_pp": round(dp_z - dp_x, 2),
        "abs_delta_prob_zeus_pp": round(abs(dp_z), 2),
        "abs_delta_prob_1x_pp": round(abs(dp_x), 2),
        "delta_odds_home_zeus": round(float(r0["odds_home_zeus"]) - float(r1["odds_home_zeus"]), 4),
        "delta_odds_away_zeus": round(float(r0["odds_away_zeus"]) - float(r1["odds_away_zeus"]), 4),
        "delta_odds_home_1x": round(float(r0["odds_home_1x"]) - float(r1["odds_home_1x"]), 4),
        "delta_odds_away_1x": round(float(r0["odds_away_1x"]) - float(r1["odds_away_1x"]), 4),
        "odds_home_zeus_t1": float(r1["odds_home_zeus"]),
        "odds_away_zeus_t1": float(r1["odds_away_zeus"]),
        "odds_home_1x_t1": float(r1["odds_home_1x"]),
        "odds_away_1x_t1": float(r1["odds_away_1x"]),
        "prob_home_novig_zeus_t1": float(r1["prob_home_novig_zeus"]),
        "prob_home_novig_1x_t1": float(r1["prob_home_novig_1x"]),
    }


def _select_same_line_row_for_brier(pair: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    rows = pair.get("same_line_pairs") or []
    if not rows:
        return None
    main_1x = next((r for r in rows if r.get("is_1x_main")), None)
    if main_1x is not None:
        return main_1x
    return next((r for r in rows if r.get("is_zeus_main")), rows[0])


def compare_bookmaker_sharpness_brier(pairs: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """
    Compare Zeus vs 1xBet calibration sharpness using paired Asian-Handicap weighted
    Brier scores on exact same-line markets, plus overround and price-shopping hold metrics.
    """
    def _brier_subset(sub: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        wt_sum = b_z = b_x = 0.0
        n_decided_pairs = 0
        for pair in sub:
            fh, fa = pair.get("final_score_home"), pair.get("final_score_away")
            if fh is None or fa is None:
                continue
            sl = _select_same_line_row_for_brier(pair)
            if sl is None:
                continue
            outc = settle_asian_handicap_outcome("home", float(sl["handicap_line"]), int(fh), int(fa))
            wt, tgt = DECIDED_AH_WEIGHT_AND_TARGET[outc]
            if wt <= 0.0:
                continue
            n_decided_pairs += 1
            wt_sum += wt
            b_z += wt * ((float(sl["prob_home_novig_zeus"]) - tgt) ** 2)
            b_x += wt * ((float(sl["prob_home_novig_1x"]) - tgt) ** 2)

        bz_val = round(b_z / wt_sum, 5) if wt_sum > 0.0 else None
        bx_val = round(b_x / wt_sum, 5) if wt_sum > 0.0 else None
        sharper: Optional[str] = None
        diff: Optional[float] = None
        if bz_val is not None and bx_val is not None:
            diff = round(bz_val - bx_val, 5)
            sharper = "ZEUS" if bz_val < bx_val else ("1XBET" if bx_val < bz_val else "TIE")
        return {
            "n_decided_pairs": n_decided_pairs,
            "brier_zeus": bz_val,
            "brier_1xbet": bx_val,
            "brier_diff_zeus_minus_1x": diff,
            "sharper_book": sharper,
        }

    diff_line_pairs = [p for p in pairs if abs(float(p["voor_diff_main"])) > EPSILON]
    diff_prob_ge15 = [
        p
        for p in pairs
        if any(abs(float(r["prob_home_novig_diff"])) * 100.0 >= 1.5 - EPSILON for r in p.get("same_line_pairs", []))
    ]

    mg_z = [float(p["zeus_main"]["margin_pct"]) for p in pairs]
    mg_x = [float(p["ox_main"]["margin_pct"]) for p in pairs]
    same_rows = [r for p in pairs for r in p.get("same_line_pairs", [])]
    best_mg = [float(r["best_of_two_margin_pct"]) for r in same_rows]
    same_z_mg = [float(r["margin_zeus"]) for r in same_rows]
    same_x_mg = [float(r["margin_1x"]) for r in same_rows]
    z_better_h = sum(1 for r in same_rows if float(r["odds_home_zeus"]) > float(r["odds_home_1x"]) + 1e-6)
    z_better_a = sum(1 for r in same_rows if float(r["odds_away_zeus"]) > float(r["odds_away_1x"]) + 1e-6)

    return {
        "brier_sharpness": {
            "all_same_line_pairs": _brier_subset(pairs),
            "when_voor_diff_nonzero": _brier_subset(diff_line_pairs),
            "when_abs_prob_diff_ge_15pp": _brier_subset(diff_prob_ge15),
        },
        "margin_and_price_shopping": {
            "n_main_pairs": len(pairs),
            "mean_margin_zeus_main_pct": round(statistics.mean(mg_z), 2) if mg_z else None,
            "mean_margin_1x_main_pct": round(statistics.mean(mg_x), 2) if mg_x else None,
            "n_same_line_rows": len(same_rows),
            "mean_margin_same_line_zeus_pct": round(statistics.mean(same_z_mg), 2) if same_z_mg else None,
            "mean_margin_same_line_1x_pct": round(statistics.mean(same_x_mg), 2) if same_x_mg else None,
            "mean_best_of_two_margin_pct": round(statistics.mean(best_mg), 2) if best_mg else None,
            "negative_hold_arb_count": sum(1 for x in best_mg if x < -EPSILON),
            "pct_zeus_better_home_odds": round(z_better_h / len(same_rows) * 100.0, 1) if same_rows else None,
            "pct_zeus_better_away_odds": round(z_better_a / len(same_rows) * 100.0, 1) if same_rows else None,
        },
    }


def _compute_volatility_summary(clean_segments: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    abs_dp_z = [float(s["abs_delta_prob_zeus_pp"]) for s in clean_segments]
    abs_dp_x = [float(s["abs_delta_prob_1x_pp"]) for s in clean_segments]
    dp_z = [float(s["delta_prob_zeus_pp"]) for s in clean_segments]
    dp_x = [float(s["delta_prob_1x_pp"]) for s in clean_segments]
    z_more_vol = sum(
        1 for s in clean_segments if float(s["abs_delta_prob_zeus_pp"]) > float(s["abs_delta_prob_1x_pp"]) + 1e-6
    )

    by_segment: Dict[str, Any] = {}
    for seg_key in sorted({str(s["segment_key"]) for s in clean_segments}):
        sub = [s for s in clean_segments if str(s["segment_key"]) == seg_key]
        mean_z = statistics.mean(float(s["abs_delta_prob_zeus_pp"]) for s in sub)
        mean_x = statistics.mean(float(s["abs_delta_prob_1x_pp"]) for s in sub)
        z_larger = sum(
            1 for s in sub if float(s["abs_delta_prob_zeus_pp"]) > float(s["abs_delta_prob_1x_pp"]) + 1e-6
        )
        by_segment[seg_key] = {
            "n_segments": len(sub),
            "mean_abs_dp_zeus_pp": round(mean_z, 3),
            "mean_abs_dp_1x_pp": round(mean_x, 3),
            "volatility_ratio_z_over_1x": round(mean_z / mean_x, 3) if mean_x > 1e-9 else None,
            "pct_zeus_larger_move": round(z_larger / len(sub) * 100.0, 1),
        }

    mean_abs_x = statistics.mean(abs_dp_x) if abs_dp_x else None
    mean_abs_z = statistics.mean(abs_dp_z) if abs_dp_z else None
    return {
        "n_segments_clean": len(clean_segments),
        "mean_abs_dp_zeus_pp": round(mean_abs_z, 3) if mean_abs_z is not None else None,
        "mean_abs_dp_1x_pp": round(mean_abs_x, 3) if mean_abs_x is not None else None,
        "std_dp_zeus_pp": round(statistics.stdev(dp_z), 3) if len(dp_z) >= 2 else None,
        "std_dp_1x_pp": round(statistics.stdev(dp_x), 3) if len(dp_x) >= 2 else None,
        "volatility_ratio_mean_z_over_1x": (
            round(mean_abs_z / mean_abs_x, 3)
            if (mean_abs_z is not None and mean_abs_x is not None and mean_abs_x > 1e-9)
            else None
        ),
        "pct_segments_zeus_more_volatile": (
            round(z_more_vol / len(clean_segments) * 100.0, 1) if clean_segments else None
        ),
        "by_segment": by_segment,
    }


def compute_lead_lag_and_reversion_metrics(chains: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """
    Measure 3-step (`t0 -> t1 -> t2`) cross-bookmaker lead-lag correlation, catch-up
    conditional frequencies (`>= 1.0pp`), and overreaction mean-reversion (`>= 1.5pp`).
    """
    def _eval_group(sub: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        if not sub:
            return {"n_chains": 0}
        dp_z1 = [float(c["dp_zeus_1_pp"]) for c in sub]
        dp_x1 = [float(c["dp_ox_1_pp"]) for c in sub]
        dp_z2 = [float(c["dp_zeus_2_pp"]) for c in sub]
        dp_x2 = [float(c["dp_ox_2_pp"]) for c in sub]

        z_big1 = [c for c in sub if abs(float(c["dp_zeus_1_pp"])) >= 1.0 - EPSILON]
        x_catchup = sum(1 for c in z_big1 if float(c["dp_zeus_1_pp"]) * float(c["dp_ox_2_pp"]) > 0.0)
        x_opp = sum(1 for c in z_big1 if float(c["dp_zeus_1_pp"]) * float(c["dp_ox_2_pp"]) < 0.0)

        x_big1 = [c for c in sub if abs(float(c["dp_ox_1_pp"])) >= 1.0 - EPSILON]
        z_catchup = sum(1 for c in x_big1 if float(c["dp_ox_1_pp"]) * float(c["dp_zeus_2_pp"]) > 0.0)

        z_over15 = [c for c in sub if abs(float(c["dp_zeus_1_pp"])) >= 1.5 - EPSILON]
        z_revert = sum(1 for c in z_over15 if float(c["dp_zeus_1_pp"]) * float(c["dp_zeus_2_pp"]) < 0.0)
        z_cont = sum(1 for c in z_over15 if float(c["dp_zeus_1_pp"]) * float(c["dp_zeus_2_pp"]) > 0.0)

        x_over15 = [c for c in sub if abs(float(c["dp_ox_1_pp"])) >= 1.5 - EPSILON]
        x_revert = sum(1 for c in x_over15 if float(c["dp_ox_1_pp"]) * float(c["dp_ox_2_pp"]) < 0.0)

        return {
            "n_chains": len(sub),
            "corr_zeus1_to_1x2": _pearson_corr(dp_z1, dp_x2),
            "corr_1x1_to_zeus2": _pearson_corr(dp_x1, dp_z2),
            "corr_zeus1_to_zeus2_autocorr": _pearson_corr(dp_z1, dp_z2),
            "corr_1x1_to_1x2_autocorr": _pearson_corr(dp_x1, dp_x2),
            "zeus_move_ge1pp_1x_catchup": {
                "n": len(z_big1),
                "catchup_same_dir": x_catchup,
                "opposite_dir": x_opp,
                "catchup_pct": round(x_catchup / len(z_big1) * 100.0, 1) if z_big1 else None,
            },
            "ox_move_ge1pp_zeus_catchup": {
                "n": len(x_big1),
                "catchup_same_dir": z_catchup,
                "catchup_pct": round(z_catchup / len(x_big1) * 100.0, 1) if x_big1 else None,
            },
            "overreaction_reversion_ge15pp": {
                "zeus_n": len(z_over15),
                "zeus_reverted_cnt": z_revert,
                "zeus_continued_cnt": z_cont,
                "zeus_reversion_pct": round(z_revert / len(z_over15) * 100.0, 1) if z_over15 else None,
                "ox_n": len(x_over15),
                "ox_reverted_cnt": x_revert,
                "ox_reversion_pct": round(x_revert / len(x_over15) * 100.0, 1) if x_over15 else None,
            },
        }

    pm_chains = [c for c in chains if c.get("chain_key") == "chain_pm_1h_30m_10m"]
    live_chains = [
        c for c in chains if c.get("chain_key") != "chain_pm_1h_30m_10m" and c.get("score_unchanged")
    ]
    by_key = {
        ck: _eval_group([c for c in chains if c.get("chain_key") == ck])
        for ck in sorted({str(c.get("chain_key")) for c in chains if c.get("chain_key")})
    }
    return {
        "prematch_1h_30m_10m": _eval_group(pm_chains),
        "live_score_unchanged_pooled": _eval_group(live_chains),
        "by_chain_key": by_key,
    }


def evaluate_crossbook_signal_both_venues(
    bets_1xbet: Sequence[Mapping[str, Any]],
    bets_zeus: Sequence[Mapping[str, Any]],
    *,
    dedupe_mode: str = "first",
    total_match_population: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Evaluate identical cross-bookmaker picks across both execution venues (`exec_1xbet`
    and `exec_zeus`) in both pooled checkpoints and 1-bet-per-match deduplicated views,
    preserving MECE handicap regimes (`<= +0.50` vs `>= +0.75`).
    """
    dedupe_fn = (
        _dedupe_latest_prematch_per_match
        if dedupe_mode == "latest_prematch"
        else _dedupe_first_per_match
    )
    pop = total_match_population
    if pop is None:
        pop = len({int(b["const_id"]) for b in bets_1xbet})

    return {
        "pooled_checkpoints": {
            "exec_1xbet": _compact_regime_view(
                evaluate_live_bets_by_handicap_regime(bets_1xbet),
                total_match_population=pop,
            ),
            "exec_zeus": _compact_regime_view(
                evaluate_live_bets_by_handicap_regime(bets_zeus),
                total_match_population=pop,
            ),
        },
        "deduped_1_per_match": {
            "exec_1xbet": _compact_regime_view(
                evaluate_live_bets_by_handicap_regime(dedupe_fn(bets_1xbet)),
                total_match_population=pop,
            ),
            "exec_zeus": _compact_regime_view(
                evaluate_live_bets_by_handicap_regime(dedupe_fn(bets_zeus)),
                total_match_population=pop,
            ),
        },
    }


def _evaluate_phase_crossbook_analysis(
    pairs: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    *,
    phase_label: str,
    static_dedupe_mode: str,
    total_match_population: Optional[int] = None,
) -> Dict[str, Any]:
    unique_matches = {int(p["const_id"]) for p in pairs}
    pop = total_match_population if total_match_population is not None else len(unique_matches)

    def _pair_bets(
        direction_fn: Callable[[Mapping[str, Any]], Optional[str]],
        *,
        use_same_line_row: bool,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        bets_ox: List[Dict[str, Any]] = []
        bets_z: List[Dict[str, Any]] = []
        for p in pairs:
            fh, fa = p.get("final_score_home"), p.get("final_score_away")
            if fh is None or fa is None:
                continue
            side = direction_fn(p)
            if side not in ("home", "away"):
                continue
            if use_same_line_row:
                cand_rows = p.get("same_line_pairs") or []
                if not cand_rows:
                    continue
                sl = max(cand_rows, key=lambda r: abs(float(r["prob_home_novig_diff"])))
                lh_x = lh_z = float(sl["handicap_line"])
                ox_o, z_o = float(sl[f"odds_{side}_1x"]), float(sl[f"odds_{side}_zeus"])
                ph_x, ph_z = float(sl["prob_home_novig_1x"]), float(sl["prob_home_novig_zeus"])
            else:
                lh_x = float(p["ox_main"]["handicap_line"])
                lh_z = float(p["zeus_main"]["handicap_line"])
                ox_o = float(p["ox_main"][f"odds_{side}"])
                z_o = float(p["zeus_main"][f"odds_{side}"])
                ph_x = float(p["ox_main"]["prob_home_novig"])
                ph_z = float(p["zeus_main"]["prob_home_novig"])

            common_kw = {
                "const_id": int(p["const_id"]),
                "side": side,
                "final_score_home": int(fh),
                "final_score_away": int(fa),
                "kickoff_ts": str(p.get("kickoff_ts") or ""),
                "kickoff_date_wib": str(p.get("kickoff_date_wib") or ""),
                "league_name": str(p.get("league_name") or "Unknown"),
                "checkpoint_tag": str(p.get("checkpoint_tag") or ""),
                "tournament_size": p.get("tournament_size"),
            }
            bets_ox.append(
                _make_settled_crossbook_bet(
                    line_home=lh_x,
                    odds=ox_o,
                    prob_novig=ph_x if side == "home" else 1.0 - ph_x,
                    **common_kw,
                )
            )
            bets_z.append(
                _make_settled_crossbook_bet(
                    line_home=lh_z,
                    odds=z_o,
                    prob_novig=ph_z if side == "home" else 1.0 - ph_z,
                    **common_kw,
                )
            )
        return bets_ox, bets_z

    models: Dict[str, Any] = {}

    # 1. Line Disagreement (`|voor_diff_main| >= 0.25`)
    def _line_dir(p: Mapping[str, Any], *, follow: bool) -> Optional[str]:
        vd = float(p["voor_diff_main"])
        if abs(vd) <= EPSILON:
            return None
        z_fav = "home" if vd < -EPSILON else "away"
        return z_fav if follow else _opposite_side(z_fav)

    models["CB_LINE_FOLLOW_ZEUS"] = evaluate_crossbook_signal_both_venues(
        *_pair_bets(lambda p: _line_dir(p, follow=True), use_same_line_row=False),
        dedupe_mode=static_dedupe_mode,
        total_match_population=pop,
    )
    models["CB_LINE_FADE_ZEUS"] = evaluate_crossbook_signal_both_venues(
        *_pair_bets(lambda p: _line_dir(p, follow=False), use_same_line_row=False),
        dedupe_mode=static_dedupe_mode,
        total_match_population=pop,
    )

    # 2. Same-Line Prob Divergence (`|prob_home_novig_diff| >= threshold`)
    for th in CROSS_BOOK_PROB_DIFF_THRESHOLDS_PP:
        tag = str(th).replace(".", "")

        def _make_prob_fn(threshold_pp: float, follow: bool, only_same_main: bool = False) -> Callable[[Mapping[str, Any]], Optional[str]]:
            def _pred(p: Mapping[str, Any]) -> Optional[str]:
                if only_same_main and abs(float(p["voor_diff_main"])) > EPSILON:
                    return None
                cand_rows = p.get("same_line_pairs") or []
                if not cand_rows:
                    return None
                sl = max(cand_rows, key=lambda r: abs(float(r["prob_home_novig_diff"])))
                dp_pp = float(sl["prob_home_novig_diff"]) * 100.0
                if abs(dp_pp) < threshold_pp - EPSILON:
                    return None
                z_side = "home" if dp_pp > 0.0 else "away"
                return z_side if follow else _opposite_side(z_side)
            return _pred

        models[f"CB_PROB_FOLLOW_ZEUS_GE{tag}PP"] = evaluate_crossbook_signal_both_venues(
            *_pair_bets(_make_prob_fn(th, True), use_same_line_row=True),
            dedupe_mode=static_dedupe_mode,
            total_match_population=pop,
        )
        models[f"CB_PROB_FADE_ZEUS_GE{tag}PP"] = evaluate_crossbook_signal_both_venues(
            *_pair_bets(_make_prob_fn(th, False), use_same_line_row=True),
            dedupe_mode=static_dedupe_mode,
            total_match_population=pop,
        )
        if th in (1.5, 2.0):
            models[f"CB_PROB_FOLLOW_ZEUS_SAMELINE_GE{tag}PP"] = evaluate_crossbook_signal_both_venues(
                *_pair_bets(_make_prob_fn(th, True, only_same_main=True), use_same_line_row=True),
                dedupe_mode=static_dedupe_mode,
                total_match_population=pop,
            )
            models[f"CB_PROB_FADE_ZEUS_SAMELINE_GE{tag}PP"] = evaluate_crossbook_signal_both_venues(
                *_pair_bets(_make_prob_fn(th, False, only_same_main=True), use_same_line_row=True),
                dedupe_mode=static_dedupe_mode,
                total_match_population=pop,
            )

    # 3. Dynamic Movement Models (`segments_prematch` vs `score_unchanged` `segments_live`)
    clean_segs = [s for s in segments if (phase_label == "pre_match" or s.get("score_unchanged"))]

    def _seg_bets(
        seg_subset: Sequence[Mapping[str, Any]],
        side_fn: Callable[[Mapping[str, Any]], Optional[str]],
    ) -> Dict[str, Any]:
        b_ox: List[Dict[str, Any]] = []
        b_z: List[Dict[str, Any]] = []
        for s in seg_subset:
            fh, fa = s.get("final_score_home"), s.get("final_score_away")
            if fh is None or fa is None:
                continue
            side = side_fn(s)
            if side not in ("home", "away"):
                continue
            lh = float(s["ref_handicap_line"])
            ph_x = float(s["prob_home_novig_1x_t1"])
            ph_z = float(s["prob_home_novig_zeus_t1"])
            common_kw = {
                "const_id": int(s["const_id"]),
                "side": side,
                "line_home": lh,
                "final_score_home": int(fh),
                "final_score_away": int(fa),
                "kickoff_ts": str(s.get("kickoff_ts") or ""),
                "kickoff_date_wib": str(s.get("kickoff_date_wib") or ""),
                "league_name": str(s.get("league_name") or "Unknown"),
                "checkpoint_tag": str(s.get("segment_key") or ""),
                "tournament_size": s.get("tournament_size"),
            }
            b_ox.append(
                _make_settled_crossbook_bet(
                    odds=float(s[f"odds_{side}_1x_t1"]),
                    prob_novig=ph_x if side == "home" else 1.0 - ph_x,
                    **common_kw,
                )
            )
            b_z.append(
                _make_settled_crossbook_bet(
                    odds=float(s[f"odds_{side}_zeus_t1"]),
                    prob_novig=ph_z if side == "home" else 1.0 - ph_z,
                    **common_kw,
                )
            )
        return evaluate_crossbook_signal_both_venues(
            b_ox, b_z, dedupe_mode="first", total_match_population=pop
        )

    def _make_zeus_leads_fn(th_val: float, follow: bool) -> Callable[[Mapping[str, Any]], Optional[str]]:
        def _pred(s: Mapping[str, Any]) -> Optional[str]:
            dz, dx = float(s["delta_prob_zeus_pp"]), float(s["delta_prob_1x_pp"])
            if abs(dz) <= abs(dx) + EPSILON or abs(dz - dx) < th_val - EPSILON:
                return None
            z_dir = "home" if dz > 0.0 else "away"
            return z_dir if follow else _opposite_side(z_dir)
        return _pred

    for th in CROSS_BOOK_MOVE_THRESHOLDS_PP:
        t_lbl = str(th).replace(".", "")
        models[f"CB_MOVE_ZEUS_LEADS_FOLLOW_GE{t_lbl}PP"] = _seg_bets(clean_segs, _make_zeus_leads_fn(th, True))
        models[f"CB_MOVE_ZEUS_OVERREACT_FADE_GE{t_lbl}PP"] = _seg_bets(clean_segs, _make_zeus_leads_fn(th, False))

    def _opposite_move_fn(follow_zeus: bool) -> Callable[[Mapping[str, Any]], Optional[str]]:
        def _pred(s: Mapping[str, Any]) -> Optional[str]:
            dz, dx = float(s["delta_prob_zeus_pp"]), float(s["delta_prob_1x_pp"])
            if dz * dx >= 0.0 or min(abs(dz), abs(dx)) < 0.3 - EPSILON:
                return None
            z_dir = "home" if dz > 0.0 else "away"
            return z_dir if follow_zeus else _opposite_side(z_dir)
        return _pred

    models["CB_MOVE_OPPOSITE_FOLLOW_ZEUS"] = _seg_bets(clean_segs, _opposite_move_fn(True))
    models["CB_MOVE_OPPOSITE_FOLLOW_1X"] = _seg_bets(clean_segs, _opposite_move_fn(False))

    def _consensus_steam_fn(s: Mapping[str, Any]) -> Optional[str]:
        dz, dx = float(s["delta_prob_zeus_pp"]), float(s["delta_prob_1x_pp"])
        if dz * dx <= 0.0 or min(abs(dz), abs(dx)) < 1.0 - EPSILON:
            return None
        return "home" if dz > 0.0 else "away"

    models["CB_MOVE_CONSENSUS_STEAM_GE10PP"] = _seg_bets(clean_segs, _consensus_steam_fn)

    def _zshift_fn(follow_zeus: bool) -> Callable[[Mapping[str, Any]], Optional[str]]:
        def _pred(s: Mapping[str, Any]) -> Optional[str]:
            zs, xs = float(s["zeus_main_shift"]), float(s["ox_main_shift"])
            if abs(zs) <= EPSILON or abs(xs) > EPSILON:
                return None
            z_dir = "home" if zs < 0.0 else "away"
            return z_dir if follow_zeus else _opposite_side(z_dir)
        return _pred

    models["CB_LINE_SHIFT_ZEUS_FIRST_FOLLOW"] = _seg_bets(clean_segs, _zshift_fn(True))
    models["CB_LINE_SHIFT_ZEUS_FIRST_FADE"] = _seg_bets(clean_segs, _zshift_fn(False))

    # 4. Tournament size slices (`|delta_prob_novig| >= 1.5pp`, Exec 1xBet pooled)
    by_tsize: Dict[str, Any] = {}
    for tsz in ("Big", "Medium", "Small"):
        sub_p = [p for p in pairs if p.get("tournament_size") == tsz]
        b_follow: List[Dict[str, Any]] = []
        b_fade: List[Dict[str, Any]] = []
        for p in sub_p:
            fh, fa = p.get("final_score_home"), p.get("final_score_away")
            if fh is None or fa is None:
                continue
            cand_rows = p.get("same_line_pairs") or []
            if not cand_rows:
                continue
            sl = max(cand_rows, key=lambda r: abs(float(r["prob_home_novig_diff"])))
            dp_pp = float(sl["prob_home_novig_diff"]) * 100.0
            if abs(dp_pp) < 1.5 - EPSILON:
                continue
            z_side = "home" if dp_pp > 0.0 else "away"
            opp_side = _opposite_side(z_side)
            ph_x = float(sl["prob_home_novig_1x"])
            b_follow.append(
                _make_settled_crossbook_bet(
                    const_id=int(p["const_id"]),
                    side=z_side,
                    line_home=float(sl["handicap_line"]),
                    odds=float(sl[f"odds_{z_side}_1x"]),
                    prob_novig=ph_x if z_side == "home" else 1.0 - ph_x,
                    final_score_home=int(fh),
                    final_score_away=int(fa),
                    checkpoint_tag=str(p.get("checkpoint_tag") or ""),
                )
            )
            b_fade.append(
                _make_settled_crossbook_bet(
                    const_id=int(p["const_id"]),
                    side=opp_side,
                    line_home=float(sl["handicap_line"]),
                    odds=float(sl[f"odds_{opp_side}_1x"]),
                    prob_novig=ph_x if opp_side == "home" else 1.0 - ph_x,
                    final_score_home=int(fh),
                    final_score_away=int(fa),
                    checkpoint_tag=str(p.get("checkpoint_tag") or ""),
                )
            )
        by_tsize[tsz] = {
            "follow_zeus_1x_pooled": _compact_regime_view(
                evaluate_live_bets_by_handicap_regime(b_follow), total_match_population=pop
            )["all"],
            "fade_zeus_1x_pooled": _compact_regime_view(
                evaluate_live_bets_by_handicap_regime(b_fade), total_match_population=pop
            )["all"],
        }

    # 5. Window-specific dynamic spotlights
    spotlight_keys = (
        ("pm_1h_to_10m", "pm_30m_to_10m")
        if phase_label == "pre_match"
        else ("pre10m_to_m10", "m10_to_m20", "m1_to_m20", "g1_p10_to_p15")
    )
    spotlights: Dict[str, Any] = {}
    for seg_k in spotlight_keys:
        sub_s = [s for s in clean_segs if s.get("segment_key") == seg_k]
        spotlights[f"{seg_k}_zeus_leads_follow_ge10pp"] = _seg_bets(
            sub_s, _make_zeus_leads_fn(1.0, True)
        )["pooled_checkpoints"]
        spotlights[f"{seg_k}_zeus_overreact_fade_ge10pp"] = _seg_bets(
            sub_s, _make_zeus_leads_fn(1.0, False)
        )["pooled_checkpoints"]

    diag = compare_bookmaker_sharpness_brier(pairs)
    diag["volatility"] = _compute_volatility_summary(clean_segs)

    return {
        "phase": phase_label,
        "signal_class": (
            CROSS_BOOK_SIGNAL_CLASS_EXPLORATORY
            if pop < CROSS_BOOK_MIN_MATCH_POPULATION
            else CROSS_BOOK_SIGNAL_CLASS_VALIDATED
        ),
        "n_pairs": len(pairs),
        "n_unique_matches": len(unique_matches),
        "n_segments_clean": len(clean_segs),
        "diagnostics": diag,
        "models": models,
        "by_tournament_size_prob_diff_15pp": by_tsize,
        "segment_spotlights": spotlights,
    }


def analyze_crossbook_prematch(
    pairs: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    chains: Sequence[Mapping[str, Any]] = (),
    *,
    total_match_population: Optional[int] = None,
) -> Dict[str, Any]:
    """Run the complete Pre-Match cross-bookmaker Zeus vs 1xBet evaluation and diagnostics."""
    out = _evaluate_phase_crossbook_analysis(
        pairs,
        segments,
        phase_label="pre_match",
        static_dedupe_mode="latest_prematch",
        total_match_population=total_match_population,
    )
    if chains:
        out["lead_lag"] = compute_lead_lag_and_reversion_metrics(chains).get("prematch_1h_30m_10m")
    return out


def analyze_crossbook_live(
    pairs: Sequence[Mapping[str, Any]],
    segments: Sequence[Mapping[str, Any]],
    chains: Sequence[Mapping[str, Any]] = (),
    *,
    total_match_population: Optional[int] = None,
) -> Dict[str, Any]:
    """Run the complete Live (score-unchanged dynamic) cross-bookmaker Zeus vs 1xBet evaluation."""
    out = _evaluate_phase_crossbook_analysis(
        pairs,
        segments,
        phase_label="live",
        static_dedupe_mode="first",
        total_match_population=total_match_population,
    )
    if chains:
        out["lead_lag"] = compute_lead_lag_and_reversion_metrics(chains).get(
            "live_score_unchanged_pooled"
        )
    return out


_ODDS_DIFF_EPS: float = 1e-6


def _classify_odds_diff_axis(val_pts: float) -> str:
    if val_pts < -5.0 - _ODDS_DIFF_EPS:
        return "lt_m5"
    if val_pts < -_ODDS_DIFF_EPS:
        return "m5_to_0"
    if val_pts < 5.0 - _ODDS_DIFF_EPS:
        return "p0_to_p5"
    if val_pts < 10.0 - _ODDS_DIFF_EPS:
        return "p5_to_p10"
    if val_pts < 15.0 - _ODDS_DIFF_EPS:
        return "p10_to_p15"
    return "ge_p15"


def _classify_odds_diff_spread_sign(spread_pts: float, near_equal_tol_pts: float) -> str:
    if spread_pts <= -10.0 + _ODDS_DIFF_EPS:
        return "le_m10"
    if spread_pts <= -5.0 + _ODDS_DIFF_EPS:
        return "m10_to_m5"
    if spread_pts <= -near_equal_tol_pts + _ODDS_DIFF_EPS:
        return "m5_to_m2"
    if spread_pts < near_equal_tol_pts - _ODDS_DIFF_EPS:
        return "near_zero"
    if spread_pts < 5.0 - _ODDS_DIFF_EPS:
        return "p2_to_p5"
    if spread_pts < 10.0 - _ODDS_DIFF_EPS:
        return "p5_to_p10"
    return "ge_p10"


def compute_odds_diff_points_features(
    odds_home_1x: float,
    odds_away_1x: float,
    odds_home_zeus: float,
    odds_away_zeus: float,
    *,
    near_equal_tol_pts: float = ODDS_DIFF_NEAR_EQUAL_TOL_PTS,
) -> Optional[Dict[str, Any]]:
    """
    Compute 1xBet-anchored Zeus odds difference features in point/tick units (`1 pt = 0.01`).

    Returns `None` if any input odds are non-finite or `<= 1.0`. Positive `diff_*_pts`
    means Zeus pays higher decimal odds than 1xBet; `spread_ha_pts = diff_home_pts - diff_away_pts`.
    """
    vals = (_safe_float(odds_home_1x), _safe_float(odds_away_1x), _safe_float(odds_home_zeus), _safe_float(odds_away_zeus))
    if any(v is None or v <= 1.0 for v in vals):
        return None
    oh_x, oa_x, oh_z, oa_z = vals  # type: ignore[misc]

    dh = round((oh_z - oh_x) * 100.0, 2)
    da = round((oa_z - oa_x) * 100.0, 2)
    spread = round(dh - da, 2)
    abs_spread = round(abs(spread), 2)

    if dh < -_ODDS_DIFF_EPS and da > _ODDS_DIFF_EPS:
        quadrant = "Q1_NEG_POS"
    elif dh > _ODDS_DIFF_EPS and da < -_ODDS_DIFF_EPS:
        quadrant = "Q2_POS_NEG"
    elif dh <= _ODDS_DIFF_EPS and da <= _ODDS_DIFF_EPS and not (abs(dh) <= _ODDS_DIFF_EPS and abs(da) <= _ODDS_DIFF_EPS):
        quadrant = "Q4_BOTH_NEG"
    elif spread <= -near_equal_tol_pts + _ODDS_DIFF_EPS:
        quadrant = "Q3A_BOTH_POS_H_LT_A"
    elif spread >= near_equal_tol_pts - _ODDS_DIFF_EPS:
        quadrant = "Q3B_BOTH_POS_H_GT_A"
    else:
        quadrant = "Q3C_BOTH_POS_NEAR_EQ"

    if abs_spread < near_equal_tol_pts - _ODDS_DIFF_EPS:
        abs_bin = "abs_0_to_2"
    elif abs_spread < 5.0 - _ODDS_DIFF_EPS:
        abs_bin = "abs_2_to_5"
    elif abs_spread < 10.0 - _ODDS_DIFF_EPS:
        abs_bin = "abs_5_to_10"
    else:
        abs_bin = "abs_ge_10"

    if spread < -_ODDS_DIFF_EPS:
        lower_side, higher_side = "home", "away"
    elif spread > _ODDS_DIFF_EPS:
        lower_side, higher_side = "away", "home"
    else:
        lower_side, higher_side = "tie", "tie"

    grid_h = _classify_odds_diff_axis(dh)
    grid_a = _classify_odds_diff_axis(da)
    return {
        "diff_home_pts": dh,
        "diff_away_pts": da,
        "spread_ha_pts": spread,
        "abs_spread_pts": abs_spread,
        "sum_margin_pts": round(dh + da, 2),
        "quadrant": quadrant,
        "spread_sign_bin": _classify_odds_diff_spread_sign(spread, near_equal_tol_pts),
        "abs_spread_bin": abs_bin,
        "grid_h_bin": grid_h,
        "grid_a_bin": grid_a,
        "grid_cell": f"H_{grid_h}__A_{grid_a}",
        "lower_diff_side": lower_side,
        "higher_diff_side": higher_side,
    }


def extract_anchored_odds_diff_rows(
    pairs: Sequence[Mapping[str, Any]],
    *,
    only_1x_main: bool = True,
    near_equal_tol_pts: float = ODDS_DIFF_NEAR_EQUAL_TOL_PTS,
) -> List[Dict[str, Any]]:
    """
    Extract settled 1xBet-anchored same-line rows with point differences and dual-venue PnLs
    from cross-bookmaker checkpoint pairs.
    """
    rows: List[Dict[str, Any]] = []
    for pair in pairs:
        fh, fa = pair.get("final_score_home"), pair.get("final_score_away")
        if fh is None or fa is None:
            continue
        fh_i, fa_i = int(fh), int(fa)
        for sl in pair.get("same_line_pairs") or []:
            if only_1x_main and not sl.get("is_1x_main"):
                continue
            feats = compute_odds_diff_points_features(
                float(sl["odds_home_1x"]),
                float(sl["odds_away_1x"]),
                float(sl["odds_home_zeus"]),
                float(sl["odds_away_zeus"]),
                near_equal_tol_pts=near_equal_tol_pts,
            )
            if feats is None:
                continue
            lh = round(float(sl["handicap_line"]), 2)
            out_h = settle_asian_handicap_outcome("home", lh, fh_i, fa_i)
            out_a = settle_asian_handicap_outcome("away", lh, fh_i, fa_i)
            oh_x, oa_x = float(sl["odds_home_1x"]), float(sl["odds_away_1x"])
            oh_z, oa_z = float(sl["odds_home_zeus"]), float(sl["odds_away_zeus"])
            rows.append(
                {
                    "const_id": int(pair["const_id"]),
                    "checkpoint": str(pair.get("checkpoint_tag") or ""),
                    "phase": str(pair.get("phase") or ""),
                    "kickoff_ts": str(pair.get("kickoff_ts") or ""),
                    "kickoff_date_wib": str(pair.get("kickoff_date_wib") or ""),
                    "league_name": str(pair.get("league_name") or "Unknown"),
                    "tournament_size": pair.get("tournament_size"),
                    "final_score_home": fh_i,
                    "final_score_away": fa_i,
                    "handicap_line": lh,
                    "is_1x_main": bool(sl.get("is_1x_main")),
                    "is_zeus_main": bool(sl.get("is_zeus_main")),
                    "odds_home_1x": oh_x,
                    "odds_away_1x": oa_x,
                    "odds_home_zeus": oh_z,
                    "odds_away_zeus": oa_z,
                    "prob_home_novig_1x": float(sl["prob_home_novig_1x"]),
                    "prob_home_novig_zeus": float(sl["prob_home_novig_zeus"]),
                    "picked_line_home": compute_picked_side_handicap(lh, "home"),
                    "picked_line_away": compute_picked_side_handicap(lh, "away"),
                    "outcome_home": out_h,
                    "outcome_away": out_a,
                    "pnl_home_1x": compute_flat_stake_pnl(out_h, oh_x),
                    "pnl_away_1x": compute_flat_stake_pnl(out_a, oa_x),
                    "pnl_home_zeus": compute_flat_stake_pnl(out_h, oh_z),
                    "pnl_away_zeus": compute_flat_stake_pnl(out_a, oa_z),
                    **feats,
                }
            )
    return rows


def _anchored_row_to_bet(row: Mapping[str, Any], *, side: str, venue: str) -> Dict[str, Any]:
    ph = float(row[f"prob_home_novig_{venue}"])
    return {
        "const_id": int(row["const_id"]),
        "kickoff_ts": row.get("kickoff_ts") or "",
        "kickoff_date_wib": row.get("kickoff_date_wib") or "",
        "league_name": row.get("league_name") or "Unknown",
        "checkpoint": row.get("checkpoint") or "",
        "side": side,
        "line": float(row["handicap_line"]),
        "picked_line": float(row[f"picked_line_{side}"]),
        "odds": float(row[f"odds_{side}_{venue}"]),
        "prob_novig": ph if side == "home" else 1.0 - ph,
        "outcome": row[f"outcome_{side}"],
        "pnl": float(row[f"pnl_{side}_{venue}"]),
    }


def _eval_odds_diff_ha_pair(
    rows: Sequence[Mapping[str, Any]],
    *,
    total_match_population: int,
) -> Dict[str, Any]:
    home_1x = _compact_regime_view(
        evaluate_live_bets_by_handicap_regime([_anchored_row_to_bet(r, side="home", venue="1x") for r in rows]),
        total_match_population=total_match_population,
    )
    away_1x = _compact_regime_view(
        evaluate_live_bets_by_handicap_regime([_anchored_row_to_bet(r, side="away", venue="1x") for r in rows]),
        total_match_population=total_match_population,
    )
    home_z = _compact_regime_view(
        evaluate_live_bets_by_handicap_regime([_anchored_row_to_bet(r, side="home", venue="zeus") for r in rows]),
        total_match_population=total_match_population,
    )
    away_z = _compact_regime_view(
        evaluate_live_bets_by_handicap_regime([_anchored_row_to_bet(r, side="away", venue="zeus") for r in rows]),
        total_match_population=total_match_population,
    )
    n_dec = int(home_1x["all"]["n_decided"])
    h_wr = home_1x["all"]["eff_wr_pct"]
    a_wr = away_1x["all"]["eff_wr_pct"]
    if h_wr is None or a_wr is None or n_dec == 0:
        best_side, best_wr = None, None
    elif abs(float(h_wr) - float(a_wr)) <= _ODDS_DIFF_EPS:
        best_side, best_wr = "TIE", h_wr
    elif float(h_wr) > float(a_wr):
        best_side, best_wr = "HOME", h_wr
    else:
        best_side, best_wr = "AWAY", a_wr

    return {
        "n_rows": len(rows),
        "n_unique_matches": len({int(r["const_id"]) for r in rows}),
        "n_decided": n_dec,
        "best_side_by_eff_wr": best_side,
        "best_eff_wr_pct": best_wr,
        "home_exec_1x": home_1x,
        "away_exec_1x": away_1x,
        "home_exec_zeus": home_z,
        "away_exec_zeus": away_z,
    }


def _eval_odds_diff_directional(
    rows: Sequence[Mapping[str, Any]],
    *,
    total_match_population: int,
) -> Dict[str, Any]:
    non_tie = [r for r in rows if r.get("lower_diff_side") in ("home", "away")]
    return {
        "n_non_tie": len(non_tie),
        "n_ties_excluded": len(rows) - len(non_tie),
        "lower_diff_exec_1x": _compact_regime_view(
            evaluate_live_bets_by_handicap_regime(
                [_anchored_row_to_bet(r, side=str(r["lower_diff_side"]), venue="1x") for r in non_tie]
            ),
            total_match_population=total_match_population,
        ),
        "higher_diff_exec_1x": _compact_regime_view(
            evaluate_live_bets_by_handicap_regime(
                [_anchored_row_to_bet(r, side=str(r["higher_diff_side"]), venue="1x") for r in non_tie]
            ),
            total_match_population=total_match_population,
        ),
        "lower_diff_exec_zeus": _compact_regime_view(
            evaluate_live_bets_by_handicap_regime(
                [_anchored_row_to_bet(r, side=str(r["lower_diff_side"]), venue="zeus") for r in non_tie]
            ),
            total_match_population=total_match_population,
        ),
        "higher_diff_exec_zeus": _compact_regime_view(
            evaluate_live_bets_by_handicap_regime(
                [_anchored_row_to_bet(r, side=str(r["higher_diff_side"]), venue="zeus") for r in non_tie]
            ),
            total_match_population=total_match_population,
        ),
    }


def _dedupe_anchored_rows(rows: Sequence[Mapping[str, Any]], dedupe_mode: str) -> List[Mapping[str, Any]]:
    if dedupe_mode == "latest_prematch":
        return _dedupe_latest_prematch_per_match(rows)
    if dedupe_mode == "pm_first":
        def _rank(r: Mapping[str, Any]) -> Tuple[int, int, str, str]:
            if r.get("phase") == "pre_match":
                return (0, 10 - _PREMATCH_CHECKPOINT_PRIORITY.get(str(r.get("checkpoint") or ""), 0), "", str(r.get("checkpoint") or ""))
            return (1, 0, str(r.get("kickoff_ts") or ""), str(r.get("checkpoint") or ""))

        chosen: Dict[int, Mapping[str, Any]] = {}
        for r in sorted(rows, key=_rank):
            cid = int(r["const_id"])
            if cid not in chosen:
                chosen[cid] = r
        return [chosen[cid] for cid in sorted(chosen)]
    return _dedupe_first_per_match(rows)


def _run_anchored_battery(
    rows: Sequence[Mapping[str, Any]],
    *,
    total_match_population: int,
) -> Dict[str, Any]:
    quads = {
        q: _eval_odds_diff_ha_pair([r for r in rows if r["quadrant"] == q], total_match_population=total_match_population)
        for q in ODDS_DIFF_QUADRANT_ORDER
    }
    spread_bins = {
        sb: _eval_odds_diff_ha_pair(
            [r for r in rows if r["spread_sign_bin"] == sb], total_match_population=total_match_population
        )
        for sb in ODDS_DIFF_SPREAD_BINS
    }
    abs_bins = {
        ab: _eval_odds_diff_directional(
            [r for r in rows if r["abs_spread_bin"] == ab], total_match_population=total_match_population
        )
        for ab in ODDS_DIFF_ABS_SPREAD_BINS
    }
    q3_rows = [r for r in rows if str(r["quadrant"]).startswith("Q3")]
    opp_rows = [r for r in rows if r["quadrant"] in ("Q1_NEG_POS", "Q2_POS_NEG")]
    abs_by_qgroup = {
        "Q3_BOTH_POS": {
            ab: _eval_odds_diff_directional(
                [r for r in q3_rows if r["abs_spread_bin"] == ab], total_match_population=total_match_population
            )
            for ab in ODDS_DIFF_ABS_SPREAD_BINS
        },
        "OPPOSITE_SIGN_Q1_Q2": {
            ab: _eval_odds_diff_directional(
                [r for r in opp_rows if r["abs_spread_bin"] == ab], total_match_population=total_match_population
            )
            for ab in ODDS_DIFF_ABS_SPREAD_BINS
        },
    }
    grid_2d = {
        f"H_{gh}__A_{ga}": _eval_odds_diff_ha_pair(
            [r for r in rows if r["grid_cell"] == f"H_{gh}__A_{ga}"],
            total_match_population=total_match_population,
        )
        for gh in ODDS_DIFF_GRID_EDGES
        for ga in ODDS_DIFF_GRID_EDGES
    }
    return {
        "overall": _eval_odds_diff_ha_pair(rows, total_match_population=total_match_population),
        "quadrants": quads,
        "spread_sign_bins": spread_bins,
        "abs_spread_directional": abs_bins,
        "abs_spread_by_quadrant_group": abs_by_qgroup,
        "grid_2d": grid_2d,
    }


def analyze_odds_diff_patterns(
    pairs: Sequence[Mapping[str, Any]],
    *,
    phase_label: str = "pre_match",
    only_1x_main: bool = True,
    dedupe_mode: str = "latest_prematch",
    near_equal_tol_pts: float = ODDS_DIFF_NEAR_EQUAL_TOL_PTS,
    total_match_population: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Evaluate 1xBet-anchored odds-difference (`Zeus - 1xBet` in point/tick units) across
    6 MECE quadrants, 7 signed spread bins, 4 symmetric magnitude bins, and a 6x6 2D grid,
    reporting both 1-per-match deduplicated and pooled checkpoint summaries.
    """
    rows = extract_anchored_odds_diff_rows(
        pairs, only_1x_main=only_1x_main, near_equal_tol_pts=near_equal_tol_pts
    )
    unique_matches = len({int(r["const_id"]) for r in rows})
    pop = total_match_population if total_match_population is not None else unique_matches
    dedup_rows = _dedupe_anchored_rows(rows, dedupe_mode)
    return {
        "phase": phase_label,
        "only_1x_main": only_1x_main,
        "dedupe_mode": dedupe_mode,
        "n_rows": len(rows),
        "n_unique_matches": unique_matches,
        "signal_class": (
            CROSS_BOOK_SIGNAL_CLASS_EXPLORATORY
            if int(pop) < CROSS_BOOK_MIN_MATCH_POPULATION
            else CROSS_BOOK_SIGNAL_CLASS_VALIDATED
        ),
        "deduped_1_per_match": _run_anchored_battery(dedup_rows, total_match_population=int(pop)),
        "pooled_all": _run_anchored_battery(rows, total_match_population=int(pop)),
    }


def format_odds_diff_terminal_report(
    prematch_result: Mapping[str, Any],
    combined_result: Mapping[str, Any],
    live_result: Optional[Mapping[str, Any]] = None,
) -> str:
    """Format a concise summary of 1xBet-anchored odds-difference quadrant and spread patterns."""
    lines: List[str] = ["=== 1xBet-Anchored Odds-Difference Pattern Report (Zeus - 1xBet, 1 pt = 0.01) ==="]
    sections: List[Tuple[str, Mapping[str, Any], str]] = [
        ("PRE-MATCH DEDUP", prematch_result.get("deduped_1_per_match") or {}, str(prematch_result.get("signal_class"))),
        ("PRE-MATCH POOLED", prematch_result.get("pooled_all") or {}, str(prematch_result.get("signal_class"))),
    ]
    if live_result is not None:
        sections.append(("LIVE POOLED", live_result.get("pooled_all") or {}, str(live_result.get("signal_class"))))
    sections.append(("COMBINED (PM+LIVE) POOLED", combined_result.get("pooled_all") or {}, str(combined_result.get("signal_class"))))

    for title, bat, sig_cls in sections:
        ov = bat.get("overall") or {}
        h_ov = (ov.get("home_exec_1x") or {}).get("all") or {}
        a_ov = (ov.get("away_exec_1x") or {}).get("all") or {}
        lines.append(
            f"[{title}] rows={ov.get('n_rows')} dec={ov.get('n_decided')} class={sig_cls} "
            f"| Baseline Home={h_ov.get('eff_wr_pct')}% Away={a_ov.get('eff_wr_pct')}%"
        )
        for sb in ("m10_to_m5", "m5_to_m2", "p2_to_p5", "p5_to_p10"):
            node = (bat.get("spread_sign_bins") or {}).get(sb) or {}
            hn = ((node.get("home_exec_1x") or {}).get("all") or {})
            an = ((node.get("away_exec_1x") or {}).get("all") or {})
            lines.append(
                f"  spread {sb:9s}: n={node.get('n_rows')}/{node.get('n_decided')} "
                f"| H={hn.get('eff_wr_pct')}% ({hn.get('roi_pct')}%) | A={an.get('eff_wr_pct')}% ({an.get('roi_pct')}%)"
            )
        ab = (bat.get("abs_spread_directional") or {}).get("abs_2_to_5") or {}
        h_ab = ((ab.get("higher_diff_exec_1x") or {}).get("all") or {})
        l_ab = ((ab.get("lower_diff_exec_1x") or {}).get("all") or {})
        lines.append(
            f"  |S_HA| in [2,5): n_dec={h_ab.get('n_decided')} "
            f"| HIGHER={h_ab.get('eff_wr_pct')}% (ROI {h_ab.get('roi_pct')}%) vs LOWER={l_ab.get('eff_wr_pct')}%"
        )
    return "\n".join(lines)


def load_crossbook_dataset_from_json(json_path: str | Path) -> Dict[str, Any]:
    """Load a `dataset_crossbook_v*.json` payload from disk."""
    path = Path(json_path)
    return json.loads(path.read_text(encoding="utf-8"))


def format_crossbook_terminal_report(
    prematch_result: Mapping[str, Any],
    live_result: Mapping[str, Any],
    lead_lag_result: Optional[Mapping[str, Any]] = None,
) -> str:
    """Format a concise human-readable summary of Pre-Match and Live cross-bookmaker results."""
    lines: List[str] = ["=== Cross-Bookmaker Zeus vs 1xBet Report ==="]
    for label, res in (("PRE-MATCH", prematch_result), ("LIVE", live_result)):
        diag = res.get("diagnostics") or {}
        mg = diag.get("margin_and_price_shopping") or {}
        br = (diag.get("brier_sharpness") or {}).get("when_voor_diff_nonzero") or {}
        vol = diag.get("volatility") or {}
        lines.append(
            f"[{label}] matches={res.get('n_unique_matches')} pairs={res.get('n_pairs')} "
            f"segs_clean={res.get('n_segments_clean')} class={res.get('signal_class')}"
        )
        lines.append(
            f"  Margin Z={mg.get('mean_margin_zeus_main_pct')}% vs 1X={mg.get('mean_margin_1x_main_pct')}% "
            f"| Best2={mg.get('mean_best_of_two_margin_pct')}% (arbs={mg.get('negative_hold_arb_count')})"
        )
        lines.append(
            f"  Brier (voor!=0): Z={br.get('brier_zeus')} vs 1X={br.get('brier_1xbet')} "
            f"(sharper={br.get('sharper_book')}) | VolRatio Z/1X={vol.get('volatility_ratio_mean_z_over_1x')}"
        )
        models = res.get("models") or {}
        highlights = (
            ("CB_LINE_FADE_ZEUS", "CB_PROB_FOLLOW_ZEUS_SAMELINE_GE15PP", "CB_MOVE_ZEUS_LEADS_FOLLOW_GE20PP")
            if label == "PRE-MATCH"
            else ("CB_PROB_FADE_ZEUS_GE10PP", "CB_MOVE_ZEUS_LEADS_FOLLOW_GE10PP", "CB_LINE_SHIFT_ZEUS_FIRST_FOLLOW")
        )
        for mname in highlights:
            node = models.get(mname)
            if not node:
                continue
            d1 = node["deduped_1_per_match"]["exec_1xbet"]
            a = d1["all"]
            le = d1["le_plus_050"]
            ge = d1["ge_plus_075"]
            lines.append(
                f"  {mname}: ALL n={a['n_total']}/{a['n_decided']} WR={a['eff_wr_pct']}% ROI={a['roi_pct']}% "
                f"| <=0.50: {le['eff_wr_pct']}% (n={le['n_decided']}) "
                f"| >=0.75: {ge['eff_wr_pct']}% (n={ge['n_decided']})"
            )

    if lead_lag_result:
        pm_ll = lead_lag_result.get("prematch_1h_30m_10m") or {}
        lv_ll = lead_lag_result.get("live_score_unchanged_pooled") or {}
        lines.append(
            f"[LEAD-LAG] PM Corr(Z1->1X2)={pm_ll.get('corr_zeus1_to_1x2')} vs {pm_ll.get('corr_1x1_to_zeus2')} "
            f"| Live Corr(Z1->1X2)={lv_ll.get('corr_zeus1_to_1x2')} vs {lv_ll.get('corr_1x1_to_zeus2')}"
        )
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze Cross-Bookmaker (Zeus vs 1xBet) dataset.")
    parser.add_argument(
        "--json-file",
        default="pipeline_state/dataset_crossbook_v1.json",
        help="Path to `dataset_crossbook_v*.json`",
    )
    parser.add_argument(
        "--odds-diff-report",
        action="store_true",
        help="Run 1xBet-anchored odds-difference (`Zeus - 1xBet` point/tick) pattern analysis.",
    )
    parser.add_argument(
        "--output-json",
        default=None,
        help="Optional path to dump computed cross-bookmaker JSON summary",
    )
    args = parser.parse_args(argv)

    dataset = load_crossbook_dataset_from_json(args.json_file)
    pop = (dataset.get("audit") or {}).get("eligible_matches")
    pairs_pm = dataset.get("pairs_prematch") or []
    pairs_lv = dataset.get("pairs_live") or []

    if args.odds_diff_report:
        od_pm = analyze_odds_diff_patterns(
            pairs_pm, phase_label="pre_match", dedupe_mode="latest_prematch", total_match_population=pop
        )
        od_lv = analyze_odds_diff_patterns(
            pairs_lv, phase_label="live", dedupe_mode="first", total_match_population=pop
        )
        od_comb = analyze_odds_diff_patterns(
            list(pairs_pm) + list(pairs_lv),
            phase_label="combined",
            dedupe_mode="pm_first",
            total_match_population=pop,
        )
        print(format_odds_diff_terminal_report(od_pm, od_comb, od_lv))
        if args.output_json:
            payload = {"prematch": od_pm, "live": od_lv, "combined": od_comb}
            Path(args.output_json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return 0

    chains = dataset.get("chains_3step") or []
    lead_lag = compute_lead_lag_and_reversion_metrics(chains)
    pm = analyze_crossbook_prematch(
        pairs_pm,
        dataset.get("segments_prematch") or [],
        chains=chains,
        total_match_population=pop,
    )
    lv = analyze_crossbook_live(
        pairs_lv,
        dataset.get("segments_live") or [],
        chains=chains,
        total_match_population=pop,
    )
    print(format_crossbook_terminal_report(pm, lv, lead_lag))
    if args.output_json:
        payload = {"prematch": pm, "live": lv, "lead_lag_and_overreaction": lead_lag}
        Path(args.output_json).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
