"""Offline passenger voice acceptance tests. Never open an audio device."""
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from floyd_next.passenger_voice import Ledger, Voice, open_voice
from floyd_next.state import update_state

NOW = 1_800_000_000


def state(seconds=12, *, now=NOW, realtime=True, previous=None, route="40", dest="Вокзал", stop="s", source="fixture"):
    arrival = {"trip_id": "bus", "route": route, "destination": dest, "arrival_at": now + seconds,
               "scheduled_at": now + seconds, "realtime": realtime}
    return update_state(previous, {"stop_id": stop, "stop_name": "Тест", "arrivals": [arrival],
                                  "observed_at": now, "source": source}, stop_id=stop, now=now)


class Proc:
    def __init__(self): self.status = None
    def poll(self): return self.status
    def kill(self): self.status = -9
    def wait(self, timeout=None): return self.status


class VoiceTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        def play(engine, lang, phrase, volume):
            self.calls.append((lang, phrase, volume))
            return Proc()
        self.voice = Voice("s", "ru-en", 45, Ledger(":memory:"), "test-engine", play=play)
        self.addCleanup(self.voice.close)

    def test_bilingual_serial_dedup_without_audio(self):
        s = state()
        self.voice.tick(s, NOW)
        self.voice.tick(s, NOW+1)
        self.assertEqual(self.calls, [("ru", "Маршрут 40, направление: Вокзал. Ожидается прибытие.", 45)])
        self.voice.proc.status = 0
        # The next poll clears transient events but confirms this exact trip.
        newer = state(9, now=NOW+3, previous=s)
        self.assertEqual(newer["announcements"], [])
        self.voice.tick(newer, NOW+3)
        self.assertEqual(self.calls[-1], ("en", "Route 40 to Вокзал. Arrival expected.", 45))
        self.voice.proc.status = 0
        self.voice.tick(s, NOW+4)
        self.voice.tick(s, NOW+5)
        self.assertEqual(len(self.calls), 2)

    def test_stale_cancels_both_current_and_pending(self):
        s = state(230)
        self.voice.tick(s, NOW)
        proc = self.voice.proc
        self.voice.tick(s, NOW+121)
        self.assertEqual(proc.status,-9)
        self.assertIsNone(self.voice.proc)
        self.assertEqual(len(self.calls), 1)

    def test_schedule_missing_stop_offline_do_not_speak(self):
        for s in (None, {}, state(realtime=False), state(stop="other"),
                  {**state(), "status":"stale"}, {**state(), "observed_at":NOW+50}):
            self.voice.tick(s,NOW)
        self.assertEqual(self.calls, [])

    def test_changed_phase_supersedes_and_cancels_previous(self):
        s = state(90)
        self.voice.tick(s,NOW)
        prev = self.voice.proc
        new = state(55, now=NOW+35, previous=s)
        self.voice.tick(new,NOW+35)
        self.assertEqual(prev.status,-9)
        self.assertEqual(self.calls[-1][0], "ru")
        self.assertIn("прибытие", self.calls[-1][1])
        self.assertEqual(len(self.calls),2)

    def test_ledger_atomic_language_scope_and_monotonic_phases(self):
        key=("source","stop","trip","40","dest","arriving")
        l=self.voice.ledger
        self.assertTrue(l.claim(key,"ru",NOW))
        self.assertFalse(l.claim(key,"ru",NOW))
        self.assertFalse(l.claim((*key[:-1],"approaching"),"ru",NOW+1))
        self.assertTrue(l.claim(key,"en",NOW+1))
        self.assertTrue(l.claim(("another",*key[1:]),"ru",NOW+1))
        self.assertTrue(l.claim(key,"ru",NOW+86400))

    def test_changed_destination_aborts_inflight(self):
        s = state()
        self.voice.tick(s,NOW)
        proc = self.voice.proc
        self.voice.tick(state(11, now=NOW+1, previous=s, dest="Музей"),NOW+1)
        self.assertEqual(proc.status,-9)
        self.assertEqual(len(self.calls),1)

    def test_opt_in_and_zero_volume_and_snapshots_no_side_effects(self):
        for mode, volume, snapshot in (("off", 50, None),("ru",0,None),("ru-en",90,"a.png")):
            args=SimpleNamespace(voice=mode, voice_volume=volume, snapshot=snapshot)
            with patch("shutil.which", side_effect=AssertionError("no discovery")):
                self.assertIsNone(open_voice(args))

    def test_missing_engine_degrades_visually(self):
        with patch("shutil.which", return_value=None):
            self.assertIsNone(open_voice(SimpleNamespace(voice="ru",voice_volume=55,snapshot=None)))

    def test_storage_and_engine_failure_never_kill_board(self):
        with patch.object(self.voice.ledger,"claim",side_effect=sqlite3.OperationalError("locked")):
            self.voice.tick(state(),NOW)
        self.assertTrue(self.voice.muted)
        self.assertEqual(self.calls,[])

    def test_slow_driver_does_not_block_or_overlap_on_cancel(self):
        class SlowExit(Proc):
            def __init__(self):
                super().__init__()
                self.kills = 0
            def kill(self):
                self.kills += 1
            def wait(self, timeout=None):
                raise AssertionError("must not wait in the GUI thread")
        def play(engine, lang, phrase, volume):
            self.calls.append(lang)
            return SlowExit()
        self.voice.play = play
        s = state(90)
        self.voice.tick(s, NOW)
        child = self.voice.proc
        newer = state(55, now=NOW+35, previous=s)
        self.voice.tick(newer, NOW+35)
        self.voice.tick(newer, NOW+36)
        self.assertEqual((child.kills, self.calls), (1, ["ru"]))
        child.status = -9
        self.voice.tick(newer, NOW+37)
        self.assertEqual(self.calls, ["ru","ru"])
        self.voice.proc.status = 0

    def test_failed_cancel_keeps_visual_loop_usable(self):
        self.voice.tick(state(), NOW)
        with patch.object(self.voice.proc, "kill", side_effect=OSError("test")):
            self.voice.tick(None, NOW+1)
            self.voice.tick(None, NOW+2)
        self.assertTrue(self.voice.muted)
        self.voice.tick(None, NOW+3)
        self.assertIsNone(self.voice.proc)

    def test_countdown_without_new_poll_event_does_not_synthesize_new_phase(self):
        s = state(65)
        self.voice.tick(s, NOW)
        self.voice.tick(s, NOW+10)
        self.assertIsNone(self.voice.proc)
        self.assertEqual(len(self.calls), 1)

    def test_optional_eta_is_recomputed_before_each_language(self):
        self.voice.announce_eta=True
        s=state(121)
        self.voice.tick(s,NOW)
        self.assertIn("3 минуты",self.calls[-1][1])
        self.voice.proc.status=0
        newer=state(119,now=NOW+2,previous=s)
        self.voice.tick(newer,NOW+2)
        self.assertIn("2 minutes",self.calls[-1][1])
        self.assertEqual(len(self.calls),2)
