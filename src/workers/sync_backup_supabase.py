"""CLI utility to synchronize all 4 core tables from Primary Supabase to `SUPABASE_URL_BACKUP`.

Usage:
    python3 -m src.workers.sync_backup_supabase
    python3 -m src.workers.sync_backup_supabase --page-size 1000 --chunk-size 250
    python3 -m src.workers.sync_backup_supabase --dry-run
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.config import AppConfig
from src.db.repository import REQUIRED_TABLES, SupabaseRepository

logger = logging.getLogger(__name__)

# Ordered strictly parent-first (`matches` before child FK tables)
TABLE_SYNC_SPECS: Tuple[Tuple[str, str, str], ...] = (
    ("matches", "const_id", "const_id"),
    ("odds_snapshots", "id", "id"),
    ("goal_events", "id", "id"),
    ("rule_evaluations", "id", "id"),
)


def format_missing_tables_instructions(
    backup_url: str,
    status_map: Dict[str, Dict[str, Any]],
    schema_path: Optional[Path] = None,
) -> str:
    """Build clear actionable instructions when Backup Supabase tables are missing or ungranted."""
    resolved_schema = schema_path or (
        Path(__file__).resolve().parent.parent / "db" / "schema.sql"
    )
    lines: List[str] = [
        "=" * 78,
        "SUPABASE BACKUP BELUM SIAP (TABEL BELUM DIBUAT / BELUM ACCESSIBLE)",
        "=" * 78,
        f"Target Backup URL : {backup_url}",
        "Status Tabel      :",
    ]
    for tbl in REQUIRED_TABLES:
        info = status_map.get(tbl, {})
        if info.get("accessible"):
            state_str = "OK (exists & accessible)"
        elif info.get("exists"):
            state_str = "TERKUNCI (exists=True, accessible=False — butuh GRANT privileges)"
        else:
            state_str = "BELUM ADA (HTTP 404 — tabel belum dibuat)"
        lines.append(f"  - {tbl:<18}: {state_str}")

    lines.extend(
        [
            "",
            "Langkah Persiapan Wajib (Hanya 1 Kali):",
            "  1. Buka Dashboard Supabase project BACKUP Anda -> menu 'SQL Editor'.",
            f"  2. Buka file skema berikut dan salin seluruh isinya:\n     {resolved_schema}",
            "  3. Tempel ke SQL Editor Supabase Backup lalu klik 'Run'.",
            "  4. Jalankan kembali perintah sinkronisasi ini:",
            "     python3 -m src.workers.sync_backup_supabase",
            "=" * 78,
        ]
    )
    return "\n".join(lines)


def _sync_single_table(
    primary_repo: SupabaseRepository,
    backup_repo: SupabaseRepository,
    table: str,
    order_by: str,
    on_conflict: str,
    page_size: int = 1000,
    chunk_size: int = 250,
    dry_run: bool = False,
) -> int:
    """Stream all rows of `table` from Primary to Backup using chunked `return=minimal` upserts."""
    step = max(1, int(page_size))
    offset = 0
    total_rows = 0

    while True:
        page = primary_repo.fetch_table_page(
            table=table,
            order_by=order_by,
            offset=offset,
            limit=step,
            select=order_by if dry_run else "*",
        )
        if not page:
            break

        if not dry_run:
            try:
                backup_repo.upsert_table_batch(
                    table=table,
                    rows=page,
                    on_conflict=on_conflict,
                    chunk_size=chunk_size,
                )
            except RuntimeError as exc:
                # Handle edge case where dual-write already inserted a `goal_events` row
                # with a different `id` for the same `(const_id, goal_number)` unique pair.
                if table == "goal_events" and "23505" in str(exc):
                    stripped = [{k: v for k, v in r.items() if k != "id"} for r in page]
                    backup_repo.upsert_table_batch(
                        table=table,
                        rows=stripped,
                        on_conflict="const_id,goal_number",
                        chunk_size=chunk_size,
                    )
                else:
                    raise

        total_rows += len(page)
        logger.info(
            "[%s] %s %d rows (cumulative: %d)...",
            table,
            "Scanned (dry-run)" if dry_run else "Synced",
            len(page),
            total_rows,
        )

        if len(page) < step:
            break
        offset += step

    if total_rows == 0:
        logger.info("[%s] Table is empty on Primary (0 rows).", table)
    return total_rows


def sync_primary_to_backup(
    primary_repo: SupabaseRepository,
    backup_repo: SupabaseRepository,
    page_size: int = 1000,
    chunk_size: int = 250,
    dry_run: bool = False,
    tables: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """
    Verify Backup schema readiness via `check_tables_status()`, and once all 4 tables exist,
    copy `matches`, `odds_snapshots`, `goal_events`, and `rule_evaluations` in chunks
    (`Prefer: return=minimal` -> 0 byte Egress on Backup).
    """
    status_map = backup_repo.check_tables_status()
    all_ready = all(
        bool(status_map.get(tbl, {}).get("accessible")) for tbl in REQUIRED_TABLES
    )
    if not all_ready:
        instructions = format_missing_tables_instructions(
            backup_url=backup_repo.supabase_url,
            status_map=status_map,
        )
        return {
            "ready": False,
            "dry_run": dry_run,
            "tables_status": status_map,
            "synced_counts": {},
            "instructions": instructions,
        }

    selected_set = set(tables) if tables else set(REQUIRED_TABLES)
    synced_counts: Dict[str, int] = {}

    for table, order_by, on_conflict in TABLE_SYNC_SPECS:
        if table not in selected_set:
            continue
        try:
            count = _sync_single_table(
                primary_repo=primary_repo,
                backup_repo=backup_repo,
                table=table,
                order_by=order_by,
                on_conflict=on_conflict,
                page_size=page_size,
                chunk_size=chunk_size,
                dry_run=dry_run,
            )
            synced_counts[table] = count
        except RuntimeError as exc:
            msg = str(exc)
            if "row-level security" in msg or "42501" in msg:
                rls_guide = "\n".join(
                    [
                        "=" * 78,
                        "SUPABASE BACKUP MENOLAK WRITE (ROW-LEVEL SECURITY / KEY PERMISSION)",
                        "=" * 78,
                        f"Target Backup URL : {backup_repo.supabase_url}",
                        f"Detail Error      : {msg}",
                        "",
                        "Penyebab:",
                        "  Tabel di Supabase Backup sudah ada, namun Row-Level Security (RLS) aktif",
                        "  dan SUPABASE_KEY_BACKUP saat ini menggunakan Publishable/Anon Key ('sb_publishable_...').",
                        "",
                        "Pilih SALAH SATU solusi berikut:",
                        "  Opsi A (Direkomendasikan): Ganti SUPABASE_KEY_BACKUP di .env dengan",
                        "          Secret Key ('sb_secret_...') dari Dashboard Supabase Backup",
                        "          (Project Settings -> API Keys -> Secret keys).",
                        "  Opsi B: Jalankan SQL berikut di SQL Editor Supabase Backup:",
                        "          ALTER TABLE public.matches, public.odds_snapshots,",
                        "            public.goal_events, public.rule_evaluations",
                        "            DISABLE ROW LEVEL SECURITY;",
                        "",
                        "Setelah itu jalankan ulang: python3 -m src.workers.sync_backup_supabase",
                        "=" * 78,
                    ]
                )
                return {
                    "ready": False,
                    "dry_run": dry_run,
                    "tables_status": status_map,
                    "synced_counts": synced_counts,
                    "instructions": rls_guide,
                }
            raise

    return {
        "ready": True,
        "dry_run": dry_run,
        "tables_status": status_map,
        "synced_counts": synced_counts,
        "instructions": None,
    }


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Synchronize all 4 tables from Primary Supabase to SUPABASE_URL_BACKUP."
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=1000,
        help="Rows fetched per paginated GET from Primary (default: 1000).",
    )
    parser.add_argument(
        "--chunk-size",
        type=int,
        default=250,
        help="Rows upserted per POST batch to Backup with return=minimal (default: 250).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Verify Backup tables and count Primary rows without writing to Backup.",
    )
    parser.add_argument(
        "--tables",
        nargs="+",
        choices=list(REQUIRED_TABLES),
        default=None,
        help="Optional subset of tables to sync (default: all 4 tables in FK order).",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    config = AppConfig.from_env()
    if not config.supabase_url or not config.supabase_key:
        logger.error("SUPABASE_URL and SUPABASE_KEY must be configured in .env.")
        return 1
    if not config.supabase_url_backup or not config.supabase_key_backup:
        logger.error(
            "SUPABASE_URL_BACKUP and SUPABASE_KEY_BACKUP are empty in .env. "
            "Set both credentials before running sync_backup_supabase."
        )
        return 1
    if config.supabase_url.rstrip("/") == config.supabase_url_backup.rstrip("/"):
        logger.error("SUPABASE_URL_BACKUP must be a separate project from Primary SUPABASE_URL.")
        return 1

    primary_repo = SupabaseRepository(config.supabase_url, config.supabase_key, timeout=30.0)
    backup_repo = SupabaseRepository(
        config.supabase_url_backup, config.supabase_key_backup, timeout=30.0
    )

    result = sync_primary_to_backup(
        primary_repo=primary_repo,
        backup_repo=backup_repo,
        page_size=args.page_size,
        chunk_size=args.chunk_size,
        dry_run=args.dry_run,
        tables=args.tables,
    )

    if not result["ready"]:
        print(result["instructions"])
        return 2

    counts = result["synced_counts"]
    total = sum(counts.values())
    mode_label = "DRY-RUN SELESAI" if args.dry_run else "SINKRONISASI 100% SELESAI"
    print("=" * 78)
    print(f"{mode_label}: Primary -> Backup ({backup_repo.supabase_url})")
    for tbl, _, _ in TABLE_SYNC_SPECS:
        if tbl in counts:
            print(f"  - {tbl:<18}: {counts[tbl]:,} baris")
    print(f"  Total Baris       : {total:,} baris (Backup Egress: 0 KB via return=minimal)")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    sys.exit(main())
