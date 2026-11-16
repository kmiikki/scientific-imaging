import os,time,threading,unittest,sys
from unittest.mock import patch,Mock
import multiprocessing as mp
from vrecorder.preview import LatestFrame,RawReader,gui_worker
class ReaderTests(unittest.TestCase):
    def test_partial_reads_are_assembled_in_order(self):
        read,write=os.pipe();slot=LatestFrame(6);stop=threading.Event()
        reader=RawReader(read,slot,stop,fault_after=.001);frames=[]
        with patch.object(slot,'publish',side_effect=lambda v:frames.append(v)):
            thread=threading.Thread(target=reader.run);thread.start()
            for piece in (b'a',b'bc',b'defg',b'h',b'ijkl'):
                os.write(write,piece);time.sleep(.005)
            os.close(write);thread.join(2)
        self.assertEqual(frames,[b'abcdef',b'ghijkl'])
        self.assertEqual(reader.partial_at_eof,0);self.assertIsNone(reader.error)
        self.assertFalse(reader.fault_injected)

    def test_broken_pipe_and_truncated_frame_are_reported(self):
        read,write=os.pipe();slot=LatestFrame(6);reader=RawReader(read,slot,threading.Event())
        os.write(write,b'ab');os.close(write);reader.run()
        self.assertEqual(reader.partial_at_eof,2);self.assertIn('truncated',reader.error)
        read,write=os.pipe();os.close(read)
        with self.assertRaises(BrokenPipeError):os.write(write,b'x')
        os.close(write)

    def test_slot_is_one_frame_with_slow_or_absent_consumer(self):
        slot=LatestFrame(3)
        for n in range(10000):slot.publish(bytes([n%256])*3)
        generation,frame=slot.newest(0)
        self.assertEqual(generation,10000);self.assertEqual(len(slot.data),3)
        self.assertEqual(frame,bytes([9999%256])*3);self.assertEqual(slot.overwritten,9999)

    def test_gui_holding_lock_cannot_block_reader_publication(self):
        slot=LatestFrame(3);slot.lock.acquire()
        try:self.assertFalse(slot.publish(b'abc'))
        finally:slot.lock.release()
        self.assertEqual(slot.publish_dropped,1)

    def test_reader_exception_closes_transport_without_recorder_signal(self):
        read,write=os.pipe();reader=RawReader(read,LatestFrame(3),threading.Event())
        with patch('vrecorder.preview.os.read',side_effect=OSError('read failed')):
            os.write(write,b'abc');reader.run()
        self.assertEqual(reader.error,'read failed');self.assertTrue(reader.done.is_set())
        with self.assertRaises(BrokenPipeError):os.write(write,b'x')
        os.close(write)

    def test_gui_close_exits_only_consumer(self):
        ctx=mp.get_context('spawn');slot=LatestFrame(3,ctx);slot.publish(b'abc')
        stop=ctx.Event();status=ctx.Value('Q',0)
        child=ctx.Process(target=gui_worker,args=(slot,1,1,stop,'closed',False,.3,.02,status))
        child.start();child.join(4)
        self.assertFalse(child.is_alive());self.assertEqual(child.exitcode,0)
        self.assertTrue(slot.closed.value);self.assertFalse(stop.is_set())
        self.assertTrue(slot.publish(b'def'))

    def test_gui_does_not_check_visibility_before_first_frame(self):
        ctx=mp.get_context('spawn');slot=LatestFrame(3,ctx)
        stop=ctx.Event();status=ctx.Value('Q',0);cv=Mock()
        cv.WINDOW_NORMAL=0;cv.WND_PROP_AUTOSIZE=1
        cv.getWindowProperty.return_value=0
        ticks=[0]
        def events(_):
            ticks[0]+=1
            if ticks[0]==2:slot.publish(b'abc')
            if ticks[0]==5:stop.set()
            return -1
        cv.waitKey.side_effect=events
        with patch.dict(sys.modules,cv2=cv):
            gui_worker(slot,1,1,stop,'normal',True,.3,2,status)
        self.assertEqual(status.value,1);self.assertEqual(slot.displayed.value,1)
        self.assertFalse(slot.closed.value)

