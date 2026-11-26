"""On-device check of the executor's scheduling: cancel, max_jobs, urgent
jobs and stats, on the real worker (core 1 on rp2, no GIL).

    mpremote connect PORT run tests/ad-hoc/scheduling-check.py

Needs mpexec deployed (./deploy.py). Prints one ``RESULT`` line per check
(``ok=True`` or what went wrong) and ends with ``ALL OK`` or ``FAILED``.

The ``race`` check is the one CPython can't do: jobs are cancelled while the
worker on the other core is taking them off the queue. Every job must end
exactly once, as a result or cancelled, never both, and none may hang.
"""
import time

from mpexec import Executor, QueueFull
from mpexec.compat import asyncio

failures = []


def result(name, ok, **kv):
    if not ok:
        failures.append(name)
    print("RESULT", name, "ok=%s" % ok, " ".join("%s=%s" % (k, kv[k]) for k in sorted(kv)))


def gate(flag, log=None):
    try:
        while not flag[0]:
            yield
            time.sleep_ms(1)
    finally:
        if log is not None:
            log.append("closed")
    return "opened"


def record(log, item):
    log.append(item)
    return item


def work(n):
    total = 0
    for i in range(n):
        total += i
    return total


async def started(job):
    for _ in range(500):
        if job.started_ms is not None:
            return True
        await asyncio.sleep_ms(2)
    return False


async def finished(job, ms=2000):
    try:
        await asyncio.wait_for_ms(job._event.wait(), ms)
        return True
    except asyncio.TimeoutError:
        return False


async def check_cancel_queued(ex):
    flag = [False]
    log = []
    holder = ex.submit(gate, flag)
    await started(holder)
    queued = ex.submit(record, log, "ran")
    took = queued.cancel()
    flag[0] = True
    await holder.wait()
    after = await ex.run(work, 10)
    result("cancel_queued", took and queued.cancelled() and log == [] and after == 45,
           cancel_returned=took, ran=log)


async def check_cancel_running(ex):
    flag = [False]
    log = []
    job = ex.submit(gate, flag, log)
    await started(job)
    returned = job.cancel()
    ended = await finished(job)
    after = await ex.run(work, 10)
    result("cancel_running_generator",
           not returned and ended and job.cancelled() and log == ["closed"] and after == 45,
           cancel_returned=returned, ended=ended, log=log)


async def check_max_jobs():
    flag = [False]
    async with Executor(backend="thread", max_jobs=2) as ex:
        holder = ex.submit(gate, flag)
        ex.submit(work, 10)
        try:
            ex.submit(work, 10)
            rejected = False
        except QueueFull:
            rejected = True
        waiting = asyncio.create_task(ex.run(work, 20))
        await asyncio.sleep_ms(50)
        blocked = not waiting.done()
        flag[0] = True
        await holder.wait()
        value = await waiting
        stats = ex.stats()
    result("max_jobs", rejected and blocked and value == 190 and stats["rejected"] == 1,
           rejected=rejected, run_waited=blocked, stats_rejected=stats["rejected"])


async def check_urgent(ex):
    flag = [False]
    log = []
    holder = ex.submit(gate, flag)
    await started(holder)
    jobs = [ex.submit(record, log, "a"), ex.submit(record, log, "b"),
            ex.submit_urgent(record, log, "urgent")]
    flag[0] = True
    for job in jobs:
        await job.wait()
    result("urgent", log == ["urgent", "a", "b"], order=log)


async def check_stats(ex):
    ex.stats(reset=True)
    job = ex.submit(work, 20000)
    await job.wait()
    stats = ex.stats()
    result("stats", stats["completed"] == 1 and job.run_ms is not None and job.run_ms > 0
           and stats["worst_run_ms"] == job.run_ms,
           run_ms=job.run_ms, wait_ms=job.wait_ms, stats=stats)


async def check_race(ex, rounds=8, n=150):
    """Submit short jobs and cancel every other one straight away, while the
    worker drains them. In rounds of ``n``, so the RP2040's heap holds them."""
    ex.stats(reset=True)
    took = hung = both = wrong = 0
    for _ in range(rounds):
        jobs = []
        for i in range(n):
            job = ex.submit(work, 50 + (i % 7) * 30)
            jobs.append(job)
            if i % 2 and job.cancel():
                took += 1
            if i % 50 == 0:
                await asyncio.sleep_ms(0)
        for i, job in enumerate(jobs):
            if not await finished(job, 5000):
                hung += 1
                continue
            if job.cancelled():
                if job.started_ms is not None:    # plain jobs: cancelled means never ran
                    both += 1
            elif job.result() != work(50 + (i % 7) * 30):
                wrong += 1
    stats = ex.stats()
    accounted = stats["completed"] + stats["cancelled"] + stats["failed"]
    result("race", hung == 0 and both == 0 and wrong == 0 and accounted == rounds * n
           and stats["cancelled"] == took and ex.active() == 0,
           jobs=rounds * n, cancelled=took, hung=hung, wrong=wrong, both=both,
           completed=stats["completed"], active=ex.active())


async def main():
    async with Executor(backend="thread") as ex:
        print("BOARD", ex.caps.machine, "pump_ms", ex._backend.pump_ms,
              "stack", ex._backend.stack_size)
        await check_cancel_queued(ex)
        await check_cancel_running(ex)
        await check_urgent(ex)
        await check_stats(ex)
        await check_race(ex)
    await check_max_jobs()
    print("FAILED " + ",".join(failures) if failures else "ALL OK")


asyncio.run(main())
