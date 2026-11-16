"""EXP-4: bounded Linux private transaction, two slots and header undo/WAL.

No recovery or publication. Successful fsync syscalls are the durability boundary;
this is not a guarantee about drive caches, torn writes or power loss.
"""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import time
import uuid

SLOT_SIZE=8192
OWNER_LIMIT=16384
WAL_LIMIT=262144
# Two slots + WAL + owner + 64 KiB filesystem allocation margin.
JOURNAL_RESERVE=2*SLOT_SIZE+WAL_LIMIT+OWNER_LIMIT+65536
PROFILE='linux-ffmpeg8.1.2-live-v3-us-exact-v1'
STATES=('RESERVED','RECORDING','STOPPING','PATCH_PREPARED','PATCH_APPLIED',
        'SEALED','VALIDATED_PRIVATE','RECOVERABLE_ERROR')
TRANSITIONS={
 'RESERVED':{'RECORDING','RECOVERABLE_ERROR'},
 'RECORDING':{'RECORDING','STOPPING','RECOVERABLE_ERROR'},
 'STOPPING':{'STOPPING','PATCH_PREPARED','RECOVERABLE_ERROR'},
 'PATCH_PREPARED':{'PATCH_APPLIED','RECOVERABLE_ERROR'},
 'PATCH_APPLIED':{'SEALED','RECOVERABLE_ERROR'},
 'SEALED':{'VALIDATED_PRIVATE','RECOVERABLE_ERROR'},
 'VALIDATED_PRIVATE':{'VALIDATED_PRIVATE','RECOVERABLE_ERROR'},
 'RECOVERABLE_ERROR':{'RECOVERABLE_ERROR'}}
MAGIC=b'VRJ4SLOT'
FRAME=struct.Struct('<8sII')
NAMES=('video.private.mkv','packets.witness.bin','journal.a','journal.b','header.undo','adapter.state.json')


def encode(document,magic=MAGIC,limit=SLOT_SIZE,*,version=1):
    payload=json.dumps(document,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
    prefix=FRAME.pack(magic,version,len(payload))+payload
    if len(prefix)+32>limit:raise ValueError('RECORD_LIMIT')
    return prefix+hashlib.sha256(prefix).digest()+bytes(limit-len(prefix)-32)


def decode(raw,magic=MAGIC,limit=SLOT_SIZE,*,versions=(1,)):
    if len(raw)!=limit:raise ValueError('TRUNCATED_RECORD')
    m,v,n=FRAME.unpack(raw[:FRAME.size])
    if m!=magic or v not in versions:raise ValueError('RECORD_VERSION_OR_MAGIC')
    end=FRAME.size+n
    if n<=0 or end+32>limit:raise ValueError('RECORD_LENGTH')
    if hashlib.sha256(raw[:end]).digest()!=raw[end:end+32]:raise ValueError('RECORD_CHECKSUM')
    if any(raw[end+32:]):raise ValueError('RECORD_PADDING')
    def unique(pairs):
        d={}
        for k,v in pairs:
            if k in d:raise ValueError('DUPLICATE_FIELD')
            d[k]=v
        return d
    d=json.loads(raw[FRAME.size:end],object_pairs_hook=unique)
    if not isinstance(d,dict):raise ValueError('RECORD_OBJECT_REQUIRED')
    return d


def write_at(fd,data,offset):
    view=memoryview(data);done=0
    while done<len(view):
        try:n=os.pwrite(fd,view[done:],offset+done)
        except InterruptedError:continue
        if n<=0:raise OSError('SHORT_WRITE')
        done+=n


def identity(fd):
    s=os.fstat(fd)
    if not stat.S_ISREG(s.st_mode):raise ValueError('REGULAR_FILE_REQUIRED')
    return [s.st_dev,s.st_ino]


def bounded_read(fd,limit):
    if os.fstat(fd).st_size!=limit:raise ValueError('TRUNCATED_RECORD')
    return os.pread(fd,limit,0)


def validate_record(d,owner,slot):
    if d.get('schema')!=1 or d.get('uuid')!=owner['uuid'] or d.get('profile')!=PROFILE:raise ValueError('JOURNAL_OWNERSHIP_OR_VERSION')
    g=d.get('generation')
    if type(g)!=int or not 1<=g<2**63 or g%2!=slot:raise ValueError('JOURNAL_GENERATION')
    if d.get('state') not in STATES:raise ValueError('JOURNAL_STATE')
    for name in ('received_packets','encoded_packets','witness_written_packets','mux_written_packets','durable_checkpoint_packets','witness_offset','video_offset','cluster_end','cues_start','cues_planned','cues_written'):
        v=d.get(name)
        if type(v)!=int or not 0<=v<2**63:raise ValueError('JOURNAL_COUNTER')
    n=d['durable_checkpoint_packets']
    if n>10**9 or type(d.get('witness_header_bytes'))!=int or not 0<=d['witness_header_bytes']<=60112 or n and d['witness_header_bytes']<112:raise ValueError('JOURNAL_PROFILE_BOUNDS')
    if not n<=d['mux_written_packets']<=d['encoded_packets']<=d['received_packets'] or not n<=d['witness_written_packets']<=d['encoded_packets']:raise ValueError('JOURNAL_COUNT_ORDER')
    if d['cluster_end']!=d['video_offset'] or (n==0)!=(d['video_offset']==0):raise ValueError('JOURNAL_CLUSTER_BOUNDARY')
    if d['video_identity']!=owner['files'][NAMES[0]] or d['witness_identity']!=owner['files'][NAMES[1]]:raise ValueError('JOURNAL_FILE_IDENTITY')
    if type(d.get('header_end'))!=int or not 0<=d['header_end']<=65536 or n and not 0<d['header_end']<d['video_offset']:raise ValueError('JOURNAL_HEADER_END')
    if n and (not isinstance(d.get('witness_header_sha256'),str) or len(d['witness_header_sha256'])!=64):raise ValueError('JOURNAL_WITNESS_HEADER_HASH')
    if n and d['witness_offset']!=d['witness_header_bytes']+56*n:raise ValueError('JOURNAL_WITNESS_OFFSET')
    if not n and d['witness_offset']:raise ValueError('JOURNAL_EMPTY_OFFSET')
    if d['cues_written']>d['cues_planned'] or d['cues_start'] not in (0,d['video_offset']):raise ValueError('JOURNAL_INDEX_RANGE')
    patch=d.get('patch')
    required={'RESERVED':'NONE','RECORDING':'NONE','STOPPING':'NONE','PATCH_PREPARED':'PREPARED','PATCH_APPLIED':'APPLIED','SEALED':'APPLIED','VALIDATED_PRIVATE':'APPLIED'}
    if patch not in ('NONE','PREPARED','APPLIED') or d['state'] in required and patch!=required[d['state']]:raise ValueError('JOURNAL_PATCH_STATE')
    if d['state']=='RESERVED' and any(d[k] for k in ('received_packets','encoded_packets','witness_written_packets','mux_written_packets','durable_checkpoint_packets')):raise ValueError('RESERVED_HAS_PACKETS')
    if d['state'] in ('PATCH_PREPARED','PATCH_APPLIED','SEALED','VALIDATED_PRIVATE') and (not n or d['cues_start']!=d['video_offset'] or d['cues_planned']<18):raise ValueError('JOURNAL_PATCH_RANGE')
    if d['state'] in ('PATCH_APPLIED','SEALED','VALIDATED_PRIVATE') and d['cues_written']!=d['cues_planned']:raise ValueError('JOURNAL_INCOMPLETE_INDEX')
    return d


class DurableTransaction:
    """Single owner; checkpoint thread stops before finalization uses the FDs."""
    def __init__(self,private,contract,native,phase=lambda n,d:None):
        self.private=private;self.path=private.directory;self.phase=phase;self.fds={};self.last=None
        self.metrics={};self.error=None;self.wal=None;self.appended=0
        private.check();self.dirfd=os.open(self.path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        self.ownerfd=None
        try:
            self.ownerfd=os.open('owner.json',os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=self.dirfd)
            fcntl.flock(self.ownerfd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            for name in NAMES:
                self.fds[name]=os.open(name,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=self.dirfd)
            with Path(native).open('rb') as f:native_sha=hashlib.file_digest(f,'sha256').hexdigest()
            self.owner=dict(schema=1,uuid=str(uuid.uuid4()),adapter_version='storage-exp4-v1',profile=PROFILE,
                codec_profile_sha256=hashlib.sha256(contract.wire()).hexdigest(),codec=contract.codec,
                stream_fields=list(contract.fields()),ffmpeg='8.1.2',libavformat=[62,12,102],witness_version=1,
                time_base=[contract.tb_num,contract.tb_den],origin=contract.origin,
                directory=[private.device,private.inode],files={n:identity(fd) for n,fd in self.fds.items()},
                roles={NAMES[0]:'only_video_payload',NAMES[1]:'encoder_output_witness',NAMES[2]:'slot_even',NAMES[3]:'slot_odd',NAMES[4]:'header_undo',NAMES[5]:'volatile_diagnostics'},
                diagnostic_roles={'adapter.state.json':'volatile_diagnostics','writer.result.json':'native_metrics','source.log':'bounded_diagnostics','writer.log':'bounded_diagnostics','verification*.native.json':'read_only_validation','encoder-input.jsonl':'optional_small_fixture_oracle'},
                native_sha256=native_sha,mutable_state='journal.a/journal.b',publication=False)
            write_at(self.ownerfd,encode(self.owner,b'VRJ4OWNR',OWNER_LIMIT),0)
            self.sync(self.ownerfd,'OWNER')
            for name in ('journal.a','journal.b'):
                write_at(self.fds[name],bytes(SLOT_SIZE),0);self.sync(self.fds[name],'RESERVATION')
            for name in (NAMES[0],NAMES[1],NAMES[4]):self.sync(self.fds[name],'RESERVATION')
            self.sync(self.dirfd,'DIRECTORY');parent=os.open(self.path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:self.sync(parent,'PARENT_DIRECTORY')
            finally:os.close(parent)
            d=dict(schema=1,uuid=self.owner['uuid'],profile=PROFILE,generation=0,state='RESERVED',
                video_identity=self.owner['files'][NAMES[0]],witness_identity=self.owner['files'][NAMES[1]],
                received_packets=0,encoded_packets=0,witness_written_packets=0,mux_written_packets=0,
                durable_checkpoint_packets=0,witness_offset=0,witness_header_bytes=0,video_offset=0,cluster_end=0,
                header_end=0,witness_header_sha256=None,cues_start=0,cues_planned=0,cues_written=0,patch='NONE',wal_sha256=None,error=None)
            self.advance('RESERVED',initial=d)
        except BaseException:
            self.close();raise

    def event(self,name,**data):
        self.current_phase=name;self.phase(name,data)

    def sync(self,fd,role):
        self.event('BEFORE_'+role+'_SYNC')
        start=time.monotonic_ns();cpu=time.thread_time_ns();os.fsync(fd)
        elapsed=time.monotonic_ns()-start;cpu=time.thread_time_ns()-cpu
        m=self.metrics.setdefault(role,dict(count=0,total_ns=0,max_ns=0,cpu_ns=0))
        m['count']+=1;m['total_ns']+=elapsed;m['max_ns']=max(m['max_ns'],elapsed);m['cpu_ns']+=cpu
        self.event('AFTER_'+role+'_SYNC',elapsed_ns=elapsed)

    def check_identity(self):
        self.private.check()
        for name,fd in self.fds.items():
            s=os.stat(name,dir_fd=self.dirfd,follow_symlinks=False)
            if not stat.S_ISREG(s.st_mode) or [s.st_dev,s.st_ino]!=self.owner['files'][name] or identity(fd)!=self.owner['files'][name]:raise OSError('TRANSACTION_FILE_IDENTITY_CHANGED')
        s=os.stat('owner.json',dir_fd=self.dirfd,follow_symlinks=False)
        if not stat.S_ISREG(s.st_mode) or identity(self.ownerfd)!=[s.st_dev,s.st_ino]:raise OSError('OWNER_IDENTITY_CHANGED')

    def advance(self,state,initial=None,**changes):
        self.check_identity();old=self.last
        if old and state not in TRANSITIONS[old['state']]:raise ValueError('JOURNAL_TRANSITION')
        d=dict(initial if old is None else old);d.update(changes,state=state,generation=d['generation']+1)
        slot=d['generation']%2;validate_record(d,self.owner,slot)
        if old and any(d[k]<old[k] for k in ('durable_checkpoint_packets','video_offset','witness_offset')):raise ValueError('CHECKPOINT_REGRESSION')
        self.event('BEFORE_JOURNAL_WRITE',state=state,generation=d['generation'])
        fd=self.fds['journal.b' if slot else 'journal.a'];write_at(fd,encode(d),0)
        self.sync(fd,'JOURNAL');self.sync(self.dirfd,'DIRECTORY')
        # No in-memory durable promotion before journal and directory fsync.
        self.last=d
        self.event('JOURNAL_ACCEPTED',state=state,generation=d['generation'],packets=d['durable_checkpoint_packets'])
        return d

    def checkpoint(self,n,end,received,state='RECORDING'):
        from . import storage_mkv as mkv
        self.check_identity();old=self.last;n0=old['durable_checkpoint_packets'];end0=old['video_offset']
        if n<=n0 or end<=end0:raise ValueError('NONADVANCING_CHECKPOINT')
        video=self.fds[NAMES[0]];wit=self.fds[NAMES[1]]
        if os.fstat(video).st_size!=end:raise ValueError('CHECKPOINT_VIDEO_END')
        # Writer is blocked waiting for ACK. Validate *new* complete Clusters,
        # without rescanning old payload or retaining packet history.
        count=0
        with os.fdopen(os.dup(video),'rb',buffering=0) as f:
            if not end0:end0=mkv.topology(self.private.video)['first_cluster']
            header_end=old['header_end'] or end0
            for cluster in mkv.children(f,end0,end):
                if cluster['id']!=0x1F43B675:raise ValueError('CHECKPOINT_NOT_CLUSTER')
                for c in mkv.children(f,cluster['data'],cluster['end']):
                    if c['id'] in (0xA3,0xA0):count+=1
        if count!=n-n0:raise ValueError('CHECKPOINT_INCOMPLETE_CLUSTER_OR_COUNT')
        pre=os.pread(wit,24,0)
        if len(pre)!=24 or pre[:8]!=b'EXW32BIN':raise ValueError('CHECKPOINT_WITNESS_HEADER')
        version,rs,ms,flags=struct.unpack('<4I',pre[8:])
        if (version,rs,flags)!=(1,56,15) or not 88<=ms<=60088:raise ValueError('CHECKPOINT_WITNESS_PROFILE')
        header=24+ms;offset=header+56*n
        metadata=os.pread(wit,ms,24)
        from .storage_protocol import StreamContract
        StreamContract.from_wire(metadata).validate()
        whash=hashlib.sha256(pre+metadata).hexdigest()
        if n0 and old['witness_header_sha256']!=whash:raise ValueError('WITNESS_PROFILE_CHANGED')
        if os.fstat(wit).st_size<offset:raise ValueError('CHECKPOINT_WITNESS_SHORT')
        self.sync(video,'VIDEO');self.sync(wit,'WITNESS')
        self.advance(state,received_packets=max(n,received),encoded_packets=n,witness_written_packets=n,
                     mux_written_packets=n,durable_checkpoint_packets=n,witness_header_bytes=header,
                     witness_offset=offset,video_offset=end,cluster_end=end,header_end=header_end,witness_header_sha256=whash)

    def stopping(self,received):
        self.advance('STOPPING',received_packets=max(received,self.last['received_packets']))

    def prepare(self,detail):
        self.check_identity();d=self.last
        if d['state']!='STOPPING' or detail['video_size']!=d['video_offset'] or [detail['video_device'],detail['video_inode']]!=d['video_identity']:raise ValueError('WAL_BASE_MISMATCH')
        before=detail['header_before'];after=detail['header_after'];ranges=detail['patch_ranges']
        if not 0<len(before)==len(after)<=65536 or len(before)>d['video_offset']:raise ValueError('WAL_HEADER_BOUND')
        # Permit only the exact diff within the parsed header before Cluster 1.
        from .storage_mkv import topology
        if len(before)!=topology(self.private.video)['first_cluster']:raise ValueError('WAL_PAYLOAD_RANGE')
        runs=[]
        for i,(a,b) in enumerate(zip(before,after)):
            if a!=b:
                if runs and runs[-1][1]==i:runs[-1][1]+=1
                else:runs.append([i,i+1])
        if runs!=ranges or not runs:raise ValueError('WAL_PATCH_RANGES')
        if os.pread(self.fds[NAMES[0]],len(before),0)!=before:raise ValueError('WAL_OLD_HEADER_MISMATCH')
        self.sync(self.fds[NAMES[0]],'VIDEO');self.sync(self.fds[NAMES[1]],'WITNESS')
        wal=dict(schema=1,uuid=self.owner['uuid'],video_identity=d['video_identity'],original_size=d['video_offset'],
            final_size=d['video_offset']+detail['index_append_bytes'],cues_start=d['video_offset'],cues_planned=detail['index_append_bytes'],
            before=base64.b64encode(before).decode(),after=base64.b64encode(after).decode(),
            before_sha256=hashlib.sha256(before).hexdigest(),after_sha256=hashlib.sha256(after).hexdigest(),
            ranges=[dict(offset=a,length=z-a,old_sha256=hashlib.sha256(before[a:z]).hexdigest(),new_sha256=hashlib.sha256(after[a:z]).hexdigest()) for a,z in ranges])
        self.event('BEFORE_WAL_WRITE');raw=encode(wal,b'VRJ4UNDO',WAL_LIMIT)
        if os.fstat(self.fds['header.undo']).st_size:raise ValueError('WAL_ALREADY_EXISTS_NO_RECOVERY')
        write_at(self.fds['header.undo'],raw,0);self.sync(self.fds['header.undo'],'WAL');self.sync(self.dirfd,'DIRECTORY')
        self.event('BEFORE_PATCH_PREPARED')
        self.advance('PATCH_PREPARED',patch='PREPARED',wal_sha256=hashlib.sha256(raw).hexdigest(),
                     cues_start=d['video_offset'],cues_planned=detail['index_append_bytes'])
        self.wal=wal;self.before=before;self.after=after;self.ranges=ranges
        self.event('AFTER_PATCH_PREPARED')

    def append(self,out,data):
        self.check_identity()
        if not self.wal or self.last['state']!='PATCH_PREPARED':raise ValueError('APPEND_REQUIRES_WAL')
        expected=self.wal['original_size']+self.appended
        if identity(out.fileno())!=self.last['video_identity'] or out.tell()!=expected or os.fstat(out.fileno()).st_size!=expected or self.appended+len(data)>self.wal['cues_planned']:raise ValueError('CUES_APPEND_RANGE')
        self.event('BEFORE_CUES_WRITE',offset=expected,bytes=len(data))
        from .storage_mkv import write_exact
        write_exact(out,data);self.appended+=len(data)
        self.event('AFTER_CUES_WRITE',offset=expected,bytes=len(data),appended=self.appended)

    def patch(self,out,a,z):
        self.check_identity()
        if not self.wal or self.last['state']!='PATCH_PREPARED' or [a,z] not in self.ranges or self.appended!=self.wal['cues_planned'] or identity(out.fileno())!=self.last['video_identity'] or os.fstat(out.fileno()).st_size!=self.wal['final_size']:raise ValueError('UNAUTHORIZED_HEADER_PATCH')
        if os.pread(out.fileno(),z-a,a)!=self.before[a:z]:raise ValueError('HEADER_CHANGED_BEFORE_WRITE')
        self.event('BEFORE_HEADER_WRITE',offset=a,bytes=z-a)
        write_at(out.fileno(),self.after[a:z],a)
        self.event('AFTER_HEADER_WRITE',offset=a,bytes=z-a)

    def applied(self):
        self.check_identity()
        if os.pread(self.fds[NAMES[0]],len(self.after),0)!=self.after:raise ValueError('PARTIAL_HEADER_PATCH')
        self.sync(self.fds[NAMES[0]],'VIDEO')
        self.advance('PATCH_APPLIED',patch='APPLIED',cues_written=self.appended)

    def sealed(self):
        self.event('BEFORE_SEALED');self.sync(self.fds[NAMES[0]],'VIDEO');self.sync(self.fds[NAMES[1]],'WITNESS')
        self.advance('SEALED');self.event('AFTER_SEALED')

    def failure(self,exc):
        self.error=str(exc)[:1024]
        if self.last:self.advance('RECOVERABLE_ERROR',error=self.error,error_phase=getattr(self,'current_phase','UNKNOWN'))

    def close(self):
        for fd in self.fds.values():os.close(fd)
        self.fds={}
        if self.ownerfd is not None:os.close(self.ownerfd);self.ownerfd=None
        if self.dirfd is not None:os.close(self.dirfd);self.dirfd=None


def inspect(directory):
    """Read-only, bounded inspector. Never adopts, repairs or publishes."""
    path=Path(directory);df=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW);fds={}
    result=dict(schema=1,slots={},latest=None,issues=[],repair_performed=False,video_integrity='NOT_ESTABLISHED')
    try:
        def read(name,limit):
            fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=df);fds[name]=fd
            return bounded_read(fd,limit)
        owner=decode(read('owner.json',OWNER_LIMIT),b'VRJ4OWNR',OWNER_LIMIT)
        if type(owner['schema'])!=int or owner['schema']!=1 or owner['profile']!=PROFILE or not isinstance(owner['uuid'],str) or str(uuid.UUID(owner['uuid']))!=owner['uuid']:raise ValueError('OWNER_SCHEMA')
        s=os.fstat(df)
        if owner['directory']!=[s.st_dev,s.st_ino]:raise ValueError('DIRECTORY_IDENTITY')
        result['uuid']=owner['uuid'];valid=[]
        for slot,name in enumerate(('journal.a','journal.b')):
            try:
                raw=read(name,SLOT_SIZE)
                if identity(fds[name])!=owner['files'][name]:raise ValueError('SLOT_IDENTITY')
                d=validate_record(decode(raw),owner,slot);valid.append(d);result['slots'][name]=dict(valid=True,generation=d['generation'],state=d['state'])
            except (OSError,ValueError,KeyError,TypeError) as e:result['slots'][name]=dict(valid=False,error=str(e))
        valid.sort(key=lambda d:d['generation'])
        if len(valid)==2:
            a,b=valid
            if b['generation']!=a['generation']+1 or b['state'] not in TRANSITIONS[a['state']] or any(b[k]<a[k] for k in ('durable_checkpoint_packets','video_offset','witness_offset')):
                result['issues'].append('CONFLICTING_JOURNAL_GENERATIONS');valid=[]
        if valid:result['latest']=valid[-1]
        else:result['issues'].append('NO_ACCEPTABLE_JOURNAL')
        for name in NAMES[:2]+('header.undo',):
            fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=df);fds[name]=fd
            if identity(fd)!=owner['files'][name]:result['issues'].append('FILE_IDENTITY:'+name)
        d=result['latest']
        if d:
            n=d['durable_checkpoint_packets']
            if n:
                try:
                    from . import storage_mkv as mkv
                    count=0
                    with os.fdopen(os.dup(fds[NAMES[0]]),'rb',buffering=0) as f:
                        for cluster in mkv.children(f,d['header_end'],d['video_offset']):
                            if cluster['id']!=0x1F43B675:raise ValueError('DURABLE_PREFIX_NOT_CLUSTER')
                            for c in mkv.children(f,cluster['data'],cluster['end']):
                                if c['id'] in (0xA3,0xA0):count+=1
                    if count!=n:raise ValueError('DURABLE_PREFIX_COUNT')
                    head=os.pread(fds[NAMES[1]],d['witness_header_bytes'],0)
                    if hashlib.sha256(head).hexdigest()!=d['witness_header_sha256']:raise ValueError('DURABLE_WITNESS_PROFILE')
                    result['prefix_structure_packets']=count
                except (OSError,ValueError) as e:result['issues'].append(str(e))
            if d['cues_start']:
                observed=max(0,os.fstat(fds[NAMES[0]]).st_size-d['cues_start'])
                result['index']=dict(start=d['cues_start'],planned=d['cues_planned'],observed_bytes=observed,journal_written=d['cues_written'],sealed=d['state'] in ('SEALED','VALIDATED_PRIVATE'))
                if observed>d['cues_planned']:result['issues'].append('INDEX_EXCEEDS_PLAN')
            for name,offset in ((NAMES[0],d['video_offset']+d['cues_written']),(NAMES[1],d['witness_offset'])):
                if os.fstat(fds[name]).st_size<offset:result['issues'].append('MISSING_DURABLE_DATA:'+name)
            if d['patch']=='NONE' and os.fstat(fds['header.undo']).st_size:
                result['issues'].append('WAL_NOT_ACCEPTED_IN_JOURNAL')
            if d['patch']!='NONE':
                raw=bounded_read(fds['header.undo'],WAL_LIMIT);wal=decode(raw,b'VRJ4UNDO',WAL_LIMIT)
                if wal['uuid']!=owner['uuid'] or wal['video_identity']!=d['video_identity'] or hashlib.sha256(raw).hexdigest()!=d['wal_sha256']:raise ValueError('WAL_OWNERSHIP_OR_CHECKSUM')
                footer=os.pread(fds[NAMES[1]],48,d['witness_offset'])
                if len(footer)!=48 or footer[:8]!=b'EXW32END' or int.from_bytes(footer[8:16],'little')!=d['durable_checkpoint_packets'] or os.fstat(fds[NAMES[1]]).st_size!=d['witness_offset']+48:result['issues'].append('MISSING_OR_CONFLICTING_FINAL_WITNESS_FOOTER')
                before=base64.b64decode(wal['before'],validate=True);after=base64.b64decode(wal['after'],validate=True)
                if not 0<len(before)==len(after)<=65536 or hashlib.sha256(before).hexdigest()!=wal['before_sha256'] or hashlib.sha256(after).hexdigest()!=wal['after_sha256']:raise ValueError('WAL_HEADER_CHECKSUM')
                observed=os.pread(fds[NAMES[0]],len(before),0)
                result['header_state']='ORIGINAL' if observed==before else 'APPLIED' if observed==after else 'PARTIAL_OR_CONFLICT'
                if result['header_state']=='PARTIAL_OR_CONFLICT' or d['patch']=='APPLIED' and observed!=after:result['issues'].append('HEADER_PATCH_INCONSISTENT')
        return result
    except (OSError,ValueError,KeyError,TypeError) as e:
        result['issues'].append(str(e));return result
    finally:
        for fd in fds.values():os.close(fd)
        os.close(df)


if __name__=='__main__':
    import sys
    report=inspect(sys.argv[1]);print(json.dumps(report,indent=2));sys.exit(bool(report['issues']))
