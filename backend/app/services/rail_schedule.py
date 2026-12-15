"""Read a local MTA Metro-North GTFS snapshot. No network, routing or account access."""

import argparse
import csv
from dataclasses import dataclass, replace
from datetime import date
import hashlib
import json
from io import BytesIO, TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

from app.services.transit import STATIONS, Station

STOP_IDS = {"Stamford, CT": "124", "Norwalk, CT": "131", "Fairfield, CT": "138", "Milford, CT": "145"}
LIMIT = 25_000_000


@dataclass(frozen=True)
class Service:
    market: str
    station: Station
    service_date: date
    destination: str
    scheduled_direct_trips: int
    feed_sha256: str


def _rows(feed: ZipFile, name: str):
    if feed.namelist().count(name) != 1 or feed.getinfo(name).file_size > 40_000_000:
        raise ValueError("Missing, duplicated or oversized schedule table")
    with feed.open(name) as data, TextIOWrapper(data, encoding="utf-8-sig", newline="") as text:
        yield from csv.DictReader(text)


def _services(feed: ZipFile, day: date) -> set[str]:
    requested = day.strftime("%Y%m%d")
    active = set()
    if "calendar.txt" in feed.namelist():
        weekday = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[day.weekday()]
        for row in _rows(feed, "calendar.txt"):
            if row["start_date"] <= requested <= row["end_date"] and row[weekday] == "1":
                active.add(row["service_id"])
    if "calendar_dates.txt" in feed.namelist():
        seen = set()
        for row in _rows(feed, "calendar_dates.txt"):
            if row["date"] != requested:
                continue
            key = row["service_id"]
            if key in seen or row["exception_type"] not in ("1", "2"):
                raise ValueError("Ambiguous service exception")
            seen.add(key)
            if row["exception_type"] == "1":
                active.add(key)
            else:
                active.discard(key)
    if not active:
        raise ValueError("No confirmed schedule for this service date")
    return active


def scheduled_service(path: Path, day: date, *, destination_id: str = "1") -> list[Service]:
    """Count one-seat rides on a specific service date, not real-time departures."""
    with path.open("rb") as handle:
        data = handle.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("Oversized feed")
    digest = hashlib.sha256(data).hexdigest()
    with ZipFile(BytesIO(data)) as feed:
        active = _services(feed, day)
        stops = {}
        for row in _rows(feed, "stops.txt"):
            if row["stop_id"] in stops:
                raise ValueError("Duplicate station ID")
            stops[row["stop_id"]] = row
        if destination_id not in stops or destination_id in STOP_IDS.values():
            raise ValueError("Choose a distinct scheduled destination")
        destination = stops[destination_id]["stop_name"]
        for market, key in STOP_IDS.items():
            point = stops.get(key)
            if not point or point["stop_name"] != STATIONS[market].name or point["location_type"] not in ("0", ""):
                raise ValueError("Station identity changed, review the feed")
        rail = {r["route_id"] for r in _rows(feed, "routes.txt") if r["route_type"] == "2"}
        trips = {t["trip_id"] for t in _rows(feed, "trips.txt")
                 if t["service_id"] in active and t["route_id"] in rail}
        pickups = {key: {} for key in STOP_IDS.values()}
        arrivals = {}
        for row in _rows(feed, "stop_times.txt"):
            trip, stop = row["trip_id"], row["stop_id"]
            if trip not in trips:
                continue
            if stop == destination_id and row["drop_off_type"] in ("", "0"):
                arrivals[trip] = max(arrivals.get(trip, -1), int(row["stop_sequence"]))
            elif stop in pickups and row["pickup_type"] in ("", "0"):
                seq = int(row["stop_sequence"])
                pickups[stop][trip] = min(pickups[stop].get(trip, seq), seq)

    services = []
    for market, stop in STOP_IDS.items():
        count = sum(arrivals.get(trip, -1) > seq for trip, seq in pickups[stop].items())
        evidence = f"MTA GTFS {digest} {day.isoformat()} {stop} to {destination_id}" if count else None
        # A platform or stop coordinate cannot verify a pedestrian entrance.
        station = replace(STATIONS[market], service_evidence=evidence)
        services.append(Service(market, station, day, destination, count, digest))
    return services


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check direct trains in an MTA Metro-North timetable")
    parser.add_argument("archive", type=Path)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--destination-id", default="1")
    options = parser.parse_args()
    data = scheduled_service(options.archive, options.day, destination_id=options.destination_id)
    print(json.dumps({
        "source": "MTA Metro-North GTFS", "feed_sha256": data[0].feed_sha256,
        "service_date": options.day.isoformat(), "destination": data[0].destination,
        "realtime": False, "entrances_verified": False,
        "scheduled_direct_trips": {row.station.name: row.scheduled_direct_trips for row in data},
    }, indent=2))
