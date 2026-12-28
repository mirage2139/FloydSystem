"""End-to-end offline fixtures are synthetic, never production arrivals."""
import copy
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from floyd_next import operator_gtfs as api, providers, runner
from floyd_next.state import read_state, update_state

NOW = 1_800_000_000


def event(stop="side-A", **kw):
    return {"stopId": stop, "stopSequence": 1, "arrival": {"time": str(NOW + 100)}, **kw}


def trip(key, *stops):
    return {"id": key, "tripUpdate": {"trip": {"tripId": key},
            "timestamp": str(NOW), "stopTimeUpdate": list(stops)}}


def feed(entities):
    return {"header": {"gtfsRealtimeVersion": "2.0", "timestamp": str(NOW)}, "entity": entities}


class OperatorFeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.zip = self.root / "static.zip"
        with zipfile.ZipFile(self.zip, "w") as archive:
            archive.writestr("stops.txt", "stop_id,stop_name\nside-A,Test stop A\nside-B,Test stop B\n")
            archive.writestr("routes.txt", "route_id,route_short_name,route_long_name,route_type\n"
                             "A,13,,3\nB,13,,0\nC,13,,11\nD,13,,7777\n")
            archive.writestr("trips.txt", "trip_id,route_id,trip_headsign\na,A,North\nb,B,South\nc,C,West\nd,D,East\n")
        self.rt = self.root / "rt.json"
        self.cfg = {"provider": "gtfsrt:test:city", "stop_id": "side-A", "attribution": "Synthetic fixture",
                    "gtfs_schedule": str(self.zip), "gtfs_rt_file": str(self.rt), "rt_format": "json"}

    def publish(self, doc):
        self.rt.write_text(json.dumps(doc), encoding="utf-8")

    def get(self, doc):
        self.publish(doc)
        return providers.fetch_configured(self.cfg, NOW)

    def test_exact_platform_and_modes_persist_into_events(self):
        got = self.get(feed([trip("a", event()), trip("b", event()), trip("c", event()),
                             trip("d", event()), trip("other-platform", event("side-B"))]))
        self.assertEqual({r["mode"] for r in got["arrivals"]}, {"tram", "bus", "trolleybus", "unknown"})
        state = runner.poll_once([self.cfg], self.root / "state", now=NOW)[0]
        self.assertEqual(state["status"], "live")
        self.assertCountEqual([e["mode"] for e in state["announcements"]],
                              ["tram", "bus", "trolleybus", "unknown"])
        self.assertEqual(read_state(runner.state_path(self.root / "state", "side-A", self.cfg["provider"])), state)

    def test_successive_polls_read_new_prediction_without_manual_board_edits(self):
        row = feed([trip("a", event())])
        self.publish(row)
        before = runner.poll_once([self.cfg], self.root / "state", now=NOW)[0]
        row["header"]["timestamp"] = str(NOW + 31)
        row["entity"][0]["tripUpdate"]["timestamp"] = str(NOW + 30)
        row["entity"][0]["tripUpdate"]["stopTimeUpdate"][0]["arrival"]["time"] = str(NOW + 50)
        self.publish(row)
        after = runner.poll_once([self.cfg], self.root / "state", now=NOW+31)[0]
        self.assertEqual([before["announcements"][0]["kind"], after["announcements"][0]["kind"]],
                         ["approaching", "arriving"])
        self.assertEqual(before["arrivals"][0]["trip_id"], after["arrivals"][0]["trip_id"])
        self.rt.unlink()
        after = runner.poll_once([self.cfg], self.root / "state", now=NOW+32)[0]
        self.assertEqual((after["status"], after["announcements"]), ("stale", []))

    def test_does_not_invent_arrival_from_departure_delay_skips_or_cancellation(self):
        one = trip("a", event(scheduleRelationship="SKIPPED"), event(scheduleRelationship="NO_DATA"),
                   {"stopId": "side-A", "departure": {"time": NOW+90}},
                   {"stopId": "side-A", "arrival": {"delay": 30}},
                   event(stopTimeProperties={"assignedStopId": "side-B"}))
        two = trip("b", event())
        two["tripUpdate"]["trip"]["scheduleRelationship"] = "CANCELED"
        self.assertEqual(self.get(feed([one, two]))["arrivals"], [])

    def test_invalid_freshness_or_untrusted_data_never_announced(self):
        doc = feed([trip("a", event())])
        mutations = [
            lambda d: d["header"].update(incrementality="DIFFERENTIAL"),
            lambda d: d["header"].update(timestamp=NOW-121),
            lambda d: d["header"].update(timestamp=NOW+60),
            lambda d: d["entity"][0]["tripUpdate"].update(timestamp=NOW-300),
            lambda d: d["entity"][0]["tripUpdate"].pop("timestamp"),
            lambda d: d["entity"][0]["tripUpdate"]["trip"].update(routeId="C"),
            lambda d: d["entity"][0]["tripUpdate"]["trip"].update(tripId="NotInStatic"),
        ]
        for change in mutations:
            with self.subTest(change=change):
                wrong = copy.deepcopy(doc)
                change(wrong)
                self.publish(wrong)
                got = runner.poll_once([self.cfg], self.root / "state", now=NOW)[0]
                self.assertEqual((got["status"], got["announcements"]), ("unavailable", []))

    def test_no_guessing_from_positions_only_and_missing_platform(self):
        with self.assertRaises(ValueError):
            self.get(feed([{"id": "vehicle", "vehicle": {}}]))
        self.cfg["stop_id"] = "other"
        with self.assertRaises(ValueError):
            self.get(feed([]))

    def test_legacy_or_untrusted_mode_remains_unknown(self):
        for value in (None, "tram <script>", {}, 1):
            got = self.get(feed([trip("a", event())]))
            if value is None:
                del got["arrivals"][0]["mode"]
            else:
                got["arrivals"][0]["mode"] = value
            state = update_state(None, got, now=NOW, stop_id="side-A")
            self.assertEqual(state["announcements"][0]["mode"], "unknown")

    def test_repeated_visits_separated_and_ambiguous_duplicates_rejected(self):
        rows = self.get(feed([trip("a", event(), event(stopSequence=5))]))["arrivals"]
        self.assertNotEqual(rows[0]["trip_id"], rows[1]["trip_id"])
        with self.assertRaises(ValueError):
            self.get(feed([trip("a", event(), event())]))

    def test_official_format_binary_when_optional_reader_installed(self):
        try:
            from google.protobuf.json_format import ParseDict
            from google.transit.gtfs_realtime_pb2 import FeedMessage
        except ImportError:
            self.skipTest("optional official binary bindings not installed")
        msg = ParseDict(feed([trip("b", event())]), FeedMessage())
        self.rt.write_bytes(msg.SerializeToString())
        del self.cfg["rt_format"]
        self.assertEqual(providers.fetch_configured(self.cfg, NOW)["arrivals"][0]["mode"], "tram")

    def test_foli_route_type_is_derived_from_official_schedule_not_from_line_number(self):
        from floyd_next import provider
        def read(path):
            if path == "gtfs":
                return b'{"latest":"20260611-123406"}'
            if path == "gtfs/v0/20260611-123406/routes":
                return json.dumps([{"route_short_name": "13", "route_type": 3},
                                   {"route_short_name": "V", "route_type": 4},
                                   {"route_short_name": "X", "route_type": 3},
                                   {"route_short_name": "X", "route_type": 0}]).encode()
            return json.dumps({"sys": "SM", "status": "OK", "result": [
                {"lineref": i} for i in ("13", "V", "X", "unknown")]}).encode()
        with patch.object(provider, "_MODE_CACHE", (0, {})), patch.object(provider, "_official_bytes", side_effect=read) as http:
            for _ in range(2):
                got = json.loads(provider._network_bytes("4"))
                self.assertEqual([r.get("vehiclemode") for r in got["result"]], ["bus", "ferry", "unknown", None])
            self.assertEqual(http.call_count, 4)
        with patch.object(provider, "_MODE_CACHE", (0, {})), patch.object(provider, "_official_bytes",
                          side_effect=[read("siri/sm/4"), ValueError("metadata down")]):
            self.assertEqual(len(json.loads(provider._network_bytes("4"))["result"]), 4)

    def test_network_opt_in_and_public_destinations_only(self):
        self.cfg.pop("gtfs_rt_file")
        self.cfg["gtfs_rt_url"] = "https://operator.example/gtfs.pb"
        with patch.object(api, "_public_get") as mock:
            with self.assertRaises(ValueError):
                providers.fetch_configured(self.cfg, NOW)
            mock.assert_not_called()
            self.cfg["authorized_https"] = True
            mock.return_value = json.dumps(feed([trip("b", event())])).encode()
            self.assertEqual(providers.fetch_configured(self.cfg, NOW)["arrivals"][0]["mode"], "tram")
        for bad in ("http://example.org/a", "https://user:token@example.org/a", "https://example.org/a?key=xyz"):
            with self.assertRaises(ValueError):
                api._public_get(bad)
        with patch.object(api.socket, "getaddrinfo", return_value=[
                (api.socket.AF_INET, api.socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]):
            with self.assertRaises(ValueError):
                api._public_get("https://operator.example/gtfs.pb")
