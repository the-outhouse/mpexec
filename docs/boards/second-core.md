# Giving an ESP32 the second core

Stock MicroPython on a dual-core ESP32 keeps Python on one core: `_thread`
tasks are pinned to the main task's core, and the GIL makes them take turns.
mpexec then reads the board as `timesliced`. The `mpexec parallel` firmware
changes both, so the worker runs Python on core 0 while the asyncio loop
runs on core 1, the way rp2 works.

Status: **experimental, opt-in**. It passed a 10 h soak on the ESP32-P4 and
the GC race check on a classic ESP32 (D1 mini). See [README.md](README.md) for
the results and [../todos/esp32-pinned-core.md](../todos/esp32-pinned-core.md)
for the decision.

## Which chips it's for

| Chip | Cores | Worth it? |
|---|---|---|
| ESP32-P4 | 2× RISC-V | **Yes, the target.** Built and soaked (`PRE_REV3` silicon, Ethernet). With a C6 coprocessor for the radio, core 0 would be quieter still (untested). |
| ESP32 (classic: D1 mini, DevKitC, …) | 2× Xtensa | Yes, though core 0 also runs WiFi and BLE, so the worker gets less of it. Built and checked. |
| ESP32-S3 | 2× Xtensa | Should work, with the same Xtensa code as the classic ESP32. Not built yet. |
| S2, C2, C3, C5, C6, H2 | 1 | No. There's no second core. Stock is already the right build, and mpexec reads it as `timesliced`. |

## What the firmware changes

The `esp32-mpexec-parallel` branch of
[the-outhouse/micropython](https://github.com/the-outhouse/micropython), on
MicroPython v1.29.0, merged into the fork's `develop-1.29` (every fix the
fork carries; releases `v1.29.0-outhouse.N`), which the specs in
`firmware/esp32/` build. A build without one of its variants behaves exactly
as stock.

1. **Builds without the GIL** (`MICROPY_PY_THREAD_GIL=0`), and pins `_thread`
   tasks to core 0 (`MP_THREAD_COREID=0`).
2. **Adds a cheap recursive lock** for the GC and the qstr pool, which need
   one once the GIL is gone.
3. **Stops the world for the GC's mark phase.** The collector waits until the
   other thread is at a safepoint, so objects held only in its registers
   aren't freed under it. On Xtensa, the register windows are spilled to the
   stack first.
4. **Fixes a heap-growth race**, and a soft reset that panicked with the
   worker running.
5. **Marks the build `, mpexec` after the MCU name**, as rp2 does
   (`Generic ESP32 module with ESP32, mpexec`). `caps.py` reads that marker
   from `os.uname().machine`. Without it, a no-GIL esp32 build still reads
   as `timesliced`.

The full list, and why each change is there, is in
`firmware/esp32/README.md`.

## Build and flash a supported board

Prebuilt images for the ESP32-P4 (`PRE_REV3`) and the classic ESP32 are
attached to the fork's [`v1.29.0-mpexec.3`](https://github.com/the-outhouse/micropython/releases/tag/v1.29.0-mpexec.3) release; flash
one as below in place of the built file. To build, you need
[mpfreezer](https://pypi.org/project/mpfreezer/) and podman or docker. The
first build takes about 10 minutes; mpfreezer prints the flash command.

```shell
# ESP32-P4, pre-rev3 silicon (the Olimex DevKit is v1.3)
mpfreezer build firmware/esp32/ESP32_GENERIC_P4-PRE_REV3_MPEXEC.yaml
esptool --port /dev/ttyACM0 --baud 460800 write-flash 0x2000 firmware/esp32/build/ESP32_GENERIC_P4-PRE_REV3_MPEXEC-v1.29.0-outhouse.1.bin

# Classic ESP32
mpfreezer build firmware/esp32/ESP32_GENERIC-MPEXEC.yaml
esptool --port /dev/ttyUSB0 --baud 460800 write-flash 0x1000 firmware/esp32/build/ESP32_GENERIC-MPEXEC-v1.29.0-outhouse.1.bin
```

Flashing without an erase keeps the filesystem, so `/lib/mpexec` and
`/wifi.json` stay. To go back to stock, flash the stock image from
`firmware/<chip>/stock/` at the same offset.

Then check it:
1. `probe-caps.py` should show `pinned=True` and `threading='parallel'`.
2. Run steps 3 to 5 of [testing.md](testing.md).

## Adding a board

A board is a variant file in the MicroPython tree. Copy the classic ESP32's
variant, `ports/esp32/boards/ESP32_GENERIC/mpconfigvariant_MPEXEC.cmake`:

```cmake
list(APPEND MICROPY_DEF_BOARD
    MICROPY_HW_MCU_NAME="ESP32, mpexec"
    MICROPY_PY_THREAD_GIL=0
    MP_THREAD_COREID=0
)
```

Put it in the board's directory, for example
`boards/ESP32_GENERIC_S3/mpconfigvariant_MPEXEC.cmake`, with the board's own
MCU name (from its `mpconfigboard.h`) followed by `, mpexec`. **Keep the
`, mpexec` marker**, or `caps.py` won't trust the build. Leave the board name
stock: a longer banner can set off a CP2102 board's replay
([../todos/esp32-repl-hang.md](../todos/esp32-repl-hang.md)). If the board
already has variants, start from one, as the P4's `PRE_REV3_MPEXEC` starts
from `PRE_REV3` and keeps its board name. Then:

1. Make the change on the `esp32-mpexec-parallel` branch in a clone of the
   fork, and commit it. Commit only source files: the new variant file and
   anything under `ports/` or `py/` you changed, not `managed_components/`
   or a rewritten `lockfiles/` entry, which a failed configure can leave
   behind.
2. Build it before pushing, from the clone:
   `mpfreezer build firmware/esp32/ESP32_GENERIC-MPEXEC.yaml --repo ~/code/micropython --ref esp32-mpexec-parallel --board <board> --out firmware/esp32/build/<board>-MPEXEC.bin`.
   mpfreezer's cache is only a build cache; edits made in its worktrees are
   thrown away on the next build.
3. Push the branch, merge it into the fork's `develop-1.29`, and add a spec
   for the board to `firmware/esp32/`.

A new CPU architecture would also need a `gc_helper_get_regs_and_sp()` that
gets every register the caller might hold onto the stack. RISC-V and Xtensa
are covered.

## Freezing the Outhouse Framework into it

The Outhouse Framework's freeze command builds its own firmware, through
mpfreezer. For a second-core board its spec builds the fork
(`micropython_repo:`) at a `v1.29.0-outhouse.N` release with the board's
`MPEXEC` variant, as `firmware/esp32/`'s specs do, which keeps the `, mpexec`
marker in `MICROPY_HW_MCU_NAME`. mpexec itself doesn't need
freezing ([../todos/tooling.md](../todos/tooling.md)).

## Rules for jobs on these builds

The same rules as on rp2: jobs are bytes in, bytes out. They must not touch
sockets, `machine` peripherals or flash, because the drivers were written
for the GIL and stay on the loop's core. On a classic ESP32 or an S3, WiFi
preempts the worker on core 0, so jobs run slower than the speed-up numbers
suggest while the radio is busy.
