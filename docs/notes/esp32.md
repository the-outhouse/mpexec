# ESP32: can mpexec get Python onto the second core?

**Written:** 2026-11-14. Port facts checked against MicroPython master that day.
**Plan / next steps:** [../todos/esp32-pinned-core.md](../todos/esp32-pinned-core.md)

## Short answer

Probably yes, on the dual-core chips (ESP32 such as the d1mini, S3, P4), with
custom firmware. It takes **two** firmware changes. Single-core chips (S2, C2, C3, C5, C6, H2) have nothing
to gain. The **ESP32-P4** is the target (see below). The d1mini is a curiosity.

## What stock firmware does

From the esp32 port sources:

- `ports/esp32/mphalport.h`: `MP_TASK_COREID` is **1** on dual-core builds (0
  under `CONFIG_FREERTOS_UNICORE`). MicroPython's main task runs on core 1 so it
  stays clear of the WiFi/BLE tasks on core 0 (micropython#5489).
- `ports/esp32/mpthreadport.c`: `_thread` threads are created with
  `xTaskCreatePinnedToCore(..., MP_THREAD_PRIORITY, ..., MP_TASK_COREID)`, i.e.
  **already pinned to core 1**, the same core as the main task, at priority
  `ESP_TASK_PRIO_MIN + 1`.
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

- **Task watchdog: already handled.** ESP-IDF's task watchdog normally checks
  that core 0's idle task gets to run, which a CPU-bound worker would starve.
  MicroPython's `boards/sdkconfig.base` already turns that check off
  (`CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0=n`).
- **WiFi shares core 0.** The WiFi, BLE and lwIP tasks run at much higher
  priority and preempt the worker. WiFi should stay healthy and jobs run slower.
  Measure both.
- **Garbage collection across cores** is the real unknown. The heap is shared,
  and a collection on one core has to account for live references on the other.
  rp2 shows the interpreter can do it; the esp32 port hasn't been exercised that
  way. Only a long soak test answers it.
- **Heap.** d1mini has about 146 KB of Python heap with WiFi up, and the
  worker's stack comes out of that.

## ESP32-P4: the target chip

Some P4 boards have no radio of their own. An ESP32-C6 next to the P4 does
WiFi and BLE, connected over SDIO through Espressif's `esp_hosted`.
MicroPython ships `ESP32_GENERIC_P4` firmware with "C6 WiFi/BLE" variants for
these (stable from v1.29). P4 silicon before revision 3.0 (part numbers
without an `X` suffix) needs the `PRE_REV3` variants instead (`PRE_REV3`,
`PRE_REV3_C6_WIFI`, `PRE_REV3_C5_WIFI`). The boot log's `chip revision:` line
says which one a board has. Why it's the better target (the core-0 point needs a C6
board, which hasn't been run; the Olimex P4 has Ethernet and no radio):

- **Core 0 is much quieter.** The WiFi/BLE driver tasks that would preempt a
  core-0 worker on a d1mini run on the C6 instead. lwIP and the `esp_hosted`
  transport task still run on the P4, so the worker shares the core with
  network traffic, but not with the radio itself.
- **Faster.** Two RISC-V cores at up to 400 MHz, versus 240 MHz on the ESP32
  and 150 MHz on the RP2350.
- **More memory.** P4 boards usually have many MB of PSRAM, versus the
  d1mini's ~146 KB of Python heap with WiFi up.

What it doesn't change:

- **Stock firmware is still timesliced.** Pinning and the GIL have nothing to
  do with the radio, so both firmware changes above are still needed.
- **A bigger heap means longer GC stalls, unless jobs stay allocation-free.**
  On both Picos a collection's length grew with the live data, and an
  allocating core-1 job stalled the loop for the whole collection
  ([../todos/hardware-verification.md](../todos/hardware-verification.md)).
  PSRAM is slower than internal RAM, so a program keeping a lot alive on a
  multi-MB heap could see far longer stalls than the Picos' 20–30 ms. Run
  `tests/ad-hoc/gc-stall.py` on stock firmware first. Those numbers apply
  unchanged once the worker moves to core 0.
- **The task watchdog problem is the same.**

`caps.py` detail: on esp32, `os.uname().machine` is `"<board> with <mcu>"`,
and a P4 board name can mention the C6 coprocessor. `_esp32_cores()` reads
only the MCU after the last " with ", so the C6 doesn't make the P4 look
single-core. On an Olimex ESP32-P4-DevKit (pre-rev3, no C6) it is
`"Generic ESP32P4 with pre revision 3 chip with ESP32-P4"`, two `" with "`s,
which the last-split handles.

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

Both Picos are measured ([../todos/hardware-verification.md](../todos/hardware-verification.md)),
and they're the baseline a patched ESP32 should match. A patched P4 build
(`firmware/esp32/`) now runs allocation-free Python on both cores at 1.99×,
but allocation is serialised behind a costly GC mutex. See
[../todos/esp32-pinned-core.md](../todos/esp32-pinned-core.md#results-on-the-olimex-esp32-p4-devkit-2026-11-15).
The hours-long soak still decides go or no-go. The d1mini can follow
as a curiosity, because sharing core 0 with the radio is the worst case.
