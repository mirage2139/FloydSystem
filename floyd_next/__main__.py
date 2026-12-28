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

def _export_accessibility(states, out, *, stale_after, synthesize, sign_manifest):
    from .accessibility import export_announcements
    events = errors = 0
    for state in states:
        try:
            events += len(export_announcements(state, int(time.time()), out,
                          stale_after=stale_after, synthesize=synthesize, sign_manifest=sign_manifest))
        except (ValueError, OSError):
            errors += 1
    return events, errors

def _build_parser():
    cli = argparse.ArgumentParser(description="FloydSystem Next (local operator tools)")
    cmds = cli.add_subparsers(dest="command", required=True)
    poll = cmds.add_parser("poll", help="read configured real transit feed(s) once")
    poll.add_argument("--config", type=Path, required=True)
    poll.add_argument("--state-dir", type=Path, required=True)
    poll.add_argument("--watch", action="store_true", help="explicitly poll continuously")
    poll.add_argument("--interval", type=bounded_int(30, 3600), default=60)
    poll.add_argument("--stale-after", type=bounded_int(30, 3600), default=120)
    poll.add_argument("--announce-dir", type=Path, help="opt in to local bilingual announcement files")
    poll.add_argument("--synthesize", action="store_true", help="explicitly write WAV using a local speech engine if available")
    poll.add_argument("--sign-manifest", type=Path, help="local manifest of operator-approved sign videos")
    cover = cmds.add_parser("coverage", help="show verified provider coverage without network calls")
    cover.add_argument("--country", choices=("RU","FI"))
    dashboard = cmds.add_parser("dashboard", help="local read-only dashboard")
    dashboard.add_argument("--state-dir", type=Path, required=True)
    dashboard.add_argument("--port", type=bounded_int(1024, 65535), default=8765)
    dashboard.add_argument("--stale-after", type=bounded_int(30, 3600), default=120)
    return cli, poll

def _validate_poll_args(args, poll):
    if (args.synthesize or args.sign_manifest) and args.announce_dir is None:
        poll.error("--synthesize and --sign-manifest require --announce-dir")
    if args.announce_dir is not None:
        out, station = args.announce_dir.resolve(), args.state_dir.resolve()
        if out == station or out in station.parents or station in out.parents:
            poll.error("announcement and state directories must be separate")

def _run_poll(args):
    stops = load_config(args.config)
    failures = 0
    while True:
        states = poll_once(stops, args.state_dir, stale_after=args.stale_after)
        # Do not log full configuration or data. Aggregate status only.
        counts = {s:sum(row["status"]==s for row in states) for s in ("live","stale","unavailable")}
        export_errors = 0
        if args.announce_dir is not None:
            count, export_errors = _export_accessibility(states, args.announce_dir,
                stale_after=args.stale_after, synthesize=args.synthesize, sign_manifest=args.sign_manifest)
            counts.update(announcement_events=count, announcement_export_errors=export_errors)
        print(json.dumps(counts), flush=True)
        if not args.watch:
            return 0 if counts["live"] == len(states) and not export_errors else 2
        failures = 0 if counts["live"] == len(states) else failures + 1
        time.sleep(next_delay(args.interval, failures))

def main(argv=None):
    cli, poll = _build_parser()
    args = cli.parse_args(argv)
    if args.command == "poll":
        _validate_poll_args(args, poll)
    try:
        if args.command == "coverage":
            from .providers import coverage
            print(json.dumps(coverage(args.country),ensure_ascii=False,indent=2))
            return 0
        if args.command == "dashboard":
            from .dashboard import serve_dashboard
            serve_dashboard(args.state_dir, port=args.port, stale_after=args.stale_after)
            return 0
        return _run_poll(args)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError):
        print("FloydSystem: unable to complete local operation; check configuration and permissions.",file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
