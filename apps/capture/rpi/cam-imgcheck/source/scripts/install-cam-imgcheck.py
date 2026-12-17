#!/usr/bin/env python3
"""Install a private copy of the bundled runtime into a user-specified prefix."""
import argparse
import os
from pathlib import Path
from runpy import run_path
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RPI = Path('apps/capture/rpi')
VERSION = run_path(str(ROOT/RPI/'imgcheck/__init__.py'))['VERSION']
RELEASE = f'lib/cam-imgcheck-{VERSION}'
USB = Path('apps/capture/usb')
SHARED = Path('shared/usb-tools/camera_tests_10')


def runtime_files():
    yield RPI/'cam-imgcheck.py', Path('cam-imgcheck.py')
    for name in ('__init__.py','regions.py','review.py','gui.py','gui_platform.py','photometry.py','sharpness_history.py'):
        yield RPI/'imgcheck'/name, Path('imgcheck')/name
    for name in ('__init__.py','rpi_still_backend.py','rpi_still_deps.py'):
        yield RPI/'rpi_still'/name, Path('rpi_still')/name
    yield SHARED/'camera_defaults.py', Path('rpi_still/camera_defaults.py')
    for name in ('camera_common','roi_common','camera_rpi','cli_input'):
        yield SHARED/(name+'.py'), Path('rpi_preview')/(name+'.py')
    for directory, names in (
            ('camera_shared',('__init__','camera_common','camera_preview','camera_session','dataset_metadata','exposure_stats','gui_platform','image_metadata','roi','roi_common')),
            ('capture_common',('__init__','files','logfile','values'))):
        for name in names:
            component=Path(directory)/(name+'.py')
            yield USB/component,component
    for name in ('Inter-Regular.otf', 'Inter-SemiBold.otf', 'OFL'):
        component = Path('camera_shared/shortcut_fonts')/name
        yield USB/component, component
    yield Path('apps/roi/editor/roi-camera-rpi.py'),Path('roi-camera-rpi.py')
    yield Path('apps/calibration/focus/roi-sharpness-rpi.py'),Path('roi-sharpness-rpi.py')


LAUNCHER = f"""#!/usr/bin/env python3
import runpy
import sys
from pathlib import Path
runtime = Path(__file__).resolve().parents[1] / {RELEASE!r}
sys.path.insert(0, str(runtime))
runpy.run_path(str(runtime / 'cam-imgcheck.py'), run_name='__main__')
""".encode("utf-8")


def install(prefix):
    prefix=prefix.resolve()
    runtime=prefix/RELEASE
    entry=prefix/'bin/cam-imgcheck.py'
    files={runtime/target:(ROOT/source).read_bytes() for source,target in runtime_files()}
    files[entry]=LAUNCHER
    for path,data in files.items():
        if path.exists() and path.read_bytes()!=data:
            raise FileExistsError(f'Different file already exists: {path}')
    for path,data in files.items():
        if path.exists():
            continue
        path.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
            temp=Path(f.name)
            try:
                f.write(data)
                f.flush()
            except BaseException:
                f.close()
                temp.unlink()
                raise
        try:
            temp.chmod(0o755 if path==entry else 0o644)
            if os.name=='nt':
                os.rename(temp,path)
            else:
                os.link(temp,path)
        finally:
            temp.unlink(missing_ok=True)
    return entry


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix',required=True,type=Path)
    print(install(parser.parse_args().prefix))
