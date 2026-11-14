# ESP32: can mpexec get Python onto the second core?

**Written:** 2026-11-14. Port facts checked against MicroPython master that day.
**Plan / next steps:** [../todos/esp32-pinned-core.md](../todos/esp32-pinned-core.md)

## Short answer

Probably yes, on the dual-core chips (ESP32 such as the d1mini, S3, P4), with
custom firmware. It takes **two** firmware changes, not the one the DeepSeek
conversation described. Single-core chips (S2, C2, C3, C5, C6, H2) have nothing
to gain.

## What stock firmware does

From the esp32 port sources:

- `ports/esp32/mphalport.h`: `MP_TASK_COREID` is **1** on dual-core builds (0
  under `CONFIG_FREERTOS_UNICORE`). MicroPython's main task runs on core 1 so it
  stays clear of the WiFi/BLE tasks on core 0 (micropython#5489).
- `ports/esp32/mpthreadport.c`: `_thread` threads are created with
  `xTaskCreatePinnedToCore(..., MP_THREAD_PRIORITY, ..., MP_TASK_COREID)`, i.e.
  **already pinned to core 1**, the same core as the main task, at priority
  `ESP_TASK_PRIO_MIN + 1`. The DeepSeek chat said threads are created unpinned
  with `xTaskCreate`. That's wrong.
- `ports/esp32/mpconfigport.h`: `MICROPY_PY_THREAD_GIL (1)`, handing over the
  GIL every 32 VM jumps (`MICROPY_PY_THREAD_GIL_VM_DIVISOR`).

Python on stock firmware is held to one core twice over: by the pinning and by
the GIL. That's why `caps.py` reports esp32 as **timesliced**. A thread keeps
the loop responsive but adds no throughput.

## The two changes

1. **Pin the worker to core 0.** In `mp_thread_create_ex()`, pass
   `MP_TASK_COREID ^ 1` instead of `MP_TASK_COREID` (dual-core builds only).
   On its own this does nothing for Python code, because the GIL still makes
   the cores take turns. It would only help C code that releases the GIL
   (`MP_THREAD_GIL_EXIT()` / `MP_THREAD_GIL_ENTER()`), such as a native crypto
   module.
2. **Build without the GIL (`MICROPY_PY_THREAD_GIL=0`).** This is how rp2 runs,
   so MicroPython's core interpreter supports it: the GC and the qstr pool get
   their own mutexes. Nobody has proven it on the esp32 port. Any esp32 driver
   code (network, sockets, `machine` peripherals, the scheduler) that relied on
   the GIL to keep threads apart becomes a race risk if both cores call into it.

With both changes an ESP32 behaves like a Pico 2: the asyncio loop on core 1 and
one Python worker on core 0, really in parallel.

## ESP32-specific problems

- **Task watchdog.** By default the ESP-IDF task watchdog checks that core 0's
  idle task gets to run. A CPU-bound worker on core 0 starves it, and the board
  resets after about 5 s. Turn the check off in the board's sdkconfig
  (`CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0`), or have the worker sleep briefly
  (`vTaskDelay` / `sleep_ms(1)`) at its generator-job yield points.
- **WiFi shares core 0.** The WiFi, BLE and lwIP tasks run at much higher
  priority and preempt the worker. WiFi should stay healthy and jobs run slower.
  Measure both.
- **Garbage collection across cores** is the real unknown. The heap is shared,
  and a collection on one core has to account for live references on the other.
  rp2 shows the interpreter can do it; the esp32 port hasn't been exercised that
  way. Only a long soak test answers it.
- **Heap.** d1mini has about 146 KB of Python heap with WiFi up, and the
  worker's stack comes out of that.

## What it means for mpexec

- No library change is needed to *use* the core: the existing `ThreadBackend`
  would simply land on core 0.
- `caps.py` would read `sys.implementation._thread == "unsafe"` with two cores
  and report **parallel** automatically. A GIL-off build that forgot to repin
  the thread would read exactly the same while running both threads on core 1,
  so the patched firmware needs a marker (a frozen module, or an attribute the
  patch adds to `_thread`) for `probe()` to tell them apart.
- `lib/mpexec` should be frozen into the same image.

## Recommendation

Measure the Pico 2 first ([../todos/hardware-verification.md](../todos/hardware-verification.md)).
It's free, and it's the baseline a patched ESP32 should match. Then build the
d1mini firmware with pico2-boiler's freeze tool and run the soak test. That test
decides go or no-go.
