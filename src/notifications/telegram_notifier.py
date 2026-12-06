"""
Telegram Bot API Notification Client, Indonesian HTML Signal Card Formatter, & Setup CLI.

Design Guarantees (`03_validasi_qa.md` §10.4 Mandates 1, 2, 5, 6, 10):
- Pure Python stdlib `urllib.request` HTTP client (zero external dependencies).
- Strict network isolation & bounded latency: `timeout <= 8.0s`, `0` retries on HTTP `400`/`401`/`403`,
  and at most `1` lightweight retry (`<= 1.5s`) on HTTP `429`, `5xx`, or transient `URLError`/timeout.
- Safe dry-run / no-op mode when `TELEGRAM_ALERTS_ENABLED=false` or `TELEGRAM_BOT_TOKEN` /
  `TELEGRAM_CHAT_ID` is empty (never raises, never blocks DB persistence).
- `parse_mode="HTML"` with strict `html.escape(..., quote=True)` on every dynamic text field
  and guaranteed total message length `<= 4096` characters with balanced HTML tags.
- Built-in CLI (`python3 -m src.notifications.telegram_notifier`) supporting `--get-chat-id`
  (`getUpdates` inspector for `@BotFather` onboarding) and `--send-test` (`[PESAN UJI COBA / TEST ALERT]`).
"""

from __future__ import annotations

import argparse
import asyncio
import html
import json
import logging
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from src.config import AppConfig
from src.rules.live_alert_rules import (
    CAUTION_OPPOSITE_TO_PREMATCH_ALERT,
    CAUTION_OPPOSITE_TO_PRIOR_M20,
    HISTORICAL_LIVE_RULE_BENCHMARKS,
    LIVE_ALERT_CHECKPOINT_G1,
    LIVE_ALERT_CHECKPOINT_M20,
    LIVE_MODE_OPSI_B_AND_D,
    OPTION_OPSI_B,
    OPTION_OPSI_D,
    RULE_NAME_LIVE_M02,
    RULE_NAME_LIVE_M03,
    RULE_NAME_LIVE_S06,
    SUB_TRIGGER_LIVE_M06,
    SUB_TRIGGER_LIVE_M07,
    LivePortfolioEvaluationResult,
    compute_execution_price_guardrails,
    evaluate_live_alert_portfolio,
)
from src.rules.prematch_alert_rules import (
    CAUTION_BALANCED_FLAT_VIG,
    CAUTION_EQUAL_SYM_TRIGGER,
    CAUTION_SHIFT_REBOUND_WHIPSAW,
    PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE,
    RULE_NAME_SNIPER_TB02_TB01,
    TIER_BADGE_MAIN_STAR,
    PortfolioEvaluationResult,
    compute_picked_side_handicap,
    evaluate_prematch_alert_portfolio_from_record,
)

logger = logging.getLogger(__name__)

MAX_TELEGRAM_HTML_LENGTH: int = 4096
MAX_HTTP_TIMEOUT_SEC: float = 8.0
MAX_RETRY_DELAY_SEC: float = 1.5
TELEGRAM_API_BASE_URL: str = "https://api.telegram.org"

_ALLOWED_TELEGRAM_HTML_TAGS: frozenset[str] = frozenset(
    {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "code", "pre", "a"}
)

_RAW_AMPERSAND_RE = re.compile(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);)")

_WIB_TZ = timezone(timedelta(hours=7))
_WIB_DAY_NAMES_ID: Tuple[str, ...] = (
    "Senin",
    "Selasa",
    "Rabu",
    "Kamis",
    "Jumat",
    "Sabtu",
    "Minggu",
)


def _esc(value: Any) -> str:
    """Escape any dynamic value safely for Telegram `parse_mode='HTML'`."""
    return html.escape(str(value if value is not None else ""), quote=True)


def _truncate_plain(value: Any, max_chars: int) -> str:
    """Truncate raw unescaped text cleanly before HTML escaping so tags never break."""
    text = str(value if value is not None else "").strip()
    if max_chars <= 1:
        return text[: max(0, max_chars)]
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def _redact_token(text: str, token: str) -> str:
    """Redact bot token from any error message or log line."""
    if not token:
        return text
    return text.replace(token, "<REDACTED_BOT_TOKEN>")


def _format_kickoff_wib_display(
    kickoff_wib: Optional[str],
    kickoff_ts: Optional[str],
    weekday_wib_id: Optional[str] = None,
) -> Tuple[str, str]:
    """Return `(formatted_wib_datetime, indonesian_weekday_name)`."""
    raw = kickoff_wib or kickoff_ts
    if raw:
        cleaned = str(raw).strip()
        if cleaned.endswith(("Z", "z")):
            cleaned = cleaned[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(cleaned)
            wib_dt = dt.astimezone(_WIB_TZ) if dt.tzinfo else dt.replace(tzinfo=timezone.utc).astimezone(_WIB_TZ)
            day_id = weekday_wib_id or _WIB_DAY_NAMES_ID[wib_dt.weekday()]
            return (wib_dt.strftime("%Y-%m-%d %H:%M"), str(day_id))
        except ValueError:
            pass
    return (str(raw or "-"), str(weekday_wib_id or "-"))


def _fmt_signed_hdp(value: Optional[float]) -> str:
    """Format Asian Handicap line with explicit `+` / `-` sign (`0.00` for DNB)."""
    if value is None:
        return "-"
    v = float(value)
    if abs(v) <= 1e-9:
        return "0.00"
    return f"{v:+.2f}"


def _fmt_signed_4dp(value: Optional[float]) -> str:
    """Format 4-decimal dislocation/RoM value cleanly without `+0.0000` / `-0.0000`."""
    if value is None:
        return "-"
    v = float(value)
    if abs(v) <= 1e-9:
        return "0.0000"
    return f"{v:+.4f}"


# =============================================================================
# Strict Telegram HTML Validator
# =============================================================================


class _StrictTelegramHTMLParser(HTMLParser):
    """Strict HTML validator ensuring balanced Telegram-supported tags and zero raw `<`/`>`/`&`."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        lower = tag.lower()
        if lower not in _ALLOWED_TELEGRAM_HTML_TAGS:
            raise ValueError(f"Unsupported Telegram HTML start tag <{tag}>")
        if lower != "a" and attrs:
            raise ValueError(f"Unexpected attributes on Telegram HTML tag <{tag}>")
        self.stack.append(lower)

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if not self.stack or self.stack[-1] != lower:
            expected = self.stack[-1] if self.stack else "none"
            raise ValueError(f"Mismatched closing tag </{tag}> (expected </{expected}>)")
        self.stack.pop()

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        _ = attrs
        raise ValueError(f"Self-closing tag <{tag}/> is not supported by Telegram HTML")

    def handle_data(self, data: str) -> None:
        if "<" in data or ">" in data:
            raise ValueError("Unescaped '<' or '>' detected in Telegram HTML text node")


def validate_telegram_html(html_message: str) -> None:
    """
    Validate that `html_message` satisfies Telegram Bot API `parse_mode='HTML'` constraints:
      1. Total length `1 <= len(html_message) <= 4096`.
      2. Zero unescaped `&` entities.
      3. Only supported HTML tags (`b`, `i`, `code`, `pre`, `u`, `s`, `a`) and strictly balanced.
    """
    if not html_message or not html_message.strip():
        raise ValueError("Telegram HTML message cannot be empty.")
    if len(html_message) > MAX_TELEGRAM_HTML_LENGTH:
        raise ValueError(
            f"Telegram HTML message length ({len(html_message)}) exceeds {MAX_TELEGRAM_HTML_LENGTH} chars."
        )
    if _RAW_AMPERSAND_RE.search(html_message):
        raise ValueError("Unescaped '&' detected in Telegram HTML message.")

    stripped = re.sub(r"<[^>]+>", "", html_message)
    if "<" in stripped or ">" in stripped:
        raise ValueError("Malformed/unclosed '<' or '>' angle bracket in Telegram HTML message.")

    parser = _StrictTelegramHTMLParser()
    parser.feed(html_message)
    parser.close()
    if parser.stack:
        raise ValueError(f"Unclosed Telegram HTML tags remaining: {parser.stack}")


# =============================================================================
# Indonesian Telegram Alert Card Formatter
# =============================================================================


def _render_card_with_field_limit(
    portfolio: PortfolioEvaluationResult,
    *,
    is_test_alert: bool,
    max_field_chars: int,
) -> str:
    """Render Indonesian HTML card with bounded dynamic text field lengths."""
    if not portfolio.should_send_telegram or portfolio.primary_signal is None:
        raise ValueError(
            f"Cannot render Telegram alert card for non-sendable decision={portfolio.decision!r}"
        )

    primary = portfolio.primary_signal
    factors = primary.analysis_factors

    home_raw = _truncate_plain(factors.get("home_team") or "-", max_field_chars)
    away_raw = _truncate_plain(factors.get("away_team") or "-", max_field_chars)
    league_raw = _truncate_plain(factors.get("league_name") or "-", max_field_chars)
    country_raw = _truncate_plain(factors.get("country_name") or "", max(20, max_field_chars // 2))

    side = str(portfolio.predicted_side or primary.predicted_side).lower()
    picked_team_raw = home_raw if side == "home" else away_raw
    side_label = "Home" if side == "home" else "Away"
    opp_label = "Away" if side == "home" else "Home"

    picked_hdp = (
        portfolio.picked_side_handicap
        if portfolio.picked_side_handicap is not None
        else compute_picked_side_handicap(primary.line_at_trigger, side)
    )
    line_home = (
        portfolio.line_at_trigger_home
        if portfolio.line_at_trigger_home is not None
        else primary.line_at_trigger
    )
    odds_10m = (
        portfolio.odds_at_trigger
        if portfolio.odds_at_trigger is not None
        else primary.odds_at_trigger
    )

    main_10m = factors.get("pre_10m_main_line_home")
    bal_10m = str(factors.get("pre_10m_main_balance_label") or "-")
    main_path = str(factors.get("main_line_path") or "-")

    ko_str, day_id = _format_kickoff_wib_display(
        kickoff_wib=factors.get("kickoff_wib"),
        kickoff_ts=factors.get("kickoff_ts"),
        weekday_wib_id=factors.get("weekday_wib_id"),
    )
    day_type = str(factors.get("day_type") or "-")
    day_type_id = "Akhir Pekan" if day_type == "weekend" else ("Hari Kerja" if day_type == "normal_day" else day_type)

    traj_pick = factors.get("odds_trajectory_picked") or {}
    traj_opp = factors.get("odds_trajectory_opp") or {}
    o5 = float(traj_pick.get("5h") or 0.0)
    o1 = float(traj_pick.get("1h") or 0.0)
    o30 = traj_pick.get("30m")
    o10 = float(traj_pick.get("10m") or odds_10m)

    u5 = float(traj_opp.get("5h") or 0.0)
    u1 = float(traj_opp.get("1h") or 0.0)
    u10 = float(traj_opp.get("10m") or 0.0)

    d1 = float(factors.get("delta_5h_1h_picked") or 0.0)
    d2 = float(factors.get("delta_1h_10m_picked") or 0.0)
    dc = float(factors.get("delta_5h_10m_picked") or 0.0)
    opp_rise_cum = float(factors.get("delta_opp_rise_5h_10m") or 0.0)
    trig_pat = str(factors.get("drop_rise_pattern_trigger") or "-")

    m5 = factors.get("margin_pct_5h")
    m10 = factors.get("margin_pct_10m")
    dm_cum = factors.get("margin_delta_pp_cum")

    tier_badge = portfolio.tier_badge or str(factors.get("tier_label") or TIER_BADGE_MAIN_STAR)

    lines: List[str] = []
    if is_test_alert:
        lines.append("🧪 <b>[PESAN UJI COBA / TEST ALERT]</b>")

    if portfolio.decision == PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE:
        conf_title = (
            "DOUBLE CONFLUENCE" if len(portfolio.signals) == 2 else "TRIPLE CONFLUENCE"
        )
        lines.append(f"✨ <b>SINYAL PRE-MATCH (H-10M) — {conf_title}</b>")
    elif primary.rule_name == RULE_NAME_SNIPER_TB02_TB01:
        lines.append("🔥 <b>SINYAL PRE-MATCH (H-10M) — SNIPER</b>")
    else:
        lines.append("⭐ <b>SINYAL PRE-MATCH (H-10M) — UTAMA</b>")

    lines.append(f"🏷️ <b>Tier:</b> <code>{_esc(tier_badge)}</code>")
    if portfolio.experimental_warning:
        lines.append("⚠️ <b>Label:</b> <code>[EXPERIMENTAL - LOW SAMPLE]</code>")

    lines.append("")
    league_display = (
        f"{country_raw} — {league_raw}"
        if country_raw and country_raw.lower() not in league_raw.lower()
        else league_raw
    )
    lines.append(f"🏆 <b>Liga:</b> {_esc(league_display)}")
    lines.append(f"⚽ <b>Laga:</b> <b>{_esc(home_raw)}</b> vs <b>{_esc(away_raw)}</b>")
    lines.append(
        f"🕒 <b>Kickoff:</b> <code>{_esc(ko_str)}</code> WIB "
        f"({_esc(day_id)} · {_esc(day_type_id)} <code>{_esc(day_type)}</code>) | "
        f"ID: <code>{int(portfolio.const_id)}</code>"
    )

    lines.append("")
    lines.append(
        f"🎯 <b>Pilihan:</b> FOLLOW <b>{_esc(picked_team_raw)} ({_fmt_signed_hdp(picked_hdp)})</b> "
        f"@ <b>{odds_10m:.3f}</b> <i>(PRE_10M)</i>"
    )
    if main_10m is not None and abs(float(main_10m) - float(line_home)) > 1e-9:
        lines.append(
            f"📏 <b>Line Sinyal:</b> Home <code>{_fmt_signed_hdp(line_home)}</code> "
            f"| <b>Main 10M:</b> Home <code>{_fmt_signed_hdp(float(main_10m))}</code> "
            f"(<code>{_esc(bal_10m)}</code>)"
        )
    else:
        lines.append(
            f"📏 <b>Main Line 10M:</b> Home <code>{_fmt_signed_hdp(float(main_10m) if main_10m is not None else line_home)}</code> "
            f"(<code>{_esc(bal_10m)}</code>)"
        )
    lines.append(f"🧭 <b>Jalur Main Line (5H-&gt;1H-&gt;10M):</b> <code>{_esc(main_path)}</code>")

    lines.append("")
    o30_str = f" <i>(30M: {float(o30):.3f})</i>" if o30 is not None else ""
    lines.append(
        f"📉 <b>Odds {side_label} (5H-&gt;1H-&gt;10M):</b> "
        f"<code>{o5:.3f} -&gt; {o1:.3f} -&gt; {o10:.3f}</code>{o30_str}"
    )
    lines.append(
        f"   ↳ Δ Turun: Seg1 <code>{d1:+.3f}</code> | Seg2 <code>{d2:+.3f}</code> | Total <code>{dc:+.3f}</code>"
    )
    lines.append(
        f"📈 <b>Odds {opp_label} (Lawan):</b> "
        f"<code>{u5:.3f} -&gt; {u1:.3f} -&gt; {u10:.3f}</code> "
        f"(Naik: <code>{opp_rise_cum:+.3f}</code> | Pola: <code>{_esc(trig_pat)}</code>)"
    )
    if m5 is not None and m10 is not None and dm_cum is not None:
        lines.append(
            f"⚖️ <b>Margin Bandar:</b> <code>{float(m5):.2f}% -&gt; {float(m10):.2f}%</code> "
            f"(<code>{float(dm_cum):+.2f} pp</code>)"
        )

    rule_parts: List[str] = []
    for sig in portfolio.signals:
        subs = sig.analysis_factors.get("sub_triggers") or []
        if subs:
            rule_parts.append(f"{sig.rule_name}[{'+'.join(str(x) for x in subs)}]")
        else:
            rule_parts.append(sig.rule_name)

    lines.append("")
    lines.append(f"📋 <b>Aturan Aktif:</b> <code>{_esc(' + '.join(rule_parts))}</code>")

    hist = portfolio.historical_reference or factors.get("historical_reference") or {}
    eff_wr = hist.get("eff_wr_v1_v4_pct")
    n_dec = hist.get("n_decided_v1_v4")
    roi_pct = hist.get("roi_v1_v4_pct")
    ci = hist.get("wilson_95_ci_v1_v4_pct") or [None, None]
    if eff_wr is not None and n_dec is not None and roi_pct is not None and ci[0] is not None:
        lines.append(
            f"📊 <b>Ref Historis (ALL v1..v4):</b> EffWR <b>{float(eff_wr):.2f}%</b> "
            f"(n={int(n_dec)}, ROI <code>{float(roi_pct):+.2f}%</code>) | "
            f"95% CI: <code>[{float(ci[0]):.2f}%, {float(ci[1]):.2f}%]</code>"
        )
    note_id = hist.get("note_id")
    if note_id:
        lines.append(f"ℹ️ <i>{_esc(_truncate_plain(note_id, max_field_chars * 2))}</i>")

    if portfolio.shift_rebound_whipsaw_caution or (
        CAUTION_SHIFT_REBOUND_WHIPSAW in portfolio.advisory_cautions
    ):
        lines.append(
            f"🚨 <b>Peringatan:</b> <code>{CAUTION_SHIFT_REBOUND_WHIPSAW}</code> — "
            "Main line sempat bergeser lalu berbalik ke posisi awal pada H-10M (risiko whipsaw)."
        )
    if CAUTION_BALANCED_FLAT_VIG in portfolio.advisory_cautions:
        lines.append(
            f"💡 <b>Catatan:</b> <code>{CAUTION_BALANCED_FLAT_VIG}</code> — "
            "Pasar balanced tanpa kompresi vig &lt;-0.50 pp."
        )
    if CAUTION_EQUAL_SYM_TRIGGER in portfolio.advisory_cautions:
        lines.append(
            f"💡 <b>Catatan:</b> <code>{CAUTION_EQUAL_SYM_TRIGGER}</code> — "
            "Segmen pemicu simetris (|Δnaik - Δturun| &lt;= 0.01)."
        )

    return "\n".join(lines)


def format_prematch_alert_html(
    portfolio: PortfolioEvaluationResult,
    *,
    is_test_alert: bool = False,
) -> str:
    """
    Format a `PortfolioEvaluationResult` into a mobile-friendly Bahasa Indonesia
    Telegram HTML card (`<= 4096` chars, strict `html.escape` on all dynamic strings).
    """
    for max_field in (240, 120, 60, 30):
        rendered = _render_card_with_field_limit(
            portfolio,
            is_test_alert=is_test_alert,
            max_field_chars=max_field,
        )
        if len(rendered) <= MAX_TELEGRAM_HTML_LENGTH:
            validate_telegram_html(rendered)
            return rendered

    rendered = _render_card_with_field_limit(
        portfolio,
        is_test_alert=is_test_alert,
        max_field_chars=16,
    )
    validate_telegram_html(rendered)
    return rendered


# =============================================================================
# Indonesian Live Telegram Alert Card Formatter (Opsi B & Opsi D)
# =============================================================================


def _render_live_card_with_field_limit(
    portfolio: LivePortfolioEvaluationResult,
    *,
    is_test_alert: bool,
    max_field_chars: int,
) -> str:
    """Render Indonesian HTML card for Live Opsi B & Opsi D with bounded field lengths."""
    if not portfolio.should_send_telegram or portfolio.primary_signal is None:
        raise ValueError(
            f"Cannot render Live Telegram alert card for non-sendable decision={portfolio.decision!r}"
        )

    primary = portfolio.primary_signal
    factors = primary.analysis_factors

    home_raw = _truncate_plain(factors.get("home_team") or "-", max_field_chars)
    away_raw = _truncate_plain(factors.get("away_team") or "-", max_field_chars)
    league_raw = _truncate_plain(factors.get("league_name") or "-", max_field_chars)
    country_raw = _truncate_plain(factors.get("country_name") or "", max(20, max_field_chars // 2))

    side = str(portfolio.predicted_side or primary.predicted_side).lower()
    picked_team_raw = home_raw if side == "home" else away_raw

    line_home = (
        portfolio.line_at_trigger_home
        if portfolio.line_at_trigger_home is not None
        else float(primary.line_at_trigger)
    )
    picked_hdp = (
        portfolio.picked_side_handicap
        if portfolio.picked_side_handicap is not None
        else compute_picked_side_handicap(line_home, side)
    )
    odds_trig = (
        portfolio.odds_at_trigger
        if portfolio.odds_at_trigger is not None
        else float(primary.odds_at_trigger)
    )

    guardrails = portfolio.execution_guardrails or compute_execution_price_guardrails(
        picked_side_handicap=picked_hdp,
        odds_at_trigger=odds_trig,
        primary_rule_name=primary.rule_name,
    )

    cp_tag = str(portfolio.checkpoint_tag or primary.triggered_checkpoint)
    sh = portfolio.score_home if portfolio.score_home is not None else int(factors.get("score_home") or 0)
    sa = portfolio.score_away if portfolio.score_away is not None else int(factors.get("score_away") or 0)
    match_min = portfolio.match_minute if portfolio.match_minute is not None else factors.get("match_minute")
    min_disp = f"{int(match_min)}'" if match_min is not None else "Live"

    ko_str, day_id = _format_kickoff_wib_display(
        kickoff_wib=factors.get("kickoff_wib"),
        kickoff_ts=factors.get("kickoff_ts"),
        weekday_wib_id=factors.get("weekday_wib_id"),
    )
    day_type = str(factors.get("day_type") or "-")
    day_type_id = (
        "Akhir Pekan"
        if day_type == "weekend"
        else ("Hari Kerja" if day_type == "normal_day" else day_type)
    )

    has_s06 = RULE_NAME_LIVE_S06 in portfolio.triggered_rules
    matched_options = list(
        portfolio.matched_options
        or ([OPTION_OPSI_D, OPTION_OPSI_B] if has_s06 else [OPTION_OPSI_B])
    )
    is_confluence = portfolio.decision == PORTFOLIO_DECISION_SAME_SIDE_CONFLUENCE

    lines: List[str] = []
    if is_test_alert:
        lines.append("🧪 <b>[PESAN UJI COBA LIVE / TEST ALERT]</b>")

    # Block 1: Header, Option Badge, Tier, & Honest QA Label
    if is_confluence:
        lines.append(
            f"✨ <b>LIVE DOUBLE CONFLUENCE [OPSI D &amp; B]</b> 💎 "
            f"<i>({_esc(cp_tag)} · {_esc(min_disp)})</i>"
        )
    elif has_s06:
        lines.append(
            f"💎 <b>LIVE ULTRA-SNIPER [OPSI D &amp; B] — BUY THE DIP "
            f"({_esc(cp_tag)} · {_esc(min_disp)})</b>"
        )
    elif primary.rule_name == RULE_NAME_LIVE_M03:
        lines.append(
            f"🔥 <b>LIVE ELITE SNIPER [OPSI B] — FADE DISLOKASI "
            f"({_esc(cp_tag)} · {_esc(min_disp)})</b>"
        )
    else:
        lines.append(
            f"🔥 <b>LIVE ELITE SNIPER [OPSI B] — FADE DISLOKASI PASCA-GOL "
            f"({_esc(cp_tag)} · {_esc(min_disp)})</b>"
        )

    tier_badge = portfolio.tier_badge or str(factors.get("tier_label") or primary.rule_name)
    lines.append(f"🏷️ <b>Tier:</b> <code>{_esc(tier_badge)}</code>")

    label_tags: List[str] = []
    if is_confluence:
        label_tags.extend(["LOW SAMPLE", "CONFLUENCE N=2", "LATENCY SENSITIVE POST-GOAL"])
    elif has_s06:
        label_tags.append("LOW SAMPLE")
        if portfolio.sub_triggers:
            label_tags.append("REFINED FILTER")
        label_tags.append("LATENCY SENSITIVE POST-GOAL")
    elif primary.rule_name == RULE_NAME_LIVE_M03:
        label_tags.extend(["REFINED FILTER", "EXPLORATORY DATA-MINED", "HUMAN-STABLE"])
    else:
        label_tags.extend(
            ["LOW SAMPLE OOS", "REFINED FILTER", "EXPLORATORY DATA-MINED", "LATENCY SENSITIVE POST-GOAL"]
        )
    lines.append(f"⚠️ <b>Label:</b> <code>[{_esc(' · '.join(label_tags))}]</code>")

    # Block 2: Match Identity & Live Status
    lines.append("")
    league_display = (
        f"{country_raw} — {league_raw}"
        if country_raw and country_raw.lower() not in league_raw.lower()
        else league_raw
    )
    lines.append(f"🏆 <b>Liga:</b> {_esc(league_display)}")
    lines.append(f"⚽ <b>Laga:</b> <b>{_esc(home_raw)}</b> vs <b>{_esc(away_raw)}</b>")
    lines.append(
        f"⏱️ <b>Status Live:</b> Skor <b>{sh}-{sa}</b> (Menit <code>{_esc(min_disp)}</code>) | "
        f"ID: <code>{int(portfolio.const_id)}</code>"
    )
    lines.append(
        f"🕒 <b>Kickoff:</b> <code>{_esc(ko_str)}</code> WIB "
        f"({_esc(day_id)} · {_esc(day_type_id)} <code>{_esc(day_type)}</code>)"
    )

    # Block 3: Pick (or Anti-Contradiction Wait Guard) & Live Line / Dislocation Formula A
    lines.append("")
    if guardrails.trigger_below_ideal_floor:
        lines.append(
            f"⏸️ <b>Aksi:</b> <b>TUNGGU ODDS NAIK &gt;= {guardrails.min_acceptable_odds:.2f}</b> "
            f"pada <b>{_esc(picked_team_raw)} ({_fmt_signed_hdp(picked_hdp)})</b> "
            f"<i>(Trigger @{odds_trig:.3f} sedang di bawah lantai kelayakan "
            f"{guardrails.min_acceptable_odds:.2f}!)</i>"
        )
    else:
        lines.append(
            f"🎯 <b>Pilihan:</b> FOLLOW <b>{_esc(picked_team_raw)} ({_fmt_signed_hdp(picked_hdp)})</b> "
            f"@ <b>{odds_trig:.3f}</b> <i>({_esc(cp_tag)})</i>"
        )

    market_source = str(factors.get("market_source") or "std_hdp")
    margin_pct = factors.get("live_margin_pct")
    margin_tier = str(factors.get("live_margin_tier") or "-")
    pre10_line = factors.get("pre_10m_main_line_home")
    pre10_bal = str(factors.get("pre_10m_main_balance_label") or "-")
    margin_str = f"{float(margin_pct):.2f}%" if margin_pct is not None else "-"
    lines.append(
        f"📏 <b>Line Live:</b> Home <code>{_fmt_signed_hdp(line_home)}</code> "
        f"(<code>{_esc(market_source)}</code> · vig <code>{_esc(margin_str)} [{_esc(margin_tier)}]</code>) | "
        f"<b>Main 10M:</b> Home <code>{_fmt_signed_hdp(pre10_line)}</code> (<code>{_esc(pre10_bal)}</code>)"
    )

    l_rem = factors.get("live_rest_of_match_line_home")
    l_exp = factors.get("expected_rem_line_linear_home")
    disloc_h = factors.get("line_dislocation_home")
    tau = factors.get("rem_time_fraction")
    if l_rem is not None and l_exp is not None and disloc_h is not None and tau is not None:
        lines.append(
            f"📐 <b>Dislokasi Formula A:</b> RoM <code>{_fmt_signed_4dp(l_rem)}</code> vs "
            f"Exp <code>{_fmt_signed_4dp(l_exp)}</code> "
            f"(ΔDisloc Home: <code>{_fmt_signed_4dp(disloc_h)}</code> | τ=<code>{float(tau):.4f}</code>)"
        )
    elif l_rem is not None and tau is not None:
        lines.append(
            f"📐 <b>Dislokasi Formula A:</b> RoM <code>{_fmt_signed_4dp(l_rem)}</code> "
            f"(PRE_10M tidak tersedia | τ=<code>{float(tau):.4f}</code>)"
        )

    # Block 4: 3-Zone Execution Price Guardrails
    lines.append("")
    lines.append("🛡️ <b>Pagar Harga Eksekusi (Wajib Disiplin):</b>")
    lines.append(
        f"   • <b>Zona Ideal (Line &gt;= {_fmt_signed_hdp(guardrails.picked_side_handicap)}):</b> "
        f"Ambil jika odds <b>&gt;= {guardrails.min_acceptable_odds:.2f}</b>"
    )
    lines.append(
        f"   • <b>Batas Geser -0.25 (Line {_fmt_signed_hdp(guardrails.min_acceptable_picked_handicap)}):</b> "
        f"Hanya ambil jika kompensasi odds <b>&gt;= {guardrails.min_odds_at_min_line:.2f}</b>"
    )
    lines.append(
        f"   • 🛑 <b>HARD STOP (JANGAN AMBIL):</b> Jika line "
        f"<b>&lt;= {_fmt_signed_hdp(guardrails.hard_stop_picked_handicap)}</b> "
        f"(geser &gt;= 0.50 bola) ATAU odds di bawah batas zona!"
    )

    # Block 5: Continuity Blocks (`PRE_10M` & `LIVE_M20`)
    pm_ctx = portfolio.prematch_alert_context or {}
    pm_rules = [str(r) for r in (pm_ctx.get("rules") or factors.get("prematch_alert_rules") or []) if r]
    pm_rules_str = " + ".join(pm_rules) if pm_rules else "PRE_10M"
    pm_side = pm_ctx.get("side") or factors.get("prematch_alert_side")
    pm_side_label = "Home" if pm_side == "home" else ("Away" if pm_side == "away" else "-")
    pm_line_h = pm_ctx.get("line_at_trigger_home")
    if pm_line_h is None:
        pm_line_h = factors.get("prematch_line_at_trigger_home")
    pm_picked_hdp = (
        compute_picked_side_handicap(float(pm_line_h), str(pm_side))
        if pm_line_h is not None and pm_side in ("home", "away")
        else None
    )

    continuity_lines: List[str] = []
    if portfolio.prematch_continuity == "SAME_SIDE_BUY_THE_DIP":
        hdp_bit = f" <code>{_fmt_signed_hdp(pm_picked_hdp)}</code>" if pm_picked_hdp is not None else ""
        continuity_lines.append(
            f"🔗 <b>Konteks Pre-Match (H-10M):</b> Searah <code>{_esc(pm_rules_str)}</code> "
            f"({pm_side_label}{hdp_bit}) -&gt; Tertinggal <code>{sh}-{sa}</code> (Buy the Dip)"
        )
    elif portfolio.prematch_continuity == "SAME_SIDE":
        continuity_lines.append(
            f"🔗 <b>Konteks Pre-Match (H-10M):</b> Searah sinyal <code>{_esc(pm_rules_str)}</code> "
            f"({pm_side_label})"
        )
    elif (
        portfolio.prematch_continuity == "OPPOSITE_SIDE"
        or CAUTION_OPPOSITE_TO_PREMATCH_ALERT in portfolio.advisory_cautions
    ):
        continuity_lines.append(
            f"🚨 <b>PERINGATAN BERLAWANAN ARAH PRE-MATCH ALERT (H-10M):</b> "
            f"<code>{CAUTION_OPPOSITE_TO_PREMATCH_ALERT}</code> — Sebelumnya "
            f"<code>{_esc(pm_rules_str)}</code> memilih <b>{_esc(pm_side_label)}</b>; "
            f"sinyal Live ini mem-fade dislokasi ke arah sebaliknya (kelola eksposur ketat)!"
        )

    prior_m20 = portfolio.prior_live_m20_alert
    if isinstance(prior_m20, Mapping) and prior_m20.get("predicted_side") in ("home", "away"):
        m20_rules = " + ".join(str(r) for r in (prior_m20.get("rules") or [RULE_NAME_LIVE_M03]))
        m20_side = str(prior_m20["predicted_side"])
        m20_side_label = "Home" if m20_side == "home" else "Away"
        m20_hdp = prior_m20.get("picked_side_handicap")
        m20_odds = prior_m20.get("odds_at_trigger")
        m20_price = (
            f"{m20_side_label} <code>{_fmt_signed_hdp(float(m20_hdp))} @ {float(m20_odds):.3f}</code>"
            if m20_hdp is not None and m20_odds is not None
            else m20_side_label
        )
        if (
            portfolio.prior_live_m20_continuity == "OPPOSITE_SIDE"
            or CAUTION_OPPOSITE_TO_PRIOR_M20 in portfolio.advisory_cautions
        ):
            continuity_lines.append(
                f"⚠️ <b>PERINGATAN PEMBALIKAN ARAH DARI LIVE_M20:</b> "
                f"<code>{CAUTION_OPPOSITE_TO_PRIOR_M20}</code> — Sebelumnya "
                f"<code>{_esc(m20_rules)}</code> di <code>{LIVE_ALERT_CHECKPOINT_M20}</code> "
                f"memilih {m20_price}. <i>Opsi B: JANGAN tambah eksposur baru secara membabi-buta!</i>"
            )
        else:
            continuity_lines.append(
                f"🔄 <b>Konteks Lintas-Checkpoint (Sinyal ke-2 Searah):</b> Sebelumnya "
                f"<code>{_esc(m20_rules)}</code> di <code>{LIVE_ALERT_CHECKPOINT_M20}</code> "
                f"({m20_price}). <i>Opsi B: batasi add-on maks +0.5u (total 1.0u-1.5u/laga); "
                f"Opsi D: entri pertama penuh (1.0u).</i>"
            )

    if continuity_lines:
        lines.append("")
        lines.extend(continuity_lines)

    # Footer: Active Rules, Matched Options, & Honest Historical Reference
    rule_parts: List[str] = []
    for sig in portfolio.signals:
        subs = sig.analysis_factors.get("sub_triggers") or []
        if subs:
            rule_parts.append(f"{sig.rule_name}[{'+'.join(str(x) for x in subs)}]")
        else:
            rule_parts.append(sig.rule_name)

    lines.append("")
    lines.append(
        f"📋 <b>Aturan Aktif:</b> <code>{_esc(' + '.join(rule_parts))}</code> | "
        f"<b>Opsi:</b> <code>{_esc(', '.join(matched_options))}</code>"
    )

    hist = portfolio.historical_reference or factors.get("historical_reference") or {}
    if is_confluence:
        s06_ref = HISTORICAL_LIVE_RULE_BENCHMARKS[RULE_NAME_LIVE_S06]
        m02_ref = HISTORICAL_LIVE_RULE_BENCHMARKS[RULE_NAME_LIVE_M02]
        ci_c = hist.get("wilson_95_ci_all_pct") or [34.24, 100.0]
        lines.append(
            f"📊 <b>Ref Historis (ALL N=2.205):</b> Konfluensi <b>{float(hist.get('eff_wr_all_pct', 100.0)):.2f}%</b> "
            f"(n={int(hist.get('n_decided_all', 2))}, ROI <code>{float(hist.get('roi_all_pct', 89.5)):+.2f}%</code>, "
            f"95% CI <code>[{float(ci_c[0]):.2f}%, {float(ci_c[1]):.2f}%]</code>)"
        )
        lines.append(
            f"   ↳ S06: ALL <b>{s06_ref['eff_wr_all_pct']:.2f}%</b> (n={s06_ref['n_decided_all']}, "
            f"Holdout OOS <code>{s06_ref['holdout_oos']['eff_wr_pct']:.2f}%</code>, "
            f"Pure Post-v3 OOS <code>{s06_ref['pure_post_v3_oos']['eff_wr_pct']:.2f}%</code>) | "
            f"M02: ALL <b>{m02_ref['eff_wr_all_pct']:.2f}%</b> (n={m02_ref['n_decided_all']}, "
            f"Holdout OOS <code>{m02_ref['holdout_oos']['eff_wr_pct']:.2f}%</code>, "
            f"Pure Post-v3 OOS <code>{m02_ref['pure_post_v3_oos']['eff_wr_pct']:.2f}%</code>)"
        )
    elif hist:
        ci = hist.get("wilson_95_ci_all_pct") or [0.0, 0.0]
        ho = hist.get("holdout_oos") or {}
        pv3 = hist.get("pure_post_v3_oos") or {}
        lines.append(
            f"📊 <b>Ref Historis (ALL N=2.205):</b> EffWR <b>{float(hist.get('eff_wr_all_pct', 0.0)):.2f}%</b> "
            f"(n={int(hist.get('n_decided_all', 0))}, ROI <code>{float(hist.get('roi_all_pct', 0.0)):+.2f}%</code>, "
            f"95% CI <code>[{float(ci[0]):.2f}%, {float(ci[1]):.2f}%]</code>)"
        )
        oos_line = (
            f"   ↳ Holdout OOS: <b>{float(ho.get('eff_wr_pct', 0.0)):.2f}%</b> "
            f"(n={int(ho.get('n_decided', 0))}, ROI <code>{float(ho.get('roi_pct', 0.0)):+.2f}%</code>) | "
            f"Pure Post-v3 OOS: <b>{float(pv3.get('eff_wr_pct', 0.0)):.2f}%</b> "
            f"(n={int(pv3.get('n_decided', 0))}, ROI <code>{float(pv3.get('roi_pct', 0.0)):+.2f}%</code>)"
        )
        parent_name = hist.get("parent_rule_name")
        parent_wr = hist.get("parent_eff_wr_all_pct")
        parent_n = hist.get("parent_n_decided_all")
        if parent_name and parent_wr is not None and parent_n is not None:
            oos_line += f" | Induk {_esc(parent_name)}: <b>{float(parent_wr):.2f}%</b> (n={int(parent_n)})"
        lines.append(oos_line)

    note_id = hist.get("note_id")
    if note_id:
        lines.append(f"ℹ️ <i>{_esc(_truncate_plain(note_id, max_field_chars * 2))}</i>")

    return "\n".join(lines)


def format_live_alert_html(
    portfolio: LivePortfolioEvaluationResult,
    *,
    is_test_alert: bool = False,
) -> str:
    """
    Format a `LivePortfolioEvaluationResult` into a mobile-friendly Bahasa Indonesia
    Telegram HTML card (`<= 4096` chars, strict `html.escape` on all dynamic strings).
    """
    for max_field in (240, 120, 60, 30):
        rendered = _render_live_card_with_field_limit(
            portfolio,
            is_test_alert=is_test_alert,
            max_field_chars=max_field,
        )
        if len(rendered) <= MAX_TELEGRAM_HTML_LENGTH:
            validate_telegram_html(rendered)
            return rendered

    rendered = _render_live_card_with_field_limit(
        portfolio,
        is_test_alert=is_test_alert,
        max_field_chars=16,
    )
    validate_telegram_html(rendered)
    return rendered


# Alias matching stage-4 integration naming convention
format_live_portfolio_telegram_html = format_live_alert_html


def format_zeus_token_alert_html(
    api_url: str,
    reason: str,
    detected_at_utc: Optional[datetime] = None,
) -> str:
    """
    Format a concise operational Telegram HTML alert when `ZEUS_TOKEN` returns
    `UNAUTHENTICATED` (never includes secret token values).
    """
    ts_utc = (detected_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ts_wib = ts_utc.astimezone(_WIB_TZ)
    day_name = _WIB_DAY_NAMES_ID[ts_wib.weekday()]
    clean_url = _truncate_plain(str(api_url or "https://queennew-prod.llkkbbzz22.com/api"), 160)
    clean_reason = _truncate_plain(str(reason or "UNAUTHENTICATED"), 220)

    rendered = "\n".join(
        [
            "🔑 <b>PERINGATAN OPERASIONAL: ZEUS_TOKEN PUTUS (UNAUTHENTICATED)</b>",
            "",
            f"🕒 <b>Waktu Deteksi:</b> <code>{ts_wib.strftime('%Y-%m-%d %H:%M:%S')}</code> WIB ({_esc(day_name)})",
            f"🌐 <b>Endpoint Zeus:</b> <code>{_esc(clean_url)}</code>",
            f"⚠️ <b>Detail:</b> <code>{_esc(clean_reason)}</code>",
            "",
            "ℹ️ <b>Status Bot:</b> Pengumpulan data <b>1xBet</b> dan alert sinyal 1xBet tetap berjalan normal tanpa gangguan.",
            "🛠️ <b>Tindakan:</b> Login ulang ke situs Zeus di browser (via Wi-Fi), salin <code>token</code> terbaru dari tab Network ke <code>.env</code> (<code>ZEUS_TOKEN=...</code>), lalu restart daemon.",
        ]
    )
    validate_telegram_html(rendered)
    return rendered


# =============================================================================
# Pure Stdlib Telegram Bot API HTTP Client
# =============================================================================


@dataclass(frozen=True)
class TelegramSendResult:
    """Structured delivery outcome from `TelegramNotifier` (never raises to caller)."""

    sent: bool
    dry_run: bool = False
    status_code: Optional[int] = None
    message_id: Optional[int] = None
    chat_id: Optional[str] = None
    sent_at: Optional[str] = None
    attempts: int = 0
    error: Optional[str] = None


@dataclass(frozen=True)
class TelegramChatCandidate:
    """Discovered chat/group/channel entry extracted from `getUpdates` for `.env` setup."""

    chat_id: str
    chat_type: str
    title_or_name: str
    username: Optional[str] = None
    thread_id: Optional[int] = None
    last_message_preview: str = ""
    last_update_id: int = 0


class TelegramNotifier:
    """
    Fault-tolerant Telegram Bot API client using stdlib `urllib.request`.

    Retry & Timeout Contract (`03_validasi_qa.md` §10.4 Mandate 1 & 10):
      - `timeout_sec` strictly clamped to `<= 8.0` seconds.
      - HTTP `400` / `401` / `403` / `404`: `0` retries (immediate clean warning log).
      - HTTP `429` / `5xx` / network `URLError` / timeout: max `1` lightweight retry (`<= 1.5s`).
      - Empty token or chat_id or `enabled=False`: graceful dry-run (`sent=False, dry_run=True`).
    """

    def __init__(
        self,
        bot_token: str = "",
        chat_id: str = "",
        thread_id: Optional[int] = None,
        enabled: bool = True,
        timeout_sec: float = 8.0,
        max_retries: int = 1,
        max_retry_delay_sec: float = 1.5,
        urlopen_fn: Optional[Callable[..., Any]] = None,
        sleep_fn: Optional[Callable[[float], None]] = None,
    ) -> None:
        self.bot_token = (bot_token or "").strip()
        self.chat_id = str(chat_id or "").strip()
        self.thread_id = int(thread_id) if thread_id is not None else None
        self.enabled = bool(enabled)
        self.timeout_sec = min(MAX_HTTP_TIMEOUT_SEC, max(1.0, float(timeout_sec)))
        self.max_retries = max(0, min(1, int(max_retries)))
        self.max_retry_delay_sec = min(MAX_RETRY_DELAY_SEC, max(0.05, float(max_retry_delay_sec)))
        self._urlopen = urlopen_fn if urlopen_fn is not None else urllib.request.urlopen
        self._sleep = sleep_fn if sleep_fn is not None else time.sleep

    @classmethod
    def from_config(cls, config: AppConfig) -> "TelegramNotifier":
        """Build `TelegramNotifier` directly from `AppConfig`."""
        return cls(
            bot_token=config.telegram_bot_token,
            chat_id=config.telegram_chat_id,
            thread_id=config.telegram_thread_id,
            enabled=config.telegram_alerts_enabled,
            timeout_sec=config.telegram_timeout_sec,
        )

    @property
    def is_ready(self) -> bool:
        """Return `True` when alerts are enabled AND both `bot_token` and `chat_id` are non-empty."""
        return bool(self.enabled and self.bot_token and self.chat_id)

    def _build_api_url(self, method: str) -> str:
        return f"{TELEGRAM_API_BASE_URL}/bot{self.bot_token}/{method.lstrip('/')}"

    def _extract_retry_delay(self, error_body: str) -> float:
        """Extract `parameters.retry_after` from HTTP 429 JSON if present, bounded to `<= 1.5s`."""
        try:
            parsed = json.loads(error_body)
            params = parsed.get("parameters") if isinstance(parsed, dict) else None
            if isinstance(params, dict) and params.get("retry_after") is not None:
                val = float(params["retry_after"])
                if val > 0:
                    return min(self.max_retry_delay_sec, val)
        except Exception:
            pass
        return min(self.max_retry_delay_sec, 0.8)

    def send_html_message(
        self,
        html_text: str,
        *,
        chat_id: Optional[str] = None,
        thread_id: Optional[int] = None,
    ) -> TelegramSendResult:
        """
        Send an HTML message to Telegram synchronously (`parse_mode='HTML'`).
        Never raises exceptions to caller; returns `TelegramSendResult`.
        """
        target_chat = str(chat_id if chat_id is not None else self.chat_id).strip()
        target_thread = thread_id if thread_id is not None else self.thread_id

        if not self.enabled or not self.bot_token or not target_chat:
            return TelegramSendResult(
                sent=False,
                dry_run=True,
                chat_id=target_chat or None,
                attempts=0,
                error=None,
            )

        try:
            validate_telegram_html(html_text)
        except ValueError as val_exc:
            logger.warning("Telegram HTML validation failed before send: %s", val_exc)
            return TelegramSendResult(
                sent=False,
                dry_run=False,
                chat_id=target_chat,
                attempts=0,
                error=f"html_validation_error: {val_exc}",
            )

        payload: Dict[str, Any] = {
            "chat_id": target_chat,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if target_thread is not None:
            payload["message_thread_id"] = int(target_thread)

        body_bytes = json.dumps(payload).encode("utf-8")
        url = self._build_api_url("sendMessage")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        total_allowed_attempts = 1 + self.max_retries
        last_status: Optional[int] = None
        last_error: str = "unknown_telegram_error"

        for attempt in range(1, total_allowed_attempts + 1):
            req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")
            try:
                with self._urlopen(req, timeout=self.timeout_sec) as resp:
                    status_code = int(getattr(resp, "status", 200) or 200)
                    raw_resp = resp.read().decode("utf-8", errors="replace")
                parsed_resp = json.loads(raw_resp) if raw_resp.strip() else {}
                if isinstance(parsed_resp, dict) and parsed_resp.get("ok") is True:
                    result_obj = parsed_resp.get("result") or {}
                    msg_id = (
                        int(result_obj["message_id"])
                        if isinstance(result_obj, dict) and result_obj.get("message_id") is not None
                        else None
                    )
                    return TelegramSendResult(
                        sent=True,
                        dry_run=False,
                        status_code=status_code,
                        message_id=msg_id,
                        chat_id=target_chat,
                        sent_at=datetime.now(timezone.utc).isoformat(),
                        attempts=attempt,
                        error=None,
                    )

                desc = (
                    str(parsed_resp.get("description") or raw_resp)
                    if isinstance(parsed_resp, dict)
                    else raw_resp
                )
                last_status = status_code
                last_error = _redact_token(f"telegram_api_not_ok: {desc}", self.bot_token)
                logger.warning("Telegram sendMessage returned ok=false: %s", last_error)
                return TelegramSendResult(
                    sent=False,
                    dry_run=False,
                    status_code=last_status,
                    chat_id=target_chat,
                    attempts=attempt,
                    error=last_error,
                )

            except urllib.error.HTTPError as http_exc:
                code = int(http_exc.code)
                last_status = code
                try:
                    err_body = http_exc.read().decode("utf-8", errors="replace")
                except Exception:
                    err_body = str(http_exc)
                finally:
                    try:
                        http_exc.close()
                    except Exception:
                        pass

                safe_body = _redact_token(err_body.strip() or str(http_exc), self.bot_token)
                last_error = f"HTTP {code}: {safe_body[:300]}"

                # Mandate #1 & #10: HTTP 400 / 401 / 403 / 4xx (except 429) -> 0 retries!
                is_retryable_http = code == 429 or (500 <= code <= 599)
                if not is_retryable_http or attempt >= total_allowed_attempts:
                    logger.warning(
                        "Telegram sendMessage failed (status=%d, attempt=%d/%d, retryable=%s): %s",
                        code,
                        attempt,
                        total_allowed_attempts,
                        is_retryable_http,
                        last_error,
                    )
                    return TelegramSendResult(
                        sent=False,
                        dry_run=False,
                        status_code=code,
                        chat_id=target_chat,
                        attempts=attempt,
                        error=last_error,
                    )

                delay = self._extract_retry_delay(err_body) if code == 429 else min(0.8, self.max_retry_delay_sec)
                logger.info(
                    "Telegram transient HTTP %d (attempt %d/%d); retrying in %.2fs...",
                    code,
                    attempt,
                    total_allowed_attempts,
                    delay,
                )
                self._sleep(delay)

            except (urllib.error.URLError, TimeoutError, socket.timeout, OSError) as net_exc:
                safe_msg = _redact_token(str(net_exc), self.bot_token)
                last_error = f"network_error: {safe_msg[:300]}"
                if attempt >= total_allowed_attempts:
                    logger.warning(
                        "Telegram sendMessage network/timeout failure (attempt=%d/%d): %s",
                        attempt,
                        total_allowed_attempts,
                        last_error,
                    )
                    return TelegramSendResult(
                        sent=False,
                        dry_run=False,
                        status_code=last_status,
                        chat_id=target_chat,
                        attempts=attempt,
                        error=last_error,
                    )
                delay = min(0.8, self.max_retry_delay_sec)
                logger.info(
                    "Telegram network/timeout error (attempt %d/%d); retrying in %.2fs...",
                    attempt,
                    total_allowed_attempts,
                    delay,
                )
                self._sleep(delay)

            except Exception as unexpected_exc:
                safe_msg = _redact_token(str(unexpected_exc), self.bot_token)
                last_error = f"unexpected_error: {safe_msg[:300]}"
                logger.warning("Telegram unexpected send error: %s", last_error)
                return TelegramSendResult(
                    sent=False,
                    dry_run=False,
                    status_code=last_status,
                    chat_id=target_chat,
                    attempts=attempt,
                    error=last_error,
                )

        return TelegramSendResult(
            sent=False,
            dry_run=False,
            status_code=last_status,
            chat_id=target_chat,
            attempts=total_allowed_attempts,
            error=last_error,
        )

    def send_portfolio_alert(
        self,
        portfolio: PortfolioEvaluationResult,
        *,
        is_test_alert: bool = False,
    ) -> TelegramSendResult:
        """
        Format and send at most 1 Telegram HTML alert for `portfolio`, stamping
        delivery status onto `portfolio.signals[*].analysis_factors`.
        """
        if not portfolio.should_send_telegram or portfolio.primary_signal is None:
            portfolio.apply_telegram_delivery_metadata(telegram_sent=False)
            return TelegramSendResult(sent=False, dry_run=True, attempts=0)

        try:
            html_card = format_prematch_alert_html(portfolio, is_test_alert=is_test_alert)
        except Exception as fmt_exc:
            err_str = f"format_error: {fmt_exc}"
            logger.warning("Failed formatting Telegram alert for const_id=%d: %s", portfolio.const_id, err_str)
            portfolio.apply_telegram_delivery_metadata(
                telegram_sent=False,
                telegram_error=err_str,
            )
            return TelegramSendResult(sent=False, dry_run=False, attempts=0, error=err_str)

        res = self.send_html_message(html_card)
        portfolio.apply_telegram_delivery_metadata(
            telegram_sent=res.sent,
            telegram_message_id=res.message_id,
            telegram_chat_id=res.chat_id,
            telegram_sent_at=res.sent_at,
            telegram_error=res.error,
        )
        return res

    async def send_html_message_async(
        self,
        html_text: str,
        *,
        chat_id: Optional[str] = None,
        thread_id: Optional[int] = None,
    ) -> TelegramSendResult:
        """Non-blocking async wrapper running `send_html_message` inside `asyncio.to_thread`."""
        return await asyncio.to_thread(
            self.send_html_message,
            html_text,
            chat_id=chat_id,
            thread_id=thread_id,
        )

    async def send_portfolio_alert_async(
        self,
        portfolio: PortfolioEvaluationResult,
        *,
        is_test_alert: bool = False,
    ) -> TelegramSendResult:
        """Non-blocking async wrapper running `send_portfolio_alert` inside `asyncio.to_thread`."""
        return await asyncio.to_thread(
            self.send_portfolio_alert,
            portfolio,
            is_test_alert=is_test_alert,
        )

    def send_live_portfolio_alert(
        self,
        portfolio: LivePortfolioEvaluationResult,
        *,
        is_test_alert: bool = False,
    ) -> TelegramSendResult:
        """
        Format and send at most 1 Telegram HTML alert for a Live checkpoint portfolio,
        stamping delivery metadata onto `portfolio.signals[*].analysis_factors`.
        """
        if not portfolio.should_send_telegram or portfolio.primary_signal is None:
            portfolio.apply_telegram_delivery_metadata(telegram_sent=False)
            return TelegramSendResult(sent=False, dry_run=True, attempts=0)

        try:
            html_card = format_live_alert_html(portfolio, is_test_alert=is_test_alert)
        except Exception as fmt_exc:
            err_str = f"format_error: {fmt_exc}"
            logger.warning(
                "Failed formatting Live Telegram alert for const_id=%d (%s): %s",
                portfolio.const_id,
                portfolio.checkpoint_tag,
                err_str,
            )
            portfolio.apply_telegram_delivery_metadata(
                telegram_sent=False,
                telegram_error=err_str,
            )
            return TelegramSendResult(sent=False, dry_run=False, attempts=0, error=err_str)

        res = self.send_html_message(html_card)
        portfolio.apply_telegram_delivery_metadata(
            telegram_sent=res.sent,
            telegram_message_id=res.message_id,
            telegram_chat_id=res.chat_id,
            telegram_sent_at=res.sent_at,
            telegram_error=res.error,
        )
        return res

    async def send_live_portfolio_alert_async(
        self,
        portfolio: LivePortfolioEvaluationResult,
        *,
        is_test_alert: bool = False,
    ) -> TelegramSendResult:
        """Non-blocking async wrapper running `send_live_portfolio_alert` inside `asyncio.to_thread`."""
        return await asyncio.to_thread(
            self.send_live_portfolio_alert,
            portfolio,
            is_test_alert=is_test_alert,
        )

    def send_zeus_token_alert(
        self,
        *,
        api_url: str,
        reason: str,
        detected_at_utc: Optional[datetime] = None,
    ) -> TelegramSendResult:
        """Send an operational HTML notice to Telegram when `ZEUS_TOKEN` expires/is kicked."""
        try:
            html_card = format_zeus_token_alert_html(
                api_url=api_url,
                reason=reason,
                detected_at_utc=detected_at_utc,
            )
        except Exception as fmt_exc:
            err_str = f"format_error: {fmt_exc}"
            logger.warning("Failed formatting Zeus token alert HTML: %s", err_str)
            return TelegramSendResult(sent=False, dry_run=False, attempts=0, error=err_str)
        return self.send_html_message(html_card)

    async def send_zeus_token_alert_async(
        self,
        *,
        api_url: str,
        reason: str,
        detected_at_utc: Optional[datetime] = None,
    ) -> TelegramSendResult:
        """Non-blocking async wrapper for `send_zeus_token_alert`."""
        return await asyncio.to_thread(
            self.send_zeus_token_alert,
            api_url=api_url,
            reason=reason,
            detected_at_utc=detected_at_utc,
        )

    # -------------------------------------------------------------------------
    # Onboarding / Inspection Helpers (`getMe` & `getUpdates` for `--get-chat-id`)
    # -------------------------------------------------------------------------

    def fetch_bot_identity(self) -> Dict[str, Any]:
        """Call Telegram `getMe` to verify `TELEGRAM_BOT_TOKEN` and return bot metadata."""
        if not self.bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN masih kosong.")
        url = self._build_api_url("getMe")
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        try:
            with self._urlopen(req, timeout=self.timeout_sec) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", errors="replace")
            finally:
                exc.close()
            raise RuntimeError(
                _redact_token(f"Telegram getMe HTTP {exc.code}: {body}", self.bot_token)
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                _redact_token(f"Telegram getMe gagal: {exc}", self.bot_token)
            ) from exc

        if not isinstance(payload, dict) or not payload.get("ok"):
            raise RuntimeError(
                _redact_token(f"Telegram getMe respons tidak valid: {payload}", self.bot_token)
            )
        return dict(payload.get("result") or {})

    def fetch_recent_chats(self, limit: int = 50) -> List[TelegramChatCandidate]:
        """
        Call Telegram `getUpdates` and extract unique `chat_id` candidates (private chats,
        groups, supergroups, channels, and forum topic threads) ordered from newest to oldest.
        """
        if not self.bot_token:
            raise ValueError("TELEGRAM_BOT_TOKEN masih kosong.")

        url = f"{self._build_api_url('getUpdates')}?limit={max(1, min(100, int(limit)))}"
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        try:
            with self._urlopen(req, timeout=self.timeout_sec) as resp:
                payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", errors="replace")
            finally:
                exc.close()
            raise RuntimeError(
                _redact_token(f"Telegram getUpdates HTTP {exc.code}: {body}", self.bot_token)
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                _redact_token(f"Telegram getUpdates gagal: {exc}", self.bot_token)
            ) from exc

        if not isinstance(payload, dict) or not payload.get("ok"):
            raise RuntimeError(
                _redact_token(f"Telegram getUpdates respons tidak valid: {payload}", self.bot_token)
            )

        updates = payload.get("result") or []
        by_key: Dict[Tuple[str, Optional[int]], TelegramChatCandidate] = {}

        for upd in updates:
            if not isinstance(upd, dict):
                continue
            upd_id = int(upd.get("update_id") or 0)
            msg = (
                upd.get("message")
                or upd.get("edited_message")
                or upd.get("channel_post")
                or upd.get("edited_channel_post")
            )
            chat: Optional[Mapping[str, Any]] = None
            preview_text = ""
            thread_id: Optional[int] = None

            if isinstance(msg, Mapping):
                chat = msg.get("chat") if isinstance(msg.get("chat"), Mapping) else None
                preview_text = str(msg.get("text") or msg.get("caption") or "").strip()
                if msg.get("message_thread_id") is not None:
                    try:
                        thread_id = int(msg["message_thread_id"])
                    except (TypeError, ValueError):
                        thread_id = None
            elif isinstance(upd.get("my_chat_member"), Mapping):
                mcm = upd["my_chat_member"]
                chat = mcm.get("chat") if isinstance(mcm.get("chat"), Mapping) else None
                preview_text = "[Bot ditambahkan/diperbarui di grup/channel]"

            if not isinstance(chat, Mapping) or chat.get("id") is None:
                continue

            cid_str = str(chat["id"])
            c_type = str(chat.get("type") or "unknown")
            title = str(
                chat.get("title")
                or " ".join(
                    p
                    for p in (
                        str(chat.get("first_name") or "").strip(),
                        str(chat.get("last_name") or "").strip(),
                    )
                    if p
                )
                or cid_str
            )
            uname = str(chat.get("username") or "").strip() or None

            key = (cid_str, thread_id)
            existing = by_key.get(key)
            if existing is None or upd_id >= existing.last_update_id:
                by_key[key] = TelegramChatCandidate(
                    chat_id=cid_str,
                    chat_type=c_type,
                    title_or_name=title,
                    username=uname,
                    thread_id=thread_id,
                    last_message_preview=_truncate_plain(preview_text or "-", 70),
                    last_update_id=upd_id,
                )

        return sorted(by_key.values(), key=lambda item: item.last_update_id, reverse=True)


# =============================================================================
# Sample Test Alert Builder & Onboarding CLI (`--get-chat-id` / `--send-test`)
# =============================================================================


def build_sample_test_portfolio_result() -> PortfolioEvaluationResult:
    """
    Construct a realistic synthetic 3-point match record that triggers `V3_OVR_E5`
    (`⭐ UTAMA [SUPER >0.20]`) for `--send-test` verification.
    """
    sample_record: Dict[str, Any] = {
        "const_id": 999000101,
        "league_name": "Premier League (Simulasi Uji Koneksi)",
        "country_name": "England",
        "home_team": "Brighton & Hove Albion",
        "away_team": "Arsenal FC",
        "kickoff_ts": "2026-11-29T13:00:00+00:00",
        "events_count": 1240,
        "is_comparable_3pt": True,
        "ref_handicap_line": 0.50,
        "line_match_category_3pt": "main_shifted_but_L5h_in_all_3",
        "pre_5h_main_line": 0.50,
        "pre_1h_main_line": 0.50,
        "pre_10m_main_line": 0.25,
        "pre_10m_main_balance_label": "balanced",
        "main_line_path": "+0.50 -> +0.50 -> +0.25",
        "main_line_shift_5h_1h": 0.00,
        "main_line_shift_1h_10m": -0.25,
        "main_line_shift_5h_10m": -0.25,
        "main_line_shift_pattern": "late_shift_only",
        "odds_home_5h": 1.92,
        "odds_away_5h": 1.88,
        "odds_home_1h": 1.90,
        "odds_away_1h": 1.90,
        "odds_home_30m": 1.76,
        "odds_away_30m": 2.06,
        "odds_home_10m": 1.68,
        "odds_away_10m": 2.18,
        "margin_pct_5h": 5.26,
        "margin_pct_1h": 5.26,
        "margin_pct_10m": 5.39,
        "delta_5h_1h_home": 0.02,
        "delta_5h_1h_away": -0.02,
        "movement_group_5h_1h": "receiving_drop",
        "dropped_side_5h_1h": "home",
        "delta_1h_10m_home": 0.22,
        "delta_1h_10m_away": -0.28,
        "movement_group_1h_10m": "receiving_drop",
        "dropped_side_1h_10m": "home",
        "delta_5h_10m_home": 0.24,
        "delta_5h_10m_away": -0.30,
        "movement_group": "receiving_drop",
        "dropped_side": "home",
    }
    return evaluate_prematch_alert_portfolio_from_record(sample_record)


def build_sample_test_live_portfolio_result() -> LivePortfolioEvaluationResult:
    """
    Construct a realistic synthetic live match (`GOAL_1_INSTANT`) triggering
    `LIVE_S06[LIVE_M07_TIER_5_7 + LIVE_M06_WEEKEND]` (`💎 LIVE ULTRA-SNIPER [OPSI D & B]`)
    for `--send-test-live` CLI verification.
    """
    sample_match: Dict[str, Any] = {
        "const_id": 999000202,
        "league_name": "Premier League (Simulasi Uji Live)",
        "country_name": "England",
        "home_team": "Brighton & Hove Albion",
        "away_team": "Arsenal FC",
        "kickoff_ts": "2026-11-29T13:00:00+00:00",
        "events_count": 1240,
    }
    sample_snapshots: List[Dict[str, Any]] = [
        {
            "const_id": 999000202,
            "checkpoint_tag": "PRE_10M",
            "phase": "pre_match",
            "captured_at": "2026-11-29T12:50:00+00:00",
            "market_source": "std_hdp",
            "handicap_line": 0.50,
            "odds_home": 1.88,
            "odds_away": 1.92,
            "odds_diff": 0.04,
            "margin_pct": 5.28,
            "is_main_balanced": True,
            "market_balance_label": "balanced",
        },
        {
            "const_id": 999000202,
            "checkpoint_tag": LIVE_ALERT_CHECKPOINT_G1,
            "phase": "live",
            "captured_at": "2026-11-29T13:29:00+00:00",
            "match_minute": 29,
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
        },
    ]
    sample_state: Dict[str, Any] = {
        "prematch_alert_evaluated": True,
        "prematch_alert_decision": "SINGLE_SIGNAL",
        "prematch_alert_rules": ["V3_OVR_E5"],
        "prematch_alert_side": "home",
        "prematch_line_at_trigger_home": 0.50,
        "prematch_odds_at_trigger": 1.72,
    }
    return evaluate_live_alert_portfolio(
        match=sample_match,
        checkpoint_tag=LIVE_ALERT_CHECKPOINT_G1,
        snapshots=sample_snapshots,
        mode=LIVE_MODE_OPSI_B_AND_D,
        tracking_state=sample_state,
    )


def _run_get_chat_id_cli(notifier: TelegramNotifier) -> int:
    """Execute `--get-chat-id` workflow and print copy-pasteable `.env` lines."""
    if not notifier.bot_token:
        print(
            "❌ TELEGRAM_BOT_TOKEN belum diisi!\n\n"
            "Langkah cepat:\n"
            "  1. Buka @BotFather di Telegram -> ketik /newbot -> salin token bot.\n"
            "  2. Isi TELEGRAM_BOT_TOKEN=<token> di file .env (atau jalankan dengan --token <token>).\n"
            "  3. Buka bot baru Anda di Telegram lalu klik Start / kirim pesan 'tes'.\n"
            "  4. Jalankan ulang: python3 -m src.notifications.telegram_notifier --get-chat-id"
        )
        return 1

    try:
        bot_info = notifier.fetch_bot_identity()
        chats = notifier.fetch_recent_chats(limit=50)
    except Exception as exc:
        print(f"❌ Gagal menghubungi Telegram Bot API: {exc}")
        return 1

    bot_uname = bot_info.get("username") or "-"
    bot_name = bot_info.get("first_name") or "-"
    print(f"✅ Terhubung ke Bot: {bot_name} (@{bot_uname})\n")

    if not chats:
        print(
            "ℹ️ Belum ada riwayat chat di `getUpdates`.\n"
            f"👉 Silakan buka @{bot_uname} di HP/Telegram (atau masukkan bot ke grup/channel),\n"
            "   kirim 1 pesan bebas (misal: /start atau halo), lalu jalankan perintah ini lagi!"
        )
        return 0

    print(f"Ditemukan {len(chats)} chat/topik terbaru:\n")
    for idx, ch in enumerate(chats, start=1):
        uname_part = f" (@{ch.username})" if ch.username else ""
        thread_part = f" | thread_id={ch.thread_id}" if ch.thread_id is not None else ""
        print(f"  [{idx}] chat_id : {ch.chat_id}{thread_part}")
        print(f"      tipe    : {ch.chat_type}")
        print(f"      nama    : {ch.title_or_name}{uname_part}")
        print(f"      pesan   : {ch.last_message_preview}")
        print("      Salin ke .env:")
        print(f"        TELEGRAM_CHAT_ID={ch.chat_id}")
        if ch.thread_id is not None:
            print(f"        TELEGRAM_THREAD_ID={ch.thread_id}")
        print("")
    return 0


def _run_send_test_cli(notifier: TelegramNotifier, preview_only: bool = False) -> int:
    """Execute `--send-test` workflow (`[PESAN UJI COBA / TEST ALERT]`)."""
    sample_portfolio = build_sample_test_portfolio_result()
    card_html = format_prematch_alert_html(sample_portfolio, is_test_alert=True)

    if preview_only:
        print("=== PREVIEW KARTU HTML TELEGRAM ===\n")
        print(card_html)
        print(f"\n(Panjang karakter: {len(card_html)} / {MAX_TELEGRAM_HTML_LENGTH})")
        return 0

    if not notifier.bot_token or not notifier.chat_id:
        print(
            "❌ TELEGRAM_BOT_TOKEN atau TELEGRAM_CHAT_ID belum terisi di .env!\n"
            "👉 Gunakan `--get-chat-id` terlebih dahulu untuk melihat chat_id Anda,\n"
            "   atau gunakan `--preview-only` untuk melihat contoh format kartu di terminal."
        )
        return 1

    res = notifier.send_portfolio_alert(sample_portfolio, is_test_alert=True)
    if res.sent:
        print(
            f"✅ Pesan uji coba berhasil dikirim ke Telegram!\n"
            f"   chat_id    : {res.chat_id}\n"
            f"   message_id : {res.message_id}\n"
            f"   sent_at    : {res.sent_at}"
        )
        return 0

    print(
        f"❌ Gagal mengirim pesan uji coba ke Telegram (status={res.status_code}, attempts={res.attempts}):\n"
        f"   {res.error}"
    )
    return 1


def _run_send_test_live_cli(
    notifier: TelegramNotifier,
    preview_only: bool = False,
) -> int:
    """
    Execute `--send-test-live` workflow (`🧪 [PESAN UJI COBA LIVE / TEST ALERT]`).
    Falls back cleanly to safe dry-run preview (exit code `0`) when credentials are empty.
    """
    sample_live = build_sample_test_live_portfolio_result()
    card_html = format_live_alert_html(sample_live, is_test_alert=True)

    if preview_only or not notifier.bot_token or not notifier.chat_id:
        mode_note = (
            "PREVIEW"
            if preview_only
            else "SAFE DRY-RUN (TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID kosong — 0 panggilan HTTP)"
        )
        print(f"=== {mode_note} KARTU HTML LIVE TELEGRAM ===\n")
        print(card_html)
        print(f"\n(Panjang karakter: {len(card_html)} / {MAX_TELEGRAM_HTML_LENGTH})")
        return 0

    res = notifier.send_live_portfolio_alert(sample_live, is_test_alert=True)
    if res.sent:
        print(
            f"✅ Pesan uji coba LIVE berhasil dikirim ke Telegram!\n"
            f"   chat_id    : {res.chat_id}\n"
            f"   message_id : {res.message_id}\n"
            f"   sent_at    : {res.sent_at}"
        )
        return 0

    print(
        f"❌ Gagal mengirim pesan uji coba LIVE ke Telegram (status={res.status_code}, attempts={res.attempts}):\n"
        f"   {res.error}"
    )
    return 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point for `python3 -m src.notifications.telegram_notifier`."""
    parser = argparse.ArgumentParser(
        prog="python3 -m src.notifications.telegram_notifier",
        description=(
            "Utilitas Setup & Uji Coba Bot Telegram untuk Notifikasi Sinyal Pre-Match (PRE_10M) & Live (Opsi B & D)."
        ),
    )
    parser.add_argument(
        "--get-chat-id",
        action="store_true",
        help="Panggil getUpdates dengan TELEGRAM_BOT_TOKEN dan tampilkan daftar chat_id untuk disalin ke .env.",
    )
    parser.add_argument(
        "--send-test",
        action="store_true",
        help="Kirim 1 kartu sinyal Pre-Match contoh berlabel [PESAN UJI COBA / TEST ALERT] ke TELEGRAM_CHAT_ID.",
    )
    parser.add_argument(
        "--send-test-live",
        action="store_true",
        help="Kirim/preview 1 kartu sinyal Live contoh berlabel [PESAN UJI COBA LIVE / TEST ALERT] (safe dry-run jika kredensial kosong).",
    )
    parser.add_argument(
        "--preview-only",
        action="store_true",
        help="Cetak preview HTML kartu uji coba di terminal tanpa memanggil API Telegram.",
    )
    parser.add_argument(
        "--token",
        type=str,
        default=None,
        help="Override TELEGRAM_BOT_TOKEN secara langsung dari argumen CLI.",
    )
    parser.add_argument(
        "--chat-id",
        type=str,
        default=None,
        help="Override TELEGRAM_CHAT_ID secara langsung dari argumen CLI.",
    )
    parser.add_argument(
        "--thread-id",
        type=int,
        default=None,
        help="Override TELEGRAM_THREAD_ID opsional untuk topik forum grup.",
    )

    args = parser.parse_args(list(argv) if argv is not None else None)
    if not (args.get_chat_id or args.send_test or args.send_test_live or args.preview_only):
        parser.print_help()
        return 0

    config = AppConfig.from_env()
    notifier = TelegramNotifier(
        bot_token=(args.token if args.token is not None else config.telegram_bot_token),
        chat_id=(args.chat_id if args.chat_id is not None else config.telegram_chat_id),
        thread_id=(args.thread_id if args.thread_id is not None else config.telegram_thread_id),
        enabled=True,
        timeout_sec=config.telegram_timeout_sec,
    )

    exit_code = 0
    if args.get_chat_id:
        exit_code = _run_get_chat_id_cli(notifier)
        if exit_code != 0:
            return exit_code

    if args.send_test or (args.preview_only and not args.send_test_live):
        exit_code = _run_send_test_cli(
            notifier, preview_only=bool(args.preview_only and not args.send_test)
        )
        if exit_code != 0:
            return exit_code

    if args.send_test_live:
        exit_code = _run_send_test_live_cli(
            notifier, preview_only=bool(args.preview_only)
        )

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
