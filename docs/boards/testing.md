# Testing a new board

The same steps on every board, so its row in [README.md](README.md) compares
with the others. Allow about 2 hours per firmware, most of it the soak.

## 0. Before you start

- Host tools: `pip install -r requirements.txt` gives `mpremote`, `esptool` and
  `mpy-cross` (run from this repo's `.venv`).
- **Keep the stock image.** Download the board's stock firmware from
  micropython.org, put it in `firmware/<chip>/stock/` and note its sha256 in
  the board's notes. That's the baseline, and how you go back.
- **WiFi boards** read `/wifi.json` (`{"ssid": ..., "key": ...}`). Keep the
  real one at `~/.config/mpexec/wifi.json` (`chmod 600`), never in the repo,
  and copy it on:
  `mpremote connect PORT cp ~/.config/mpexec/wifi.json :wifi.json`.
  Ethernet boards need a cable in. `long-soak.py`'s `lan_up()` knows the
  WIZnet EVB-Pico boards (`WIZNET6K` or `WIZNET5K`) and the Olimex P4. For a
  WIZnet board, check the chip printed on it before flashing: the W5100S build
  hangs on a W5500. A new Ethernet board needs its pins
  added there.
- Find the port: `ls /dev/ttyACM* /dev/ttyUSB*`. Boards with a USB-serial chip,
  like the D1 mini, show up as `ttyUSB`.

## 1. Flash stock firmware

Use the offset from the board's micropython.org download page. It's 0x1000 for
the classic ESP32 and 0x2000 for the C5 and P4. rp2 boards take a `.uf2` on the
BOOTSEL drive.

```shell
esptool --port PORT erase-flash                      # first time only: wipes the filesystem
esptool --port PORT --baud 460800 write-flash OFFSET firmware/<chip>/stock/<image>.bin
```

## 2. Deploy and probe

```shell
./deploy.py -d PORT
mpremote connect PORT run tests/ad-hoc/probe-caps.py
```

Check that `Capabilities(...)` is right: the core count, `gil`, and
`threading`. A wrong core count usually means a new `os.uname().machine`
format, which `caps.py` parses (`"<board> with <mcu>"`). Fix `caps.py` and
add the real string to `tests/lib/mpexec/CapsTest.py`.

## 3. Loop lag and parallel speed-up

```shell
mpremote connect PORT run src/main.py                     # worst loop lag per backend
mpremote connect PORT run tests/ad-hoc/parallel-check.py  # two threads against one
```

With `threading=parallel`, the thread backend's lag should be a few ms
(about 10 ms on esp32, which is asyncio's tick), and the speed-up should be
well above 1×. With `timesliced`, the lag is about the same, but the speed-up
is about 1×.

## 4. GC race check (parallel boards)

The cross-core GC is the risky part of a no-GIL build.
`gc-race.py churn` reproduces the crash the ESP32 patch had to fix.

```shell
mpremote connect PORT cp tests/ad-hoc/gc-race.py :gc_race.py + exec "import gc_race; gc_race.main('churn', 300)"
```

Use `live_n=250` on heaps under ~200 KB (`gc_race.main('churn', 300, 250)`).
It's clean when it finishes with 0 errors and no panic.

## 5. The common soak

The same load on every board (README.md, "The common soak"). Do a 10 minute
smoke run first, then 1 hour.

```shell
python tests/ad-hoc/long-soak-host.py -d PORT --minutes 10 --profile common \
    --expect timesliced --label <board>-stock-smoke --elf none
systemd-inhibit --what=sleep:idle python tests/ad-hoc/long-soak-host.py -d PORT --hours 1 \
    --profile common --expect timesliced --label <board>-stock-common --elf none
```

For the mpexec parallel firmware, use `--expect parallel` and give `--elf` the
build's `micropython.elf`, so a crash can be decoded (`--decode`). Logs go to
`tests/ad-hoc/soak-logs/<start>-<label>/`, and the summary prints at the end.
Fill in the table from it: jobs per hour, errors, events, heartbeat worst and
p99, ticks over 50 ms, echo KB/s, RTT and the heap slope.

Optionally, run the default profile too (no `--profile`). It sizes the load
to the board's heap, so it tests the board harder but doesn't compare with
other boards.

## 6. Record it

- Add the board's row to both tables in [README.md](README.md).
- Put the raw `probe-caps.py` and `main.py` output, plus anything surprising,
  in [../todos/hardware-verification.md](../todos/hardware-verification.md)
  under a section for the board.
- If the chip is dual-core and the stock firmware reads `timesliced`, see
  [second-core.md](second-core.md), then run steps 2 to 5 again on the
  patched build.
