"""Demo: does a CPU-heavy job stall the asyncio loop?

A heartbeat task ticks every TICK_MS and records how late each tick was, while
a prime-counting job runs through the executor. Runs the job once per backend
the board supports and prints the worst loop lag and the job time for each.
Expect a lag near zero on rp2's thread backend (core 1), a few ms on the inline
backend (the job yields every slice_ms), and large lag for an inline *plain*
function, which can't yield at all.

    python src/main.py          # desktop
    mpremote run src/main.py    # on a board with lib/mpexec deployed
"""
import sys

if sys.implementation.name != "micropython":
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))

import asyncio

from mpexec import INLINE, THREAD, Executor, probe
from mpexec.compat import ticks_diff, ticks_ms

TICK_MS = 20
LIMIT = 20000 if sys.implementation.name == "micropython" else 300000


def count_primes(limit):
    """Generator job: yields every 100 candidates so it can share one core."""
    count = 0
    for n in range(2, limit):
        if n % 100 == 0:
            yield
        d = 2
        while d * d <= n:
            if n % d == 0:
                break
            d += 1
        else:
            count += 1
    return count


def count_primes_blocking(limit):
    """The same work as a plain function — no yield points."""
    for _ in count_primes(limit):
        pass
    return None


async def heartbeat(lags, stop):
    expected = ticks_ms() + TICK_MS
    while not stop.is_set():
        await asyncio.sleep(TICK_MS / 1000)
        now = ticks_ms()
        lags.append(max(0, ticks_diff(now, expected)))
        expected = now + TICK_MS


async def trial(backend, fn):
    lags = []
    stop = asyncio.Event()
    beat = asyncio.create_task(heartbeat(lags, stop))
    async with Executor(backend=backend) as ex:
        started = ticks_ms()
        result = await ex.run(fn, LIMIT)
        elapsed = ticks_diff(ticks_ms(), started)
    stop.set()
    await beat
    print("{:<7} {:<22} result={!s:<6} job={:>6} ms  worst loop lag={:>5} ms".format(
        backend, fn.__name__, result, elapsed, max(lags) if lags else 0))


async def main():
    caps = probe()
    print(caps)
    backends = [INLINE] + ([THREAD] if caps.threads else [])
    for backend in backends:
        await trial(backend, count_primes)
    await trial(INLINE, count_primes_blocking)


asyncio.run(main())
