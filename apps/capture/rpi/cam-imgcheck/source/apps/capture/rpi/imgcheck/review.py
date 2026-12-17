"""Immutable capture records, native-pixel analysis and exclusive still output."""
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from copy import deepcopy
import hashlib
import math
from numbers import Integral, Real
from . import ISP_NAMES, VERSION
from pathlib import Path
from time import perf_counter_ns

import cv2
import numpy as np
from rpi_still.rpi_still_deps import load, ROOT, INSTALLED_ROOT, encode_image
from camera_shared.camera_common import validate_filename_part
from camera_shared.camera_preview import crop_image, rotate_image
from camera_shared.exposure_stats import ChannelRule, analyze_roi
from camera_shared.dataset_metadata import portable_config_sources, portable_request_metadata, portable_roi
from camera_shared.image_metadata import capture_metadata, public_camera_identity
from capture_common.files import atomic_bytes, json_bytes
from .photometry import compare
from .regions import Region, scaler_crop, stream_rect

focus_path = (ROOT/'roi-sharpness-rpi.py' if INSTALLED_ROOT else
              ROOT/'apps/calibration/focus/roi-sharpness-rpi.py')
focus_tool = load('_imgcheck_sharpness', focus_path)


def set_isp(cap,name,value):
    if name not in ISP_NAMES or name not in cap.controls:
        raise ValueError(f'Camera lacks supported ISP control {name}')
    low,high=cap.controls[name][:2]
    if not all(isinstance(v,Real) for v in (low,high)) or not low<=value<=high:
        raise ValueError(f'{name}={value} outside numeric camera limits {low}..{high}')
    if isinstance(low,Integral) and isinstance(high,Integral):
        if not float(value).is_integer():
            raise ValueError(f'{name} accepts integer values')
        value=int(value)
    cap.picam.set_controls({name:value})
    cap._changed()
    return value


def analyze(image, region, low, high):
    return analyze_patch(crop_image(image, region.xywh), low, high)


def analyze_patch(patch, low, high):
    rule = ChannelRule(low, high, 0, 0, False, False)
    stats = analyze_roi(patch, dict.fromkeys('rgb', rule))
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    # Same 256 bins and RGB order as awb_analysis.grayness_metrics; keep integer counts.
    planes = (patch[:,:,2], patch[:,:,1], patch[:,:,0], gray)
    hist = {key: np.bincount(plane.ravel(), minlength=256).tolist()
            for key, plane in zip(('R','G','B','BW'), planes)}
    summaries = {}
    for label, bins in hist.items():
        counts = np.asarray(bins,dtype=np.int64)
        n = int(counts.sum())
        # Conventional median, averaging both middle observations for even n.
        cumulative = counts.cumsum()
        middle = np.searchsorted(cumulative, [(n+1)//2,n//2+1])
        lo,hi = 100*counts[:low+1].sum()/n, 100*counts[high:].sum()/n
        summaries['GRAY' if label=='BW' else label] = dict(
            mean=float(np.dot(counts,np.arange(256))/n),median=float(middle.mean()),
            low_percent=float(lo),high_percent=float(hi),clipped_percent=float(lo+hi))
    metric = focus_tool.sharpness(gray)
    any_clip = (patch.min(axis=2) <= low) | (patch.max(axis=2) >= high)
    count = int(np.count_nonzero(any_clip))
    return dict(channels={k: asdict(s) for k,s in zip('RGB', stats[:3])},
                histogram=hist, channel_levels=summaries, pixels=gray.size, bw_mean=float(gray.mean()),
                low=low, high=high, low_any=stats[4], high_any=stats[6],
                black=stats[8], white=stats[10], clipped_any=count,
                clipped_percent=100*count/gray.size,
                sharpness=metric if math.isfinite(metric) else None)


@dataclass(frozen=True)
class Shot:
    image: np.ndarray
    region: Region
    saved_area: Region
    received: datetime
    camera_record: dict
    metrics: dict
    timing: dict
    reference_image: np.ndarray | None = None


def sensor_delta_ns(reference_ns, still_ns):
    """Elapsed sensor time between ordered frames, or None if unavailable."""
    for stamp in (reference_ns, still_ns):
        if isinstance(stamp, bool) or not isinstance(stamp, Integral) or stamp <= 0:
            return None
    if still_ns <= reference_ns:
        return None
    return int(still_ns) - int(reference_ns)


class Session:
    def __init__(self, cap, regions, args, *, attribution=('', '')):
        self.cap, self.regions, self.args = cap, regions, args
        self.artist, self.copyright = attribution
        self.last = None
        self.fast_metrics = None
        self.fast_analysis_ns = None
        self.fast_region = None
        self.number = args.number
        self.isp = {}
        self.presentation=dict(start_mode='headless' if args.once else args.start_mode,
            view=args.view,rotate=args.rotate,analysis=args.analysis,hist_mode=args.hist_mode or 'RGB+GRAY',
            hist_visible=not args.hide_histogram and args.hist_mode!='off',
            hist_background=args.hist_background,hist_opacity=args.hist_opacity,
            hist_position=args.hist_position,display_size=[args.display_width,args.display_height],
            ev_step=args.ev_step,isp_selected=args.isp_select)
        self.af_window = {'status': 'unavailable'}
        self.config_paths = []
        self.crop = scaler_crop(cap.metadata)

    def apply_af_region(self):
        cap = self.cap
        if not cap.af_supported or not {'AfMetering', 'AfWindows'} <= cap.controls.keys():
            self.af_window = {'status': 'unsupported'}
            return
        from libcamera import controls
        self.af_window = {'status': 'window update unconfirmed'}
        rect = scaler_crop(cap.metadata)
        if self.regions.active.source == 'fov':
            cap.picam.set_controls({'AfMetering': controls.AfMeteringEnum.Auto})
            self.af_window = {'status': 'default metering requested'}
        elif rect is None:
            raise ValueError('Cannot map AF window without ScalerCrop')
        else:
            x,y,w,h = self.regions.active.xywh
            width,height = self.regions.size
            # Same normalized ROI -> ScalerCrop mapping used by roi-sharpness-rpi.
            values = focus_tool.sensor_window(rect, (x/width,y/height,w/width,h/height))
            if min(values[2:]) < 1:
                raise ValueError('AF window has zero sensor area')
            cap.picam.set_controls({'AfMetering': controls.AfMeteringEnum.Windows,
                                    'AfWindows': [values]})
            self.af_window = {'status': 'requested; readback unavailable', 'requested': values}
        cap._changed()

    def display_metrics(self, full, region):
        patch = crop_image(full, stream_rect(region.xywh, region.size, full.shape))
        metrics = analyze_patch(patch, self.args.low, self.args.high)
        metrics['fov_bw_mean'] = (metrics['bw_mean'] if region.source == 'fov' else
                                  cv2.mean(cv2.cvtColor(full, cv2.COLOR_BGR2GRAY))[0])
        return metrics

    def preview(self, *, companion=None):
        """Return an owned display source without changing the accepted still."""
        return self._acquire(False, companion)

    def fast_preview(self):
        start = perf_counter_ns()
        full, md = self.cap.read_lores()
        received = datetime.now().astimezone()
        acquired = perf_counter_ns()
        if scaler_crop(md) != self.crop:
            raise ValueError('Sensor FOV changed; reopen session to validate ROI')
        full.setflags(write=False)
        region = self.regions.active
        # The image advances on each request. Reuse the latest lores analysis
        # between samples, and refresh immediately when the ROI changes.
        enabled = self.presentation.get('preview_analysis', True)
        refresh = enabled and (self.fast_analysis_ns is None or self.fast_region != region
                               or acquired - self.fast_analysis_ns >= 200_000_000)
        if refresh:
            self.fast_region = region
            self.fast_metrics = self.display_metrics(full, region)
            self.fast_analysis_ns = acquired
        cap = self.cap
        # FAST observes the current request without waiting for a settled
        # sequence or changing the verifier used by main-stream captures.
        observed = md.get('SensorTimestamp')
        exposure = md.get('ExposureTime')
        timing_valid = all(isinstance(v, Real) and math.isfinite(v) and v > 0
                           for v in (observed, exposure))
        pending = cap.flush is not None and (
            not timing_valid or observed - exposure * 1000 < cap.flush or not cap._matches(md))
        record = dict(camera=cap.camera, frame_metadata=md, frame_role='live', pixel_source='lores',
                      exposure=dict(requested_us=cap.manual_us, requested_analogue_gain=cap.expected_gain),
                      af=cap.focus_state.copy(), white_balance=cap.wb_state.copy(),
                      sensor_mode=cap.sensor_mode, af_window=self.af_window.copy(),
                      isp_requested=self.isp.copy(), controls_pending=pending)
        end = perf_counter_ns()
        timing = dict(acquisition_ns=acquired-start, analysis_ns=end-acquired if refresh else 0,
                      capture_analysis_ns=end-start, histogram_updated=refresh)
        return Shot(full, region, region, received, record, self.fast_metrics if enabled else None, timing)

    def save_paused(self, shot, region, roi_view, rotation):
        """Save the frozen stream with its metadata and a fresh analysis of its pixels."""
        area = region if roi_view else Region('fov', (0, 0, *region.size), region.size)
        record = dict(shot.camera_record, frame_role='paused', presentation=dict(self.presentation))
        start = perf_counter_ns()
        metrics = analyze_patch(crop_image(shot.image, stream_rect(region.xywh, region.size, shot.image.shape)),
                                self.args.low, self.args.high)
        metrics['fov_bw_mean'] = (metrics['bw_mean'] if region.source == 'fov' else
                                  cv2.mean(cv2.cvtColor(shot.image, cv2.COLOR_BGR2GRAY))[0])
        frozen = replace(shot, region=region, saved_area=area, camera_record=record, metrics=metrics,
                         timing=dict(shot.timing, paused_analysis_ns=perf_counter_ns()-start))
        return self.save(frozen, rotation)

    def take(self, reference=None):
        if reference is not None and reference.camera_record.get('pixel_source') != 'main':
            raise ValueError('Approve a verified main reference before comparing stills')
        shot = self._acquire(True)
        if reference is not None:
            rect = shot.region.xywh
            result = compare(crop_image(reference.image,rect), crop_image(shot.image,rect),
                             self.args.low,self.args.high)
            gap = sensor_delta_ns(reference.camera_record['frame_metadata'].get('SensorTimestamp'),
                                  shot.camera_record['frame_metadata'].get('SensorTimestamp'))
            result.update(sensor_delta_ns=gap, region_xywh=rect, reference_received=reference.received.isoformat(),
                          reference_metadata=deepcopy(reference.camera_record['frame_metadata']),
                          reference_role=reference.camera_record['frame_role'], reference_stream='main', still_stream='main')
            if shot.saved_area.xywh != rect:
                saved=shot.saved_area.xywh
                result['saved_area_comparison']=compare(crop_image(reference.image,saved),
                    crop_image(shot.image,saved),self.args.low,self.args.high)
                if result['saved_area_comparison']['failed']:
                    result['failed']=result['failed']+['saved area: '+k for k in result['saved_area_comparison']['failed']]
                    result['result']='deviation'
            if self.args.save_reference:
                shot=replace(shot,reference_image=reference.image)
            shot.camera_record['wysiwyg'] = result
            elapsed = 'unavailable' if gap is None else f'{gap / 1e6:.3f} ms'
            print('WYSIWYG', result['result'], ', '.join(result['failed']),
                  'reference to still (sensor):', elapsed, flush=True)
        self.last = shot
        return shot

    def _acquire(self, still, companion=None):
        start = perf_counter_ns()
        region = self.regions.active
        area = self.regions.capture_area(self.args.capture) if still else region
        lookup_ns = perf_counter_ns()-start
        full, record, received = self.cap.capture_still(timed=True,companion=companion)
        if scaler_crop(record['frame_metadata']) != self.crop:
            raise ValueError('Sensor FOV changed; reopen session to validate ROI')
        # StillCapture returns an owned copy before releasing the request.
        full.setflags(write=False)
        roi_start = perf_counter_ns()
        patch = crop_image(full, region.xywh)
        if patch.shape[:2] != (region.xywh[3], region.xywh[2]):
            raise ValueError('ROI dimensions differ from the accepted frame')
        roi_end = perf_counter_ns()
        metrics = self.display_metrics(full, region) if still or self.presentation.get('preview_analysis', True) else None
        end = perf_counter_ns()
        record = deepcopy(record)
        record['tool'] = 'cam-imgcheck.py'
        md = record['frame_metadata']
        for name,manual in [('AeEnable',self.cap.manual_us is not None),
                            ('AwbEnable',self.cap.wb_gains is not None)]:
            if manual and md.get(name):
                raise ValueError(f'{name} readback conflicts with manual controls')
        record['preview_fps_target'] = self.cap.target_fps
        record['mode_frame_duration_limits_us'] = list(self.cap.frame_limits)
        record['frame_role'] = 'still' if still else 'live'
        record['presentation'] = dict(self.presentation)
        record['isp_requested'] = dict(self.isp)
        record['pixel_source'] = 'main'
        record['aperture'] = {'user_f_number': self.args.aperture,
                              'reported_aperture': md.get('Aperture')}
        record['wysiwyg'] = {'result':'no displayed reference'}
        record['af_window'] = deepcopy(self.af_window)
        observed = record['frame_metadata'].get('AfWindows')
        if observed is not None:
            window = record['af_window']
            window['observed'] = str(observed)
            if window.get('requested') and isinstance(observed,(list,tuple)) and len(observed)==1:
                rect = scaler_crop({'ScalerCrop': observed[0]})
                window['status'] = ('matched frame readback' if rect == tuple(window['requested'])
                                    else 'frame readback differs')
        timing = dict(record.pop('timing_ns'), roi_ns=lookup_ns+roi_end-roi_start, analysis_ns=end-roi_end,
                      capture_analysis_ns=end-start, display_ns=None, gui_event_ns=None, cycle_ns=None)
        shot = Shot(full, region, area, datetime.fromisoformat(received), record, metrics, timing)
        return shot

    def save(self, shot=None, rotation=None):
        shot = self.last if shot is None else shot
        if shot is None:
            raise ValueError('Take a test image first')
        args = self.args
        rotation = args.rotate if rotation is None else rotation
        stem = image_stem(args, shot.received, self.number)
        directory = args.output_dir
        directory.mkdir(parents=True, exist_ok=True)
        image = directory / (stem+'.'+args.format)
        sidecar = directory / (stem+'.json')
        ref_file=directory/(stem+'-reference.png') if shot.reference_image is not None else None
        if image.exists() or sidecar.exists() or (ref_file and ref_file.exists()):
            raise FileExistsError(f'Capture name already exists: {stem}')
        start = perf_counter_ns()
        paused = shot.camera_record.get('frame_role') == 'paused'
        saved_rect = (stream_rect(shot.saved_area.xywh, shot.saved_area.size, shot.image.shape)
                      if paused else shot.saved_area.xywh)
        pixels = rotate_image(crop_image(shot.image, saved_rect), rotation)
        capture = shot.camera_record
        camera = public_camera_identity(capture.get('camera'))
        metadata = capture_metadata(
            software=f'cam-imgcheck.py {VERSION}', acquired_at=shot.received,
            camera=camera, actual=capture['frame_metadata'], number=self.number,
            white_balance_mode=capture.get('white_balance', {}).get('mode'))
        payload = encode_image(pixels, args.format, args.quality, self.artist,
                               metadata=metadata, copyright=self.copyright)
        encoded = perf_counter_ns()
        atomic_bytes(image, payload)
        written = perf_counter_ns()
        published_ref=False
        try:
            ref_digest=None
            if ref_file:
                reference = capture['wysiwyg']
                ref_metadata = capture_metadata(
                    software=f'cam-imgcheck.py {VERSION}', acquired_at=reference['reference_received'],
                    camera=camera, actual=reference['reference_metadata'], number=self.number)
                ref_bytes = encode_image(rotate_image(shot.reference_image, rotation), 'png',
                                         args.quality, self.artist, metadata=ref_metadata,
                                         copyright=self.copyright)
                atomic_bytes(ref_file,ref_bytes)
                published_ref=True
                ref_digest=hashlib.sha256(ref_bytes).hexdigest()
            timing = dict(shot.timing, encode_ns=encoded-start, image_write_ns=written-encoded)
            roi = shot.region.record()
            if roi['path']:
                provenance = portable_config_sources(
                    [{'path': roi['path'], 'role':'roi', 'sha256': roi['sha256']}], root=directory)[0]
                roi['path'] = provenance.get('path')
            roi['original'] = portable_roi(roi['original'])
            portable_capture = dict(capture, camera=camera,
                                    frame_metadata=portable_request_metadata(capture['frame_metadata']),
                                    config_sources=portable_config_sources(self.config_paths, root=directory))
            wysiwyg = capture.get('wysiwyg', {})
            if 'reference_metadata' in wysiwyg:
                portable_capture['wysiwyg'] = dict(
                    wysiwyg, reference_metadata=portable_request_metadata(wysiwyg['reference_metadata']))
            metadata = dict(program='cam-imgcheck.py', version=VERSION, image=image.name,
                            reference_png=ref_file.name if ref_file else None, reference_sha256=ref_digest,
                            image_format=args.format, jpeg_quality=args.quality if args.format=='jpg' else None,
                            image_sha256=hashlib.sha256(payload).hexdigest(),
                            capture_requested=args.capture, capture_area='fov' if shot.saved_area.source=='fov' else 'roi',
                            roi=roi, saved_xywh=saved_rect,
                            rotation_cw_degrees=rotation,
                            saved_xywh_space=('preview lores' if paused and shot.camera_record['pixel_source'] == 'lores'
                                              else 'native main'),
                            reference_rotation_cw_degrees=rotation if ref_file else None,
                            source_size=[shot.image.shape[1], shot.image.shape[0]],
                            saved_size=[pixels.shape[1],pixels.shape[0]],
                            host_received_at=shot.received.isoformat(timespec='microseconds'),
                            filename_time_basis='host wall clock at accepted Picamera2 request delivery',
                            sensor_timestamp_ns=shot.camera_record['frame_metadata'].get('SensorTimestamp'),
                            verified_exposure_start_wall_time=None,
                            saved_at=datetime.now().astimezone().isoformat(timespec='microseconds'),
                            camera=portable_capture, path_style='dataset-relative', analysis=shot.metrics, timing_ns=timing)
            if paused:
                metadata['saved_native_xywh'] = shot.saved_area.xywh
            atomic_bytes(sidecar, json_bytes(metadata))
        except BaseException:
            if published_ref:
                ref_file.unlink()
            image.unlink()
            raise
        if self.number is not None:
            self.number += 1
        return image, dict(timing, save_total_ns=perf_counter_ns()-start)


def image_stem(args, timestamp, number):
    prefix = validate_filename_part(args.prefix, 'prefix')
    if not prefix:
        raise ValueError('Prefix must be nonempty')
    fields = [prefix]
    if not args.no_datetime:
        fields.append(timestamp.strftime('%Y%m%d-%H%M%S' if number is not None else '%Y%m%d-%H%M%S-%f'))
    if number is not None:
        fields.append(f'{number:0{args.digits}d}')
    return '-'.join(fields)
