import unittest
from unittest.mock import patch
from pathlib import Path
import run
import main as entry


class RunTest(unittest.TestCase):
    def test_pycharm_default_is_real_documented_foli_station(self):
        with patch.object(run.kiosk,"main",return_value=0) as cli:
            self.assertEqual(run.main([]),0)
            args=cli.call_args.args[0]
            self.assertIn("foli",args)
            self.assertIn("--windowed",args)
            self.assertEqual(args[args.index("--stop-id")+1],"4")
            self.assertTrue(Path(args[args.index("--config")+1]).is_file())

    def test_main_and_run_share_one_entrypoint(self):
        self.assertIs(entry.main,run.main)
        with patch.object(entry.kiosk,"main",return_value=0) as cli:
            self.assertEqual(entry.main([]),0)
            self.assertIn("foli",cli.call_args.args[0])

    def test_explicit_config_passes_through(self):
        with patch.object(run.kiosk,"main",return_value=0) as cli:
            self.assertEqual(run.main(["--help"]),0)
            cli.assert_called_once_with(["--help"])
