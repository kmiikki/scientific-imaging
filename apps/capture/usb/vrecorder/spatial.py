"""One exact shared ROI and independent recording/display spatial selection."""
from copy import deepcopy
from camera_shared.roi_common import load_roi
from camera_shared.roi import bounds


class Spatial:
    def __init__(self,width,height,roi=None,recording_mode='fov',preview_mode='follow'):
        self.width=width;self.height=height;self.roi=None;self.rectangle=None
        if roi is not None:self.load(roi)
        self.validate_recording(recording_mode);self.validate_preview(preview_mode)
        self.recording_mode=recording_mode;self.preview_mode=preview_mode
    def load(self,data):
        data=load_roi(data) if not isinstance(data,dict) else deepcopy(data)
        rectangle=bounds(data,self.width,self.height)
        # Conservative 4:2:0/4:2:2 compatible geometry: exact, never auto-round.
        if any(v%2 for v in rectangle):raise ValueError('ROI x0, y0, width and height must be even (subsampled recording alignment)')
        self.roi=data;self.rectangle=rectangle
    def validate_recording(self,mode):
        if mode not in ('fov','roi'):raise ValueError('recording mode must be fov or roi')
        if mode=='roi' and self.rectangle is None:raise ValueError('recording roi requires a configured ROI')
    def validate_preview(self,mode):
        if mode not in ('follow','fov','roi'):raise ValueError('preview mode must be follow, fov or roi')
        if mode=='roi' and self.rectangle is None:raise ValueError('preview roi requires a configured ROI')
    def effective_preview(self):return self.recording_mode if self.preview_mode=='follow' else self.preview_mode
    def summary(self):
        x,y,w,h=self.rectangle or (0,0,self.width,self.height)
        rw,rh=(w,h) if self.recording_mode=='roi' else (self.width,self.height)
        effective=self.effective_preview()
        return dict(recording_mode=self.recording_mode,preview_mode=self.preview_mode,effective_preview_mode=effective,
                    source_width=self.width,source_height=self.height,recorded_width=rw,recorded_height=rh,
                    roi=deepcopy(self.roi),crop_bounds=list(self.rectangle) if self.rectangle else None,
                    preview_width_before_scaling=w if effective=='roi' else self.width,
                    preview_height_before_scaling=h if effective=='roi' else self.height,
                    roi_coordinates='full source pixels; shared inclusive x1/y1 schema; no resize')


class SharedView:
    """Single-parent-writer seqlock: GUI never owns a blocking command lock."""
    def __init__(self,ctx):
        self.version=ctx.RawValue('Q',0);self.values=ctx.RawArray('q',5)
    def update(self,spatial):
        roi=spatial.rectangle or (0,0,spatial.width,spatial.height)
        self.version.value+=1
        self.values[:]=[int(spatial.effective_preview()=='roi'),*roi]
        self.version.value+=1
    def snapshot(self):
        for _ in range(3):
            before=self.version.value
            if before%2:continue
            values=list(self.values)
            if before==self.version.value:return tuple(values[1:]) if values[0] else None
        raise ValueError('preview spatial update in progress')


def preview_pixels(image,rectangle):
    from camera_shared.camera_preview import crop_image
    return crop_image(image,rectangle)


def crop_filter(spatial):
    if spatial is None or spatial['recording_mode']=='fov':return None
    x,y,w,h=spatial['crop_bounds']
    return f'crop={w}:{h}:{x}:{y}:exact=1'


def add_spatial_arguments(parser):
    parser.add_argument('--roi',dest='roi_file',help='shared roi.json file; full-source geometry')
    parser.add_argument('--recording-mode',choices=('fov','roi'),default='fov')
    parser.add_argument('--preview-mode',choices=('follow','fov','roi'),default='follow')
