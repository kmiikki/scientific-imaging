#!/usr/bin/env python3
"""Read-only comparison of AWB summaries; never certifies equivalence."""
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("compare_awb.py 1.0.0")
        raise SystemExit(0)

import argparse
import csv
import json
import statistics
from pathlib import Path


def compare(a, b):
    warnings=[]
    for key in ('camera','width','height','exposure_us','analogue_gain','noise_reduction',
                'samples','verify_frames','gain_xtol','distance_ftol','iterations','initial_gains',
                'fps_requested','settle_s','settle_frames','gain_tolerance','awb_seed_s','gain_range',
                'gain_match_policy','max_evaluations','refresh_iterations','confidence'):
        va,vb=a['settings'].get(key),b['settings'].get(key)
        if va!=vb:
            warnings.append(f'Different {key}: {va} / {vb}')
    if a.get('roi_normalized')!=b.get('roi_normalized'):
        warnings.append('Different ROI geometry')
    if a.get('mode')!=b.get('mode'):
        warnings.append('Different calibration mode')
    if a.get('program_version')!=b.get('program_version'):
        warnings.append('Different program versions; measurement/selection semantics may differ')
    for key in ('sensor','main','raw','colour_space','controls','buffer_count'):
        va=a['settings'].get('actual_configuration',{}).get(key)
        vb=b['settings'].get('actual_configuration',{}).get(key)
        if va!=vb:
            warnings.append(f'Different actual configuration {key}: {va} / {vb}')
    if not a['settings'].get('initial_gains') or not b['settings'].get('initial_gains'):
        warnings.append('Camera AWB seeds were used; starting points may differ')
    for label,data in (('A',a),('B',b)):
        samples=[s for t in data['trials'] for s in t.get('verification_samples',[])]
        if not samples:
            warnings.append(f'{label}: no independent verification samples')
        if data.get('mode')=='optimize' and not all(t.get('optimizer_success') for t in data['trials']):
            warnings.append(f'{label}: includes non-converged trials')
        if not data['settings'].get('actual_configuration',{}).get('sensor'):
            warnings.append(f'{label}: missing sensor geometry; FOV equivalence unverified')
    # The exact metadata crop is compared separately from normalized output ROI.
    crops=[]
    for data in (a,b):
        crops.append({str(s.get('scaler_crop')) for t in data['trials'] for s in t.get('verification_samples',[])})
    if crops[0]!=crops[1] or any('None' in c or not c for c in crops):
        warnings.append('ScalerCrop differs or is unavailable; same FOV is not established')
    for key in ('exposure_us','analogue_gain','digital_gain','frame_duration_us'):
        ranges=[]
        for data in (a,b):
            values=[s[key] for t in data['trials'] for s in t.get('verification_samples',[])
                    if isinstance(s.get(key),(int,float))]
            ranges.append((min(values),max(values)) if values else None)
        if None in ranges or ranges[0]!=ranges[1]:
            warnings.append(f'Observed {key} ranges differ or are unavailable: {ranges[0]} / {ranges[1]}')
    return warnings


def show(path):
    data=json.loads(path.read_text())
    print(f"\n{path.name}\nMode: {data['settings'].get('configuration_kind')} | Trials: {len(data['trials'])}")
    for channel in ('rgain','bgain'):
        stat=data[channel]
        print(f"{channel}: {stat['mean']:.6f}, SD={stat.get('std')}, {100*stat.get('confidence',.95):g}% CI={stat.get('ci')}")
    verified=[t['verify_distance'] for t in data['trials'] if 'verify_distance' in t]
    if verified:
        print(f'Independent verification mean D: {statistics.mean(verified):.6f}')
    trial_times=[t.get('seconds',0)+t.get('verify_seconds',0) for t in data['trials']]
    print(f'Mean optimization + verification time: {statistics.mean(trial_times):.3f} s (excludes AWB seed)')
    samples=[s for t in data['trials'] for s in t.get('verification_samples',[])]
    for key in ('exposure_us','analogue_gain','digital_gain','frame_duration_us'):
        vals=[s[key] for s in samples if isinstance(s.get(key),(int,float))]
        if vals:
            print(f'Observed {key}: {min(vals):g} .. {max(vals):g}')
    csvpath=path.with_name(path.name.replace('-summary.json','-evaluations.csv'))
    if csvpath!=path and csvpath.exists():
        with csvpath.open() as f: rows=list(csv.DictReader(f))
        for key in ('evaluation_seconds','wait_seconds','sample_fps'):
            vals=[float(r[key]) for r in rows if r.get(key)]
            if vals: print(f'Mean {key}: {statistics.mean(vals):.6f}')
    return data


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('a',type=Path)
    p.add_argument('b',type=Path)
    args=p.parse_args()
    a,b=show(args.a),show(args.b)
    warnings=compare(a,b)
    print('\nComparison checks:')
    for w in warnings: print('WARNING:',w)
    if not warnings: print('Recorded comparison settings match.')
    print('This report does not prove equivalent colour response, stable illumination or statistical independence.')

if __name__=='__main__': main()
