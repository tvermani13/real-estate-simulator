"""Personal-mode cutover tests for Hearthline:
1. Context-only mode (`legacy_login_enabled=False`) blocks legacy cookies, current_user(),
   and /api/auth/login (403) while accepting verified X-Platform-Context requests (including
   contexts with `"karen"` in `ent`) and exposing `/api/auth/config`.
2. `migrate_owner` atomically migrates all eight private tables (including str_acquisition_searches
   and str_acquisition_runs guarded by scope triggers) to `(workspace_id, owner_sub)`, clears
   platform-incompatible email/scheduled flags, rejects target collisions / active leases /
   multi-user purges, creates a full backup retaining all tables, verifies integrity, and purges
   retired `sessions` and `users` rows with secure_delete + VACUUM + WAL checkpoint.
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from platform_context import Verifier

from app.core import platform
from app.core.auth import create_user
from app.core.config import settings
from app.core.database import connection, init_database
from app.jobs.database_maintenance import verify_database, verify_integrity
from app.jobs.migrate_owner_to_platform import (
    PRIVATE_TABLES,
    create_full_pre_migration_backup,
    migrate_owner,
)
from app.main import app
from tests.test_platform_context import KEY, NOW, ORIGIN, SUB_1, WS_A, context


class PersonalModeMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "hearthline.db"
        self.original = {
            k: getattr(settings, k)
            for k in (
                "database_path",
                "rate_limit_enabled",
                "registration_enabled",
                "platform_context",
                "platform_jwks_url",
                "platform_origin",
                "platform_portal_url",
                "legacy_login_enabled",
            )
        }
        settings.database_path = str(self.db_path)
        settings.rate_limit_enabled = False
        settings.registration_enabled = True
        settings.platform_context = "on"
        settings.platform_origin = ORIGIN["origin"]
        settings.platform_portal_url = "https://portal.example.ts.net"
        settings.legacy_login_enabled = True
        init_database()

    def tearDown(self) -> None:
        for k, v in self.original.items():
            setattr(settings, k, v)
        self.temp.cleanup()

    def _seed_legacy_owner(self) -> dict[str, str]:
        user = create_user("Owner", "owner@example.test", "SuperSecret1234!")
        uid = user["id"]
        now = "2026-12-26T10:00:00+00:00"
        with connection() as db:
            db.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at, created_at) VALUES (?, ?, ?, ?)",
                ("deadbeef" * 8, uid, "2027-01-01T00:00:00+00:00", now),
            )
            db.execute(
                "INSERT INTO financial_profiles (id, user_id, profile_json, updated_at) VALUES (?, ?, ?, ?)",
                (uid, uid, '{"annual_income": 250000}', now),
            )
            db.execute(
                """INSERT INTO saved_searches
                   (id, user_id, name, criteria_json, notifications_enabled, notification_email, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 1, 'owner@example.test', ?, ?)""",
                ("search-1", uid, "Austin Homes", '{"city": "Austin"}', now, now),
            )
            db.execute(
                """INSERT INTO listing_matches
                   (id, search_id, provider_listing_id, match_json, match_score, first_seen_at, last_seen_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                ("match-1", "search-1", "ext-1", '{"price": 500000}', 91.5, now, now),
            )
            db.execute(
                """INSERT INTO saved_simulations (id, user_id, name, inputs_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                ("sim-1", uid, "Base Plan", '{"home_price": 600000}', now, now),
            )
            db.execute(
                """INSERT INTO str_scenarios (id, user_id, name, deal_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                ("str-1", uid, "Beach Cabin", '{"purchase_price": 450000}', now, now),
            )
            db.execute(
                """INSERT INTO str_forecast_snapshots
                   (id, user_id, property_key, content_hash, forecast_json, as_of, imported_at, retention_until)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                ("snap-1", uid, "prop-1", "hash-1", '{"adr": 320}', now, now, "2027-01-01T00:00:00+00:00"),
            )
            db.execute(
                """INSERT INTO str_eligibility (user_id, property_key, evidence_json, updated_at)
                   VALUES (?, ?, ?, ?)""",
                (uid, "prop-1", '{"status": "allowed"}', now),
            )
            db.execute(
                """INSERT INTO str_acquisition_searches
                   (id, user_id, name, request_json, enabled, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 1, ?, ?)""",
                ("acq-1", uid, "STR Hunt", '{"market": "destin"}', now, now),
            )
            db.execute(
                """INSERT INTO str_acquisition_runs
                   (id, search_id, user_id, result_json, retention_until, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                ("run-1", "acq-1", uid, '{"matches": 3}', "2027-01-01T00:00:00+00:00", now),
            )
        return user

    def test_migrate_owner_dry_run_full_backup_and_apply_with_purge(self) -> None:
        user = self._seed_legacy_owner()

        # Full backup retains licensed tables (unlike regular scheduled backup)
        backup = create_full_pre_migration_backup(self.db_path)
        with sqlite3.connect(backup) as bdb:
            self.assertEqual(bdb.execute("SELECT count(*) FROM str_forecast_snapshots").fetchone()[0], 1)
            self.assertEqual(bdb.execute("SELECT count(*) FROM str_acquisition_runs").fetchone()[0], 1)

        dry = migrate_owner(
            self.db_path,
            workspace_id=WS_A,
            owner_sub=SUB_1,
            email=user["email"],
            apply=False,
            purge_legacy_auth=True,
        )
        self.assertEqual(dry["mode"], "dry-run (rolled back)")
        self.assertTrue(all(v == 1 for v in dry["rows_migrated"].values()))
        self.assertEqual(
            dry["cleared_platform_incompatible_flags"],
            {"saved_search_alerts_cleared": 1, "str_acquisition_schedules_cleared": 1},
        )
        with sqlite3.connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT notifications_enabled FROM saved_searches").fetchone()[0], 1)

        applied = migrate_owner(
            self.db_path,
            workspace_id=WS_A,
            owner_sub=SUB_1,
            email=user["email"],
            apply=True,
            purge_legacy_auth=True,
        )
        self.assertEqual(applied["mode"], "applied (committed)")
        self.assertEqual(applied["purged_auth"], {"sessions": 1, "users": 1})
        self.assertEqual(applied["compaction"]["vacuum"], "ok")
        self.assertTrue(all(v == 0 for v in applied["remaining_legacy_rows"].values()))

        verify_database(self.db_path)
        verify_integrity(self.db_path)

        with sqlite3.connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM listing_matches").fetchone()[0], 1)
            self.assertEqual(
                db.execute("SELECT notifications_enabled, notification_email FROM saved_searches").fetchone(),
                (0, None),
            )
            self.assertEqual(db.execute("SELECT enabled FROM str_acquisition_searches").fetchone()[0], 0)
            for table in PRIVATE_TABLES:
                row = db.execute(f"SELECT user_id, workspace_id, owner_sub FROM {table}").fetchone()
                self.assertEqual(row, (None, WS_A, SUB_1), table)

            triggers = {
                r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
            }
            self.assertTrue(
                {"str_runs_same_scope_insert", "str_runs_same_scope_update", "str_search_scope_frozen"} <= triggers
            )

    def test_migrate_owner_refuses_collisions_other_users_and_active_leases(self) -> None:
        user = self._seed_legacy_owner()

        # Active lease blocks migration
        with connection() as db:
            db.execute(
                "INSERT INTO scan_leases (search_id, lease_token, acquired_at, expires_at) VALUES (?, ?, ?, ?)",
                ("search-1", "tok", "2026-12-26T10:00:00+00:00", "2099-01-01T00:00:00+00:00"),
            )
        with self.assertRaisesRegex(RuntimeError, "Active scan leases"):
            migrate_owner(self.db_path, workspace_id=WS_A, owner_sub=SUB_1, email=user["email"])
        with connection() as db:
            db.execute("DELETE FROM scan_leases")

        # Existing platform profile collision blocks migration
        with connection() as db:
            db.execute(
                "INSERT INTO financial_profiles (id, workspace_id, owner_sub, profile_json, updated_at) VALUES (?, ?, ?, ?, ?)",
                ("plat-prof", WS_A, SUB_1, '{"annual_income": 100000}', "2026-12-26T10:00:00+00:00"),
            )
        with self.assertRaisesRegex(RuntimeError, "UNIQUE key collisions"):
            migrate_owner(self.db_path, workspace_id=WS_A, owner_sub=SUB_1, email=user["email"])
        with connection() as db:
            db.execute("DELETE FROM financial_profiles WHERE id = 'plat-prof'")

        # Second legacy user blocks --purge-legacy-auth even with 0 rows
        create_user("Other", "other@example.test", "OtherSecret1234!")
        with self.assertRaisesRegex(RuntimeError, "other legacy user"):
            migrate_owner(
                self.db_path,
                workspace_id=WS_A,
                owner_sub=SUB_1,
                email=user["email"],
                apply=True,
                purge_legacy_auth=True,
            )

    def test_legacy_login_disabled_blocks_cookies_and_allows_karen_entitlement(self) -> None:
        self._seed_legacy_owner()
        verifier = Verifier("hearthline", jwks=KEY.jwks(), now=lambda: NOW)

        with patch.object(platform, "_configured_verifier", return_value=verifier):
            client = TestClient(app)
            login_ok = client.post(
                "/api/auth/login",
                json={"email": "owner@example.test", "password": "SuperSecret1234!"},
            )
            self.assertEqual(login_ok.status_code, 200)
            self.assertEqual(client.get("/api/auth/me").status_code, 200)

            settings.legacy_login_enabled = False
            cfg = client.get("/api/auth/config")
            self.assertEqual(cfg.status_code, 200)
            self.assertEqual(
                cfg.json(),
                {
                    "legacy_login_enabled": False,
                    "platform_context": True,
                    "portal_url": "https://portal.example.ts.net",
                },
            )
            self.assertEqual(client.get("/api/auth/me").status_code, 401)
            login_blocked = client.post(
                "/api/auth/login",
                json={"email": "owner@example.test", "password": "SuperSecret1234!"},
            )
            self.assertEqual(login_blocked.status_code, 403)
            self.assertEqual(login_blocked.json()["detail"], "Legacy sign-in is disabled")

            # Verify personal-mode contexts carrying karen in ent are accepted by the re-vendored wheel.
            me_platform = client.get(
                "/api/auth/me",
                headers={"x-platform-context": context(ent=["karen", "kinscope", "hearthline"])},
            )
            self.assertEqual(me_platform.status_code, 200)
            self.assertEqual(me_platform.json()["sign_in"], "platform")
            self.assertEqual(me_platform.json()["workspace_id"], WS_A)


if __name__ == "__main__":
    unittest.main()
