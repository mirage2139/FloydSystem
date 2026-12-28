"""Pure stop-board transitions and a single-writer atomic JSON checkpoint.

All times are Unix seconds. A failed poll never advances the provider observation
time. Announcements are new transitions for this poll, not a playback queue.
"""
import json
import os
import tempfile
from pathlib import Path


MODES = ("bus", "tram", "trolleybus", "metro", "train", "ferry", "unknown")


def normalized_mode(value):
    return value if isinstance(value, str) and value in MODES else "unknown"


MAX_ARRIVALS = 512
MAX_HISTORY = 2048
CLOCK_SKEW = 15          # Allow small differences between provider and board clocks.
HISTORY_TTL = 3600       # Forget a trip after an hour without live sightings.
_ANNOUNCEMENT_LEVELS = {None: 0, "approaching": 1, "arriving": 2}
MAX_FILE_BYTES = 8 * 1024 * 1024


def _timestamp(value):
    return type(value) is int and 0 <= value <= 253402300799


def _text(value, limit=256):
    return (isinstance(value, str) and 0 < len(value) <= limit and
            bool(value.strip()) and all(c.isprintable() for c in value))


def _phase(seconds):
    """The same prediction bands drive state transitions and their export."""
    if 0 <= seconds <= 60:
        return "arriving"
    if 60 < seconds <= 300:
        return "approaching"
    return None


def _snapshot(data, stop_id, now):
    """Make an allowlisted copy; reject malformed batches rather than mixing feeds."""
    if not isinstance(data, dict) or data.get("stop_id") != stop_id:
        return None
    name, obs, rows = (data.get(k) for k in ("stop_name", "observed_at", "arrivals"))
    if not (_text(name) and _timestamp(obs) and obs <= now + CLOCK_SKEW and
            isinstance(rows, list) and len(rows) <= MAX_ARRIVALS):
        return None
    arrivals, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            return None
        trip, route, dest, eta, scheduled = (
            row.get(k) for k in ("trip_id", "route", "destination", "arrival_at", "scheduled_at"))
        live_eta = row.get("realtime", False)
        approximate=row.get("schedule_approximate",False)
        if type(approximate) is not bool or (approximate and live_eta):
            return None
        if not (type(live_eta) is bool and _text(trip, 128) and trip not in seen and _text(route) and
                _text(dest) and _timestamp(eta) and
                (scheduled is None or _timestamp(scheduled))):
            return None
        seen.add(trip)
        arrivals.append({"trip_id": trip, "route": route, "destination": dest,
                         "arrival_at": eta, "scheduled_at": scheduled, "realtime": live_eta,
                         "mode": normalized_mode(row.get("mode")),
                         **({"schedule_approximate":True} if approximate else {})})
    arrivals.sort(key=lambda r: (r["arrival_at"], r["trip_id"]))
    source, attribution = (data.get(k, "") for k in ("source", "attribution"))
    if not all(s == "" or _text(s, 512) for s in (source, attribution)):
        return None
    windows=data.get("frequency_windows",[])
    if not isinstance(windows,list) or len(windows)>128 or (windows and not source.startswith("gtfsschedule:")):
        return None
    frequencies, keys=[],set()
    for window in windows:
        if not isinstance(window,dict):
            return None
        route,destination,mode,start,end,headway,uncertain=(window.get(k) for k in (
            "route","destination","mode","window_start","window_end","headway_secs","calendar_unverified"))
        if not (_text(route) and _text(destination) and _timestamp(start) and _timestamp(end)
                and start < end <= start+72*3600 and type(headway) is int and 1<=headway<=86400
                and type(uncertain) is bool):
            return None
        mode=normalized_mode(mode)
        key=(route,destination,mode,start,end,headway,uncertain)
        if key in keys:
            continue
        keys.add(key)
        frequencies.append({"route":route,"destination":destination,"mode":mode,"window_start":start,
                            "window_end":end,"headway_secs":headway,"calendar_unverified":uncertain})
    frequencies.sort(key=lambda r:(r["window_start"],r["route"],r["destination"],r["headway_secs"]))
    return {"stop_id": stop_id, "stop_name": name, "observed_at": obs,
            "source": source, "attribution": attribution, "arrivals": arrivals,
            **({"frequency_windows":frequencies} if frequencies else {})}


def _history(previous, now):
    result = {}
    raw = previous.get("announced", {})
    if not isinstance(raw, dict) or len(raw) > MAX_HISTORY:
        return result
    for trip, entry in raw.items():
        if not (_text(trip, 128) and isinstance(entry, dict)):
            continue
        level, last_seen = entry.get("level"), entry.get("last_seen")
        if (type(level) is int and level in (1, 2) and _timestamp(last_seen) and
                now - HISTORY_TTL <= last_seen <= now):
            result[trip] = {"level": level, "last_seen": last_seen}
    return result


def _new_announcements(rows, history, now):
    """Advance the deduplication ledger for a fresh observation."""
    announcements = []
    for row in rows:
        if not row["realtime"]:
            continue  # Timetabled departures are not observed vehicle predictions.
        trip = row["trip_id"]
        phase = _phase(row["arrival_at"] - now)
        level = _ANNOUNCEMENT_LEVELS[phase]
        record = history.get(trip)
        if record:
            record["last_seen"] = now
            if level <= record["level"]:
                continue
        elif level == 0 or len(history) >= MAX_HISTORY:
            continue
        history[trip] = {"level": level, "last_seen": now}
        announcements.append({**{k: row[k] for k in ("trip_id", "route", "destination", "arrival_at", "mode")},
                              "kind": phase})
    return announcements


def update_state(previous: dict | None, snapshot: dict | None, *,
                 stop_id: str, now: int, stale_after: int = 120, error: bool = False) -> dict:
    """Apply one poll without mutating its inputs, doing I/O, or guessing vehicle data.

    Live lasts through the freshness boundary. Never announce for failed, stale
    or repeated observations; arriving supersedes approaching even after a delay.
    If deduplication storage is full, silence new trips rather than replay old ones.
    """
    if not (_text(stop_id, 128) and _timestamp(now) and type(stale_after) is int and
            stale_after >= 0):
        raise ValueError("invalid stop_id, now, or stale_after")
    prev = previous if isinstance(previous, dict) and previous.get("stop_id") == stop_id else {}
    old = _snapshot(prev, stop_id, now)
    data = None if error else _snapshot(snapshot, stop_id, now)
    accepted = data is not None and (old is None or data["observed_at"] >= old["observed_at"])
    chosen = data if accepted else old
    history = _history(prev, now)
    state = {"stop_id": stop_id, "stop_name": stop_id, "observed_at": None,
             "checked_at": now, "status": "unavailable", "arrivals": [],
             "source": "", "attribution": "",
             "announcements": [], "announced": history}
    if chosen is None:
        return state
    obs = chosen["observed_at"]
    live = accepted and now - obs <= stale_after
    rows = [r for r in chosen["arrivals"] if r["arrival_at"] >= now]
    state.update(stop_name=chosen["stop_name"], observed_at=obs,
                 source=chosen["source"], attribution=chosen["attribution"],
                 status="live" if live else "stale", arrivals=rows)
    windows=[w for w in chosen.get("frequency_windows",[]) if w["window_end"]>now]
    if windows:
        state["frequency_windows"]=windows
    if not live or (old and obs == old["observed_at"]):
        return state
    state["announcements"] = _new_announcements(rows, history, now)
    return state


def read_state(path: Path) -> dict | None:
    """An absent, truncated, oversized or unrecognised checkpoint is not live data."""
    try:
        with Path(path).open("rb") as src:
            content = src.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            return None
        data = json.loads(content)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    stop, now, status = (data.get(k) for k in ("stop_id", "checked_at", "status"))
    if not (_text(stop, 128) and _timestamp(now) and status in ("live", "stale", "unavailable")
            and isinstance(data.get("announced"), dict)
            and isinstance(data.get("announcements"), list)):
        return None
    if status == "unavailable":
        if data.get("observed_at") is not None or data.get("arrivals") != [] or data.get("frequency_windows"):
            return None
    elif _snapshot(data, stop, now) is None:
        return None
    return data


def write_state(path: Path, state: dict) -> None:
    """Publish a complete file or leave the previous checkpoint intact."""
    path = Path(path)
    content = json.dumps(state, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("checkpoint too large")
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix="." + path.name + ".",
                                         dir=path.parent, delete=False) as tmp:
            name = tmp.name
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(name, path)
        name = None
    finally:
        if name is not None:
            Path(name).unlink(missing_ok=True)
