"""Native passenger-display graphics. One stop per screen, no network or operator controls."""
from __future__ import annotations

import math
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from .state import CLOCK_SKEW, _timestamp

BG, INK, SOFT, RULE, SIGNAL = "#111419", "#f4f6f8", "#bec5cd", "#353b44", "#f3d28b"
FONT_ROOT = Path("/usr/share/fonts/truetype/dejavu")
MODE_LABELS = {
    "bus": "Автобус", "tram": "Трамвай", "trolleybus": "Троллейбус",
    "metro": "Метро", "train": "Поезд", "ferry": "Паром",
    "unknown": "Вид транспорта не указан",
}


def mode_label(mode):
    # No route-number assumptions: different modes may share the same number.
    return MODE_LABELS.get(mode, MODE_LABELS["unknown"]) if isinstance(mode, str) else MODE_LABELS["unknown"]


@lru_cache(maxsize=180)
def _font(px, bold):
    from PIL import ImageFont
    suffix = "-Bold" if bold else ""
    for path in (f"DejaVuSans{suffix}.ttf", FONT_ROOT / f"DejaVuSans{suffix}.ttf",
                 "arialbd.ttf" if bold else "arial.ttf",
                 Path("/System/Library/Fonts/Supplemental") / ("Arial Bold.ttf" if bold else "Arial.ttf")):
        try:
            return ImageFont.truetype(str(path), px)
        except OSError:
            pass
    raise RuntimeError("Install a Cyrillic font: DejaVu Sans or Arial.")


def _label(draw, box, value, size, color=INK, bold=False, align="left", wrap=False):
    """Fit actual glyph bounds; keep the destination readable without adding ellipses prematurely."""
    x,y,r,b = box
    if r-x<5 or b-y<12:
        return
    size=max(10,int(size))
    value = " ".join(str(value).split())
    if not value:
        return
    for px in range(size, max(10, size//2)-1, -2):
        f = _font(px,bold)
        lines = [value]
        if wrap and f.getlength(value) > r-x:
            words = value.split()
            lines = [""]
            for w in words:
                candidate = (lines[-1]+" "+w).strip()
                if lines[-1] and f.getlength(candidate)>r-x:
                    lines.append(w)
                else:
                    lines[-1] = candidate
        if max(f.getlength(s) for s in lines) <= r-x and len(lines)*(px+4) <= b-y:
            break
    limit = max(1, (b-y)//(px+4))
    if len(lines)>limit:
        lines = lines[:limit]
        lines[-1] += "…"
    height = len(lines)*(px+4)
    for i, line in enumerate(lines):
        if f.getlength(line)>r-x:
            while line and f.getlength(line+"…")>r-x:
                line=line[:-1]
            line+="…"
        xx = r if align=="right" else x
        yy = y+(b-y-height)//2 + i*(px+4) + (px+4)//2
        draw.text((xx,yy), line, font=f, fill=color, anchor="rm" if align=="right" else "lm")


def board_data(state, stop_id, now, zone, *, stop_name=None, stale_after=120):
    """Use a validated checkpoint from read_state; never count down a stale/scheduled trip."""
    name = stop_name or f"Остановка {stop_id}"
    info = {"name":name, "status":"unavailable", "rows":[], "modes":[], "route_groups":{}, "frequency_rows":[], "frequency_modes":[], "credit":"", "preliminary":False,
            "time":datetime.fromtimestamp(now,zone).strftime("%H:%M")}
    if not state or state.get("stop_id") != stop_id:
        return info
    info["name"] = state.get("stop_name") or name
    info["credit"] = state.get("attribution","")
    info["preliminary"] = state.get("source")=="gtfsschedule:ru:spb" and "предварительное расписание" in info["credit"].lower()
    if state.get("status") == "unavailable":
        return info
    obs,check=state.get("observed_at"),state.get("checked_at")
    if state.get("status")!="live" or not all(_timestamp(t) and -CLOCK_SKEW<=now-t<=stale_after for t in (obs,check)) or obs>check+CLOCK_SKEW:
        info["status"]="stale"
        return info
    info["status"]="live"
    for row in sorted(state.get("arrivals",[]),key=lambda a:a["arrival_at"]):
        delta=row["arrival_at"]-now
        if delta<0:
            continue
        realtime=row["realtime"]
        if realtime:
            value = "<1" if delta < 60 else str(math.ceil(delta/60))
            note="мин"
        else:
            value = datetime.fromtimestamp(row["arrival_at"],zone).strftime("%H:%M")
            if row.get("schedule_approximate") is True:
                value="≈"+value
            note="по расписанию"
        info["rows"].append((row["route"],row["destination"],value,note,realtime))
        kind=mode_label(row.get("mode","unknown"))
        info["modes"].append(kind)
        group=info["route_groups"].setdefault(kind,[])
        if row["route"] not in group:
            group.append(row["route"])
    # Intervals describe a service window, not any individual vehicle.
    seen=set()
    for window in sorted(state.get("frequency_windows",[]),key=lambda w:(max(now,w["window_start"]),w["route"])):
        if window["window_end"]<=now:
            continue
        mode=mode_label(window["mode"])
        key=(window["route"],window["destination"],mode)
        if key in seen:
            continue
        seen.add(key)
        begin=datetime.fromtimestamp(window["window_start"],zone).strftime("%H:%M")
        end=datetime.fromtimestamp(window["window_end"],zone).strftime("%H:%M")
        minutes=math.ceil(window["headway_secs"]/60)
        info["frequency_rows"].append((window["route"],window["destination"],f"≈{minutes} мин",f"{begin}–{end}",False))
        info["frequency_modes"].append(mode)
        group=info["route_groups"].setdefault(mode,[])
        if window["route"] not in group:
            group.append(window["route"])
    return info


def append_route_catalog(image, data, portrait=False):
    """The historical grouped route list, separate from the four earliest ETAs.

    Only routes present in this fresh local source snapshot count. Never call
    it the complete station roster unless such a catalog has been received.
    """
    from PIL import Image, ImageDraw
    groups=data.get("route_groups",{})
    routes=sum(len(v) for v in groups.values())
    if routes<=4:
        return image  # The existing list already covers these route numbers.
    w,h=image.size
    margin=36 if portrait else 44
    cut=h-78
    extra=102 if portrait else 77
    result=Image.new("RGB",(w,h+extra),BG)
    result.paste(image.crop((0,0,w,cut)),(0,0))
    result.paste(image.crop((0,cut,w,h)),(0,cut+extra))
    d=ImageDraw.Draw(result)
    heading="Маршруты в расписании" if not any(row[4] for row in data["rows"]) else "Маршруты в полученных данных"
    _label(d,(margin,cut+1,w-margin,cut+31),heading,22,INK,True)
    items=[]
    for kind in MODE_LABELS.values():
        members=groups.get(kind,[])
        if not members:
            continue
        label="Тип не указан" if kind==MODE_LABELS["unknown"] else kind
        shown=members[:12]
        suffix=f" +{len(members)-len(shown)}" if len(members)>len(shown) else ""
        items.append(f"{label}: {', '.join(shown)}{suffix}")
    _label(d,(margin,cut+34,w-margin,cut+extra-9),"  ·  ".join(items),20,SOFT,wrap=True)
    return result


def append_frequency_catalog(image,data,portrait=False):
    """Show remaining frequency service distinctly from exact planned times."""
    rows=data.get("frequency_rows",[])
    first=0 if data["rows"] else 4  # Main panel already shows 4 if interval-only.
    rows=rows[first:first+8]
    if not rows:
        return image
    from PIL import Image,ImageDraw
    w,h=image.size
    margin=36 if portrait else 44
    cols=1 if portrait else 2
    line=45 if portrait else 38
    num=math.ceil(len(rows)/cols)
    extra=42+num*line+12
    cut=h-78
    out=Image.new("RGB",(w,h+extra),BG)
    out.paste(image.crop((0,0,w,cut)),(0,0))
    out.paste(image.crop((0,cut,w,h)),(0,cut+extra))
    d=ImageDraw.Draw(out)
    _label(d,(margin,cut+2,w-margin,cut+35),"Интервалы по расписанию · не прогноз",22,INK,True)
    width=(w-2*margin)//cols
    modes=data.get("frequency_modes",[])
    for i,(route,dest,interval,window,_) in enumerate(rows):
        col=i%cols
        x=margin+col*width
        y=cut+40+(i//cols)*line
        mode=modes[first+i] if first+i<len(modes) else "Транспорт"
        _label(d,(x,y,x+width-10,y+line-2),f"{mode} {route}: {interval} · {window} · {dest}",18,SOFT)
    return out



def video_rect(portrait, extent=None, data=None):
    """The frame belongs to the left-hand sign bay (below routes on portrait)."""
    from .passenger_layout import board_layout
    return board_layout(data or {"rows":[]},portrait,extent).video


def paste_frame(image, frame, portrait, data=None):
    from .passenger_layout import paste_frame as paste, board_layout
    paste(image,frame,board_layout(data or {"rows":[]},portrait,image.size))


def render_board(data, *, portrait=False, clip_frame=None, caption="", temperature=None,
                 snapshot=False, video_ready=False, extent=None, station_map=None,
                 weather_detail=None, raster=None):
    """The active kiosk and the PNG snapshot share a single composition."""
    from .passenger_layout import render
    return render(data,portrait=portrait,extent=extent,clip_frame=clip_frame,
                  caption=caption,temperature=temperature,snapshot=snapshot,
                  video_ready=video_ready,station_map=station_map,
                  weather_detail=weather_detail,raster=raster)
