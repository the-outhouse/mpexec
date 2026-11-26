"""On-device check: what a job may safely do on rp2's core 1.

    mpremote connect PORT cp tests/ad-hoc/rp2-core1-hazards.py :rp2_core1_hazards.py \\
        + exec "import rp2_core1_hazards; rp2_core1_hazards.main('stack')"

or run every case, each from a fresh soft reset, with the host driver
(which also does the Ctrl-C and soft-reset cases):

    python tests/ad-hoc/rp2-core1-hazards-host.py -d PORT

Needs mpexec deployed (./deploy.py). Each case prints one or more lines
starting ``RESULT <case>`` with its findings as key=value pairs. Cases:

- ``stack``: deepest Python recursion on core 0, and in a job with the
  firmware's default thread stack (~4 KB), mpexec's default (16 KB) and 32 KB.
- ``exc``: a job raising ValueError, MemoryError and SystemExit. Does the
  awaiter get each one, and does the worker survive for the next job?
- ``flash0``: core 0 writes files while a job on core 1 runs a tight loop.
  The job's worst gap, with and without the writes.
- ``flash1``: a job writes files while core 0 runs a 1 ms heartbeat. The
  heartbeat's worst gap, with and without the writes, and the file read back.
- ``irq``: ``Pin.irq`` on IRQ_PIN (an output toggled in software, no wiring)
  registered and triggered from either core. How many of the edges reach the
  handler, and which core runs it.
- ``adc``: core 0 reads the temperature sensor while a job reads ADC0
  (pulled down), alone and at the same time. Readings that land in the other
  channel's range mean the two cores' channel selects interleaved.
- ``globals``: a job looks up a global while the loop adds names to the same
  globals dict. NameErrors mean the lookup raced a dict resize.
- ``longjob``: start a 60 s allocating job and print READY (used by the host
  for Ctrl-C and soft reset).
"""
import gc
import os
import sys
import time

import _thread
import machine

from mpexec import Executor
from mpexec.compat import asyncio

IRQ_PIN = 15          # free on the Pico 2 W and the W5500-EVB-Pico
ADC_PIN = 26          # ADC0, left floating
FILE = "/c1h.bin"
FILE_BYTES = 4096
FILE_WRITES = 10
SIO_CPUID = 0xD0000000


def core():
    return machine.mem32[SIO_CPUID]


def result(case, **kv):
    print("RESULT", case, " ".join("%s=%s" % (k, kv[k]) for k in sorted(kv)))


# ---- stack ------------------------------------------------------------------

def deepest():
    cell = [0]

    def down(n):
        cell[0] = n
        down(n + 1)

    try:
        down(1)
    except RuntimeError as e:
        return cell[0], "RuntimeError(%s)" % e
    except Exception as e:
        return cell[0], type(e).__name__
    return cell[0], "none"


async def case_stack():
    depth, how = deepest()
    result("stack", where="core0", depth=depth, error=repr(how))
    for where, size in (("job-firmware-default", None), ("job-mpexec-default", "auto"),
                        ("job-32k", 32 * 1024)):
        async with Executor(backend="thread", stack_size=size) as ex:
            depth, how = await ex.run(deepest)
        result("stack", where=where, depth=depth, error=repr(how))


# ---- exceptions -------------------------------------------------------------

def raise_value():
    raise ValueError("from core 1")


def raise_memory():
    return bytearray(64 * 1024 * 1024)


def raise_exit():
    raise SystemExit


def ok():
    return core()


async def try_job(ex, fn):
    job = ex.submit(fn)
    # Wait on the job's event, then read the result here: a SystemExit raised
    # inside wait_for()'s task would escape the event loop and end the script.
    try:
        await asyncio.wait_for(job._event.wait(), 3)
    except asyncio.TimeoutError:
        return "no result after 3 s"
    try:
        return "returned %r" % (job.result(),)
    except BaseException as e:
        return "raised %s" % type(e).__name__


async def case_exc():
    ex = Executor(backend="thread")     # not ``async with``: stop() may hang
    ex.start()
    for name, fn in (("ValueError", raise_value), ("MemoryError", raise_memory),
                     ("SystemExit", raise_exit)):
        got = await try_job(ex, fn)
        after = await try_job(ex, ok)
        result("exc", job=name, awaiter=repr(got), next_job=repr(after))
        if "no result" in after:
            break
    try:
        await asyncio.wait_for(ex.stop(), 2)
        result("exc", stop="ok")
    except asyncio.TimeoutError:
        result("exc", stop="'no return after 2 s'")


# ---- flash ------------------------------------------------------------------

def spin_gaps(ms):
    """Tight loop for ``ms``; worst gap and number of gaps over 1 ms, in us."""
    worst = 0
    over = 0
    start = time.ticks_ms()
    last = time.ticks_us()
    while time.ticks_diff(time.ticks_ms(), start) < ms:
        now = time.ticks_us()
        gap = time.ticks_diff(now, last)
        if gap > worst:
            worst = gap
        if gap > 1000:
            over += 1
        last = now
    return worst, over


def write_files(tag):
    """FILE_WRITES full rewrites of FILE; returns (worst ms, total ms)."""
    data = bytes((tag + i) & 0xFF for i in range(256)) * (FILE_BYTES // 256)
    worst = 0
    t0 = time.ticks_ms()
    for _ in range(FILE_WRITES):
        t = time.ticks_ms()
        with open(FILE, "wb") as f:
            f.write(data)
        d = time.ticks_diff(time.ticks_ms(), t)
        if d > worst:
            worst = d
    return worst, time.ticks_diff(time.ticks_ms(), t0)


def check_file(tag):
    """True if FILE holds what write_files(tag) wrote. Removes FILE."""
    with open(FILE, "rb") as f:
        got = f.read()
    os.remove(FILE)
    want = bytes((tag + i) & 0xFF for i in range(256)) * (FILE_BYTES // 256)
    return got == want


async def case_flash0():
    async with Executor(backend="thread") as ex:
        worst, over = await ex.run(spin_gaps, 2000)
        result("flash0", phase="idle", job_worst_us=worst, job_gaps_over_1ms=over)
        job = ex.submit(spin_gaps, 4000)
        await asyncio.sleep_ms(200)
        wworst, wtotal = write_files(1)
        worst, over = await job.wait()
        result("flash0", phase="core0-writes", job_worst_us=worst,
               job_gaps_over_1ms=over, write_worst_ms=wworst, write_total_ms=wtotal,
               file_ok=check_file(1))


async def heartbeat(stop, out):
    worst = 0
    over = 0
    last = time.ticks_us()
    while not stop[0]:
        await asyncio.sleep_ms(1)
        now = time.ticks_us()
        gap = time.ticks_diff(now, last)
        if gap > worst:
            worst = gap
        if gap > 5000:
            over += 1
        last = now
    out.append((worst, over))


def busy(ms):
    start = time.ticks_ms()
    n = 0
    while time.ticks_diff(time.ticks_ms(), start) < ms:
        n += 1
    return n


async def with_heartbeat(ex, fn, *args):
    stop = [False]
    out = []
    hb = asyncio.create_task(heartbeat(stop, out))
    await asyncio.sleep_ms(50)
    value = await ex.run(fn, *args)
    stop[0] = True
    await hb
    return value, out[0]


async def case_flash1():
    async with Executor(backend="thread") as ex:
        _, (worst, over) = await with_heartbeat(ex, busy, 1000)
        result("flash1", phase="job-busy", hb_worst_us=worst, hb_gaps_over_5ms=over)
        (wworst, wtotal), (worst, over) = await with_heartbeat(ex, write_files, 2)
        result("flash1", phase="job-writes", hb_worst_us=worst, hb_gaps_over_5ms=over,
               write_worst_ms=wworst, write_total_ms=wtotal, file_ok=check_file(2))


# ---- pin IRQs ---------------------------------------------------------------

EDGES = 20
hits = [0, 0]         # per core; preallocated, since a hard IRQ can't allocate


def handler(pin):
    hits[machine.mem32[SIO_CPUID]] += 1


def toggle(pin, n):
    for _ in range(n):
        pin.toggle()
        time.sleep_us(500)
    return core()


def register(pin, hard):
    pin.irq(handler, machine.Pin.IRQ_RISING | machine.Pin.IRQ_FALLING, hard=hard)
    return core()


async def irq_run(ex, reg_core, trig_core, hard=False):
    pin = machine.Pin(IRQ_PIN, machine.Pin.OUT, value=0)
    hits[0] = hits[1] = 0
    if reg_core == 1:
        await ex.run(register, pin, hard)
    else:
        register(pin, hard)
    if trig_core == 1:
        await ex.run(toggle, pin, EDGES)
    else:
        toggle(pin, EDGES)
    await asyncio.sleep_ms(50)
    pin.irq(handler=None)
    result("irq", registered_on=reg_core, toggled_on=trig_core, hard=hard,
           edges=EDGES, handled_on_core0=hits[0], handled_on_core1=hits[1])


async def case_irq():
    async with Executor(backend="thread") as ex:
        await irq_run(ex, 0, 0)
        await irq_run(ex, 0, 1)
        await irq_run(ex, 0, 1, hard=True)
        await irq_run(ex, 1, 0)
        await irq_run(ex, 1, 0, hard=True)
        await irq_run(ex, 1, 1)
        await irq_run(ex, 0, 0)     # does core 0 still get them afterwards?


# ---- ADC --------------------------------------------------------------------

SPLIT = 7000          # ADC0 pulled down reads ~0-1000, the temperature sensor ~14000


def read_adc(src, n):
    """``n`` reads of ``src`` (4 = temperature, else a pin number, pulled
    down); returns (lo, hi, mean, reads on the far side of SPLIT, start ms,
    end ms)."""
    adc = machine.ADC(src)
    if src != 4:
        machine.Pin(src, machine.Pin.IN, machine.Pin.PULL_DOWN)
    lo = 65535
    hi = 0
    total = 0
    wrong = 0
    t0 = time.ticks_ms()
    for _ in range(n):
        v = adc.read_u16()
        total += v
        if v < lo:
            lo = v
        if v > hi:
            hi = v
        if (v > SPLIT) != (src == 4):
            wrong += 1
    return lo, hi, total // n, wrong, t0, time.ticks_ms()


def adc_result(phase, channel, r, n):
    result("adc", phase=phase, channel=channel, lo=r[0], hi=r[1], mean=r[2],
           other_channel_reads="%d/%d" % (r[3], n))


async def case_adc():
    n = 20000
    adc_result("alone", "temp-core0", read_adc(4, n), n)
    async with Executor(backend="thread") as ex:
        adc_result("alone", "adc0-job", await ex.run(read_adc, ADC_PIN, n), n)
        for _ in range(5):
            job = ex.submit(read_adc, ADC_PIN, n)
            temp = read_adc(4, n)
            adc0 = await job.wait()
            overlap = time.ticks_diff(min(temp[5], adc0[5]), max(temp[4], adc0[4]))
            adc_result("together", "temp-core0", temp, n)
            adc_result("together", "adc0-job", adc0, n)
            result("adc", phase="together", overlap_ms=overlap,
                   core0_ms=time.ticks_diff(temp[5], temp[4]),
                   job_ms=time.ticks_diff(adc0[5], adc0[4]))


# ---- shared globals ---------------------------------------------------------

LOOKER = """
def helper():
    return 1

def look(n):
    errors = 0
    for _ in range(n):
        try:
            helper()
        except NameError:
            errors += 1
    return n, errors
"""


async def case_globals():
    rounds = 20
    names = 400
    lookups = 0
    errors = 0
    async with Executor(backend="thread") as ex:
        for r in range(rounds):
            g = {}
            exec(LOOKER, g)
            job = ex.submit(g["look"], 20000)
            for i in range(names):
                g["v%d_%d" % (r, i)] = i
            n, e = await job.wait()
            lookups += n
            errors += e
    result("globals", rounds=rounds, names_added_per_round=names, lookups=lookups,
           name_errors=errors)


# ---- long job, for the host's Ctrl-C and soft-reset cases -------------------

def churn(ms):
    keep = []
    start = time.ticks_ms()
    while time.ticks_diff(time.ticks_ms(), start) < ms:
        keep.append(bytearray(64))
        if len(keep) > 200:
            keep = []
    return core()


async def case_longjob():
    ex = Executor(backend="thread")
    ex.start()
    job = ex.submit(churn, 60000)
    await asyncio.sleep_ms(100)
    print("READY")
    await job.wait()
    print("JOB DONE")


CASES = {
    "stack": case_stack,
    "exc": case_exc,
    "flash0": case_flash0,
    "flash1": case_flash1,
    "irq": case_irq,
    "adc": case_adc,
    "globals": case_globals,
    "longjob": case_longjob,
}


def main(*names):
    print("BOARD", sys.implementation._machine, sys.version)
    for name in names or [n for n in CASES if n != "longjob"]:
        gc.collect()
        asyncio.run(CASES[name]())
    print("DONE")
