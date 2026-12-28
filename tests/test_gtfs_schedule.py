"""Synthetic GTFS testing: no network or city data in fixtures."""
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import patch

from floyd_next import gtfs_schedule as schedule, providers, runner


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.zp = self.root / "sample.zip"
        self.cfg = {"provider": "gtfsschedule:ru:test", "stop_id": "west", "gtfs_schedule": str(self.zp),
                    "authorized_schedule": True, "attribution": "Synthetic timetable", "timezone": "Europe/Moscow"}
        self.tables = {
            "agency.txt": "agency_name,agency_timezone\nDemo Agency,Europe/Moscow\n",
            "stops.txt": "stop_id,stop_name,stop_lat,stop_lon,location_type,parent_station,platform_code,stop_code\n"
                         "hub,Непокорённых,59.9,30.3,1,,,H\nwest,Непокорённых,59.9,30.3,0,hub,1,X\n"
                         "east,Непокорённых,59.9004,30.3,0,hub,2,Y\nfar,Иная,60.9,30.4,0,,,Z\n",
            "routes.txt": "route_id,route_type,route_short_name,route_long_name\nb,3,41,\nt,0,41,\nx,11,45,\n",
            "trips.txt": "route_id,service_id,trip_id,trip_headsign\nb,night,n,Ночная\nt,normal,d,Дневная\n"
                         "x,normal,x,Площадь\nt,special,s,Добавлена\nb,normal,f,Частотный\n",
            "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                            "night,1,1,1,1,1,1,1,20261227,20261229\nnormal,1,1,1,1,1,1,1,20261227,20261229\n",
            "calendar_dates.txt": "service_id,date,exception_type\nnormal,20261228,2\nspecial,20261228,1\n",
            "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence,pickup_type,timepoint\n"
                              "n,25:10:00,25:11:00,west,2,0,1\nd,02:00:00,02:01:00,west,4,0,1\n"
                              "d,03:00:00,03:01:00,east,5,0,1\nx,02:10:00,02:11:00,west,2,0,1\n"
                              "s,02:20:00,02:21:00,west,1,0,1\ns,02:40:00,02:41:00,west,5,1,1\n"
                              "f,02:50:00,02:51:00,west,2,0,1\n",
            "frequencies.txt": "trip_id,start_time,end_time,headway_secs,exact_times\nf,02:00:00,04:00:00,300,0\n",
        }
        self.write()

    def write(self):
        # Replace the entire source, like a real operator updating a ZIP.
        temp = self.root / "new.zip"
        with zipfile.ZipFile(temp, "w") as archive:
            for name, value in self.tables.items():
                archive.writestr(name, value)
        temp.replace(self.zp)

    def now(self, day=28, hour=1, minute=0):
        return int(datetime(2026, 12, day, hour, minute, tzinfo=ZoneInfo("Europe/Moscow")).timestamp())

    def get(self, now):
        return providers.fetch_configured(self.cfg, now)

    def test_exact_stop_and_ambiguous_platform_names(self):
        matches = schedule.find_platforms(self.zp, name="непокоренных")
        self.assertCountEqual([row["stop_id"] for row in matches], ["west","east"])
        self.assertEqual(len(schedule.find_platforms(self.zp, coordinates=(59.9, 30.3), radius_m=20)), 1)
        self.cfg["stop_id"] = "hub"
        with self.assertRaises(ValueError):
            self.get(self.now())

    def test_after_midnight_service_dates_and_exceptions(self):
        now = self.now()
        snapshot = self.get(now)
        rows = snapshot["arrivals"]
        self.assertEqual([r["destination"] for r in rows], ["Ночная", "Добавлена"])
        self.assertEqual([r["mode"] for r in rows], ["bus","tram"])
        self.assertEqual([r["arrival_at"]-now for r in rows], [600,4800])
        self.assertTrue(all(not r["realtime"] and r["scheduled_at"]==r["arrival_at"] for r in rows))
        self.assertIn("не прогноз",snapshot["attribution"])
        self.assertEqual(snapshot["source"], self.cfg["provider"])
        self.assertEqual(self.get(self.now(minute=20))["arrivals"][0]["destination"], "Добавлена")

    def test_regular_weekday_no_wrong_side_and_no_headway_guess(self):
        rows = self.get(self.now(day=29))["arrivals"]
        self.assertEqual([r["destination"] for r in rows], ["Ночная", "Дневная", "Площадь"])
        self.assertEqual([r["mode"] for r in rows], ["bus","tram","trolleybus"])
        self.cfg["stop_id"] = "east"
        self.assertEqual([r["destination"] for r in self.get(self.now(day=29))["arrivals"]], ["Дневная"])

    def test_automatic_poll_schedule_never_announces_and_refreshes(self):
        now = self.now()
        result = runner.poll_once([self.cfg], self.root / "state", now=now)[0]
        self.assertEqual(result["status"], "live")  # Internal "fresh source read", not vehicle telemetry.
        self.assertEqual(result["announcements"], [])
        self.tables["stop_times.txt"] = self.tables["stop_times.txt"].replace("25:10:00", "25:15:00")
        self.write()
        updated = runner.poll_once([self.cfg], self.root / "state", now=now+1)[0]
        self.assertEqual(updated["arrivals"][0]["arrival_at"] - result["arrivals"][0]["arrival_at"], 300)
        self.assertEqual(updated["announcements"], [])
        self.assertEqual(updated["arrivals"][0]["trip_id"], result["arrivals"][0]["trip_id"])

    def test_expired_schedule_unknown_timezone_and_unapproved_source(self):
        now = self.now()
        self.cfg["timezone"] = "UTC"
        with self.assertRaises(ValueError):
            self.get(now)
        self.cfg["timezone"] = "Europe/Moscow"
        self.cfg["authorized_schedule"] = False
        with self.assertRaises(ValueError):
            self.get(now)
        self.cfg["authorized_schedule"] = True
        self.tables["feed_info.txt"] = "feed_end_date\n20261225\n"
        self.write()
        with self.assertRaises(ValueError):
            self.get(now)

    def test_dst_reference_gtfs_anchor(self):
        # On the spring transition, local noon-minus-12h is not local wall-clock midnight.
        zone = ZoneInfo("Europe/Helsinki")
        day = schedule.date(2026,3,29)
        anchor = schedule._service_anchor(day, zone)
        noon = int(datetime(2026,3,29,12,0,tzinfo=zone).timestamp())
        self.assertEqual(noon-anchor,12*3600)

    def test_temporal_uncertainty_no_hidden_calls(self):
        self.tables["stop_times.txt"] += "x,01:25:00,01:26:00,west,3,0,0\n"
        self.write()
        # The local adapter must not attempt HTTP when a static ZIP is replaced.
        with patch("floyd_next.provider._network_bytes",side_effect=AssertionError("network")):
            rows = self.get(self.now(day=29))["arrivals"]
        row=next(row for row in rows if row["arrival_at"] == self.now(day=29)+1500)
        self.assertTrue(row["schedule_approximate"])
        self.assertFalse(row["realtime"])
        state=runner.poll_once([self.cfg],self.root/"state",now=self.now(day=29))[0]
        self.assertEqual(state["announcements"],[])
        from floyd_next.passenger_board import board_data
        data=board_data(state,"west",self.now(day=29),ZoneInfo("Europe/Moscow"))
        approximate=next(r for r in data["rows"] if r[2]=="≈01:25")
        self.assertEqual(approximate[3:],("по расписанию",False))
