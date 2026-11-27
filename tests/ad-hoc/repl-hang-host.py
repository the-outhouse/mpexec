#!/usr/bin/env python3
"""Drive tests/ad-hoc/repl-hang.py: does the board stop answering mpremote?

    python tests/ad-hoc/repl-hang-host.py -d /dev/ttyUSB0 [--rounds 20] [--no-thread]

Copies the board script over. Each round runs a short job in one
``mpremote exec``, on a thread (the default) or on the main thread
(``--no-thread``), then sends a plain ``print`` in the next ``mpremote exec``.
If either times out, the round counts as a hang and the board is hard-reset
through RTS (the EN pin on boards with esptool's auto-reset circuit). The
script is then copied again, in case the reset happened in the middle of a
copy.

Prints which command hung each time, then ``HANGS n / rounds``. Run it on
stock firmware too: there it should be 0. See docs/todos/esp32-repl-hang.md.
"""
import os
import subprocess
import time

import click
import serial

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_SCRIPT = os.path.join(HERE, "repl-hang.py")
TIMEOUT_S = 20


def mpremote(port, *args):
    """True if the command finished in time and succeeded."""
    try:
        out = subprocess.run(["mpremote", "connect", port, *args], capture_output=True,
                             text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return False
    return out.returncode == 0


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
def main(port, rounds, no_thread, boot_s):
    hard_reset(port, boot_s)
    copy_script(port)
    run = "import repl_hang; repl_hang.main(%r)" % (not no_thread)
    hangs = 0
    for i in range(1, rounds + 1):
        ran = mpremote(port, "exec", run)
        answered = ran and mpremote(port, "exec", "print('ok')")
        if ran and answered:
            continue
        hangs += 1
        print("round %d: hung on %s" % (i, "the job" if not ran else "the next command"),
              flush=True)
        hard_reset(port, boot_s)
        copy_script(port)
    print("HANGS %d / %d (%s)" % (hangs, rounds, "no thread" if no_thread else "thread"))


if __name__ == "__main__":
    main()
