"""Qualified motion observations, independent of capture policy and programs."""
from .core import MotionConfig, MotionDetector, Observation, load_resources
from .producer import MotionProducer, QualifiedOnset, validate_trigger
