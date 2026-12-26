"""One-time audited personal/owner migration for Hearthline SQLite.

Reassigns a legacy local Hearthline user's private rows across all eight
user-owned tables to their platform `(workspace_id, owner_sub)` scope inside a
single `BEGIN IMMEDIATE` transaction, verifies `PRAGMA foreign_key_check` and
acquisition-run owner consistency, and optionally purges retired `sessions` and
`users` rows once zero legacy rows remain.

Dry-run by default; pass `--apply` to commit.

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
import re
import sqlite3
from pathlib import Path
from typing import Any

from app.core.database import _owner_problems, database_path, init_database
from app.jobs.database_maintenance import create_backup, verify_database, verify_integrity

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
    if not email and not user_id:
        raise ValueError("Provide email or user_id")
    if not WS_RE.fullmatch(workspace_id):
        raise ValueError("workspace_id must match ^ws_[A-Za-z0-9]{16,40}$")
    if not USR_RE.fullmatch(owner_sub):
        raise ValueError("owner_sub must match ^usr_[A-Za-z0-9]{16,40}$")

    db = sqlite3.connect(db_path, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 30000")
    try:
        db.execute("BEGIN IMMEDIATE")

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

        moved: dict[str, int] = {}
        for table in (
            "financial_profiles",
            "saved_searches",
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

        # Move str_acquisition_searches and str_acquisition_runs atomically together.
        db.execute("DROP TRIGGER IF EXISTS str_runs_same_scope_insert")
        db.execute("DROP TRIGGER IF EXISTS str_runs_same_scope_update")
        db.execute("DROP TRIGGER IF EXISTS str_search_scope_frozen")
        try:
            moved["str_acquisition_searches"] = db.execute(
                "UPDATE str_acquisition_searches SET user_id = NULL, workspace_id = ?, owner_sub = ? WHERE user_id = ?",
                (workspace_id, owner_sub, legacy_user_id),
            ).rowcount
            moved["str_acquisition_runs"] = db.execute(
                "UPDATE str_acquisition_runs SET user_id = NULL, workspace_id = ?, owner_sub = ? WHERE user_id = ?",
                (workspace_id, owner_sub, legacy_user_id),
            ).rowcount
        finally:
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

        purged_auth: dict[str, int] | None = None
        if purge_legacy_auth:
            if total_remaining != 0:
                raise RuntimeError(
                    f"Refusing --purge-legacy-auth: {total_remaining} legacy row(s) still reference users ({remaining_legacy})"
                )
            deleted_sessions = db.execute("DELETE FROM sessions").rowcount
            deleted_users = db.execute("DELETE FROM users").rowcount
            purged_auth = {"sessions": deleted_sessions, "users": deleted_users}

        if apply:
            db.execute("COMMIT")
            if purge_legacy_auth:
                db.execute("PRAGMA secure_delete = ON")
                db.execute("VACUUM")
        else:
            db.execute("ROLLBACK")

        return {
            "mode": "applied (committed)" if apply else "dry-run (rolled back)",
            "legacy_user_id": legacy_user_id,
            "workspace_id": workspace_id,
            "owner_sub": owner_sub,
            "rows_migrated": moved,
            "remaining_legacy_rows": remaining_legacy,
            "purged_auth": purged_auth,
        }
    except Exception:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Migrate a legacy Hearthline owner account to platform scope")
    p.add_argument("--db", type=Path, help="Path to SQLite database (defaults to configured database_path)")
    p.add_argument("--email", help="Legacy Hearthline user email")
    p.add_argument("--user-id", help="Legacy Hearthline user id")
    p.add_argument("--workspace-id", required=True, help="Target platform workspace_id (ws_...)")
    p.add_argument("--owner-sub", required=True, help="Target platform owner_sub (usr_...)")
    p.add_argument("--apply", action="store_true", help="Commit changes (default is dry-run)")
    p.add_argument(
        "--purge-legacy-auth",
        action="store_true",
        help="Delete retired sessions and users rows once zero legacy rows remain, then VACUUM",
    )
    p.add_argument(
        "--skip-backup",
        action="store_true",
        help="Skip creating a pre-migration safety backup (not recommended for production)",
    )
    return p


def main() -> int:
    args = _parser().parse_args()
    init_database()
    target = args.db or database_path()

    backup_path: str | None = None
    if args.apply and not args.skip_backup and args.db is None:
        backup_path = str(create_backup(target.parent / "backups"))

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
