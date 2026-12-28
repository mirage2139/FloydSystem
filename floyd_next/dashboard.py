"""Read-only, offline fleet view. State is read afresh for every page request."""
from __future__ import annotations

import html
import json
import os
import stat
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

_MAX_FILES = 128
_MAX_ENTRIES = 1024
_MAX_BYTES = 2 * 1024 * 1024
_MAX_TOTAL_BYTES = 32 * 1024 * 1024
_CLOCK_SKEW = 15
_MAX_ARRIVALS = 512
_MAX_ROWS = 8

_STYLE = """
:root {
    color-scheme: dark;
    --canvas:#101214; --surface:#181b1e; --surface-low:#141719; --raised:#202427;
    --text:#f4f6f7; --muted:#a9b0b7; --line:#353c42; --line-soft:#2a3035;
    --live:#a7e7bf; --stale:#ffd38b; --unavailable:#bfc7d1;
    --mono:ui-monospace,SFMono-Regular,Consolas,"Liberation Mono",monospace;
}
* { box-sizing:border-box; }
body {
    margin:0; background:var(--canvas); color:var(--text);
    font:1rem/1.5 system-ui,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
    min-width:0;
}
main,.topbar { max-width:1440px; margin-inline:auto; padding-inline:clamp(0.85rem,3vw,2.4rem); }
a { color:inherit; text-underline-offset:0.22em; }
a:focus-visible { outline:2px solid var(--live); outline-offset:4px; }
.skip-link { position:absolute; top:-100px; left:1rem; z-index:2; padding:.7rem 1rem;
    color:var(--canvas); background:var(--live); border-radius:6px; font-weight:700; }
.skip-link:focus { top:0.5rem; }
p,h1,h2,h3,h4,dl,dd { margin:0; }
h1,h2,h3,h4 { line-height:1.2; text-wrap:balance; overflow-wrap:anywhere; }
small,.muted { color:var(--muted); }
.site-header { border-bottom:1px solid var(--line-soft); background:var(--surface-low); }
.topbar { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between;
    gap:0.85rem 1.5rem; min-height:72px; padding-block:0.8rem; }
.brand { display:flex; align-items:center; min-width:0; gap:0.75rem; }
.brand-mark {
    flex:none; width:38px; height:38px; display:grid; place-items:center;
    border-radius:9px; background:var(--live); color:#15281d;
    font:800 1.3rem/1 var(--mono); letter-spacing:-.08em;
}
.brand-copy { min-width:0; }
.brand-name { display:block; font-size:0.9rem; font-weight:780; letter-spacing:0.1em; }
.brand-subtitle { display:block; color:var(--muted); font-size:.72rem; }
.top-actions { display:flex; align-items:center; gap:0.8rem; flex-wrap:wrap; }
.local-label { font-size:0.78rem; color:var(--muted); display:flex; gap:0.45rem; align-items:center; }
.local-label::before { content:""; width:7px; height:7px; flex:none; border:1px solid var(--muted); border-radius:50%; }
.refresh {
    display:inline-flex; gap:.6rem; align-items:center; justify-content:center;
    min-height:44px; padding:.55rem .95rem; border-radius:8px;
    background:var(--raised); border:1px solid var(--line); font-size:.84rem;
    font-weight:660; text-decoration:none;
}
.refresh:hover { background:#283034; border-color:var(--live); }
.refresh-icon { color:var(--live); font:1.2rem/1 var(--mono); }
main { padding-top:clamp(1.3rem,3vw,2.4rem); padding-bottom:1.25rem; }
.page-intro { display:flex; align-items:flex-end; justify-content:space-between;
    flex-wrap:wrap; gap:1rem 2rem; margin-bottom:1.6rem; }
.eyebrow { color:var(--muted); font-size:.72rem; font-weight:750; letter-spacing:.13em; text-transform:uppercase; }
h1 { margin:.4rem 0 .45rem; font-size:clamp(1.8rem,3.8vw,3rem); font-weight:680; letter-spacing:-.045em; }
.intro-copy > .muted { font-size:.9rem; max-width:48rem; }
.page-clock { display:grid; gap:.22rem; padding:.2rem 0; }
.page-clock .muted { font-size:.75rem; }
.clock-value { color:var(--text); font:600 .85rem/1.4 var(--mono); overflow-wrap:anywhere; }
.overview { border-radius:14px; background:var(--surface); padding:1.15rem; 
    box-shadow:inset 0 0 0 1px var(--line-soft); margin-bottom:1.8rem; }
.overview-heading { display:flex; flex-wrap:wrap; gap:.55rem 1rem; justify-content:space-between; align-items:center; }
.overview h2,.section-title { font-size:1.15rem; font-weight:670; letter-spacing:-.015em; }
.coverage-label { font-size:.8rem; color:var(--muted); }
.metrics { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:1px; 
    background:var(--line-soft); border:1px solid var(--line-soft); border-radius:10px;
    overflow:hidden; margin-block:1rem .85rem; }
.metric { background:var(--surface-low); padding:.8rem 1rem; min-width:0; }
.metric dt { display:flex; align-items:center; gap:.5rem; color:var(--muted); font-size:.78rem;
    line-height:1.35; min-height:1.5em; overflow-wrap:anywhere; }
.metric dd { font:600 clamp(1.6rem,3.8vw,2.5rem)/1.15 var(--mono); margin-top:.4rem; }
.metric .dot,.badge::before { width:7px; height:7px; flex:none; border-radius:50%; background:currentColor; }
.metric--live dd,.metric--live .dot { color:var(--live); }
.metric--stale dd,.metric--stale .dot { color:var(--stale); }
.metric--unavailable dd,.metric--unavailable .dot { color:var(--unavailable); }
.coverage { display:flex; flex-wrap:wrap; gap:.55rem 1rem; align-items:center; }
.coverage-track { display:flex; min-width:min(100%,7rem); flex:1 1 11rem; height:6px; overflow:hidden;
    border-radius:999px; background:var(--line-soft); gap:2px; }
.coverage-track .live { background:var(--live); }
.coverage-track .stale { background:var(--stale); }
.coverage-track .unavailable { background:var(--unavailable); }
.coverage-note { color:var(--muted); font-size:.75rem; }
.part-warning { margin-bottom:1.3rem; padding:.8rem 1rem; background:#28231b;
    color:var(--stale); border-left:3px solid var(--stale); border-radius:0 8px 8px 0; font-size:.87rem; }
.section-head { display:flex; flex-wrap:wrap; align-items:baseline; justify-content:space-between;
    gap:.4rem 1rem; margin-bottom:.9rem; }
.section-subtitle { color:var(--muted); font-size:.79rem; }
.station-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,25rem),1fr));
    align-items:start; gap:1rem; }
.station-grid--single { grid-template-columns:minmax(0,50rem); }
.station { min-width:0; overflow-wrap:anywhere; border-radius:13px;
    background:var(--surface); box-shadow:inset 0 0 0 1px var(--line-soft);
    border-top:3px solid var(--station-color); padding:1.1rem; }
.station--live { --station-color:var(--live); }
.station--stale { --station-color:var(--stale); }
.station--unavailable { --station-color:#69727c; }
.station-head { display:flex; align-items:flex-start; justify-content:space-between; gap:.6rem 1rem; flex-wrap:wrap; }
.station-title { flex:1 1 9rem; min-width:0; }
.station-id { display:block; color:var(--muted); font:500 .72rem/1.4 var(--mono); margin-bottom:.35rem; }
.station h3 { font-weight:680; font-size:clamp(1.12rem,2vw,1.4rem); letter-spacing:-.025em; }
.badge { display:inline-flex; align-items:center; gap:.45rem; flex:none; border-radius:6px;
    padding:.3rem .6rem; font-size:.76rem; font-weight:710; color:var(--muted); background:var(--raised); }
.badge::before { content:""; }
.badge.live { background:#20382c; color:var(--live); }
.badge.stale { background:#382f21; color:var(--stale); }
.badge.unavailable { background:#292d33; color:var(--unavailable); }
.station-times { margin-top:.85rem; display:grid; grid-template-columns:repeat(2,minmax(0,1fr));
    gap:.6rem 1rem; padding:.75rem .8rem; background:var(--surface-low); border-radius:8px; }
.station-times dt { font-size:.72rem; color:var(--muted); margin-bottom:.25rem; }
.station-times dd { font:500 .75rem/1.5 var(--mono); color:var(--text); overflow-wrap:anywhere; }
.state-box { margin-top:1rem; padding:.9rem; border-radius:8px; background:var(--surface-low); }
.state-box strong { display:block; font-size:.91rem; font-weight:680; }
.state-box p { color:var(--muted); font-size:.82rem; margin-top:.35rem; }
.stale-note { border-left:3px solid var(--stale); background:#26221b; }
.stale-note strong { color:var(--stale); }
.departure-heading { display:flex; flex-wrap:wrap; align-items:baseline; justify-content:space-between;
    gap:.35rem .7rem; margin-top:1.15rem; }
.departure-heading h4,.hints-heading { font-size:.9rem; font-weight:700; }
.table-labels,.arrival-row { display:grid; grid-template-columns:minmax(2.6rem,3.5rem) minmax(0,1fr) minmax(0,auto);
    align-items:center; gap:.7rem; }
.table-labels { margin-top:.8rem; color:var(--muted); font-size:.68rem; padding-bottom:.5rem; }
.table-labels span:last-child { text-align:right; }
.arrivals { margin:0; padding:0; list-style:none; }
.arrival-row { min-height:61px; border-top:1px solid var(--line-soft); padding:.65rem 0; }
.route-pill { display:grid; place-items:center; min-height:36px; border-radius:7px; padding:.3rem .15rem;
    background:var(--raised); border:1px solid var(--line); color:var(--text);
    font:650 .91rem/1.35 var(--mono); overflow-wrap:anywhere; text-align:center; }
.destination { min-width:0; overflow-wrap:anywhere; font-size:.9rem; line-height:1.3; font-weight:570; }
.origin { display:block; margin-top:.25rem; color:var(--muted); font-size:.71rem; line-height:1.4; font-weight:450; }
.eta { text-align:right; color:var(--live); font:650 clamp(1.04rem,1.7vw,1.3rem)/1.3 var(--mono);
    overflow-wrap:anywhere; max-width:7rem; }
.history-time { text-align:right; color:var(--muted); font:500 .76rem/1.55 var(--mono);
    max-width:8.5rem; overflow-wrap:anywhere; }
.hints { margin:.5rem 0 0; padding:0 0 0 1.2rem; font-size:.81rem; color:var(--live); }
.hints-heading { margin-top:.8rem; color:var(--text); }
.hints li + li { margin-top:.35rem; }
.station-foot { display:flex; align-items:baseline; flex-wrap:wrap; justify-content:space-between;
    gap:.35rem 1rem; border-top:1px solid var(--line-soft); padding-top:.7rem; margin-top:.9rem; }
.station-foot small { font-size:.69rem; }
.empty { border-radius:13px; padding:clamp(1rem,4vw,2rem); background:var(--surface);
    color:var(--muted); box-shadow:inset 0 0 0 1px var(--line-soft); }
.empty strong { display:block; color:var(--text); font-size:1.05rem; margin-bottom:.4rem; }
.footer { display:flex; justify-content:space-between; flex-wrap:wrap; gap:.7rem 1.5rem; 
    border-top:1px solid var(--line-soft); margin-top:1.85rem; padding-top:1rem; }
.footer small { font-size:.75rem; }
@media(max-width:620px) {
    .metrics { grid-template-columns:repeat(2,minmax(0,1fr)); }
    .overview,.station { padding:.9rem; }
    .metric { padding:.7rem .75rem; }
    .page-intro { align-items:flex-start; gap:.8rem; }
    .section-head { align-items:flex-start; }
}
@media(max-width:380px) {
    .top-actions { width:100%; justify-content:space-between; gap:.45rem; }
    .table-labels,.arrival-row { gap:.45rem; grid-template-columns:minmax(2.3rem,2.7rem) minmax(0,1fr) minmax(0,auto); }
    .station--stale .table-labels span:last-child { display:none; }
    .station--stale .arrival-row { grid-template-columns:minmax(2.3rem,2.7rem) minmax(0,1fr); align-items:start; }
    .history-time { grid-column:2; text-align:left; max-width:none; }
    .station-times { padding:.65rem; gap:.55rem; }
    .eta { max-width:5rem; }
}
@media(prefers-reduced-motion:reduce) { * { scroll-behavior:auto !important; } }
"""


def _text(value: object, size: int = 128) -> str:
    if not isinstance(value, str):
        return ""
    # No control characters in visible labels, including direction overrides.
    return html.escape(" ".join("".join(c if c.isprintable() else " " for c in value[:size]).split()))


def _epoch(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 253402300799 else None


def _utc(value: int) -> str:
    stamp = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=value)
    return stamp.strftime("%d.%m.%Y %H:%M:%S UTC")


def _state_status(s: dict, now: int, stale_after: int) -> str:
    """Single effective status shared by the counts and cards."""
    observed = _epoch(s.get("observed_at"))
    state = s.get("status")
    if (observed is None or observed > now + _CLOCK_SKEW
            or state not in ("live", "stale") or not isinstance(s.get("arrivals"), list)):
        return "unavailable"
    if now - observed > stale_after:
        return "stale"
    return state


_STATUS_LABELS = {"live":"Актуально", "stale":"Устарело", "unavailable":"Нет данных"}


def _time_label(value: int | None, now: int) -> str:
    return _utc(value) if value is not None and value <= now + _CLOCK_SKEW else "—"


def _station(s: dict, now: int, stale_after: int) -> str:
    observed = _epoch(s.get("observed_at"))
    checked = _epoch(s.get("checked_at"))
    state = _state_status(s, now, stale_after)
    stop_id = _text(s.get("stop_id")) or "—"
    name = _text(s.get("stop_name")) or stop_id
    chunks = [f'<article class="station station--{state}"><header class="station-head">'
              f'<div class="station-title"><span class="station-id">Остановка · {stop_id}</span>'
              f'<h3>{name}</h3></div><span class="badge {state}">{_STATUS_LABELS[state]}</span></header>'
              f'<dl class="station-times"><div><dt>Данные на</dt><dd>{_time_label(observed, now)}</dd></div>'
              f'<div><dt>Проверка:</dt><dd>{_time_label(checked, now)}</dd></div></dl>']
    if state == "unavailable":
        chunks.append('<div class="state-box"><strong>Прогноз недоступен.</strong>'
                      '<p>Нет подтверждённых данных для отображения.</p></div>')
    else:
        historic = state == "stale"
        if historic:
            chunks.append('<div class="state-box stale-note"><strong>Свежих данных нет.</strong>'
                          '<p>Последний сохранённый снимок — не текущий прогноз и не подтверждение прибытия.</p></div>')
        raw = s["arrivals"]
        upcoming = []
        partial = len(raw) > _MAX_ARRIVALS
        for item in raw[:_MAX_ARRIVALS]:
            if not isinstance(item, dict):
                partial = True
                continue
            at = _epoch(item.get("arrival_at"))
            if at is None:
                partial = True
                continue
            if not historic and at < now:
                continue
            route, dest = _text(item.get("route")), _text(item.get("destination"))
            if route or dest:
                upcoming.append((at, route, dest, item.get("realtime") is True,
                                 item.get("schedule_approximate") is True))
            else:
                partial = True
        if upcoming:
            heading = ("Время в сохранённом снимке" if historic else
                       "Ближайшие прибытия" if any(r[3] for r in upcoming) else "Прибытия по расписанию")
            time_heading = "Время снимка" if historic else "Прибытие"
            shown = min(len(upcoming), _MAX_ROWS)
            chunks.append(f'<div class="departure-heading"><h4>{heading}</h4>'
                          f'<span class="section-subtitle">{shown} из {len(upcoming)} записей</span></div>'
                          f'<div class="table-labels" aria-hidden="true"><span>Маршрут</span>'
                          f'<span>Направление</span><span>{time_heading}</span></div><ol class="arrivals">')
            for at, route, dest, realtime, approximate in sorted(upcoming)[:_MAX_ROWS]:
                if historic:
                    time_label = _utc(at)
                    time_class = "history-time"
                    origin = "Было в прогнозе транспорта" if realtime else "Было по расписанию"
                elif realtime:
                    mins = (at - now + 59) // 60
                    time_label = "Сейчас" if not mins else f"{mins} мин"
                    time_class = "eta"
                    origin = "По данным транспорта"
                else:
                    time_label = ("≈ " if approximate else "") + _utc(at)
                    time_class = "history-time"
                    origin = "По расписанию"
                chunks.append(f'<li class="arrival-row"><span class="route-pill">{route or "—"}</span>'
                              f'<span class="destination">{dest or "Направление не указано"}'
                              f'<small class="origin">{origin}</small></span>'
                              f'<span class="{time_class}">{time_label}</span></li>')
            chunks.append('</ol>')
        else:
            if partial:
                label = "Нет записей, которые удалось показать."
            elif historic:
                label = "В сохранённом снимке нет прибытий."
            else:
                label = "Нет предстоящих прибытий в данных."
            chunks.append(f'<div class="state-box"><strong>{label}</strong></div>')
        if partial:
            chunks.append('<p class="section-subtitle">Часть записей не показана.</p>')
        hints = []
        events = s.get("announcements") if not historic else None
        if isinstance(events, list):
            for event in events[:8]:
                if not isinstance(event, dict):
                    continue
                kind = event.get("kind")
                if kind not in ("arriving", "approaching"):
                    continue
                at = _epoch(event.get("arrival_at"))
                route = _text(event.get("route"))
                dest = _text(event.get("destination"))
                # Only current, realtime rows may assert that a vehicle is arriving.
                if not any(row[:4] == (at,route,dest,True) for row in upcoming):
                    continue
                verb = "Прибывает" if kind == "arriving" else "Приближается"
                message = f'<li>{verb}: {" · ".join(x for x in (route, dest) if x)}</li>'
                if message not in hints:
                    hints.append(message)
        if hints:
            chunks.extend(['<h4 class="hints-heading">Объявления</h4><ul class="hints">', *hints, '</ul>'])
    attribution = _text(s.get("attribution"), 200)
    chunks.append('<div class="station-foot"><small>Локальный снимок</small>')
    if s.get("source") == "foli" and s.get("attribution") == "© Föli / CC BY 4.0":
        chunks.append('<small><a href="https://data.foli.fi/" rel="noreferrer">© Föli</a>'
                      ' / <a href="https://creativecommons.org/licenses/by/4.0/" rel="noreferrer">'
                      'CC BY 4.0</a></small>')
    elif attribution:
        chunks.append(f'<small>{attribution}</small>')
    chunks.append('</div></article>')
    return "".join(chunks)


def _overview(states: list[dict], now: int, stale_after: int) -> str:
    counts = dict.fromkeys(_STATUS_LABELS, 0)
    for state in states:
        counts[_state_status(state, now, stale_after)] += 1
    total = len(states)
    summary = f"Актуальны: {counts['live']} из {total}" if total else "Нет снимков для расчёта"
    metrics = [("total", "Прочитано снимков", total), ("live", "Актуальные", counts["live"]),
               ("stale", "Устаревшие", counts["stale"]), ("unavailable", "Нет данных", counts["unavailable"])]
    parts = ['<section class="overview" aria-labelledby="overview-title"><div class="overview-heading">'
             '<h2 id="overview-title">Состояние табло</h2>'
             f'<span class="coverage-label">{summary}</span></div><dl class="metrics">']
    for key, label, count in metrics:
        dot = '<span class="dot" aria-hidden="true"></span>' if key != "total" else ""
        parts.append(f'<div class="metric metric--{key}" data-metric="{key}" data-count="{count}">'
                     f'<dt>{dot}{label}</dt><dd>{count}</dd></div>')
    parts.append('</dl><div class="coverage"><div class="coverage-track" aria-hidden="true">')
    for key, count in counts.items():
        if count:
            parts.append(f'<span class="{key}" style="flex: {count} 0 0"></span>')
    parts += ['</div><span class="coverage-note">Учитываются только прочитанные снимки</span></div></section>']
    return "".join(parts)


def _render(states: list[dict], now: int, stale_after: int, partial: bool = False) -> str:
    if _epoch(now) is None:
        raise ValueError("now must be a Unix timestamp in seconds")
    selected = [s for s in states[:_MAX_FILES] if isinstance(s, dict) and _text(s.get("stop_id"))]
    selected.sort(key=lambda s: _text(s.get("stop_name") or s.get("stop_id")).casefold())
    cards = "".join(_station(s, now, stale_after) for s in selected)
    empty = ("" if cards else '<div class="empty"><strong>Пока нет остановок с доступным состоянием.</strong>'
             '<p>Добавьте локальные снимки и обновите табло.</p></div>')
    warning = ('<p class="part-warning" role="status">Часть данных не удалось прочитать или показать.</p>'
               if partial or len(selected) != len(states) else "")
    grid = "station-grid station-grid--single" if len(selected) == 1 else "station-grid"
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Остановки · FloydSystem</title><style>{_STYLE}</style></head>'
            '<body><a class="skip-link" href="#stations-title">К остановкам</a><header class="site-header">'
            '<div class="topbar"><div class="brand"><span class="brand-mark" aria-hidden="true">F</span>'
            '<div class="brand-copy"><span class="brand-name">FLOYDSYSTEM</span>'
            '<span class="brand-subtitle">Транспортный мониторинг</span></div></div>'
            '<div class="top-actions"><span class="local-label">Локально · только чтение</span>'
            '<a class="refresh" href="/"><span class="refresh-icon" aria-hidden="true">↻</span>Обновить табло</a>'
            '</div></div></header><main><div class="page-intro"><div class="intro-copy">'
            '<p class="eyebrow">Сводка движения</p><h1>Табло остановок</h1>'
            '<p class="muted">Последние полученные прогнозы и состояние источников.</p></div>'
            f'<div class="page-clock"><span class="muted">Снимок страницы на</span>'
            f'<span class="clock-value">{_utc(now)}</span></div></div>'
            f'{_overview(selected, now, stale_after)}{warning}<section aria-labelledby="stations-title">'
            '<div class="section-head"><h2 class="section-title" id="stations-title">Остановки</h2>'
            '<span class="section-subtitle">До 8 ближайших записей по каждому снимку</span></div>'
            f'{empty}<div class="{grid}">{cards}</div></section>'
            '<footer class="footer"><small>Время указано в UTC. Статус и минуты рассчитаны при открытии; обновите табло, чтобы получить свежий снимок.</small>'
            '<small>FloydSystem Next · только чтение</small></footer></main></body></html>')


def render_dashboard(states: list[dict], now: int) -> str:
    """Render a snapshot without performing I/O; expire observations after 120 seconds."""
    return _render(states, now, 120)


def _read_states(directory: Path) -> tuple[list[dict], bool]:
    """Collect whitelisted station snapshots. Ignore links, devices and unrelated files."""
    result = []
    partial = False
    count = 0
    consumed = 0
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                if index >= _MAX_ENTRIES or count >= _MAX_FILES or consumed >= _MAX_TOTAL_BYTES:
                    partial = True
                    break
                if not entry.name.endswith(".json") or entry.name.startswith("."):
                    continue
                try:
                    metadata = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(metadata.st_mode):
                        continue
                    count += 1
                    remaining = _MAX_TOTAL_BYTES - consumed
                    if metadata.st_size > _MAX_BYTES or metadata.st_size >= remaining:
                        partial = True
                        continue
                    with os.fdopen(os.open(entry.path, flags), "rb") as f:
                        opened = os.fstat(f.fileno())
                        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(metadata, opened):
                            partial = True
                            continue
                        limit = min(_MAX_BYTES + 1, remaining)
                        data = f.read(limit)
                        consumed += len(data)
                    if len(data) > _MAX_BYTES or len(data) == limit:
                        partial = True
                        continue
                    obj = json.loads(data.decode("utf-8"))
                    if (isinstance(obj, dict) and isinstance(obj.get("stop_id"),str)
                            and obj["stop_id"].strip() and "status" in obj):
                        # Ignore private internal bookkeeping once the snapshot is parsed.
                        result.append({k: obj[k] for k in (
                            "stop_id", "stop_name", "observed_at", "checked_at", "status",
                            "arrivals", "announcements", "attribution", "source"
                        ) if k in obj})
                    else:
                        partial = True
                except (OSError, ValueError, RecursionError):
                    partial = True
    except OSError:
        partial = True
    return result, partial


def serve_dashboard(state_dir: Path, *, port: int = 8765, stale_after: int = 120) -> None:
    """Serve two read-only resources on IPv4 loopback; health describes the UI, not the feed."""
    if type(stale_after) is not int or stale_after <= 0:
        raise ValueError("stale_after must be a positive number of seconds")
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("port must be 0..65535")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(4)
            super().setup()

        def log_message(self, fmt, *args):
            pass  # do not log arbitrary paths, station identifiers, or state.

        def _send(self, status, body, mime="text/plain; charset=utf-8"):
            raw = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            if status == 405:
                self.send_header("Allow", "GET")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(raw)

        def do_GET(self):
            port_number = self.server.server_address[1]
            allowed = {f"127.0.0.1:{port_number}", f"localhost:{port_number}"}
            if port_number == 80:
                allowed.update(("127.0.0.1", "localhost"))
            if self.headers.get("Host", "").lower() not in allowed:
                self._send(400, "Недопустимый адрес.")
            elif self.path == "/health":
                self._send(200, '{"status":"ok"}', "application/json")
            elif self.path == "/":
                states, partial = _read_states(state_dir)
                self._send(200, _render(states, int(time.time()), stale_after, partial),
                           "text/html; charset=utf-8")
            else:
                self._send(404, "Страница не найдена.")

        def _not_allowed(self):
            self._send(405, "Доступно только чтение.")

        do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _not_allowed

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        server.serve_forever()
