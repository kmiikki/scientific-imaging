"""Capability-guarded USB exposure quirks, independent of stream/FPS policy.

LifeCam accepts UVC SET_CUR/GET_CUR values which nevertheless break frames on
Linux. Canonical 10000 >> n settings avoid this; they do not measure integration
time. DirectShow is excluded. No vendor/XU controls are used.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import sys

LIFECAM_RAW_STEPS = (1, 2, 4, 9, 19, 39, 78, 156, 312, 625,
                    1250, 2500, 5000, 10000)
LIFECAM_QUIRK = 'LifeCam exponential exposure mapping'
_CONTROL = 'exposure_time_absolute'
_SIGNATURE = {'min': 1, 'max': 10000, 'step': 1}


def snap_lifecam_exposure(requested_ms):
    """Nearest in linear raw/ms space; exact ties select lower, before raw rounding."""
    try:
        raw = Decimal(str(requested_ms)) * 10
    except (InvalidOperation, ValueError) as exc:
        raise ValueError('LifeCam exposure must be a finite number in 0.1..1000 ms') from exc
    if not raw.is_finite() or not 1 <= raw <= 10000:
        raise ValueError('LifeCam exposure must be in 0.1..1000 ms')
    return min(LIFECAM_RAW_STEPS, key=lambda step: (abs(Decimal(step) - raw), step))


@dataclass(frozen=True)
class ExposureMapping:
    active: bool
    signature: dict
    reason: str

    def map_ms(self, requested_ms):
        if not self.active:
            raise ValueError('Cannot apply an inactive exposure mapping')
        return snap_lifecam_exposure(requested_ms)

    def diagnostic(self):
        return {'quirk': LIFECAM_QUIRK, 'active': self.active,
                'control': _CONTROL, 'signature': dict(self.signature),
                'expected_signature': dict(_SIGNATURE), 'reason': self.reason,
                'canonical_raw_steps': list(LIFECAM_RAW_STEPS)}


def select_exposure_mapping(camera, controls, *, platform=None, backend='v4l2'):
    """None for unrelated devices; inactive diagnostic for a changed signature.

    A changed signature may indicate a driver correction: do not silently map.
    An unchanged signature cannot exclude a new driver's internal translation.
    """
    platform = sys.platform if platform is None else platform
    if (not platform.startswith('linux') or backend != 'v4l2'
            or str(camera.get('key', '')).lower() != '045e:0772'):
        return None
    signature = {key: controls.get(_CONTROL, {}).get(key) for key in _SIGNATURE}
    active = signature == _SIGNATURE
    reason = ('Expected Linux/V4L2 control signature matched' if active else
              f'{LIFECAM_QUIRK} disabled: expected {_CONTROL} {_SIGNATURE}; '
              f'observed {signature}. Ordinary V4L2 conversion is used.')
    return ExposureMapping(active, signature, reason)


def exposure_mapping_notices(mapping, requested_ms, applied_raw):
    """Report requested/applied settings without inferring integration time."""
    if mapping is None:
        return []
    if not mapping.active:
        return [mapping.reason]
    if requested_ms is None or applied_raw is None:
        return []
    if Decimal(str(requested_ms)) * 10 == applied_raw:
        return []
    return [f'Requested exposure: {requested_ms:.3f} ms',
            f'Applied exposure setting: {applied_raw / 10:.3f} ms (V4L2 raw {applied_raw})',
            f'Camera quirk: {LIFECAM_QUIRK}']
