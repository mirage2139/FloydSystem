"""Native passenger-display graphics. One stop per screen, no network or operator controls."""
from __future__ import annotations

import math
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from .state import CLOCK_SKEW, _timestamp

BG, INK, SOFT, RULE, SIGNAL = "#101917", "#f7f8f1", "#bccbc5", "#3b4b46", "#ffe072"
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
    info = {"name":name, "status":"unavailable", "rows":[], "modes":[], "credit":"",
            "time":datetime.fromtimestamp(now,zone).strftime("%H:%M")}
    if not state or state.get("stop_id") != stop_id:
        return info
    info["name"] = state.get("stop_name") or name
    info["credit"] = state.get("attribution","")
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
        else:
            value = datetime.fromtimestamp(row["arrival_at"],zone).strftime("%H:%M")
        info["rows"].append((row["route"],row["destination"],value,
                             "мин" if realtime else "по расписанию",realtime))
        info["modes"].append(mode_label(row.get("mode", "unknown")))
    return info


def _stop_sign(d,x,y):
    """Mode-neutral stop pole; a stop can serve more than just buses."""
    d.line((x+27,y+37,x+27,y+57),fill=SIGNAL,width=5)
    d.line((x+12,y+57,x+42,y+57),fill=SIGNAL,width=4)
    d.rounded_rectangle((x+5,y,x+49,y+39),radius=7,outline=SIGNAL,width=4)
    d.line((x+14,y+13,x+40,y+13),fill=SIGNAL,width=4)
    d.line((x+14,y+25,x+32,y+25),fill=SIGNAL,width=4)


def video_rect(portrait):
    return (60,679,740,895) if portrait else (980,226,1372,603)


def paste_frame(image, frame, portrait):
    from PIL import ImageOps
    x,y,r,b=video_rect(portrait)
    scaled=ImageOps.contain(frame,(r-x,b-y))
    image.paste(scaled,(x+(r-x-scaled.width)//2,y+(b-y-scaled.height)//2))


def render_board(data, *, portrait=False, clip_frame=None, caption="", temperature=None,
                 snapshot=False, video_ready=False):
    """Tk and the off-device PNG proof use identical pixels. Never draw pretend signs."""
    from PIL import Image, ImageDraw
    W,H=(800,1120) if portrait else (1440,810)
    image=Image.new("RGB",(W,H),BG)
    d=ImageDraw.Draw(image)
    margin=36 if portrait else 44
    d.rectangle((0,0,W,7),fill=SIGNAL)
    _stop_sign(d,margin,38)
    clock_box=(W-196,20,W-margin,111)
    _label(d,clock_box,data["time"],50,SIGNAL,True,"right")
    _label(d,(margin+75,23,W-222,56),"ОСТАНОВКА",21,SOFT,True)
    _label(d,(margin+73,55,W-218,119),data["name"],46,INK,True)
    if temperature is not None:
        _label(d,(W-190,94,W-margin,120),temperature,18,SOFT,False,"right")
    d.line((margin,140,W-margin,140),fill=RULE,width=2)
    left=margin; end=W-margin if portrait else 909
    _label(d,(left,152,end-210,204),"Ближайшие прибытия",32,INK,True)
    _label(d,(end-180,156,end,202),"Время",21,SOFT,False,"right")
    top=215; row_h=91 if portrait else 122
    for i,row in enumerate(data["rows"][:4]):
        y=top+i*row_h
        route,dest,value,note,_=row
        bw=113 if portrait else 136
        d.rounded_rectangle((left,y+11,left+bw,y+row_h-15),radius=6,
                            fill=SIGNAL if i==0 else "#23332c")
        _label(d,(left+11,y+10,left+bw-11,y+row_h-12),route,54 if i==0 else 47,
               BG if i==0 else INK,True)
        modes = data.get("modes", [])
        kind = modes[i] if i < len(modes) else MODE_LABELS["unknown"]
        if kind not in MODE_LABELS.values():
            kind = MODE_LABELS["unknown"]
        mode_bottom = y + (28 if portrait else 36)
        _label(d,(left+bw+18,y+5,end-147,mode_bottom),kind,17 if portrait else 21,SOFT)
        _label(d,(left+bw+18,mode_bottom,end-147,y+row_h-8),dest,32 if portrait else 37,INK,True,wrap=True)
        _label(d,(end-137,y+4,end,y+row_h-33),value,50 if portrait else 62,
               SIGNAL if i==0 else INK,True,"right")
        _label(d,(end-143,y+row_h-39,end,y+row_h-10),note,18,SOFT,False,"right")
        d.line((left,y+row_h,end,y+row_h),fill=RULE,width=2)
    if not data["rows"]:
        title={"live":"Пока нет рейсов","stale":"Прогноз устарел","unavailable":"Нет данных о прибытии"}[data["status"]]
        _label(d,(left,top+18,end,top+125),title,47,SIGNAL,True,wrap=True)
        _label(d,(left,top+131,end,top+201),"Время прибытия появится после обновления.",26,SOFT,wrap=True)

    # The right-hand/bottom bay is standard on the passenger screen, not an operator setting.
    sx,sy,ex,ey=(margin,610,W-margin,1005) if portrait else (956,157,W-margin,713)
    d.rectangle((sx,sy,ex,ey),fill="#1b2926")
    d.rectangle((sx,sy,sx+8,ey),fill=SIGNAL)
    _label(d,(sx+27,sy+17,ex-22,sy+58),"Жестовый язык",32,INK,True)
    rows = data["rows"]
    if clip_frame is not None or video_ready:
        if clip_frame is not None:
            paste_frame(image,clip_frame,portrait)
        _label(d,(sx+25,ey-105,ex-23,ey-12),caption,25,INK,wrap=True)
    else:
        _label(d,(sx+26,sy+64,ex-23,sy+116),"Видео перевода недоступно",23,SOFT,wrap=True)
        d.line((sx+27,sy+133,ex-24,sy+133),fill=RULE,width=2)
        _label(d,(sx+25,sy+150,ex-23,sy+192),"ТЕКСТ ОБЪЯВЛЕНИЯ",18,SIGNAL,True)
        if rows:
            route,dest,val,note,live=rows[0]
            modes=data.get("modes",[])
            kind=modes[0] if modes else MODE_LABELS["unknown"]
            prefix=kind if kind in MODE_LABELS.values() and kind!=MODE_LABELS["unknown"] else "Маршрут"
            text=f"{prefix} {route}. {dest}."
            when=(("Менее минуты" if val=="<1" else f"Через {val} мин") if live else f"По расписанию в {val}")
        else:
            text="Нет актуального объявления."
            when=""
        _label(d,(sx+25,sy+205,ex-23,ey-74),text,35,INK,True,wrap=True)
        _label(d,(sx+25,ey-66,ex-23,ey-17),when,25,SOFT)
    footer=H-62
    d.line((margin,footer-12,W-margin,footer-12),fill=RULE,width=2)
    brand="FLOYD SYSTEM"
    _label(d,(margin,footer,W-185,footer+43),
           ("Снимок табло  ·  " if snapshot else "")+data["credit"],16,SOFT,wrap=True)
    _label(d,(W-180,footer,W-margin,footer+43),brand,16,SOFT,True,"right")
    return image
