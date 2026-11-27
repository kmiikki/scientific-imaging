#!/usr/bin/env python3
"""Regenerate AWB plots/statistics from saved records; never opens a camera."""
if __name__ == "__main__":
    import sys

    if sys.argv[1:] == ["--version"]:
        print("plot_awb.py 1.0.0")
        raise SystemExit(0)

import argparse
import csv
import json
from pathlib import Path
from awb_analysis import statistical_report, make_plots, parse_analysis


def load_run(summary_path):
    summary_path = Path(summary_path)
    if not summary_path.name.endswith('-summary.json'):
        raise ValueError('Expected an awbgains-...-summary.json file')
    stem = summary_path.with_name(summary_path.name[:-len('-summary.json')])
    summary = json.loads(summary_path.read_text(encoding='utf-8'))
    with Path(str(stem)+'-evaluations.csv').open(newline='', encoding='utf-8') as f:
        evaluations = list(csv.DictReader(f))
    lookup = {(int(r['trial']),int(r['evaluation'])):r for r in evaluations}
    samples_path = Path(str(stem)+'-samples.jsonl')
    if samples_path.exists():
        with samples_path.open(encoding='utf-8') as f:
            for line in f:
                sample = json.loads(line)
                if sample.get('phase') == 'verification':
                    continue  # verification samples already in summary
                row = lookup.get((int(sample['trial']),int(sample.get('evaluation',0))))
                if row is not None:
                    row.setdefault('samples',[]).append(sample)
    return stem, summary, evaluations


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('summary',type=Path)
    p.add_argument('--output',type=Path,help='Optional separate figure directory')
    p.add_argument('--analysis',type=parse_analysis,default=None)
    p.add_argument('--confidence',type=float)
    p.add_argument('--ti-coverage',type=float)
    p.add_argument('--stable-light',action='store_true',default=None)
    p.add_argument('--grayness',action='store_true')
    p.add_argument('--no-basic',action='store_true')
    args = p.parse_args()
    stem, summary, evaluations = load_run(args.summary)
    settings = summary['settings']
    confidence = args.confidence if args.confidence is not None else settings.get('confidence',.95)
    coverage = args.ti_coverage if args.ti_coverage is not None else settings.get('ti_coverage',.99)
    if not (0 < confidence < 1 and 0 < coverage < 1):
        p.error('Confidence and TI coverage must be in (0,1)')
    if args.output:
        args.output.mkdir(parents=True,exist_ok=True)
        stem = args.output / stem.name
    report = statistical_report(summary['trials'],
        args.analysis if args.analysis is not None else settings.get('analysis',()),
        confidence=confidence, coverage=coverage,
        stable_light=args.stable_light if args.stable_light is not None else settings.get('stable_light',False))
    report['plots'] = make_plots(stem,summary,evaluations,report,basic=not args.no_basic,
                               grayness=args.grayness or settings.get('grayness',False))
    for item,reason in report['skipped'].items():
        print(f'{item}: skipped ({reason})')
    Path(str(stem)+'-analysis.json').write_text(json.dumps(report,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    print(f'Saved {len(report["plots"])} plots and analysis JSON in {stem.parent}')


if __name__ == '__main__':
    main()
