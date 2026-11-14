# Custom esp32 firmware: Python on both cores

**Status:** idea (captured 2026-11-14; port facts checked against MicroPython
master the same day). Target board: ESP32-P4 + C6 (decided 2026-11-15); d1mini
is a curiosity.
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

- **Task watchdog on core 0.** By default the IDF task WDT watches IDLE0. A
  CPU-bound worker at priority above idle starves it, and the WDT fires after
  ~5 s. Either disable `CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0` in the board's
  sdkconfig, or have the worker `vTaskDelay`/`sleep_ms(1)` periodically (e.g. at
  generator-job yields).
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
