"""Offline current-conditions adapter tests; no live weather in fixtures."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from floyd_next.station_context import read_weather_detail
from floyd_next import weather_auto as wx


NOW = 1_800_000_000
LAT, LON = 59.9974, 30.3721


def fixture(stamp=NOW-300):
    return {"latitude": 60.0, "longitude": 30.375,
            "current": {"time": stamp, "temperature_2m": -2.6, "wind_speed_10m": 3.2,
                        "relative_humidity_2m": 84, "weather_code": 71},
            "current_units": {"time": "unixtime", "temperature_2m": "°C",
                              "wind_speed_10m": "m/s", "relative_humidity_2m": "%",
                              "weather_code": "wmo code"}}


class AutomaticWeatherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def put(self, value=None, **kw):
        return wx.refresh(self.root, "spb", "platform-west", LAT, LON,
                          reader=lambda *_: fixture() if value is None else value, now=kw.get("now", NOW))

    def test_roundtrip_into_native_display(self):
        path = self.put()
        view = read_weather_detail(path, "spb", "platform-west", NOW)
        self.assertIn("Open-Meteo", view.source)
        self.assertIn("модель", view.source)
        self.assertEqual(view.temperature, "-3 °C")
        self.assertEqual(view.age_minutes, 5)
        self.assertEqual(view.details, ("Снег", "Влажность 84 %", "Ветер 3.2 м/с"))
        self.assertIsNone(read_weather_detail(path, "other", "platform-west", NOW))
        self.assertIsNone(read_weather_detail(path, "spb", "platform-east", NOW))
        self.assertIsNone(read_weather_detail(path, "spb", "platform-west", NOW + 3600))

    def test_provider_time_never_restamped(self):
        for stamp in (NOW+1, NOW-3601, "123", True):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                self.put(fixture(stamp))
        self.assertFalse(wx.weather_path(self.root, "spb", "platform-west").exists())

    def test_only_compatible_units(self):
        bad = fixture()
        bad["current_units"].update(relative_humidity_2m="g/m³", wind_speed_10m="km/h", weather_code="other")
        self.assertEqual(read_weather_detail(self.put(bad), "spb", "platform-west", NOW).details, ())
        for field in ("time", "temperature_2m"):
            bad = fixture()
            bad["current_units"][field] = "unknown"
            with self.subTest(field=field), self.assertRaises(ValueError):
                wx.snapshot(bad,"spb","a",LAT,LON,NOW)

    def test_nonfinite_and_out_of_range(self):
        for v in (None, float("nan"), 71.2, True):
            bad = fixture()
            bad["current"]["temperature_2m"] = v
            with self.subTest(v=v), self.assertRaises(ValueError):
                self.put(bad)
        bad = fixture()
        bad["current"].update(relative_humidity_2m=104, wind_speed_10m=-10, weather_code=100)
        self.assertEqual(read_weather_detail(self.put(bad), "spb", "platform-west", NOW).details, ())

    def test_bad_station_or_grid_is_not_published(self):
        for lat, lon in ((2, 500), (None, 30), (float("nan"), 30)):
            with self.assertRaises(ValueError):
                wx.coords(lat, lon)
        payload = fixture()
        payload.update(latitude=60.3, longitude=24.6)
        with self.assertRaises(ValueError):
            self.put(payload)

    def test_station_key_safe_and_unambiguous(self):
        paths = {wx.weather_path(self.root, a, b) for a, b in
                 (("ab", "c"), ("a", "bc"), ("../../escape", "/stop"))}
        self.assertEqual(len(paths), 3)
        self.assertTrue(all(path.parent == self.root / "weather" for path in paths))
        with self.assertRaises(ValueError):
            wx.weather_path(self.root, "a", "")

    def test_cache_survives_restart_no_extra_download(self):
        path = self.put()
        m = Mock(side_effect=AssertionError("unexpected network"))
        self.assertEqual(wx.refresh(self.root, "spb", "platform-west", LAT, LON,
                                    reader=m, now=NOW+899), path)
        m.assert_not_called()

    def test_fetch_error_or_older_forecast_preserves_timestamp(self):
        path = self.put()
        original = path.read_bytes()
        with self.assertRaises(TimeoutError):
            wx.refresh(self.root, "spb", "platform-west", LAT, LON,
                       reader=Mock(side_effect=TimeoutError), now=NOW+900)
        with self.assertRaises(ValueError):
            self.put(fixture(NOW-301), now=NOW+900)
        self.assertEqual(path.read_bytes(), original)

    def test_moved_station_offline_cannot_render_old_cell(self):
        path = self.put()
        with self.assertRaises(TimeoutError):
            wx.refresh(self.root, "spb", "platform-west", LAT+1, LON,
                       reader=Mock(side_effect=TimeoutError), now=NOW+1)
        self.assertFalse(path.exists())

    def test_http_request_has_no_station_ids_and_is_bounded(self):
        body = json.dumps(fixture()).encode()
        response = Mock(status=200)
        response.headers.get_content_type.return_value = "application/json"
        response.read.return_value = body
        opened = Mock()
        opened.__enter__ = Mock(return_value=response)
        opened.__exit__ = Mock(return_value=False)
        with patch.object(wx, "build_opener") as factory:
            factory.return_value.open.return_value = opened
            self.assertEqual(wx.fetch(LAT, LON), fixture())
            args, kw = factory.return_value.open.call_args
            self.assertTrue(args[0].full_url.startswith(wx.ENDPOINT+"?"))
            self.assertNotIn("platform", args[0].full_url)
            self.assertIn("wind_speed_unit=ms", args[0].full_url)
            self.assertEqual(kw["timeout"], 6)
            response.read.assert_called_once_with(wx.MAX_BYTES+1)
            response.read.return_value = b"x"*(wx.MAX_BYTES+1)
            with self.assertRaises(ValueError):
                wx.fetch(LAT, LON)
