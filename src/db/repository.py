"""Repository CRUD layer for Supabase PostgreSQL (with PostgREST HTTP & In-Memory fallback)."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol
from urllib.parse import urlencode

from src.config import AppConfig

logger = logging.getLogger(__name__)


class DatabaseRepository(Protocol):
    """Protocol defining persistence operations for matches, snapshots, goals, and rules."""

    def upsert_match(self, match_record: Dict[str, Any]) -> Dict[str, Any]:
        ...

    def upsert_matches_batch(
        self, match_records: List[Dict[str, Any]], chunk_size: int = 100
    ) -> List[Dict[str, Any]]:
        ...

    def get_match(self, const_id: int) -> Optional[Dict[str, Any]]:
        ...

    def list_matches_by_status(self, statuses: List[str]) -> List[Dict[str, Any]]:
        ...

    def update_match_state(
        self,
        const_id: int,
        status: str,
        tracking_state: Dict[str, Any],
        live_game_id: Optional[int] = None,
    ) -> None:
        ...

    def save_odds_snapshot_rows(self, rows: List[Dict[str, Any]]) -> None:
        ...

    def insert_goal_event(self, goal_event: Dict[str, Any]) -> None:
        ...

    def update_final_score(
        self,
        const_id: int,
        final_score_home: int,
        final_score_away: int,
        score_source: str,
    ) -> None:
        ...

    def insert_rule_evaluation(self, evaluation: Dict[str, Any]) -> None:
        ...


class InMemoryRepository:
    """In-memory repository implementation for testing and dry-run execution."""

    def __init__(self) -> None:
        self.matches: Dict[int, Dict[str, Any]] = {}
        self.odds_snapshots: List[Dict[str, Any]] = []
        self.goal_events: List[Dict[str, Any]] = []
        self.rule_evaluations: List[Dict[str, Any]] = []

    def upsert_match(self, match_record: Dict[str, Any]) -> Dict[str, Any]:
        const_id = int(match_record["const_id"])
        now_iso = datetime.now(timezone.utc).isoformat()
        existing = self.matches.get(const_id, {})
        merged = {
            **existing,
            **match_record,
            "updated_at": now_iso,
        }
        merged.setdefault("created_at", now_iso)
        merged.setdefault("status", "scheduled")
        merged.setdefault("tracking_state", {})
        self.matches[const_id] = merged
        return merged

    def upsert_matches_batch(
        self, match_records: List[Dict[str, Any]], chunk_size: int = 100
    ) -> List[Dict[str, Any]]:
        return [self.upsert_match(r) for r in match_records]

    def get_match(self, const_id: int) -> Optional[Dict[str, Any]]:
        return self.matches.get(int(const_id))

    def list_matches_by_status(self, statuses: List[str]) -> List[Dict[str, Any]]:
        status_set = set(statuses)
        return [m for m in self.matches.values() if m.get("status") in status_set]

    def update_match_state(
        self,
        const_id: int,
        status: str,
        tracking_state: Dict[str, Any],
        live_game_id: Optional[int] = None,
    ) -> None:
        record = self.matches.get(int(const_id))
        if not record:
            return
        record["status"] = status
        record["tracking_state"] = tracking_state
        if live_game_id is not None:
            record["live_game_id"] = int(live_game_id)
        record["updated_at"] = datetime.now(timezone.utc).isoformat()

    def save_odds_snapshot_rows(self, rows: List[Dict[str, Any]]) -> None:
        for row in rows:
            entry = dict(row)
            entry.setdefault("id", len(self.odds_snapshots) + 1)
            entry.setdefault("captured_at", datetime.now(timezone.utc).isoformat())
            self.odds_snapshots.append(entry)

    def insert_goal_event(self, goal_event: Dict[str, Any]) -> None:
        entry = dict(goal_event)
        entry.setdefault("id", len(self.goal_events) + 1)
        entry.setdefault("detected_at", datetime.now(timezone.utc).isoformat())
        self.goal_events.append(entry)

    def update_final_score(
        self,
        const_id: int,
        final_score_home: int,
        final_score_away: int,
        score_source: str,
    ) -> None:
        record = self.matches.get(int(const_id))
        if not record:
            return
        record["final_score_home"] = int(final_score_home)
        record["final_score_away"] = int(final_score_away)
        record["score_source"] = score_source
        record["status"] = "finished"
        record["updated_at"] = datetime.now(timezone.utc).isoformat()

    def insert_rule_evaluation(self, evaluation: Dict[str, Any]) -> None:
        entry = dict(evaluation)
        entry.setdefault("id", len(self.rule_evaluations) + 1)
        entry.setdefault("evaluated_at", datetime.now(timezone.utc).isoformat())
        self.rule_evaluations.append(entry)


class SupabaseRepository:
    """
    Production Supabase repository.
    Uses `supabase-py` if installed; otherwise falls back automatically to direct
    Supabase PostgREST HTTP API calls via Python's standard `urllib.request`.
    """

    def __init__(self, supabase_url: str, supabase_key: str, timeout: float = 20.0) -> None:
        self.supabase_url = supabase_url.rstrip("/")
        self.supabase_key = supabase_key.strip()
        self.timeout = timeout
        self.client: Any = None

        try:
            from supabase import create_client  # type: ignore[import-not-found]

            self.client = create_client(self.supabase_url, self.supabase_key)
            logger.info("Initialized SupabaseRepository with supabase-py client.")
        except ImportError:
            logger.info(
                "Package 'supabase' not installed; using built-in urllib PostgREST HTTP client."
            )

    def _postgrest_request(
        self,
        method: str,
        table: str,
        query_params: Optional[Dict[str, str]] = None,
        payload: Optional[Any] = None,
        prefer: str = "return=representation",
    ) -> Any:
        """Execute a direct HTTP request against Supabase PostgREST `/rest/v1/{table}`."""
        url = f"{self.supabase_url}/rest/v1/{table}"
        if query_params:
            url = f"{url}?{urlencode(query_params)}"

        headers: Dict[str, str] = {
            "apikey": self.supabase_key,
            "Authorization": f"Bearer {self.supabase_key}",
            "Accept": "application/json",
        }
        if prefer:
            headers["Prefer"] = prefer

        data_bytes: Optional[bytes] = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data_bytes = json.dumps(payload).encode("utf-8")

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8").strip()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Supabase PostgREST HTTP {exc.code} on {method} /{table}: {err_body}"
            ) from exc

    def check_tables_status(self) -> Dict[str, Dict[str, Any]]:
        """
        Inspect all 4 required tables (`matches`, `odds_snapshots`, `goal_events`, `rule_evaluations`)
        via PostgREST to verify table existence and role privileges.
        """
        tables = ("matches", "odds_snapshots", "goal_events", "rule_evaluations")
        results: Dict[str, Dict[str, Any]] = {}
        for tbl in tables:
            try:
                rows = self._postgrest_request(
                    "GET", tbl, query_params={"select": "*", "limit": "1"}, prefer=""
                )
                results[tbl] = {
                    "exists": True,
                    "accessible": True,
                    "sample_count": len(rows) if isinstance(rows, list) else 0,
                    "error": None,
                }
            except RuntimeError as exc:
                msg = str(exc)
                # HTTP 403 code 42501 means table exists in PostgreSQL, but GRANT is missing for role
                exists = "42501" in msg or "permission denied for table" in msg
                results[tbl] = {
                    "exists": exists,
                    "accessible": False,
                    "sample_count": 0,
                    "error": msg,
                }
        return results

    def upsert_match(self, match_record: Dict[str, Any]) -> Dict[str, Any]:
        if self.client is not None:
            resp = (
                self.client.table("matches")
                .upsert(match_record, on_conflict="const_id")
                .execute()
            )
            return resp.data[0] if resp.data else match_record

        data = self._postgrest_request(
            method="POST",
            table="matches",
            query_params={"on_conflict": "const_id"},
            payload=match_record,
            prefer="return=representation,resolution=merge-duplicates",
        )
        return data[0] if isinstance(data, list) and data else match_record

    def upsert_matches_batch(
        self, match_records: List[Dict[str, Any]], chunk_size: int = 100
    ) -> List[Dict[str, Any]]:
        if not match_records:
            return []
        saved: List[Dict[str, Any]] = []
        for i in range(0, len(match_records), chunk_size):
            chunk = match_records[i : i + chunk_size]
            if self.client is not None:
                resp = (
                    self.client.table("matches")
                    .upsert(chunk, on_conflict="const_id")
                    .execute()
                )
                saved.extend(resp.data if resp.data else chunk)
            else:
                data = self._postgrest_request(
                    method="POST",
                    table="matches",
                    query_params={"on_conflict": "const_id"},
                    payload=chunk,
                    prefer="return=representation,resolution=merge-duplicates",
                )
                saved.extend(data if isinstance(data, list) and data else chunk)
        return saved

    def get_match(self, const_id: int) -> Optional[Dict[str, Any]]:
        if self.client is not None:
            resp = (
                self.client.table("matches")
                .select("*")
                .eq("const_id", int(const_id))
                .limit(1)
                .execute()
            )
            return resp.data[0] if resp.data else None

        data = self._postgrest_request(
            method="GET",
            table="matches",
            query_params={"select": "*", "const_id": f"eq.{int(const_id)}", "limit": "1"},
            prefer="",
        )
        return data[0] if isinstance(data, list) and data else None

    def list_matches_by_status(self, statuses: List[str]) -> List[Dict[str, Any]]:
        if not statuses:
            return []
        if self.client is not None:
            resp = (
                self.client.table("matches")
                .select("*")
                .in_("status", statuses)
                .execute()
            )
            return list(resp.data or [])

        in_expr = f"in.({','.join(statuses)})"
        data = self._postgrest_request(
            method="GET",
            table="matches",
            query_params={"select": "*", "status": in_expr},
            prefer="",
        )
        return list(data) if isinstance(data, list) else []

    def update_match_state(
        self,
        const_id: int,
        status: str,
        tracking_state: Dict[str, Any],
        live_game_id: Optional[int] = None,
    ) -> None:
        payload: Dict[str, Any] = {
            "status": status,
            "tracking_state": tracking_state,
        }
        if live_game_id is not None:
            payload["live_game_id"] = int(live_game_id)

        if self.client is not None:
            self.client.table("matches").update(payload).eq("const_id", int(const_id)).execute()
            return

        self._postgrest_request(
            method="PATCH",
            table="matches",
            query_params={"const_id": f"eq.{int(const_id)}"},
            payload=payload,
            prefer="return=representation",
        )

    def save_odds_snapshot_rows(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        if self.client is not None:
            self.client.table("odds_snapshots").insert(rows).execute()
            return

        self._postgrest_request(
            method="POST",
            table="odds_snapshots",
            payload=rows,
            prefer="return=representation",
        )

    def insert_goal_event(self, goal_event: Dict[str, Any]) -> None:
        if self.client is not None:
            self.client.table("goal_events").upsert(
                goal_event, on_conflict="const_id,goal_number"
            ).execute()
            return

        self._postgrest_request(
            method="POST",
            table="goal_events",
            query_params={"on_conflict": "const_id,goal_number"},
            payload=goal_event,
            prefer="return=representation,resolution=merge-duplicates",
        )

    def update_final_score(
        self,
        const_id: int,
        final_score_home: int,
        final_score_away: int,
        score_source: str,
    ) -> None:
        payload = {
            "final_score_home": int(final_score_home),
            "final_score_away": int(final_score_away),
            "score_source": score_source,
            "status": "finished",
        }
        if self.client is not None:
            self.client.table("matches").update(payload).eq("const_id", int(const_id)).execute()
            return

        self._postgrest_request(
            method="PATCH",
            table="matches",
            query_params={"const_id": f"eq.{int(const_id)}"},
            payload=payload,
            prefer="return=representation",
        )

    def insert_rule_evaluation(self, evaluation: Dict[str, Any]) -> None:
        if self.client is not None:
            self.client.table("rule_evaluations").insert(evaluation).execute()
            return

        self._postgrest_request(
            method="POST",
            table="rule_evaluations",
            payload=evaluation,
            prefer="return=representation",
        )


def build_repository(config: AppConfig, force_memory: bool = False) -> DatabaseRepository:
    """Factory that returns SupabaseRepository if credentials are set, else InMemoryRepository."""
    if not force_memory and config.supabase_url and config.supabase_key:
        return SupabaseRepository(config.supabase_url, config.supabase_key)
    return InMemoryRepository()
