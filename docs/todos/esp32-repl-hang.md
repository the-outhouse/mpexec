# Classic ESP32 mpexec build stops answering mpremote

**Status:** OPEN (found 2026-11-27). Not diagnosed. Classic ESP32 `MPEXEC`
variant only, `v1.29.0-mpexec.1` and `.2`.
**Board:** D1 mini (ESP32-D0WD-V3, CP2102 USB-serial)
**Relates to:** [esp32-pinned-core.md](esp32-pinned-core.md),
[../boards/second-core.md](../boards/second-core.md),
`tests/ad-hoc/repl-hang.py` + `repl-hang-host.py`

## What happens

On the classic ESP32 `mpexec parallel` build, a run of short `mpremote exec`
commands leaves the board hung every few commands. Either the command itself
or the next one times out. The hung board prints nothing and ignores Ctrl-C
on the REPL UART. Only a hard reset (EN) brings it back, and it then boots
normally. A thread isn't needed: the same job on the main thread hangs as
often.

In practice, ad-hoc runs on the D1 mini fail at random. `run_adhoc`'s file
sync, or the script after it, times out with `could not enter raw repl`.
Long single runs (the 1 h soak, `parallel-check`) aren't affected once they
start.

## Measured

`python tests/run_adhoc.py -d PORT --no-sync repl-hang [--no-thread]`. Each
round is a job in one `mpremote exec`, then `print('ok')` in the next.

| Board, firmware | Job on a thread | Job on the main thread |
|---|---|---|
| D1 mini, `v1.29.0-mpexec.2` | 3 / 20, 2 / 10 | 11 / 20, 7 / 20, 1 / 10 |
| D1 mini, `v1.29.0-mpexec.1` | 7 / 10 | |
| D1 mini, stock v1.29.0 | 0 / 20 | 0 / 20 |
| ESP32-P4, `v1.29.0-mpexec.2` | 0 / 20, 0 / 10 | |

The hang comes from the firmware, not the board or its CP2102 link, because
stock firmware on the same board, cable and port never hung. The P4 is
unaffected, but it differs in several ways at once: RISC-V rather than Xtensa
(the safepoint code spills Xtensa register windows), no WiFi on core 0, and a
USB-JTAG console rather than a UART.

## Suspects

None of these are verified.

- **Soft reset.** Each `mpremote exec` enters the raw REPL with a soft
  reset, so every round runs `mp_thread_deinit()` and the heap teardown. The
  branch changes both (the soft-reset panic fix, the stop-the-world state set
  up in `mp_thread_init()`). Since no thread is needed, the GIL-off paths that
  run on the main task alone are the place to look: `MP_THREAD_GIL_EXIT` and
  `ENTER` as safe regions, and the GC pause hooks on every collection.
- **A deadlock rather than a crash.** Silence without a panic message, and
  Ctrl-C not working, suggest `mp_task` blocked in C on a lock (the GC lock,
  `thread_mutex`, a `gc_sem`) rather than a fault. A fault would print a
  backtrace and reboot.
- **Xtensa only.** If the register spill or the `s0-s11` save in the safe
  regions is wrong on Xtensa, the P4 would never see it.

## Next steps

1. **Get a backtrace from the hung task.** Turn on the task watchdog for
   `mp_task`'s core (`CONFIG_ESP_TASK_WDT_CHECK_IDLE_TASK_CPU1`) in a test
   build, so a stuck `mp_task` panics and prints where it's blocked.
2. **Narrow the trigger.** Loop `mpremote soft-reset` alone, and plain
   `exec` without the raw-REPL soft reset (`mpremote resume exec ...`), to see
   whether soft reset is the trigger.
3. **Split the variant.** Build the same branch with `MICROPY_PY_THREAD_GIL=1`
   (pinning only), and with the GIL off but `MP_THREAD_COREID=1`, and run
   `repl-hang` on each.
4. Once fixed, add it to `esp32-mpexec-parallel`, rerun `repl-hang` on the
   D1 mini and the P4, and note it in the next release.
