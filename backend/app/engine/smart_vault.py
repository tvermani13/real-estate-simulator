from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from app.routes.product_models import FinancialProfile, SmartVaultSnapshotProvenance

BALANCE_FIELD_MAP: dict[str, str] = {
    "liquidCash": "liquid_cash",
    "taxableInvestments": "taxable_investments",
    "retirementAssets": "retirement_assets",
    "otherAssets": "other_assets",
    "totalLiabilities": "total_liabilities",
}

CASHFLOW_FIELD_MAP: dict[str, str] = {
    "monthlyTakeHomeIncome": "monthly_take_home_income",
    "monthlyLivingExpenses": "monthly_living_expenses",
}


async def fetch_financial_snapshot(
    *,
    base_url: str,
    access_token: str,
    timeout_seconds: float = 10.0,
) -> dict[str, Any]:
    root = base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        res = await client.get(
            f"{root}/api/v1/financial-snapshot",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/json",
            },
        )
    res.raise_for_status()
    payload = res.json()
    data = payload.get("data")
    if not isinstance(data, dict) or not data.get("snapshotId"):
        raise ValueError("Smart Vault returned an invalid FinancialSnapshot envelope")
    return data


def detect_manual_overrides(profile: FinancialProfile) -> list[str]:
    """Identify fields the user manually edited away from the previous imported snapshot."""
    prev = profile.smart_vault_snapshot
    if prev is None:
        return []
    overrides = set(prev.overridden_fields)
    for field_name, imported_val in prev.imported_values.items():
        current_val = getattr(profile, field_name, None)
        if isinstance(current_val, (int, float)) and abs(float(current_val) - float(imported_val)) > 0.01:
            overrides.add(field_name)
    return sorted(overrides)


def apply_snapshot_to_profile(
    profile: FinancialProfile,
    snapshot: dict[str, Any],
    *,
    preserve_overrides: bool = True,
    apply_cashflow: bool = True,
    synced_at: str | None = None,
) -> tuple[FinancialProfile, list[str], list[str], list[str]]:
    totals = snapshot.get("totals") or {}
    existing_overrides = set(detect_manual_overrides(profile)) if preserve_overrides else set()

    field_map = dict(BALANCE_FIELD_MAP)
    if apply_cashflow:
        field_map.update(CASHFLOW_FIELD_MAP)

    updates: dict[str, Any] = {}
    imported_values: dict[str, float] = {}
    updated_fields: list[str] = []
    preserved_overrides: list[str] = []

    for sv_key, hl_field in field_map.items():
        raw_val = totals.get(sv_key)
        if raw_val is None:
            continue
        val = round(max(0.0, float(raw_val)), 2)
        imported_values[hl_field] = val
        if preserve_overrides and hl_field in existing_overrides:
            preserved_overrides.append(hl_field)
            continue
        updates[hl_field] = val
        updated_fields.append(hl_field)

    unknown_fields = [str(f) for f in (snapshot.get("unknownFields") or [])]
    provenance = SmartVaultSnapshotProvenance(
        snapshot_id=str(snapshot["snapshotId"]),
        contract_version=str(snapshot.get("contractVersion", "2026-12-14.financial-snapshot.v1")),
        as_of=str(snapshot.get("asOf", "")),
        currency=str(snapshot.get("currency", "USD")),
        synced_at=synced_at or datetime.now(timezone.utc).isoformat(),
        unknown_fields=unknown_fields,
        overridden_fields=sorted(preserved_overrides),
        imported_values=imported_values,
        coverage=dict(snapshot.get("coverage") or {}),
    )
    updates["smart_vault_snapshot"] = provenance
    next_profile = profile.model_copy(update=updates)
    return next_profile, updated_fields, sorted(preserved_overrides), unknown_fields
