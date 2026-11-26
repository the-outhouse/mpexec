import _thread
import asyncio
import sys
import time
import unittest
from unittest import mock

from mpexec import INLINE, THREAD, Capabilities, Executor, QueueFull, backends, executor
from mpexec.executor import RP2350_PUMP_MS, WORKER_STACK_SIZE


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


def exits():
    sys.exit(3)


def gate(flag, log=None):
    """Generator job that holds the lane until ``flag[0]`` is set. It yields
    throughout, so it works on both backends and can be cancelled."""
    try:
        while not flag[0]:
            yield
            time.sleep(0.001)
    finally:
        if log is not None:
            log.append("closed")
    return "opened"


def record(log, item):
    log.append(item)
    return item


async def started(job):
    for _ in range(500):
        if job.started_ms is not None:
            return
        await asyncio.sleep(0.002)
    raise AssertionError("job never started")


async def finished(job):
    """Wait for ``job`` without raising its exception here (a CancelledError
    escaping wait_for() would look like this test being cancelled)."""
    await asyncio.wait_for(job._event.wait(), 2)


class FakeThread:
    """Stands in for ``_thread`` in ``mpexec.backends``: records the stack
    size each thread starts with, without changing the real one."""

    def __init__(self):
        self.size = 0
        self.calls = []
        self.started_with = []

    def allocate_lock(self):
        return _thread.allocate_lock()

    def stack_size(self, size=None):
        previous = self.size
        if size is not None:
            self.calls.append(size)
            self.size = size
        return previous

    def start_new_thread(self, fn, args):
        self.started_with.append(self.size)
        return _thread.start_new_thread(fn, args)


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

    # ---- scheduling: cancel, max_jobs, urgent, stats ------------------------

    async def test_cancel_queued_job_never_runs(self):
        flag = [False]
        log = []
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            holder = ex.submit(gate, flag)
            await started(holder)
            queued = ex.submit(record, log, "ran")
            self.assertTrue(queued.cancel())
            self.assertTrue(queued.cancelled())
            self.assertEqual(0, ex.pending())
            flag[0] = True
            self.assertEqual("opened", await holder.wait())
            self.assertEqual(1, await ex.run(add, 1))
            with self.assertRaises(asyncio.CancelledError):
                queued.result()
        self.assertEqual([], log)
        self.assertIsNone(queued.wait_ms)
        self.assertIsNone(queued.run_ms)

    async def test_cancel_running_generator_stops_at_next_yield(self):
        flag = [False]
        log = []
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            job = ex.submit(gate, flag, log)
            await started(job)
            self.assertFalse(job.cancel())       # running: not guaranteed
            await finished(job)
            self.assertTrue(job.cancelled())
            self.assertEqual(["closed"], log)    # the generator was closed
            self.assertEqual(2, await ex.run(add, 2))   # the lane survives

    async def test_cancel_finished_job_is_a_no_op(self):
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            job = ex.submit(add, 4)
            self.assertEqual(4, await job.wait())
            self.assertFalse(job.cancel())
            self.assertFalse(job.cancelled())
            self.assertEqual(4, job.result())

    async def test_max_jobs_rejects_when_full(self):
        flag = [False]
        async with Executor(backend=self.BACKEND, max_jobs=2, **self.EXTRA) as ex:
            holder = ex.submit(gate, flag)
            second = ex.submit(add, 1)
            self.assertTrue(ex.full())
            with self.assertRaises(QueueFull):
                ex.submit(add, 2)
            with self.assertRaises(QueueFull):
                ex.submit_urgent(add, 2)
            flag[0] = True
            await holder.wait()
            self.assertEqual(1, await second.wait())
            self.assertEqual(0, ex.active())
            self.assertEqual(3, await ex.run(add, 3))
            self.assertEqual(2, ex.stats()["rejected"])

    async def test_cancelling_a_queued_job_frees_its_slot(self):
        flag = [False]
        async with Executor(backend=self.BACKEND, max_jobs=2, **self.EXTRA) as ex:
            holder = ex.submit(gate, flag)
            await started(holder)
            queued = ex.submit(add, 1)
            self.assertTrue(queued.cancel())
            self.assertEqual(1, ex.active())
            third = ex.submit(add, 3)            # room again
            flag[0] = True
            self.assertEqual(3, await third.wait())

    async def test_run_waits_for_room(self):
        flag = [False]
        async with Executor(backend=self.BACKEND, max_jobs=1, **self.EXTRA) as ex:
            holder = ex.submit(gate, flag)
            waiting = asyncio.create_task(ex.run(add, 5))
            await asyncio.sleep(0.05)
            self.assertFalse(waiting.done())
            self.assertEqual(1, ex.active())     # not submitted yet
            flag[0] = True
            self.assertEqual(5, await asyncio.wait_for(waiting, 2))
            self.assertEqual("opened", await holder.wait())

    async def test_urgent_job_goes_ahead_of_queued_ones(self):
        flag = [False]
        log = []
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            holder = ex.submit(gate, flag)
            await started(holder)
            jobs = [ex.submit(record, log, "a"), ex.submit(record, log, "b"),
                    ex.submit_urgent(record, log, "urgent")]
            flag[0] = True
            for job in jobs:
                await job.wait()
            self.assertEqual("x", await ex.run_urgent(record, log, "x"))
        self.assertEqual(["urgent", "a", "b", "x"], log)

    async def test_stats_count_and_time_jobs(self):
        async with Executor(backend=self.BACKEND, **self.EXTRA) as ex:
            ok = ex.submit(spin, 0.03)
            await ok.wait()
            with self.assertRaises(ValueError):
                await ex.run(boom)
            stats = ex.stats(reset=True)
            self.assertEqual(0, ex.stats()["submitted"])
        self.assertEqual(2, stats["submitted"])
        self.assertEqual(1, stats["completed"])
        self.assertEqual(1, stats["failed"])
        self.assertEqual(0, stats["cancelled"])
        self.assertGreaterEqual(ok.run_ms, 25)
        self.assertGreaterEqual(ok.wait_ms, 0)
        self.assertGreaterEqual(stats["worst_run_ms"], 25)
        self.assertGreaterEqual(stats["total_run_ms"], stats["worst_run_ms"])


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

    async def test_system_exit_reaches_awaiter_and_worker_survives(self):
        ex = Executor(backend=THREAD, **self.EXTRA)
        ex.start()
        try:
            job = ex.submit(exits)
            # Wait on the job's event, not wait_for(job.wait()): a SystemExit
            # escaping an asyncio task would stop the whole event loop.
            await asyncio.wait_for(job._event.wait(), 2)
            with self.assertRaises(SystemExit) as raised:
                job.result()
            self.assertEqual(3, raised.exception.code)
            self.assertEqual(1, await asyncio.wait_for(ex.run(add, 1), 2))
        finally:
            await asyncio.wait_for(ex.stop(), 2)

    async def test_stack_size_set_for_the_worker_only(self):
        fake = FakeThread()
        ex = Executor(backend=THREAD, stack_size=64 * 1024, **self.EXTRA)
        with mock.patch.object(backends, "_thread", fake):
            ex.start()
        try:
            self.assertEqual([64 * 1024], fake.started_with)
            self.assertEqual(0, fake.size)          # put back for other threads
            self.assertEqual(2, await ex.run(add, 2))
        finally:
            await ex.stop()

    async def test_stack_size_none_keeps_platform_default(self):
        fake = FakeThread()
        ex = Executor(backend=THREAD, stack_size=None, **self.EXTRA)
        with mock.patch.object(backends, "_thread", fake):
            ex.start()
        try:
            self.assertEqual([], fake.calls)
            self.assertEqual(2, await ex.run(add, 2))
        finally:
            await ex.stop()

    async def test_real_stack_size_restored_after_start(self):
        before = _thread.stack_size()
        async with Executor(backend=THREAD, stack_size=512 * 1024, **self.EXTRA) as ex:
            self.assertEqual(before, _thread.stack_size())
            self.assertEqual(3, await ex.run(add, 3))

    async def test_inline_executor_runs_alongside_as_a_loop_lane(self):
        # Affinity without an API: a second, inline executor is the loop lane,
        # with its own queue, cancel and stats, beside the one worker thread.
        flag = [False]
        async with Executor(backend=THREAD, **self.EXTRA) as worker, \
                Executor(backend=INLINE) as loop_lane:
            holder = worker.submit(gate, flag)
            await started(holder)
            self.assertEqual(7, await loop_lane.run(add, 7))   # not stuck behind it
            flag[0] = True
            self.assertEqual("opened", await holder.wait())
            self.assertEqual(1, loop_lane.stats()["completed"])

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

    async def test_cancelled_job_leaves_pump_idle(self):
        flag = [False]
        async with Executor(backend=THREAD, **self.EXTRA) as ex:
            holder = ex.submit(gate, flag)
            await started(holder)
            self.assertTrue(ex.submit(add, 1).cancel())
            flag[0] = True
            await holder.wait()
            await asyncio.sleep(0.02)
            self.assertEqual(0, ex._backend._outstanding)
            self.assertFalse(ex._backend._wake.is_set())   # parked, not polling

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

    def test_auto_stack_size_is_platform_default_on_cpython(self):
        caps = Capabilities("rp2", threads=True, gil=False, cores=2)
        self.assertIsNone(Executor(caps=caps)._backend.stack_size)

    def test_auto_stack_size_on_micropython(self):
        caps = Capabilities("rp2", threads=True, gil=False, cores=2)
        with mock.patch.object(executor, "MICROPYTHON", True):
            self.assertEqual(WORKER_STACK_SIZE, Executor(caps=caps)._backend.stack_size)

    def test_stack_size_overrides_auto(self):
        caps = Capabilities("rp2", threads=True, gil=False, cores=2)
        with mock.patch.object(executor, "MICROPYTHON", True):
            self.assertEqual(8192, Executor(caps=caps, stack_size=8192)._backend.stack_size)
            self.assertIsNone(Executor(caps=caps, stack_size=None)._backend.stack_size)

    def test_unknown_backend_raises(self):
        with self.assertRaises(ValueError):
            Executor(backend="gpu")


if __name__ == "__main__":
    unittest.main()
