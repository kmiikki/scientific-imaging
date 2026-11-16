"""The USB tlcam detector and scheduler bridge for Picamera2 requests."""
from copy import deepcopy
from numbers import Integral

from camera_shared.camera_preview import crop_image
from camera_shared.detection import Detector


class MotionObserver:
    def __init__(self, settings):
        self.detector = Detector(settings)
        self.reference_metadata = None

    def reset(self):
        self.detector.reset()
        self.reference_metadata = None

    def observe(self, frame, metadata, bounds, received_s, machine, *, image_saved):
        """Analyze raw ROI pixels and queue USB-compatible detection events."""
        timestamp = metadata.get('SensorTimestamp')
        if isinstance(timestamp, bool) or not isinstance(timestamp, Integral) or timestamp <= 0:
            raise ValueError('motion detection requires a fresh SensorTimestamp')
        before = deepcopy(self.reference_metadata)
        observation = self.detector.analyze(crop_image(frame, bounds), timestamp, received_s)
        if self.detector.reference_time == received_s:
            self.reference_metadata = deepcopy(metadata)
        if observation['result'] == 'not_evaluated':
            return None
        observation['before_metadata'] = before
        observation['after_metadata'] = deepcopy(metadata)
        fresh = not machine.burst or machine.active_rule['id'] != machine.motion['id']
        machine.queue(max(machine.time, received_s), 'detection',
                      result=observation['result'], received_s=received_s,
                      rule_id=machine.motion['id'], image_saved=image_saved,
                      source='detector')
        return (observation, machine.motion['id']) if fresh and observation['result'] == 'detected' else None
