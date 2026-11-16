"""Shared GUI, ROI/FOV toggle and fullscreen lifecycle; no schedule ownership."""
from copy import deepcopy
import sys
import time
from camera_shared.settle import crop

class Preview:
    def __init__(self,enabled,fps,*,title="Camera preview",width=None,view="follow"):
        self.view=view
        self.display_width=width
        self.roi_view=view!="fov"
        self.title=title
        self.report=print
        self.enabled=enabled
        self.fps=fps
        self.last=float('-inf')
        self.window=None
        self.opened_at=None
        self.fullscreen=False
        self.raw=None
        self.frame_settings=None
        self.normal_size=(960,720)
        self.normal_position=None
    def configure_display(self, *, width=None, fps=None, view=None, settings=None):
        from camera_shared import preview_controls as ui
        settings=settings or {}
        cs=settings.get('camera',{}).get('settings',{})
        roi=settings.get('roi')
        available=roi is not None
        new_view=self.view if view is None else ui.view(view,available)
        new_width=self.display_width if width is None else ui.width(width)
        new_fps=self.fps if fps is None else ui.rate(fps)
        r=cs.get('resolution',{})
        if r and new_width is not None:
            for rect in ([roi['roi']['absolute']] if available and new_view!='fov' else [r]):
                w,h=rect['width'],rect['height']
                if cs.get('transforms',{}).get('rotate',0) in (90,270):w,h=h,w
                ui.dimensions(w,h,new_width)
        self.view=new_view;self.roi_view=new_view!='fov'
        self.display_width=new_width;self.fps=new_fps

    def display_status(self, settings):
        available=settings.get('roi') is not None
        return dict(enabled=self.enabled, fps=self.fps, width=self.display_width or 'legacy 960x720 canvas',
                    view=self.view, effective_view='roi' if available and self.roi_view else 'fov',
                    roi_available=available, window='open' if self.window else 'absent')

    def show_raw(self,raw,now,settings,*,pixels=None):
        if not self.enabled or now-self.last<1/self.fps:return
        cs=settings['camera']['settings']
        self.raw=raw
        self.frame_settings=deepcopy((settings['roi'],cs.get('transforms',{}),cs.get('geometry',{})))
        import cv2
        try:self.show(pixels if pixels is not None and self.roi_view else self._view(),now)
        except (cv2.error,ValueError) as exc:
            self.close();self.report(f'Preview view unavailable; capture continues: {exc}')
    def _view(self):
        from camera_shared.camera_preview import transform_image
        roi,transforms,geometry=self.frame_settings
        frame=crop(self.raw,roi) if self.roi_view else self.raw
        return transform_image(frame,transforms,geometry)
    def _display(self,pixels):
        import cv2
        from camera_shared.camera_preview import fit_image
        if self.display_width is None:shown=fit_image(pixels,960,720)
        else:
            from camera_shared.preview_controls import dimensions
            _,height=dimensions(pixels.shape[1],pixels.shape[0],self.display_width)
            shown=fit_image(pixels,self.display_width,height)
        cv2.imshow(self.window,shown)
    def _open_window(self):
        import os
        if sys.platform.startswith('linux'):
            os.environ.setdefault('NO_AT_BRIDGE','1')
        import cv2
        cv2.namedWindow(self.window,cv2.WINDOW_NORMAL)
        cv2.resizeWindow(self.window,*self.normal_size)
    def _toggle_fullscreen(self):
        import cv2
        try:
            if not self.fullscreen:
                try:
                    x,y,w,h=cv2.getWindowImageRect(self.window)
                    if w>0 and h>0:
                        self.normal_size=(w,h);self.normal_position=(x,y)
                except (cv2.error,AttributeError):pass
                cv2.setWindowProperty(self.window,cv2.WND_PROP_FULLSCREEN,cv2.WINDOW_FULLSCREEN)
                self.fullscreen=True
            else:
                # As in campreview-usb: recreate for reliable GTK restoration.
                cv2.destroyWindow(self.window)
                cv2.waitKey(1)
                self._open_window()
                if self.normal_position is not None:
                    try:cv2.moveWindow(self.window,*self.normal_position)
                    except cv2.error:pass
                self.fullscreen=False
            if self.raw is not None:self._display(self._view())
        except cv2.error as exc:
            self.report(f'Preview fullscreen change failed: {exc}')
    def show(self,pixels,now):
        import cv2
        try:
            self._show(pixels,now)
        except (cv2.error,ValueError) as exc:
            self.close()
            self.report(f'Preview unavailable; capture continues: {exc}')
    def _show(self,pixels,now):
        if not self.enabled or now-self.last<1/self.fps: return
        import cv2
        if self.window is None:
            if sys.platform.startswith('linux'):
                import os
                if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
                    self.enabled=False
                    self.report('Preview unavailable: no graphical display. Capture continues.')
                    return
            name=self.title
            self.window=name
            self._open_window()
            self.opened_at=time.perf_counter()
        self._display(pixels)
        self.last=now
        self.poll()
    def poll(self,delay_ms=1):
        if self.window is None: return
        import cv2
        try:
            key=cv2.waitKey(delay_ms)&255
        except cv2.error as exc:
            self.close()
            self.report(f'Preview closed after a GUI error; capture continues: {exc}')
            return
        # Some OpenCV/WM combinations report an invisible window after it was
        # mapped and displayed. That property must not silently end preview.
        if key in (27,ord('q'),ord('Q')):self.close()
        elif key in (ord('f'),ord('F')):self._toggle_fullscreen()
        elif key==32 and self.raw is not None and self.frame_settings[0] is not None:
            roi,transforms,geometry=self.frame_settings
            state={'roi':roi,'camera':{'settings':{'resolution':{'width':self.raw.shape[1],'height':self.raw.shape[0]},'transforms':transforms}}}
            try:
                self.configure_display(view='fov' if self.roi_view else 'roi',settings=state)
                self._display(self._view())
            except ValueError as exc:self.report(str(exc))
            except cv2.error as exc:
                self.close();self.report(f'Preview unavailable; capture continues: {exc}')
    def close(self):
        if self.window:
            import cv2
            try: cv2.destroyWindow(self.window)
            except cv2.error: pass
        self.window=None
        self.enabled=False
        self.opened_at=None
        self.fullscreen=False
        self.raw=None
        self.frame_settings=None
        self.last=float('-inf')

