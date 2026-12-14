from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class MarketHubMacroSnapshot:
    sofr_series_id: str
    sofr_date: str | None
    sofr_value: float | None
    effr_series_id: str
    effr_date: str | None
    effr_value: float | None
    treasury_as_of_date: str | None = None
    treasury_nominal: dict[str, float] | None = None


def _to_decimal_rate(value: float | int | None) -> float | None:
    if value is None:
        return None
    val = float(value)
    return val / 100.0 if val > 1.0 else val


async def fetch_macro_from_market_hub(
    *,
    base_url: str,
    sofr_series_id: str = "SOFR",
    effr_series_id: str = "EFFR",
    timeout_seconds: float = 5.0,
) -> MarketHubMacroSnapshot:
    root = base_url.rstrip("/")
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        sofr_res, effr_res, curve_res = await asyncio.gather(
            client.get(f"{root}/v1/macro/series/{sofr_series_id}"),
            client.get(f"{root}/v1/macro/series/{effr_series_id}"),
            client.get(f"{root}/v1/macro/curves/treasury"),
            return_exceptions=True,
        )

    if isinstance(sofr_res, Exception):
        raise sofr_res
    if isinstance(effr_res, Exception):
        raise effr_res

    sofr_res.raise_for_status()
    effr_res.raise_for_status()
    sofr_latest = (sofr_res.json().get("data") or {}).get("latest") or {}
    effr_latest = (effr_res.json().get("data") or {}).get("latest") or {}

    treasury_as_of: str | None = None
    treasury_nominal: dict[str, float] | None = None
    if not isinstance(curve_res, Exception) and curve_res.status_code == 200:
        curve_data = curve_res.json().get("data") or {}
        treasury_as_of = curve_data.get("asOfDate")
        nominal_list = curve_data.get("nominal") or []
        if nominal_list:
            treasury_nominal = {
                str(row["tenor"]): _to_decimal_rate(row["rate"])
                for row in nominal_list
                if row.get("tenor") is not None and row.get("rate") is not None
            }

    return MarketHubMacroSnapshot(
        sofr_series_id=sofr_series_id,
        sofr_date=sofr_latest.get("observationDate"),
        sofr_value=_to_decimal_rate(sofr_latest.get("value")),
        effr_series_id=effr_series_id,
        effr_date=effr_latest.get("observationDate"),
        effr_value=_to_decimal_rate(effr_latest.get("value")),
        treasury_as_of_date=treasury_as_of,
        treasury_nominal=treasury_nominal,
    )
