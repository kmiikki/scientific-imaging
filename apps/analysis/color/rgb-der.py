#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Copyright (c) 2025 Kim Miikki
# SPDX-License-Identifier: MIT
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("rgb-der.py 1.0.0")
        raise SystemExit(0)

import pandas as pd
import numpy as np
import argparse
import matplotlib.pyplot as plt
import os

def parse_args():
    parser = argparse.ArgumentParser(description="Process RGB CSV file and calculate derivatives.")
    parser.add_argument('-f', '--filename', type=str, default='rgb.csv', help='Input CSV filename')
    parser.add_argument('-s', '--start', type=float, help='Start time')
    parser.add_argument('-i', '--interval', type=float, help='Interval between rows')
    parser.add_argument('-u', '--unit', type=str, choices=['ms', 's', 'min', 'hour', 'd'], help='Time units')
    return parser.parse_args()

def convert_time_unit(time, from_unit, to_unit):
    convert = {
        's': {'ms': 1000, 'min': 1/60, 'hour': 1/3600, 'd': 1/86400},
        'ms': {'s': 1/1000, 'min': 1/60000, 'hour': 1/3600000, 'd': 1/86400000},
        'min': {'s': 60, 'ms': 60000, 'hour': 1/60, 'd': 1/1440},
        'hour': {'s': 3600, 'ms': 3600000, 'min': 60, 'd': 1/24},
        'd': {'s': 86400, 'ms': 86400000, 'min': 1440, 'hour': 24}
    }
    if from_unit == to_unit:
        return time
    return time * convert[from_unit][to_unit]

def read_csv(filename):
    return pd.read_csv(filename)

def process_data(df, start, interval, unit):
    time_label = df.columns[1]
    time_unit = time_label.split('[')[-1][:-1]  # Extracts the unit within the brackets
    if unit:
        unit_multiplier = convert_time_unit(1, time_unit, unit)
        df[time_label] = df[time_label] * unit_multiplier
        time_unit = unit
    
    times = df.iloc[:, 1].values
    if start is not None:
        starting_time = start
    else:
        starting_time = times[0]
    
    if interval is not None:
        intervals = np.arange(len(df)) * interval
    else:
        intervals = times - times[0]
    
    times = starting_time + intervals
    
    df['Time'] = times
    return df, time_unit

def calculate_derivatives(df, interval):
    derivatives = {}
    columns = ['bw', 'red', 'green', 'blue']
    if interval is not None:
        for col in columns:
            derivatives[col] = np.diff(df[col]) / interval
    else:
        intervals = np.diff(df['Time'])
        for col in columns:
            derivatives[col] = np.diff(df[col]) / intervals
    return derivatives

def save_results(df, derivatives, time_unit):
    output_df = pd.DataFrame({
        f"Time ({time_unit})": df['Time'][:-1],
        "BW_der": derivatives['bw'],
        "R_der": derivatives['red'],
        "G_der": derivatives['green'],
        "B_der": derivatives['blue']
    })
    output_df.to_csv("rgb-der/rgb-der.csv", index=False)

def plot_graphs(df, derivatives, time_unit):   
    plt.figure()
    plt.plot(df['Time'][:-1], derivatives['red'], color='r', label='R_der')
    plt.plot(df['Time'][:-1], derivatives['green'], color='g', label='G_der')
    plt.plot(df['Time'][:-1], derivatives['blue'], color='b', label='B_der')
    plt.xlabel(f'Time  ({time_unit})')
    plt.ylabel('Derivative')
    plt.title('RGB Derivatives')
    plt.grid(True)
    plt.legend()
    plt.savefig("rgb-der/rgb-der.png", dpi=300)
    plt.close()
    
    plt.figure()
    plt.plot(df['Time'][:-1], derivatives['bw'], color='k', label='BW_der')
    plt.xlabel(f'Time ({time_unit})')
    plt.ylabel('Derivative')
    plt.title('BW Derivative')
    plt.grid(True)
    plt.legend()
    plt.savefig("rgb-der/bw-der.png", dpi=300)
    plt.close()

def main():
    args = parse_args()
    
    df = read_csv(args.filename)
    
    if 'time' in df.columns[1]:
        df, time_unit = process_data(df, args.start, args.interval, args.unit)
    else:
        raise ValueError("Time data not found in the second column of the CSV file.")
    
    times = df['Time'].to_numpy(dtype=float)
    if len(times) < 2 or not np.isfinite(times).all() or (np.diff(times) <= 0).any():
        raise SystemExit('At least two strictly increasing, finite times are required')
    derivatives = calculate_derivatives(df, args.interval)

    if not os.path.exists("rgb-der"):
        os.makedirs("rgb-der")
        
    save_results(df, derivatives, time_unit)
    plot_graphs(df, derivatives, time_unit)

if __name__ == "__main__":
    main()
