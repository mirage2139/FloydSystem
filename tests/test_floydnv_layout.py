"""FloydNV composition: full-canvas geometry, source truth, and frame isolation."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PIL import Image,ImageChops

from floyd_next import passenger
from floyd_next.passenger_board import render_board, MODE_LABELS
from floyd_next.passenger_layout import board_layout, paste_frame, viewport_extent
from floyd_next.station_context import read_station_map, WeatherDetail

ROOT=Path(__file__).resolve().parents[1]
FOLI=ROOT/"examples/station-maps/foli-4.json"


def model():
    return dict(name="Тестовая остановка", time="12:30",status="live",preliminary=False,
                rows=[("17","Тестовый парк","2","мин",True),("3","Тестовая улица","12:45","по расписанию",False)],
                modes=["Автобус","Трамвай"],route_groups={kind:[str(i) for i in range(1,14)]
                                                     for kind in MODE_LABELS.values()},
                frequency_rows=[(str(i),"Тестовый маршрут","≈10 мин","12:00–13:00",False) for i in range(8)],
                frequency_modes=["Троллейбус"]*8,credit="Тестовые данные")


def overlaps(a,b):
    return min(a[2],b[2])>max(a[0],b[0]) and min(a[3],b[3])>max(a[1],b[1])


class FloydNVLayoutTests(unittest.TestCase):
    def test_multi_aspect_has_no_overflow_or_panel_overlap(self):
        for size in [(1920,1080),(1920,1200),(1366,768),(1080,1920),(800,1120),(1024,1024),(2560,1080)]:
            p=size[0]<size[1]
            extent=viewport_extent(*size,p)
            layout=board_layout(model(),p,extent)
            blocks=[layout.catalogue,layout.announcement,layout.arrivals,layout.weather,layout.map,layout.footer]
            for i,b in enumerate(blocks):
                self.assertTrue(0<=b[0]<b[2]<=extent[0])
                self.assertTrue(0<=b[1]<b[3]<=extent[1])
                for other in blocks[:i]:
                    self.assertFalse(overlaps(other,b),(size,other,b))
            self.assertTrue(layout.announcement[0]<=layout.video[0]<layout.video[2]<=layout.announcement[2])
            self.assertTrue(layout.announcement[1]<=layout.video[1]<layout.video[3]<=layout.announcement[3])
            if not p:
                self.assertLessEqual(layout.announcement[2],extent[0]//2)
                self.assertGreaterEqual(layout.arrivals[0],extent[0]//2)
                self.assertGreaterEqual(layout.weather[0],extent[0]//2)
                self.assertGreaterEqual(layout.map[0],extent[0]//2)
            else:
                self.assertLess(layout.catalogue[3],layout.announcement[1])
                self.assertLess(layout.announcement[3],layout.arrivals[1])
            self.assertEqual(render_board(model(),portrait=p,extent=extent).size,extent)

    def test_real_weather_and_map_fit_without_extending_canvas(self):
        station=read_station_map(FOLI,"foli","4")
        self.assertIsNotNone(station)
        detail=WeatherDetail("Тестовый датчик",1,"-5 °C",("Снег","Влажность 80 %","Ветер 2.5 м/с"))
        data=model()
        for extent,p in (((1920,1200),False),((1080,1920),True)):
            from floyd_next.passenger_layout import Board
            recording=[]
            text=Board.text
            def record(self,box,value,*args,**kwargs):
                recording.append((box,value))
                return text(self,box,value,*args,**kwargs)
            with patch.object(Board,"text",record):
                image=render_board(data,portrait=p,extent=extent,station_map=station,weather_detail=detail)
            self.assertEqual(image.size,extent)
            values=[value for _,value in recording]
            for phrase in ("-5 °C","Снег","80 %","2.5 м/с","Turun linna"):
                self.assertIn(phrase,values)
            self.assertTrue(any("CC BY 4.0" in str(v) for v in values))
            # Board only reads reviewed data. The renderer cannot create a
            # prediction, replace weather or calculate a route.
            for box,_ in recording:
                self.assertGreaterEqual(box[0],0)
                self.assertLessEqual(box[2],extent[0])
                self.assertLessEqual(box[3],extent[1])

    def test_sign_frame_changes_only_reserved_left_rectangle(self):
        frame=Image.new("RGB",(300,400),"red")
        for p,extent in ((False,(1440,900)),(True,(800,1422))):
            data=model()
            l=board_layout(data,p,extent)
            before=render_board(data,portrait=p,extent=extent,video_ready=True,caption="Тестовый кадр")
            after=before.copy()
            paste_frame(after,frame,l)
            difference=ImageChops.difference(before,after).getbbox()
            self.assertIsNotNone(difference)
            a,b,c,d=l.video
            self.assertTrue(a<=difference[0]<difference[2]<=c)
            self.assertTrue(b<=difference[1]<difference[3]<=d)
            self.assertEqual(before.size,after.size)

    def test_offline_lacks_weather_values_and_real_time_claims(self):
        data=model()
        data.update(status="stale",rows=[],route_groups={},frequency_rows=[],modes=[],frequency_modes=[])
        from floyd_next.passenger_layout import Board
        texts=[]
        old=Board.text
        def capture(self,box,value,*a,**kw):
            texts.append(value)
            return old(self,box,value,*a,**kw)
        with patch.object(Board,"text",capture):
            render_board(data,snapshot=True)
        self.assertIn("Прогноз устарел",texts)
        self.assertIn("Карта не подключена",texts)
        self.assertEqual(texts.count("—"),4)
        self.assertNotIn("Прогноз обновлён",texts)
        self.assertNotIn("ЖЕСТОВОЕ ОБЪЯВЛЕНИЕ",texts)
        self.assertNotIn("17",texts)

    def test_snapshot_uses_real_kiosk_renderer_in_exact_16x10_extent(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            output=root/"preview.png"
            # None of the old vertical appenders may be needed on the kiosk path.
            with patch("floyd_next.passenger_board.append_route_catalog",side_effect=AssertionError), \
                 patch("floyd_next.station_context.compose_context",side_effect=AssertionError), \
                 patch("floyd_next.passenger.open_voice",side_effect=AssertionError):
                code=passenger.main(["--state-dir",d,"--stop-id","4","--snapshot",str(output),
                                     "--snapshot-size","1920","1200"])
            self.assertEqual(code,0)
            with Image.open(output) as image:
                self.assertEqual(image.size,(1920,1200))


if __name__=="__main__":
    unittest.main()
