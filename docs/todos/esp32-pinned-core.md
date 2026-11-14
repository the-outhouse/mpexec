# Custom esp32 firmware: Python on both cores

**Status:** idea (captured 2026-11-14; port facts checked against MicroPython
master the same day)
**Background:** [../notes/esp32.md](../notes/esp32.md)
**Relates to:** `../pico2-boiler/docs/todos/freeze-tool.md` (it already builds
custom esp32 firmware for d1mini), [hardware-verification.md](hardware-verification.md)

## What the stock port does (verified in source)

- `ports/esp32/mphalport.h`: `MP_TASK_COREID` is **1** on dual-core chips (0 on
  `CONFIG_FREERTOS_UNICORE`). MicroPython was moved to core 1 to keep away from
  the WiFi/BLE tasks on core 0 (micropython#5489).
- `ports/esp32/mpthreadport.c`: `_thread` threads are created with
  `xTaskCreatePinnedToCore(..., MP_THREAD_PRIORITY, ..., MP_TASK_COREID)`, i.e.
  **already pinned, to the same core as the main task**, at priority
  `ESP_TASK_PRIO_MIN + 1`. (The DeepSeek chat said they're created unpinned via
  `xTaskCreate`. That's wrong.)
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
  stack comes out of that budget.
- **Chips.** ESP32, S3 and P4 are dual-core. S2, C2, C3, C5, C6 and H2 are
  single-core, so there is nothing to gain on those.

## mpexec side

`caps.py` would see `sys.implementation._thread == "unsafe"` and `cores == 2`
and report **parallel** automatically. But it would say the same for a GIL-off
build that *didn't* repin the thread. The firmware needs a marker (a frozen
`mpexec_firmware` module, or a `_thread` attribute added by the patch) so
`probe()` can tell the two apart. Freeze `lib/mpexec` into the same image.

## Suggested order

1. Patch both changes and disable the IDLE0 WDT check; build for d1mini with
   pico2-boiler's freeze tool.
2. Run `tests/ad-hoc/probe-caps.py` and `src/main.py`. Expect thread-backend lag
   near zero *and* job time unaffected by loop load.
3. Soak test: allocation-heavy jobs on both cores with WiFi traffic, for hours.
   This is the real go/no-go.
4. Only then add the firmware marker to `caps.py`.
