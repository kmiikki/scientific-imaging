#!/usr/bin/env python3
"""Persistent single-owner capture and transactional per-clip recording."""
from __future__ import annotations
import argparse
from collections import deque
from copy import deepcopy
import json
import math
import multiprocessing as mp
import os
from pathlib import Path
import select
import shlex
import signal
import struct
import subprocess
import sys
import threading
import time

from .preview import GuiStop,LatestFrame,RawReader,gui_worker,dimensions,rss_kib,descendants
from . import __version__
from .runtime import extract_pts
from .finalization import validate_candidate,IntegrityFailure
from .integrity import CorruptionPolicy,policy_from_args,add_policy_arguments,WARNINGS,aggregate_status
from .pts_disk import analyze_disk
from capture_common.files import atomic_bytes,json_bytes

def snapshot(argv,path):
    try:
        result=subprocess.run(argv,capture_output=True,text=True,timeout=10)
        text=result.stdout+result.stderr
    except (OSError,subprocess.SubprocessError) as exc:text=str(exc)+'\n'
    try:path.write_text(text)
    except OSError:pass

BRIDGE=Path(__file__).resolve().parent/'native'/'packet_bridge'
INFO=struct.Struct('<20i');FRAME=struct.Struct('<IIqqq');MAX_PACKET=32*1024*1024


def read_exact(stream,size,eof_ok=False):
    data=bytearray()
    while len(data)<size:
        part=stream.read(size-len(data))
        if not part:
            if not data and eof_ok:return None
            raise EOFError('truncated packet protocol')
        data.extend(part)
    return bytes(data)


class BudgetQueue:
    def __init__(self,max_bytes=16*1024*1024,max_packets=64):
        self.max_bytes=max_bytes;self.max_packets=max_packets;self.bytes=0
        self.peak_bytes=0;self.peak_packets=0;self.items=deque();self.cv=threading.Condition();self.closed=False
    def put(self,item):
        with self.cv:
            if self.closed:raise BrokenPipeError('record queue closed')
            if self.bytes+len(item)>self.max_bytes or len(self.items)>=self.max_packets:raise BufferError('record queue capacity exceeded; recording failed, no silent drops')
            self.items.append(item);self.bytes+=len(item)
            self.peak_bytes=max(self.peak_bytes,self.bytes);self.peak_packets=max(self.peak_packets,len(self.items));self.cv.notify()
    def get(self):
        with self.cv:
            while not self.items and not self.closed:self.cv.wait(.1)
            if not self.items:return None
            item=self.items.popleft();self.bytes-=len(item);return item
    def close(self,abort=False):
        with self.cv:
            self.closed=True
            if abort:self.items.clear();self.bytes=0
            self.cv.notify_all()


from .spatial import Spatial,SharedView,crop_filter,add_spatial_arguments
from .transitions import TransitionEngine
from .program import Program,numeric


class MuxWorker:
    def __init__(self,path,header,*,fail_after=0,byte_limit=0,spatial=None):
        self.log=self.result=self.feeder=self.process=None
        try:self._initialize(path,header,fail_after=fail_after,byte_limit=byte_limit,spatial=spatial)
        except BaseException:
            for child in (self.process,self.feeder):
                if child is None:continue
                if child.poll() is None:child.kill()
                child.wait(timeout=2)
                for stream in (child.stdin,child.stdout):
                    if stream:stream.close()
            for handle in (self.log,self.result):
                if handle:handle.close()
            raise
    def _initialize(self,path,header,*,fail_after,byte_limit,spatial):
        self.queue=BudgetQueue();self.error=None;self.done=threading.Event();self.path=path;self.output_path=path.with_suffix('.live.mkv')
        self.log=path.with_suffix('.mux.log').open('xb');self.result=path.with_suffix('.mux-result.json').open('xb')
        self.feeder=None
        codec=INFO.unpack(header[:INFO.size])[2]
        if codec==7 or crop_filter(spatial):  # AV_CODEC_ID_MJPEG; same-host libav ABI checked in tests.
            self.feeder=subprocess.Popen([str(BRIDGE),'mux','pipe:1',str(fail_after),str(byte_limit)],stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE,stderr=self.log,start_new_session=True)
            encoder=['ffmpeg','-hide_banner','-n','-loglevel','error','-copyts','-start_at_zero',
                '-i','pipe:0','-map','0:v:0','-an','-c:v','ffv1','-level','3','-fps_mode','passthrough',
                '-enc_time_base','1:1000000','-live','1','-cluster_size_limit','1048576','-cluster_time_limit','1000',
                '-f','matroska',str(self.output_path)]
            if crop_filter(spatial):
                position=encoder.index('-c:v');encoder[position:position]=['-vf',crop_filter(spatial)]
            if byte_limit:encoder=['prlimit',f'--fsize={byte_limit}','--']+encoder
            self.process=subprocess.Popen(encoder,stdin=self.feeder.stdout,stdout=self.result,stderr=self.log,start_new_session=True)
            self.feeder.stdout.close()
        else:
            self.process=subprocess.Popen([str(BRIDGE),'mux',str(self.output_path),str(fail_after),str(byte_limit)],stdin=subprocess.PIPE,
                                          stdout=self.result,stderr=self.log,start_new_session=True)
        self.input=self.feeder.stdin if self.feeder else self.process.stdin
        os.set_blocking(self.input.fileno(),False)
        self.queue.put(header)
        self.thread=threading.Thread(target=self._send,daemon=True);self.thread.start()
    def _send(self):
        try:
            while (item:=self.queue.get()) is not None:
                offset=0;deadline=time.monotonic()+2
                while offset<len(item):
                    if time.monotonic()>deadline:raise TimeoutError('muxer pipe stalled >2 s')
                    if self.process.poll() is not None:raise BrokenPipeError(f'muxer exited {self.process.returncode}')
                    if self.feeder and self.feeder.poll() is not None:raise BrokenPipeError('MJPEG feeder exited')
                    if select.select([], [self.input.fileno()], [], .05)[1]:
                        try:offset+=os.write(self.input.fileno(),item[offset:])
                        except BlockingIOError:continue
        except Exception as exc:
            self.error=str(exc) or type(exc).__name__;self.queue.close(abort=True)
        finally:
            self.input.close();self.done.set()
    def finish(self,abort=False):
        self.queue.close(abort=abort);self.thread.join(3)
        if self.thread.is_alive():
            self.error=self.error or 'sender did not stop';self.process.terminate();self.thread.join(1)
        if self.feeder:
            try:self.feeder.wait(timeout=3)
            except subprocess.TimeoutExpired:self.feeder.kill();self.feeder.wait(timeout=2);self.error=self.error or 'feeder timeout'
            if self.feeder.returncode:self.error=self.error or 'feeder failed'
        try:self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.error=self.error or 'muxer finalization timeout';self.process.kill();self.process.wait(timeout=2)
        if self.thread.is_alive():raise RuntimeError('sender thread survived termination')
        self.log.close();self.result.close()
        if self.process.returncode:self.error=self.error or f'muxer exited {self.process.returncode}'
        return self.error


def create_storage_worker(path,header,*,factory=None,fail_after=0,byte_limit=0,spatial=None):
    """Internal storage boundary. No CLI selects an experimental factory.

    RecordGate always uses the original default. Development harnesses may
    explicitly pass ExperimentalStorageFactory with an exact v3 contract;
    that adapter has its own private-only lifecycle, never _finalize publish.
    """
    if factory is None:
        return MuxWorker(path,header,fail_after=fail_after,byte_limit=byte_limit,spatial=spatial)
    from .storage import ExperimentalStorageFactory
    if not isinstance(factory,ExperimentalStorageFactory):
        raise TypeError('explicit ExperimentalStorageFactory required')
    return factory(path,header,fail_after=fail_after,byte_limit=byte_limit,spatial=spatial)


from .readiness import Readiness,add_readiness_arguments


class RecordGate:
    """Short lock fences packet selection; mux/finalization never holds it."""
    def __init__(self,directory,event):
        self.directory=directory;self.event_callback=event;self.diagnostic_errors=[];self.lock=threading.RLock()
        self.state='CLOSED';self.header=None;self.active=None;self.worker=None
        self.count=0;self.records=[];self.finalizer=None;self.owner_error=None
        self.context={};self.storage_factory=None;self.storage_ready=None;self.source_alive=None;self.readiness=None;self.spatial_snapshot=None;self.transition_context={}
        self.camera_program_context=None
        self.worker_factory=None;self.crc_checker=None  # Explicit platform seams; USB defaults unchanged.
        self.analysis=True;self.finalize_timeout=180;self.max_record_seconds=3600;self.integrity_policy=CorruptionPolicy();self.fps=None
    def event(self,kind,**detail):
        try:self.event_callback(kind,**detail)
        except Exception as exc:
            if len(self.diagnostic_errors)<8:self.diagnostic_errors.append(str(exc))
    def source_failed(self,message):
        with self.lock:
            self.owner_error=self.owner_error or message
            if self.active:
                if self.storage_factory is not None and self.state=='FINALIZING':
                    # stop() fenced the selected measurement under this lock.
                    # A later preview failure remains a session failure, outside
                    # that immutable period; never race a published commit JSON.
                    self.event('source_failed_after_record_stop',error=self.owner_error)
                    return
                self.active[1].setdefault('error',self.owner_error)
                self.active[1]['stop_reason']='capture-source-failure'
                if self.state in ('ARMING','RECORDING'):self.fail(self.owner_error)
            else:self.transition('FAILED',error=self.owner_error)
    def transition(self,state,**detail):
        old=self.state;self.state=state;self.event('state',old=old,new=state,**detail)
    def opened(self):
        with self.lock:
            if self.state!='CLOSED':raise RuntimeError('session already open')
            self.transition('OPEN_PREVIEW')
    def start(self,name,*,fail_after=0,byte_limit=0):
        with self.lock:
            if self.state!='OPEN_PREVIEW':raise RuntimeError('start requires OPEN_PREVIEW')
            if self.storage_ready is not None:self.storage_ready()
            readiness=self.readiness.require_ready() if self.readiness is not None else None
            if len(self.records)>=128:raise RuntimeError('session limit: 128 recordings')
            if Path(name).name!=name or not name or name in ('.','..'):raise ValueError('recording name must be a basename')
            if self.storage_factory is not None:
                import re
                if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}',name):raise ValueError('v3 publication requires an ASCII basename of 1..120 characters')
                if fail_after or byte_limit:raise ValueError('legacy fault options are unsupported by v3')
                if (self.directory/('.'+name+'.experimental')).exists() or (self.directory/('.'+name+'.publication')).exists():raise FileExistsError('v3 private/publication evidence already exists for '+name)
            path=self.directory/(name+'.mkv')
            for suffix in ('.mkv','.live.mkv','.candidate.mkv','.pts','.json','.pending.json','.mux.log','.mux-result.json'):
                if path.with_suffix(suffix).exists():raise FileExistsError(str(path.with_suffix(suffix)))
            # Reserve metadata exclusively before accepting start. C mux owns only its new output.
            doc={'application':'vrecorder-usb','version':__version__,'name':name,'session_status':'arming','started_epoch_s':time.time(),
                 'timestamp_semantics':'finalized FFV1/MKV video packet PTS relative to first recorded packet; not sensor exposure start',
                 'fail_after':fail_after,'file_byte_limit':byte_limit,'accepted_packets':0}
            doc['storage_backend']='experimental-v3' if self.storage_factory is not None else 'legacy'
            doc['capture_context']=deepcopy(self.context)
            if self.camera_program_context is not None:doc['camera_program']=deepcopy(self.camera_program_context)
            if readiness is not None:doc['readiness']=readiness
            if self.spatial_snapshot is not None:doc['spatial']=self.spatial_snapshot()
            doc['transition']=deepcopy(self.transition_context);doc['started_by']='camera-program' if self.camera_program_context is not None else doc['transition'].get('source','initial')
            doc['source_fps_requested']=self.fps;doc['source_fps_verified']=self.context.get('observed',{}).get('stream',{}).get('fps',self.fps)
            atomic_bytes(path.with_suffix('.pending.json'),json_bytes({'name':name,'uncommitted':True}))
            self.active=(path,doc);self.worker=None;self.transition('ARMING',name=name)
    def packet(self,raw,frame,observed_ns=None):
        with self.lock:
            self.count+=1
            if self.state=='ARMING' and frame[1]&1:
                path,doc=self.active
                try:
                    self.worker=(self.worker_factory or create_storage_worker)(path,self.header,**({'factory':self.storage_factory} if self.storage_factory is not None else {}),fail_after=doc['fail_after'],byte_limit=doc['file_byte_limit'],spatial=doc.get('spatial'))
                    doc['first_owner_packet_index']=self.count;doc['first_owner_pts']=frame[2]
                    doc['first_is_keyframe']=True;doc['recording_began_epoch_s']=time.time()
                    doc['recording_began_monotonic_s']=time.monotonic()
                    if doc.get('transition'):doc['transition']['new_clip_first_packet_monotonic_s']=doc['recording_began_monotonic_s']
                    self.transition('RECORDING',name=doc['name'])
                except Exception as exc:self.fail(str(exc) or type(exc).__name__);return
            if self.state=='RECORDING':
                try:
                    if self.worker.error:raise RuntimeError(self.worker.error)
                    if self.storage_factory is None:self.worker.queue.put(raw)
                    else:self.worker.enqueue(raw,observed_ns or time.monotonic_ns())
                    self.active[1]['accepted_packets']+=1;self.active[1]['last_owner_pts']=frame[2]
                except Exception as exc:self.fail(str(exc) or type(exc).__name__)
    def fail(self,message):
        # Called under gate lock; finalizer is separate so capture demux still drains.
        if self.active is None or self.state=='FINALIZING':return
        self.active[1].setdefault('error',message);self.transition('FINALIZING',failed=True,error=message)
        if self.worker:self.worker.queue.close(abort=True)
        self.finalizer=threading.Thread(target=self._finalize,args=(True,),daemon=True);self.finalizer.start()
    def check(self):
        with self.lock:
            if self.state=='RECORDING' and (self.worker.error or (self.worker.process is not None and self.worker.process.poll() is not None)):
                self.fail(self.worker.error or f'muxer exited {self.worker.process.returncode}')
            if self.state=='RECORDING' and time.time()-self.active[1]['recording_began_epoch_s']>self.max_record_seconds:
                self.fail('maximum recording duration exceeded')
    def stop(self):
        with self.lock:
            if self.state=='FINALIZING':thread=self.finalizer
            elif self.state in ('ARMING','RECORDING'):
                if self.storage_factory is not None:
                    from .le_startup import clock_sample
                    self.active[1]['owner_period_at_stop']=dict(normal_stop=self.state=='RECORDING',source_alive=bool(self.source_alive and self.source_alive()),source_error=self.owner_error,monotonic_ns=time.monotonic_ns(),clock=clock_sample())
                self.transition('FINALIZING')
                if self.worker:self.worker.queue.close()
                thread=threading.Thread(target=self._finalize,args=(False,),daemon=True);self.finalizer=thread;thread.start()
            elif self.state=='OPEN_PREVIEW':return None
            else:raise RuntimeError('stop requires open session')
        thread.join(self.finalize_timeout+30)
        if thread.is_alive():
            self.source_failed('record finalization deadline exceeded')
            raise TimeoutError('record finalization deadline exceeded')
        return self.records[-1] if self.records else None
    def _finalize(self,abort):
        if self.storage_factory is not None:return self._finalize_v3(abort)
        path,doc=self.active;worker=self.worker
        if abort:
            doc.setdefault('error', 'recording aborted')
        live=path.with_suffix('.live.mkv');candidate=path.with_suffix('.candidate.mkv')
        candidate_pts=path.with_suffix('.candidate.pts')
        doc['files']={'live':str(live),'candidate':str(candidate),'published':None}
        deadline=time.monotonic()+self.finalize_timeout
        def remaining():
            value=deadline-time.monotonic()
            if value<=0:raise TimeoutError('total recording finalization deadline exceeded')
            return value
        try:
            if worker:
                error=worker.finish(abort=abort)
                if error:doc['error']=doc.get('error') or error
                doc['muxer_returncode']=worker.process.returncode
                doc['queue_peak_bytes']=worker.queue.peak_bytes;doc['queue_peak_packets']=worker.queue.peak_packets
                if not live.exists():raise ValueError('muxer produced no live file')
                doc['live_bytes']=live.stat().st_size
                if not doc.get('error'):
                    with path.with_suffix('.index.log').open('xb') as errors:
                        subprocess.run(['ffmpeg','-hide_banner','-n','-v','error','-copyts','-i',str(live),
                            '-map','0:v:0','-c:v','copy','-cues_to_front','1','-f','matroska',str(candidate)],
                            stdout=subprocess.DEVNULL,stderr=errors,check=True,timeout=remaining())
                    if path.with_suffix('.index.log').stat().st_size:raise ValueError('remux emitted errors')
                    doc['integrity']=validate_candidate(live,candidate,expected_packets=doc['accepted_packets'],
                                                       checker=self.crc_checker or BRIDGE.with_name('ffv1_crc'),remaining=remaining,policy=self.integrity_policy,fps=self.fps)
                    doc['packet_crc']=doc['integrity']['candidate_crc'];doc['remux_pts_identical']=True
                    if 'spatial' in doc:
                        geometry=subprocess.run(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=width,height','-of','json',str(candidate)],capture_output=True,text=True,check=True,timeout=remaining())
                        if geometry.stderr:raise ValueError('geometry probe emitted errors')
                        stream=json.loads(geometry.stdout)['streams'][0]
                        if (stream['width'],stream['height'])!=(doc['spatial']['recorded_width'],doc['spatial']['recorded_height']):raise ValueError('recorded spatial geometry mismatch')
                    doc['pts']=extract_pts(candidate,candidate_pts,probe_timeout=remaining())
                    if doc['pts']['frames']!=doc['accepted_packets']:raise ValueError('sidecar packet count mismatch')
                    if self.analysis:
                        doc['pts_analysis']=analyze_disk(candidate_pts,path.with_suffix('.histogram.png'),deadline=deadline)
                        if doc['integrity']['clean']:
                            with path.with_suffix('.decode.log').open('xb') as errors:
                                r=subprocess.run(['ffmpeg','-v','error','-threads','1','-i',str(candidate),'-fps_mode','passthrough',
                                    '-enc_time_base','1:1000000','-f','null','-'],stderr=errors,
                                    stdout=subprocess.DEVNULL,timeout=remaining())
                            doc['decode_check_returncode']=r.returncode
                            if r.returncode or path.with_suffix('.decode.log').stat().st_size:raise ValueError('decode validation failed')
                        else:doc['decode_analysis_note']='optional strict pixel decode skipped for known integrity-warning recording; packets/timeline retained'
                doc['session_status']='failed' if doc.get('error') else WARNINGS if doc['integrity']['status']==WARNINGS else 'completed'
            else:doc['session_status']='failed' if doc.get('error') else 'cancelled-before-first-keyframe'
        except Exception as exc:
            if isinstance(exc,IntegrityFailure):doc['integrity']=exc.report
            doc.update(session_status='failed',error=doc.get('error') or str(exc))
            doc.setdefault('integrity',{}).update(structural_ok=False,publication_allowed=False,passed=False)
        finally:
            # Prepare outside the gate lock so a supervisor/EOF can still veto the commit.
            metadata = path.with_suffix('.json')
            prepared = path.parent / ('.' + path.stem + '.candidate.json')
            integrity = doc.setdefault('integrity', {})
            integrity.setdefault('structural_ok', None)
            integrity['publication_performed'] = False
            moved = []
            prepared_here = False
            commit_error = None
            commit_stage = 'video/PTS'

            def restore_candidates():
                while moved:
                    public, private = moved.pop()
                    try:
                        os.replace(public, private)
                    except OSError as exc:
                        doc.setdefault('rollback_errors', []).append(str(exc))
                if not path.exists():
                    doc['files']['published'] = None

            try:
                if doc['session_status'] in ('completed', WARNINGS):
                    os.replace(candidate, path)
                    moved.append((path, candidate))
                    os.replace(candidate_pts, path.with_suffix('.pts'))
                    moved.append((path.with_suffix('.pts'), candidate_pts))
                    doc['files']['published'] = str(path)
                    integrity['final_sha256'] = integrity['candidate_sha256']
                    integrity['final_hash_basis'] = 'atomic rename of candidate bytes; no payload mutation'
                    doc.update(standalone_indexed=True, output_bytes=path.stat().st_size)
                    commit_stage = 'metadata'
                    integrity['publication_performed'] = True
                    doc.update(integrity_status=integrity['status'], finalized_epoch_s=time.time())
                    atomic_bytes(prepared, json_bytes(doc))
                    prepared_here = True
            except Exception as exc:
                commit_error = exc

            with self.lock:
                try:
                    if commit_error is not None:
                        raise commit_error
                    if prepared_here and self.source_alive and not self.source_alive():
                        self.source_failed('capture owner/demux exited before publication')
                    if self.owner_error:
                        doc.setdefault('error', self.owner_error)
                        doc.update(session_status='failed', stop_reason='capture-source-failure')
                    commit_stage = 'metadata'
                    if doc['session_status'] in ('completed', WARNINGS):
                        # This exclusive link is the success commit. No slow flush under the lock.
                        os.link(prepared, metadata)
                    else:
                        restore_candidates()
                        if doc['session_status'] == 'failed':
                            integrity.update(status='failed', publication_allowed=False, passed=False)
                        integrity['publication_performed'] = False
                        doc.update(integrity_status=integrity.get('status', 'not_checked'), finalized_epoch_s=time.time())
                        atomic_bytes(metadata, json_bytes(doc))
                    try:path.with_suffix('.pending.json').unlink(missing_ok=True)
                    except OSError as exc:self.event('reservation_cleanup_error',error=str(exc))
                except Exception as exc:
                    doc.update(session_status='failed', error=doc.get('error') or str(exc),
                               commit_error=str(exc), integrity_status='failed')
                    integrity.update(status='failed', publication_performed=False, publication_allowed=False, passed=False)
                    if commit_stage == 'metadata':
                        doc['metadata_write_error'] = str(exc)
                    restore_candidates()
                finally:
                    if prepared_here:
                        try:prepared.unlink()
                        except OSError as exc:self.event('candidate_metadata_cleanup_error',error=str(exc))
                    self.records.append(doc);self.active=None;self.worker=None
                    self.transition('OPEN_PREVIEW' if not self.owner_error else 'FAILED')
                    self.event('record_finalized',name=doc['name'],status=doc['session_status'],
                               publication_performed=integrity['publication_performed'],corrupt_frames=integrity.get('corrupt_frames'),
                               corrupt_fraction=integrity.get('corrupt_fraction'),threshold_exceedances=integrity.get('threshold_exceedances',[]))

    def _finalize_v3(self,abort):
        path,doc=self.active;worker=self.worker
        try:
            if worker is None:
                doc['session_status']='failed' if abort else 'cancelled-before-first-keyframe'
                doc['integrity_status']='not_checked';return
            error=worker.finish(abort=abort)
            if abort or error:raise RuntimeError(doc.get('error') or error or 'recording aborted')
            doc.update(session_status='validated-private',queue_peak_bytes=worker.queue.peak_bytes,queue_peak_packets=worker.queue.peak_packets)
            result=worker.finalize(doc)
            published=json.loads(path.with_suffix('.json').read_text())
            doc.clear();doc.update(published,integrity_status='clean',publication_ack=result['publication'],v3_timings=result['metrics'])
            doc['integrity'].update(publication_performed=True,final_sha256=doc['artifacts']['video']['sha256'])
        except Exception as exc:
            doc.setdefault('error', str(exc))
            doc.update(session_status='failed',integrity_status='failed')
            if worker and worker.adapter:worker.adapter.close()
            if worker:
                failure=worker.output.directory/'recordgate.failure.json'
                try:
                    with failure.open('x') as out:json.dump(doc,out,indent=2)
                except OSError:pass
        finally:
            with self.lock:
                self.records.append(doc);self.active=None;self.worker=None
                self.transition('OPEN_PREVIEW' if not self.owner_error else 'FAILED')
                self.event('record_finalized',name=doc['name'],status=doc['session_status'],storage_backend='experimental-v3',error=doc.get('error'))


def capture_command(args,fd,preview_fd=None,motion_fd=None):
    from .preview import command
    fake=argparse.Namespace(width=args.width,height=args.height,fps=args.fps,device=args.device,synthetic=args.synthetic,duration=999999,
                            preview_fps=args.preview_fps,preview_order=args.preview_order,source_preview=True,input_format=getattr(args,'input_format','mjpeg'))
    argv=command(fake,args.output,preview_fd)
    # Replace persistent recorder MKV with NUT; remove both finite-output -t options.
    start=argv.index('-f',argv.index('-enc_time_base'))
    argv[start+1]=args.transport;argv[start+2]=f'pipe:{fd}'
    # Persistent transport must not accumulate a duration-sized seek index.
    argv[start:start]=(['-write_index','0','-syncpoints','none','-f_strict','experimental'] if args.transport=='nut' else
                       ['-live','1','-cluster_size_limit','1048576','-cluster_time_limit','1000'])
    if args.record_input=='mjpeg':
        i=argv.index('-c:v');argv[i+1]='copy'
        if args.synthetic:argv[i+1]='mjpeg';argv[i+2:i+2]=['-q:v','3','-pix_fmt','yuvj422p']
        i=argv.index('-level');del argv[i:i+2]
        i=argv.index('-enc_time_base');del argv[i:i+2]
        argv[argv.index('-map')+1]='0:v:0'
        if preview_fd is not None:
            i=argv.index('-filter_complex');graph=argv[i+1].split(';')[1].replace('[p]','[0:v:0]',1);argv[i+1]=graph
    if getattr(args,'storage_backend','legacy')=='experimental-v3':
        i=argv.index('-c:v')
        if args.record_input=='ffv1':argv[i:i]=['-pix_fmt','yuv422p']
        elif args.synthetic:argv[i:i]=['-enc_time_base','1:1000000']
    if motion_fd is not None:
        fps=max(float(c.analysis_fps) for c in args.motion_resources.values())
        early=f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{1/fps:.12g})'"
        branch=early+',format=gray[motion]'
        if '-filter_complex' in argv:
            gi=argv.index('-filter_complex')+1;graph=argv[gi]
            if args.record_input=='mjpeg':
                graph='[0:v:0]split=2[p][m];'+graph.replace('[0:v:0]','[p]',1)+';[m]'+branch
            else:graph=graph.replace('split=2[record][p]','split=3[record][p][m]')+';[m]'+branch
            argv[gi]=graph
        elif args.record_input=='mjpeg':
            argv+=['-filter_complex','[0:v:0]'+branch]
        else:
            argv[argv.index('-map')+1]='[record]'
            argv+=['-filter_complex','[0:v:0]split=2[record][m];[m]'+branch]
        destination=("[onfail=ignore:use_fifo=1:f=rawvideo:"
                     "fifo_options=queue_size=2\\\\:drop_pkts_on_overflow=1]"
                     f"pipe:{motion_fd}|[f=null:use_fifo=0]discard")
        argv+=['-map','[motion]','-an','-c:v','rawvideo','-pix_fmt','gray',
               '-fps_mode','passthrough','-f','tee',destination]
    while '-t' in argv:
        i=argv.index('-t');del argv[i:i+2]
    return argv


class Session:
    def __init__(self,args):
        from .storage_camera import configure_backend
        storage_factory=configure_backend(args)
        from camera_shared.motion import load_resources
        from .motion import MotionWorker
        resources=getattr(args,'motion_resources',None)
        if resources is None:resources=load_resources(args.motion_detectors) if getattr(args,'motion_detectors',None) else {}
        for config in resources.values():config.validate_geometry(args.width,args.height)
        args.motion_resources=resources
        self.motion=MotionWorker(resources,clock=lambda:self.camera_program.clock()) if resources else None
        self.motion_reader=None;self.motion_reader_thread=None
        self.motion_stop=threading.Event()
        self.spatial=Spatial(args.width,args.height,getattr(args,'roi_config',None) or args.roi_file,args.recording_mode,args.preview_mode)
        self.view=SharedView(mp.get_context('spawn'));self.view.update(self.spatial)
        from camera_shared.preview_controls import dimensions
        initial=self.spatial.summary()
        dimensions(initial['preview_width_before_scaling'],initial['preview_height_before_scaling'],getattr(args,'preview_width',640))
        self.args=args;self.directory=args.output.resolve();self.directory.mkdir(parents=True,exist_ok=False)
        self.events=self.directory.joinpath('events.jsonl').open('x');self.memory=self.directory.joinpath('memory.jsonl').open('x')
        self.event_lock=threading.Lock()
        self.origin=time.monotonic();self.gate=RecordGate(self.directory,self.event)
        self.gate.storage_factory=storage_factory;self.gate.source_alive=lambda:self.process is not None and self.bridge is not None and self.process.poll() is None and self.bridge.poll() is None
        self.cadence=None;self.cadence_evidence=None
        if storage_factory is not None:
            from .le_startup import Stability
            self.cadence=Stability(args.fps);self.gate.storage_ready=self.require_v3_ready
        self.gate.analysis=args.analysis=='on';self.gate.finalize_timeout=args.finalize_timeout
        self.gate.integrity_policy=policy_from_args(args);self.gate.fps=args.fps
        self.readiness=Readiness(args.startup_warmup_seconds,args.control_settle_seconds,args.mode_settle_frames)
        self.gate.readiness=self.readiness;self.gate.spatial_snapshot=self.spatial.summary
        self.controlled_stop=False;self.mode_token=None;self.owner_generation=1;self.available_fps=None
        self.engine=TransitionEngine(self.validate_transition,self.apply_transition,self.current_state,self.event)
        self.program=Program(self.engine,self.event)
        self.stop=threading.Event();self.ready=threading.Event();self.process=None;self.bridge=None;self.gui=None;self.reader=None
        self.packet_thread=None;self.progress=None;self.log=None;self.bridge_log=None
        self.preview_stop=threading.Event();self.gui_stop=GuiStop(mp.get_context('spawn'));self.closed=False;self.control_restore=[]
        self.preview_enabled=mp.get_context('spawn').RawValue('b',bool(args.preview))
        self.display_width=mp.get_context('spawn').RawValue('i',getattr(args,'preview_width',640))
        self.display_fps=mp.get_context('spawn').RawValue('d',args.preview_fps)
        self.startup_fds=set()
        self.summary={'version':__version__,'config_provenance':deepcopy(getattr(args,'config_provenance',{})),'capture':{'owner':'ffmpeg-v4l2','codec':'ffv1','container':'matroska','full_frame':True,'roi_applied':False,'transforms_applied':False,'resampling':False},'preview_enabled':args.preview,'requested_mode':[args.width,args.height,getattr(args,'fourcc',None) or 'MJPG',args.fps],
                      'preview_fps':args.preview_fps,'transport':args.transport,'record_input':args.record_input,'storage_backend':getattr(args,'storage_backend','legacy'),
                      'camera_owner':'persistent ffmpeg-v4l2','records':[],'application':'vrecorder-usb'}
        from .program_adapter import VideoProgramAdapter
        self.camera_program=VideoProgramAdapter(self)
        self.engine.admission=self.camera_program.admit
    def event(self,kind,**detail):
        # Gate events + main snapshots share one small mutex supplied by file GIL writes.
        with self.event_lock:
            try:
                self.events.write(json.dumps(dict(elapsed_s=time.monotonic()-self.origin,kind=kind,**detail))+'\n');self.events.flush()
            except OSError as exc:
                errors=self.summary.setdefault('event_log_errors',[])
                if len(errors)<8:errors.append(str(exc))
    def sample(self,label):
        self.gate.check();self.summary['readiness']=self.readiness.summary();self.summary['spatial']=self.spatial.summary();preview=self.reader.frames if self.reader else 0
        displayed=self.slot.displayed.value if self.gui else 0
        self.event('checkpoint',label=label,state=self.gate.state,owner_packets=self.gate.count,
                   preview_received=preview,preview_displayed=displayed,owner_pid=self.process.pid,owner_alive=self.process.poll() is None)
        pids=[os.getpid(),self.process.pid,self.bridge.pid]+descendants(self.process.pid)
        if self.gate.worker and self.gate.worker.process is not None:
            pids.append(self.gate.worker.process.pid)
            if self.gate.storage_factory is not None and self.gate.worker.adapter.writer is not None:pids.append(self.gate.worker.adapter.writer.pid)
            if self.gate.worker.feeder:pids.append(self.gate.worker.feeder.pid)
        if self.gui:pids.append(self.gui.pid)
        def proc(p):
            try:
                fields=Path(f'/proc/{p}/stat').read_text().split(') ',1)[1].split()
                return dict(cpu_s=(int(fields[11])+int(fields[12]))/os.sysconf('SC_CLK_TCK'),
                            fds=len(list(Path(f'/proc/{p}/fd').iterdir())),maps=len(Path(f'/proc/{p}/maps').read_text().splitlines()),state=fields[0])
            except (OSError,ValueError):return {}
        self.memory.write(json.dumps(dict(elapsed_s=time.monotonic()-self.origin,label=label,
            rss_kib={str(p):rss_kib(p) for p in set(pids)},process={str(p):proc(p) for p in set(pids)},
            queue_bytes=self.gate.worker.queue.bytes if self.gate.worker else 0))+'\n');self.memory.flush()
    def wait(self,seconds,label):
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            self.program.poll()
            self.camera_program.poll()
            if not self.controlled_stop and (self.process.poll() is not None or self.bridge.poll() is not None or self.gate.owner_error):
                self.gate.source_failed(self.gate.owner_error or 'capture owner/demux failed')
                self.program.fail(self.gate.owner_error)
                self.camera_program.fail(self.gate.owner_error)
                raise RuntimeError('capture owner/demux failed')
            self.sample(label);time.sleep(min(.2,max(0,deadline-time.monotonic())))
        self.sample(label+'-end')
    def wait_ready(self,timeout=15):
        deadline=time.monotonic()+timeout
        while self.readiness.summary()['state']!='READY' or (self.cadence is not None and self.cadence_evidence is None):
            if time.monotonic()>=deadline:raise TimeoutError('capture readiness timeout')
            self.wait(min(.05,max(0,deadline-time.monotonic())),'warming-up')
        self.summary['readiness']=self.readiness.require_ready()
        self.event('capture_ready',readiness=self.summary['readiness'])

    def require_v3_ready(self):
        self.readiness.require_ready()
        if self.cadence_evidence is None:raise RuntimeError('v3 source cadence not READY')
        self.gate.context['source_stability']=deepcopy(self.cadence_evidence)

    def next_clip_name(self):
        number=len(self.gate.records)+1
        while any(self.directory.glob(f'record{number}.*')):number+=1
        return 'record'+str(number)
    def set_preview_mode(self,mode):
        from camera_shared.preview_controls import dimensions
        self.spatial.validate_preview(mode)
        effective=self.spatial.recording_mode if mode=='follow' else mode
        w,h=self.spatial.rectangle[2:] if effective=='roi' else (self.args.width,self.args.height)
        dimensions(w,h,self.display_width.value)
        return self.engine.request({'preview':mode})
    def load_roi(self,path):
        with self.engine.cv:
            if self.engine.active or self.engine.pending:raise RuntimeError('ROI reload requires no active/pending transition')
            with self.gate.lock:
                if self.gate.state!='OPEN_PREVIEW':raise RuntimeError('ROI reload requires idle OPEN_PREVIEW; stop the recording first')
                candidate=Spatial(self.spatial.width,self.spatial.height,path,self.spatial.recording_mode,self.spatial.preview_mode)
                from camera_shared.preview_controls import dimensions
                state=candidate.summary()
                dimensions(state['preview_width_before_scaling'],state['preview_height_before_scaling'],self.display_width.value)
                self.spatial.load(candidate.roi);self.view.update(self.spatial);self.event('roi_loaded',spatial=self.spatial.summary())
    def set_recording_mode(self,mode):
        return self.engine.request({'recording':mode})
    def start_recording(self,name):
        if self.camera_program.owns_capture:raise RuntimeError('capture permission owned by camera-program; use program lifecycle')
        if self.camera_program.coordinator and self.camera_program.status()['state']=='FAILED':raise RuntimeError('failed canonical execution requires fresh session')
        self.gate.camera_program_context=None
        with self.engine.cv:
            if self.engine.active or self.engine.pending:raise RuntimeError('wait for current transition before starting a clip')
            self.gate.start(name)
    def stop_recording(self):
        if self.camera_program.owns_capture:return self.camera_program.stop_and_wait('application_capture_stop')
        with self.engine.cv:
            while self.engine.active or self.engine.pending:self.engine.cv.wait()
            return self.gate.stop()
    def current_state(self):
        return dict(fps=self.args.fps,recording=self.spatial.recording_mode,preview=self.spatial.preview_mode)
    def validate_transition(self,values):
        if not values or set(values)-{'fps','recording','preview'}:raise ValueError('transition fields must be fps/recording/preview')
        if 'recording' in values:self.spatial.validate_recording(values['recording'])
        if 'preview' in values:self.spatial.validate_preview(values['preview'])
        if 'fps' in values:
            requested=numeric(values['fps'],'fps',positive=True)
            supported=self.available_fps or (10,30,60,80,100,120,200,self.args.fps) if self.args.synthetic else self.available_fps
            if not supported or requested not in {numeric(float(f),'advertised fps',positive=True) for f in supported}:
                raise ValueError(f'unsupported FPS {values["fps"]} for current source geometry/pixel format')
            exposure=getattr(self.args,'settings',{}).get('exposure',{})
            if exposure.get('auto') is False and numeric(exposure['exposure_ms'],'exposure',positive=True)*requested>1000:
                raise ValueError('manual exposure_ms exceeds requested FPS frame period')
            if not self.args.synthetic and hasattr(self,'camera'):
                from camera_shared.backends.usb.controls import CameraControls
                from .config import prepare_controls
                settings=deepcopy(self.args.settings);settings['stream']['fps']=float(requested)
                prepare_controls(CameraControls(self.camera,None,True,fixed_fps=True),settings,float(requested))
            values['fps']=float(requested)
        return values
    def apply_transition(self,values,info):
        self.validate_transition(values);old=self.current_state();changes={k:v for k,v in values.items() if old[k]!=v}
        if not changes:return None
        boundary=bool(set(changes)&{'fps','recording'})
        with self.gate.lock:
            if self.closed or self.gate.owner_error:raise RuntimeError('capture/session failed or closed')
            if boundary and self.gate.state not in ('OPEN_PREVIEW','ARMING','RECORDING'):raise RuntimeError('boundary requires idle or active clip')
            active=boundary and self.gate.active is not None
        result=self.gate.stop() if active else None
        if result and result['session_status'] not in ('completed',WARNINGS,'cancelled-before-first-keyframe'):
            raise RuntimeError('transition finalization failed; requested next clip not started')
        if 'fps' in changes:self.change_fps(changes['fps'])
        with self.gate.lock:
            if self.gate.owner_error:raise RuntimeError('capture failed during transition')
            if 'recording' in changes:self.spatial.recording_mode=changes['recording']
            if 'preview' in changes:self.spatial.preview_mode=changes['preview']
            self.view.update(self.spatial)
            applied=time.monotonic();provenance=deepcopy(info)
            provenance.update(old_state=old,new_state=self.current_state(),requested_fps=values.get('fps',self.args.fps),verified_fps=self.summary.get('observed',{}).get('stream',{}).get('fps',self.args.fps),applied_monotonic_s=applied,first_new_mode_frame_monotonic_s=getattr(self,'first_new_mode_frame_at',None) if 'fps' in changes else None)
            if info['source']=='program' and 'camera_program' not in info.get('provenance',{}):
                elapsed=self.program.elapsed();scheduled=info['provenance']['scheduled_at_s']
                provenance.update(applied_at_s=elapsed,lateness_s=max(0,elapsed-scheduled),event_timings=[dict(event_id=e['id'],scheduled_at_s=e['at_s'],request_seen_at_s=info['provenance']['request_seen_at_s'],applied_at_s=elapsed,lateness_s=max(0,elapsed-e['at_s'])) for e in info['provenance']['events']])
            self.gate.transition_context=provenance
            self.event('transition_state',transition=provenance)
        if active:
            provenance['new_clip_start_monotonic_s']=time.monotonic()
            canonical=self.camera_program.coordinator
            if canonical and self.camera_program.status()['state'] in ('ACTIVE','PAUSED','TRANSITIONING','STOPPING','FAILED'):
                request=self.camera_program.request if 'camera_program' in info.get('provenance',{}) else None
                self.camera_program.open_gate(self.next_clip_name(),request)
            else:
                with self.gate.lock:self.gate.start(self.next_clip_name())
        return result
    def change_fps(self,fps):
        token=self.readiness.begin_mode_change();self.mode_token=None
        self.controlled_stop=True
        try:
            self._stop_owner_for_mode_change()
            self.owner_generation+=1;self.args.fps=fps
            self.summary['requested_mode'][3]=fps
            if not self.args.synthetic:
                self.mode=(*self.mode[:3],fps);self.args.mode=self.mode
                self.args.settings['stream']['fps']=fps
            self.open(controlled=True)
        except Exception as exc:
            self.controlled_stop=False;self.gate.source_failed('controlled FPS transition failed: '+str(exc));raise
        self.readiness.mode_applied_verified(token,verified=True)
        self.first_new_mode_frame_at=None;self.mode_token=token
        self.wait_ready(15);self.mode_token=None;self.gate.fps=fps
    def _stop_owner_for_mode_change(self):
        if self.motion:self.motion.disarm()
        old_pid=self.process.pid
        if self.process.poll() is None:
            try:self.process.stdin.write(b'q\n');self.process.stdin.flush()
            except OSError:pass
            try:self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid,signal.SIGTERM)
                try:self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:os.killpg(self.process.pid,signal.SIGKILL);self.process.wait(timeout=2)
        self.process.stdin.close()
        try:self.bridge.wait(timeout=3)
        except subprocess.TimeoutExpired:self.bridge.kill();self.bridge.wait(timeout=2)
        self.stop.set();self.packet_thread.join(2)
        if self.packet_thread.is_alive():raise RuntimeError('old capture reader survived controlled stop')
        self.bridge.stdout.close();self.bridge_log.close();self.log.close();self.progress.close()
        if self.reader:
            self.reader_thread.join(2)
            if self.reader_thread.is_alive():raise RuntimeError('old preview reader survived controlled stop')
        if self.motion_reader:
            self.motion_reader_thread.join(2)
            if self.motion_reader_thread.is_alive():raise RuntimeError('old motion reader survived controlled stop')
        self.summary.setdefault('controlled_owner_history' ,[]).append(dict(pid=old_pid,fps=self.args.fps,returncode=self.process.returncode,demux_returncode=self.bridge.returncode))
        if self.process.returncode or self.bridge.returncode:raise RuntimeError('old owner failed during controlled stop')
        self.stop=threading.Event();self.ready.clear()

    def configure_preview_display(self, *, width=None, fps=None):
        from camera_shared import preview_controls as ui
        if self.closed:raise RuntimeError('session closed')
        new_width=self.display_width.value if width is None else ui.width(width)
        new_fps=self.display_fps.value if fps is None else ui.rate(fps,self.args.preview_fps)
        spatial=self.spatial.summary()
        ui.dimensions(spatial['preview_width_before_scaling'],spatial['preview_height_before_scaling'],new_width)
        self.display_width.value=new_width;self.display_fps.value=new_fps
        self.event('preview_display',width=new_width,fps=new_fps,transport_ceiling=self.args.preview_fps)

    def preview_status(self):
        s=self.spatial.summary()
        from camera_shared.preview_controls import dimensions
        try:size=dimensions(s['preview_width_before_scaling'],s['preview_height_before_scaling'],self.display_width.value);fault=None
        except ValueError as exc:size=None;fault=str(exc)
        return dict(enabled=bool(self.preview_enabled.value),fps=self.display_fps.value,width=self.display_width.value,
            view=s['preview_mode'],effective_view=s['effective_preview_mode'],roi_available=self.spatial.rectangle is not None,
            display_size=size,display_fault=fault,
            transport_present=bool(self.args.preview),transport_ceiling=self.args.preview_fps if self.args.preview else None,
            headless=not self.args.gui,gui_process_alive=bool(self.gui and self.gui.is_alive()),
            window='absent (headless)' if not self.args.gui else 'closed' if getattr(self,'slot',None) and self.slot.closed.value else 'unknown' if self.gui and self.gui.is_alive() else 'absent (GUI not running)',
            transport_fault=getattr(self.reader,'error',None))

    def set_preview(self,enabled):
        if self.closed:raise RuntimeError('session closed')
        if enabled and not self.args.preview:raise RuntimeError('preview branch omitted at open; runtime ON unavailable; relaunch with preview on')
        if enabled and self.reader and self.reader.error:raise RuntimeError('preview transport failed; recording continues, runtime reader recovery is unavailable')
        self.preview_enabled.value=enabled
        if enabled and self.gui and not self.gui.is_alive():
            old=self.gui.exitcode;self.gui.join(1);self.gui.close();self.slot.closed.value=False
            self._launch_gui();self.event('gui_restarted',previous_returncode=old)
        self.event('preview_state',enabled=enabled,heavy_branch_present=self.args.preview)
    def _launch_gui(self):
        w,h=self.args.width,self.args.height
        self.gui=mp.get_context('spawn').Process(target=gui_worker,args=(self.slot,w,h,self.gui_stop,
                self.args.gui_policy,self.args.gui,.3,2,self.gui_status,None,self.preview_enabled,self.view,self.display_width,self.display_fps));self.gui.start()
    def open(self,wait=True,*,controlled=False):
        a=self.args
        if self.gate.storage_factory is not None:
            from .le_startup import Stability,clock_sample
            self.cadence=Stability(a.fps);self.cadence_evidence=None;self.summary['clock_before_owner']=clock_sample()
        if not BRIDGE.exists() or not BRIDGE.with_name('ffv1_crc').exists():raise RuntimeError('run sh vrecorder/native/build.sh first')
        if not a.synthetic:
            from camera_shared.backends.usb import camera_usb as usb
            from camera_shared.backends.usb.controls import CameraControls
            from vrecorder.config import select_camera,select_mode,prepare_controls
            self.camera=getattr(a,'camera',None) or select_camera(usb.discover_cameras(),device=a.device)
            settings=deepcopy(getattr(a,'settings',None) or {'resolution':{'width':a.width,'height':a.height},'stream':{'fourcc':'MJPG','fps':a.fps},'exposure':{'auto':True}})
            self.mode=getattr(a,'mode',None) or select_mode(usb.get_modes(self.camera),settings)
            adapter=CameraControls(self.camera,None,True,fixed_fps=True)
            pairs=prepare_controls(adapter,settings,a.fps);before=usb.get_controls(self.camera)
            if not controlled:self.control_restore=[(name,before[name]['value']) for name,value in pairs]
            modes=usb.get_modes(self.camera)
            self.available_fps=[float(f) for m in modes if (m['width'],m['height'],m['pixel_format'])==self.mode[:3] for f in m.get('fps',[])]
            adapter.apply(settings);self.pairs=pairs;self.summary['requested_controls']=dict(pairs)
            self.summary['camera']={k:self.camera.get(k) for k in ('key','name','serial','device','by_id')}
            self.summary['settings']=settings;self.summary['control_notices']=adapter.notices()
            self.summary['control_diagnostics']=adapter.diagnostics()
            snapshot(['v4l2-ctl','-d',a.device,'--all'],self.directory/('controls-open'+('' if self.owner_generation==1 else '-'+str(self.owner_generation))+'.txt'))
        suffix='' if self.owner_generation==1 else '-'+str(self.owner_generation)
        for exe in ('ffmpeg','ffprobe'):snapshot([exe,'-version'],self.directory/(exe+'-version'+suffix+'.txt'))
        ctx=mp.get_context('spawn');preview_write=None
        if a.preview:
            pread,preview_write=os.pipe();w,h=a.width,a.height
            if not controlled:self.slot=LatestFrame(w*h*3,ctx)
            self.startup_fds.add(preview_write)
            self.reader=RawReader(pread,self.slot,self.preview_stop,fault=a.preview_fault,fault_after=2,publish_enabled=self.preview_enabled)
            self.reader_thread=threading.Thread(target=self.reader.run,daemon=True);self.reader_thread.start()
            if not controlled:
                status=ctx.RawValue('Q',0);self.gui_status=status
                self._launch_gui()
        motion_write=None
        if self.motion:
            mread,motion_write=os.pipe();self.startup_fds.add(motion_write)
            motion_slot=LatestFrame(a.width*a.height,ctx)
            self.motion_reader=RawReader(mread,motion_slot,self.motion_stop)
            self.motion_reader_thread=threading.Thread(target=self.motion_reader.run,daemon=True)
            self.motion_reader_thread.start()
            self.motion.attach(motion_slot,self.motion_reader,a.width,a.height)
        read,write=os.pipe()
        self.startup_fds.update((read,write))
        self.bridge_log=(self.directory/('demux'+suffix+'.log')).open('xb')
        self.bridge=subprocess.Popen(([str(BRIDGE),'demux'] if self.gate.storage_factory is None else [str(a.storage_native),'demux-v3']),stdin=read,stdout=subprocess.PIPE,stderr=self.bridge_log,start_new_session=True)
        os.close(read)
        self.startup_fds.discard(read)
        argv=(capture_command(a,write,preview_write,motion_write) if motion_write is not None else capture_command(a,write,preview_write));self.summary['capture_command']=argv
        timed=['/usr/bin/time','-v','-o',str(self.directory/('owner-cpu'+suffix+'.txt'))]+argv
        if a.audit_owner:timed=['/usr/bin/time','-v','-o',str(self.directory/('owner-cpu'+suffix+'.txt')),'strace','-f','-e','trace=openat,close,ioctl','-o',str(self.directory/('owner-strace'+suffix+'.txt'))]+argv
        self.progress=(self.directory/('progress'+suffix+'.txt')).open('x');self.log=(self.directory/('owner'+suffix+'.log')).open('x')
        startup_deadline=time.monotonic()+15
        try:
            self.process=subprocess.Popen(timed,stdin=subprocess.PIPE,stdout=self.progress,stderr=self.log,
                pass_fds=tuple(f for f in (write,preview_write,motion_write) if f is not None),start_new_session=True)
        finally:
            os.close(write)
            self.startup_fds.discard(write)
            if preview_write is not None:os.close(preview_write);self.startup_fds.discard(preview_write)
            if motion_write is not None:os.close(motion_write);self.startup_fds.discard(motion_write)
        if not controlled:
            self.readiness.capture_started();self.gate.opened()
        self.controlled_stop=False
        self.packet_thread=threading.Thread(target=self._packets,daemon=True);self.packet_thread.start()
        if wait:
            if not self.ready.wait(max(0,startup_deadline-time.monotonic()) if self.cadence is not None else 15):raise TimeoutError('capture packet header timeout')
            if self.gate.owner_error:raise RuntimeError(self.gate.owner_error)
            if not a.synthetic:
                from vrecorder.config import verify_live
                self.summary['observed']=verify_live(self.camera,self.mode,self.pairs)
            else:self.summary['observed']={'stream':{'fps':a.fps},'verification':'synthetic configured lavfi rate; no hardware readback'}
            self.gate.context={k:deepcopy(self.summary[k]) for k in ('capture','camera','settings','control_notices','control_diagnostics','requested_mode','observed','requested_controls','config_provenance','clock_before_owner','timestamp_provenance','storage_backend') if k in self.summary}
            if not controlled:self.wait_ready(timeout=max(0,startup_deadline-time.monotonic()) if self.cadence is not None else 15+a.startup_warmup_seconds)
            self.sample('open-ready')
    def _packets(self):
        if self.gate.storage_factory is not None:return self._packets_v3()
        try:
            header=read_exact(self.bridge.stdout,INFO.size);info=INFO.unpack(header)
            if info[0]!=0x31524756 or info[1]!=2 or not 0<=info[-1]<=MAX_PACKET:raise ValueError('invalid stream header')
            header+=read_exact(self.bridge.stdout,info[-1]);self.gate.header=header;self.summary['wire_info']=list(info)
            self.ready.set()
            while not self.stop.is_set():
                raw=read_exact(self.bridge.stdout,FRAME.size,eof_ok=True)
                if raw is None:break
                frame=FRAME.unpack(raw)
                if not 0<frame[0]<=MAX_PACKET:raise ValueError('invalid packet size')
                raw+=read_exact(self.bridge.stdout,frame[0])
                with self.gate.lock:
                    self.readiness.frame_received()
                    if self.mode_token is not None and self.readiness.new_mode_frame(self.mode_token):
                        if self.first_new_mode_frame_at is None:self.first_new_mode_frame_at=time.monotonic()
                    self.gate.packet(raw,frame)
        except Exception as exc:
            if not self.controlled_stop or not isinstance(exc,EOFError):self.gate.source_failed(str(exc) or type(exc).__name__)
            self.event('demux_error',error=str(exc));self.ready.set()
        finally:
            if not self.controlled_stop:self.readiness.capture_stopped()
            if not self.closed and not self.controlled_stop:self.gate.source_failed(self.gate.owner_error or 'unexpected demux EOF')
    def _packets_v3(self):
        from fractions import Fraction
        from .storage_protocol import INFO as VINFO,FRAME as VFRAME,StreamContract
        from .le_startup import clock_sample
        try:
            header=read_exact(self.bridge.stdout,VINFO.size);info=VINFO.unpack(header)
            if not 0<=info[19]<=60000:raise ValueError('invalid v3 header length')
            header+=read_exact(self.bridge.stdout,info[19]);contract=StreamContract.from_wire(header)
            self.gate.header=header;self.summary['wire_info']=list(info)
            self.summary['timestamp_provenance']=dict(source='av_read_frame of persistent owner NUT; original packet PTS/DTS/duration and rational time_base',source_time_base=[contract.tb_num,contract.tb_den],owner_copyts=True,owner_start_at_zero=True,sensor_exposure_start=False,sensor_sequence_available=False,utc_mapping='unproven; bracketed host samples are observations, not sensor UTC',header_observed=clock_sample())
            self.ready.set();index=0
            while not self.stop.is_set():
                raw=read_exact(self.bridge.stdout,VFRAME.size,eof_ok=True)
                if raw is None:break
                f=VFRAME.unpack(raw)
                if f[0]!=index or not 0<f[4]<=MAX_PACKET or f[7] or f[1]!=f[2]:raise ValueError('invalid v3 owner packet')
                index+=1;raw+=read_exact(self.bridge.stdout,f[4]);observed=time.monotonic_ns()
                with self.gate.lock:
                    self.cadence_evidence=self.cadence.add(Fraction(f[1]*contract.tb_num,contract.tb_den),observed/1e9)
                    self.readiness.frame_received()
                    if self.mode_token is not None and self.readiness.new_mode_frame(self.mode_token):
                        if self.first_new_mode_frame_at is None:self.first_new_mode_frame_at=time.monotonic()
                    self.gate.packet(raw,(f[4],f[5],f[1],f[2],f[3]),observed)
        except Exception as exc:
            if not self.controlled_stop or not isinstance(exc,EOFError):self.gate.source_failed(str(exc) or type(exc).__name__)
            self.event('demux_error',error=str(exc));self.ready.set()
        finally:
            if not self.controlled_stop:self.readiness.capture_stopped()
            if not self.closed and not self.controlled_stop:self.gate.source_failed(self.gate.owner_error or 'unexpected v3 demux EOF')

    def close(self, *, normal_stop=False):
        """Release the session. Only an explicit operator/CLI stop may finalize an active clip."""
        if self.closed:
            return
        gate = self.gate
        errors = []

        def cleanup(action, *args):
            try:
                return action(*args)
            except Exception as exc:
                reason = str(exc) or type(exc).__name__
                errors.append(reason)
                gate.source_failed(reason)
                return None

        if not normal_stop:
            with gate.lock:
                if gate.state in ('ARMING', 'RECORDING'):
                    gate.source_failed('session closed without a normal recording stop')
        cleanup(self.camera_program.close)
        cleanup(self.program.stop)
        cleanup(self.engine.close, gate.finalize_timeout + 60)
        if gate.state in ('ARMING', 'RECORDING', 'FINALIZING'):
            cleanup(gate.stop)
        self.closed = True

        for fd in self.startup_fds:
            cleanup(os.close, fd)
        self.startup_fds.clear()
        if self.process is not None:
            cleanup(self._shutdown_owner)
            cleanup(self.process.stdin.close)
            self.summary['owner_returncode'] = self.process.returncode
        for handle in (self.progress, self.log):
            if handle:
                cleanup(handle.close)
        if self.bridge is not None:
            cleanup(self._shutdown_bridge)
            self.stop.set()
            if self.packet_thread:
                cleanup(self.packet_thread.join, 2)
            cleanup(self.bridge.stdout.close)
            self.summary.update(demux_returncode=self.bridge.returncode,
                                packet_reader_stopped=not self.packet_thread or not self.packet_thread.is_alive())
        if self.bridge_log:
            cleanup(self.bridge_log.close)
        if self.reader:
            cleanup(self.reader_thread.join, 2)
            self.preview_stop.set()
            cleanup(self.reader_thread.join, 1)
            self.summary['preview_reader'] = dict(frames=self.reader.frames, error=self.reader.error,
                stopped=not self.reader_thread.is_alive(), max_buffer_bytes=self.reader.max_buffer)
        if self.motion:
            before = len(errors)
            cleanup(self.motion.close)
            if len(errors) > before:
                self.summary['motion_cleanup_error'] = errors[-1]
            if self.motion_reader_thread:
                cleanup(self.motion_reader_thread.join, 2)
                self.motion_stop.set()
                cleanup(self.motion_reader_thread.join, 1)
            self.summary['motion'] = cleanup(self.camera_program.motion_status)
        self.gui_stop.set()
        if self.gui:
            cleanup(self.gui.join, 2)
            if self.gui.is_alive():
                cleanup(self.gui.terminate)
                cleanup(self.gui.join, 1)
            self.summary['preview_gui'] = dict(returncode=self.gui.exitcode, displayed=self.slot.displayed.value,
                consumed=self.gui_status.value, closed=self.slot.closed.value, slot_capacity=1,
                overwritten=self.slot.overwritten, publish_dropped=self.slot.publish_dropped)
        if self.control_restore:
            from camera_shared.backends.usb import camera_usb as usb
            for name,value in self.control_restore:
                if not cleanup(usb.set_control,self.camera,name,value):
                    self.summary['restore_error']=name

        cleanup(self.readiness.capture_stopped)
        self.summary['readiness']=cleanup(self.readiness.summary)
        self.summary['spatial']=cleanup(self.spatial.summary)
        self.summary['program']=cleanup(self.program.status)
        gate.transition('CLOSED')
        cleanup(self.events.close)
        cleanup(self.memory.close)
        self.summary['cleanup_errors'] = errors
        self.summary['recording_status_counts']={key:sum(r.get('integrity_status')==key for r in gate.records) for key in ('clean',WARNINGS,'failed')}
        self.summary['integrity_status']=aggregate_status(gate.records,hard_failure=bool(errors or gate.owner_error or self.summary.get('camera_program',{}).get('state')=='FAILED'))
        self.summary['session_status']='completed' if self.summary['integrity_status']=='clean' else self.summary['integrity_status']
        self.summary.update(records=gate.records,owner_packets=gate.count,owner_error=gate.owner_error,wall_s=time.monotonic()-self.origin)
        cleanup(atomic_bytes,self.directory/'session.json',json_bytes(self.summary))
        if errors:
            raise RuntimeError('; '.join(dict.fromkeys([gate.owner_error or errors[0], *errors])))

    def _shutdown_owner(self):
        if self.process.poll() is None:
            try:self.process.stdin.write(b'q\n');self.process.stdin.flush()
            except OSError:pass
            try:self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.summary['forced_owner_termination']=True;os.killpg(self.process.pid,signal.SIGTERM)
                try:self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:os.killpg(self.process.pid,signal.SIGKILL);self.process.wait(timeout=2)

    def _shutdown_bridge(self):
        try:self.bridge.wait(timeout=3)
        except subprocess.TimeoutExpired:self.bridge.kill();self.bridge.wait(timeout=2)


def arguments(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--device',default='/dev/video0')
    p.add_argument('--width',type=int,default=1920);p.add_argument('--height',type=int,default=1200);p.add_argument('--fps',type=float,default=120)
    p.add_argument('--preview',choices=('on','off'));p.add_argument('--gui',action='store_true')
    p.add_argument('--preview-fps',type=int,choices=(5,10,15,30),default=10)
    p.add_argument('--motion-detectors',type=Path,help='named motion-detectors v1 resource JSON')
    p.add_argument('--preview-order',choices=('early','late','fps'),default='early')
    p.add_argument('--transport',choices=('matroska','nut'),default='matroska')
    p.add_argument('--record-input',choices=('ffv1','mjpeg'),default='mjpeg',help='persistent transport input; recording codec remains FFV1')
    p.add_argument('--analysis',choices=('on','off'),default='on')
    p.add_argument('--finalize-timeout',type=float,default=180)
    add_policy_arguments(p)
    add_readiness_arguments(p)
    from .storage_camera import add_storage_arguments
    add_storage_arguments(p)
    add_spatial_arguments(p)
    p.add_argument('--gui-policy',choices=('normal','closed','stalled','slow'),default='normal')
    p.add_argument('--preview-fault',choices=('none','failure'),default='none')
    p.add_argument('--preview-seconds',type=float,default=5);p.add_argument('--record-seconds',type=float,default=10)
    p.add_argument('--cycles',type=int,default=2);p.add_argument('--synthetic',action='store_true');p.add_argument('--audit-owner',action='store_true')
    p.add_argument('--interactive',action='store_true');p.add_argument('--run',action='store_true')
    a=p.parse_args(argv);policy_from_args(a);Readiness(a.startup_warmup_seconds,a.control_settle_seconds,a.mode_settle_frames);a.preview=a.preview=='on' if a.preview is not None else a.fps<=120
    if min(a.width,a.height,a.cycles)<=0 or not all(math.isfinite(v) and v>0 for v in (a.fps,a.preview_seconds,a.record_seconds,a.finalize_timeout)):p.error('positive finite parameters required')
    if a.gui and not a.preview:p.error('--gui needs preview on')
    return a

