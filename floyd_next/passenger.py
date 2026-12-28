"""Full-screen, local bus-stop appliance. No browser, web server, or operator menus."""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .passenger_board import BG, board_data, render_board
from .passenger_layout import viewport_extent, board_layout, paste_frame
from .runner import state_path
from .state import read_state
from .passenger_voice import open_voice
from .station_context import _load, read_station_map, read_weather_detail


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


def weather(path,stop_id,now,provider=None):
    """Legacy station thermometer; never interpret an invalid v1 detail as legacy."""
    w=_load(path,4096)
    if not w or "schema" in w or ("provider" in w and w["provider"]!=provider):
        return None
    if w.get("stop_id")!=stop_id or type(w.get("observed_at")) is not int or not 0<=now-w["observed_at"]<=3600:
        return None
    temp=w.get("temperature_c")
    if type(temp) in (float,int) and -90<=temp<=65 and math.isfinite(temp):
        return f"{temp:+.0f} °C"
    return None

def _map_path(args):
    if args.station_map is not None:
        return args.station_map
    if (args.provider,args.stop_id)==("foli","4"):
        return Path(__file__).resolve().parents[1]/"examples/station-maps/foli-4.json"
    return None


def _model(args, now, zone, voice=None, runtime_signs=None):
    state=read_state(state_path(args.state_dir,args.stop_id,args.provider))
    if voice is not None:
        voice.tick(state, now, args.stale_after)
    data=board_data(state,args.stop_id,now,zone,stop_name=args.stop_name,stale_after=args.stale_after)
    clip=None
    if args.sign_manifest is not None and data["status"]=="live":
        from .passenger_sign import select_sign
        clip=select_sign(state,now,args.sign_manifest,lang="ru",stale_after=args.stale_after)
    if runtime_signs is not None:
        # A reviewed complete phrase has priority. The generator observes an
        # empty event if that clip wins or if the selected data are unavailable.
        event_state = state if clip is None and data["status"]=="live" else None
        try:
            generated = runtime_signs.request(event_state, now, stale_after=args.stale_after, lang="ru")
        except (OSError,ValueError,RuntimeError):
            generated = None
        if clip is None and event_state is not None:
            clip=generated
    from .weather_auto import weather_path
    weather_file = args.weather if args.weather is not None else weather_path(args.state_dir,args.provider,args.stop_id)
    detail=read_weather_detail(weather_file,args.provider,args.stop_id,now)
    temp=detail.temperature if detail else weather(weather_file,args.stop_id,now,args.provider)
    station_map=read_station_map(_map_path(args),args.provider,args.stop_id)
    return data,clip,temp,station_map,detail


def run(args):
    from PIL import Image
    zone=ZoneInfo(args.timezone) if args.timezone else None
    from .station_raster import load_raster
    raster=load_raster(args.station_raster,args.provider,args.stop_id) if args.station_raster else None
    if args.snapshot:
        data,clip,temp,station_map,detail=_model(args,int(time.time()),zone)
        # One still cannot demonstrate signing; render the board's real textual fallback.
        extent=tuple(args.snapshot_size) if args.snapshot_size else None
        portrait=args.portrait or (extent is not None and extent[1]>extent[0])
        render_extent=viewport_extent(*extent,portrait) if extent else None
        im=render_board(data,temperature=temp,portrait=portrait,snapshot=True,extent=render_extent,
                        station_map=station_map,weather_detail=detail,raster=raster)
        if extent and im.size!=extent:
            # Snapshots reproduce a regular monitor pixel-for-pixel after the
            # same responsive render; unusual ratios keep proportional margins.
            im.thumbnail(extent,Image.Resampling.LANCZOS)
            if im.size!=extent:
                scale=min(extent[0]/im.width,extent[1]/im.height)
                im=im.resize((round(im.width*scale),round(im.height*scale)),Image.Resampling.LANCZOS)
                result=Image.new("RGB",extent,BG)
                result.paste(im,((extent[0]-im.width)//2,(extent[1]-im.height)//2))
                im=result
        im.save(args.snapshot,format="PNG")
        return 0
    from PIL import ImageTk
    import tkinter as tk
    root=tk.Tk()
    root.title("FloydSystem · Табло остановки")
    root.configure(bg=BG)
    root.attributes("-fullscreen",not args.windowed)
    if args.windowed:
        root.geometry("1000x600")
    else:
        root.configure(cursor="none")
    view=tk.Label(root,bg=BG,borderwidth=0,highlightthickness=0)
    view.pack(fill="both",expand=True)
    player=SignPlayer()
    voice=open_voice(args)
    runtime_signs=None
    if args.sign_components is not None:
        from .runtime_signs import RuntimeSigns
        try:
            runtime_signs=RuntimeSigns(args.sign_components,args.sign_cache or args.state_dir/"sign-cache")
        except (OSError,ValueError,RuntimeError):
            print("FloydSystem: component sign pack unavailable; keeping text and reviewed complete clips.",file=sys.stderr)
    viewstate={"at":None,"clip":None,"last":None}
    def tick():
        now=int(time.time())
        if now!=viewstate["at"]:
            data,clip,temp,station_map,detail=_model(args,now,zone,voice,runtime_signs)
            player.choose(clip)
            viewstate.update(at=now,data=data,clip=clip,temp=temp,station_map=station_map,detail=detail)
        frame=player.latest()
        w,h=max(1,view.winfo_width()),max(1,view.winfo_height())
        if w>=2 and h>=2:
            portrait=args.portrait or h>w
            data=viewstate["data"]
            clip=viewstate["clip"]
            extent=viewport_extent(w,h,portrait)
            base_key=(data,viewstate["temp"],clip,frame is not None,portrait,extent,viewstate["station_map"],viewstate["detail"])
            if base_key!=viewstate.get("base_key"):
                viewstate["base"]=render_board(data,portrait=portrait,extent=extent,video_ready=frame is not None,
                                               caption=clip.caption if clip else "",temperature=viewstate["temp"],
                                               station_map=viewstate["station_map"],weather_detail=viewstate["detail"],raster=raster)
                viewstate["layout"]=board_layout(data,portrait,extent)
                viewstate["base_key"]=base_key
                viewstate["last"]=None
            key=(id(frame),w,h)
            if key!=viewstate["last"]:
                im=viewstate["base"].copy()
                if frame is not None:
                    paste_frame(im,frame,viewstate["layout"])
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
        try:
            player.stop()
        finally:
            try:
                if voice is not None:
                    voice.close()
            finally:
                if runtime_signs is not None:
                    runtime_signs.close(wait=False)
    return 0


def main(argv=None):
    cli=argparse.ArgumentParser(description="Пассажирское табло одной остановки")
    cli.add_argument("--state-dir",required=True,type=Path)
    cli.add_argument("--stop-id",required=True)
    cli.add_argument("--stop-name",help="name to display before first local observation")
    cli.add_argument("--provider",default="foli")
    cli.add_argument("--timezone",help="station time zone (default: kiosk system time zone)")
    cli.add_argument("--sign-manifest",type=Path)
    cli.add_argument("--sign-components",type=Path,help="reviewed component pack for automatic local video assembly")
    cli.add_argument("--sign-cache",type=Path,help="local generated video cache (default: state-dir/sign-cache)")
    cli.add_argument("--voice",choices=("off","ru","en","ru-en"),default="off")
    cli.add_argument("--voice-volume",type=int,default=60)
    cli.add_argument("--voice-eta",action="store_true",help="announce approximate minutes from the fresh prognosis in each language")
    cli.add_argument("--station-map",type=Path,help="optional reviewed local stop map")
    cli.add_argument("--station-raster",type=Path,help="optional approved local raster map manifest")
    cli.add_argument("--weather",type=Path,help="optional local station thermometer JSON")
    cli.add_argument("--stale-after",type=int,default=120)
    cli.add_argument("--windowed",action="store_true")
    cli.add_argument("--portrait",action="store_true")
    cli.add_argument("--snapshot",type=Path,help="write a PNG instead of opening the window")
    cli.add_argument("--snapshot-size",nargs=2,type=int,metavar=("WIDTH","HEIGHT"),help="optional exact PNG size")
    args=cli.parse_args(argv)
    if args.snapshot_size and (not args.snapshot or not all(360<=v<=3840 for v in args.snapshot_size)
                               or min(args.snapshot_size)/max(args.snapshot_size)<.4):
        cli.error("--snapshot-size needs --snapshot and a supported screen aspect (360..3840 px)")
    if args.voice_eta and args.voice=="off":
        cli.error("--voice-eta requires an enabled voice")
    if args.sign_cache and not args.sign_components:
        cli.error("--sign-cache requires --sign-components")
    if not 0<=args.voice_volume<=100:
        cli.error("--voice-volume must be in 0..100")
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
