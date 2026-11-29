# Custom esp32 firmware: Python on both cores

**Status:** DONE 2026-11-25: **go**, as opt-in experimental firmware
(2026-11-18, see [Decision](#decision-2026-11-18)). The patched P4 firmware
has run on an Olimex ESP32-P4-DevKit (no C6) since 2026-11-15, with Python
parallel on both cores and a cheap GC lock (allocating jobs scale 1.91×). It
passed the long soak. The `caps.py` marker is done (2026-11-18). A P4 with a
C6 coprocessor isn't needed; the Olimex P4 covers the chip (captured 2026-11-14; port facts checked against MicroPython master the same
day). Target chip: ESP32-P4; d1mini is a curiosity.
**Firmware:** [../../firmware/esp32/](../../firmware/esp32/README.md)
**Background:** [../notes/esp32.md](../notes/esp32.md)
**Relates to:** the Outhouse Framework's `docs/todos/freeze-tool.md` (it already builds
custom esp32 firmware for d1mini, but not yet for P4), [hardware-verification.md](hardware-verification.md)

## Why the P4

On a P4 whose radio is an external ESP32-C6, the WiFi/BLE driver tasks don't
run on the P4, so a core-0 worker shares its core only with lwIP and the
`esp_hosted` transport. The P4 is also the fastest of these chips, at 400 MHz.
The d1mini's core 0 carries the full radio stack, which makes it the worst
case. It's worth running afterwards for comparison, not as the target.
Background: [../notes/esp32.md](../notes/esp32.md#esp32-p4-the-target-chip).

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

`caps.py` sees `sys.implementation._thread == "unsafe"` and `cores == 2`. It
would say the same for a GIL-off build that *didn't* repin the thread, so
it also needs the firmware's marker: `, mpexec` after the MCU name in
`os.uname().machine` (`mpexec parallel` in the board name up to `.2`),
giving `Capabilities.pinned`. Without the
marker, a GIL-off esp32 build reports **timesliced**, because its threads
share the loop's core. Checked on the Olimex P4: the parallel build reports
`pinned=True, threading='parallel'`, and the stock machine string has no
marker (unit test). The Pico 2 still reports `parallel`. A board-name marker
is enough while this firmware is the only build that repins. A `_thread`
attribute would survive a renamed board, if that ever matters. mpexec isn't frozen
here. The Outhouse Framework's freeze tool freezes it with the app, and its P4
board config must keep the marker in the board name
([tooling.md](tooling.md)).

## Suggested order

0. On a P4 board with **stock** `ESP32_GENERIC_P4` firmware, run
   `probe-caps.py` (expect timesliced, 2 cores: check the machine string),
   `main.py`, `gc-stall.py` and `gc-tuning.py`. That gives the baseline and the
   PSRAM GC cost.
1. Make both changes and disable the IDLE0 WDT check, then build for the P4
   (the Outhouse Framework's freeze tool needs a P4 board config first).
2. Run `tests/ad-hoc/probe-caps.py` and `src/main.py`. Expect thread-backend lag
   near zero *and* job time unaffected by loop load.
3. Soak test: allocation-heavy jobs on both cores with network traffic, for
   hours.
   This is the real go/no-go.
4. Only then add the firmware marker to `caps.py`. (DONE 2026-11-18.)
5. ~~Optionally, repeat on the d1mini to see what sharing core 0 with the radio
   costs.~~ DONE 2026-11-18. The branch builds for the classic ESP32 (it needed an
   Xtensa register-window spill for the GC). `gc-race churn` is clean, and the
   1 h common soak gives 11× stock's jobs with 0 errors. Echo is 22 % lower.
   [../boards/README.md](../boards/README.md).

## Results on the Olimex ESP32-P4-DevKit (2026-11-15)

v1.29.0 `ESP32_GENERIC_P4` variant `PRE_REV3_MPEXEC` from the fork's `esp32-mpexec-parallel` branch,
built with `firmware/esp32/build.sh`. It needed a third change beyond the two
above: the esp32 port had no recursive mutex, and the core GC needs one once
the GIL is off. The first build used a FreeRTOS recursive mutex, which made
every allocation ~8 µs slower. The current build uses a spinning CAS lock like
rp2's ([esp32-gc-lock.md](esp32-gc-lock.md)). A fourth change fixed a soft
reset with a live worker. Details are in the firmware README.

`probe()` reports `Capabilities(platform='esp32', threads=True, gil=False,
cores=2, threading='parallel')`, with `_thread='unsafe'` and the machine
string `"Generic ESP32P4 with pre revision 3 chip, mpexec parallel with
ESP32-P4"`.

Speed (`tests/ad-hoc/alloc-cost.py` single-threaded, `parallel-check.py` for
two threads). The FreeRTOS-lock column is the first build, kept for
comparison:

| job | stock (GIL) | FreeRTOS GC lock | **spin GC lock** |
|---|---|---|---|
| allocation-free ×300k, one thread | 608 ms | 534 ms | **534 ms** |
| allocation-free, two threads at once | 1.00× | 1.99× | **1.99×** |
| `bytes(8)` ×100k, one thread | 701 ms | 1505 ms | **762 ms** |
| `bytes(8)`, two threads at once | 0.99× | 1.06× | **1.91×** |
| bignum ×100k, one thread | 868 ms | 2497 ms | **1001 ms** |
| small lists ×100k, one thread | 436 ms | 1264 ms | **502 ms** |

`src/main.py` (worst loop lag / job time):

| | stock | FreeRTOS GC lock | spin GC lock |
|---|---|---|---|
| inline generator | 8 ms / 977 ms | 10 ms / 810 ms | 8–10 ms / 807 ms |
| thread | 11 ms / 983 ms | 10 ms / 793 ms | **2 ms** / 803 ms |
| inline blocking | 944 ms | 776 ms | 776 ms |

esp32's asyncio adds ~5–10 ms of lag on its own (its poll wait rounds to the
10 ms tick), so the inline rows show that floor, not the job.

`tests/ad-hoc/gc-stall.py` measures two real cores, and behaves like rp2
(spin-lock build). Two non-allocating threads get ~129k iterations each
(~132k alone). A `gc.collect()` loop on one core leaves a non-allocating loop
on the other at 49 µs worst (84 µs with ~160 KB live). On stock firmware, the
same loop starved the other thread for up to 696 ms. The asyncio heartbeat
runs ~5 ms late with the worker idle (the floor). With the worker allocating
it is 5.5 ms late with ~16 KB live and 11.0 ms with ~160 KB live (5.6 /
12.6 ms with the FreeRTOS lock).

`tests/ad-hoc/gc-tuning.py` (spin-lock build, first no-GIL run). With a light
heap the worst heartbeat lateness is 5–8 ms in every case, against stock's
9.5–284 ms. With ~160 KB live it is 11–18 ms, against stock's 9.5–10 ms for a
long allocating job. A heartbeat that allocates while the worker is collecting
(~6–7 ms at that heap size) waits out the whole collection. On stock the GIL
interleaves the two instead. That is the cost of one heap shared across
cores, not of the lock. `gc.threshold()` doesn't help. A `gc.collect()` before
handing a job over trims ~3 ms. The full tables are in
[esp32-gc-lock.md](esp32-gc-lock.md).

`tests/ad-hoc/gc-soak.py`: 180 s of both cores building and checking dicts of
lists, bytes and strs, on a ~160 KB live heap. 0 errors, no crash, heap
stable, on both builds. The spin-lock build did 7,998 + 8,036 checked rounds.
On both builds, 15 soft resets with a live worker (allocating, interning
qstrs, allocation-free) all came back cleanly, without a reboot (`ticks_ms`
kept rising).

What it shows:

- **Python really does run on both cores**, at full speed when it doesn't
  allocate. Single-thread code is ~12% faster than stock without the GIL
  hand-over.
- **Allocating jobs scale too, now that the GC lock is cheap.** With the
  FreeRTOS mutex, allocating code ran 2–3× slower than stock even
  single-threaded, and two allocating threads gained nothing (1.06×). With the
  spin lock, single-thread allocation costs ~9–15% more than stock and two
  allocating threads get 1.91×. A no-op lock (unsafe, measured only to find
  the floor) is 2–4% faster than stock, so the remaining gap is the lock
  itself: one CAS, one store and a task-handle read per `GC_ENTER()`.
- **A collection on one core stalls only the code that allocates.** The
  other core keeps running until it next needs the heap. On a heavy heap that
  can cost the loop one full collection, which is up to ~18 ms of heartbeat
  lateness at 160 KB live.
- **Shared dicts are unsafe across cores, as on rp2.** The first soak script
  ran in `__main__`. The worker failed at once with `NameError: name 'churn'
  isn't defined`: the main thread was adding new globals (resizing the
  module dict) while the worker looked one up. Jobs must not depend on a
  module whose globals the loop side is still adding to. Pass what the job
  needs as arguments or closures, the same rule as bytes in, bytes out.
  `docs/todos/rp2-core1-hazards.md` should say so for both ports.

Still to do:

- ~~The real soak on the spin-lock build.~~ DONE 2026-11-18, see below and
  [esp32-long-soak.md](esp32-long-soak.md).
- ~~The `caps.py` marker.~~ DONE 2026-11-18: `, mpexec` after the MCU
  name, see [mpexec side](#mpexec-side).

## Decision (2026-11-18)

**Go, as an opt-in, experimental firmware.** On ESP32, mpexec supports two
setups:
- **Stock firmware (GIL):** supported as before. `caps.py` reports
  `timesliced`. A long job can't freeze the loop, but there's no extra
  throughput.
- **The `mpexec parallel` P4 build:** supported. `caps.py` reports `parallel`,
  as on rp2.

Evidence, all on the Olimex P4 (Ethernet, no C6) with the full job mix and 4
echo clients flat out ([esp32-long-soak.md](esp32-long-soak.md#runs)):
- About 22 h clean on the fixed build: run 2 (1 h), run 3 (10 h), the 1 h
  rerun and the 10 h overnight with the 2,000-name pool. In all, 0 errors, no
  crash or hang, heap flat. Both crashes from the shakedown have repros and
  fixes in the fork's `esp32-mpexec-parallel` branch.
- 20 resets with jobs and traffic running (15 soft, 5 hard), all clean.
- Against stock under the same load: about 17× the job rate (6.6/s vs 0.4/s
  per kind), echo 390–404 vs 352 KB/s, and about 100 vs 2,058 heartbeat
  ticks over 50 ms per hour.
- A collection never waited more than 3.1 ms for the other core to reach a
  safepoint.

Limits that go with it:
- **You have to build your own firmware, or flash the fork's release.** The
  `esp32-mpexec-parallel` branch is on v1.29.0 only (`firmware/esp32/build.sh`
  builds it; images are on the fork's `v1.29.0-mpexec.3` release), and each
  MicroPython release needs a rebase. Its `gc_alloc()` fix is also fixed
  upstream (micropython#19918, merged 2026-11-18), so drop that commit when
  rebasing onto v1.30.0
  ([../issues/gc-split-heap-auto-lock.md](../issues/gc-split-heap-auto-lock.md)).
- **Only the P4 without a C6 is soaked.** WiFi through a C6 (`esp_hosted`)
  is untested. The classic ESP32 has had the 1 h common soak; the S3 is
  untested.
- **Jobs stay bytes in, bytes out**, as on rp2 (`rp2-core1-hazards.md`).
  `digest` jobs used the SHA hardware from core 0 for hours without trouble,
  but that is one peripheral, not a rule.
- **A job that interns an unbounded set of names slows every new string on
  both cores** (run-time qstr pools are scanned linearly). Keep generated names
  bounded.
- The heartbeat limits in the soak plan (≤ 25 ms, nothing over 50 ms) can't
  be met under flat-out echo on either build. Judge latency against stock under
  the same load instead.
