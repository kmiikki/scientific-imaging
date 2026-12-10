"""Lossless trial images from an already measured frame; no camera acquisition."""
from pathlib import Path
import numpy as np
from awb_roi_shared import Roi
from awb_runtime import gains_match
from awb_preview import neutral_reference_view


def save_trial_images(stem, trial, frame, roi, sample, *, phase, requested=None, cv=None,
                      metadata=None, attribution=('', '')):
    """Save the predetermined last verification/auto sample, never a lucky frame.

    Returns relative output names and frame-specific metadata. Image failures are
    explicit and must not discard completed numerical calibration results.
    """
    if cv is None:
        import cv2 as cv
    if requested is not None and not gains_match(
            (sample['applied_rgain'], sample['applied_bgain']), requested):
        raise ValueError('Snapshot ColourGains do not match the selected command')
    if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3:
        raise ValueError('Snapshot requires original uint8 BGR pixels')
    height, width = frame.shape[:2]
    x0,y0,x1,y1 = roi.rect(width,height)
    patch = np.ascontiguousarray(frame[y0:y1,x0:x1]).copy()
    ph,pw = patch.shape[:2]
    if not pw or not ph:
        raise ValueError('Empty snapshot ROI')
    # Exact 1:1 pane sizes, independent of preview/window/screen dimensions.
    reference, geometry = neutral_reference_view(patch, Roi(0,0,1,1), pw*2, ph+64, cv)
    stem = Path(stem)
    stem.parent.mkdir(parents=True, exist_ok=True)
    result = dict(phase=phase, selection='last accepted sample; no minimum-D frame selection',
                  sample=sample['sample'], sensor_timestamp_ns=sample.get('sensor_timestamp_ns'),
                  requested_colour_gains=list(requested) if requested is not None else None,
                  applied_colour_gains=[sample['applied_rgain'], sample['applied_bgain']],
                  exposure_us=sample.get('exposure_us'), analogue_gain=sample.get('analogue_gain'),
                  rgb_mean=[sample['r_mean'],sample['g_mean'],sample['b_mean']],
                  distance=sample['distance'],
                  source_size=[width,height], roi_xywh=[x0,y0,pw,ph],
                  reference_geometry=geometry, files={}, errors={})
    for kind, pixels in (('roi',patch), ('roi-reference',reference)):
        path = stem.with_name(f'{stem.name}-trial-{trial:04d}-{kind}.png')
        created = False
        try:
            if metadata is None:
                ok, encoded = cv.imencode('.png', pixels)
                if not ok:
                    raise OSError('PNG encoding failed')
                payload = encoded.tobytes()
            else:
                from camera_shared.camera_session import encode_image
                artist, copyright_notice = attribution
                payload = encode_image(pixels, 'png', 90, artist, metadata=metadata,
                                       copyright=copyright_notice)
            # Never overwrite an existing measurement image.
            with path.open('xb') as output:
                created = True
                output.write(payload)
            result['files'][kind] = path.name
        except KeyboardInterrupt:
            if created:
                path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            if created:
                path.unlink(missing_ok=True)
            result['errors'][kind] = str(exc)
    return result
