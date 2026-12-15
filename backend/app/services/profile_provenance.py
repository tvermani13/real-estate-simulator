"""Persist trusted field origins inside the existing owner-scoped profile JSON."""

import math
import re
import sqlite3
from datetime import datetime
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError

from app.core.auth import isoformat, utc_now
from app.core.database import connection, json_dumps, json_loads
from app.core.scope import Scope
from app.engine.smart_vault import BALANCE_FIELD_MAP, CASHFLOW_FIELD_MAP, apply_snapshot_to_profile
from app.routes.product_models import FinancialProfile

FIELDS = frozenset(FinancialProfile.model_fields) - {"smart_vault_snapshot"}
PRIMARY_INPUTS = frozenset({
    "annual_gross_income", "monthly_take_home_income", "monthly_debt_payments",
    "monthly_living_expenses", "liquid_cash", "reserve_months", "risk_tolerance",
    "primary_down_payment_pct", "mortgage_rate", "mortgage_term_years",
    "property_tax_rate", "home_insurance_rate", "closing_cost_rate", "primary_hoa_monthly",
})
KEY = "_provenance_v1"


class Origin(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source: Literal["example", "missing", "manual", "synced", "override"]
    at: AwareDatetime | None = None
    upstream_as_of: AwareDatetime | None = None


@dataclass(frozen=True)
class ProfileRecord:
    profile: FinancialProfile
    origins: dict[str, Origin]
    saved: bool

    @property
    def unconfirmed(self) -> list[str]:
        return sorted(k for k in PRIMARY_INPUTS if self.origins[k].source in {"missing", "example"})

    @property
    def oldest_import(self) -> datetime | None:
        # A balance-only sync cannot refresh a previously imported income field.
        dates = [self.origins[k].upstream_as_of for k in PRIMARY_INPUTS if self.origins[k].source == "synced"]
        return min(dates) if dates and all(dates) else None

    def for_analysis(self) -> FinancialProfile | None:
        return self.profile if self.saved and not self.unconfirmed else None


def _snapshot_time(value: object, latest: datetime) -> datetime | None:
    """A source date must be unambiguous and no later than the import."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-5][0-9])",
        value,
    ):
        return None
    try:
        reported = datetime.fromisoformat(value)
    except ValueError:
        return None
    return reported if reported <= latest else None


def _read(db: sqlite3.Connection, scope: Scope) -> ProfileRecord:
    where, params = scope.match()
    row = db.execute(f"SELECT profile_json FROM financial_profiles WHERE {where}", params).fetchone()
    data = json_loads(row["profile_json"]) if row else {}
    raw = data.pop(KEY, {})
    origins = {k: Origin(source="missing") for k in FIELDS}
    # Pre-existing rows and supplied snapshot metadata alone cannot establish provenance.
    now = utc_now()
    if isinstance(raw, dict):
        for key in FIELDS.intersection(data, raw):
            try:
                origin = Origin.model_validate(raw[key])
            except ValidationError:
                continue
            if origin.at is None and origin.source != "example":
                continue
            if origin.at is not None and origin.at > now:
                continue
            if origin.upstream_as_of is not None and (
                origin.source != "synced" or origin.at is None or origin.upstream_as_of > origin.at
            ):
                origin = origin.model_copy(update={"upstream_as_of": None})
            origins[key] = origin
    profile = FinancialProfile.model_validate(data)
    # Older imports stored the unvalidated provider date in the profile summary.
    snap = profile.smart_vault_snapshot
    if snap:
        synced = _snapshot_time(snap.synced_at, now)
        if not synced or not _snapshot_time(snap.as_of, synced):
            snap.as_of = ""
    return ProfileRecord(profile, origins, row is not None)


def read_profile(scope: Scope) -> ProfileRecord:
    with connection() as db:
        return _read(db, scope)


def _write(db: sqlite3.Connection, scope: Scope, profile: FinancialProfile, origins: dict[str, Origin]) -> None:
    payload = profile.model_dump(mode="json")
    payload[KEY] = {k: v.model_dump(mode="json") for k, v in origins.items()}
    columns = ", ".join(scope.columns())
    marks = ", ".join("?" for _ in scope.columns())
    db.execute(
        f"""
        INSERT INTO financial_profiles (id, {columns}, profile_json, updated_at) VALUES (?, {marks}, ?, ?)
        ON CONFLICT({scope.conflict_target()}) DO UPDATE SET
            profile_json = excluded.profile_json, updated_at = excluded.updated_at
        """,
        (scope.user_id or str(uuid4()), *scope.values(), json_dumps(payload), isoformat(utc_now())),
    )


def save_examples(scope: Scope) -> None:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _read(db, scope).saved:
            _write(db, scope, FinancialProfile(), {k: Origin(source="example") for k in FIELDS})


def save_manual(scope: Scope, submitted: FinancialProfile, confirm: bool) -> FinancialProfile:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = _read(db, scope)
        origins = current.origins.copy()
        snap = current.profile.smart_vault_snapshot
        now = utc_now()
        # A partial PUT must not reset an omitted amount or silently promote a default.
        changes = submitted.model_dump(include=FIELDS & submitted.model_fields_set)
        for k, value in changes.items():
            old = origins[k].source
            if value != getattr(current.profile, k):
                source = "override" if old in {"synced", "override"} else "manual"
                origins[k] = Origin(source=source, at=now)
            elif confirm and old in {"missing", "example"}:
                origins[k] = Origin(source="manual", at=now)
        if snap:
            snap = snap.model_copy(update={
                "overridden_fields": sorted(k for k in FIELDS if origins[k].source == "override"),
            })
        profile = current.profile.model_copy(update={**changes, "smart_vault_snapshot": snap})
        _write(db, scope, profile, origins)
        return profile


def save_snapshot(scope: Scope, snapshot: dict, *, preserve_overrides: bool, apply_cashflow: bool):
    # Re-read after external I/O, then persist values and their origins atomically.
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        current = _read(db, scope)
        origins = current.origins.copy()
        mapped = {**BALANCE_FIELD_MAP, **(CASHFLOW_FIELD_MAP if apply_cashflow else {})}
        unknown = set(snapshot.get("unknownFields") or [])
        totals = {k: v for k, v in (snapshot.get("totals") or {}).items() if k not in unknown}
        for key in mapped:
            value = totals.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                      or not 0 <= value <= 10_000_000_000 or not math.isfinite(value)):
                raise ValueError("Invalid snapshot total")
        if snapshot.get("currency", "USD") != "USD":
            raise ValueError("Unsupported snapshot currency")
        now = utc_now()
        as_of = _snapshot_time(snapshot.get("asOf"), now)
        profile, updated, kept, missing = apply_snapshot_to_profile(
            current.profile, {**snapshot, "totals": totals, "asOf": snapshot["asOf"] if as_of else ""},
            preserve_overrides=preserve_overrides, apply_cashflow=apply_cashflow, synced_at=now.isoformat(),
        )
        profile = FinancialProfile.model_validate(profile.model_dump())
        for k in mapped.values():
            if k in updated:
                origins[k] = Origin(source="synced", at=now, upstream_as_of=as_of)
            elif origins[k].source == "synced":
                # A later incomplete snapshot cannot refresh a previously imported value.
                origins[k] = Origin(source="missing")
        if profile.smart_vault_snapshot:
            profile.smart_vault_snapshot.overridden_fields = sorted(
                k for k in FIELDS if origins[k].source == "override"
            )
        _write(db, scope, profile, origins)
        return profile, updated, kept, missing
