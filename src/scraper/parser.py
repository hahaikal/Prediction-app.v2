"""
1xBet JSON Parser, Match Filter, Synthetic +/-0.5 Handicap Builder,
No-Vig Probability Calculator, and Balanced/Skewed Market Labeler.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from src.config import AppConfig

# Blacklist keywords (case-insensitive) from Specification Section 3.B.6 + 1xBet special/virtual leagues
BLACKLIST_KEYWORDS: Tuple[str, ...] = (
    "short football",
    "amateur",
    "2x2",
    "3x3",
    "4x4",
    "5x5",
    "6x6",
    "7x7",
    "8x8",
    "lfl",
    "budnesliga",
    "mls+",
    "esports",
    "cyber",
    "esoccer",
    "virtual",
    "ecomp",
    "volta",
    "alternative",
    "special",
    "statistics",
    "team vs player",
    "home - away",
    "duel",
    "outright",
    "student",
    "klask",
)


@dataclass
class HandicapLineCandidate:
    """Normalized handicap candidate from the Home perspective."""

    handicap_line: float
    market_source: str  # 'std_hdp', 'asian_hdp', or 'synthetic_0.5'
    odds_home: float
    odds_away: float
    odds_diff: float
    margin_pct: float
    prob_home_novig: float
    is_main_balanced: bool
    market_balance_label: str  # 'balanced' or 'skewed'

    def to_snapshot_row(
        self,
        const_id: int,
        checkpoint_tag: str,
        phase: str,
        match_minute: Optional[int],
        score_home: int,
        score_away: int,
        live_stats: Optional[Dict[str, Any]] = None,
        captured_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Convert candidate line into a row ready for `odds_snapshots` table."""
        row = {
            "const_id": int(const_id),
            "checkpoint_tag": checkpoint_tag,
            "phase": phase,
            "match_minute": match_minute if phase == "live" else None,
            "score_home": int(score_home) if phase == "live" else 0,
            "score_away": int(score_away) if phase == "live" else 0,
            "market_source": self.market_source,
            "handicap_line": round(self.handicap_line, 2),
            "odds_home": round(self.odds_home, 4),
            "odds_away": round(self.odds_away, 4),
            "odds_diff": round(self.odds_diff, 4),
            "margin_pct": round(self.margin_pct, 2),
            "prob_home_novig": round(self.prob_home_novig, 4),
            "is_main_balanced": bool(self.is_main_balanced),
            "market_balance_label": self.market_balance_label,
            "live_stats": live_stats if phase == "live" else None,
        }
        if captured_at is not None:
            row["captured_at"] = captured_at
        return row


# -----------------------------------------------------------------------------
# Section 3.B: Match Filtering Rules (6 Mandatory Criteria)
# -----------------------------------------------------------------------------


def unwrap_games_feed(feed_payload: Any) -> List[Dict[str, Any]]:
    """
    Extract the list of game objects from a 1xBet `games1x2` response.
    Supports both the direct top-level JSON array returned by 1xBet v3 (`[...]`)
    and dictionary-wrapped payloads (`{"data": {"games": [...]}}`).
    """
    if isinstance(feed_payload, list):
        return [g for g in feed_payload if isinstance(g, dict)]
    if isinstance(feed_payload, dict):
        data = feed_payload.get("data", feed_payload)
        if isinstance(data, list):
            return [g for g in data if isinstance(g, dict)]
        if isinstance(data, dict):
            games = data.get("games") or data.get("Value") or []
            if isinstance(games, list):
                return [g for g in games if isinstance(g, dict)]
    return []


def extract_live_score_and_minute(
    scores: Optional[Dict[str, Any]],
    fallback_period_name: str = "",
) -> Tuple[int, int, Optional[int], bool]:
    """
    Extract `(score_home, score_away, match_minute, is_halftime)` from 1xBet `scores` (v3) or `SC` (VZip).
    Handles explicit `matchMinute`, 1xBet v3 `timer.timeSec` / `fullScoreDetail`, and VZip `FS` / `TS` / `CP` / `CPS` / `I`.
    """
    if not isinstance(scores, dict):
        return 0, 0, None, False

    full_detail = (
        scores.get("fullScoreDetail")
        if isinstance(scores.get("fullScoreDetail"), dict)
        else (scores.get("FS") if isinstance(scores.get("FS"), dict) else {})
    )
    raw_s1 = scores.get("scoreOpp1")
    if raw_s1 is None:
        raw_s1 = full_detail.get("scoreOpp1", full_detail.get("S1", 0))
    raw_s2 = scores.get("scoreOpp2")
    if raw_s2 is None:
        raw_s2 = full_detail.get("scoreOpp2", full_detail.get("S2", 0))

    score_home = int(raw_s1 or 0)
    score_away = int(raw_s2 or 0)

    period_desc = " ".join(
        str(x or "")
        for x in (
            scores.get("periodName"),
            scores.get("currentPeriodName"),
            scores.get("CPS"),
            scores.get("statusLineStr"),
            scores.get("SLS"),
            scores.get("info"),
            scores.get("I"),
            fallback_period_name,
        )
    ).lower()
    is_halftime = (
        "half time" in period_desc
        or "halftime" in period_desc
        or "break" in period_desc
        or "intermission" in period_desc
        or "pause" in period_desc
        or period_desc.strip() in ("ht", "half")
        or ("half" in period_desc and "1st" not in period_desc and "2nd" not in period_desc)
    )

    match_minute: Optional[int] = None
    if scores.get("matchMinute") is not None:
        try:
            match_minute = int(scores["matchMinute"])
        except (ValueError, TypeError):
            match_minute = None
    elif isinstance(scores.get("timer"), dict):
        time_sec = scores["timer"].get("timeSec")
        if time_sec is not None:
            try:
                sec_val = int(time_sec)
                if sec_val > 0:
                    match_minute = max(1, sec_val // 60)
                elif sec_val == 0 and scores.get("currentPeriod") in (1, 2) and not is_halftime:
                    match_minute = 1
            except (ValueError, TypeError):
                match_minute = None
    elif scores.get("TS") is not None:
        try:
            sec_val = int(scores["TS"])
            if sec_val > 0:
                match_minute = max(1, sec_val // 60)
            elif sec_val == 0 and scores.get("CP") in (1, 2) and not is_halftime:
                match_minute = 1
        except (ValueError, TypeError):
            match_minute = None

    if is_halftime and match_minute is None:
        match_minute = 45

    return score_home, score_away, match_minute, is_halftime


def is_live_match_started(game: Dict[str, Any]) -> bool:
    """
    Return True if a live feed game (`games1x2` v3 or `LiveFeed/Get1x2_VZip`) has actually kicked off,
    filtering out pre-match lobby placeholders (`nonStarted=True`, `NS=True`, `Pre-match bets`).
    """
    if game.get("nonStarted") is True or game.get("NS") is True:
        return False

    scores = (
        game.get("scores")
        if isinstance(game.get("scores"), dict)
        else (game.get("SC") if isinstance(game.get("SC"), dict) else {})
    )
    info_text = str(scores.get("info") or scores.get("I") or "").strip().lower()
    if info_text.startswith(("pre-match", "before start", "not started")):
        return False

    if "SC" in game and "scores" not in game:
        if (
            scores.get("CP") is None
            and scores.get("TS") is None
            and not str(scores.get("CPS") or "").strip()
        ):
            return False

    return True


def _extract_team_name(opponent: Optional[Dict[str, Any]]) -> str:
    if not isinstance(opponent, dict):
        return ""
    return str(opponent.get("fullName") or opponent.get("name") or "").strip()


def is_valid_football_match(game: Dict[str, Any]) -> bool:
    """
    Validate a match object from `games1x2` (v3) or `Get1x2_VZip` (LineFeed) against all 6 criteria in Section 3.B:
    1. sport.id == 1 / SI == 1 (Football only)
    2. Valid opponent1 and opponent2 objects/names (`O1`/`O2`)
    3. gameTypeName == "" / TG == "" (empty string)
    4. homeAwayFlag / HAF is not True
    5. matchInfo / MIO does NOT contain key 'matchFormat' / 'MaF' (filters out 2x5, 2x10, 2x40, etc.)
    6. liga.name / L, opponent1, opponent2 do not contain blacklisted
       keywords (case-insensitive) and team names do not end with ' +'.
    """
    if not isinstance(game, dict):
        return False

    # 1. sport.id == 1 / SI == 1
    sport = game.get("sport")
    sport_id = (
        sport.get("id")
        if isinstance(sport, dict)
        else (game.get("sportId") if "sportId" in game else game.get("SI"))
    )
    if sport_id != 1:
        return False

    # 2. Valid opponent1 and opponent2
    opp1 = game.get("opponent1")
    opp2 = game.get("opponent2")
    home_name = _extract_team_name(opp1) or str(game.get("O1E") or game.get("O1") or "").strip()
    away_name = _extract_team_name(opp2) or str(game.get("O2E") or game.get("O2") or "").strip()
    if not home_name or not away_name:
        return False
    if home_name.lower() == "home" and away_name.lower() == "away":
        return False

    # 3. gameTypeName == "" / TG == ""
    game_type_name = game.get("gameTypeName") if "gameTypeName" in game else game.get("TG", "")
    if game_type_name is None or str(game_type_name) != "":
        return False

    # 4. homeAwayFlag / HAF is not True
    if game.get("homeAwayFlag") is True or game.get("HAF") is True:
        return False

    # 5. matchInfo / MIO does not contain key 'matchFormat' / 'MaF'
    match_info = (
        game.get("matchInfo")
        if isinstance(game.get("matchInfo"), dict)
        else (game.get("MIO") if isinstance(game.get("MIO"), dict) else None)
    )
    if isinstance(match_info, dict):
        if match_info.get("matchFormat") or match_info.get("MaF"):
            return False

    # 6. Blacklist keywords & trailing " +"
    if home_name.endswith(" +") or away_name.endswith(" +"):
        return False

    liga = game.get("liga")
    league_name = (
        str(liga.get("name") or "")
        if isinstance(liga, dict)
        else str(game.get("leagueName") or game.get("LE") or game.get("L") or "")
    )

    combined_text = f"{league_name} | {home_name} | {away_name}".lower()
    for kw in BLACKLIST_KEYWORDS:
        if kw in combined_text:
            return False

    # Ensure game id (`id` / `I`) exists; for pre-match items (`kind != 1`), `constId` / `CI` is mandatory.
    # On `LiveFeed/Get1x2_VZip` (`KI == 1`), 1xBet may omit `CI` in the list payload while providing `I`,
    # `LI`, `S`, `O1`/`O2` (which `CheckpointTrackerWorker` links via `constId` / `live_game_id` / league+team).
    const_id = game.get("constId") or game.get("mainConstId") or game.get("CI")
    game_id = game.get("id") or game.get("I")
    if not game_id:
        return False
    is_live_item = (
        game.get("kind") == 1
        or game.get("KI") == 1
        or isinstance(game.get("SC"), dict)
    )
    if not is_live_item and not const_id:
        return False

    return True


def parse_match_discovery(game: Dict[str, Any]) -> Dict[str, Any]:
    """
    Convert a valid 1xBet `games1x2` (v3) or `Get1x2_VZip` (LineFeed / LiveFeed) item into a dictionary
    matching the `matches` table schema. Uses `constId` / `CI` as Primary Key (`const_id`).
    """
    raw_cid = game.get("constId") or game.get("mainConstId") or game.get("CI")
    const_id = int(raw_cid) if raw_cid is not None else 0
    game_id = int(game.get("id") or game.get("I"))
    kind = int(game.get("kind") or game.get("KI") or 3)  # 3 = Pre-match, 1 = Live

    liga = game.get("liga") if isinstance(game.get("liga"), dict) else {}
    opp1 = game.get("opponent1") if isinstance(game.get("opponent1"), dict) else {}
    opp2 = game.get("opponent2") if isinstance(game.get("opponent2"), dict) else {}

    start_ts = int(game.get("startTs") or game.get("S") or 0)
    kickoff_iso = datetime.fromtimestamp(start_ts, tz=timezone.utc).isoformat()

    match_info = game.get("matchInfo") if isinstance(game.get("matchInfo"), dict) else {}
    weather_summary = match_info.get("weather") if isinstance(match_info, dict) else None
    if weather_summary is None and match_info:
        # 1xBet v3 stores weather keys directly inside matchInfo
        weather_keys = {
            k: v
            for k, v in match_info.items()
            if k
            in (
                "temperature",
                "description",
                "precipitationProb",
                "weather",
                "wind",
                "weatherDescription",
                "weatherWindParam",
                "weatherWindDescription",
                "weatherHumidity",
                "weatherPrecipitationChance",
                "weatherPressure",
            )
        }
        weather_summary = weather_keys or None

    if weather_summary is None and isinstance(game.get("MIS"), list):
        # 1xBet Get1x2_VZip stores weather/stadium metadata in MIS key-value pairs
        mis_map = {
            9: "temperature",
            21: "weatherDescription",
            23: "weatherWindParam",
            24: "weatherWindDescription",
            25: "weatherPressure",
            27: "weatherHumidity",
            35: "weatherPrecipitationChance",
        }
        extracted_mis: Dict[str, Any] = {}
        for item in game["MIS"]:
            if isinstance(item, dict) and item.get("K") in mis_map and item.get("V") is not None:
                extracted_mis[mis_map[int(item["K"])]] = item["V"]
        weather_summary = extracted_mis or None

    league_id: Optional[int] = None
    if "id" in liga and liga["id"] is not None:
        league_id = int(liga["id"])
    elif game.get("LI") is not None:
        league_id = int(game["LI"])

    league_name = str(liga.get("name") or game.get("LE") or game.get("L") or "").strip()
    country_name = (
        str(liga.get("countryName") or liga.get("country") or game.get("CN") or "").strip()
        or None
    )
    if country_name is None and "." in league_name:
        country_name = league_name.split(".", 1)[0].strip() or None

    home_team = _extract_team_name(opp1) or str(game.get("O1E") or game.get("O1") or "").strip()
    away_team = _extract_team_name(opp2) or str(game.get("O2E") or game.get("O2") or "").strip()
    events_count = (
        int(game["eventsCount"])
        if game.get("eventsCount") is not None
        else int(game.get("EC") or 0)
    )

    record: Dict[str, Any] = {
        "const_id": const_id,
        "league_id": league_id,
        "league_name": league_name,
        "country_name": country_name,
        "home_team": home_team,
        "away_team": away_team,
        "kickoff_ts": kickoff_iso,
        "events_count": events_count,
        "weather_summary": weather_summary,
    }
    if kind == 1:
        record["live_game_id"] = game_id
    else:
        record["prematch_game_id"] = game_id

    return record


# -----------------------------------------------------------------------------
# Section 3.C & Section 4: Market Extraction, Synthetic +/-0.5, No-Vig & 3-Line Selection
# -----------------------------------------------------------------------------


def calculate_novig_metrics(
    odds_home: float,
    odds_away: float,
    max_balanced_odds_diff: float = 0.25,
    max_balanced_margin_pct: float = 7.0,
) -> Tuple[float, float, float, str]:
    """
    Calculate (odds_diff, margin_pct, prob_home_novig, market_balance_label)
    using exact formulas from Specification Section 4.2, 4.4, and 4.5.
    """
    if odds_home <= 1.0 or odds_away <= 1.0:
        raise ValueError(f"Invalid decimal odds: home={odds_home}, away={odds_away}")

    odds_diff = abs(odds_home - odds_away)
    p_home_raw = 1.0 / odds_home
    p_away_raw = 1.0 / odds_away
    raw_sum = p_home_raw + p_away_raw
    margin_pct = (raw_sum - 1.0) * 100.0
    prob_home_novig = p_home_raw / raw_sum

    is_balanced = (
        round(odds_diff, 4) <= max_balanced_odds_diff
        and round(margin_pct, 2) <= max_balanced_margin_pct
    )
    label = "balanced" if is_balanced else "skewed"
    return (
        round(odds_diff, 4),
        round(margin_pct, 2),
        round(prob_home_novig, 4),
        label,
    )


def _extract_event_groups_map(game_events_payload: Dict[str, Any]) -> Dict[int, List[Dict[str, Any]]]:
    """Unwrap `gameEvents` payload and map `groupId -> events list`."""
    data = game_events_payload.get("data", game_events_payload)
    if not isinstance(data, dict):
        return {}

    groups = data.get("eventGroups") or data.get("GE") or []
    result: Dict[int, List[Dict[str, Any]]] = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        gid = group.get("groupId") if "groupId" in group else group.get("G")
        events = group.get("events") if "events" in group else group.get("E", [])
        if gid is not None and isinstance(events, list):
            # Flatten nested list if 1xBet returns list-of-lists in E
            flat_events: List[Dict[str, Any]] = []
            for item in events:
                if isinstance(item, list):
                    flat_events.extend(x for x in item if isinstance(x, dict))
                elif isinstance(item, dict):
                    flat_events.append(item)
            result[int(gid)] = flat_events
    return result


def is_handicap_market_blocked(game_events_payload: Dict[str, Any]) -> bool:
    """
    Return True if no valid unblocked handicap candidate line can be formed
    (used during `GOAL_{N}_INSTANT` retry polling when bookmaker locks markets after a goal).
    """
    candidates = extract_all_handicap_candidates(game_events_payload)
    return len(candidates) == 0


def extract_all_handicap_candidates(
    game_events_payload: Dict[str, Any],
    config: Optional[AppConfig] = None,
) -> List[HandicapLineCandidate]:
    """
    Extract, normalize to Home perspective, and compute metrics for all unblocked
    handicap lines across:
    - groupId 2 (`std_hdp`, type 7 Home / type 8 Away, default parameter 0.0)
    - groupId 2854 (`asian_hdp`, type 3829 Home / type 3830 Away)
    - Synthetic +/-0.5 (`synthetic_0.5`) from groupId 1 (1X2) & groupId 8 (Double Chance)
    """
    max_diff = config.max_balanced_odds_diff if config else 0.25
    max_margin = config.max_balanced_margin_pct if config else 7.0

    groups_map = _extract_event_groups_map(game_events_payload)
    raw_pairs: Dict[float, Tuple[str, float, float]] = {}  # line -> (source, odds_home, odds_away)

    def _read_event(ev: Dict[str, Any]) -> Tuple[Optional[int], float, Optional[float], bool]:
        ev_type = ev.get("type") if "type" in ev else ev.get("T")
        # TRAP HANDLING (Section 3.C): When handicap is 0, key "parameter" ("P") is absent -> default 0.0
        raw_param = ev.get("parameter") if "parameter" in ev else ev.get("P", 0.0)
        param = float(0.0 if raw_param is None else raw_param)
        coef_raw = (
            ev.get("coef")
            if "coef" in ev
            else (ev.get("cf") if "cf" in ev else ev.get("C"))
        )
        coef = float(coef_raw) if coef_raw is not None else None
        blocked = bool(ev.get("blocked") or ev.get("B") or False)
        return (int(ev_type) if ev_type is not None else None, round(param, 2), coef, blocked)

    # 1. groupId 2: Handicap Standar (type 7 = Home, type 8 = Away)
    g2_home: Dict[float, float] = {}
    g2_away: Dict[float, float] = {}
    for ev in groups_map.get(2, []):
        ev_type, param, coef, blocked = _read_event(ev)
        if blocked or coef is None or coef <= 1.0:
            continue
        if ev_type == 7:
            g2_home[param] = coef
        elif ev_type == 8:
            g2_away[param] = coef

    for h_line, h_odds in g2_home.items():
        a_line = 0.0 if h_line == 0.0 else round(-h_line, 2)
        if a_line in g2_away:
            raw_pairs[h_line] = ("std_hdp", h_odds, g2_away[a_line])

    # 2. groupId 2854: Asian Handicap Seperempat (type 3829 = Home, type 3830 = Away)
    g2854_home: Dict[float, float] = {}
    g2854_away: Dict[float, float] = {}
    for ev in groups_map.get(2854, []):
        ev_type, param, coef, blocked = _read_event(ev)
        if blocked or coef is None or coef <= 1.0:
            continue
        if ev_type == 3829:
            g2854_home[param] = coef
        elif ev_type == 3830:
            g2854_away[param] = coef

    for h_line, h_odds in g2854_home.items():
        a_line = 0.0 if h_line == 0.0 else round(-h_line, 2)
        if a_line in g2854_away:
            raw_pairs[h_line] = ("asian_hdp", h_odds, g2854_away[a_line])

    # 3. Synthetic +/- 0.5 Rule (MANDATORY Section 3.C):
    #    Home -0.5 / Away +0.5 = type 1 (W1) vs type 6 (2X)
    #    Home +0.5 / Away -0.5 = type 4 (1X) vs type 3 (W2)
    g1_odds: Dict[int, float] = {}
    for ev in groups_map.get(1, []):
        ev_type, _, coef, blocked = _read_event(ev)
        if not blocked and ev_type in (1, 2, 3) and coef is not None and coef > 1.0:
            g1_odds[ev_type] = coef

    g8_odds: Dict[int, float] = {}
    for ev in groups_map.get(8, []):
        ev_type, _, coef, blocked = _read_event(ev)
        if not blocked and ev_type in (4, 5, 6) and coef is not None and coef > 1.0:
            g8_odds[ev_type] = coef

    if -0.5 not in raw_pairs and 1 in g1_odds and 6 in g8_odds:
        raw_pairs[-0.5] = ("synthetic_0.5", g1_odds[1], g8_odds[6])

    if 0.5 not in raw_pairs and 4 in g8_odds and 3 in g1_odds:
        raw_pairs[0.5] = ("synthetic_0.5", g8_odds[4], g1_odds[3])

    # Sort all candidate lines ascending from Home perspective
    sorted_lines = sorted(raw_pairs.keys())
    candidates: List[HandicapLineCandidate] = []
    for h_line in sorted_lines:
        source, oh, oa = raw_pairs[h_line]
        odds_diff, margin_pct, prob_home_novig, label = calculate_novig_metrics(
            oh,
            oa,
            max_balanced_odds_diff=max_diff,
            max_balanced_margin_pct=max_margin,
        )
        candidates.append(
            HandicapLineCandidate(
                handicap_line=h_line,
                market_source=source,
                odds_home=oh,
                odds_away=oa,
                odds_diff=odds_diff,
                margin_pct=margin_pct,
                prob_home_novig=prob_home_novig,
                is_main_balanced=False,
                market_balance_label=label,
            )
        )

    if candidates:
        # Find main_balanced_line (minimum odds_diff; tie-break by closest to 0.0 line)
        best_idx = min(
            range(len(candidates)),
            key=lambda i: (candidates[i].odds_diff, abs(candidates[i].handicap_line)),
        )
        candidates[best_idx].is_main_balanced = True

    return candidates


def select_three_balanced_lines(
    candidates: List[HandicapLineCandidate],
) -> List[HandicapLineCandidate]:
    """
    Section 4.3: Return `main_balanced_line` (`is_main_balanced = True`) along with
    1 line immediately below it and 1 line immediately above it (up to 3 rows total).
    """
    if not candidates:
        return []

    main_idx = next(
        (i for i, c in enumerate(candidates) if c.is_main_balanced),
        0,
    )
    selected_indices = [
        i for i in (main_idx - 1, main_idx, main_idx + 1) if 0 <= i < len(candidates)
    ]
    return [candidates[i] for i in selected_indices]


def extract_contextual_metadata(game_events_payload: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extract contextual metadata from `gameEvents`:
    - `events_count`
    - `weather_summary` (from `matchInfo`)
    - `score_home`, `score_away`, `match_minute`
    - `live_stats` (`scores.tabloStats` + optional `groupId: 17` Over/Under 2.5 summary)
    """
    data = game_events_payload.get("data", game_events_payload)
    if not isinstance(data, dict):
        return {
            "events_count": 0,
            "weather_summary": None,
            "score_home": 0,
            "score_away": 0,
            "match_minute": None,
            "live_stats": None,
        }

    events_count = int(data.get("eventsCount") or 0)
    match_info = data.get("matchInfo") if isinstance(data.get("matchInfo"), dict) else {}
    weather_summary = match_info.get("weather") if isinstance(match_info, dict) else None

    scores = data.get("scores") if isinstance(data.get("scores"), dict) else {}
    score_home, score_away, match_minute, _ = extract_live_score_and_minute(
        scores, str(data.get("periodName") or "")
    )

    tablo_stats = scores.get("tabloStats")
    groups_map = _extract_event_groups_map(game_events_payload)

    # Optional groupId 17 (Over/Under) metadata
    over_under_meta: Dict[str, Dict[str, float]] = {}
    for ev in groups_map.get(17, []):
        blocked = bool(ev.get("blocked") or ev.get("B") or False)
        if blocked:
            continue
        ev_type = ev.get("type") if "type" in ev else ev.get("T")
        param = float(ev.get("parameter") if "parameter" in ev else ev.get("P", 0.0) or 0.0)
        coef = (
            ev.get("coef")
            if "coef" in ev
            else (ev.get("cf") if "cf" in ev else ev.get("C"))
        )
        if coef is None:
            continue
        key = f"{param:.2f}"
        over_under_meta.setdefault(key, {})
        if ev_type == 9:
            over_under_meta[key]["over"] = float(coef)
        elif ev_type == 10:
            over_under_meta[key]["under"] = float(coef)

    live_stats: Optional[Dict[str, Any]] = None
    if tablo_stats or over_under_meta:
        live_stats = {}
        if tablo_stats:
            live_stats["tabloStats"] = tablo_stats
        if over_under_meta:
            live_stats["overUnder"] = over_under_meta

    return {
        "events_count": events_count,
        "weather_summary": weather_summary,
        "score_home": score_home,
        "score_away": score_away,
        "match_minute": match_minute,
        "live_stats": live_stats,
    }


def parse_game_events_snapshot(
    game_events_payload: Dict[str, Any],
    const_id: int,
    checkpoint_tag: str,
    phase: str,
    config: Optional[AppConfig] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Full pipeline for a checkpoint snapshot:
    1. Extracts all valid unblocked handicap candidates (std_hdp, asian_hdp, synthetic_0.5).
    2. Selects `main_balanced_line` + 1 adjacent line above and 1 below (3 rows).
    3. Extracts contextual metadata (`events_count`, `weather_summary`, `scores`, `tabloStats`).
    4. Returns `(snapshot_rows_for_db, metadata_dict)`.
    """
    candidates = extract_all_handicap_candidates(game_events_payload, config=config)
    selected = select_three_balanced_lines(candidates)
    meta = extract_contextual_metadata(game_events_payload)

    rows = [
        line.to_snapshot_row(
            const_id=const_id,
            checkpoint_tag=checkpoint_tag,
            phase=phase,
            match_minute=meta["match_minute"],
            score_home=meta["score_home"],
            score_away=meta["score_away"],
            live_stats=meta["live_stats"],
        )
        for line in selected
    ]
    return rows, meta
