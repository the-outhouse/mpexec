"""On-device probe: how much does a GC on one rp2 core stall the other?

    mpremote run tests/ad-hoc/gc-stall.py

Both cores share one heap. Each core runs a tight sampling loop for RUN_MS and
records its worst gap between iterations, in microseconds. A gap well above the
idle baseline is a stall. The scenarios switch which core allocates (and so
triggers collections), and finally force gc.collect() on core 0 with lots of
live objects, which makes the mark phase long.

The core-1 side runs through mpexec's Executor, like a real job would.
"""
import gc
import sys

from mpexec import Executor
from mpexec.compat import asyncio, ticks_diff, ticks_ms

from time import ticks_us

RUN_MS = 1000
LIVE_OBJECTS = 4000          # small bytearrays kept alive for the heavy-heap runs


def sample(ms, alloc):
    """Tight loop for ``ms``; return (worst gap us, iterations).

    With ``alloc`` it allocates 256 bytes per iteration, so it keeps filling
    the heap and triggering automatic collections."""
    buf = None
    worst = 0
    n = 0
    start = ticks_ms()
    last = ticks_us()
    while ticks_diff(ticks_ms(), start) < ms:
        if alloc:
            buf = bytearray(256)
        now = ticks_us()
        gap = ticks_diff(now, last)
        if gap > worst:
            worst = gap
        last = now
        n += 1
    return worst, n


def collect_loop(ms):
    """Force gc.collect() back to back for ``ms``; return (worst collect us, count)."""
    worst = 0
    n = 0
    start = ticks_ms()
    while ticks_diff(ticks_ms(), start) < ms:
        t = ticks_us()
        gc.collect()
        d = ticks_diff(ticks_us(), t)
        if d > worst:
            worst = d
        n += 1
    return worst, n


async def heartbeat(ms, tick_ms=5):
    """An asyncio task ticking every ``tick_ms``; return (worst lateness us, ticks)."""
    worst = 0
    n = 0
    start = ticks_ms()
    while ticks_diff(ticks_ms(), start) < ms:
        t = ticks_us()
        await asyncio.sleep_ms(tick_ms)
        late = ticks_diff(ticks_us(), t) - tick_ms * 1000
        if late > worst:
            worst = late
        n += 1
    return worst, n


def fmt(r):
    return "worst {:>6} us  ({:>6} iters)".format(r[0], r[1]) if r else "{:>28}".format("idle")


async def scenario(ex, label, core0, core1):
    """core0 / core1: None (idle), ("sample", alloc), ("collect",) or
    ("loop",), an asyncio heartbeat whose lateness is reported."""
    gc.collect()
    job = ex.submit(sample, RUN_MS, core1[1]) if core1 else None
    if core0 is None:
        r0 = None
    elif core0[0] == "loop":
        r0 = await heartbeat(RUN_MS)
    elif core0[0] == "collect":
        r0 = collect_loop(RUN_MS)
    else:
        r0 = sample(RUN_MS, core0[1])
    r1 = await job.wait() if job else None
    print("{:<34} core0 {}   core1 {}".format(label, fmt(r0), fmt(r1)))


async def main():
    print(sys.implementation._machine, sys.version)
    gc.collect()
    print("mem_free {}  mem_alloc {}".format(gc.mem_free(), gc.mem_alloc()))

    NOA, ALLOC = ("sample", False), ("sample", True)
    async with Executor(backend="thread") as ex:
        await ex.run(sample, 10, False)      # warm up the worker
        for heap in ("light", "heavy"):
            keep = [bytearray(16) for _ in range(LIVE_OBJECTS)] if heap == "heavy" else None
            gc.collect()
            print("\n-- {} heap: mem_alloc {}".format(heap, gc.mem_alloc()))
            await scenario(ex, "baseline core0 alone", NOA, None)
            await scenario(ex, "baseline core1 alone", None, NOA)
            await scenario(ex, "both no-alloc", NOA, NOA)
            await scenario(ex, "core1 allocates", NOA, ALLOC)
            await scenario(ex, "core0 allocates", ALLOC, NOA)
            await scenario(ex, "both allocate", ALLOC, ALLOC)
            await scenario(ex, "core0 gc.collect() loop", ("collect",), NOA)
            await scenario(ex, "core0 gc.collect(), core1 allocs", ("collect",), ALLOC)
            await scenario(ex, "asyncio heartbeat, core1 idle", ("loop",), None)
            await scenario(ex, "asyncio heartbeat, core1 no-alloc", ("loop",), NOA)
            await scenario(ex, "asyncio heartbeat, core1 allocates", ("loop",), ALLOC)
            del keep


asyncio.run(main())
