"""Registry tests: a geographic goal is not verified coverage."""
import unittest
from unittest.mock import patch
from floyd_next import providers, runner
from pathlib import Path

class CoverageTests(unittest.TestCase):
    def test_country_without_verified_source_stays_unavailable(self):
        rows=providers.coverage("RU")
        self.assertTrue(rows)
        self.assertFalse(any(row["status"]=="verified_live" for row in rows))
        self.assertTrue(all(row["country"]=="RU" for row in rows))
    def test_local_stop_ids_are_namespaced_by_operator(self):
        stops=[{"provider":"foli","stop_id":"4"},{"provider":"ru:spb:operator","stop_id":"4"}]
        self.assertEqual(len(runner.validate_config({"stops":stops})),2)
        self.assertNotEqual(runner.state_path(Path("."),"4","foli"),
                            runner.state_path(Path("."),"4","ru:spb:operator"))
        self.assertEqual(runner.state_path(Path("."),"4","foli"),runner.state_path(Path("."),"4"))
    def test_verified_foli_is_explicit_and_never_used_for_unknown_provider(self):
        self.assertEqual(providers.coverage("FI")[0]["status"],"verified_live")
        with patch("floyd_next.provider.fetch_snapshot",return_value={"fixture":True}) as fn:
            self.assertEqual(providers.fetch_configured({"provider":"foli"},1000),{"fixture":True})
            with self.assertRaises(ValueError):
                providers.fetch_configured({"provider":"russia"},1000)
            fn.assert_called_once_with({"provider":"foli"},1000)
if __name__=="__main__":unittest.main()
