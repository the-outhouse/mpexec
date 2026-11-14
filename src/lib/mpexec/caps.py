"""Probe what kind of concurrency this runtime can actually deliver.

``_thread`` existing is not the same as getting another core. Three cases:

- **parallel** — threads exist, there's no GIL and more than one core: Python
  bytecode really runs on two cores at once (rp2: RP2040 / RP2350).
- **timesliced** — threads exist but share the interpreter via a GIL (esp32,
  the unix port, stock CPython). A busy thread slows the asyncio loop down but
  can't freeze it, because the GIL is handed over every few bytecodes.
- **none** — no ``_thread``; only cooperative asyncio is left.

See docs/todos/hardware-verification.md: the per-port facts below are what the
port sources say, and each row still wants confirming on real hardware with
tests/ad-hoc/probe-caps.py.
"""
import sys

from .compat import MICROPYTHON, _thread

PARALLEL = "parallel"
TIMESLICED = "timesliced"
NONE = "none"

# esp32 variants with a single CPU core (os.uname().machine names the chip).
_SINGLE_CORE_ESP32 = ("ESP32S2", "ESP32C2", "ESP32C3", "ESP32C5", "ESP32C6", "ESP32H2")


class Capabilities:
    """What the runtime offers. Plain values so tests can build any board."""

    def __init__(self, platform, threads, gil, cores):
        self.platform = platform
        self.threads = threads
        self.gil = gil
        self.cores = cores

    @property
    def threading(self):
        if not self.threads:
            return NONE
        if self.gil or self.cores < 2:
            return TIMESLICED
        return PARALLEL

    @property
    def parallel(self):
        return self.threading == PARALLEL

    def __repr__(self):
        return "Capabilities(platform={!r}, threads={}, gil={}, cores={}, threading={!r})".format(
            self.platform, self.threads, self.gil, self.cores, self.threading)


def _gil():
    # MicroPython >= 1.21 reports "GIL" or "unsafe" (no GIL) here.
    impl = getattr(sys.implementation, "_thread", None)
    if impl is not None:
        return impl == "GIL"
    if not MICROPYTHON:
        is_enabled = getattr(sys, "_is_gil_enabled", None)   # CPython >= 3.13
        return True if is_enabled is None else bool(is_enabled())
    return sys.platform != "rp2"


def _cores():
    if not MICROPYTHON:
        import os
        return os.cpu_count() or 1
    if sys.platform == "rp2":
        return 2
    if sys.platform == "esp32":
        import os
        return _esp32_cores(os.uname().machine)
    return 1


def _esp32_cores(machine):
    """Core count from esp32's ``os.uname().machine``, "<board> with <mcu>".

    Only the MCU after the last " with " counts: the board name can mention
    a coprocessor, e.g. a P4 board whose WiFi is an external ESP32-C6."""
    mcu = machine.rsplit(" with ", 1)[-1].upper().replace("-", "")
    for chip in _SINGLE_CORE_ESP32:
        if chip in mcu:
            return 1
    return 2


def probe():
    """Capabilities of the running interpreter."""
    threads = _thread is not None
    return Capabilities(
        platform=sys.platform,
        threads=threads,
        gil=_gil() if threads else True,
        cores=_cores(),
    )
