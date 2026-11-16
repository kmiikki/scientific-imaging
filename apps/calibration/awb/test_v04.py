"""Independent regression/oracle tests for v0.4 (no camera or display)."""
import argparse
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import numpy as np
from scipy import stats
import importlib
awb = importlib.import_module("awbgains-rpi")
from awb_runtime import control_gains, gains_match, wait_for_gains, GainTimeout
from awb_measurement import collect_samples
from awb_optimizer import minimize_measured
from awb_analysis import mean_ci, normal_tolerance_interval, statistical_report, grayness_metrics, make_plots
from awb_preview import neutral_reference_view
from awb_roi_shared import Roi
from plot_awb import load_run


class GainRegression(unittest.TestCase):
    def test_float32_representation_and_no_decimal_rounding(self):
        self.assertEqual(control_gains((1.2,2.3)), (1.2000000476837158,2.299999952316284))
        self.assertTrue(gains_match((1.2000000476837158,2.299999952316284),(1.2,2.3)))
        self.assertNotEqual(control_gains((1.200001,2.3)),control_gains((1.2,2.3)))

    def test_recorded_mixed_evaluation_is_rejected(self):
        fixture=json.loads((Path(__file__).parent/'tests_data/readback-regression.json').read_text())
        wanted=fixture['requested']
        actual=fixture['readbacks']
        self.assertTrue(all(max(abs(a-b) for a,b in zip(v,wanted))<1e-4 for v in actual))
        self.assertEqual([gains_match(v,wanted) for v in actual],[False,False,True])
        # The old first sample must not enter the objective at all.
        with self.assertRaises(GainTimeout):
            collect_samples((np.zeros((20,20,3)),{'ColourGains':actual[0]}),None,None,
                            count=1,requested=wanted)

    def test_neighbour_rejected_even_with_large_legacy_tolerance(self):
        neighbour=float(np.nextafter(np.float32(1.2),np.float32(2)))
        self.assertFalse(gains_match((neighbour,2.3),(1.2,2.3),tolerance=1.))

    def test_collection_cannot_mix_nearby_gains(self):
        frame=np.zeros((20,20,3),np.uint8)
        next_gain=float(np.nextafter(np.float32(1),np.float32(2)))
        with self.assertRaises(GainTimeout):
            collect_samples((frame,{'ColourGains':(1,2),'SensorTimestamp':1}),
                lambda:(frame,{'ColourGains':(next_gain,2),'SensorTimestamp':2}),
                lambda f:(0,(0,0,0),0),count=2,requested=(1,2))

    def test_auto_measurements_allow_gain_changes(self):
        frame=np.zeros((20,20,3),np.uint8)
        result,_,_=collect_samples((frame,{'ColourGains':(1,2),'SensorTimestamp':1}),
                lambda:(frame,{'ColourGains':(1.2,2.2),'SensorTimestamp':2}),
                lambda f:(0,(0,0,0),0),count=2,requested=None)
        self.assertEqual(result['rows'][1]['applied_bgain'],2.2)

    def test_fast_policy_waits_for_two_actual_new_frames(self):
        tick=[0.]
        sent=[(1.00001,2)]*7+[(1.,2.)]*2
        def capture():
            tick[0]+=.033
            gain=sent.pop(0)
            return np.zeros((20,20,3)),dict(ColourGains=gain,SensorTimestamp=round(tick[0]*1e9))
        _,_,d=wait_for_gains(capture,(1,2),tolerance=1e-4,seconds=0,frames=2,
                            timeout=1,clock=lambda:tick[0])
        self.assertEqual(d['matching_frames'],2)
        self.assertEqual(d['discarded_frames'],8)

    def test_invalid_control_values(self):
        for v in ((0,1),(float('nan'),1),(float('inf'),1),(1e39,1),(1e-99,1)):
            with self.subTest(v=v),self.assertRaises(ValueError): control_gains(v)


class OptimizerTests(unittest.TestCase):
    def run_search(self, fun, **kw):
        options=dict(bounds=[(.1,8)]*2,iterations=100,max_evaluations=240,
                     refresh_iterations=10,gain_xtol=.002,distance_ftol=.01)
        options.update(kw)
        return minimize_measured(fun,(1.,2.),**options)

    def test_known_quadratic_minimum_and_fresh_finalist(self):
        seen=[]
        def measure(x,phase):
            seen.append((x.copy(),phase))
            return (x[0]-1.3)**2+(x[1]-2.4)**2
        result=self.run_search(measure)
        self.assertTrue(result.success,result)
        np.testing.assert_allclose(seen[result.best_index][0],(1.3,2.4),atol=.003)
        self.assertEqual(seen[result.best_index][1],'final_recheck')
        self.assertEqual(result.evaluations,len(seen))

    def test_old_lucky_minimum_not_used_as_selected_score(self):
        seen=[]
        def measure(x,phase):
            value=0. if not seen else 2.+float(np.sum((x-(1.2,2.2))**2))
            seen.append((value,phase))
            return value
        result=self.run_search(measure,iterations=20,max_evaluations=60)
        self.assertEqual(result.historical_best_index,0)
        self.assertGreater(seen[result.best_index][0],2.)
        self.assertEqual(seen[result.best_index][1],'final_recheck')

    def test_noise_at_small_simplex_is_not_false_convergence(self):
        count=[0]
        def measure(x,phase):
            if phase=='final_recheck':
                count[0]+=1
                return count[0]*.25
            return 0.
        result=self.run_search(measure,gain_xtol=.2)
        self.assertFalse(result.success)
        self.assertEqual(result.status,'noise_or_drift_limited')
        self.assertAlmostEqual(result.fresh_distance_spread,.5)

    def test_every_block_refreshes_the_incumbent(self):
        phases=[]
        def measure(x,phase):
            phases.append(phase)
            return float(-x.sum())
        result=self.run_search(measure,iterations=12,refresh_iterations=3,max_evaluations=100)
        self.assertGreater(result.blocks,1)
        self.assertEqual(phases.count('refresh'),3*(result.blocks-1))
        self.assertEqual(phases[-3:],['final_recheck']*3)

    def test_hard_evaluation_budget_includes_rechecks(self):
        seen=[]
        def measure(x,phase):
            seen.append(phase)
            return float(-x.sum())
        result=self.run_search(measure,max_evaluations=12)
        self.assertLessEqual(len(seen),12)
        self.assertEqual(result.evaluations,len(seen))
        self.assertFalse(result.success)
        self.assertEqual(seen[-3:],['final_recheck']*3)

    def test_control_collapse_explicit_not_success(self):
        result=self.run_search(lambda x,p:0.,bounds=[(1,1.000000001),(2,2.000000001)])
        self.assertFalse(result.success)
        self.assertEqual(result.status,'control_resolution_limit')

    def test_camera_failure_and_abort_propagate(self):
        for error in (GainTimeout('mismatch'),KeyboardInterrupt()):
            def fail(x,phase): raise error
            with self.subTest(error=error),self.assertRaises(type(error)):
                self.run_search(fail)

    def test_invalid_or_nonfinite_measurement_rejected(self):
        with self.assertRaises(ValueError): self.run_search(lambda x,p:float('nan'))
        with self.assertRaises(ValueError): self.run_search(lambda x,p:0,max_evaluations=5)


def trials(n):
    return [dict(trial=i+1,rgain_opt=1+i*.002,bgain_opt=3-i*.003,distance=.1,
                 optimizer_success=True,verify_distance=.15,verify_distance_std=.03) for i in range(n)]


class AnalysisTests(unittest.TestCase):
    def test_t_interval_known_small_sample(self):
        ci=mean_ci([1,2,3])
        self.assertAlmostEqual(ci['ci'][0],-0.4841377117,places=8)
        self.assertAlmostEqual(ci['ci'][1],4.4841377117,places=8)

    def test_large_n_still_student_t(self):
        x=np.linspace(1,2,100)
        ci=mean_ci(x)
        half=ci['ci'][1]-ci['mean']
        self.assertAlmostEqual(half,stats.t.ppf(.975,99)*x.std(ddof=1)/10)
        self.assertGreater(half,stats.norm.ppf(.975)*x.std(ddof=1)/10)

    def test_nist_tolerance_factor_example(self):
        result=normal_tolerance_interval(np.arange(43),confidence=.99,coverage=.9)
        self.assertAlmostEqual(result['k'],2.217,places=3)

    def test_ti_confidence_and_coverage_have_separate_effects(self):
        x=np.arange(40)
        baseline=normal_tolerance_interval(x,.90,.90)['k']
        self.assertGreater(normal_tolerance_interval(x,.99,.90)['k'],baseline)
        self.assertGreater(normal_tolerance_interval(x,.90,.99)['k'],baseline)

    def test_explicit_statistics_gates_and_no_silent_trial_filter(self):
        t=trials(5); t[0]['optimizer_success']=False
        r=statistical_report(t,('histogram','qq','ti','normality'),stable_light=True)
        self.assertEqual(r['eligible'],[])
        self.assertEqual(len(r['skipped']),4)
        self.assertEqual(r['gains']['rgain']['n'],5)
        self.assertTrue(any('Non-converged' in w for w in r['warnings']))
        r=statistical_report(trials(30),('qq','ti'))
        self.assertIn('qq',r['eligible']); self.assertIn('ti',r['skipped'])
        r=statistical_report(trials(30),('qq','ti'),stable_light=True)
        self.assertIn('ti',r['eligible'])

    def test_constant_and_single_trial_statistics(self):
        self.assertIsNone(mean_ci([1])['ci'])
        self.assertEqual(mean_ci([2]*40)['ci'],[2,2])
        t=trials(20)
        for row in t: row.update(rgain_opt=1,bgain_opt=2)
        r=statistical_report(t,('normality',))
        self.assertIn('skipped',r['gains']['rgain']['shapiro'])

    def test_rgb_order_and_histogram_size_invariance(self):
        a=np.full((20,20,3),(10,20,30),np.uint8)
        g=grayness_metrics(a,Roi(0,0,1,1))
        self.assertEqual(np.argmax(g['histogram_rgb'],axis=1).tolist(),[30,20,10])
        b=np.tile(a,(2,3,1))
        other=grayness_metrics(b,Roi(0,0,1,1))
        self.assertEqual(g['histogram_rgb'],other['histogram_rgb'])
        self.assertEqual(g['histogram_mse_mean'],other['histogram_mse_mean'])
        self.assertAlmostEqual(g['pixel_distance_mean'],other['pixel_distance_mean'])
        self.assertAlmostEqual(g['histogram_mse_mean'],2/256)

    def test_same_histograms_do_not_prove_pixel_grayness(self):
        a=np.zeros((20,20,3),np.uint8)
        a[:10,:,0]=100; a[10:,:,1]=100; a[:10,:,2]=100
        g=grayness_metrics(a,Roi(0,0,1,1))
        self.assertEqual(g['histogram_mse_mean'],0.)
        self.assertGreater(g['pixel_distance_mean'],0.)

    def test_gray_patch_and_measurement_unchanged(self):
        a=np.full((20,20,3),123,np.uint8); before=a.copy()
        g=grayness_metrics(a,Roi(0,0,1,1))
        self.assertEqual(g['histogram_mse_mean'],0)
        np.testing.assert_array_equal(a,before)


class PreviewTests(unittest.TestCase):
    def test_equal_touching_panes_and_markers_outside_pixels(self):
        import cv2
        frame=np.full((100,160,3),(60,100,140),np.uint8)
        original=frame.copy(); roi=Roi(.25,.25,.5,.5)
        image,geom=neutral_reference_view(frame,roi,640,400,cv2)
        y,h,w=geom['image_y'],geom['pane_height'],geom['pane_width']
        self.assertEqual(image.shape[1],2*w)
        np.testing.assert_array_equal(image[y:y+h,:w],np.full((h,w,3),(60,100,140),np.uint8))
        np.testing.assert_array_equal(image[y:y+h,w:],np.full((h,w,3),100,np.uint8))
        self.assertEqual(geom['gray_mean'],100)
        self.assertTrue(np.all(image[y-1,w]==255))
        self.assertTrue(np.all(image[y+h,w]==255))
        np.testing.assert_array_equal(original,frame)

    def test_portrait_bounds_and_original_mean(self):
        import cv2
        frame=np.zeros((800,200,3),np.uint8)
        frame[::2]=(70,80,100)
        image,g=neutral_reference_view(frame,Roi(0,0,1,1),320,240,cv2)
        self.assertLessEqual(image.shape[0],240); self.assertLessEqual(image.shape[1],320)
        self.assertAlmostEqual(g['pane_height']/g['pane_width'],4.,delta=.1)
        self.assertAlmostEqual(g['gray_mean'],125/3)

    def test_toggle_works_while_busy_and_roi_selection_protected(self):
        app=awb.AWBApp.__new__(awb.AWBApp)
        app.busy=True; app.show=lambda frame:None
        app.cv2=argparse.Namespace(waitKey=lambda ms:ord('G'))
        with contextlib.redirect_stdout(io.StringIO()): app.ui_tick(object())
        self.assertTrue(app.compare_roi)
        app.busy=False
        app.on_mouse(1,50,50,0,None)  # must return before interpreting split coordinates


class CliAndFiles(unittest.TestCase):
    def parse(self,extra):
        with patch('sys.argv',['awbgains-rpi.py']+extra),patch.object(awb,'AWBApp') as app:
            awb.main()
        return app.call_args.args[0]

    def test_conservative_default_and_fast_opt_in(self):
        default=self.parse([]); fast=self.parse(['--settling','fast'])
        self.assertEqual((default.settle_s,default.settle_frames),(.15,4))
        self.assertEqual((fast.settle_s,fast.settle_frames),(0.,2))
        self.assertEqual((fast.samples,fast.verify_frames),(3,10))
        custom=self.parse(['--settling','fast','--settle-s','.2','--settle-frames','5'])
        self.assertEqual((custom.settle_s,custom.settle_frames),(.2,5))

    def test_invalid_new_cli_options_before_camera(self):
        for argv in (['--max-evaluations','5'],['--refresh-iterations','0'],['--analysis','garbage'],
                     ['--confidence','nan'],['--ti-coverage','1'],['--preview-width','2']):
            with self.subTest(argv=argv),patch('sys.argv',['awbgains-rpi.py']+argv),patch.object(awb,'AWBApp') as app,contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit): awb.main()
                app.assert_not_called()

    def test_saved_precision_phase_and_offline_plotting(self):
        t=trials(30)
        for row in t: row['verification_samples']=[{'grayness':grayness_metrics(np.full((16,16,3),100,np.uint8),Roi(0,0,1,1))}]
        # One optimization trace suffices; the trial records drive all other plots.
        ev=[dict(trial=1,evaluation=i,phase='final_recheck' if i==3 else 'search',rgain=1.123456789,bgain=2.,
                 applied_rgain=1.1234568357467651,applied_bgain=2.,r_mean=101.,g_mean=100.,b_mean=99.,distance=4/3)
            for i in (1,2,3)]
        with tempfile.TemporaryDirectory() as td:
            settings=dict(analysis=['histogram','qq','ti','normality'],stable_light=True,confidence=.95,ti_coverage=.99)
            out=awb.save_results(Path(td),'optimize',Roi(0,0,1,1),'manual',settings,t,ev,False)
            summary_path=next(Path(td).glob('*summary.json'))
            sha=hashlib.sha256(summary_path.read_bytes()).hexdigest()
            stem,summary,loaded=load_run(summary_path)
            self.assertEqual(float(loaded[0]['rgain']),1.123456789)
            self.assertEqual(loaded[-1]['phase'],'final_recheck')
            report=statistical_report(summary['trials'],settings['analysis'],stable_light=True)
            files=make_plots(stem,summary,loaded,report,basic=True,grayness=False)
            self.assertEqual(len(files),7)  # 4 basic + histogram/QQ/TI
            self.assertTrue(all((Path(td)/f).stat().st_size>1000 for f in files))
            self.assertEqual(sha,hashlib.sha256(summary_path.read_bytes()).hexdigest())
            self.assertTrue(out.exists())

    def test_grayness_plot_uses_verification_data(self):
        t=trials(1)
        t[0]['verification_samples']=[{'grayness':grayness_metrics(np.full((16,16,3),(80,100,120),np.uint8),Roi(0,0,1,1))}]
        with tempfile.TemporaryDirectory() as td:
            files=make_plots(Path(td)/'test',{'trials':t},[],statistical_report(t),basic=False,grayness=True)
            self.assertEqual(files,['test-trial-0001-grayness.png'])

    def test_plot_failure_does_not_lose_numerical_results(self):
        with tempfile.TemporaryDirectory() as td,patch.object(awb,'render_plots',side_effect=RuntimeError('test plot failure')):
            with contextlib.redirect_stdout(io.StringIO()):
                out=awb.save_results(Path(td),'optimize',Roi(0,0,1,1),'manual',{},trials(2),[],True)
            self.assertTrue(out.exists())
            self.assertTrue(next(Path(td).glob('*summary.json')).exists())
            report=json.loads(next(Path(td).glob('*analysis.json')).read_text())
            self.assertEqual(report['plot_error'],'test plot failure')


if __name__=='__main__': unittest.main()
