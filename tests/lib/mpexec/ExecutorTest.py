import asyncio
import time
import unittest

from mpexec import INLINE, THREAD, Capabilities, Executor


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

    async def test_run_returns_result(self):
        async with Executor(backend=self.BACKEND) as ex:
            self.assertEqual(self.BACKEND, ex.backend)
            self.assertEqual(5, await ex.run(add, 2, b=3))

    async def test_exception_reraised_to_awaiter(self):
        async with Executor(backend=self.BACKEND) as ex:
            with self.assertRaises(ValueError):
                await ex.run(boom)
            # ...and the lane survives it
            self.assertEqual(1, await ex.run(add, 1))

    async def test_generator_job_returns_its_value(self):
        async with Executor(backend=self.BACKEND) as ex:
            self.assertEqual(4, await ex.run(stepper, 4))

    async def test_coroutine_job_rejected(self):
        async with Executor(backend=self.BACKEND) as ex:
            with self.assertRaises(TypeError):
                await ex.run(not_a_job)

    async def test_jobs_complete_in_submit_order(self):
        async with Executor(backend=self.BACKEND) as ex:
            jobs = [ex.submit(add, i) for i in range(10)]
            self.assertEqual(list(range(10)), [await j.wait() for j in jobs])

    async def test_stop_drains_queued_jobs(self):
        ex = Executor(backend=self.BACKEND)
        ex.start()
        jobs = [ex.submit(add, i) for i in range(5)]
        await ex.stop()
        self.assertTrue(all(j.done() for j in jobs))
        self.assertEqual([0, 1, 2, 3, 4], [j.result() for j in jobs])

    async def test_submit_before_start_raises(self):
        with self.assertRaises(RuntimeError):
            Executor(backend=self.BACKEND).submit(add, 1)


class ThreadBackendTest(_BackendContract, unittest.IsolatedAsyncioTestCase):

    BACKEND = THREAD

    async def test_loop_stays_responsive_during_blocking_job(self):
        ticks = []

        async def heartbeat():
            while True:
                ticks.append(time.monotonic())
                await asyncio.sleep(0.01)

        beat = asyncio.create_task(heartbeat())
        async with Executor(backend=THREAD) as ex:
            started = time.monotonic()
            self.assertEqual("spun", await ex.run(spin, 0.3))
            ended = time.monotonic()
        beat.cancel()
        # The same spin run on the loop would allow no ticks at all inside it.
        during = [t for t in ticks if started < t < ended]
        self.assertGreaterEqual(len(during), 3)

    async def test_can_restart_after_stop(self):
        async with Executor(backend=THREAD) as ex:
            self.assertEqual(1, await ex.run(add, 1))
        async with Executor(backend=THREAD) as ex:
            self.assertEqual(2, await ex.run(add, 2))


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

    def test_unknown_backend_raises(self):
        with self.assertRaises(ValueError):
            Executor(backend="gpu")


if __name__ == "__main__":
    unittest.main()
