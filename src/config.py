"""Configuration loader for Football Odds Movement Tracker & Rule-Based Predictor."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

try:
    from dotenv import load_dotenv
except ImportError:  # Fallback parser when python-dotenv is not installed
    def load_dotenv(dotenv_path: Optional[os.PathLike[str] | str] = None) -> bool:
        path = Path(dotenv_path) if dotenv_path else Path(".env")
        if not path.is_file():
            return False
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip("'").strip('"')
            os.environ.setdefault(key, val)
        return True


def _parse_bool_env(raw_value: Optional[str], default: bool = True) -> bool:
    """Parse boolean environment variable safely with fallback to `default`."""
    if raw_value is None:
        return default
    cleaned = raw_value.strip().lower()
    if not cleaned:
        return default
    if cleaned in ("1", "true", "yes", "y", "on"):
        return True
    if cleaned in ("0", "false", "no", "n", "off"):
        return False
    logger.warning("Invalid boolean env value %r; falling back to %s", raw_value, default)
    return default


def _parse_optional_int_env(raw_value: Optional[str], var_name: str = "") -> Optional[int]:
    """Parse optional integer environment variable safely (returns `None` when blank/invalid)."""
    if raw_value is None:
        return None
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    try:
        return int(cleaned)
    except ValueError:
        logger.warning("Invalid integer for %s=%r; ignoring and using None.", var_name or "env", raw_value)
        return None


def _parse_bounded_timeout_env(raw_value: Optional[str], default: float = 8.0) -> float:
    """Parse Telegram HTTP timeout in seconds, strictly clamped to `[1.0, 8.0]`."""
    if raw_value is None or not raw_value.strip():
        return default
    try:
        val = float(raw_value.strip())
    except ValueError:
        return default
    if val <= 0.0:
        return default
    return min(8.0, max(1.0, val))


def _looks_like_host(token: str) -> bool:
    """Return True if `token` resembles an IPv4 address or hostname (contains '.' or is 'localhost')."""
    lower = token.strip().lower()
    return ("." in lower and " " not in lower) or lower == "localhost"


def parse_proxy_url(raw_value: Optional[str]) -> Optional[str]:
    """
    Normalize `PROXY_URL` from `.env` into a valid RFC-3986 proxy URL.

    Handles accidental duplicate `PROXY_URL=` prefixes and common 4-part provider
    formats missing `@` (e.g. `http://user:pass:ip:port` or `ip:port:user:pass`),
    converting them to `http://user:pass@ip:port` while preserving valid URLs.
    """
    if raw_value is None:
        return None
    cleaned = raw_value.strip().strip("'").strip('"').strip()
    if not cleaned:
        return None

    while cleaned.upper().startswith("PROXY_URL="):
        cleaned = cleaned.split("=", 1)[1].strip().strip("'").strip('"').strip()
    if not cleaned:
        return None

    if "://" in cleaned:
        scheme, rest = cleaned.split("://", 1)
        scheme = scheme.strip().lower()
    else:
        scheme, rest = "http", cleaned

    path_suffix = ""
    if "/" in rest and "@" not in rest.split("/", 1)[0]:
        authority, path_rest = rest.split("/", 1)
        path_suffix = f"/{path_rest}" if path_rest else ""
    else:
        authority = rest

    if "@" not in authority and "[" not in authority:
        parts = authority.split(":")
        if len(parts) == 4:
            p0, p1, p2, p3 = parts
            if p3.isdigit() and 1 <= int(p3) <= 65535 and _looks_like_host(p2):
                authority = f"{p0}:{p1}@{p2}:{p3}"
            elif p1.isdigit() and 1 <= int(p1) <= 65535 and _looks_like_host(p0):
                authority = f"{p2}:{p3}@{p0}:{p1}"
            elif p3.isdigit() and 1 <= int(p3) <= 65535:
                authority = f"{p0}:{p1}@{p2}:{p3}"

    return f"{scheme}://{authority}{path_suffix}"


def redact_proxy_url(proxy_url: Optional[str]) -> str:
    """Return proxy URL with credentials redacted (`scheme://***@host:port`) for safe logging."""
    if not proxy_url:
        return ""
    if "@" not in proxy_url or "://" not in proxy_url:
        return proxy_url
    scheme, rest = proxy_url.split("://", 1)
    _, host_part = rest.rsplit("@", 1)
    return f"{scheme}://***@{host_part}"


_LIVE_MODE_OPSI_B_AND_D_ALIASES: frozenset[str] = frozenset(
    {
        "OPSI_B_AND_D",
        "OPSI_B",
        "BOTH",
        "B_AND_D",
        "BD",
        "B+D",
        "ALL",
        "OPSI_B+D",
        "OPSI_B_D",
    }
)
_LIVE_MODE_OPSI_D_ONLY_ALIASES: frozenset[str] = frozenset(
    {
        "OPSI_D_ONLY",
        "OPSI_D",
        "D_ONLY",
        "D",
        "S06_ONLY",
        "LIVE_S06_ONLY",
        "LIVE_S06",
    }
)
_LIVE_MODE_DISABLED_ALIASES: frozenset[str] = frozenset(
    {"DISABLED", "OFF", "NONE", "FALSE", "0", "NO"}
)


def parse_telegram_live_mode(
    raw_value: Optional[str], default: str = "OPSI_B_AND_D"
) -> str:
    """
    Normalize `TELEGRAM_LIVE_MODE` (case-insensitive) to one of the 3 canonical values:
      - `"OPSI_B_AND_D"` (default): Live Opsi B + Opsi D (`LIVE_S06`, `LIVE_M03`, `LIVE_M02`)
      - `"OPSI_D_ONLY"`           : Live Opsi D only (`LIVE_S06` on `GOAL_1_INSTANT`)
      - `"DISABLED"`              : Disable live alert evaluation & Telegram dispatch
    """
    if raw_value is None:
        return default
    cleaned = raw_value.strip().upper()
    if not cleaned:
        return default
    if cleaned in _LIVE_MODE_OPSI_B_AND_D_ALIASES:
        return "OPSI_B_AND_D"
    if cleaned in _LIVE_MODE_OPSI_D_ONLY_ALIASES:
        return "OPSI_D_ONLY"
    if cleaned in _LIVE_MODE_DISABLED_ALIASES:
        return "DISABLED"
    logger.warning(
        "Invalid TELEGRAM_LIVE_MODE value %r; falling back safely to %s.",
        raw_value,
        default,
    )
    return default


@dataclass(frozen=True)
class AppConfig:
    """Centralized application configuration loaded from environment variables."""

    onexbet_domain: str = "https://1xbetjap.com"
    proxy_url: Optional[str] = None
    supabase_url: str = ""
    supabase_key: str = ""
    supabase_url_backup: str = ""
    supabase_key_backup: str = ""
    feed_count: int = 50
    country_id: int = 218
    group_id: int = 1195
    language: str = "en"
    max_balanced_odds_diff: float = 0.25
    max_balanced_margin_pct: float = 7.0
    live_poll_interval_sec: float = 22.0
    prematch_poll_interval_sec: float = 30.0
    live_feed_vzip_count: int = 500
    worker_concurrency: int = 8
    request_jitter_min_sec: float = 0.15
    request_jitter_max_sec: float = 0.45
    instant_goal_retry_sec: float = 6.0
    instant_goal_max_wait_sec: float = 180.0
    ft_settlement_delay_minutes: int = 130
    fuzzy_match_threshold: float = 75.0
    min_prematch_lead_minutes: int = 300
    min_events_count: int = 350
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    telegram_thread_id: Optional[int] = None
    telegram_alerts_enabled: bool = True
    telegram_timeout_sec: float = 8.0
    telegram_live_mode: str = "OPSI_B_AND_D"
    zeus_enabled: bool = True
    zeus_api_url: str = "https://queennew-prod.llkkbbzz22.com/api"
    zeus_token: str = ""
    zeus_price_style: str = "Indo"
    zeus_events_hash: str = "21a58973cc890d563921d09e95f3c778c13deb6c4b30720b21f1a668848ecec4"
    zeus_results_hash: str = "6c365ca0c96a8ad646bf584502ac39c7c27b7454ea4ddf7e91a0dca4bc25ee02"
    zeus_odds_hash: str = "a7b8c2d3084b3d374e3e9f869c7986a21f242d4d26cd566cc8b692f84e019731"
    zeus_timeout_sec: float = 12.0
    zeus_catalog_ttl_prematch_sec: float = 300.0
    zeus_catalog_ttl_live_sec: float = 45.0
    zeus_match_similarity_threshold: float = 75.0
    zeus_token_alert_cooldown_sec: float = 14400.0
    zeus_heartbeat_url: str = "https://sportsbook-auth.llkkbbzz22.com/api/Auth/heartbeat"
    zeus_heartbeat_origin: str = "https://sports-sbomaind-play.llkkbbzz22.com"
    zeus_heartbeat_cookie: str = ""
    zeus_heartbeat_auth_header: str = ""
    zeus_heartbeat_sid: str = ""
    zeus_heartbeat_interval_sec: float = 300.0
    zeus_token_refresh_url: str = "https://sportsbook-auth.llkkbbzz22.com/api/OddsApi/getOddsApiToken"
    zeus_token_refresh_interval_sec: float = 1200.0

    @property
    def is_telegram_ready(self) -> bool:
        """Return `True` only when alerts are enabled AND both bot token and chat ID are set."""
        return bool(
            self.telegram_alerts_enabled
            and self.telegram_bot_token.strip()
            and self.telegram_chat_id.strip()
        )

    @property
    def is_telegram_live_enabled(self) -> bool:
        """Return `True` when live alert evaluation is active (`telegram_live_mode != 'DISABLED'`)."""
        return parse_telegram_live_mode(self.telegram_live_mode) != "DISABLED"

    @property
    def is_zeus_ready(self) -> bool:
        """Return `True` when Zeus synchronized collection is enabled and has URL + token."""
        return bool(
            self.zeus_enabled
            and self.zeus_api_url.strip()
            and self.zeus_token.strip()
        )

    @property
    def is_zeus_heartbeat_ready(self) -> bool:
        """Return `True` when Zeus session keep-alive heartbeat has auth cookie or header."""
        return bool(
            self.is_zeus_ready
            and self.zeus_heartbeat_url.strip()
            and (self.zeus_heartbeat_cookie.strip() or self.zeus_heartbeat_auth_header.strip())
        )

    @property
    def is_zeus_token_refresh_ready(self) -> bool:
        """Return `True` when auto-refresh via `getOddsApiToken` has endpoint + auth credentials."""
        return bool(
            self.zeus_enabled
            and self.zeus_api_url.strip()
            and self.zeus_token_refresh_url.strip()
            and (self.zeus_heartbeat_auth_header.strip() or self.zeus_heartbeat_cookie.strip())
        )

    @classmethod
    def from_env(cls, env_file: Optional[str | Path] = None) -> "AppConfig":
        """Load configuration from `.env` file (with fallback to `.env.example`) and process environment."""
        project_root = Path(__file__).resolve().parent.parent
        if env_file is not None:
            resolved_env: Optional[Path] = Path(env_file)
        else:
            candidates = [
                Path(".env"),
                project_root / ".env",
                Path(".env.example"),
                project_root / ".env.example",
            ]
            resolved_env = next((p for p in candidates if p.is_file()), None)

        if resolved_env is not None:
            load_dotenv(resolved_env)
        domain = os.getenv("ONEXBET_DOMAIN", "https://1xbetjap.com").rstrip("/")
        proxy = parse_proxy_url(os.getenv("PROXY_URL"))
        raw_live_mode = (
            (os.getenv("TELEGRAM_LIVE_MODE") or "").strip()
            or (os.getenv("LIVE_TELEGRAM_ALERT_MODE") or "").strip()
        )
        return cls(
            onexbet_domain=domain,
            proxy_url=proxy,
            supabase_url=os.getenv("SUPABASE_URL", "").strip(),
            supabase_key=os.getenv("SUPABASE_KEY", "").strip(),
            supabase_url_backup=os.getenv("SUPABASE_URL_BACKUP", "").strip(),
            supabase_key_backup=os.getenv("SUPABASE_KEY_BACKUP", "").strip(),
            feed_count=int(os.getenv("FEED_COUNT", "50")),
            country_id=int(os.getenv("ONEXBET_COUNTRY_ID", "218")),
            group_id=int(os.getenv("ONEXBET_GROUP_ID", "1195")),
            language=os.getenv("ONEXBET_LNG", "en"),
            max_balanced_odds_diff=float(os.getenv("MAX_BALANCED_ODDS_DIFF", "0.25")),
            max_balanced_margin_pct=float(os.getenv("MAX_BALANCED_MARGIN_PCT", "7.0")),
            live_poll_interval_sec=float(os.getenv("LIVE_POLL_INTERVAL_SEC", "22.0")),
            prematch_poll_interval_sec=float(os.getenv("PREMATCH_POLL_INTERVAL_SEC", "30.0")),
            live_feed_vzip_count=int(os.getenv("LIVE_FEED_VZIP_COUNT", "500")),
            worker_concurrency=max(1, int(os.getenv("WORKER_CONCURRENCY", "8"))),
            request_jitter_min_sec=float(os.getenv("REQUEST_JITTER_MIN_SEC", "0.15")),
            request_jitter_max_sec=float(os.getenv("REQUEST_JITTER_MAX_SEC", "0.45")),
            instant_goal_retry_sec=float(os.getenv("INSTANT_GOAL_RETRY_SEC", "6.0")),
            instant_goal_max_wait_sec=float(os.getenv("INSTANT_GOAL_MAX_WAIT_SEC", "180.0")),
            ft_settlement_delay_minutes=int(os.getenv("FT_SETTLEMENT_DELAY_MINUTES", "130")),
            fuzzy_match_threshold=float(os.getenv("FUZZY_MATCH_THRESHOLD", "75.0")),
            min_prematch_lead_minutes=int(os.getenv("MIN_PREMATCH_LEAD_MINUTES", "300")),
            min_events_count=int(os.getenv("MIN_EVENTS_COUNT", "350")),
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
            telegram_thread_id=_parse_optional_int_env(
                os.getenv("TELEGRAM_THREAD_ID"), var_name="TELEGRAM_THREAD_ID"
            ),
            telegram_alerts_enabled=_parse_bool_env(
                os.getenv("TELEGRAM_ALERTS_ENABLED"), default=True
            ),
            telegram_timeout_sec=_parse_bounded_timeout_env(
                os.getenv("TELEGRAM_TIMEOUT_SEC"), default=8.0
            ),
            telegram_live_mode=parse_telegram_live_mode(
                raw_live_mode, default="OPSI_B_AND_D"
            ),
            zeus_enabled=_parse_bool_env(os.getenv("ZEUS_ENABLED"), default=True),
            zeus_api_url=(
                os.getenv("ZEUS_API_URL", "https://queennew-prod.llkkbbzz22.com/api")
                .strip()
                .rstrip("/")
                or "https://queennew-prod.llkkbbzz22.com/api"
            ),
            zeus_token=os.getenv("ZEUS_TOKEN", "").strip().strip("'").strip('"'),
            zeus_price_style=(
                "Euro"
                if (os.getenv("ZEUS_PRICE_STYLE", "Indo").strip().lower() == "euro")
                else "Indo"
            ),
            zeus_events_hash=(
                os.getenv(
                    "ZEUS_EVENTS_HASH",
                    "21a58973cc890d563921d09e95f3c778c13deb6c4b30720b21f1a668848ecec4",
                ).strip()
                or "21a58973cc890d563921d09e95f3c778c13deb6c4b30720b21f1a668848ecec4"
            ),
            zeus_results_hash=(
                os.getenv(
                    "ZEUS_RESULTS_HASH",
                    "6c365ca0c96a8ad646bf584502ac39c7c27b7454ea4ddf7e91a0dca4bc25ee02",
                ).strip()
                or "6c365ca0c96a8ad646bf584502ac39c7c27b7454ea4ddf7e91a0dca4bc25ee02"
            ),
            zeus_odds_hash=(
                os.getenv(
                    "ZEUS_ODDS_HASH",
                    "a7b8c2d3084b3d374e3e9f869c7986a21f242d4d26cd566cc8b692f84e019731",
                ).strip()
                or "a7b8c2d3084b3d374e3e9f869c7986a21f242d4d26cd566cc8b692f84e019731"
            ),
            zeus_timeout_sec=max(2.0, float(os.getenv("ZEUS_TIMEOUT_SEC", "12.0"))),
            zeus_catalog_ttl_prematch_sec=max(
                30.0, float(os.getenv("ZEUS_CATALOG_TTL_PREMATCH_SEC", "300.0"))
            ),
            zeus_catalog_ttl_live_sec=max(
                10.0, float(os.getenv("ZEUS_CATALOG_TTL_LIVE_SEC", "45.0"))
            ),
            zeus_match_similarity_threshold=float(
                os.getenv("ZEUS_MATCH_SIMILARITY_THRESHOLD", "75.0")
            ),
            zeus_token_alert_cooldown_sec=max(
                60.0, float(os.getenv("ZEUS_TOKEN_ALERT_COOLDOWN_SEC", "14400.0"))
            ),
            zeus_heartbeat_url=(
                os.getenv(
                    "ZEUS_HEARTBEAT_URL",
                    "https://sportsbook-auth.llkkbbzz22.com/api/Auth/heartbeat",
                ).strip()
                or "https://sportsbook-auth.llkkbbzz22.com/api/Auth/heartbeat"
            ),
            zeus_heartbeat_origin=(
                os.getenv(
                    "ZEUS_HEARTBEAT_ORIGIN",
                    "https://sports-sbomaind-play.llkkbbzz22.com",
                )
                .strip()
                .rstrip("/")
                or "https://sports-sbomaind-play.llkkbbzz22.com"
            ),
            zeus_heartbeat_cookie=os.getenv("ZEUS_HEARTBEAT_COOKIE", "").strip().strip("'").strip('"'),
            zeus_heartbeat_auth_header=os.getenv("ZEUS_HEARTBEAT_AUTH_HEADER", "").strip().strip("'").strip('"'),
            zeus_heartbeat_sid=os.getenv("ZEUS_HEARTBEAT_SID", "").strip().strip("'").strip('"'),
            zeus_heartbeat_interval_sec=max(
                30.0, float(os.getenv("ZEUS_HEARTBEAT_INTERVAL_SEC", "300.0"))
            ),
            zeus_token_refresh_url=(
                os.getenv(
                    "ZEUS_TOKEN_REFRESH_URL",
                    "https://sportsbook-auth.llkkbbzz22.com/api/OddsApi/getOddsApiToken",
                ).strip()
                or "https://sportsbook-auth.llkkbbzz22.com/api/OddsApi/getOddsApiToken"
            ),
            zeus_token_refresh_interval_sec=max(
                60.0, float(os.getenv("ZEUS_TOKEN_REFRESH_INTERVAL_SEC", "1200.0"))
            ),
        )
