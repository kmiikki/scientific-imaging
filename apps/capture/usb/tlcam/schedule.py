"""CSV bridge to the existing editor format; validate with resolved current."""
from copy import deepcopy
from capture_common.values import ConfigError, number
from capture_common.schedule import model as legacy
from capture_common.schedule.csvio import load_runtime_rows


def load_csv(path):
    rows = load_runtime_rows(path)
    config = legacy.ScheduleConfig(time_mode=legacy.detect_time_mode(rows) or "seconds")
    events = []
    for row in rows:
        errors = [] if row["action"].lower()=="runtime_settle" else legacy.validate_row(row, config)
        if errors:
            raise ConfigError("Schedule: " + "; ".join(errors))
        action = row["action"].lower()
        e = {"time_s": legacy.parse_time(row["time"], config), "action": action}
        if action in ("interval", "motion"):
            e["value"] = float(row["value"])
        elif action=='runtime_settle':
            if row.get('value') not in ('on','off'):raise ConfigError('runtime_settle value must be on or off')
            e['value']=row['value']=='on'
        elif row.get("value"):
            raise ConfigError("stop/resume must not contain a value")
        if action == "motion":
            e.update(end_s=legacy.parse_time(row["end"], config) if row.get("end") else None,
                     hold_s=float(row.get("hold") or 0), **{"return": row.get("return") or None})
        elif any(row.get(k) for k in legacy.MOTION_FIELDS):
            raise ConfigError("Motion fields are only valid for motion rows")
        events.append(e)
    return {"events": events}


def validate(schedule, current, *, motion_enabled=True):
    if schedule is None:
        return []
    if not isinstance(schedule, dict) or set(schedule) != {"events"} or not isinstance(schedule["events"], list):
        raise ConfigError("schedule must be null or an object containing events")
    result = deepcopy(schedule["events"])
    seen = set()
    for e in result:
        if not isinstance(e, dict):
            raise ConfigError("Schedule event must be an object")
        action = e.get("action")
        if action not in ("interval", "motion", "stop", "resume", "runtime_settle"):
            raise ConfigError("Unknown schedule action")
        allowed = {"time_s", "action"}
        if action in ("interval", "motion"):
            allowed.add("value")
            number(e.get("value"), "schedule.value", positive=True)
        if action=='runtime_settle':
            allowed.add('value')
            if type(e.get('value')) is not bool:raise ConfigError('runtime_settle value must be boolean')
        if action == "motion":
            allowed |= {"end_s", "hold_s", "return"}
            e.setdefault("end_s", None)
            e.setdefault("hold_s", 0.0)
            e.setdefault("return", None)
            number(e["hold_s"], "schedule.hold_s")
            if e["return"] not in (None, "previous", "none"):
                raise ConfigError("Invalid motion return")
        if set(e) - allowed:
            raise ConfigError("Unknown fields in schedule event")
        t = number(e.get("time_s"), "schedule.time_s")
        if (t, action) in seen:
            raise ConfigError("Duplicate schedule action at the same time")
        if action in ("stop", "resume") and (t, "resume" if action == "stop" else "stop") in seen:
            raise ConfigError("Simultaneous stop and resume are not allowed")
        seen.add((t, action))
        if action == "motion" and e["end_s"] is not None:
            if number(e["end_s"], "schedule.end_s") <= t:
                raise ConfigError("Motion end must follow start")
    priority = {"interval": 1, "motion": 2, "stop": 3, "resume": 3, "runtime_settle": 3}
    result.sort(key=lambda e: (e["time_s"], priority[e["action"]]))
    last_motion_end = -1
    for e in result:
        if e["action"] == "interval":
            current = e["value"]
        if e["action"] == "motion":
            if e["time_s"] < last_motion_end:
                raise ConfigError("Motion windows overlap")
            last_motion_end = e["end_s"] if e["end_s"] is not None else float("inf")
            # Runtime commands may establish current before this event.
            # The shared scheduler checks return=previous when applying it.
    return result
