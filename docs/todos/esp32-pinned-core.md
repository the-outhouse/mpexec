# Custom esp32 firmware: Python on both cores

**Status:** in progress: patched P4 firmware built and running on an Olimex
ESP32-P4-DevKit (no C6) 2026-11-15, with Python parallel on both cores. The
hours-long soak and the `caps.py` marker are still to do (captured 2026-11-14;
port facts checked against MicroPython master the same day). Target board:
ESP32-P4 + C6 (decided 2026-11-15); d1mini is a curiosity.
**Firmware:** [../../firmware/esp32-p4/](../../firmware/esp32-p4/README.md)
**Background:** [../notes/esp32.md](../notes/esp32.md)
**Relates to:** the Outhouse Framework's `docs/todos/freeze-tool.md` (it already builds
custom esp32 firmware for d1mini, but not yet for P4), [hardware-verification.md](hardware-verification.md)

## Why the P4 + C6 first

On a P4 whose radio is an external ESP32-C6, the WiFi/BLE driver tasks don't
run on the P4, so a core-0 worker shares its core only with lwIP and the
`esp_hosted` transport. The P4 is also the fastest of these chips, at 400 MHz.
The d1mini's core 0 carries the full radio stack, which makes it the worst
case. It's worth running afterwards for comparison, not as the target.
Background: [../notes/esp32.md](../notes/esp32.md#esp32-p4--c6-the-target-board).

## What the stock port does (verified in source)

- `ports/esp32/mphalport.h`: `MP_TASK_COREID` is **1** on dual-core chips (0 on
  `CONFIG_FREERTOS_UNICORE`). MicroPython was moved to core 1 to keep away from
  the WiFi/BLE tasks on core 0 (micropython#5489).
- `ports/esp32/mpthreadport.c`: `_thread` threads are created with
  `xTaskCreatePinnedToCore(..., MP_THREAD_PRIORITY, ..., MP_TASK_COREID)`, i.e.
  **already pinned, to the same core as the main task**, at priority
  `ESP_TASK_PRIO_MIN + 1`.
- `ports/esp32/mpconfigport.h`: `MICROPY_PY_THREAD_GIL (1)`,
  `MICROPY_PY_THREAD_GIL_VM_DIVISOR (32)`.

So the stock port serialises Python twice over: the GIL *and* one core.

## Two changes, both required

1. **Pin worker threads to the other core.** In `mp_thread_create_ex()`, pass
   `MP_TASK_COREID ^ 1` (dual-core builds only) instead of `MP_TASK_COREID`.
   On its own this buys nothing for Python code: the GIL still makes the two
   cores take turns.
2. **Build with `MICROPY_PY_THREAD_GIL=0`.** This is how rp2 runs, so the core
   VM supports it (the GC and qstr pool get their own mutexes). It hasn't been
   proven on the esp32 port. Any port C code that relied on the GIL for mutual
   exclusion (network, sockets, `machine` peripherals, the scheduler) is now
   racy if both cores call into it.

Together they make an esp32 behave like an rp2: one Python worker on core 0, the
loop on core 1, truly parallel.

## Hazards specific to esp32

- **Task watchdog on core 0: not an issue.** MicroPython's stock
  `boards/sdkconfig.base` already sets
  `CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0=n` (and `_CPU1=n`), so a CPU-bound
  worker on core 0 doesn't trip it.
- **Sharing core 0 with WiFi/BLE/lwIP.** Those tasks run at much higher priority,
  so they preempt the worker: WiFi stays healthy and the job just slows. Measure
  both.
- **GC across cores.** The heap is shared and a collection has to account for
  the other core's live references. rp2 shows the VM can do it, but this needs
  stress-testing on esp32 (allocation-heavy jobs on both cores for hours).
- **Heap.** d1mini has ~146 KB of Python heap with WiFi up, and the worker's
  stack comes out of that budget. The P4 has PSRAM to spare, but a large live
  heap makes each collection, and so each loop stall from an allocating job,
  longer.
- **Chips.** ESP32, S3 and P4 are dual-core. S2, C2, C3, C5, C6 and H2 are
  single-core, so there is nothing to gain on those.

## mpexec side

`caps.py` would see `sys.implementation._thread == "unsafe"` and `cores == 2`
and report **parallel** automatically. But it would say the same for a GIL-off
build that *didn't* repin the thread. The firmware needs a marker (a frozen
`mpexec_firmware` module, or a `_thread` attribute added by the patch) so
`probe()` can tell the two apart. Freeze `lib/mpexec` into the same image.

## Suggested order

0. On a P4 + C6 board with **stock** `ESP32_GENERIC_P4` C6 WiFi firmware, run
   `probe-caps.py` (expect timesliced, 2 cores: check the machine string),
   `main.py`, `gc-stall.py` and `gc-tuning.py`. That gives the baseline and the
   PSRAM GC cost.
1. Patch both changes and disable the IDLE0 WDT check, then build for the P4
   (the Outhouse Framework's freeze tool needs a P4 board config first).
2. Run `tests/ad-hoc/probe-caps.py` and `src/main.py`. Expect thread-backend lag
   near zero *and* job time unaffected by loop load.
3. Soak test: allocation-heavy jobs on both cores with WiFi traffic through
   the C6, for hours.
   This is the real go/no-go.
4. Only then add the firmware marker to `caps.py`.
5. Optionally, repeat on the d1mini to see what sharing core 0 with the radio
   costs.

## Results on the Olimex ESP32-P4-DevKit (2026-11-15)

Patched v1.29.0 `ESP32_GENERIC_P4` variant `PRE_REV3_MPEXEC`, built with
`firmware/esp32-p4/build.sh`. The patch needed a third change beyond the two
above: the esp32 port had no recursive mutex, and the core GC needs one once
the GIL is off. A fourth change fixed a soft reset with a live worker
(details in the firmware README).

`probe()` reports `Capabilities(platform='esp32', threads=True, gil=False,
cores=2, threading='parallel')`, with `_thread='unsafe'` and the machine
string `"Generic ESP32P4 with pre revision 3 chip, mpexec parallel with
ESP32-P4"`.

`tests/ad-hoc/parallel-check.py`: one job alone vs two at once (one per
thread):

| job | stock (GIL) | patched |
|---|---|---|
| allocation-free, speed-up | ~1.0× (timesliced) | **1.99×** (535 → 537 ms for twice the work) |
| allocation-free, one thread | 607 ms | 535 ms |
| allocating (`bytes(8)` per iteration), speed-up | 0.99× | 1.06× |
| allocating, one thread | 770 ms | 1528 ms |

`src/main.py` (worst loop lag / job time):

| | stock | patched |
|---|---|---|
| inline generator | 8 ms / 977 ms | 10 ms / 810 ms |
| thread | 11 ms / 983 ms | 10 ms / 793 ms |
| inline blocking | 944 ms | 776 ms |

The ~10 ms lag is asyncio's floor on esp32 (its poll wait rounds to the
10 ms tick), not the worker.

`tests/ad-hoc/gc-stall.py` now measures two real cores, and behaves like
rp2. Two non-allocating threads get 129.5k iterations each (132k alone). A
`gc.collect()` loop on one core leaves a non-allocating loop on the other at
56 µs worst. The asyncio heartbeat is ~5 ms late with the worker idle (the
floor). With the worker allocating it is 5.6 ms late with ~16 KB live, and
12.6 ms with ~160 KB live. On stock firmware the same back-to-back collect
loop starved the other thread for up to 696 ms.

`tests/ad-hoc/gc-soak.py`: 180 s of both cores building and checking dicts
of lists, bytes and strs (~8,300 checked rounds, millions of allocations) on
a ~160 KB live heap. 0 errors, no crash, heap stable. 15 soft resets with a
worker live (allocating, interning qstrs, allocation-free) all came back
cleanly, without a reboot.

What it shows:

- **Allocation-free Python really does run on both cores**, at full speed.
  Single-thread code is also ~20% faster without the GIL hand-over.
- **Allocation is serialised and expensive.** Every allocation takes the GC
  mutex, and FreeRTOS's recursive mutex costs far more than rp2's
  spinlock-based one. A bignum-heavy loop ran ~3× slower *single-threaded*
  than on stock (3147 vs 1091 ms), and two allocating threads gained
  nothing. A spinning recursive lock like rp2's
  ([esp32-gc-lock.md](esp32-gc-lock.md)) is the next firmware change.
- **Shared dicts are unsafe across cores, as on rp2.** The first soak script
  ran in `__main__`. The worker failed at once with `NameError: name 'churn'
  isn't defined`: the main thread was adding new globals (resizing the
  module dict) while the worker looked one up. Jobs must not depend on a
  module whose globals the loop side is still adding to. Pass what the job
  needs as arguments or closures, the same rule as bytes in, bytes out.
  `docs/todos/rp2-core1-hazards.md` should say so for both ports.

Still to do:

- The real soak: hours, with Ethernet traffic (this board has no C6), before
  calling it go.
- The `caps.py` marker. The `mpexec parallel` board name is a candidate. Today
  a GIL-off build that didn't repin would also read as `parallel`.
- **Next:** the cheaper GC lock, then re-measure allocating jobs. Plan in
  [esp32-gc-lock.md](esp32-gc-lock.md). Run the long soak on that build.
- Re-run `gc-tuning.py` on the patched build.

