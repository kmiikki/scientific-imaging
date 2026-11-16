"""Exact shared ROI, independent display selection and persistent spatial clips."""
import json
import multiprocessing as mp
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch,Mock
from types import SimpleNamespace
import numpy as np
from camera_shared.roi_common import create_roi,save_roi
from vrecorder.spatial import Spatial,SharedView,preview_pixels,crop_filter
from vrecorder.session import Session,arguments,MuxWorker,BRIDGE,INFO,FRAME
from vrecorder.playback import recording_timeline
from vrecorder.finalization import validate_candidate
from vrecorder.integrity import WARNINGS
from vrecorder.session_cli import parser,spatial_status,spatial_command


def roi(width=160,height=100,x=20,y=10,w=80,h=60):
    return create_roi(width,height,x,y,w,h,arbitrary_dimensions=True,adjustment='none')


class SpatialTests(unittest.TestCase):
    def test_default_fov_follow_without_roi(self):
        s=Spatial(160,100);self.assertEqual(s.effective_preview(),'fov');self.assertIsNone(crop_filter(s.summary()))
    def test_exact_dimensions(self):
        s=Spatial(160,100,roi(),'roi');self.assertEqual((s.summary()['recorded_width'],s.summary()['recorded_height']),(80,60))
    def test_nonorigin_first_and_last_pixels(self):
        pixels=np.arange(160*100*3,dtype=np.uint8).reshape(100,160,3)
        s=Spatial(160,100,roi(),'roi');image=preview_pixels(pixels,s.rectangle)
        np.testing.assert_array_equal(image[0,0],pixels[10,20]);np.testing.assert_array_equal(image[-1,-1],pixels[69,99])
    def test_right_bottom_boundary_exact(self):
        s=Spatial(160,100,roi(x=80,y=40,w=80,h=60),'roi')
        pixels=np.arange(160*100*3,dtype=np.uint8).reshape(100,160,3)
        np.testing.assert_array_equal(preview_pixels(pixels,s.rectangle)[-1,-1],pixels[-1,-1])
    def test_invalid_bounds(self):
        data=roi();data['roi']['absolute']['x0']=-1
        with self.assertRaises(ValueError):Spatial(160,100,data)
    def test_source_resolution_mismatch(self):
        with self.assertRaises(ValueError):Spatial(1920,1200,roi())
    def test_alignment_explicit_no_adjustment(self):
        for kwargs in (dict(x=21),dict(y=11),dict(w=79),dict(h=59)):
            data=roi(**kwargs);before=json.dumps(data)
            with self.assertRaisesRegex(ValueError,'even'):Spatial(160,100,data)
            self.assertEqual(before,json.dumps(data))
    def test_follow_roi(self):self.assertEqual(Spatial(160,100,roi(),'roi').effective_preview(),'roi')
    def test_roi_recording_fov_preview(self):
        s=Spatial(160,100,roi(),'roi','fov');self.assertEqual(s.summary()['preview_width_before_scaling'],160)
        self.assertEqual(s.summary()['recorded_width'],80)
    def test_fov_recording_roi_preview(self):
        s=Spatial(160,100,roi(),'fov','roi');self.assertEqual(s.summary()['preview_width_before_scaling'],80)
        self.assertEqual(s.summary()['recorded_width'],160)
    def test_missing_roi_recording(self):
        with self.assertRaisesRegex(ValueError,'configured ROI'):Spatial(160,100,recording_mode='roi')
    def test_missing_roi_preview(self):
        with self.assertRaisesRegex(ValueError,'configured ROI'):Spatial(160,100,preview_mode='roi')
    def test_shared_view_uses_same_geometry(self):
        s=Spatial(160,100,roi(),'roi');v=SharedView(mp.get_context('spawn'));v.update(s)
        self.assertEqual(v.snapshot(),s.rectangle)
        s.preview_mode='fov';v.update(s);self.assertIsNone(v.snapshot())
    def test_partial_view_update_never_accepted(self):
        v=SharedView(mp.get_context('spawn'));v.version.value=1
        with self.assertRaises(ValueError):v.snapshot()
    def test_schema_load_save_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'roi.json';data=roi();save_roi(data,p);s=Spatial(160,100,p)
            self.assertEqual(s.roi,data);self.assertEqual(s.rectangle,(20,10,80,60))
    def test_cli_defaults(self):
        a=parser().parse_args([]);self.assertEqual(a.preview_mode,'follow');self.assertEqual(a.recording_mode,'fov')
    def test_locked_command_vocabulary(self):
        s=SimpleNamespace(spatial=Spatial(160,100,roi()),set_preview_mode=Mock(),set_recording_mode=Mock(return_value=None),load_roi=Mock())
        for mode in ('follow','fov','roi'):
            self.assertTrue(spatial_command(s,['preview',mode]));s.set_preview_mode.assert_called_with(mode)
        for mode in ('fov','roi'):
            self.assertTrue(spatial_command(s,['recording',mode]));s.set_recording_mode.assert_called_with(mode)
        self.assertTrue(spatial_command(s,['roi','show']));self.assertTrue(spatial_command(s,['roi','load','shared roi.json']))
        s.load_roi.assert_called_with('shared roi.json');self.assertFalse(spatial_command(s,['roi','off']))
    def test_crop_filter_is_exact_and_has_no_resampling(self):
        self.assertEqual(crop_filter(Spatial(160,100,roi(),'roi').summary()),'crop=80:60:20:10:exact=1')


class SpatialIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):subprocess.run(['sh',str(BRIDGE.parent/'build.sh')],check=True,capture_output=True)
    def session(self,tmp,extra=()):
        a=arguments(['--output',str(Path(tmp)/'session'),'--synthetic','--width','160','--height','100','--fps','60',
                     '--preview','on','--startup-warmup-seconds','.15','--analysis','off',*extra])
        a.roi_config=roi();s=Session(a)
        try:s.open();return s
        except BaseException:s.close();raise
    def recording(self,s,name):
        s.gate.start(name);self.armed(s)
    def armed(self,s):
        deadline=time.monotonic()+3
        while s.gate.state=='ARMING' and time.monotonic()<deadline:s.wait(.02,'arming')
        self.assertEqual(s.gate.state,'RECORDING');s.wait(.15,'record')
    def geometry(self,s,r):
        path=s.directory/(r['name']+'.mkv');stream=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=width,height','-of','json',str(path)]))['streams'][0]
        self.assertEqual((stream['width'],stream['height']),(r['spatial']['recorded_width'],r['spatial']['recorded_height']))
        self.assertEqual(r['pts']['first_pts_ms'],0) if 'first_pts_ms' in r['pts'] else None
        pts=path.with_suffix('.pts').read_text().splitlines();self.assertEqual(float(pts[1]),0)
        self.assertEqual(r['accepted_packets'],r['pts']['frames']);self.assertIsNone(r['integrity']['missing_frames'])
        playback=recording_timeline(path);self.assertEqual(playback['source_spatial'],r['spatial']);self.assertEqual(playback['frames'],r['pts']['frames'])
    def test_active_fov_roi_fov_boundaries_same_owner_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                owner=s.process.pid;generation=s.readiness.summary()['capture_generation'];actual=s.readiness.summary()['startup_warmup_seconds_actual']
                self.recording(s,'record1');r1=s.set_recording_mode('roi');self.armed(s)
                self.assertEqual(s.gate.active[1]['name'],'record2');self.assertEqual(s.view.snapshot(),(20,10,80,60))
                r2=s.set_recording_mode('fov');self.armed(s);r3=s.gate.stop()
                for r,width in ((r1,160),(r2,80),(r3,160)):
                    self.assertEqual(r['session_status'],'completed');self.assertEqual(r['spatial']['recorded_width'],width)
                    self.assertEqual(r['readiness']['capture_generation'],generation);self.assertEqual(r['readiness']['startup_warmup_seconds_actual'],actual);self.geometry(s,r)
                self.assertEqual(s.process.pid,owner)
            finally:s.close()
    def test_preview_switches_do_not_create_boundary_or_reset_readiness(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--recording-mode','roi'])
            try:
                self.recording(s,'one');active=s.gate.active;child=s.gate.worker.process.pid;ready=s.readiness.summary()
                for mode in ('fov','roi','follow','fov'):
                    self.assertTrue(spatial_command(s,['preview',mode]));s.wait(.1,'view')
                    self.assertIs(s.gate.active,active);self.assertEqual(s.gate.worker.process.pid,child)
                    self.assertEqual(s.readiness.summary(),ready);self.assertEqual(s.gate.records,[])
                self.assertFalse(spatial_command(s,['roi','on']))
                r=s.gate.stop();self.assertEqual(r['spatial']['preview_mode'],'follow');self.geometry(s,r)
            finally:s.close()
    def test_idle_switch_follow_and_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.set_preview_mode('fov');s.set_recording_mode('roi');self.assertIsNone(s.view.snapshot())
                s.set_preview_mode('follow');self.assertEqual(s.view.snapshot(),(20,10,80,60))
                self.recording(s,'roi');self.geometry(s,s.gate.stop())
                s.set_recording_mode('fov');self.assertIsNone(s.view.snapshot());self.recording(s,'fov');self.geometry(s,s.gate.stop())
            finally:s.close()
    def test_same_recording_mode_has_no_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                self.recording(s,'same');active=s.gate.active;self.assertIsNone(s.set_recording_mode('fov'))
                self.assertIs(s.gate.active,active);self.assertEqual(s.gate.records,[]);s.gate.stop()
            finally:s.close()
    def test_reload_active_rejected_without_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                self.recording(s,'active');before=s.spatial.summary()
                with self.assertRaises(RuntimeError):s.load_roi('never-opened.json')
                self.assertEqual(before,s.spatial.summary());s.gate.stop()
                p=Path(tmp)/'new.json';save_roi(roi(x=30),p);s.load_roi(p);self.assertEqual(s.spatial.rectangle[0],30)
            finally:s.close()
    def test_missing_roi_command_fails_without_partial_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.spatial.roi=None;s.spatial.rectangle=None
                with self.assertRaises(ValueError):s.set_recording_mode('roi')
                self.assertEqual(s.spatial.recording_mode,'fov');self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_failed_boundary_does_not_start_new_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                self.recording(s,'bad');original=s.gate.stop
                def failed():r=original();r['session_status']='failed';return r
                with patch.object(s.gate,'stop',side_effect=failed):
                    with self.assertRaises(RuntimeError):s.set_recording_mode('roi')
                self.assertEqual(s.spatial.recording_mode,'fov');self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_roi_warning_playback_keeps_spatial_and_all_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,['--recording-mode','roi','--max-corrupt-fraction','1'])
            try:
                self.recording(s,'warning')
                def corrupt(live,candidate,**kw):
                    with candidate.open('rb') as f:wire=subprocess.check_output([str(BRIDGE),'demux'],stdin=f)
                    info=INFO.unpack(wire[:INFO.size]);off=INFO.size+info[-1];size=FRAME.unpack(wire[off:off+FRAME.size])[0];off+=FRAME.size
                    payload=wire[off:off+size];blob=bytearray(candidate.read_bytes());position=blob.find(payload);self.assertGreaterEqual(position,0)
                    blob[position+size-1]^=1;candidate.write_bytes(blob);return validate_candidate(live,candidate,**kw)
                with patch('vrecorder.session.validate_candidate',side_effect=corrupt):r=s.gate.stop()
                self.assertEqual(r['session_status'],WARNINGS);self.geometry(s,r)
            finally:s.close()
    def test_lossless_bgr_pixel_fixture_through_actual_roi_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp);y,x=np.mgrid[:100,:160];pixels=np.stack((x,y,(x+y)%256),axis=-1).astype(np.uint8)
            source=path/'source.mkv'
            subprocess.run(['ffmpeg','-v','error','-f','rawvideo','-pix_fmt','bgr24','-video_size','160x100','-framerate','30','-i','pipe:0','-frames:v','1','-c:v','ffv1','-level','3',str(source)],input=pixels.tobytes(),check=True)
            with source.open('rb') as f:wire=subprocess.check_output([str(BRIDGE),'demux'],stdin=f)
            info=INFO.unpack(wire[:INFO.size]);offset=INFO.size+info[-1];header=wire[:offset];size=FRAME.unpack(wire[offset:offset+FRAME.size])[0]
            s=Spatial(160,100,roi(),'roi');worker=MuxWorker(path/'crop.mkv',header,spatial=s.summary())
            worker.queue.put(wire[offset:offset+FRAME.size+size]);self.assertIsNone(worker.finish())
            decoded=subprocess.check_output(['ffmpeg','-v','error','-i',str(path/'crop.live.mkv'),'-f','rawvideo','-pix_fmt','bgr24','pipe:1'])
            image=np.frombuffer(decoded,np.uint8).reshape(60,80,3);expected=preview_pixels(pixels,s.rectangle)
            np.testing.assert_array_equal(image,expected);np.testing.assert_array_equal(image[0,0],pixels[10,20]);np.testing.assert_array_equal(image[-1,-1],pixels[69,99])
