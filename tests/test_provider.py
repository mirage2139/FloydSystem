"""Synthetic-only tests; no network, old modules, production data or keys."""
import io
from unittest.mock import MagicMock
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from floyd_next import provider as p

NOW = 1_800_000_000


def row(trip="T1", seconds=120, realtime=True):
    return {
        "lineref": "SIM-A", "datedvehiclejourneyref": trip,
        "dataframeref": "SIM-DAY", "destinationdisplay": "Synthetic terminus",
        "recordedattime": NOW, "monitored": realtime,
        "expectedarrivaltime": NOW + seconds, "aimedarrivaltime": NOW + seconds + 10,
        "originaimeddeparturetime": NOW - 300,
    }


def message(*rows):
    return {"sys": "SM", "status": "OK", "servertime": NOW - 2, "result": list(rows)}


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.config = {"provider": "foli", "stop_id": "4", "stop_name": "Synthetic stop"}

    def fetch(self, doc):
        with patch.object(p, "_network_bytes", return_value=json.dumps(doc).encode()) as net:
            got = p.fetch_snapshot(self.config, NOW)
            net.assert_called_once_with("4")
            return got

    def test_arrivals_sorted_real_and_schedule_not_confused(self):
        stale = row("stale", 500)
        stale["recordedattime"] = NOW - 1000
        doc = message(row("planned", 300, False), row("early", 100), row("past", -30), stale)
        got = self.fetch(doc)
        self.assertEqual((got["stop_id"], got["stop_name"], got["observed_at"]),
                         ("4", "Synthetic stop", NOW - 2))
        arrivals = got["arrivals"]
        self.assertEqual([x["arrival_at"] - NOW for x in arrivals], [100, 310, 510])
        self.assertEqual([x["realtime"] for x in arrivals], [True, False, False])
        self.assertEqual(arrivals[0]["scheduled_at"], NOW + 110)
        self.assertEqual(arrivals[0]["route"], "SIM-A")
        self.assertEqual(arrivals[0]["destination"], "Synthetic terminus")

    def test_stable_ids_and_duplicate_calls(self):
        r = row()
        one = self.fetch(message(r, r))["arrivals"]
        self.assertEqual(len(one), 1)
        later = dict(r, expectedarrivaltime=NOW + 20)
        self.assertEqual(one[0]["trip_id"], self.fetch(message(later))["arrivals"][0]["trip_id"])

    def test_official_trip_key_optional_with_stable_identity(self):
        r = row()
        del r["datedvehiclejourneyref"]
        one = self.fetch(message(r))["arrivals"][0]["trip_id"]
        self.assertEqual(one, self.fetch(message(dict(r, expectedarrivaltime=NOW + 111)))["arrivals"][0]["trip_id"])

    def test_multiple_visits_same_trip_are_not_collapsed(self):
        # A loop serves the same stop twice.
        first = dict(row(), visitnumber=2)
        second = dict(row(seconds=540), visitnumber=8)
        got = self.fetch(message(first, second))["arrivals"]
        self.assertEqual(len({x["trip_id"] for x in got}), 2)

    def test_valid_empty_and_obsolete_eta(self):
        self.assertEqual(self.fetch(message())["arrivals"], [])
        self.assertEqual(self.fetch(message(row("past", -30)))["arrivals"], [])

    def test_feed_failures_are_not_empty_successes(self):
        for doc in ({}, dict(message(), status="NO_SIRI_DATA"), dict(message(), sys="VM"),
                    dict(message(), servertime=NOW - 601), dict(message(), servertime=NOW + 1000),
                    dict(message(), result={}), message({}), dict(message(), servertime=True),
                    message(dict(row(), monitored="false")), message(dict(row(), lineref="bad\nname"))):
            with self.subTest(), self.assertRaises(p.ProviderError):
                self.fetch(doc)

    def test_explicit_config_no_arbitrary_url(self):
        for config in ({}, dict(self.config, provider="unknown"), dict(self.config, stop_id="../a"),
                       dict(self.config, stop_id="1?x=y"), dict(self.config, stop_name=""),
                       dict(self.config, url="http://example.invalid")):
            with self.subTest(), patch.object(p, "_network_bytes") as net, self.assertRaises(p.ProviderError):
                p.fetch_snapshot(config, NOW)
            net.assert_not_called()

    def test_local_envelope_validates_correspondence_and_age(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "offline.json"
            conf = dict(self.config, siri_file=str(f))
            with patch.object(p, "_network_bytes", side_effect=AssertionError("unexpected network")):
                for stop, age, ok in [("4", 1, True), ("5", 1, False), ("4", 601, False)]:
                    payload = dict(message(row()), servertime=NOW-age)
                    f.write_text(json.dumps({"stop_id": stop, "payload": payload}), encoding="utf-8")
                    if ok:
                        self.assertEqual(len(p.fetch_snapshot(conf, NOW)["arrivals"]), 1)
                    else:
                        with self.assertRaises(p.ProviderError):
                            p.fetch_snapshot(conf, NOW)

    def test_decode_errors_unavailable(self):
        for bad in (b"<html>not a feed</html>", b"[]", b"A"*(p.MAX_BYTES + 1)):
            with self.subTest(), patch.object(p, "_network_bytes", return_value=bad), self.assertRaises(p.ProviderError):
                p.fetch_snapshot(self.config, NOW)

    def test_no_network_by_import_or_for_invalid_time(self):
        with patch.object(p, "_network_bytes") as net, self.assertRaises(p.ProviderError):
            p.fetch_snapshot(self.config, True)
        net.assert_not_called()

    def test_unknown_stop_catalog_not_assumed(self):
        with patch.object(p, "_network_bytes", side_effect=p.ProviderError("provider unavailable")):
            with self.assertRaises(p.ProviderError):
                p.fetch_snapshot(self.config, NOW)

    def test_bounded_http_reader_oversize_and_no_redirects(self):
        class FakeReply(io.BytesIO):
            status = 200
            headers = {}
        opener = MagicMock()
        opener.open.return_value = FakeReply(b"A" * (p.MAX_BYTES + 1))
        with patch.object(p.request, "build_opener", return_value=opener), self.assertRaises(p.ProviderError):
            p._network_bytes("4")
        arg = opener.open.call_args.args[0]
        self.assertEqual(arg.full_url, "https://data.foli.fi/siri/sm/4")
        self.assertEqual(arg.get_method(), "GET")
        with self.assertRaises(p.ProviderError):
            p._NoRedirect().redirect_request(None, None, 301, "", {}, "https://invalid.example")

    def test_rejects_mislabeled_or_growing_data(self):
        class FakeReply(io.BytesIO):
            status = 200
            headers = {"Content-Encoding": "gzip"}
        opener = MagicMock()
        opener.open.return_value = FakeReply(b"A")
        with patch.object(p.request, "build_opener", return_value=opener), self.assertRaises(p.ProviderError):
            p._network_bytes("4")

    def test_attribution_preserved(self):
        snap = self.fetch(message())
        self.assertEqual(snap["source"], "foli")
        self.assertEqual(snap["attribution"], "© Föli / CC BY 4.0")

    def test_feed_reference_times_not_rewritten(self):
        r = row()
        del r["aimedarrivaltime"]
        got = self.fetch(message(r))["arrivals"][0]
        self.assertIsNone(got["scheduled_at"])
        self.assertTrue(got["realtime"])


if __name__ == "__main__":
    unittest.main()
