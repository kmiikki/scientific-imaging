#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2020 Kim Miikki (upstream rpi-camera license).
# -*- coding: utf-8 -*-
"""
Created on Tue Jun  6 21:39:44 2023

@author: Kim Miikki 2023

File format: awbgains-trials-XXX.csv
Columns: calibration,rgain(0),bgain(0),rgain_opt,bgain_opt,distance,evaluations,position,time (s)
Required columns: rgain_opt,bgain_opt

"""

if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("awbgains-plotter.py 1.1.0")
        raise SystemExit(0)

import matplotlib
import matplotlib.pyplot as plt
import numpy as np
import os
import sys
from datetime import datetime
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "shared/usb-tools/camera_tests_10"))
from awb_trials import read_trials

import scipy.stats as st

max_series=5
n_series=0
series=[]
p=0.95
markers=['o','s','D','*','P']
colors=['b','r','g','k','gray']

keys=['rgain_opt','bgain_opt']

rgb_decimals=3
isShow=False

def generate_xlist(number):
    n=int(number)
    xlist=[]
    if number<=10:
        xlist=list(range(0,n+1)) 
    elif number<=50:
        i=n
        while i % 5 != 0:
            i+=1
        xlist=list(range(0,i+1,5))
    elif number<=100:
        i=n
        while i % 10 != 0:
            i+=1
        xlist=list(range(0,i+1,10))
    return xlist[1:]

print('Optimal AWB plotter - (C) Kim Miikki 2023')
print('')

print('Current directory:')
curdir=os.getcwd()
path=Path(curdir)
print(curdir)
if curdir[-1] != '/':
    curdir+='/'
print('')

import argparse
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("tables", nargs="*", type=Path)
args = parser.parse_args()

try:
    tables = read_trials(args.tables, minimum=2, maximum=5)
except (OSError, ValueError) as exc:
    parser.error(str(exc))
series = [gains for _, gains, _ in tables]
method_names = [path.stem for path, _, _ in tables]
n_series = len(series)
for label, gains in zip(method_names, series):
    print(f"{label}: {gains.shape[1]} trials")

# Calculate CIs and plot all series
fig=plt.figure()
ax=fig.add_subplot(111)
plt.ylabel('rgain')
plt.xlabel('bgain')
plt.grid()

i=0
max_n=0
while i<n_series:
    r_gains=series[i][0]
    b_gains=series[i][1]
    N=len(r_gains)
    if N>max_n:
        max_n=N
    method=''
    if N>1 and N<=30:
        # Use Student-t distribution
        method="Student's t-distribution"
        #if (use_scipy_confidence()):
        ci_rgain=st.t.interval(p, df=N-1,
                  loc=np.mean(r_gains),
                  scale=st.sem(r_gains))
        ci_bgain=st.t.interval(p, df=N-1,
                  loc=np.mean(b_gains),
                  scale=st.sem(b_gains))
    elif N>30:
        # Use normal distribution
        method='Normal distribution'
        ci_rgain=st.norm.interval(p,
                  loc=np.mean(r_gains),
                  scale=st.sem(r_gains))
        ci_bgain=st.norm.interval(p,
                  loc=np.mean(b_gains),
                  scale=st.sem(b_gains))
    rmean=np.mean(r_gains)
    bmean=np.mean(b_gains)
    frmean=round(np.mean(r_gains),rgb_decimals)
    fbmean=round(np.mean(b_gains),rgb_decimals)
    
    # Plot a series optimal gains
    plt.plot(b_gains,r_gains,markers[i],markerfacecolor=colors[i],markeredgecolor=colors[i], label='Series '+str(i+1))
    
    # Draw CI rectangle
    rect=matplotlib.patches.Rectangle((ci_bgain[0],ci_rgain[0]),
                                      ci_bgain[1]-ci_bgain[0],
                                      ci_rgain[1]-ci_rgain[0],
                                      facecolor=colors[i],
                                      edgecolor=colors[i],
                                      alpha=0.2)
    ax.add_patch(rect)
    plt.plot(np.mean(b_gains),np.mean(r_gains),'+',color=colors[i],markerfacecolor='None')
    
    i+=1

ct=datetime.now()
dt_part=ct.strftime('%Y%m%d-%H%M%S')
figfile=curdir+'awbgains-ci-'+dt_part+'.png'
plt.legend()
plt.savefig(figfile,dpi=300)
if isShow:
    plt.show()
