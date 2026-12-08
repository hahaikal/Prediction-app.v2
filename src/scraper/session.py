"""Playwright 2-Stage Session & Network Interception client for 1xBet Mirror (with urllib CookieJar fallback)."""

from __future__ import annotations

import asyncio
import gzip
import http.cookiejar
import json
import logging
import random
import time
import urllib.error
import urllib.request
import zlib
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlencode

from src.config import AppConfig, redact_proxy_url
from src.scraper.parser import BLACKLIST_KEYWORDS, unwrap_games_feed

logger = logging.getLogger(__name__)


def _decode_http_body(raw_bytes: bytes, content_encoding: Optional[str] = None) -> str:
    """Decompress `gzip`/`deflate` HTTP bodies gracefully and decode as UTF-8."""
    if not raw_bytes:
        return ""
    enc = (content_encoding or "").strip().lower()
    decoded_bytes = raw_bytes
    if "gzip" in enc or raw_bytes[:2] == b"\x1f\x8b":
        try:
            decoded_bytes = gzip.decompress(raw_bytes)
        except (OSError, EOFError):
            decoded_bytes = raw_bytes
    elif "deflate" in enc:
        try:
            decoded_bytes = zlib.decompress(raw_bytes)
        except zlib.error:
            try:
                decoded_bytes = zlib.decompress(raw_bytes, -zlib.MAX_WBITS)
            except zlib.error:
                decoded_bytes = raw_bytes
    return decoded_bytes.decode("utf-8", errors="replace")


class OneXBetSessionManager:
    """
    Implements Option A (2-Stage) Architecture via Playwright with automatic
    standard-library HTTP client fallback (`urllib.request` + `CookieJar`):
    1. If `playwright` is installed, opens a headless Chromium browser session once
       (with optional Proxy/VPN) to pass Cloudflare / mirror session validation
       and acquire valid cookies & headers.
    2. If `playwright` is not installed in the current environment, falls back to
       an authenticated `urllib.request.OpenerDirector` backed by `http.cookiejar.CookieJar`
       with full browser headers.
    3. Fetches 1xBet JSON endpoints with rate limiting, random jitter, and
       automatic session refresh on HTTP 403/429.
    """

    DEFAULT_USER_AGENT = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._cookie_jar: Optional[http.cookiejar.CookieJar] = None
        self._urllib_opener: Optional[urllib.request.OpenerDirector] = None
        self._mode: str = "uninitialized"  # 'playwright' or 'urllib'
        self._captured_headers: Dict[str, str] = {
            "User-Agent": self.DEFAULT_USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": f"{self.config.onexbet_domain}/en/line/football",
            "X-Requested-With": "XMLHttpRequest",
        }
        self._lock = asyncio.Lock()
        self._refresh_lock = asyncio.Lock()
        self._last_refresh_mono: float = 0.0

    # -------------------------------------------------------------------------
    # Endpoint URL Builders (Tahap 1a, 1b, 2a, 2b)
    # -------------------------------------------------------------------------

    def build_prematch_feed_url(self, count: Optional[int] = None) -> str:
        """Build Tahap 1a Pre-match Football Feed URL (`games1x2`, max count=50 on 1xBet v3)."""
        effective_count = min(int(count or self.config.feed_count), 50)
        params = {
            "cfView": 3,
            "count": effective_count,
            "country": self.config.country_id,
            "fcountry": self.config.country_id,
            "gr": self.config.group_id,
            "grMode": 4,
            "lng": self.config.language,
            "ref": 1,
            "selectedMs": "1.1,2.1,10.1",
        }
        return (
            f"{self.config.onexbet_domain}/service-api/main-line-feed/v3/games1x2?"
            f"{urlencode(params)}"
        )

    def build_live_feed_url(self, count: Optional[int] = None) -> str:
        """Build Tahap 1b Live Football Feed URL (`games1x2`, max count=50 on 1xBet v3)."""
        effective_count = min(int(count or self.config.feed_count), 50)
        params = {
            "cfView": 3,
            "count": effective_count,
            "country": self.config.country_id,
            "fcountry": self.config.country_id,
            "gr": self.config.group_id,
            "grMode": 4,
            "lng": self.config.language,
            "ref": 1,
            "selectedMs": "2.1",
        }
        return (
            f"{self.config.onexbet_domain}/service-api/main-live-feed/v3/games1x2?"
            f"{urlencode(params)}"
        )

    def build_game_events_url(
        self,
        game_id: int,
        is_live: bool = False,
        count_events: int = 1500,
    ) -> str:
        """Build Tahap 2 Detail Pasaran (`gameEvents`) URL for Pre-match or Live."""
        feed_path = "main-live-feed" if is_live else "main-line-feed"
        params = {
            "cfView": 3,
            "countEvents": int(count_events),
            "fcountry": self.config.country_id,
            "gameId": int(game_id),
            "gr": self.config.group_id,
            "grMode": 4,
            "lng": self.config.language,
            "marketType": 1,
            "ref": 1,
            "supportedSpecialType": 1,
        }
        return (
            f"{self.config.onexbet_domain}/service-api/{feed_path}/v3/gameEvents?"
            f"{urlencode(params)}"
        )

    def build_prematch_champs_url(self, tf_minutes: int = 1440) -> str:
        """Build URL to fetch all Football Championships active within `tf_minutes` (`GetChampsZip`)."""
        params = {
            "sport": 1,
            "lng": self.config.language,
            "tf": int(tf_minutes),
            "country": self.config.country_id,
            "gr": self.config.group_id,
        }
        return f"{self.config.onexbet_domain}/service-api/LineFeed/GetChampsZip?{urlencode(params)}"

    def build_prematch_vzip_batch_url(
        self,
        champ_ids: List[int],
        tf_minutes: int = 1440,
        count: int = 50,
    ) -> str:
        """
        Build URL to fetch all Pre-match Football games for a batch of championships (`Get1x2_VZip`).
        NOTE: 1xBet backend strictly requires `champs` IDs to be sorted in ascending numerical order,
        otherwise it returns HTTP 406 NotAcceptableException.
        """
        sorted_ids = sorted({int(cid) for cid in champ_ids})
        champs_csv = ",".join(str(cid) for cid in sorted_ids)
        params = {
            "sports": 1,
            "champs": champs_csv,
            "count": min(int(count), 50),
            "lng": self.config.language,
            "tf": int(tf_minutes),
            "mode": 4,
            "country": self.config.country_id,
            "getEmpty": "true",
            "gr": self.config.group_id,
        }
        return (
            f"{self.config.onexbet_domain}/service-api/LineFeed/Get1x2_VZip?"
            f"{urlencode(params, safe=',')}"
        )

    def build_live_champs_url(self) -> str:
        """
        Build URL to fetch all active Live Football Championships (`LiveFeed/GetChampsZip`).
        NOTE: 1xBet `LiveFeed/*` endpoints reject `gr=1254` with HTTP 406 NotAcceptableException,
        so `gr` is intentionally omitted here.
        """
        params = {
            "sport": 1,
            "lng": self.config.language,
            "country": self.config.country_id,
        }
        return f"{self.config.onexbet_domain}/service-api/LiveFeed/GetChampsZip?{urlencode(params)}"

    def build_live_vzip_url(
        self,
        count: Optional[int] = None,
        champ_ids: Optional[List[int]] = None,
    ) -> str:
        """
        Build URL to fetch full Live Football matches via `/service-api/LiveFeed/Get1x2_VZip`.
        NOTE: `gr` is omitted because `LiveFeed/Get1x2_VZip` returns HTTP 406 if `gr` is passed;
        if `champ_ids` is provided, IDs are sorted in ascending numerical order.
        """
        effective_count = int(count or self.config.live_feed_vzip_count)
        params: Dict[str, Any] = {
            "sports": 1,
            "count": effective_count,
            "lng": self.config.language,
            "mode": 4,
            "country": self.config.country_id,
            "getEmpty": "true",
        }
        if champ_ids:
            sorted_ids = sorted({int(cid) for cid in champ_ids})
            params = {
                "sports": 1,
                "champs": ",".join(str(cid) for cid in sorted_ids),
                "count": effective_count,
                "lng": self.config.language,
                "mode": 4,
                "country": self.config.country_id,
                "getEmpty": "true",
            }
        return (
            f"{self.config.onexbet_domain}/service-api/LiveFeed/Get1x2_VZip?"
            f"{urlencode(params, safe=',')}"
        )

    # -------------------------------------------------------------------------
    # Session Lifecycle & Request Execution
    # -------------------------------------------------------------------------

    def _init_urllib_fallback(self) -> None:
        """Initialize `urllib.request` opener with `CookieJar` and browser headers."""
        self._cookie_jar = http.cookiejar.CookieJar()
        handlers: List[Any] = [urllib.request.HTTPCookieProcessor(self._cookie_jar)]
        if self.config.proxy_url:
            handlers.append(
                urllib.request.ProxyHandler(
                    {"http": self.config.proxy_url, "https": self.config.proxy_url}
                )
            )
            logger.info(
                "Configured 1xBet urllib session proxy: %s",
                redact_proxy_url(self.config.proxy_url),
            )
        self._urllib_opener = urllib.request.build_opener(*handlers)
        self._mode = "urllib"

        # Warm up cookies against main football line page (non-fatal if mirror redirects)
        warmup_url = f"{self.config.onexbet_domain}/en/line/football"
        warmup_headers = {
            "User-Agent": self.DEFAULT_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        req = urllib.request.Request(warmup_url, headers=warmup_headers, method="GET")
        try:
            with self._urllib_opener.open(req, timeout=15) as resp:
                resp.read(1024)
                logger.info(
                    "Warmed up urllib CookieJar session at %s (HTTP %d, cookies=%d)",
                    warmup_url,
                    resp.status,
                    len(self._cookie_jar),
                )
        except Exception as exc:
            logger.debug("Warmup request notice for %s: %s", warmup_url, exc)

    def _urllib_fetch(self, url: str) -> Tuple[int, str]:
        """Synchronous helper executed in a thread pool for urllib fallback mode."""
        if self._urllib_opener is None:
            self._init_urllib_fallback()
        assert self._urllib_opener is not None
        req = urllib.request.Request(url, headers=self._captured_headers, method="GET")
        try:
            with self._urllib_opener.open(req, timeout=20) as resp:
                ce = resp.headers.get("Content-Encoding") if hasattr(resp, "headers") and resp.headers else None
                body = _decode_http_body(resp.read(), ce)
                return resp.status, body
        except urllib.error.HTTPError as exc:
            try:
                ce = exc.headers.get("Content-Encoding") if getattr(exc, "headers", None) else None
                err_body = _decode_http_body(exc.read(), ce)
            finally:
                exc.close()
            return exc.code, err_body

    async def start(self) -> None:
        """
        Launch Playwright browser context and warm up session cookies.
        Automatically falls back to `urllib.request` + `CookieJar` if `playwright` is not installed.
        """
        async with self._lock:
            if self._page is not None or self._urllib_opener is not None:
                return

            try:
                from playwright.async_api import async_playwright  # type: ignore[import-not-found]
            except ImportError:
                logger.info(
                    "Package 'playwright' not installed; activating urllib + CookieJar HTTP fallback."
                )
                await asyncio.to_thread(self._init_urllib_fallback)
                return

            self._playwright = await async_playwright().start()
            launch_kwargs: Dict[str, Any] = {"headless": True}
            if self.config.proxy_url:
                launch_kwargs["proxy"] = {"server": self.config.proxy_url}

            self._browser = await self._playwright.chromium.launch(**launch_kwargs)
            self._context = await self._browser.new_context(user_agent=self.DEFAULT_USER_AGENT)
            self._page = await self._context.new_page()
            self._mode = "playwright"

            def _on_request(request: Any) -> None:
                if "/service-api/" in request.url:
                    for k, v in request.headers.items():
                        if k.lower() in ("user-agent", "accept-language", "referer"):
                            self._captured_headers[k] = v

            self._page.on("request", _on_request)
            logger.info("Warming up 1xBet Playwright session at %s", self.config.onexbet_domain)
            await self._page.goto(
                f"{self.config.onexbet_domain}/en/line/football",
                wait_until="domcontentloaded",
                timeout=45000,
            )
            await asyncio.sleep(random.uniform(1.5, 3.0))

    async def refresh_session(self) -> None:
        """
        Close and recreate session (Playwright or urllib CookieJar) when HTTP 403/429 occurs.
        Debounced via `_refresh_lock` so concurrent `Semaphore(8)` tasks do not trigger
        redundant back-to-back session teardowns.
        """
        async with self._refresh_lock:
            now_mono = time.monotonic()
            if now_mono - self._last_refresh_mono < 5.0 and (
                self._context is not None or self._urllib_opener is not None
            ):
                return
            logger.warning("Refreshing 1xBet session due to HTTP 403/429 or stale cookies...")
            await self.close()
            await asyncio.sleep(random.uniform(1.0, 2.5))
            await self.start()
            self._last_refresh_mono = time.monotonic()

    async def close(self) -> None:
        """Cleanly shut down Playwright or urllib session resources."""
        async with self._lock:
            if self._context is not None:
                await self._context.close()
                self._context = None
            if self._browser is not None:
                await self._browser.close()
                self._browser = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None
            self._page = None
            self._urllib_opener = None
            self._cookie_jar = None
            self._mode = "uninitialized"

    async def fetch_json(self, url: str, max_retries: int = 3) -> Any:
        """
        Fetch a JSON endpoint using the active Playwright or urllib session with lightweight
        jitter (`0.15s - 0.45s` default) and automatic session refresh on HTTP 403 / 429.
        """
        if self._context is None and self._urllib_opener is None:
            await self.start()

        j_min = max(0.0, float(self.config.request_jitter_min_sec))
        j_max = max(j_min, float(self.config.request_jitter_max_sec))

        for attempt in range(1, max_retries + 1):
            await asyncio.sleep(random.uniform(j_min, j_max))
            try:
                if self._context is not None:
                    response = await self._context.request.get(
                        url,
                        headers=self._captured_headers,
                        timeout=20000,
                    )
                    status = response.status
                    text_body = await response.text()
                else:
                    status, text_body = await asyncio.to_thread(self._urllib_fetch, url)

                if status in (403, 429):
                    logger.warning(
                        "HTTP %d on %s (attempt %d/%d). Triggering session refresh.",
                        status,
                        url,
                        attempt,
                        max_retries,
                    )
                    await self.refresh_session()
                    continue

                if status >= 400:
                    raise RuntimeError(f"HTTP {status} returned for {url}")

                if not text_body or not text_body.strip():
                    return {}

                return json.loads(text_body)
            except Exception as exc:
                logger.warning(
                    "Fetch attempt %d/%d failed for %s: %s",
                    attempt,
                    max_retries,
                    url,
                    exc,
                )
                if attempt == max_retries:
                    raise
                await asyncio.sleep(random.uniform(1.0, 2.5) * attempt)

        raise RuntimeError(f"Exhausted retries fetching {url}")

    async def fetch_full_prematch_schedule(
        self,
        tf_minutes: int = 1440,
        max_batches: int = 45,
    ) -> List[Dict[str, Any]]:
        """
        Discover the full 24-48h football pre-match schedule across all leagues:
        1. Fetch active football championships from `/service-api/LineFeed/GetChampsZip`.
        2. Exclude blacklisted / special / alternative / virtual championships.
        3. Pack championships into sorted-ascending ID batches where sum(GC) <= 45 (len <= 15).
        4. Fetch all batches via `/service-api/LineFeed/Get1x2_VZip` + top events from `v3/games1x2`
           and deduplicate by `constId` / `CI`.
        """
        combined_by_const: Dict[int, Dict[str, Any]] = {}

        # 1. Include top events from main-line-feed/v3/games1x2 first
        try:
            top_payload = await self.fetch_json(self.build_prematch_feed_url(count=50))
            for game in unwrap_games_feed(top_payload):
                cid = game.get("constId") or game.get("mainConstId") or game.get("CI")
                if cid:
                    combined_by_const[int(cid)] = game
        except Exception as exc:
            logger.warning("Top events v3/games1x2 fetch warning: %s", exc)

        # 2. Fetch full championship catalog from LineFeed/GetChampsZip
        try:
            champs_payload = await self.fetch_json(
                self.build_prematch_champs_url(tf_minutes=tf_minutes)
            )
            raw_champs = (
                champs_payload.get("Value", []) if isinstance(champs_payload, dict) else []
            )
        except Exception as exc:
            logger.warning("GetChampsZip fetch failed, returning top events only: %s", exc)
            return list(combined_by_const.values())

        valid_champs: List[Dict[str, Any]] = []
        for champ in raw_champs:
            if not isinstance(champ, dict) or "LI" not in champ:
                continue
            lname = str(champ.get("L") or champ.get("LE") or "").lower()
            if any(kw in lname for kw in BLACKLIST_KEYWORDS):
                continue
            valid_champs.append(champ)

        batches: List[List[int]] = []
        cur_ids: List[int] = []
        cur_gc = 0
        for champ in valid_champs:
            gc = int(champ.get("GC") or 1)
            if cur_ids and (cur_gc + gc > 45 or len(cur_ids) >= 15):
                batches.append(sorted(set(cur_ids)))
                cur_ids = []
                cur_gc = 0
            cur_ids.append(int(champ["LI"]))
            cur_gc += gc
        if cur_ids:
            batches.append(sorted(set(cur_ids)))

        batches = batches[:max_batches]
        sem = asyncio.Semaphore(4)

        async def _fetch_batch(b_ids: List[int]) -> List[Dict[str, Any]]:
            async with sem:
                url = self.build_prematch_vzip_batch_url(
                    champ_ids=b_ids, tf_minutes=tf_minutes, count=50
                )
                try:
                    payload = await self.fetch_json(url, max_retries=2)
                    return unwrap_games_feed(payload)
                except Exception as exc:
                    logger.debug("Batch Get1x2_VZip warning for %s: %s", b_ids, exc)
                    return []

        batch_results = await asyncio.gather(*(_fetch_batch(b) for b in batches))
        for games in batch_results:
            for game in games:
                cid = game.get("constId") or game.get("mainConstId") or game.get("CI")
                if cid and int(cid) not in combined_by_const:
                    combined_by_const[int(cid)] = game

        logger.info(
            "Full prematch schedule discovery fetched %d unique raw matches across %d championship batches.",
            len(combined_by_const),
            len(batches),
        )
        return list(combined_by_const.values())

    async def fetch_prematch_feed(
        self,
        count: Optional[int] = None,
        full_schedule: bool = True,
        tf_minutes: int = 1440,
    ) -> Any:
        """
        Fetch Tahap 1a Pre-match Football Feed JSON.
        When `full_schedule=True` (default), discovers the complete schedule across all
        championships via `GetChampsZip` + `Get1x2_VZip` in addition to `v3/games1x2`.
        """
        if full_schedule:
            return await self.fetch_full_prematch_schedule(tf_minutes=tf_minutes)
        return await self.fetch_json(self.build_prematch_feed_url(count=count))

    async def fetch_live_feed(self, count: Optional[int] = None) -> Any:
        """Fetch Tahap 1b Live Football Feed JSON (`main-live-feed/v3/games1x2`)."""
        return await self.fetch_json(self.build_live_feed_url(count=count))

    async def fetch_full_live_feed(self, count: Optional[int] = None) -> List[Dict[str, Any]]:
        """
        Fetch the complete global 1xBet Live Football Feed across all active championships:
        1. Concurrently queries `/service-api/LiveFeed/Get1x2_VZip` (`count=500`),
           `/service-api/main-live-feed/v3/games1x2` (`count=50`), and
           `/service-api/LiveFeed/GetChampsZip` (`sport=1`).
        2. If peak-hour volume exceeds `Get1x2_VZip`'s per-call cap so any non-blacklisted
           live football championship `LI` is missing from the initial VZip payload, fetches
           the remaining championship batches via `LiveFeed/Get1x2_VZip?champs=...`.
        3. Merges and deduplicates across `const_id` (`constId` / `mainConstId` / `CI`) and
           `live_game_id` (`id` / `I`), preserving `constId` from `v3/games1x2` whenever available.
        """
        vzip_url = self.build_live_vzip_url(count=count or self.config.live_feed_vzip_count)
        v3_url = self.build_live_feed_url(count=50)
        champs_url = self.build_live_champs_url()

        vzip_res, v3_res, champs_res = await asyncio.gather(
            self.fetch_json(vzip_url, max_retries=2),
            self.fetch_json(v3_url, max_retries=2),
            self.fetch_json(champs_url, max_retries=2),
            return_exceptions=True,
        )

        vzip_games: List[Dict[str, Any]] = []
        if not isinstance(vzip_res, BaseException):
            vzip_games.extend(unwrap_games_feed(vzip_res))
        else:
            logger.warning("LiveFeed/Get1x2_VZip fetch warning: %s", vzip_res)

        v3_games: List[Dict[str, Any]] = []
        if not isinstance(v3_res, BaseException):
            v3_games.extend(unwrap_games_feed(v3_res))
        else:
            logger.warning("main-live-feed/v3/games1x2 fetch warning: %s", v3_res)

        # Check LiveFeed/GetChampsZip for any non-blacklisted championships missed during peak hours
        if not isinstance(champs_res, BaseException) and isinstance(champs_res, dict):
            raw_champs = champs_res.get("Value") or []
            covered_leagues: Set[int] = {
                int(g["LI"])
                for g in vzip_games
                if isinstance(g, dict) and g.get("LI") is not None
            }
            missing_champs: List[Dict[str, Any]] = []
            for ch in raw_champs:
                if not isinstance(ch, dict) or ch.get("LI") is None:
                    continue
                lid = int(ch["LI"])
                if lid in covered_leagues:
                    continue
                lname = str(ch.get("L") or ch.get("LE") or "").lower()
                if any(kw in lname for kw in BLACKLIST_KEYWORDS):
                    continue
                missing_champs.append(ch)

            if missing_champs:
                batches: List[List[int]] = []
                cur_ids: List[int] = []
                cur_gc = 0
                for ch in missing_champs:
                    gc = int(ch.get("GC") or 1)
                    if cur_ids and (cur_gc + gc > 45 or len(cur_ids) >= 15):
                        batches.append(sorted(set(cur_ids)))
                        cur_ids = []
                        cur_gc = 0
                    cur_ids.append(int(ch["LI"]))
                    cur_gc += gc
                if cur_ids:
                    batches.append(sorted(set(cur_ids)))

                sem = asyncio.Semaphore(4)

                async def _fetch_missing_batch(b_ids: List[int]) -> List[Dict[str, Any]]:
                    async with sem:
                        b_url = self.build_live_vzip_url(count=100, champ_ids=b_ids)
                        try:
                            payload = await self.fetch_json(b_url, max_retries=2)
                            return unwrap_games_feed(payload)
                        except Exception as exc:
                            logger.debug("Live VZip champ batch warning for %s: %s", b_ids, exc)
                            return []

                extra_lists = await asyncio.gather(
                    *(_fetch_missing_batch(b) for b in batches[:20])
                )
                for extra in extra_lists:
                    vzip_games.extend(extra)

        # Deduplicate by `const_id` (when present) and `live_game_id` (`id` / `I`),
        # prioritizing `v3/games1x2` entries first so explicit `constId` is always retained.
        by_live_id: Dict[int, Dict[str, Any]] = {}
        seen_const_ids: Set[int] = set()

        for g in v3_games:
            raw_gid = g.get("id") or g.get("I")
            if raw_gid is None:
                continue
            gid = int(raw_gid)
            raw_cid = g.get("constId") or g.get("mainConstId") or g.get("CI")
            if raw_cid is not None:
                cid = int(raw_cid)
                if cid in seen_const_ids:
                    continue
                seen_const_ids.add(cid)
            by_live_id[gid] = g

        for g in vzip_games:
            raw_gid = g.get("I") or g.get("id")
            if raw_gid is None:
                continue
            gid = int(raw_gid)
            raw_cid = g.get("CI") or g.get("constId") or g.get("mainConstId")
            if gid in by_live_id:
                # Enrich existing v3 item or skip duplicate live_game_id
                if raw_cid is not None:
                    seen_const_ids.add(int(raw_cid))
                continue
            if raw_cid is not None:
                cid = int(raw_cid)
                if cid in seen_const_ids:
                    continue
                seen_const_ids.add(cid)
            by_live_id[gid] = g

        return list(by_live_id.values())

    async def fetch_game_events(self, game_id: int, is_live: bool = False) -> Dict[str, Any]:
        """Fetch Tahap 2 `gameEvents` Detail JSON for a specific match."""
        return await self.fetch_json(self.build_game_events_url(game_id=game_id, is_live=is_live))
