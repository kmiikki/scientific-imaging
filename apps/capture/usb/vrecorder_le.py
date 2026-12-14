#!/usr/bin/env python3
"""Windows/Linux VRECORDER Light Edition: FOV/ROI recording and FOV preview."""
from vrecorder import LE_VERSION

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print(f"vrecorder_le.py {LE_VERSION}")
        raise SystemExit(0)

from vrecorder.le_cli import main

if __name__ == '__main__':
    raise SystemExit(main())
