from datetime import timezone
import tempfile
from pathlib import Path
import unittest
from floyd_next.state import update_state,write_state,read_state
from floyd_next.passenger_board import board_data,render_board,append_frequency_catalog

NOW=1800000000

def snapshot():
    return {"source":"gtfsschedule:ru:spb","stop_id":"x","stop_name":"Тест","observed_at":NOW,
            "attribution":"Предварительное расписание, не прогноз","arrivals":[],
            "frequency_windows":[{"route":"222","destination":"Пункт Б","mode":"bus",
                "window_start":NOW+600,"window_end":NOW+3600,"headway_secs":900,"calendar_unverified":True}]}

class FrequencyTest(unittest.TestCase):
    def test_roundtrip_has_no_arrivals_or_events(self):
        state=update_state(None,snapshot(),stop_id="x",now=NOW)
        self.assertEqual(state["arrivals"],[])
        self.assertEqual(state["announcements"],[])
        self.assertEqual(state["frequency_windows"],snapshot()["frequency_windows"])
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"state.json";write_state(p,state);loaded=read_state(p)
        data=board_data(loaded,"x",NOW,timezone.utc)
        self.assertEqual(data["frequency_rows"][0][2],"≈15 мин")
        self.assertEqual(data["rows"],[])
        self.assertEqual(data["frequency_modes"],["Автобус"])
        self.assertEqual(board_data(loaded,"x",NOW+121,timezone.utc)["frequency_rows"],[])
        self.assertEqual(render_board(data).size,(1440,810))

    def test_not_accepted_as_live_vehicle_source(self):
        s=snapshot();s["source"]="foli"
        self.assertEqual(update_state(None,s,stop_id="x",now=NOW)["status"],"unavailable")
        s=snapshot();s["frequency_windows"][0]["headway_secs"]=-1
        self.assertEqual(update_state(None,s,stop_id="x",now=NOW)["status"],"unavailable")

    def test_interval_catalog_separate_from_timetabled_arrival(self):
        s=snapshot();s["arrivals"]=[{"trip_id":"a","route":"40","destination":"Пункт В",
            "mode":"bus","realtime":False,"arrival_at":NOW+50}]
        state=update_state(None,s,stop_id="x",now=NOW)
        data=board_data(state,"x",NOW,timezone.utc)
        self.assertEqual(len(data["frequency_rows"]),1)
        self.assertEqual(len(data["rows"]),1)
        canvas=render_board(data)
        self.assertGreater(append_frequency_catalog(canvas,data).height,canvas.height)
