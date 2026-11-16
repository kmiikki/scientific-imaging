"""EXP-3.2's N/Q stop budget. Counters are values, never N-sized arrays."""
import os
from .storage_protocol import MAX_PACKET,MAX_EXTRADATA,MAX_PACKETS,integer

HEADER_LIMIT=65536
FIXED_RESERVE=2*1048576+2*MAX_PACKET+2*HEADER_LIMIT  # 69,337,088 bytes


def index_bound(keys):
    integer(keys,0,MAX_PACKETS,'KEY_COUNT')
    return 64*keys+18


def witness_bound(packets,extra=MAX_EXTRADATA):
    integer(packets,0,MAX_PACKETS,'PACKET_COUNT');integer(extra,0,MAX_EXTRADATA,'EXTRADATA_SIZE')
    return 160+extra+56*packets


def stop_reserve(keys,incoming_payload=0):
    integer(incoming_payload,0,MAX_PACKET,'PAYLOAD_SIZE')
    return index_bound(keys)+FIXED_RESERVE+incoming_payload


def capacity_model(video_bytes,packets,keys,*,initial_free=150_000_000_000,extra=MAX_EXTRADATA):
    """video_bytes is the final MKV size, including its own block/cue overhead.

    For a payload-only prediction use payload_capacity_model instead. Neither
    model allocates a large file, reserves physical space or proves durability.
    Admission must also satisfy the running writer: final V alone does not tell
    how many Cues bytes have already been counted inside it. Reserve the index
    bound conservatively in the admission test, not as a second final file.
    """
    integer(video_bytes,0,2**63-1,'VIDEO_BYTES');integer(initial_free,0,2**63-1,'FREE_BYTES')
    if keys>packets:raise ValueError('KEY_COUNT_EXCEEDS_PACKETS')
    witness=witness_bound(packets,extra);index=index_bound(keys)
    final_consumption=video_bytes+witness
    required=final_consumption+index+FIXED_RESERVE
    return dict(video_bytes=video_bytes,packets=packets,keys=keys,witness_bytes=witness,
                index_inside_video_bound=index,close_reserve=index+FIXED_RESERVE,
                final_consumption_bytes=final_consumption,
                model_basis="final V includes actual Cues; admission conservatively reserves maximum pending Cues",
                required_initial_bytes=required,initial_free_bytes=initial_free,
                admitted_by_model=required<=initial_free,simulation_only=True)


def payload_capacity_model(payload_bytes,packets,keys,**kwargs):
    # Safe profile bound, C<=N; Cues is included once in the predicted video.
    video=payload_bytes+192*packets+HEADER_LIMIT+index_bound(keys)
    result=capacity_model(video,packets,keys,**kwargs);result['payload_bytes']=payload_bytes
    # Here the pre-close body bound IS known. Body+index+W+fixed matches the
    # EXP-3.2 stop budget; do not reserve the same index twice in this forecast.
    result['known_preclose_body_upper_bound']=video-index_bound(keys)
    result['required_initial_bytes']=result['final_consumption_bytes']+FIXED_RESERVE
    result['admitted_by_model']=result['required_initial_bytes']<=result['initial_free_bytes']
    result['model_basis']='known body upper bound + pending Cues + witness + fixed reserve'
    return result


class SpaceMonitor:
    def __init__(self,directory,available=None):
        self.fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        self.available=available;self.checks=0;self.minimum_free=None

    def check(self,needed):
        stat=os.fstatvfs(self.fd)
        free=stat.f_bavail*stat.f_frsize if self.available is None else self.available()
        integer(free,0,2**63-1,'AVAILABLE_BYTES')
        self.checks+=1;self.minimum_free=free if self.minimum_free is None else min(free,self.minimum_free)
        if free<needed:raise OSError(f'INSUFFICIENT_SPACE_BEFORE_WRITE: free={free}, required={needed}')
        return free

    def close(self):
        if self.fd is not None:
            fd,self.fd=self.fd,None;os.close(fd)


def durable_stop_reserve(keys,incoming_payload=0):
    """EXP-4 additional bounded journals/WAL/allocation margin, no second video."""
    from .storage_journal import JOURNAL_RESERVE
    return stop_reserve(keys,incoming_payload)+JOURNAL_RESERVE


def durable_capacity_model(video_bytes,packets,keys,**kwargs):
    from .storage_journal import JOURNAL_RESERVE
    d=capacity_model(video_bytes,packets,keys,**kwargs)
    d['journal_wal_reserve_bytes']=JOURNAL_RESERVE
    d['required_initial_bytes']+=JOURNAL_RESERVE
    d['close_reserve']+=JOURNAL_RESERVE
    d['final_consumption_bytes']+=JOURNAL_RESERVE-65536  # allocated metadata ceiling; margin is reserve only
    d['admitted_by_model']=d['required_initial_bytes']<=d['initial_free_bytes']
    return d


def recovery_stop_reserve(keys,incoming_payload=0):
    """EXP-5 bound, used by explicit recovery admission; no physical allocation."""
    from .storage_recovery import RECOVERY_RESERVE
    return durable_stop_reserve(keys,incoming_payload)+RECOVERY_RESERVE
