"""Private Saint Petersburg timetable preview using a public GTFS mirror.

This is NOT a source of current vehicle positions or real-time arrivals.
A new operator-confirmed calendar file and permission are needed for production.
"""
from __future__ import annotations

import argparse
from datetime import datetime, date, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

from . import kiosk
from .gtfs_schedule import find_platforms, _REVIEWED_ORGP, _PREVIEW_DAYS
from zoneinfo import ZoneInfo

METADATA="https://api.github.com/repos/deevroman/ru-gtfs/releases/tags/latest"
ASSET="https://github.com/deevroman/ru-gtfs/releases/download/latest/ru-spb-feed.zip"
CREDIT="СПб ГКУ «Организатор перевозок» · зеркало deevroman/ru-gtfs"
PLATFORMS={"1896":"автобусная платформа к пл. Мужества","3089":"противоположная автобусная платформа",
           "15632":"троллейбусная платформа к пл. Мужества","15639":"противоположная троллейбусная платформа"}
MAX_ASSET=80*1024*1024
MAX_META=256*1024


class _Redirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u=urlsplit(newurl)
        if (u.scheme!="https" or u.hostname not in ("github.com","api.github.com",
                "release-assets.githubusercontent.com","objects.githubusercontent.com",
                "github-releases.githubusercontent.com") or u.username or u.password):
            raise ValueError("unexpected mirror redirect")
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def _open(url, accept):
    return build_opener(_Redirect()).open(Request(url,headers={
        "Accept":accept,"User-Agent":"FloydSystem/1 (private timetable preview)",
        "Accept-Encoding":"identity"}),timeout=15)


def release_info(*, opener=_open):
    with opener(METADATA,"application/vnd.github+json") as response:
        raw=response.read(MAX_META+1)
    if len(raw)>MAX_META:
        raise ValueError("mirror metadata too large")
    release=json.loads(raw)
    assets=[a for a in release.get("assets",[]) if a.get("name")=="ru-spb-feed.zip"]
    if len(assets)!=1:
        raise ValueError("exact timetable archive not found")
    asset=assets[0]
    digest=asset.get("digest")
    size=asset.get("size")
    if (asset.get("browser_download_url")!=ASSET or not isinstance(digest,str)
         or not re.fullmatch(r"sha256:[0-9a-f]{64}",digest)
         or type(size) is not int or not 1<=size<=MAX_ASSET):
        raise ValueError("invalid mirror asset metadata")
    stamp=datetime.fromisoformat(asset["updated_at"].replace("Z","+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("mirror date missing timezone")
    return digest[7:],size,stamp.astimezone(ZoneInfo("Europe/Moscow")).date().isoformat()


def _digest(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size>MAX_ASSET:
        raise ValueError("not a bounded local timetable ZIP")
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def mirror_archive(directory, *, opener=_open):
    sha,size,as_of=release_info(opener=opener)
    directory=Path(directory)
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    if directory.is_symlink():
        raise ValueError("use a regular preview cache directory")
    path=directory/(sha+".zip")
    if path.exists():
        if path.stat().st_size!=size or _digest(path)!=sha:
            raise ValueError("existing mirror archive failed integrity check")
        return path,sha,as_of
    name=None
    try:
        h=hashlib.sha256()
        with tempfile.NamedTemporaryFile(dir=directory,delete=False) as out:
            name=out.name
            count=0
            with opener(ASSET,"application/zip") as response:
                while True:
                    block=response.read(65536)
                    if not block: break
                    count+=len(block)
                    if count>size or count>MAX_ASSET:
                        raise ValueError("mirror asset exceeds declared size")
                    h.update(block);out.write(block)
            if count!=size or h.hexdigest()!=sha:
                raise ValueError("mirror archive failed digest/size validation")
        os.replace(name,path)
        return path,sha,as_of
    finally:
        if name:
            Path(name).unlink(missing_ok=True)


def profile(archive,sha,as_of,stop_id):
    if stop_id not in PLATFORMS:
        raise ValueError("choose a reviewed platform from this stop complex")
    if _digest(archive)!=sha:
        raise ValueError("archive digest mismatch")
    rows=find_platforms(archive,coordinates=(59.99725,30.37220),radius_m=150)
    selected=[r for r in rows if r["stop_id"]==stop_id]
    if len(selected)!=1:
        raise ValueError("verified platform not found")
    row=selected[0]
    conf={"provider":"gtfsschedule:ru:spb","stop_id":stop_id,
          "gtfs_schedule":str(Path(archive).resolve()),"authorized_schedule":True,
          "attribution":CREDIT+" · "+as_of,
          "timezone":"Europe/Moscow","horizon_hours":6,
          "preliminary_orgp_calendar":{"as_of":as_of,"sha256":sha},
          "stop_name":row["name"],"lat":row["lat"],"lon":row["lon"]}
    return {"stops":[conf]}


def reviewed_preview(sha, as_of, *, today=None):
    if today is None:
        today=datetime.now(ZoneInfo("Europe/Moscow")).date()
    if _REVIEWED_ORGP.get(sha)!=as_of:
        raise ValueError("unreviewed mirror archive")
    start=date.fromisoformat(as_of)
    if not start<=today<=start+timedelta(days=_PREVIEW_DAYS):
        raise ValueError("reviewed timetable preview expired")


def main(argv=None):
    cli=argparse.ArgumentParser(description="Петербург: предварительное расписание, НЕ live-прогноз")
    cli.add_argument("--mirror-preview",action="store_true",required=True,
                     help="private evaluation of public timetable mirror; not authorized production redistribution")
    cli.add_argument("--stop-id",choices=PLATFORMS,default="1896")
    cli.add_argument("--state-dir",type=Path,default=Path(".floyd-state-spb"))
    cli.add_argument("--weather-noncommercial",action="store_true")
    cli.add_argument("--fullscreen",action="store_true")
    args=cli.parse_args(argv)
    try:
        args.state_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
        if args.state_dir.is_symlink():
            raise ValueError("use a regular preview state directory")
        archive,sha,as_of=mirror_archive(args.state_dir/"gtfs")
        reviewed_preview(sha,as_of)
        config=profile(archive,sha,as_of,args.stop_id)
        cfg=args.state_dir/(f"preview-{sha}-{args.stop_id}.json")
        content=json.dumps(config,ensure_ascii=False,indent=2).encode("utf-8")
        if cfg.exists():
            if cfg.is_symlink() or cfg.read_bytes()!=content:
                raise ValueError("preview configuration differs; do not overwrite")
        else:
            with cfg.open("xb") as out:out.write(content)
        print("ПРЕДВАРИТЕЛЬНОЕ РАСПИСАНИЕ · НЕ ПРОГНОЗ · "+PLATFORMS[args.stop_id],flush=True)
        ui=["--config",str(cfg),"--state-dir",str(args.state_dir),"--provider","gtfsschedule:ru:spb",
            "--stop-id",args.stop_id,"--timezone","Europe/Moscow"]
        if args.weather_noncommercial:ui.append("--weather-noncommercial")
        if not args.fullscreen:ui.append("--windowed")
        return kiosk.main(ui)
    except (OSError,ValueError,TypeError,KeyError):
        print("FloydSystem: зеркало расписания недоступно, устарело или не прошло проверку.",file=sys.stderr)
        return 2


if __name__=="__main__":
    raise SystemExit(main())
