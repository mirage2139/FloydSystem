"""Historic FloydNV route-list algorithm on operator-supplied offline captures.

Only a bounded local text file is parsed. No requests, cookies, map login,
scripts, private structures, browser/session harvesting, feeds or automatic downloads.
A displayed time label without its provider observation time/trip identity is an
archival label, never a passenger arrival, departure, or scheduled forecast.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from html.parser import HTMLParser
from pathlib import Path
import time

from .state import MODES, _text, _timestamp

MAX_BYTES = 4 * 1024 * 1024
MAX_ELEMENTS = 8192
MAX_DEPTH = 256
ROUTE_TYPES = {"_type_bus": "bus", "_type_minibus": "bus", "_type_trolleybus": "trolleybus",
               "_type_tramway": "tram", "_type_metro": "metro", "_type_train": "train", "_type_ferry": "ferry"}
ROUTE_CLASS = "masstransit-transport-list-view__type-transport"
FIRST_CLASS = "masstransit-vehicle-snippet-view__main-text"
TIME_CLASS = "masstransit-prognoses-view__title-text"
TITLE_CLASS = "card-title-view__title"
VOID = set("area base br col embed hr img input link meta param source track wbr".split())


class CaptureParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.targets = []
        self.results = []
        self.elements = 0

    def handle_starttag(self, tag, attrs):
        self.elements += 1
        if self.elements > MAX_ELEMENTS or len(self.stack) >= MAX_DEPTH:
            raise ValueError("Capture exceeds parser budget")
        options = dict(attrs)
        cls = set((options.get("class") or "").split())
        invisible = ((self.stack and self.stack[-1][1]) or tag in ("script", "style", "template", "noscript", "iframe")
                     or "hidden" in options or options.get("aria-hidden") == "true")
        if tag in VOID:
            if tag == "br" and not invisible:
                self.handle_data(" ")
            return
        self.stack.append((tag, bool(invisible)))
        if invisible:
            return
        kind = None
        mode = ""
        if tag == "h1" and TITLE_CLASS in cls:
            kind = "title"
        elif tag == "div" and ROUTE_CLASS in cls:
            found = {ROUTE_TYPES[c] for c in cls if c in ROUTE_TYPES}
            kind, mode = "route", next(iter(found)) if len(found) == 1 else "unknown"
        elif tag == "span" and FIRST_CLASS in cls:
            kind = "first"
        elif tag == "span" and TIME_CLASS in cls:
            kind = "time"
        if kind is not None:
            self.targets.append((len(self.stack), kind, mode, []))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_data(self, data):
        if not self.stack or self.stack[-1][1]:
            return
        for _, _, _, chunks in self.targets:
            chunks.append(data)
            if sum(map(len, chunks)) > 512:
                raise ValueError("Oversized capture label")

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        # Malformed structure is ambiguous and must not silently pair separate elements.
        if not self.stack or self.stack[-1][0] != tag:
            raise ValueError("Unbalanced capture HTML")
        depth = len(self.stack)
        for target in list(self.targets):
            d, kind, mode, chunks = target
            if depth == d:
                self.targets.remove(target)
                label = " ".join("".join(chunks).split())
                if label and not _text(label, 256):
                    raise ValueError("Invalid visible label")
                if label:
                    self.results.append((kind, mode, label))
        self.stack.pop()


def _regular(path):
    f = Path(path)
    if not f.is_file() or f.stat().st_size > MAX_BYTES:
        raise ValueError("Expected bounded capture file")
    with f.open("rb") as stream:
        raw = stream.read(MAX_BYTES+1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Capture exceeds size bound")
    return raw


def import_capture(html_path, metadata, now):
    if not (_timestamp(now) and isinstance(metadata, dict) and metadata.get("authorized") is True
            and all(_text(metadata.get(k), 256) for k in ("source", "attribution", "stop_name", "stop_id"))
            and _timestamp(metadata.get("captured_at")) and metadata["captured_at"] <= now):
        raise ValueError("Provide provenance and capture time from authorized data")
    raw = _regular(html_path)
    if metadata.get("sha256") != hashlib.sha256(raw).hexdigest():
        raise ValueError("Capture bytes differ from metadata")
    parser = CaptureParser()
    parser.feed(raw.decode("utf-8-sig"))
    parser.close()
    if parser.stack or parser.targets:
        raise ValueError("Truncated capture")
    names = {label for kind, _, label in parser.results if kind == "title"}
    if names != {" ".join(metadata["stop_name"].split())}:
        raise ValueError("Capture stop name does not match chosen platform")
    # Use only visible route labels, preserving alphanumeric line suffixes.
    seen, groups = set(), {mode: [] for mode in MODES}
    for kind, mode, label in parser.results:
        if kind != "route" or (mode, label) in seen:
            continue
        seen.add((mode, label))
        groups[mode].append(label)
    if not seen and not metadata.get("empty_catalog_confirmed"):
        raise ValueError("No recognizable transport labels in this capture")
    names = [label for kind, _, label in parser.results if kind == "first"]
    times = [label for kind, _, label in parser.results if kind == "time"]
    # Preserve the raw old nearest label only when unambiguous. It remains read-only archival data.
    nearest = None
    if len(names) == len(times) == 1:
        possible = [mode for mode, line in seen if line == names[0]]
        nearest = {"route_label": names[0], "time_label": times[0],
                   "mode": possible[0] if len(possible) == 1 else "unknown"}
    return {"schema": "floyd-legacy-capture/v1", "status": "archive_only",
            "source": metadata["source"], "attribution": metadata["attribution"],
            "stop_id": metadata["stop_id"], "stop_name": metadata["stop_name"], "captured_at": metadata["captured_at"],
            "capture_sha256": metadata["sha256"], "route_groups": {m: rows for m, rows in groups.items() if rows},
            "nearest_archived_label": nearest, "arrivals": [], "announcements": []}


def main():
    parser = argparse.ArgumentParser(description="Review authorized local HTML capture; never a live timetable.")
    parser.add_argument("--html", required=True, type=Path)
    parser.add_argument("--metadata", required=True, type=Path)
    args = parser.parse_args()
    try:
        catalog = import_capture(args.html, json.loads(_regular(args.metadata).decode("utf-8")), int(time.time()))
    except (OSError, ValueError, UnicodeError, RecursionError):
        parser.error("Could not validate capture or provenance")
    print(json.dumps(catalog, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
