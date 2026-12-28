"""Bus-stop screen, independently of Tk/display hardware."""
import importlib.util
import json
import tempfile
import unittest
from datetime import timezone
from pathlib import Path
from unittest.mock import patch
from floyd_next.passenger_board import board_data, render_board, mode_label, append_route_catalog, video_rect
from floyd_next.passenger import SignPlayer, weather
from floyd_next.state import update_state

NOW=1_800_000_000

def sample():
    return update_state(None,{"stop_id":"sample","stop_name":"Тестовая остановка","observed_at":NOW,
        "arrivals":[{"route":"17","destination":"Тестовый парк","trip_id":"a","arrival_at":NOW+59,"realtime":True},
                    {"route":"12","destination":"Тестовая улица","trip_id":"b","arrival_at":NOW+600,"realtime":False}]},
        stop_id="sample",now=NOW)

def view(state,now=NOW):
    return board_data(state,"sample",now,timezone.utc)

class PassengerScreenTest(unittest.TestCase):
    def test_only_selected_stop(self):
        self.assertEqual(board_data(sample(),"different",NOW,timezone.utc)["rows"],[])
    def test_ceil_and_schedule_clock(self):
        d=view(sample())
        self.assertEqual(d["rows"][0],("17","Тестовый парк","<1","мин",True))
        self.assertEqual(d["rows"][1][3:5],("по расписанию",False))
        self.assertIn(":",d["rows"][1][2])
    def test_modes_are_labelled_and_aligned_without_guessing_from_route(self):
        state=sample()
        state["arrivals"][0]["mode"]="tram"
        state["arrivals"][1]["mode"]="trolleybus"
        self.assertEqual(view(state)["modes"], ["Трамвай", "Троллейбус"])
        # Expired first arrival must not leave the wrong type on the second row.
        self.assertEqual(view(state,NOW+60)["modes"], ["Троллейбус"])
        state["arrivals"][1]["mode"]="something-unverified"
        self.assertEqual(view(state,NOW+60)["modes"], ["Вид транспорта не указан"])
        self.assertEqual(mode_label("bus"),"Автобус")
        self.assertEqual(mode_label("metro"),"Метро")
        self.assertEqual(mode_label("train"),"Поезд")
        self.assertEqual(mode_label("ferry"),"Паром")
        self.assertEqual(view(state,NOW+121)["modes"],[])
    def test_grouped_roster_uses_fresh_rows_without_deduplicating_across_modes(self):
        state=sample()
        state["arrivals"][0]["mode"]="bus"
        state["arrivals"][1]["mode"]="tram"
        for i in range(5):
            state["arrivals"].append({**state["arrivals"][0], "trip_id":str(i),
                "route":str(i) if i else "12","mode":"bus","arrival_at":NOW+100+i})
        data=view(state)
        self.assertIn("12",data["route_groups"]["Автобус"])
        self.assertIn("12",data["route_groups"]["Трамвай"])
        self.assertEqual(len(data["route_groups"]["Автобус"]),6)
        self.assertEqual(view(state,NOW+121)["route_groups"],{})
        if importlib.util.find_spec("PIL"):
            img=render_board(data)
            self.assertEqual(append_route_catalog(img,data).size,(1440,887))

    def test_no_stale_countdowns(self):
        for state,now in [(sample(),NOW+121),(dict(sample(), status="stale"),NOW),
                          (dict(sample(), observed_at=NOW+16),NOW)]:
            v=view(state,now)
            self.assertEqual((v["status"],v["rows"]),("stale",[]))
    def test_still_at_60_and_past_departure(self):
        self.assertEqual(view(sample(),NOW-1)["rows"][0][2],"1")
        self.assertEqual(view(sample(),NOW+60)["rows"][0][0],"12")
    def test_weather_only_valid_co_located(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"therm.json"
            for value,want in [(5,"+5 °C"),(True,None),(float("nan"),None),(-91,None)]:
                p.write_text(json.dumps({"stop_id":"sample","observed_at":NOW,"temperature_c":value}))
                self.assertEqual(weather(p,"sample",NOW),want)
                self.assertIsNone(weather(p,"different",NOW))
                self.assertIsNone(weather(p,"sample",NOW+3601))
    @unittest.skipUnless(importlib.util.find_spec("PIL"),"requires optional kiosk Pillow")
    def test_software_renderer_both_mounts(self):
        from PIL import Image,ImageChops
        d=view(sample())
        for portrait,extent in [(False,(1440,810)),(True,(800,1120))]:
            normal=render_board(d,portrait=portrait)
            signed=render_board(d,portrait=portrait,clip_frame=Image.new("RGB",(300,400),"red"),caption="Тестовый кадр")
            self.assertEqual(normal.size,extent)
            changed=ImageChops.difference(normal,signed).getbbox()
            self.assertIsNotNone(changed)
            x,y,r,b=video_rect(portrait,extent,d)
            if not portrait:
                self.assertLessEqual(changed[2],extent[0]//2)
            reds=signed.crop((x,y,r,b)).getcolors((r-x)*(b-y))
            self.assertIn((255,0,0),[rgb for _,rgb in reds])
            # The exact frame bounds, not a hard-coded old right-side slot.
            self.assertGreater(y,0)
    def test_player_absent(self):
        from types import SimpleNamespace
        p=SignPlayer()
        with patch("shutil.which",return_value=None):
            p.choose(SimpleNamespace(path=Path("unknown.mp4")))
        self.assertIsNone(p.latest())
        p.choose(None)
        self.assertIsNone(p.current)
