"""Bounded previous-evaluated-frame difference and consecutive qualification.

No camera, program, GUI, saving, hold, grid or trigger-queue ownership.
"""
from dataclasses import dataclass, asdict
from decimal import Decimal
from fractions import Fraction
import hashlib
import json
from pathlib import Path
from camera_shared.roi import bounds


def number(value, name, low, high, *, integer=False):
    if isinstance(value,bool) or not isinstance(value,(int,float,Decimal,Fraction)):
        raise ValueError(name+' must be numeric')
    try:v=Fraction(str(value)) if isinstance(value,float) else Fraction(value)
    except (ValueError,OverflowError):raise ValueError(name+' must be finite') from None
    if not low<=v<=high or integer and v.denominator!=1:raise ValueError(name+' outside bounds')
    return int(v) if integer else v


@dataclass(frozen=True)
class MotionConfig:
    analysis_fps: Fraction = Fraction(5)
    analysis_width: int = 480
    blur_kernel: int = 3
    pixel_threshold: int = 20
    changed_fraction_threshold: Fraction = Fraction(1,100)
    consecutive_frames: int = 2
    reference_mode: str = 'previous'
    max_gap_s: Fraction = Fraction(2)
    roi_json: bytes | None = None

    def __post_init__(self):
        specs={'analysis_fps':(Fraction(1,10),10,False),'analysis_width':(16,1920,True),
               'blur_kernel':(1,15,True),'pixel_threshold':(1,255,True),
               'changed_fraction_threshold':(Fraction(1,1000000),1,False),
               'consecutive_frames':(1,32,True),'max_gap_s':(Fraction(1,10),60,False)}
        for name,(lo,hi,integer) in specs.items():
            object.__setattr__(self,name,number(getattr(self,name),name,lo,hi,integer=integer))
        if self.blur_kernel%2!=1:raise ValueError('blur_kernel must be odd')
        if self.max_gap_s<1/self.analysis_fps:raise ValueError('max_gap_s shorter than analysis period')
        if self.reference_mode!='previous':raise ValueError('only previous reference supported')
        if self.roi_json is not None:
            if type(self.roi_json) is not bytes or len(self.roi_json)>8192:raise ValueError('ROI must be bounded immutable JSON bytes')
            from camera_shared.roi_common import validate_roi
            validate_roi(json.loads(self.roi_json))

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data,dict):raise ValueError('detector config must be an object')
        allowed=set(cls.__dataclass_fields__)-{'roi_json'}|{'roi'}
        if set(data)-allowed:raise ValueError('unknown detector configuration fields')
        defaults=cls();values={}
        specs={'analysis_fps':(Fraction(1,10),10,False),'analysis_width':(16,1920,True),
               'blur_kernel':(1,15,True),'pixel_threshold':(1,255,True),
               'changed_fraction_threshold':(Fraction(1,1000000),1,False),
               'consecutive_frames':(1,32,True),'max_gap_s':(Fraction(1,10),60,False)}
        for name,(lo,hi,i) in specs.items():values[name]=number(data.get(name,getattr(defaults,name)),name,lo,hi,integer=i)
        if values['blur_kernel']%2!=1:raise ValueError('blur_kernel must be odd')
        if values['max_gap_s']<1/values['analysis_fps']:raise ValueError('max_gap_s shorter than analysis period')
        if data.get('reference_mode','previous')!='previous':raise ValueError('only previous reference supported')
        roi=data.get('roi')
        if roi is not None:
            # Shared ROI schema uses floats for descriptive relative/aspect values.
            roi=json.loads(json.dumps(roi,default=lambda x:float(x) if isinstance(x,Decimal) else x))
            from camera_shared.roi_common import validate_roi
            validate_roi(roi)
            values['roi_json']=json.dumps(roi,sort_keys=True,separators=(',',':')).encode()
            if len(values['roi_json'])>8192:raise ValueError('ROI resource exceeds 8 KiB')
        return cls(**values)

    def validate_geometry(self,width,height):
        rectangle=bounds(json.loads(self.roi_json) if self.roi_json else None,width,height)
        w,h=(rectangle[2],rectangle[3]) if rectangle else (width,height)
        if max(1,round(h*min(self.analysis_width,w)/w))>1920:raise ValueError('analysis height exceeds 1920; choose a suitable ROI/width')
        return rectangle

    def record(self):
        d=asdict(self);d.pop('roi_json')
        for k,v in list(d.items()):
            if isinstance(v,Fraction):d[k]={'numerator':v.numerator,'denominator':v.denominator}
        d['roi']=json.loads(self.roi_json) if self.roi_json else None
        return d

    @property
    def sha256(self):
        return hashlib.sha256(json.dumps(self.record(),sort_keys=True,separators=(',',':')).encode()).hexdigest()


def load_resources(path):
    def pairs(items):
        d={}
        for k,v in items:
            if k in d:raise ValueError('duplicate resource key: '+k)
            d[k]=v
        return d
    with Path(path).open('rb') as f:raw=f.read(65537)
    if len(raw)>65536:raise ValueError('motion resources exceed 64 KiB')
    def invalid(x):raise ValueError('nonfinite resource value: '+x)
    d=json.loads(raw,parse_float=Decimal,parse_constant=invalid,object_pairs_hook=pairs)
    if not isinstance(d,dict) or set(d)!={'format','version','detectors'} or d['format']!='motion-detectors' or type(d['version']) is not int or d['version']!=1:
        raise ValueError('expected motion-detectors version 1')
    configs=d['detectors']
    if not isinstance(configs,dict) or not 1<=len(configs)<=8:raise ValueError('1..8 named detector resources required')
    for name in configs:
        if not isinstance(name,str) or not name.strip() or len(name)>128:raise ValueError('invalid detector name')
    return {k:MotionConfig.from_dict(v) for k,v in configs.items()}


@dataclass(frozen=True)
class Observation:
    result: str
    state_before: str
    state_after: str
    onset: bool
    metric: Fraction | None
    threshold: Fraction
    qualification_count: int
    frame_id: int
    observed_monotonic_ns: int
    analysis_size: tuple | None
    reason: str


class MotionDetector:
    def __init__(self,config):
        self.config=config;self.reset()

    def reset(self):
        self.reference=None;self.state='NO_MOTION';self.count=0
        self.last_id=None;self.last_ns=None;self.next_ns=None;self.skipped=0

    def due(self,now):return self.next_ns is None or now>=self.next_ns

    def observe(self,frame,frame_id,now):
        if type(now) is not int or now<0:raise ValueError('observation time must be monotonic integer ns')
        if self.last_ns is not None and now<self.last_ns:raise ValueError('observation time decreased')
        before=self.state;size=None
        def result(kind,reason,metric=None,onset=False):
            return Observation(kind,before,self.state,onset,metric,self.config.changed_fraction_threshold,
                               self.count,frame_id,now,size,reason)
        if frame_id==self.last_id:return result('NOT_EVALUATED','duplicate_frame')
        if not self.due(now):
            self.skipped+=1;return result('NOT_EVALUATED','rate_decimated')
        import numpy as np
        import cv2
        if not isinstance(frame,np.ndarray) or frame.dtype!=np.uint8 or frame.ndim not in (2,3) or frame.size==0 or frame.ndim==3 and frame.shape[2]!=3:
            return result('NOT_EVALUATED','invalid_frame')
        rect=self.config.validate_geometry(frame.shape[1],frame.shape[0])
        image=frame if rect is None else frame[rect[1]:rect[1]+rect[3],rect[0]:rect[0]+rect[2]]
        # Source-pixel crop FIRST. Do not upscale small images.
        width=min(self.config.analysis_width,image.shape[1]);height=max(1,round(image.shape[0]*width/image.shape[1]))
        if image.ndim==3:image=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
        image=cv2.resize(image,(width,height),interpolation=cv2.INTER_AREA)
        if self.config.blur_kernel>1:image=cv2.GaussianBlur(image,(self.config.blur_kernel,)*2,0)
        size=(width,height)
        gap=self.last_ns is not None and Fraction(now-self.last_ns,10**9)>self.config.max_gap_s
        initial=self.reference is None or self.reference.shape!=image.shape or gap
        old=self.reference;self.reference=image;self.last_id=frame_id;self.last_ns=now
        self.next_ns=Fraction(now)+10**9/self.config.analysis_fps
        if initial:
            self.count=0  # discontinuity resets reference, never implicitly rearms MOTION
            return result('NOT_EVALUATED','reference_reset_gap' if gap else 'reference_established')
        metric=Fraction(int(np.count_nonzero(cv2.absdiff(image,old)>=self.config.pixel_threshold)),image.size)
        if metric>=self.config.changed_fraction_threshold:
            self.count=min(self.config.consecutive_frames,self.count+1)
            onset=self.state=='NO_MOTION' and self.count>=self.config.consecutive_frames
            if onset:self.state='MOTION'
            return result(self.state,'evaluated',metric,onset)
        self.count=0;self.state='NO_MOTION'
        return result('NO_MOTION','evaluated',metric)
