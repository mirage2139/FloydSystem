"""Operator-only signed file exchange for read-only local dashboard snapshots.

No listener, remote actions, network dependencies or installation side effects.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import time

MAX_STATE_BYTES = 8 * 1024 * 1024
MAX_ENVELOPE_BYTES = 2 * 1024 * 1024
MAX_ARRIVALS = 512
MAX_AGE = 300
CLOCK_SKEW = 15
_VERSION = 1
_DOMAIN = b"FloydSystem station exchange v1\n"
_FOLI_ATTRIBUTION = "© Föli / CC BY 4.0"


class ExchangeError(ValueError):
    """Invalid or untrusted exchange input, or local I/O refusal (no secret values)."""


def _require(condition, message):
    if not condition:
        raise ExchangeError(message)


def _identity(station_id):
    _require(isinstance(station_id, str)
             and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", station_id) is not None,
             "invalid operator station ID")


def _stamp(value):
    return type(value) is int and 0 <= value <= 253402300799


def _text(value):
    return (isinstance(value, str) and 0 < len(value) <= 256
            and bool(value.strip()) and all(c.isprintable() for c in value))


def _project(state, station_id):
    """Strictly validate the public fields, not private worker bookkeeping."""
    _require(isinstance(state, dict) and state.get("stop_id") == station_id,
             "unexpected station")
    name, observed, checked, status, rows, source, attribution = (
        state.get(k) for k in ("stop_name", "observed_at", "checked_at", "status",
                               "arrivals", "source", "attribution"))
    _require(_text(name) and _stamp(checked) and status in ("live", "stale", "unavailable")
             and isinstance(rows, list) and len(rows) <= MAX_ARRIVALS, "invalid state")
    if status == "unavailable":
        _require(observed is None and not rows and source == "" and attribution == "",
                 "invalid unavailable state")
    else:
        _require(_stamp(observed) and observed <= checked + CLOCK_SKEW,
                 "invalid observation time")
        _require(source == "foli" and attribution == _FOLI_ATTRIBUTION,
                 "unsupported or unattributed source")
    projected = []
    for row in rows:
        _require(isinstance(row, dict), "invalid arrival")
        route, dest, at, realtime = (row.get(k) for k in
                                      ("route", "destination", "arrival_at", "realtime"))
        _require(_text(route) and _text(dest) and _stamp(at) and type(realtime) is bool,
                 "invalid arrival")
        projected.append({"route": route, "destination": dest, "arrival_at": at,
                          "realtime": realtime})
    projected.sort(key=lambda r: (r["arrival_at"], r["route"], r["destination"], r["realtime"]))
    return {"stop_id": station_id, "stop_name": name, "observed_at": observed,
            "checked_at": checked, "status": status, "source": source,
            "attribution": attribution, "arrivals": projected}


def _fresh(checked, sent, now, observed):
    _require(all(_stamp(v) for v in (checked, sent, now)), "invalid exchange time")
    _require(now - MAX_AGE <= checked <= now + CLOCK_SKEW
             and now - MAX_AGE <= sent <= now + CLOCK_SKEW
             and checked <= sent + CLOCK_SKEW
             and (observed is None or observed <= now + CLOCK_SKEW), "expired or future exchange")


def _canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ExchangeError("invalid JSON value") from None


def _mac(payload, key):
    _require(isinstance(key, bytes) and len(key) == 32, "key must be 32 bytes")
    raw = _canonical(payload)
    _require(len(raw) <= MAX_ENVELOPE_BYTES, "oversized payload")
    return hmac.new(key, _DOMAIN + raw, hashlib.sha256).hexdigest()


def make_envelope(state: dict, *, station_id: str, key: bytes, now: int) -> dict:
    """Sign an independently chosen station's current, minimal dashboard view."""
    _identity(station_id)
    view = _project(state, station_id)
    _fresh(view["checked_at"], now, now, view["observed_at"])
    payload = {"version": _VERSION, "station_id": station_id, "sent_at": now,
               "snapshot": view}
    envelope = {"payload": payload, "mac": _mac(payload, key)}
    _require(len(_canonical(envelope)) + 1 <= MAX_ENVELOPE_BYTES, "oversized envelope")
    return envelope


def verify_envelope(envelope: dict, *, station_id: str, key: bytes, now: int) -> dict:
    """Verify identity, bounded canonical payload, HMAC and wall-clock freshness.

    Persisted replay prevention is performed by import_snapshot, not this pure function.
    """
    _identity(station_id)
    _require(isinstance(envelope, dict) and set(envelope) == {"payload", "mac"},
             "invalid envelope")
    payload, signature = envelope["payload"], envelope["mac"]
    _require(isinstance(payload, dict) and set(payload) ==
             {"version", "station_id", "sent_at", "snapshot"}
             and type(payload["version"]) is int and payload["version"] == _VERSION
             and payload["station_id"] == station_id, "unexpected station or version")
    _require(isinstance(signature, str) and re.fullmatch(r"[0-9a-f]{64}", signature)
             is not None, "invalid MAC")
    view = _project(payload["snapshot"], station_id)
    _require(view == payload["snapshot"], "noncanonical dashboard projection")
    _require(hmac.compare_digest(_mac(payload, key), signature), "MAC verification failed")
    _fresh(view["checked_at"], payload["sent_at"], now, view["observed_at"])
    return view


def _absolute(path):
    path = Path(path).absolute()
    _require(".." not in path.parts, "relative traversal is not supported")
    return path


def _reparse(info):
    return bool(getattr(info, "st_file_attributes", 0)
                & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _directory(path, *, protected=False):
    """Existing, real directory; no implicit directory creation or symlink traversal."""
    path = _absolute(path)
    try:
        for component in (path, *path.parents):
            info = component.lstat()
            _require(stat.S_ISDIR(info.st_mode) and not _reparse(info), "unsafe directory")
        if protected and os.name == "posix":
            info = path.lstat()
            _require(info.st_uid == os.geteuid() and not info.st_mode & 0o022,
                     "directory must be operator-owned and not shared-writable")
    except OSError:
        raise ExchangeError("directory unavailable") from None
    return path


def _read_regular(path, limit, *, secret=False):
    path = _absolute(path)
    _directory(path.parent, protected=secret)
    flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
             | getattr(os, "O_BINARY", 0))
    try:
        before = path.lstat()
        _require(stat.S_ISREG(before.st_mode) and not _reparse(before)
                 and before.st_size <= limit, "unsafe or oversized file")
        with os.fdopen(os.open(path, flags), "rb") as src:
            opened = os.fstat(src.fileno())
            _require(stat.S_ISREG(opened.st_mode) and os.path.samestat(before, opened),
                     "file changed during open")
            if secret and os.name == "posix":
                _require(opened.st_uid == os.geteuid() and not opened.st_mode & 0o077
                         and opened.st_nlink == 1, "private key file permissions required")
            raw = src.read(limit + 1)
    except OSError:
        raise ExchangeError("file unavailable") from None
    _require(len(raw) <= limit, "oversized file")
    return raw


def _key(path):
    raw = _read_regular(path, 32, secret=True)
    _require(len(raw) == 32, "key must be 32 raw bytes")
    return raw


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _constant(_value):
    raise ExchangeError("nonfinite JSON value")


def _read_json(path, limit):
    raw = _read_regular(path, limit)
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise ExchangeError("invalid JSON file") from None


def _publish(path, value, *, replace):
    raw = _canonical(value) + b"\n"
    _require(len(raw) <= MAX_ENVELOPE_BYTES, "oversized publication")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".exchange-", delete=False,
                                         mode="wb") as file:
            tmp = Path(file.name)
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        if replace:
            os.replace(tmp, path)
            tmp = None
        else:
            # Atomically publish to a new name. Refuse existing names, including links.
            os.link(tmp, path)
        if os.name == "posix":
            fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    except OSError:
        raise ExchangeError("local publication failed; verify destination before retry") from None
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                raise ExchangeError("temporary publication needs local review") from None


def export_snapshot(state_file: Path, output: Path, *, station_id: str,
                    key_file: Path, now: int) -> None:
    """Export a new file without overwriting any previous file."""
    _identity(station_id)
    output = _absolute(output)
    _directory(output.parent, protected=True)
    state = _read_json(state_file, MAX_STATE_BYTES)
    envelope = make_envelope(state, station_id=station_id, key=_key(key_file), now=now)
    _publish(output, envelope, replace=False)


def import_snapshot(envelope_file: Path, dashboard_dir: Path, *, station_id: str,
                    key_file: Path, now: int) -> Path:
    """Verify one operator-authorized station and atomically publish to a dedicated directory.

    Replay watermark and snapshot share one file, protected against concurrent imports by
    a per-station lock. Only this importer may write station files in that directory.
    """
    _identity(station_id)
    directory = _directory(dashboard_dir, protected=True)
    envelope = _read_json(envelope_file, MAX_ENVELOPE_BYTES)
    view = verify_envelope(envelope, station_id=station_id, key=_key(key_file), now=now)
    sent = envelope["payload"]["sent_at"]
    destination = directory / f"station-{station_id}.json"
    lock = directory / f".station-{station_id}.lock"
    try:
        lock.mkdir(mode=0o700)
    except OSError:
        raise ExchangeError("station import busy or locked") from None
    try:
        try:
            destination.lstat()
        except FileNotFoundError:
            pass
        except OSError:
            raise ExchangeError("destination unavailable") from None
        else:
            previous = _read_json(destination, MAX_ENVELOPE_BYTES)
            old_view = _project(previous, station_id)
            meta = previous.get("_exchange")
            _require(isinstance(meta, dict) and set(meta) == {"version", "sent_at"}
                     and type(meta["version"]) is int and meta["version"] == _VERSION
                     and _stamp(meta["sent_at"])
                     and previous == {**old_view, "_exchange": meta},
                     "not an exchange-owned checkpoint")
            _require(sent > meta["sent_at"] and view["checked_at"] > old_view["checked_at"],
                     "replayed or out-of-order snapshot")
        view["_exchange"] = {"version": _VERSION, "sent_at": sent}
        _publish(destination, view, replace=True)
        return destination
    finally:
        try:
            lock.rmdir()
        except OSError:
            raise ExchangeError("station lock needs local review") from None


def main():
    parser = argparse.ArgumentParser(description="FloydSystem operator-only signed file exchange")
    sub = parser.add_subparsers(dest="command", required=True)
    exp = sub.add_parser("export")
    imp = sub.add_parser("import")
    for action in (exp, imp):
        action.add_argument("--station-id", required=True)
        action.add_argument("--key-file", required=True, type=Path)
    exp.add_argument("--state-file", required=True, type=Path)
    exp.add_argument("--out", required=True, type=Path)
    imp.add_argument("--envelope", required=True, type=Path)
    imp.add_argument("--dashboard-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        options = dict(station_id=args.station_id, key_file=args.key_file, now=int(time.time()))
        if args.command == "export":
            export_snapshot(args.state_file, args.out, **options)
        else:
            import_snapshot(args.envelope, args.dashboard_dir, **options)
    except ExchangeError as error:
        parser.exit(2, f"Exchange refused: {error}\n")
    print("Station snapshot processed locally.")


if __name__ == "__main__":
    main()
