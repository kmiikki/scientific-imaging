"""Pure schedule interpretations; execution engines remain in applications."""
from __future__ import annotations
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from .model import ScheduleConfig

def normal_setting_action(config: ScheduleConfig) -> str:
    """Return the persistent normal-setting action for this schedule."""
    return "interval" if config.kind == "timelapse" else config.value_mode


def event_semantics(row: dict, config: ScheduleConfig) -> dict:
    """Describe execution semantics for tlcam/vrecorder integration.

    This does not execute anything; it gives callers one shared interpretation.
    """
    from .model import normalize_action
    action = normalize_action(row.get("action", ""))

    if action == normal_setting_action(config):
        if config.kind == "timelapse":
            return {
                "type": "persistent_override",
                "reset_timing_origin": True,
                "capture_immediately": True,
                "new_video_segment": False,
            }
        return {
            "type": "persistent_override",
            "reset_timing_origin": True,
            "capture_immediately": False,
            "new_video_segment": True,
        }

    if action == "motion":
        return {
            "type": "temporary_override",
            "hold_from_last_motion": True,
            "return_mode": (row.get("return") or "").strip().lower() or None,
            "new_video_segment_on_rate_change": config.kind == "video",
        }

    if action == "stop":
        return {"type": "stop"}

    if action == "resume":
        return {"type": "resume_previous_normal_setting"}

    return {"type": "unknown"}

