from .backends import InlineBackend, ThreadBackend
from .caps import probe
from .compat import MICROPYTHON, asyncio
from .job import Job

AUTO = "auto"
THREAD = "thread"
INLINE = "inline"

# How often the pump checks for finished jobs on RP2350 (see Executor).
RP2350_PUMP_MS = 5

# The worker's stack on MicroPython (see Executor). Its own default is ~4 KB.
WORKER_STACK_SIZE = 16 * 1024


class QueueFull(Exception):
    """``submit()`` on an executor already holding ``max_jobs`` jobs."""


def _new_stats():
    return {
        "submitted": 0,     # accepted by submit()
        "rejected": 0,      # refused with QueueFull
        "completed": 0,     # returned a result
        "failed": 0,        # raised (other than cancellation)
        "cancelled": 0,     # cancelled, queued or at a yield
        "worst_wait_ms": 0,     # longest submitted-to-started
        "worst_run_ms": 0,      # longest started-to-finished
        "total_run_ms": 0,
    }


class Executor:
    """Offload work from the asyncio loop to the best lane the board has.

    ``backend``:

    - ``"auto"`` (default) — a worker thread whenever ``_thread`` exists, else
      inline. On rp2 that thread is core 1: true parallelism. On esp32 / unix /
      CPython it is GIL-timesliced: no extra throughput, but a long job can no
      longer freeze the loop. Pass ``allow_timesliced=False`` to keep those
      boards inline and use threads only where they buy a real core.
    - ``"thread"`` / ``"inline"`` — force one (raises if threads are absent).

    Usage, from inside the running loop::

        ex = Executor()
        ex.start()
        result = await ex.run(fn, *args)    # or: job = ex.submit(...); await job.wait()
        await ex.stop()

    or ``async with Executor() as ex: ...``.

    ``pump_ms`` is how the thread backend hands results back to the loop:
    ``"auto"`` (default) polls every ``RP2350_PUMP_MS`` on RP2350 and waits on
    a ``ThreadSafeFlag`` everywhere else; ``None`` forces the flag; a number
    forces polling at that interval. See ``ThreadBackend``.

    ``stack_size`` is the worker thread's stack in bytes: ``"auto"`` (default)
    is ``WORKER_STACK_SIZE`` (16 KB) on MicroPython, whose own ~4 KB default
    allows only 7-9 levels of Python recursion on rp2, and the platform
    default on CPython; ``None`` keeps the platform default; a number is used
    as is.

    ``max_jobs`` caps the jobs submitted and not yet finished (queued or
    running), so a flood can't grow the queue until the heap runs out. When
    it's reached, ``submit()`` raises ``QueueFull`` (shed the work) and
    ``await run()`` waits for room. ``None`` (default) means no cap.

    Scheduling: one worker, jobs started in submission order, except that
    ``submit_urgent()`` / ``run_urgent()`` jobs go ahead of every normal job
    not yet started. ``job.cancel()`` drops a queued job. ``stats()`` counts
    jobs and their worst wait and run times.
    """

    def __init__(self, backend=AUTO, caps=None, allow_timesliced=True, slice_ms=10,
                 pump_ms=AUTO, stack_size=AUTO, max_jobs=None):
        self.caps = caps if caps is not None else probe()
        if pump_ms == AUTO:
            pump_ms = RP2350_PUMP_MS if self.caps.flag_spins else None
        if stack_size == AUTO:
            # The runtime, not caps: CPython refuses stacks under 32 KB.
            stack_size = WORKER_STACK_SIZE if MICROPYTHON else None
        self._pump_ms = pump_ms
        self._stack_size = stack_size
        self._backend = self._choose(backend, allow_timesliced, slice_ms)
        self._started = False
        self.max_jobs = max_jobs
        self._active = 0           # submitted, not yet finished
        self._room = None          # asyncio.Event: set when a job finishes
        self._stats = _new_stats()

    def _choose(self, backend, allow_timesliced, slice_ms):
        if backend == AUTO:
            use_thread = self.caps.parallel or (allow_timesliced and self.caps.threads)
            backend = THREAD if use_thread else INLINE
        if backend == THREAD:
            if not self.caps.threads:
                raise RuntimeError("thread backend requested but _thread is unavailable")
            return ThreadBackend(self._pump_ms, self._stack_size)
        if backend == INLINE:
            return InlineBackend(slice_ms)
        raise ValueError("unknown backend {!r}".format(backend))

    @property
    def backend(self):
        return self._backend.name

    @property
    def parallel(self):
        """True when jobs really run alongside the loop on another core."""
        return self.backend == THREAD and self.caps.parallel

    def pending(self):
        """Jobs queued but not yet started."""
        return self._backend.pending()

    def active(self):
        """Jobs submitted and not yet finished: what ``max_jobs`` caps."""
        return self._active

    def full(self):
        return self.max_jobs is not None and self._active >= self.max_jobs

    def start(self):
        if self._started:
            raise RuntimeError("executor already started")
        self._room = asyncio.Event()
        self._backend.start()
        self._started = True

    def _submit(self, fn, args, kwargs, urgent):
        if not self._started:
            raise RuntimeError("executor not started")
        if self.full():
            self._stats["rejected"] += 1
            raise QueueFull("executor already has {} jobs".format(self._active))
        job = Job(fn, args, kwargs)
        job._remove = self._backend.remove
        job._on_done = self._done
        self._active += 1
        self._stats["submitted"] += 1
        self._backend.submit(job, urgent)
        return job

    def submit(self, fn, *args, **kwargs):
        """Queue ``fn(*args, **kwargs)``; returns its ``Job``. Raises
        ``QueueFull`` when ``max_jobs`` jobs are already in."""
        return self._submit(fn, args, kwargs, False)

    def submit_urgent(self, fn, *args, **kwargs):
        """As ``submit()``, but ahead of every normal job not yet started."""
        return self._submit(fn, args, kwargs, True)

    async def _wait_for_room(self):
        while self._started and self.full():
            self._room.clear()
            await self._room.wait()

    async def run(self, fn, *args, **kwargs):
        """Submit and await the result, first waiting for room if
        ``max_jobs`` jobs are already in."""
        await self._wait_for_room()
        return await self._submit(fn, args, kwargs, False).wait()

    async def run_urgent(self, fn, *args, **kwargs):
        await self._wait_for_room()
        return await self._submit(fn, args, kwargs, True).wait()

    def _done(self, job):
        """Every job's ``_finish()`` lands here, on the loop."""
        self._active -= 1
        s = self._stats
        if job.cancelled():
            s["cancelled"] += 1
        elif job._exc is not None:
            s["failed"] += 1
        else:
            s["completed"] += 1
        wait = job.wait_ms
        if wait is not None and wait > s["worst_wait_ms"]:
            s["worst_wait_ms"] = wait
        run = job.run_ms
        if run is not None:
            s["total_run_ms"] += run
            if run > s["worst_run_ms"]:
                s["worst_run_ms"] = run
        if self._room is not None:
            self._room.set()

    def stats(self, reset=False):
        """Counts and worst times since start (or the last reset), as a dict."""
        s = self._stats
        if reset:
            self._stats = _new_stats()
        return dict(s)

    async def stop(self):
        """Finish queued jobs, then release the lane."""
        if self._started:
            await self._backend.stop()
            self._started = False

    async def __aenter__(self):
        self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.stop()
