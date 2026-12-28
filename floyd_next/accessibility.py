"""Local accessibility exports. No playback, downloads, or inferred sign language."""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
import wave
from pathlib import Path

from .state import CLOCK_SKEW, _phase, _text, _timestamp


MAX_EVENTS = 512
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_VIDEO_BYTES = 64 * 1024 * 1024
MAX_WAV_BYTES = 32 * 1024 * 1024
TIMEOUT = 10
_LANGUAGE_VOICES = {"ru": "ru", "en": "en"}
_MODE_NAMES = {
    "ru": {"bus":"Автобус", "tram":"Трамвай", "trolleybus":"Троллейбус",
           "metro":"Метро", "train":"Поезд", "ferry":"Паром"},
    "en": {"bus":"Bus", "tram":"Tram", "trolleybus":"Trolleybus",
           "metro":"Metro", "train":"Train", "ferry":"Ferry"},
}


def _mode_name(event, lang):
    mode = event.get("mode")
    fallback = "Маршрут" if lang == "ru" else "Route"
    return _MODE_NAMES[lang].get(mode, fallback) if isinstance(mode, str) else fallback


def _event_valid(event):
    return (isinstance(event, dict) and _text(event.get("trip_id"), 128) and
            _text(event.get("route")) and _text(event.get("destination")) and
            _timestamp(event.get("arrival_at")) and
            event.get("kind") in ("approaching", "arriving"))


def format_announcement(event: dict, lang: str) -> str:
    """Format a validated event; remaining_seconds is optional and never inferred."""
    if not isinstance(lang, str) or lang not in _LANGUAGE_VOICES or not _event_valid(event):
        raise ValueError("invalid event or unsupported language")
    seconds = event.get("remaining_seconds")
    if seconds is not None and (type(seconds) is not int or _phase(seconds) != event["kind"]):
        raise ValueError("remaining seconds do not match event phase")
    route, destination = event["route"], event["destination"]
    arriving = event["kind"] == "arriving"
    if lang == "ru":
        prefix = f"{_mode_name(event, lang)} {route}, направление: {destination}."
        if seconds is None:
            return f"{prefix} {'Ожидается прибытие.' if arriving else 'Приближается.'}"
        if arriving:
            return f"{prefix} Ожидается прибытие в течение 1 минуты."
        minutes = (seconds + 59) // 60
        unit = "минуты" if 2 <= minutes <= 4 else "минут"
        return f"{prefix} Ожидается примерно через {minutes} {unit}."
    prefix = f"{_mode_name(event, lang)} {route} to {destination}."
    if seconds is None:
        return f"{prefix} {'Arrival expected.' if arriving else 'Approaching.'}"
    if arriving:
        return f"{prefix} Expected within 1 minute."
    return f"{prefix} Expected in approximately {(seconds + 59) // 60} minutes."


def _valid_events(state, now, stale_after):
    if not isinstance(state, dict) or state.get("status") != "live":
        return
    if not _text(state.get("stop_id"), 128):
        return
    for name in ("observed_at", "checked_at"):
        timestamp = state.get(name)
        if not (_timestamp(timestamp) and now - stale_after <= timestamp <= now + CLOCK_SKEW):
            return
    if state["observed_at"] > state["checked_at"] + CLOCK_SKEW:
        return
    arrivals, events = state.get("arrivals"), state.get("announcements")
    if not (isinstance(arrivals, list) and len(arrivals) <= MAX_EVENTS and
            isinstance(events, list) and len(events) <= MAX_EVENTS):
        return
    rows = {}
    for arr in arrivals:
        if not isinstance(arr, dict) or not _text(arr.get("trip_id"), 128):
            return
        if arr["trip_id"] in rows:
            return
        rows[arr["trip_id"]] = arr
    for event in events:
        if not _event_valid(event):
            continue
        row = rows.get(event["trip_id"])
        seconds = event["arrival_at"] - now
        if (row is None or row.get("realtime") is not True or
                not _timestamp(row.get("arrival_at")) or
                any(row.get(k) != event[k] for k in ("arrival_at", "route", "destination")) or
                _phase(seconds) != event["kind"] or
                _phase(event["arrival_at"] - state["checked_at"]) != event["kind"]):
            continue
        row_mode = row.get("mode", "unknown")
        event_mode = event.get("mode", "unknown")
        if row_mode != event_mode:
            continue
        result = {**{k: event[k] for k in ("trip_id", "route", "destination", "arrival_at", "kind")},
                  "remaining_seconds": seconds}
        if isinstance(row_mode, str) and row_mode in _MODE_NAMES["ru"]:
            result["mode"] = row_mode
        yield result


def _wav_ok(path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_WAV_BYTES:
            return False
        with wave.open(str(path), "rb") as audio:
            channels, width, rate, frames = (audio.getnchannels(), audio.getsampwidth(),
                                             audio.getframerate(), audio.getnframes())
            length = channels * width * frames
            return (channels in (1, 2) and width in (1, 2, 3, 4) and
                    8000 <= rate <= 48000 and 0 < frames < rate * 59 and
                    length <= MAX_WAV_BYTES and len(audio.readframes(frames)) == length)
    except (OSError, EOFError, OverflowError, wave.Error):
        return False


def _synthesize(stage, lang, phrase):
    engine = shutil.which("espeak-ng") or shutil.which("espeak")
    output = stage / f"{lang}.wav"
    if engine:
        command = [engine, "-v", _LANGUAGE_VOICES[lang], "-w", str(output), "--stdin"]
        data, backend = phrase.encode("utf-8"), "espeak"
    elif lang == "en" and phrase.isascii() and (ffmpeg := shutil.which("ffmpeg")):
        # ffmpeg sees only a fixed filename, never interpolated provider text.
        command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
                   "-protocol_whitelist", "file,pipe", "-f", "lavfi", "-i",
                   "flite=textfile=en.txt:voice=kal", "-t", "60", "-ac", "1",
                   "-c:a", "pcm_s16le", "-f", "wav", "-y", "en.wav"]
        data, backend = b"", "ffmpeg-flite"
    else:
        return "unavailable", None
    try:
        proc = subprocess.run(command, cwd=stage, input=data, timeout=TIMEOUT,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              check=False, shell=False)
        if proc.returncode == 0 and _wav_ok(output):
            return "generated", backend
    except (OSError, subprocess.SubprocessError):
        pass
    output.unlink(missing_ok=True)
    return "failed", None


def _read_manifest(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("not a manifest file")
    with path.open("rb") as src:
        content = src.read(MAX_MANIFEST_BYTES + 1)
    if len(content) > MAX_MANIFEST_BYTES:
        raise ValueError("manifest too large")
    data = json.loads(content)
    if (not isinstance(data, dict) or type(data.get("version")) is not int or
            data["version"] != 1 or not isinstance(data.get("entries"), list) or
            len(data["entries"]) > 256):
        raise ValueError("unsupported manifest")
    return path.parent.resolve(), data


def _index_entries(data):
    entries = {}
    for item in data["entries"]:
        if not isinstance(item, dict):
            raise ValueError("invalid media entry")
        key = tuple(item.get(k) for k in ("language", "phrase", "route", "destination", "kind"))
        if not (all(_text(x, 1024) for x in key) and key[0] in _LANGUAGE_VOICES and
                key[4] in ("approaching", "arriving") and key not in entries):
            raise ValueError("ambiguous or invalid media entry")
        entries[key] = item
    return entries


def _manifest(path):
    if path is None:
        return None, None, "not_configured"
    try:
        root, data = _read_manifest(path)
        return root, _index_entries(data), "not_available"
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None, None, "manifest_invalid"


def _local_video(root, entry):
    """Approved local video in a trusted, operator-controlled pack."""
    if not entry or entry.get("approved") is not True or not _text(entry.get("license"), 512):
        return None
    relative = entry.get("video")
    if not _text(relative, 512) or "\\" in relative or ":" in relative:
        return None
    p = Path(relative)
    extension = p.suffix.lower()
    if p.is_absolute() or ".." in p.parts or extension not in (".mp4", ".webm"):
        return None
    source = root
    for part in p.parts:
        source /= part
        if source.is_symlink():
            return None
    try:
        if not source.resolve(strict=True).is_relative_to(root):
            return None
        info = source.stat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_VIDEO_BYTES:
            return None
        with source.open("rb") as media:
            header = media.read(12)
        if (extension == ".mp4" and header[4:8] != b"ftyp") or (
                extension == ".webm" and header[:4] != b"\x1a\x45\xdf\xa3"):
            return None
        return source
    except (OSError, ValueError, RuntimeError):
        return None


def _copy_sign(stage, lang, phrase, event, manifest):
    root, entries, default_status = manifest
    if entries is None:
        return default_status, None, None
    entry = entries.get((lang, phrase, event["route"], event["destination"], event["kind"]))
    source = _local_video(root, entry)
    if source is None:
        return "not_available", None, None
    target = stage / (lang + "-sign" + source.suffix.lower())
    try:
        info = source.stat()
        with source.open("rb") as media:
            total = 0
            with target.open("xb") as dest:
                while block := media.read(256 * 1024):
                    total += len(block)
                    if total > MAX_VIDEO_BYTES:
                        raise ValueError("media grew beyond its size limit")
                    dest.write(block)
        if total != info.st_size:
            raise ValueError("media changed while reading")
        return "available", target.name, entry["license"]
    except (OSError, ValueError):
        target.unlink(missing_ok=True)
        return "not_available", None, None


def _language_artifacts(stage, lang, event, manifests, synthesize, digest):
    """Build the language-specific files in the unpublished staging directory."""
    phrase = format_announcement(event, lang)
    text_name = f"{lang}.txt"
    (stage / text_name).write_text(phrase + "\n", encoding="utf-8")
    audio_status, audio_engine = (_synthesize(stage, lang, phrase) if synthesize else
                                  ("not_requested", None))
    sign_status, video, license_name = _copy_sign(stage, lang, phrase, event, manifests)
    return {
        "text": phrase, "text_file": f"{digest}/{text_name}", "audio_status": audio_status,
        "audio_engine": audio_engine,
        "wav": f"{digest}/{lang}.wav" if audio_status == "generated" else None,
        "sign_status": sign_status, "sign_video": f"{digest}/{video}" if video is not None else None,
        "sign_license": license_name,
    }


def export_announcements(state: dict, now: int, output_dir: Path, *,
                         languages=("ru", "en"), stale_after: int = 120,
                         synthesize: bool = False, sign_manifest: Path | None = None) -> list[dict]:
    """Publish new, fresh, live events as local immutable directories.

    A deterministic directory name provides per-stop/trip/phase deduplication
    across restarts. An atomic rename commits all artifacts together.
    """
    if not (_timestamp(now) and type(stale_after) is int and stale_after >= 0 and
            type(synthesize) is bool and isinstance(languages, (tuple, list)) and
            languages and all(isinstance(lang, str) and lang in _LANGUAGE_VOICES for lang in languages)):
        raise ValueError("invalid clock, language or synthesis options")
    langs = tuple(dict.fromkeys(languages))
    manifests = _manifest(sign_manifest)
    output_dir = Path(output_dir)
    result = []
    for event in _valid_events(state, now, stale_after):
        metadata = {k: state.get(k, "") for k in ("source", "attribution")}
        metadata = {k: v if _text(v, 512) else "" for k, v in metadata.items()}
        identity = [metadata["source"], state["stop_id"], event["trip_id"], event["kind"]]
        digest = hashlib.sha256(json.dumps(identity, ensure_ascii=True).encode("ascii")).hexdigest()
        output_dir.mkdir(parents=True, exist_ok=True)
        if output_dir.is_symlink() or not output_dir.is_dir():
            raise ValueError("output must be an operator-owned directory")
        destination = output_dir / digest
        if destination.exists() or destination.is_symlink():
            continue
        stage = Path(tempfile.mkdtemp(prefix=".event-", dir=output_dir)).resolve()
        try:
            record = {"event_id": digest, "stop_id": state["stop_id"], **event,
                      "checked_at": state["checked_at"], "observed_at": state["observed_at"],
                      "exported_at": now, "languages": {},
                      "metadata_file": f"{digest}/announcement.json", **metadata}
            for lang in langs:
                record["languages"][lang] = _language_artifacts(
                    stage, lang, event, manifests, synthesize, digest)
            (stage / "announcement.json").write_text(json.dumps(record, ensure_ascii=False,
                                                                  indent=2) + "\n", encoding="utf-8")
            try:
                os.rename(stage, destination)
            except OSError:
                if destination.is_dir() and not destination.is_symlink() and (destination / "announcement.json").is_file():
                    continue  # Another writer committed this event.
                raise
            result.append(record)
        finally:
            if stage.exists():
                shutil.rmtree(stage)
    return result
