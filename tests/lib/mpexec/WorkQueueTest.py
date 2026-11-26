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

    def test_urgent_items_first_each_in_order(self):
        q = WorkQueue()
        q.put("a")
        q.put("u1", urgent=True)
        q.put("b")
        q.put("u2", urgent=True)
        self.assertEqual(["u1", "u2", "a", "b"], [q.get() for _ in range(4)])

    def test_remove_takes_back_only_what_is_queued(self):
        q = WorkQueue()
        a, b, u = object(), object(), object()
        q.put(a)
        q.put(b)
        q.put(u, urgent=True)
        self.assertTrue(q.remove(b))
        self.assertTrue(q.remove(u))
        self.assertFalse(q.remove(b))       # already gone
        self.assertEqual(1, len(q))
        self.assertIs(a, q.get())
        self.assertFalse(q.remove(a))       # the consumer has it

    def test_remove_races_get_exactly_one_wins(self):
        q = WorkQueue()
        n = 2000
        got = []
        done = threading.Event()

        def consumer():
            while True:
                item = q.get()
                if item is None:
                    break
                got.append(item)
            done.set()

        _thread.start_new_thread(consumer, ())
        items = [object() for _ in range(n)]
        removed = []
        for item in items:
            q.put(item)
            if q.remove(item):
                removed.append(item)
        q.put(None)
        self.assertTrue(done.wait(5))
        self.assertEqual(n, len(got) + len(removed))
        self.assertEqual(set(), set(map(id, got)) & set(map(id, removed)))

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
