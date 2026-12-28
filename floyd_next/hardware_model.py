"""Offline desktop model of the historic stop controller, not a device driver.

No serial access, microphones, GPIO, speakers or physical alarm actions.
The original firmware is left in arduino/ for independent hardware review.
"""
from dataclasses import dataclass
import argparse
import json
import math


@dataclass(frozen=True)
class Controller:
    clock_enabled: bool = True
    microphone_enabled: bool = True
    manual_light: bool = False
    button_previous: bool = False
    high_previous: bool = False


def tick(state, *, hour, illumination, motion, button, microphone_voltage, command=""):
    """Model the intended lighting, night schedule and alarm-request edges.

    Inputs are explicit synthetic measurements; output is a desired logical
    state only. It fixes the historic blocking delay/recursive light loop,
    repeated held-button events and ambiguous clock boundaries.
    """
    if (type(hour) is not int or not 0<=hour<24 or type(illumination) is not int
            or not 0<=illumination<=1023 or type(motion) is not bool
            or type(button) is not bool or type(microphone_voltage) not in (int,float)
            or not math.isfinite(microphone_voltage) or not 0<=microphone_voltage<=5
            or command not in ("","light_on","light_auto","alarm_request","microphone_on",
                               "microphone_off","clock_on","clock_off")):
        raise ValueError("invalid simulated input")
    clock=state.clock_enabled
    mic=state.microphone_enabled
    manual=state.manual_light
    if command=="clock_on": clock=True
    if command=="clock_off": clock=False
    if command=="microphone_on": mic=True
    if command=="microphone_off": mic=False
    if command=="light_on": manual=True
    if command=="light_auto": manual=False
    high=mic and microphone_voltage>2.4
    requested=(command=="alarm_request" or (button and not state.button_previous)
               or (high and not state.high_previous))
    # Logical only: keep automatic lighting when dark with motion or during
    # configured night hours. Alarm requests are separate, never actuated.
    light=manual or (illumination<40 and motion) or (clock and (hour>=19 or hour<7))
    updated=Controller(clock,mic,manual,button,high)
    return updated,{"simulation":True,"light_requested":bool(light),"alarm_requested":bool(requested),
                    "clock_enabled":clock,"microphone_enabled":mic}


def main(argv=None):
    cli=argparse.ArgumentParser(description="Offline FloydSystem lighting and alarm state model; no hardware")
    cli.add_argument("--hour",required=True,type=int)
    cli.add_argument("--illumination",required=True,type=int)
    cli.add_argument("--motion",action="store_true")
    cli.add_argument("--button",action="store_true")
    cli.add_argument("--microphone-voltage",type=float,default=0)
    cli.add_argument("--command",default="")
    args=cli.parse_args(argv)
    try:
        _,out=tick(Controller(),hour=args.hour,illumination=args.illumination,motion=args.motion,
                   button=args.button,microphone_voltage=args.microphone_voltage,command=args.command)
    except ValueError as exc:
        cli.error(str(exc))
    print(json.dumps(out))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
