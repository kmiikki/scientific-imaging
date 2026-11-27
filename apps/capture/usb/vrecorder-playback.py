#!/usr/bin/env python3
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("vrecorder-playback.py 0.1.0")
        raise SystemExit(0)

from vrecorder.playback_cli import main
if __name__ == '__main__':
    raise SystemExit(main())
