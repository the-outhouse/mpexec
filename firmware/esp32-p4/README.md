# ESP32-P4 "mpexec parallel" firmware

MicroPython v1.29.0 for the ESP32-P4, built **without the GIL** and with
`_thread` threads **pinned to core 0**. The main task stays on core 1. With
this build, mpexec's `ThreadBackend` runs Python on core 0 in parallel with
the asyncio loop, as it does on rp2. It is an experiment
(`docs/todos/esp32-pinned-core.md`), not a supported port.

```shell
firmware/esp32-p4/build.sh     # podman + espressif/idf:v5.5.2, ~10 min cold
esptool --port /dev/ttyACM0 --baud 460800 write-flash 0x2000 firmware/esp32-p4/build/firmware.bin
```

Flashing at 0x2000 without an erase keeps the filesystem, including a
deployed `/lib/mpexec`. To go back to stock, flash
`stock/ESP32_GENERIC_P4-PRE_REV3-20260824-v1.29.0.bin` (from
micropython.org, sha256 `59812e68…876d6cc5`) the same way.

## What the patch changes (`mpexec-parallel.patch`)

All of it is opt-in. A build without the new variant behaves exactly as stock.

- `mpconfigport.h`: `MICROPY_PY_THREAD_GIL` becomes overridable (`#ifndef`).
- `mpthreadport.c`: new `MP_THREAD_COREID` (defaults to `MP_TASK_COREID`)
  sets the core that `_thread` tasks are pinned to.
- `mpthreadport.[ch]`: a recursive mutex type and functions. The core GC
  needs one once the GIL is off, and the esp32 port didn't have it. It is a
  spinning lock like rp2's: an owner word taken with
  `esp_cpu_compare_and_set()` plus a count, yielding while it waits. A
  FreeRTOS recursive mutex made every allocation ~8 µs slower
  (`docs/todos/esp32-gc-lock.md`).
- `mpthreadport.c` `mp_thread_deinit()`: on soft reset, take the qstr and GC
  locks, delete the worker tasks, wait 2 ticks, then **re-create** the locks
  instead of giving them back. A task running on the other core isn't deleted
  straight away. It runs on until that core yields, and can block on a lock
  meanwhile. Giving that lock back then wakes a deleted task, which panicked
  the first version of the patch (`xTaskRemoveFromEventList`, NULL+4).
- `py/mpconfig.h`, `py/gc.c`: two hooks around the mark phase,
  `MICROPY_GC_HOOK_COLLECT_START()` (GC lock held, nothing marked yet) and
  `MICROPY_GC_HOOK_MARK_DONE()` (before finalisers and the sweep). Both are
  empty by default.
- `py/mpthread.h`, `py/vm.c`, `py/mpstate.h`, `py/runtime.h`,
  `mpconfigport.h`, `mpthread[port].[ch]`: a cooperative stop-the-world for
  the mark phase. Without it, the collector scanned the worker's stack while
  the worker ran, and missed objects held only in registers
  (`docs/todos/esp32-long-soak.md`, "First crash"). A no-GIL port may now
  define `MP_THREAD_GIL_EXIT/ENTER` (here: leave/re-enter the heap, saving
  `s0`–`s11` on EXIT) and `MP_THREAD_GC_SAFEPOINT()`, which the VM calls at its
  periodic check. The collector waits until every other thread is parked or
  in such a safe region. Interrupts stay on.
- `py/gc.c` `gc_alloc()`: with `MICROPY_GC_SPLIT_HEAP_AUTO`, adding a heap
  area and the search after it now run with the GC lock held. Upstream they
  ran unlocked and then unlocked a lock they didn't hold, which let two threads
  take the same block (`tests/ad-hoc/grow-race.py`).
- `mpthreadport.c`, `mpconfigport.h`, `modesp32.c`: `esp32.gc_stop_stats([reset])`
  times each stop-the-world, per core that started the collection. "wait" is
  until every other thread is at a safepoint, "stop" is until they resume. It
  returns `((n, waits_over_10ms, wait_max_us, wait_sum_us, stop_max_us,
  stop_sum_us), …)`, core 0 first. `long-soak.py` reports it each minute.
- `boards/ESP32_GENERIC_P4/mpconfigvariant_PRE_REV3_MPEXEC.cmake`: the
  variant. It is pre-rev3 silicon (the Olimex ESP32-P4-DevKit is v1.3) with
  `MICROPY_PY_THREAD_GIL=0` and `MP_THREAD_COREID=0`. Its board name includes
  `mpexec parallel`, so `os.uname().machine` shows which build is on the
  board. A rev-3 variant would be the same file with `sdkconfig.p4_pre_rev3`
  left out.

The IDLE-task watchdog is not a problem: stock `sdkconfig.base` already sets
`CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0=n`.

## Build gotchas

- The `espressif/idf:v5.5.2` image ships `idf-component-manager` 2.4.2,
  which fails on esp_hosted 2.7.0's manifest with `Missing required kconfig
  option after retry`. `build.sh` upgrades it to the latest 2.x first.
- Run `make submodules` without `BOARD=`, as MicroPython's CI does.
- A failed configure leaves `ports/esp32/managed_components/` and a
  rewritten `lockfiles/dependencies.lock.esp32p4` in the checkout. Restore
  the lockfile (`git checkout`) and delete that directory before retrying, or
  delete `build/` and start over.
