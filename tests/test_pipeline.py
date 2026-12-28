"""Cross-component test with labeled synthetic SIRI records only."""
import json
import tempfile
import unittest
from pathlib import Path
from floyd_next.runner import load_config, poll_once
from floyd_next.dashboard import render_dashboard

class PipelineTests(unittest.TestCase):
    def test_explicit_local_source_live_to_stale_without_fabrication(self):
        now=1_800_000_000
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            feed=root/"fixture.json"
            conf=root/"config.json"
            conf.write_text(json.dumps({"stops":[{"provider":"foli","stop_id":"4",
                "stop_name":"Synthetic stop","siri_file":str(feed)}]}),encoding="utf-8")
            sample={"lineref":"SIM-A","datedvehiclejourneyref":"T1",
                "dataframeref":"SYNTH-DAY","destinationdisplay":"Synthetic destination",
                "recordedattime":now,"monitored":True,
                "expectedarrivaltime":now+120,"aimedarrivaltime":now+150,
                "originaimeddeparturetime":now-300}
            payload={"sys":"SM","status":"OK","servertime":now,"result":[sample]}
            feed.write_text(json.dumps({"stop_id":"4","payload":payload}),encoding="utf-8")
            cfg=load_config(conf)
            out=root/"state"
            live=poll_once(cfg,out,now=now)[0]
            self.assertEqual(live["status"],"live")
            self.assertEqual(len(live["announcements"]),1)
            self.assertIn("SIM-A",render_dashboard([live],now))
            self.assertIn("CC BY 4.0",render_dashboard([live],now))
            again=poll_once(cfg,out,now=now+5)[0]
            self.assertEqual(again["announcements"],[])
            feed.write_text("invalid",encoding="utf-8")
            stale=poll_once(cfg,out,now=now+10)[0]
            self.assertEqual(stale["status"],"stale")
            self.assertEqual(stale["observed_at"],now)
            self.assertEqual(stale["announcements"],[])
            self.assertIn("Устарело",render_dashboard([stale],now+10))
            self.assertNotIn("Приближается",render_dashboard([stale],now+10))
if __name__=="__main__":unittest.main()
