import contextlib
import io
import unittest
from unittest.mock import patch
import importlib
awb = importlib.import_module("awbgains-rpi")
from awb_runtime import trial_lines
from awb_analysis import statistical_report


class CliTests(unittest.TestCase):
    def parse(self, argv):
        with patch('sys.argv',['awbgains-rpi.py']+argv),patch.object(awb,'AWBApp') as app:
            awb.main()
        return app.call_args.args[0]

    def test_plot_all_enables_all_without_asserting_stable_light(self):
        args=self.parse(['--plot-all'])
        self.assertTrue(args.plots)
        self.assertTrue(args.grayness)
        self.assertEqual(set(args.analysis),{'histogram','qq','ti','normality'})
        self.assertFalse(args.stable_light)
        rows=[dict(rgain_opt=1.,bgain_opt=2.) for _ in range(30)]
        report=statistical_report(rows,args.analysis,stable_light=args.stable_light)
        self.assertIn('ti',report['skipped'])

    def test_short_exposure_is_milliseconds(self):
        args=self.parse(['-e','15.6'])
        self.assertEqual(args.exposure_ms,15.6)
        self.assertEqual(args.exposure_us,15600)

    def test_defaults_preserved(self):
        args=self.parse([])
        self.assertEqual(args.capture_mode,'preview')
        self.assertEqual(args.mode,'optimize')
        self.assertEqual(args.settling,'conservative')
        self.assertEqual(args.awb_seed_s,2.)
        self.assertFalse(args.plot_all)

    def test_explicit_modes(self):
        args=self.parse(['--capture-mode','still','--mode','optimize','--settling','fast'])
        self.assertEqual((args.capture_mode,args.mode,args.settling),('still','optimize','fast'))

    def test_help_explains_seed_wait_and_skip(self):
        output=io.StringIO()
        with patch('sys.argv',['awbgains-rpi.py','--help']),contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit): awb.main()
        text=' '.join(output.getvalue().split())
        self.assertIn('before each optimization trial',text)
        self.assertIn('skipped with --initial-gains',text)

    def test_distance_labels_grouped_and_unambiguous(self):
        row=dict(rgain_opt=1.,bgain_opt=2.,distance=.219,historical_min_distance=.032,
                 verify_distance=.218,verify_distance_std=.080,verify_samples=10,
                 evaluations=49,seconds=1.,optimizer_success=False,optimizer_message='test')
        lines=trial_lines(row)
        self.assertEqual(lines[2:5],['Earlier minimum D : 0.032','Final selection D : 0.219',
            'Verification D    : 0.218 (SD 0.080, N=10)'])
        self.assertNotIn('diagnostic only','\n'.join(lines))


if __name__=='__main__': unittest.main()
