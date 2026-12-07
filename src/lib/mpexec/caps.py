"""Probe what kind of concurrency this runtime can actually deliver.

``_thread`` existing is not the same as getting another core. Three cases:

- **parallel** — threads exist, there's no GIL and more than one core: Python
  bytecode really runs on two cores at once (rp2: RP2040 / RP2350).
- **timesliced** — threads exist but share the interpreter via a GIL (esp32,
  the unix port, stock CPython), or share the loop's core. A busy thread slows
  the asyncio loop down but can't freeze it, because the GIL (or the core) is
  handed over regularly.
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

# What built the firmware (Capabilities.firmware).
STOCK = "stock"
CUSTOM = "custom"
MPEXEC = "mpexec"

# esp32 variants with a single CPU core (os.uname().machine names the chip).
_SINGLE_CORE_ESP32 = ("ESP32S2", "ESP32C2", "ESP32C3", "ESP32C5", "ESP32C6", "ESP32H2")

# Every mpexec firmware build ends os.uname().machine with ", mpexec" after
# the MCU name, so it reads as stock plus the marker ("Raspberry Pi Pico 2 W
# with RP2350, mpexec", "Generic ESP32 module with ESP32, mpexec"). On esp32
# it also means _thread threads are pinned to core 0 while the loop stays on
# core 1 (firmware/esp32/). Older esp32 builds put "mpexec parallel" in the
# board name instead, which still matches.
MPEXEC_MARKER = "mpexec"


class Capabilities:
    """What the runtime offers. Plain values so tests can build any board."""

    def __init__(self, platform, threads, gil, cores, pinned=True, machine="", version=""):
        self.platform = platform
        # os.uname().machine, "<board> with <mcu>" ("" on CPython).
        self.machine = machine
        # os.uname().version, "<git describe> on <date>" ("" on CPython).
        self.version = version
        self.threads = threads
        self.gil = gil
        self.cores = cores
        # Whether a _thread thread runs on a different core from the loop.
        # rp2 always (core 1); stock esp32 puts threads on the loop's core.
        self.pinned = pinned

    @property
    def threading(self):
        if not self.threads:
            return NONE
        if self.gil or self.cores < 2 or not self.pinned:
            return TIMESLICED
        return PARALLEL

    @property
    def parallel(self):
        return self.threading == PARALLEL

    @property
    def flag_spins(self):
        """Whether a ``ThreadSafeFlag`` in asyncio's poll set is costly here.

        On RP2350, once an lwIP socket is open the loop's poll stops sleeping
        between passes (its WFE returns at once), so it calls the flag's
        Python ioctl ~50,000 times a second and slows the other core by up
        to 2.7x. RP2040 and esp32 don't do this. The cause is the pico-sdk's
        software spinlocks (erratum RP2350-E2); when MicroPython fixes it,
        check the version here, since the flag is the faster pump then.
        See docs/issues/rp2350-poll-spin.md."""
        return self.platform == "rp2" and "RP2350" in self.machine.upper()

    @property
    def firmware(self):
        """``"mpexec"``, ``"stock"`` or ``"custom"``; ``None`` on CPython.

        mpexec's builds carry ``MPEXEC_MARKER`` in ``machine``. Otherwise the
        build's ``git describe`` in ``version`` decides: a release tag
        (``v1.29.0``, a vendor's ``v1.27.0-WIZnet``) or a micropython.org
        nightly (``v1.30.0-preview.86.g5b0b9fb5b5``) is stock, and anything
        else (``-dirty`` or ``.dirty``, ``-12.gHASH``, a bare hash) was built
        locally."""
        if MPEXEC_MARKER in self.machine:
            return MPEXEC
        if not self.version:
            return None
        return STOCK if _stock_tag(self.version.split(" on ", 1)[0]) else CUSTOM

    def __repr__(self):
        return ("Capabilities(platform={!r}, threads={}, gil={}, cores={}, pinned={}, "
                "threading={!r}, firmware={!r}, machine={!r}, version={!r})").format(
                    self.platform, self.threads, self.gil, self.cores, self.pinned,
                    self.threading, self.firmware, self.machine, self.version)


def _stock_tag(tag):
    """Whether a ``git describe`` is an official build's (no ``re`` needed).

    As the board reports it: MicroPython's ``makeversionhdr.py`` turns every
    ``-`` after the first into ``.``, so a dirty tree ends ``-dirty`` at a tag
    (``v1.29.0-dirty``) but ``.dirty`` anywhere else
    (``v1.30.0-preview.86.g5b0b9fb5b5.dirty``).
    """
    if not tag.startswith("v") or tag.endswith("-dirty") or tag.endswith(".dirty"):
        return False
    parts = tag[1:].split("-")
    if not all(n.isdigit() for n in parts[0].split(".")):
        return False
    if len(parts) == 1:
        return True                                   # v1.29.0
    if len(parts) > 2:
        return False                                  # v1.29.0-12-gabc1234 (git's spelling)
    suffix = parts[1]
    if suffix.startswith("preview."):
        return True                                   # micropython.org nightly
    return suffix.isalpha()                           # v1.27.0-WIZnet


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
    a coprocessor, e.g. a P4 board whose WiFi is an external ESP32-C6, and
    mpexec's marker after it (", mpexec") is dropped."""
    mcu = machine.rsplit(" with ", 1)[-1].split(",", 1)[0].upper().replace("-", "")
    for chip in _SINGLE_CORE_ESP32:
        if chip in mcu:
            return 1
    return 2


def _pinned():
    if MICROPYTHON and sys.platform == "esp32":
        import os
        return _esp32_pinned(os.uname().machine)
    return True


def _esp32_pinned(machine):
    """Whether esp32 firmware runs _thread threads off the loop's core.

    Stock firmware pins them to the loop's core (MP_TASK_COREID). Without the
    GIL there they only timeslice with the loop, so a GIL-off build needs the
    mpexec firmware's marker in machine to count as parallel."""
    return MPEXEC_MARKER in machine


def _machine():
    if not MICROPYTHON:
        return ""
    import os
    return os.uname().machine


def _version():
    if not MICROPYTHON:
        return ""
    import os
    return os.uname().version


def probe():
    """Capabilities of the running interpreter."""
    threads = _thread is not None
    return Capabilities(
        platform=sys.platform,
        threads=threads,
        gil=_gil() if threads else True,
        cores=_cores(),
        pinned=_pinned(),
        machine=_machine(),
        version=_version(),
    )
