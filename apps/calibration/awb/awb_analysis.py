"""Post-capture statistics/plots. Frames are not treated as independent trials."""
from pathlib import Path
import math
import numpy as np
from scipy import stats


def mean_ci(data, confidence=.95):
    """Student t_(n-1) mean CI at every sample size; no switch to normal z."""
    x = np.asarray(data, dtype=float)
    if x.ndim != 1 or not np.all(np.isfinite(x)) or not 0 < confidence < 1:
        raise ValueError('Invalid observations or confidence')
    n = len(x)
    mean = float(x.mean()) if n else None
    sd = float(x.std(ddof=1)) if n >= 2 else None
    half = float(stats.t.ppf((1+confidence)/2, n-1)*sd/math.sqrt(n)) if n >= 2 else None
    return dict(n=n, mean=mean, std=sd, ci=[mean-half, mean+half] if half is not None else None,
                confidence=confidence, method='Student t, df=n-1, assuming independent normal trials')


def normal_tolerance_interval(data, confidence=.95, coverage=.99):
    """Howe two-sided normal TI approximation (NIST 7.2.6.3).

    Different from a t CI of the mean. Lower chi-square quantile 1-confidence;
    coverage determines z. Application policy requires N>=30 and stable light.
    """
    x = np.asarray(data, dtype=float)
    if x.ndim != 1 or len(x) < 2 or not np.all(np.isfinite(x)) or not (
            0 < confidence < 1 and 0 < coverage < 1):
        raise ValueError('Invalid tolerance interval input')
    n = len(x)
    k = float(stats.norm.ppf((1+coverage)/2) * np.sqrt(
        (n-1)*(1+1/n)/stats.chi2.ppf(1-confidence, n-1)))
    mean, sd = float(x.mean()), float(x.std(ddof=1))
    return dict(n=n, confidence=confidence, coverage=coverage, k=k,
                interval=[mean-k*sd, mean+k*sd],
                method='Howe approximate two-sided normal tolerance interval',
                assumptions='Independent identically distributed normal trial estimates; marginal per gain')


def grayness_metrics(bgr, roi):
    h, w = bgr.shape[:2]
    x0,y0,x1,y1 = roi.rect(w,h)
    patch = bgr[y0:y1,x0:x1]
    if patch.dtype != np.uint8 or patch.ndim != 3 or patch.shape[2] != 3 or not patch.size:
        raise ValueError('Grayness requires a nonempty uint8 BGR ROI')
    hist = np.asarray([np.bincount(patch[:,:,i].ravel(), minlength=256) / (patch.shape[0]*patch.shape[1])
                       for i in (2,1,0)])  # output order R,G,B
    mse = {key: float(np.mean((hist[a]-hist[b])**2)) for key,a,b in
           [('R-G',0,1),('R-B',0,2),('G-B',1,2)]}
    pixels = patch.astype(float)
    pixel_d = (np.abs(pixels[:,:,2]-pixels[:,:,1]) + np.abs(pixels[:,:,2]-pixels[:,:,0]) +
               np.abs(pixels[:,:,1]-pixels[:,:,0]))/3
    return dict(histogram_rgb=hist.tolist(), histogram_mse=mse,
                histogram_mse_mean=float(np.mean(list(mse.values()))),
                pixel_distance_mean=float(pixel_d.mean()))


def parse_analysis(value):
    items = tuple(dict.fromkeys(v.strip().lower() for v in value.split(',') if v.strip()))
    if set(items)-{'histogram','qq','ti','normality'}:
        raise ValueError('Analysis choices: histogram,qq,ti,normality')
    return items


def statistical_report(trials, analyses=(), *, confidence=.95, coverage=.99, stable_light=False):
    n = len(trials)
    result = dict(trials=n, confidence=confidence, ti_coverage=coverage,
                  stable_light_declared=bool(stable_light), included_trials='all completed, including non-converged',
                  warnings=[], requested=list(analyses), eligible=[], skipped={}, gains={})
    if not stable_light:
        result['warnings'].append('Uncontrolled illumination: intervals are conditional summaries, not established calibration uncertainty.')
    if any('optimizer_success' in r and not r['optimizer_success'] for r in trials):
        result['warnings'].append('Non-converged trials are included; do not silently filter them.')
    result['warnings'].append('Stable light and large N do not establish normality, independence or absence of drift.')
    for item in analyses:
        minimum = 30 if item == 'ti' else 20
        if n < minimum:
            result['skipped'][item] = f'N={n}; application policy requires >= {minimum} trials (not a mathematical validity threshold)'
        elif item == 'ti' and not stable_light:
            result['skipped'][item] = 'Requires --stable-light and review of drift/normality/independence'
        else:
            result['eligible'].append(item)
    for gain in ('rgain','bgain'):
        x = [float(r[gain+'_opt']) for r in trials]
        entry = mean_ci(x, confidence)
        if 'ti' in result['eligible']:
            entry['ti'] = normal_tolerance_interval(x, confidence, coverage)
        if 'normality' in result['eligible']:
            if len(x) > 5000 or np.ptp(x) == 0:
                entry['shapiro'] = {'skipped':'Constant data or N>5000; no reliable p-value reported'}
            else:
                test = stats.shapiro(x)
                entry['shapiro'] = dict(statistic=float(test.statistic), p_value=float(test.pvalue),
                    interpretation='A large p-value does not prove normality; dependence/drift must be assessed separately')
        result['gains'][gain] = entry
    return result


def make_plots(stem, summary, evaluations, report, *, basic=True, grayness=False):
    """All figures use saved numerical records; no camera calls or GUI backend."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle
    stem = Path(stem)
    trials = summary['trials']
    files = []
    confidence = report['confidence']
    numbers = [r['trial'] for r in trials]
    def finish(fig, suffix):
        fig.tight_layout()
        path = Path(str(stem)+suffix+'.png')
        fig.savefig(path, dpi=160)
        plt.close(fig)
        files.append(path.name)
    def series(ax, gain, ti=False):
        values = [r[gain+'_opt'] for r in trials]
        entry = report['gains'][gain]
        ax.plot(numbers, values, 'o-', color='tab:red' if gain=='rgain' else 'tab:blue', label=gain)
        ax.axhline(entry['mean'], color='black', lw=1, label='Mean')
        if entry['ci'] is not None:
            ax.axhspan(*entry['ci'], color='tab:green', alpha=.2, label=f'{100*confidence:g}% t CI of mean')
        if ti and 'ti' in entry:
            for i, bound in enumerate(entry['ti']['interval']):
                ax.axhline(bound, color='tab:orange', linestyle='--', label='Normal TI (approx.)' if i==0 else None)
        ax.set(xlabel='Trial', ylabel=gain)
        ax.grid(alpha=.2)
        ax.legend(fontsize=8)
    if basic:
        fig, axes = plt.subplots(2,1,figsize=(9,7))
        for ax, gain in zip(axes, ('rgain','bgain')):
            series(ax,gain)
        fig.suptitle('AWB trial estimates; inspect drift before interpreting intervals')
        finish(fig,'-gains')
        fig, ax = plt.subplots(figsize=(8,6))
        rr,bb = [[r[g+'_opt'] for r in trials] for g in ('rgain','bgain')]
        scatter = ax.scatter(rr,bb,c=numbers,cmap='viridis')
        fig.colorbar(scatter,ax=ax,label='Trial')
        red,blue = [report['gains'][g] for g in ('rgain','bgain')]
        ax.plot(red['mean'],blue['mean'],'kx',label='Mean')
        if red['ci'] is not None and blue['ci'] is not None:
            ax.add_patch(Rectangle((red['ci'][0],blue['ci'][0]),np.ptp(red['ci']),np.ptp(blue['ci']),
                facecolor='none',edgecolor='tab:green',label=f'Marginal {100*confidence:g}% t CIs'))
        ax.set(xlabel='rgain',ylabel='bgain',title='Gain estimates (rectangle is not a joint confidence region)')
        ax.legend(fontsize=8)
        finish(fig,'-gain-scatter')
        fig, ax = plt.subplots(figsize=(9,5))
        distance_label = ('Fresh selected candidate D' if all('selected_evaluation' in r for r in trials)
                          else 'Historical selected minimum D' if summary.get('mode') == 'optimize'
                          else 'Measured D')
        ax.plot(numbers,[r['distance'] for r in trials],'o-',label=distance_label)
        verified = [r for r in trials if r.get('verify_distance') is not None]
        if verified:
            ax.errorbar([r['trial'] for r in verified],[r['verify_distance'] for r in verified],
                        yerr=[r.get('verify_distance_std') or 0 for r in verified],fmt='s-',capsize=3,
                        label='Fresh verification D ± frame SD (not CI)')
        ax.set(xlabel='Trial',ylabel='Mean RGB distance D',title='Selection and independent verification')
        ax.legend()
        finish(fig,'-distances')
        for trial in trials:
            rows = [r for r in evaluations if int(r['trial'])==int(trial['trial']) and r.get('r_mean') not in (None,'')]
            if not rows:
                continue
            fig, axes = plt.subplots(3,1,figsize=(10,9),sharex=True)
            xx = [int(r['evaluation']) for r in rows]
            axes[0].plot(xx,[float(r['distance']) for r in rows],'.-',label='Measured D')
            for phase, marker in (('refresh','s'),('final_recheck','D')):
                selected = [r for r in rows if r.get('phase')==phase]
                if selected:
                    axes[0].scatter([int(r['evaluation']) for r in selected],[float(r['distance']) for r in selected],
                                    marker=marker,s=25,label=phase.replace('_',' '))
            status = trial.get('optimizer_status', 'camera auto AWB')
            if isinstance(status, (int, float)):
                status = 'Converged' if trial.get('optimizer_success') else 'Not converged'
            axes[0].set(ylabel='Mean D',title=f'Trial {trial["trial"]}: {status}')
            for col,color in (('r_mean','r'),('g_mean','g'),('b_mean','b')):
                axes[1].plot(xx,[float(r[col]) for r in rows],color=color,label=col[0].upper())
            axes[1].set(ylabel='ROI channel mean')
            for gain in ('rgain','bgain'):
                axes[2].plot(xx,[float(r['applied_'+gain]) for r in rows],label='Applied '+gain)
            has_refresh = any(r.get('phase') in ('refresh','final_recheck') for r in rows)
            axes[2].set(xlabel='Evaluation (includes refresh/recheck)' if has_refresh else 'Evaluation',ylabel='Colour gain')
            for ax in axes:
                ax.legend(fontsize=8); ax.grid(alpha=.2)
            finish(fig,f'-trial-{int(trial["trial"]):04d}-optimization')
    for analysis in report['eligible']:
        if analysis == 'normality':
            continue
        fig, axes = plt.subplots(1,2,figsize=(11,4.5))
        for ax,gain in zip(axes,('rgain','bgain')):
            x = np.asarray([r[gain+'_opt'] for r in trials])
            if analysis == 'histogram':
                ax.hist(x,bins='auto',color='tab:red' if gain=='rgain' else 'tab:blue',alpha=.7)
                ax.set(xlabel=gain,ylabel='Trial count',title=f'{gain}: N={len(x)}')
            elif analysis == 'qq':
                (q,ordered),fit = stats.probplot(x,dist='norm')
                ax.scatter(q,ordered,s=20)
                ax.plot(q,fit[1]+fit[0]*q,color='black')
                ax.set(xlabel='Normal theoretical quantile',ylabel=gain,title='Normal Q–Q (diagnostic)')
            elif analysis == 'ti':
                series(ax,gain,True)
        if analysis == 'ti':
            fig.suptitle(f'Approximate normal TI: coverage {100*report["ti_coverage"]:g}%, confidence {100*confidence:g}%')
        finish(fig,'-'+analysis)
    if grayness:
        for trial in trials:
            gs = [s['grayness'] for s in trial.get('verification_samples',[]) if 'grayness' in s]
            if not gs:
                gs = [s['grayness'] for e in evaluations if int(e['trial'])==int(trial['trial'])
                      for s in e.get('samples',[]) if 'grayness' in s]
            if not gs:
                continue
            hist = np.mean([g['histogram_rgb'] for g in gs],axis=0)
            fig, axes = plt.subplots(2,1,figsize=(9,7),sharex=True)
            for values,color in zip(hist,('r','g','b')):
                axes[0].plot(range(256),values,color=color,label=color.upper())
            for a,b,label in ((0,1,'|R-G|'),(0,2,'|R-B|'),(1,2,'|G-B|')):
                axes[1].plot(range(256),np.abs(hist[a]-hist[b]),label=label)
            mse = np.mean([g['histogram_mse_mean'] for g in gs])
            axes[0].set(ylabel='Mean pixel probability',title=f'Trial {trial["trial"]}: normalized histogram MSE={mse:.6g}')
            axes[1].set(xlabel='Channel value (8-bit)',ylabel='Absolute probability difference')
            for ax in axes:
                ax.legend()
            finish(fig,f'-trial-{int(trial["trial"]):04d}-grayness')
    return files
