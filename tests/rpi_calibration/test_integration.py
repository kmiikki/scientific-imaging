"""Offline integration checks; camera application constructors are mocked."""
import sys,importlib.util,importlib,unittest,json,tempfile,os
from pathlib import Path
from unittest.mock import patch
root=Path(__file__).resolve().parents[2]; sys.path.insert(0,str(root/'apps/calibration/awb'))
for name in ('awb_analysis','awb_images','awb_measurement','awb_optimizer','awb_preview','awb_roi_shared','awb_runtime','plot_awb','compare_awb'):
 importlib.import_module(name)
import awb_roi_shared as ar

def load(name,path):
 spec=importlib.util.spec_from_file_location(name,path); module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module);return module
awb=load('awbgains-rpi',root/'apps/calibration/awb/awbgains-rpi.py')
focus=load('focus_offline',root/'apps/calibration/focus/roi-sharpness-rpi.py')
common=load('repo_roi_common',root/'shared/usb-tools/camera_tests_10/roi_common.py')
class Integration(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.base=Path(self.tmp.name)
  self.path=self.base/'roi.json';self.data=common.create_roi(1920,1080,480,270,480,270);self.path.write_text(json.dumps(self.data))
 def test_repo_generated_json_native(self):
  for module in (ar,focus):
   roi,mapping=module.roi_from_json(self.path,1920,1080)
   self.assertEqual(roi.rect(1920,1080),(480,270,960,540));self.assertEqual(mapping,'absolute')
  self.assertEqual(json.loads(self.path.read_text()),self.data)
 def test_repo_generated_json_relative_opt_in(self):
  for module in (ar,focus):
   with self.assertRaises(ValueError):module.roi_from_json(self.path,1280,720)
   roi,_=module.roi_from_json(self.path,1280,720,True)
   self.assertEqual(roi.rect(1280,720),(320,180,640,360))
   with self.assertRaises(ValueError):module.roi_from_json(self.path,1280,800,True)
 def test_nearest_invalid_file_is_not_bypassed(self):
  child=self.base/'child';child.mkdir();nearest=child/'roi.json';nearest.write_text('{}')
  for module in (ar,focus):
   self.assertEqual(module.find_roi_json(start=child),nearest)
   with self.assertRaises(ValueError):module.roi_from_json(nearest,1920,1080)
   self.assertEqual(module.find_roi_json(explicit=self.path,start=child),self.path)
 def test_awb_camera_and_relative_paths(self):
  with patch('sys.argv',['awbgains-rpi.py','--camera','1','--roi-file','roi.json','--output','results']),patch.object(awb,'AWBApp') as app:
   awb.main()
  args=app.call_args.args[0];self.assertEqual(args.camera,1);self.assertEqual(args.roi_file,Path('roi.json'));self.assertEqual(args.output,Path('results'))
 def test_focus_defaults(self):
  with patch.dict(os.environ,{},clear=False),patch('sys.argv',['focus']),patch.object(focus,'FocusApp') as app:
   focus.main()
  args=app.call_args.args[0]
  self.assertEqual((args.camera,args.width,args.height,args.samples,args.settle_s,args.settle_frames),(None,1280,720,3,.12,2))
  self.assertEqual((args.coarse_points,args.fine_points,args.precision_points),(21,11,11));self.assertFalse(args.hysteresis);self.assertTrue(args.disable_isp_sharpening)
 def test_focus_camera_and_csv_path(self):
  with patch.dict(os.environ,{},clear=False),patch('sys.argv',['focus','--camera','1','--csv','results/focus.csv']),patch.object(focus,'FocusApp') as app:
   focus.main()
  args=app.call_args.args[0];self.assertEqual(args.camera,1);self.assertEqual(args.csv,Path('results/focus.csv'))
if __name__ == '__main__':
 unittest.main(verbosity=2)
