import unittest
from capture_common.clock import SessionClock, CycleTiming, initial_sync, get_sec_fractions
from unittest.mock import patch


class ClockTests(unittest.TestCase):
    def test_fraction_reader_keeps_original_rounding(self):
        with patch('capture_common.clock.datetime') as dt:
            dt.now.return_value.timestamp.return_value=100.000016
            self.assertEqual(get_sec_fractions(4),0.0)
            self.assertEqual(get_sec_fractions(),0.00002)

    def test_real_start_is_not_replaced_by_target(self):
        state={'mono':100.0,'wall':1778506476.000016}
        clock=SessionClock(counter=lambda:state['mono'],wall=lambda:state['wall'])
        state['mono']=102.125
        timing=CycleTiming(clock)
        self.assertEqual(timing.start.timestamp,state['wall'])
        self.assertIn('.000016',timing.start.ts_iso)
        self.assertEqual(timing.start.elapsed_s,2.125)
        state['mono']=102.625
        self.assertEqual(timing.image_saved(),.5)
        state['wall']-=3600 # clock correction cannot affect scheduling or latency
        state['mono']=103.0
        self.assertEqual(timing.cycle_end(),3)
        self.assertEqual(timing.latency_s,.5)

    def test_original_sync_contract(self):
        values=iter([.1,.01,0]);calls=[]
        def fractions(digits):
            calls.append(digits)
            return next(values)
        initial_sync(fractions)
        self.assertEqual(calls,[4,4,4])


if __name__=='__main__':unittest.main()
