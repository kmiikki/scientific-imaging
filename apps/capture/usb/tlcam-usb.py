#!/usr/bin/env python3
"""USB timelapse entry point; USB capture and scheduling."""
import sys
import os
if sys.platform.startswith('linux'):
    # Match campreview-usb; retain an explicit accessibility opt-in.
    os.environ.setdefault('NO_AT_BRIDGE','1')
sys.dont_write_bytecode = True
from tlcam.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
