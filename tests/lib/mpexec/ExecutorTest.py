import asyncio
import time
import unittest

from mpexec import INLINE, THREAD, Capabilities, Executor
from mpexec.executor import RP2350_PUMP_MS


def add(a, b=0):
    return a + b


def boom():
    raise ValueError("bad job")


def stepper(n, log=None):
    """Generator job: yields between steps, returns the step count."""
    for i in range(n):
        if log is not None:
            log.append(i)
        yield
    return n


def spin(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        pass
    return "spun"


async def not_a_job():
    return 1


class _BackendContract:
    """Behaviour every backend must share. Subclasses set BACKEND."""

    BACKEND = None
    EXTRA = {}   # more Executor arguments

    async def test_run_returns_result(self):
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            self.assertEqual(self.BACKEND, ex.backend)
            self.assertEqual(5, await ex.run(add, 2, b=3))

    async def test_exception_reraised_to_awaiter(self):
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            with self.assertRaises(ValueError):
                await ex.run(boom)
            # ...and the lane survives it
            self.assertEqual(1, await ex.run(add, 1))

    async def test_generator_job_returns_its_value(self):
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            self.assertEqual(4, await ex.run(stepper, 4))

    async def test_coroutine_job_rejected(self):
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            with self.assertRaises(TypeError):
                await ex.run(not_a_job)

    async def test_jobs_complete_in_submit_order(self):
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            jobs = [ex.submit(add, i) for i in range(10)]
            self.assertEqual(list(range(10)), [await j.wait() for j in jobs])

    async def test_stop_drains_queued_jobs(self):
        ex = Executor(backend=self.BACKEND, **self.EXTRA)
        ex.start()
        jobs = [ex.submit(add, i) for i in range(5)]
        await ex.stop()
        self.assertTrue(all(j.done() for j in jobs))
        self.assertEqual([0, 1, 2, 3, 4], [j.result() for j in jobs])

    async def test_submit_before_start_raises(self):
        with self.assertRaises(RuntimeError):
            Executor(backend=self.BACKEND, **self.EXTRA).submit(add, 1)


class ThreadBackendTest(_BackendContract, unittest.IsolatedAsyncioTestCase):

    BACKEND = THREAD
    EXTRA = {"pump_ms": None}   # results via the ThreadSafeFlag

    async def test_loop_stays_responsive_during_blocking_job(self):
        ticks = []

        async def heartbeat():
            while True:
                ticks.append(time.monotonic())
                await asyncio.sleep(0.01)

        beat = asyncio.create_task(heartbeat())
        async with Executor(backend=THREAD, **self.EXTRA) as ex:
            started = time.monotonic()
            # 0.8 s: under IsolatedAsyncioTestCase's asyncio debug mode, the
            # loop thread gets CPython's GIL back only every 100-200 ms.
            self.assertEqual("spun", await ex.run(spin, 0.8))
            ended = time.monotonic()
        beat.cancel()
        # The same spin run on the loop would allow no ticks at all inside it.
        during = [t for t in ticks if started < t < ended]
        self.assertGreaterEqual(len(during), 3)

    async def test_can_restart_after_stop(self):
        async with Executor(backend=THREAD, **self.EXTRA) as ex:
            self.assertEqual(1, await ex.run(add, 1))
        async with Executor(backend=THREAD, **self.EXTRA) as ex:
            self.assertEqual(2, await ex.run(add, 2))


class TimerPumpTest(ThreadBackendTest):
    """The thread backend with the RP2350 pump: the done-list polled on a timer."""

    EXTRA = {"pump_ms": 2}

    async def test_uses_timer_not_flag(self):
        async with Executor(backend=THREAD, **self.EXTRA) as ex:
            self.assertEqual(3, await ex.run(add, 3))
            self.assertIsNone(ex._backend._flag)

    async def test_idle_pump_sleeps_until_submit(self):
        async with Executor(backend=THREAD, **self.EXTRA) as ex:
            self.assertEqual(1, await ex.run(add, 1))
            await asyncio.sleep(0.02)
            self.assertEqual(0, ex._backend._outstanding)
            self.assertFalse(ex._backend._wake.is_set())   # parked, not polling
            self.assertEqual(2, await ex.run(add, 2))

    async def test_stop_while_idle(self):
        ex = Executor(backend=THREAD, **self.EXTRA)
        ex.start()
        await asyncio.sleep(0.01)
        await asyncio.wait_for(ex.stop(), 1)


class InlineBackendTest(_BackendContract, unittest.IsolatedAsyncioTestCase):

    BACKEND = INLINE

    async def test_generator_job_interleaves_with_loop(self):
        order = []

        async def other():
            for _ in range(3):
                order.append("other")
                await asyncio.sleep(0)

        steps = []
        async with Executor(backend=INLINE, slice_ms=0) as ex:
            other_task = asyncio.create_task(other())
            await ex.run(stepper, 50, steps)
            await other_task
        self.assertEqual(50, len(steps))
        self.assertEqual(3, order.count("other"))


class ChooseBackendTest(unittest.TestCase):

    def test_auto_picks_thread_on_parallel_board(self):
        caps = Capabilities("rp2", threads=True, gil=False, cores=2)
        ex = Executor(caps=caps)
        self.assertEqual(THREAD, ex.backend)
        self.assertTrue(ex.parallel)

    def test_auto_picks_thread_on_timesliced_board_by_default(self):
        caps = Capabilities("esp32", threads=True, gil=True, cores=2)
        ex = Executor(caps=caps)
        self.assertEqual(THREAD, ex.backend)
        self.assertFalse(ex.parallel)

    def test_auto_stays_inline_when_timeslicing_disallowed(self):
        caps = Capabilities("esp32", threads=True, gil=True, cores=2)
        self.assertEqual(INLINE, Executor(caps=caps, allow_timesliced=False).backend)

    def test_auto_picks_inline_without_threads(self):
        caps = Capabilities("esp8266", threads=False, gil=True, cores=1)
        self.assertEqual(INLINE, Executor(caps=caps).backend)

    def test_forced_thread_without_threads_raises(self):
        caps = Capabilities("esp8266", threads=False, gil=True, cores=1)
        with self.assertRaises(RuntimeError):
            Executor(backend=THREAD, caps=caps)

    def test_auto_pump_polls_on_rp2350(self):
        caps = Capabilities("rp2", threads=True, gil=False, cores=2,
                            machine="Raspberry Pi Pico 2 W with RP2350")
        self.assertEqual(RP2350_PUMP_MS, Executor(caps=caps)._backend.pump_ms)

    def test_auto_pump_uses_flag_on_rp2040(self):
        caps = Capabilities("rp2", threads=True, gil=False, cores=2,
                            machine="W5500-EVB-Pico with RP2040")
        self.assertIsNone(Executor(caps=caps)._backend.pump_ms)

    def test_pump_ms_overrides_auto(self):
        caps = Capabilities("rp2", threads=True, gil=False, cores=2,
                            machine="W6100-EVB-Pico2 with RP2350")
        self.assertIsNone(Executor(caps=caps, pump_ms=None)._backend.pump_ms)
        caps = Capabilities("esp32", threads=True, gil=True, cores=2)
        self.assertEqual(7, Executor(caps=caps, pump_ms=7)._backend.pump_ms)

    def test_unknown_backend_raises(self):
        with self.assertRaises(ValueError):
            Executor(backend="gpu")


if __name__ == "__main__":
    unittest.main()
