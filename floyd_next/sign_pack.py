"""Prepare and rehearse a local FloydNV RSL media pack. No network or live events."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

from .accessibility import MAX_VIDEO_BYTES, _read_manifest
from .state import _text


LEGACY = {"40":"foz.mp4", "93":"nth.mp4", "293":"twnth.mp4"}
DRAFT = "floyd-signs.draft.json"
PACK = "floyd-signs.json"


@lru_cache(maxsize=24)
def _digest(path, version):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        remaining = MAX_VIDEO_BYTES + 1
        while remaining:
            block = stream.read(min(remaining, 262144))
            if not block:
                break
            remaining -= len(block)
            digest.update(block)
        if not remaining:
            raise ValueError("Видео превышает допустимый размер")
    return digest.hexdigest()


def checksum(path):
    s = path.stat()
    if not stat.S_ISREG(s.st_mode) or not 0 < s.st_size <= MAX_VIDEO_BYTES:
        raise ValueError("Ожидался обычный видеофайл до 64 МиБ")
    return _digest(path, (s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns))


def _media(root, route):
    if route not in LEGACY:
        raise ValueError("Неизвестный маршрут")
    graph = root / "graph"
    p = graph / LEGACY[route]
    if graph.is_symlink() or p.is_symlink() or not p.is_file():
        raise ValueError(f"Нет локального файла для №{route}")
    if not 0 < p.stat().st_size <= MAX_VIDEO_BYTES:
        raise ValueError(f"Неподходящий размер для №{route}")
    with p.open("rb") as f:
        if f.read(12)[4:8] != b"ftyp":
            raise ValueError(f"Ожидался MP4 для №{route}")
    return p


def _write_new(path, value):
    # Publish only complete JSON. Never replace an approved pack or an edited draft.
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                     delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def draft(root, source, stop_id):
    root = Path(root).resolve(strict=True)
    if not _text(source,512) or not _text(stop_id,128):
        raise ValueError("Нужны источник и идентификатор остановки")
    rows = []
    missing = []
    for route, filename in LEGACY.items():
        p = root/"graph"/filename
        if not p.exists() and not p.is_symlink():
            missing.append(route)
            continue
        p = _media(root, route)
        rows.append(dict(language="ru", sign_language="РЖЯ", source=source,
                         stop_id=stop_id, route=route, kind="approaching",
                         video=f"graph/{filename}", caption="", license="", approved=False,
                         sha256=checksum(p)))
    if not rows:
        raise ValueError("Нет исходных роликов в graph/. Ничего не скачано.")
    _write_new(root/DRAFT, {"version":1,"draft":True,"entries":[],"route_clips":rows})
    return {"draft":str(root/DRAFT), "found":[r["route"] for r in rows], "missing":missing}


def publish(root):
    root = Path(root).resolve(strict=True)
    _, data = _read_manifest(root/DRAFT)
    rows = data.get("route_clips")
    if data.get("draft") is not True or data["entries"] or not isinstance(rows,list) or not 1 <= len(rows) <= len(LEGACY):
        raise ValueError("Неизвестный формат черновика")
    approved, seen = [], set()
    for r in rows:
        if not isinstance(r,dict) or type(r.get("approved")) is not bool:
            raise ValueError("Нужно явное решение по каждому ролику")
        if not r["approved"]:
            continue
        route = r.get("route")
        if not isinstance(route,str) or route not in LEGACY or route in seen:
            raise ValueError("Неизвестный или повторяющийся маршрут")
        seen.add(route)
        if (r.get("language") != "ru" or r.get("sign_language") != "РЖЯ"
                or r.get("kind") not in ("arriving","approaching")
                or r.get("video") != "graph/"+LEGACY[route]
                or not all(_text(r.get(k), 128 if k == "stop_id" else 512)
                           for k in ("source","stop_id","caption","license"))):
            raise ValueError(f"Для №{route} нужны точная привязка, перевод и основание показа")
        if checksum(_media(root,route)) != r.get("sha256"):
            raise ValueError(f"Видео №{route} изменилось после подготовки")
        approved.append(r)
    if not approved:
        raise ValueError("Ни один ролик не одобрен")
    _write_new(root/PACK, {"version":1, "entries":[], "route_clips":approved})
    return {"manifest":str(root/PACK), "routes":[r["route"] for r in approved]}


def rehearse(root, route, still=None):
    """Private technician preview, never a live interpretation or implicit approval."""
    import time
    from .passenger import SignPlayer
    from .passenger_board import BG, paste_frame, render_board
    from .passenger_sign import SignClip
    p = _media(Path(root).resolve(strict=True),route)
    if not shutil.which("ffmpeg"):
        raise ValueError("Для репетиции нужен локальный ffmpeg")
    caption = "Проверка записи; смысл перевода не подтверждён."
    data = {"name":"СТЕНД · НЕ В ЭФИРЕ", "time":"—", "status":"unavailable",
            "rows":[(route,"Проверка видеоролика","—","не прогноз",False)],
            "credit":"Локальная репетиция РЖЯ · расписание не используется"}
    base = render_board(data, video_ready=True, caption=caption)
    player = SignPlayer()
    try:
        player.choose(SignClip(p,caption,"","",route))
        deadline = time.monotonic() + 8
        frame = player.latest()
        while frame is None and player.proc and player.proc.poll() is None and time.monotonic() < deadline:
            time.sleep(.025)
            frame = player.latest()
        if frame is None:
            raise ValueError("Не удалось декодировать первый кадр")
        if still:
            paste_frame(base, frame, False, data)
            with Path(still).open("xb") as f:
                base.save(f, "PNG")
            return {"still":str(still), "live":False, "approved_by_preview":False}
        import tkinter as tk
        from PIL import Image, ImageTk
        window = tk.Tk()
        window.title("FloydSystem · Репетиция РЖЯ · Не в эфире")
        window.geometry("1100x630")
        view = tk.Label(window,bg=BG)
        view.pack(fill="both",expand=True)
        def paint():
            im = base.copy()
            current = player.latest()
            if current is None:
                window.destroy()
                return
            paste_frame(im,current,False,data)
            im.thumbnail((max(1,view.winfo_width()),max(1,view.winfo_height())),
                         Image.Resampling.BILINEAR)
            view.photo = ImageTk.PhotoImage(im)
            view.configure(image=view.photo)
            window.after(50,paint)
        window.bind("<Escape>",lambda event:window.destroy())
        window.after(60,paint)
        window.mainloop()
        return {"live":False,"approved_by_preview":False}
    finally:
        player.stop()


def main(argv=None):
    cli = argparse.ArgumentParser(description="Локальные видеоролики РЖЯ для табло FloydSystem")
    subs = cli.add_subparsers(dest="action",required=True)
    for name in ("draft","rehearse","publish"):
        p = subs.add_parser(name)
        p.add_argument("--root",type=Path,required=True, help="каталог с подпапкой graph")
        if name == "draft":
            p.add_argument("--source",required=True)
            p.add_argument("--stop-id",required=True)
        elif name == "rehearse":
            p.add_argument("--route",choices=LEGACY,required=True)
            p.add_argument("--still",type=Path,help="PNG одного кадра, без запуска окна")
    a=cli.parse_args(argv)
    try:
        if a.action=="draft":
            result=draft(a.root,a.source,a.stop_id)
        elif a.action=="publish":
            result=publish(a.root)
        else:
            result=rehearse(a.root,a.route,a.still)
        print(json.dumps(result,ensure_ascii=False))
        return 0
    except (ValueError,OSError,RuntimeError,ImportError,subprocess.SubprocessError) as e:
        print(f"FloydSystem: {e}",file=sys.stderr)
        return 2
    except Exception as e:
        if type(e).__name__=="TclError":
            print("FloydSystem: экран недоступен; для снимка используйте --still.",file=sys.stderr)
            return 2
        raise


if __name__=="__main__":
    raise SystemExit(main())
