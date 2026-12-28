"""Optional operator-run equivalents of FloydNV get_coordinates/get_map; never run by the kiosk."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPRedirectHandler, ProxyHandler, Request

from .station_setup import label, paired
from .station_raster import _decode


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


_ENDPOINTS = {
    "geocoder": ("https://geocode-maps.yandex.ru/v1", "FLOYD_YANDEX_GEOCODER_KEY", 128 * 1024),
    "static": ("https://static-maps.yandex.ru/v1", "FLOYD_YANDEX_STATIC_KEY", 5 * 1024 * 1024),
}


def _request(service, params):
    endpoint, env, limit = _ENDPOINTS[service]
    key = os.environ.get(env)
    if not label(key, 256) or any(c.isspace() for c in key):
        raise ValueError(f"set a new operator-owned {env} in your environment")
    # The key-bearing URL is never logged, returned, sent to proxies or redirected.
    req = Request(endpoint + "?" + urlencode({**params, "apikey": key}), headers={"User-Agent": "FloydSystem/1"})
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(req, timeout=8) as resp:
            content_type = resp.headers.get_content_type()
            if content_type not in (("application/json",) if service == "geocoder" else ("image/png", "image/jpeg")):
                raise ValueError
            result = resp.read(limit+1)
        if not result or len(result) > limit:
            raise ValueError
        return result
    except Exception:
        raise ValueError("provider unavailable, response invalid or access refused") from None


def geocode(public_station_query, *, request=_request):
    if not label(public_station_query, 200):
        raise ValueError("supply one public station/address, including its city")
    data = json.loads(request("geocoder", {"geocode": public_station_query, "format": "json", "lang": "ru_RU",
                                           "results": "5"}))
    rows = data["response"]["GeoObjectCollection"]["featureMember"]
    if not isinstance(rows, list) or len(rows) > 5:
        raise ValueError("invalid results")
    out = []
    for row in rows:
        item = row["GeoObject"]
        name = item["name"]
        if not label(name, 256):
            raise ValueError("invalid station result")
        lon, lat = item["Point"]["pos"].split()
        lat, lon = paired(float(lat), float(lon))
        if label(item.get("description"), 256):
            name += ", " + item["description"]
        out.append({"name": name, "lat": lat, "lon": lon})
    return out


def static_map(lat, lon, *, request=_request):
    lat, lon = paired(lat, lon)
    pt = f"{lon:.7f},{lat:.7f}"
    raw = request("static", {"ll": pt, "pt": pt+",pm2rdm", "z": 16, "size": "640,360", "lang": "ru_RU"})
    image = _decode(raw)
    if image.size != (640, 360):
        raise ValueError("unexpected map size")
    return raw


def main(argv=None):
    cli = argparse.ArgumentParser(description="Собственный ключ оператора: поиск координат и статическая карта")
    sub = cli.add_subparsers(dest="action", required=True)
    g = sub.add_parser("geocode")
    g.add_argument("station", help="public station/address, with city")
    g.add_argument("--licensed-query", required=True, action="store_true")
    m = sub.add_parser("map")
    m.add_argument("--lat", required=True, type=float)
    m.add_argument("--lon", required=True, type=float)
    m.add_argument("--output", required=True, type=Path)
    m.add_argument("--licensed-display-and-storage", required=True, action="store_true",
                   help="only if the operator's contract permits this kiosk, storage, and display")
    args = cli.parse_args(argv)
    try:
        if args.action == "geocode":
            rows = geocode(args.station)
            print(json.dumps(rows, ensure_ascii=False))
            return 0 if rows else 1
        if args.output.exists() or args.output.is_symlink() or args.output.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            raise ValueError("choose a new map image path")
        raw = static_map(args.lat,args.lon)
        suffix = args.output.suffix.lower()
        if raw.startswith(b"\x89PNG") != (suffix == ".png"):
            raise ValueError("image extension differs from provider format")
        with os.fdopen(os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as file:
            file.write(raw)
        print("Saved map. Inspect the platform and attribution before enabling it in the kiosk.")
        return 0
    except (ValueError, KeyError, TypeError, IndexError, OSError, RecursionError, OverflowError):
        print("FloydSystem: check the query, licence, operator key, response and output path.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
