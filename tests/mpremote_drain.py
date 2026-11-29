#!/usr/bin/env python3
"""This is just a wrapper for mpremote that drains the serial port before closing it.

    python tests/mpremote_drain.py connect PORT exec "..."     # same arguments as mpremote

mpremote closes the port straight after its final Ctrl-B, so the board's
friendly banner arrives while the port is closed. On a CP2102 (tested on an esp32 D1 mini),
more than 130 bytes arriving while closed make the link replay old data at
~600 KB/s after the next open, and the mpexec builds' banner is 129-135
bytes (docs/todos/esp32-repl-hang.md). Here ``close()`` first reads until
the board has been quiet for ``QUIET_S`` (at most ``DRAIN_MAX_S``), so
nothing is left to arrive. tests/run_adhoc.py runs mpremote through this.
"""
import sys
import time

from mpremote.main import main
from mpremote.transport_serial import SerialTransport

QUIET_S = 0.05
DRAIN_MAX_S = 1.0

_close = SerialTransport.close


def _drain_then_close(self):
    try:
        self.serial.timeout = QUIET_S
        end = time.time() + DRAIN_MAX_S
        while time.time() < end and self.serial.read(4096):
            pass
    except Exception:   # the port may already be gone; close as before
        pass
    _close(self)


SerialTransport.close = _drain_then_close

if __name__ == "__main__":
    sys.argv[0] = "mpremote"
    sys.exit(main())
