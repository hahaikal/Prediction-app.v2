"""Worker (c): Full-Time Score Settlement Worker (`ft_settlement_worker`)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.request import Request, urlopen

from src.config import AppConfig
from src.db.repository import DatabaseRepository

try:
    from rapidfuzz import fuzz as _rapidfuzz
except ImportError:
    _rapidfuzz = None

logger = logging.getLogger(__name__)


def normalize_team_name(name: str) -> str:
    """Normalize team name for fuzzy matching against external scoreboard feeds."""
    cleaned = re.sub(r"\b(fc|sc|cf|ac|afc|fk|sk|club|deportivo|cd)\b", "", name.lower())
    cleaned = re.sub(r"[^a-z0-9\s]", " ", cleaned)
    return " ".join(cleaned.split())


def compute_team_similarity(name_a: str, name_b: str) -> float:
    """
    Compute fuzzy similarity (0.0 to 100.0) between two team names.
    Uses `rapidfuzz.fuzz.token_set_ratio` when installed, with standard-library
    `difflib.SequenceMatcher` fallback.
    """
    norm_a = normalize_team_name(name_a)
    norm_b = normalize_team_name(name_b)
    if not norm_a or not norm_b:
        return 0.0
    if norm_a == norm_b:
        return 100.0
    if _rapidfuzz is not None:
        return float(_rapidfuzz.token_set_ratio(norm_a, norm_b))
    return SequenceMatcher(None, norm_a, norm_b).ratio() * 100.0


def find_best_external_score_match(
    home_team: str,
    away_team: str,
    kickoff_dt: datetime,
    external_matches: List[Dict[str, Any]],
    threshold: float = 75.0,
    max_kickoff_diff_minutes: float = 120.0,
) -> Optional[Tuple[int, int]]:
    """
    Match a tracked game against a list of external finished matches using
    combined Home/Away fuzzy team similarity and kickoff timestamp proximity.
    Each item in `external_matches` is expected to have:
      `{"home_team": str, "away_team": str, "kickoff_ts": datetime|str, "score_home": int, "score_away": int}`
    """
    best_score: Optional[Tuple[int, int]] = None
    best_sim = 0.0

    for ext in external_matches:
        ext_kickoff = ext.get("kickoff_ts")
        if isinstance(ext_kickoff, str):
            ext_kickoff = datetime.fromisoformat(ext_kickoff.replace("Z", "+00:00"))
        if isinstance(ext_kickoff, datetime):
            if ext_kickoff.tzinfo is None:
                ext_kickoff = ext_kickoff.replace(tzinfo=timezone.utc)
            diff_min = abs((ext_kickoff - kickoff_dt).total_seconds()) / 60.0
            if diff_min > max_kickoff_diff_minutes:
                continue

        sim_home = compute_team_similarity(home_team, str(ext.get("home_team", "")))
        sim_away = compute_team_similarity(away_team, str(ext.get("away_team", "")))
        avg_sim = (sim_home + sim_away) / 2.0

        if sim_home >= threshold and sim_away >= threshold and avg_sim > best_sim:
            best_sim = avg_sim
            best_score = (int(ext["score_home"]), int(ext["score_away"]))

    return best_score


def fetch_espn_public_scoreboard(date_yyyymmdd: str) -> List[Dict[str, Any]]:
    """
    Fetch finished football matches from ESPN's lightweight public scoreboard JSON endpoint.
    """
    url = (
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
        f"?dates={date_yyyymmdd}"
    )
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urlopen(req, timeout=15) as resp:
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

        competitions = event.get("competitions", [])
        if not competitions:
            continue
        comp = competitions[0]
        competitors = comp.get("competitors", [])
        home_comp = next((c for c in competitors if c.get("homeAway") == "home"), None)
        away_comp = next((c for c in competitors if c.get("homeAway") == "away"), None)
        if not home_comp or not away_comp:
            continue

        results.append(
            {
                "home_team": home_comp.get("team", {}).get("displayName", ""),
                "away_team": away_comp.get("team", {}).get("displayName", ""),
                "kickoff_ts": event.get("date"),
                "score_home": int(home_comp.get("score", 0)),
                "score_away": int(away_comp.get("score", 0)),
            }
        )
    return results


class FTSettlementWorker:
    """
    Section 2.B & 7.6.c: Resolves Full-Time scores for matches in `'awaiting_ft'`
    status once `now >= kickoff_ts + 130 minutes`.
    Uses external free scoreboard API (`score_source = 'external_api'`) with
    fuzzy team name + kickoff time matching, falling back to the last seen 1xBet
    live score (`score_source = '1xbet_fallback'`) if the league is unavailable externally.
    """

    def __init__(
        self,
        config: AppConfig,
        repository: DatabaseRepository,
        external_fetcher: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
    ) -> None:
        self.config = config
        self.repository = repository
        self.external_fetcher = external_fetcher or fetch_espn_public_scoreboard

    def settle_awaiting_matches(self, now: Optional[datetime] = None) -> int:
        """Settle all eligible `'awaiting_ft'` matches past `kickoff_ts + 130 minutes`."""
        current_time = now or datetime.now(timezone.utc)
        candidates = self.repository.list_matches_by_status(["awaiting_ft"])
        settled_count = 0

        external_cache: Dict[str, List[Dict[str, Any]]] = {}

        for match in candidates:
            const_id = int(match["const_id"])
            kickoff_str = str(match["kickoff_ts"]).replace("Z", "+00:00")
            kickoff_dt = datetime.fromisoformat(kickoff_str)
            if kickoff_dt.tzinfo is None:
                kickoff_dt = kickoff_dt.replace(tzinfo=timezone.utc)

            ready_time = kickoff_dt + timedelta(minutes=self.config.ft_settlement_delay_minutes)
            if current_time < ready_time:
                continue

            date_key = kickoff_dt.strftime("%Y%m%d")
            if date_key not in external_cache:
                try:
                    external_cache[date_key] = self.external_fetcher(date_key)
                except Exception as exc:
                    logger.warning("External scoreboard fetch failed for %s: %s", date_key, exc)
                    external_cache[date_key] = []

            ext_score = find_best_external_score_match(
                home_team=match["home_team"],
                away_team=match["away_team"],
                kickoff_dt=kickoff_dt,
                external_matches=external_cache[date_key],
                threshold=self.config.fuzzy_match_threshold,
            )

            if ext_score is not None:
                final_h, final_a = ext_score
                source = "external_api"
            else:
                tracking_state = match.get("tracking_state") or {}
                final_h = int(tracking_state.get("last_score_home", 0))
                final_a = int(tracking_state.get("last_score_away", 0))
                source = "1xbet_fallback"

            self.repository.update_final_score(
                const_id=const_id,
                final_score_home=final_h,
                final_score_away=final_a,
                score_source=source,
            )
            settled_count += 1
            logger.info(
                "Settled FT score for const_id=%d (%s vs %s): %d-%d [source=%s]",
                const_id,
                match["home_team"],
                match["away_team"],
                final_h,
                final_a,
                source,
            )

        return settled_count

    async def run_forever(self, interval_sec: float = 300.0) -> None:
        """Continuously settle awaiting matches every `interval_sec` seconds."""
        while True:
            try:
                self.settle_awaiting_matches()
            except Exception as exc:
                logger.error("FTSettlementWorker error: %s", exc)
            await asyncio.sleep(interval_sec)
