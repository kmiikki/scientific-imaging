#!/usr/bin/env python3
"""Sample a Linux process and its host without changing either."""
import argparse
import csv
from datetime import datetime
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import threading
import time


PROC = Path('/proc')
SYS = Path('/sys')
CLOCK_TICKS = os.sysconf('SC_CLK_TCK')
EVENTS = {'PREVIEW_LIVE', 'PREVIEW_PAUSED', 'PREVIEW_OFF', 'PREVIEW_FPS_CHANGED',
          'MEASUREMENT_STARTED', 'MEASUREMENT_STOPPED'}
COLUMNS = (
    'timestamp', 'elapsed_s', 'boot_id', 'pid', 'start_ticks', 'process_cpu_pct_one_core',
    'rss_kib', 'pss_kib', 'threads', 'fds', 'process_read_bytes_total', 'process_write_bytes_total',
    'available_kib', 'swap_used_kib', 'system_cpu_pct', 'load_1m', 'load_5m', 'load_15m',
    'cpu_frequency_mean_khz', 'temperature_c', 'temperature_zone', 'pi_throttled_hex',
    'disk_device', 'disk_read_bytes_total', 'disk_write_bytes_total', 'disk_busy_ms_total',
    'cpu_pressure_some_avg10_pct', 'memory_pressure_some_avg10_pct',
    'memory_pressure_full_avg10_pct', 'io_pressure_some_avg10_pct', 'io_pressure_full_avg10_pct',
    'events',
)


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return ''


def values(path):
    result = {}
    for line in read(path).splitlines():
        key, sep, value = line.partition(':')
        if sep:
            result[key] = value.strip()
    return result


def numeric(fields, key):
    value = fields.get(key, '').split()
    try:
        return int(value[0]) if value else None
    except ValueError:
        return None


def proc_stat(root):
    # comm is parenthesized and can contain whitespace and right parentheses.
    stat = read(root / 'stat').rpartition(') ')[2].split()
    if len(stat) < 20 or stat[0] in ('Z', 'X'):
        return None
    return int(stat[19]), int(stat[11]) + int(stat[12]), int(stat[17])


def system_ticks():
    cols = read(PROC / 'stat').splitlines()
    if cols and cols[0].startswith('cpu '):
        ticks = [int(value) for value in cols[0].split()[1:9]]
        return sum(ticks), sum(ticks) - ticks[3] - ticks[4]
    return None


def pressure(resource):
    return {line.split()[0]: float(line.split()[1].partition('=')[2])
            for line in read(PROC / 'pressure' / resource).splitlines()
            if len(line.split()) >= 2 and line.split()[1].startswith('avg10=')}


def disk_counters(device):
    if device:
        for line in read(PROC / 'diskstats').splitlines():
            cols = line.split()
            if len(cols) >= 13 and cols[2] == device:
                return int(cols[5]) * 512, int(cols[9]) * 512, int(cols[12])
    return None, None, None


def temperature_sensor():
    for zone in sorted((SYS / 'class/thermal').glob('thermal_zone*')):
        kind = read(zone / 'type')
        if kind in ('cpu-thermal', 'cpu_thermal', 'x86_pkg_temp', 'soc_thermal'):
            return zone / 'temp', kind
    return None, None


def cpu_frequencies():
    frequencies = []
    for path in (SYS / 'devices/system/cpu').glob('cpu[0-9]*/cpufreq/scaling_cur_freq'):
        frequency = read(path)
        if frequency.isdecimal():
            frequencies.append(int(frequency))
    return round(sum(frequencies) / len(frequencies)) if frequencies else None


def throttle_flags(command):
    if command:
        try:
            result = subprocess.run([command, 'get_throttled'], capture_output=True,
                                    text=True, timeout=1, check=True)
            flags = result.stdout.strip().removeprefix('throttled=')
            if flags.startswith('0x'):
                return hex(int(flags, 16))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return None


def pending_events(feed):
    if feed is None:
        return None
    events = []
    while True:
        position = feed.tell()
        line = feed.readline()
        if not line.endswith('\n'):
            feed.seek(position)
            break
        if line.strip() in EVENTS:
            events.append(line.strip())
    return '|'.join(events)


def sample(args, process, stat, previous, now, prior_time, host, prior_host, thermal, command):
    status = values(process / 'status')
    pss = values(process / 'smaps_rollup') if args.pss else {}
    io = values(process / 'io')
    try:
        fds = len(os.listdir(process / 'fd'))
    except OSError:
        fds = None
    memory = values(PROC / 'meminfo')
    swap_total = numeric(memory, 'SwapTotal')
    swap_free = numeric(memory, 'SwapFree')
    load = read(PROC / 'loadavg').split()
    cpu_pct = None
    if host and prior_host and host[0] > prior_host[0] and host[1] >= prior_host[1]:
        cpu_pct = round(100 * (host[1] - prior_host[1]) / (host[0] - prior_host[0]), 3)
    cpu = pressure('cpu')
    mem = pressure('memory')
    iop = pressure('io')
    disk_read, disk_write, busy = disk_counters(args.device)
    temp_text = read(thermal[0]) if thermal[0] else ''
    return {
        'process_cpu_pct_one_core': (round(100 * (stat[1] - previous[1]) /
                                          (CLOCK_TICKS * (now - prior_time)), 3)
                                     if previous and now > prior_time else None),
        'rss_kib': numeric(status, 'VmRSS'), 'pss_kib': numeric(pss, 'Pss'),
        'threads': stat[2], 'fds': fds, 'process_read_bytes_total': numeric(io, 'read_bytes'),
        'process_write_bytes_total': numeric(io, 'write_bytes'),
        'available_kib': numeric(memory, 'MemAvailable'),
        'swap_used_kib': swap_total - swap_free if swap_total is not None and swap_free is not None else None,
        'system_cpu_pct': cpu_pct,
        **dict(zip(('load_1m', 'load_5m', 'load_15m'), load[:3])),
        'cpu_frequency_mean_khz': cpu_frequencies(),
        'temperature_c': int(temp_text) / 1000 if temp_text.lstrip('-').isdecimal() else None,
        'temperature_zone': thermal[1], 'pi_throttled_hex': throttle_flags(command),
        'disk_device': args.device, 'disk_read_bytes_total': disk_read,
        'disk_write_bytes_total': disk_write, 'disk_busy_ms_total': busy,
        'cpu_pressure_some_avg10_pct': cpu.get('some'),
        'memory_pressure_some_avg10_pct': mem.get('some'),
        'memory_pressure_full_avg10_pct': mem.get('full'),
        'io_pressure_some_avg10_pct': iop.get('some'),
        'io_pressure_full_avg10_pct': iop.get('full'),
    }


def monitor(args, output, markers, stop, process, start_ticks):
    writer = csv.DictWriter(output, fieldnames=COLUMNS)
    writer.writeheader()
    boot_id = read(PROC / 'sys/kernel/random/boot_id')
    thermal = temperature_sensor()
    command = shutil.which('vcgencmd') if args.pi_throttling else None
    origin = time.monotonic()
    previous = prior_host = prior_time = None
    deadline = origin
    while not stop.is_set():
        now = time.monotonic()
        if args.duration is not None and now - origin >= args.duration:
            return
        wall = datetime.now().astimezone().isoformat(timespec='milliseconds')
        stat = proc_stat(process)
        if stat is None or stat[0] != start_ticks:
            return
        host = system_ticks()
        row = sample(args, process, stat, previous, now, prior_time, host, prior_host, thermal, command)
        checked = proc_stat(process)
        if checked is None or checked[0] != start_ticks:
            return
        writer.writerow(dict(row, timestamp=wall, elapsed_s=f'{now - origin:.6f}', boot_id=boot_id,
                             pid=args.pid, start_ticks=start_ticks, events=pending_events(markers)))
        output.flush()
        previous, prior_time, prior_host = stat, now, host
        deadline += args.interval
        done_at = time.monotonic()
        if done_at > deadline:
            deadline += (math.floor((done_at - deadline) / args.interval) + 1) * args.interval
        if args.duration is not None:
            deadline = min(deadline, origin + args.duration)
        stop.wait(max(0, deadline - done_at))


def positive(text):
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError('expected a finite positive number')
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pid', type=int, help='existing process ID')
    parser.add_argument('output', type=Path, help='new CSV file')
    parser.add_argument('--interval', type=positive, default=5, help='seconds between samples (default 5)')
    parser.add_argument('--duration', type=positive, help='optional maximum seconds to monitor')
    parser.add_argument('--pss', action='store_true', help='include proportional memory from smaps_rollup')
    parser.add_argument('--device', help='optional block device from /proc/diskstats (such as mmcblk0)')
    parser.add_argument('--pi-throttling', action='store_true', help='read Raspberry Pi vcgencmd flags')
    parser.add_argument('--events', type=Path, help='read markers appended to this existing newline-delimited file')
    args = parser.parse_args()
    if args.events is not None and not args.events.is_file():
        parser.error('--events must point to an existing regular file')
    process = PROC / str(args.pid)
    initial = proc_stat(process)
    if initial is None:
        parser.error('target process is unavailable')
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        if args.events:
            with args.events.open(encoding='ascii', errors='replace') as markers, args.output.open('x', newline='') as output:
                markers.seek(0, os.SEEK_END)
                monitor(args, output, markers, stop, process, initial[0])
        else:
            with args.output.open('x', newline='') as output:
                monitor(args, output, None, stop, process, initial[0])
    except OSError as exc:
        parser.exit(1, f'reslog: {exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
