"""Read-only, offline fleet view. State is read afresh for every page request."""
from __future__ import annotations

import html
import json
import os
import stat
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

_MAX_FILES = 128
_MAX_ENTRIES = 1024
_MAX_BYTES = 64 * 1024
_MAX_ARRIVALS = 128
_MAX_ROWS = 8

_STYLE = """
:root{color-scheme:dark;--bg:#101820;--card:#192630;--text:#f7fafb;--muted:#bed0da;
--line:#455763;--green:#99e6bd;--yellow:#ffda8b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:1rem/1.5 system-ui,sans-serif}
main{width:min(72rem,100%);margin:auto;padding:clamp(1rem,4vw,3rem)}
header{border-bottom:1px solid var(--line);margin-bottom:1.75rem;padding-bottom:1rem}
h1{font-size:clamp(2rem,6vw,4rem);line-height:1.05;letter-spacing:-.04em;margin:.25rem 0 .75rem}
h2{font-size:1.4rem;line-height:1.2;margin:.6rem 0}h3{font-size:1rem}.brand{font-weight:750;letter-spacing:.1em}
.detail,small{color:var(--muted)}p{margin:.4rem 0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,21rem),1fr));gap:1rem}
article{min-width:0;background:var(--card);border:1px solid var(--line);border-radius:.75rem;padding:1.2rem;overflow-wrap:anywhere}
.badge{font-size:.875rem;font-weight:700;color:var(--muted)}.live{color:var(--green)}.stale{color:var(--yellow)}
ol{padding:0;list-style:none}li.row{display:grid;grid-template-columns:1fr auto;align-items:start;gap:.75rem;
border-top:1px solid var(--line);padding:.55rem 0}.route{font-weight:750}.eta{font-variant-numeric:tabular-nums;white-space:nowrap}
.hints{padding-left:1.2rem}footer{margin-top:1.75rem}.empty{padding:1rem 0}.issue{border-left:3px solid var(--yellow);padding-left:.7rem}
"""


def _text(value: object, size: int = 128) -> str:
    if not isinstance(value, str):
        return ""
    # No control characters in visible labels, including direction overrides.
    return html.escape(" ".join("".join(c if c.isprintable() else " " for c in value[:size]).split()))


def _epoch(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 253402300799 else None


def _utc(value: int) -> str:
    return datetime.fromtimestamp(value, tz=timezone.utc).strftime("%d.%m.%Y %H:%M:%S UTC")


def _station(s: dict, now: int, stale_after: int) -> str:
    observed = _epoch(s.get("observed_at"))
    checked = _epoch(s.get("checked_at"))
    state = s.get("status")
    if observed is None or observed > now or state not in ("live", "stale"):
        state = "unavailable"
    elif now - observed > stale_after:
        state = "stale"
    label = {"live":"Актуально", "stale":"Устарело", "unavailable":"Нет данных"}[state]
    name = _text(s.get("stop_name")) or _text(s.get("stop_id")) or "Остановка без названия"
    chunks = [f'<article><span class="badge {state}">{label}</span><h2>{name}</h2>']
    if observed is not None and observed <= now:
        chunks.append(f'<p class="detail">Данные на {_utc(observed)}</p>')
    if checked is not None and checked <= now:
        chunks.append(f'<p class="detail">Проверка: {_utc(checked)}</p>')
    if state == "unavailable":
        chunks.append('<p>Прогноз недоступен.</p>')
    elif state == "stale":
        chunks.append('<p>Свежего прогноза нет. Время прибытия не показывается.</p>')
    else:
        raw = s.get("arrivals")
        upcoming = []
        if isinstance(raw, list):
            for item in raw[:_MAX_ARRIVALS]:
                if not isinstance(item, dict):
                    continue
                at = _epoch(item.get("arrival_at"))
                if at is None or at < now:
                    continue
                route, dest = _text(item.get("route")), _text(item.get("destination"))
                if route or dest:
                    upcoming.append((at, route, dest, item.get("realtime") is True))
        if upcoming:
            chunks.append('<h3>Ближайшие прибытия</h3><ol>')
            for at, route, dest, realtime in sorted(upcoming)[:_MAX_ROWS]:
                mins = (at - now + 59) // 60
                eta = "Сейчас" if not mins else f"{mins} мин"
                direction = f" · {dest}" if route and dest else dest
                origin = "По данным транспорта" if realtime else "По расписанию"
                chunks.append(f'<li class="row"><span><span class="route">{route}</span>{direction}'
                              f'<br><small>{origin}</small></span>'
                              f'<span class="eta">{eta}</span></li>')
            chunks.append('</ol>')
        else:
            chunks.append('<p>Нет предстоящих прибытий в данных.</p>')
        hints = []
        events = s.get("announcements")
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
                if (at, route, dest, True) not in upcoming:
                    continue
                verb = "Прибывает" if kind == "arriving" else "Приближается"
                message = f'<li>{verb}: {" · ".join(x for x in (route, dest) if x)}</li>'
                if message not in hints:
                    hints.append(message)
        if hints:
            chunks.extend(['<h3>Объявления</h3><ul class="hints">', *hints, '</ul>'])
    attribution = _text(s.get("attribution"), 200)
    if attribution:
        chunks.append(f'<p><small>{attribution}</small></p>')
    chunks.append('</article>')
    return "".join(chunks)


def _render(states: list[dict], now: int, stale_after: int, partial: bool = False) -> str:
    if _epoch(now) is None:
        raise ValueError("now must be a Unix timestamp in seconds")
    selected = [s for s in states[:_MAX_FILES] if isinstance(s, dict)]
    selected.sort(key=lambda s: _text(s.get("stop_name") or s.get("stop_id")).casefold())
    cards = "".join(_station(s, now, stale_after) for s in selected)
    empty = "" if cards else '<p class="empty">Пока нет остановок с доступным состоянием.</p>'
    warning = ('<p class="issue">Часть данных не удалось прочитать или показать.</p>'
               if partial or len(states) > _MAX_FILES else "")
    return (f'<!doctype html><html lang="ru"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<meta http-equiv="refresh" content="15"><title>Остановки · FloydSystem</title>'
            f'<style>{_STYLE}</style></head><body><main><header><span class="brand">FLOYDSYSTEM</span>'
            f'<h1>Табло остановок</h1><p class="detail">Локальный обзор · {_utc(now)}</p>'
            f'</header>{warning}{empty}<section class="grid" aria-label="Остановки">{cards}</section>'
            '<footer><small>Время указано в UTC. Страница обновляется каждые 15 секунд.</small></footer>'
            '</main></body></html>')


def render_dashboard(states: list[dict], now: int) -> str:
    """Render a snapshot without performing I/O; expire observations after 120 seconds."""
    return _render(states, now, 120)


def _read_states(directory: Path) -> tuple[list[dict], bool]:
    """Collect whitelisted station snapshots. Ignore links, devices and unrelated files."""
    result = []
    partial = False
    count = 0
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                if index >= _MAX_ENTRIES or count >= _MAX_FILES:
                    partial = True
                    break
                if not entry.name.endswith(".json") or entry.name.startswith("."):
                    continue
                try:
                    metadata = entry.stat(follow_symlinks=False)
                    if not stat.S_ISREG(metadata.st_mode):
                        continue
                    count += 1
                    if metadata.st_size > _MAX_BYTES:
                        partial = True
                        continue
                    with os.fdopen(os.open(entry.path, flags), "rb") as f:
                        opened = os.fstat(f.fileno())
                        if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(metadata, opened):
                            partial = True
                            continue
                        data = f.read(_MAX_BYTES + 1)
                    if len(data) > _MAX_BYTES:
                        partial = True
                        continue
                    obj = json.loads(data.decode("utf-8"))
                    if (isinstance(obj, dict) and isinstance(obj.get("stop_id"),str)
                            and obj["stop_id"].strip() and "status" in obj):
                        result.append(obj)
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
