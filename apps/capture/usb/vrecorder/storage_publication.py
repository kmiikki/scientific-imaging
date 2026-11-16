"""EXP-6 Linux/ext4 explicit JSON-last publication.

Fixture approvals or versioned Full RecordGate owner-period approvals; no default
backend change. Multi-file rename is not atomic. Readers
must use inspect_publication, including its durable journal receipt, not JSON
existence. Cooperative local processes only; hashes do not prevent hostile writes.
"""
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from . import storage_journal as j, storage_mkv as mkv, storage_recovery as rec

INTENT_LIMIT=65536
COMMIT_LIMIT=16384
RESERVATION_LIMIT=8192
PUBLICATION_FIXED=INTENT_LIMIT+2*j.SLOT_SIZE+COMMIT_LIMIT+RESERVATION_LIMIT+65536
STATES=('PUBLICATION_PREPARED','PUBLICATION_IN_PROGRESS','ARTIFACTS_DURABLE',
        'COMMIT_MARKER_PREPARED','COMMIT_MARKER_VISIBLE','PUBLICATION_COMMITTED')
MAGIC=b'VR6SLOT_'
SOURCES={'video':'video.private.mkv','witness':'packets.witness.bin','pts':'publication.pts','metadata':'publication.commit'}
SUFFIXES={'video':'.mkv','witness':'.witness','pts':'.pts','metadata':'.json'}
ORDER=('video','witness','pts','metadata')


def publication_reserve(packets):
    if type(packets)!=int or not 0<=packets<=10**9:raise ValueError('PACKET_BOUND')
    return PUBLICATION_FIXED+32*packets+64


class Blocked(ValueError):pass


def secure_dir(path):
    p=Path(path)
    if not p.is_absolute() or '..' in p.parts:raise Blocked('ABSOLUTE_NONTRAVERSING_DIRECTORY_REQUIRED')
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
    try:
        for part in p.parts[1:]:
            new=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=new
        return fd
    except BaseException:os.close(fd);raise


def directory_id(fd):
    s=os.fstat(fd);return [s.st_dev,s.st_ino]


def filesystem(fd):
    if sys.platform!='linux':raise Blocked('UNSUPPORTED_FILESYSTEM')
    libc=ctypes.CDLL(None,use_errno=True);buf=ctypes.create_string_buffer(256)
    fun=libc.fstatfs;fun.argtypes=[ctypes.c_int,ctypes.c_void_p];fun.restype=ctypes.c_int
    if fun(fd,buf):raise OSError(ctypes.get_errno(),'fstatfs')
    if ctypes.c_long.from_buffer(buf).value!=0xEF53:raise Blocked('UNSUPPORTED_FILESYSTEM')
    # ext2/3 share the magic; bind the opened FD to Linux's actual mount type.
    info=Path(f'/proc/self/fdinfo/{fd}').read_text().splitlines()
    mount_id=next(line.split()[1] for line in info if line.startswith('mnt_id:'))
    mount=next(line for line in Path('/proc/self/mountinfo').read_text().splitlines() if line.split()[0]==mount_id)
    if mount.split(' - ',1)[1].split()[0]!='ext4':raise Blocked('UNSUPPORTED_FILESYSTEM')
    return 'linux-ext4'


def rename_noreplace(srcfd,source,dstfd,target):
    """No fallback: actual libc renameat2, RENAME_NOREPLACE=1 (linux/fs.h)."""
    libc=ctypes.CDLL(None,use_errno=True)
    try:fun=libc.renameat2
    except AttributeError:raise Blocked('UNSUPPORTED_FILESYSTEM')
    fun.argtypes=[ctypes.c_int,ctypes.c_char_p,ctypes.c_int,ctypes.c_char_p,ctypes.c_uint];fun.restype=ctypes.c_int
    if fun(srcfd,os.fsencode(source),dstfd,os.fsencode(target),1):
        code=ctypes.get_errno();label={errno.EEXIST:'DESTINATION_EXISTS',errno.EXDEV:'PUBLICATION_CROSS_DEVICE_UNSUPPORTED',
            errno.ENOSYS:'UNSUPPORTED_FILESYSTEM',errno.EOPNOTSUPP:'UNSUPPORTED_FILESYSTEM',errno.EINVAL:'UNSUPPORTED_FILESYSTEM',
            errno.EACCES:'PERMISSION_DENIED',errno.EPERM:'PERMISSION_DENIED'}.get(code,'IO_ERROR')
        raise OSError(code,label)


def open_file(df,name,write=False):
    fd=os.open(name,(os.O_RDWR if write else os.O_RDONLY)|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=df)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1:raise Blocked('REGULAR_UNALIASED_FILE_REQUIRED:'+name)
        return fd
    except BaseException:os.close(fd);raise


def exists(df,name):
    try:return os.stat(name,dir_fd=df,follow_symlinks=False)
    except FileNotFoundError:return None


def create(df,name):return os.open(name,os.O_RDWR|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=df)


def record(fd,magic,limit,version=3):return j.decode(j.bounded_read(fd,limit),magic,limit,versions=(version,))


def pts_line(us):
    if type(us)!=int or not 0<=us<2**63:raise Blocked('PTS_BOUND')
    return f'{us//1000}.{us%1000*1000:06d}\n'.encode()


def pts_chunks(video):
    data=bytearray(b'# timecode format v2\n')
    for b in mkv.blocks(video):
        data.extend(pts_line(b['pts']))
        if len(data)>=32768:yield bytes(data);data.clear()
    if data:yield bytes(data)


def canonical(doc):return (json.dumps(doc,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()


class Transaction:
    def __init__(self,source,target,write,phase):
        self.source=Path(source);self.target=Path(target);self.write=write;self.phase=phase;self.fds=[];self.metrics={};self.native_validation=None
        try:
            self.sf=secure_dir(source);self.fds.append(self.sf);self.tf=secure_dir(target);self.fds.append(self.tf)
            if directory_id(self.sf)[0]!=directory_id(self.tf)[0]:raise Blocked('PUBLICATION_CROSS_DEVICE_UNSUPPORTED')
            filesystem(self.sf);filesystem(self.tf)
            self.of=self.open(self.sf,'owner.json',write)
            try:fcntl.flock(self.of,(fcntl.LOCK_EX if write else fcntl.LOCK_SH)|fcntl.LOCK_NB)
            except BlockingIOError:raise Blocked('PUBLICATION_ALREADY_ACTIVE')
            self.owner=record(self.of,b'VRJ4OWNR',j.OWNER_LIMIT,1)
            if self.owner['schema']!=1 or self.owner['profile']!=j.PROFILE or self.owner['directory']!=directory_id(self.sf):raise Blocked('OWNERSHIP_CONFLICT')
            self.oid=j.identity(self.of)
        except BaseException:self.close();raise
    def open(self,df,name,write=False):
        fd=open_file(df,name,write);self.fds.append(fd);return fd
    def new(self,df,name):
        fd=create(df,name);self.fds.append(fd);return fd
    def event(self,name,**data):self.phase(name,data)
    def sync(self,fd,role):
        self.event('BEFORE_'+role+'_SYNC');t=time.monotonic_ns();os.fsync(fd);n=time.monotonic_ns()-t
        m=self.metrics.setdefault(role,dict(count=0,total_ns=0));m['count']+=1;m['total_ns']+=n
        self.event('AFTER_'+role+'_SYNC',elapsed_ns=n)
    def check_dirs(self):
        for path,fd in ((self.source,self.sf),(self.target,self.tf)):
            other=secure_dir(path)
            try:
                if directory_id(other)!=directory_id(fd):raise Blocked('DIRECTORY_IDENTITY_CHANGED')
            finally:os.close(other)
        st=os.stat('owner.json',dir_fd=self.sf,follow_symlinks=False)
        if [st.st_dev,st.st_ino]!=self.oid or st.st_nlink!=1:raise Blocked('OWNER_IDENTITY_CHANGED')
    def close(self):
        for fd in reversed(self.fds):os.close(fd)
        self.fds=[]
    def __enter__(self):return self
    def __exit__(self,*args):self.close()


def metadata(p):
    doc=dict(application='vrecorder-usb',name=p['name'],session_status='completed',accepted_packets=p['packets'],
        timestamp_semantics='final FFV1 packet PTS relative to source origin; not sensor exposure start',
        pts=dict(frames=p['packets'],units='ms',time_base=[1,1000000],format='timecode-v2-six-decimal-ms'),
        integrity=dict(status='clean',structural_ok=True,passed=True,publication_allowed=True),
        publication=dict(schema=3,uuid=p['uuid'],complete=True,state='COMMIT_MARKER',
            reader='storage_publication.inspect_publication; journal receipt required for durable success',
            source_directory=p['source_directory'],source_directory_identity=p['source_directory_identity'],
            target_directory_identity=p['target_directory_identity'],recovery_status='not_recovered',
            approval=p['approval']),
        artifacts={role:dict(p['artifacts'][role],transaction_uuid=p['uuid']) for role in ORDER[:-1]})
    if 'owner_period' in p:
        context=p['owner_period']['context']
        doc.update({k:v for k,v in context.items() if k not in doc})
        doc['storage_backend']='experimental-v3';doc['publication']['owner_period']=dict(p['owner_period'],context=None)
        doc['publication']['approval_schema']='recordgate-owner-period-v1'
    raw=canonical(doc)
    if len(raw)>COMMIT_LIMIT:raise Blocked('METADATA_LIMIT')
    return raw


def source_capture(h):
    # Read original capture journal through the same ownership/version validation.
    for name in ('journal.a','journal.b'):
        fd=h.open(h.sf,name)
        if j.identity(fd)!=h.owner['files'][name]:raise Blocked('CAPTURE_JOURNAL_IDENTITY')
    wrapper=type('Capture',(),dict(owner=h.owner,fds={n:fd for n,fd in zip(('journal.a','journal.b'),h.fds[-2:])}))()
    docs,slots=rec.records(wrapper)
    return docs[-1],{n:rec.digest_fd(wrapper.fds[n]) for n in wrapper.fds}


def owner_period(h,p,witness):
    """Version-1 RecordGate approval extension; old EXP-6 intents unchanged."""
    from .storage_protocol import StreamContract,FRAME,microseconds
    from .storage_camera import RECEIPT_LIMIT,LEDGER_MAGIC,SCOPE
    ref=p['owner_period'];fd=h.open(h.sf,'recordgate.approval')
    if j.identity(fd)!=ref['identity'] or rec.digest_fd(fd)!=ref['sha256']:raise Blocked('OWNER_APPROVAL_CHANGED')
    r=record(fd,b'VRGAPP01',RECEIPT_LIMIT,1)
    if ref['schema']!=1 or ref['name']!='recordgate.approval' or r['context']!=ref['context']:raise Blocked('OWNER_APPROVAL_CONTEXT')
    if r['schema']!=1 or r['uuid']!=p['uuid'] or r['count']!=p['packets'] or r['normal_stop'] is not True or r['source_alive_at_stop'] is not True or r['source_error'] or any(r['statistics'][k] for k in ('source_gap_count','duplicate_pts','suspected_missing_frames')):raise Blocked('OWNER_PERIOD_NOT_COMPLETE')
    ld=r['ledger'];lf=h.open(h.sf,'owner.timestamps')
    if ld['name']!='owner.timestamps' or j.identity(lf)!=ld['identity'] or os.fstat(lf).st_size!=ld['size'] or rec.digest_fd(lf)!=ld['sha256']:raise Blocked('OWNER_TIMESTAMPS_CHANGED')
    prefix=os.pread(lf,12,0)
    if prefix[:8]!=LEDGER_MAGIC:raise Blocked('OWNER_TIMESTAMP_VERSION')
    size=int.from_bytes(prefix[8:12],'little')
    if not 88<=size<=60112 or os.fstat(lf).st_size!=12+size+56*r['count']:raise Blocked('OWNER_TIMESTAMP_BOUNDS')
    c=StreamContract.from_wire(os.pread(lf,size,12));w=mkv.Witness(witness)
    previous=None;index=None;first=None;last=None
    try:
        for k in range(r['count']):
            row=os.pread(lf,56,12+size+56*k);f=FRAME.unpack(row[:48]);observed=int.from_bytes(row[48:],'little');wr=w.next()
            if f[1]!=f[2] or f[7] or f[6]!=(2 if f[3] else 0) or f[1]!=wr[0] or f[3]!=wr[1] or (index is not None and f[0]!=index+1) or (previous is not None and (f[1]<=previous or observed<=last_observed)):raise Blocked('OWNER_TIMESTAMP_SEQUENCE_OR_WITNESS')
            if k==0:first=f[1];first_index=f[0]
            last=f[1];index=f[0];previous=f[1];last_observed=observed
        w.finish()
    finally:w.file.close()
    if first!=r['first_source_pts'] or last!=r['last_source_pts'] or first_index!=r['first_owner_index'] or index!=r['last_owner_index'] or [c.tb_num,c.tb_den]!=r['time_base'] or c.origin!=r['origin'] or c.origin!=first:raise Blocked('OWNER_PERIOD_ENDPOINTS')
    if p['approval']['scope']!=SCOPE or p['approval']['last_pts_us']!=microseconds(last-first,c.tb_num,c.tb_den):raise Blocked('OWNER_APPROVAL_SCOPE')
    return r


def validate_data(h,p,fds,native):
    started=time.monotonic_ns()
    if rec.digest_fd(h.of)!=p['owner_sha256'] or hashlib.sha256(Path(native).read_bytes()).hexdigest()!=h.owner['native_sha256']:raise Blocked('OWNER_OR_HELPER_CHANGED')
    latest,hashes=source_capture(h)
    if latest['state']!='VALIDATED_PRIVATE' or latest['schema']!=1 or hashes!=p['capture_journal_sha256']:raise Blocked('CAPTURE_STATE_CHANGED')
    views={role:rec.View(fd) for role,fd in fds.items()};content=[]
    for role,a in p['artifacts'].items():
        if role=='metadata':continue
        fd=fds[role];s=os.fstat(fd)
        digest=rec.digest_fd(fd)  # Fresh full bytes on EVERY validation, never stat/mtime caching.
        if j.identity(fd)!=a['identity'] or s.st_nlink!=1 or s.st_size!=a['size'] or digest!=a['sha256']:raise Blocked('ARTIFACT_CONTENT_OR_IDENTITY:'+role)
        content.append((role,*j.identity(fd),s.st_size,digest))
    s=mkv.check(views['video'],views['witness']);mkv.verify_seek_head(views['video'])
    if s['packets']!=p['packets'] or mkv.verify_index(views['video'])!=s['keyframes']:raise Blocked('PACKET_OR_INDEX_COUNT')
    at=0
    for chunk in pts_chunks(views['video']):
        if os.pread(fds['pts'],len(chunk),at)!=chunk:raise Blocked('PTS_MISMATCH')
        at+=len(chunk)
    if os.fstat(fds['pts']).st_size!=at:raise Blocked('PTS_SIZE')
    first=last=None
    for b in mkv.blocks(views['video']):
        if first is None:first=b['pts']
        last=b['pts']
    approval=p['approval']
    if any(type(approval.get(k))!=int for k in ('expected_packets','first_pts_us','last_pts_us')):raise Blocked('APPROVAL_INTEGER_SCHEMA')
    if approval!=dict(uuid=p['uuid'],expected_packets=s['packets'],first_pts_us=first,last_pts_us=last,complete=True,scope='recordgate-owner-period-v1' if 'owner_period' in p else 'explicit-experimental-accepted-packet-period'):raise Blocked('MEASUREMENT_COMPLETENESS_UNPROVEN')
    if 'owner_period' in p:owner_period(h,p,views['witness'])
    # Only the deterministic native decode of these exact bytes is reusable.
    # The transaction holds the existing cooperative owner/reservation locks;
    # all names/inodes, fresh full SHA, journals, witness/PTS/index/owner approval
    # and final-name readback checks still run. No token is persisted or shared
    # across calls, processes, inspection or recovery. Native helper is rehashed
    # above too. A renamed inode with identical bytes remains the same artifact.
    key=(p['uuid'],h.owner['native_sha256'],s['packets'],tuple(sorted(content)))
    cached=h.native_validation
    metric=h.metrics.setdefault('NATIVE_VALIDATION',dict(count=0,reused=0,total_ns=0))
    if cached is not None and cached[0]==key:
        result=dict(cached[1]);metric['reused']+=1
    else:
        t=time.perf_counter_ns();result=rec.native_verify(Path(native),views['video'],views['witness'],s['packets'])
        metric['count']+=1;metric['total_ns']+=time.perf_counter_ns()-t
        # Bind the completed decode to bytes re-read after it, not just a
        # pre-decode digest. A changed file never receives a reusable result.
        for role in ('video','witness'):
            if rec.digest_fd(fds[role])!=p['artifacts'][role]['sha256']:raise Blocked('ARTIFACT_CHANGED_DURING_NATIVE_VERIFICATION:'+role)
        if hashlib.sha256(Path(native).read_bytes()).hexdigest()!=h.owner['native_sha256']:raise Blocked('NATIVE_CHANGED_DURING_VERIFICATION')
        h.native_validation=(key,dict(result))
    metric=h.metrics.setdefault('CONTENT_VALIDATION',dict(count=0,total_ns=0));metric['count']+=1;metric['total_ns']+=time.monotonic_ns()-started
    return result


def prepare(h,name,approval,native):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}',name) or name in ('.','..'):raise Blocked('INVALID_BASENAME')
    latest,capture_hash=source_capture(h)
    if latest['schema']!=1 or latest['state']!='VALIDATED_PRIVATE':raise Blocked('COMPLETE_VALIDATED_PRIVATE_REQUIRED')
    n=latest['received_packets']
    if not n or any(latest[k]!=n for k in ('encoded_packets','witness_written_packets','mux_written_packets','durable_checkpoint_packets')):raise Blocked('COMPLETE_PACKET_COUNTS_REQUIRED')
    # Full rec inspection proves actual final bytes/CRC before any publication preparation.
    wrapper=type('Capture',(),dict(owner=h.owner,df=h.sf,fds={},check=lambda self:None))()
    for key in j.NAMES:
        wrapper.fds[key]=h.open(h.sf,key)
        if j.identity(wrapper.fds[key])!=h.owner['files'][key]:raise Blocked('SOURCE_IDENTITY')
    started=time.monotonic_ns();r,_=rec.analyzed(wrapper,native)
    h.metrics['INITIAL_CAPTURE_VALIDATION']=dict(count=1,total_ns=time.monotonic_ns()-started)
    if r['status']!='CLEAN_PRIVATE':raise Blocked('CLEAN_PRIVATE_REQUIRED')
    if type(approval)!=dict or approval.get('uuid')!=h.owner['uuid'] or approval.get('expected_packets')!=n or approval.get('complete') is not True:raise Blocked('EXPLICIT_MEASUREMENT_APPROVAL_REQUIRED')
    if set(approval)!={'uuid','expected_packets','first_pts_us','last_pts_us','complete','scope'} or approval['scope'] not in ('explicit-experimental-accepted-packet-period','recordgate-owner-period-v1') or any(type(approval[k])!=int or not 0<=approval[k]<2**63 for k in ('expected_packets','first_pts_us','last_pts_us')):raise Blocked('APPROVAL_SCHEMA')
    target_names={role:name+suffix for role,suffix in SUFFIXES.items()};reservation='.'+name+'.publication'
    for target in [*target_names.values(),reservation]:
        if exists(h.tf,target) is not None:raise Blocked('DESTINATION_EXISTS:'+target)
    free=os.fstatvfs(h.sf)
    if free.f_bavail*free.f_frsize<publication_reserve(n):raise Blocked('INSUFFICIENT_PUBLICATION_SPACE')
    h.check_dirs();pt=h.new(h.sf,SOURCES['pts']);at=0
    for chunk in pts_chunks(rec.View(wrapper.fds[j.NAMES[0]])):j.write_at(pt,chunk,at);at+=len(chunk)
    stage=h.new(h.sf,SOURCES['metadata']);h.sync(stage,'COMMIT_RESERVATION');slots={name:h.new(h.sf,name) for name in ('publication.a','publication.b')}
    for fd in slots.values():j.write_at(fd,bytes(j.SLOT_SIZE),0);h.sync(fd,'JOURNAL_RESERVATION')
    rf=h.new(h.tf,reservation);h.reservation_fd=rf
    fcntl.flock(rf,fcntl.LOCK_EX|fcntl.LOCK_NB)
    intent=h.new(h.sf,'publication.intent')
    artifacts={}
    for role,fd in [('video',wrapper.fds[j.NAMES[0]]),('witness',wrapper.fds[j.NAMES[1]]),('pts',pt),('metadata',stage)]:
        artifacts[role]=dict(role=role,source=SOURCES[role],target=target_names[role],identity=j.identity(fd),
            size=os.fstat(fd).st_size,sha256=rec.digest_fd(fd),required=True,type='regular',order=ORDER.index(role))
    p=dict(schema=3,uuid=h.owner['uuid'],name=name,state='PUBLICATION_PREPARED',publication_generation=1,
        source_directory=str(h.source),source_directory_identity=directory_id(h.sf),target_directory_identity=directory_id(h.tf),
        owner_identity=h.oid,owner_sha256=rec.digest_fd(h.of),capture_journal_sha256=capture_hash,
        approval=approval,packets=n,artifacts=artifacts,reservation=reservation,reservation_identity=j.identity(rf),
        intent_identity=j.identity(intent),journal_identities={name:j.identity(fd) for name,fd in slots.items()})
    if approval['scope']=='recordgate-owner-period-v1':
        rf_period=h.open(h.sf,'recordgate.approval')
        period=record(rf_period,b'VRGAPP01',65536,1)
        p['owner_period']=dict(schema=1,name='recordgate.approval',identity=j.identity(rf_period),sha256=rec.digest_fd(rf_period),context=period['context'])
    raw=metadata(p)  # check bounded schema before writing durable intent
    p['artifacts']['metadata'].update(size=len(raw),sha256=hashlib.sha256(raw).hexdigest())
    actual={role:fd for role,fd in [('video',wrapper.fds[j.NAMES[0]]),('witness',wrapper.fds[j.NAMES[1]]),('pts',pt)]}
    validate_data(h,p,actual,native)
    for role,fd in actual.items():h.sync(fd,'SOURCE_'+role.upper())
    reservation_doc=dict(schema=3,uuid=p['uuid'],intent_identity=p['intent_identity'],source_directory_identity=p['source_directory_identity'],target_directory_identity=p['target_directory_identity'])
    j.write_at(rf,j.encode(reservation_doc,b'VR6RESV_',RESERVATION_LIMIT,version=3),0);h.sync(rf,'RESERVATION')
    raw=j.encode(p,b'VR6PLAN_',INTENT_LIMIT,version=3);j.write_at(intent,raw,0);h.sync(intent,'INTENT')
    h.sync(h.sf,'SOURCE_DIRECTORY');h.sync(h.tf,'TARGET_DIRECTORY')
    h.event('INTENT_DURABLE',uuid=p['uuid']);return p


def load(h):
    fd=h.open(h.sf,'publication.intent');p=record(fd,b'VR6PLAN_',INTENT_LIMIT)
    if p['schema']!=3 or p['uuid']!=h.owner['uuid'] or p['intent_identity']!=j.identity(fd) or p['owner_identity']!=h.oid or p['source_directory_identity']!=directory_id(h.sf) or p['target_directory_identity']!=directory_id(h.tf):raise Blocked('INTENT_OWNERSHIP_OR_DIRECTORY')
    if p['source_directory']!=str(h.source) or p['state']!='PUBLICATION_PREPARED' or p['publication_generation']!=1:raise Blocked('INTENT_STATE')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}',p['name']):raise Blocked('INTENT_NAME')
    if p['reservation']!='.'+p['name']+'.publication':raise Blocked('RESERVATION_NAME')
    rf=h.reservation_fd if hasattr(h,'reservation_fd') else h.open(h.tf,p['reservation'],h.write)
    if j.identity(rf)!=p['reservation_identity']:raise Blocked('RESERVATION_IDENTITY')
    try:fcntl.flock(rf,(fcntl.LOCK_EX if h.write else fcntl.LOCK_SH)|fcntl.LOCK_NB)
    except BlockingIOError:raise Blocked('PUBLICATION_ALREADY_ACTIVE')
    r=record(rf,b'VR6RESV_',RESERVATION_LIMIT)
    if r!=dict(schema=3,uuid=p['uuid'],intent_identity=p['intent_identity'],source_directory_identity=p['source_directory_identity'],target_directory_identity=p['target_directory_identity']):raise Blocked('RESERVATION_OWNERSHIP')
    for role in ORDER:
        a=p['artifacts'][role]
        if a['source']!=SOURCES[role] or a['target']!=p['name']+SUFFIXES[role] or a['role']!=role or a['required'] is not True or a['order']!=ORDER.index(role) or a['type']!='regular':raise Blocked('INTENT_ARTIFACT_SCHEMA')
    expected=metadata(p)
    if len(expected)!=p['artifacts']['metadata']['size'] or hashlib.sha256(expected).hexdigest()!=p['artifacts']['metadata']['sha256']:raise Blocked('COMMIT_PLAN')
    h.intent_sha=rec.digest_fd(fd);return p


def journal(h,p):
    docs=[];fds={}
    for k,name in enumerate(('publication.a','publication.b')):
        fd=h.open(h.sf,name,h.write);fds[name]=fd
        if j.identity(fd)!=p['journal_identities'][name]:raise Blocked('PUBLICATION_JOURNAL_IDENTITY')
        if os.fstat(fd).st_size!=j.SLOT_SIZE:raise Blocked('PUBLICATION_JOURNAL_SIZE')
        try:d=record(fd,MAGIC,j.SLOT_SIZE)
        except ValueError:continue
        g=d['generation']
        if d['schema']!=3 or d['uuid']!=p['uuid'] or type(g)!=int or not 1<=g<=len(STATES) or g%2!=k or d['state']!=STATES[g-1] or d['intent_sha256']!=h.intent_sha:raise Blocked('PUBLICATION_JOURNAL_STATE')
        docs.append(d)
    docs.sort(key=lambda d:d['generation'])
    if len(docs)==2 and docs[1]['generation']!=docs[0]['generation']+1:raise Blocked('PUBLICATION_JOURNAL_GENERATION')
    if not docs:
        # Intent is durable before the first state. Only zero slots are unbound.
        if any(os.pread(fd,j.SLOT_SIZE,0)!=bytes(j.SLOT_SIZE) for fd in fds.values()):raise Blocked('NO_VALID_PUBLICATION_JOURNAL')
        return None,fds
    return docs[-1],fds


def advance(h,p,current,slots,state):
    rank=STATES.index(state)+1
    if current and current['generation']>=rank:return current
    if rank!=(current['generation']+1 if current else 1):raise Blocked('PUBLICATION_TRANSITION')
    d=dict(schema=3,uuid=p['uuid'],generation=rank,state=state,intent_sha256=h.intent_sha)
    if state=='PUBLICATION_COMMITTED':d['commit_sha256']=p['artifacts']['metadata']['sha256']
    h.check_dirs();h.event('BEFORE_PUBLICATION_JOURNAL_WRITE',state=state,generation=rank)
    j.write_at(slots['publication.b' if rank%2 else 'publication.a'],j.encode(d,MAGIC,j.SLOT_SIZE,version=3),0)
    h.sync(slots['publication.b' if rank%2 else 'publication.a'],'PUBLICATION_JOURNAL');h.sync(h.sf,'SOURCE_DIRECTORY')
    h.event('PUBLICATION_STATE_DURABLE',state=state,generation=rank);return d


def locate(h,p,role,allow_stage=False):
    a=p['artifacts'][role];s=exists(h.sf,a['source']);t=exists(h.tf,a['target'])
    if bool(s)==bool(t):raise Blocked('AMBIGUOUS_OR_MISSING_ARTIFACT:'+role)
    st=t if t is not None else s
    if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or [st.st_dev,st.st_ino]!=a['identity']:raise Blocked('ARTIFACT_OWNERSHIP:'+role)
    df,name=(h.tf,a['target']) if t is not None else (h.sf,a['source']);fd=h.open(df,name,h.write)
    if j.identity(fd)!=a['identity']:raise Blocked('ARTIFACT_CHANGED:'+role)
    if not (role=='metadata' and t is None and allow_stage):
        if st.st_size!=a['size'] or rec.digest_fd(fd)!=a['sha256']:raise Blocked('ARTIFACT_HASH:'+role)
    return fd,t is not None


def examine(h,p,native):
    h.check_dirs();current,slots=journal(h,p);fds={};locations={}
    for role in ORDER:
        fds[role],locations[role]=locate(h,p,role,True)
    # Metadata source may be empty/torn only while it is private and not journaled prepared.
    data=metadata(p);fd=fds['metadata'];size=os.fstat(fd).st_size
    if size>len(data) or os.pread(fd,size,0)!=data[:size]:raise Blocked('INVALID_COMMIT_METADATA')
    if current and current['generation']>=4 and size!=len(data):raise Blocked('PREPARED_COMMIT_MISSING_BYTES')
    result=validate_data(h,p,{k:fds[k] for k in ORDER[:-1]},native)
    if locations['metadata'] and not all(locations.values()):raise Blocked('COMMIT_WITH_MISSING_ARTIFACTS')
    committed=bool(current and current['state']=='PUBLICATION_COMMITTED')
    if committed and (not all(locations.values()) or current.get('commit_sha256')!=hashlib.sha256(data).hexdigest()):raise Blocked('INVALID_COMMIT_RECEIPT')
    return dict(status='PUBLICATION_COMMITTED' if committed else 'PUBLICATION_INCOMPLETE',success=committed,
        uuid=p['uuid'],state=current['state'] if current else 'INTENT_DURABLE',generation=current['generation'] if current else 0,
        commit_visible=locations['metadata'],locations=locations,native_verification=result,publication_schema=3),current,slots,fds,locations


def inspect_publication(source,target,native):
    try:
        with Transaction(source,target,False,lambda n,d:None) as h:
            if exists(h.sf,'publication.intent') is None:return dict(status='PUBLICATION_NOT_PREPARED',success=False)
            p=load(h);return examine(h,p,native)[0]
    except (OSError,ValueError,KeyError,TypeError) as e:return dict(status='PUBLICATION_RECOVERY_BLOCKED',success=False,reason=str(e),errno=getattr(e,'errno',None))


def publish(source,target,name,native,*,approval,phase=lambda n,d:None):
    return _publish(source,target,native,name=name,approval=approval,phase=phase)


def recover_publication(source,target,native,*,phase=lambda n,d:None):
    return _publish(source,target,native,phase=phase)


def _publish(source,target,native,*,name=None,approval=None,phase):
    stage='OPEN';h=None
    try:
        with Transaction(source,target,True,phase) as h:
            if exists(h.sf,'publication.intent') is None:
                if name is None:raise Blocked('PUBLICATION_INTENT_REQUIRED')
                prepare(h,name,approval,native)
            p=load(h)
            if name is not None and (name!=p['name'] or approval!=p['approval']):raise Blocked('STALE_PUBLICATION_INTENT')
            r,current,slots,fds,locations=examine(h,p,native)
            if r['success']:return dict(r,changed=False,metrics=h.metrics)
            current=advance(h,p,current,slots,STATES[0]);current=advance(h,p,current,slots,STATES[1])
            for role in ORDER[:-1]:
                stage='RENAME_'+role.upper();h.event('BEFORE_'+stage)
                # Re-open name and verify content/identity immediately at the move boundary.
                fd,published=locate(h,p,role)
                if not published:
                    h.check_dirs();t=time.monotonic_ns();rename_noreplace(h.sf,p['artifacts'][role]['source'],h.tf,p['artifacts'][role]['target']);elapsed=time.monotonic_ns()-t
                    h.metrics[stage]=dict(count=1,total_ns=elapsed)
                locate(h,p,role);h.event('AFTER_'+stage)
            # Repeat syncs safely when a prior attempt reached farther than its journal.
            stage='ARTIFACT_SYNC'
            for role in ORDER[:-1]:h.sync(fds[role],'FINAL_'+role.upper())
            h.sync(h.sf,'ARTIFACT_SOURCE_DIRECTORY');h.sync(h.tf,'ARTIFACT_TARGET_DIRECTORY')
            for role in ORDER[:-1]:locate(h,p,role)
            current=advance(h,p,current,slots,STATES[2])
            stage='COMMIT_STAGING';fd,published=locate(h,p,'metadata',True);raw=metadata(p)
            if not published:
                at=os.fstat(fd).st_size
                if at>len(raw) or os.pread(fd,at,0)!=raw[:at]:raise Blocked('INVALID_COMMIT_STAGING')
                h.event('BEFORE_COMMIT_STAGING_WRITE');started=time.monotonic_ns();j.write_at(fd,raw[at:],at);h.metrics['COMMIT_STAGING']=dict(count=1,total_ns=time.monotonic_ns()-started);h.event('AFTER_COMMIT_STAGING_WRITE')
            h.sync(fd,'COMMIT_FILE');locate(h,p,'metadata')
            current=advance(h,p,current,slots,STATES[3])
            stage='RENAME_METADATA';h.event('BEFORE_RENAME_METADATA')
            for role in ORDER[:-1]:locate(h,p,role)
            fd,published=locate(h,p,'metadata')
            if not published:
                h.check_dirs();t=time.monotonic_ns();rename_noreplace(h.sf,SOURCES['metadata'],h.tf,p['artifacts']['metadata']['target']);h.metrics[stage]=dict(count=1,total_ns=time.monotonic_ns()-t)
            locate(h,p,'metadata');h.event('AFTER_RENAME_METADATA')
            current=advance(h,p,current,slots,STATES[4])
            stage='COMMIT_SYNC';h.sync(h.sf,'COMMIT_SOURCE_DIRECTORY');h.sync(h.tf,'COMMIT_TARGET_DIRECTORY')
            # Independent read-only validation of actual final names before terminal journal/ACK.
            examine(h,p,native)
            current=advance(h,p,current,slots,STATES[5])
            result=examine(h,p,native)[0];h.event('BEFORE_ACK');return dict(result,changed=True,metrics=h.metrics)
    except (OSError,ValueError,KeyError,TypeError) as e:
        return dict(status='PUBLICATION_RECOVERY_BLOCKED',success=False,reason=str(e),errno=getattr(e,'errno',None),stage=stage,metrics=h.metrics if h else {})
