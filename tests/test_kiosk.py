import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock

from floyd_next import kiosk


class KioskTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.config = self.root / "station.json"
        self.config.write_text(json.dumps({"stops":[{"stop_id":"4","provider":"foli","stop_name":"Turun linna"}]}))
        self.base = ["--config",str(self.config),"--state-dir",str(self.root/"state"),"--stop-id","4"]

    def test_watches_transport_and_weather_then_closes_workers(self):
        first, second = Mock(), Mock()
        first.poll.return_value=None
        second.poll.return_value=None
        with patch.object(kiosk.subprocess,"Popen",side_effect=[first,second]) as popen:
            with patch.object(kiosk.passenger,"main",return_value=0) as gui:
                result=kiosk.main([*self.base,"--weather-noncommercial","--lat","60.435","--lon","22.228",
                                   "--voice","ru-en","--timezone","Europe/Helsinki"])
        self.assertEqual(result,0)
        commands=[c.args[0] for c in popen.call_args_list]
        self.assertIn("poll",commands[0])
        self.assertIn("--watch",commands[0])
        self.assertIn("floyd_next.weather_auto",commands[1])
        self.assertIn("--watch",commands[1])
        self.assertIn("Turun linna",gui.call_args.args[0])
        self.assertIn("ru-en",gui.call_args.args[0])
        first.terminate.assert_called_once(); second.terminate.assert_called_once()

    def test_default_does_not_start_weather(self):
        worker=Mock()
        worker.poll.return_value=0
        with patch.object(kiosk.subprocess,"Popen",return_value=worker) as popen:
            with patch.object(kiosk.passenger,"main",return_value=0):
                self.assertEqual(kiosk.main(self.base),0)
        popen.assert_called_once()
        worker.terminate.assert_not_called()

    def test_wrong_stop_and_unapproved_weather_never_start_children(self):
        with patch.object(kiosk.subprocess,"Popen") as popen:
            for opts in (["--stop-id","100"],["--lat","59.99","--lon","30.37"],
                         ["--weather-noncommercial","--lat","nan","--lon","30"],
                         ["--weather-noncommercial","--lat","59","--lon","30","--weather","weather.json"]):
                with self.assertRaises(SystemExit):
                    kiosk.main([*self.base,*opts])
        popen.assert_not_called()

    def test_component_pack_raster_and_voice_eta_reach_passenger(self):
        worker=Mock()
        worker.poll.return_value=0
        with patch.object(kiosk.subprocess,"Popen",return_value=worker):
            with patch.object(kiosk.passenger,"main",return_value=0) as gui:
                result=kiosk.main([*self.base,"--sign-components","signs.json","--sign-cache","cache",
                                   "--station-raster","map.json","--voice","ru-en","--voice-eta"])
        self.assertEqual(result,0)
        args=gui.call_args.args[0]
        for option,val in (("--sign-components","signs.json"),("--sign-cache","cache"),("--station-raster","map.json")):
            self.assertEqual(args[args.index(option)+1],val)
        self.assertIn("--voice-eta",args)

    def test_gui_failure_closes_workers(self):
        worker=Mock()
        worker.poll.return_value=None
        with patch.object(kiosk.subprocess,"Popen",return_value=worker):
            with patch.object(kiosk.passenger,"main",return_value=2):
                self.assertEqual(kiosk.main(self.base),2)
        worker.terminate.assert_called_once()

    def test_worker_timeout_kills(self):
        worker=Mock()
        worker.poll.return_value=None
        worker.wait.side_effect=[subprocess.TimeoutExpired("test",5),0]
        kiosk.close_workers([worker])
        worker.terminate.assert_called_once()
        worker.kill.assert_called_once()
