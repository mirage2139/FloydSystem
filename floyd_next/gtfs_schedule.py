"""Local GTFS passenger timetable + exact-platform lookup, independent of GTFS-RT.

Only an operator-authorized static ZIP is read. No remote IO or endpoint lookup.
Times are planned arrivals, not observed vehicles or announced approaching trips.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import re
import time as clock
import unicodedata
import zipfile
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from .operator_gtfs import MODES, _text
from .provider import ProviderError
from .state import MAX_ARRIVALS, _timestamp

MAX_ZIP = 512 * 1024 * 1024
MAX_TABLE = 512 * 1024 * 1024
MAX_ROWS = 6_000_000
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _archive_key(path):
    resolved = Path(path).resolve()
    st = resolved.stat()
    if not resolved.is_file() or st.st_size > MAX_ZIP:
        raise ProviderError("Expected bounded GTFS Schedule ZIP")
    return (str(resolved), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


def _records(archive, file, required, *, optional=False, cap=750_000):
    matches = [meta for meta in archive.infolist() if meta.filename == file]
    if not matches and optional:
        return
    if len(matches) != 1 or matches[0].file_size > MAX_TABLE:
        raise ProviderError("Missing or oversized GTFS table: " + file)
    with archive.open(matches[0]) as stream, io.TextIOWrapper(stream, encoding="utf-8-sig", newline="") as src:
        reader = csv.DictReader(src)
        if (not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames)
                or not set(required).issubset(reader.fieldnames)):
            raise ProviderError("Missing or repeated GTFS column: " + file)
        for i, row in enumerate(reader):
            if i >= cap or None in row or None in row.values():
                raise ProviderError("Invalid or oversized GTFS table: " + file)
            yield row


def _index(rows, key):
    index = {}
    for row in rows:
        identity = _text(row[key])
        if identity in index:
            raise ProviderError("Repeated GTFS identity")
        index[identity] = row
    return index


def _coords(lat, lon):
    try:
        if isinstance(lat, bool) or isinstance(lon, bool):
            raise ValueError
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ProviderError("Invalid coordinates") from exc
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ProviderError("Invalid coordinates")
    return lat, lon


def _normal(name):
    return " ".join(unicodedata.normalize("NFC", name).casefold().replace("ё", "е").split())


def _distance(a, b):
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    hav = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin((lon2-lon1)/2)**2
    return 6371008.8 * 2 * math.asin(math.sqrt(max(0, min(1, hav))))


@lru_cache(maxsize=2)
def _platforms(key):
    with zipfile.ZipFile(key[0]) as archive:
        rows = _index(_records(archive, "stops.txt", ("stop_id", "stop_name", "stop_lat", "stop_lon")), "stop_id")
    stops = {}
    for sid, row in rows.items():
        if row.get("location_type", "") not in ("", "0"):  # station entrances, hubs and areas are not boarding platforms
            continue
        lat, lon = _coords(row["stop_lat"], row["stop_lon"])
        stops[sid] = {"stop_id": sid, "name": _text(row["stop_name"]),
                      "lat": lat, "lon": lon, "parent_station": row.get("parent_station", ""),
                      "stop_code": row.get("stop_code", ""), "platform_code": row.get("platform_code", "")}
    return stops


def find_platforms(schedule, *, name=None, coordinates=None, radius_m=150):
    """Return all matching physical platforms; an exact stop_id remains necessary."""
    if name is None and coordinates is None:
        raise ProviderError("Provide stop name and/or coordinates")
    if type(radius_m) is not int or not 1 <= radius_m <= 2000:
        raise ProviderError("Lookup radius must be 1..2000 metres")
    q = _normal(_text(name)) if name is not None else None
    around = _coords(*coordinates) if coordinates is not None else None
    found = []
    for row in _platforms(_archive_key(schedule)).values():
        if q is not None and _normal(row["name"]) != q:
            continue
        metres = _distance(around, (row["lat"], row["lon"])) if around is not None else None
        if metres is not None and metres > radius_m:
            continue
        found.append(dict(row, distance_m=round(metres, 1) if metres is not None else None))
    found.sort(key=lambda r: (r["distance_m"] or 0, r["stop_id"]))
    return found


def _day(raw):
    if not isinstance(raw, str) or re.fullmatch(r"[0-9]{8}", raw) is None:
        raise ProviderError("Invalid GTFS service date")
    return datetime.strptime(raw, "%Y%m%d").date()


def _seconds(value):
    # Overnight scheduled values belong to the preceding service date.
    m = re.fullmatch(r"([0-9]{1,2}):([0-5][0-9]):([0-5][0-9])", value or "")
    if not m or int(m[1]) >= 72:
        raise ProviderError("Expected GTFS schedule time below 72:00:00")
    return int(m[1])*3600 + int(m[2])*60 + int(m[3])


def _sequence(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]{1,9}", raw):
        raise ProviderError("Invalid stop sequence")
    return int(raw)


def _service_anchor(day, zone):
    # GTFS Schedule reference: local noon minus 12 actual hours, not naive midnight.
    return int(datetime.combine(day, time(12), zone).timestamp()) - 43200


@lru_cache(maxsize=1)
def _service_index(key, stop_id):
    """Index the selected stop and metadata once per unchanged source ZIP."""
    with zipfile.ZipFile(key[0]) as archive:
        agency = list(_records(archive, "agency.txt", ("agency_timezone",), cap=5000))
        tz = {r["agency_timezone"] for r in agency}
        if len(tz) != 1 or "" in tz:
            raise ProviderError("Expected one agency time zone")
        timezone = ZoneInfo(tz.pop())
        routes = _index(_records(archive, "routes.txt", ("route_id", "route_type")), "route_id")
        # Headsign is optional in the spec. Preserve 'not specified' instead of guessing.
        trips = _index(_records(archive, "trips.txt", ("trip_id", "route_id", "service_id")), "trip_id")
        calendars = _index(_records(archive, "calendar.txt", ("service_id", "start_date", "end_date", *WEEKDAYS),
                                   optional=True), "service_id")
        rules = {}
        for sid, row in calendars.items():
            first, last = _day(row["start_date"]), _day(row["end_date"])
            if last < first or any(row[k] not in ("0", "1") for k in WEEKDAYS):
                raise ProviderError("Invalid GTFS calendar")
            rules[sid] = (first, last, tuple(row[k]=="1" for k in WEEKDAYS))
        exceptions = {}
        for row in _records(archive, "calendar_dates.txt", ("service_id", "date", "exception_type"), optional=True):
            pair = (_text(row["service_id"]), _day(row["date"]))
            if pair in exceptions or row["exception_type"] not in ("1", "2"):
                raise ProviderError("Invalid calendar exception")
            exceptions[pair] = row["exception_type"] == "1"
        spans = [d for first, last, _ in rules.values() for d in (first,last)] + [k[1] for k in exceptions]
        if not spans:
            raise ProviderError("Schedule has no service calendar")
        coverage = min(spans), max(spans)
        info = list(_records(archive, "feed_info.txt", (), optional=True, cap=1000))
        # If feed explicitly declares validity, don't stretch it based on sparse calendars.
        for row in info:
            coverage = (max(coverage[0], _day(row["feed_start_date"])) if row.get("feed_start_date") else coverage[0],
                        min(coverage[1], _day(row["feed_end_date"])) if row.get("feed_end_date") else coverage[1])
        if coverage[0] > coverage[1]:
            raise ProviderError("Invalid feed validity")
        # Frequency-based service is not an authoritative list of arrivals unless
        # exact_times and offsets from the origin are explicitly handled. Omit
        # all frequency templates in this first timetable reader.
        template_trips = {r["trip_id"] for r in _records(archive, "frequencies.txt", ("trip_id",), optional=True)}
        known_services = set(rules) | {k[0] for k in exceptions}
        selected = []
        visits = set()
        for row in _records(archive, "stop_times.txt", ("trip_id", "arrival_time", "stop_id", "stop_sequence"), cap=MAX_ROWS):
            if row["stop_id"] != stop_id or row["trip_id"] in template_trips or row.get("pickup_type") == "1":
                continue
            if not row["arrival_time"]:
                continue  # Never manufacture missing arrival times.
            timepoint=row.get("timepoint") or "1"
            if timepoint not in ("0","1"):
                raise ProviderError("Invalid GTFS timepoint")
            approximate=timepoint=="0"  # Published agency estimate, not live telemetry.
            trip_id = row["trip_id"]
            seq = _sequence(row["stop_sequence"])
            identity = (trip_id, seq)
            if identity in visits or trip_id not in trips:
                raise ProviderError("Invalid or duplicate stop visit")
            visits.add(identity)
            trip = trips[trip_id]
            sid, rid = trip["service_id"], trip["route_id"]
            if rid not in routes:
                raise ProviderError("Trip route missing from static schedule")
            if sid not in known_services:
                raise ProviderError("Trip service missing from calendar")
            route = routes[rid]
            if len(selected) >= 250_000:
                raise ProviderError("Too many stop-specific scheduled visits")
            selected.append((trip_id, seq, sid, _seconds(row["arrival_time"]),
                             _text(route.get("route_short_name") or route.get("route_long_name")),
                             _text(row.get("stop_headsign") or trip.get("trip_headsign") or "Направление не указано"),
                             MODES.get(route["route_type"], "unknown"),approximate))
    return timezone, rules, exceptions, coverage, selected


def _runs(sid, day, rules, exceptions):
    pair = sid, day
    if pair in exceptions:
        return exceptions[pair]
    item = rules.get(sid)
    return bool(item and item[0] <= day <= item[1] and item[2][day.weekday()])


def fetch_snapshot(config, now):
    if not _timestamp(now):
        raise ProviderError("Invalid poll clock")
    provider = config.get("provider", "")
    if not isinstance(provider, str) or not re.fullmatch(r"gtfsschedule:[a-z0-9][a-z0-9:_-]{0,80}", provider):
        raise ProviderError("Specify a namespaced authorized schedule provider")
    if config.get("authorized_schedule") is not True:
        raise ProviderError("Verify the operator's schedule use and display terms")
    key = _archive_key(config["gtfs_schedule"])
    stop_id = _text(config.get("stop_id"), 128)
    stop = _platforms(key).get(stop_id)
    if stop is None:
        raise ProviderError("Select an exact boarding platform ID")
    credit = _text(config.get("attribution"), 480)
    horizon = config.get("horizon_hours", 6)
    if type(horizon) is not int or not 1 <= horizon <= 24:
        raise ProviderError("Schedule horizon must be 1..24 hours")
    zone, rules, exceptions, coverage, visits = _service_index(key, stop_id)
    if config.get("timezone", zone.key) != zone.key:
        raise ProviderError("Configured timezone disagrees with agency timezone")
    today = datetime.fromtimestamp(now, zone).date()
    # Avoid silently reusing an expired calendar even when a preceding service day has trips.
    if not coverage[0] <= today <= coverage[1]+timedelta(days=2):
        raise ProviderError("Schedule outside its published service dates")
    until = now + horizon * 3600
    trips = []
    valid_future = today <= coverage[1]
    for delta in (-3, -2, -1, 0, 1, 2):
        day = today+timedelta(days=delta)
        if not coverage[0] <= day <= coverage[1]:
            continue
        anchor = _service_anchor(day, zone)
        active = {}
        for trip_id, seq, sid, seconds, route, headsign, mode, approximate in visits:
            eta = anchor + seconds
            if not now <= eta <= until:
                continue
            if sid not in active:
                active[sid] = _runs(sid, day, rules, exceptions)
            if not active[sid]:
                continue
            raw_id = json.dumps([provider, trip_id, day.isoformat(), stop_id, seq], ensure_ascii=False).encode()
            trips.append({"trip_id": "schedule:" + hashlib.sha256(raw_id).hexdigest()[:32],
                          "route": route, "destination": headsign, "mode": mode,
                          "arrival_at": eta, "scheduled_at": eta, "realtime": False,
                          **({"schedule_approximate":True} if approximate else {})})
    if not valid_future and not trips:
        raise ProviderError("Schedule expired; no remaining overnight trips")
    trips.sort(key=lambda row: (row["arrival_at"], row["trip_id"]))
    # Retain only the earliest displayable rows; never duplicate or synthesize.
    return {"stop_id": stop_id, "stop_name": stop["name"], "source": provider,
            "attribution": credit + " · расписание, не прогноз",
            "observed_at": now, "arrivals": trips[:MAX_ARRIVALS]}


def main():
    parser = argparse.ArgumentParser(description="Find physical boarding platforms using authorized local GTFS Schedule.")
    parser.add_argument("--schedule", required=True, type=Path)
    parser.add_argument("--name")
    parser.add_argument("--lat", type=float)
    parser.add_argument("--lon", type=float)
    parser.add_argument("--radius-m", type=int, default=150)
    args = parser.parse_args()
    if (args.lat is None) != (args.lon is None):
        parser.error("Provide both latitude and longitude")
    try:
        matches = find_platforms(args.schedule, name=args.name,
                                 coordinates=(args.lat,args.lon) if args.lat is not None else None,
                                 radius_m=args.radius_m)
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        parser.error("Could not read authorized timetable or lookup parameters")
    print(json.dumps({"selected":None, "ambiguous":len(matches)>1, "matches":matches}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
