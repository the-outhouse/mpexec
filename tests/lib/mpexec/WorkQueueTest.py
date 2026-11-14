import _thread
import threading
import time
import unittest

from mpexec.workqueue import WorkQueue


class WorkQueueTest(unittest.TestCase):

    def test_fifo(self):
        q = WorkQueue()
        for i in range(5):
            q.put(i)
        self.assertEqual(5, len(q))
        self.assertEqual([0, 1, 2, 3, 4], [q.get() for _ in range(5)])
        self.assertEqual(0, len(q))

    def test_get_blocks_until_put(self):
        q = WorkQueue()
        got = []
        done = threading.Event()

        def consumer():
            got.append(q.get())
            done.set()

        _thread.start_new_thread(consumer, ())
        time.sleep(0.05)
        self.assertEqual([], got)   # parked on the lock, not returned early
        q.put("job")
        self.assertTrue(done.wait(1))
        self.assertEqual(["job"], got)

    def test_many_items_across_threads_none_lost(self):
        q = WorkQueue()
        got = []
        done = threading.Event()
        n = 2000

        def consumer():
            for _ in range(n):
                got.append(q.get())
            done.set()

        _thread.start_new_thread(consumer, ())
        for i in range(n):
            q.put(i)
            if i % 97 == 0:
                time.sleep(0)   # let the consumer drain and park repeatedly
        self.assertTrue(done.wait(5))
        self.assertEqual(list(range(n)), got)


if __name__ == "__main__":
    unittest.main()
