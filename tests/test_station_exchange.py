"""Synthetic-only tests for the manually invoked station exchange."""
from copy import deepcopy
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import unittest

from floyd_next import station_exchange as exchange
from floyd_next import dashboard


NOW = 1735689600
KEY = bytes(range(32))  # deliberately public fixture, never a deployment key
OTHER_KEY = bytes(range(32, 64))


def station(**changes):
    return dict({
        "stop_id": "test-1", "stop_name": "Тестовая", "checked_at": NOW - 2,
        "observed_at": NOW - 10, "status": "live", "source": "foli",
        "attribution": "© Föli / CC BY 4.0", "arrivals": [
            {"trip_id": "PRIVATE-ID", "route": "Т1", "destination": "Тестовый парк",
             "arrival_at": NOW + 61, "scheduled_at": NOW + 70, "realtime": True,
             "other": "PRIVATE-ROW"}],
        "announced": {"private": "PRIVATE-HISTORY"},
        "announcements": [{"trip_id":"PRIVATE-ANNOUNCEMENT"}],
        "private": "PRIVATE-STATION",
    }, **changes)


class EnvelopeTests(unittest.TestCase):
    def test_digest_and_minimal_projection(self):
        envelope = exchange.make_envelope(station(), station_id="test-1", key=KEY, now=NOW)
        # Recompute independently, including exact domain separator and canonical JSON.
        canonical = json.dumps(envelope["payload"], sort_keys=True, ensure_ascii=False,
                               separators=(",", ":"), allow_nan=False).encode("utf-8")
        expected = hmac.new(KEY, b"FloydSystem station exchange v1\n" + canonical,
                            hashlib.sha256).hexdigest()
        self.assertEqual(envelope["mac"], expected)
        self.assertNotIn("PRIVATE-", json.dumps(envelope))
        state = exchange.verify_envelope(envelope, station_id="test-1", key=KEY, now=NOW)
        self.assertEqual(state["arrivals"][0], {
            "route":"Т1", "destination":"Тестовый парк",
            "arrival_at":NOW+61,"realtime":True
        })
        self.assertEqual(state["attribution"], "© Föli / CC BY 4.0")
        self.assertEqual(state["source"], "foli")

    def test_wrong_identity_key_tampering_and_version(self):
        good = exchange.make_envelope(station(), station_id="test-1", key=KEY, now=NOW)
        for kwargs in ({"station_id":"test-2","key":KEY},
                       {"station_id":"test-1","key":OTHER_KEY}):
            with self.assertRaises(exchange.ExchangeError):
                exchange.verify_envelope(good, now=NOW, **kwargs)
        modified = deepcopy(good)
        modified["payload"]["snapshot"]["arrivals"][0]["arrival_at"] += 600
        with self.assertRaises(exchange.ExchangeError):
            exchange.verify_envelope(modified, station_id="test-1",key=KEY,now=NOW)
        modified = deepcopy(good)
        modified["payload"]["version"] = True
        with self.assertRaises(exchange.ExchangeError):
            exchange.verify_envelope(modified, station_id="test-1",key=KEY,now=NOW)

    def test_freshness_and_skew(self):
        s = station(checked_at=NOW, observed_at=NOW)
        envelope = exchange.make_envelope(s, station_id="test-1", key=KEY, now=NOW)
        for now in (NOW + 301, NOW - 16):
            with self.assertRaises(exchange.ExchangeError):
                exchange.verify_envelope(envelope, station_id="test-1", key=KEY, now=now)
        exchange.verify_envelope(envelope, station_id="test-1", key=KEY, now=NOW - 15)
        near = exchange.make_envelope(station(checked_at=NOW,observed_at=NOW+15),
                                      station_id="test-1",key=KEY,now=NOW)
        with self.assertRaises(exchange.ExchangeError):
            exchange.verify_envelope(near,station_id="test-1",key=KEY,now=NOW-1)
        for invalid in (station(checked_at=NOW-301), station(checked_at=NOW+16),
                        station(observed_at=NOW+20), station(source="unknown"),
                        station(checked_at=True)):
            with self.assertRaises(exchange.ExchangeError):
                exchange.make_envelope(invalid,station_id="test-1",key=KEY,now=NOW)

    def test_stale_and_unavailable_are_not_promoted(self):
        stale = station(status="stale", observed_at=NOW-7200)
        value = exchange.verify_envelope(
            exchange.make_envelope(stale,station_id="test-1",key=KEY,now=NOW),
            station_id="test-1",key=KEY,now=NOW)
        self.assertEqual(value["status"],"stale")
        self.assertEqual(value["observed_at"],NOW-7200)
        gone = station(status="unavailable", observed_at=None, source="", attribution="", arrivals=[])
        value = exchange.verify_envelope(
            exchange.make_envelope(gone,station_id="test-1",key=KEY,now=NOW),
            station_id="test-1",key=KEY,now=NOW)
        self.assertEqual(value["status"],"unavailable")
        self.assertEqual(value["arrivals"],[])

    def test_invalid_id_and_key_length(self):
        for bad in ("..", "../outside", "A", "two/parts", "two\\parts", "a.json", "", "é", "a"*65):
            with self.subTest(bad=bad), self.assertRaises(exchange.ExchangeError):
                exchange.make_envelope(station(stop_id=bad),station_id=bad,key=KEY,now=NOW)
        with self.assertRaises(exchange.ExchangeError):
            exchange.make_envelope(station(),station_id="test-1",key=b"",now=NOW)


class FileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.inbox = self.root / "incoming"
        self.inbox.mkdir(mode=0o700)
        self.dashboard = self.root / "dashboard"
        self.dashboard.mkdir(mode=0o700)
        self.key = self.root / "test.key"
        self.key.write_bytes(KEY)
        self.key.chmod(0o600)
        self.state = self.root / "local-state.json"
        self.output = self.inbox / "snapshot.signed"

    def export(self, s, now=NOW, name=None):
        self.state.write_text(json.dumps(s),encoding="utf-8")
        out = self.output if name is None else self.inbox / name
        exchange.export_snapshot(self.state,out,station_id="test-1",key_file=self.key,now=now)
        return out

    def import_(self, path=None, now=NOW, station_id="test-1"):
        return exchange.import_snapshot(self.output if path is None else path,
                                        self.dashboard,station_id=station_id,
                                        key_file=self.key,now=now)

    def test_atomic_import_and_replay_watermark(self):
        self.export(station())
        dest = self.import_()
        self.assertEqual(dest,self.dashboard/"station-test-1.json")
        raw = dest.read_bytes()
        self.assertNotIn(b"PRIVATE-",raw)
        self.assertEqual(json.loads(raw)["checked_at"],NOW-2)
        with self.assertRaises(exchange.ExchangeError):
            self.import_()
        same = self.export(station(), now=NOW+10, name="same.signed")
        with self.assertRaises(exchange.ExchangeError):
            self.import_(same, now=NOW+10)
        self.assertEqual(dest.read_bytes(),raw)
        newer = self.export(station(checked_at=NOW+3), now=NOW+11, name="new.signed")
        self.import_(newer,now=NOW+11)
        self.assertEqual(json.loads(dest.read_bytes())["checked_at"],NOW+3)
        with self.assertRaises(exchange.ExchangeError):
            self.import_()

    def test_compatible_dashboard_and_separate_watermark(self):
        self.export(station())
        self.import_()
        states, partial = dashboard._read_states(self.dashboard)
        self.assertFalse(partial)
        self.assertEqual(len(states),1)
        self.assertNotIn("_exchange",states[0])
        html = dashboard.render_dashboard(states,NOW)
        for label in ("Актуально","Тестовая","Тестовый парк","2 мин","По данным транспорта",
                      "https://data.foli.fi/"):
            self.assertIn(label,html)
        self.assertNotIn("PRIVATE-",html)
        self.assertNotIn("Объявления",html)

    def test_existing_and_untrusted_paths_not_modified(self):
        self.export(station())
        with self.assertRaises(exchange.ExchangeError):
            self.export(station(stop_name="Не публиковать"))
        dest = self.dashboard/"station-test-1.json"
        dest.write_text("unmanaged",encoding="utf-8")
        with self.assertRaises(exchange.ExchangeError):
            self.import_()
        self.assertEqual(dest.read_text(encoding="utf-8"),"unmanaged")
        with self.assertRaises(exchange.ExchangeError):
            self.import_(station_id="test-2")
        self.assertFalse((self.dashboard/"station-test-2.json").exists())
        link = self.root / "linked-state"
        try:
            link.symlink_to(self.state)
        except (OSError, NotImplementedError):
            return
        with self.assertRaises(exchange.ExchangeError):
            exchange.export_snapshot(link,self.root/"another.signed",
                                     station_id="test-1",key_file=self.key,now=NOW)

    def test_corrupt_oversized_and_duplicate_envelopes(self):
        for blob in (b"garbage", b'{"payload":{},"payload":{},"mac":"x"}',
                     b"x"*(exchange.MAX_ENVELOPE_BYTES+1)):
            self.output.write_bytes(blob)
            with self.assertRaises(exchange.ExchangeError):
                self.import_()
            self.assertEqual(list(self.dashboard.iterdir()),[])

    def test_failed_publication_does_not_replace_previous_bytes(self):
        from unittest.mock import patch
        self.export(station())
        dest = self.import_()
        raw = dest.read_bytes()
        new = self.export(station(checked_at=NOW+3),NOW+11,"next.signed")
        with patch.object(exchange.os,"replace",side_effect=OSError("test I/O failure")):
            with self.assertRaises(exchange.ExchangeError):
                self.import_(new,now=NOW+11)
        self.assertEqual(dest.read_bytes(),raw)
        self.assertEqual(list(self.dashboard.iterdir()),[dest])
 
    def test_busy_station_refuses_and_no_key_in_output(self):
        self.export(station())
        lock = self.dashboard/".station-test-1.lock"
        lock.mkdir()
        with self.assertRaises(exchange.ExchangeError):
            self.import_()
        self.assertIn(lock,list(self.dashboard.iterdir()))
        self.assertNotIn(KEY,self.output.read_bytes())

    @unittest.skipUnless(os.name == "posix", "POSIX mode check")
    def test_public_key_file_refused(self):
        self.key.chmod(0o644)
        with self.assertRaises(exchange.ExchangeError):
            self.export(station())
        self.assertFalse(self.output.exists())
