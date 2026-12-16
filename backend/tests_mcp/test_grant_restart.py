"""Synthetic consent, exchange, refresh and disconnect across SQLite reopen."""

import secrets
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from app.core.scope import Scope
from app.mcp.authorization import ACCESS_TTL, GRANT_TTL, MARKET, Denied, QuotaExceeded, Registration, s256
from app.services.mcp_grants import StoredAuthority


REG = Registration("https://issuer.invalid", "https://example.invalid/mcp", "demo", "https://client.invalid/cb")
OWNER = Scope.platform("workspace-example", "owner-example")
OTHER = Scope.platform("workspace-example", "other-example")
STATUS = "hearthline_get_status"


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "synthetic.db"
        self.key = secrets.token_bytes(32)
        self.generation = 1
        self.now = 10000
        self.active = {OWNER, OTHER}
        self.client = {"client_id": REG.client_id, "resource": REG.resource}
        self.store().initialize()

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        try:
            with db:
                yield db
        finally:
            db.close()

    def store(self, reg=REG, key=None):
        return StoredAuthority(reg, self.active.__contains__, self.connect, key or self.key,
                               restore_generation=lambda: self.generation, clock=lambda: self.now, limit=2)

    def code(self, owner=OWNER):
        verifier = secrets.token_urlsafe(48)
        params = {**self.client, "redirect_uri": REG.redirect_uri, "response_type": "code",
                  "scope": MARKET, "state": "private-client-state", "code_challenge": s256(verifier),
                  "code_challenge_method": "S256"}
        nonce = self.store().begin(owner, params)
        self.assertNotIn(b"private-client-state", self.path.read_bytes())
        _, code = self.store().consent(owner, nonce, True)
        return {**self.client, "redirect_uri": REG.redirect_uri, "code": code,
                "code_verifier": verifier, "grant_type": "authorization_code"}

    def refresh(self, tokens):
        return self.store().exchange({**self.client, "grant_type": "refresh_token",
                                      "refresh_token": tokens["refresh_token"]})

    def test_restart_rotation_quota_and_disconnect(self):
        tokens = self.store().exchange(self.code())
        old = tokens["access_token"]
        self.assertEqual(self.store().authorize(old, STATUS), OWNER)
        new = self.refresh(tokens)
        with self.assertRaises(Denied):
            self.store().authorize(old)
        key = new["access_token"]
        self.assertEqual(self.store().authorize(key, STATUS), OWNER)
        with self.assertRaises(QuotaExceeded):
            self.store().authorize(key, STATUS)
        other = self.store().exchange(self.code(OTHER))["access_token"]
        _, nonce = self.store().review(OWNER)
        self.store().disconnect(OWNER, nonce)
        with self.assertRaises(Denied):
            self.store().authorize(key)
        with self.assertRaises(Denied):
            self.refresh(new)
        self.assertEqual(self.store().authorize(other, STATUS), OTHER)
        for text in (OWNER.owner_sub, OWNER.workspace_id, old, key, other, tokens["refresh_token"], nonce):
            self.assertNotIn(text.encode(), self.path.read_bytes())

    def test_parallel_rotation_revokes_replayed_family(self):
        tokens = self.store().exchange(self.code())

        def attempt(_):
            try:
                return self.refresh(tokens)
            except Denied:
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            success = list(filter(None, workers.map(attempt, range(2))))
        self.assertEqual(len(success), 1)
        with self.assertRaises(Denied):
            self.store().authorize(success[0]["access_token"])
        with self.assertRaises(Denied):
            self.refresh(success[0])

    def test_expiry_lost_membership_and_code_consumption(self):
        params = self.code()
        with self.assertRaises(Denied):
            self.store().exchange({**params, "code_verifier": "x" * 48})
        with self.assertRaises(Denied):
            self.store().exchange(params)
        tokens = self.store().exchange(self.code())
        self.now += ACCESS_TTL
        with self.assertRaises(Denied):
            self.store().authorize(tokens["access_token"])
        new = self.refresh(tokens)
        self.active.remove(OWNER)
        with self.assertRaises(Denied):
            self.store().authorize(new["access_token"])
        self.active.add(OWNER)
        with self.assertRaises(Denied):
            self.refresh(new)
        final = self.store().exchange(self.code())
        self.now += GRANT_TTL
        with self.assertRaises(Denied):
            self.refresh(final)

    def test_ambiguous_or_unavailable_membership_withdraws_old_and_pending_grants(self):
        def unavailable(_):
            raise RuntimeError("private details must not escape")

        for checker in (lambda _: "false", lambda _: None, unavailable):
            tokens = self.store().exchange(self.code())
            pending = self.code()
            check = self.store()
            check.active_owner = checker
            with self.assertRaises(Denied) as error:
                check.exchange(pending)
            self.assertEqual(str(error.exception), "")
            with self.assertRaises(Denied):
                self.store().authorize(tokens["access_token"])
            with self.assertRaises(Denied):
                self.refresh(tokens)

    def test_snapshot_restore_requires_fresh_consent_even_with_the_original_key(self):
        running = self.store()
        tokens = running.exchange(self.code())
        code = self.code(OTHER)
        snapshot = self.path.read_bytes()
        running.revoke_owner(OWNER)
        with self.assertRaises(Denied):
            running.authorize(tokens["access_token"])

        # Offline restore of a database that predates the disconnect.
        self.generation += 1
        self.path.write_bytes(snapshot)
        for reader in (running, self.store()):
            with self.assertRaises(Denied):
                reader.authorize(tokens["access_token"])
            with self.assertRaises(Denied):
                reader.exchange(code)
            with self.assertRaises(Denied):
                reader.review(OWNER)
        with self.assertRaises(Denied):
            self.refresh(tokens)
        self.assertEqual(self.path.read_bytes(), snapshot)

        # Use an empty grant store. Existing code and tokens cannot bootstrap it.
        self.path = self.path.with_name("fresh.db")
        self.store().initialize()
        with self.assertRaises(Denied):
            self.store().exchange(code)
        with self.assertRaises(Denied):
            self.refresh(tokens)
        new = self.store().exchange(self.code())
        self.assertEqual(self.store().authorize(new["access_token"]), OWNER)

    def test_restore_generation_must_be_current_and_available(self):
        token = self.store().exchange(self.code())["access_token"]
        snapshot = self.path.read_bytes()
        for value in (True, -1, 0, 2**63, None, "1", 1.0):
            self.generation = value
            with self.assertRaises(Denied):
                self.store().authorize(token)

        def unavailable():
            raise RuntimeError("private restore source")

        self.generation = 1
        reader = StoredAuthority(REG, self.active.__contains__, self.connect, self.key,
                                 restore_generation=unavailable, clock=lambda: self.now)
        with self.assertRaises(Denied) as error:
            reader.authorize(token)
        self.assertEqual(str(error.exception), "")

        def advance(_):
            self.generation += 1
            return True

        reader = self.store()
        reader.active_owner = advance
        with self.assertRaises(Denied):
            reader.authorize(token)
        with self.assertRaises(Denied):
            self.store().authorize(token)
        self.assertEqual(self.path.read_bytes(), snapshot)

    def test_key_registration_clock_and_corrupt_state_fail_closed(self):
        tokens = self.store().exchange(self.code())
        for resource in (self.store(key=secrets.token_bytes(32)),
                         self.store(replace(REG, resource="https://other.invalid/mcp"))):
            with self.assertRaises(Denied):
                resource.authorize(tokens["access_token"])
        self.now -= 1
        with self.assertRaises(Denied):
            self.store().authorize(tokens["access_token"])
        self.now += 1
        self.assertEqual(self.store().authorize(tokens["access_token"]), OWNER)
        with self.connect() as db:
            db.execute("UPDATE mcp_rehearsal SET state=randomblob(64)")
        with self.assertRaises(Denied):
            self.refresh(tokens)
        with self.assertRaises(sqlite3.OperationalError):
            self.store().initialize()
