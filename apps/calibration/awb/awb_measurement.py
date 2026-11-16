"""Comparable Picamera2 configurations and same-request multi-frame measurements."""
import numpy as np
from awb_runtime import gain_pair, gains_match, GainTimeout


def make_configuration(camera, args, libcamera):
    kind = args.capture_mode
    controls = {"FrameDurationLimits": (100, 1000000000),
                "NoiseReductionMode": getattr(libcamera.controls.draft.NoiseReductionModeEnum,
                                             {'off':'Off','fast':'Fast','hq':'HighQuality'}[args.noise_reduction])}
    if args.fps is not None:
        period = round(1000000 / args.fps)
        controls['FrameDurationLimits'] = (period, period)
    kw = dict(main={'size':(args.width,args.height),'format':'RGB888'},
              raw=None, buffer_count=4, queue=False,
              colour_space=libcamera.ColorSpace.Sycc(), controls=controls)
    if args.sensor_size:
        kw['sensor'] = {'output_size':args.sensor_size,'bit_depth':args.sensor_bit_depth}
    return getattr(camera, 'create_'+kind+'_configuration')(**kw)


def config_record(config):
    """Keep a readable actual configuration, including libcamera enum objects."""
    if isinstance(config, dict):
        return {str(k):config_record(v) for k,v in config.items()}
    if isinstance(config, (tuple,list)):
        return [config_record(v) for v in config]
    if isinstance(config, (str,int,float,bool)) or config is None:
        return config
    return str(config)


def collect_samples(first, capture, metric, *, count, requested=None, tolerance=1e-4,
                    on_frame=None, extra_metric=None):
    """No averaging of unconfirmed frames; all statistics refer to the same ROI."""
    if not isinstance(count, int) or count < 1:
        raise ValueError('Sample count must be a positive integer')
    rows=[]
    last_stamp=None
    frame, meta=first
    for i in range(count):
        if i:
            frame,meta=capture()
        actual=gain_pair(meta.get('ColourGains'))
        if actual is None or (requested is not None and not gains_match(actual, requested, tolerance)):
            raise GainTimeout('ColourGains changed or disappeared during measurement')
        stamp=meta.get('SensorTimestamp')
        if stamp is not None and last_stamp is not None and stamp<=last_stamp:
            raise RuntimeError('Non-increasing SensorTimestamp during measurement')
        last_stamp=stamp
        d,rgb,sat=metric(frame)
        rows.append(dict(sample=i+1,distance=float(d),r_mean=rgb[0],g_mean=rgb[1],b_mean=rgb[2],
            saturation_fraction=sat,applied_rgain=actual[0],applied_bgain=actual[1],
            sensor_timestamp_ns=stamp,exposure_us=meta.get('ExposureTime'),
            analogue_gain=meta.get('AnalogueGain'),digital_gain=meta.get('DigitalGain'),
            frame_duration_us=meta.get('FrameDuration'),scaler_crop=config_record(meta.get('ScalerCrop')),
            colour_temperature=meta.get('ColourTemperature'),ccm=config_record(meta.get('ColourCorrectionMatrix'))))
        if extra_metric is not None:
            rows[-1]['grayness'] = extra_metric(frame)
        if on_frame:
            on_frame(frame)
    values=[r['distance'] for r in rows]
    stamps=[r['sensor_timestamp_ns'] for r in rows]
    fps=None
    if len(stamps)>1 and all(isinstance(t,int) for t in stamps) and stamps[-1]>stamps[0]:
        fps=(len(stamps)-1)*1e9/(stamps[-1]-stamps[0])
    return dict(distance=float(np.mean(values)),distance_std=float(np.std(values,ddof=1)) if count>1 else None,
                rgb=tuple(float(np.mean([r[k] for r in rows])) for k in ('r_mean','g_mean','b_mean')),
                saturation_fraction=max(r['saturation_fraction'] for r in rows),
                sample_count=count,sample_fps=fps,rows=rows),frame,meta
