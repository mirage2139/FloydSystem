"""State transitions use a synthetic clock and fixture trips; no provider calls."""
import errno
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from floyd_next.state import read_state, update_state, write_state


T = 1_800_000_000


def snap(seconds, *, at=T, stop="demo", trip="a"):
    return {"stop_id": stop, "stop_name": "Test stop", "observed_at": at,
            "arrivals": [{"trip_id": trip, "route": "12", "destination": "Terminus",
                          "arrival_at": at + seconds, "scheduled_at": None, "realtime": True}]}


def poll(previous, snapshot, now=T, **kwargs):
    return update_state(previous, snapshot, stop_id="demo", now=now, **kwargs)


def kinds(state):
    return [event["kind"] for event in state["announcements"]]


class StateTests(unittest.TestCase):
    def test_exact_thresholds_not_last_digit_or_truncated_minutes(self):
        for seconds, expected in [(12 * 60, []), (361, []), (301, []),
                                  (300, ["approaching"]), (61, ["approaching"]),
                                  (60, ["arriving"]), (0, ["arriving"]), (-1, [])]:
            with self.subTest(seconds=seconds):
                self.assertEqual(kinds(poll(None, snap(seconds))), expected)

    def test_only_one_event_per_trip_per_phase_after_delay_or_restart(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "nested/state.json"
            state = None
            for i, (eta, expected) in enumerate([(760, []), (300, ["approaching"]),
                                                (290, []), (55, ["arriving"]),
                                                (250, []), (12, [])]):
                state = poll(state, snap(eta, at=T+i), now=T+i)
                self.assertEqual(kinds(state), expected)
                write_state(path, state)
                self.assertEqual(read_state(path), state)
                state = read_state(path)

    def test_two_trips_on_same_route_announced_independently(self):
        s = snap(100)
        s["arrivals"] += snap(40, trip="b")["arrivals"]
        state = poll(None, s)
        self.assertEqual([x["trip_id"] for x in state["arrivals"]], ["b", "a"])
        self.assertEqual(kinds(state), ["arriving", "approaching"])

    def test_stale_data_is_never_announced(self):
        s = snap(250)
        state = poll(None, s, now=T+121)
        self.assertEqual(state["status"], "stale")
        self.assertEqual(state["observed_at"], T)
        self.assertEqual(kinds(state), [])
        self.assertEqual(poll(None, s, now=T+120)["status"], "live")

    def test_error_retains_only_last_known_data_for_selected_stop(self):
        prev = poll(None, snap(600))
        state = poll(prev, snap(30, at=T+1), now=T+1, error=True)
        self.assertEqual((state["status"], state["observed_at"], kinds(state)),
                         ("stale", T, []))
        self.assertEqual(state["arrivals"], prev["arrivals"])
        wrong = snap(30, stop="other")
        self.assertEqual(poll(None, wrong)["status"], "unavailable")
        self.assertEqual(poll(prev, wrong)["status"], "stale")
        self.assertEqual(update_state(prev, None, stop_id="other", now=T)["arrivals"], [])

    def test_bad_future_or_partial_snapshot_cannot_replace_good_data(self):
        prev = poll(None, snap(600))
        bad = snap(30)
        del bad["arrivals"][0]["arrival_at"]
        bad_bool = snap(30)
        bad_bool["arrivals"][0]["arrival_at"] = True
        duplicate = snap(30)
        duplicate["arrivals"] *= 2
        for s in [None, {}, bad, bad_bool, duplicate, snap(30, at=T+16)]:
            with self.subTest(s=s):
                st = poll(prev, s)
                self.assertEqual((st["status"], st["arrivals"], kinds(st)),
                                 ("stale", prev["arrivals"], []))
                self.assertEqual(poll(None, s)["status"], "unavailable")

    def test_old_reply_cannot_rewind_cache_and_empty_live_feed_replaces_it(self):
        prev = poll(None, snap(300))
        late = poll(prev, snap(20, at=T-1), now=T+1)
        self.assertEqual((late["observed_at"], late["status"], kinds(late)), (T, "stale", []))
        cleared = poll(late, {**snap(300, at=T+2), "arrivals": []}, now=T+2)
        self.assertEqual((cleared["status"], cleared["arrivals"]), ("live", []))

    def test_repeated_snapshot_cannot_synthesize_an_arrival(self):
        s = snap(61)
        st = poll(None, s)
        self.assertEqual(kinds(poll(st, s, now=T+2)), [])
        fresh = poll(st, snap(59, at=T+2), now=T+2)
        self.assertEqual(kinds(fresh), ["arriving"])

    def test_history_capacity_does_not_evict_recently_announced_trips(self):
        with patch("floyd_next.state.MAX_HISTORY", 1):
            a = poll(None, snap(100))
            b = poll(a, snap(30, trip="b", at=T+1), now=T+1)
            self.assertEqual(kinds(b), [])
            self.assertEqual(kinds(poll(b, snap(90, at=T+2), now=T+2)), [])
            self.assertEqual(kinds(poll(b, snap(10, at=T+2), now=T+2)), ["arriving"])

    def test_same_trip_id_two_stops_do_not_share_history(self):
        first = poll(None, snap(30))
        other = update_state(first, snap(30, stop="other"), stop_id="other", now=T)
        self.assertEqual(kinds(other), ["arriving"])

    def test_schedule_only_and_missing_prediction_never_generate_speech(self):
        for flag in (False, None):
            s = snap(40)
            if flag is None:
                del s["arrivals"][0]["realtime"]
            else:
                s["arrivals"][0]["realtime"] = flag
            old = poll(None, s)
            self.assertFalse(old["arrivals"][0]["realtime"])
            self.assertEqual(kinds(old), [])
            forecast = poll(old, snap(39, at=T+1), now=T+1)
            self.assertTrue(forecast["arrivals"][0]["realtime"])
            self.assertEqual(kinds(forecast), ["arriving"])

    def test_attribution_survives_provider_outage(self):
        s = {**snap(400), "source": "Föli", "attribution": "© Föli / CC BY 4.0"}
        for st in (poll(None, s), poll(poll(None, s), None, now=T+1)):
            self.assertEqual((st["source"], st["attribution"]), (s["source"], s["attribution"]))

    def test_small_provider_clock_skew_is_accepted(self):
        self.assertEqual(poll(None, snap(30, at=T+5))["status"], "live")

    def test_history_refreshes_on_live_delay_but_not_timetable(self):
        prev = poll(None, snap(100))
        delayed = poll(prev, snap(900, at=T+1), now=T+1)
        self.assertEqual(delayed["announced"]["a"], {"level": 1, "last_seen": T+1})
        self.assertEqual(kinds(delayed), [])
        scheduled = snap(100, at=T+2)
        scheduled["arrivals"][0]["realtime"] = False
        next_state = poll(delayed, scheduled, now=T+2)
        self.assertEqual(next_state["announced"], delayed["announced"])
        self.assertEqual(kinds(next_state), [])
        # Later prediction still advances the phase exactly once.
        imminent = poll(next_state, snap(10, at=T+3), now=T+3)
        self.assertEqual(kinds(imminent), ["arriving"])

    def test_expired_history_does_not_accumulate_forever(self):
        prev = poll(None, snap(60))
        st = poll(prev, {**snap(0, at=T+86401), "arrivals": []}, now=T+86401)
        self.assertFalse(st["announced"])

    def test_missing_corrupt_or_unexpected_state_is_safe(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "state.json"
            self.assertIsNone(read_state(path))
            for bad in (b"{", b"[]", b"\xff", b"{}"):
                path.write_bytes(bad)
                self.assertIsNone(read_state(path))

    def test_failed_replace_preserves_previous_file_and_cleans_temp(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "state.json"
            old = poll(None, snap(120))
            write_state(path, old)
            with patch("floyd_next.state.os.replace", side_effect=OSError(errno.EIO, "mock")):
                with self.assertRaises(OSError):
                    write_state(path, poll(old, snap(30, at=T+1), now=T+1))
            self.assertEqual(read_state(path), old)
            self.assertEqual(list(path.parent.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
