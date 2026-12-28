"""Full-screen, local bus-stop appliance. No browser, web server, or operator menus."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import queue
import shutil
import stat
import subprocess
import sys
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .passenger_board import board_data, paste_frame, render_board
from .runner import state_path
from .state import read_state


class SignPlayer:
    """Decode a reviewed local file into this kiosk window. Never start a network player."""
    width, height = 432, 324
    def __init__(self):
        self.current = None
        self.proc = None
        self.frames = queue.Queue(1)
        self.frame = None
        self.failed_until = 0

    def stop(self):
        proc,self.proc = self.proc,None
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=2)
        self.frames = queue.Queue(1)
        self.frame = self.current = None

    def choose(self, clip):
        if clip == self.current and (clip is None or self.proc is not None and self.proc.poll() is None):
            return
        if clip is not None and clip == self.current and time.monotonic()<self.failed_until:
            self.frame = None
            return
        self.stop()
        self.current=clip
        self.failed_until=time.monotonic()+15
        if clip is None or not (engine:=shutil.which("ffmpeg")):
            return
        fmt={".mp4":"mov",".webm":"matroska"}.get(clip.path.suffix.lower())
        if not fmt:
            return
        size=f"{self.width}:{self.height}"
        vf=f"fps=20,scale={size}:force_original_aspect_ratio=decrease,pad={size}:(ow-iw)/2:(oh-ih)/2,setsar=1"
        try:
            self.proc=subprocess.Popen(
                [engine,"-hide_banner","-loglevel","error","-nostdin","-threads","1",
                 "-protocol_whitelist","file,pipe","-stream_loop","-1","-re","-f",fmt,"-i",str(clip.path),
                 "-map","0:v:0","-an","-sn","-dn","-vf",vf,"-pix_fmt","rgb24",
                 "-threads","1","-f","rawvideo","pipe:1"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            return
        threading.Thread(target=self._read,args=(self.proc.stdout,self.frames),daemon=True).start()

    def _read(self, stream, sink):
        n = self.width*self.height*3
        with stream:
            while len(buf:=stream.read(n)) == n:
                try:
                    sink.get_nowait()
                except queue.Empty:
                    pass
                sink.put_nowait(buf)

    def latest(self):
        if self.proc is None or self.proc.poll() is not None:
            self.frame=None
            return None
        try:
            buf=self.frames.get_nowait()
        except queue.Empty:
            return self.frame
        from PIL import Image
        self.frame=Image.frombytes("RGB",(self.width,self.height),buf)
        return self.frame


def weather(path,stop_id,now):
    """Optional co-located station reading, not a temperature inferred from an ETA feed."""
    if path is None:
        return None
    try:
        if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
            return None
        with path.open("rb") as src:
            buf=src.read(4097)
        if len(buf)>4096:
            return None
        w=json.loads(buf)
        if not isinstance(w,dict) or w.get("stop_id")!=stop_id or type(w.get("observed_at")) is not int or not 0<=now-w["observed_at"]<=3600:
            return None
        temp=w.get("temperature_c")
        if type(temp) in (float,int) and math.isfinite(temp) and -90<=temp<=65:
            return f"{temp:+.0f} °C"
    except (OSError,ValueError,TypeError,OverflowError,RecursionError):
        pass
    return None


def _model(args, now, zone):
    state=read_state(state_path(args.state_dir,args.stop_id,args.provider))
    data=board_data(state,args.stop_id,now,zone,stop_name=args.stop_name,stale_after=args.stale_after)
    clip=None
    if args.sign_manifest is not None and data["status"]=="live":
        from .passenger_sign import select_sign
        clip=select_sign(state,now,args.sign_manifest,lang="ru",stale_after=args.stale_after)
    return data,clip,weather(args.weather,args.stop_id,now)


def run(args):
    from PIL import Image
    zone=ZoneInfo(args.timezone) if args.timezone else None
    if args.snapshot:
        data,clip,temp=_model(args,int(time.time()),zone)
        # One still cannot demonstrate signing; render the board's real textual fallback.
        im=render_board(data,temperature=temp,portrait=args.portrait,snapshot=True)
        im.save(args.snapshot,format="PNG")
        return 0
    from PIL import ImageTk
    import tkinter as tk
    root=tk.Tk()
    root.title("FloydSystem · Табло остановки")
    root.configure(bg="#101917")
    root.attributes("-fullscreen",not args.windowed)
    if args.windowed:
        root.geometry("1000x600")
    else:
        root.configure(cursor="none")
    view=tk.Label(root,bg="#101917",borderwidth=0,highlightthickness=0)
    view.pack(fill="both",expand=True)
    player=SignPlayer()
    viewstate={"at":None,"clip":None,"last":None}
    def tick():
        now=int(time.time())
        if now!=viewstate["at"]:
            data,clip,temp=_model(args,now,zone)
            player.choose(clip)
            viewstate.update(at=now,data=data,clip=clip,temp=temp)
        frame=player.latest()
        w,h=max(1,view.winfo_width()),max(1,view.winfo_height())
        if w>=2 and h>=2:
            portrait=args.portrait or h>w
            data=viewstate["data"]
            clip=viewstate["clip"]
            base_key=(data,viewstate["temp"],clip,frame is not None,portrait)
            if base_key!=viewstate.get("base_key"):
                viewstate["base"]=render_board(data,portrait=portrait,video_ready=frame is not None,
                                               caption=clip.caption if clip else "",temperature=viewstate["temp"])
                viewstate["base_key"]=base_key
                viewstate["last"]=None
            key=(id(frame),w,h)
            if key!=viewstate["last"]:
                im=viewstate["base"].copy()
                if frame is not None:
                    paste_frame(im,frame,portrait)
                im.thumbnail((w,h),Image.Resampling.LANCZOS)
                if w>im.width and h>im.height:
                    scale=min(w/im.width,h/im.height)
                    im=im.resize((int(im.width*scale),int(im.height*scale)),Image.Resampling.BILINEAR)
                photo=ImageTk.PhotoImage(im)
                view.configure(image=photo)
                view.photo=photo
                viewstate["last"]=key
        root.after(45 if player.proc else 250,tick)
    root.bind("<Escape>",lambda event:root.destroy())
    try:
        root.after_idle(tick)
        root.mainloop()
    finally:
        player.stop()
    return 0


def main(argv=None):
    cli=argparse.ArgumentParser(description="Пассажирское табло одной остановки")
    cli.add_argument("--state-dir",required=True,type=Path)
    cli.add_argument("--stop-id",required=True)
    cli.add_argument("--stop-name",help="name to display before first local observation")
    cli.add_argument("--provider",default="foli")
    cli.add_argument("--timezone",help="station time zone (default: kiosk system time zone)")
    cli.add_argument("--sign-manifest",type=Path)
    cli.add_argument("--weather",type=Path,help="optional local station thermometer JSON")
    cli.add_argument("--stale-after",type=int,default=120)
    cli.add_argument("--windowed",action="store_true")
    cli.add_argument("--portrait",action="store_true")
    cli.add_argument("--snapshot",type=Path,help="write a PNG instead of opening the window")
    args=cli.parse_args(argv)
    if not 30<=args.stale_after<=3600:
        cli.error("--stale-after must be in 30..3600 seconds")
    try:
        return run(args)
    except (ImportError,RuntimeError,ValueError,OSError,ZoneInfoNotFoundError) as e:
        print(f"FloydSystem: {e}",file=sys.stderr)
        return 2
    except Exception as e:
        if type(e).__name__=="TclError":
            print("FloydSystem: display unavailable; use --snapshot for an offline preview.",file=sys.stderr)
            return 2
        raise


if __name__=="__main__":
    raise SystemExit(main())
