"""Offline dashboard contract; samples are test inputs, not transport data."""
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from floyd_next import dashboard


NOW = 1735689600


def station(**changes):
    return dict({
        "stop_id": "test-1", "stop_name": "Тестовая", "checked_at": NOW,
        "observed_at": NOW - 10, "status": "live",
        "arrivals": [{"route": "Т1", "destination": "Тестовый парк",
                      "arrival_at": NOW + 61, "trip_id": "hidden-trip"}],
        "announced": "hidden-state",
    }, **changes)


class DashboardTests(unittest.TestCase):
    def test_live_and_next_minute(self):
        html = dashboard.render_dashboard([station()], NOW)
        for label in ("Тестовая", "Тестовый парк", "Актуально", "2 мин", "UTC"):
            self.assertIn(label, html)
        self.assertNotIn("hidden-trip", html)
        self.assertNotIn("hidden-state", html)

    def test_nothing_invented_and_expired_dropped(self):
        html = dashboard.render_dashboard([], NOW)
        self.assertIn("Пока нет остановок", html)
        html = dashboard.render_dashboard([station(arrivals=[{
            "route": "Старый", "destination": "прошёл", "arrival_at": NOW - 1
        }])], NOW)
        self.assertNotIn("Старый", html)
        self.assertIn("Нет предстоящих прибытий", html)

    def test_staleness_without_worker_update(self):
        html = dashboard.render_dashboard([station()], NOW + 180)
        self.assertIn("Устарело", html)
        self.assertNotIn("2 мин", html)
        self.assertIn("23:59:50", html)

    def test_last_known_snapshot_is_not_live(self):
        html = dashboard.render_dashboard([station(status="stale")], NOW)
        self.assertIn("Устарело", html)
        self.assertNotIn("2 мин", html)

    def test_invalid_times_and_unknown_status_fail_closed(self):
        for changes in ({"observed_at": None}, {"observed_at": NOW+10},
                        {"observed_at": True}, {"status": "unknown"},
                        {"status": "unavailable"}):
            with self.subTest(changes=changes):
                html = dashboard.render_dashboard([station(**changes)], NOW)
                self.assertIn("Нет данных", html)
                self.assertNotIn("Тестовый парк", html)

    def test_render_whitelisted_fields_and_finite_times(self):
        html = dashboard.render_dashboard([station(stop_name="<b>Тест</b>", arrivals=[
            {"route":"М&1","destination":"Зал <А>","arrival_at":NOW},
            {"route":"NaN-route","arrival_at":float("nan")},
            {"route":"bool-route","arrival_at": True},
            {"route":"long-route","arrival_at":10**100},
        ])], NOW)
        for label in ("&lt;b&gt;Тест&lt;/b&gt;", "М&amp;1", "Зал &lt;А&gt;", "Сейчас"):
            self.assertIn(label, html)
        for label in ("<b>Тест</b>", "NaN-route", "bool-route", "long-route", "<script"):
            self.assertNotIn(label, html)

    def test_announcements_current_only_and_label_origin(self):
        arrivals = [
            {"route":"55А", "destination":"Вокзал", "arrival_at":NOW + 20, "realtime":True},
            {"route":"7А", "destination":"Депо", "arrival_at":NOW + 320},
            {"route":"7Б", "destination":"Депо", "arrival_at":NOW + 420, "realtime":False},
        ]
        events = [{"kind":"arriving","trip_id":"hidden-event","route":"55А",
                   "destination":"Вокзал","arrival_at":NOW + 20},
                  {"kind":"unknown","text":"UNTRUSTED EVENT","arrival_at":NOW + 20}]
        s = station(arrivals=arrivals, announcements=events, attribution="© Föli / CC BY 4.0")
        html = dashboard.render_dashboard([s], NOW)
        for label in ("Прибывает: 55А", "По данным транспорта", "По расписанию",
                      "© Föli / CC BY 4.0"):
            self.assertIn(label,html)
        for label in ("UNTRUSTED EVENT","hidden-event","<audio"):
            self.assertNotIn(label,html)
        self.assertNotIn("Прибывает: 55А",dashboard.render_dashboard([s], NOW + 180))

    def test_oversized_state_skipped_without_guessing(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory/"large.json").write_bytes(b"x" * (dashboard._MAX_BYTES+1))
            self.assertEqual(dashboard._read_states(directory), ([], True))

    def test_local_files_and_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory/"ok.json").write_text(json.dumps(station()), encoding="utf-8")
            (directory/"broken.json").write_text("PRIVATE malformed", encoding="utf-8")
            (directory/"other.json").write_text('{"api_key":"PRIVATE_SECRET"}',encoding="utf-8")
            (directory/"skip.txt").write_text(json.dumps(station(stop_name="NOT_FROM_LINK")))
            (directory/"link.json").symlink_to(directory/"skip.txt")
            if hasattr(os,"mkfifo"):
                os.mkfifo(directory/"pipe.json")
            made = threading.Event()
            listening = []
            factory = dashboard.HTTPServer

            def server(address, handler):
                self.assertEqual(address, ("127.0.0.1",0))
                httpd = factory(address, handler)
                listening.append(httpd)
                made.set()
                return httpd

            with mock.patch.object(dashboard,"HTTPServer",side_effect=server), \
                 mock.patch.object(dashboard.time,"time",return_value=NOW):
                th = threading.Thread(target=dashboard.serve_dashboard,args=(directory,),
                                      kwargs={"port":0,"stale_after":5},daemon=True)
                th.start()
                self.assertTrue(made.wait(3))
                httpd = listening[0]
                try:
                    for method,path,status in (("GET","/",200),("GET","/health",200),
                                               ("GET","/other",404),("POST","/",405)):
                        conn = http.client.HTTPConnection(*httpd.server_address,timeout=3)
                        try:
                            conn.request(method,path)
                            resp = conn.getresponse()
                            data = resp.read().decode()
                            self.assertEqual(resp.status,status)
                            if path=="/" and method=="GET":
                                self.assertIn("Устарело",data)
                                self.assertNotIn("NOT_FROM_LINK",data)
                                self.assertNotIn("PRIVATE",data)
                                self.assertIn("no-store",resp.getheader("Cache-Control"))
                            if path=="/health":
                                self.assertEqual(json.loads(data),{"status":"ok"})
                        finally:
                            conn.close()
                finally:
                    httpd.shutdown()
                    th.join(3)
                    self.assertFalse(th.is_alive())
