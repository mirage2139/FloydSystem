"""Private ORGP calendar preview: isolated fixtures, no network or data redistribution."""
import hashlib
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
from floyd_next import gtfs_schedule as schedule, providers


class OrgpPreviewTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.archive=Path(self.temp.name)/"test-orgp.zip"
        week="service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
        self.tables={
          "agency.txt":"agency_id,agency_name,agency_url,agency_timezone\norgp,Fixture,http://orgp.spb.ru/,Europe/Moscow\n",
          "stops.txt":"stop_id,stop_name,stop_lat,stop_lon\n11,Начальная,59,30\n1896,Тест,59.1,30.1\n30,Конечная,59.2,30.2\n",
          "routes.txt":"route_id,route_type,transport_type,route_short_name\nb,3,bus,7\nt,3,trolley,7\n",
          "trips.txt":"route_id,trip_id,service_id\nb,b1,n\nb,b2,n\nb,x,n\nt,t1,n\nt,y,gone\nt,z,added\n",
          "calendar.txt":week+"n,1,1,1,1,1,1,1,20261226,20191230\ngone,1,1,1,1,1,1,1,20261226,20191230\nadded,0,0,0,0,0,0,0,20261226,20191230\n",
          "calendar_dates.txt":"service_id,date,exception_type\ngone,20261229,2\nadded,20261229,1\n",
          "frequencies.txt":"trip_id,start_time,end_time,headway_secs,exact_times\nb1,08:00:00,10:00:00,600,0\nb2,08:00:00,10:00:00,600,0\nx,08:00:00,10:00:00,600,0\n",
          "stop_times.txt":"trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                           "b1,07:28:00,07:30:00,11,0\nb1,07:45:00,07:45:00,1896,1\nb1,08:00:00,08:00:00,30,2\n"
                           "b2,07:58:00,08:00:00,11,0\nb2,08:16:00,08:16:00,1896,1\nb2,08:30:00,08:30:00,30,2\n"
                           "x,07:28:00,,11,0\nx,08:10:00,08:10:00,1896,1\nx,08:20:00,08:20:00,30,2\n"
                           "t1,08:10:00,08:10:00,1896,1\nt1,08:20:00,08:20:00,30,2\n"
                           "y,08:20:00,08:20:00,1896,1\nz,08:25:00,08:25:00,1896,1\nz,08:50:00,08:50:00,30,2\n",
        }
        self.cfg={"provider":"gtfsschedule:ru:spb","stop_id":"1896","gtfs_schedule":str(self.archive),
                  "authorized_schedule":True,"attribution":"Fixture","horizon_hours":6}
        self.write()

    def write(self, as_of="2026-12-27"):
        temp=self.archive.with_name("new.zip")
        with zipfile.ZipFile(temp,"w") as archive:
            for n, data in self.tables.items():
                archive.writestr(n,data)
        temp.replace(self.archive)
        sha=hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.cfg["preliminary_orgp_calendar"]={"as_of":as_of,"sha256":sha}
        self.reviewed={sha:"2026-12-27"}

    def now(self, day=29, hour=8, minute=0):
        return int(datetime(2026,12,day,hour,minute,tzinfo=ZoneInfo("Europe/Moscow")).timestamp())

    def get(self, now=None):
        with patch.object(schedule,"_REVIEWED_ORGP",self.reviewed):
            return providers.fetch_configured(self.cfg,self.now() if now is None else now)

    def test_strict_default_invalid_calendar(self):
        del self.cfg["preliminary_orgp_calendar"]
        with self.assertRaises(ValueError):
            self.get()

    def test_only_exact_archive_agency_and_date(self):
        self.cfg["preliminary_orgp_calendar"]["as_of"]="2026-12-29"
        with self.assertRaises(ValueError):
            self.get()
        self.write()
        self.reviewed={}
        with self.assertRaises(ValueError):
            self.get()
        self.write()
        self.cfg["provider"]="gtfsschedule:ru:other"
        with self.assertRaises(ValueError):
            self.get()
        self.cfg["provider"]="gtfsschedule:ru:spb"
        self.tables["agency.txt"]=self.tables["agency.txt"].replace("orgp,Fixture", "other,Fixture")
        self.write()
        with self.assertRaises(ValueError):
            self.get()

    def test_preliminary_calendar_respects_exceptions_and_real_terminal(self):
        snapshot=self.get()
        got=snapshot["arrivals"]
        self.assertEqual([r["arrival_at"]-self.now() for r in got],[600,1500])
        self.assertEqual([r["destination"] for r in got],["Конечная","Конечная"])
        self.assertTrue(all(r["mode"]=="trolleybus" for r in got))
        self.assertTrue(all(not r["realtime"] and r["schedule_approximate"] for r in got))
        self.assertIn("календарь не подтверждён", snapshot["attribution"])

    def test_frequency_windows_offsets_union_and_no_fake_arrivals(self):
        snapshot=self.get()
        self.assertEqual(len(snapshot["arrivals"]),2)
        windows=snapshot["frequency_windows"]
        self.assertEqual(windows,[{"route":"7","destination":"Конечная","mode":"bus",
                                  "window_start":self.now()+15*60,
                                  "window_end":self.now()+2*3600+16*60,
                                  "headway_secs":600,"calendar_unverified":True,
                                  "source":self.cfg["provider"]}])

    def test_ambiguous_first_stop_or_unknown_terminal_never_guessed(self):
        self.tables["stop_times.txt"]+="b1,07:19:00,07:20:00,11,0\n"
        self.write()
        windows=self.get()["frequency_windows"]
        # b1 offset ambiguous, b2 independent and still valid.
        self.assertEqual(windows[0]["window_start"],self.now()+16*60)

    def test_technical_terminal_does_not_replace_passenger_destination(self):
        # The ORGP feed sometimes encodes explicit non-passenger endpoints by
        # their names. Other GTFS feeds can use drop_off_type=1.
        self.tables["stops.txt"] += (
            "31,Депо (посадки/высадки нет),59.3,30.3\n"
            "32,Резервная,59.4,30.4\n"
            "33,Технологическая ПОСАДКИ-ВЫСАДКИ НЕТ,59.5,30.5\n")
        rows=self.tables["stop_times.txt"].splitlines()
        self.tables["stop_times.txt"]="\n".join([rows[0]+",drop_off_type", *(r+",0" for r in rows[1:])])+"\n"
        self.tables["stop_times.txt"] += (
            "b1,08:02:00,08:02:00,31,3,0\n"
            "b2,08:32:00,08:32:00,32,3,1\n"
            "t1,08:30:00,08:30:00,33,3,0\n")
        self.write()
        snapshot=self.get()
        self.assertEqual(len(snapshot["arrivals"]),2)
        self.assertEqual([r["destination"] for r in snapshot["arrivals"]],["Конечная","Конечная"])
        self.assertEqual(len(snapshot["frequency_windows"]),1)
        self.assertEqual(snapshot["frequency_windows"][0]["destination"],"Конечная")

    def test_expired_forged_and_oversized_horizon_fails(self):
        with self.assertRaises(ValueError):
            self.get(self.now(day=31))
        with self.assertRaises(ValueError):
            self.get(self.now(day=26))
        self.cfg["horizon_hours"]=7
        with self.assertRaises(ValueError):
            self.get()

    def test_service_window_does_not_extend_beyond_review_horizon(self):
        self.tables["frequencies.txt"]=self.tables["frequencies.txt"].replace("08:00:00,10:00:00","23:00:00,26:00:00")
        self.write()
        rows=self.get(self.now(day=30,hour=23))["frequency_windows"]
        self.assertTrue(rows)
        self.assertEqual(rows[0]["window_end"],self.now(day=31,hour=0))
