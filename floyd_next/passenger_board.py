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


def _stop_sign(d,x,y):
    """Mode-neutral stop pole; a stop can serve more than just buses."""
    d.line((x+27,y+37,x+27,y+57),fill=SIGNAL,width=5)
    d.line((x+12,y+57,x+42,y+57),fill=SIGNAL,width=4)
    d.rounded_rectangle((x+5,y,x+49,y+39),radius=7,outline=SIGNAL,width=4)
    d.line((x+14,y+13,x+40,y+13),fill=SIGNAL,width=4)
    d.line((x+14,y+25,x+32,y+25),fill=SIGNAL,width=4)


def video_rect(portrait):
    return (60,635,740,895) if portrait else (980,181,1372,603)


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
    freq_rows=data.get("frequency_rows",[])
    interval_only=not data["rows"] and bool(freq_rows)
    displayed=freq_rows if interval_only else data["rows"]
    displayed_modes=data.get("frequency_modes",[]) if interval_only else data.get("modes",[])
    schedule_only=bool(data["rows"]) and not any(row[4] for row in data["rows"])
    heading=("Предварительное расписание" if data.get("preliminary") else
             "Интервальное расписание" if interval_only else "Прибытия по расписанию" if schedule_only else "Ближайшие прибытия")
    _label(d,(left,152,end-210,204),heading,32,INK,True)
    _label(d,(end-180,156,end,202),"Интервал" if interval_only else "Время",21,SOFT,False,"right")
    top=215; row_h=91 if portrait else 122
    for i,row in enumerate(displayed[:4]):
        y=top+i*row_h
        route,dest,value,note,_=row
        bw=113 if portrait else 136
        d.rounded_rectangle((left,y+11,left+bw,y+row_h-15),radius=6,
                            fill=SIGNAL if i==0 else "#23332c")
        _label(d,(left+11,y+10,left+bw-11,y+row_h-12),route,54 if i==0 else 47,
               BG if i==0 else INK,True)
        kind = displayed_modes[i] if i < len(displayed_modes) else MODE_LABELS["unknown"]
        if kind not in MODE_LABELS.values():
            kind = MODE_LABELS["unknown"]
        mode_bottom = y + (28 if portrait else 36)
        _label(d,(left+bw+18,y+5,end-147,mode_bottom),kind,17 if portrait else 21,SOFT)
        _label(d,(left+bw+18,mode_bottom,end-147,y+row_h-8),dest,32 if portrait else 37,INK,True,wrap=True)
        _label(d,(end-137,y+4,end,y+row_h-33),value,50 if portrait else 62,
               SIGNAL if i==0 else INK,True,"right")
        _label(d,(end-143,y+row_h-39,end,y+row_h-10),note,18,SOFT,False,"right")
        d.line((left,y+row_h,end,y+row_h),fill=RULE,width=2)
    if not displayed:
        title={"live":"Пока нет рейсов","stale":"Прогноз устарел","unavailable":"Нет данных о прибытии"}[data["status"]]
        _label(d,(left,top+18,end,top+125),title,47,SIGNAL,True,wrap=True)
        _label(d,(left,top+131,end,top+201),"Время прибытия появится после обновления.",26,SOFT,wrap=True)

    # The right-hand/bottom bay is standard on the passenger screen, not an operator setting.
    sx,sy,ex,ey=(margin,610,W-margin,1005) if portrait else (956,157,W-margin,713)
    d.rectangle((sx,sy,ex,ey),fill="#1b2926")
    d.rectangle((sx,sy,sx+8,ey),fill=SIGNAL)
    rows = data["rows"]
    if clip_frame is not None or video_ready:
        if clip_frame is not None:
            paste_frame(image,clip_frame,portrait)
        _label(d,(sx+25,ey-105,ex-23,ey-12),caption,25,INK,wrap=True)
    else:
        _label(d,(sx+26,sy+23,ex-23,sy+65),"Объявление",30,INK,True)
        d.line((sx+27,sy+84,ex-24,sy+84),fill=RULE,width=2)
        if rows:
            route,dest,val,note,live=rows[0]
            modes=data.get("modes",[])
            kind=modes[0] if modes else MODE_LABELS["unknown"]
            prefix=kind if kind in MODE_LABELS.values() and kind!=MODE_LABELS["unknown"] else "Маршрут"
            text=f"{prefix} {route}. {dest}."
            when=(("Менее минуты" if val=="<1" else f"Через {val} мин") if live else f"По расписанию {val}")
        elif interval_only:
            text="Движение по интервалам."
            when="Не время прибытия автобуса."
        else:
            text="Нет актуального объявления."
            when=""
        _label(d,(sx+25,sy+102,ex-23,ey-74),text,35,INK,True,wrap=True)
        _label(d,(sx+25,ey-66,ex-23,ey-17),when,25,SOFT)
    if data.get("preliminary"):
        _label(d,(sx+25,sy+68,ex-23,sy+84),"Календарь не подтверждён",16,SIGNAL,True)
    footer=H-62
    d.line((margin,footer-12,W-margin,footer-12),fill=RULE,width=2)
    brand="FLOYD SYSTEM"
    _label(d,(margin,footer,W-185,footer+43),
           ("Снимок табло  ·  " if snapshot else "")+data["credit"],16,SOFT,wrap=True)
    _label(d,(W-180,footer,W-margin,footer+43),brand,16,SOFT,True,"right")
    return image
