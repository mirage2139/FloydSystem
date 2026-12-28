"""Fetch current Open-Meteo model data for a fixed, public stop (not passenger GPS)."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .station_context import _CONDITIONS, _load, read_weather_detail

ENDPOINT = "https://api.open-meteo.com/v1/forecast"
CREDIT = "Open-Meteo · модель · CC BY 4.0"
FIELDS = "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m"
REFRESH = 15 * 60
MAX_BYTES = 16384
TIMEOUT = 6


def _station_key(provider, stop_id):
    for value in (provider, stop_id):
        if not isinstance(value, str) or not 1 <= len(value) <= 128 or not value.isprintable():
            raise ValueError("Invalid station identifier")
    return hashlib.sha256(json.dumps([provider, stop_id]).encode("ascii")).hexdigest()


def weather_path(state_dir, provider, stop_id):
    return Path(state_dir) / "weather" / (_station_key(provider, stop_id) + ".json")


def _number(value, low, high):
    return type(value) in (float, int) and low <= value <= high and math.isfinite(value)


def coords(lat, lon):
    if not _number(lat, -90, 90) or not _number(lon, -180, 180):
        raise ValueError("Invalid public station coordinates")
    return round(lat, 4), round(lon, 4)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(lat, lon):
    lat, lon = coords(lat, lon)
    params = dict(latitude=lat, longitude=lon, current=FIELDS, timeformat="unixtime",
                  temperature_unit="celsius", wind_speed_unit="ms", timezone="GMT")
    req = Request(ENDPOINT + "?" + urlencode(params),
                  headers={"Accept": "application/json", "User-Agent": "FloydSystem/1 (station weather)"})
    with build_opener(_NoRedirect).open(req, timeout=TIMEOUT) as response:
        if response.status != 200 or response.headers.get_content_type() != "application/json":
            raise ValueError("Unexpected weather response")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Weather response is too large")
    return json.loads(raw)


def snapshot(data, provider, stop_id, lat, lon, now):
    """Use provider model validity time, not fetch time, for freshness on the display."""
    lat, lon = coords(lat, lon)
    if not isinstance(data, dict):
        raise ValueError("Invalid weather response")
    current, units = data.get("current"), data.get("current_units")
    if not isinstance(current, dict) or not isinstance(units, dict):
        raise ValueError("Missing current model conditions")
    # Open-Meteo returns a representative grid cell, not a sensor at these coordinates.
    cell_lat, cell_lon = data.get("latitude"), data.get("longitude")
    if not _number(cell_lat, -90, 90) or not _number(cell_lon, -180, 180):
        raise ValueError("Missing model grid location")
    dlat = math.radians(cell_lat - lat)
    dlon = math.radians(cell_lon - lon)
    a = (math.sin(dlat / 2) ** 2 +
         math.cos(math.radians(lat)) * math.cos(math.radians(cell_lat)) * math.sin(dlon / 2) ** 2)
    if 12742 * math.asin(math.sqrt(min(1, max(0, a)))) > 50:
        raise ValueError("Model grid is too far from the stop")
    stamp = current.get("time")
    temp = current.get("temperature_2m")
    if (units.get("time") != "unixtime" or type(stamp) is not int or
            not 0 <= now - stamp <= 3600 or units.get("temperature_2m") != "°C" or
            not _number(temp, -90, 65)):
        raise ValueError("Stale, future or invalid weather")
    result = dict(schema="floyd-station-weather/1", provider=provider, stop_id=stop_id,
                  observed_at=stamp, fetched_at=now, location=[lat, lon], source=CREDIT,
                  source_url="https://open-meteo.com/", license_url="https://creativecommons.org/licenses/by/4.0/",
                  temperature_c=temp)
    for name, target, unit, low, high in [
            ("relative_humidity_2m", "relative_humidity_pct", "%", 0, 100),
            ("wind_speed_10m", "wind_m_s", "m/s", 0, 120)]:
        value = current.get(name)
        if units.get(name) == unit and _number(value, low, high):
            result[target] = value
    code = current.get("weather_code")
    if units.get("weather_code") == "wmo code" and type(code) is int and code in _CONDITIONS:
        result["weather_code"] = code
    return result


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as out:
            name = out.name
            json.dump(value, out, ensure_ascii=False, allow_nan=False)
        os.replace(name, path)
    finally:
        if name:
            Path(name).unlink(missing_ok=True)


def refresh(state_dir, provider, stop_id, lat, lon, *, now=None, reader=fetch):
    """Return cache path. A failed refresh never advances the model/observation timestamp."""
    lat, lon = coords(lat, lon)
    path = weather_path(state_dir, provider, stop_id)
    now = int(time.time()) if now is None else now
    previous = _load(path, 4096)
    if previous:
        if previous.get("location") != [lat, lon]:
            # Same stop identifier reassigned or moved: never reuse old coordinates.
            path.unlink(missing_ok=True)
        elif (previous.get("source") == CREDIT and type(previous.get("fetched_at")) is int
              and 0 <= now - previous["fetched_at"] < REFRESH
              and read_weather_detail(path, provider, stop_id, now)):
            return path
    payload = reader(lat, lon)
    value = snapshot(payload, provider, stop_id, lat, lon, now)
    if (previous and previous.get("location") == [lat, lon] and
            type(previous.get("observed_at")) is int and now >= previous["observed_at"] > value["observed_at"]):
        raise ValueError("Older than the cached forecast")
    _write(path, value)
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Automatic weather for a non-commercial station display")
    parser.add_argument("--provider", required=True, help="Transit provider ID used by the board")
    parser.add_argument("--stop-id", required=True)
    parser.add_argument("--lat", required=True, type=float, help="Public stop latitude, not personal GPS")
    parser.add_argument("--lon", required=True, type=float)
    parser.add_argument("--state-dir", type=Path, default=Path(".floyd-state"))
    parser.add_argument("--watch", action="store_true", help="Refresh every 15 minutes; back off on failures")
    args = parser.parse_args(argv)
    try:
        coords(args.lat, args.lon)
        path = weather_path(args.state_dir, args.provider, args.stop_id)
    except ValueError as exc:
        parser.error(str(exc))
    delay = REFRESH
    try:
        while True:
            try:
                refresh(args.state_dir, args.provider, args.stop_id, args.lat, args.lon)
            except (OSError, ValueError, RecursionError, URLError) as exc:
                print(f"weather unavailable ({type(exc).__name__}); cache has not been refreshed", flush=True)
                if not args.watch:
                    return 1
                time.sleep(delay)
                delay = min(delay * 2, 7200)
            else:
                print(f"weather cache: {path}", flush=True)
                if not args.watch:
                    return 0
                delay = REFRESH
                time.sleep(delay)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
