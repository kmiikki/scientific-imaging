# Camera resource monitoring and lifecycle tests

`scripts/reslog.py` is a standalone Linux Python 3 logger. It uses procfs and
sysfs, and runs as the same user as the camera. It does not need the imaging
environment. The optional firmware status query uses `vcgencmd` on a Pi.
Start the camera as usual and pass the imaging process PID to the logger.
For example, use a fresh, writable test directory and run:

```sh
touch markers.txt
python3 /path/to/scientific-imaging/scripts/reslog.py 12345 preview.csv \
  --interval 5 --pss --device mmcblk0 --pi-throttling --events markers.txt
```

Append an event from a separate terminal when you change the test condition:

```sh
printf '%s\n' PREVIEW_PAUSED >> markers.txt
```

Available markers are `PREVIEW_LIVE`, `PREVIEW_PAUSED`, `PREVIEW_OFF`,
`PREVIEW_FPS_CHANGED`, `MEASUREMENT_STARTED` and `MEASUREMENT_STOPPED`.
The logger consumes lines appended after monitoring starts and writes detected
markers to the next sample. Several markers in one sample are separated by
`|`. Record independently timed events if sub-interval precision is necessary.
Ctrl+C, SIGTERM and target exit close the log after the last complete sample.
The logger creates a new file and checks the process start identity to detect
PID reuse.

## CSV fields and units

| Fields | Meaning |
|---|---|
| `timestamp`, `elapsed_s` | Actual local wall time with UTC offset, and actual monotonic seconds since logger start. |
| `boot_id`, `pid`, `start_ticks` | Linux boot ID, process ID and kernel clock ticks since boot at process start. Keep the diagnostic log local if these identifiers are private. |
| `process_cpu_pct_one_core` | Change in summed process CPU time per wall second. One fully occupied core is 100%. Multithreaded workloads can exceed 100%. |
| `system_cpu_pct` | Busy share of aggregate CPU ticks across cores. I/O wait is treated as idle. |
| `rss_kib`, `pss_kib`, `available_kib`, `swap_used_kib` | Process RSS, optional proportional set size and host memory values in KiB. Evaluate process trends alongside available memory. |
| `threads`, `fds` | Process thread and open descriptor counts. |
| `process_*_bytes_total` | Cumulative process storage I/O bytes from procfs. |
| `disk_*_bytes_total`, `disk_busy_ms_total` | Cumulative block-device bytes and busy milliseconds, if the named device is present. Use one device, for example `mmcblk0`, to avoid counting its partitions twice. |
| `load_1m`, `load_5m`, `load_15m` | Kernel load averages in the corresponding time windows. |
| `cpu_frequency_mean_khz` | Mean of CPU frequency controls that are readable at the sample. |
| `temperature_c`, `temperature_zone` | CPU/SoC sensor in degrees Celsius and the selected sensor type, when known. |
| `pi_throttled_hex` | Firmware bitmask with current and historical flags, when explicitly enabled and readable. |
| `*_pressure_*_avg10_pct` | Kernel pressure stall percentages over the ten-second window. |

Empty cells indicate unavailable values, including CPU deltas for the first
sample. Obtain I/O rates by dividing counter differences by actual elapsed
differences. Regular intervals are scheduling targets. A slow sample does
not trigger a burst of catch-up samples. Compare monitoring overhead and
disk use with and without optional PSS or firmware queries before a long run.
Use a slower sampling interval when high temporal resolution is unnecessary.
An increase in filesystem cache alone does not establish a process memory leak.

## Offline analysis and integrity

```sh
python3 scripts/tools/analyze-reslog.py preview.csv
python3 scripts/tools/analyze-reslog.py preview.csv --plot preview.png
python3 scripts/tools/verify-timelapse.py /path/to/measurement --expect-count 9999
```

Plotting needs Matplotlib and can run on a separate host. The measurement verifier
checks the captured files, full image decoding, checksums and record correspondence
without changing the original directory. Avoid exporting the local resource
diagnostics with a dataset if its boot or process identifiers are private.

## Physical camera lifecycle

Run on a supported Pi camera with no other camera client. Start with a
five-cycle smoke test of each path, using a fresh log filename each time.
Omit `--fps` to use the configured default if testing a new sensor mode.

```sh
/opt/rpi/bin/python3 -B tests/rpi_camera/run_lifecycle.py smoke-raw.csv \
  --cycles 5 --source-frames 45 --fps 15
/opt/rpi/bin/python3 -B tests/rpi_camera/run_lifecycle.py smoke-still.csv \
  --backend still --cycles 5 --fps 10
```

Repeat with `--cycles 1000` for the extended test, then launch a normal still
or timelapse. Require a validated frame and clean release on every cycle.
Compare RSS, descriptor and thread counts after the import/warm-up phase.
Check repeatability and sustained growth with repeated runs at the same mode,
cooling and idle load before attributing a leak. The optional source diagnostic
uses consecutive SensorTimestamp differences and reported FrameDuration.
Use `--check-gc` to append a clearly labeled observation after cyclic garbage
collection. The per-cycle observations retain the natural process behaviour.
The normal timelapse renderer has its own FPS limit and the capture scheduler
has its own absolute interval. [Timing architecture](../architecture/RPI_TIMELAPSE.md)
