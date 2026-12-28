import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from floyd_next import spb_preview as spb


class PreviewTest(unittest.TestCase):
    def test_exact_published_asset_and_digest(self):
        fixture=b"example archive"
        sha=hashlib.sha256(fixture).hexdigest()
        data={"assets":[{"name":"ru-spb-feed.zip","digest":"sha256:"+sha,"size":len(fixture),
                         "updated_at":"2026-12-27T10:02:18Z","browser_download_url":spb.ASSET}]}
        calls=[]
        def opener(url,accept):
            calls.append(url)
            return io.BytesIO(json.dumps(data).encode() if url==spb.METADATA else fixture)
        with tempfile.TemporaryDirectory() as d:
            path,digest,day=spb.mirror_archive(Path(d),opener=opener)
            self.assertEqual((digest,day,path.read_bytes()),(sha,"2026-12-27",fixture))
            spb.mirror_archive(Path(d),opener=opener)
            self.assertEqual(calls.count(spb.ASSET),1)
            path.write_bytes(b"corrupt")
            with self.assertRaises(ValueError):spb.mirror_archive(Path(d),opener=opener)

    def test_changed_mirror_url_does_not_download(self):
        data={"assets":[{"name":"ru-spb-feed.zip","digest":"sha256:"+"0"*64,"size":1,
                         "updated_at":"2026-12-27T10:02:18Z","browser_download_url":"https://example.com/archive.zip"}]}
        with self.assertRaises(ValueError):
            spb.release_info(opener=lambda *_:io.BytesIO(json.dumps(data).encode()))

    def test_profile_requires_exact_verified_platform(self):
        with tempfile.TemporaryDirectory() as d:
            archive=Path(d)/"sample.zip"; archive.write_bytes(b"fixture")
            sha=hashlib.sha256(b"fixture").hexdigest()
            with patch.object(spb,"find_platforms",return_value=[{"stop_id":"1896","name":"Пр. Непокорённых,6",
                  "lat":59.997479,"lon":30.371865}]):
                row=spb.profile(archive,sha,"2026-12-27","1896")["stops"][0]
                self.assertEqual(row["provider"],"gtfsschedule:ru:spb")
                self.assertEqual(row["preliminary_orgp_calendar"]["sha256"],sha)
                with self.assertRaises(ValueError):spb.profile(archive,sha,"2026-12-27","3089")

    def test_review_window_does_not_follow_unreviewed_mirror_updates(self):
        from datetime import date
        sha="0955e1122bc977d95789d189580300e16d8613ab396ec295af20538b96e6f376"
        spb.reviewed_preview(sha,"2026-12-27",today=date(2026,12,30))
        with self.assertRaises(ValueError):
            spb.reviewed_preview(sha,"2026-12-27",today=date(2026,12,31))
        with self.assertRaises(ValueError):
            spb.reviewed_preview("0"*64,"2026-12-27",today=date(2026,12,29))

    def test_private_preview_invokes_kiosk_with_verified_coordinates(self):
        sha="0955e1122bc977d95789d189580300e16d8613ab396ec295af20538b96e6f376"
        with tempfile.TemporaryDirectory() as d:
            config={"stops":[{"stop_id":"1896","provider":"gtfsschedule:ru:spb",
                              "lat":59.997479,"lon":30.371865}]}
            with patch.object(spb,"mirror_archive",return_value=(Path(d)/"file.zip",sha,"2026-12-27")), \
                 patch.object(spb,"profile",return_value=config), \
                 patch.object(spb,"reviewed_preview"), \
                 patch.object(spb.kiosk,"main",return_value=0) as cli:
                self.assertEqual(spb.main(["--mirror-preview","--state-dir",d,"--weather-noncommercial"]),0)
                args=cli.call_args.args[0]
                self.assertIn("gtfsschedule:ru:spb",args)
                self.assertIn("--weather-noncommercial",args)
                self.assertIn("--windowed",args)
                self.assertEqual(json.loads(Path(args[args.index("--config")+1]).read_text("utf-8")),config)
