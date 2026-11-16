#!/usr/bin/env python3
"""Print package versions, camera identity, control ranges and modes on the real Pi."""
from importlib import metadata
import json
import os
import platform
import subprocess
import sys


def main():
    import cv2
    import libcamera
    import picamera2
    from picamera2 import Picamera2
    versions={}
    for name in ('python3-picamera2','python3-libcamera','python3-opencv','rpicam-apps'):
        p=subprocess.run(['dpkg-query','-W','-f=${Version}',name],capture_output=True,text=True)
        versions[name]=p.stdout if p.returncode==0 else None
    try:
        picam_version=metadata.version('picamera2')
    except metadata.PackageNotFoundError:
        picam_version=getattr(picamera2,'__version__',None)
    print(json.dumps(dict(host=platform.node(),kernel=platform.release(),arch=platform.machine(),
                          python=sys.version,picamera2=picam_version,opencv=cv2.__version__,
                          libcamera_binding=getattr(libcamera,'__version__',None),
                          packages=versions,display=os.getenv('DISPLAY'),wayland=os.getenv('WAYLAND_DISPLAY'))))
    for camera in Picamera2.global_camera_info():
        print('camera',json.dumps(camera,default=str))
        cam=Picamera2(camera['Num'])
        try:
            print('sensor_modes',json.dumps(cam.sensor_modes,default=str))
            print('camera_controls',json.dumps(cam.camera_controls,default=str))
        finally:
            cam.close()


if __name__=='__main__':
    main()
