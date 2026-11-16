import pytest
from vrecorder.storage_budget import *


@pytest.mark.parametrize('fps',[30,60,120,200])
def test_100gb_final_video_150gb_initial_free_by_explicit_nq(fps):
    n=fps*86400;q=(n+11)//12
    d=capacity_model(100_000_000_000,n,q)
    assert d['admitted_by_model'] and d['close_reserve']<50_000_000_000
    assert d['witness_bytes']==160+MAX_EXTRADATA+56*n
    assert d['simulation_only']


def test_large_nq_tiny_packets_and_index_extreme_are_not_universal_guarantees():
    a=payload_capacity_model(100_000_000_000,10_000_000,10_000_000)
    b=payload_capacity_model(100_000_000_000,1_000_000_000,1_000_000_000)
    assert a['admitted_by_model'] and not b['admitted_by_model']
    assert b['witness_bytes']>50_000_000_000 and b['index_inside_video_bound']>50_000_000_000
    assert stop_reserve(2**29)==64*2**29+18+69337088
    with pytest.raises(ValueError):index_bound(2**32+1)
    with pytest.raises(ValueError):capacity_model(2**63,1,1)
    with pytest.raises(ValueError):capacity_model(100,1,2)


def test_space_monitor_on_selected_volume_rejects_before_write(tmp_path):
    free=[100_000_000_000]
    monitor=SpaceMonitor(tmp_path,lambda:free[0])
    try:
        monitor.check(stop_reserve(1,100))
        free[0]=0
        with pytest.raises(OSError,match='INSUFFICIENT_SPACE'):monitor.check(stop_reserve(1,100))
        assert monitor.checks==2 and monitor.minimum_free==0
        assert list(tmp_path.iterdir())==[]
    finally:monitor.close()


def test_final_usage_fitting_does_not_override_writer_stop_reserve():
    d=capacity_model(100_000_000_000,800_000_000,800_000_000)
    assert d['final_consumption_bytes']<150_000_000_000
    assert not d['admitted_by_model']  # pending-index guard can still stop early
    p=payload_capacity_model(100_000_000_000,10_000_000,10_000_000)
    assert p['required_initial_bytes']==p['final_consumption_bytes']+FIXED_RESERVE
