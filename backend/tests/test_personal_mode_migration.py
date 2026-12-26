"""Personal-mode cutover tests for Hearthline:
1. Context-only mode (`legacy_login_enabled=False`) blocks legacy cookies and /api/auth/login
   while accepting verified X-Platform-Context requests.
2. `migrate_owner` atomically migrates all eight private tables (including str_acquisition_searches
   and str_acquisition_runs guarded by scope triggers) to `(workspace_id, owner_sub)`, verifies
   integrity, and purges retired `sessions` and `users` rows when zero legacy rows remain.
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
from app.jobs.migrate_owner_to_platform import PRIVATE_TABLES, migrate_owner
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
                "legacy_login_enabled",
            )
        }
        settings.database_path = str(self.db_path)
        settings.rate_limit_enabled = False
        settings.registration_enabled = True
        settings.platform_context = "on"
        settings.platform_origin = ORIGIN["origin"]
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
                   (id, user_id, name, criteria_json, notifications_enabled, created_at, updated_at)
                   VALUES (?, ?, ?, ?, 0, ?, ?)""",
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
                   VALUES (?, ?, ?, ?, 0, ?, ?)""",
                ("acq-1", uid, "STR Hunt", '{"market": "destin"}', now, now),
            )
            db.execute(
                """INSERT INTO str_acquisition_runs
                   (id, search_id, user_id, result_json, retention_until, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                ("run-1", "acq-1", uid, '{"matches": 3}', "2027-01-01T00:00:00+00:00", now),
            )
        return user

    def test_migrate_owner_dry_run_and_apply_with_purge(self) -> None:
        user = self._seed_legacy_owner()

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
        # Dry run must leave DB untouched
        with sqlite3.connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM financial_profiles WHERE user_id IS NOT NULL").fetchone()[0], 1)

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
        self.assertTrue(all(v == 0 for v in applied["remaining_legacy_rows"].values()))

        verify_database(self.db_path)
        verify_integrity(self.db_path)

        with sqlite3.connect(self.db_path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM users").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM listing_matches").fetchone()[0], 1)
            for table in PRIVATE_TABLES:
                row = db.execute(f"SELECT user_id, workspace_id, owner_sub FROM {table}").fetchone()
                self.assertEqual(row, (None, WS_A, SUB_1), table)

            # Triggers must still exist and block cross-scope acquisition run inserts.
            triggers = {
                r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")
            }
            self.assertTrue(
                {"str_runs_same_scope_insert", "str_runs_same_scope_update", "str_search_scope_frozen"} <= triggers
            )

    def test_legacy_login_disabled_blocks_cookies_and_login_while_allowing_platform(self) -> None:
        self._seed_legacy_owner()
        verifier = Verifier("hearthline", jwks=KEY.jwks(), now=lambda: NOW)

        with patch.object(platform, "_configured_verifier", return_value=verifier):
            client = TestClient(app)
            # First sign in legacy while enabled to obtain a valid legacy cookie
            login_ok = client.post(
                "/api/auth/login",
                json={"email": "owner@example.test", "password": "SuperSecret1234!"},
            )
            self.assertEqual(login_ok.status_code, 200)
            self.assertEqual(client.get("/api/auth/me").status_code, 200)

            # Flip to context-only mode
            settings.legacy_login_enabled = False
            # Existing legacy cookie is now rejected
            self.assertEqual(client.get("/api/auth/me").status_code, 401)
            # Legacy login/register/logout routes are refused
            self.assertEqual(
                client.post(
                    "/api/auth/login",
                    json={"email": "owner@example.test", "password": "SuperSecret1234!"},
                ).status_code,
                403,
            )
            # Platform context continues to authenticate cleanly
            me_platform = client.get("/api/auth/me", headers={"x-platform-context": context()})
            self.assertEqual(me_platform.status_code, 200)
            self.assertEqual(me_platform.json()["sign_in"], "platform")
            self.assertEqual(me_platform.json()["workspace_id"], WS_A)


if __name__ == "__main__":
    unittest.main()
