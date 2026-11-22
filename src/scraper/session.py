"""Playwright 2-Stage Session & Network Interception client for 1xBet Mirror (with urllib CookieJar fallback)."""

from __future__ import annotations

import asyncio
import http.cookiejar
import json
import logging
import random
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from src.config import AppConfig
from src.scraper.parser import BLACKLIST_KEYWORDS, unwrap_games_feed

logger = logging.getLogger(__name__)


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
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": f"{self.config.onexbet_domain}/en/line/football",
            "X-Requested-With": "XMLHttpRequest",
        }
        self._lock = asyncio.Lock()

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
                body = resp.read().decode("utf-8", errors="replace")
                return resp.status, body
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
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
        """Close and recreate session (Playwright or urllib CookieJar) when HTTP 403/429 occurs."""
        logger.warning("Refreshing 1xBet session due to HTTP 403/429 or stale cookies...")
        await self.close()
        await asyncio.sleep(random.uniform(1.5, 3.5))
        await self.start()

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
        Fetch a JSON endpoint using the active Playwright or urllib session with random jitter
        and automatic session refresh on HTTP 403 / 429.
        """
        if self._context is None and self._urllib_opener is None:
            await self.start()

        for attempt in range(1, max_retries + 1):
            # Rate limiter with random jitter (0.4s - 1.2s)
            await asyncio.sleep(random.uniform(0.4, 1.2))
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
        """Fetch Tahap 1b Live Football Feed JSON."""
        return await self.fetch_json(self.build_live_feed_url(count=count))

    async def fetch_game_events(self, game_id: int, is_live: bool = False) -> Dict[str, Any]:
        """Fetch Tahap 2 `gameEvents` Detail JSON for a specific match."""
        return await self.fetch_json(self.build_game_events_url(game_id=game_id, is_live=is_live))
