"""Offline stop vicinity and station weather. No requests, geocoding or vehicle tracking."""
from __future__ import annotations

import json
import math
import os
import stat
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _load(path, limit):
    if path is None:
        return None
    try:
        path = Path(path)
        if path.is_symlink() or not stat.S_ISREG(path.stat().st_mode):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(path, flags), "rb") as file:
            item = os.fstat(file.fileno())
            if not stat.S_ISREG(item.st_mode) or not 1 <= item.st_size <= limit:
                return None
            raw = file.read(limit + 1)
        if len(raw) > limit:
            return None
        obj = json.loads(raw, object_pairs_hook=_pairs)
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        return None


def _text(x, max_len):
    return isinstance(x, str) and 0 < len(x) <= max_len and x.strip() == x and x.isprintable()


def _number(x, low, high):
    return type(x) in (float, int) and low <= x <= high and math.isfinite(x)


@dataclass(frozen=True)
class MapPoint:
    stop_id: str
    name: str
    lat: float
    lon: float


@dataclass(frozen=True)
class StationMap:
    origin: MapPoint
    nearby: tuple[MapPoint, ...]
    credit: str
    source_url: str
    licence: str
    date: str


def _point(raw):
    if not isinstance(raw, dict):
        return None
    key, label, lat, lon = (raw.get(k) for k in ("id", "name", "lat", "lon"))
    if (_text(key, 64) and _text(label, 96) and _number(lat, -85, 85)
            and _number(lon, -180, 180)):
        return MapPoint(key, label, lat, lon)
    return None


def offset_metres(origin, point):
    """Local east/north displacement; supports crossing 180°, not a walking distance."""
    east = ((point.lon - origin.lon + 180) % 360 - 180)
    east *= 111195 * math.cos(math.radians((point.lat + origin.lat) / 2))
    return east, (point.lat - origin.lat) * 111195


def read_station_map(path, provider, stop_id):
    """A reviewed locality manifest for this exact provider+stop, never a global default."""
    obj = _load(path, 16384)
    if not obj or obj.get("schema") != "floyd-stop-map/1" or obj.get("reviewed") is not True:
        return None
    if obj.get("provider") != provider:
        return None
    origin = _point(obj.get("stop"))
    nearby = obj.get("nearby")
    if not origin or origin.stop_id != stop_id or not isinstance(nearby, list) or not 1 <= len(nearby) <= 3:
        return None
    credit, url, licence, asof = (obj.get(k) for k in ("credit", "source_url", "licence", "as_of"))
    if not (_text(credit, 95) and _text(licence, 45) and _text(url, 512) and _text(asof, 10)):
        return None
    try:
        source = urlsplit(url)
        if not (source.scheme == "https" and source.hostname and not source.username and not source.password):
            return None
        if date.fromisoformat(asof).isoformat() != asof:
            return None
    except ValueError:
        return None
    seen = {stop_id}
    points = []
    for raw in nearby:
        point = _point(raw)
        if not point or point.stop_id in seen:
            return None
        distance = math.hypot(*offset_metres(origin, point))
        if not 1 <= distance <= 2000:
            return None
        seen.add(point.stop_id)
        points.append(point)
    return StationMap(origin, tuple(points), credit, url, licence, asof)


# WMO weather interpretation codes, as supplied by the station export.
_CONDITIONS = {
    0: "Ясно", 1: "Преимущественно ясно", 2: "Переменная облачность", 3: "Пасмурно",
    45: "Туман", 48: "Изморозевый туман",
    **dict.fromkeys((51, 53, 55), "Морось"), **dict.fromkeys((56, 57), "Ледяная морось"),
    **dict.fromkeys((61, 63, 65), "Дождь"), **dict.fromkeys((66, 67), "Ледяной дождь"),
    **dict.fromkeys((71, 73, 75), "Снег"), 77: "Снежные зёрна",
    **dict.fromkeys((80, 81, 82), "Ливень"), **dict.fromkeys((85, 86), "Снежный ливень"),
    95: "Гроза", 96: "Гроза с градом", 99: "Гроза с градом",
}


@dataclass(frozen=True)
class WeatherDetail:
    source: str
    age_minutes: int
    temperature: str
    details: tuple[str, ...]


def read_weather_detail(path, provider, stop_id, now):
    obj = _load(path, 4096)
    if not obj or obj.get("schema") != "floyd-station-weather/1":
        return None
    if obj.get("provider") != provider or obj.get("stop_id") != stop_id:
        return None
    stamp, temp, source = (obj.get(k) for k in ("observed_at", "temperature_c", "source"))
    if (type(stamp) is not int or not 0 <= now - stamp <= 3600 or not _number(temp, -90, 65)
            or not _text(source, 64)):
        return None
    facts = []
    code = obj.get("weather_code")
    if type(code) is int and code in _CONDITIONS:
        facts.append(_CONDITIONS[code])
    humidity = obj.get("relative_humidity_pct")
    if _number(humidity, 0, 100):
        facts.append(f"Влажность {humidity:.0f} %")
    wind = obj.get("wind_m_s")
    if _number(wind, 0, 120):
        facts.append(f"Ветер {wind:g} м/с")
    return WeatherDetail(source, int((now - stamp) // 60), f"{temp:+.0f} °C", tuple(facts))


def _draw_plot(draw, box, station):
    from .passenger_board import INK, SOFT, RULE, SIGNAL, BG, _font
    l, t, r, b = box
    draw.rounded_rectangle(box, radius=8, fill="#191d24", outline=RULE, width=2)
    offsets = [(0.0, 0.0)] + [offset_metres(station.origin, p) for p in station.nearby]
    xs, ys = zip(*offsets)
    dx, dy = max(xs)-min(xs), max(ys)-min(ys)
    # Marker and compass dimensions scale with the panel, not the legacy 1440 px raster.
    unit=max(0.8,min(1.7,min(r-l,b-t)/150))
    p=lambda n:max(1,round(n*unit))
    pad, compass = p(17), p(26)
    scale = min((r-l-2*pad-compass)/max(1,dx), (b-t-2*pad)/max(1,dy))
    cx, cy = (l+r-compass)/2, (t+b)/2
    midx, midy = (min(xs)+max(xs))/2, (min(ys)+max(ys))/2
    positions = [(round(cx+(x-midx)*scale),round(cy-(y-midy)*scale)) for x,y in offsets]
    draw.text((r-p(16),t+p(20)),"С",font=_font(p(14),True),anchor="mm",fill=SOFT)
    draw.polygon(((r-p(16),t+p(30)),(r-p(21),t+p(43)),(r-p(16),t+p(40)),(r-p(11),t+p(43))),fill=SOFT)
    # Real metre scale, not a suggestion that a walkable path connects the stops.
    choices = (10, 25, 50, 100, 200, 500, 1000)
    steps = [v for v in choices if p(20) <= v*scale <= min(p(90),(r-l)*.21)]
    if steps:
        length = steps[-1]
        x, y = l+p(12), b-p(10)
        end = x+round(length*scale)
        if all(not (x-p(14) <= px <= end+p(20) and y-p(35) <= py <= y+p(12)) for px,py in positions):
            draw.line((x,y,end,y), fill=SOFT, width=2)
            draw.line((x,y-4,x,y+1),fill=SOFT,width=2)
            draw.line((end,y-4,end,y+1),fill=SOFT,width=2)
            draw.text((x,y-p(8)),f"{length} м",font=_font(p(12),False),fill=SOFT,anchor="ls")
    # No connecting lines: distances are schematic, not roads, tracks or guidance.
    separation=min((math.hypot(ax-bx,ay-by) for i,(ax,ay) in enumerate(positions)
                    for bx,by in positions[i+1:]),default=p(34))
    radius=max(p(8),min(p(13),int(separation*.42)))
    for i, (x,y) in reversed(list(enumerate(positions))):
        fill = SIGNAL if i==0 else INK
        draw.ellipse((x-radius,y-radius,x+radius,y+radius),fill=fill,outline=BG,width=p(2))
        draw.text((x,y), "●" if i==0 else str(i),font=_font(max(10,min(p(14),radius+2)),True),fill=BG,anchor="mm")


def compose_context(image, station_map=None, detail=None, portrait=False):
    """Insert a subordinate strip above the footer; never paint in the signing/ETA bays."""
    if station_map is None and detail is None:
        return image
    from PIL import Image, ImageDraw
    from .passenger_board import BG, INK, SOFT, RULE, SIGNAL, _label
    w, h = image.size
    margin = 36 if portrait else 44
    cut = h - 78
    extra = (202 if portrait else 157) if station_map else 74
    if portrait and station_map and detail:
        extra += 73
    result = Image.new("RGB",(w,h+extra), BG)
    result.paste(image.crop((0,0,w,cut)), (0,0))
    result.paste(image.crop((0,cut,w,h)), (0,cut+extra))
    d = ImageDraw.Draw(result)
    if station_map:
        map_right = w-margin if portrait or not detail else int(w*.68)
        panel_width = map_right-margin
        plot_right = margin + int(panel_width*(.43 if portrait else .45))
        _label(d,(margin,cut+1,map_right,cut+33),"Остановки рядом",24,INK,True)
        ybottom = cut+extra-(73 if portrait and detail else 0)
        _draw_plot(d,(margin,cut+39,plot_right,ybottom-30),station_map)
        legend_x = plot_right+16
        rows = [("●",station_map.origin.name),*((str(i),p.name) for i,p in enumerate(station_map.nearby,1))]
        line_h = (ybottom-30-(cut+39))//len(rows)
        for i,(ident,name) in enumerate(rows):
            top = cut+39+i*line_h
            _label(d,(legend_x,top,legend_x+33,top+line_h),ident,20,SIGNAL if i==0 else SOFT,True)
            meta = "Здесь" if i==0 else f"{round(math.hypot(*offset_metres(station_map.origin,station_map.nearby[i-1]))/10)*10} м"
            _label(d,(legend_x+39,top,map_right-67,top+line_h),name,22,INK,i==0)
            _label(d,(map_right-65,top,map_right,top+line_h),meta,16,SOFT,False,"right")
        _label(d,(margin,ybottom-29,map_right,ybottom-2),
               f"Схема остановок · {station_map.credit} · {station_map.licence} · {station_map.date}",15,SOFT)
    if detail:
        if station_map and not portrait:
            x,y=int(w*.68)+34,cut+2
            d.line((x-15,y+4,x-15,cut+extra-12),fill=RULE,width=2)
            _label(d,(x,y,w-margin,y+36),"Погода у остановки",23,INK,True)
            _label(d,(x,y+40,w-margin,y+80),detail.temperature,33,SIGNAL,True)
            _label(d,(x,y+83,w-margin,y+113)," · ".join(detail.details),18,INK)
            _label(d,(x,y+117,w-margin,y+145),f"{detail.source} · {detail.age_minutes} мин назад",15,SOFT)
        else:
            y=cut+extra-71
            _label(d,(margin,y,w-margin,y+35), " · ".join((detail.temperature, *detail.details)),23,INK,True)
            _label(d,(margin,y+36,w-margin,y+65),f"Погода: {detail.source} · {detail.age_minutes} мин назад",16,SOFT)
    return result
