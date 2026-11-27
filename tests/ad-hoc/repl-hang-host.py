#!/usr/bin/env python3
"""Drive tests/ad-hoc/repl-hang.py: does mpremote keep getting through?

    python tests/ad-hoc/repl-hang-host.py -d /dev/ttyUSB0 [--rounds 20] [--no-thread]

Copies the board script over. Each round runs a short job in one
``mpremote exec``, on a thread (the default) or on the main thread
(``--no-thread``), then sends a plain ``print`` in the next ``mpremote exec``.
If either times out, the round counts as a hang and the board is hard-reset
through RTS (the EN pin on boards with esptool's auto-reset circuit), whose
boot output also clears a stuck USB-serial link. The
script is then copied again, in case the reset happened in the middle of a
copy.

Prints which command hung each time, then ``HANGS n / rounds``. Run it on
stock firmware too: there it should be 0. See docs/todos/esp32-repl-hang.md.

``--drain`` runs mpremote through tests/mpremote_drain.py (as run_adhoc
does), which reads the port until the board is quiet before closing it. That
is the fix, so it should also give 0.

``--wdt SECONDS`` (esp32) arms ``machine.WDT`` with that timeout and feeds it
at the start of every round. The watchdog outlives soft resets, so a board
that hangs panics a few seconds later, and the panic says which tasks were on
each CPU and prints their backtraces (``mp_task`` on CPU 1 means it's
spinning, ``IDLE1`` means it's blocked). Commands then time out after
SECONDS - 4, and after a hang the driver reads the serial port until the
board has rebooted, prints what it caught and saves it to
``soak-logs/repl-hang-*.log``. Decode a backtrace with the build's ELF:
``xtensa-esp32-elf-addr2line -pfiaC -e firmware.elf ADDR...``.
"""
import os
import subprocess
import sys
import time

import click
import serial

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_SCRIPT = os.path.join(HERE, "repl-hang.py")
LOG_DIR = os.path.join(HERE, "soak-logs")
TIMEOUT_S = 20
MPREMOTE = ["mpremote"]
DRAINING = [sys.executable, os.path.join(os.path.dirname(HERE), "mpremote_drain.py")]


def mpremote(port, *args, timeout=TIMEOUT_S):
    """True if the command finished in time and succeeded."""
    try:
        out = subprocess.run([*MPREMOTE, "connect", port, *args], capture_output=True,
                             text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False
    return out.returncode == 0


def catch_panic(port, wait_s):
    """Read the serial port for wait_s (the watchdog firing, the reboot)."""
    buf = b""
    with serial.Serial(port, 115200, timeout=0.2) as s:   # opening doesn't reset
        end = time.time() + wait_s
        while time.time() < end:
            buf += s.read(4096)
    return buf.decode(errors="replace")


def save_log(text):
    os.makedirs(LOG_DIR, exist_ok=True)
    path = os.path.join(LOG_DIR, time.strftime("repl-hang-%Y%m%d-%H%M%S.log"))
    with open(path, "w") as f:
        f.write(text)
    return path


def hard_reset(port, boot_s):
    with serial.Serial(port, 115200) as s:
        s.dtr = False
        s.rts = True
        time.sleep(0.2)
        s.rts = False
    time.sleep(boot_s)


def copy_script(port):
    if not mpremote(port, "cp", BOARD_SCRIPT, ":repl_hang.py"):
        raise click.ClickException("could not copy the board script to " + port)


@click.command()
@click.option("-d", "--device", "port", required=True, help="Serial port of the board.")
@click.option("--rounds", default=20, show_default=True, help="Rounds to run.")
@click.option("--no-thread", is_flag=True, help="Run the job on the main thread.")
@click.option("--boot", "boot_s", default=4.0, show_default=True,
              help="Seconds to wait after a hard reset.")
@click.option("--wdt", "wdt_s", type=int, default=None,
              help="esp32: arm machine.WDT with this timeout and catch its panic.")
@click.option("--drain", is_flag=True, help="Run mpremote through tests/mpremote_drain.py.")
def main(port, rounds, no_thread, boot_s, wdt_s, drain):
    if drain:
        MPREMOTE[:] = DRAINING
    if wdt_s is not None and wdt_s < 8:
        raise click.BadParameter("at least 8 s, so a round fits", param_hint="--wdt")
    timeout = TIMEOUT_S if wdt_s is None else wdt_s - 4
    hard_reset(port, boot_s)
    copy_script(port)
    run = "import repl_hang; repl_hang.main(%r)" % (not no_thread)
    if wdt_s is not None:
        run = "import machine; machine.WDT(timeout=%d).feed(); " % (wdt_s * 1000) + run
    hangs = 0
    for i in range(1, rounds + 1):
        ran = mpremote(port, "exec", run, timeout=timeout)
        answered = ran and mpremote(port, "exec", "print('ok')", timeout=timeout)
        if ran and answered:
            continue
        hangs += 1
        print("round %d: hung on %s" % (i, "the job" if not ran else "the next command"),
              flush=True)
        if wdt_s is not None:
            text = catch_panic(port, wdt_s + boot_s)
            print(text, flush=True)
            print("saved", save_log(text), flush=True)
        hard_reset(port, boot_s)
        copy_script(port)
    print("HANGS %d / %d (%s%s)" % (hangs, rounds, "no thread" if no_thread else "thread",
                                    ", drained" if drain else ""))


if __name__ == "__main__":
    main()
