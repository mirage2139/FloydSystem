"""PyCharm-friendly native board launcher; the original FloydNV is archived.

Default: private Saint Petersburg timetable preview (not a live forecast).
Explicit kiosk arguments continue to select a configured operator source.
"""
from pathlib import Path
import sys
from floyd_next import kiosk, spb_preview


def main(argv=None):
    if argv is None:
        argv=sys.argv[1:]
    project=Path(__file__).resolve().parent
    if not argv:
        return spb_preview.main(["--mirror-preview","--state-dir",str(project/".floyd-state-spb"),
                                 "--weather-noncommercial"])
    if argv[0]=="--spb-preview":
        return spb_preview.main(["--mirror-preview",*argv[1:]])
    if argv==["--demo-foli"]:
        return kiosk.main([
            "--config",str(project/"floyd-next.example.json"),
            "--state-dir",str(project/".floyd-state"),
            "--provider","foli","--stop-id","4","--timezone","Europe/Helsinki","--windowed",
        ])
    return kiosk.main(argv)


if __name__=="__main__":
    raise SystemExit(main())
