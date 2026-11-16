"""Full storage adapter v1; explicit fixture or camera-owner-v3 ingress.

No camera opening, deletion or automatic recovery. Full opts in through the
existing factory and EXP-6 publication; the default continues to use MuxWorker.
"""
from dataclasses import dataclass,replace
import hashlib
import json
import os
from pathlib import Path
import select
import socket
import struct
import fcntl
import subprocess
import sys
import threading
import time

from .storage_protocol import StreamContract,EncodedPacket,FFV1,FRAME,UnsupportedStorageProfile
from .storage_budget import SpaceMonitor,stop_reserve,HEADER_LIMIT
from . import storage_mkv as mkv
from .storage_journal import DurableTransaction,JOURNAL_RESERVE,write_at,identity

SCHEMA=1
VALIDATED='EXPERIMENTAL_VALIDATED_PRIVATE'


@dataclass(frozen=True)
class PrivateOutput:
    directory: Path
    device: int
    inode: int

    @classmethod
    def create(cls,directory):
        directory=Path(directory)
        # The caller chooses the output volume; there is no tempfile fallback.
        if not directory.is_absolute():raise ValueError('absolute owned output directory required')
        directory.mkdir(mode=0o700,exist_ok=False)
        st=directory.stat()
        return cls(directory,st.st_dev,st.st_ino)

    def check(self):
        st=self.directory.lstat()
        if self.directory.is_symlink() or (st.st_dev,st.st_ino)!=(self.device,self.inode):
            raise OSError('PRIVATE_DIRECTORY_IDENTITY_CHANGED')

    @property
    def video(self):return self.directory/'video.private.mkv'
    @property
    def witness(self):return self.directory/'packets.witness.bin'


@dataclass(frozen=True)
class NativeFaults:
    """Explicit internal test seams; not CLI/JSON recording configuration."""
    free_override: int = -1
    fail_after_bytes: int = -1
    write_chunk_limit: int = 0
    close_failure: bool = False
    witness_fail_after_bytes: int = -1


class _BoundedLog:
    """Keep bounded diagnostics; overflow is a failure, never clean truncation."""
    def __init__(self,pipe,path,limit=65536):
        self.pipe=pipe;self.output=path.open('xb');self.bytes=0;self.error=None;self.limit=limit
        self.thread=threading.Thread(target=self._read,daemon=True);self.thread.start()

    def _read(self):
        try:
            while True:
                data=self.pipe.read(4096)
                if not data:break
                room=max(0,self.limit-self.bytes)
                if room:mkv.write_exact(self.output,data[:room])
                self.bytes+=len(data)
                if self.bytes>self.limit:self.error='DIAGNOSTIC_LIMIT_EXCEEDED'
        except Exception as exc:self.error=str(exc)
        finally:
            try:self.output.close()
            except OSError as exc:self.error=str(exc)
            self.pipe.close()

    def join(self):
        self.thread.join(5)
        if self.thread.is_alive():raise TimeoutError('diagnostic reader did not stop')
        if self.error:raise OSError(self.error)


class ExperimentalStorageAdapter:
    """Versioned open/accept/stop/finish/verify/close storage boundary.

    A: FFV1 copy. B: MJPEG -> current limited-range yuv422p -> FFV1.
    C: FFV1 decode -> exact even crop -> FFV1. MJPEG may use the same crop stage.
    Input uses EXP-3.2 v3. Legacy owner v2/NUT is not silently upgraded.
    """
    def __init__(self,native,*,crop=None,frame_oracle=False,faults=None,available=None,phase=None,checkpoint_interval=1.0,checkpoint_bytes=64*1024**2):
        if not sys.platform.startswith('linux'):raise UnsupportedStorageProfile('UNSUPPORTED_STORAGE_PLATFORM')
        self.native=Path(native).resolve(strict=True)
        self.crop=crop;self.frame_oracle=frame_oracle;self.faults=faults or NativeFaults()
        self.available=available;self.phase=phase or (lambda stage,data:None)
        self.state='NEW';self.error=None;self.source=self.writer=None;self.monitor=None
        self.logs=[];self.accepted=0;self.last_us=None;self.report={'schema':SCHEMA,'experimental_only':True,'production_commit':False,'publication_performed':False,'durability':'EXPERIMENTAL_FSYNC_CHECKPOINTS_NOT_POWERLOSS_PROVEN'}
        self.report.update(adapter_storage_revision='exp4-v1',journal_schema=1,received_packets=0,encoded_packets=0,
            witness_written_packets=0,mux_written_packets=0,durable_checkpoint_packets=0,
            counter_observation='received at adapter; written counts are acknowledged checkpoint prefix, may lag in-flight output')
        self.transaction=None;self.durable=None;self.checkpoint_error=None;self.checkpoint_thread=None;self.control=None
        if not .001<=checkpoint_interval<=60 or type(checkpoint_bytes)!=int or not 1024<=checkpoint_bytes<=64*1024**2:raise ValueError('CHECKPOINT_CONFIGURATION')
        self.checkpoint_interval=checkpoint_interval;self.checkpoint_bytes=checkpoint_bytes
        self.journal_lock=threading.RLock()

    def _state(self,state):
        self.state=state;self.report.update(state=state,accepted_source_packets=self.accepted,error=self.error)
        if self.transaction:
            self.transaction.check()
            with self.journal_lock:
                data=json.dumps(self.report,indent=2).encode()+b'\n'
                if len(data)>65536:raise ValueError('STATE_METADATA_LIMIT')
                if self.durable:
                    fd=self.durable.fds['adapter.state.json'];s=(self.transaction.directory/'adapter.state.json').lstat()
                    if [s.st_dev,s.st_ino]!=identity(fd):raise OSError('STATE_FILE_IDENTITY_CHANGED')
                    write_at(fd,data,0);os.ftruncate(fd,len(data))
                else:
                    # Only used if reservation itself failed; never clobber a
                    # pre-existing diagnostics file while reporting that error.
                    with (self.transaction.directory/'adapter.state.json').open('xb') as out:mkv.write_exact(out,data)
        self.phase(state,{'accepted_packets':self.accepted})

    def _fail(self,exc):
        self.error=self.error or str(exc)[:2048];self.state='FAILED'
        for process in (self.source,self.writer):
            if process is not None:
                if process.poll() is None:process.kill()
                try:process.wait(timeout=5)
                except subprocess.TimeoutExpired:pass
                if process.stdin and not process.stdin.closed:
                    try:process.stdin.close()
                    except OSError:pass
        if self.control:
            try:self.control.shutdown(socket.SHUT_RDWR)
            except OSError:pass
        if self.checkpoint_thread:self.checkpoint_thread.join(5)
        if self.durable:
            try:
                with self.journal_lock:self.durable.failure(exc)
                self.report['durable_failure_recorded']=True
            except Exception as secondary:
                self.report['durable_failure_recorded']=False
                self.report['failure_journal_error']=str(secondary)[:2048]
                print('STORAGE_ERROR failure journal not durable: '+str(secondary),file=sys.stderr)
        for log in self.logs:
            try:log.join()
            except Exception:pass  # original failure retained; never report success
        if self.monitor:
            try:self.monitor.close()
            except OSError:pass
        try:self._state('FAILED')
        except Exception as secondary:self.report['failure_evidence_error']=str(secondary)[:2048]

    def open(self,contract,transaction,*,provenance):
        if self.report.get('closed') or self.state!='NEW':raise RuntimeError('open requires NEW')
        if provenance not in ('synthetic','fixture','camera-owner-v3'):raise UnsupportedStorageProfile('DEVELOPMENT_SOURCE_REQUIRED_NO_CAMERA')
        contract.validate()
        crop=(0,0,0,0) if self.crop is None else tuple(self.crop)
        if len(crop)!=4 or any(isinstance(v,bool) or not isinstance(v,int) for v in crop):raise UnsupportedStorageProfile('UNSUPPORTED_CROP_PROFILE')
        if self.crop is not None:
            x,y,w,h=crop
            if min(x,y)<0 or min(w,h)<=0 or x+w>contract.width or y+h>contract.height or any(v%2 for v in crop):raise UnsupportedStorageProfile('UNSUPPORTED_CROP_PROFILE')
        if not isinstance(transaction,PrivateOutput):raise TypeError('owned PrivateOutput required')
        self.transaction=transaction;self.contract=contract;transaction.check()
        self.report.update(source_provenance=provenance,input_contract=list(contract.fields()),input_extradata_sha256=hashlib.sha256(contract.extra).hexdigest(),
                           branch='B_CROP' if self.crop and contract.codec!=FFV1 else 'C' if self.crop else 'A' if contract.codec==FFV1 else 'B',origin=contract.origin,
                           time_conversion='(original_tick-origin)*time_base -> exact relative microseconds',
                           pts_evidence='original rational PTS and duration in binary witness',native=str(self.native))
        try:
            self.monitor=SpaceMonitor(transaction.directory,self.available);self.monitor.check(stop_reserve(0)+JOURNAL_RESERVE)
            self.durable=DurableTransaction(transaction,contract,self.native,self.phase)
            self.durable.advance('RECORDING')
            self._state('OPEN')
            oracle=transaction.directory/'encoder-input.jsonl' if self.frame_oracle else '-'
            source_args=[str(self.native),'source',str(transaction.witness),*map(str,crop),str(oracle)]
            f=self.faults
            writer_args=[str(self.native),'write',str(transaction.video),str(transaction.directory/'writer.result.json'),str(f.free_override),str(f.fail_after_bytes),str(f.write_chunk_limit),str(int(f.close_failure))]
            base_env={k:v for k,v in os.environ.items() if not k.startswith('VRECORDER_')}
            source_env=dict(base_env,VRECORDER_WITNESS_FD=str(self.durable.fds['packets.witness.bin']),VRECORDER_WITNESS_FAIL_AFTER=str(self.faults.witness_fail_after_bytes))
            video_fd=self.durable.fds['video.private.mkv']
            fcntl.fcntl(video_fd,fcntl.F_SETFL,fcntl.fcntl(video_fd,fcntl.F_GETFL)|os.O_APPEND)
            self.control,child=socket.socketpair()
            writer_env=dict(base_env,VRECORDER_VIDEO_FD=str(video_fd),VRECORDER_CHECKPOINT_FD=str(child.fileno()),
                VRECORDER_CHECKPOINT_US=str(round(self.checkpoint_interval*1000000)),VRECORDER_CHECKPOINT_BYTES=str(self.checkpoint_bytes))
            self.source=subprocess.Popen(source_args,env=source_env,pass_fds=(self.durable.fds['packets.witness.bin'],),stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0,start_new_session=True)
            self.logs.append(_BoundedLog(self.source.stderr,transaction.directory/'source.log'))
            try:
                self.writer=subprocess.Popen(writer_args,env=writer_env,pass_fds=(video_fd,child.fileno()),stdin=self.source.stdout,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,bufsize=0,start_new_session=True)
                self.logs.append(_BoundedLog(self.writer.stderr,transaction.directory/'writer.log'))
            finally:self.source.stdout.close();child.close()
            self.checkpoint_thread=threading.Thread(target=self._checkpoints,daemon=True);self.checkpoint_thread.start()
            self.report.update(source_command=source_args,writer_command=writer_args)
            os.set_blocking(self.source.stdin.fileno(),False)
            self._send(self.source.stdin,contract.wire(),self.source)
            self._state('RECORDING')
            return self
        except BaseException as exc:self._fail(exc);raise

    def _checkpoints(self):
        try:
            while True:
                data=bytearray()
                while len(data)<16:
                    part=self.control.recv(16-len(data))
                    if not part:
                        if data:raise ValueError('TRUNCATED_CHECKPOINT_NOTIFICATION')
                        return
                    data.extend(part)
                n,end=struct.unpack('<QQ',data)
                with self.journal_lock:
                    self.durable.checkpoint(n,end,self.accepted,state=self.durable.last['state'])
                    self.report['checkpoint']=dict(self.durable.last)
                    self.report.update({k:self.durable.last[k] for k in ('encoded_packets','witness_written_packets','mux_written_packets','durable_checkpoint_packets')})
                self.control.sendall(b'K')
        except BaseException as exc:
            self.checkpoint_error=exc
            try:self.control.shutdown(socket.SHUT_RDWR)
            except OSError:pass

    @staticmethod
    def _send(pipe,data,process,timeout=10):
        view=memoryview(data);offset=0;deadline=time.monotonic()+timeout
        while offset<len(view):
            if process.poll() is not None:raise BrokenPipeError(f'native process exited {process.returncode}')
            if time.monotonic()>deadline:raise TimeoutError('native storage pipe stalled')
            if select.select([], [pipe.fileno()], [], .05)[1]:
                try:n=os.write(pipe.fileno(),view[offset:])
                except (BlockingIOError,InterruptedError):continue
                if n<=0:raise OSError('SHORT_PIPE_WRITE')
                offset+=n

    def accept(self,packet,*,provenance):
        if self.report.get('closed') or self.state!='RECORDING':raise RuntimeError('accept requires RECORDING')
        try:
            if self.checkpoint_error:raise self.checkpoint_error
            if any(log.error for log in self.logs):raise OSError('NATIVE_DIAGNOSTIC_ERROR_OR_LIMIT')
            wanted='accepted_ffv1' if self.contract.codec==FFV1 else 'source_mjpeg'
            if provenance!=wanted:raise UnsupportedStorageProfile('PACKET_PROVENANCE_MISMATCH')
            pts=packet.validate(self.contract,self.accepted,self.last_us)
            if self.frame_oracle and self.accepted>=96:raise UnsupportedStorageProfile('SMALL_FIXTURE_ORACLE_LIMIT')
            # Conservative until the source helper reports its actual FFV1 keys:
            # Q<=N because exactly one output per accepted source packet.
            self.monitor.check(stop_reserve(self.accepted+1,len(packet.payload))+56+JOURNAL_RESERVE)
            self._send(self.source.stdin,packet.header(),self.source)
            self._send(self.source.stdin,packet.payload,self.source)
            self.accepted+=1;self.last_us=pts
            self.report['received_packets']=self.accepted
        except BaseException as exc:self._fail(exc);raise

    def stop(self):
        if self.report.get('closed') or self.state!='RECORDING':raise RuntimeError('stop requires RECORDING')
        try:
            with self.journal_lock:self.durable.stopping(self.accepted)
            self._state('STOPPING');self.source.stdin.close()
            sr=self.source.wait(timeout=120);wr=self.writer.wait(timeout=120)
            self.checkpoint_thread.join(5)
            if self.checkpoint_thread.is_alive():raise TimeoutError('checkpoint thread did not stop')
            if self.checkpoint_error:raise self.checkpoint_error
            for log in self.logs:log.join()
            self.report.update(source_returncode=sr,writer_returncode=wr,diagnostic_bytes=[log.bytes for log in self.logs])
            if sr or wr:raise RuntimeError(f'native source/writer failed: {sr}/{wr}; see owned logs')
            with (self.transaction.directory/'writer.result.json').open('rb') as inp:
                raw=inp.read(65537)
                if len(raw)>65536:raise ValueError('WRITER_RESULT_LIMIT')
            io=json.loads(raw)
            if not self.accepted or io['packets']!=self.accepted or io['stopped_for_space']:raise ValueError('ACCEPTED_WRITTEN_PACKET_MISMATCH')
            if self.durable.last['durable_checkpoint_packets']!=self.accepted or self.durable.last['video_offset']!=self.transaction.video.stat().st_size:raise ValueError('FINAL_DURABLE_COUNT_OR_SIZE')
            # The source footer is written at EOF after the last packet flush.
            self.durable.sync(self.durable.fds['video.private.mkv'],'VIDEO')
            self.durable.sync(self.durable.fds['packets.witness.bin'],'WITNESS')
            self.report['writer']=io
            for line in (self.transaction.directory/'source.log').read_text().splitlines():
                if line.startswith('STORAGE_SOURCE_METRICS '):self.report['source_metrics']=json.loads(line.split(' ',1)[1])
            if self.report.get('source_metrics',{}).get('packets')!=self.accepted:raise ValueError('SOURCE_OUTPUT_COUNT_MISMATCH')
            st=self.transaction.video.lstat();self.video_identity=(st.st_dev,st.st_ino)
            if st.st_dev!=self.transaction.device:raise OSError('VIDEO_VOLUME_CHANGED')
            self._state('STOPPED')
        except BaseException as exc:self._fail(exc);raise

    def _identity(self):
        self.transaction.check();s=self.transaction.video.lstat()
        if self.transaction.video.is_symlink() or (s.st_dev,s.st_ino)!=self.video_identity:raise OSError('VIDEO_IDENTITY_CHANGED')

    def finish(self):
        if self.report.get('closed') or self.state!='STOPPED':raise RuntimeError('finish requires STOPPED')
        try:
            self._identity();self._state('FINALIZING')
            self.report['finalization']=mkv.finalize(self.transaction.video,self.transaction.witness,capacity_check=self.monitor.check,phase=self.phase,durable=self.durable)
            if self.report['finalization']['packets']!=self.accepted:raise ValueError('FINAL_PACKET_COUNT_MISMATCH')
            self._state('FINALIZED_PRIVATE');return self.report['finalization']
        except BaseException as exc:self._fail(exc);raise

    def verify(self):
        if self.report.get('closed') or self.state not in ('FINALIZED_PRIVATE',VALIDATED):raise RuntimeError('verify requires FINALIZED_PRIVATE')
        process=None;log=None
        try:
            self._identity();self._state('VERIFYING')
            with self.transaction.video.open('rb') as f:before=hashlib.file_digest(f,'sha256').hexdigest()
            summary=mkv.check(self.transaction.video,self.transaction.witness)
            mkv.verify_seek_head(self.transaction.video)
            if mkv.verify_index(self.transaction.video)!=summary['keyframes']:raise ValueError('INDEX_COUNT_MISMATCH')
            # CRC/pixel decode use real native code, but consume blocks directly:
            # no demuxer's all-Cues allocation or video tempfile is introduced.
            w=mkv.Witness(self.transaction.witness);output_contract=replace(w.contract,origin=0,tb_num=1,tb_den=1_000_000);w.file.close()
            result_path=self.transaction.directory/'verification.native.json'
            # A repeated read-only verification keeps prior diagnostics as evidence.
            counter=self.report.get('verification_count',0)
            if counter:result_path=result_path.with_name(f'verification-{counter}.native.json')
            with result_path.open('xb') as result:
                process=subprocess.Popen([str(self.native),'verify'],stdin=subprocess.PIPE,stdout=result,stderr=subprocess.PIPE,bufsize=0,start_new_session=True)
                log=_BoundedLog(process.stderr,result_path.with_suffix('.log'))
                os.set_blocking(process.stdin.fileno(),False)
                self._send(process.stdin,output_contract.wire(),process)
                with self.transaction.video.open('rb') as video:
                    for index,block in enumerate(mkv.blocks(self.transaction.video)):
                        if log.error:raise OSError('VERIFICATION_DIAGNOSTIC_ERROR_OR_LIMIT')
                        duration=block['duration'] or 0
                        self._send(process.stdin,FRAME.pack(index,block['pts'],block['pts'],duration,block['size'],int(block['key']),2 if duration else 0,0),process)
                        video.seek(block['payload']);left=block['size']
                        while left:
                            chunk=mkv.exact_read(video,min(65536,left));self._send(process.stdin,chunk,process);left-=len(chunk)
                process.stdin.close();ret=process.wait(timeout=120);log.join()
            if ret:raise ValueError(f'NATIVE_CRC_OR_DECODE_FAILED: {ret}')
            with result_path.open('rb') as f:raw=f.read(65537)
            if len(raw)>65536:raise ValueError('VERIFICATION_RESULT_LIMIT')
            result=json.loads(raw)
            if result['packets']!=self.accepted or result['decoded_frames']!=self.accepted or result['bad_count'] or result['broken_chains'] or result['header_crc']:raise ValueError('NATIVE_VERIFICATION_MISMATCH')
            with self.transaction.video.open('rb') as f:after=hashlib.file_digest(f,'sha256').hexdigest()
            if before!=after:raise ValueError('READ_ONLY_VALIDATION_CHANGED_VIDEO')
            self.report.update(verification=result,final_sha256=after,verification_count=counter+1,
                               space_checks=self.monitor.checks,minimum_free_bytes=self.monitor.minimum_free)
            self.durable.advance('VALIDATED_PRIVATE')
            self.report.update(journal=dict(self.durable.last),sync_metrics=self.durable.metrics)
            self._state(VALIDATED);return self.report
        except BaseException as exc:
            if process is not None:
                if process.poll() is None:process.kill()
                process.wait(timeout=5)
                if process.stdin and not process.stdin.closed:
                    try:process.stdin.close()
                    except OSError:pass
            if log:
                try:log.join()
                except Exception:pass
            self._fail(exc);raise

    def close(self):
        if self.report.get('closed'):return self.report
        if self.state in ('OPEN','RECORDING','STOPPING'):self._fail(RuntimeError('closed before stop/finish/verify'))
        if self.monitor:
            try:self.monitor.close()
            except OSError as exc:self._fail(exc);raise
        if self.control:self.control.close();self.control=None
        if self.durable:
            self.report.update(journal=dict(self.durable.last) if self.durable.last else None,sync_metrics=self.durable.metrics)
            self.durable.close()
        self.report['closed']=True
        return self.report


@dataclass(frozen=True)
class ExperimentalStorageFactory:
    """Explicit factory: development fixtures or Full camera-owner-v3 ingress."""
    native: Path
    provenance: str
    crop: tuple|None = None
    frame_oracle: bool = False
    faults: NativeFaults|None = None
    available: object = None
    phase: object = None
    checkpoint_interval: float = 1.0
    checkpoint_bytes: int = 64*1024**2

    def __call__(self,path,header,*,fail_after=0,byte_limit=0,spatial=None):
        if self.provenance=='camera-owner-v3':
            from .storage_camera import CameraStorageWorker
            if fail_after or byte_limit:raise UnsupportedStorageProfile('LEGACY_FAULT_OPTIONS_UNSUPPORTED_V3')
            return CameraStorageWorker(path,header,self.native,spatial=spatial)
        if fail_after or byte_limit or spatial is not None:raise UnsupportedStorageProfile('LEGACY_WORKER_OPTIONS_REQUIRE_EXPLICIT_STORAGE_PROFILE')
        contract=StreamContract.from_wire(header)  # old v2 rejected, not guessed
        contract.validate()
        if self.provenance not in ('fixture','synthetic'):raise UnsupportedStorageProfile('DEVELOPMENT_SOURCE_REQUIRED_NO_CAMERA')
        path=Path(path)
        output=PrivateOutput.create(path.parent/('.'+path.stem+'.experimental'))
        return ExperimentalStorageAdapter(self.native,crop=self.crop,frame_oracle=self.frame_oracle,faults=self.faults,available=self.available,phase=self.phase,checkpoint_interval=self.checkpoint_interval,checkpoint_bytes=self.checkpoint_bytes).open(contract,output,provenance=self.provenance)
