import unittest
from unittest.mock import patch
from pathlib import Path
import run
import main as entry


class RunTest(unittest.TestCase):
    def test_pycharm_default_is_spb_preview(self):
        with patch.object(entry.spb_preview,"main",return_value=0) as cli:
            self.assertEqual(run.main([]),0)
            args=cli.call_args.args[0]
            self.assertIn("--mirror-preview",args)
            self.assertIn("--weather-noncommercial",args)
            self.assertNotIn("foli",args)

    def test_main_and_run_share_one_entrypoint(self):
        self.assertIs(entry.main,run.main)

    def test_optional_foli_demo(self):
        with patch.object(entry.kiosk,"main",return_value=0) as cli:
            self.assertEqual(entry.main(["--demo-foli"]),0)
            args=cli.call_args.args[0]
            self.assertIn("foli",args)
            self.assertEqual(args[args.index("--stop-id")+1],"4")
            self.assertTrue(Path(args[args.index("--config")+1]).is_file())

    def test_explicit_config_passes_through(self):
        with patch.object(run.kiosk,"main",return_value=0) as cli:
            self.assertEqual(run.main(["--help"]),0)
            cli.assert_called_once_with(["--help"])

    def test_other_platform_passes_through(self):
        with patch.object(entry.spb_preview,"main",return_value=0) as cli:
            self.assertEqual(entry.main(["--spb-preview","--stop-id","15632"]),0)
            cli.assert_called_once_with(["--mirror-preview","--stop-id","15632"])
