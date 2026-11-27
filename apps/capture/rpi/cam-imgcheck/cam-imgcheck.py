#!/usr/bin/env python3
"""Run the bundled cam-imgcheck without changing the working directory."""
from pathlib import Path
import runpy
import sys

if __name__ == '__main__':
    runtime = Path(__file__).resolve().parent / 'source/apps/capture/rpi'
    sys.path.insert(0, str(runtime))
    runpy.run_path(str(runtime / 'cam-imgcheck.py'), run_name='__main__')
