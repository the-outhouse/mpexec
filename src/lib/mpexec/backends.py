from .compat import ThreadSafeFlag, _thread, asyncio, sleep_ms
from .workqueue import WorkQueue

_STOP = object()


class ThreadBackend:
    """Jobs run on one worker thread — core 1 on rp2.

    The asyncio side and the worker meet at exactly two points: the
    ``WorkQueue`` going out, and a done-list + one ``ThreadSafeFlag`` coming
    back. A pump task on the loop drains the done-list and resolves each job's
    ``asyncio.Event`` there, so nothing loop-owned is touched from the worker.

    ``pump_ms`` swaps the flag for a timer: while jobs are outstanding the
    pump checks the done-list every ``pump_ms``, and while none are it sleeps
    on a loop-side ``asyncio.Event`` that ``submit()`` sets. Nothing of
    mpexec's is then in asyncio's poll set. That's for RP2350, where a
    ``ThreadSafeFlag`` there costs core 0 ~50,000 Python ioctl calls a second
    once a socket is open (``Capabilities.flag_spins``). A result then
    arrives up to ``pump_ms`` late.

    ``stack_size``, when not ``None``, is the worker's stack in bytes, set
    through ``_thread.stack_size()`` just for this thread. MicroPython's
    default on rp2 and esp32 is ~4 KB, which allows only 7-9 levels of Python
    recursion on rp2. On rp2 the stack comes out of the GC heap while the
    worker runs.

    rp2 allows a single extra thread: only one ThreadBackend can be running
    per board, and nothing else may have claimed core 1.
    """

    name = "thread"

    def __init__(self, pump_ms=None, stack_size=None):
        if _thread is None:
            raise RuntimeError("_thread is not available on this firmware")
        self.pump_ms = pump_ms
        self.stack_size = stack_size
        self._queue = WorkQueue()
        self._done = []
        self._done_lock = _thread.allocate_lock()
        self._flag = None
        self._wake = None
        self._outstanding = 0     # loop side only: submitted, not yet finished
        self._stopping = False
        self._pump = None
        self._stopped = False

    def start(self):
        if self.pump_ms is None:
            self._flag = ThreadSafeFlag()
            self._pump = asyncio.create_task(self._pump_loop())
        else:
            self._wake = asyncio.Event()
            self._pump = asyncio.create_task(self._pump_timer())
        if self.stack_size is None:
            _thread.start_new_thread(self._worker, ())
            return
        previous = _thread.stack_size(self.stack_size)
        try:
            _thread.start_new_thread(self._worker, ())
        finally:
            _thread.stack_size(previous)    # don't change other threads' stacks

    def submit(self, job, urgent=False):
        self._queue.put(job, urgent)
        if self._wake is not None:
            self._outstanding += 1
            self._wake.set()

    def remove(self, job):
        """Take a queued job back before the worker gets it; True if taken."""
        if not self._queue.remove(job):
            return False
        if self._wake is not None:
            self._outstanding -= 1    # it will never reach the done-list
        return True

    def pending(self):
        return len(self._queue)

    def _worker(self):
        while True:
            job = self._queue.get()
            if job is _STOP:
                break
            job.run()
            with self._done_lock:
                self._done.append(job)
            if self._flag is not None:
                self._flag.set()
        self._stopped = True
        if self._flag is not None:
            self._flag.set()

    def _drain(self):
        with self._done_lock:
            done, self._done = self._done, []
        for job in done:
            job._finish()
        return len(done)

    async def _pump_loop(self):
        while True:
            await self._flag.wait()
            # Read _stopped before draining: the worker sets it after the
            # last job's append, so a True read means every job is in the list.
            stopped = self._stopped
            self._drain()
            if stopped:
                return

    async def _pump_timer(self):
        while True:
            if not self._outstanding and not self._stopping:
                self._wake.clear()
                await self._wake.wait()
                continue
            await sleep_ms(self.pump_ms)
            stopped = self._stopped      # before the drain, as in _pump_loop
            self._outstanding -= self._drain()
            if stopped:
                return

    async def stop(self):
        """Run everything already queued, then end the worker (freeing core 1)."""
        self._queue.put(_STOP)
        if self._wake is not None:
            self._stopping = True
            self._wake.set()
        await self._pump


class InlineBackend:
    """Jobs run one at a time on the asyncio loop itself — the fallback when
    there's no ``_thread``. Generator jobs hand the loop back every
    ``slice_ms``; plain functions block it until they return."""

    name = "inline"

    def __init__(self, slice_ms=10):
        self._slice_ms = slice_ms
        self._urgent = []
        self._pending = []
        self._wake = None
        self._task = None
        self._stopping = False

    def start(self):
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    def submit(self, job, urgent=False):
        (self._urgent if urgent else self._pending).append(job)
        self._wake.set()

    def remove(self, job):
        for jobs in (self._urgent, self._pending):
            for i in range(len(jobs)):
                if jobs[i] is job:
                    jobs.pop(i)
                    return True
        return False

    def pending(self):
        return len(self._urgent) + len(self._pending)

    async def _run(self):
        while True:
            while not (self._urgent or self._pending):
                if self._stopping:
                    return
                self._wake.clear()
                await self._wake.wait()
            job = (self._urgent or self._pending).pop(0)
            await job.run_cooperative(self._slice_ms)
            job._finish()
            await asyncio.sleep(0)

    async def stop(self):
        self._stopping = True
        self._wake.set()
        await self._task
