import unittest
from floyd_next.hardware_model import Controller,tick


class HardwareModelTests(unittest.TestCase):
    def simulate(self,state=Controller(),**updates):
        fields=dict(hour=12,illumination=90,motion=False,button=False,microphone_voltage=0)
        return tick(state,**(fields|updates))

    def test_motion_light_and_night_clock(self):
        for inputs, want in (({},False),({"hour":19},True),({"hour":7},False),
                             ({"illumination":20,"motion":True},True),
                             ({"illumination":20},False)):
            self.assertEqual(self.simulate(**inputs)[1]["light_requested"],want)

    def test_commands_update_logical_state_only(self):
        state,out=self.simulate(command="light_on")
        self.assertTrue(out["simulation"])
        self.assertTrue(out["light_requested"])
        state,out=self.simulate(state,command="light_auto")
        self.assertFalse(out["light_requested"])
        state,out=self.simulate(state,command="clock_off",hour=20)
        self.assertFalse(out["light_requested"])
        state,out=self.simulate(state,command="clock_on",hour=20)
        self.assertTrue(out["light_requested"])

    def test_alarm_edges_and_mic_toggle_no_device(self):
        state,out=self.simulate(button=True)
        self.assertTrue(out["alarm_requested"])
        state,out=self.simulate(state,button=True)
        self.assertFalse(out["alarm_requested"])
        state,out=self.simulate(state,microphone_voltage=3)
        self.assertTrue(out["alarm_requested"])
        state,out=self.simulate(state,microphone_voltage=3)
        self.assertFalse(out["alarm_requested"])
        state,out=self.simulate(state,microphone_voltage=3,command="microphone_off")
        self.assertFalse(out["alarm_requested"])
        self.assertFalse(out["microphone_enabled"])

    def test_invalid_sensor_data(self):
        for values in ({"hour":25},{"illumination":-1},{"motion":1},
                       {"microphone_voltage":float("nan")},{"command":"invalid"}):
            with self.assertRaises(ValueError):
                self.simulate(**values)
