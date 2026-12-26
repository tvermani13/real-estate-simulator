"""One-time audited personal/owner migration for Hearthline SQLite.

Reassigns a legacy local Hearthline user's private rows across all eight
user-owned tables to their platform `(workspace_id, owner_sub)` scope inside a
single `BEGIN IMMEDIATE` transaction, verifies `PRAGMA foreign_key_check` and
acquisition-run owner consistency, clears platform-incompatible email-alert and
scheduled-scan flags so migrated searches remain editable from the UI, and
optionally purges retired `sessions` and `users` rows once zero legacy rows and
zero other legacy users remain.

Dry-run by default (strictly read-only on disk — never creates or migrates the
database); pass `--apply` to commit (automatically writes a full pre-migration
SQLite `.backup()` of all tables first unless `--skip-backup` is passed).

Usage:
    python -m app.jobs.migrate_owner_to_platform \\
        --email owner@example.com \\
        --workspace-id ws_... \\
        --owner-sub usr_... \\
        [--apply] [--purge-legacy-auth]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.core.database import _owner_problems, database_path
from app.jobs.database_maintenance import verify_database, verify_integrity

WS_RE = re.compile(r"^ws_[A-Za-z0-9]{16,40}$")
USR_RE = re.compile(r"^usr_[A-Za-z0-9]{16,40}$")

PRIVATE_TABLES: tuple[str, ...] = (
    "financial_profiles",
    "saved_searches",
    "saved_simulations",
    "str_scenarios",
    "str_forecast_snapshots",
    "str_eligibility",
    "str_acquisition_searches",
    "str_acquisition_runs",
)

# Identical trigger definitions from app.core.database migration 5, recreated
# inside the same transaction after moving str_acquisition_searches + runs together.
_ACQUISITION_TRIGGERS_SQL: tuple[str, ...] = (
    """
    CREATE TRIGGER str_runs_same_scope_insert BEFORE INSERT ON str_acquisition_runs
    BEGIN
        SELECT RAISE(ABORT, 'run scope differs from its search') WHERE NOT EXISTS (
            SELECT 1 FROM str_acquisition_searches s
            WHERE s.id = NEW.search_id AND s.user_id IS NEW.user_id
                AND s.workspace_id IS NEW.workspace_id AND s.owner_sub IS NEW.owner_sub
        );
    END
    """,
    """
    CREATE TRIGGER str_runs_same_scope_update
    BEFORE UPDATE OF search_id, user_id, workspace_id, owner_sub ON str_acquisition_runs
    BEGIN
        SELECT RAISE(ABORT, 'run scope differs from its search') WHERE NOT EXISTS (
            SELECT 1 FROM str_acquisition_searches s
            WHERE s.id = NEW.search_id AND s.user_id IS NEW.user_id
                AND s.workspace_id IS NEW.workspace_id AND s.owner_sub IS NEW.owner_sub
        );
    END
    """,
    """
    CREATE TRIGGER str_search_scope_frozen
    BEFORE UPDATE OF user_id, workspace_id, owner_sub ON str_acquisition_searches
    WHEN EXISTS (SELECT 1 FROM str_acquisition_runs r WHERE r.search_id = OLD.id)
    BEGIN
        SELECT RAISE(ABORT, 'a search with runs cannot change owner');
    END
    """,
)


def create_full_pre_migration_backup(source_path: Path) -> Path:
    """Create a complete SQLite `.backup()` retaining all tables (including STR runs/snapshots)."""
    if not source_path.is_file():
        raise FileNotFoundError(f"Database file does not exist: {source_path}")
    output_dir = source_path.parent / "backups"
    output_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = output_dir / f"hearthline-pre-platform-migration-{ts}.db"

    with tempfile.NamedTemporaryFile(
        prefix=".hearthline-pre-migration-",
        suffix=".db",
        dir=output_dir,
        delete=False,
    ) as temporary:
        temporary_path = Path(temporary.name)

    try:
        with sqlite3.connect(source_path) as source, sqlite3.connect(temporary_path) as target:
            source.backup(target)
            target.commit()
            target.execute("PRAGMA journal_mode = DELETE")
        verify_database(temporary_path)
        verify_integrity(temporary_path)
        os.replace(temporary_path, destination)
    finally:
        temporary_path.unlink(missing_ok=True)
    return destination


def _assert_schema_v5(db: sqlite3.Connection) -> None:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if row is None:
        raise RuntimeError("Database is missing schema_migrations; run Hearthline migrations first")
    has_v5 = db.execute("SELECT 1 FROM schema_migrations WHERE version >= 5 LIMIT 1").fetchone()
    if has_v5 is None:
        raise RuntimeError("Database has not applied schema migration v5 (platform scope columns)")


def _check_active_leases(db: sqlite3.Connection, now_iso: str) -> None:
    active_saved = int(
        db.execute("SELECT count(*) FROM scan_leases WHERE expires_at > ?", (now_iso,)).fetchone()[0]
    )
    active_str = int(
        db.execute("SELECT count(*) FROM str_acquisition_leases WHERE expires_at > ?", (now_iso,)).fetchone()[0]
    )
    if active_saved or active_str:
        raise RuntimeError(
            f"Active scan leases exist (scan_leases={active_saved}, str_acquisition_leases={active_str}); "
            "stop scanners and retry once leases expire"
        )


def _check_target_collisions(
    db: sqlite3.Connection,
    *,
    legacy_user_id: str,
    workspace_id: str,
    owner_sub: str,
) -> None:
    existing_target = {
        table: int(
            db.execute(
                f"SELECT count(*) FROM {table} WHERE workspace_id = ? AND owner_sub = ?",
                (workspace_id, owner_sub),
            ).fetchone()[0]
        )
        for table in PRIVATE_TABLES
    }
    non_empty = {k: v for k, v in existing_target.items() if v > 0}
    if not non_empty:
        return

    conflicts: list[str] = []
    if existing_target["financial_profiles"] > 0:
        legacy_prof = int(
            db.execute("SELECT count(*) FROM financial_profiles WHERE user_id = ?", (legacy_user_id,)).fetchone()[0]
        )
        if legacy_prof > 0:
            conflicts.append("financial_profiles (both legacy and platform profiles exist)")

    snap_dups = int(
        db.execute(
            """
            SELECT count(*) FROM str_forecast_snapshots l
            JOIN str_forecast_snapshots p
              ON p.workspace_id = ? AND p.owner_sub = ? AND p.content_hash = l.content_hash
            WHERE l.user_id = ?
            """,
            (workspace_id, owner_sub, legacy_user_id),
        ).fetchone()[0]
    )
    if snap_dups > 0:
        conflicts.append(f"str_forecast_snapshots ({snap_dups} duplicate content_hash)")

    elig_dups = int(
        db.execute(
            """
            SELECT count(*) FROM str_eligibility l
            JOIN str_eligibility p
              ON p.workspace_id = ? AND p.owner_sub = ? AND p.property_key = l.property_key
            WHERE l.user_id = ?
            """,
            (workspace_id, owner_sub, legacy_user_id),
        ).fetchone()[0]
    )
    if elig_dups > 0:
        conflicts.append(f"str_eligibility ({elig_dups} duplicate property_key)")

    if conflicts:
        raise RuntimeError(f"Target platform scope has UNIQUE key collisions: {', '.join(conflicts)}")
    raise RuntimeError(
        f"Target platform scope ({workspace_id}, {owner_sub}) already contains rows {non_empty}; "
        "resolve or clear target scope rows before migrating legacy owner data"
    )


def migrate_owner(
    db_path: Path,
    *,
    workspace_id: str,
    owner_sub: str,
    email: str | None = None,
    user_id: str | None = None,
    apply: bool = False,
    purge_legacy_auth: bool = False,
) -> dict[str, Any]:
    if bool(email) == bool(user_id):
        raise ValueError("Provide exactly one of email or user_id")
    if not WS_RE.fullmatch(workspace_id):
        raise ValueError("workspace_id must match ^ws_[A-Za-z0-9]{16,40}$")
    if not USR_RE.fullmatch(owner_sub):
        raise ValueError("owner_sub must match ^usr_[A-Za-z0-9]{16,40}$")
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file does not exist: {db_path}")

    db = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 30000")
    if apply and purge_legacy_auth:
        # Must be set BEFORE DELETE so freed pages are zeroed immediately.
        db.execute("PRAGMA secure_delete = ON")

    committed = False
    try:
        db.execute("BEGIN IMMEDIATE")
        _assert_schema_v5(db)
        _check_active_leases(db, datetime.now(timezone.utc).isoformat())

        if user_id:
            users = db.execute("SELECT id, email, name FROM users WHERE id = ?", (user_id,)).fetchall()
        else:
            users = db.execute(
                "SELECT id, email, name FROM users WHERE email = ? COLLATE NOCASE",
                (email.strip(),),  # type: ignore[union-attr]
            ).fetchall()
        if len(users) != 1:
            raise RuntimeError(f"Expected exactly 1 legacy user, found {len(users)}")
        legacy_user_id = str(users[0]["id"])

        _check_target_collisions(
            db,
            legacy_user_id=legacy_user_id,
            workspace_id=workspace_id,
            owner_sub=owner_sub,
        )

        moved: dict[str, int] = {}
        cleared_flags: dict[str, int] = {}

        # Clear platform-incompatible alert flags when moving saved_searches so UI edits never hit 409.
        cleared_flags["saved_search_alerts_cleared"] = int(
            db.execute(
                "SELECT count(*) FROM saved_searches WHERE user_id = ? AND (notifications_enabled != 0 OR notification_email IS NOT NULL)",
                (legacy_user_id,),
            ).fetchone()[0]
        )
        moved["saved_searches"] = db.execute(
            """
            UPDATE saved_searches
               SET user_id = NULL,
                   workspace_id = ?,
                   owner_sub = ?,
                   notifications_enabled = 0,
                   notification_email = NULL
             WHERE user_id = ?
            """,
            (workspace_id, owner_sub, legacy_user_id),
        ).rowcount

        for table in (
            "financial_profiles",
            "saved_simulations",
            "str_scenarios",
            "str_forecast_snapshots",
            "str_eligibility",
        ):
            cur = db.execute(
                f"UPDATE {table} SET user_id = NULL, workspace_id = ?, owner_sub = ? WHERE user_id = ?",
                (workspace_id, owner_sub, legacy_user_id),
            )
            moved[table] = cur.rowcount

        # Move str_acquisition_searches and str_acquisition_runs atomically together,
        # clearing `enabled` so migrated searches stay editable under platform mode (no 409).
        cleared_flags["str_acquisition_schedules_cleared"] = int(
            db.execute(
                "SELECT count(*) FROM str_acquisition_searches WHERE user_id = ? AND enabled != 0",
                (legacy_user_id,),
            ).fetchone()[0]
        )
        db.execute("DROP TRIGGER IF EXISTS str_runs_same_scope_insert")
        db.execute("DROP TRIGGER IF EXISTS str_runs_same_scope_update")
        db.execute("DROP TRIGGER IF EXISTS str_search_scope_frozen")
        moved["str_acquisition_searches"] = db.execute(
            """
            UPDATE str_acquisition_searches
               SET user_id = NULL,
                   workspace_id = ?,
                   owner_sub = ?,
                   enabled = 0
             WHERE user_id = ?
            """,
            (workspace_id, owner_sub, legacy_user_id),
        ).rowcount
        moved["str_acquisition_runs"] = db.execute(
            "UPDATE str_acquisition_runs SET user_id = NULL, workspace_id = ?, owner_sub = ? WHERE user_id = ?",
            (workspace_id, owner_sub, legacy_user_id),
        ).rowcount
        for trigger_sql in _ACQUISITION_TRIGGERS_SQL:
            db.execute(trigger_sql)

        fk_errors = db.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise RuntimeError(f"Foreign key violations after migration: {len(fk_errors)}")
        owner_errors = _owner_problems(db)
        if owner_errors:
            raise RuntimeError(f"Acquisition run owner mismatch after migration: {owner_errors}")

        remaining_legacy = {
            table: int(db.execute(f"SELECT count(*) FROM {table} WHERE user_id IS NOT NULL").fetchone()[0])
            for table in PRIVATE_TABLES
        }
        total_remaining = sum(remaining_legacy.values())
        other_users = int(
            db.execute("SELECT count(*) FROM users WHERE id != ?", (legacy_user_id,)).fetchone()[0]
        )

        purged_auth: dict[str, int] | None = None
        if purge_legacy_auth:
            if total_remaining != 0:
                raise RuntimeError(
                    f"Refusing --purge-legacy-auth: {total_remaining} legacy row(s) still reference users ({remaining_legacy})"
                )
            if other_users != 0:
                raise RuntimeError(
                    f"Refusing --purge-legacy-auth: {other_users} other legacy user account(s) still exist in users"
                )
            deleted_sessions = db.execute("DELETE FROM sessions").rowcount
            deleted_users = db.execute("DELETE FROM users").rowcount
            purged_auth = {"sessions": deleted_sessions, "users": deleted_users}

        if apply:
            db.execute("COMMIT")
            committed = True
        else:
            db.execute("ROLLBACK")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise

    compaction: dict[str, Any] | None = None
    if committed and purge_legacy_auth:
        try:
            db.execute("VACUUM")
            ckpt = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            compaction = {
                "vacuum": "ok",
                "wal_checkpoint_busy": int(ckpt[0]) if ckpt is not None else 0,
            }
        except sqlite3.Error as exc:
            compaction = {"vacuum": "warning", "detail": str(exc)}
    db.close()

    return {
        "mode": "applied (committed)" if apply else "dry-run (rolled back)",
        "legacy_user_id": legacy_user_id,
        "workspace_id": workspace_id,
        "owner_sub": owner_sub,
        "rows_migrated": moved,
        "cleared_platform_incompatible_flags": cleared_flags,
        "remaining_legacy_rows": remaining_legacy,
        "remaining_other_legacy_users": other_users,
        "purged_auth": purged_auth,
        "compaction": compaction,
    }


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Migrate a legacy Hearthline owner account to platform scope")
    p.add_argument("--db", type=Path, help="Path to SQLite database (defaults to configured database_path)")
    ident = p.add_mutually_exclusive_group(required=True)
    ident.add_argument("--email", help="Legacy Hearthline user email")
    ident.add_argument("--user-id", help="Legacy Hearthline user id")
    p.add_argument("--workspace-id", required=True, help="Target platform workspace_id (ws_...)")
    p.add_argument("--owner-sub", required=True, help="Target platform owner_sub (usr_...)")
    p.add_argument("--apply", action="store_true", help="Commit changes (default is read-only dry-run)")
    p.add_argument(
        "--purge-legacy-auth",
        action="store_true",
        help="Delete retired sessions and users rows once zero legacy rows and users remain, then VACUUM + checkpoint WAL",
    )
    p.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip creating a full pre-migration SQLite backup (not recommended for production)",
    )
    return p


def main() -> int:
    args = _parser().parse_args()
    target = args.db or database_path()

    backup_path: str | None = None
    if args.apply and not args.skip_backup:
        backup_path = str(create_full_pre_migration_backup(target))

    summary = migrate_owner(
        target,
        workspace_id=args.workspace_id,
        owner_sub=args.owner_sub,
        email=args.email,
        user_id=args.user_id,
        apply=args.apply,
        purge_legacy_auth=args.purge_legacy_auth,
    )
    if args.apply:
        verify_database(target)
        verify_integrity(target)
    if backup_path:
        summary["safety_backup"] = backup_path
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
