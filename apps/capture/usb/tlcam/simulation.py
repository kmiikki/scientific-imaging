"""Virtual-clock demonstration. No real timestamps, image files or device I/O."""
import csv
import sys
from tlcam.scheduler import Scheduler
from capture_common.values import seconds as D, ConfigError


def make_scheduler(settings):
    c, o = settings["capture"], settings["output"]
    machine = Scheduler(c["interval_s"], mode=c["timing_mode"], adaptive_limit=c["adaptive_limit"],
                        first_number=o["first_number"], digits=o["digits"], duration=c["duration_s"],
                        max_frames=c["max_frames"], camera_failure_limit=c["camera_failure_limit"])
    from tlcam.capture_timing import CaptureWindow, estimate_capture_budget
    machine.capture_window=CaptureWindow(estimate_capture_budget(settings["camera"]["settings"]))
    machine.runtime_settle=c.get("runtime_settle",True)
    d = settings["detection"]
    if d["enabled"] and not d["disabled"]:
        m = d["motion_capture"]
        machine.queue(0, "base_motion", interval=m["interval_s"], hold=m["hold_s"], return_mode=m["return"])
    events = (settings["schedule"] or {}).get("events", [])
    machine.add_schedule([e for e in events if not (d["disabled"] and e["action"]=="motion")])
    return machine


def run(settings, *, until=30, cost=.1, scenario=None, out=None, err=None):
    out, err = out or sys.stdout, err or sys.stderr
    machine = make_scheduler(settings)
    limit, cost = D(until, zero=False), D(cost, zero=False)
    allowed = {"interval": {"value"}, "capture": set(), "pause": set(), "resume": set(),
               "settle_start": set(), "settle_end": set(), "quit": set(),
               "detection": {"result", "received_s"}}
    if scenario is not None:
        if not isinstance(scenario, dict) or set(scenario) != {"events"} or not isinstance(scenario["events"], list):
            raise ConfigError("Scenario requires an events array")
        for e in scenario["events"]:
            action = e.get("action")
            if action not in allowed or set(e)-({"time_s", "action"} | allowed[action]):
                raise ConfigError("Unknown scenario action or fields")
            if action == "interval":
                D(e.get("value"), zero=False)
            if action == "detection" and e.get("result") not in ("detected", "no_change", "not_evaluated"):
                raise ConfigError("Invalid detection result")
            machine.queue(e["time_s"], action, **{k:v for k,v in e.items() if k not in ("time_s", "action")})
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["simulated_time_s", "scheduled_s", "cycle", "number", "timing_id", "trigger", "whole_cycle_s"])
    now = D(0)
    iterations = 0
    while now < limit and not machine.stopped:
        iterations += 1
        if iterations > 100000:
            raise ConfigError("Simulation iteration limit reached; shorten --simulate-until")
        attempt = machine.begin(now)
        if attempt:
            machine.finish(now+cost)
            writer.writerow([f"{attempt.start:.6f}", "" if attempt.scheduled is None else f"{attempt.scheduled:.6f}",
                             attempt.cycle, attempt.number, attempt.timing_id, attempt.trigger, str(cost)])
            machine.finalize_wait(machine.time)
        target = machine.next_wakeup()
        if target is None:
            break
        now = max(machine.time, target)
    print(f"Simulation only: images={machine.saved}, failed={machine.failed}, dropped={machine.dropped}, cycle={machine.cycle}, stop={machine.stopped or 'simulation_end'}", file=err)
    for event in machine.events:
        if event["kind"] == "drop":
            print(f"Drop: time={event['time_s']} count={event['count']} reason={event['reason']}", file=err)
    return machine
