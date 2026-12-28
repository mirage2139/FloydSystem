"""Reviewed, station-bound raster maps. The display has no map network client."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date
import hashlib
import io
import re
from pathlib import Path
from urllib.parse import urlsplit

from .station_context import _load
from .station_setup import bounded_file, label, save_new


@dataclass(frozen=True)
class Raster:
    image: object
    credit: str
    licence: str
    as_of: str
    source_url: str


def _metadata(obj):
    for name, length in (("provider", 96), ("stop_id", 128), ("credit", 100), ("licence", 70),
                         ("source_url", 1024), ("as_of", 10)):
        if not label(obj.get(name), length):
            raise ValueError("invalid map metadata")
    u = urlsplit(obj["source_url"])
    if not (u.scheme == "https" and u.hostname and not u.username and not u.password and not u.query and not u.fragment):
        raise ValueError("provide a public attribution URL, never a signed/key-bearing URL")
    if date.fromisoformat(obj["as_of"]).isoformat() != obj["as_of"]:
        raise ValueError("bad map date")


def _decode(data):
    from PIL import Image, UnidentifiedImageError
    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG"]) as image:
            if (getattr(image, "n_frames", 1) != 1 or min(image.size) < 16
                    or max(image.size) > 4096 or image.width * image.height > 4_000_000):
                raise ValueError("invalid map dimensions")
            return image.convert("RGB")
    except (OSError, Image.DecompressionBombError, UnidentifiedImageError) as err:
        raise ValueError("invalid map image") from err


def manifest_data(filename, data, provider, stop_id, credit, licence, source_url, as_of):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,110}\.(?:png|jpe?g)", filename, re.I):
        raise ValueError("use a simple local image name")
    obj = {"schema": "floyd-station-raster/1", "reviewed": True, "provider": provider,
           "stop_id": stop_id, "file": filename, "sha256": hashlib.sha256(data).hexdigest(),
           "credit": credit, "licence": licence, "source_url": source_url, "as_of": as_of}
    _metadata(obj)
    return obj


def load_raster(manifest_path, provider, stop_id):
    """Call once at display startup: no network or disk decode per frame."""
    if manifest_path is None:
        return None
    obj = _load(manifest_path, 8192)
    if (not obj or obj.get("schema") != "floyd-station-raster/1" or obj.get("reviewed") is not True
            or obj.get("provider") != provider or obj.get("stop_id") != stop_id):
        return None
    try:
        name = obj.get("file")
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,110}\.(?:png|jpe?g)", name, re.I):
            return None
        _metadata(obj)
        data = bounded_file(Path(manifest_path).parent / name, 5 * 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != obj.get("sha256"):
            return None
        return Raster(_decode(data), obj["credit"], obj["licence"], obj["as_of"], obj["source_url"])
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def append_raster(image, raster, portrait=False):
    """Preserve provider marks, proportions, entire original map and signing region."""
    if raster is None:
        return image
    from PIL import Image, ImageDraw, ImageOps
    from .passenger_board import BG, INK, SOFT, RULE, _label
    w, h = image.size
    margin, extra = (36, 260) if portrait else (44, 196)
    cut = h - 78
    out = Image.new("RGB", (w, h + extra), BG)
    out.paste(image.crop((0, 0, w, cut)), (0, 0))
    out.paste(image.crop((0, cut, w, h)), (0, cut + extra))
    d = ImageDraw.Draw(out)
    if portrait:
        box = (margin, cut + 35, w - margin, cut + extra - 35)
        _label(d, (margin, cut, w-margin, cut+32), "Карта остановки", 24, INK, True)
        _label(d, (margin, box[3]+3, w-margin, cut+extra-2),
               f"{raster.credit} · {raster.licence} · {raster.as_of}", 16, SOFT)
    else:
        box = (margin, cut + 5, max(margin+1, int(w*.55)), cut+extra-8)
        x = box[2]+22
        _label(d, (x, cut+15, w-margin, cut+57), "Карта остановки", 26, INK, True)
        _label(d, (x, cut+65, w-margin, cut+100), raster.credit, 20, INK)
        _label(d, (x, cut+100, w-margin, cut+132), raster.licence, 17, SOFT)
        _label(d, (x, cut+136, w-margin, cut+170), f"На {raster.as_of}", 17, SOFT)
    l, t, r, b = box
    d.rectangle(box, outline=RULE, width=2)
    thumb = ImageOps.contain(raster.image, (r-l-4,b-t-4), Image.Resampling.LANCZOS)
    out.paste(thumb, (l+(r-l-thumb.width)//2,t+(b-t-thumb.height)//2))
    return out


def main(argv=None):
    cli = argparse.ArgumentParser(description="Подготовить локальную карту остановки с указанием источника")
    cli.add_argument("--image", type=Path, required=True, help="PNG/JPEG with original provider marks intact")
    cli.add_argument("--manifest", type=Path, required=True, help="new manifest in the same directory")
    for key in ("provider", "stop-id", "credit", "licence", "source-url", "as-of"):
        cli.add_argument("--"+key, required=True)
    cli.add_argument("--reviewed", required=True, action="store_true",
                     help="I checked station, commercial/redisplay rights and attribution")
    args = cli.parse_args(argv)
    try:
        if args.image.parent.resolve() != args.manifest.parent.resolve():
            raise ValueError("image and manifest must be neighbours")
        data = bounded_file(args.image, 5 * 1024 * 1024)
        obj = manifest_data(args.image.name, data, args.provider, args.stop_id, args.credit,
                            args.licence, args.source_url, args.as_of)
        _decode(data)
        save_new(args.manifest, obj)
        print("Saved reviewed map manifest.")
        return 0
    except (OSError, TypeError, ValueError):
        cli.exit(2, "FloydSystem: invalid map, attribution or output; existing files untouched.\n")


if __name__ == "__main__":
    raise SystemExit(main())
