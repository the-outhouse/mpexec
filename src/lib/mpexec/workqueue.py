from .compat import _thread


class WorkQueue:
    """Hand-off from the asyncio core to the worker thread: two FIFOs, urgent
    and normal, with the urgent one drained first.

    ``get()`` *blocks* the worker on a lock while the queue is empty — no
    polling, no ``sleep_ms`` — so an idle core 1 really is idle. ``put()`` and
    ``remove()`` never block the asyncio side beyond a short mutex hold.

    Two locks: ``_mutex`` guards the lists; ``_avail`` is held locked while the
    worker is (about to be) parked and is released by ``put()`` to wake it.
    ``_waiting`` makes sure ``put()`` only releases ``_avail`` when it is
    actually locked — releasing an unlocked lock raises on MicroPython.

    ``remove()`` takes an item back under the same mutex that ``get()`` pops
    under, so exactly one of them gets it: that is what makes cancelling a
    queued job safe with no GIL.

    Single consumer only: there is exactly one worker per backend.
    """

    def __init__(self):
        self._urgent = []
        self._items = []
        self._mutex = _thread.allocate_lock()
        self._avail = _thread.allocate_lock()
        self._avail.acquire()
        self._waiting = False

    def put(self, item, urgent=False):
        with self._mutex:
            (self._urgent if urgent else self._items).append(item)
            if self._waiting:
                self._waiting = False
                self._avail.release()

    def get(self):
        while True:
            with self._mutex:
                if self._urgent:
                    return self._urgent.pop(0)
                if self._items:
                    return self._items.pop(0)
                self._waiting = True
            # A put() between the mutex release and here leaves _avail
            # unlocked, so this acquire returns at once — no lost wakeup.
            self._avail.acquire()

    def remove(self, item):
        """Take ``item`` back if the worker hasn't got it yet; True if taken."""
        with self._mutex:
            for items in (self._urgent, self._items):
                for i in range(len(items)):
                    if items[i] is item:
                        items.pop(i)
                        return True
        return False

    def __len__(self):
        with self._mutex:
            return len(self._urgent) + len(self._items)
