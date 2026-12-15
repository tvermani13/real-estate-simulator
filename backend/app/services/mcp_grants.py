"""Backend-only, explicitly initialized OAuth store for synthetic acceptance.

Never mounted by the application or adapter. One small private client per store.
A fresh authority runs each transition under SQLite's writer lock so a denied
request can still durably consume a code or revoke a replayed refresh family.
"""

import json
import os
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import asdict

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field

from app.core.scope import Scope
from app.mcp.authorization import Authority, Denied, Grant, Registration, Request


class _State(BaseModel):
    model_config = ConfigDict(extra="forbid", ser_json_bytes="hex", val_json_bytes="hex", allow_inf_nan=False)
    recorded_at: float
    pending: dict[bytes, Request] = Field(default_factory=dict, max_length=256)
    codes: dict[bytes, Request] = Field(default_factory=dict, max_length=256)
    grants: list[Grant] = Field(default_factory=list, max_length=64)
    usage: list[tuple[Scope, list[float]]] = Field(default_factory=list, max_length=128)


class StoredAuthority:
    """Supply a dedicated 256-bit key and a factory for fresh backend transactions."""

    def __init__(self, registration: Registration, active_owner, connect, key: bytes, *,
                 clock=time.time, limit=30):
        if len(key) != 32 or not 1 <= limit <= 30:
            raise ValueError("Invalid grant storage configuration")
        self.registration = registration
        self.active_owner = active_owner
        self.connect = connect
        self.clock = clock
        self.limit = limit
        self._cipher = AESGCM(key)
        self._binding = json.dumps(["hearthline-oauth-v1", asdict(registration)], sort_keys=True).encode()

    def _seal(self, state: _State) -> bytes:
        nonce = os.urandom(12)
        return nonce + self._cipher.encrypt(nonce, state.model_dump_json().encode(), self._binding)

    def initialize(self):
        # Explicit, once only. A missing or corrupt row must never reset authorization.
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE mcp_rehearsal (id INTEGER PRIMARY KEY CHECK(id=1), state BLOB NOT NULL)")
            db.execute("INSERT INTO mcp_rehearsal VALUES(1, ?)", (self._seal(_State(recorded_at=self.clock())),))

    @contextmanager
    def _transaction(self):
        rejection = None
        try:
            with self.connect() as db:
                db.execute("PRAGMA busy_timeout=500")
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT state FROM mcp_rehearsal WHERE id=1").fetchone()
                if not row:
                    raise Denied
                blob = row[0]
                snapshot = _State.model_validate_json(
                    self._cipher.decrypt(blob[:12], blob[12:], self._binding)
                )
                now = self.clock()
                if now < snapshot.recorded_at:
                    raise Denied
                auth = Authority(self.registration, self.active_owner, clock=lambda: now, limit=self.limit)
                auth.pending, auth.codes = snapshot.pending, snapshot.codes
                auth.grants = {grant.owner: grant for grant in snapshot.grants}
                auth.usage = {owner: deque(times) for owner, times in snapshot.usage}
                auth._prune()
                try:
                    yield auth
                except Denied as error:
                    # Rollback here would resurrect a consumed code or withdrawn consent.
                    rejection = type(error)
                updated = _State(
                    recorded_at=now, pending=auth.pending, codes=auth.codes,
                    grants=list(auth.grants.values()),
                    usage=[(owner, list(times)) for owner, times in auth.usage.items()],
                )
                db.execute("UPDATE mcp_rehearsal SET state=? WHERE id=1", (self._seal(updated),))
        except Exception:
            # Storage, key and membership failures must not leak SQL, claims or callback data.
            raise Denied from None
        if rejection:
            raise rejection

    def begin(self, owner, params):
        with self._transaction() as auth:
            return auth.begin(owner, params)

    def consent(self, owner, nonce, approve):
        with self._transaction() as auth:
            return auth.consent(owner, nonce, approve)

    def exchange(self, params):
        with self._transaction() as auth:
            return auth.exchange(params)

    def authorize(self, token, operation=None, *, required=frozenset()):
        with self._transaction() as auth:
            return auth.authorize(token, operation, required=required)

    def review(self, owner):
        with self._transaction() as auth:
            return auth.review(owner)

    def disconnect(self, owner, nonce):
        with self._transaction() as auth:
            auth.disconnect(owner, nonce)

    def revoke_owner(self, owner):
        with self._transaction() as auth:
            auth.revoke_owner(owner)

    def revoke_token(self, token):
        with self._transaction() as auth:
            auth.revoke_token(token)
