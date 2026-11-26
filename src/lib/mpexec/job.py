from .compat import asyncio, ticks_diff, ticks_ms

PENDING = 0
RUNNING = 1
DONE = 2

_GENERATOR = type((lambda: (yield))())


def _check_not_coroutine(value):
    # On CPython a coroutine is its own type and would silently never run.
    # On MicroPython coroutines *are* generators, so this can't catch them
    # there — jobs must be plain or generator functions (see Job).
    if not isinstance(value, _GENERATOR) and hasattr(value, "send") and hasattr(value, "throw"):
        value.close()      # never run: close it, or CPython warns it was never awaited
        raise TypeError("jobs must be plain or generator functions, not coroutines")


def _stop_value(stop):
    return stop.args[0] if stop.args else None


class Job:
    """One unit of work and its eventual result.

    ``fn`` is either a plain function (runs to completion) or a *generator*
    function that ``yield``\\ s at convenient points. The yields are how one job
    runs well on every board: on another core they are ignored and the
    generator is simply drained; on a single core the inline backend hands the
    asyncio loop back at them (every ``slice_ms``). They are also where a
    running job can be cancelled. The generator's ``return`` value is the
    job's result.

    Created on the asyncio side; the worker writes ``_result``/``_exc`` and
    the start/end ticks before handing the job back, and the loop side only
    reads them after ``_finish()``. The one exception is ``_stop``, a flag the
    loop sets and a running generator job reads at each ``yield``.

    Timing, in ms, for tuning and for spotting slow or starved jobs:
    ``wait_ms`` (submitted to started) and ``run_ms`` (started to finished),
    each ``None`` until known (a job cancelled while queued never runs).
    """

    def __init__(self, fn, args, kwargs):
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.state = PENDING
        self._result = None
        self._exc = None
        self._event = asyncio.Event()
        self._stop = False
        self._remove = None        # set by the executor: unqueue this job, -> bool
        self._on_done = None       # set by the executor: called once, loop side
        self.submitted_ms = ticks_ms()
        self.started_ms = None
        self.ended_ms = None

    def _start(self):
        self.started_ms = ticks_ms()
        self.state = RUNNING

    def _stopped(self, gen):
        """The job was cancelled while running: close its generator and fail
        it with CancelledError."""
        gen.close()
        self._exc = asyncio.CancelledError()

    def run(self):
        """Run to completion, synchronously. Worker-thread side."""
        self._start()
        try:
            value = self.fn(*self.args, **self.kwargs)
            _check_not_coroutine(value)
            if isinstance(value, _GENERATOR):
                try:
                    while True:
                        next(value)
                        if self._stop:
                            self._stopped(value)
                            return
                except StopIteration as stop:
                    value = _stop_value(stop)
            self._result = value
        except BaseException as e:
            # BaseException, not Exception: a SystemExit (or GeneratorExit)
            # escaping here would end the worker thread, leaving this job's
            # awaiter, every job queued behind it and stop() waiting for ever.
            self._exc = e
        finally:
            self.ended_ms = ticks_ms()

    async def run_cooperative(self, slice_ms):
        """Run on the asyncio loop, yielding to it at the job's own ``yield``
        points once ``slice_ms`` has elapsed. A plain function can't yield, so
        it blocks the loop for its whole duration."""
        self._start()
        try:
            value = self.fn(*self.args, **self.kwargs)
            _check_not_coroutine(value)
            if isinstance(value, _GENERATOR):
                start = ticks_ms()
                try:
                    while True:
                        next(value)
                        if self._stop:
                            self._stopped(value)
                            return
                        if ticks_diff(ticks_ms(), start) >= slice_ms:
                            await asyncio.sleep(0)
                            start = ticks_ms()
                except StopIteration as stop:
                    value = _stop_value(stop)
            self._result = value
        except Exception as e:
            self._exc = e
        finally:
            self.ended_ms = ticks_ms()

    def _finish(self):
        self.state = DONE
        self._event.set()
        if self._on_done is not None:
            self._on_done(self)

    def cancel(self):
        """Cancel the job. Loop side.

        A job still queued is taken off the queue and never runs: this returns
        True and the awaiter gets ``asyncio.CancelledError``. A job already
        running can't be preempted, so this returns False, but a running
        *generator* job is asked to stop and does so at its next ``yield``,
        failing with ``CancelledError`` too (if it returns first, its result
        stands). A finished job is left alone (False).
        """
        if self.state == DONE:
            return False
        if self._remove is not None and self._remove(self):
            self._exc = asyncio.CancelledError()
            self._finish()
            return True
        self._stop = True
        return False

    def cancelled(self):
        return self.state == DONE and isinstance(self._exc, asyncio.CancelledError)

    @property
    def wait_ms(self):
        if self.started_ms is None:
            return None
        return ticks_diff(self.started_ms, self.submitted_ms)

    @property
    def run_ms(self):
        if self.ended_ms is None:
            return None
        return ticks_diff(self.ended_ms, self.started_ms)

    def done(self):
        return self.state == DONE

    def result(self):
        if self.state != DONE:
            raise RuntimeError("job not done")
        if self._exc is not None:
            raise self._exc
        return self._result

    async def wait(self):
        """Await completion; returns the result or raises the job's exception."""
        await self._event.wait()
        return self.result()
