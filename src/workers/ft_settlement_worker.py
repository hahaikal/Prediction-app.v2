"""Worker (c): Full-Time Score Settlement Worker (`ft_settlement_worker`).

Implements a Multi-Source Official 90-Minute Full-Time (FT) Score Resolver across:
1. 1xBet Official Results API (`result1xzone/web/api/v1/games`, exact `live_game_id` / `champId`)
2. Flashscore public feed (`global.flashscore.ninja`, strict `AB=3 & AC=3` regular-time FT)
3. FotMob public matches API (`fotmob.com/api/data/matches`, strict `FT` non-awarded/non-cancelled)
4. ESPN public soccer scoreboard (`site.api.espn.com`, strict regular-time FT)
5. 1xBet Results Search API (`result/web/api/v1/search`, on-demand micro-league fallback)

All verified 90-minute official FT scores are stored with `score_source = 'external_api'`
(satisfying the PostgreSQL CHECK constraint in `src/db/schema.sql`), while detailed
provenance (`ft_provider`, `ft_match_method`, `ft_raw_score`, `m50_score_before_ft`, etc.)
is recorded in `matches.tracking_state` (JSONB).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from src.config import AppConfig
from src.db.repository import (
    DATASET_COMPLETENESS_FULL,
    DATASET_COMPLETENESS_PARTIAL,
    DatabaseRepository,
    compute_dataset_completeness_metadata,
)
from src.engine.state_machine import MatchTrackingState
from src.rules.prematch_alert_rules import settle_pending_rule_evaluations_for_match

try:
    from rapidfuzz import fuzz as _rapidfuzz
except ImportError:
    _rapidfuzz = None

logger = logging.getLogger(__name__)

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_INVALID_MATCH_STATUS_KEYWORDS: Tuple[str, ...] = (
    "cancel",
    "postpon",
    "abandon",
    "interrupt",
    "award",
    "technical",
    "forfeit",
    "walkover",
    "not played",
    "suspended",
    "void",
)

_CATEGORY_MARKERS: Set[str] = {
    "women",
    "u17",
    "u18",
    "u19",
    "u20",
    "u21",
    "u22",
    "u23",
    "2",
    "3",
}

_GENERIC_TEAM_TOKENS: Set[str] = {
    "united",
    "city",
    "real",
    "atletico",
    "sporting",
    "women",
    "u17",
    "u18",
    "u19",
    "u20",
    "u21",
    "u22",
    "u23",
    "stade",
    "olympique",
    "racing",
    "union",
    "inter",
    "san",
    "santa",
    "nueva",
    "nuevo",
    "nacional",
    "internacional",
    "independiente",
    "juventud",
    "juventude",
    "al",
    "el",
    "la",
    "de",
    "del",
    "da",
    "do",
    "los",
    "las",
    "2",
    "3",
}

_TEAM_STOPWORDS_RE = re.compile(
    r"\b(fc|sc|cf|ac|afc|fk|sk|bk|ik|if|club|futbol|balompie|deportivo|cd|ud|sd|ad|rc|sv|calcio|sa|sad|ssd|asd|ca|cs)\b"
)


@dataclass(frozen=True)
class FTScoreResolution:
    """Verified 90-minute regular-time Full-Time score with provenance metadata."""

    score_home: int
    score_away: int
    ft_provider: str
    match_method: str
    similarity: float = 100.0
    raw_score: Optional[str] = None
    went_to_extra_time_or_pens: bool = False
    matched_home: Optional[str] = None
    matched_away: Optional[str] = None


def _strip_accents(text: str) -> str:
    """Fold Unicode diacritics/accents into ASCII equivalents (e.g. Ñublense -> Nublense)."""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def normalize_team_name(name: str) -> str:
    """Normalize team name for fuzzy matching against external scoreboard feeds."""
    folded = _strip_accents(name).lower()
    # Normalize common reserve / women suffixes before punctuation stripping
    folded = re.sub(r"\(women\)|\(w\)", " women ", folded)
    folded = re.sub(r"[^a-z0-9\s]", " ", folded)
    # Normalize standalone Roman numerals, reserve team markers (B / Promesas / Reserves), & women marker
    folded = re.sub(r"\bii\b", "2", folded)
    folded = re.sub(r"\biii\b", "3", folded)
    folded = re.sub(r"\bw\b", "women", folded)
    folded = re.sub(r"\b(?:fc|cf)\s+c\b", " 3 ", folded)
    folded = _TEAM_STOPWORDS_RE.sub(" ", folded)
    folded = " ".join(folded.split())
    folded = re.sub(r"\b(?:reserves?|promesas)\b", "2", folded)
    folded = re.sub(r"^(?!team\b|group\b)(.+?\S)\s+b(?=\s+women\b|$)", r"\1 2", folded)
    return " ".join(folded.split())


def _extract_category_markers(norm_name: str) -> Set[str]:
    """Extract reserve/youth/women category markers from a normalized team name."""
    tokens = set(norm_name.split())
    return tokens & _CATEGORY_MARKERS


def _pure_token_set_ratio(norm_a: str, norm_b: str) -> float:
    """
    Pure-Python `token_set_ratio` fallback mirroring `rapidfuzz.fuzz.token_set_ratio`,
    guarded against spurious 100% matches on purely generic/short tokens.
    """
    tokens_a = set(norm_a.split())
    tokens_b = set(norm_b.split())
    common = tokens_a & tokens_b
    substantive_common = [
        tok for tok in common if len(tok) >= 4 and tok not in _GENERIC_TEAM_TOKENS
    ]
    base_ratio = SequenceMatcher(None, norm_a, norm_b).ratio() * 100.0
    if not substantive_common:
        sorted_a = " ".join(sorted(tokens_a))
        sorted_b = " ".join(sorted(tokens_b))
        sort_ratio = SequenceMatcher(None, sorted_a, sorted_b).ratio() * 100.0
        return max(base_ratio, sort_ratio)

    t0 = " ".join(sorted(common))
    t1 = " ".join(sorted(common) + sorted(tokens_a - common))
    t2 = " ".join(sorted(common) + sorted(tokens_b - common))
    ratios = [
        base_ratio,
        SequenceMatcher(None, t0, t1).ratio() * 100.0,
        SequenceMatcher(None, t0, t2).ratio() * 100.0,
        SequenceMatcher(None, t1, t2).ratio() * 100.0,
    ]
    # Also compute exact containment when all tokens of shorter side are substantive subset
    if (tokens_a <= tokens_b or tokens_b <= tokens_a) and substantive_common:
        ratios.append(100.0)
    return max(ratios)


def compute_team_similarity(name_a: str, name_b: str) -> float:
    """
    Compute fuzzy similarity (0.0 to 100.0) between two team names.
    Applies Unicode accent folding, youth/reserve/women category mismatch guardrails,
    and uses `rapidfuzz.fuzz.token_set_ratio` when installed (with guarded pure-Python
    `token_set_ratio` fallback).
    """
    if "/" in name_a or "/" in name_b:
        # Reject 1xBet multi-team accumulator / composite team names (e.g. "TeamA/TeamB/TeamC")
        return 0.0

    norm_a = normalize_team_name(name_a)
    norm_b = normalize_team_name(name_b)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 100.0

    # Prevent senior teams from matching U20/II/Women counterparts (and vice versa)
    cat_a = _extract_category_markers(norm_a)
    cat_b = _extract_category_markers(norm_b)
    if cat_a != cat_b:
        return 0.0

    if _rapidfuzz is not None:
        tokens_a = set(norm_a.split())
        tokens_b = set(norm_b.split())
        common = tokens_a & tokens_b
        substantive_common = [
            tok for tok in common if len(tok) >= 4 and tok not in _GENERIC_TEAM_TOKENS
        ]
        if substantive_common:
            return float(_rapidfuzz.token_set_ratio(norm_a, norm_b))
        return float(_rapidfuzz.token_sort_ratio(norm_a, norm_b))

    return _pure_token_set_ratio(norm_a, norm_b)


def parse_1xbet_regular_time_score(
    score_str: str,
    dop_info: Optional[str] = None,
) -> Optional[Tuple[int, int, bool]]:
    """
    Parse a 1xBet Results score string into `(score_home_90, score_away_90, went_to_et_or_pens)`.

    1xBet official results encode per-period scores inside parentheses:
      - Standard 90-minute match: `"2:3 (1:2,1:1)"` -> `(2, 3, False)`
      - Extra time / penalties:   `"4:2 (0:1,2:1,2:0)"` -> `(2, 2, True)` (1st half + 2nd half ONLY)
      - Penalties after draw:     `"1:2 (0:0,1:1,0:0,0:1)"` -> `(1, 1, True)`

    Rejects:
      - Matches with cancelled/postponed/abandoned/awarded/technical notes in `dop_info` or `score_str`
      - Matches without at least 2 completed halves (e.g., 1st-half abandoned games)
      - Matches where 2-period half sums contradict the headline score
    """
    info_lower = f"{dop_info or ''} {score_str or ''}".lower()
    if any(kw in info_lower for kw in _INVALID_MATCH_STATUS_KEYWORDS):
        return None

    raw = (score_str or "").strip()
    if not raw:
        return None

    match = re.match(r"^\s*(\d+)\s*:\s*(\d+)\s*\(([^)]+)\)", raw)
    if not match:
        return None

    total_h = int(match.group(1))
    total_a = int(match.group(2))
    periods_raw = [p.strip() for p in match.group(3).split(",") if p.strip()]
    if len(periods_raw) < 2:
        # Fewer than 2 halves means the match did not complete 90 minutes
        return None

    parsed_periods: List[Tuple[int, int]] = []
    for part in periods_raw:
        pm = re.match(r"^(\d+)\s*:\s*(\d+)$", part)
        if not pm:
            return None
        parsed_periods.append((int(pm.group(1)), int(pm.group(2))))

    h_90 = parsed_periods[0][0] + parsed_periods[1][0]
    a_90 = parsed_periods[0][1] + parsed_periods[1][1]

    if len(parsed_periods) == 2:
        if h_90 != total_h or a_90 != total_a:
            logger.warning(
                "1xBet score sum mismatch (headline=%d:%d vs halves=%d:%d): %s",
                total_h,
                total_a,
                h_90,
                a_90,
                raw,
            )
            return None
        return (h_90, a_90, False)

    # 3+ periods => Extra Time and/or Penalty Shootout; 90-minute regular score is 1st + 2nd half
    return (h_90, a_90, True)


def find_best_external_match_detail(
    home_team: str,
    away_team: str,
    kickoff_dt: datetime,
    external_matches: List[Dict[str, Any]],
    threshold: float = 75.0,
    max_kickoff_diff_minutes: float = 120.0,
) -> Optional[Dict[str, Any]]:
    """
    Match a tracked game against a list of external finished matches using
    combined Home/Away fuzzy team similarity and kickoff timestamp proximity.

    Returns the best matching external dict enriched with `_similarity` and `_diff_minutes`,
    or `None` if no match satisfies `threshold` and `max_kickoff_diff_minutes`.
    """
    best_item: Optional[Dict[str, Any]] = None
    best_key: Tuple[float, float] = (-1.0, -1e9)  # (avg_sim, -diff_min)

    for ext in external_matches:
        ext_home = str(ext.get("home_team", ""))
        ext_away = str(ext.get("away_team", ""))
        if "/" in ext_home or "/" in ext_away:
            continue

        diff_min = 0.0
        ext_kickoff = ext.get("kickoff_ts")
        if isinstance(ext_kickoff, str):
            try:
                ext_kickoff = datetime.fromisoformat(ext_kickoff.replace("Z", "+00:00"))
            except ValueError:
                ext_kickoff = None
        if isinstance(ext_kickoff, datetime):
            if ext_kickoff.tzinfo is None:
                ext_kickoff = ext_kickoff.replace(tzinfo=timezone.utc)
            diff_min = abs((ext_kickoff - kickoff_dt).total_seconds()) / 60.0
            if diff_min > max_kickoff_diff_minutes:
                continue

        sim_home = compute_team_similarity(home_team, ext_home)
        sim_away = compute_team_similarity(away_team, ext_away)
        avg_sim = (sim_home + sim_away) / 2.0

        if sim_home >= threshold and sim_away >= threshold:
            cand_key = (avg_sim, -diff_min)
            if cand_key > best_key:
                best_key = cand_key
                best_item = {
                    **ext,
                    "_similarity": round(avg_sim, 2),
                    "_diff_minutes": round(diff_min, 2),
                }

    return best_item


def find_best_external_score_match(
    home_team: str,
    away_team: str,
    kickoff_dt: datetime,
    external_matches: List[Dict[str, Any]],
    threshold: float = 75.0,
    max_kickoff_diff_minutes: float = 120.0,
) -> Optional[Tuple[int, int]]:
    """
    Backward-compatible helper returning `(score_home, score_away)` for the best match
    against `external_matches`, or `None` if unmatched.
    """
    detail = find_best_external_match_detail(
        home_team=home_team,
        away_team=away_team,
        kickoff_dt=kickoff_dt,
        external_matches=external_matches,
        threshold=threshold,
        max_kickoff_diff_minutes=max_kickoff_diff_minutes,
    )
    if detail is None:
        return None
    return (int(detail["score_home"]), int(detail["score_away"]))


# -----------------------------------------------------------------------------
# Free Official Full-Time Score Providers (No API Key Required)
# -----------------------------------------------------------------------------


def _fetch_json_with_optional_proxy(
    url: str,
    headers: Dict[str, str],
    timeout: float,
    proxy_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Fetch JSON over standard `urlopen`, routing through `proxy_url` when configured."""
    req = Request(url, headers=headers)
    if proxy_url:
        opener = build_opener(ProxyHandler({"http": proxy_url, "https": proxy_url}))
        with opener.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_1xbet_results_by_champs(
    domain: str,
    date_yyyymmdd: str,
    champ_ids: Iterable[int],
    group_id: int = 1254,
    country_id: int = 169,
    language: str = "en",
    batch_size: int = 15,
    timeout: float = 15.0,
    proxy_url: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Fetch official 1xBet finished football results for a UTC date (`YYYYMMDD`) and a set
    of `champ_ids` via `/service-api/result1xzone/web/api/v1/games`.

    Each returned item contains parsed 90-minute regular-time scores alongside exact
    1xBet `game_id`, `champ_id`, `home_team`, `away_team`, `kickoff_ts`, and `raw_score`.
    """
    unique_champs = sorted({int(cid) for cid in champ_ids if cid is not None})
    if not unique_champs:
        return []

    dt0 = datetime.strptime(date_yyyymmdd, "%Y%m%d").replace(tzinfo=timezone.utc)
    d_from = int(dt0.timestamp())
    now_ts = int(time.time())
    d_to = min(d_from + 86399, now_ts)
    if d_to <= d_from:
        return []

    headers = {
        "User-Agent": _DEFAULT_USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Referer": f"{domain.rstrip('/')}/en/results",
    }

    results: List[Dict[str, Any]] = []
    seen_ids: Set[int] = set()

    for idx in range(0, len(unique_champs), max(1, batch_size)):
        batch = unique_champs[idx : idx + max(1, batch_size)]
        params = urlencode(
            {
                "dateFrom": d_from,
                "dateTo": d_to,
                "champIds": ",".join(str(x) for x in batch),
                "lng": language,
                "ref": 1,
                "gr": int(group_id),
                "country": int(country_id),
            },
            safe=",",
        )
        url = f"{domain.rstrip('/')}/service-api/result1xzone/web/api/v1/games?{params}"
        try:
            payload = _fetch_json_with_optional_proxy(
                url, headers=headers, timeout=timeout, proxy_url=proxy_url
            )
        except Exception as exc:
            logger.warning(
                "1xBet result1xzone fetch failed for %s (batch=%d): %s",
                date_yyyymmdd,
                idx,
                exc,
            )
            continue

        for item in payload.get("items") or []:
            if not isinstance(item, dict) or item.get("sportId") not in (1, None):
                continue
            gid = item.get("id")
            if gid is None:
                continue
            gid_int = int(gid)
            if gid_int in seen_ids:
                continue
            seen_ids.add(gid_int)

            raw_score = str(item.get("score") or "")
            parsed = parse_1xbet_regular_time_score(raw_score, dop_info=item.get("dopInfo"))
            if parsed is None:
                continue
            score_h, score_a, went_et = parsed

            ko_raw = item.get("dateStart")
            kickoff_ts = (
                datetime.fromtimestamp(int(ko_raw), tz=timezone.utc)
                if ko_raw is not None
                else None
            )
            results.append(
                {
                    "game_id": gid_int,
                    "champ_id": int(item.get("champId") or 0),
                    "home_team": str(item.get("opp1") or ""),
                    "away_team": str(item.get("opp2") or ""),
                    "kickoff_ts": kickoff_ts,
                    "score_home": score_h,
                    "score_away": score_a,
                    "raw_score": raw_score,
                    "went_to_extra_time_or_pens": went_et,
                    "provider": "1xbet_results",
                }
            )

    return results


def search_1xbet_result_for_match(
    domain: str,
    home_team: str,
    away_team: str,
    kickoff_dt: datetime,
    live_game_id: Optional[int] = None,
    prematch_game_id: Optional[int] = None,
    group_id: int = 1254,
    language: str = "en",
    threshold: float = 82.0,
    timeout: float = 12.0,
    proxy_url: Optional[str] = None,
) -> Optional[FTScoreResolution]:
    """
    On-demand fallback query against 1xBet `/service-api/result/web/api/v1/search`
    for micro-leagues not present in `result1xzone` or external scoreboards.
    """
    day_start = kickoff_dt.astimezone(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    d_from = int(day_start.timestamp())
    d_to = d_from + 86399

    # Build up to 2 distinctive query tokens (longest non-generic word from home, then away)
    queries: List[str] = []
    for team_name in (home_team, away_team):
        words = [
            w
            for w in re.findall(r"[A-Za-z0-9]+", _strip_accents(team_name))
            if len(w) >= 4 and w.lower() not in _GENERIC_TEAM_TOKENS
        ]
        if words:
            best_word = max(words, key=len)
            if best_word not in queries:
                queries.append(best_word)

    headers = {
        "User-Agent": _DEFAULT_USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Referer": f"{domain.rstrip('/')}/en/results",
    }

    target_ids = {int(x) for x in (live_game_id, prematch_game_id) if x is not None}

    for q_text in queries:
        params = urlencode(
            {
                "dateFrom": d_from,
                "dateTo": d_to,
                "text": q_text,
                "lng": language,
                "ref": 1,
                "gr": int(group_id),
            }
        )
        url = f"{domain.rstrip('/')}/service-api/result/web/api/v1/search?{params}"
        try:
            payload = _fetch_json_with_optional_proxy(
                url, headers=headers, timeout=timeout, proxy_url=proxy_url
            )
        except Exception as exc:
            logger.debug("1xBet v1/search failed for query=%r: %s", q_text, exc)
            continue

        candidates: List[Dict[str, Any]] = []
        for sport in payload.get("sport") or []:
            if sport.get("id") != 1:
                continue
            for champ in sport.get("champs") or []:
                for game in champ.get("games") or []:
                    if not isinstance(game, dict):
                        continue
                    opp1 = str(game.get("opp1") or "")
                    opp2 = str(game.get("opp2") or "")
                    if "/" in opp1 or "/" in opp2:
                        continue
                    raw_score = str(game.get("score") or "")
                    parsed = parse_1xbet_regular_time_score(
                        raw_score, dop_info=game.get("dopInfo")
                    )
                    if parsed is None:
                        continue
                    sh, sa, went_et = parsed
                    gid = game.get("id")
                    ko_raw = game.get("dateStart")
                    ko_ts = (
                        datetime.fromtimestamp(int(ko_raw), tz=timezone.utc)
                        if ko_raw is not None
                        else None
                    )
                    if gid is not None and int(gid) in target_ids:
                        return FTScoreResolution(
                            score_home=sh,
                            score_away=sa,
                            ft_provider="1xbet_search",
                            match_method="exact_game_id",
                            similarity=100.0,
                            raw_score=raw_score,
                            went_to_extra_time_or_pens=went_et,
                            matched_home=opp1,
                            matched_away=opp2,
                        )
                    candidates.append(
                        {
                            "home_team": opp1,
                            "away_team": opp2,
                            "kickoff_ts": ko_ts,
                            "score_home": sh,
                            "score_away": sa,
                            "raw_score": raw_score,
                            "went_to_extra_time_or_pens": went_et,
                        }
                    )

        matched = find_best_external_match_detail(
            home_team=home_team,
            away_team=away_team,
            kickoff_dt=kickoff_dt,
            external_matches=candidates,
            threshold=threshold,
            max_kickoff_diff_minutes=120.0,
        )
        if matched is not None:
            return FTScoreResolution(
                score_home=int(matched["score_home"]),
                score_away=int(matched["score_away"]),
                ft_provider="1xbet_search",
                match_method="fuzzy_search",
                similarity=float(matched["_similarity"]),
                raw_score=matched.get("raw_score"),
                went_to_extra_time_or_pens=bool(matched.get("went_to_extra_time_or_pens", False)),
                matched_home=str(matched.get("home_team", "")),
                matched_away=str(matched.get("away_team", "")),
            )

    return None


def fetch_flashscore_scoreboard(
    date_yyyymmdd: str,
    now: Optional[datetime] = None,
    timeout: float = 15.0,
) -> List[Dict[str, Any]]:
    """
    Fetch finished 90-minute regular-time football matches from Flashscore's public
    delimited feed (`https://global.flashscore.ninja/2/x/feed/f_1_{day_offset}_0_en_1`).

    Strictly filters for `AB == "3"` and `AC == "3"` (Finished Full-Time 90'), excluding
    postponed (`AC=4`), Extra Time (`AC=10`), Penalties (`AC=11`), abandoned (`AC=37`),
    and awarded/walkover (`AC=54`) matches.
    """
    current_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
    target_date = datetime.strptime(date_yyyymmdd, "%Y%m%d").date()
    day_offset = (target_date - current_utc).days
    if day_offset < -7 or day_offset > 1:
        return []

    url = f"https://global.flashscore.ninja/2/x/feed/f_1_{day_offset}_0_en_1"
    req = Request(
        url,
        headers={
            "User-Agent": _DEFAULT_USER_AGENT,
            "x-fsign": "SW9D1eZo",
            "Accept": "*/*",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")

    results: List[Dict[str, Any]] = []
    for block in raw.split("~"):
        if not block.startswith("AA÷"):
            continue
        fields: Dict[str, str] = {}
        for part in block.split("¬"):
            if "÷" in part:
                k, v = part.split("÷", 1)
                fields[k] = v

        # AB=3 & AC=3 strictly denotes finished regular-time FT 90'
        if fields.get("AB") != "3" or fields.get("AC") != "3":
            continue
        if fields.get("AG") is None or fields.get("AH") is None or not fields.get("AD"):
            continue

        try:
            ko_dt = datetime.fromtimestamp(int(fields["AD"]), tz=timezone.utc)
            sh = int(fields["AG"])
            sa = int(fields["AH"])
        except (ValueError, TypeError):
            continue

        results.append(
            {
                "home_team": fields.get("AE", ""),
                "away_team": fields.get("AF", ""),
                "kickoff_ts": ko_dt,
                "score_home": sh,
                "score_away": sa,
                "provider": "flashscore",
            }
        )
    return results


def fetch_fotmob_scoreboard(
    date_yyyymmdd: str,
    timeout: float = 15.0,
) -> List[Dict[str, Any]]:
    """
    Fetch finished 90-minute regular-time football matches from FotMob's public
    `/api/data/matches?date=YYYYMMDD` endpoint.

    Strictly validates `status.finished == True`, `cancelled == False`, `awarded == False`,
    and `status.reason.short == "FT"` (excluding AET, Pen, Postponed, Cancelled, Awarded).
    """
    url = f"https://www.fotmob.com/api/data/matches?date={date_yyyymmdd}"
    req = Request(
        url,
        headers={
            "User-Agent": _DEFAULT_USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    results: List[Dict[str, Any]] = []
    for league in payload.get("leagues") or []:
        for match in league.get("matches") or []:
            status = match.get("status") if isinstance(match.get("status"), dict) else {}
            if not status.get("finished", False):
                continue
            if status.get("cancelled", False) or status.get("awarded", False):
                continue
            reason = status.get("reason") if isinstance(status.get("reason"), dict) else {}
            if str(reason.get("short") or "").upper() != "FT":
                continue

            home_obj = match.get("home") if isinstance(match.get("home"), dict) else {}
            away_obj = match.get("away") if isinstance(match.get("away"), dict) else {}
            h_score = home_obj.get("score")
            a_score = away_obj.get("score")
            if h_score is None or a_score is None:
                continue

            try:
                results.append(
                    {
                        "home_team": str(home_obj.get("name") or ""),
                        "away_team": str(away_obj.get("name") or ""),
                        "kickoff_ts": status.get("utcTime"),
                        "score_home": int(h_score),
                        "score_away": int(a_score),
                        "provider": "fotmob",
                    }
                )
            except (ValueError, TypeError):
                continue

    return results


def fetch_espn_public_scoreboard(date_yyyymmdd: str, timeout: float = 15.0) -> List[Dict[str, Any]]:
    """
    Fetch finished 90-minute regular-time football matches from ESPN's lightweight
    public scoreboard JSON endpoint (`site.api.espn.com`).

    Excludes Extra Time (`AET`), Penalty shootouts (`PEN`), postponed, abandoned,
    and cancelled events when status metadata indicates non-regular completion.
    """
    url = (
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
        f"?dates={date_yyyymmdd}"
    )
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    results: List[Dict[str, Any]] = []
    for event in payload.get("events", []):
        status_type = (
            event.get("status", {}).get("type", {})
            if isinstance(event.get("status"), dict)
            else {}
        )
        if not status_type.get("completed", False):
            continue

        status_name = str(status_type.get("name") or "").upper()
        status_short = str(status_type.get("shortDetail") or "").upper()
        if any(
            bad in status_name or bad in status_short
            for bad in ("AET", "PEN", "POSTPON", "ABANDON", "CANCEL", "FORFEIT", "AWARD")
        ):
            continue

        competitions = event.get("competitions", [])
        if not competitions:
            continue
        comp = competitions[0]
        competitors = comp.get("competitors", [])
        home_comp = next((c for c in competitors if c.get("homeAway") == "home"), None)
        away_comp = next((c for c in competitors if c.get("homeAway") == "away"), None)
        if not home_comp or not away_comp:
            continue

        try:
            results.append(
                {
                    "home_team": home_comp.get("team", {}).get("displayName", ""),
                    "away_team": away_comp.get("team", {}).get("displayName", ""),
                    "kickoff_ts": event.get("date"),
                    "score_home": int(home_comp.get("score", 0)),
                    "score_away": int(away_comp.get("score", 0)),
                    "provider": "espn",
                }
            )
        except (ValueError, TypeError):
            continue
    return results


# -----------------------------------------------------------------------------
# Multi-Source FT Resolver Cascade
# -----------------------------------------------------------------------------


class MultiSourceFTResolver:
    """
    Cascading Multi-Source Full-Time 90-Minute Score Resolver with per-date caching:
      1. `1xbet_results`  — Exact `live_game_id` / `prematch_game_id` / `champId + team`
      2. `flashscore`     — Global 300+ leagues strict regular-time FT (`AB=3, AC=3`)
      3. `fotmob`         — Global 130+ leagues strict regular-time FT (`reason.short='FT'`)
      4. `espn`           — Major international & domestic leagues strict FT
      5. `1xbet_search`   — On-demand 1xBet official results search for micro-leagues
    """

    def __init__(
        self,
        config: AppConfig,
        enable_onexbet_results: bool = True,
        enable_flashscore: bool = True,
        enable_fotmob: bool = True,
        enable_espn: bool = True,
        enable_onexbet_search: bool = True,
    ) -> None:
        self.config = config
        self.enable_onexbet_results = enable_onexbet_results
        self.enable_flashscore = enable_flashscore
        self.enable_fotmob = enable_fotmob
        self.enable_espn = enable_espn
        self.enable_onexbet_search = enable_onexbet_search

        # Per-session caches keyed by date_yyyymmdd
        self._1xbet_by_id: Dict[int, Dict[str, Any]] = {}
        self._1xbet_by_date: Dict[str, List[Dict[str, Any]]] = {}
        self._1xbet_fetched_champs: Dict[str, Set[int]] = {}
        self._provider_cache: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}

    def prewarm_1xbet_results(self, matches: List[Dict[str, Any]]) -> int:
        """
        Batch-fetch 1xBet `result1xzone` results for all `(date_key, league_id)` pairs
        present in `matches`, drastically reducing HTTP round-trips during settlement/backfill.
        """
        if not self.enable_onexbet_results or not matches:
            return 0

        leagues_by_date: Dict[str, Set[int]] = {}
        for m in matches:
            lid = m.get("league_id")
            ko_raw = m.get("kickoff_ts")
            if lid is None or not ko_raw:
                continue
            ko_dt = _parse_kickoff_utc(ko_raw)
            d_key = ko_dt.strftime("%Y%m%d")
            already = self._1xbet_fetched_champs.get(d_key, set())
            if int(lid) not in already:
                leagues_by_date.setdefault(d_key, set()).add(int(lid))

        loaded_total = 0
        for d_key, lids in sorted(leagues_by_date.items()):
            items = fetch_1xbet_results_by_champs(
                domain=self.config.onexbet_domain,
                date_yyyymmdd=d_key,
                champ_ids=lids,
                group_id=self.config.group_id,
                country_id=self.config.country_id,
                language=self.config.language,
                proxy_url=self.config.proxy_url,
            )
            self._1xbet_fetched_champs.setdefault(d_key, set()).update(lids)
            bucket = self._1xbet_by_date.setdefault(d_key, [])
            for item in items:
                gid = int(item["game_id"])
                if gid not in self._1xbet_by_id:
                    self._1xbet_by_id[gid] = item
                    bucket.append(item)
                    loaded_total += 1
        return loaded_total

    def _get_provider_feed(
        self,
        provider: str,
        date_key: str,
        now: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """Lazy-load and cache a provider's scoreboard feed for `date_key`."""
        cache_key = (provider, date_key)
        if cache_key in self._provider_cache:
            return self._provider_cache[cache_key]

        items: List[Dict[str, Any]] = []
        try:
            if provider == "flashscore":
                items = fetch_flashscore_scoreboard(date_key, now=now)
            elif provider == "fotmob":
                items = fetch_fotmob_scoreboard(date_key)
            elif provider == "espn":
                items = fetch_espn_public_scoreboard(date_key)
        except Exception as exc:
            logger.warning("FT provider '%s' fetch failed for %s: %s", provider, date_key, exc)
            items = []

        self._provider_cache[cache_key] = items
        return items

    def _resolve_from_1xbet_results(
        self,
        match: Dict[str, Any],
        kickoff_dt: datetime,
    ) -> Optional[FTScoreResolution]:
        """Attempt exact `live_game_id` / `prematch_game_id` or same-league team match on 1xBet."""
        if not self.enable_onexbet_results:
            return None

        date_key = kickoff_dt.strftime("%Y%m%d")
        lid = match.get("league_id")
        if lid is not None and int(lid) not in self._1xbet_fetched_champs.get(date_key, set()):
            self.prewarm_1xbet_results([match])

        for id_field, method_name in (
            ("live_game_id", "exact_live_id"),
            ("prematch_game_id", "exact_prematch_id"),
        ):
            gid = match.get(id_field)
            if gid is not None and int(gid) in self._1xbet_by_id:
                item = self._1xbet_by_id[int(gid)]
                return FTScoreResolution(
                    score_home=int(item["score_home"]),
                    score_away=int(item["score_away"]),
                    ft_provider="1xbet_results",
                    match_method=method_name,
                    similarity=100.0,
                    raw_score=item.get("raw_score"),
                    went_to_extra_time_or_pens=bool(item.get("went_to_extra_time_or_pens", False)),
                    matched_home=str(item.get("home_team", "")),
                    matched_away=str(item.get("away_team", "")),
                )

        # Fallback to same-league fuzzy match within the fetched 1xBet results for that date
        candidates = self._1xbet_by_date.get(date_key, [])
        if lid is not None:
            same_league = [c for c in candidates if int(c.get("champ_id", -1)) == int(lid)]
            if same_league:
                candidates = same_league

        detail = find_best_external_match_detail(
            home_team=str(match["home_team"]),
            away_team=str(match["away_team"]),
            kickoff_dt=kickoff_dt,
            external_matches=candidates,
            threshold=max(self.config.fuzzy_match_threshold, 80.0),
            max_kickoff_diff_minutes=120.0,
        )
        if detail is not None:
            return FTScoreResolution(
                score_home=int(detail["score_home"]),
                score_away=int(detail["score_away"]),
                ft_provider="1xbet_results",
                match_method="champ_team_match",
                similarity=float(detail["_similarity"]),
                raw_score=detail.get("raw_score"),
                went_to_extra_time_or_pens=bool(detail.get("went_to_extra_time_or_pens", False)),
                matched_home=str(detail.get("home_team", "")),
                matched_away=str(detail.get("away_team", "")),
            )
        return None

    def resolve_match(
        self,
        match: Dict[str, Any],
        now: Optional[datetime] = None,
    ) -> Optional[FTScoreResolution]:
        """Resolve official 90-minute Full-Time score for a single match across all providers."""
        kickoff_dt = _parse_kickoff_utc(match["kickoff_ts"])
        home_team = str(match["home_team"])
        away_team = str(match["away_team"])

        # 1. 1xBet Official Results (`result1xzone`)
        res_1x = self._resolve_from_1xbet_results(match, kickoff_dt)
        if res_1x is not None:
            return res_1x

        # Determine date keys to inspect (include adjacent day near UTC midnight boundaries)
        date_keys = [kickoff_dt.strftime("%Y%m%d")]
        if kickoff_dt.hour <= 2:
            date_keys.append((kickoff_dt - timedelta(days=1)).strftime("%Y%m%d"))
        elif kickoff_dt.hour >= 22:
            date_keys.append((kickoff_dt + timedelta(days=1)).strftime("%Y%m%d"))

        # 2. External public scoreboards: Flashscore -> FotMob -> ESPN
        provider_chain: List[Tuple[str, bool]] = [
            ("flashscore", self.enable_flashscore),
            ("fotmob", self.enable_fotmob),
            ("espn", self.enable_espn),
        ]
        for provider_name, enabled in provider_chain:
            if not enabled:
                continue
            combined_events: List[Dict[str, Any]] = []
            for d_key in date_keys:
                combined_events.extend(self._get_provider_feed(provider_name, d_key, now=now))

            detail = find_best_external_match_detail(
                home_team=home_team,
                away_team=away_team,
                kickoff_dt=kickoff_dt,
                external_matches=combined_events,
                threshold=self.config.fuzzy_match_threshold,
                max_kickoff_diff_minutes=120.0,
            )
            if detail is not None:
                return FTScoreResolution(
                    score_home=int(detail["score_home"]),
                    score_away=int(detail["score_away"]),
                    ft_provider=provider_name,
                    match_method="fuzzy_team_match",
                    similarity=float(detail["_similarity"]),
                    matched_home=str(detail.get("home_team", "")),
                    matched_away=str(detail.get("away_team", "")),
                )

        # 3. On-demand 1xBet Results Search API for micro-leagues
        if self.enable_onexbet_search:
            res_search = search_1xbet_result_for_match(
                domain=self.config.onexbet_domain,
                home_team=home_team,
                away_team=away_team,
                kickoff_dt=kickoff_dt,
                live_game_id=match.get("live_game_id"),
                prematch_game_id=match.get("prematch_game_id"),
                group_id=self.config.group_id,
                language=self.config.language,
                threshold=max(self.config.fuzzy_match_threshold, 80.0),
                proxy_url=self.config.proxy_url,
            )
            if res_search is not None:
                return res_search

        return None


def _parse_kickoff_utc(kickoff_value: Any) -> datetime:
    """Parse an ISO timestamp string or datetime into a timezone-aware UTC datetime."""
    if isinstance(kickoff_value, datetime):
        return (
            kickoff_value.replace(tzinfo=timezone.utc)
            if kickoff_value.tzinfo is None
            else kickoff_value.astimezone(timezone.utc)
        )
    dt = datetime.fromisoformat(str(kickoff_value).replace("Z", "+00:00"))
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def build_updated_tracking_state(
    existing_state: Optional[Dict[str, Any]],
    resolution: Optional[FTScoreResolution],
    previous_score: Tuple[int, int],
    resolved_at: datetime,
    is_backfill: bool = False,
) -> Dict[str, Any]:
    """
    Merge FT provenance metadata into `matches.tracking_state` (JSONB) without losing
    existing state-machine keys (`last_score_home`, `last_score_away`, `dataset_completeness`, etc.).
    """
    updated = dict(existing_state or {})
    prev_str = f"{int(previous_score[0])}-{int(previous_score[1])}"

    if "dataset_completeness" not in updated and isinstance(
        updated.get("completed_checkpoints"), list
    ):
        updated.update(
            compute_dataset_completeness_metadata(updated["completed_checkpoints"])
        )

    if resolution is not None:
        updated["ft_provider"] = resolution.ft_provider
        updated["ft_match_method"] = resolution.match_method
        updated["ft_similarity"] = resolution.similarity
        updated["ft_resolved_at"] = resolved_at.astimezone(timezone.utc).isoformat()
        if resolution.raw_score is not None:
            updated["ft_raw_score"] = resolution.raw_score
        if resolution.went_to_extra_time_or_pens:
            updated["went_to_extra_time_or_pens"] = True
        if is_backfill:
            updated.setdefault("m50_score_before_backfill", prev_str)
            updated["ft_backfilled_at"] = resolved_at.astimezone(timezone.utc).isoformat()
        else:
            updated.setdefault("m50_score_before_ft", prev_str)
    else:
        updated["ft_provider"] = "1xbet_fallback"
        updated["ft_resolved_at"] = resolved_at.astimezone(timezone.utc).isoformat()

    return updated


class FTSettlementWorker:
    """
    Section 2.B & 7.6.c: Resolves Full-Time 90-minute scores for matches in `'awaiting_ft'`
    status once `now >= kickoff_ts + ft_settlement_delay_minutes` (default 130 minutes).

    Also executes a Safety Timeout sweep for any overdue `'scheduled'` or `'live'` matches
    past `kickoff_ts + ft_settlement_delay_minutes`, labeling `dataset_completeness` and
    transitioning them to `'awaiting_ft'` prior to FT settlement.
    """

    def __init__(
        self,
        config: AppConfig,
        repository: DatabaseRepository,
        external_fetcher: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
        resolver: Optional[MultiSourceFTResolver] = None,
    ) -> None:
        self.config = config
        self.repository = repository
        self.external_fetcher = external_fetcher
        self.resolver = resolver

    def sweep_overdue_active_matches(self, now: Optional[datetime] = None) -> int:
        """
        Safety Timeout: Transition any overdue `scheduled` or `live` match
        (`now >= kickoff_ts + ft_settlement_delay_minutes`) to `awaiting_ft` with
        canonical `dataset_completeness` metadata.
        """
        current_time = now or datetime.now(timezone.utc)
        delay = timedelta(minutes=self.config.ft_settlement_delay_minutes)
        active = self.repository.list_matches_by_status(["scheduled", "live"])
        swept = 0

        for match in active:
            kickoff_dt = _parse_kickoff_utc(match["kickoff_ts"])
            if current_time < kickoff_dt + delay:
                continue

            const_id = int(match["const_id"])
            prev_status = str(match.get("status") or "scheduled")
            existing_raw = dict(match.get("tracking_state") or {})
            state = MatchTrackingState.from_dict(existing_raw, status=prev_status)

            state._cancel_active_goal_schedule()
            for tag in list(state.pending_baselines):
                state._cancel_checkpoint(tag)
            state.status = "awaiting_ft"

            completed_live = any(
                t.startswith("LIVE_") or t.startswith("GOAL_")
                for t in state.completed_checkpoints
            )
            completeness_meta = compute_dataset_completeness_metadata(
                state.completed_checkpoints,
                has_any_live_snapshot=(prev_status == "live" and completed_live),
            )
            if (
                prev_status == "live"
                and completed_live
                and completeness_meta["dataset_completeness"] != DATASET_COMPLETENESS_FULL
            ):
                completeness_meta = {
                    "dataset_completeness": DATASET_COMPLETENESS_PARTIAL,
                    "usable_for_models": [],
                    "exclude_from_live_models": True,
                }

            merged_state: Dict[str, Any] = {
                **existing_raw,
                **state.to_dict(),
                **completeness_meta,
                "safety_timeout_at": current_time.isoformat(),
                "safety_timeout_from_status": prev_status,
            }
            self.repository.update_match_state(
                const_id=const_id,
                status="awaiting_ft",
                tracking_state=merged_state,
            )
            swept += 1
            logger.info(
                "FTSettlementWorker safety timeout moved const_id=%d (%s -> awaiting_ft, completeness=%s)",
                const_id,
                prev_status,
                completeness_meta["dataset_completeness"],
            )

        return swept

    def settle_awaiting_matches(self, now: Optional[datetime] = None) -> int:
        """Sweep overdue active matches, then settle all eligible `'awaiting_ft'` matches."""
        current_time = now or datetime.now(timezone.utc)
        self.sweep_overdue_active_matches(now=current_time)

        candidates = self.repository.list_matches_by_status(["awaiting_ft"])
        eligible: List[Tuple[Dict[str, Any], datetime]] = []

        for match in candidates:
            kickoff_dt = _parse_kickoff_utc(match["kickoff_ts"])
            ready_time = kickoff_dt + timedelta(minutes=self.config.ft_settlement_delay_minutes)
            if current_time >= ready_time:
                eligible.append((match, kickoff_dt))

        if not eligible:
            return 0

        settled_count = 0
        external_cache: Dict[str, List[Dict[str, Any]]] = {}

        active_resolver: Optional[MultiSourceFTResolver] = None
        if self.external_fetcher is None:
            active_resolver = self.resolver or MultiSourceFTResolver(self.config)
            active_resolver.prewarm_1xbet_results([m for m, _ in eligible])

        for match, kickoff_dt in eligible:
            const_id = int(match["const_id"])
            tracking_state = match.get("tracking_state") or {}
            last_h = int(tracking_state.get("last_score_home", 0))
            last_a = int(tracking_state.get("last_score_away", 0))

            resolution: Optional[FTScoreResolution] = None

            if self.external_fetcher is not None:
                date_key = kickoff_dt.strftime("%Y%m%d")
                if date_key not in external_cache:
                    try:
                        external_cache[date_key] = self.external_fetcher(date_key)
                    except Exception as exc:
                        logger.warning("External scoreboard fetch failed for %s: %s", date_key, exc)
                        external_cache[date_key] = []

                detail = find_best_external_match_detail(
                    home_team=str(match["home_team"]),
                    away_team=str(match["away_team"]),
                    kickoff_dt=kickoff_dt,
                    external_matches=external_cache[date_key],
                    threshold=self.config.fuzzy_match_threshold,
                )
                if detail is not None:
                    resolution = FTScoreResolution(
                        score_home=int(detail["score_home"]),
                        score_away=int(detail["score_away"]),
                        ft_provider=str(detail.get("provider") or "external_api"),
                        match_method="fuzzy_team_match",
                        similarity=float(detail["_similarity"]),
                        matched_home=str(detail.get("home_team", "")),
                        matched_away=str(detail.get("away_team", "")),
                    )
            else:
                assert active_resolver is not None
                resolution = active_resolver.resolve_match(match, now=current_time)

            if resolution is not None:
                final_h, final_a = resolution.score_home, resolution.score_away
                source = "external_api"
                provider_label = resolution.ft_provider
            else:
                final_h, final_a = last_h, last_a
                source = "1xbet_fallback"
                provider_label = "1xbet_fallback"

            updated_state = build_updated_tracking_state(
                existing_state=tracking_state,
                resolution=resolution,
                previous_score=(last_h, last_a),
                resolved_at=current_time,
                is_backfill=False,
            )

            if source == "1xbet_fallback" and (
                updated_state.get("prematch_alert_rules")
                or updated_state.get("live_alert_rules")
            ):
                updated_state["rule_settlement_deferred"] = (
                    "awaiting_verified_external_api_ft"
                )
            elif source == "external_api":
                updated_state.pop("rule_settlement_deferred", None)

            self.repository.update_final_score(
                const_id=const_id,
                final_score_home=final_h,
                final_score_away=final_a,
                score_source=source,
                tracking_state=updated_state,
            )

            # Silent rule_evaluations settlement ONLY for verified external_api FT scores (0 Telegram alerts!)
            if source == "external_api":
                try:
                    settle_pending_rule_evaluations_for_match(
                        repository=self.repository,
                        const_id=const_id,
                        final_score_home=final_h,
                        final_score_away=final_a,
                        score_source=source,
                        tracking_state=updated_state,
                        ft_provider=provider_label,
                        settled_at=current_time,
                    )
                except Exception as rule_exc:
                    logger.warning(
                        "Silent rule settlement error for const_id=%d: %s",
                        const_id,
                        rule_exc,
                    )

            settled_count += 1
            logger.info(
                "Settled FT score for const_id=%d (%s vs %s): %d-%d [source=%s, provider=%s]",
                const_id,
                match["home_team"],
                match["away_team"],
                final_h,
                final_a,
                source,
                provider_label,
            )

        return settled_count

    async def run_forever(self, interval_sec: float = 300.0) -> None:
        """Continuously settle awaiting matches every `interval_sec` seconds."""
        while True:
            try:
                await asyncio.to_thread(self.settle_awaiting_matches)
            except Exception as exc:
                logger.error("FTSettlementWorker error: %s", exc)
            await asyncio.sleep(interval_sec)
