#!/usr/bin/env python3
"""
Verification Script (Specification Section 7 - Step 3):
Verifies that `gameEvents` payload is parsed accurately:
- Standard Handicap (groupId 2, including parameter=0.0 default trap)
- Asian Quarter Handicap .25/.75 (groupId 2854)
- Synthetic +/- 0.5 Handicap from 1X2 (groupId 1) & Double Chance (groupId 8)
- Blocked line filtering ("blocked": true)
- 3-row snapshot window around `main_balanced_line`
- No-Vig probability, overround margin %, and `balanced` / `skewed` labeling.

Usage:
  python3 verify_parser.py                      # Verify using realistic 1xBet payloads
  python3 verify_parser.py --live-game-id 12345 # Pull live/pre-match gameId via Playwright
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any, Dict

from src.config import AppConfig
from src.scraper.parser import (
    extract_all_handicap_candidates,
    parse_game_events_snapshot,
)
from src.scraper.session import OneXBetSessionManager


def print_verification_report(title: str, payload: Dict[str, Any], phase: str, checkpoint: str) -> None:
    config = AppConfig.from_env()
    data = payload.get("data", payload)
    const_id = int(data.get("constId") or data.get("id") or 9900112233)

    candidates = extract_all_handicap_candidates(payload, config=config)
    rows, meta = parse_game_events_snapshot(
        payload,
        const_id=const_id,
        checkpoint_tag=checkpoint,
        phase=phase,
        config=config,
    )

    print("=" * 88)
    print(f"VERIFICATION REPORT: {title}")
    print(
        f"const_id={const_id} | phase={phase} | checkpoint={checkpoint} | "
        f"eventsCount={meta['events_count']} | score={meta['score_home']}-{meta['score_away']}"
    )
    print("-" * 88)
    print(
        f"{'Line':>7} | {'Source':<13} | {'Home':>7} | {'Away':>7} | "
        f"{'Diff':>7} | {'Margin%':>7} | {'P_Home_NoVig':>12} | {'Label':<8} | {'Main?'}"
    )
    print("-" * 88)
    for c in candidates:
        marker = "TRUE (*)" if c.is_main_balanced else "false"
        print(
            f"{c.handicap_line:+7.2f} | {c.market_source:<13} | {c.odds_home:7.4f} | {c.odds_away:7.4f} | "
            f"{c.odds_diff:7.4f} | {c.margin_pct:6.2f}% | {c.prob_home_novig:12.4f} | "
            f"{c.market_balance_label:<8} | {marker}"
        )

    print("-" * 88)
    print(f"Selected 3 Snapshot Rows for Supabase `odds_snapshots` ({len(rows)} rows):")
    for r in rows:
        print(
            f"  -> line={r['handicap_line']:+6.2f} ({r['market_source']:<13}) | "
            f"H={r['odds_home']:.4f} A={r['odds_away']:.4f} | diff={r['odds_diff']:.4f} | "
            f"margin={r['margin_pct']:.2f}% | P_home_novig={r['prob_home_novig']:.4f} | "
            f"label={r['market_balance_label']} | is_main_balanced={r['is_main_balanced']}"
        )
    print("=" * 88)
    print()


async def fetch_and_verify_live_game(game_id: int, is_live: bool) -> None:
    config = AppConfig.from_env()
    session = OneXBetSessionManager(config)
    try:
        payload = await session.fetch_game_events(game_id=game_id, is_live=is_live)
        print_verification_report(
            title=f"1xBet Live Endpoint Fetch (gameId={game_id})",
            payload=payload,
            phase="live" if is_live else "pre_match",
            checkpoint="LIVE_VERIFY" if is_live else "PRE_VERIFY",
        )
    finally:
        await session.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify 1xBet gameEvents parser & math engine.")
    parser.add_argument("--live-game-id", type=int, default=None, help="Fetch real gameId from 1xBet via Playwright")
    parser.add_argument("--is-live", action="store_true", help="Use main-live-feed instead of main-line-feed")
    args = parser.parse_args()

    if args.live_game_id is not None:
        asyncio.run(fetch_and_verify_live_game(args.live_game_id, args.is_live))
        return

    sample_path = Path(__file__).resolve().parent / "pipeline_state" / "dummy_1xbet_payloads.json"
    samples = json.loads(sample_path.read_text(encoding="utf-8"))

    print_verification_report(
        title="Match 1 — Balanced Market (Arsenal vs Chelsea, Pre-match H-1H)",
        payload=samples["game_events_balanced_sample"],
        phase="pre_match",
        checkpoint="PRE_1H",
    )
    print_verification_report(
        title="Match 2 — Skewed Market (MC Alger vs CR Belouizdad, Live Minute 20, Score 1-0)",
        payload=samples["game_events_skewed_sample"],
        phase="live",
        checkpoint="LIVE_M20",
    )


if __name__ == "__main__":
    main()
