#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2020 Kim Miikki (upstream rpi-camera license).
# -*- coding: utf-8 -*-
"""
Created on Wed Jun  7 08:33:30 2023

@author: Kim Miikki
@co-pilot: ChatGPT
"""
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("awbgains-hypom.py 1.1.0")
        raise SystemExit(0)

import os
import sys
import scipy.stats as stats
import numpy as np
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "shared/usb-tools/camera_tests_10"))
from awb_trials import read_trials


series=[]
max_series=2
n_series=0
trials=0
startpass_filter='awbgains-trials-'
keys=['rgain_opt','bgain_opt']

method_names=[]
method_n=['A','B']

def round_3d(value):
    return round(value,3)

import argparse
parser = argparse.ArgumentParser(description="Paired red and blue gain t tests on the first two sorted trial tables.")
parser.add_argument("--coordinates", action="store_true", help="also report the historical joint decision (either channel p < 0.05)")
parser.add_argument("tables", nargs="*", type=Path)
parser.add_argument("--paired", action="store_true", help="Confirm the two tables use matched observations in row order")
args = parser.parse_args()
if not args.paired:
    parser.error("--paired is required to confirm matched observations")
p_values = []
print('Paired samples t-test for rgains and bgains - Kim Miikki 2023')
print('')

print('Current directory:')
curdir=os.getcwd()
path=Path(curdir)
print(curdir)
if curdir[-1] != '/':
    curdir+='/'
print('')

try:
    tables = read_trials(args.tables, minimum=2, maximum=2)
except (OSError, ValueError) as exc:
    parser.error(str(exc))
series = [gains for _, gains, _ in tables]
method_names = [path.stem for path, _, _ in tables]
n_series = len(series)
if n_series != 2:
    parser.error("select exactly two gain tables")
first_ids, second_ids = tables[0][2], tables[1][2]
trials = series[0].shape[1]
if trials != series[1].shape[1] or (first_ids and second_ids and first_ids != second_ids):
    parser.error("paired samples need equal counts and matching trial identifier order")

# Print method names
i=0
for name in method_names:
    print('Method '+method_n[i]+': '+name)
    i+=1
print('')

print('Null Hypothesis H0        : µ1-µ2 = 0')
print('Alternative Hypothesis HA : µ1-µ2 ≠ 0')
print('')

i=0    
for gain in keys:
    # Define the rgain and bgain values from Method A and Method B, respectively
    gains1 = np.array(series[0][i][:trials])
    gains2 = np.array(series[1][i][:trials])
    
    # Calculate the differences
    differences = gains1-gains2
    
    # Calculate the mean difference and standard deviation
    mean_difference = np.mean(differences)
    std_dev = np.std(differences, ddof=1)  # ddof=1 for sample standard deviation
    
    # Calculate the standard error of the mean difference
    se = std_dev / np.sqrt(len(differences))
    
    # Perform the t-test
    t_statistic, p_value = stats.ttest_rel(gains1, gains2)
    p_values.append(p_value)
    
    # Define the significance level (alpha)
    alpha = 0.05
    
    if i==0:
        print('Compare rgains')
    else:
        print('Compare bgains')
    print('--------------')
    
    # Make a decision based on the p-value
    if not np.isfinite(p_value):
        print("Inference unavailable for this series.")
    elif p_value < alpha:
        print("Reject the null hypothesis. There is a significant difference between Method 1 and Method 2.")
    else:
        print("Fail to reject the null hypothesis. There is no significant difference between Method 1 and Method 2.")
    
    # Print the t-statistic and p-value
    print("t-statistic:", round_3d(t_statistic))
    print("p-value    :", round_3d(p_value))
    if i==0:
        print('')
    i+=1

if args.coordinates:
    print('Coordinate decision (either p < 0.05):', 'reject' if any(p < 0.05 for p in p_values) else 'fail to reject')
