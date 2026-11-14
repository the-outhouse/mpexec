"""On-device probe: do gc.threshold() or a pre-handoff gc.collect() reduce how
much a core-1 job's garbage collections stall the asyncio loop?

    mpremote run tests/ad-hoc/gc-tuning.py

A 5 ms heartbeat task on the loop (core 0) records how late each tick is,
while core 1 runs allocating work through mpexec's Executor:

- long:  one job allocating 256-byte buffers continuously for LONG_MS.
- short: SHORT_JOBS small jobs (SHORT_JOB_BYTES each). Between jobs the loop
         makes some garbage of its own and idles briefly, like a real program.
         "pre" runs gc.collect() on the loop right before each handoff.

Each case reports the worst heartbeat lateness, how many ticks were more than
STALL_US late, and (long) how many allocations the job managed.
Run for a small and a large live heap, because collection time scales with
live data (see gc-stall.py).
"""
import gc
import sys
from time import ticks_us

from mpexec import Executor
from mpexec.compat import asyncio, ticks_diff, ticks_ms

TICK_MS = 5
STALL_US = 2000
LONG_MS = 1000
SHORT_JOBS = 60
SHORT_JOB_BYTES = 24 * 1024
LOOP_GARBAGE_BYTES = 8 * 1024
LIVE_OBJECTS = 4000
THRESHOLDS = (-1, 65536, 16384, 4096)    # -1 = default (collect only when the heap is full)


def alloc_for(ms):
    """Core-1 job: allocate continuously for ``ms``; return allocations made."""
    n = 0
    buf = None
    start = ticks_ms()
    while ticks_diff(ticks_ms(), start) < ms:
        buf = bytearray(256)
        n += 1
    return n


def alloc_bytes(total):
    """Core-1 job: allocate ``total`` bytes in 256-byte buffers."""
    buf = None
    for _ in range(total // 256):
        buf = bytearray(256)
    return None


async def heartbeat(stats, stop):
    """stats = [worst lateness us, ticks late > STALL_US, ticks]."""
    while not stop[0]:
        t = ticks_us()
        await asyncio.sleep_ms(TICK_MS)
        late = ticks_diff(ticks_us(), t) - TICK_MS * 1000
        if late > stats[0]:
            stats[0] = late
        if late > STALL_US:
            stats[1] += 1
        stats[2] += 1


async def case(ex, workload, threshold, pre):
    gc.threshold(threshold)
    gc.collect()
    stats = [0, 0, 0]
    stop = [False]
    hb = asyncio.create_task(heartbeat(stats, stop))
    await asyncio.sleep_ms(20)
    started = ticks_ms()
    extra = ""
    if workload == "long":
        if pre:
            gc.collect()
        n = await ex.run(alloc_for, LONG_MS)
        extra = "allocs {:>6}".format(n)
    else:
        for _ in range(SHORT_JOBS):
            junk = None
            for _ in range(LOOP_GARBAGE_BYTES // 256):
                junk = bytearray(256)
            if pre:
                gc.collect()
            await ex.run(alloc_bytes, SHORT_JOB_BYTES)
            await asyncio.sleep_ms(10)
    elapsed = ticks_diff(ticks_ms(), started)
    stop[0] = True
    await hb
    gc.threshold(-1)
    print("{:<5} thr={:>6} pre={:<3}  worst {:>6} us  stalls>{}ms {:>3}/{:<3}  {:>5} ms  {}".format(
        workload, threshold, "yes" if pre else "no", stats[0], STALL_US // 1000,
        stats[1], stats[2], elapsed, extra))


async def main():
    print(sys.implementation._machine, sys.version)
    async with Executor(backend="thread") as ex:
        await ex.run(alloc_bytes, 256)       # warm up the worker
        for heap in ("light", "heavy"):
            keep = [bytearray(16) for _ in range(LIVE_OBJECTS)] if heap == "heavy" else None
            gc.collect()
            print("\n-- {} heap: mem_alloc {}  mem_free {}".format(heap, gc.mem_alloc(), gc.mem_free()))
            for thr in THRESHOLDS:
                await case(ex, "long", thr, False)
            for thr in THRESHOLDS:
                for pre in (False, True):
                    await case(ex, "short", thr, pre)
            del keep
    gc.threshold(-1)


asyncio.run(main())
