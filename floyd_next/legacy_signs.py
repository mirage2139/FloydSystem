"""Assemble the historical FloydNV sign clips offline; no dictionary scraping.

This is deterministic video assembly, not machine translation. New sequences
stay in a local review draft. Approved recordings play via passenger_sign.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from .accessibility import MAX_VIDEO_BYTES, _read_manifest
from .sign_pack import _write_new, checksum
from .state import CLOCK_SKEW, _text, _timestamp, read_state


_DIGIT = dict(zip("0123456789", ("z","o","tw","th","fo","fi","si","se","e","n")))
_STEMS = ("trans", "nah", "near")
_ROUTE = re.compile(r"[0-9]{1,4}\Z", re.ASCII)
_DRAFT = "floyd-sequences.draft.json"
_LIVE = "floyd-sequences.json"


class MissingSegment(ValueError):
    pass


def _part(base, stem):
    p = base / (stem + ".mp4")
    if p.is_symlink():
        raise ValueError(f"Недопустимая ссылка: {p.name}")
    if not p.exists():
        raise MissingSegment(p.name)
    s = p.stat()
    if not stat.S_ISREG(s.st_mode) or not 0 < s.st_size <= MAX_VIDEO_BYTES:
        raise ValueError(f"Недопустимое видео: {p.name}")
    with p.open("rb") as f:
        if f.read(12)[4:8] != b"ftyp":
            raise ValueError(f"Ожидался MP4: {p.name}")
    return p


def local_sequence(root, route):
    """Use one full-number asset if present, else one *exact* local clip per digit."""
    if not isinstance(route, str) or not _ROUTE.fullmatch(route):
        raise ValueError("Номер должен состоять из 1–4 цифр без исправлений")
    root = Path(root).resolve(strict=True)
    tmp, base = root / "temp_files", root / "temp_files" / "videos"
    if tmp.is_symlink() or base.is_symlink() or not base.is_dir():
        raise ValueError("Нет обычной локальной папки temp_files/videos")
    head, after, end = (_part(base, s) for s in _STEMS)
    try:
        middle = [_part(base, "".join(_DIGIT[c] for c in route))]
    except MissingSegment:
        middle = [_part(base, _DIGIT[c]) for c in route]
    return (head, *middle, after, end)


def _process(cmd, *, deadline_seconds, stop_event=None, stdout=None):
    """Cancel optional background jobs promptly, kill and reap local children."""
    end = time.monotonic() + deadline_seconds
    with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=stdout,
                          stderr=subprocess.DEVNULL) as proc:
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    raise RuntimeError("Сборка отменена")
                left = end - time.monotonic()
                if left <= 0:
                    raise subprocess.TimeoutExpired(cmd[0], deadline_seconds)
                try:
                    output, _ = proc.communicate(timeout=min(left, .1))
                    if proc.returncode:
                        raise subprocess.CalledProcessError(proc.returncode, cmd[0])
                    return output
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()


def _duration(path, *, stop_event=None):
    probe = shutil.which("ffprobe")
    if not probe:
        raise ValueError("Для проверки видео нужен ffprobe")
    raw = _process(
        [probe,"-v","error","-protocol_whitelist","file,pipe","-f","mov",
         "-select_streams","v:0","-show_entries","stream=width,height,duration",
         "-of","json","-i",str(path)], deadline_seconds=8,
        stdout=subprocess.PIPE, stop_event=stop_event)
    rows = json.loads(raw).get("streams", [])
    if len(rows) != 1:
        raise ValueError("Не найден видеопоток")
    w,h = rows[0].get("width"), rows[0].get("height")
    seconds = float(rows[0].get("duration") or 0)
    if (type(w) is not int or type(h) is not int or not 0 < w <= 4096 or
            not 0 < h <= 4096 or w*h > 9_000_000 or
            not math.isfinite(seconds) or not 0 < seconds <= 90):
        raise ValueError("Неожиданные размеры или длительность записи")
    return seconds


def encode(parts, output, *, stop_event=None):
    """Use video streams only. No audio, network access, subtitles or metadata."""
    engine = shutil.which("ffmpeg")
    if engine is None:
        raise ValueError("Для сборки нужен ffmpeg")
    lengths = {p:_duration(p, stop_event=stop_event) for p in set(parts)}
    total = sum(lengths[p] for p in parts)
    if total > 80:
        raise ValueError("Последовательность длиннее 80 секунд")
    cmd = [engine,"-hide_banner","-loglevel","error","-nostdin",
           "-filter_complex_threads","1"]
    for p in parts:
        cmd.extend(["-threads","1","-protocol_whitelist","file,pipe","-f","mov","-i",str(p)])
    filters = [f"[{i}:v:0]setpts=PTS-STARTPTS,fps=24,scale=640:480:force_original_aspect_ratio=decrease,"
               f"pad=640:480:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{i}]"
               for i in range(len(parts))]
    filters.append("".join(f"[v{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0[v]")
    cmd.extend(["-filter_complex",";".join(filters),"-map","[v]","-an","-sn","-dn",
                "-map_metadata","-1","-map_chapters","-1","-threads","1","-c:v","libx264",
                "-crf","20","-preset","veryfast","-pix_fmt","yuv420p","-movflags","+faststart",
                "-fs",str(MAX_VIDEO_BYTES),"-t","81","-n",str(output)])
    _process(cmd, deadline_seconds=120, stdout=subprocess.DEVNULL, stop_event=stop_event)
    if abs(_duration(output, stop_event=stop_event) - total) > 0.15 + len(parts)/24:
        raise ValueError("Собран не весь ролик")


def prepare(archive, output, source, stop_id, routes):
    if (not _text(source,512) or not _text(stop_id,128) or not routes or
            len(routes)>64 or len(set(routes))!=len(routes) or
            not all(isinstance(n,str) and _ROUTE.fullmatch(n) for n in routes)):
        raise ValueError("Нужны источник, остановка и 1–64 разных точных номера")
    output = Path(output)
    # Own the new directory, never overwrite someone else's pack. The only live
    # manifest is produced by a separate explicit review step.
    output.mkdir(mode=0o700,parents=False,exist_ok=False)
    rows, unavailable = [], {}
    for route in routes:
        try:
            parts = local_sequence(archive, route)
        except MissingSegment as e:
            unavailable[route] = str(e)
            continue
        name = f"bus-{route}.mp4"
        with tempfile.TemporaryDirectory(dir=output) as tmp:
            candidate = Path(tmp)/"candidate.mp4"
            encode(parts,candidate)
            digest=checksum(candidate)
            os.link(candidate,output/name)
        rows.append(dict(language="ru", sign_language="РЖЯ", mode="bus", source=source,
                         stop_id=stop_id, route=route, kind="approaching", video=name,
                         caption="", license="", approved=False, sha256=digest))
    _write_new(output/_DRAFT, dict(version=1, draft=True, entries=[], route_clips=rows))
    return {"found":[r["route"] for r in rows], "unavailable":unavailable, "draft":str(output/_DRAFT)}


def publish(output):
    root, data = _read_manifest(Path(output)/_DRAFT)
    rows = data.get("route_clips")
    if (data.get("draft") is not True or data["entries"] or
            not isinstance(rows,list) or not 1<=len(rows)<=64):
        raise ValueError("Нет записей для публикации")
    approved, seen = [], set()
    for r in rows:
        if not isinstance(r,dict) or type(r.get("approved")) is not bool:
            raise ValueError("Отсутствует решение о проверке")
        if not r["approved"]:
            continue
        route=r.get("route")
        if (not isinstance(route,str) or not _ROUTE.fullmatch(route) or
                r.get("mode")!="bus" or r.get("language")!="ru" or r.get("sign_language")!="РЖЯ" or
                r.get("video")!=f"bus-{route}.mp4" or
                r.get("kind") not in ("arriving","approaching") or
                not all(_text(r.get(k), 128 if k=="stop_id" else 512)
                        for k in ("source","stop_id","caption","license"))):
            raise ValueError("Проверьте точную привязку, подпись, фазу и право показа")
        key=(r["source"],r["stop_id"],route,r["kind"])
        if key in seen:
            raise ValueError("Неоднозначная запись")
        if checksum(_part(root,"bus-"+route))!=r.get("sha256"):
            raise ValueError("После проверки файл изменился")
        seen.add(key)
        approved.append(r)
    if not approved:
        raise ValueError("Нет одобренных последовательностей")
    _write_new(root/_LIVE,dict(version=1, entries=[],route_clips=approved))
    return {"manifest":str(root/_LIVE),"routes":[r["route"] for r in approved]}


def discover(path, source, stop_id, now):
    """Select numeric bus routes from one fresh local board; never infer its mode."""
    st = read_state(path)
    if (not st or st.get("status") != "live" or st.get("source") != source or
            st.get("stop_id") != stop_id or
            not all(_timestamp(st.get(k)) and now-120<=st[k]<=now+CLOCK_SKEW
                    for k in ("observed_at","checked_at"))):
        raise ValueError("Нет свежих данных именно для этой остановки")
    routes = list(dict.fromkeys(r["route"] for r in st["arrivals"] if
                  r.get("mode") == "bus" and r["realtime"] and r["arrival_at"] >= now
                  and _ROUTE.fullmatch(r["route"])))
    if not routes or len(routes)>64:
        raise ValueError("Ожидалось от 1 до 64 подтверждённых автобусных маршрутов")
    return routes


def main(argv=None):
    cli=argparse.ArgumentParser(description="Сборка местных жестовых видео из архива FloydNV")
    actions=cli.add_subparsers(dest="action",required=True)
    p=actions.add_parser("prepare"); p.add_argument("--archive",required=True,type=Path)
    p.add_argument("--out",required=True,type=Path); p.add_argument("--source",required=True)
    p.add_argument("--stop-id",required=True); selectors=p.add_mutually_exclusive_group(required=True)
    selectors.add_argument("--route",action="append"); selectors.add_argument("--from-state",type=Path)
    p=actions.add_parser("publish"); p.add_argument("--out",required=True,type=Path)
    a=cli.parse_args(argv)
    try:
        if a.action=="prepare":
            routes = a.route if a.route else discover(a.from_state,a.source,a.stop_id,int(time.time()))
            result=prepare(a.archive,a.out,a.source,a.stop_id,routes)
        else:
            result=publish(a.out)
        print(json.dumps(result,ensure_ascii=False)); return 0
    except (ValueError,OSError,subprocess.SubprocessError) as e:
        print(f"FloydSystem: {e}",file=sys.stderr); return 2


if __name__=="__main__":
    raise SystemExit(main())
