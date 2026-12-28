"""One-command native display with background transit and optional weather refreshers."""
from __future__ import annotations

import argparse
import math
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .runner import load_config
from . import passenger


def prepare(cli, args):
    stops = load_config(args.config)
    selected = [s for s in stops if s.get("provider", "foli") == args.provider
                and s["stop_id"] == args.stop_id]
    if len(selected) != 1:
        cli.error("select an exact provider/stop ID present in the transit configuration")
    if len(stops) != 1:
        cli.error("a kiosk configuration must contain only its selected stop")
    if args.timezone:
        try:
            ZoneInfo(args.timezone)
        except ZoneInfoNotFoundError:
            cli.error("unknown timezone; install tzdata if needed")
    if args.weather_noncommercial:
        if args.lat is None and args.lon is None:
            from .station_setup import configured_coordinates
            try:
                args.lat,args.lon=configured_coordinates(selected[0])
            except ValueError:
                cli.error("noncommercial weather requires reviewed station coordinates or --lat and --lon")
        if not (args.lat is not None and args.lon is not None
                and math.isfinite(args.lat) and math.isfinite(args.lon)
                and -90 <= args.lat <= 90 and -180 <= args.lon <= 180):
            cli.error("noncommercial weather requires exact valid --lat and --lon")
    elif args.lat is not None or args.lon is not None:
        cli.error("coordinates require explicit --weather-noncommercial; for commercial weather use a licensed local input")
    common = ["--state-dir", str(args.state_dir)]
    station = ["--provider", args.provider, "--stop-id", args.stop_id]
    poll = [sys.executable, "-m", "floyd_next", "poll", "--config", str(args.config),
            *common, "--watch", "--interval", str(args.interval), "--stale-after", str(args.stale_after)]
    children = [poll]
    if args.weather_noncommercial:
        children.append([sys.executable, "-m", "floyd_next.weather_auto", *common, *station, "--lat",
                         str(args.lat), "--lon", str(args.lon), "--watch"])
    ui = [*common, *station, "--stale-after", str(args.stale_after),
          "--voice", args.voice, "--voice-volume", str(args.voice_volume)]
    for name in ("timezone", "sign_manifest", "sign_components", "sign_cache", "station_map", "station_raster", "weather"):
        value = getattr(args, name)
        if value is not None:
            ui.extend(["--" + name.replace("_", "-"), str(value)])
    if selected[0].get("stop_name"):
        ui.extend(["--stop-name", str(selected[0]["stop_name"])])
    if args.voice_eta:
        ui.append("--voice-eta")
    if args.portrait:
        ui.append("--portrait")
    if args.windowed:
        ui.append("--windowed")
    return children, ui


def close_workers(workers):
    for worker in workers:
        if worker.poll() is None:
            worker.terminate()
    for worker in workers:
        try:
            worker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            worker.kill()
            worker.wait(timeout=5)


def main(argv=None):
    cli = argparse.ArgumentParser(description="FloydSystem: automatic background updates and native stop display")
    cli.add_argument("--config", type=Path, required=True)
    cli.add_argument("--state-dir", type=Path, required=True)
    cli.add_argument("--provider", default="foli")
    cli.add_argument("--stop-id", required=True)
    cli.add_argument("--timezone")
    cli.add_argument("--interval", type=int, default=60)
    cli.add_argument("--stale-after", type=int, default=120)
    cli.add_argument("--sign-manifest", type=Path)
    cli.add_argument("--sign-components", type=Path, help="reviewed pack for automatic local sign generation")
    cli.add_argument("--sign-cache", type=Path)
    cli.add_argument("--station-raster", type=Path)
    cli.add_argument("--station-map", type=Path)
    cli.add_argument("--weather", type=Path, help="reviewed external/local weather source (overrides automatic cache)")
    cli.add_argument("--weather-noncommercial", action="store_true", help="explicitly enable free noncommercial Open-Meteo weather")
    cli.add_argument("--lat", type=float)
    cli.add_argument("--lon", type=float)
    cli.add_argument("--voice", choices=("off", "ru", "en", "ru-en"), default="off")
    cli.add_argument("--voice-volume", type=int, default=60)
    cli.add_argument("--voice-eta",action="store_true",help="announce approximate minutes from fresh predictions")
    cli.add_argument("--portrait", action="store_true")
    cli.add_argument("--windowed", action="store_true")
    args = cli.parse_args(argv)
    if not (30 <= args.interval <= 3600 and args.interval <= args.stale_after <= 3600
            and 0 <= args.voice_volume <= 100):
        cli.error("invalid polling interval, stale timeout or volume")
    if args.voice_eta and args.voice=="off":
        cli.error("--voice-eta requires an enabled voice")
    if args.sign_cache and not args.sign_components:
        cli.error("--sign-cache requires --sign-components")
    if args.weather and args.weather_noncommercial:
        cli.error("select one weather source, not both")
    workers = []
    try:
        children, ui = prepare(cli, args)
        for command in children:
            workers.append(subprocess.Popen(command, shell=False))
        return passenger.main(ui)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError):
        print("FloydSystem: kiosk could not start; check the local configuration.", file=sys.stderr)
        return 2
    finally:
        close_workers(workers)


if __name__ == "__main__":
    raise SystemExit(main())
