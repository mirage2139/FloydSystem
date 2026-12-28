import contextlib
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from floyd_next import operator_maps as api
from floyd_next import station_raster as ras
from floyd_next import station_setup as s


class StationSetup(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.stops = self.root / "stops.txt"
        self.stops.write_text("stop_id,stop_name,stop_lat,stop_lon,location_type\n"
                              "east,Остановка,60.1,30.1,0\nwest,Остановка,60.2,30.2,\n"
                              "hub,Остановка,60.15,30.15,1\n", encoding="utf-8-sig")
        self.base = [{"provider":"gtfsrt:operator","stop_id":"west","gtfs_schedule":"schedule.zip",
                      "gtfs_tu_file":"rt.pb"}]
        self.cfg = self.root / "config.json"
        s.save_new(self.cfg, {"stops":self.base})
        self.old = self.root / "old.txt"
        self.old.write_text("Остановка\r\nhttps://maps.example/stop/001?x=3\n",encoding="utf-8-sig")

    def test_exact_lookup_lists_both_directions_not_station_parent(self):
        self.assertEqual(["east","west"],[row["stop_id"] for row in s.lookup_gtfs(self.stops,name="ОСТАНОВКА")])
        self.assertEqual([],s.lookup_gtfs(self.stops,name="становка"))
        self.assertEqual("west",s.lookup_gtfs(self.stops,stop_id="west")[0]["stop_id"])

    def test_config_preserves_provider_link_and_exact_position(self):
        result = s.build_config(self.base,"gtfsrt:operator","west",legacy=self.old,gtfs=self.stops)
        row = result["stops"][0]
        self.assertEqual(self.base[0]["gtfs_schedule"],row["gtfs_schedule"])
        self.assertEqual((60.2,30.2),s.configured_coordinates(row))
        self.assertEqual("Остановка",row["stop_name"])
        self.assertNotIn("maps.example",json.dumps(result))
        self.assertNotIn("lat",self.base[0])

    def test_refuses_missing_id_wrong_provider_duplicate_and_untrusted_url(self):
        for p,k in (("x","west"),("gtfsrt:operator","wrong")):
            with self.assertRaises(ValueError):
                s.build_config(self.base,p,k,gtfs=self.stops)
        with self.stops.open("a",encoding="utf-8") as file:
            file.write("west,Остановка,60.2,30.2,0\n")
        with self.assertRaises(ValueError):
            s.lookup_gtfs(self.stops,stop_id="west")
        self.old.write_text("X\nfile:///etc/passwd",encoding="utf-8")
        with self.assertRaises(ValueError):
            s.legacy_name(self.old)

    def test_profile_disagreement_and_no_overwrite(self):
        self.old.write_text("Другая\nhttps://example.test/stop",encoding="utf-8")
        with self.assertRaises(ValueError):
            s.build_config(self.base,"gtfsrt:operator","west",legacy=self.old,gtfs=self.stops)
        original=self.cfg.read_bytes()
        with self.assertRaises(FileExistsError):
            s.save_new(self.cfg,{"stops":[]})
        self.assertEqual(original,self.cfg.read_bytes())

    def test_fresh_gpsd_and_invalid_fix(self):
        gp=self.root/"gps.json"
        dt=datetime.now(timezone.utc)
        now=dt.timestamp()
        initial=dict(time=dt.isoformat(),lat=12.3,lon=-40.2,mode=3,**{"class":"TPV"})
        gp.write_text(json.dumps(initial))
        self.assertEqual((12.3,-40.2),s.gpsd_fix(gp,now=now))
        for changes in ({"mode":1},{"mode":True},{"class":"SKY"},{"lat":True},{"lon":float("inf")},
                        {"time":(dt-timedelta(seconds=61)).isoformat()},{"time":(dt+timedelta(seconds=5)).isoformat()},
                        {"time":"2000-01-01T00:00:00"}):
            gp.write_text(json.dumps({**initial,**changes}))
            with self.assertRaises(ValueError):
                s.gpsd_fix(gp,now=now)

    def test_setup_cli(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(0,s.main(["lookup","--stops",str(self.stops),"--legacy-file",str(self.old)]))
        self.assertEqual(2,len(json.loads(out.getvalue())))
        dst=self.root/"kiosk.json"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0,s.main(["configure","--config",str(self.cfg),"--provider","gtfsrt:operator",
                                       "--stop-id","west","--stops",str(self.stops),"--output",str(dst)]))
        self.assertEqual((60.2,30.2),s.configured_coordinates(s.load_config(dst)[0]))

    def test_strict_coordinates(self):
        for lat,lon in ((float("nan"),1),(-91,0),(0,181),("0",0),(0,False),(0,1<<4096)):
            with self.assertRaises(ValueError):
                s.paired(lat,lon)


class RasterAndProvider(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.img=self.base/"map.png"
        Image.new("RGB",(640,360),"#114477").save(self.img)
        self.man=self.base/"map.json"
        self.obj=ras.manifest_data("map.png",self.img.read_bytes(),"foli","4","Operator","Operator pilot",
                                   "https://example.org/stations","2026-01-01")
        s.save_new(self.man,self.obj)

    def test_entire_image_shown_without_touching_head_or_footer(self):
        obj=ras.load_raster(self.man,"foli","4")
        for portrait in (False,True):
            frame=Image.new("RGB",(960,650),"#18dd55")
            result=ras.append_raster(frame,obj,portrait)
            self.assertGreater(result.height,frame.height)
            self.assertEqual(frame.getpixel((0,0)),result.getpixel((0,0)))
            self.assertEqual(frame.getpixel((0,frame.height-1)),result.getpixel((0,result.height-1)))
            self.assertIn((17,68,119), [rgb for _, rgb in result.getcolors(result.width*result.height)])
        self.assertIs(frame,ras.append_raster(frame,None))

    def test_refuses_wrong_station_bad_hash_and_malformed_image(self):
        self.assertIsNone(ras.load_raster(self.man,"other","4"))
        self.assertIsNone(ras.load_raster(self.man,"foli","5"))
        self.img.write_bytes(b"not an image")
        self.assertIsNone(ras.load_raster(self.man,"foli","4"))
        self.obj["sha256"]=__import__("hashlib").sha256(self.img.read_bytes()).hexdigest()
        self.man.write_text(json.dumps(self.obj))
        self.assertIsNone(ras.load_raster(self.man,"foli","4"))

    def test_rejects_traversal_unsigned_and_sensitive_attribution(self):
        for changes in ({"file":"../map.png"},{"reviewed":False},{"credit":""},{"source_url":"https://ex.org/?key=x"},
                        {"source_url":"https://secret@ex.org/map"},{"as_of":"2026-02-31"}):
            self.man.write_text(json.dumps({**self.obj,**changes}))
            self.assertIsNone(ras.load_raster(self.man,"foli","4"))

    def test_geocoder_preserves_axis_order_and_all_candidates(self):
        payload={"response":{"GeoObjectCollection":{"featureMember":[
            {"GeoObject":{"name":"A","description":"Два направления","Point":{"pos":"30.222 60.111"}}},
            {"GeoObject":{"name":"B","Point":{"pos":"31 61"}}}]}}}
        def fetch(service,params):
            self.assertEqual("geocoder",service)
            self.assertEqual("5",params["results"])
            return json.dumps(payload).encode()
        got=api.geocode("Город, остановка",request=fetch)
        self.assertEqual(2,len(got))
        self.assertEqual((60.111,30.222),(got[0]["lat"],got[0]["lon"]))

    def test_static_map_pins_selected_point_and_keeps_attribution_bytes(self):
        raw=self.img.read_bytes()
        def fetch(service,params):
            self.assertEqual("static",service)
            self.assertEqual("30.2220000,60.1110000",params["ll"])
            self.assertTrue(params["pt"].startswith(params["ll"]+","))
            return raw
        self.assertEqual(raw,api.static_map(60.111,30.222,request=fetch))
        with self.assertRaises(ValueError):
            api.static_map(100,30,request=fetch)

    def test_missing_credential_does_not_make_request(self):
        with patch.dict("os.environ",{},clear=True),patch.object(api,"build_opener") as opens:
            with self.assertRaises(ValueError):
                api._request("geocoder",{})
            opens.assert_not_called()


if __name__=="__main__":
    unittest.main()
