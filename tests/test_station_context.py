"""Offline: fixed official map snapshot, rejection paths, provenance and pixel bounds."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops
from floyd_next.station_context import read_station_map, read_weather_detail, compose_context, offset_metres

ROOT = Path(__file__).resolve().parents[1]
FOLI = ROOT / "examples/station-maps/foli-4.json"


class StationContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "station.json"
        self.map = json.loads(FOLI.read_text(encoding="utf-8"))
        self.weather = dict(schema="floyd-station-weather/1", provider="foli", stop_id="4",
                            source="Датчик на остановке", observed_at=120, temperature_c=-5,
                            weather_code=71, relative_humidity_pct=80, wind_m_s=2.5)

    def write(self, data):
        self.path.write_text(json.dumps(data),encoding="utf-8")
        return self.path

    def test_real_points_and_licence(self):
        station = read_station_map(FOLI,"foli","4")
        self.assertEqual(station.origin.name,"Turun linna")
        self.assertTrue(station.source_url.startswith("https://data.foli.fi/gtfs/"))
        self.assertEqual(station.licence,"CC BY 4.0")
        self.assertEqual([x.stop_id for x in station.nearby], ["5", "1980", "2"])
        x, y = offset_metres(station.origin,station.nearby[0])
        self.assertTrue(270 < x < 280 and 170 < y < 180)

    def test_provider_stop_review_radius_and_duplicates(self):
        for provider, stop in [("another","4"),("foli","5")]:
            self.assertIsNone(read_station_map(FOLI,provider,stop))
        for key,val in (("reviewed",False),("credit",""),("source_url","file:///tmp/x"),
                        ("as_of","2026-02-31"),("nearby",[self.map["stop"]]),
                        ("nearby",[dict(self.map["nearby"][0],lat=89)]),
                        ("nearby",[dict(self.map["nearby"][0],lon=45)]),
                        ("nearby",[dict(self.map["nearby"][0],lon=True)])):
            with self.subTest(key=key):
                self.assertIsNone(read_station_map(self.write(dict(self.map,**{key:val})),"foli","4"))

    def test_unpack_weather_preserving_units_and_age(self):
        w = read_weather_detail(self.write(self.weather),"foli","4",360)
        self.assertEqual((w.temperature,w.age_minutes),("-5 °C",4))
        self.assertEqual(w.details,("Снег","Влажность 80 %","Ветер 2.5 м/с"))
        for provider, stop, now in (("other","4",120),("foli","5",120),
                                     ("foli","4",119),("foli","4",3721)):
            self.assertIsNone(read_weather_detail(self.path,provider,stop,now))

    def test_optional_numbers_are_not_invented(self):
        w = dict(self.weather, wind_m_s=-1, relative_humidity_pct=105, weather_code=700)
        self.assertEqual(read_weather_detail(self.write(w),"foli","4",120).details,())
        for value in (True, 66, float("inf")):
            self.assertIsNone(read_weather_detail(self.write(dict(w,temperature_c=value)),"foli","4",120))

    def test_bad_local_input_is_absent_and_never_uses_network(self):
        with patch("socket.socket", side_effect=AssertionError("network not allowed")):
            self.assertIsNotNone(read_station_map(FOLI,"foli","4"))
            for text in ("{", '{"a":1,"a":2}',"x"*17000):
                self.path.write_text(text)
                self.assertIsNone(read_station_map(self.path,"foli","4"))
            link = self.path.with_name("link")
            try:
                link.symlink_to(FOLI)
            except OSError:
                return
            self.assertIsNone(read_station_map(link,"foli","4"))

    def test_overlay_leaves_announcement_and_sign_pixels_untouched(self):
        station = read_station_map(FOLI,"foli","4")
        w = read_weather_detail(self.write(self.weather),"foli","4",125)
        for portrait,size in ((False,(1440,810)),(True,(800,1120))):
            image = Image.new("RGB",size,"#182322")
            self.assertIs(compose_context(image),image)
            cut = size[1]-78
            for m,weather in ((station,None),(station,w),(None,w)):
                composite = compose_context(image,m,weather,portrait)
                self.assertEqual(composite.width,image.width)
                self.assertGreater(composite.height,image.height)
                crop=(0,0,size[0],cut)
                self.assertIsNone(ImageChops.difference(composite.crop(crop),image.crop(crop)).getbbox())
                footer=composite.crop((0,composite.height-78,size[0],composite.height))
                self.assertIsNone(ImageChops.difference(footer,image.crop((0,cut,*size))).getbbox())
                self.assertIsNotNone(composite.crop((0,cut,size[0],composite.height-78)).getbbox())


if __name__ == "__main__":
    unittest.main()
