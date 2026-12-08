# ESP32 "mpexec parallel" firmware

MicroPython v1.29.0 for dual-core ESP32 chips, built **without the GIL** and with
`_thread` threads **pinned to core 0**. The main task stays on core 1. With
this build, mpexec's `ThreadBackend` runs Python on core 0 in parallel with
the asyncio loop, as it does on rp2. It is an experiment
(`docs/todos/esp32-pinned-core.md`), not a supported port. The how-to, and
which chips it's for, is `docs/boards/second-core.md`. This file is the
reference for what the firmware changes.

Prebuilt images for both boards are attached to the fork's
[`v1.29.0-mpexec.3`](https://github.com/the-outhouse/micropython/releases/tag/v1.29.0-mpexec.3) release.
The fork's `develop-1.29` (`v1.29.0` with every fix it carries merged in)
has the same esp32 change; its releases are `v1.29.0-outhouse.N`.

The change is to MicroPython's `esp32` port, which covers every chip.
Each board gets an `MPEXEC` variant. There are two so far: the ESP32-P4
(`ESP32_GENERIC_P4`, `PRE_REV3_MPEXEC`, the default) and the classic ESP32.

```shell
mpfreezer build firmware/esp32/ESP32_GENERIC_P4-PRE_REV3_MPEXEC.yaml   # ~10 min cold
esptool --port /dev/ttyACM0 --baud 460800 write-flash 0x2000 firmware/esp32/build/ESP32_GENERIC_P4-PRE_REV3_MPEXEC-v1.29.0-outhouse.1.bin
```

[mpfreezer](https://pypi.org/project/mpfreezer/) builds a spec in podman or
docker, picking the esp-idf image MicroPython pins at that ref, and prints the
flash command and the banner's length. Each spec here builds the fork at
`v1.29.0-outhouse.1`; `--ref` builds another branch, tag or commit of it, and
`--repo ~/code/micropython` a local clone (an unpushed branch).

The same source also builds for the classic dual-core ESP32 (tested on a D1
mini ESP32, ESP32-D0WD-V3, 2026-11-18). There core 0 also runs the WiFi
stack, so it is the worst case, not the target:

```shell
mpfreezer build firmware/esp32/ESP32_GENERIC-MPEXEC.yaml
esptool --port /dev/ttyUSB0 erase-flash      # first time only: wipes the filesystem
esptool --port /dev/ttyUSB0 --baud 460800 write-flash 0x1000 firmware/esp32/build/ESP32_GENERIC-MPEXEC-v1.29.0-outhouse.1.bin
```

Flashing without an erase keeps the filesystem, including a deployed
`/lib/mpexec`. To go back to stock, flash the board's image from `stock/` at
the same offset. Each is from micropython.org:

| Image | Chip | Offset | sha256 |
|---|---|---|---|
| `ESP32_GENERIC_P4-PRE_REV3-20260824-v1.29.0.bin` | P4, pre-rev3 | 0x2000 | `59812e68…876d6cc5` |
| `ESP32_GENERIC-20260824-v1.29.0.bin` | classic ESP32 | 0x1000 | `e67ad601…bd95f6` |
| `ESP32_GENERIC_C5-20260824-v1.29.0.bin` | C5 (single core, stock only) | 0x2000 | `24a9d43e…bdc77d0` |

## What the branch changes

The source is the `esp32-mpexec-parallel` branch of
[the-outhouse/micropython](https://github.com/the-outhouse/micropython),
merged into `mpexec-v1.29` and, since 2026-12-08, `develop-1.29`, which the
specs here build. Built from `mpexec-v1.29` (`fb3c5ba0c`, the release),
both variants pass
(2026-11-25): `probe()` reads `parallel`, and `parallel-check.py`
gives 1.99× / 1.90× on the P4 and 1.38× / 1.71× on the D1 mini.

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
  meanwhile. Giving that lock back would then wake a deleted task and panic
  (`xTaskRemoveFromEventList`, NULL+4).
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
  On Xtensa (classic ESP32, S3) a caller's registers can still sit in the
  register windows instead of on the stack. So `gc_helper_get_regs_and_sp()`
  (RISC-V gets it from `gchelper_rv32i.s`) calls the HAL's
  `xthal_window_spill()` from a `noinline` function, which puts them on the
  stack, where the whole-stack scan finds them. (Nesting calls the way
  `gc_collect_inner()` does isn't reliable: GCC inlined and folded the
  recursion down to three real calls.)
- `py/gc.c` `gc_alloc()`: with `MICROPY_GC_SPLIT_HEAP_AUTO`, adding a heap
  area and the search after it now run with the GC lock held. Upstream they
  ran unlocked and then unlocked a lock they didn't hold, which let two threads
  take the same block (`tests/ad-hoc/grow-race.py`). Fixed the same way
  upstream in micropython#19918 (merged 2026-11-18, after the v1.30.0-preview.298
  nightly): drop this hunk when rebasing onto a version that has it.
- `mpthreadport.c`, `mpconfigport.h`, `modesp32.c`: `esp32.gc_stop_stats([reset])`
  times each stop-the-world, per core that started the collection. "wait" is
  until every other thread is at a safepoint, "stop" is until they resume. It
  returns `((n, waits_over_10ms, wait_max_us, wait_sum_us, stop_max_us,
  stop_sum_us), …)`, core 0 first. `long-soak.py` reports it each minute.
- `boards/ESP32_GENERIC_P4/mpconfigvariant_PRE_REV3_MPEXEC.cmake`: the
  variant. It is pre-rev3 silicon (the Olimex ESP32-P4-DevKit is v1.3) with
  `MICROPY_PY_THREAD_GIL=0` and `MP_THREAD_COREID=0`. It keeps
  `PRE_REV3`'s board name and appends `, mpexec` to the MCU name, as rp2
  does, so `os.uname().machine` is stock plus the marker: `Generic ESP32P4
  with pre revision 3 chip with ESP32-P4, mpexec`. That marker is what
  `caps.py` checks to report `parallel`. A rev-3 variant would be the same
  file with `sdkconfig.p4_pre_rev3` left out.
- `boards/ESP32_GENERIC/mpconfigvariant_MPEXEC.cmake`: the same for the
  classic ESP32: `Generic ESP32 module with ESP32, mpexec`. Keeping the stock
  board name holds the friendly banner at 126 bytes on a release tag, under
  the 130 that set off the D1 mini's CP2102 replay
  ([esp32-repl-hang.md](../../docs/todos/esp32-repl-hang.md)). Builds up
  to `v1.29.0-mpexec.2` put `mpexec parallel` in the board name instead;
  `caps.py` still recognises them.

The IDLE-task watchdog is not a problem: stock `sdkconfig.base` already sets
`CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU0=n`.

## Build gotchas

- The `espressif/idf:v5.5.2` image ships `idf-component-manager` 2.4.2,
  which fails on esp_hosted 2.7.0's manifest with `Missing required kconfig
  option after retry`. mpfreezer upgrades it before building (the old
  `build.sh` did the same).
- A failed configure leaves `ports/esp32/managed_components/` and a
  rewritten `lockfiles/dependencies.lock.esp32p4` in the checkout. mpfreezer
  restores tracked files in its cached worktree before each build, so the
  next build isn't `-dirty`; if `managed_components/` is the trouble, `mpfreezer
  cache prune --all` starts over.
