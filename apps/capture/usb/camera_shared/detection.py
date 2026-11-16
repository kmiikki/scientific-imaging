"""Replaceable OpenCV detector. No files, camera control or scheduler mutations."""
from copy import deepcopy
import cv2
import numpy as np


class Detector:
    algorithm='opencv-difference/1'
    def __init__(self,settings):self.configure(settings)
    def configure(self,settings):self.settings=deepcopy(settings);self.reset()
    def reset(self):self.reference=None;self.reference_time=None;self.frame_id=None
    def prepare(self,pixels):
        if pixels.dtype!=np.uint8:raise ValueError('Detection requires 8-bit pixels')
        s=self.settings;image=pixels
        h,w=image.shape[:2]
        if s['metric']=='pixels' and s['size']=='auto':
            scale=min(1,max(640/max(w,h),240/min(w,h)))
            if scale<1:image=cv2.resize(image,(max(1,round(w*scale)),max(1,round(h*scale))),interpolation=cv2.INTER_AREA)
        channel=s['channel']
        if channel=='gray':image=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
        elif channel in ('b','g','r'):image=image[:,:,'bgr'.index(channel)]
        if s['metric']=='pixels':
            denoise=s['pixels']['denoise'];k=denoise['kernel_size']
            if denoise['method']=='median' and min(image.shape[:2])>=k:image=cv2.medianBlur(image,k)
        return image.copy()
    def analyze(self,pixels,frame_id,received):
        if frame_id==self.frame_id:return dict(result='not_evaluated')
        image=self.prepare(pixels);self.frame_id=frame_id
        if self.reference is None or image.shape!=self.reference.shape:
            self.reference=image;self.reference_time=received
            return dict(result='not_evaluated')
        s=self.settings;before=self.reference;before_time=self.reference_time
        if s['metric']=='pixels':
            diff=cv2.absdiff(image,before)>=s['pixels']['threshold']
            if diff.ndim==3:diff=diff.any(axis=2)
            score=float(diff.mean()*100);detected=score>=s['pixels']['area_percent']
        else:
            delta=image.mean(axis=(0,1),dtype=np.float64)-before.mean(axis=(0,1),dtype=np.float64)
            direction=s['mean']['direction']
            measure=delta if direction=='increase' else -delta if direction=='decrease' else np.abs(delta)
            score=float(np.max(measure));detected=score>=s['mean']['threshold']
        if s['mode']=='motion' or detected:self.reference=image;self.reference_time=received
        return dict(result='detected' if detected else 'no_change',score=score,before=before,after=image,before_s=before_time,after_s=received)
