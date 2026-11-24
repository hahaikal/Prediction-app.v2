"""Repository CRUD layer for Supabase PostgreSQL (with PostgREST HTTP & In-Memory fallback)."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple
from urllib.parse import urlencode

from src.config import AppConfig

logger = logging.getLogger(__name__)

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
        self.goal_events = [
            r for r in self.goal_events if int(r.get("const_id", -1)) not in id_set
        ]
        self.rule_evaluations = [
            r for r in self.rule_evaluations if int(r.get("const_id", -1)) not in id_set
        ]
        return deleted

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
        Delete matches by `const_id` in chunks. Relies on PostgreSQL `ON DELETE CASCADE`
        to automatically remove child rows in `odds_snapshots`, `goal_events`, and `rule_evaluations`.
        """
        unique_ids = sorted({int(cid) for cid in const_ids})
        if not unique_ids:
            return 0
        deleted_total = 0
        step = max(1, int(chunk_size))
        for i in range(0, len(unique_ids), step):
            chunk = unique_ids[i : i + step]
            if self.client is not None:
                resp = (
                    self.client.table("matches")
                    .delete()
                    .in_("const_id", chunk)
                    .execute()
                )
                deleted_total += len(resp.data) if resp.data else len(chunk)
            else:
                in_expr = f"in.({','.join(str(cid) for cid in chunk)})"
                data = self._postgrest_request(
                    method="DELETE",
                    table="matches",
                    query_params={"const_id": in_expr},
                    prefer="return=representation",
                )
                deleted_total += len(data) if isinstance(data, list) else len(chunk)
        return deleted_total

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
                    query = self.client.table("odds_snapshots").select("*").order("id", desc=False)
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
                    self._postgrest_paginated_get("odds_snapshots", params, page_size=step)
                )
        return results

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
