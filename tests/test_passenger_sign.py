"""Synthetic fixtures only. Header bytes exercise selection, not video decoding."""
import json
import tempfile
import unittest
from pathlib import Path

from floyd_next.accessibility import format_announcement
from floyd_next.passenger_sign import select_sign


class PassengerSignTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.manifest = self.root / "pack.json"
        self.video = self.root / "foz.mp4"
        self.video.write_bytes(b"\x00\x00\x00\x18ftypisom")
        self.row = dict(trip_id="t", route="40", destination="Depot",
                        arrival_at=1090, realtime=True)
        self.state = dict(stop_id="stop", stop_name="Station", status="live", source="fixture",
                          observed_at=999, checked_at=1000, arrivals=[self.row], announcements=[])
        self.entry = dict(language="ru", source="fixture", stop_id="stop", route="40",
                          kind="approaching", caption="Маршрут 40 рядом с остановкой.",
                          approved=True, license="operator permission", sign_language="РЖЯ",
                          video="foz.mp4")

    def pack(self, *, entries=(), routes=None):
        data = {"version": 1, "entries": list(entries),
                "route_clips": [self.entry] if routes is None else routes}
        self.manifest.write_text(json.dumps(data), encoding="utf-8")

    def sign(self, now=1000):
        return select_sign(self.state, now, self.manifest)

    def test_existing_route_movie_and_caption_survive_dedup(self):
        self.pack()
        self.assertEqual(self.sign().path, self.video)
        self.assertEqual(self.sign().language, "РЖЯ")
        self.assertEqual(self.sign().caption, self.entry["caption"])
        self.assertEqual(self.sign(1001), self.sign())

    def test_exact_announcement_preferred_and_recomputed(self):
        event = dict(self.row, kind="approaching", remaining_seconds=90)
        phrase = format_announcement(event, "ru")
        full = dict(self.entry, phrase=phrase, destination="Depot")
        self.pack(entries=[full])
        self.assertEqual(self.sign().caption, phrase)
        self.row["destination"] = "New depot"
        self.assertEqual(self.sign().caption, self.entry["caption"])

    def test_mode_and_freshness(self):
        self.pack()
        self.assertIsNone(self.sign(1030))  # next phase, no matching recording
        self.assertIsNone(self.sign(1091))  # trip gone
        self.row["arrival_at"] = 1210
        self.assertIsNone(self.sign(1121))  # first observation expired
        self.state["status"] = "stale"
        self.assertIsNone(self.sign())
        self.state["status"] = "unavailable"
        self.assertIsNone(self.sign())

    def test_nearest_timetable_or_other_route_never_replaced(self):
        self.pack()
        earlier = dict(self.row, arrival_at=1065, trip_id="other", route="13", realtime=False)
        self.state["arrivals"].append(earlier)
        self.assertIsNone(self.sign())
        earlier["realtime"] = True
        self.assertIsNone(self.sign())

    def test_wrong_stop_source_ambiguous_or_unreviewed(self):
        for delta in [{"stop_id": "other"}, {"source": "other"}, {"approved": False},
                      {"license": ""}, {"caption": ""}]:
            self.pack(routes=[dict(self.entry, **delta)])
            self.assertIsNone(self.sign())
        self.pack(routes=[self.entry, self.entry])
        self.assertIsNone(self.sign())

    def test_unsafe_video_paths_bad_header_and_symlink(self):
        for path in ["../foz.mp4", "/foz.mp4", "https://example.org/a.mp4", "C:\\foz.mp4"]:
            self.pack(routes=[dict(self.entry, video=path)])
            self.assertIsNone(self.sign())
        self.pack()
        self.video.write_bytes(b"not video")
        self.assertIsNone(self.sign())
        self.video.unlink()
        self.video.symlink_to(self.manifest)
        self.assertIsNone(self.sign())

    def test_unavailable_sign_language_not_inferred(self):
        self.entry.pop("sign_language")
        self.pack()
        self.assertEqual(self.sign().language, "")
        self.manifest.unlink()
        self.assertIsNone(self.sign())
        self.assertIsNone(select_sign(self.state, 1000, None))
