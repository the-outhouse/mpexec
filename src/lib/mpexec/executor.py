from .backends import InlineBackend, ThreadBackend
from .caps import probe
from .job import Job

AUTO = "auto"
THREAD = "thread"
INLINE = "inline"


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
    """

    def __init__(self, backend=AUTO, caps=None, allow_timesliced=True, slice_ms=10):
        self.caps = caps if caps is not None else probe()
        self._backend = self._choose(backend, allow_timesliced, slice_ms)
        self._started = False

    def _choose(self, backend, allow_timesliced, slice_ms):
        if backend == AUTO:
            use_thread = self.caps.parallel or (allow_timesliced and self.caps.threads)
            backend = THREAD if use_thread else INLINE
        if backend == THREAD:
            if not self.caps.threads:
                raise RuntimeError("thread backend requested but _thread is unavailable")
            return ThreadBackend()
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
