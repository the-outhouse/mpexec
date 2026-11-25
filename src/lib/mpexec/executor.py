from .backends import InlineBackend, ThreadBackend
from .caps import probe
from .compat import MICROPYTHON
from .job import Job

AUTO = "auto"
THREAD = "thread"
INLINE = "inline"

# How often the pump checks for finished jobs on RP2350 (see Executor).
RP2350_PUMP_MS = 5

# The worker's stack on MicroPython (see Executor). Its own default is ~4 KB.
WORKER_STACK_SIZE = 16 * 1024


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
    """

    def __init__(self, backend=AUTO, caps=None, allow_timesliced=True, slice_ms=10,
                 pump_ms=AUTO, stack_size=AUTO):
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

    def start(self):
        if self._started:
            raise RuntimeError("executor already started")
        self._backend.start()
        self._started = True

    def submit(self, fn, *args, **kwargs):
        if not self._started:
            raise RuntimeError("executor not started")
        job = Job(fn, args, kwargs)
        self._backend.submit(job)
        return job

    async def run(self, fn, *args, **kwargs):
        return await self.submit(fn, *args, **kwargs).wait()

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
