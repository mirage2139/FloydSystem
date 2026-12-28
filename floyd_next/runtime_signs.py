"""Automatic, local, reviewed sign composition for one passenger display.

A trusted operator/specialist approves a composition recipe once, not every
arrival. No dictionary requests, inferred gestures, or network media.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

from .accessibility import MAX_MANIFEST_BYTES, MAX_VIDEO_BYTES
from .legacy_signs import _DIGIT, _ROUTE, _part, _process, encode
from .passenger_sign import SignClip, _next_event
from .sign_pack import _write_new, checksum
from .state import MODES, _text


_RETRY = 15
_MAX_CACHE = 128
_SCHEMA = "floyd-sign-components-v1"
_DRAFT = "floyd-components.draft.json"
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9_-]{1,48}\Z")


def _stamp(path):
    try:
        s = path.lstat()
        if stat.S_ISREG(s.st_mode):
            return (s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns, s.st_mode)
    except OSError:
        pass
    return None


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Повторяющийся ключ в манифесте")
        result[key] = value
    return result


def _read_pack(path, *, draft=False):
    stamp = _stamp(path)
    if not stamp or not 0 < stamp[2] <= MAX_MANIFEST_BYTES:
        raise ValueError("Нет обычного манифеста компонентов")
    with path.open("rb") as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES or _stamp(path) != stamp:
        raise ValueError("Манифест изменился во время чтения")
    data = json.loads(raw, object_pairs_hook=_unique)
    if (not isinstance(data, dict) or data.get("schema") != _SCHEMA or
            data.get("draft") is not draft or
            not isinstance(data.get("components"), dict) or not 1 <= len(data["components"]) <= 512 or
            not isinstance(data.get("recipes"), list) or not 1 <= len(data["recipes"]) <= 64):
        raise ValueError("Неизвестный формат или не пройдена проверка")
    return data, stamp


def _key(source, stop, event, lang):
    return (source, stop, lang, event["mode"], event["kind"], event["route"])


def _recipe(data, key, *, draft=False):
    source, stop, lang, mode, kind, route = key
    selected = []
    for r in data["recipes"]:
        if not isinstance(r, dict):
            raise ValueError("Недопустимый рецепт")
        if tuple(r.get(x) for x in ("source", "stop_id", "language", "mode", "kind")) != key[:5]:
            continue
        routes = r.get("routes")
        if routes != "numeric" and (not isinstance(routes, list) or not 1 <= len(routes) <= 256 or
                not all(isinstance(n, str) and _ROUTE.fullmatch(n) for n in routes) or len(set(routes)) != len(routes)):
            raise ValueError("Недопустимая область номеров")
        if routes == "numeric" or route in routes:
            selected.append(r)
    if len(selected) != 1:
        raise ValueError("Нет одного точного рецепта")
    r = selected[0]
    if not draft and (r.get("approved") is not True or
                     not all(_text(r.get(k), 80 if k == "sign_language" else 512)
                             for k in ("review", "license", "sign_language"))):
        raise ValueError("Рецепт не проверен")
    if type(r.get("digit_sequence_approved")) is not bool:
        raise ValueError("Нужно отдельное решение о последовательности цифр")
    for name in ("head", "tail"):
        if (not isinstance(r.get(name), list) or len(r[name]) > 4 or
                not all(isinstance(i, str) and _ID.fullmatch(i) for i in r[name])):
            raise ValueError("Недопустимое начало/окончание фразы")
    for name, limit in (("digits", 10), ("whole_numbers", 256)):
        if not isinstance(r.get(name), dict) or len(r[name]) > limit:
            raise ValueError("Недопустимый список числовых компонентов")
        if any(not _ROUTE.fullmatch(n) or (name == "digits" and len(n) != 1) or
               not isinstance(i, str) or not _ID.fullmatch(i)
               for n, i in r[name].items()):
            raise ValueError("Некорректный номер или ссылка на компонент")
    if route in r["whole_numbers"]:
        # A reviewed number clip takes precedence. A broken or changed one is
        # not silently replaced with a different interpretation of that number.
        middle = [r["whole_numbers"][route]]
    elif r["digit_sequence_approved"] or draft:
        if not all(n in r["digits"] for n in route):
            raise ValueError("Недостающие цифры: " + ",".join(n for n in dict.fromkeys(route)
                                                           if n not in r["digits"]))
        middle = [r["digits"][n] for n in route]
    else:
        raise ValueError("Последовательность цифр не проверена")
    caption = r.get("caption_template", "")
    if not draft:
        if (not _text(caption, 480) or caption.count("{route}") != 1 or
                "{" in caption.replace("{route}", "") or "}" in caption.replace("{route}", "")):
            raise ValueError("Нужна точная подпись с одним {route}")
        caption = caption.replace("{route}", route)
    else:
        caption = "Частная репетиция. Не прямой эфир."
    return r, tuple(r["head"] + middle + r["tail"]), caption


def _component(root, row, *, draft=False):
    if (not isinstance(row, dict) or not isinstance(row.get("sha256"), str) or
            not _SHA.fullmatch(row["sha256"]) or not _text(row.get("video"),512)):
        raise ValueError("Недопустимый компонент")
    if not draft and (row.get("approved") is not True or not _text(row.get("license"),512)):
        raise ValueError("Нет проверки или права использования компонента")
    name = row["video"]
    path = Path(name)
    if ("\\" in name or ":" in name or path.is_absolute() or ".." in path.parts or
            path.suffix.lower() != ".mp4"):
        raise ValueError("Только локальные MP4 внутри пакета")
    p = root
    for part in path.parts:
        p = p / part
        if p.is_symlink():
            raise ValueError("Ссылки на компоненты запрещены")
    version = _stamp(p)
    if not version or not 0 < version[2] <= MAX_VIDEO_BYTES or not p.resolve(strict=True).is_relative_to(root):
        raise ValueError("Нет обычного локального компонента")
    with p.open("rb") as f:
        if f.read(12)[4:8] != b"ftyp":
            raise ValueError("Не MP4")
    if checksum(p) != row["sha256"] or _stamp(p) != version:
        raise ValueError("Компонент изменился")
    return p, version, row["sha256"]


def _plan(path, key, *, draft=False):
    data, stamp = _read_pack(path, draft=draft)
    recipe, ids, caption = _recipe(data, key, draft=draft)
    root = path.parent.resolve(strict=True)
    by_id = {}
    for i in dict.fromkeys(ids):
        if i not in data["components"]:
            raise ValueError("Нет компонента в манифесте")
        by_id[i] = _component(root, data["components"][i], draft=draft)
    # Include the exact reviewed recipe and byte identities, not trip IDs or
    # mutable filenames alone. Cache never crosses a stop/mode/phase binding.
    identity = ["floyd-local-video-v1", key, recipe, [by_id[i][2] for i in ids]]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, ensure_ascii=True,
                                      separators=(",", ":")).encode("ascii")).hexdigest()
    return recipe, caption, digest, tuple(by_id[i] for i in ids), stamp


def _private_dir(path):
    path.mkdir(mode=0o700,parents=True,exist_ok=True)
    s = path.lstat()
    if not stat.S_ISDIR(s.st_mode) or (os.name == "posix" and
            (s.st_uid != os.getuid() or s.st_mode & 0o077)):
        raise ValueError("Нужен собственный закрытый каталог видеокеша (0700)")


def _cancel(stop):
    if stop.is_set():
        raise RuntimeError("Сборка отменена")


def _encode_snapshot(parts, out, stop):
    # Decode only a hash-verified private copy, even if an operator is updating
    # the source tree concurrently. Drop audio streams with the shared encoder.
    with tempfile.TemporaryDirectory(prefix=".parts-", dir=out.parent) as temp:
        copies = {}
        for source, generation, digest in parts:
            _cancel(stop)
            if source in copies:
                continue
            target = Path(temp) / (str(len(copies)) + ".mp4")
            h = hashlib.sha256()
            with source.open("rb") as src, target.open("xb") as dst:
                if _stamp(source) != generation:
                    raise ValueError("Компонент заменён")
                remaining = generation[2]
                while remaining:
                    _cancel(stop)
                    chunk = src.read(min(remaining, 256*1024))
                    if not chunk:
                        raise ValueError("Компонент усечён")
                    remaining -= len(chunk)
                    h.update(chunk)
                    dst.write(chunk)
                if src.read(1) or _stamp(source) != generation or h.hexdigest() != digest:
                    raise ValueError("Компонент изменился во время копирования")
            copies[source] = target
        encode(tuple(copies[p] for p, _, _ in parts), out, stop_event=stop)


def _verify_cache(folder, digest):
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Недопустимый каталог кеша")
    metadata = folder / "result.json"
    video = folder / "clip.mp4"
    s = _stamp(metadata)
    v = _stamp(video)
    if not s or not 0 < s[2] <= 4096 or not v or not 0 < v[2] <= MAX_VIDEO_BYTES:
        raise ValueError("Кеш неполный")
    with metadata.open("rb") as stream:
        row = json.loads(stream.read(4097), object_pairs_hook=_unique)
    if (not isinstance(row, dict) or row.get("recipe_sha256") != digest or
            row.get("video_sha256") != checksum(video) or _stamp(metadata) != s or _stamp(video) != v):
        raise ValueError("Нарушена целостность кеша; очистите его при остановленном табло")
    return video, v


@dataclass(frozen=True)
class _Ready:
    clip: SignClip
    manifest_stamp: tuple
    files: tuple

    def current(self, stamp):
        return stamp == self.manifest_stamp and all(_stamp(path) == v for path, v in self.files)


def _build(path, cache, key, expected_stamp, stop):
    recipe, caption, digest, parts, stamp = _plan(path, key)
    if stamp != expected_stamp:
        raise ValueError("Манифест изменился")
    _cancel(stop)
    _private_dir(cache)
    folder = cache / digest
    if not folder.exists() and not folder.is_symlink():
        if sum(1 for _ in itertools.islice(cache.iterdir(), _MAX_CACHE)) >= _MAX_CACHE:
            raise ValueError("Кеш заполнен; очистите его при остановленном табло")
        with tempfile.TemporaryDirectory(prefix=".build-", dir=cache) as tmp:
            stage = Path(tmp) / "ready"
            stage.mkdir(mode=0o700)
            target = stage / "clip.mp4"
            _encode_snapshot(parts, target, stop)
            h = checksum(target)
            _cancel(stop)
            if _stamp(path) != stamp or any(_stamp(p) != v for p, v, _ in parts):
                raise ValueError("Рецепт или фрагмент изменился")
            target.chmod(0o400)
            _write_new(stage / "result.json", {"recipe_sha256":digest,"video_sha256":h})
            (stage / "result.json").chmod(0o400)
            try:
                os.rename(stage, folder)
            except OSError:
                # A second local process may have completed the same sequence.
                if not folder.is_dir() or folder.is_symlink():
                    raise
    video, video_stamp = _verify_cache(folder, digest)
    _cancel(stop)
    if _stamp(path) != stamp or any(_stamp(p) != v for p, v, _ in parts):
        raise ValueError("Рецепт или фрагмент изменился")
    clip = SignClip(video, caption, recipe["license"], recipe["sign_language"],key[-1])
    return _Ready(clip, stamp, tuple(dict.fromkeys((p,v) for p,v,_ in parts)) + ((video,video_stamp),))


class RuntimeSigns:
    """Single background job, no blocking decode/hash on the GUI thread."""
    def __init__(self, component_manifest, cache_dir):
        self.manifest = Path(component_manifest).absolute()
        self.cache = Path(cache_dir).absolute()
        self.worker = ThreadPoolExecutor(max_workers=1,thread_name_prefix="floyd-sign")
        self.job = None
        self.job_key = None
        self.stop = None
        self.ready = None
        self.ready_key = None
        self.failed_until = 0.0
        self.failed_key = None
        self.closed = False

    def request(self, state, now, *, stale_after=120, lang="ru"):
        """Return a ready clip or None, cancel outdated work, schedule on demand."""
        if self.closed:
            return None
        event = _next_event(state, now, stale_after)
        stamp = _stamp(self.manifest)
        desired = None
        if (event and lang in ("ru", "en") and stamp and _text(state.get("source"),512) and
                event["mode"] in MODES and event["mode"] != "unknown" and _ROUTE.fullmatch(event["route"])):
            desired = (_key(state["source"],state["stop_id"],event,lang),stamp)
        if self.job is not None:
            if self.job_key != desired:
                self.stop.set()
            if self.job.done():
                try:
                    result = self.job.result()
                except (ValueError,OSError,RuntimeError,UnicodeError,RecursionError,subprocess.SubprocessError):
                    if desired == self.job_key:
                        self.failed_key,self.failed_until = desired,time.monotonic()+_RETRY
                else:
                    if desired == self.job_key and not self.stop.is_set():
                        self.ready,self.ready_key = result,desired
                self.job = self.job_key = self.stop = None
        if desired is None:
            self.ready = self.ready_key = None
            return None
        if self.ready_key == desired and self.ready.current(stamp):
            return self.ready.clip
        self.ready = self.ready_key = None
        if self.job is None and (desired != self.failed_key or time.monotonic() >= self.failed_until):
            self.stop = threading.Event()
            self.job_key = desired
            self.job = self.worker.submit(_build,self.manifest,self.cache,desired[0],stamp,self.stop)
        return None

    def close(self, wait=False):
        if not self.closed:
            self.closed = True
            if self.stop is not None:
                self.stop.set()
            self.ready = self.ready_key = None
            self.worker.shutdown(wait=wait,cancel_futures=True)


def draft_legacy(archive, source, stop_id):
    """Inventory the exact old fragments; create an unapproved local manifest."""
    root = Path(archive).resolve(strict=True)
    if not _text(source,512) or not _text(stop_id,128):
        raise ValueError("Нужны источник и остановка")
    base = root / "temp_files" / "videos"
    if base.parent.is_symlink() or base.is_symlink() or not base.is_dir():
        raise ValueError("Нет локального архива temp_files/videos")
    components = {}
    digits = {}
    whole = {}
    def add(stem):
        p = _part(base,stem)
        components[stem] = {"video":str(p.relative_to(root)).replace(os.sep,"/"),
                            "sha256":checksum(p),"approved":False,"license":""}
        return stem
    for stem in ("trans","nah","near"):
        add(stem)
    for digit, stem in _DIGIT.items():
        if (base/(stem+".mp4")).exists():
            digits[digit] = add(stem)
    for n in range(2,5):
        for row in itertools.product(_DIGIT,repeat=n):
            number = "".join(row)
            stem = "".join(_DIGIT[c] for c in row)
            if (base/(stem+".mp4")).exists():
                if len(whole) >= 256 or len(components) >= 512:
                    raise ValueError("Слишком много компонентов в одном пакете")
                whole[number] = add(stem)
    recipe = {"source":source,"stop_id":stop_id,"language":"ru","mode":"bus",
              "kind":"approaching","routes":"numeric","head":["trans"],"tail":["nah","near"],
              "whole_numbers":whole,"digits":digits,"digit_sequence_approved":False,
              "approved":False,"review":"","license":"","sign_language":"РЖЯ",
              "caption_template":""}
    path = root/_DRAFT
    _write_new(path,{"schema":_SCHEMA,"draft":True,"components":components,"recipes":[recipe]})
    return {"draft":str(path),"digits":list(digits),"whole_numbers":list(whole),"approved":False}


def _mark_rehearsal(source, target):
    """Put the test status into the frames, not merely the filename."""
    engine = shutil.which("ffmpeg")
    if not engine:
        raise ValueError("Для репетиции нужен ffmpeg")
    vf=("pad=640:520:0:0:color=0x101917,"
        "drawtext=text='PRIVATE REHEARSAL - NOT LIVE':fontcolor=white:"
        "fontsize=20:x=(w-tw)/2:y=490")
    _process([engine,"-hide_banner","-loglevel","error","-nostdin","-threads","1",
              "-protocol_whitelist","file,pipe","-f","mov","-i",str(source),"-vf",vf,
              "-map","0:v:0","-an","-sn","-dn","-map_metadata","-1","-map_chapters","-1",
              "-threads","1","-c:v","libx264","-pix_fmt","yuv420p","-preset","veryfast",
              "-movflags","+faststart","-fs",str(MAX_VIDEO_BYTES),"-n",str(target)],
             deadline_seconds=120,stdout=subprocess.DEVNULL)


def rehearse(path,route,output):
    """Explicit local rehearsal from a draft. Never changes approvals or live state."""
    path,output = Path(path).absolute(),Path(output).absolute()
    if not isinstance(route,str) or not _ROUTE.fullmatch(route) or output.suffix.lower() != ".mp4":
        raise ValueError("Нужны точный маршрут и новый MP4")
    data,_ = _read_pack(path,draft=True)
    if len(data["recipes"]) != 1:
        raise ValueError("Для репетиции выберите один черновой рецепт")
    r = data["recipes"][0]
    key = tuple(r[k] for k in ("source","stop_id","language","mode","kind")) + (route,)
    _,_,digest,parts,stamp = _plan(path,key,draft=True)
    with tempfile.TemporaryDirectory(prefix=".private-rehearsal-",dir=output.parent) as tmp:
        target = Path(tmp)/"candidate.mp4"
        _encode_snapshot(parts,target,threading.Event())
        marked = Path(tmp)/"rehearsal.mp4"
        _mark_rehearsal(target,marked)
        if _stamp(path)!=stamp or any(_stamp(p)!=v for p,v,_ in parts):
            raise ValueError("Черновик или фрагмент изменился")
        os.link(marked,output)
    return {"rehearsal":"НЕ ПРЯМОЙ ЭФИР","live":False,"approved_by_preview":False,
            "route":route,"segments":len(parts),"sha256":checksum(output),
            "recipe_sha256":digest,"video":str(output)}


def main(argv=None):
    cli = argparse.ArgumentParser(description="Составные локальные жестовые видео FloydSystem")
    actions=cli.add_subparsers(dest="action",required=True)
    p=actions.add_parser("draft-legacy")
    p.add_argument("--archive",required=True,type=Path)
    p.add_argument("--source",required=True)
    p.add_argument("--stop-id",required=True)
    p=actions.add_parser("rehearse")
    p.add_argument("--components",required=True,type=Path)
    p.add_argument("--route",required=True)
    p.add_argument("--out",required=True,type=Path)
    a=cli.parse_args(argv)
    try:
        result=(draft_legacy(a.archive,a.source,a.stop_id) if a.action=="draft-legacy" else
                rehearse(a.components,a.route,a.out))
        print(json.dumps(result,ensure_ascii=False))
        return 0
    except (ValueError,OSError,RuntimeError,KeyError,UnicodeError,RecursionError,subprocess.SubprocessError) as e:
        print(f"FloydSystem: {e}",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
