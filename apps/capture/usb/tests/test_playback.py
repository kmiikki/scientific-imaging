"""Playback engineering regressions; no camera or session mutations."""
import contextlib
from fractions import Fraction as F
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from vrecorder.playback import derive_timeline,recording_timeline,read_pts

from vrecorder.playback_cli import main



class PlaybackMathTests(unittest.TestCase):
    def derive(self,pts,**kw):
        return derive_timeline(pts=pts,frames=len(pts),requested_fps=kw.pop('requested_fps',200),**kw)
    def intervals(self,result):return [F(row['playback_interval_ms']) for row in result['rows'][:-1]]
    def test_normal_200_to_25(self):
        r=self.derive([0,5,10,15,20]);self.assertEqual(self.intervals(r),[40]*4)
        self.assertEqual(r['rows'][-1]['playback_timestamp_ms'],'160')
    def test_local_gap_not_compressed(self):
        r=self.derive([0,5,10,20,25]);self.assertEqual(self.intervals(r),[40,40,80,40])
        self.assertEqual(r['playback_first_to_last_ms'],'200')
        self.assertNotIn('drop_count',r)
    def test_quantized_120_cadence(self):
        r=self.derive([0,8,17,25,33,42],requested_fps=120,playback_fps=30)
        self.assertEqual(self.intervals(r),[32,36,32,32,36])
    def test_average_n_minus_one(self):
        r=derive_timeline(pts=None,frames=5,span_ms=25,requested_fps=200,timing='average')
        self.assertEqual(r['average_interval_ms'],'25/4');self.assertEqual(self.intervals(r),[50]*4)
    def test_explicit_average_with_valid_pts(self):
        r=self.derive([0,5,10,20,25],timing='average')
        self.assertEqual(r['timing_selected'],'average');self.assertEqual(self.intervals(r),[50]*4)
        self.assertEqual(r['rows'][2]['source_interval_ms'],'10')
    def test_missing_auto_fallback(self):
        r=derive_timeline(pts=None,frames=3,span_ms=10,requested_fps=200)
        self.assertEqual(r['timing_selected'],'average');self.assertIn('missing',r['fallback_reason'])
    def test_missing_explicit_pts_fails(self):
        with self.assertRaisesRegex(ValueError,'PTS timing required'):
            derive_timeline(pts=None,frames=3,span_ms=10,requested_fps=200,timing='pts')
    def test_invalid_pts_auto_falls_back_explicit_pts_fails(self):
        for values in ([0,-1,5],[0,10,5],[0,'NaN',5],[0,'bad',5],[0,5]):
            with self.subTest(values=values):
                args=dict(pts=values,frames=3,span_ms=10,requested_fps=200)
                r=derive_timeline(**args);self.assertEqual(r['timing_selected'],'average');self.assertTrue(r['fallback_reason'])
                with self.assertRaises(ValueError):derive_timeline(**args,timing='pts')
    def test_different_playback_fps(self):
        self.assertEqual(self.intervals(self.derive([0,5,10],playback_fps=50)),[20,20])
        self.assertEqual(self.intervals(self.derive([0,8,17],requested_fps=120,playback_fps=30)),[32,36])
    def test_noninteger_ratio(self):
        self.assertEqual(self.intervals(self.derive([0,8,17],requested_fps=120,playback_fps=25)),[F('192/5'),F('216/5')])
    def test_speed_up(self):
        self.assertEqual(self.intervals(self.derive([0,5,10],playback_fps=400)),[F('5/2')]*2)
    def test_one_frame(self):
        for timing in ('pts','average','auto'):
            r=self.derive([12],timing=timing);self.assertEqual(r['rows'][0]['playback_timestamp_ms'],'0')
            self.assertIsNone(r['rows'][0]['playback_interval_ms']);self.assertEqual(r['intervals'],0)
        r=derive_timeline(pts=None,frames=1,span_ms=0,requested_fps=200)
        self.assertEqual(r['playback_first_to_last_ms'],'0')
    def test_equal_pts_preserved(self):
        r=self.derive([0,5,5,10]);self.assertEqual(self.intervals(r),[40,0,40])
        self.assertEqual(r['duplicate_source_intervals'],1)
    def test_long_fractional_mapping_has_no_added_rounding_drift(self):
        r=self.derive([F(i*25,3) for i in range(10001)],requested_fps=120,playback_fps='30000/1001')
        self.assertEqual(F(r['rows'][-1]['playback_timestamp_ms']),F(10000*1001,30))
    def test_invalid_parameters_and_missing_span(self):
        for fps in (0,-1,'NaN','inf'):
            with self.assertRaises(ValueError):self.derive([0,5],playback_fps=fps)
        with self.assertRaises(ValueError):derive_timeline(pts=None,frames=3,requested_fps=200)
        with self.assertRaises(ValueError):derive_timeline(pts=[],frames=0,requested_fps=200)
        with self.assertRaises(ValueError):self.derive([0,5],timing='unknown')


class RecordingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.video=Path(self.tmp.name)/'record.mkv';self.video.write_bytes(b'fixture')
        self.meta={'session_status':'completed','capture_context':{'requested_mode':[64,48,'MJPG',200]},'pts':{'frames':5}}
        self.metadata=self.video.with_suffix('.json');self.save()
        self.sidecar=self.video.with_suffix('.pts');self.sidecar.write_text('# timecode format v2\n0\n5\n10\n20\n25\n')
    def save(self):self.metadata.write_text(json.dumps(self.meta))
    def probe(self,path):return dict(pts_ms=[F(x) for x in (0,5,10,20,25)],frames=5,span_ms=F(25),time_base='1/1000')
    def run_record(self,**kw):return recording_timeline(self.video,probe=self.probe,**kw)
    def test_completed_input_and_unchanged_sources(self):
        before=[hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.video,self.metadata,self.sidecar)]
        self.assertTrue(self.run_record()['committed_input'])
        self.assertEqual(before,[hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.video,self.metadata,self.sidecar)])
    def test_failed_uncommitted_rejected_and_override_marked(self):
        for status in ('failed','arming','finalizing'):
            self.meta['session_status']=status;self.save()
            with self.assertRaisesRegex(ValueError,'not a published'):self.run_record()
        r=self.run_record(allow_uncommitted=True);self.assertFalse(r['committed_input']);self.assertTrue(r['publication_warning'])
        self.metadata.unlink()
        with self.assertRaises(ValueError):self.run_record()
    def test_evidence_names_rejected(self):
        for suffix in ('.live.mkv','.candidate.mkv'):
            evidence=self.video.with_suffix(suffix);evidence.write_bytes(b'fixture')
            evidence.with_suffix('.json').write_text(json.dumps(self.meta))
            with self.assertRaises(ValueError):recording_timeline(evidence,probe=self.probe)
    def test_missing_pts_falls_back_to_actual_packet_span(self):
        self.sidecar.unlink();r=self.run_record()
        self.assertEqual(r['timing_selected'],'average');self.assertTrue(r['fallback_reason'])
        self.assertEqual(r['duration_source'],'ffprobe-final-video-packet-first-to-last-PTS')
        self.assertEqual(r['average_interval_ms'],'25/4')
        with self.assertRaises(ValueError):self.run_record(timing='pts')
    def test_invalid_syntax_header_negative_count_and_stale_sidecar(self):
        for content in ('bad\n0\n5\n','# timecode format v2\n0\nbad\n','# timecode format v2\n0\n-1\n10\n20\n25\n',
                        '# timecode format v2\n0\n5\n','# timecode format v2\n0\n5\n10\n15\n20\n'):
            self.sidecar.write_text(content);self.assertEqual(self.run_record()['timing_selected'],'average')
            with self.assertRaises(ValueError):self.run_record(timing='pts')
    def test_final_json_count_conflict_is_hard_error(self):
        self.meta['pts']['frames']=4;self.save()
        with self.assertRaisesRegex(ValueError,'JSON/video frame count'):self.run_record()
    def test_existing_v01_metadata_supported(self):
        self.meta={'session':{'status':'completed'},'capture':{'fixed_mode':[64,48,'MJPG',200]},'recording_result':{'error':None}}
        self.save();self.assertEqual(self.run_record()['requested_capture_fps'],'200')
    def test_completed_with_error_rejected(self):
        self.meta['error']='unexpected failure';self.save()
        with self.assertRaises(ValueError):self.run_record()
    def test_pts_parser_rejects_nonfinite(self):
        self.sidecar.write_text('# timecode format v2\nNaN\n')
        with self.assertRaises(ValueError):read_pts(self.sidecar)


class CliIntegrationTests(unittest.TestCase):
    def test_real_ffv1_probe_cli_output_and_source_preservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            video=Path(tmp)/'small.mkv'
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=size=32x32:rate=200',
                            '-frames:v','5','-c:v','ffv1','-level','3',str(video)],check=True)
            video.with_suffix('.json').write_text(json.dumps({'session_status':'completed','capture_context':{'requested_mode':[32,32,'MJPG',200]}}))
            video.with_suffix('.pts').write_text('# timecode format v2\n0\n5\n10\n15\n20\n')
            paths=[video,video.with_suffix('.json'),video.with_suffix('.pts')]
            hashes=[hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]
            with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([str(video),'--playback-fps','25']),0)
                self.assertEqual(main([str(video)]),1)  # no clobber
            output=json.loads(video.with_suffix('.playback.json').read_text())
            self.assertEqual([row['playback_interval_ms'] for row in output['rows'][:-1]],['40']*4)
            self.assertEqual(hashes,[hashlib.sha256(p.read_bytes()).hexdigest() for p in paths])
    def test_cli_cannot_target_source(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):main(['/tmp/example.mkv','--output','/tmp/example.pts'])


class PlaybackPtsTests(unittest.TestCase):
    def serialize(self,pts,**kwargs):
        from vrecorder.playback import playback_pts_bytes
        timeline=derive_timeline(pts=pts,frames=len(pts),requested_fps=200,**kwargs)
        text=playback_pts_bytes(timeline).decode('ascii');self.assertEqual(text.splitlines()[0],'# timecode format v2')
        return timeline,[F(x) for x in text.splitlines()[1:]]
    def test_pts_preserves_gap_and_matches_json(self):
        timeline,values=self.serialize([0,5,10,20,25])
        self.assertEqual(values,[F(r['playback_timestamp_ms']) for r in timeline['rows']])
        self.assertEqual([b-a for a,b in zip(values,values[1:])],[40,40,80,40])
    def test_average_uniform_intervals_and_json_match(self):
        timeline,values=self.serialize([0,5,10,20,25],timing='average')
        self.assertEqual(values,[F(r['playback_timestamp_ms']) for r in timeline['rows']])
        self.assertEqual([b-a for a,b in zip(values,values[1:])],[50]*4)
    def test_fractional_json_is_rounded_only_at_serialization(self):
        timeline,values=self.serialize([F(i,3) for i in range(1001)],playback_fps=300,timing='average')
        self.assertEqual(timeline['rows'][1]['playback_timestamp_ms'],'2/9')
        for row,value in zip(timeline['rows'],values):
            self.assertLessEqual(abs(value-F(row['playback_timestamp_ms'])),F(1,2_000_000))
        self.assertEqual(values[-1],F('222.222222'))
    def test_half_even_ties_and_large_values(self):
        from vrecorder.playback import playback_pts_bytes
        stamps=['0','1/2000000','3/2000000','5/2000000','1000000000000000000000000/3']
        timeline={'frames':len(stamps),'rows':[{'playback_timestamp_ms':x} for x in stamps]}
        lines=playback_pts_bytes(timeline).decode().splitlines()[1:]
        self.assertEqual(lines[:4],['0.000000','0.000000','0.000002','0.000002'])
        self.assertLessEqual(abs(F(lines[-1])-F(stamps[-1])),F(1,2_000_000))
    def test_one_frame_and_duplicate_pts(self):
        self.assertEqual(self.serialize([0])[1],[0])
        self.assertEqual(self.serialize([0,5,5,10])[1],[0,40,40,80])
    def test_cli_optional_pts_and_original_preservation(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            video=Path(tmp)/'clip.mkv';pts=video.with_suffix('.pts');pts.write_text('original')
            timeline=derive_timeline(pts=[0,5,10,20,25],frames=5,requested_fps=200)
            timeline['publication_warning']=None
            with patch('vrecorder.playback_cli.recording_timeline',return_value=timeline),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(video),'--write-pts']),0)
            result=json.loads(video.with_suffix('.playback.json').read_text())
            actual=[F(x) for x in video.with_suffix('.playback.pts').read_text().splitlines()[1:]]
            self.assertEqual(actual,[F(row['playback_timestamp_ms']) for row in result['rows']])
            self.assertEqual(pts.read_text(),'original');self.assertEqual(result['playback_pts_serialization']['decimal_places'],6)
    def test_cli_custom_pts_no_clobber_and_source_path_guard(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            video=Path(tmp)/'clip.mkv';custom=Path(tmp)/'custom.pts';custom.write_text('existing')
            with patch('vrecorder.playback_cli.recording_timeline') as reader,contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main([str(video),'--pts-output',str(custom)]),1);reader.assert_not_called()
                with self.assertRaises(SystemExit):main([str(video),'--pts-output',str(video.with_suffix('.pts'))])
            self.assertEqual(custom.read_text(),'existing');self.assertFalse(video.with_suffix('.playback.json').exists())
