#!/usr/bin/env python3
"""Summarize resource samples and optionally plot them against actual elapsed time."""
import argparse
import csv
from pathlib import Path
from statistics import median

METRICS = (
    ('process_cpu_pct_one_core', 'Process CPU (% of one core)'),
    ('system_cpu_pct', 'System CPU (%)'),
    ('rss_kib', 'RSS (KiB)'),
    ('pss_kib', 'PSS (KiB)'),
    ('available_kib', 'Available memory (KiB)'),
    ('temperature_c', 'Temperature (°C)'),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv', type=Path)
    parser.add_argument('--plot', type=Path, help='save a plot using matplotlib')
    args = parser.parse_args()
    with args.csv.open(newline='') as source:
        rows = list(csv.DictReader(source))
    if not rows:
        parser.error('no samples in resource log')
    series = {}
    for key, label in METRICS:
        pairs = [(float(row['elapsed_s']), float(row[key])) for row in rows if row.get(key)]
        if pairs:
            series[label] = pairs
            measurements = [sample for _, sample in pairs]
            print(f'{label}  n={len(pairs)}  min={min(measurements):.2f}  '
                  f'median={median(measurements):.2f}  max={max(measurements):.2f}')
    if args.plot:
        import matplotlib.pyplot as plt

        fig, axes = plt.subplots(len(series), 1, sharex=True, squeeze=False,
                                 figsize=(9, 1.8 * len(series)), layout='constrained')
        for (label, pairs), ax in zip(series.items(), axes[:, 0]):
            ax.plot(*zip(*pairs), linewidth=1)
            for row in rows:
                if row.get('events'):
                    ax.axvline(float(row['elapsed_s']), linewidth=.5, color='0.5')
            ax.set_ylabel(label)
            ax.grid(alpha=.2)
        axes[-1, 0].set_xlabel('Monotonic elapsed time (s)')
        fig.savefig(args.plot, dpi=160)


if __name__ == '__main__':
    main()
