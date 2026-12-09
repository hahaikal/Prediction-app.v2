"""Zeus Sportsbook GraphQL Persisted Query client, cross-book matcher, and Handicap parser."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from src.config import AppConfig
from src.workers.ft_settlement_worker import compute_team_similarity

logger = logging.getLogger(__name__)

_DEFAULT_ZEUS_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_NEUTRAL_TAG_RE = re.compile(r"(?:\s*\([nN]\)\s*|\s+[nN]$)")


class ZeusUnauthenticatedError(RuntimeError):
    """Raised when Zeus GraphQL API rejects the current `ZEUS_TOKEN` as UNAUTHENTICATED."""


def redact_zeus_token(text: str, token: Optional[str], *extra_secrets: Optional[str]) -> str:
    """Redact raw and URL-encoded occurrences of `ZEUS_TOKEN` and heartbeat secrets from logs/alerts."""
    if not text:
        return ""
    cleaned = str(text)
    if token:
        cleaned = cleaned.replace(token, "<REDACTED_ZEUS_TOKEN>")
        encoded = urllib.parse.quote(token, safe="")
        if encoded:
            cleaned = cleaned.replace(encoded, "<REDACTED_ZEUS_TOKEN>")
    for secret in extra_secrets:
        if secret and str(secret).strip():
            s = str(secret).strip()
            cleaned = cleaned.replace(s, "<REDACTED_ZEUS_SECRET>")
    return cleaned


def indo_to_decimal(indo_price: float) -> Optional[float]:
    """
    Convert native Indo odds (`>= +1.0` or `<= -1.0`) to 4-decimal European/Decimal odds:
      - `+x` (`x >= 1.0`)  -> `1.0 + x`
      - `-x` (`x <= -1.0`) -> `1.0 + 1.0 / abs(x)`
    Values inside `(-1.0, 1.0)` are invalid in Indo odds format and return `None`.
    """
    try:
        val = float(indo_price)
    except (TypeError, ValueError):
        return None
    if -1.0 < val < 1.0:
        return None
    if val >= 1.0:
        return round(1.0 + val, 4)
    return round(1.0 + (1.0 / abs(val)), 4)


def clean_zeus_team_name(name: Optional[str]) -> str:
    """Strip Zeus neutral-venue suffixes such as `'(n)'` before fuzzy team matching."""
    raw = str(name or "").strip()
    if not raw:
        return ""
    cleaned = _NEUTRAL_TAG_RE.sub(" ", raw)
    return re.sub(r"\s+", " ", cleaned).strip()


def _parse_zeus_utc4_timestamp(raw_ts: Optional[str]) -> Optional[datetime]:
    """Parse Zeus ISO timestamp string (`UTC-4`, fractional seconds stripped) into UTC datetime."""
    if not raw_ts:
        return None
    text = str(raw_ts).strip()
    if not text:
        return None
    if text.endswith("Z") or "+" in text[10:]:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt.astimezone(timezone.utc)
        except ValueError:
            return None
    base = text.split(".", 1)[0]
    try:
        dt_utc4 = datetime.strptime(base, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return dt_utc4.replace(tzinfo=timezone.utc) + timedelta(hours=4)


def parse_zeus_kickoff_utc(real_kickoff_time: Optional[str]) -> Optional[datetime]:
    """Convert Zeus `realKickoffTime` (`UTC-4` when `timeZone='UTC__4'`) into UTC datetime."""
    return _parse_zeus_utc4_timestamp(real_kickoff_time)


def estimate_zeus_live_minute(
    zeus_event: Mapping[str, Any],
    now: Optional[datetime] = None,
) -> Optional[int]:
    """
    Estimate active football match minute from Zeus `mainMarketEventResult.extraInfo`.
    - `period == 1`: `1 + elapsed_minutes` (bounded `[1, 55]`)
    - `period == 5`: Half Time (`45`)
    - `period == 2`: `46 + elapsed_minutes` (bounded `[46, 105]`)
    """
    mmer = zeus_event.get("mainMarketEventResult")
    if not isinstance(mmer, Mapping):
        return None
    extra = mmer.get("extraInfo")
    if not isinstance(extra, Mapping):
        return None

    try:
        period = int(extra.get("period") or 0)
    except (TypeError, ValueError):
        return None

    if period == 5:
        return 45
    if period not in (1, 2):
        return None

    start_utc = _parse_zeus_utc4_timestamp(extra.get("periodStartTime"))
    if start_utc is None:
        return 46 if period == 2 else 1

    current_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    elapsed_min = max(0, int((current_utc - start_utc).total_seconds() // 60))
    if period == 1:
        return min(55, 1 + elapsed_min)
    return min(105, 46 + elapsed_min)


@dataclass
class _CatalogCacheEntry:
    fetched_mono: float
    events_by_id: Dict[int, Dict[str, Any]]
    events_list: List[Dict[str, Any]]


class ZeusClient:
    """
    Direct-Wi-Fi Apollo Persisted Query client for Zeus Sportsbook (`EventsQuery` & `OddsQuery`).
    Intentionally NEVER uses `AppConfig.proxy_url` (which is reserved strictly for 1xBet).
    """

    def __init__(
        self,
        config: AppConfig,
        urlopen_fn: Optional[Callable[..., Any]] = None,
        env_path: Optional[Path] = None,
    ) -> None:
        self.config = config
        self._urlopen = urlopen_fn if urlopen_fn is not None else urllib.request.urlopen
        self._catalog_locks: Dict[bool, asyncio.Lock] = {
            False: asyncio.Lock(),
            True: asyncio.Lock(),
        }
        self._catalog_cache: Dict[bool, _CatalogCacheEntry] = {}
        self._token_refresh_lock = asyncio.Lock()
        self._last_token_refresh_mono: float = 0.0

        resolved_env: Optional[Path] = None
        if env_path is not None:
            resolved_env = Path(env_path)
        else:
            project_env = Path(__file__).resolve().parent.parent.parent / ".env"
            if Path(".env").is_file():
                resolved_env = Path(".env")
            elif project_env.is_file():
                resolved_env = project_env
        self._env_path: Optional[Path] = resolved_env
        try:
            self._env_mtime: float = (
                resolved_env.stat().st_mtime
                if (resolved_env is not None and resolved_env.is_file())
                else 0.0
            )
        except OSError:
            self._env_mtime = 0.0

    def maybe_reload_env_credentials(self) -> bool:
        """
        Hot-reload `ZEUS_TOKEN` and Zeus heartbeat credentials if the `.env` file mtime changed.
        Clears cached `EventsQuery` catalogs when `ZEUS_TOKEN` rotates so daemon restarts aren't required.
        """
        if self._env_path is None:
            return False
        try:
            current_mtime = self._env_path.stat().st_mtime
        except OSError:
            return False
        if current_mtime == self._env_mtime:
            return False

        try:
            raw_lines = self._env_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return False

        self._env_mtime = current_mtime
        parsed: Dict[str, str] = {}
        for raw_line in raw_lines:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            parsed[key.strip()] = val.strip().strip("'").strip('"')

        updates: Dict[str, Any] = {}
        reloaded = False
        new_token = parsed.get("ZEUS_TOKEN", "")
        if new_token and new_token != self.config.zeus_token:
            updates["zeus_token"] = new_token
            self._catalog_cache.clear()
            logger.info("Hot-reloaded updated ZEUS_TOKEN from .env")
            reloaded = True

        hb_updated = False
        for env_key, attr_name in (
            ("ZEUS_HEARTBEAT_COOKIE", "zeus_heartbeat_cookie"),
            ("ZEUS_HEARTBEAT_AUTH_HEADER", "zeus_heartbeat_auth_header"),
            ("ZEUS_HEARTBEAT_SID", "zeus_heartbeat_sid"),
        ):
            if env_key in parsed and parsed[env_key] != getattr(self.config, attr_name):
                updates[attr_name] = parsed[env_key]
                hb_updated = True

        if updates:
            self.config = replace(self.config, **updates)

        if hb_updated:
            logger.info("Hot-reloaded Zeus heartbeat credentials from .env")
            reloaded = True

        return reloaded

    def _persist_zeus_token_to_env(self, new_token: str) -> None:
        """Persist refreshed `ZEUS_TOKEN` to `.env` safely and sync `_env_mtime`."""
        if self._env_path is None or not new_token:
            return
        try:
            if not self._env_path.is_file():
                return
            lines = self._env_path.read_text(encoding="utf-8").splitlines()
            replaced = False
            out_lines: List[str] = []
            for raw_line in lines:
                s = raw_line.strip()
                if s and not s.startswith("#") and "=" in raw_line:
                    k = raw_line.split("=", 1)[0].strip()
                    if k == "ZEUS_TOKEN":
                        out_lines.append(f"ZEUS_TOKEN={new_token}")
                        replaced = True
                        continue
                out_lines.append(raw_line)
            if not replaced:
                out_lines.append(f"ZEUS_TOKEN={new_token}")
            self._env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
            self._env_mtime = self._env_path.stat().st_mtime
        except OSError as exc:
            logger.warning("Could not persist refreshed ZEUS_TOKEN to %s: %s", self._env_path, exc)

    async def _execute_query_with_auto_refresh(
        self,
        operation_name: str,
        variables: Dict[str, Any],
        sha256_hash: str,
    ) -> Dict[str, Any]:
        """Execute GraphQL persisted query; if UNAUTHENTICATED, refresh token via `getOddsApiToken` and retry once."""
        try:
            return await asyncio.to_thread(
                self._execute_query_sync,
                operation_name,
                variables,
                sha256_hash,
            )
        except ZeusUnauthenticatedError:
            if not self.config.is_zeus_token_refresh_ready:
                raise
            await self.refresh_odds_token(force=False, min_interval_sec=30.0)
            variables["query"]["token"] = self.config.zeus_token
            return await asyncio.to_thread(
                self._execute_query_sync,
                operation_name,
                variables,
                sha256_hash,
            )

    def _build_query_url(
        self,
        operation_name: str,
        variables: Dict[str, Any],
        sha256_hash: str,
    ) -> str:
        params = urllib.parse.urlencode(
            {
                "operationName": operation_name,
                "variables": json.dumps(variables, separators=(",", ":")),
                "extensions": json.dumps(
                    {"persistedQuery": {"version": 1, "sha256Hash": sha256_hash}},
                    separators=(",", ":"),
                ),
            }
        )
        return f"{self.config.zeus_api_url.rstrip('/')}?{params}"

    def _execute_query_sync(
        self,
        operation_name: str,
        variables: Dict[str, Any],
        sha256_hash: str,
    ) -> Dict[str, Any]:
        token = self.config.zeus_token
        if not token:
            raise ZeusUnauthenticatedError("ZEUS_TOKEN is empty.")

        url = self._build_query_url(operation_name, variables, sha256_hash)
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": _DEFAULT_ZEUS_USER_AGENT,
                "Accept": "*/*",
            },
            method="GET",
        )
        try:
            with self._urlopen(req, timeout=self.config.zeus_timeout_sec) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            finally:
                exc.close()
            if exc.code == 401 or "UNAUTHENTICATED" in err_body.upper():
                raise ZeusUnauthenticatedError(
                    redact_zeus_token(f"Zeus HTTP {exc.code}: {err_body[:200]}", token)
                ) from exc
            raise RuntimeError(
                redact_zeus_token(f"Zeus HTTP {exc.code} on {operation_name}: {err_body[:200]}", token)
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                redact_zeus_token(f"Zeus request error on {operation_name}: {exc}", token)
            ) from exc

        payload = json.loads(raw_body) if raw_body.strip() else {}
        if not isinstance(payload, dict):
            raise RuntimeError(f"Unexpected Zeus payload type for {operation_name}")

        errors = payload.get("errors")
        if isinstance(errors, list) and errors:
            for err in errors:
                msg = str((err or {}).get("message") or "") if isinstance(err, Mapping) else str(err)
                ext = (err or {}).get("extensions") if isinstance(err, Mapping) else None
                code = str(ext.get("code") or "") if isinstance(ext, Mapping) else ""
                if "UNAUTHENTICATED" in msg.upper() or "UNAUTHENTICATED" in code.upper():
                    raise ZeusUnauthenticatedError(
                        redact_zeus_token(f"Zeus {operation_name} returned UNAUTHENTICATED", token)
                    )
            raise RuntimeError(
                redact_zeus_token(f"Zeus {operation_name} GraphQL errors: {errors[:2]}", token)
            )
        return payload

    async def get_catalog(
        self,
        is_live: bool,
        force_refresh: bool = False,
    ) -> Dict[int, Dict[str, Any]]:
        """
        Return cached Zeus `EventsQuery` map `{zeus_event_id: event}` using TTL
        (`zeus_catalog_ttl_live_sec` for Live, `zeus_catalog_ttl_prematch_sec` for Pre-Match).
        """
        self.maybe_reload_env_credentials()
        ttl = (
            float(self.config.zeus_catalog_ttl_live_sec)
            if is_live
            else float(self.config.zeus_catalog_ttl_prematch_sec)
        )
        cached = self._catalog_cache.get(is_live)
        now_mono = time.monotonic()
        if not force_refresh and cached is not None and (now_mono - cached.fetched_mono) < ttl:
            return cached.events_by_id

        async with self._catalog_locks[is_live]:
            cached = self._catalog_cache.get(is_live)
            now_mono = time.monotonic()
            if not force_refresh and cached is not None and (now_mono - cached.fetched_mono) < ttl:
                return cached.events_by_id

            preset = "Live" if is_live else "NonLive"
            variables = {
                "query": {
                    "sport": "Soccer",
                    "filter": {"presetFilter": preset, "date": "All"},
                    "oddsCategory": "All",
                    "timeZone": "UTC__4",
                    "lang": "ID_ID",
                    "token": self.config.zeus_token,
                }
            }
            payload = await self._execute_query_with_auto_refresh(
                "EventsQuery",
                variables,
                self.config.zeus_events_hash,
            )
            events_raw = ((payload.get("data") or {}).get("events")) or []
            by_id: Dict[int, Dict[str, Any]] = {}
            ev_list: List[Dict[str, Any]] = []
            for ev in events_raw:
                if not isinstance(ev, dict) or ev.get("id") is None:
                    continue
                sport_type = str(((ev.get("tournament") or {}).get("sport") or {}).get("sportType") or "")
                if sport_type and sport_type != "Soccer":
                    continue
                eid = int(ev["id"])
                by_id[eid] = ev
                ev_list.append(ev)

            self._catalog_cache[is_live] = _CatalogCacheEntry(
                fetched_mono=time.monotonic(),
                events_by_id=by_id,
                events_list=ev_list,
            )
            return by_id

    async def resolve_event_for_match(
        self,
        match: Mapping[str, Any],
        is_live: bool,
        cached_zeus_id: Optional[int] = None,
    ) -> Optional[Tuple[Dict[str, Any], float]]:
        """
        Resolve the corresponding Zeus event for a 1xBet match (`const_id`).
        Uses fast-path `cached_zeus_id` first, then falls back to kickoff (`<= 90m`),
        fuzzy team similarity (`min >= threshold`), and non-swapped orientation guard.
        """
        catalog = await self.get_catalog(is_live=is_live)
        if not catalog:
            return None

        ox_home = str(match.get("home_team") or "").strip()
        ox_away = str(match.get("away_team") or "").strip()
        if not ox_home or not ox_away:
            return None

        if cached_zeus_id is not None:
            direct = catalog.get(int(cached_zeus_id))
            if direct is not None:
                zh = clean_zeus_team_name((direct.get("homeTeam") or {}).get("teamName"))
                za = clean_zeus_team_name((direct.get("awayTeam") or {}).get("teamName"))
                sim_straight = min(
                    compute_team_similarity(ox_home, zh),
                    compute_team_similarity(ox_away, za),
                )
                if sim_straight >= 60.0:
                    return direct, round(sim_straight, 2)

        ko_raw = match.get("kickoff_ts")
        ox_ko_utc: Optional[datetime] = None
        if isinstance(ko_raw, datetime):
            ox_ko_utc = ko_raw.astimezone(timezone.utc) if ko_raw.tzinfo else ko_raw.replace(tzinfo=timezone.utc)
        elif ko_raw:
            try:
                parsed = datetime.fromisoformat(str(ko_raw).replace("Z", "+00:00"))
                ox_ko_utc = parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
            except ValueError:
                ox_ko_utc = None

        threshold = float(self.config.zeus_match_similarity_threshold)
        best_event: Optional[Dict[str, Any]] = None
        best_key: Tuple[float, float, float] = (-1.0, -1.0, -1e9)
        best_sim: float = 0.0

        for ev in catalog.values():
            zh = clean_zeus_team_name((ev.get("homeTeam") or {}).get("teamName"))
            za = clean_zeus_team_name((ev.get("awayTeam") or {}).get("teamName"))
            if not zh or not za:
                continue

            diff_min = 0.0
            if ox_ko_utc is not None:
                z_ko_utc = parse_zeus_kickoff_utc(ev.get("realKickoffTime"))
                if z_ko_utc is None:
                    continue
                diff_min = abs((z_ko_utc - ox_ko_utc).total_seconds()) / 60.0
                if diff_min > 90.0:
                    continue

            sim_h = compute_team_similarity(ox_home, zh)
            if sim_h < threshold:
                continue
            sim_a = compute_team_similarity(ox_away, za)
            if sim_a < threshold:
                continue

            # Anti-swap orientation guard: home+away must strictly beat flipped teams
            sim_flipped = compute_team_similarity(ox_home, za) + compute_team_similarity(ox_away, zh)
            if (sim_h + sim_a) <= sim_flipped:
                continue

            min_sim = min(sim_h, sim_a)
            rank = (min_sim, (sim_h + sim_a) / 2.0, -diff_min)
            if rank > best_key:
                best_key = rank
                best_event = ev
                best_sim = min_sim

        if best_event is None:
            return None
        return best_event, round(best_sim, 2)

    async def fetch_event_odds(
        self,
        zeus_event_id: int,
        is_live: bool,
        price_style: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Fetch full market odds for `zeus_event_id` (defaults to `config.zeus_price_style`, `'Indo'`)."""
        self.maybe_reload_env_credentials()
        raw_ps = (price_style or self.config.zeus_price_style or "Indo").strip().lower()
        eff_style = "Euro" if raw_ps == "euro" else "Indo"
        variables = {
            "query": {
                "id": int(zeus_event_id),
                "filter": "Live" if is_live else "NonLive",
                "marketFilter": "All",
                "oddsCategory": "All",
                "priceStyle": eff_style,
                "lang": "ID_ID",
                "token": self.config.zeus_token,
            }
        }
        payload = await self._execute_query_with_auto_refresh(
            "OddsQuery",
            variables,
            self.config.zeus_odds_hash,
        )
        event_odds = ((payload.get("data") or {}).get("eventOdds")) or []
        return [item for item in event_odds if isinstance(item, dict)]

    def _execute_sportsbook_auth_sync(
        self,
        url: str,
        *,
        method: str,
        data: Optional[bytes],
        label: str,
    ) -> Dict[str, Any]:
        """Execute direct-Wi-Fi `sportsbook-auth` request with credential redaction."""
        target = url.strip()
        cookie = self.config.zeus_heartbeat_cookie.strip()
        auth_hdr = self.config.zeus_heartbeat_auth_header.strip()
        sid = self.config.zeus_heartbeat_sid.strip()
        origin = self.config.zeus_heartbeat_origin.strip().rstrip("/")
        if not target or (not cookie and not auth_hdr):
            raise ValueError(f"{label} URL or credentials are missing.")

        headers: Dict[str, str] = {
            "User-Agent": _DEFAULT_ZEUS_USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Origin": origin,
            "Referer": f"{origin}/",
        }
        if cookie:
            headers["Cookie"] = cookie
        if auth_hdr:
            headers["Authorization"] = auth_hdr
        if sid:
            headers["x-sb-sid"] = sid

        req = urllib.request.Request(target, data=data, headers=headers, method=method)
        try:
            with self._urlopen(req, timeout=self.config.zeus_timeout_sec) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            finally:
                exc.close()
            safe_err = redact_zeus_token(
                f"{label} HTTP {exc.code}: {err_body[:200]}",
                self.config.zeus_token,
                cookie,
                auth_hdr,
                sid,
            )
            if exc.code == 401 or "UNAUTHENTICATED" in err_body.upper():
                raise ZeusUnauthenticatedError(safe_err) from exc
            raise RuntimeError(safe_err) from exc
        except Exception as exc:
            raise RuntimeError(
                redact_zeus_token(
                    f"{label} error: {exc}",
                    self.config.zeus_token,
                    cookie,
                    auth_hdr,
                    sid,
                )
            ) from exc

        payload = json.loads(raw_body) if raw_body.strip() else {}
        if isinstance(payload, Mapping):
            err_code = payload.get("errorCode")
            res_flag = payload.get("result")
            if (err_code not in (0, None)) or (res_flag is False):
                msg = str(payload.get("message") or f"{label} rejected")
                raise ZeusUnauthenticatedError(
                    redact_zeus_token(
                        f"{label} rejected (errorCode={err_code}): {msg}",
                        self.config.zeus_token,
                        cookie,
                        auth_hdr,
                        sid,
                    )
                )
            return dict(payload)
        return {}

    def _send_heartbeat_sync(self) -> Dict[str, Any]:
        """Send one direct-Wi-Fi `POST /api/Auth/heartbeat` keep-alive request."""
        return self._execute_sportsbook_auth_sync(
            self.config.zeus_heartbeat_url,
            method="POST",
            data=b"",
            label="Zeus heartbeat",
        )

    async def send_heartbeat(self) -> Dict[str, Any]:
        """Async wrapper executing `POST /api/Auth/heartbeat` in a background thread."""
        self.maybe_reload_env_credentials()
        return await asyncio.to_thread(self._send_heartbeat_sync)

    def _fetch_fresh_odds_token_sync(self) -> str:
        """Fetch a newly minted GraphQL `ZEUS_TOKEN` from `GET /api/OddsApi/getOddsApiToken`."""
        payload = self._execute_sportsbook_auth_sync(
            self.config.zeus_token_refresh_url,
            method="GET",
            data=None,
            label="Zeus getOddsApiToken",
        )
        res = payload.get("result")
        new_tok = ""
        if isinstance(res, str):
            new_tok = res.strip()
        elif isinstance(res, Mapping):
            new_tok = str(res.get("token") or res.get("oddsApiToken") or "").strip()

        if not new_tok:
            raise ZeusUnauthenticatedError(
                redact_zeus_token(
                    "Zeus getOddsApiToken returned empty token",
                    self.config.zeus_token,
                    self.config.zeus_heartbeat_cookie,
                    self.config.zeus_heartbeat_auth_header,
                    self.config.zeus_heartbeat_sid,
                )
            )
        return new_tok

    async def refresh_odds_token(
        self,
        force: bool = False,
        min_interval_sec: float = 30.0,
    ) -> str:
        """
        Mint a fresh `ZEUS_TOKEN` from `getOddsApiToken`, update `config`, clear stale
        `EventsQuery` cache, and persist to `.env` atomically under `_token_refresh_lock`.
        """
        async with self._token_refresh_lock:
            self.maybe_reload_env_credentials()
            now_mono = time.monotonic()
            if (
                not force
                and self._last_token_refresh_mono > 0.0
                and (now_mono - self._last_token_refresh_mono) < min_interval_sec
                and self.config.zeus_token.strip()
            ):
                return self.config.zeus_token

            new_token = await asyncio.to_thread(self._fetch_fresh_odds_token_sync)
            self.config = replace(self.config, zeus_token=new_token)
            self._catalog_cache.clear()
            self._last_token_refresh_mono = time.monotonic()
            self._persist_zeus_token_to_env(new_token)
            logger.info("Auto-refreshed ZEUS_TOKEN via getOddsApiToken (len=%d)", len(new_token))
            return new_token


def _normalize_zero(value: float) -> float:
    return 0.0 if abs(value) < 1e-9 else value


def _compute_2way_metrics(
    odds_home: float,
    odds_away: float,
    max_diff: float,
    max_margin: float,
) -> Dict[str, Any]:
    p_h_raw = 1.0 / odds_home
    p_a_raw = 1.0 / odds_away
    total_raw = p_h_raw + p_a_raw
    margin_pct = round((total_raw - 1.0) * 100.0, 2)
    prob_home_novig = round(p_h_raw / total_raw, 4)
    odds_diff = round(abs(odds_home - odds_away), 4)
    label = "balanced" if (odds_diff <= max_diff and margin_pct <= max_margin) else "skewed"
    return {
        "odds_diff": odds_diff,
        "margin_pct": margin_pct,
        "prob_home_novig": prob_home_novig,
        "market_balance_label": label,
    }


def parse_zeus_odds_snapshot(
    *,
    const_id: int,
    zeus_event: Mapping[str, Any],
    event_odds: Sequence[Mapping[str, Any]],
    checkpoint_tag: str,
    phase: str,
    ox_rows: Sequence[Mapping[str, Any]],
    ox_score_home: int = 0,
    ox_score_away: int = 0,
    match_similarity: Optional[float] = None,
    capture_delta_ms: Optional[int] = None,
    captured_at: Optional[str] = None,
    config: Optional[AppConfig] = None,
    now: Optional[datetime] = None,
    price_style: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Parse Zeus Full-Time Asian Handicap (`marketType='Handicap'`, `marketGroup.id=0`,
    `status='Running'`), defaulting to native `Indo` kei (converted to 4-decimal Decimal)
    with full support for `Euro` Decimal mode (`pipeline_state/02_model_matematika.md` §13).
    """
    cfg = config or AppConfig()
    eff_style = (
        "Euro"
        if (price_style or cfg.zeus_price_style or "Indo").strip().lower() == "euro"
        else "Indo"
    )
    zeus_event_id = int(zeus_event["id"])

    mmer = zeus_event.get("mainMarketEventResult")
    mmer_map = mmer if isinstance(mmer, Mapping) else {}
    if phase == "live":
        z_sh = int(mmer_map.get("liveHomeScore") or 0)
        z_sa = int(mmer_map.get("liveAwayScore") or 0)
        eff_ox_sh = int(ox_score_home)
        eff_ox_sa = int(ox_score_away)
        z_minute = estimate_zeus_live_minute(zeus_event, now=now)
    else:
        z_sh = 0
        z_sa = 0
        eff_ox_sh = 0
        eff_ox_sa = 0
        z_minute = None

    tournament = zeus_event.get("tournament")
    tournament_size = (
        str(tournament.get("tournamentSize") or "")
        if isinstance(tournament, Mapping) and tournament.get("tournamentSize")
        else None
    )
    extra_info = mmer_map.get("extraInfo") if isinstance(mmer_map.get("extraInfo"), Mapping) else None

    dedup_by_full_line: Dict[float, Dict[str, Any]] = {}
    for item in event_odds:
        if item.get("marketType") != "Handicap":
            continue
        er = item.get("eventResult")
        if not isinstance(er, Mapping):
            continue
        mg = er.get("marketGroup")
        mg_id = int(mg.get("id") or 0) if isinstance(mg, Mapping) else -1
        if mg_id != 0:
            continue
        if str(item.get("status") or "").strip().lower() != "running":
            continue

        raw_pt = item.get("point")
        if raw_pt is None:
            continue
        prices = item.get("prices")
        if not isinstance(prices, Sequence):
            continue
        price_map: Dict[str, float] = {}
        for p in prices:
            if isinstance(p, Mapping) and p.get("option") and p.get("price") is not None:
                try:
                    price_map[str(p["option"])] = float(p["price"])
                except (TypeError, ValueError):
                    continue
        oh_raw = price_map.get("h")
        oa_raw = price_map.get("a")
        if oh_raw is None or oa_raw is None:
            continue

        if eff_style == "Indo":
            oh_indo: Optional[float] = round(float(oh_raw), 4)
            oa_indo: Optional[float] = round(float(oa_raw), 4)
            oh = indo_to_decimal(oh_raw)
            oa = indo_to_decimal(oa_raw)
            if oh is None or oa is None:
                continue
        else:
            if oh_raw <= 1.0 or oa_raw <= 1.0:
                continue
            oh_indo = None
            oa_indo = None
            oh = round(float(oh_raw), 4)
            oa = round(float(oa_raw), 4)

        pt_float = round(float(raw_pt), 2)
        line_rem = _normalize_zero(round(-pt_float, 2))
        line_full = (
            _normalize_zero(round(line_rem - (z_sh - z_sa), 2))
            if phase == "live"
            else line_rem
        )
        metrics = _compute_2way_metrics(
            oh,
            oa,
            max_diff=cfg.max_balanced_odds_diff,
            max_margin=cfg.max_balanced_margin_pct,
        )
        sort_order = int(item.get("sortOrder") or 0)
        candidate = {
            "raw_point": pt_float,
            "handicap_line_remaining": line_rem,
            "handicap_line_full": line_full,
            "odds_home_indo": oh_indo,
            "odds_away_indo": oa_indo,
            "odds_home": oh,
            "odds_away": oa,
            **metrics,
            "sort_order": sort_order,
            "zeus_meta": {
                "oddsId": item.get("id"),
                "priceStyle": eff_style,
                "liveHandicapType": er.get("liveHandicapType"),
                "nonLiveHandicapType": er.get("nonLiveHandicapType"),
                "extraInfo": extra_info,
            },
        }
        prev = dedup_by_full_line.get(line_full)
        if prev is None or (metrics["odds_diff"], -sort_order) < (
            prev["odds_diff"],
            -prev["sort_order"],
        ):
            dedup_by_full_line[line_full] = candidate

    if not dedup_by_full_line:
        return []

    candidates = sorted(dedup_by_full_line.values(), key=lambda c: c["handicap_line_full"])
    main_idx = min(
        range(len(candidates)),
        key=lambda i: (candidates[i]["odds_diff"], abs(candidates[i]["handicap_line_full"])),
    )
    z_main = candidates[main_idx]

    ox_main = next((r for r in ox_rows if r.get("is_main_balanced")), None)
    if ox_main is None and ox_rows:
        ox_main = min(
            ox_rows,
            key=lambda r: (float(r.get("odds_diff") or 99.0), abs(float(r.get("handicap_line") or 0.0))),
        )
    ox_by_line: Dict[float, Mapping[str, Any]] = {
        _normalize_zero(round(float(r["handicap_line"]), 2)): r
        for r in ox_rows
        if r.get("handicap_line") is not None
    }

    start_idx = max(0, main_idx - 1)
    end_idx = min(len(candidates), start_idx + 3)
    if end_idx - start_idx < 3:
        start_idx = max(0, end_idx - 3)
    selected_indices = list(range(start_idx, end_idx))

    if ox_main is not None and ox_main.get("handicap_line") is not None:
        ox_main_line_val = _normalize_zero(round(float(ox_main["handicap_line"]), 2))
        for idx, cand in enumerate(candidates):
            if cand["handicap_line_full"] == ox_main_line_val and idx not in selected_indices:
                selected_indices.append(idx)
                break
        selected_indices.sort()

    score_synced = True if phase == "pre_match" else (z_sh == eff_ox_sh and z_sa == eff_ox_sa)
    eff_captured_at = captured_at or datetime.now(timezone.utc).isoformat()

    rows: List[Dict[str, Any]] = []
    for idx in selected_indices:
        cand = candidates[idx]
        is_main = idx == main_idx
        row: Dict[str, Any] = {
            "const_id": int(const_id),
            "zeus_event_id": zeus_event_id,
            "captured_at": eff_captured_at,
            "checkpoint_tag": checkpoint_tag,
            "phase": phase,
            "capture_delta_ms": capture_delta_ms,
            "match_similarity": match_similarity,
            "tournament_size": tournament_size,
            "zeus_match_minute": z_minute,
            "zeus_score_home": z_sh,
            "zeus_score_away": z_sa,
            "ox_score_home": eff_ox_sh,
            "ox_score_away": eff_ox_sa,
            "score_synced": score_synced,
            "zeus_raw_point": cand["raw_point"],
            "handicap_line_remaining": cand["handicap_line_remaining"],
            "handicap_line_full": cand["handicap_line_full"],
            "odds_home_indo": cand["odds_home_indo"],
            "odds_away_indo": cand["odds_away_indo"],
            "odds_home": cand["odds_home"],
            "odds_away": cand["odds_away"],
            "odds_diff": cand["odds_diff"],
            "margin_pct": cand["margin_pct"],
            "prob_home_novig": cand["prob_home_novig"],
            "is_main_balanced": is_main,
            "market_balance_label": cand["market_balance_label"],
            "ox_main_handicap_line": None,
            "ox_main_odds_home": None,
            "ox_main_odds_away": None,
            "voor_diff_main": None,
            "same_line_ox_odds_home": None,
            "same_line_ox_odds_away": None,
            "odds_home_diff": None,
            "odds_away_diff": None,
            "prob_home_novig_diff": None,
            "margin_diff_pct": None,
            "zeus_meta": cand["zeus_meta"],
        }

        if score_synced and ox_main is not None and ox_main.get("handicap_line") is not None:
            ox_m_line = _normalize_zero(round(float(ox_main["handicap_line"]), 2))
            row["ox_main_handicap_line"] = ox_m_line
            row["ox_main_odds_home"] = round(float(ox_main["odds_home"]), 4)
            row["ox_main_odds_away"] = round(float(ox_main["odds_away"]), 4)
            row["voor_diff_main"] = _normalize_zero(round(z_main["handicap_line_full"] - ox_m_line, 2))

            same_ox = ox_by_line.get(cand["handicap_line_full"])
            if same_ox is not None:
                sox_h = round(float(same_ox["odds_home"]), 4)
                sox_a = round(float(same_ox["odds_away"]), 4)
                sox_prob = (
                    round(float(same_ox["prob_home_novig"]), 4)
                    if same_ox.get("prob_home_novig") is not None
                    else _compute_2way_metrics(sox_h, sox_a, cfg.max_balanced_odds_diff, cfg.max_balanced_margin_pct)["prob_home_novig"]
                )
                sox_margin = (
                    round(float(same_ox["margin_pct"]), 2)
                    if same_ox.get("margin_pct") is not None
                    else _compute_2way_metrics(sox_h, sox_a, cfg.max_balanced_odds_diff, cfg.max_balanced_margin_pct)["margin_pct"]
                )
                row["same_line_ox_odds_home"] = sox_h
                row["same_line_ox_odds_away"] = sox_a
                row["odds_home_diff"] = round(cand["odds_home"] - sox_h, 4)
                row["odds_away_diff"] = round(cand["odds_away"] - sox_a, 4)
                row["prob_home_novig_diff"] = round(cand["prob_home_novig"] - sox_prob, 4)
                row["margin_diff_pct"] = round(cand["margin_pct"] - sox_margin, 2)

        rows.append(row)

    return rows
