"""Station setup from the old two-line profile, verified coordinates or a gpsd TPV report.

All inputs are local. A stop label or a map URL never grants live-arrival coverage.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
import io
import json
import math
import os
from pathlib import Path
import stat
import time
from urllib.parse import urlsplit

from .runner import load_config
from .station_context import _pairs


def bounded_file(path, limit):
    path = Path(path)
    if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("use a regular file, not a link or device")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            raise ValueError("invalid or oversized file")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file too large")
    return data


def label(value, limit=128):
    return isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value and value.isprintable()


def paired(lat, lon):
    for value, bound in ((lat, 90), (lon, 180)):
        if type(value) not in (int, float) or not -bound <= value <= bound or not math.isfinite(value):
            raise ValueError("invalid coordinates")
    return float(lat), float(lon)


def configured_coordinates(stop):
    return paired(stop.get("lat"), stop.get("lon"))


def legacy_name(path):
    """The historic URL is metadata, not a feed; never fetch or persist it."""
    lines = bounded_file(path, 8192).decode("utf-8-sig").splitlines()
    if len(lines) != 2 or not label(lines[0]) or not label(lines[1], 2048):
        raise ValueError("expected station name and map URL on two lines")
    u = urlsplit(lines[1])
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise ValueError("expected an HTTPS map link without credentials")
    return lines[0]


def lookup_gtfs(path, *, name=None, stop_id=None):
    """Exact stop_id or whole station name; distinguish opposite sides/directions."""
    if (name is None) == (stop_id is None) or not label(name if name is not None else stop_id):
        raise ValueError("select exactly one valid stop ID or exact name")
    source = io.StringIO(bounded_file(path, 16 * 1024 * 1024).decode("utf-8-sig"), newline="")
    rows = csv.DictReader(source)
    need = {"stop_id", "stop_name", "stop_lat", "stop_lon"}
    if not rows.fieldnames or len(set(rows.fieldnames)) != len(rows.fieldnames) or not need <= set(rows.fieldnames):
        raise ValueError("invalid GTFS stops.txt header")
    found = []
    for row in rows:
        if row.get("location_type") not in (None, "", "0"):  # platforms/stops only
            continue
        sid, text = row["stop_id"], row["stop_name"]
        if not (sid == stop_id if stop_id is not None else text and text.casefold() == name.casefold()):
            continue
        if not (label(sid) and label(text)):
            raise ValueError("invalid station entry")
        lat, lon = paired(float(row["stop_lat"]), float(row["stop_lon"]))
        if any(sid == item["stop_id"] for item in found) or len(found) >= 128:
            raise ValueError("duplicate or excessive results")
        found.append(dict(stop_id=sid, stop_name=text, lat=lat, lon=lon))
    return found


def gpsd_fix(path, *, now=None):
    """Read an exported TPV (never contacts a serial device or tracks positions)."""
    obj = json.loads(bounded_file(path, 16384), object_pairs_hook=_pairs)
    if (not isinstance(obj, dict) or obj.get("class") != "TPV" or type(obj.get("mode")) is not int
            or obj["mode"] not in (2, 3) or not isinstance(obj.get("time"), str)):
        raise ValueError("gpsd report has no fix")
    stamp = datetime.fromisoformat(obj["time"].replace("Z", "+00:00"))
    if stamp.tzinfo is None or not 0 <= (time.time() if now is None else now) - stamp.timestamp() <= 60:
        raise ValueError("gpsd report is stale or future")
    return configured_coordinates(obj)


def build_config(config, provider, stop_id, *, legacy=None, gtfs=None, position=None, gpsd=None):
    choices = [s for s in config if s.get("provider", "foli") == provider and s["stop_id"] == stop_id]
    if len(choices) != 1:
        raise ValueError("exact provider and stop ID must already exist in the operator config")
    stop = dict(choices[0])
    if sum(x is not None for x in (gtfs, position, gpsd)) > 1:
        raise ValueError("select a single coordinate source")
    legacy_label = legacy_name(legacy) if legacy is not None else None
    if gtfs is not None:
        matches = lookup_gtfs(gtfs, stop_id=stop_id)
        if len(matches) != 1:
            raise ValueError("no exact platform in that GTFS file")
        row = matches[0]
        if legacy_label is not None and row["stop_name"].casefold() != legacy_label.casefold():
            raise ValueError("legacy station name does not match the selected platform")
        stop.update(row)
    else:
        if legacy_label is not None:
            if stop.get("stop_name") and stop["stop_name"].casefold() != legacy_label.casefold():
                raise ValueError("legacy station name does not match the selected platform")
            stop["stop_name"] = legacy_label
        if gpsd is not None:
            stop["lat"], stop["lon"] = gpsd_fix(gpsd)
        if position is not None:
            stop["lat"], stop["lon"] = paired(*position)
    if "lat" in stop or "lon" in stop:
        configured_coordinates(stop)
    return {"stops": [stop]}


def save_new(path, obj):
    """Private, exclusive creation; a retry cannot overwrite a deployed config."""
    raw = json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8") + b"\n"
    path = Path(path)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
        file.write(raw)


def main(argv=None):
    parser = argparse.ArgumentParser(description="FloydSystem: настройка остановки без подмены источника")
    sub = parser.add_subparsers(dest="action", required=True)
    l = sub.add_parser("lookup", help="find exact platform names/IDs in an operator GTFS stops.txt")
    l.add_argument("--stops", required=True, type=Path)
    opt = l.add_mutually_exclusive_group(required=True)
    opt.add_argument("--name")
    opt.add_argument("--legacy-file", type=Path)
    opt.add_argument("--stop-id")
    c = sub.add_parser("configure", help="make a one-stop kiosk config; preserve feed configuration")
    c.add_argument("--config", type=Path, required=True)
    c.add_argument("--provider", required=True)
    c.add_argument("--stop-id", required=True)
    c.add_argument("--output", required=True, type=Path)
    c.add_argument("--legacy-file", type=Path)
    opt = c.add_mutually_exclusive_group()
    opt.add_argument("--stops", type=Path, help="reviewed GTFS stops.txt for this provider")
    opt.add_argument("--position", nargs=2, type=float, metavar=("LAT", "LON"))
    opt.add_argument("--gpsd-report", type=Path, help="fresh, stationary TPV JSON captured at this platform")
    args = parser.parse_args(argv)
    try:
        if args.action == "lookup":
            name = legacy_name(args.legacy_file) if args.legacy_file is not None else args.name
            rows = lookup_gtfs(args.stops, name=name, stop_id=args.stop_id)
            print(json.dumps(rows, ensure_ascii=False, allow_nan=False))
            return 0 if rows else 1
        config = build_config(load_config(args.config), args.provider, args.stop_id,
                              legacy=args.legacy_file, gtfs=args.stops, position=args.position, gpsd=args.gpsd_report)
        save_new(args.output, config)
        print("Saved one station. Existing config was not changed.")
        return 0
    except (OSError, ValueError, TypeError, csv.Error, OverflowError, RecursionError):
        parser.exit(2, "FloydSystem: invalid input, no exact match or output already exists.\n")


if __name__ == "__main__":
    raise SystemExit(main())
