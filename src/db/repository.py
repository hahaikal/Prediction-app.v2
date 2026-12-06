"""Repository CRUD layer for Supabase PostgreSQL (with PostgREST HTTP, RAM State Cache, & Backup Mirror)."""

from __future__ import annotations

import copy
import json
import logging
import queue
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple
from urllib.parse import urlencode

from src.config import AppConfig

logger = logging.getLogger(__name__)

REQUIRED_TABLES: Tuple[str, ...] = (
    "matches",
    "odds_snapshots",
    "goal_events",
    "rule_evaluations",
)

ZEUS_SNAPSHOTS_TABLE: str = "zeus_odds_snapshots"

ACTIVE_MATCH_STATUSES: Tuple[str, ...] = ("scheduled", "live", "awaiting_ft")
TERMINAL_MATCH_STATUSES: Tuple[str, ...] = ("finished", "cancelled")

DATASET_COMPLETENESS_FULL: str = "full_complete"
DATASET_COMPLETENESS_PREMATCH_ONLY: str = "prematch_only"
DATASET_COMPLETENESS_PARTIAL: str = "partial"

PREMATCH_ALLOWED_COMPLETENESS: Tuple[str, ...] = (
    DATASET_COMPLETENESS_FULL,
    DATASET_COMPLETENESS_PREMATCH_ONLY,
)
LIVE_ALLOWED_COMPLETENESS: Tuple[str, ...] = (DATASET_COMPLETENESS_FULL,)

_REQUIRED_PREMATCH_TAGS: frozenset[str] = frozenset(
    {"PRE_5H", "PRE_1H", "PRE_30M", "PRE_10M"}
)


def compute_dataset_completeness_metadata(
    completed_checkpoints: Iterable[str],
    has_any_live_snapshot: bool = False,
) -> Dict[str, Any]:
    """
    Determine canonical `dataset_completeness` metadata for `matches.tracking_state`:
      - `'full_complete'`: All 4 pre-match tags (`PRE_5H`, `PRE_1H`, `PRE_30M`, `PRE_10M`)
        AND terminal live completion (`LIVE_M50` or `GOAL_*`).
      - `'prematch_only'`: All 4 pre-match tags completed AND zero live snapshots recorded.
      - `'partial'`: Missing any pre-match tag OR live tracking started and cut off early.
    """
    completed_set = {str(tag) for tag in completed_checkpoints if tag}
    has_all_pre = _REQUIRED_PREMATCH_TAGS.issubset(completed_set)
    has_live_tag = has_any_live_snapshot or any(
        t.startswith("LIVE_") or t.startswith("GOAL_") for t in completed_set
    )
    has_live_terminal = ("LIVE_M50" in completed_set) or any(
        t.startswith("GOAL_") for t in completed_set
    )

    if has_all_pre and has_live_terminal:
        return {
            "dataset_completeness": DATASET_COMPLETENESS_FULL,
            "usable_for_models": ["prematch", "live"],
            "exclude_from_live_models": False,
        }
    if has_all_pre and not has_live_tag:
        return {
            "dataset_completeness": DATASET_COMPLETENESS_PREMATCH_ONLY,
            "usable_for_models": ["prematch"],
            "exclude_from_live_models": True,
        }
    return {
        "dataset_completeness": DATASET_COMPLETENESS_PARTIAL,
        "usable_for_models": [],
        "exclude_from_live_models": True,
    }


def filter_matches_by_completeness(
    matches: Iterable[Mapping[str, Any]],
    allowed_completeness: Optional[Sequence[str]] = None,
    include_unlabeled: bool = True,
) -> List[Dict[str, Any]]:
    """
    Filter match records by `tracking_state['dataset_completeness']`.

    - Pre-Match analysis passes `allowed_completeness=('full_complete', 'prematch_only')`.
    - Live analysis passes `allowed_completeness=('full_complete',)` with `include_unlabeled=False`
      (and automatically rejects any row with `exclude_from_live_models=True`).
    """
    if allowed_completeness is None:
        return [dict(m) for m in matches]

    allowed_set = {str(x) for x in allowed_completeness}
    live_strict_only = allowed_set == {DATASET_COMPLETENESS_FULL}

    filtered: List[Dict[str, Any]] = []
    for match in matches:
        t_state = match.get("tracking_state")
        state_map = t_state if isinstance(t_state, Mapping) else {}
        label = state_map.get("dataset_completeness")

        if live_strict_only and bool(state_map.get("exclude_from_live_models", False)):
            continue

        if label is None or str(label).strip() == "":
            if include_unlabeled:
                filtered.append(dict(match))
            continue

        if str(label) in allowed_set:
            filtered.append(dict(match))
    return filtered


def filter_matches_for_prematch_analysis(
    matches: Iterable[Mapping[str, Any]],
    include_unlabeled: bool = True,
) -> List[Dict[str, Any]]:
    """Return matches eligible for Pre-Match models (`full_complete` + `prematch_only`)."""
    return filter_matches_by_completeness(
        matches=matches,
        allowed_completeness=PREMATCH_ALLOWED_COMPLETENESS,
        include_unlabeled=include_unlabeled,
    )


def filter_matches_for_live_analysis(
    matches: Iterable[Mapping[str, Any]],
    include_unlabeled: bool = False,
) -> List[Dict[str, Any]]:
    """Return matches strictly eligible for Live models (`dataset_completeness == 'full_complete'`)."""
    return filter_matches_by_completeness(
        matches=matches,
        allowed_completeness=LIVE_ALLOWED_COMPLETENESS,
        include_unlabeled=include_unlabeled,
    )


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

    def list_finished_matches(
        self,
        score_source: Optional[str] = None,
        page_size: int = 1000,
        dataset_completeness: Optional[Sequence[str]] = None,
        include_unlabeled: bool = True,
    ) -> List[Dict[str, Any]]:
        ...

    def delete_matches_by_const_ids(
        self, const_ids: Sequence[int], chunk_size: int = 100
    ) -> int:
        ...

    def list_odds_snapshots(
        self,
        checkpoint_tags: Optional[List[str]] = None,
        const_ids: Optional[List[int]] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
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
        tracking_state: Optional[Dict[str, Any]] = None,
    ) -> None:
        ...

    def insert_rule_evaluation(self, evaluation: Dict[str, Any]) -> None:
        ...

    def insert_rule_evaluations(self, evaluations: Sequence[Dict[str, Any]]) -> int:
        ...

    def list_rule_evaluations(
        self,
        const_ids: Optional[Sequence[int]] = None,
        outcome: Optional[str] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        ...

    def update_rule_evaluation_outcome(
        self,
        evaluation_id: int,
        outcome: str,
        analysis_factors: Optional[Dict[str, Any]] = None,
    ) -> None:
        ...

    def save_zeus_odds_snapshot_rows(self, rows: List[Dict[str, Any]]) -> None:
        ...

    def list_zeus_odds_snapshots(
        self,
        checkpoint_tags: Optional[List[str]] = None,
        const_ids: Optional[List[int]] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        ...


class InMemoryRepository:
    """In-memory repository implementation for testing and dry-run execution."""

    def __init__(self) -> None:
        self.matches: Dict[int, Dict[str, Any]] = {}
        self.odds_snapshots: List[Dict[str, Any]] = []
        self.zeus_odds_snapshots: List[Dict[str, Any]] = []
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
        _ = chunk_size
        return [self.upsert_match(r) for r in match_records]

    def get_match(self, const_id: int) -> Optional[Dict[str, Any]]:
        return self.matches.get(int(const_id))

    def list_matches_by_status(self, statuses: List[str]) -> List[Dict[str, Any]]:
        status_set = set(statuses)
        return [m for m in self.matches.values() if m.get("status") in status_set]

    def list_finished_matches(
        self,
        score_source: Optional[str] = None,
        page_size: int = 1000,
        dataset_completeness: Optional[Sequence[str]] = None,
        include_unlabeled: bool = True,
    ) -> List[Dict[str, Any]]:
        _ = page_size
        rows = [m for m in self.matches.values() if m.get("status") == "finished"]
        if score_source is not None:
            rows = [m for m in rows if m.get("score_source") == score_source]
        if dataset_completeness is not None:
            rows = filter_matches_by_completeness(
                rows,
                allowed_completeness=dataset_completeness,
                include_unlabeled=include_unlabeled,
            )
        return rows

    def delete_matches_by_const_ids(
        self, const_ids: Sequence[int], chunk_size: int = 100
    ) -> int:
        _ = chunk_size
        id_set = {int(cid) for cid in const_ids}
        if not id_set:
            return 0
        deleted = 0
        for cid in id_set:
            if cid in self.matches:
                del self.matches[cid]
                deleted += 1
        self.odds_snapshots = [
            r for r in self.odds_snapshots if int(r.get("const_id", -1)) not in id_set
        ]
        self.zeus_odds_snapshots = [
            r for r in self.zeus_odds_snapshots if int(r.get("const_id", -1)) not in id_set
        ]
        self.goal_events = [
            r for r in self.goal_events if int(r.get("const_id", -1)) not in id_set
        ]
        self.rule_evaluations = [
            r for r in self.rule_evaluations if int(r.get("const_id", -1)) not in id_set
        ]
        return deleted

    def delete_matches(self, const_ids: Sequence[int], chunk_size: int = 100) -> int:
        """Alias for `delete_matches_by_const_ids`."""
        return self.delete_matches_by_const_ids(const_ids, chunk_size=chunk_size)

    def list_odds_snapshots(
        self,
        checkpoint_tags: Optional[List[str]] = None,
        const_ids: Optional[List[int]] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        _ = page_size
        tag_set = set(checkpoint_tags) if checkpoint_tags is not None else None
        id_set = {int(cid) for cid in const_ids} if const_ids is not None else None
        out: List[Dict[str, Any]] = []
        for row in self.odds_snapshots:
            if tag_set is not None and row.get("checkpoint_tag") not in tag_set:
                continue
            if id_set is not None and int(row.get("const_id", -1)) not in id_set:
                continue
            out.append(row)
        return out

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

    def save_zeus_odds_snapshot_rows(self, rows: List[Dict[str, Any]]) -> None:
        for row in rows:
            entry = copy.deepcopy(dict(row))
            entry.setdefault("id", len(self.zeus_odds_snapshots) + 1)
            entry.setdefault("captured_at", datetime.now(timezone.utc).isoformat())
            self.zeus_odds_snapshots.append(entry)

    def list_zeus_odds_snapshots(
        self,
        checkpoint_tags: Optional[List[str]] = None,
        const_ids: Optional[List[int]] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        _ = page_size
        tag_set = set(checkpoint_tags) if checkpoint_tags is not None else None
        id_set = {int(cid) for cid in const_ids} if const_ids is not None else None
        out: List[Dict[str, Any]] = []
        for row in self.zeus_odds_snapshots:
            if tag_set is not None and row.get("checkpoint_tag") not in tag_set:
                continue
            if id_set is not None and int(row.get("const_id", -1)) not in id_set:
                continue
            out.append(copy.deepcopy(row))
        return out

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
        tracking_state: Optional[Dict[str, Any]] = None,
    ) -> None:
        record = self.matches.get(int(const_id))
        if not record:
            return
        record["final_score_home"] = int(final_score_home)
        record["final_score_away"] = int(final_score_away)
        record["score_source"] = score_source
        record["status"] = "finished"
        if tracking_state is not None:
            record["tracking_state"] = tracking_state
        record["updated_at"] = datetime.now(timezone.utc).isoformat()

    def insert_rule_evaluation(self, evaluation: Dict[str, Any]) -> None:
        entry = copy.deepcopy(dict(evaluation))
        entry.setdefault("id", len(self.rule_evaluations) + 1)
        entry.setdefault("outcome", "pending")
        entry.setdefault("evaluated_at", datetime.now(timezone.utc).isoformat())
        self.rule_evaluations.append(entry)

    def insert_rule_evaluations(self, evaluations: Sequence[Dict[str, Any]]) -> int:
        if not evaluations:
            return 0
        for ev in evaluations:
            self.insert_rule_evaluation(dict(ev))
        return len(evaluations)

    def list_rule_evaluations(
        self,
        const_ids: Optional[Sequence[int]] = None,
        outcome: Optional[str] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        _ = page_size
        if const_ids is not None and len(const_ids) == 0:
            return []
        id_set = {int(cid) for cid in const_ids} if const_ids is not None else None
        out: List[Dict[str, Any]] = []
        for row in self.rule_evaluations:
            if id_set is not None and int(row.get("const_id", -1)) not in id_set:
                continue
            if outcome is not None and str(row.get("outcome") or "") != outcome:
                continue
            out.append(copy.deepcopy(row))
        return out

    def update_rule_evaluation_outcome(
        self,
        evaluation_id: int,
        outcome: str,
        analysis_factors: Optional[Dict[str, Any]] = None,
    ) -> None:
        target_id = int(evaluation_id)
        for row in self.rule_evaluations:
            if int(row.get("id", -1)) == target_id:
                row["outcome"] = str(outcome)
                if analysis_factors is not None:
                    row["analysis_factors"] = copy.deepcopy(analysis_factors)
                return


class SupabaseRepository:
    """
    Production Supabase repository.
    Uses `supabase-py` if installed; otherwise falls back automatically to direct
    Supabase PostgREST HTTP API calls via Python's standard `urllib.request`.

    All write operations (`upsert_match`, `upsert_matches_batch`, `update_match_state`,
    `save_odds_snapshot_rows`, `insert_goal_event`, `update_final_score`,
    `insert_rule_evaluation`, `delete_matches_by_const_ids`) enforce `Prefer: return=minimal`
    so Supabase replies with `HTTP 201/204` (`0 byte` response body, zero Egress).
    """

    def __init__(self, supabase_url: str, supabase_key: str, timeout: float = 20.0) -> None:
        self.supabase_url = supabase_url.rstrip("/")
        self.supabase_key = supabase_key.strip()
        self.timeout = timeout
        self.client: Any = None
        self._zeus_missing_table_until_mono: float = 0.0
        self._zeus_missing_warn_last_mono: float = 0.0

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
        prefer: str = "return=minimal",
        extra_headers: Optional[Dict[str, str]] = None,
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
        if extra_headers:
            headers.update(extra_headers)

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
            try:
                err_body = exc.read().decode("utf-8", errors="replace")
            finally:
                exc.close()
            raise RuntimeError(
                f"Supabase PostgREST HTTP {exc.code} on {method} /{table}: {err_body}"
            ) from exc

    def check_tables_status(self) -> Dict[str, Dict[str, Any]]:
        """
        Inspect all 4 required tables (`matches`, `odds_snapshots`, `goal_events`, `rule_evaluations`)
        via PostgREST to verify table existence and role privileges.
        """
        results: Dict[str, Dict[str, Any]] = {}
        for tbl in REQUIRED_TABLES:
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

    @staticmethod
    def _exec_minimal_client_op(builder_fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Invoke a `supabase-py` table method with `returning='minimal'` when supported."""
        try:
            return builder_fn(*args, returning="minimal", **kwargs)
        except TypeError:
            return builder_fn(*args, **kwargs)

    def upsert_match(self, match_record: Dict[str, Any]) -> Dict[str, Any]:
        local_copy = dict(match_record)
        if self.client is not None:
            self._exec_minimal_client_op(
                self.client.table("matches").upsert,
                match_record,
                on_conflict="const_id",
            ).execute()
            return local_copy

        self._postgrest_request(
            method="POST",
            table="matches",
            query_params={"on_conflict": "const_id"},
            payload=match_record,
            prefer="return=minimal,resolution=merge-duplicates",
        )
        return local_copy

    def upsert_matches_batch(
        self, match_records: List[Dict[str, Any]], chunk_size: int = 100
    ) -> List[Dict[str, Any]]:
        if not match_records:
            return []
        step = max(1, int(chunk_size))
        for i in range(0, len(match_records), step):
            chunk = match_records[i : i + step]
            if self.client is not None:
                self._exec_minimal_client_op(
                    self.client.table("matches").upsert,
                    chunk,
                    on_conflict="const_id",
                ).execute()
            else:
                self._postgrest_request(
                    method="POST",
                    table="matches",
                    query_params={"on_conflict": "const_id"},
                    payload=chunk,
                    prefer="return=minimal,resolution=merge-duplicates",
                )
        return [dict(r) for r in match_records]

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

    def _postgrest_paginated_get(
        self,
        table: str,
        query_params: Dict[str, str],
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        """Fetch all matching rows from a PostgREST endpoint using Range pagination."""
        all_rows: List[Dict[str, Any]] = []
        offset = 0
        step = max(1, int(page_size))
        while True:
            page = self._postgrest_request(
                method="GET",
                table=table,
                query_params=query_params,
                prefer="",
                extra_headers={
                    "Range-Unit": "items",
                    "Range": f"{offset}-{offset + step - 1}",
                },
            )
            if not isinstance(page, list) or not page:
                break
            all_rows.extend(page)
            if len(page) < step:
                break
            offset += step
        return all_rows

    def list_matches_by_status(self, statuses: List[str]) -> List[Dict[str, Any]]:
        if not statuses:
            return []
        if self.client is not None:
            all_rows: List[Dict[str, Any]] = []
            offset = 0
            step = 1000
            while True:
                resp = (
                    self.client.table("matches")
                    .select("*")
                    .in_("status", statuses)
                    .order("const_id", desc=False)
                    .range(offset, offset + step - 1)
                    .execute()
                )
                page = list(resp.data or [])
                if not page:
                    break
                all_rows.extend(page)
                if len(page) < step:
                    break
                offset += step
            return all_rows

        in_expr = f"in.({','.join(statuses)})"
        return self._postgrest_paginated_get(
            table="matches",
            query_params={"select": "*", "status": in_expr},
            page_size=1000,
        )

    def list_matches_lightweight_by_status(
        self,
        statuses: List[str],
        columns: str = "const_id,status",
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        """
        Fetch minimal projection (default `SELECT const_id,status`) for terminal matches
        (`finished`, `cancelled`) with Range pagination, avoiding JSONB `tracking_state` egress.
        """
        if not statuses:
            return []
        step = max(1, int(page_size))
        if self.client is not None:
            all_rows: List[Dict[str, Any]] = []
            offset = 0
            while True:
                resp = (
                    self.client.table("matches")
                    .select(columns)
                    .in_("status", statuses)
                    .order("const_id", desc=False)
                    .range(offset, offset + step - 1)
                    .execute()
                )
                page = list(resp.data or [])
                if not page:
                    break
                all_rows.extend(page)
                if len(page) < step:
                    break
                offset += step
            return all_rows

        in_expr = f"in.({','.join(statuses)})"
        return self._postgrest_paginated_get(
            table="matches",
            query_params={"select": columns, "status": in_expr, "order": "const_id.asc"},
            page_size=step,
        )

    def fetch_table_page(
        self,
        table: str,
        order_by: str,
        offset: int,
        limit: int = 1000,
        select: str = "*",
    ) -> List[Dict[str, Any]]:
        """Fetch a single ordered page from `table` (used by `sync_backup_supabase` CLI)."""
        step = max(1, int(limit))
        start = max(0, int(offset))
        if self.client is not None:
            resp = (
                self.client.table(table)
                .select(select)
                .order(order_by, desc=False)
                .range(start, start + step - 1)
                .execute()
            )
            return list(resp.data or [])

        data = self._postgrest_request(
            method="GET",
            table=table,
            query_params={"select": select, "order": f"{order_by}.asc"},
            prefer="",
            extra_headers={
                "Range-Unit": "items",
                "Range": f"{start}-{start + step - 1}",
            },
        )
        return list(data) if isinstance(data, list) else []

    def upsert_table_batch(
        self,
        table: str,
        rows: List[Dict[str, Any]],
        on_conflict: str,
        chunk_size: int = 250,
    ) -> int:
        """
        Chunked batch upsert to `table` with `Prefer: return=minimal,resolution=merge-duplicates`
        (`0 byte` response body / zero Egress on target Supabase).
        """
        if not rows:
            return 0
        step = max(1, int(chunk_size))
        total = 0
        for i in range(0, len(rows), step):
            chunk = rows[i : i + step]
            if self.client is not None:
                self._exec_minimal_client_op(
                    self.client.table(table).upsert,
                    chunk,
                    on_conflict=on_conflict,
                ).execute()
            else:
                self._postgrest_request(
                    method="POST",
                    table=table,
                    query_params={"on_conflict": on_conflict},
                    payload=chunk,
                    prefer="return=minimal,resolution=merge-duplicates",
                )
            total += len(chunk)
        return total

    def get_max_id(self, table: str, id_column: str = "id") -> int:
        """Fetch current maximum integer primary key for `table` (~15 bytes) or 0 if empty."""
        data = self._postgrest_request(
            method="GET",
            table=table,
            query_params={
                "select": id_column,
                "order": f"{id_column}.desc",
                "limit": "1",
            },
            prefer="",
        )
        if isinstance(data, list) and data and data[0].get(id_column) is not None:
            return int(data[0][id_column])
        return 0

    def list_finished_matches(
        self,
        score_source: Optional[str] = None,
        page_size: int = 1000,
        dataset_completeness: Optional[Sequence[str]] = None,
        include_unlabeled: bool = True,
    ) -> List[Dict[str, Any]]:
        """
        Fetch all `finished` matches with pagination, optionally filtered by `score_source`
        and `tracking_state['dataset_completeness']`.
        """
        step = max(1, int(page_size))
        all_rows: List[Dict[str, Any]]
        if self.client is not None:
            all_rows = []
            offset = 0
            while True:
                query = (
                    self.client.table("matches")
                    .select("*")
                    .eq("status", "finished")
                    .order("kickoff_ts", desc=False)
                )
                if score_source is not None:
                    query = query.eq("score_source", score_source)
                resp = query.range(offset, offset + step - 1).execute()
                page = list(resp.data or [])
                if not page:
                    break
                all_rows.extend(page)
                if len(page) < step:
                    break
                offset += step
        else:
            params: Dict[str, str] = {
                "select": "*",
                "status": "eq.finished",
                "order": "kickoff_ts.asc",
            }
            if score_source is not None:
                params["score_source"] = f"eq.{score_source}"
            all_rows = self._postgrest_paginated_get("matches", params, page_size=step)

        if dataset_completeness is not None:
            all_rows = filter_matches_by_completeness(
                all_rows,
                allowed_completeness=dataset_completeness,
                include_unlabeled=include_unlabeled,
            )
        return all_rows

    def delete_matches_by_const_ids(
        self, const_ids: Sequence[int], chunk_size: int = 100
    ) -> int:
        """
        Delete matches by `const_id` in chunks using `Prefer: return=minimal`.
        Relies on PostgreSQL `ON DELETE CASCADE` to automatically remove child rows.
        """
        unique_ids = sorted({int(cid) for cid in const_ids})
        if not unique_ids:
            return 0
        deleted_total = 0
        step = max(1, int(chunk_size))
        for i in range(0, len(unique_ids), step):
            chunk = unique_ids[i : i + step]
            if self.client is not None:
                self._exec_minimal_client_op(
                    self.client.table("matches").delete
                ).in_("const_id", chunk).execute()
                deleted_total += len(chunk)
            else:
                in_expr = f"in.({','.join(str(cid) for cid in chunk)})"
                self._postgrest_request(
                    method="DELETE",
                    table="matches",
                    query_params={"const_id": in_expr},
                    prefer="return=minimal",
                )
                deleted_total += len(chunk)
        return deleted_total

    def delete_matches(self, const_ids: Sequence[int], chunk_size: int = 100) -> int:
        """Alias for `delete_matches_by_const_ids`."""
        return self.delete_matches_by_const_ids(const_ids, chunk_size=chunk_size)

    @staticmethod
    def _is_missing_table_error(exc: Exception, table: str) -> bool:
        """Return True if PostgREST or Supabase-py reports missing relation / schema cache 404."""
        msg = str(exc)
        low = msg.lower()
        return (
            "http 404" in low
            or "pgrst205" in low
            or "42p01" in low
            or (table.lower() in low and ("does not exist" in low or "could not find the table" in low))
        )

    def _list_snapshot_table(
        self,
        table: str,
        checkpoint_tags: Optional[List[str]] = None,
        const_ids: Optional[List[int]] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        """Shared paginated reader for `odds_snapshots` and `zeus_odds_snapshots`."""
        step = max(1, int(page_size))
        if const_ids is not None and len(const_ids) == 0:
            return []

        id_chunks: List[Optional[List[int]]]
        if const_ids is not None:
            unique_ids = sorted({int(cid) for cid in const_ids})
            chunk_len = 150
            id_chunks = [
                unique_ids[i : i + chunk_len] for i in range(0, len(unique_ids), chunk_len)
            ]
        else:
            id_chunks = [None]

        results: List[Dict[str, Any]] = []
        for chunk in id_chunks:
            if self.client is not None:
                offset = 0
                while True:
                    query = self.client.table(table).select("*").order("id", desc=False)
                    if checkpoint_tags:
                        query = query.in_("checkpoint_tag", list(checkpoint_tags))
                    if chunk is not None:
                        query = query.in_("const_id", chunk)
                    resp = query.range(offset, offset + step - 1).execute()
                    page = list(resp.data or [])
                    if not page:
                        break
                    results.extend(page)
                    if len(page) < step:
                        break
                    offset += step
            else:
                params: Dict[str, str] = {"select": "*", "order": "id.asc"}
                if checkpoint_tags:
                    params["checkpoint_tag"] = f"in.({','.join(checkpoint_tags)})"
                if chunk is not None:
                    params["const_id"] = f"in.({','.join(str(cid) for cid in chunk)})"
                results.extend(
                    self._postgrest_paginated_get(table, params, page_size=step)
                )
        return results

    def list_odds_snapshots(
        self,
        checkpoint_tags: Optional[List[str]] = None,
        const_ids: Optional[List[int]] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        """
        Fetch `odds_snapshots` rows with pagination and optional filtering by
        `checkpoint_tags` and/or `const_ids` (chunked to keep query URLs compact).
        """
        return self._list_snapshot_table(
            "odds_snapshots",
            checkpoint_tags=checkpoint_tags,
            const_ids=const_ids,
            page_size=page_size,
        )

    def list_zeus_odds_snapshots(
        self,
        checkpoint_tags: Optional[List[str]] = None,
        const_ids: Optional[List[int]] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        """Fetch `zeus_odds_snapshots` rows safely (returns `[]` if table does not exist yet)."""
        try:
            return self._list_snapshot_table(
                ZEUS_SNAPSHOTS_TABLE,
                checkpoint_tags=checkpoint_tags,
                const_ids=const_ids,
                page_size=page_size,
            )
        except Exception as exc:
            if self._is_missing_table_error(exc, ZEUS_SNAPSHOTS_TABLE):
                return []
            raise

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
            self._exec_minimal_client_op(
                self.client.table("matches").update, payload
            ).eq("const_id", int(const_id)).execute()
            return

        self._postgrest_request(
            method="PATCH",
            table="matches",
            query_params={"const_id": f"eq.{int(const_id)}"},
            payload=payload,
            prefer="return=minimal",
        )

    def save_odds_snapshot_rows(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        if self.client is not None:
            self._exec_minimal_client_op(
                self.client.table("odds_snapshots").insert, rows
            ).execute()
            return

        self._postgrest_request(
            method="POST",
            table="odds_snapshots",
            payload=rows,
            prefer="return=minimal",
        )

    def save_zeus_odds_snapshot_rows(self, rows: List[Dict[str, Any]]) -> None:
        """
        Insert Zeus synchronized snapshot rows into `public.zeus_odds_snapshots` using
        `Prefer: return=minimal`. Gracefully pauses 60s when the table returns HTTP 404
        (not yet migrated via `src/db/schema_zeus.sql`) without disrupting 1xBet writes.
        """
        if not rows:
            return
        now_mono = time.monotonic()
        if now_mono < self._zeus_missing_table_until_mono:
            return

        try:
            if self.client is not None:
                self._exec_minimal_client_op(
                    self.client.table(ZEUS_SNAPSHOTS_TABLE).insert, rows
                ).execute()
                return

            self._postgrest_request(
                method="POST",
                table=ZEUS_SNAPSHOTS_TABLE,
                payload=rows,
                prefer="return=minimal",
            )
        except Exception as exc:
            if not self._is_missing_table_error(exc, ZEUS_SNAPSHOTS_TABLE):
                raise
            self._zeus_missing_table_until_mono = now_mono + 60.0
            if (
                self._zeus_missing_warn_last_mono == 0.0
                or now_mono - self._zeus_missing_warn_last_mono >= 1800.0
            ):
                self._zeus_missing_warn_last_mono = now_mono
                logger.warning(
                    "Supabase table 'public.%s' does not exist yet (HTTP 404). "
                    "Skipping Zeus DB writes safely (re-checking every 60s). "
                    "Run src/db/schema_zeus.sql in Supabase SQL Editor to activate persistence.",
                    ZEUS_SNAPSHOTS_TABLE,
                )

    def insert_goal_event(self, goal_event: Dict[str, Any]) -> None:
        if self.client is not None:
            self._exec_minimal_client_op(
                self.client.table("goal_events").upsert,
                goal_event,
                on_conflict="const_id,goal_number",
            ).execute()
            return

        self._postgrest_request(
            method="POST",
            table="goal_events",
            query_params={"on_conflict": "const_id,goal_number"},
            payload=goal_event,
            prefer="return=minimal,resolution=merge-duplicates",
        )

    def update_final_score(
        self,
        const_id: int,
        final_score_home: int,
        final_score_away: int,
        score_source: str,
        tracking_state: Optional[Dict[str, Any]] = None,
    ) -> None:
        payload: Dict[str, Any] = {
            "final_score_home": int(final_score_home),
            "final_score_away": int(final_score_away),
            "score_source": score_source,
            "status": "finished",
        }
        if tracking_state is not None:
            payload["tracking_state"] = tracking_state
        if self.client is not None:
            self._exec_minimal_client_op(
                self.client.table("matches").update, payload
            ).eq("const_id", int(const_id)).execute()
            return

        self._postgrest_request(
            method="PATCH",
            table="matches",
            query_params={"const_id": f"eq.{int(const_id)}"},
            payload=payload,
            prefer="return=minimal",
        )

    def insert_rule_evaluation(self, evaluation: Dict[str, Any]) -> None:
        """
        Plain INSERT into `public.rule_evaluations` with `Prefer: return=minimal`.
        NOTE: Never pass `on_conflict="const_id,rule_name"` because `idx_rule_evaluations_const_rule`
        is a non-unique index in `src/db/schema.sql` (PostgreSQL SQLSTATE `42P10`).
        """
        if self.client is not None:
            self._exec_minimal_client_op(
                self.client.table("rule_evaluations").insert, evaluation
            ).execute()
            return

        self._postgrest_request(
            method="POST",
            table="rule_evaluations",
            payload=evaluation,
            prefer="return=minimal",
        )

    def insert_rule_evaluations(self, evaluations: Sequence[Dict[str, Any]]) -> int:
        """
        Batch plain INSERT into `public.rule_evaluations` with `Prefer: return=minimal`
        (`0 byte` response body, zero `ON CONFLICT` to avoid PostgreSQL `42P10`).
        """
        rows = [dict(ev) for ev in evaluations]
        if not rows:
            return 0
        if self.client is not None:
            self._exec_minimal_client_op(
                self.client.table("rule_evaluations").insert, rows
            ).execute()
            return len(rows)

        self._postgrest_request(
            method="POST",
            table="rule_evaluations",
            payload=rows,
            prefer="return=minimal",
        )
        return len(rows)

    def list_rule_evaluations(
        self,
        const_ids: Optional[Sequence[int]] = None,
        outcome: Optional[str] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        """
        Fetch `public.rule_evaluations` rows with pagination, optionally filtered by
        `const_ids` (uses `idx_rule_evaluations_const_rule`) and/or `outcome`.
        """
        step = max(1, int(page_size))
        if const_ids is not None and len(const_ids) == 0:
            return []

        id_chunks: List[Optional[List[int]]]
        if const_ids is not None:
            unique_ids = sorted({int(cid) for cid in const_ids})
            chunk_len = 150
            id_chunks = [
                unique_ids[i : i + chunk_len] for i in range(0, len(unique_ids), chunk_len)
            ]
        else:
            id_chunks = [None]

        results: List[Dict[str, Any]] = []
        for chunk in id_chunks:
            if self.client is not None:
                offset = 0
                while True:
                    query = (
                        self.client.table("rule_evaluations")
                        .select("*")
                        .order("id", desc=False)
                    )
                    if chunk is not None:
                        query = query.in_("const_id", chunk)
                    if outcome is not None:
                        query = query.eq("outcome", outcome)
                    resp = query.range(offset, offset + step - 1).execute()
                    page = list(resp.data or [])
                    if not page:
                        break
                    results.extend(page)
                    if len(page) < step:
                        break
                    offset += step
            else:
                params: Dict[str, str] = {"select": "*", "order": "id.asc"}
                if chunk is not None:
                    params["const_id"] = f"in.({','.join(str(cid) for cid in chunk)})"
                if outcome is not None:
                    params["outcome"] = f"eq.{outcome}"
                results.extend(
                    self._postgrest_paginated_get("rule_evaluations", params, page_size=step)
                )
        return results

    def update_rule_evaluation_outcome(
        self,
        evaluation_id: int,
        outcome: str,
        analysis_factors: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Silently update `outcome` (and optional `analysis_factors` JSONB) on
        `public.rule_evaluations` by primary key `id` with `Prefer: return=minimal` (`0 byte` egress).
        """
        payload: Dict[str, Any] = {"outcome": str(outcome)}
        if analysis_factors is not None:
            payload["analysis_factors"] = analysis_factors

        if self.client is not None:
            self._exec_minimal_client_op(
                self.client.table("rule_evaluations").update, payload
            ).eq("id", int(evaluation_id)).execute()
            return

        self._postgrest_request(
            method="PATCH",
            table="rule_evaluations",
            query_params={"id": f"eq.{int(evaluation_id)}"},
            payload=payload,
            prefer="return=minimal",
        )


class AsyncSupabaseMirror:
    """
    Best-effort, non-blocking background write mirror to `SUPABASE_URL_BACKUP`.

    - Enqueues writes in O(1) memory (`queue.Queue`) so Primary operations never block.
    - Uses `Prefer: return=minimal` on Backup (`0 KB` Egress on Backup).
    - Automatically recovers if Backup's `BIGSERIAL` sequence lags behind explicit `id` rows
      imported via `sync_backup_supabase.py`.
    """

    def __init__(self, backup_repo: DatabaseRepository, max_queue_size: int = 10000) -> None:
        self.backup_repo = backup_repo
        self._queue: queue.Queue[Optional[Tuple[str, Tuple[Any, ...], Dict[str, Any]]]] = (
            queue.Queue(maxsize=max_queue_size)
        )
        self._closed = False
        self._seq_lock = threading.Lock()
        self._next_ids: Dict[str, int] = {}
        self._worker = threading.Thread(
            target=self._run_loop,
            name="supabase-backup-mirror",
            daemon=True,
        )
        self._worker.start()

    def enqueue(self, method_name: str, *args: Any, **kwargs: Any) -> None:
        """Schedule a write operation to be mirrored asynchronously on the Backup repository."""
        if self._closed:
            return
        cloned_args = copy.deepcopy(args)
        cloned_kwargs = copy.deepcopy(kwargs)
        try:
            self._queue.put_nowait((method_name, cloned_args, cloned_kwargs))
        except queue.Full:
            logger.warning(
                "Backup Supabase mirror queue is full; dropping best-effort op=%s", method_name
            )

    def _allocate_explicit_ids(
        self, table: str, rows: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Assign monotonic `id` values above Backup's `MAX(id)` when BIGSERIAL sequence lags."""
        with self._seq_lock:
            if table not in self._next_ids:
                max_id = 0
                if hasattr(self.backup_repo, "get_max_id"):
                    max_id = int(self.backup_repo.get_max_id(table, "id"))
                self._next_ids[table] = max_id + 1
            out: List[Dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                if "id" not in item or item["id"] is None:
                    item["id"] = self._next_ids[table]
                    self._next_ids[table] += 1
                out.append(item)
            return out

    def _execute_item(
        self, method_name: str, args: Tuple[Any, ...], kwargs: Dict[str, Any]
    ) -> None:
        try:
            if method_name == "save_odds_snapshot_rows" and "odds_snapshots" in self._next_ids:
                rows = self._allocate_explicit_ids("odds_snapshots", list(args[0]))
                if hasattr(self.backup_repo, "upsert_table_batch"):
                    self.backup_repo.upsert_table_batch("odds_snapshots", rows, on_conflict="id")
                    return
            if method_name == "insert_rule_evaluation" and "rule_evaluations" in self._next_ids:
                rows = self._allocate_explicit_ids("rule_evaluations", [dict(args[0])])
                if hasattr(self.backup_repo, "upsert_table_batch"):
                    self.backup_repo.upsert_table_batch("rule_evaluations", rows, on_conflict="id")
                    return
            if method_name == "insert_rule_evaluations" and "rule_evaluations" in self._next_ids:
                rows = self._allocate_explicit_ids(
                    "rule_evaluations", [dict(r) for r in list(args[0])]
                )
                if hasattr(self.backup_repo, "upsert_table_batch"):
                    self.backup_repo.upsert_table_batch("rule_evaluations", rows, on_conflict="id")
                    return

            target_fn = getattr(self.backup_repo, method_name)
            target_fn(*args, **kwargs)
        except Exception as exc:
            msg = str(exc)
            # Auto-recover from PostgreSQL BIGSERIAL sequence lag (`23505` on `*_pkey`) after bulk sync
            if "23505" in msg and "_pkey" in msg and hasattr(self.backup_repo, "upsert_table_batch"):
                try:
                    if method_name == "save_odds_snapshot_rows":
                        rows = self._allocate_explicit_ids("odds_snapshots", list(args[0]))
                        self.backup_repo.upsert_table_batch(
                            "odds_snapshots", rows, on_conflict="id"
                        )
                        return
                    if method_name == "insert_rule_evaluation":
                        rows = self._allocate_explicit_ids("rule_evaluations", [dict(args[0])])
                        self.backup_repo.upsert_table_batch(
                            "rule_evaluations", rows, on_conflict="id"
                        )
                        return
                    if method_name == "insert_rule_evaluations":
                        rows = self._allocate_explicit_ids(
                            "rule_evaluations", [dict(r) for r in list(args[0])]
                        )
                        self.backup_repo.upsert_table_batch(
                            "rule_evaluations", rows, on_conflict="id"
                        )
                        return
                    if method_name == "insert_goal_event":
                        rows = self._allocate_explicit_ids("goal_events", [dict(args[0])])
                        self.backup_repo.upsert_table_batch(
                            "goal_events", rows, on_conflict="const_id,goal_number"
                        )
                        return
                except Exception as retry_exc:
                    logger.warning(
                        "Backup Supabase mirror sequence-recovery failed on %s: %s",
                        method_name,
                        retry_exc,
                    )
                    return

            if (
                "row-level security" in msg
                or "permission denied" in msg
                or ("42501" in msg and "_pkey" not in msg)
            ):
                logger.warning(
                    "Backup Supabase rejected write due to RLS/privileges (%s). "
                    "Auto-pausing backup mirror until SUPABASE_KEY_BACKUP uses 'sb_secret_...' "
                    "or RLS is disabled on Backup.",
                    msg,
                )
                self._closed = True
                return

            logger.warning("Backup Supabase mirror best-effort error on %s: %s", method_name, exc)

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                method_name, args, kwargs = item
                self._execute_item(method_name, args, kwargs)
            finally:
                self._queue.task_done()

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait up to `timeout` seconds for pending mirror writes to finish."""
        deadline = time.monotonic() + max(0.0, timeout)
        while self._queue.unfinished_tasks > 0:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.01)
        return True

    def close(self, timeout: float = 5.0) -> None:
        """Flush pending mirror tasks and stop the background daemon thread cleanly."""
        if self._closed:
            return
        self._closed = True
        self.flush(timeout=timeout)
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        self._worker.join(timeout=max(0.1, timeout))


class CachedDatabaseRepository:
    """
    Thread-safe In-Memory State Cache (`threading.RLock`) wrapping a Primary `DatabaseRepository`
    (and optional non-blocking `AsyncSupabaseMirror` for `SUPABASE_URL_BACKUP`).

    Egress Optimization (>99.5% daily reduction):
      1. One-time lazy warmup on first access:
         - Full `SELECT *` ONLY for active matches (`scheduled`, `live`, `awaiting_ft`).
         - Lightweight `SELECT const_id,status` ONLY for terminal matches (`finished`, `cancelled`)
           so `PrematchScannerWorker` knows every historical `const_id` without downloading
           thousands of JSONB `tracking_state` objects.
      2. After warmup, 100% of `get_match(const_id)` and `list_matches_by_status(statuses)` calls
         across `_run_live_loop` (22s), `_run_prematch_loop` (30s), `PrematchScannerWorker` (5m),
         and `FTSettlementWorker` (5m) are served directly from local RAM (`0 byte` Supabase Egress).
      3. Every mutation (`upsert_match`, `upsert_matches_batch`, `update_match_state`,
         `update_final_score`, `delete_matches_by_const_ids` / `delete_matches`) writes to Primary
         with `Prefer: return=minimal` (`0 byte` response body), updates the RAM cache atomically
         under `RLock`, and optionally mirrors asynchronously to Backup.
    """

    def __init__(
        self,
        primary: DatabaseRepository,
        backup_mirror: Optional[AsyncSupabaseMirror] = None,
    ) -> None:
        self.primary = primary
        self.backup_mirror = backup_mirror
        self._lock = threading.RLock()
        self._warmed_up = False
        self._matches_cache: Dict[int, Dict[str, Any]] = {}

    @staticmethod
    def _clone_match_row(row: Mapping[str, Any]) -> Dict[str, Any]:
        """Return an isolated copy of a match dict so callers cannot mutate internal RAM state."""
        cloned = dict(row)
        ts = cloned.get("tracking_state")
        if isinstance(ts, dict):
            cloned["tracking_state"] = copy.deepcopy(ts)
        ws = cloned.get("weather_summary")
        if isinstance(ws, dict):
            cloned["weather_summary"] = copy.deepcopy(ws)
        return cloned

    def _ensure_warmed_up(self) -> None:
        """Perform one-time initial load of active matches (full) and terminal matches (lightweight)."""
        if self._warmed_up:
            return
        with self._lock:
            if self._warmed_up:
                return

            active_rows = self.primary.list_matches_by_status(list(ACTIVE_MATCH_STATUSES))
            if hasattr(self.primary, "list_matches_lightweight_by_status"):
                terminal_rows = self.primary.list_matches_lightweight_by_status(
                    list(TERMINAL_MATCH_STATUSES), columns="const_id,status"
                )
            else:
                raw_terminal = self.primary.list_matches_by_status(list(TERMINAL_MATCH_STATUSES))
                terminal_rows = [
                    {"const_id": int(r["const_id"]), "status": str(r.get("status", "finished"))}
                    for r in raw_terminal
                    if r.get("const_id") is not None
                ]

            cache: Dict[int, Dict[str, Any]] = {}
            for row in terminal_rows:
                if row.get("const_id") is None:
                    continue
                cid = int(row["const_id"])
                cache[cid] = {
                    "const_id": cid,
                    "status": str(row.get("status") or "finished"),
                }
            for row in active_rows:
                if row.get("const_id") is None:
                    continue
                cid = int(row["const_id"])
                cache[cid] = self._clone_match_row(row)

            self._matches_cache = cache
            self._warmed_up = True
            logger.info(
                "CachedDatabaseRepository warmup complete: %d active matches (full) + "
                "%d terminal matches (lightweight const_id,status) cached in RAM.",
                len(active_rows),
                len(terminal_rows),
            )

    def get_match(self, const_id: int) -> Optional[Dict[str, Any]]:
        self._ensure_warmed_up()
        with self._lock:
            row = self._matches_cache.get(int(const_id))
            return self._clone_match_row(row) if row is not None else None

    def list_matches_by_status(self, statuses: List[str]) -> List[Dict[str, Any]]:
        if not statuses:
            return []
        self._ensure_warmed_up()
        status_set = set(statuses)
        with self._lock:
            return [
                self._clone_match_row(row)
                for row in self._matches_cache.values()
                if row.get("status") in status_set
            ]

    def upsert_match(self, match_record: Dict[str, Any]) -> Dict[str, Any]:
        self._ensure_warmed_up()
        self.primary.upsert_match(match_record)

        cid = int(match_record["const_id"])
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            existing = self._matches_cache.get(cid, {})
            merged: Dict[str, Any] = {
                **existing,
                **self._clone_match_row(match_record),
                "updated_at": now_iso,
            }
            merged.setdefault("created_at", now_iso)
            merged.setdefault("status", "scheduled")
            merged.setdefault("tracking_state", {})
            self._matches_cache[cid] = merged
            result = self._clone_match_row(merged)

        if self.backup_mirror is not None:
            self.backup_mirror.enqueue("upsert_match", match_record)
        return result

    def upsert_matches_batch(
        self, match_records: List[Dict[str, Any]], chunk_size: int = 100
    ) -> List[Dict[str, Any]]:
        if not match_records:
            return []
        self._ensure_warmed_up()
        self.primary.upsert_matches_batch(match_records, chunk_size=chunk_size)

        now_iso = datetime.now(timezone.utc).isoformat()
        results: List[Dict[str, Any]] = []
        with self._lock:
            for rec in match_records:
                cid = int(rec["const_id"])
                existing = self._matches_cache.get(cid, {})
                merged: Dict[str, Any] = {
                    **existing,
                    **self._clone_match_row(rec),
                    "updated_at": now_iso,
                }
                merged.setdefault("created_at", now_iso)
                merged.setdefault("status", "scheduled")
                merged.setdefault("tracking_state", {})
                self._matches_cache[cid] = merged
                results.append(self._clone_match_row(merged))

        if self.backup_mirror is not None:
            self.backup_mirror.enqueue(
                "upsert_matches_batch", match_records, chunk_size=chunk_size
            )
        return results

    def update_match_state(
        self,
        const_id: int,
        status: str,
        tracking_state: Dict[str, Any],
        live_game_id: Optional[int] = None,
    ) -> None:
        self._ensure_warmed_up()
        self.primary.update_match_state(
            const_id=const_id,
            status=status,
            tracking_state=tracking_state,
            live_game_id=live_game_id,
        )

        cid = int(const_id)
        with self._lock:
            record = self._matches_cache.get(cid)
            if record is not None:
                record["status"] = status
                record["tracking_state"] = copy.deepcopy(tracking_state)
                if live_game_id is not None:
                    record["live_game_id"] = int(live_game_id)
                record["updated_at"] = datetime.now(timezone.utc).isoformat()

        if self.backup_mirror is not None:
            self.backup_mirror.enqueue(
                "update_match_state",
                const_id=const_id,
                status=status,
                tracking_state=tracking_state,
                live_game_id=live_game_id,
            )

    def update_final_score(
        self,
        const_id: int,
        final_score_home: int,
        final_score_away: int,
        score_source: str,
        tracking_state: Optional[Dict[str, Any]] = None,
    ) -> None:
        self._ensure_warmed_up()
        self.primary.update_final_score(
            const_id=const_id,
            final_score_home=final_score_home,
            final_score_away=final_score_away,
            score_source=score_source,
            tracking_state=tracking_state,
        )

        cid = int(const_id)
        with self._lock:
            record = self._matches_cache.get(cid)
            if record is not None:
                record["final_score_home"] = int(final_score_home)
                record["final_score_away"] = int(final_score_away)
                record["score_source"] = score_source
                record["status"] = "finished"
                if tracking_state is not None:
                    record["tracking_state"] = copy.deepcopy(tracking_state)
                record["updated_at"] = datetime.now(timezone.utc).isoformat()

        if self.backup_mirror is not None:
            self.backup_mirror.enqueue(
                "update_final_score",
                const_id=const_id,
                final_score_home=final_score_home,
                final_score_away=final_score_away,
                score_source=score_source,
                tracking_state=tracking_state,
            )

    def delete_matches_by_const_ids(
        self, const_ids: Sequence[int], chunk_size: int = 100
    ) -> int:
        if not const_ids:
            return 0
        self._ensure_warmed_up()
        deleted = self.primary.delete_matches_by_const_ids(const_ids, chunk_size=chunk_size)

        with self._lock:
            for cid in const_ids:
                self._matches_cache.pop(int(cid), None)

        if self.backup_mirror is not None:
            self.backup_mirror.enqueue(
                "delete_matches_by_const_ids", list(const_ids), chunk_size=chunk_size
            )
        return deleted

    def delete_matches(self, const_ids: Sequence[int], chunk_size: int = 100) -> int:
        """Alias for `delete_matches_by_const_ids`."""
        return self.delete_matches_by_const_ids(const_ids, chunk_size=chunk_size)

    def save_odds_snapshot_rows(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        self.primary.save_odds_snapshot_rows(rows)
        if self.backup_mirror is not None:
            self.backup_mirror.enqueue("save_odds_snapshot_rows", rows)

    def save_zeus_odds_snapshot_rows(self, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        self.primary.save_zeus_odds_snapshot_rows(rows)
        if self.backup_mirror is not None:
            self.backup_mirror.enqueue("save_zeus_odds_snapshot_rows", rows)

    def list_zeus_odds_snapshots(
        self,
        checkpoint_tags: Optional[List[str]] = None,
        const_ids: Optional[List[int]] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        """Delegate Zeus snapshot analytical queries directly to Primary."""
        return self.primary.list_zeus_odds_snapshots(
            checkpoint_tags=checkpoint_tags,
            const_ids=const_ids,
            page_size=page_size,
        )

    def insert_goal_event(self, goal_event: Dict[str, Any]) -> None:
        self.primary.insert_goal_event(goal_event)
        if self.backup_mirror is not None:
            self.backup_mirror.enqueue("insert_goal_event", goal_event)

    def insert_rule_evaluation(self, evaluation: Dict[str, Any]) -> None:
        self.primary.insert_rule_evaluation(evaluation)
        if self.backup_mirror is not None:
            self.backup_mirror.enqueue("insert_rule_evaluation", evaluation)

    def insert_rule_evaluations(self, evaluations: Sequence[Dict[str, Any]]) -> int:
        rows = [dict(ev) for ev in evaluations]
        if not rows:
            return 0
        inserted = self.primary.insert_rule_evaluations(rows)
        if self.backup_mirror is not None:
            self.backup_mirror.enqueue("insert_rule_evaluations", rows)
        return inserted

    def list_rule_evaluations(
        self,
        const_ids: Optional[Sequence[int]] = None,
        outcome: Optional[str] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        """Delegate `rule_evaluations` queries directly to Primary."""
        return self.primary.list_rule_evaluations(
            const_ids=const_ids,
            outcome=outcome,
            page_size=page_size,
        )

    def update_rule_evaluation_outcome(
        self,
        evaluation_id: int,
        outcome: str,
        analysis_factors: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.primary.update_rule_evaluation_outcome(
            evaluation_id=evaluation_id,
            outcome=outcome,
            analysis_factors=analysis_factors,
        )
        if self.backup_mirror is not None:
            self.backup_mirror.enqueue(
                "update_rule_evaluation_outcome",
                evaluation_id=evaluation_id,
                outcome=outcome,
                analysis_factors=analysis_factors,
            )

    def list_finished_matches(
        self,
        score_source: Optional[str] = None,
        page_size: int = 1000,
        dataset_completeness: Optional[Sequence[str]] = None,
        include_unlabeled: bool = True,
    ) -> List[Dict[str, Any]]:
        """Delegate analytical full-history finished match queries directly to Primary."""
        return self.primary.list_finished_matches(
            score_source=score_source,
            page_size=page_size,
            dataset_completeness=dataset_completeness,
            include_unlabeled=include_unlabeled,
        )

    def list_odds_snapshots(
        self,
        checkpoint_tags: Optional[List[str]] = None,
        const_ids: Optional[List[int]] = None,
        page_size: int = 1000,
    ) -> List[Dict[str, Any]]:
        """Delegate analytical snapshot queries directly to Primary."""
        return self.primary.list_odds_snapshots(
            checkpoint_tags=checkpoint_tags,
            const_ids=const_ids,
            page_size=page_size,
        )

    def flush_mirror(self, timeout: float = 5.0) -> bool:
        """Wait for any pending async backup mirror operations to finish."""
        if self.backup_mirror is None:
            return True
        return self.backup_mirror.flush(timeout=timeout)

    def close(self, timeout: float = 5.0) -> None:
        """Cleanly flush and stop any background mirror worker."""
        if self.backup_mirror is not None:
            self.backup_mirror.close(timeout=timeout)


# Backward-compatible alias
CachedSupabaseRepository = CachedDatabaseRepository


def _probe_and_build_backup_mirror(config: AppConfig) -> Optional[AsyncSupabaseMirror]:
    """
    Inspect `SUPABASE_URL_BACKUP` & `SUPABASE_KEY_BACKUP` at startup:
      - If unset (or identical to Primary): return `None` silently.
      - If all 4 core tables exist and `accessible == True`: activate `AsyncSupabaseMirror`.
      - If tables are not created/accessible yet (e.g. HTTP 404): log 1 concise info message
        and continue on Primary only without error.
    """
    backup_url = config.supabase_url_backup.rstrip("/")
    backup_key = config.supabase_key_backup.strip()
    if not backup_url or not backup_key:
        return None
    if backup_url == config.supabase_url.rstrip("/"):
        logger.info("SUPABASE_URL_BACKUP matches Primary SUPABASE_URL; skipping mirror.")
        return None

    try:
        backup_repo = SupabaseRepository(backup_url, backup_key, timeout=10.0)
        status_map = backup_repo.check_tables_status()
        all_ready = all(
            bool(status_map.get(tbl, {}).get("accessible")) for tbl in REQUIRED_TABLES
        )
        if all_ready:
            logger.info(
                "Supabase Backup (%s) verified (all 4 tables accessible); "
                "enabling non-blocking dual-write mirror (return=minimal, 0 KB Egress).",
                backup_url,
            )
            return AsyncSupabaseMirror(backup_repo)

        missing = [
            tbl for tbl in REQUIRED_TABLES if not status_map.get(tbl, {}).get("accessible")
        ]
        logger.info(
            "Supabase Backup (%s) configured, but tables %s are not ready yet; "
            "running on Primary only (run src/db/schema.sql on Backup SQL Editor first).",
            backup_url,
            missing,
        )
        return None
    except Exception as exc:
        logger.info(
            "Supabase Backup (%s) unreachable during startup check (%s); running on Primary only.",
            backup_url,
            exc,
        )
        return None


def build_repository(
    config: AppConfig,
    force_memory: bool = False,
    enable_cache: bool = False,
    enable_backup_mirror: bool = False,
) -> DatabaseRepository:
    """
    Factory that returns:
      - `InMemoryRepository` when `force_memory=True` or Primary Supabase credentials are empty.
      - `CachedDatabaseRepository` (wrapping `SupabaseRepository`, with `AsyncSupabaseMirror`
        disabled by default so backups run strictly on-demand via `sync_backup_supabase.py`)
        when `enable_cache=True` (daemon mode).
      - `SupabaseRepository` otherwise (CLI / batch analysis scripts).
    """
    if force_memory or not (config.supabase_url and config.supabase_key):
        return InMemoryRepository()

    primary = SupabaseRepository(config.supabase_url, config.supabase_key)
    mirror = _probe_and_build_backup_mirror(config) if enable_backup_mirror else None

    if enable_cache or mirror is not None:
        return CachedDatabaseRepository(primary=primary, backup_mirror=mirror)
    return primary
