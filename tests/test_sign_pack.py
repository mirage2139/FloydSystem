"""An offline rehearsal workflow; generated test pixels are not linguistic evidence."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from floyd_next.passenger_sign import select_sign
from floyd_next.sign_pack import DRAFT, PACK, draft, publish


class SignPackTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "graph").mkdir()
        self.video = self.root / "graph"/"foz.mp4"
        self.video.write_bytes(bytes.fromhex("000000186674797069736f6d"))
        self.state = dict(status="live", source="fixture", stop_id="stop", stop_name="Stop",
                          observed_at=999, checked_at=1000, announcements=[],
                          arrivals=[dict(trip_id="t",route="40",destination="Depot",
                                         arrival_at=1090,realtime=True)])

    def init(self):
        return draft(self.root, "fixture", "stop")

    def approve(self, **kw):
        file = self.root / DRAFT
        d = json.loads(file.read_text(encoding="utf-8"))
        d["route_clips"][0].update(dict(approved=True,license="fixture permission",
                                        caption="fixture translation") | kw)
        file.write_text(json.dumps(d),encoding="utf-8")

    def test_inventory_disabled_exact_missing(self):
        r = self.init()
        self.assertEqual((r["found"],r["missing"]),(["40"],["93","293"]))
        self.assertIsNone(select_sign(self.state,1000,self.root/DRAFT))
        with self.assertRaises(ValueError): publish(self.root)
        with self.assertRaises(FileExistsError): self.init()
        self.assertFalse((self.root/PACK).exists())

    def test_review_and_runtime_digest(self):
        self.init()
        self.approve()
        self.assertIsNone(select_sign(self.state,1000,self.root/DRAFT))
        self.assertEqual(publish(self.root)["routes"],["40"])
        clip = select_sign(self.state,1000,self.root/PACK)
        self.assertEqual((clip.route,clip.path,clip.caption),("40",self.video,"fixture translation"))
        with self.assertRaises(FileExistsError): publish(self.root)
        self.video.write_bytes(self.video.read_bytes()+b"different")
        self.assertIsNone(select_sign(self.state,1000,self.root/PACK))

    def test_changes_before_publish(self):
        self.init()
        self.approve()
        self.video.write_bytes(self.video.read_bytes()+b"changed")
        with self.assertRaises(ValueError): publish(self.root)
        self.assertFalse((self.root/PACK).exists())

    def test_reject_approval_without_exact_mapping_and_rights(self):
        self.init()
        for delta in [{"license":""},{"sign_language":"ASL"},{"source":""},
                      {"stop_id":""},{"kind":"departed"},{"video":"../foz.mp4"},{"caption":""}]:
            with self.subTest(delta=delta):
                original = (self.root/DRAFT).read_text(encoding="utf-8")
                self.approve(**delta)
                with self.assertRaises(ValueError): publish(self.root)
                (self.root/DRAFT).write_text(original,encoding="utf-8")

    def test_media_replaced_with_link(self):
        self.init()
        self.approve()
        self.video.rename(self.root/"elsewhere.mp4")
        self.video.symlink_to(self.root/"elsewhere.mp4")
        with self.assertRaises(ValueError): publish(self.root)
        self.assertFalse((self.root/PACK).exists())

    @unittest.skipUnless(shutil.which("ffmpeg"),"no local ffmpeg")
    def test_cli_rehearsal_actual_video_frame_never_activates(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("no local Pillow")
        subprocess.run(["ffmpeg","-v","error","-nostdin","-y","-f","lavfi","-i",
                        "color=red:size=48x32:rate=5","-t","1","-c:v","mpeg4","-threads","1",
                        str(self.video)],check=True,timeout=10)
        out = self.root/"still.png"
        cmd = [sys.executable,"-m","floyd_next.sign_pack","rehearse","--root",str(self.root),
               "--route","40","--still",str(out)]
        run = subprocess.run(cmd,capture_output=True,text=True,timeout=20)
        self.assertEqual(run.returncode,0,run.stderr)
        self.assertFalse(json.loads(run.stdout)["approved_by_preview"])
        with Image.open(out) as im:
            self.assertEqual(im.size,(1440,810))
            from floyd_next.passenger_board import video_rect
            x,y,r,h=video_rect(False,im.size)
            red,g,b = im.getpixel(((x+r)//2,(y+h)//2))
            self.assertGreater(red,200)
            self.assertLess(max(g,b),40)
        self.assertFalse((self.root/PACK).exists())
        self.assertFalse((self.root/DRAFT).exists())
