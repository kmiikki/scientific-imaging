"""Finite image settling; control verification is performed by the camera backend."""
import time
from camera_shared.roi import bounds
from camera_shared.errors import AcquisitionError


def crop(pixels,roi):
    from camera_shared.camera_preview import crop_image
    h,w=pixels.shape[:2]
    return crop_image(pixels,bounds(roi,w,h))


def settle(camera,settings,roi,*,cancel=lambda:False,counter=time.perf_counter,on_frame=lambda:None):
    deadline=counter()+settings['timeout_s']
    previous=None
    previous_id=None
    stable=0
    frames=0
    while counter()<deadline:
        if cancel(): raise InterruptedError('Stopped during settle')
        try: frame_id,received,pixels=camera.get(deadline=deadline)
        except AcquisitionError:
            # Missing frames are acquisition failures, never image instability.
            raise
        if received>deadline or counter()>deadline:
            break
        if frame_id==previous_id: continue
        previous_id=frame_id
        on_frame()
        means=crop(pixels,roi).mean(axis=(0,1))
        frames+=1
        if not settings['image_check']:
            return dict(stable=True,frames=frames,comparisons=0)
        if previous is not None:
            stable=stable+1 if abs(means-previous).max()<=settings['threshold'] else 0
        previous=means
        if stable>=settings['comparisons']:
            return dict(stable=True,frames=frames,comparisons=stable)
    if frames==0: raise AcquisitionError('No fresh image within the settle budget')
    return dict(stable=False,frames=frames,comparisons=stable)
