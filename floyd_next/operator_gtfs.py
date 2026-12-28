"""GTFS trip updates joined to the publishing operator's own static GTFS.

Opt-in only. A deployment selects an exact platform and its licensed feed; it
does not discover endpoints, inspect provider credentials, or guess timetables.
"""
import csv
import hashlib
import http.client
import io
import ipaddress
import json
import re
import socket
import ssl
import time
import zipfile
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from .provider import ProviderError
from .state import MAX_ARRIVALS, CLOCK_SKEW

MAX_RT = 8 * 1024 * 1024
MAX_SCHEDULE = 256 * 1024 * 1024
MAX_TABLE = 128 * 1024 * 1024
MAX_AGE = 120
MODES = {"0": "tram", "1": "metro", "2": "train", "3": "bus",
         "4": "ferry", "11": "trolleybus"}


def _text(x, n=256):
    if not isinstance(x, str) or not x.strip() or len(x) > n or not x.isprintable():
        raise ProviderError("Invalid operator feed text")
    return x.strip()


def _epoch(x):
    if isinstance(x, str) and x.isascii() and x.isdigit() and len(x) <= 12:
        x = int(x)
    if type(x) is not int or not 0 < x <= 253402300799:
        raise ProviderError("Invalid GTFS-RT time")
    return x


def _rows(zf, name, key, fields):
    if zf.namelist().count(name) != 1 or zf.getinfo(name).file_size > MAX_TABLE:
        raise ProviderError("Missing or oversized GTFS table")
    with zf.open(name) as raw, io.TextIOWrapper(raw, encoding="utf-8-sig", newline="") as src:
        reader = csv.DictReader(src)
        if not reader.fieldnames or any(k not in reader.fieldnames for k in [key, *fields]):
            raise ProviderError("Missing GTFS column")
        seen = {}
        for index, row in enumerate(reader):
            k = _text(row[key], 256)
            if index >= 750000 or k in seen:
                raise ProviderError("Duplicated or oversized GTFS index")
            seen[k] = tuple(row[f] for f in fields)
    return seen


@lru_cache(maxsize=1)
def _load_tables(path, signature):
    with zipfile.ZipFile(path) as zf:
        return (_rows(zf, "stops.txt", "stop_id", ["stop_name"]),
                _rows(zf, "routes.txt", "route_id", ["route_short_name", "route_long_name", "route_type"]),
                _rows(zf, "trips.txt", "trip_id", ["route_id", "trip_headsign"]))


def _tables(path):
    f = Path(path)
    st = f.stat()
    if not f.is_file() or st.st_size > MAX_SCHEDULE:
        raise ProviderError("Expected bounded GTFS Schedule ZIP")
    return _load_tables(str(f.resolve()), (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))


def _public_get(url):
    # This is an operator-side configuration, never a passenger-provided URL.
    # No cookies/proxies/redirects. Resolve once, reject non-public answers, and
    # connect to that address while TLS still checks the original hostname.
    u = urlsplit(url)
    host = u.hostname or ""
    if (u.scheme != "https" or not re.fullmatch(r"[a-z0-9.-]{1,253}", host) or
            not u.path.startswith("/") or u.port not in (443, None) or u.username is not None
            or u.password is not None or u.fragment or u.query or not url.isascii()
            or any(ord(c) < 33 or ord(c) > 126 for c in url)):
        raise ProviderError("Expected documented, credential-free HTTPS feed address")
    answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not answers or any(not ipaddress.ip_address(a[4][0]).is_global or
                          ipaddress.ip_address(a[4][0]).is_multicast for a in answers):
        raise ProviderError("Feed host did not resolve to public addresses")
    ctx = ssl.create_default_context()
    deadline = time.monotonic() + 12
    family, kind, proto, _, addr = answers[0]
    with socket.socket(family, kind, proto) as sock:
        sock.settimeout(10)
        sock.connect(addr)
        with ctx.wrap_socket(sock, server_hostname=host) as tls:
            conn = http.client.HTTPConnection(host, timeout=10)
            conn.sock = tls
            try:
                conn.request("GET", u.path, headers={"Accept-Encoding": "identity", "User-Agent": "FloydSystem/1"})
                res = conn.getresponse()
                if res.status != 200 or res.getheader("Content-Encoding", "identity") != "identity":
                    raise ProviderError("Operator feed unavailable")
                buf = bytearray()
                while len(buf) <= MAX_RT:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    tls.settimeout(remaining)
                    part = res.read1(min(65536, MAX_RT + 1 - len(buf)))
                    if not part:
                        return bytes(buf)
                    buf.extend(part)
                raise ProviderError("Feed exceeds size or time budget")
            finally:
                conn.close()


def _feed(cfg):
    local, url = cfg.get("gtfs_rt_file"), cfg.get("gtfs_rt_url")
    if bool(local) == bool(url):
        raise ProviderError("Select exactly one operator feed source")
    if url:
        if cfg.get("authorized_https") is not True:
            raise ProviderError("HTTPS source needs operator authorization")
        raw = _public_get(url)
    else:
        f = Path(local)
        if not f.is_file() or f.stat().st_size > MAX_RT:
            raise ProviderError("Expected bounded operator GTFS-RT file")
        with f.open("rb") as stream:
            raw = stream.read(MAX_RT + 1)
    if len(raw) > MAX_RT:
        raise ProviderError("Oversized feed")
    fmt = cfg.get("rt_format", "protobuf")
    if fmt == "json":
        return json.loads(raw.decode("utf-8"))
    if fmt != "protobuf":
        raise ProviderError("Unknown GTFS-RT encoding")
    try:
        from google.transit.gtfs_realtime_pb2 import FeedMessage
        from google.protobuf.json_format import MessageToDict
    except ImportError as exc:
        raise ProviderError("Binary GTFS-RT requires the optional gtfs-realtime-bindings package") from exc
    payload = FeedMessage()
    payload.ParseFromString(raw)
    if not payload.IsInitialized():
        raise ProviderError("Incomplete GTFS-RT message")
    return MessageToDict(payload)


def fetch_snapshot(config, now):
    now = _epoch(now)
    provider = config.get("provider", "")
    if not re.fullmatch(r"gtfsrt:[a-z0-9][a-z0-9:_-]{0,87}", provider):
        raise ProviderError("Expected an operator-specific provider ID")
    stop = _text(config.get("stop_id"), 128)
    attr = _text(config.get("attribution"), 512)
    stops, routes, trips = _tables(config["gtfs_schedule"])
    if stop not in stops:
        raise ProviderError("Platform not in the supplied GTFS Schedule")
    name = _text(stops[stop][0])
    feed = _feed(config)
    header = feed["header"]
    if (header.get("gtfsRealtimeVersion") != "2.0" or
            header.get("incrementality", "FULL_DATASET") not in ("FULL_DATASET", 0)):
        raise ProviderError("Only complete GTFS-RT 2.0 snapshots are supported")
    observed = _epoch(header["timestamp"])
    if not now - MAX_AGE <= observed <= now + CLOCK_SKEW:
        raise ProviderError("Feed timestamp not fresh")
    entities = feed.get("entity", [])
    if not isinstance(entities, list) or len(entities) > 40000:
        raise ProviderError("Invalid entities")
    visits, saw_trips = {}, False
    for entity in entities:
        if entity.get("isDeleted"):
            raise ProviderError("Deletion in a full feed")
        if "tripUpdate" not in entity:
            continue
        saw_trips = True
        update = entity["tripUpdate"]
        desc = update["trip"]
        if desc.get("scheduleRelationship", "SCHEDULED") not in ("SCHEDULED", 0):
            continue  # Canceled/replaced/added trips cannot borrow static identities.
        for event in update.get("stopTimeUpdate", []):
            if event.get("stopId") != stop:
                continue  # Without an exact platform identifier do not guess the side.
            if event.get("scheduleRelationship", "SCHEDULED") not in ("SCHEDULED", 0):
                continue
            if event.get("stopTimeProperties", {}).get("assignedStopId", stop) != stop:
                continue
            arrival = event.get("arrival") or {}
            if "time" not in arrival:
                continue  # Do not silently substitute departure or turn a delay into an ETA.
            eta = _epoch(arrival["time"])
            if eta < now:
                continue
            recorded = _epoch(update.get("timestamp"))
            if not now - MAX_AGE <= recorded <= min(now, observed) + CLOCK_SKEW:
                raise ProviderError("Prediction at this stop has no fresh observation")
            trip_id = _text(desc.get("tripId"))
            if trip_id not in trips:
                raise ProviderError("Operator schedule and updates do not match")
            route_id, headsign = trips[trip_id]
            if route_id not in routes or desc.get("routeId", route_id) != route_id:
                raise ProviderError("Mismatched trip route")
            short, long_name, kind = routes[route_id]
            identity = json.dumps([provider, trip_id, desc.get("startDate"), desc.get("startTime"),
                                   stop, event.get("stopSequence")], separators=(",", ":"), ensure_ascii=False)
            key = "gtfs:" + hashlib.sha256(identity.encode()).hexdigest()[:32]
            if key in visits or len(visits) >= MAX_ARRIVALS:
                raise ProviderError("Ambiguous or oversized set of arrivals")
            visits[key] = {"trip_id": key, "route": _text(short or long_name),
                           "destination": _text(event.get("stopTimeProperties", {}).get("stopHeadsign") or headsign),
                           "mode": MODES.get(kind, "unknown"), "arrival_at": eta,
                           "scheduled_at": None, "realtime": True}
    if entities and not saw_trips:
        raise ProviderError("Not a TripUpdates feed")
    return {"stop_id": stop, "stop_name": name, "source": provider, "attribution": attr,
            "observed_at": observed,
            "arrivals": sorted(visits.values(), key=lambda row: (row["arrival_at"], row["trip_id"]))}
