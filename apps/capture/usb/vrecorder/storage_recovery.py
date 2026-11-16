"""EXP-5 explicit private recovery. No camera, auto-recovery or publication.

Inspection proves bytes readable *now*, never historic power-loss persistence.
Recovery v2 journals are deliberately rejected by the EXP-4-only v1 reader.
"""
from dataclasses import replace
import base64
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import threading
from types import SimpleNamespace
import uuid
import zlib

from . import storage_journal as j
from . import storage_mkv as mkv
from .storage_protocol import StreamContract,EncodedPacket,FRAME,MAX_PACKETS,microseconds

PLAN_LIMIT=32768
TAIL_HEADER=16384
TAIL_LIMIT=1048576  # combined saved video/witness suffix, not a second video
RECOVERY_RESERVE=PLAN_LIMIT+j.WAL_LIMIT+TAIL_HEADER+TAIL_LIMIT+65536
RECOVERY_STATES=('RECOVERY_PREPARED','RECOVERY_APPLYING','RECOVERED_PRIVATE','RECOVERED_PARTIAL')
ARTIFACTS=('recovery.undo','recovery.tail','recovery.plan')


class Blocked(ValueError):
    def __init__(self,reason,kind='RECOVERY_BLOCKED'):super().__init__(reason);self.kind=kind


def digest_fd(fd,start=0,end=None):
    h=hashlib.sha256();end=os.fstat(fd).st_size if end is None else end
    while start<end:
        b=os.pread(fd,min(65536,end-start),start)
        if not b:raise Blocked('MISSING_BYTES','CORRUPT_EVIDENCE')
        h.update(b);start+=len(b)
    return h.hexdigest()


class ReadFile(io.RawIOBase):
    def __init__(self,fd,size,header=b'',footer=b'',footer_offset=None):
        self.fd=os.dup(fd);self.size=size;self.header=header;self.footer=footer
        self.footer_offset=size-len(footer) if footer_offset is None else footer_offset;self.pos=0
    def readable(self):return True
    def seekable(self):return True
    def tell(self):return self.pos
    def seek(self,offset,whence=0):
        p=offset if whence==0 else self.pos+offset if whence==1 else self.size+offset
        if p<0:raise ValueError('NEGATIVE_SEEK')
        self.pos=p;return p
    def read(self,n=-1):
        if n<0:raise ValueError('UNBOUNDED_RECOVERY_READ')
        n=min(n,max(0,self.size-self.pos));start=self.pos;end=start+n
        raw=bytearray(os.pread(self.fd,n,start));raw.extend(bytes(n-len(raw)))
        for a,b in ((0,self.header),(self.footer_offset,self.footer)):
            lo=max(start,a);hi=min(end,a+len(b))
            if hi>lo:raw[lo-start:hi-start]=b[lo-a:hi-a]
        self.pos=end;return bytes(raw)
    def close(self):
        if not self.closed:os.close(self.fd)
        super().close()


class View:
    storage_read_view=True
    def __init__(self,fd,size=None,header=b'',footer=b'',footer_offset=None):
        self.fd=fd;self.size=os.fstat(fd).st_size if size is None else size
        self.header=header;self.footer=footer;self.footer_offset=footer_offset
    def open(self,mode='rb',**kwargs):
        if mode!='rb':raise Blocked('READ_ONLY_VIEW')
        return ReadFile(self.fd,self.size,self.header,self.footer,self.footer_offset)
    def stat(self):return SimpleNamespace(st_size=self.size,st_dev=os.fstat(self.fd).st_dev,st_ino=os.fstat(self.fd).st_ino)


class Locked:
    def __init__(self,directory,write=False):
        self.path=Path(directory);self.fds={};self.df=None;self.ownerfd=None;self.write=write
        try:
            self.df=os.open(self.path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            self.ownerfd=os.open('owner.json',(os.O_RDWR if write else os.O_RDONLY)|os.O_NOFOLLOW,dir_fd=self.df)
            try:fcntl.flock(self.ownerfd,(fcntl.LOCK_EX if write else fcntl.LOCK_SH)|fcntl.LOCK_NB)
            except BlockingIOError:raise Blocked('RECOVERY_ALREADY_ACTIVE' if write else 'OWNER_LOCK_HELD','ACTIVE_TRANSACTION')
            self.owner=j.decode(j.bounded_read(self.ownerfd,j.OWNER_LIMIT),b'VRJ4OWNR',j.OWNER_LIMIT)
            o=self.owner
            if type(o.get('schema'))!=int or o.get('schema')!=1 or o.get('profile')!=j.PROFILE or str(uuid.UUID(o['uuid']))!=o['uuid']:raise Blocked('OWNER_PROFILE','UNSUPPORTED_PROFILE')
            if o['directory']!=[os.fstat(self.df).st_dev,os.fstat(self.df).st_ino]:raise Blocked('DIRECTORY_IDENTITY','OWNERSHIP_CONFLICT')
            self.owner_id=j.identity(self.ownerfd)
            for name in j.NAMES:
                fd=os.open(name,(os.O_RDWR if write else os.O_RDONLY)|os.O_NOFOLLOW,dir_fd=self.df);self.fds[name]=fd
                if j.identity(fd)!=o['files'][name]:raise Blocked('FILE_IDENTITY:'+name,'OWNERSHIP_CONFLICT')
            self.check()
        except BaseException:self.close();raise
    def check(self):
        if [self.path.lstat().st_dev,self.path.lstat().st_ino]!=self.owner['directory'] or self.path.is_symlink():raise Blocked('DIRECTORY_CHANGED','OWNERSHIP_CONFLICT')
        for name,fd in [('owner.json',self.ownerfd),*self.fds.items()]:
            s=os.stat(name,dir_fd=self.df,follow_symlinks=False)
            expect=self.owner_id if name=='owner.json' else self.owner['files'][name] if name in self.owner['files'] else self.artifact_ids[name]
            if not stat.S_ISREG(s.st_mode) or [s.st_dev,s.st_ino]!=expect or j.identity(fd)!=expect:raise Blocked('FILE_CHANGED:'+name,'OWNERSHIP_CONFLICT')
    def close(self):
        for fd in self.fds.values():os.close(fd)
        self.fds={}
        if self.ownerfd is not None:os.close(self.ownerfd);self.ownerfd=None
        if self.df is not None:os.close(self.df);self.df=None
    def __enter__(self):return self
    def __exit__(self,*args):self.close()


def validate_record(d,o,slot,version):
    if type(d.get('schema'))!=int or d.get('schema')!=version:raise ValueError('JOURNAL_FRAME_SCHEMA')
    if version==1:return j.validate_record(d,o,slot)
    if d.get('state') not in RECOVERY_STATES:raise ValueError('RECOVERY_STATE')
    copy=dict(d,schema=1,state='RECOVERABLE_ERROR');j.validate_record(copy,o,slot)
    r=d['recovery']
    if r['schema']!=1 or r['plan_identity'][0]!=o['directory'][0] or len(r['plan_sha256'])!=64 or type(r['base_generation'])!=int or r['base_generation']>=d['generation']:raise ValueError('RECOVERY_PLAN_REFERENCE')
    return d


def records(h):
    valid=[];slots={}
    if any(os.fstat(h.fds[name]).st_size>j.SLOT_SIZE for name in ('journal.a','journal.b')):raise Blocked('OVERSIZED_JOURNAL_EVIDENCE','CORRUPT_EVIDENCE')
    for slot,name in enumerate(('journal.a','journal.b')):
        try:
            raw=j.bounded_read(h.fds[name],j.SLOT_SIZE);version=j.FRAME.unpack(raw[:j.FRAME.size])[1]
            decoded=j.decode(raw,versions=(1,2))
            if decoded.get('uuid')!=h.owner['uuid']:raise Blocked('JOURNAL_UUID_CONFLICT','OWNERSHIP_CONFLICT')
            d=validate_record(decoded,h.owner,slot,version)
            valid.append(d);slots[name]=dict(valid=True,generation=d['generation'],state=d['state'],schema=version)
        except Blocked:raise
        except (ValueError,KeyError,TypeError,OSError) as e:slots[name]=dict(valid=False,error=str(e))
    valid.sort(key=lambda d:d['generation'])
    if len(valid)==2:
        a,b=valid
        okay=b['generation']==a['generation']+1
        if a['schema']==b['schema']==1:okay &= b['state'] in j.TRANSITIONS[a['state']] and all(b[k]>=a[k] for k in ('durable_checkpoint_packets','video_offset','witness_offset'))
        elif a['schema']==1 and b['schema']==2:okay &= b['state']=='RECOVERY_PREPARED' and b['recovery']['base_generation']==a['generation']
        elif a['schema']==b['schema']==2:
            okay &= a['recovery']==b['recovery'] and b['state'] in {'RECOVERY_PREPARED':('RECOVERY_APPLYING',),'RECOVERY_APPLYING':('RECOVERED_PRIVATE','RECOVERED_PARTIAL')} .get(a['state'],())
        else:okay=False
        if not okay:raise Blocked('CONFLICTING_JOURNAL_GENERATIONS','CORRUPT_EVIDENCE')
    if not valid:raise Blocked('NO_VALID_JOURNAL','CORRUPT_EVIDENCE')
    return valid,slots


def witness_header(fd):
    if not os.fstat(fd).st_size:raise Blocked('NO_WITNESS_DATA')
    pre=os.pread(fd,24,0)
    if len(pre)!=24 or pre[:8]!=b'EXW32BIN':raise Blocked('WITNESS_HEADER','CORRUPT_EVIDENCE')
    version,rs,ms,flags=struct.unpack('<4I',pre[8:])
    if (version,rs,flags)!=(1,56,15) or not 88<=ms<=60088:raise Blocked('WITNESS_PROFILE','UNSUPPORTED_PROFILE')
    metadata=os.pread(fd,ms,24);c=StreamContract.from_wire(metadata);c.validate()
    if c.codec!=33:raise Blocked('WITNESS_NOT_FFV1','UNSUPPORTED_PROFILE')
    return c,24+ms,hashlib.sha256(pre+metadata).hexdigest()


def witness_view(fd,n,header):
    end=header+56*n
    if os.fstat(fd).st_size<end:raise Blocked('WITNESS_PREFIX_MISSING','CORRUPT_EVIDENCE')
    footer=b'EXW32END'+struct.pack('<Q',n)+bytes.fromhex(digest_fd(fd,0,end))
    return View(fd,end+48,footer=footer,footer_offset=end),footer


def native_verify(native,video,wit,n):
    """Real FFV1 CRC/pixel decode, bounded diagnostics and packet streaming."""
    from .storage import ExperimentalStorageAdapter
    w=mkv.Witness(wit);c=replace(w.contract,origin=0,tb_num=1,tb_den=1000000);w.file.close()
    p=subprocess.Popen([str(native),'verify'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,bufsize=0,start_new_session=True)
    buffers=[bytearray(),bytearray()];errors=[]
    def drain(pipe,index):
        try:
            while True:
                b=pipe.read(4096)
                if not b:break
                if len(buffers[index])+len(b)>65536:raise ValueError('NATIVE_DIAGNOSTIC_LIMIT')
                buffers[index].extend(b)
        except BaseException as e:errors.append(str(e));p.kill()
        finally:pipe.close()
    threads=[threading.Thread(target=drain,args=(pipe,k)) for k,pipe in enumerate((p.stdout,p.stderr))]
    for t in threads:t.start()
    try:
        os.set_blocking(p.stdin.fileno(),False);send=lambda b:ExperimentalStorageAdapter._send(p.stdin,b,p)
        send(c.wire())
        with video.open('rb') as f:
            for k,b in enumerate(mkv.blocks(video)):
                dur=b['duration'] or 0;send(FRAME.pack(k,b['pts'],b['pts'],dur,b['size'],int(b['key']),2 if dur else 0,0));f.seek(b['payload']);left=b['size']
                while left:
                    chunk=mkv.exact_read(f,min(65536,left));send(chunk);left-=len(chunk)
        p.stdin.close();ret=p.wait(timeout=120)
        for t in threads:t.join(5)
        if errors or ret or any(t.is_alive() for t in threads):raise Blocked('NATIVE_CRC_OR_DECODE:'+bytes(buffers[1]).decode(errors='replace')[:2048],'CORRUPT_EVIDENCE')
        d=json.loads(buffers[0])
        if d['packets']!=n or d['decoded_frames']!=n or d['bad_count'] or d['broken_chains'] or d['header_crc']:raise Blocked('NATIVE_COUNT_OR_CRC','CORRUPT_EVIDENCE')
        return d
    finally:
        if p.poll() is None:p.kill()
        p.wait(timeout=5)
        if not p.stdin.closed:p.stdin.close()
        for t in threads:t.join(5)


def wal_read(h):
    fd=h.fds['header.undo'];size=os.fstat(fd).st_size
    if not size:return None,None
    try:
        raw=j.bounded_read(fd,j.WAL_LIMIT);w=j.decode(raw,b'VRJ4UNDO',j.WAL_LIMIT)
        if w['uuid']!=h.owner['uuid'] or w['video_identity']!=h.owner['files'][j.NAMES[0]]:raise ValueError('WAL_IDENTITY')
        before=base64.b64decode(w['before'],validate=True);after=base64.b64decode(w['after'],validate=True)
        if not 0<len(before)==len(after)<=65536 or hashlib.sha256(before).hexdigest()!=w['before_sha256'] or hashlib.sha256(after).hexdigest()!=w['after_sha256']:raise ValueError('WAL_HEADER_HASH')
        if w['original_size']!=w['cues_start'] or w['final_size']!=w['original_size']+w['cues_planned']:raise ValueError('WAL_SIZE')
        ranges=diff_ranges(before,after)
        expected=[dict(offset=a,length=z-a,old_sha256=hashlib.sha256(before[a:z]).hexdigest(),new_sha256=hashlib.sha256(after[a:z]).hexdigest()) for a,z in ranges]
        if w['ranges']!=expected:raise ValueError('WAL_RANGES')
        return dict(w,before_bytes=before,after_bytes=after),hashlib.sha256(raw).hexdigest()
    except (ValueError,KeyError,TypeError) as e:raise Blocked(str(e),'CORRUPT_EVIDENCE')


def diff_ranges(before,after):
    runs=[]
    for k,(a,b) in enumerate(zip(before,after)):
        if a!=b:
            if runs and runs[-1][1]==k:runs[-1][1]+=1
            else:runs.append([k,k+1])
    return runs


def index_bytes(view,summary):
    topo=mkv.topology(view);body=summary['cue_body_bytes']+6
    yield (0x1C53BB6B).to_bytes(4,'big')+mkv.length(body,8)+mkv.eb(0xBF,summary['cue_crc32'].to_bytes(4,'little'))
    for packet in mkv.blocks(view):
        if packet['key']:yield mkv.cue(packet,topo['segment']['data'])


def prefix_index(fd,start,view,summary):
    """A partially appended index must be an exact prefix of the planned Cues."""
    available=os.fstat(fd).st_size-start;pos=0;okay=True
    for chunk in index_bytes(view,summary):
        n=min(len(chunk),max(0,available-pos))
        if n and os.pread(fd,n,start+pos)!=chunk[:n]:okay=False
        pos+=len(chunk)
    return okay and 0<=available<=pos,pos,available


def scan(h,header,c,wh):
    """Commit candidate only at a whole CRC-valid Cluster/witness boundary."""
    fd=h.fds[j.NAMES[0]];wf=h.fds[j.NAMES[1]];size=os.fstat(fd).st_size
    view=View(fd,header=header);topo=mkv.topology(view);start=topo['first_cluster'];end=start;n=0;reason=None;last=None
    with view.open('rb') as f:
        pos=start
        while pos<size:
            try:
                f.seek(pos);cluster=mkv.element(f,size)
                if cluster['unknown']:raise ValueError('UNKNOWN_CLUSTER')
                if cluster['id']!=0x1F43B675:
                    if cluster['id']==0x1C53BB6B:break
                    raise ValueError('UNKNOWN_TAIL_ELEMENT')
                # Validate only this Cluster using a bounded view and existing parser.
                trial=View(fd,cluster['end'],header=header);count=n;newlast=last
                for b in cluster_blocks(f,cluster):
                    raw=os.pread(wf,56,wh+56*count)
                    if len(raw)!=56:raise ValueError('INCOMPLETE_OR_MISSING_WITNESS_RECORD')
                    pts,dur,sz,flags,digest=mkv.RECORD.unpack(raw)
                    actual=EncodedPacket(count,pts,pts,dur,b'x',flags,2 if dur else 0).validate(c,count,newlast)
                    if b['pts']!=actual or b['size']!=sz or b['key']!=bool(flags&1):raise ValueError('PACKET_WITNESS_METADATA')
                    if dur and b['duration']!=microseconds(dur,c.tb_num,c.tb_den):raise ValueError('PACKET_DURATION')
                    if mkv.hash_payload(f,b)!=digest:raise ValueError('PAYLOAD_HASH_MISMATCH')
                    newlast=actual;count+=1
                cluster_crc(f,cluster)
                if count==n:raise ValueError('EMPTY_CLUSTER')
                n=count;last=newlast;end=cluster['end'];pos=end
            except (ValueError,OSError) as e:reason=str(e);break
    return n,end,start,reason


def cluster_blocks(f,cluster):
    base=None
    for e in mkv.children(f,cluster['data'],cluster['end']):
        if e['id']==0xE7:base=mkv.uint(f,e)
        elif e['id']==0xA3:
            if base is None:raise ValueError('MISSING_CLUSTER_TIME')
            yield mkv.block_info(f,e,base,cluster)
        elif e['id']==0xA0:
            group=dict(start=e['start'],key=True,duration=None);block=None
            for b in mkv.children(f,e['data'],e['end']):
                if b['id']==0xA1:
                    if block:raise ValueError('MULTIPLE_BLOCKS')
                    block=b
                elif b['id']==0x9B:group['duration']=mkv.uint(f,b)
                elif b['id']==0xFB:group['key']=False
                elif b['id']!=0xBF:raise ValueError('UNKNOWN_BLOCKGROUP')
            if block is None or base is None:raise ValueError('MISSING_BLOCK')
            yield mkv.block_info(f,block,base,cluster,group)
        elif e['id']!=0xBF:raise ValueError('UNKNOWN_CLUSTER_ELEMENT')


def cluster_crc(f,cluster):
    found=None
    for e in mkv.children(f,cluster['data'],cluster['end']):
        if e['id']==0xBF:
            if found or e['size']!=4:raise ValueError('CLUSTER_CRC_LAYOUT')
            found=e
    if not found:raise ValueError('MISSING_CLUSTER_CRC')
    f.seek(found['data']);expect=int.from_bytes(mkv.exact_read(f,4),'little');crc=0
    for a,z in ((cluster['data'],found['start']),(found['end'],cluster['end'])):
        f.seek(a)
        while f.tell()<z:crc=zlib.crc32(mkv.exact_read(f,min(65536,z-f.tell())),crc)
    if crc!=expect:raise ValueError('CLUSTER_CRC_MISMATCH')


def analyzed(h,native):
    h.check();native=Path(native).resolve(strict=True)
    if hashlib.sha256(native.read_bytes()).hexdigest()!=h.owner['native_sha256']:raise Blocked('NATIVE_IDENTITY','UNSUPPORTED_PROFILE')
    docs,slots=records(h);latest=docs[-1];video=h.fds[j.NAMES[0]];wf=h.fds[j.NAMES[1]]
    c,wh,whash=witness_header(wf)
    source_fields=h.owner['stream_fields']
    if [c.rate_num,c.rate_den]!=source_fields[15:17] or c.width>source_fields[3] or c.height>source_fields[4]:raise Blocked('WITNESS_STREAM_PROFILE','CORRUPT_EVIDENCE')
    if h.owner['codec']==33 and (c.width,c.height)==(source_fields[3],source_fields[4]) and hashlib.sha256(c.wire()).hexdigest()!=h.owner['codec_profile_sha256']:
        raise Blocked('WITNESS_INPUT_CONTRACT_MISMATCH','CORRUPT_EVIDENCE')
    if [c.tb_num,c.tb_den]!=h.owner['time_base'] or c.origin!=h.owner['origin']:raise Blocked('WITNESS_TIME_PROFILE','CORRUPT_EVIDENCE')
    plan=None;undo=None
    if latest['schema']==2:
        plan,undo=load_plan(h,latest)
        base=plan['base_record'];header=base64.b64decode(undo['before'],validate=True)
        n=plan['packets'];end=plan['video_end'];start=len(header);reason=plan['tail_reason']
        if digest_fd(video,start,end)!=plan['body_sha256'] or digest_fd(wf,0,wh+56*n)!=plan['witness_prefix_sha256']:raise Blocked('RECOVERY_PREFIX_CHANGED','CORRUPT_EVIDENCE')
        confirmed=plan['checkpoint'];rejected=plan['rejected_checkpoints']
        view=View(video,end,header=header);wv,footer=witness_view(wf,n,wh)
        summary=mkv.check(view,wv,virtual=True)
        if summary['packets']!=n:raise Blocked('RECOVERY_PLAN_PACKET_COUNT','CORRUPT_EVIDENCE')
        source_wal,source_hash=wal_read(h)
        if source_hash!=plan['source_wal_sha256']:raise Blocked('SOURCE_WAL_CHANGED','CORRUPT_EVIDENCE')
        before_header=base64.b64decode(undo['observed'],validate=True)
        after=base64.b64decode(undo['after'],validate=True)
        current=os.pread(video,len(header),0)
        if len(current)!=len(header) or any(b not in (header[i],after[i],before_header[i]) for i,b in enumerate(current)):raise Blocked('UNKNOWN_RECOVERY_HEADER_BYTE','CORRUPT_EVIDENCE')
        is_partial=plan['partial']
    else:
        for name in ARTIFACTS:
            try:os.stat(name,dir_fd=h.df,follow_symlinks=False)
            except FileNotFoundError:continue
            raise Blocked('UNBOUND_RECOVERY_ARTIFACT:'+name)
        source_wal,source_hash=wal_read(h)
        if source_wal:
            header=source_wal['before_bytes'];current=os.pread(video,len(header),0)
            if any(v not in (header[k],source_wal['after_bytes'][k]) for k,v in enumerate(current)) or len(current)!=len(header):raise Blocked('UNKNOWN_WAL_HEADER_BYTE','CORRUPT_EVIDENCE')
        else:
            rawview=View(video);t=mkv.verify_header(rawview,virtual=True);header=os.pread(video,t['first_cluster'],0);current=header
            if latest['patch']!='NONE':raise Blocked('MISSING_HEADER_WAL','CORRUPT_EVIDENCE')
        mkv.verify_header(View(video,header=header),virtual=True)
        rejected=[];confirmed=None
        for d in reversed(docs):
            try:
                if d['patch']!='NONE' and d['wal_sha256']!=source_hash:raise ValueError('JOURNAL_WAL_HASH')
                n0=d['durable_checkpoint_packets'];end0=d['video_offset']
                if n0:
                    if d['header_end']!=len(header) or d['witness_header_sha256']!=whash or d['witness_header_bytes']!=wh or os.fstat(video).st_size<end0:raise ValueError('CHECKPOINT_RANGE_OR_PROFILE')
                    wv,_=witness_view(wf,n0,wh);s=mkv.check(View(video,end0,header=header),wv,virtual=True)
                    if s['packets']!=n0:raise ValueError('CHECKPOINT_PACKET_COUNT')
                confirmed=dict(generation=d['generation'],packets=n0,video_end=end0,witness_offset=d['witness_offset']);break
            except (ValueError,OSError) as e:rejected.append(dict(generation=d['generation'],reason=str(e)))
        if confirmed is None:raise Blocked('NO_DATA_VERIFIED_CHECKPOINT:'+str(rejected),'CORRUPT_EVIDENCE')
        n,end,start,reason=scan(h,header,c,wh)
        if n<confirmed['packets'] or end<confirmed['video_end']:raise Blocked('DATA_BEFORE_CHECKPOINT_IS_CORRUPT','CORRUPT_EVIDENCE')
        if not n:raise Blocked('NO_COMPLETE_VERIFIED_CLUSTER')
        if source_wal and end!=source_wal['original_size']:raise Blocked('WAL_BASE_NOT_FULLY_VERIFIABLE','CORRUPT_EVIDENCE')
        view=View(video,end,header=header);wv,footer=witness_view(wf,n,wh);summary=mkv.check(view,wv,virtual=True)
        if summary['packets']!=n:raise Blocked('VERIFIED_PREFIX_COUNT','CORRUPT_EVIDENCE')
        is_partial=bool(rejected) or reason is not None or os.pread(wf,48,wh+56*n)!=footer or os.fstat(wf).st_size!=wh+56*n+48 or latest['state'] in ('RESERVED','RECORDING')
        base=latest
    # Regenerate the one accepted finalization, never trust arbitrary WAL bytes.
    topo=mkv.topology(view)
    try:mkv.validate_layout(view,topo)
    except ValueError as e:raise Blocked(str(e),'UNSUPPORTED_PROFILE')
    index_size=summary['cue_body_bytes']+18
    patch,canonical,after=mkv.plan_header(view,topo,summary,True,end+index_size)
    if canonical!=header:raise Blocked('CANONICAL_HEADER_CHANGED','CORRUPT_EVIDENCE')
    if source_wal:
        if source_wal['after_bytes']!=after or source_wal['cues_planned']!=index_size or source_wal['ranges']!=[dict(offset=a,length=z-a,old_sha256=hashlib.sha256(header[a:z]).hexdigest(),new_sha256=hashlib.sha256(after[a:z]).hexdigest()) for a,z in patch['patch_ranges']]:raise Blocked('WAL_PLAN_MISMATCH','CORRUPT_EVIDENCE')
    if undo and (base64.b64decode(undo['after'])!=after or undo['original_size']!=end):raise Blocked('RECOVERY_UNDO_PLAN_MISMATCH','CORRUPT_EVIDENCE')
    idx_ok,index_size,index_existing=prefix_index(video,end,view,summary)
    if not idx_ok and source_wal and not plan:raise Blocked('UNKNOWN_CUES_CONTENT','CORRUPT_EVIDENCE')
    observed_footer=os.pread(wf,48,wh+56*n)
    if observed_footer[:8]==b'EXW32END' and len(observed_footer)==48 and int.from_bytes(observed_footer[8:16],'little')==n and observed_footer!=footer:
        raise Blocked('WITNESS_FOOTER_HASH_MISMATCH','CORRUPT_EVIDENCE')
    if source_wal and idx_ok and not plan:
        # A torn Cues envelope is an index interruption, not missing video.
        is_partial=bool(rejected) or os.pread(wf,48,wh+56*n)!=footer or os.fstat(wf).st_size!=wh+56*n+48
        if reason:reason='INCOMPLETE_CUES'
    if not idx_ok:is_partial=True
    native_result=native_verify(native,view,wv,n)
    header_state='ORIGINAL' if current==header else 'APPLIED' if current==after else 'PARTIAL'
    final_valid=False
    if current==after and idx_ok and index_existing==index_size and os.pread(wf,48,wh+56*n)==footer and os.fstat(wf).st_size==wh+56*n+48:
        real=View(video);realwit=View(wf);s=mkv.check(real,realwit);mkv.verify_seek_head(real)
        if mkv.verify_index(real)!=summary['keyframes']:raise Blocked('INDEX_TARGETS','CORRUPT_EVIDENCE')
        final_valid=True
    if latest['schema']==2 and latest['state'].startswith('RECOVERED_') and not final_valid:raise Blocked('COMPLETED_RECOVERY_CHANGED','CORRUPT_EVIDENCE')
    status=latest['state'] if latest['schema']==2 and latest['state'].startswith('RECOVERED_') else 'CLEAN_PRIVATE' if latest['schema']==1 and latest['state']=='VALIDATED_PRIVATE' and final_valid else 'RECOVERED_PARTIAL' if is_partial else 'RECOVERED_PRIVATE'
    fingerprint=hashlib.sha256((digest_fd(video)+digest_fd(wf)+str(latest['generation'])+str(source_hash)).encode()).hexdigest()
    complete=final_valid and (status=='CLEAN_PRIVATE' or latest['schema']==2 and latest['state'].startswith('RECOVERED_'))
    result=dict(schema=1,status=status if complete else 'RECOVERY_REQUIRED',prospective_status=status,transaction_found=True,ownership_verified=True,active=False,uuid=h.owner['uuid'],slots=slots,
        latest_generation=latest['generation'],latest_state=latest['state'],checkpoint=confirmed,rejected_checkpoints=rejected,
        verified_prefix=dict(packets=n,video_end=end,witness_offset=wh+56*n),
        tail=dict(additional_verified_packets=n-confirmed['packets'],video_bytes=max(0,os.fstat(video).st_size-end),witness_bytes=max(0,os.fstat(wf).st_size-wh-56*n),reason=reason,partial=is_partial),
        header_state=header_state,wal_valid=bool(source_wal),cues=dict(planned=index_size,observed=index_existing,valid_prefix=idx_ok,complete=idx_ok and index_existing==index_size),
        recovery_possible=True,repair_needed=not complete,repair_performed=False,
        native_verification=native_result,fingerprint=fingerprint,uncertainty='Readable matching bytes now; no retrospective power-loss durability proof',publication=False)
    if not plan:
        needed_video=0 if idx_ok else max(0,os.fstat(video).st_size-end)
        needed_witness=0 if os.fstat(wf).st_size==wh+56*n+48 and os.pread(wf,48,wh+56*n)==footer else max(0,os.fstat(wf).st_size-wh-56*n)
        if needed_video+needed_witness>TAIL_LIMIT:raise Blocked('TAIL_EVIDENCE_LIMIT_EXCEEDED')
    return result,dict(latest=latest,base=base,plan=plan,header=header,after=after,current=current,patch=patch,n=n,end=end,wh=wh,whash=whash,footer=footer,
        view=view,wv=wv,summary=summary,index_size=index_size,index_valid_prefix=idx_ok,index_existing=index_existing,partial=is_partial,source_wal_sha256=source_hash)


def inspect(directory,native):
    try:
        with Locked(directory) as h:return analyzed(h,native)[0]
    except Blocked as e:return dict(schema=1,status=e.kind,reason=str(e),recovery_possible=False,repair_performed=False,publication=False)
    except (OSError,ValueError,KeyError,TypeError,AttributeError) as e:return dict(schema=1,status='CORRUPT_EVIDENCE',reason=str(e),recovery_possible=False,repair_performed=False,publication=False)


def sync(fd,role,phase,metrics):
    import time
    phase('RECOVERY_BEFORE_'+role+'_SYNC',{})
    begin=time.monotonic_ns();os.fsync(fd);elapsed=time.monotonic_ns()-begin
    m=metrics.setdefault(role,dict(count=0,total_ns=0,max_ns=0));m['count']+=1;m['total_ns']+=elapsed;m['max_ns']=max(m['max_ns'],elapsed)
    phase('RECOVERY_AFTER_'+role+'_SYNC',dict(elapsed_ns=elapsed))


def load_plan(h,latest):
    r=latest['recovery'];fd=os.open('recovery.plan',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=h.df);h.fds['recovery.plan']=fd
    if j.identity(fd)!=r['plan_identity']:raise Blocked('PLAN_IDENTITY','OWNERSHIP_CONFLICT')
    raw=j.bounded_read(fd,PLAN_LIMIT)
    if hashlib.sha256(raw).hexdigest()!=r['plan_sha256']:raise Blocked('PLAN_CHECKSUM','CORRUPT_EVIDENCE')
    p=j.decode(raw,b'VR5PLAN_',PLAN_LIMIT)
    if p['uuid']!=h.owner['uuid'] or p['directory']!=h.owner['directory'] or p['base_record']['generation']!=r['base_generation']:raise Blocked('PLAN_OWNERSHIP','OWNERSHIP_CONFLICT')
    h.artifact_ids=p['artifacts']
    for name in ARTIFACTS[:2]:
        h.fds[name]=os.open(name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=h.df)
        if j.identity(h.fds[name])!=h.artifact_ids[name]:raise Blocked('ARTIFACT_IDENTITY','OWNERSHIP_CONFLICT')
    undo_raw=j.bounded_read(h.fds['recovery.undo'],j.WAL_LIMIT)
    if hashlib.sha256(undo_raw).hexdigest()!=p['undo_sha256']:raise Blocked('RECOVERY_UNDO_CHECKSUM','CORRUPT_EVIDENCE')
    u=j.decode(undo_raw,b'VRJ4UNDO',j.WAL_LIMIT)
    if u['uuid']!=h.owner['uuid'] or u['video_identity']!=h.owner['files'][j.NAMES[0]]:raise Blocked('RECOVERY_UNDO_IDENTITY','OWNERSHIP_CONFLICT')
    if digest_fd(h.fds['recovery.tail'])!=p['tail_sha256']:raise Blocked('TAIL_EVIDENCE_CHECKSUM','CORRUPT_EVIDENCE')
    meta=j.decode(os.pread(h.fds['recovery.tail'],TAIL_HEADER,0),b'VR5TAIL_',TAIL_HEADER)
    if meta!=p['tail'] or os.fstat(h.fds['recovery.tail']).st_size!=TAIL_HEADER+meta['video_bytes']+meta['witness_bytes']:raise Blocked('TAIL_EVIDENCE_LAYOUT','CORRUPT_EVIDENCE')
    h.check();return p,u


def generation(h,d,state,ref,phase,metrics):
    h.check();doc=dict(d,schema=2,state=state,generation=d['generation']+1,recovery=ref)
    validate_record(doc,h.owner,doc['generation']%2,2)
    raw=j.encode(doc,version=2);fd=h.fds['journal.b' if doc['generation']%2 else 'journal.a']
    phase('RECOVERY_BEFORE_JOURNAL_WRITE',dict(state=state,generation=doc['generation']))
    j.write_at(fd,raw,0);sync(fd,'JOURNAL',phase,metrics);sync(h.df,'DIRECTORY',phase,metrics)
    phase('RECOVERY_JOURNAL_ACCEPTED',dict(state=state,generation=doc['generation']))
    return doc


def prepare(h,r,a,phase,metrics):
    v=h.fds[j.NAMES[0]];w=h.fds[j.NAMES[1]];offset=a['wh']+56*a['n']
    fingerprint=hashlib.sha256((digest_fd(v)+digest_fd(w)+str(a['latest']['generation'])+str(a['source_wal_sha256'])).encode()).hexdigest()
    if fingerprint!=r['fingerprint']:raise Blocked('SOURCE_CHANGED_AFTER_INSPECTION')
    video_bytes=0 if a['index_valid_prefix'] else os.fstat(v).st_size-a['end']
    witness_bytes=0 if os.fstat(w).st_size==offset+48 and os.pread(w,48,offset)==a['footer'] else os.fstat(w).st_size-offset
    if video_bytes+witness_bytes>TAIL_LIMIT:raise Blocked('TAIL_EVIDENCE_LIMIT_EXCEEDED')
    tail=dict(schema=1,uuid=h.owner['uuid'],video_offset=a['end'],video_bytes=video_bytes,witness_offset=offset,witness_bytes=witness_bytes,
              video_sha256=digest_fd(v,a['end'],a['end']+video_bytes),witness_sha256=digest_fd(w,offset,offset+witness_bytes))
    undo=dict(schema=1,uuid=h.owner['uuid'],video_identity=h.owner['files'][j.NAMES[0]],original_size=a['end'],final_size=a['end']+a['index_size'],
        cues_start=a['end'],cues_planned=a['index_size'],before=base64.b64encode(a['header']).decode(),after=base64.b64encode(a['after']).decode(),observed=base64.b64encode(a['current']).decode(),
        before_sha256=hashlib.sha256(a['header']).hexdigest(),after_sha256=hashlib.sha256(a['after']).hexdigest(),
        ranges=[dict(offset=x,length=z-x,old_sha256=hashlib.sha256(a['header'][x:z]).hexdigest(),new_sha256=hashlib.sha256(a['after'][x:z]).hexdigest()) for x,z in a['patch']['patch_ranges']])
    undo_raw=j.encode(undo,b'VRJ4UNDO',j.WAL_LIMIT);tail_raw=j.encode(tail,b'VR5TAIL_',TAIL_HEADER)
    # Preflight all bounded encodings and free space before creating artifacts.
    free=os.fstatvfs(h.df);available=free.f_bavail*free.f_frsize
    if available<RECOVERY_RESERVE+a['index_size']:raise Blocked('INSUFFICIENT_RECOVERY_SPACE')
    h.artifact_ids={}
    for name in ARTIFACTS:
        fd=os.open(name,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=h.df);h.fds[name]=fd;h.artifact_ids[name]=j.identity(fd)
    j.write_at(h.fds['recovery.undo'],undo_raw,0);sync(h.fds['recovery.undo'],'UNDO',phase,metrics)
    tf=h.fds['recovery.tail'];j.write_at(tf,tail_raw,0);at=TAIL_HEADER
    for fd,start,size in ((v,a['end'],video_bytes),(w,offset,witness_bytes)):
        while size:
            data=os.pread(fd,min(65536,size),start)
            if not data:raise Blocked('SOURCE_CHANGED_WHILE_SAVING_TAIL')
            j.write_at(tf,data,at);at+=len(data);start+=len(data);size-=len(data)
    sync(tf,'TAIL',phase,metrics)
    p=dict(schema=1,uuid=h.owner['uuid'],directory=h.owner['directory'],journal_before={name:base64.b64encode(os.pread(h.fds[name],j.SLOT_SIZE,0)).decode() for name in ('journal.a','journal.b')},base_record=a['latest'],checkpoint=r['checkpoint'],rejected_checkpoints=r['rejected_checkpoints'],
        artifacts=h.artifact_ids,packets=a['n'],video_end=a['end'],partial=a['partial'],tail_reason=r['tail']['reason'],
        original_video_size=os.fstat(v).st_size,original_witness_size=os.fstat(w).st_size,
        original_video_sha256=digest_fd(v),original_witness_sha256=digest_fd(w),body_sha256=digest_fd(v,len(a['header']),a['end']),witness_prefix_sha256=digest_fd(w,0,offset),
        source_wal_sha256=a['source_wal_sha256'],tail=tail,tail_sha256=digest_fd(tf),undo_sha256=hashlib.sha256(undo_raw).hexdigest())
    raw=j.encode(p,b'VR5PLAN_',PLAN_LIMIT);j.write_at(h.fds['recovery.plan'],raw,0);sync(h.fds['recovery.plan'],'PLAN',phase,metrics);sync(h.df,'DIRECTORY',phase,metrics)
    if digest_fd(v)!=p['original_video_sha256'] or digest_fd(w)!=p['original_witness_sha256']:raise Blocked('SOURCE_CHANGED_BEFORE_RECOVERY')
    ref=dict(schema=1,plan_identity=h.artifact_ids['recovery.plan'],plan_sha256=hashlib.sha256(raw).hexdigest(),base_generation=a['latest']['generation'])
    d=dict(a['latest'],received_packets=max(a['n'],a['latest']['received_packets']),encoded_packets=a['n'],witness_written_packets=a['n'],mux_written_packets=a['n'],
        durable_checkpoint_packets=a['n'],witness_offset=offset,witness_header_bytes=a['wh'],witness_header_sha256=a['whash'],header_end=len(a['header']),video_offset=a['end'],cluster_end=a['end'],
        cues_start=a['end'],cues_planned=a['index_size'],cues_written=0,patch='PREPARED')
    # Candidate suffix can be newer than the old durable checkpoint. Sync its
    # real video/witness bytes before putting N in any v2 durable counter.
    sync(v,'VIDEO_PREFIX',phase,metrics);sync(w,'WITNESS_PREFIX',phase,metrics)
    return generation(h,d,'RECOVERY_PREPARED',ref,phase,metrics),p,undo


def known_suffix(fd,start,original_fd,original_start,original_size,new=b''):
    """Only replay writes over known old/new bytes saved in durable evidence."""
    size=os.fstat(fd).st_size-start
    if size<0 or size>max(original_size,len(new)):return False
    pos=0
    while pos<size:
        n=min(65536,size-pos);b=os.pread(fd,n,start+pos);old=os.pread(original_fd,min(n,max(0,original_size-pos)),original_start+pos)
        if len(b)!=n:return False
        for k,value in enumerate(b):
            i=pos+k
            if not ((k<len(old) and value==old[k]) or (i<len(new) and value==new[i])):return False
        pos+=n
    return True


def apply(h,r,a,d,p,u,phase,metrics):
    h.check();v=h.fds[j.NAMES[0]];w=h.fds[j.NAMES[1]];tail=h.fds['recovery.tail'];off=a['wh']+56*a['n']
    if digest_fd(v,len(a['header']),a['end'])!=p['body_sha256'] or digest_fd(w,0,off)!=p['witness_prefix_sha256']:raise Blocked('PREFIX_CHANGED_BEFORE_APPLY','CORRUPT_EVIDENCE')
    seen=os.pread(v,len(a['header']),0);observed=base64.b64decode(u['observed'],validate=True)
    if len(seen)!=len(a['header']) or any(b not in (a['header'][k],a['after'][k],observed[k]) for k,b in enumerate(seen)):raise Blocked('HEADER_CHANGED_BEFORE_APPLY','CORRUPT_EVIDENCE')
    if d['state']=='RECOVERY_PREPARED':d=generation(h,d,'RECOVERY_APPLYING',d['recovery'],phase,metrics)
    # All original suffix/header evidence is durable and bound by v2 journal now.
    okay,total,available=prefix_index(v,a['end'],a['view'],a['summary'])
    if not okay:
        saved=p['tail']['video_bytes']
        if not saved or not known_suffix(v,a['end'],tail,TAIL_HEADER,saved):raise Blocked('UNKNOWN_VIDEO_SUFFIX','CORRUPT_EVIDENCE')
        phase('RECOVERY_BEFORE_VIDEO_TRUNCATE',dict(offset=a['end']));os.ftruncate(v,a['end']);phase('RECOVERY_AFTER_VIDEO_TRUNCATE',dict(offset=a['end']))
    if os.pread(w,48,off)!=a['footer'] or os.fstat(w).st_size!=off+48:
        saved=p['tail']['witness_bytes']
        if not known_suffix(w,off,tail,TAIL_HEADER+p['tail']['video_bytes'],saved,a['footer']):raise Blocked('UNKNOWN_WITNESS_SUFFIX','CORRUPT_EVIDENCE')
        phase('RECOVERY_BEFORE_WITNESS_FOOTER',dict(offset=off));j.write_at(w,a['footer'],off);os.ftruncate(w,off+48);phase('RECOVERY_AFTER_WITNESS_FOOTER',{})
    # Canonical undo first for a mixed header. Already-final header may skip it.
    current=os.pread(v,len(a['header']),0)
    if current not in (a['header'],a['after']):
        for x,z in diff_ranges(current,a['header']):
            phase('RECOVERY_BEFORE_UNDO',dict(offset=x,length=z-x));j.write_at(v,a['header'][x:z],x);phase('RECOVERY_AFTER_UNDO',dict(offset=x,length=z-x))
        sync(v,'VIDEO',phase,metrics);phase('RECOVERY_UNDO_COMPLETE',{})
    okay,total,available=prefix_index(v,a['end'],a['view'],a['summary'])
    if not okay:raise Blocked('CUES_PREFIX_CHANGED','CORRUPT_EVIDENCE')
    pos=0
    for chunk in index_bytes(a['view'],a['summary']):
        skip=max(0,min(len(chunk),available-pos));part=chunk[skip:]
        if part:
            h.check();target=a['end']+pos+skip
            if os.fstat(v).st_size!=target:raise Blocked('NONAPPEND_INDEX_WRITE')
            phase('RECOVERY_BEFORE_CUES_WRITE',dict(offset=target,bytes=len(part)));j.write_at(v,part,target);phase('RECOVERY_AFTER_CUES_WRITE',dict(offset=target,bytes=len(part)))
        pos+=len(chunk)
    current=os.pread(v,len(a['header']),0)
    for x,z in diff_ranges(current,a['after']):
        if any(b not in (a['header'][k],a['after'][k]) for k,b in enumerate(current[x:z],start=x)):raise Blocked('UNKNOWN_HEADER_REPLAY_BYTE','CORRUPT_EVIDENCE')
        phase('RECOVERY_BEFORE_HEADER_WRITE',dict(offset=x,length=z-x));j.write_at(v,a['after'][x:z],x);phase('RECOVERY_AFTER_HEADER_WRITE',dict(offset=x,length=z-x))
    sync(v,'VIDEO',phase,metrics);sync(w,'WITNESS',phase,metrics)
    phase('RECOVERY_BEFORE_VALIDATION',{})
    summary=mkv.check(View(v),View(w));mkv.verify_seek_head(View(v))
    if summary['packets']!=a['n'] or mkv.verify_index(View(v))!=summary['keyframes']:raise Blocked('FINAL_RECOVERY_COUNTS','CORRUPT_EVIDENCE')
    verification=native_verify(a['native'],View(v),View(w),a['n'])
    h.check();sync(v,'VIDEO',phase,metrics);sync(w,'WITNESS',phase,metrics)
    result_state='RECOVERED_PARTIAL' if p['partial'] else 'RECOVERED_PRIVATE'
    d=dict(d,cues_written=total,patch='APPLIED',recovered_video_sha256=digest_fd(v),recovered_witness_sha256=digest_fd(w))
    d=generation(h,d,result_state,d['recovery'],phase,metrics)
    phase('RECOVERY_COMPLETE',dict(state=result_state))
    return dict(r,status=result_state,repair_needed=False,repair_performed=True,latest_generation=d['generation'],latest_state=d['state'],
        video_sha256=d['recovered_video_sha256'],witness_sha256=d['recovered_witness_sha256'],native_verification=verification,sync_metrics=metrics,
        saved_tail_bytes=p['tail']['video_bytes']+p['tail']['witness_bytes'],payload_rewrite_bytes=0)


def recover(directory,native,*,expected_fingerprint=None,phase=lambda n,d:None):
    """Explicit only; re-inspect under EX lock. Never publishes or auto-adopts."""
    metrics={};progress={'attempted':False,'phase':None};original_phase=phase
    def phase(name,data):
        progress['phase']=name
        if name.startswith('RECOVERY_BEFORE_') and any(s in name for s in ('TRUNCATE','FOOTER','UNDO','CUES_WRITE','HEADER_WRITE')):progress['attempted']=True
        original_phase(name,data)
    try:
        with Locked(directory,write=True) as h:
            r,a=analyzed(h,native);a['native']=Path(native)
            if expected_fingerprint is not None and r['fingerprint']!=expected_fingerprint:raise Blocked('INSPECTION_RESULT_STALE')
            if not r['repair_needed']:return dict(r,video_sha256=digest_fd(h.fds[j.NAMES[0]]),witness_sha256=digest_fd(h.fds[j.NAMES[1]]))
            phase('RECOVERY_INSPECTED',dict(status=r['status'],packets=a['n']))
            if a['plan']:
                p,u=load_plan_existing(h,a['latest']);d=a['latest']
            else:d,p,u=prepare(h,r,a,phase,metrics)
            return apply(h,r,a,d,p,u,phase,metrics)
    except Blocked as e:return dict(schema=1,status=e.kind,reason=str(e),repair_performed=None if progress['attempted'] else False,mutations_may_have_occurred=progress['attempted'],failure_phase=progress['phase'],publication=False,sync_metrics=metrics)
    except (OSError,ValueError,KeyError,TypeError,AttributeError) as e:
        return dict(schema=1,status='RECOVERY_BLOCKED',reason=str(e),errno=getattr(e,'errno',None),repair_performed=None if progress['attempted'] else False,mutations_may_have_occurred=progress['attempted'],failure_phase=progress['phase'],publication=False,sync_metrics=metrics)


def load_plan_existing(h,d):
    # analyzed() already opened/validated the immutable artifacts. Do not leak
    # duplicate descriptors on an interrupted recovery retry.
    for name in ARTIFACTS:
        if name in h.fds:os.close(h.fds.pop(name))
    return load_plan(h,d)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('operation',choices=['inspect','recover']);parser.add_argument('directory');parser.add_argument('--native',required=True)
    args=parser.parse_args();result=(inspect if args.operation=='inspect' else recover)(args.directory,args.native)
    print(json.dumps(result,indent=2));raise SystemExit(0 if result['status'] in ('CLEAN_PRIVATE','RECOVERED_PRIVATE','RECOVERED_PARTIAL') else 2)
