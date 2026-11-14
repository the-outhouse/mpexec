from .compat import ThreadSafeFlag, _thread, asyncio
from .job import RUNNING
from .workqueue import WorkQueue

_STOP = object()


class ThreadBackend:
    """Jobs run on one worker thread — core 1 on rp2.

    The asyncio side and the worker meet at exactly two points: the
    ``WorkQueue`` going out, and a done-list + one ``ThreadSafeFlag`` coming
    back. A pump task on the loop drains the done-list and resolves each job's
    ``asyncio.Event`` there, so nothing loop-owned is touched from the worker.

    rp2 allows a single extra thread: only one ThreadBackend can be running
    per board, and nothing else may have claimed core 1.
    """

    name = "thread"

    def __init__(self):
        if _thread is None:
            raise RuntimeError("_thread is not available on this firmware")
        self._queue = WorkQueue()
        self._done = []
        self._done_lock = _thread.allocate_lock()
        self._flag = None
        self._pump = None
        self._stopped = False

    def start(self):
        self._flag = ThreadSafeFlag()
        self._pump = asyncio.create_task(self._pump_loop())
        _thread.start_new_thread(self._worker, ())

    def submit(self, job):
        self._queue.put(job)

    def pending(self):
        return len(self._queue)

    def _worker(self):
        while True:
            job = self._queue.get()
            if job is _STOP:
                break
            job.state = RUNNING
            job.run()
            with self._done_lock:
                self._done.append(job)
            self._flag.set()
        self._stopped = True
        self._flag.set()

    async def _pump_loop(self):
        while True:
            await self._flag.wait()
            with self._done_lock:
                done, self._done = self._done, []
            for job in done:
                job._finish()
            if self._stopped:
                return

    async def stop(self):
        """Run everything already queued, then end the worker (freeing core 1)."""
        self._queue.put(_STOP)
        await self._pump


class InlineBackend:
    """Jobs run one at a time on the asyncio loop itself — the fallback when
    there's no ``_thread``. Generator jobs hand the loop back every
    ``slice_ms``; plain functions block it until they return."""

    name = "inline"

    def __init__(self, slice_ms=10):
        self._slice_ms = slice_ms
        self._pending = []
        self._wake = None
        self._task = None
        self._stopping = False

    def start(self):
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    def submit(self, job):
        self._pending.append(job)
        self._wake.set()

    def pending(self):
        return len(self._pending)

    async def _run(self):
        while True:
            while not self._pending:
                if self._stopping:
                    return
                self._wake.clear()
                await self._wake.wait()
            job = self._pending.pop(0)
            job.state = RUNNING
            await job.run_cooperative(self._slice_ms)
            job._finish()
            await asyncio.sleep(0)

    async def stop(self):
        self._stopping = True
        self._wake.set()
        await self._task
