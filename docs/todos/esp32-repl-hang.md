# D1 mini's CP2102 link replays data under mpremote

**Status:** DONE 2026-11-27. `run_adhoc` runs mpremote through
`tests/mpremote_drain.py` (0 hangs in 20 rounds, against 8 without), and
from `v1.29.0-mpexec.3` the classic ESP32 banner is 126 bytes, so plain
mpremote gets through too (0 hangs in 40 rounds). Still open: whether the CP2102 or the `cp210x` driver is at fault, and an
upstream report. Not a firmware bug: the CP2102 USB-serial link (or
Linux's `cp210x` driver) replays data when **more than 130 bytes arrive
while the port is closed**.
mpremote closes the port right after its final Ctrl-B, and the friendly
banner the board prints back is 109 bytes on stock but 129 (`.1`) or 135
(`.2`) on the classic ESP32 `MPEXEC` builds, so these builds cross the line.
**Board:** D1 mini (ESP32-D0WD-V3, CP2102 `10c4:ea60`), Linux 7.3.3 (Fedora 44)
**Relates to:** [../boards/second-core.md](../boards/second-core.md),
`tests/ad-hoc/repl-hang.py` + `repl-hang-host.py`

## What happens

Every few `mpremote exec` commands, mpremote times out with
`could not enter raw repl`. As soon as the port opens, it delivers the tail
of something the board sent earlier (`on.\r\n>>> `, `>RL-B to exit\r\n`) over
and over at 540–870 KB/s, mixed in with whatever is real. mpremote can get
through while the real bytes still stand out, but soon the replay swamps
them.

- **The board is fine.** It answers input during the flood (`print(1+1)` gets
  `2`), and `machine.WDT` panics (`repl-hang --wdt`) show both CPUs idle.
- **The ESP32 isn't sending it.** The rate is ~50× what 115200 baud carries,
  and it doesn't stop with the ESP32 held in reset (1.9 MB in 3 s).
- **A reset clears it.** The boot output (~3 KB of new data) ends the loop.
  The smaller replies don't.

## The threshold

The board prints N bytes 0.5 s after the host closes the port, the host
reopens it 1 s later, then sends Ctrl-C:

| N bytes sent while closed | On reopen (1.5 s) | After Ctrl-C (1 s) |
|---|---|---|
| ≤ 130 | 0 (dropped, normal) | 12 (`\r\n>>> ` echo) |
| 131 | ~62 KB | ~540 KB |
| 136 | ~412 KB | ~540 KB |
| 192 | ~1.3 MB | ~540 KB |

It's the same on stock v1.29.0 and on `v1.29.0-mpexec.2`, and on both of the
laptop's root USB ports (no hub). The firmware only matters through the
banner's length:

| Firmware | Friendly banner after Ctrl-B | `repl-hang`, 20 rounds |
|---|---|---|
| stock v1.29.0 | 109 bytes | 0 hangs |
| `v1.29.0-mpexec.1` (`fb3c5ba0ca on ...`) | 129 bytes + the bytes around it | 7 / 10 |
| `v1.29.0-mpexec.2` | 135 bytes | 3–11 |
| `v1.29.0-mpexec.3` (stock board name, `, mpexec` after the MCU) | 126 bytes | 0 (thread), 0 (`--no-thread`) |

Where the bytes come from (`shared/runtime/pyexec.c`, after Ctrl-B):
`MicroPython <git describe> on <date>; <board> with <mcu>`, then the help
line and `>>> `. Against stock, `.2` added 9 bytes in the tag
(`v1.29.0-mpexec.2`) and 17 in the board name (`Generic ESP32 module,
mpexec parallel`). From `.3` the esp32 builds mark themselves the way rp2
does: the stock board name, with `, mpexec` after the MCU name
(`Generic ESP32 module with ESP32, mpexec`), 8 bytes. The tag stays: it
names the release. A local build's longer `git describe` (`-dirty`,
`-12-gHASH`) still goes over 130, as it would on stock.

The P4 is unaffected: its console is the chip's own USB-JTAG (`cdc_acm`), with
no CP2102. rp2 boards use native USB too.

Not yet known: whether the CP2102 itself or the `cp210x` driver repeats the
data. No matching report was found upstream. The closest are other `cp210x`
reopen quirks (auto-RTS with auto-CTS, CP2102s that ignore event-insertion
mode).

## The fix

`tests/mpremote_drain.py` runs mpremote with `SerialTransport.close()`
patched to read the port until the board has been quiet for 50 ms (at most
1 s) before closing it. The banner arrives while the port is still open, so
nothing reaches the closed port. `tests/run_adhoc.py` runs every mpremote
call through it. On a CP210x port, `run_adhoc` also checks for a replay left
by something else (plain mpremote, a host driver) before each call. If it
finds one, it hard-resets the board through RTS and holds the port open
through the boot. The boot output arriving on an open port clears the
replay. Arriving on a closed one, it would start a new replay.

| D1 mini, `v1.29.0-mpexec.2` | `repl-hang`, 20 rounds |
|---|---|
| plain mpremote | 8 hangs |
| `--drain` (through `mpremote_drain.py`) | 0 hangs |

On `v1.29.0-mpexec.3` plain mpremote gets 0 hangs in 20 rounds, both with
and without the thread, and `probe-caps` reads `threading='parallel'`,
`firmware='mpexec'` with `parallel-check` unchanged (1.38× / 1.71×).

`probe-caps` plus `parallel-check` through `run_adhoc`, 5 rounds: all clean,
with no resets after the first (which cleared an earlier run's replay).

Not covered: host drivers that call `mpremote` themselves
(`long-soak-host.py`, `rp2-core1-hazards-host.py` and the others) and plain
`mpremote` on the command line. On a CP2102 board those still hit it, and
the next `run_adhoc` call clears it. From `.3` the banner on a release tag
is under 130 bytes, so plain mpremote gets through, but anything else
printed while the port is closed sets it off too, and so does a local
build's banner.

## Next steps

1. Run the threshold test from another machine or kernel to tell the chip
   from the driver (it should become an ad-hoc script). If it's the driver,
   report it to `linux-usb` with the threshold table, as
   `docs/issues/cp210x-closed-port-replay.md`.
2. If a host driver is needed on the D1 mini, have it run mpremote through
   `mpremote_drain.py` too.
