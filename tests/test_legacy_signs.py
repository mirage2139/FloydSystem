"""Local-only fixtures: synthetic colours test sequence order, not sign semantics."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from floyd_next import legacy_signs as ls
from floyd_next.passenger_sign import _route_clip


class LocalSequenceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.base=self.root/"temp_files"/"videos"
        self.base.mkdir(parents=True)
        self.output=self.root/"review"
        self.magic=bytes.fromhex("000000186674797069736f6d")
        for stem in ["trans","nah","near","tw","th","n"]:
            (self.base/(stem+".mp4")).write_bytes(self.magic)

    def test_exact_digit_order_repetitions_and_cached_whole_number(self):
        seq=ls.local_sequence(self.root,"222")
        self.assertEqual([p.stem for p in seq],["trans","tw","tw","tw","nah","near"])
        (self.base/"twnth.mp4").write_bytes(self.magic)
        self.assertEqual([p.stem for p in ls.local_sequence(self.root,"293")],
                         ["trans","twnth","nah","near"])

    def test_missing_parts_no_neighboring_route_or_letter_stripping(self):
        for route in ["123","271"]:
            with self.assertRaises(ls.MissingSegment):
                ls.local_sequence(self.root,route)
        for route in ["_","22А"," 222","../tw","２２２","12345"]:
            with self.assertRaises(ValueError):
                ls.local_sequence(self.root,route)
        self.assertEqual([p.stem for p in ls.local_sequence(self.root,"32")],
                         ["trans","th","tw","nah","near"])

    def test_missing_or_symlink_input(self):
        tw=self.base/"tw.mp4"; tw.unlink(); tw.symlink_to(self.base/"th.mp4")
        with self.assertRaises(ValueError): ls.local_sequence(self.root,"222")
        (self.base/"near.mp4").unlink()
        with self.assertRaises(ls.MissingSegment): ls.local_sequence(self.root,"3")

    def snapshot(self):
        rows=[dict(route="222",mode="bus",arrival_at=1090,realtime=True,trip_id="a",destination="A")]
        rows.extend(dict(rows[0], **delta) for delta in [
            {"route":"10","mode":"tram","trip_id":"b"},
            {"route":"22","mode":"unknown","trip_id":"c"},
            {"route":"23","realtime":False,"trip_id":"d"},
            {"route":"30","trip_id":"e","arrival_at":999},
            {"trip_id":"f"}])
        state=dict(source="fixture",stop_id="s",stop_name="Stop",status="live",observed_at=998,
                   checked_at=999,announced={},announcements=[],arrivals=rows)
        f=self.root/"state.json";f.write_text(json.dumps(state))
        return f

    def test_discovery_only_trusted_live_bus_same_stop(self):
        f=self.snapshot()
        self.assertEqual(ls.discover(f,"fixture","s",1000),["222"])
        for src,stop,now in [("fixture","x",1000),("other","s",1000),("fixture","s",1200)]:
            with self.assertRaises(ValueError): ls.discover(f,src,stop,now)

    def prepare_fixture(self):
        with patch.object(ls,"encode",side_effect=lambda parts,out:out.write_bytes(self.magic)):
            return ls.prepare(self.root,self.output,"fixture","s",["222","123","271"])

    def test_quarantined_draft_and_no_overwrite(self):
        r=self.prepare_fixture()
        self.assertEqual(r["found"],["222"])
        self.assertEqual(set(r["unavailable"]),{"123","271"})
        with self.assertRaises(ValueError):ls.publish(self.output)
        with self.assertRaises(FileExistsError):self.prepare_fixture()
        self.assertFalse((self.output/ls._LIVE).exists())

    def approved(self):
        self.prepare_fixture()
        f=self.output/ls._DRAFT; draft=json.loads(f.read_text());row=draft["route_clips"][0]
        row.update(approved=True,caption="Review of exact fixture",license="Test fixture")
        f.write_text(json.dumps(draft));return row

    def test_binding_and_mode_ambiguity(self):
        self.approved();self.assertEqual(ls.publish(self.output)["routes"],["222"])
        data=json.loads((self.output/ls._LIVE).read_text()); st={"source":"fixture","stop_id":"s"}
        ev={"route":"222","kind":"approaching","mode":"bus"}
        self.assertEqual(_route_clip(data,st,ev,"ru")["video"],"bus-222.mp4")
        for d in [{"mode":"tram"},{"mode":"trolleybus"},{"mode":"unknown"},{"route":"22"},{"kind":"arriving"}]:
            self.assertIsNone(_route_clip(data,st,dict(ev,**d),"ru"))
        self.assertIsNone(_route_clip(data,dict(st,stop_id="x"),ev,"ru"))
        with self.assertRaises(FileExistsError): ls.publish(self.output)

    def test_substituted_video_refused(self):
        self.approved();(self.output/"bus-222.mp4").write_bytes(self.magic+b"change")
        with self.assertRaises(ValueError):ls.publish(self.output)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"ffmpeg tools required")
    def test_real_encoding_silent_whole_sequence(self):
        for stem,color in [("trans","red"),("tw","blue"),("nah","purple"),("near","green")]:
            subprocess.run(["ffmpeg","-v","error","-nostdin","-y","-f","lavfi","-i",
                            f"color={color}:size=80x60:rate=24","-f","lavfi","-i",
                            "anullsrc","-t","0.5","-threads","1","-c:v","mpeg4","-c:a","aac",
                            str(self.base/(stem+".mp4"))],check=True,timeout=10)
        seq=ls.local_sequence(self.root,"222");out=self.root/"silent.mp4";ls.encode(seq,out)
        p=subprocess.check_output(["ffprobe","-v","error","-show_entries",
                                   "stream=codec_type,width,height:format=duration","-of","json",str(out)])
        info=json.loads(p)
        self.assertEqual(info["streams"],[{"codec_type":"video","width":640,"height":480}])
        self.assertAlmostEqual(float(info["format"]["duration"]),3.0,places=1)
        # Test ordering beyond aggregate duration, especially the repeated 2s.
        colors=[(220,0,0),(0,0,220),(0,0,220),(0,0,220),(110,0,110),(0,90,0)]
        for idx,rgb in enumerate(colors):
            pixel=subprocess.check_output(["ffmpeg","-v","error","-ss",str(.25+.5*idx),
                "-i",str(out),"-frames:v","1","-vf","scale=1:1","-pix_fmt","rgb24","-threads","1",
                "-f","rawvideo","pipe:1"],timeout=10)
            self.assertEqual(len(pixel),3)
            for actual, expected in zip(pixel,rgb):
                self.assertLess(abs(actual-expected),60)
