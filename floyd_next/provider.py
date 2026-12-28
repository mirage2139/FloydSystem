"""Stand-alone reader for Turku Region Public Transport's official Föli SIRI feed."""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import time
from pathlib import Path

from .state import normalized_mode
from urllib import error, request

MAX_BYTES = 1_048_576
MAX_ROWS = 1000
MAX_AGE = 300
SKEW = 60
TIMEOUT = 12


class ProviderError(ValueError):
    """The configured transport source could not produce a trustworthy snapshot."""


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ProviderError("Föli redirected the request; check the official endpoint")


def _official_bytes(path):
    req = request.Request("https://data.foli.fi/" + path, headers={
        "Accept": "application/json", "Accept-Encoding": "identity", "User-Agent": "FloydSystem/1",
    })
    deadline = time.monotonic() + TIMEOUT
    try:
        # Default platform trust store; no token, retries or redirects.
        with request.build_opener(_NoRedirect()).open(req, timeout=TIMEOUT) as response:
            if response.status != 200 or response.headers.get("Content-Encoding", "identity") != "identity":
                raise ProviderError("Unexpected response from Föli")
            data = bytearray()
            while len(data) <= MAX_BYTES and time.monotonic() < deadline:
                part = response.read1(min(65536, MAX_BYTES + 1 - len(data)))
                if not part:
                    return bytes(data)
                data.extend(part)
            raise ProviderError("Föli response exceeded time or size limit")
    except (error.URLError, OSError, http.client.HTTPException) as exc:
        raise ProviderError("Föli is unavailable") from exc


# Resolve the official versioned route table without following untrusted redirects.
# lineref is a public line label; use it only if all matching routes have the same type.
_MODE_CACHE = (0.0, {})


def _line_modes():
    global _MODE_CACHE
    now = time.monotonic()
    if now < _MODE_CACHE[0]:
        return _MODE_CACHE[1]
    modes = {}
    try:
        version = _json(_official_bytes("gtfs")).get("latest")
        if not isinstance(version, str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,96}", version) or version in (".", ".."):
            raise ProviderError("Invalid Föli GTFS version")
        raw = json.loads(_official_bytes("gtfs/v0/" + version + "/routes").decode("utf-8"))
        if not isinstance(raw, list) or len(raw) > 20000:
            raise ProviderError("Invalid Föli GTFS routes table")
        from .operator_gtfs import MODES
        for row in raw:
            if not isinstance(row, dict):
                raise ProviderError("Invalid Föli GTFS route")
            line = row.get("route_short_name")
            if not isinstance(line, str) or not line.strip():
                continue
            mode = MODES.get(str(row.get("route_type")), "unknown")
            line = line.strip()
            modes[line] = mode if modes.get(line, mode) == mode else "unknown"
        _MODE_CACHE = (now + 3600, modes)
    except (ValueError, KeyError, OSError, UnicodeError, RecursionError, http.client.HTTPException):
        _MODE_CACHE = (now + 300, {})  # Missing metadata must not suppress valid ETAs.
    return _MODE_CACHE[1]


def _network_bytes(stop_id):
    raw = _official_bytes("siri/sm/" + stop_id)
    doc = _json(raw)
    if doc.get("sys") == "SM" and doc.get("status") == "OK" and isinstance(doc.get("result"), list):
        rows = [r for r in doc["result"] if isinstance(r, dict) and not r.get("vehiclemode")]
        if rows:
            modes = _line_modes()
            for row in rows:
                line = row.get("lineref")
                if isinstance(line, str) and line.strip() in modes:
                    row["vehiclemode"] = modes[line.strip()]
            return json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode()
    return raw


def _text(value, label, limit=200):
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or not value.isprintable()):
        raise ProviderError("Invalid " + label)
    return value.strip()


def _time(value, optional=False):
    if optional and value is None:
        return None
    if type(value) is not int or not 0 < value < 32_503_680_000:
        raise ProviderError("Invalid timestamp")
    return value


def _json(raw):
    if len(raw) > MAX_BYTES:
        raise ProviderError("Input exceeds the size limit")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ProviderError("Source did not return valid UTF-8 JSON") from exc
    if not isinstance(doc, dict):
        raise ProviderError("Expected a JSON object")
    return doc


def _local(path, stop):
    # This file path comes only from the operator's own configuration, not the web.
    try:
        f = Path(path)
        if not f.is_file() or f.stat().st_size > MAX_BYTES:
            raise ProviderError("Expected a regular, bounded snapshot file")
        with f.open("rb") as stream:
            wrapper = _json(stream.read(MAX_BYTES + 1))
    except (TypeError, OSError) as exc:
        raise ProviderError("Could not read the configured snapshot file") from exc
    if wrapper.get("stop_id") != stop:
        raise ProviderError("Recorded snapshot is for another stop")
    return wrapper.get("payload")


def _identity(row, route, destination):
    # Avoid exposing provider-internal identifiers and preserve repeat visits on loops.
    origin = _time(row.get("originaimeddeparturetime"), optional=True)
    ref = row.get("datedvehiclejourneyref")
    if ref is not None:
        ref = _text(ref, "journey reference", 512)
    if ref is None and origin is None:
        raise ProviderError("Trip has no stable identity")
    day = row.get("dataframeref")
    if day is not None:
        day = _text(day, "service day", 64)
    visit = row.get("visitnumber")
    if visit is not None and (type(visit) is not int or not 0 <= visit < 10000):
        raise ProviderError("Invalid stop visit")
    # Prefer the source's dates and journey identifier over mutable display fields.
    parts = [route, ref, day, origin, visit] if ref else [route, origin, destination, visit]
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    return "foli:" + hashlib.sha256(raw).hexdigest()[:32]


def fetch_snapshot(config: dict, now: int) -> dict:
    """One bounded lookup. Return an empty list for no service, never for feed errors."""
    _time(now)
    if not isinstance(config, dict) or config.get("provider") != "foli":
        raise ProviderError("Select the 'foli' provider explicitly")
    if any(k in config for k in ("url", "feed_url", "api_url")):
        raise ProviderError("Custom endpoints are not supported")
    stop = config.get("stop_id")
    if not isinstance(stop, str) or not re.fullmatch(r"[0-9]{1,10}", stop):
        raise ProviderError("Expected a numeric Föli stop ID")
    name = _text(config.get("stop_name"), "operator-configured stop name")
    doc = _local(config["siri_file"], stop) if "siri_file" in config else _json(_network_bytes(stop))
    if not isinstance(doc, dict) or doc.get("sys") != "SM" or doc.get("status") != "OK":
        raise ProviderError("No usable SIRI stop-monitoring data")
    observed = _time(doc.get("servertime"))
    if not now - MAX_AGE <= observed <= now + SKEW:
        raise ProviderError("Source timestamp is stale or in the future")
    rows = doc.get("result")
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ProviderError("Invalid number or format of arrival records")
    visits = {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("monitored")) is not bool:
            raise ProviderError("Invalid monitored arrival record")
        recorded = _time(row.get("recordedattime"), optional=True)
        eta = _time(row.get("expectedarrivaltime"), optional=True)
        planned = _time(row.get("aimedarrivaltime"), optional=True)
        live = bool(row["monitored"] and eta is not None and recorded is not None
                    and now - MAX_AGE <= recorded <= now + SKEW)
        arrival = eta if live else planned
        if arrival is None:
            raise ProviderError("No reliable forecast or timetable for this arrival")
        if arrival < now:
            continue
        route = _text(row.get("lineref"), "line", 64)
        dest = _text(row.get("destinationdisplay"), "destination")
        trip = _identity(row, route, dest)
        # Only an explicit vehicle classification is evidence. Missing is not bus.
        tag = row.get("vehiclemode")
        mode = normalized_mode(tag.lower() if isinstance(tag, str) else None)
        item = {"mode": mode, "trip_id": trip, "route": route, "destination": dest, "arrival_at": arrival,
                "scheduled_at": planned, "realtime": live}
        if trip in visits and item != visits[trip]:
            raise ProviderError("Conflicting records for the same stop visit")
        visits[trip] = item
    return {"stop_id": stop, "stop_name": name, "observed_at": observed,
            "source": "foli", "attribution": "© Föli / CC BY 4.0",
            "arrivals": sorted(visits.values(), key=lambda a: (a["arrival_at"], a["trip_id"]))}
