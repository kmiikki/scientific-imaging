"""LE-owned resource snapshot; shared schema/discovery/exact crop stay authoritative."""
from copy import deepcopy
import hashlib
import json

from camera_shared.config_discovery import select_roi, read_json
from .spatial import Spatial, crop_filter


class RecordingSpatial:
    def __init__(self, width, height, *, roi_file=None, cwd=None, recording_mode='fov'):
        self.width, self.height = width, height
        self.selection = select_roi(width, height, start=cwd, explicit=roi_file, video=True)
        self.original = None
        if self.selection.data is not None:
            # Retain the original document as well as explicit relative resolution.
            # Reject a concurrently replaced resource rather than mix provenance.
            path = self.selection.provenance['path']
            self.original = read_json(path)
            # read_json enforces the same bounded strict resource parser.
            from pathlib import Path
            raw = Path(path).read_bytes()
            if hashlib.sha256(raw).hexdigest() != self.selection.provenance['sha256'] or json.loads(raw) != self.original:
                raise ValueError('ROI resource changed while loading; retry when idle')
        self.spatial = Spatial(width, height, self.selection.data, preview_mode='fov')
        self.set_mode(recording_mode)

    def set_mode(self, mode):
        if mode == 'roi' and self.selection.data is None:
            raise ValueError('ROI unavailable: ' + (self.selection.reason or self.selection.status))
        self.spatial.validate_recording(mode)
        self.spatial.recording_mode = mode

    def summary(self):
        s = self.spatial.summary()
        return deepcopy({k: s[k] for k in ('recording_mode', 'source_width', 'source_height',
                                          'recorded_width', 'recorded_height', 'roi', 'crop_bounds', 'roi_coordinates')} | {
            'roi_resource': {**self.selection.summary(), 'original_roi': self.original,
                             'resolved_roi': self.selection.data},
            'validation': 'VALIDATED_EXACT_CROP' if s['recording_mode'] == 'roi' else 'VALIDATED_FULL_FOV',
            'crop_filter': crop_filter(s),
        })
