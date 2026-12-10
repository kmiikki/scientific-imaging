#!/usr/bin/env python3
"""Windows/Linux VRECORDER Light Edition: FOV/ROI recording and FOV preview."""
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("vrecorder_le.py 0.1.1")
        raise SystemExit(0)

from vrecorder.le_cli import main

if __name__ == '__main__':
    raise SystemExit(main())
