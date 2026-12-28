"""Offline, opt-in audible announcements for the passenger kiosk.

Only fresh poll-validated events are admitted. A local ledger is claimed
before starting playback: missing a phrase is preferable to repeating one.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

from .accessibility import _valid_events, format_announcement
from .state import CLOCK_SKEW, _phase, _snapshot, _timestamp

LEVEL = {"approaching": 1, "arriving": 2}
LANGUAGES = {"ru": ("ru",), "en": ("en",), "ru-en": ("ru", "en")}
EXPIRY = 24 * 3600


def _live(state, stop, now, stale_after):
    if (not _timestamp(now) or not isinstance(state, dict) or state.get("status") != "live"
            or state.get("stop_id") != stop):
        return None
    checked = state.get("checked_at")
    if not _timestamp(checked) or not now - stale_after <= checked <= now + CLOCK_SKEW:
        return None
    board = _snapshot(state, stop, now)
    if not board or not now - stale_after <= board["observed_at"] <= checked + CLOCK_SKEW:
        return None
    return board


def _key(source, stop, row):
    return source, stop, row["trip_id"], row["route"], row["destination"], row["kind"]


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path, timeout=0.1)
        try:
            self.db.execute("CREATE TABLE IF NOT EXISTS spoken (id TEXT PRIMARY KEY, level INTEGER NOT NULL, expires INTEGER NOT NULL)")
        except sqlite3.Error:
            self.db.close()
            raise

    def claim(self, key, language, now):
        source, stop, trip, _, _, kind = key
        token = hashlib.sha256(json.dumps((source, stop, trip, language)).encode()).hexdigest()
        with self.db:
            self.db.execute("DELETE FROM spoken WHERE expires <= ?", (now,))
            cur = self.db.execute(
                "INSERT INTO spoken VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE "
                "SET level=excluded.level, expires=excluded.expires WHERE spoken.level < excluded.level",
                (token, LEVEL[kind], now + EXPIRY))
        return cur.rowcount == 1

    def close(self):
        self.db.close()


def speak(engine, lang, phrase, volume):
    # Provider text goes to bounded stdin, never to an option, filename or shell.
    process = subprocess.Popen([engine, "-b", "1", "-v", lang, "-a", str(volume), "--stdin"],
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, shell=False)
    try:
        # The validated phrase is short. Use a thread for the pipe: even on a
        # small Windows pipe or unresponsive engine Tk must never block on a write.
        import threading
        def feed():
            try:
                with process.stdin as stream:
                    stream.write(phrase.encode("utf-8") + b"\n")
            except (OSError, ValueError):
                pass
        threading.Thread(target=feed, daemon=True).start()
    except Exception:
        process.kill()
        process.wait()
        raise
    return process


class Voice:
    """Call tick once a second with the same snapshot used for the screen."""
    def __init__(self, stop, mode, volume, ledger, engine, *, play=speak):
        self.stop, self.languages = stop, LANGUAGES[mode]
        self.volume, self.ledger, self.engine, self.play = volume, ledger, engine, play
        self.pending = {}
        self.proc = self.current = None
        self.deadline = 0.0
        self.muted = False

    def _cancel(self):
        proc, self.proc, self.current = self.proc, None, None
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=1)
            except ProcessLookupError:
                pass

    def tick(self, state, now, stale_after=120):
        if self.muted:
            return
        try:
            self._tick(state, now, stale_after)
        except (sqlite3.Error, OSError, subprocess.SubprocessError) as err:
            self.muted = True
            self._cancel()
            print(f"FloydSystem: speech paused ({type(err).__name__}); visual board remains active.", file=sys.stderr)

    def _tick(self, state, now, stale_after):
        live = _live(state, self.stop, now, stale_after)
        rows = {}
        if live:
            for row in live["arrivals"]:
                phase = _phase(row["arrival_at"] - now)
                if row["realtime"] and phase:
                    event = {**row, "kind": phase}
                    rows[_key(live["source"], self.stop, event)] = event
        self.pending = {key: langs for key, langs in self.pending.items() if key in rows}
        if live:
            for event in _valid_events(state, now, stale_after):
                key = _key(live["source"], self.stop, event)
                if key in rows:
                    self.pending.setdefault(key, list(self.languages))
        if self.proc is not None:
            status = self.proc.poll()
            if self.current not in rows or time.monotonic() >= self.deadline:
                self._cancel()
            elif status is None:
                return
            elif status:
                raise OSError("speech engine failed")
            else:
                self.proc = self.current = None
        for key in sorted(self.pending, key=lambda k: (rows[k]["arrival_at"], k)):
            langs = self.pending[key]
            while langs:
                lang = langs.pop(0)
                if not self.ledger.claim(key, lang, now):
                    continue
                # Speak a phase, not a minute count that could expire mid-sentence.
                self.proc = self.play(self.engine, lang, format_announcement(rows[key], lang), self.volume)
                self.current, self.deadline = key, time.monotonic() + 40
                return

    def close(self):
        try:
            self._cancel()
        finally:
            self.ledger.close()


def open_voice(args):
    """No executable, device, ledger or files touched on the default/snapshot path."""
    if args.snapshot or args.voice == "off" or args.voice_volume == 0:
        return None
    engine = shutil.which("espeak-ng") or shutil.which("espeak")
    if not engine:
        print("FloydSystem: install local eSpeak NG to enable speech; visual board remains active.", file=sys.stderr)
        return None
    directory = Path(args.state_dir)
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        from .runner import state_path
        db = state_path(directory, args.stop_id, args.provider).with_suffix(".voice.sqlite3")
        if directory.is_symlink() or db.is_symlink() or (db.exists() and not db.is_file()):
            raise ValueError("use a trusted kiosk-owned state directory")
        return Voice(args.stop_id, args.voice, args.voice_volume, Ledger(db), engine)
    except (OSError, sqlite3.Error, ValueError) as err:
        print(f"FloydSystem: speech disabled ({type(err).__name__}); visual board remains active.", file=sys.stderr)
        return None
