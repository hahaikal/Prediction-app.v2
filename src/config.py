"""Configuration loader for Football Odds Movement Tracker & Rule-Based Predictor."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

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


@dataclass(frozen=True)
class AppConfig:
    """Centralized application configuration loaded from environment variables."""

    onexbet_domain: str = "https://1xlite-40806.pro"
    proxy_url: Optional[str] = None
    supabase_url: str = ""
    supabase_key: str = ""
    supabase_url_backup: str = ""
    supabase_key_backup: str = ""
    feed_count: int = 50
    country_id: int = 169
    group_id: int = 1254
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
    min_events_count: int = 200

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
        domain = os.getenv("ONEXBET_DOMAIN", "https://1xlite-40806.pro").rstrip("/")
        proxy = os.getenv("PROXY_URL", "").strip() or None
        return cls(
            onexbet_domain=domain,
            proxy_url=proxy,
            supabase_url=os.getenv("SUPABASE_URL", "").strip(),
            supabase_key=os.getenv("SUPABASE_KEY", "").strip(),
            supabase_url_backup=os.getenv("SUPABASE_URL_BACKUP", "").strip(),
            supabase_key_backup=os.getenv("SUPABASE_KEY_BACKUP", "").strip(),
            feed_count=int(os.getenv("FEED_COUNT", "50")),
            country_id=int(os.getenv("ONEXBET_COUNTRY_ID", "169")),
            group_id=int(os.getenv("ONEXBET_GROUP_ID", "1254")),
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
            min_events_count=int(os.getenv("MIN_EVENTS_COUNT", "200")),
        )
