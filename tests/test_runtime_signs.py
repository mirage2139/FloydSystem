import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from floyd_next import runtime_signs as rs
from floyd_next import legacy_signs as ls
from floyd_next.sign_pack import checksum


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.manifest=self.root/"components.json"
        self.cache=self.root/"cache"
        self.magic=bytes.fromhex("000000186674797069736f6d")
        components={}
        for name in ("head","tail","two","three","full"):
            p=self.root/(name+".mp4")
            p.write_bytes(self.magic+name.encode())
            components[name]=dict(video=p.name,sha256=checksum(p),approved=True,license="fixture")
        r=dict(source="fixture",stop_id="s",language="ru",mode="bus",kind="approaching",
               routes="numeric",head=["head"],tail=["tail"],whole_numbers={"222":"full"},
               digits={"2":"two","3":"three"},digit_sequence_approved=True,approved=True,
               review="test",license="synthetic fixture",sign_language="test",
               caption_template="Маршрут №{route} приближается.")
        self.data=dict(schema=rs._SCHEMA,draft=False,components=components,recipes=[r])
        self.save()
        self.calls=[]
        patcher=patch.object(rs,"encode",side_effect=self.fake_encode)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_encode(self,parts,out,*,stop_event=None):
        x=[p.read_bytes()[len(self.magic):] for p in parts]
        self.calls.append(x)
        out.write_bytes(self.magic+b"|".join(x))

    def save(self):
        f=self.manifest.with_suffix(".new")
        f.write_text(json.dumps(self.data))
        f.replace(self.manifest)

    def state(self,**changes):
        row=dict(route="222",mode="bus",realtime=True,trip_id="a",destination="A",arrival_at=1090)
        row.update(changes)
        return dict(stop_id="s",stop_name="Stop",source="fixture",status="live",
                    observed_at=999,checked_at=999,arrivals=[row])

    def open(self):
        m=rs.RuntimeSigns(self.manifest,self.cache)
        self.addCleanup(m.close,True)
        return m

    def wait(self,m,state,now=1000):
        end=time.monotonic()+2
        while time.monotonic()<end:
            result=m.request(state,now)
            if result is not None or (m.failed_key is not None and m.job is None):
                return result
            time.sleep(.005)
        self.fail("background worker did not settle")

    def test_whole_first_digit_fallback_and_cache_restart(self):
        m=self.open()
        self.assertIsNone(m.request(self.state(),1000))
        whole=self.wait(m,self.state())
        self.assertEqual(self.calls,[[b"head",b"full",b"tail"]])
        self.assertEqual(whole.route,"222")
        three=self.wait(m,self.state(route="223"))
        self.assertEqual(self.calls[-1],[b"head",b"two",b"two",b"three",b"tail"])
        self.assertNotEqual(whole.path,three.path)
        m.close(True)
        n=self.open()
        self.assertEqual(self.wait(n,self.state()),whole)
        self.assertEqual(len(self.calls),2)

    def test_stale_mode_nearest_and_exact_phase_source_scope(self):
        m=self.open()
        whole=self.wait(m,self.state())
        for s,now in [(self.state(mode="unknown"),1000),(self.state(mode="tram"),1000),
                      (self.state(),1050),(self.state(),1121),
                      (self.state(realtime=False),1000),
                      (dict(self.state(),source="other"),1000),
                      (dict(self.state(),stop_id="other"),1000),
                      (dict(self.state(),status="stale"),1000)]:
            self.assertIsNone(m.request(s,now))
        # Do not choose the farther supported route if nearest is timetable.
        state=self.state(realtime=False)
        state["arrivals"].append(self.state(trip_id="b",arrival_at=1091)["arrivals"][0])
        self.assertIsNone(m.request(state,1000))
        self.assertEqual(self.wait(m,self.state()),whole)

    def test_revocation_and_media_change_never_return_cached_clip(self):
        m=self.open();self.assertIsNotNone(self.wait(m,self.state()))
        self.data["recipes"][0]["approved"]=False
        self.save()
        self.assertIsNone(m.request(self.state(),1000))
        self.assertIsNone(self.wait(m,self.state()))
        self.data["recipes"][0]["approved"]=True
        self.save()
        self.assertIsNotNone(self.wait(m,self.state()))
        (self.root/"full.mp4").write_bytes(self.magic+b"tampered")
        self.assertIsNone(m.request(self.state(),1000))
        self.assertIsNone(self.wait(m,self.state()))
        self.assertEqual(len(self.calls),1)

    def test_cache_integrity_after_restart(self):
        m=self.open()
        clip=self.wait(m,self.state());m.close(True)
        clip.path.chmod(0o600)
        clip.path.write_bytes(self.magic+b"tampered")
        n=self.open()
        self.assertIsNone(self.wait(n,self.state()))
        self.assertEqual(len(self.calls),1)

    def test_digit_review_required_and_exact_numbers(self):
        self.data["recipes"][0]["digit_sequence_approved"]=False
        self.save();m=self.open()
        self.assertIsNone(self.wait(m,self.state(route="22")))
        self.assertIsNone(m.request(self.state(route="22А"),1000))
        self.assertIsNotNone(self.wait(m,self.state()))
        self.assertEqual(len(self.calls),1)

    def test_draft_no_play_and_ambiguous_pack(self):
        self.data["draft"]=True
        self.save();m=self.open()
        self.assertIsNone(self.wait(m,self.state()))
        self.data["draft"]=False
        self.data["recipes"] += [dict(self.data["recipes"][0])]
        self.save()
        self.assertIsNone(self.wait(m,self.state()))
        self.assertFalse(self.calls)

    def test_pending_event_change_cancels_and_drops_old_result(self):
        started=threading.Event()
        cancelled=threading.Event()
        build=rs._build
        def delayed(*args):
            if args[2][-1] == "222":
                started.set()
                if not args[-1].wait(2):
                    raise AssertionError("not cancelled")
                cancelled.set()
                raise RuntimeError("cancelled")
            return build(*args)
        with patch.object(rs,"_build",side_effect=delayed):
            m=self.open()
            self.assertIsNone(m.request(self.state(),1000))
            self.assertTrue(started.wait(1))
            self.assertIsNone(m.request(dict(self.state(),source="other"),1000))
            self.assertTrue(cancelled.wait(1))
            self.assertIsNotNone(self.wait(m,self.state(route="23")))
            self.assertEqual(self.calls,[[b"head",b"two",b"three",b"tail"]])

    def test_close_cancels_inflight_and_does_not_wait(self):
        entered=threading.Event()
        ended=threading.Event()
        def blocked(*args):
            entered.set()
            args[-1].wait(2)
            ended.set()
            raise RuntimeError("cancelled")
        with patch.object(rs,"_build",side_effect=blocked):
            m=self.open();m.request(self.state(),1000)
            self.assertTrue(entered.wait(1))
            before=time.monotonic();m.close(wait=False)
            self.assertLess(time.monotonic()-before,.2)
            self.assertTrue(ended.wait(.5))
            self.assertIsNone(m.request(self.state(),1000))

    def test_private_rehearsal_draft_remains_unapproved(self):
        archive=self.root/"archive"
        directory=archive/"temp_files/videos";directory.mkdir(parents=True)
        for name in ("trans","nah","near","tw","th"):
            (directory/(name+".mp4")).write_bytes(self.magic+name.encode())
        r=rs.draft_legacy(archive,"fixture","s")
        draft=Path(r["draft"]); out=self.root/"rehearsal.mp4"
        snapshot=draft.read_bytes()
        with patch.object(rs,"_mark_rehearsal",side_effect=lambda source,target: shutil.copyfile(source,target)):
            result=rs.rehearse(draft,"222",out)
        self.assertEqual(result["segments"],6)
        self.assertFalse(result["live"])
        self.assertFalse(result["approved_by_preview"])
        self.assertEqual(draft.read_bytes(),snapshot)
        self.assertEqual(self.calls[-1],[b"trans",b"tw",b"tw",b"tw",b"nah",b"near"])
        with self.assertRaises(ValueError):
            rs.rehearse(draft,"123",self.root/"missing.mp4")
        self.assertFalse((self.root/"missing.mp4").exists())

    def test_subprocess_cancel_reaps_child(self):
        stop=threading.Event()
        timer=threading.Timer(.15,stop.set);timer.start()
        start=time.monotonic()
        try:
            with self.assertRaises(RuntimeError):
                ls._process([sys.executable,"-c","import time; time.sleep(20)"],
                           deadline_seconds=22,stop_event=stop)
        finally:
            timer.join()
        self.assertLess(time.monotonic()-start,1)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),"ffmpeg tools required")
class RealRuntimeTests(unittest.TestCase):
    def test_automatic_real_video_and_silence(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp); components={}
            for name,color in [("head","red"),("two","blue"),("tail","green")]:
                p=root/(name+".mp4")
                subprocess.run(["ffmpeg","-v","error","-nostdin","-f","lavfi","-i",
                    f"color={color}:size=80x60:rate=24","-f","lavfi","-i","anullsrc","-t","0.5",
                    "-threads","1","-c:v","mpeg4","-c:a","aac",str(p)],check=True,timeout=10)
                components[name]=dict(video=p.name,sha256=checksum(p),approved=True,license="test")
            path=root/"pack.json"
            recipe=dict(source="test",stop_id="s",language="ru",mode="bus",kind="approaching",
                routes=["222"],approved=True,review="synthetic fixture",license="fixture",
                sign_language="test",caption_template="Synthetic {route}",head=["head"],tail=["tail"],
                digits={"2":"two"},whole_numbers={},digit_sequence_approved=True)
            path.write_text(json.dumps(dict(schema=rs._SCHEMA,draft=False,components=components,
                                           recipes=[recipe])))
            state=dict(stop_id="s",stop_name="Stop",source="test",status="live",observed_at=998,
                      checked_at=999,arrivals=[dict(route="222",mode="bus",realtime=True,
                      trip_id="a",destination="A",arrival_at=1090)])
            manager=rs.RuntimeSigns(path,root/"cache")
            try:
                start=time.monotonic()
                self.assertIsNone(manager.request(state,1000))
                self.assertLess(time.monotonic()-start,.5)
                until=time.monotonic()+12
                clip=None
                while clip is None and time.monotonic()<until:
                    time.sleep(.025)
                    clip=manager.request(state,1000)
                self.assertIsNotNone(clip)
                data=json.loads(subprocess.check_output(["ffprobe","-v","error","-show_entries",
                       "stream=codec_type,width,height:format=duration","-of","json",str(clip.path)]))
                self.assertEqual(data["streams"],[{"codec_type":"video","width":640,"height":480}])
                self.assertAlmostEqual(float(data["format"]["duration"]),2.5,places=1)
            finally:
                manager.close(True)
