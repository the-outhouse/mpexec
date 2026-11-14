from .compat import _thread


class WorkQueue:
    """FIFO handoff from the asyncio core to the worker thread.

    ``get()`` *blocks* the worker on a lock while the queue is empty — no
    polling, no ``sleep_ms`` — so an idle core 1 really is idle. ``put()`` never
    blocks the asyncio side beyond a short mutex hold.

    Two locks: ``_mutex`` guards the list; ``_avail`` is held locked while the
    worker is (about to be) parked and is released by ``put()`` to wake it.
    ``_waiting`` makes sure ``put()`` only releases ``_avail`` when it is
    actually locked — releasing an unlocked lock raises on MicroPython.

    Single consumer only: there is exactly one worker per backend.
    """

    def __init__(self):
        self._items = []
        self._mutex = _thread.allocate_lock()
        self._avail = _thread.allocate_lock()
        self._avail.acquire()
        self._waiting = False

    def put(self, item):
        with self._mutex:
            self._items.append(item)
            if self._waiting:
                self._waiting = False
                self._avail.release()

    def get(self):
        while True:
            with self._mutex:
                if self._items:
                    return self._items.pop(0)
                self._waiting = True
            # A put() between the mutex release and here leaves _avail
            # unlocked, so this acquire returns at once — no lost wakeup.
            self._avail.acquire()

    def __len__(self):
        with self._mutex:
            return len(self._items)
