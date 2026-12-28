"""Usage: python -m floyd_next --help."""
import argparse
import json
from pathlib import Path
import sys
import time

from .runner import load_config, next_delay, poll_once

def bounded_int(low, high):
    def parse(value):
        try:
            n = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError("expected an integer") from exc
        if not low <= n <= high:
            raise argparse.ArgumentTypeError(f"expected {low}..{high}")
        return n
    return parse

def main(argv=None):
    cli = argparse.ArgumentParser(description="FloydSystem Next (local operator tools)")
    cmds = cli.add_subparsers(dest="command", required=True)
    poll = cmds.add_parser("poll", help="read configured real transit feed(s) once")
    poll.add_argument("--config", type=Path, required=True)
    poll.add_argument("--state-dir", type=Path, required=True)
    poll.add_argument("--watch", action="store_true", help="explicitly poll continuously")
    poll.add_argument("--interval", type=bounded_int(30, 3600), default=60)
    poll.add_argument("--stale-after", type=bounded_int(30, 3600), default=120)
    dashboard = cmds.add_parser("dashboard", help="local read-only dashboard")
    dashboard.add_argument("--state-dir", type=Path, required=True)
    dashboard.add_argument("--port", type=bounded_int(1024, 65535), default=8765)
    dashboard.add_argument("--stale-after", type=bounded_int(30, 3600), default=120)
    args = cli.parse_args(argv)
    try:
        if args.command == "dashboard":
            from .dashboard import serve_dashboard
            serve_dashboard(args.state_dir, port=args.port, stale_after=args.stale_after)
            return 0
        stops = load_config(args.config)
        failures = 0
        while True:
            states = poll_once(stops, args.state_dir, stale_after=args.stale_after)
            # Do not log full configuration or data. Aggregate status only.
            counts = {s:sum(row["status"]==s for row in states) for s in ("live","stale","unavailable")}
            print(json.dumps(counts), flush=True)
            if not args.watch:
                return 0 if counts["live"] == len(states) else 2
            failures = 0 if counts["live"] == len(states) else failures + 1
            time.sleep(next_delay(args.interval, failures))
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError):
        print("FloydSystem: unable to complete local operation; check configuration and permissions.",file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
