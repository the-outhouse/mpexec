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
        raise TypeError("jobs must be plain or generator functions, not coroutines")


def _stop_value(stop):
    return stop.args[0] if stop.args else None


class Job:
    """One unit of work and its eventual result.

    ``fn`` is either a plain function (runs to completion) or a *generator*
    function that ``yield``\\ s at convenient points. The yields are how one job
    runs well on every board: on another core they are ignored and the
    generator is simply drained; on a single core the inline backend hands the
    asyncio loop back at them (every ``slice_ms``). The generator's ``return``
    value is the job's result.

    Created on the asyncio side; the worker writes ``_result``/``_exc`` before
    handing the job back, and the loop side only reads them after ``_finish()``.
    """

    def __init__(self, fn, args, kwargs):
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.state = PENDING
        self._result = None
        self._exc = None
        self._event = asyncio.Event()

    def run(self):
        """Run to completion, synchronously. Worker-thread side."""
        try:
            value = self.fn(*self.args, **self.kwargs)
            _check_not_coroutine(value)
            if isinstance(value, _GENERATOR):
                try:
                    while True:
                        next(value)
                except StopIteration as stop:
                    value = _stop_value(stop)
            self._result = value
        except BaseException as e:
            # BaseException, not Exception: a SystemExit (or GeneratorExit)
            # escaping here would end the worker thread, leaving this job's
            # awaiter, every job queued behind it and stop() waiting for ever.
            self._exc = e

    async def run_cooperative(self, slice_ms):
        """Run on the asyncio loop, yielding to it at the job's own ``yield``
        points once ``slice_ms`` has elapsed. A plain function can't yield, so
        it blocks the loop for its whole duration."""
        try:
            value = self.fn(*self.args, **self.kwargs)
            _check_not_coroutine(value)
            if isinstance(value, _GENERATOR):
                start = ticks_ms()
                try:
                    while True:
                        next(value)
                        if ticks_diff(ticks_ms(), start) >= slice_ms:
                            await asyncio.sleep(0)
                            start = ticks_ms()
                except StopIteration as stop:
                    value = _stop_value(stop)
            self._result = value
        except Exception as e:
            self._exc = e

    def _finish(self):
        self.state = DONE
        self._event.set()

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
