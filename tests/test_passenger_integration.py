"""Check the real kiosk entry point without opening a monitor or audio device."""
import importlib.util
import json
import tempfile
import unittest
from datetime import timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from floyd_next import passenger
from floyd_next.runner import state_path
from floyd_next.state import update_state, write_state

NOW=1_800_000_000

def fixture(directory):
    args=SimpleNamespace(state_dir=directory,stop_id="sample",provider="foli",
                         stop_name="Стоп",stale_after=120,sign_manifest=None,weather=None,
                         station_map=None)
    state=update_state(None,{"stop_id":"sample","stop_name":"Тестовая остановка","source":"foli",
                        "observed_at":NOW,"arrivals":[{"route":"40","destination":"Тестовый парк",
                        "trip_id":"a","arrival_at":NOW+50,"realtime":True}]},stop_id="sample",now=NOW)
    write_state(state_path(directory,"sample","foli"),state)
    return args,state

class TestKioskIntegration(unittest.TestCase):
    def test_voice_and_board_receive_same_state_and_timestamp(self):
        with tempfile.TemporaryDirectory() as d:
            args,state=fixture(Path(d))
            voice=Mock()
            model=passenger._model(args,NOW,timezone.utc,voice)
            self.assertEqual(model[0]["status"],"live")
            self.assertEqual(model[0]["rows"][0][0],"40")
            voice.tick.assert_called_once_with(state,NOW,120)
            model=passenger._model(args,NOW+121,timezone.utc,voice)
            self.assertEqual(model[0]["status"],"stale")
            self.assertEqual(model[0]["rows"],[])
            voice.tick.assert_called_with(state,NOW+121,120)

    def test_dynamic_signs_only_receive_selected_fresh_event(self):
        with tempfile.TemporaryDirectory() as d:
            args,state=fixture(Path(d))
            manager=Mock()
            generated=object()
            manager.request.return_value=generated
            data,clip,*_=passenger._model(args,NOW,timezone.utc,runtime_signs=manager)
            self.assertEqual(data["status"],"live")
            self.assertIs(clip,generated)
            manager.request.assert_called_once_with(state,NOW,stale_after=120,lang="ru")
            manager.request.return_value=None
            data,clip,*_=passenger._model(args,NOW+121,timezone.utc,runtime_signs=manager)
            self.assertEqual(data["status"],"stale")
            self.assertIsNone(clip)
            manager.request.assert_called_with(None,NOW+121,stale_after=120,lang="ru")

    def test_reviewed_complete_clip_wins_over_auto(self):
        with tempfile.TemporaryDirectory() as d:
            args,_=fixture(Path(d))
            args.sign_manifest=Path(d)/"reviewed.json"
            manager=Mock()
            chosen=object()
            with patch("floyd_next.passenger_sign.select_sign",return_value=chosen):
                model=passenger._model(args,NOW,timezone.utc,runtime_signs=manager)
            self.assertIs(model[1],chosen)
            manager.request.assert_called_once_with(None,NOW,stale_after=120,lang="ru")

    def test_map_is_default_only_for_exact_known_stop(self):
        with tempfile.TemporaryDirectory() as d:
            args,_=fixture(Path(d))
            self.assertIsNone(passenger._model(args,NOW,timezone.utc)[3])
            args.stop_id="4"
            self.assertIsNotNone(passenger._model(args,NOW,timezone.utc)[3])
            args.provider="other"
            self.assertIsNone(passenger._model(args,NOW,timezone.utc)[3])

    def test_automatic_weather_cache_is_used_without_network_in_gui(self):
        from floyd_next.weather_auto import weather_path
        with tempfile.TemporaryDirectory() as d:
            args,_=fixture(Path(d))
            path=weather_path(args.state_dir,args.provider,args.stop_id)
            path.parent.mkdir(parents=True)
            blob={"stop_id":"sample","observed_at":NOW,"temperature_c":0.7,
                  "schema":"floyd-station-weather/1","provider":"foli",
                  "source":"Open-Meteo · модель · CC BY 4.0","relative_humidity_pct":88}
            path.write_text(json.dumps(blob))
            with patch("urllib.request.urlopen",side_effect=AssertionError("network in GUI")):
                model=passenger._model(args,NOW,timezone.utc)
                self.assertEqual(model[2],"+1 °C")
                self.assertIsNotNone(model[4])
                self.assertIsNone(passenger._model(args,NOW+3601,timezone.utc)[4])

    def test_invalid_new_weather_cannot_fallback_as_legacy(self):
        with tempfile.TemporaryDirectory() as d:
            args,_=fixture(Path(d))
            args.weather=Path(d)/"weather.json"
            blob={"stop_id":"sample","observed_at":NOW,"temperature_c":-3}
            args.weather.write_text(json.dumps(blob))
            self.assertEqual(passenger._model(args,NOW,timezone.utc)[2],"-3 °C")
            blob.update(schema="floyd-station-weather/1",provider="other",source="Test sensor")
            args.weather.write_text(json.dumps(blob))
            self.assertIsNone(passenger._model(args,NOW,timezone.utc)[2])
            blob["provider"]="foli"
            args.weather.write_text(json.dumps(blob))
            model=passenger._model(args,NOW,timezone.utc)
            self.assertEqual(model[2],"-3 °C")
            self.assertIsNotNone(model[4])

    @unittest.skipUnless(importlib.util.find_spec("PIL"),"requires optional kiosk Pillow")
    def test_snapshot_never_opens_audio_even_when_voice_enabled(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); fixture(root)
            output=root/"preview.png"
            with patch.object(passenger,"open_voice",side_effect=AssertionError("snapshot opened audio")):
                with patch("time.time",return_value=NOW):
                    self.assertEqual(passenger.main(["--state-dir",d,"--stop-id","sample",
                    "--timezone","UTC","--voice","ru-en","--snapshot",str(output)]),0)
            from PIL import Image
            with Image.open(output) as im:
                self.assertEqual(im.size,(1440,810))
            self.assertEqual(list(root.glob("*.sqlite3")),[])

if __name__=="__main__":
    unittest.main()
