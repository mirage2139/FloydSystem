"""Operator CLI integration for optional local accessibility export."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from floyd_next import __main__ as cli

class AccessibilityCLITests(unittest.TestCase):
    def test_synthesis_requires_explicit_directory(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            cli.main(["poll","--config","missing.json","--state-dir","state","--synthesize"])
        self.assertEqual(exc.exception.code,2)

    def test_announcement_export_is_opt_in(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            state_dir=root/"state"
            config=root/"config.json"
            config.write_text(json.dumps({"stops":[{"stop_id":"test"}]}))
            row={"stop_id":"test","status":"live","announcements":[]}
            args=["poll","--config",str(config),"--state-dir",str(state_dir)]
            with patch.object(cli, "poll_once",return_value=[row]), patch.object(cli,"_export_accessibility",return_value=(0,0)) as export, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(args),0)
                export.assert_not_called()
                self.assertEqual(cli.main(args+["--announce-dir",str(root/"out")]),0)
                export.assert_called_once()
                self.assertEqual(export.call_args.args[0],[row])
                self.assertEqual(export.call_args.args[1],root/"out")

    def test_real_pipeline_exports_bilingual_fixture_with_no_network(self):
        now=1_800_000_000
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            feed=root/"fixture.json"
            conf=root/"config.json"
            conf.write_text(json.dumps({"stops":[{"provider":"foli","stop_id":"4",
                "stop_name":"Synthetic stop","siri_file":str(feed)}]}),encoding="utf-8")
            sample={"lineref":"12","datedvehiclejourneyref":"T1",
                "dataframeref":"SYNTH-DAY","destinationdisplay":"Main Square",
                "recordedattime":now,"monitored":True,
                "expectedarrivaltime":now+120,"aimedarrivaltime":now+150,
                "originaimeddeparturetime":now-300}
            payload={"sys":"SM","status":"OK","servertime":now,"result":[sample]}
            feed.write_text(json.dumps({"stop_id":"4","payload":payload}),encoding="utf-8")
            args=["poll","--config",str(conf),"--state-dir",str(root/"state"),
                  "--announce-dir",str(root/"out")]
            with patch.object(cli.time,"time",return_value=now),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.main(args),0)
                self.assertEqual(cli.main(args),0)
            manifests=list((root/"out").glob("*/announcement.json"))
            self.assertEqual(len(manifests),1)
            event=json.loads(manifests[0].read_text())
            self.assertEqual(set(event["languages"]),{"ru","en"})
            self.assertTrue((manifests[0].parent/"ru.txt").is_file())
            self.assertTrue((manifests[0].parent/"en.txt").is_file())
    def test_output_must_be_separate_from_station_state(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.main(["poll","--config","missing.json","--state-dir",str(root),"--announce-dir",str(root)])
if __name__=="__main__": unittest.main()
