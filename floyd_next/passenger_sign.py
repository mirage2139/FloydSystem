"""Choose a local reviewed video for the next arrival on a passenger board.

No UI, network, TTS, media downloads, or inferred word-to-sign translation.
"""
from dataclasses import dataclass
from pathlib import Path

from .accessibility import _index_entries, _local_video, _read_manifest, format_announcement
from .state import CLOCK_SKEW, _phase, _snapshot, _text, _timestamp


@dataclass(frozen=True)
class SignClip:
    path: Path
    caption: str
    license: str
    language: str
    route: str


def _next_event(state, now, stale_after):
    if (not _timestamp(now) or type(stale_after) is not int or stale_after < 0 or
            not isinstance(state, dict) or state.get("status") != "live" or
            not _text(state.get("stop_id"), 128)):
        return None
    checked = state.get("checked_at")
    if not _timestamp(checked) or not now - stale_after <= checked <= now + CLOCK_SKEW:
        return None
    board = _snapshot(state, state["stop_id"], now)
    if not board or not now - stale_after <= board["observed_at"] <= checked + CLOCK_SKEW:
        return None
    row = next((r for r in board["arrivals"] if r["arrival_at"] >= now), None)
    if not row or not row["realtime"]:
        return None
    seconds = row["arrival_at"] - now
    phase = _phase(seconds)
    return {**row, "kind": phase, "remaining_seconds": seconds} if phase else None


def _route_clip(data, state, event, lang):
    # Legacy complete route-only videos sign the vehicle number / proximity,
    # not a destination or minute countdown. Bind those clips explicitly.
    rows = data.get("route_clips", [])
    if not isinstance(rows, list) or len(rows) > 256:
        raise ValueError("invalid route pack")
    keys = ("language", "source", "stop_id", "route", "kind")
    expected = (lang, state.get("source"), state["stop_id"], event["route"], event["kind"])
    if not _text(expected[1], 512):
        return None
    matches = [r for r in rows if isinstance(r, dict) and
               tuple(r.get(k) for k in keys) == expected]
    # A legacy untyped route pack was for the bus prototype. Keep old
    # snapshots working, but never silently apply it to a known tram, etc.
    mode = event.get("mode", "unknown")
    matches = [r for r in matches if
               (r.get("mode") == mode if "mode" in r
                else mode in ("unknown", "bus"))]
    if len(matches) != 1:
        return None
    row = matches[0]
    if not _text(row.get("caption"), 512):
        return None
    return row


def select_sign(state: dict, now: int, manifest: Path | None, *,
                lang: str = "ru", stale_after: int = 120) -> SignClip | None:
    """Return one exact operator-approved clip, or None for text fallback.

    The display updates the choice while running: transitory event exports are
    not a playback queue. Never choose a different trip to fill the video panel.
    A full-phrase manifest entry takes precedence over a route-only clip.
    """
    if manifest is None or lang not in ("ru", "en"):
        return None
    event = _next_event(state, now, stale_after)
    if not event:
        return None
    try:
        root, data = _read_manifest(manifest)
        if data.get("draft") is True:
            return None
        phrase = format_announcement(event, lang)
        entry = _index_entries(data).get((lang, phrase, event["route"],
                                           event["destination"], event["kind"]))
        if entry is None:
            entry = _route_clip(data, state, event, lang)
            if entry is None:
                return None
            phrase = entry["caption"]
        # language in v1 is the caption locale; names such as ASL/RSL must
        # never be inferred from that locale alone.
        language = entry.get("sign_language", "")
        if language != "" and not _text(language, 80):
            return None
        path = _local_video(root, entry)
        if path is not None:
            if "sha256" in entry:
                from .sign_pack import checksum
                if not isinstance(entry["sha256"], str) or checksum(path) != entry["sha256"]:
                    return None
            return SignClip(path, phrase, entry["license"], language, event["route"])
    except (OSError, ValueError, UnicodeError, RecursionError, RuntimeError):
        pass
    return None
