import json
import tempfile
import unittest
from pathlib import Path
from floyd_next import runner

class RunnerTests(unittest.TestCase):
    def test_validate_rejects_duplicate_and_invalid_ids(self):
        for stops in ([{"stop_id":"A"},{"stop_id":"A"}], [{"stop_id":""}], [{"stop_id":"A\nB"}]):
            with self.subTest(stops=stops):
                with self.assertRaises(ValueError):
                    runner.validate_config({"stops":stops})
    def test_paths_do_not_use_untrusted_stop_ids(self):
        with tempfile.TemporaryDirectory() as td:
            p=runner.state_path(Path(td), "../../a:b")
            self.assertEqual(p.parent, Path(td))
            self.assertEqual(p.suffix, ".json")
            self.assertNotEqual(p, runner.state_path(Path(td), "a:b"))
    def test_poll_continues_after_provider_failure_preserves_state(self):
        stops=[{"stop_id":"1"},{"stop_id":"2"}]
        with tempfile.TemporaryDirectory() as td:
            def ok(config, now):
                return {"stop_id": config["stop_id"], "stop_name":"Тестовая остановка","observed_at":now,"source":"fixture","attribution":"Synthetic fixture",
                        "arrivals":[{"trip_id":"trip-"+config["stop_id"],"route":"7","destination":"Тест","arrival_at":now+120,"scheduled_at":now+60,"realtime":True}]}
            states=runner.poll_once(stops,Path(td),now=1000,fetcher=ok)
            self.assertEqual([s["status"] for s in states],["live","live"])
            def mixed(config,now):
                if config["stop_id"]=="1": raise OSError("fixture failure")
                return ok(config,now)
            states=runner.poll_once(stops,Path(td),now=1040,fetcher=mixed)
            self.assertEqual(states[0]["status"],"stale")
            self.assertEqual(states[0]["observed_at"],1000)
            self.assertEqual(states[0]["announcements"],[])
            self.assertEqual(states[1]["status"],"live")
            self.assertEqual(json.loads(runner.state_path(Path(td),"1").read_text())["status"],"stale")
    def test_failed_cycles_back_off_and_recover(self):
        self.assertEqual(runner.next_delay(60,0),60)
        self.assertEqual(runner.next_delay(60,1),120)
        self.assertEqual(runner.next_delay(60,2),240)
        self.assertEqual(runner.next_delay(60,99),600)
        self.assertEqual(runner.next_delay(1200,5),1200)
    def test_one_missing_stop_has_no_invented_values(self):
        with tempfile.TemporaryDirectory() as td:
            def fail(config,now): raise TimeoutError()
            state=runner.poll_once([{"stop_id":"id"}], Path(td),now=1000,fetcher=fail)[0]
            self.assertEqual(state["status"],"unavailable")
            self.assertEqual(state["arrivals"],[])
            self.assertIsNone(state["observed_at"])
if __name__=="__main__": unittest.main()
