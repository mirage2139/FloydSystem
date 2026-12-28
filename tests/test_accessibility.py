"""Synthetic accessibility fixtures; no real routes, media, or devices."""
import json
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from floyd_next.accessibility import export_announcements, format_announcement
from floyd_next.state import update_state


NOW = 1_800_000_000


def event(seconds=120, kind="approaching", trip="a"):
    return {"trip_id": trip, "route": "12", "destination": "Остановка Тест",
            "arrival_at": NOW + seconds, "kind": kind}


def state(seconds=120, kind="approaching", trip="a"):
    e = event(seconds, kind, trip)
    return {"stop_id": "test", "stop_name": "Test stop", "observed_at": NOW,
            "checked_at": NOW, "status": "live", "source": "synthetic",
            "attribution": "Synthetic only",
            "announcements": [e],
            "arrivals": [{**e, "realtime": True, "scheduled_at": None}]}


def fake_wave(path):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 800)


class AccessibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / "output"

    def test_phrase_does_not_invent_eta(self):
        self.assertIn("12", format_announcement(event(), "ru"))
        self.assertIn("Остановка Тест", format_announcement(event(), "en"))
        self.assertNotIn("minute", format_announcement(event(), "en"))
        self.assertNotIn("минут", format_announcement(event(), "ru"))

    def test_minute_morphology_and_round_up(self):
        for seconds, ru, en in [(61, "2 минуты", "2 minutes"),
                                (181, "4 минуты", "4 minutes"),
                                (241, "5 минут", "5 minutes")]:
            with self.subTest(seconds=seconds):
                e = {**event(seconds), "remaining_seconds": seconds}
                self.assertIn(ru, format_announcement(e, "ru"))
                self.assertIn(en, format_announcement(e, "en"))
        e = {**event(60, "arriving"), "remaining_seconds": 60}
        self.assertIn("1 минуты", format_announcement(e, "ru"))
        self.assertIn("1 minute", format_announcement(e, "en"))

    def test_invalid_event_and_language(self):
        for bad in [{}, {**event(), "kind": "finished"},
                    {**event(), "route": "\n12"}, {**event(), "arrival_at": True},
                    {**event(), "remaining_seconds": 12}]:
            with self.assertRaises(ValueError):
                format_announcement(bad, "ru")
        with self.assertRaises(ValueError):
            format_announcement(event(), "xx")

    def test_default_is_text_only_no_subprocess(self):
        with patch("floyd_next.accessibility.subprocess.run") as run:
            result = export_announcements(state(), NOW, self.out)
        run.assert_not_called()
        self.assertEqual(len(result), 1)
        item = result[0]
        self.assertEqual(set(item["languages"]), {"ru", "en"})
        for info in item["languages"].values():
            self.assertEqual(info["audio_status"], "not_requested")
            self.assertIsNone(info["wav"])
            self.assertEqual(info["sign_status"], "not_configured")
            self.assertEqual((self.out / info["text_file"]).read_text(encoding="utf-8").strip(),
                             info["text"])
        self.assertEqual(json.loads((self.out / item["metadata_file"]).read_text()), item)
        self.assertEqual(item["source"], "synthetic")
        self.assertEqual(list(self.out.rglob("*.wav")), [])

    def test_dedup_persists_and_phases_independent(self):
        first = export_announcements(state(), NOW, self.out)
        self.assertEqual(len(first), 1)
        self.assertEqual(export_announcements(state(100), NOW, self.out), [])
        second = export_announcements(state(30, "arriving"), NOW, self.out)
        self.assertNotEqual(first[0]["event_id"], second[0]["event_id"])
        self.assertEqual(export_announcements(state(20, "arriving"), NOW, self.out), [])
        other_stop = {**state(), "stop_id": "other"}
        self.assertEqual(len(export_announcements(other_stop, NOW, self.out)), 1)

    def test_two_operators_with_same_local_ids_are_independent(self):
        a=export_announcements({**state(),"source":"synthetic:one"},NOW,self.out)
        b=export_announcements({**state(),"source":"synthetic:two"},NOW,self.out)
        self.assertEqual(len(a),1)
        self.assertEqual(len(b),1)
        self.assertNotEqual(a[0]["event_id"],b[0]["event_id"])

    def test_ignore_stale_expired_scheduled_and_unmatched(self):
        for bad in [
            {**state(), "status": "stale"},
            {**state(), "observed_at": NOW - 121},
            {**state(), "checked_at": NOW - 121},
            {**state(), "observed_at": NOW + 80},
            state(-1, "arriving"), state(700), state(30, "approaching"),
            {**state(), "arrivals": []},
            {**state(), "arrivals": [{**event(), "realtime": False}]},
            {**state(), "arrivals": [{**event(), "realtime": True, "route": "88"}]},
            {**state(), "arrivals": [{**event(), "realtime": True, "arrival_at": NOW+119}]},
            {**state(), "announcements": [{**event(), "arrival_at": True}]},
        ]:
            with self.subTest(bad=bad):
                self.assertEqual(export_announcements(bad, NOW, self.out), [])
        self.assertFalse(self.out.exists())

    def test_state_and_export_share_exact_prediction_boundaries(self):
        for seconds, expected in [(-1, None), (0, "arriving"), (60, "arriving"),
                                  (61, "approaching"), (300, "approaching"), (301, None)]:
            for realtime in (True, False):
                with self.subTest(seconds=seconds, realtime=realtime):
                    data = state(seconds, trip=f"{seconds}-{realtime}")
                    data["arrivals"][0]["realtime"] = realtime
                    updated = update_state(None, data, stop_id=data["stop_id"], now=NOW)
                    result = export_announcements(updated, NOW, self.out, languages=("ru",))
                    if expected and realtime:
                        self.assertEqual([x["kind"] for x in result], [expected])
                        self.assertEqual(result[0]["remaining_seconds"], seconds)
                        self.assertEqual(result[0]["source"], "synthetic")
                        self.assertEqual(result[0]["attribution"], "Synthetic only")
                    else:
                        self.assertEqual(result, [])

    def test_aged_event_crosses_phase_without_speaking_wrong_phrase(self):
        self.assertEqual(export_announcements(state(61), NOW+2, self.out), [])

    def test_file_name_never_contains_provider_fields(self):
        s = state(trip="../injection")
        s["announcements"][0]["route"] = "--voice=evil"
        s["arrivals"][0]["route"] = "--voice=evil"
        item = export_announcements(s, NOW, self.out)[0]
        self.assertRegex(item["event_id"], r"^[0-9a-f]{64}$")
        self.assertFalse((self.root / "injection").exists())

    def test_missing_engine_reports_text_fallback(self):
        with patch("floyd_next.accessibility.shutil.which", return_value=None):
            result = export_announcements(state(), NOW, self.out, synthesize=True, languages=("ru",))
        info = result[0]["languages"]["ru"]
        self.assertEqual(info["audio_status"], "unavailable")
        self.assertIsNone(info["wav"])

    def test_valid_local_wav_is_published_only_after_synthesis(self):
        def synth(command, **kw):
            self.assertFalse(kw.get("shell", False))
            self.assertEqual(command[1:3], ["-v", "ru"])
            self.assertEqual(command[-1], "--stdin")
            self.assertEqual(kw["timeout"], 10)
            self.assertIn("12", kw["input"].decode())
            fake_wave(command[command.index("-w")+1])
            return subprocess.CompletedProcess(command, 0)
        with patch("floyd_next.accessibility.shutil.which", return_value="/usr/bin/espeak-ng"), \
                patch("floyd_next.accessibility.subprocess.run", side_effect=synth):
            result = export_announcements(state(), NOW, self.out, synthesize=True, languages=("ru",))
        info = result[0]["languages"]["ru"]
        self.assertEqual(info["audio_status"], "generated")
        with wave.open(str(self.out / info["wav"]), "rb") as w:
            self.assertGreater(w.getnframes(), 0)

    def test_flite_fallback_uses_fixed_textfile_not_provider_content(self):
        def synth(command, **kw):
            self.assertIn("flite=textfile=en.txt:voice=kal", command)
            self.assertNotIn("--voice=evil", command)
            self.assertEqual(kw["input"], b"")
            self.assertIn("--voice=evil", (kw["cwd"] / "en.txt").read_text())
            fake_wave(kw["cwd"] / "en.wav")
            return subprocess.CompletedProcess(command, 0)
        s = state()
        for row in s["arrivals"] + s["announcements"]:
            row.update(route="--voice=evil", destination="Main Square")
        with patch("floyd_next.accessibility.shutil.which",
                   side_effect=lambda name: "/local/ffmpeg" if name == "ffmpeg" else None), \
                patch("floyd_next.accessibility.subprocess.run", side_effect=synth):
            r = export_announcements(s, NOW, self.out, synthesize=True)[0]
        self.assertEqual(r["languages"]["ru"]["audio_status"], "unavailable")
        self.assertEqual(r["languages"]["en"]["audio_engine"], "ffmpeg-flite")

    def test_flite_fallback_refuses_non_ascii_names_instead_of_dropping_them(self):
        with patch("floyd_next.accessibility.shutil.which",
                   side_effect=lambda name: "/local/ffmpeg" if name == "ffmpeg" else None), \
                patch("floyd_next.accessibility.subprocess.run") as run:
            r = export_announcements(state(), NOW, self.out, synthesize=True)[0]
        run.assert_not_called()
        self.assertEqual(r["languages"]["en"]["audio_status"], "unavailable")

    def test_bad_wave_or_timeout_cannot_leave_audio_artifact(self):
        for i, action in enumerate(("bad", "timeout", "exit")):
            def synth(command, **kwargs):
                path = Path(command[command.index("-w")+1])
                path.write_bytes(b"partial")
                if action == "timeout":
                    raise subprocess.TimeoutExpired(command, 10)
                return subprocess.CompletedProcess(command, 0 if action == "bad" else 1)
            with patch("floyd_next.accessibility.shutil.which", return_value="/local/espeak-ng"), \
                    patch("floyd_next.accessibility.subprocess.run", side_effect=synth):
                result = export_announcements(state(trip=str(i)), NOW, self.out,
                                              synthesize=True, languages=("en",))
            info = result[0]["languages"]["en"]
            self.assertEqual(info["audio_status"], "failed")
            self.assertIsNone(info["wav"])
        self.assertEqual(list(self.out.rglob("*.wav")), [])

    def manifest(self, **overrides):
        p = self.root / "media" / "manifest.json"
        p.parent.mkdir(exist_ok=True)
        phrase = format_announcement({**event(), "remaining_seconds":120}, "ru")
        data = {"language":"ru", "phrase":phrase, "route":"12",
                "destination":"Остановка Тест", "kind":"approaching",
                "video":"reviewed.mp4", "license":"CC BY 4.0", "approved":True}
        data.update(overrides)
        p.write_text(json.dumps({"version":1,"entries":[data]}, ensure_ascii=False))
        return p

    def test_manifest_exact_route_phrase_and_approval_only(self):
        for i, override in enumerate([{"route":"88"},{"phrase":"Different"},
                                      {"destination":"wrong"}, {"approved":False},
                                      {"license":""},{"video":"../outside.mp4"},
                                      {"video":"https://example.invalid/video.mp4"},
                                      {"video":"absent.mp4"}]):
            p = self.manifest(**override)
            (p.parent / "reviewed.mp4").write_bytes(b"\0\0\0\x18ftypisom\0\0\0\0isommp42")
            (self.root / "outside.mp4").write_bytes(b"forbidden")
            result = export_announcements(state(trip=str(i)), NOW, self.out, sign_manifest=p)
            self.assertIsNone(result[0]["languages"]["ru"]["sign_video"])
        self.assertEqual(list(self.out.rglob("*.mp4")), [])

    def test_matching_operator_manifest_can_attach_local_reviewed_media(self):
        p = self.manifest()
        fixture = b"\0\0\0\x18ftypisom\0\0\0\0isommp42"
        (p.parent / "reviewed.mp4").write_bytes(fixture)
        result = export_announcements(state(), NOW, self.out, sign_manifest=p)[0]
        self.assertEqual(result["languages"]["ru"]["sign_status"], "available")
        self.assertEqual((self.out / result["languages"]["ru"]["sign_video"]).read_bytes(), fixture)
        self.assertIsNone(result["languages"]["en"]["sign_video"])

    def test_symlink_and_duplicate_manifest_are_not_exposed(self):
        p = self.manifest()
        external = self.root / "outside.mp4"
        external.write_bytes(b"\0\0\0\x18ftypisom\0\0\0\0isommp42")
        try:
            (p.parent / "reviewed.mp4").symlink_to(external)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks disabled")
        result = export_announcements(state(), NOW, self.out, sign_manifest=p)[0]
        self.assertIsNone(result["languages"]["ru"]["sign_video"])
        (p.parent / "reviewed.mp4").unlink()
        (p.parent / "reviewed.mp4").write_bytes(external.read_bytes())
        m = json.loads(p.read_text())
        m["entries"] *= 2
        p.write_text(json.dumps(m))
        result = export_announcements(state(trip="b"), NOW, self.out, sign_manifest=p)[0]
        self.assertIsNone(result["languages"]["ru"]["sign_video"])

    def test_failed_publication_never_leaves_partial_event_dir(self):
        with patch("floyd_next.accessibility.os.rename", side_effect=OSError("test failure")):
            with self.assertRaises(OSError):
                export_announcements(state(), NOW, self.out)
        self.assertEqual(list(self.out.iterdir()), [])


class TransportModeAnnouncementTests(unittest.TestCase):
    def test_mode_is_explicit_and_never_guessed(self):
        for mode, ru, en in (("tram","Трамвай","Tram"),("trolleybus","Троллейбус","Trolleybus"),
                             ("bus","Автобус","Bus"),("unknown","Маршрут","Route"),
                             ("invalid","Маршрут","Route")):
            item={**event(),"mode":mode}
            self.assertTrue(format_announcement(item,"ru").startswith(ru+" "))
            self.assertTrue(format_announcement(item,"en").startswith(en+" "))

    def test_mode_in_export_matches_the_confirmed_row(self):
        from floyd_next.accessibility import _valid_events
        snapshot=state()
        snapshot["arrivals"][0]["mode"]="tram"
        snapshot["announcements"][0]["mode"]="bus"
        self.assertEqual(list(_valid_events(snapshot,NOW,120)),[])
        snapshot["announcements"][0]["mode"]="tram"
        self.assertEqual(list(_valid_events(snapshot,NOW,120))[0]["mode"],"tram")


if __name__ == "__main__":
    unittest.main()
