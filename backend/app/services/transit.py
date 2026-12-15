"""Transit screen. Only trusted services may supply property and station evidence."""

import asyncio
import math
from dataclasses import dataclass, field
from typing import Literal, Protocol

import httpx

from app.routes.product_models import PropertyMatch


@dataclass(frozen=True)
class Point:
    latitude: float
    longitude: float

    def __post_init__(self):
        if not (-90 <= self.latitude <= 90 and -180 <= self.longitude <= 180):
            raise ValueError("Invalid coordinates")


@dataclass(frozen=True)
class Station:
    name: str
    stop: Point
    entrance: Point | None = None
    entrance_evidence: str | None = None
    service_evidence: str | None = None


# MTA Metro-North GTFS stops 124, 131, 138 and 145. Stop centroids are for orientation only.
STATIONS = {
    "Stamford, CT": Station("Stamford", Point(41.046611, -73.542846)),
    "Norwalk, CT": Station("South Norwalk", Point(41.09673, -73.421132)),
    "Fairfield, CT": Station("Fairfield", Point(41.143077, -73.257742)),
    "Milford, CT": Station("Milford", Point(41.223231, -73.057647)),
}


class PedestrianRouter(Protocol):
    async def seconds(self, start: Point, end: Point) -> float | None: ...


class LocalFootRouter:
    """Dedicated private OSRM instance built with foot.lua. No third-party address queries."""

    async def seconds(self, start: Point, end: Point) -> float | None:
        coordinates = f"{start.longitude},{start.latitude};{end.longitude},{end.latitude}"
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
                response = await client.get(
                    f"http://127.0.0.1:5001/route/v1/foot/{coordinates}",
                    params={"overview": "false", "steps": "true", "radiuses": "60;60"},
                )
                response.raise_for_status()
                body = response.json()
                if body["code"] != "Ok":
                    return None
                route = body["routes"][0]
                if not route["legs"] or any(
                    not leg["steps"] or any(step["mode"] != "walking" for step in leg["steps"])
                    for leg in route["legs"]
                ):
                    return None
                seconds = float(route["duration"])
                return seconds if math.isfinite(seconds) and seconds > 0 else None
        except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError):
            return None


@dataclass(frozen=True)
class Evidence:
    ownership: Literal["condo", "coop", "unknown"] = "unknown"
    luxury: bool | None = None
    flexible_subletting: bool | None = None
    ownership_record: str | None = None
    leasing_record: str | None = None
    dues_record: str | None = None
    verified_monthly_dues: float | None = None
    assessment_record: str | None = None
    fee_inclusions: str | None = None
    tax_record: str | None = None
    luxury_record: str | None = None


@dataclass(frozen=True)
class Screened:
    match: PropertyMatch
    station: str | None
    walk_minutes: int | None
    flexible: bool
    unresolved: tuple[str, ...]


@dataclass
class Screening:
    eligible: list[Screened] = field(default_factory=list)
    review: list[Screened] = field(default_factory=list)
    excluded: int = 0
    truncated: bool = False


def _documented(value: str | None) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _dues_supported(item, facts: Evidence, demo: bool) -> bool:
    if item.hoa_monthly is None or not _documented(facts.dues_record):
        return False
    if demo and item.hoa_source == "demo":
        return True
    recorded = facts.verified_monthly_dues
    if recorded is None:
        return item.hoa_source == "verified"
    return (item.hoa_source in {"reported", "verified"} and type(recorded) in (int, float)
            and math.isfinite(recorded) and recorded >= 0 and recorded == item.hoa_monthly)


async def screen_condos(
    matches: list[PropertyMatch], records: dict[tuple[str, str], Evidence],
    router: PedestrianRouter, *, stations: dict[str, Station] | None = None,
    max_minutes: int = 15, max_dues: float = 400, allow_coops: bool = False,
    request_limit: int = 12, seconds: float = 30, simulated: bool = False,
) -> Screening:
    if not 1 <= max_minutes <= 90 or not 0 <= max_dues <= 20_000 or not 1 <= request_limit <= 20 or not 0 < seconds <= 40:
        raise ValueError("Invalid walking screen budget")
    stations = STATIONS if stations is None else stations
    result = Screening()
    deadline = asyncio.get_running_loop().time() + seconds
    requests = 0
    for match in matches:
        item = match.listing
        facts = records.get((item.provider, item.id), Evidence())
        flexible = facts.flexible_subletting is True and _documented(facts.leasing_record)
        if (facts.luxury is True or (item.hoa_monthly is not None and item.hoa_monthly > max_dues)
                or (facts.ownership == "coop" and not (allow_coops and flexible))
                or item.property_type.casefold() not in {"condo", "co-op", "coop"}):
            result.excluded += 1
            continue
        station = stations.get(f"{item.city}, {item.state}")
        demo = simulated and item.provider == "demo"
        checks = {
            "ownership": facts.ownership != "unknown" and facts.ownership_record
                         and ((item.property_type.casefold() == "condo") == (facts.ownership == "condo")),
            "luxury": facts.luxury is False and facts.luxury_record,
            "leasing": facts.flexible_subletting is not None and facts.leasing_record,
            "dues": _dues_supported(item, facts, demo),
            "assessments": facts.assessment_record, "fee inclusions": facts.fee_inclusions,
            "taxes": facts.tax_record, "station service": station and station.service_evidence,
            "availability": not match.historical and (item.provider != "demo" or demo),
            "housing cost": match.metrics.total_monthly_housing_cost is not None,
        }
        unresolved = [label for label, confirmed in checks.items()
                      if confirmed is not True and not _documented(confirmed)]
        minutes = None
        if not station or not station.entrance or not _documented(station.entrance_evidence):
            unresolved.append("station entrance")
        elif item.latitude is None or item.longitude is None:
            unresolved.append("location")
        elif requests >= request_limit or asyncio.get_running_loop().time() >= deadline:
            result.truncated = True
            unresolved.append("routing budget")
        else:
            requests += 1
            try:
                async with asyncio.timeout_at(deadline):
                    duration = await router.seconds(Point(item.latitude, item.longitude), station.entrance)
            except (ValueError, TimeoutError, httpx.HTTPError):
                duration = None
            if duration is None or not math.isfinite(duration) or duration <= 0:
                unresolved.append("pedestrian route")
            else:
                minutes = math.ceil(duration / 60)
                if minutes > max_minutes:
                    result.excluded += 1
                    continue
        row = Screened(match, station.name if station else None, minutes, flexible, tuple(unresolved))
        (result.review if unresolved else result.eligible).append(row)
    result.eligible.sort(key=lambda r: (
        r.match.metrics.total_monthly_housing_cost, r.walk_minutes, not r.flexible, r.match.listing.price,
    ))
    return result
