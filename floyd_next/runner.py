"""Operator-owned local polling orchestration. No legacy imports or remote control."""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Callable

MAX_STOPS = 100
MAX_CONFIG_BYTES = 256 * 1024

def _provider_id(stop: dict) -> str:
    provider = stop.get("provider", "foli")
    if not isinstance(provider,str) or not re.fullmatch(r"[a-z0-9][a-z0-9:_-]{0,95}",provider):
        raise ValueError("invalid provider identifier")
    return provider

def validate_config(config: dict) -> list[dict]:
    if not isinstance(config, dict) or set(config) != {"stops"}:
        raise ValueError("config must contain exactly a stops list")
    stops = config["stops"]
    if not isinstance(stops, list) or not 1 <= len(stops) <= MAX_STOPS:
        raise ValueError("configure 1 to 100 stops")
    seen = set()
    for stop in stops:
        if not isinstance(stop, dict):
            raise ValueError("invalid stop configuration")
        sid = stop.get("stop_id")
        if (not isinstance(sid, str) or not sid or len(sid) > 128 or
                sid != sid.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in sid)):
            raise ValueError("invalid stop_id")
        identity = (_provider_id(stop), sid)
        if identity in seen:
            raise ValueError("duplicate provider and stop_id")
        seen.add(identity)
    return stops

def load_config(path: Path) -> list[dict]:
    with path.open("rb") as file:
        raw = file.read(MAX_CONFIG_BYTES + 1)
    if len(raw) > MAX_CONFIG_BYTES:
        raise ValueError("configuration too large")
    return validate_config(json.loads(raw.decode("utf-8")))

def state_path(directory: Path, stop_id: str, provider: str = "foli") -> Path:
    # Preserve the original Foli file names; other provider IDs have independent caches.
    identity = stop_id if provider == "foli" else provider + "\0" + stop_id
    return directory / (hashlib.sha256(identity.encode("utf-8")).hexdigest() + ".json")

def next_delay(interval: int, failures: int) -> int:
    """Back off after failed cycles without reducing an operator's interval."""
    return min(max(600, interval), interval * (2 ** min(8, max(0, failures))))

def poll_once(stops: list[dict], state_dir: Path, *, now: int | None = None,
              fetcher: Callable[[dict, int], dict] | None = None,
              stale_after: int = 120) -> list[dict]:
    from .state import read_state, update_state, write_state
    if fetcher is None:
        from .providers import fetch_configured
        fetcher = fetch_configured
    stops = validate_config({"stops": stops})
    state_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for stop in stops:
        sid = stop["stop_id"]
        sampled_at = int(time.time()) if now is None else now
        path = state_path(state_dir, sid, _provider_id(stop))
        previous = read_state(path)
        # No raw provider error strings: they may contain operator configuration.
        try:
            snapshot = fetcher(stop, sampled_at)
            if snapshot is None:
                raise ValueError("missing snapshot")
        except Exception:
            snapshot = None
        state = update_state(previous, snapshot, stop_id=sid, now=int(time.time()) if now is None else now,
                             stale_after=stale_after, error=(snapshot is None))
        write_state(path, state)
        results.append(state)
    return results
