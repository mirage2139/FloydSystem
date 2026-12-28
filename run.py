"""PyCharm-friendly launcher for the new native FloydSystem board.

The historical main.py is intentionally preserved for reference, not executed.
Run this file with no arguments for the documented Föli demonstration. Pass
any kiosk arguments to select an explicitly configured real local station.
"""
from pathlib import Path
import sys

from floyd_next import kiosk


def main(argv=None):
    if argv is None:
        argv=sys.argv[1:]
    if argv:
        return kiosk.main(argv)
    project=Path(__file__).resolve().parent
    return kiosk.main([
        "--config", str(project/"floyd-next.example.json"),
        "--state-dir", str(project/".floyd-state"),
        "--provider","foli","--stop-id","4","--timezone","Europe/Helsinki","--windowed",
    ])


if __name__=="__main__":
    raise SystemExit(main())
