"""Bounded experimental MKV finalization, port of EXP-3.2 c6e3816430.

The same virtual clock, duration sentinel and streamed tail Cues are retained.
Header edits are now completely planned/validated BEFORE any append or patch.
EXP-4 durable adapter supplies WAL/sync guards; standalone parser fixtures do not.
No recovery or publication is provided.
"""
from pathlib import Path
from fractions import Fraction
import hashlib,struct,zlib,time,tracemalloc,threading
from .storage_protocol import StreamContract,MAX_PACKETS,MAX_PACKET

HEADER_LIMIT=65536
PAYLOAD_LIMIT=32*1024**2
CHUNK=65536
READ_BYTES=0
MAX_READ=0
INFO=struct.Struct('<20iq')
RECORD=struct.Struct('<qqII32s')


def media_path(path):
    # Recovery read views are FD-backed, bounded and strictly read-only. Ordinary
    # writer/finalizer paths retain their existing pathlib behavior.
    return path if getattr(path,'storage_read_view',False) else Path(path)


def exact_read(f,n):
    global READ_BYTES,MAX_READ
    if not 0<=n<=HEADER_LIMIT:raise ValueError('READ_BOUND')
    data=bytearray();MAX_READ=max(MAX_READ,n)
    while len(data)<n:
        part=f.read(n-len(data))
        if not part:raise ValueError('TRUNCATED')
        READ_BYTES+=len(part);data.extend(part)
    return bytes(data)


def write_exact(f,data):
    view=memoryview(data);done=0
    while done<len(view):
        n=f.write(view[done:])
        if n is None or n<=0:raise OSError('SHORT_WRITE')
        done+=n


def vint(f,identifier=False):
    b=exact_read(f,1)[0];width=1
    while width<=8 and not b & (1<<(8-width)):width+=1
    if width>8 or identifier and width>4:raise ValueError('INVALID_EBML_VINT')
    v=int.from_bytes(bytes([b])+exact_read(f,width-1),'big')
    if not identifier:v &= (1<<(7*width))-1
    return v,width


def element(f,limit):
    start=f.tell();eid,iw=vint(f,True);size,sw=vint(f)
    unknown=size==(1<<(7*sw))-1
    end=limit if unknown else f.tell()+size
    if end>limit:raise ValueError('ELEMENT_OUT_OF_RANGE')
    return dict(id=eid,start=start,data=f.tell(),end=end,size=end-f.tell(),unknown=unknown,width=sw)


def children(f,start,end):
    pos=start
    while pos<end:
        f.seek(pos);e=element(f,end)
        if e['unknown']:raise ValueError('UNSUPPORTED_UNKNOWN_ELEMENT')
        yield e
        pos=e['end']
    if pos!=end:raise ValueError('BAD_ELEMENT_END')


def uint(f,e):
    if not 1<=e['size']<=8:raise ValueError('BAD_UINT')
    f.seek(e['data']);return int.from_bytes(exact_read(f,e['size']),'big')


def topology(path):
    with media_path(path).open('rb') as f:
        end=f.seek(0,2);f.seek(0);ebml=element(f,end)
        if ebml['id']!=0x1A45DFA3:raise ValueError('NOT_EBML')
        f.seek(ebml['end']);segment=element(f,end)
        if segment['id']!=0x18538067:raise ValueError('NOT_SEGMENT')
        levels=[];pos=segment['data'];cluster=None
        while pos<segment['end']:
            f.seek(pos);e=element(f,segment['end'])
            if e['id']==0x1F43B675:cluster=e;break
            if e['end']>HEADER_LIMIT:raise ValueError('HEADER_LIMIT')
            levels.append(e);pos=e['end']
        if cluster is None:raise ValueError('EMPTY_VIDEO')
        return dict(segment=segment,levels=levels,first_cluster=cluster['start'],size=end)


MASTERS={0x1549A966,0x1654AE6B,0xAE,0xE0,0x55B0,0x114D9B74,0x4DBB,0x1254C367,0x7373,0x63C0,0x67C8}

def header_nodes(f,start,end,depth=0,parent=None):
    if depth>8:raise ValueError('HEADER_NESTING')
    for e in children(f,start,end):
        yield e,parent
        if e['id'] in MASTERS:
            yield from header_nodes(f,e['data'],e['end'],depth+1,e)


def block_info(f,e,base,cluster,group=None):
    f.seek(e['data']);track,width=vint(f)
    if track!=1 or e['size']<width+3:raise ValueError('UNSUPPORTED_TRACK')
    rel,flags=struct.unpack('>hB',exact_read(f,3))
    if flags&6:raise ValueError('UNSUPPORTED_LACING')
    size=e['end']-f.tell()
    if not 0<size<=PAYLOAD_LIMIT:raise ValueError('PAYLOAD_LIMIT')
    return dict(pts=base+rel,relative=rel,flags=flags,payload=f.tell(),size=size,
                key=bool(flags&128) if group is None else group['key'],
                duration=None if group is None else group['duration'],cluster=cluster['start'],
                cluster_data=cluster['data'],relative_pos=(e['start'] if group is None else group['start'])-cluster['data'])


def blocks(path,limit=None):
    topo=topology(path)
    with media_path(path).open('rb') as f:
        for e in children(f,topo['segment']['data'],limit or topo['size']):
            if e['id']!=0x1F43B675:continue
            base=None
            for c in children(f,e['data'],e['end']):
                if c['id']==0xE7:base=uint(f,c)
                elif c['id']==0xA3:
                    if base is None:raise ValueError('MISSING_CLUSTER_TIMESTAMP')
                    yield block_info(f,c,base,e)
                elif c['id']==0xA0:
                    group=dict(start=c['start'],key=True,duration=None);block=None
                    for b in children(f,c['data'],c['end']):
                        if b['id']==0xA1:
                            if block is not None:raise ValueError('MULTIPLE_BLOCKS')
                            block=b
                        elif b['id']==0x9B:group['duration']=uint(f,b)
                        elif b['id']==0xFB:group['key']=False
                        elif b['id']!=0xBF:raise ValueError('UNSUPPORTED_BLOCKGROUP_DATA')
                    if base is None or block is None:raise ValueError('MISSING_BLOCK')
                    yield block_info(f,block,base,e,group)


def length(n,width=None):
    if n<0 or n>=(1<<56)-1:raise ValueError('EBML_SIZE_OVERFLOW')
    width=width or next(w for w in range(1,9) if n<(1<<(7*w))-1)
    if n>=(1<<(7*width))-1:raise ValueError('EBML_SIZE_WIDTH')
    return ((1<<(7*width))|n).to_bytes(width,'big')


def eb(eid,body,width=None):
    ident=eid.to_bytes((eid.bit_length()+7)//8,'big')
    return ident+length(len(body),width)+body


def eu(eid,value):
    if not 0<=value<1<<64:raise ValueError('UINT_OVERFLOW')
    return eb(eid,value.to_bytes(max(1,(value.bit_length()+7)//8),'big'))


def void(total):
    if total<2:raise ValueError('VOID_TOO_SMALL')
    for w in range(1,9):
        payload=total-1-w
        if 0<=payload<(1<<(7*w))-1:return b'\xec'+length(payload,w)+bytes(payload)
    raise ValueError('VOID_SIZE')


def cue(packet,segment_data):
    data=eu(0xB3,packet['pts'])+eb(0xB7,eu(0xF7,1)+eu(0xF1,packet['cluster']-segment_data)+eu(0xF0,packet['relative_pos']))
    result=eb(0xBB,data)
    if len(result)>64:raise ValueError('CUE_BOUND')
    return result


def hash_payload(f,packet):
    h=hashlib.sha256();f.seek(packet['payload']);left=packet['size']
    while left:
        b=exact_read(f,min(CHUNK,left));h.update(b);left-=len(b)
    return h.digest()


class Witness:
    def __init__(self,path):
        self.file=media_path(path).open('rb');self.hash=hashlib.sha256();self.count=0
        if self.read(8)!=b'EXW32BIN':raise ValueError('WITNESS_MAGIC')
        version,rs,ms,flags=struct.unpack('<4I',self.read(16))
        if (version,rs,flags)!=(1,56,15) or not INFO.size<=ms<=INFO.size+65536:raise ValueError('WITNESS_SCHEMA')
        metadata=self.read(ms);self.info=INFO.unpack(metadata[:INFO.size]);self.extra=metadata[INFO.size:]
        self.contract=StreamContract.from_wire(metadata)
        if self.contract.codec!=33:raise ValueError('WITNESS_CODEC')
        if self.info[19]!=len(self.extra):raise ValueError('WITNESS_METADATA')
        self.header_bytes=24+ms
        self.records_end=media_path(path).stat().st_size-48
        if self.records_end<self.header_bytes or (self.records_end-self.header_bytes)%56 or (self.records_end-self.header_bytes)//56>MAX_PACKETS:raise ValueError('WITNESS_LENGTH')
    def read(self,n):
        b=exact_read(self.file,n);self.hash.update(b);return b
    def next(self):
        if self.file.tell()>=self.records_end:raise ValueError('WITNESS_SHORT')
        self.count+=1;record=RECORD.unpack(self.read(56))
        pts,duration,size,flags,digest=record
        if pts==-(2**63) or duration<0 or not 0<size<=MAX_PACKET or flags not in (0,1):raise ValueError('WITNESS_RECORD_PROFILE')
        return record
    def finish(self):
        if self.file.tell()!=self.records_end:raise ValueError('WITNESS_UNUSED_RECORDS')
        footer=exact_read(self.file,48)
        if footer[:8]!=b'EXW32END' or int.from_bytes(footer[8:16],'little')!=self.count or footer[16:]!=self.hash.digest():raise ValueError('WITNESS_FOOTER')
        if self.file.read(1):raise ValueError('WITNESS_TRAILING')
        self.file.close()


def verify_header(path,virtual):
    topo=topology(path)
    with media_path(path).open('rb') as f:
        data=exact_read(f,topo['first_cluster'])
        nodes=list(header_nodes(f,topo['segment']['data'],topo['first_cluster']))
    if len(nodes)>1024:raise ValueError('HEADER_NODE_LIMIT')
    for e,parent in nodes:
        if e['id']==0xBF:
            body=data[parent['data']:e['start']]+data[e['end']:parent['end']]
            if e['size']!=4 or int.from_bytes(data[e['data']:e['end']],'little')!=zlib.crc32(body):raise ValueError('HEADER_CRC_MISMATCH')
        if e['id']==0x2AD7B1:
            if int.from_bytes(data[e['data']:e['end']],'big')!=(1000000 if virtual else 1000):raise ValueError('TIMESTAMP_SCALE_MISMATCH')
    return topo


def verify_metadata(path,w,virtual):
    t=topology(path);i=w.info;fields={}
    wanted={0x86,0x63A2,0xB0,0xBA,0x54B0,0x54BA,0x54B2,0x55B1,0x55B9,0x55BA,0x55BB,0x55B7,0x55B8,0x23E383}
    with media_path(path).open('rb') as f:
        for e,parent in header_nodes(f,t['segment']['data'],t['first_cluster']):
            if e['id'] in wanted:
                if e['id'] in fields:raise ValueError('DUPLICATE_STREAM_METADATA')
                f.seek(e['data']);fields[e['id']]=exact_read(f,e['size'])
    number=lambda eid,default: int.from_bytes(fields[eid],'big') if eid in fields else default
    if fields.get(0x86)!=b'V_FFV1' or fields.get(0x63A2)!=w.extra or (number(0xB0,0),number(0xBA,0))!=(i[3],i[4]):raise ValueError('STREAM_METADATA_MISMATCH')
    for eid,value,unspecified in [(0x55B9,i[6],0),(0x55BB,i[7],2),(0x55BA,i[8],2),(0x55B1,i[9],2)]:
        if number(eid,unspecified)!=value:raise ValueError('COLOR_METADATA_MISMATCH')
    if i[10]:
        loc=i[10]-1;expected=((loc&1)+1,((loc>>1)^(loc<4))+1)
        if (number(0x55B7,0),number(0x55B8,0))!=expected:raise ValueError('CHROMA_METADATA_MISMATCH')
    elif 0x55B7 in fields or 0x55B8 in fields:raise ValueError('UNKNOWN_CHROMA_CHANGED')
    if i[11]==0:
        if number(0x54B2,0)!=4:raise ValueError('UNKNOWN_SAR_CHANGED')
    else:
        dar=Fraction(number(0x54B0,i[3]),number(0x54BA,i[4]))
        if dar/Fraction(i[3],i[4])!=Fraction(i[11],i[12]):raise ValueError('SAR_METADATA_MISMATCH')
    default=1000000000000000 if virtual else int(Fraction(1000000000*i[16],i[15]))
    if number(0x23E383,0)!=default:raise ValueError('DEFAULT_DURATION_MISMATCH')



def verify_cluster_crcs(path):
    """Check EBML Cluster CRCs with bounded reads, in addition to FFV1 CRCs."""
    topo=topology(path)
    with media_path(path).open('rb') as f:
        for cluster in children(f,topo['segment']['data'],topo['size']):
            if cluster['id']!=0x1F43B675:continue
            found=None
            for elem in children(f,cluster['data'],cluster['end']):
                if elem['id']==0xBF:
                    if found is not None or elem['size']!=4:raise ValueError('CLUSTER_CRC_LAYOUT')
                    found=elem
                elif elem['id'] not in (0xE7,0xA3,0xA0):raise ValueError('UNSUPPORTED_CLUSTER_ELEMENT')
            if found is None:raise ValueError('MISSING_CLUSTER_CRC')
            f.seek(found['data']);expected=int.from_bytes(exact_read(f,4),'little');crc=0
            for start,end in [(cluster['data'],found['start']),(found['end'],cluster['end'])]:
                f.seek(start)
                while f.tell()<end:crc=zlib.crc32(exact_read(f,min(CHUNK,end-f.tell())),crc)
            if expected!=crc:raise ValueError('CLUSTER_CRC_MISMATCH')


def verify_final_duration(path,end_us):
    topo=topology(path)
    if topo['segment']['unknown'] or topo['segment']['width']!=8 or topo['segment']['end']!=topo['size']:raise ValueError('FINAL_SEGMENT_SIZE_MISMATCH')
    durations=[]
    with media_path(path).open('rb') as f:
        for elem,parent in header_nodes(f,topo['segment']['data'],topo['first_cluster']):
            if elem['id']==0x4489:
                if elem['size']!=8:raise ValueError('DURATION_LAYOUT')
                f.seek(elem['data']);durations.append(struct.unpack('>d',exact_read(f,8))[0])
            if elem['id']==0x7BA9:raise ValueError('UNFINALIZED_DURATION_RESERVATION')
            if elem['id']==0x45A3:
                f.seek(elem['data'])
                if exact_read(f,elem['size'])==b'DURATION':raise ValueError('UNSUPPORTED_LIVE_DURATION_TAG')
    if durations!=[float(end_us)]:raise ValueError('FINAL_DURATION_MISMATCH')

def check(path,witness,*,virtual=False):
    topo=verify_header(path,virtual);w=Witness(witness);verify_metadata(path,w,virtual);i=w.info;tb=Fraction(i[13],i[14]);origin=i[20]
    n=q=ibytes=crc=0;last=None;end=Fraction(0);clusters=0;prevcluster=None
    with media_path(path).open('rb') as f:
        for packet in blocks(path):
            pts,duration,size,flags,digest=w.next()
            expect=(pts-origin)*tb*1000000
            dur=duration*tb*1000000
            if expect.denominator!=1 or dur.denominator!=1:raise ValueError('NON_EXACT_TIMEBASE')
            if last is not None and expect<last:raise ValueError('BACKWARD_PTS')
            if packet['pts']!=expect or packet['size']!=size or packet['key']!=bool(flags&1):raise ValueError('PACKET_METADATA_MISMATCH')
            if hash_payload(f,packet)!=digest:raise ValueError('PAYLOAD_HASH_MISMATCH')
            # At 1 us, BlockDuration expresses original positive durations.
            # Unknown duration stays unknown in witness; DefaultDuration is derived.
            if duration>0 and packet['duration']!=dur:raise ValueError('POSITIVE_DURATION_MISMATCH')
            effective=dur if duration else Fraction(1000000*i[16],i[15])
            end=max(end,expect+effective)
            if packet['key']:
                b=cue(packet,topo['segment']['data']);ibytes+=len(b);crc=zlib.crc32(b,crc);q+=1
            if packet['cluster']!=prevcluster:clusters+=1;prevcluster=packet['cluster']
            last=expect;n+=1
    w.finish()
    verify_cluster_crcs(path)
    if not virtual:verify_final_duration(path,end)
    return dict(packets=n,keyframes=q,clusters=clusters,cue_body_bytes=ibytes,cue_crc32=crc,derived_end_us=str(end),
                witness_bytes=media_path(witness).stat().st_size,witness_record_bytes=56,witness_header_bytes=w.header_bytes,nominal_duration_ns=str(Fraction(1000000000*i[16],i[15])),
                packet_memory_bound=CHUNK,header_limit=HEADER_LIMIT,info=i)


def plan_header(path,topo,summary,append_cues,final_size):
    # Only bounded pre-cluster header bytes are materialized. No video payload.
    if topo['first_cluster']>HEADER_LIMIT:raise ValueError('HEADER_LIMIT')
    with media_path(path).open('rb') as f:
        before=exact_read(f,topo['first_cluster'])
        nodes=list(header_nodes(f,topo['segment']['data'],topo['first_cluster']))
    if len(nodes)>1024:raise ValueError('HEADER_NODE_LIMIT')
    b=bytearray(before);duration_us=Fraction(summary['derived_end_us'])
    if duration_us<0 or duration_us>2**53:raise ValueError('DURATION_RANGE')
    info=next(e for e in topo['levels'] if e['id']==0x1549A966)
    scales=[e for e,parent in nodes if e['id']==0x2AD7B1]
    if len(scales)!=1 or scales[0]['size']!=3:raise ValueError('SCALE_LAYOUT')
    scale=scales[0];old=int.from_bytes(b[scale['data']:scale['end']],'big')
    if old!=1000000:raise ValueError('INITIAL_SCALE')
    b[scale['data']:scale['end']]=(1000).to_bytes(3,'big')
    defaults=[e for e,parent in nodes if e['id']==0x23E383]
    if len(defaults)!=1:raise ValueError('DEFAULT_DURATION_LAYOUT')
    default=defaults[0]
    if int.from_bytes(b[default['data']:default['end']],'big')!=1000000000000000:raise ValueError('DEFAULT_DURATION_SENTINEL')
    nominal=int(Fraction(summary['nominal_duration_ns']))
    if not 0<nominal<1<<(8*default['size']):raise ValueError('NOMINAL_DURATION_RANGE')
    b[default['data']:default['end']]=nominal.to_bytes(default['size'],'big')
    durations=[e for e,parent in nodes if e['id']==0x4489]
    if append_cues:
        title=next(e for e,parent in nodes if e['id']==0x7BA9)
        if bytes(b[title['data']:title['end']])!=b'EXP32_DURATION_RESERVATION_______________________________________':raise ValueError('DURATION_RESERVATION')
        replacement=eb(0x4489,struct.pack('>d',float(duration_us)))
        replacement+=void(title['end']-title['start']-len(replacement))
        b[title['start']:title['end']]=replacement
    else:
        if len(durations)!=1 or durations[0]['size']!=8:raise ValueError('DURATION_LAYOUT')
        e=durations[0];b[e['data']:e['end']]=struct.pack('>d',float(duration_us))
        for e,parent in nodes:
            if e['id']!=0x67C8:continue
            import io
            with path.open('rb') as f:
                cs=list(children(f,e['data'],e['end']))
            name=next((x for x in cs if x['id']==0x45A3),None);value=next((x for x in cs if x['id']==0x4487),None)
            if name and value and b[name['data']:name['end']]==b'DURATION':
                us=int(duration_us);h=us//3600000000;m=us//60000000%60;s=us//1000000%60;ns=us%1000000*1000
                text=f'{h:02d}:{m:02d}:{s:02d}.{ns:09d}'.encode()
                if len(text)>value['size']:raise ValueError('DURATION_TAG_WIDTH')
                b[value['data']:value['end']]=text+bytes(value['size']-len(text))
    # CRC-bearing bounded header masters: recompute from innermost outward.
    for e,parent in sorted(((e,p) for e,p in nodes if e['id']==0xBF),key=lambda pair:pair[1]['size']):
        if e['size']!=4:raise ValueError('CRC_LAYOUT')
        body=b[parent['data']:e['start']]+b[e['end']:parent['end']]
        b[e['data']:e['end']]=zlib.crc32(body).to_bytes(4,'little')
    if append_cues:
        start=topo['segment']['data'];stop=info['start']
        entries=b''
        targets=[e for e in topo['levels'] if e['id'] in (0x1549A966,0x1654AE6B,0x1254C367)]
        targets.append(dict(id=0x1C53BB6B,start=topo['size']))
        for e in targets:
            entries+=eb(0x4DBB,eb(0x53AB,e['id'].to_bytes(4,'big'))+eu(0x53AC,e['start']-start))
        body=eb(0xBF,zlib.crc32(entries).to_bytes(4,'little'))+entries
        seek=eb(0x114D9B74,body)
        if stop-start-len(seek)==1:seek=eb(0x114D9B74,body,2)
        b[start:stop]=seek+void(stop-start-len(seek)) if stop-start>len(seek) else seek
        finalsize=final_size
        seg=topo['segment'];b[seg['data']-8:seg['data']]=length(finalsize-seg['data'],8)
    if len(b)!=len(before):raise ValueError('HEADER_LENGTH_CHANGED')
    runs=[]
    for n,(old,new) in enumerate(zip(before,b)):
        if old!=new:
            if runs and runs[-1][1]==n:runs[-1][1]+=1
            else:runs.append([n,n+1])
    return dict(header_bytes_read=len(before),patch_bytes=sum(z-a for a,z in runs),patch_ranges=runs,
                payload_write_bytes=0,whole_video_copy=False,info_duration_us=str(duration_us)),before,bytes(b)


def index_entries(path):
    t=topology(path);found=0
    with media_path(path).open('rb') as f:
        for e in children(f,t['segment']['data'],t['size']):
            if e['id']!=0x1C53BB6B:continue
            found+=1;crc=None;actual=0
            for point in children(f,e['data'],e['end']):
                if point['id']==0xBF:
                    f.seek(point['data']);crc=int.from_bytes(exact_read(f,4),'little');continue
                if point['id']!=0xBB or point['end']-point['start']>64:raise ValueError('CUE_POINT_BOUND')
                f.seek(point['start']);actual=zlib.crc32(exact_read(f,point['end']-point['start']),actual)
                record={}
                for child in children(f,point['data'],point['end']):
                    if child['id']==0xB3:record['pts']=uint(f,child)
                    elif child['id']==0xB7:
                        for item in children(f,child['data'],child['end']):
                            if item['id'] in (0xF7,0xF1,0xF0):record[item['id']]=uint(f,item)
                if record.get(0xF7)!=1:raise ValueError('CUE_TRACK')
                yield record
            if crc is not None and crc!=actual:raise ValueError('CUES_CRC_MISMATCH')
    if found!=1:raise ValueError('CUES_COUNT')


def verify_index(path):
    import itertools
    t=topology(path);count=0
    keys=(p for p in blocks(path) if p['key'])
    for entry,packet in itertools.zip_longest(index_entries(path),keys):
        if entry is None or packet is None:raise ValueError('CUE_KEYFRAME_COUNT')
        if (entry['pts'],entry.get(0xF1),entry.get(0xF0))!=(packet['pts'],packet['cluster']-t['segment']['data'],packet['relative_pos']):raise ValueError('CUE_TARGET_MISMATCH')
        count+=1
    return count



FINALIZE_LOCK=threading.Lock()


def validate_layout(path,topo):
    """Reject unmeasured layouts before appending even a single Cues byte."""
    if topo['segment']['width']!=8 or not topo['segment']['unknown']:
        raise ValueError('UNSUPPORTED_SEGMENT_LAYOUT')
    allowed={0x114D9B74,0xEC,0x1549A966,0x1654AE6B,0x1254C367}
    if any(e['id'] not in allowed for e in topo['levels']):raise ValueError('UNSUPPORTED_HEADER_MASTER')
    ids=[e['id'] for e in topo['levels']]
    if any(ids.count(eid)!=1 for eid in allowed-{0xEC}):raise ValueError('HEADER_MASTER_COUNT')
    with media_path(path).open('rb') as f:
        nodes=list(header_nodes(f,topo['segment']['data'],topo['first_cluster']))
        if sum(e['id']==0xAE for e,parent in nodes)!=1:raise ValueError('TRACK_COUNT')
        if sum(e['id']==0x7BA9 for e,parent in nodes)!=1 or any(e['id']==0x4489 for e,parent in nodes):raise ValueError('DURATION_RESERVATION_LAYOUT')
        for e,parent in nodes:
            if e['id']==0x45A3:
                f.seek(e['data'])
                if exact_read(f,e['size'])==b'DURATION':raise ValueError('UNSUPPORTED_LIVE_DURATION_TAG')
            if e['id'] in (0xD7,0x83) and uint(f,e)!=1:raise ValueError('TRACK_NUMBER_OR_TYPE')
        for e in children(f,topo['segment']['data'],topo['size']):
            if e['start']>=topo['first_cluster'] and e['id']!=0x1F43B675:raise ValueError('UNSUPPORTED_BODY_OR_ALREADY_APPENDED_INDEX')


def verify_seek_head(path):
    topo=topology(path);head=next(e for e in topo['levels'] if e['id']==0x114D9B74)
    expected={e['id']:e['start']-topo['segment']['data'] for e in topo['levels'] if e['id'] in (0x1549A966,0x1654AE6B,0x1254C367)}
    observed={}
    with media_path(path).open('rb') as f:
        for e in children(f,topo['segment']['data'],topo['size']):
            if e['id']==0x1C53BB6B:expected[e['id']]=e['start']-topo['segment']['data']
        for e in children(f,head['data'],head['end']):
            if e['id']==0xBF:continue
            if e['id']!=0x4DBB:raise ValueError('SEEK_ENTRY_LAYOUT')
            fields={c['id']:uint(f,c) for c in children(f,e['data'],e['end'])}
            if set(fields)!={0x53AB,0x53AC} or fields[0x53AB] in observed:raise ValueError('SEEK_ENTRY_FIELDS')
            observed[fields[0x53AB]]=fields[0x53AC]
    if observed!=expected:raise ValueError('SEEK_HEAD_TARGET_MISMATCH')


def finalize(path,witness,*,capacity_check=lambda needed:None,phase=lambda name,data:None,durable=None):
    """One private MKV, constant memory; no retry/recovery of partial finalization."""
    with FINALIZE_LOCK:
        return _finalize(media_path(path),media_path(witness),capacity_check,phase,durable)


def _finalize(path,witness,capacity_check,phase,durable):
    global READ_BYTES,MAX_READ
    READ_BYTES=MAX_READ=0;owned_trace=not tracemalloc.is_tracing()
    if owned_trace:tracemalloc.start()
    try:
        begin=time.monotonic();topo=topology(path);identity=path.stat()
        summary=check(path,witness,virtual=True);validate_layout(path,topo)
        body=summary['cue_body_bytes']+6
        prefix=(0x1C53BB6B).to_bytes(4,'big')+length(body,8)+eb(0xBF,summary['cue_crc32'].to_bytes(4,'little'))
        expected_append=len(prefix)+summary['cue_body_bytes']
        if expected_append>64*summary['keyframes']+18:raise ValueError('INDEX_APPEND_BOUND')
        # Crucial port refinement: plan every replacement and validate all widths,
        # CRCs/sentinels/offsets before an index or header write can take place.
        patched,before,after=plan_header(path,topo,summary,True,topo['size']+expected_append)
        capacity_check(expected_append+2*HEADER_LIMIT+(360448 if durable else 0))
        detail=dict(index_append_bytes=expected_append,patch_ranges=patched['patch_ranges'],
              header_before=before,header_after=after,video_device=identity.st_dev,video_inode=identity.st_ino,video_size=identity.st_size)
        if durable:durable.prepare(detail)
        phase('finalization_prepared',detail)
        if path.stat().st_size!=identity.st_size:raise ValueError('VIDEO_CHANGED_BEFORE_FINALIZATION')
        with path.open('rb') as f:
            if exact_read(f,len(before))!=before:raise ValueError('HEADER_CHANGED_BEFORE_FINALIZATION')
        index_append=0
        with path.open('ab',buffering=0) as out:
            put=(lambda data:durable.append(out,data)) if durable else (lambda data:write_exact(out,data))
            put(prefix);index_append+=len(prefix)
            for packet in blocks(path,limit=topo['size']):
                if packet['key']:
                    b=cue(packet,topo['segment']['data']);put(b);index_append+=len(b)
        if index_append!=expected_append:raise ValueError('INDEX_APPEND_SIZE')
        phase('index_appended',dict(bytes=index_append))
        with path.open('r+b',buffering=0) as out:
            if exact_read(out,len(before))!=before:raise ValueError('HEADER_CHANGED_BEFORE_PATCH')
            for a,z in patched['patch_ranges']:
                if durable:durable.patch(out,a,z)
                else:out.seek(a);write_exact(out,after[a:z])
        if durable:durable.applied()
        phase('header_patched',dict(bytes=patched['patch_bytes']))
        final=check(path,witness)
        if verify_index(path)!=summary['keyframes']:raise ValueError('INDEX_VALIDATION')
        verify_seek_head(path)
        if path.stat().st_size!=topo['size']+index_append:raise ValueError('FINAL_FILE_SIZE')
        if durable:durable.sealed()
        _,peak=tracemalloc.get_traced_memory()
        return dict(**{k:v for k,v in summary.items() if k!='info'},**patched,index_append_bytes=index_append,
                    close_file_growth_bytes=index_append,close_logical_write_bytes=index_append+patched['patch_bytes'],
                    finalization_python_peak_bytes=peak,elapsed_s=time.monotonic()-begin,final_payload_verification=True,
                    index_spool_bytes=0,close_index_bound_bytes=64*summary['keyframes']+18,
                    logical_read_bytes=READ_BYTES,maximum_read_request_bytes=MAX_READ)
    finally:
        if owned_trace:tracemalloc.stop()
