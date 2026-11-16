"""Full RecordGate queue -> exact v3 adapter; no camera API or alternate owner."""
from dataclasses import replace
from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import struct
import threading
import time
from .storage_protocol import StreamContract,EncodedPacket,FRAME,FFV1,microseconds
from .storage import ExperimentalStorageAdapter,PrivateOutput
from . import storage_journal as j,storage_publication as pub
from .storage_budget import durable_stop_reserve
from .le_startup import Stability,clock_sample

STAMP=struct.Struct('<Q')
LEDGER_MAGIC=b'VRGTS001'
RECEIPT_LIMIT=65536
SCOPE='recordgate-owner-period-v1'


def add_storage_arguments(parser):
    parser.add_argument('--storage-backend',choices=('legacy','experimental-v3'),default='legacy',help='explicit storage factory; legacy remains default, no fallback')
    parser.add_argument('--storage-native',type=Path,default=None,help='separately built storage_native helper for experimental-v3')


def configure_backend(args):
    backend=getattr(args,'storage_backend','legacy')
    if backend=='legacy':return None
    if backend!='experimental-v3':raise ValueError('unsupported storage backend')
    native=getattr(args,'storage_native',None)
    if native is None:raise ValueError('experimental-v3 requires --storage-native PATH (build with storage_build.sh into a separate directory)')
    args.storage_native=Path(native).resolve(strict=True)
    if not os.access(args.storage_native,os.X_OK):raise ValueError('storage helper is not executable')
    # Validate support before opening/configuring a real camera.
    df=pub.secure_dir(args.output.resolve().parent)
    try:pub.filesystem(df)
    finally:os.close(df)
    args.transport='nut'  # Matroska transport would quantize before v3 ingress.
    from .storage import ExperimentalStorageFactory
    return ExperimentalStorageFactory(args.storage_native,'camera-owner-v3')


class CameraStorageWorker:
    def __init__(self,path,header,native,*,spatial=None):
        from .session import BudgetQueue
        self.path=Path(path);self.contract=StreamContract.from_wire(header);self.native=Path(native)
        self.crop=tuple(spatial['crop_bounds']) if spatial and spatial['recording_mode']=='roi' else None
        self.queue=BudgetQueue();self.error=None;self.adapter=None;self.feeder=None;self.done=threading.Event()
        self.output=PrivateOutput.create(self.path.parent/('.'+self.path.stem+'.experimental'))
        self.ledger=(self.output.directory/'owner.timestamps').open('xb',buffering=0)
        self.count=0;self.first=self.last=self.first_index=self.last_index=None;self.last_observed=None
        self.stats=dict(min_interval_us=None,max_interval_us=None,duplicate_pts=0,source_gap_count=0,suspected_missing_frames=0)
        self.criteria=Stability(float(Fraction(self.contract.rate_num,self.contract.rate_den))).criteria
        self.metrics={};self.thread=threading.Thread(target=self._send,daemon=True);self.thread.start()
    @property
    def process(self):return self.adapter.source if self.adapter is not None else None
    def enqueue(self,raw,observed_ns):self.queue.put(raw[:FRAME.size]+STAMP.pack(observed_ns)+raw[FRAME.size:])
    def _send(self):
        try:
            while (raw:=self.queue.get()) is not None:
                f=FRAME.unpack(raw[:FRAME.size]);observed=STAMP.unpack(raw[FRAME.size:FRAME.size+8])[0]
                packet=EncodedPacket(self.count,f[1],f[2],f[3],raw[FRAME.size+8:],f[5],f[6])
                if self.adapter is None:
                    self.contract=replace(self.contract,origin=packet.pts);self.first=packet.pts;self.first_index=f[0]
                    self.ledger.write(LEDGER_MAGIC+struct.pack('<I',len(self.contract.wire()))+self.contract.wire())
                    self.adapter=ExperimentalStorageAdapter(self.native,crop=self.crop).open(self.contract,self.output,provenance='camera-owner-v3')
                self.ledger.write(raw[:FRAME.size+8])
                if self.last is not None:
                    if f[0]!=self.last_index+1:raise ValueError('OWNER_PACKET_SEQUENCE_GAP')
                    dt=microseconds(packet.pts-self.last,self.contract.tb_num,self.contract.tb_den)
                    if not dt:self.stats['duplicate_pts']+=1;raise ValueError('NONINCREASING_OWNER_PTS')
                    self.stats['min_interval_us']=dt if self.stats['min_interval_us'] is None else min(dt,self.stats['min_interval_us'])
                    self.stats['max_interval_us']=dt if self.stats['max_interval_us'] is None else max(dt,self.stats['max_interval_us'])
                    nominal=1000000*self.contract.rate_den/self.contract.rate_num
                    # Reuse the accepted camera profile: ELP's normal 200 FPS
                    # source timestamps alternate roughly 4/8 ms. A new 1.5x
                    # period rule would reject that already accepted cadence.
                    if dt/1000000>self.criteria['maximum_source_gap_s']:
                        self.stats['source_gap_count']+=1;self.stats['suspected_missing_frames']+=max(1,round(dt/nominal)-1)
                        raise ValueError('OWNER_TIMESTAMP_GAP: possible missing source frames; private evidence retained')
                self.adapter.monitor.check(pub.publication_reserve(self.count+1)+RECEIPT_LIMIT+131072+56+durable_stop_reserve(self.count+1,len(packet.payload)))
                self.adapter.accept(packet,provenance='accepted_ffv1' if self.contract.codec==FFV1 else 'source_mjpeg')
                self.count+=1;self.last=packet.pts;self.last_index=f[0];self.last_observed=observed
        except Exception as exc:self.error=str(exc);self.queue.close(abort=True)
        finally:
            try:os.fsync(self.ledger.fileno());self.ledger.close()
            except OSError as exc:self.error=self.error or str(exc)
            self.done.set()
    def finish(self,abort=False):
        self.queue.close(abort=abort);self.thread.join(120)
        if self.thread.is_alive():
            self.error=self.error or 'v3 sender did not stop'
            if self.adapter:self.adapter._fail(TimeoutError(self.error))
            self.thread.join(10)
            if self.thread.is_alive():raise TimeoutError('v3 sender did not stop after owned native termination')
        if abort:self.error=self.error or 'recording aborted'
        if self.error:
            if self.adapter:self.adapter.close()
            return self.error
        try:
            if not self.adapter or self.count<2:raise ValueError('no complete recording period')
            t=time.monotonic();self.adapter.stop();self.metrics['drain_stop_s']=time.monotonic()-t
        except Exception as exc:
            self.error=str(exc)
            if self.adapter:self.adapter.close()
        return self.error
    def finalize(self,doc):
        if self.error:raise RuntimeError(self.error)
        stop=doc['owner_period_at_stop'];n=doc['accepted_packets']
        if not stop['source_alive'] or not stop['normal_stop'] or stop['source_error'] or n!=self.count or self.stats['source_gap_count'] or self.stats['duplicate_pts']:raise ValueError('OWNER_PERIOD_NOT_COMPLETE')
        if (stop['monotonic_ns']-self.last_observed)/1e9>self.criteria['maximum_observation_gap_s']:raise ValueError('OWNER_DELIVERY_STALE_AT_STOP')
        elapsed=microseconds(self.last-self.first,self.contract.tb_num,self.contract.tb_den)
        fps=(self.count-1)*1000000/elapsed if elapsed else 0
        if abs(fps/(self.contract.rate_num/self.contract.rate_den)-1)>.05:raise ValueError('OWNER_PERIOD_FPS_OUTSIDE_ACCEPTED_PROFILE')
        t=time.monotonic();self.adapter.finish();self.metrics['finalization_s']=time.monotonic()-t
        t=time.monotonic();self.adapter.verify();self.metrics['integrity_s']=time.monotonic()-t
        self.adapter.close()  # release owner flock before EXP-6 publication
        report=self.adapter.report;writer=report['writer']
        doc['storage_counts']=dict(owner_received_in_selected_period=n,accepted=self.count,encoded=report['source_metrics']['packets'],
            witness_written=writer['packets'],mux_written=writer['packets'],durable_checkpoint=report['journal']['durable_checkpoint_packets'],
            source_sequence_available=False,missing_sensor_frames=None,**self.stats)
        doc['v3_storage_metrics']=dict(timings=deepcopy(self.metrics),source=report['source_metrics'],writer=writer,
            video_payload_extra_write_bytes=0,owner_ledger_bytes=(self.output.directory/'owner.timestamps').stat().st_size)
        ledger=self.output.directory/'owner.timestamps'
        with ledger.open('rb') as f:ledger_sha=hashlib.file_digest(f,'sha256').hexdigest()
        c=self.contract;owner=j.decode((self.output.directory/'owner.json').read_bytes(),b'VRJ4OWNR',j.OWNER_LIMIT)
        period=dict(schema=1,uuid=owner['uuid'],count=n,first_owner_index=self.first_index,last_owner_index=self.last_index,
            first_source_pts=self.first,last_source_pts=self.last,time_base=[c.tb_num,c.tb_den],origin=c.origin,
            source_alive_at_stop=True,normal_stop=True,source_error=None,sequence_available=False,
            missing_sensor_frames=None,measured_fps=fps,statistics=self.stats,
            ledger=dict(name='owner.timestamps',identity=[ledger.stat().st_dev,ledger.stat().st_ino],size=ledger.stat().st_size,sha256=ledger_sha),
            clock_stop=stop,context=deepcopy(doc))
        receipt=self.output.directory/'recordgate.approval'
        with receipt.open('xb') as out:out.write(j.encode(period,b'VRGAPP01',RECEIPT_LIMIT));out.flush();os.fsync(out.fileno())
        df=os.open(self.output.directory,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(df)
        finally:os.close(df)
        approval=dict(uuid=owner['uuid'],expected_packets=n,first_pts_us=0,last_pts_us=elapsed,complete=True,scope=SCOPE)
        t=time.monotonic();result=pub.publish(self.output.directory,self.path.parent,self.path.stem,self.native,approval=approval)
        self.metrics['publication_s']=time.monotonic()-t
        if not result['success']:raise ValueError('V3_PUBLICATION_FAILED: '+str(result))
        return dict(publication=result,metrics=self.metrics,period=period,storage=self.adapter.report)
