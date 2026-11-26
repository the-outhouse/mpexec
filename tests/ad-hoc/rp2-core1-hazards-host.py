#!/usr/bin/env python3
"""Drive tests/ad-hoc/rp2-core1-hazards.py on an rp2 board from the host.

    python tests/ad-hoc/rp2-core1-hazards-host.py -d /dev/ttyACM0 [--resets 10]
        [--cases stack,exc,...] [--no-cases] [--no-interrupt]

Copies the board script over, then:

1. runs each board case in its own ``mpremote exec`` (so each starts from a
   soft reset), with a timeout that reports a hang;
2. starts the ``longjob`` case (a 60 s allocating job on core 1) at the
   friendly REPL and presses Ctrl-C. Does the REPL come back, is core 1 still
   busy (``_thread.start_new_thread`` refused), and does ``gc.collect()``
   still work beside it?
3. soft-resets (Ctrl-D) with that job still running, then ``--resets`` more
   times with Ctrl-C and Ctrl-D each landing 0-0.3 s apart at random. After
   every reset (and the board's ``main.py``, if any) a new thread must start
   and finish.

Needs mpremote and pyserial (requirements.txt) and mpexec deployed.
"""
import os
import random
import subprocess
import sys
import time

import click
import serial

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_SCRIPT = os.path.join(HERE, "rp2-core1-hazards.py")
CASES = ["stack", "exc", "globals", "flash0", "flash1", "irq", "adc"]
PROMPT = b">>> "

# One REPL line: can a thread start on core 1, and does it run?
THREAD_PROBE = (
    "import _thread, time; r = []\r"
    "try:\r"
    " _thread.start_new_thread(lambda: r.append(1), ()); time.sleep_ms(100); "
    "print('THREAD', 'ran' if r else 'started, did not run')\r"
    "except Exception as e: print('THREAD refused:', repr(e))\r"
    "\r"
)
GC_PROBE = ("import gc, time; t = time.ticks_ms(); gc.collect(); "
            "print('GC', time.ticks_diff(time.ticks_ms(), t), 'ms')\r")


def mpremote(port, *args, timeout=120):
    return subprocess.run(["mpremote", "connect", port, *args], capture_output=True,
                          text=True, timeout=timeout)


def run_cases(port, cases):
    for case in cases:
        print("== case", case, flush=True)
        try:
            out = mpremote(port, "exec", "import rp2_core1_hazards; rp2_core1_hazards.main(%r)" % case)
            text = out.stdout + out.stderr
        except subprocess.TimeoutExpired:
            text = "RESULT %s hang=True (no reply in 120 s)\n" % case
        for line in text.splitlines():
            if line.startswith(("RESULT", "BOARD", "Traceback", " ", "NameError",
                                "RuntimeError", "OSError")):
                print(line)


class Repl:
    def __init__(self, port):
        self.s = serial.Serial(port, 115200, timeout=0.05)

    def read_until(self, token, timeout):
        buf = b""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            buf += self.s.read(256)
            if token in buf:
                return buf, True
        return buf, False

    def send(self, data):
        self.s.write(data)

    def prompt(self, timeout=5):
        """Ctrl-C until the friendly prompt answers."""
        for _ in range(3):
            self.send(b"\r\x03\x03")
            buf, ok = self.read_until(PROMPT, timeout)
            if ok:
                self.s.reset_input_buffer()
                return True
        return False

    def line(self, text, token, timeout=5):
        self.send(text.encode())
        buf, ok = self.read_until(token, timeout)
        if ok:
            more, _ = self.read_until(b"\n", 1)
            buf += more
        return buf.decode(errors="replace"), ok


def show(label, text):
    lines = [l for l in text.replace("\r", "").splitlines()
             if l.strip() and not l.startswith((">>>", "..."))]
    print("%s: %s" % (label, " | ".join(lines[-4:]) if lines else "(nothing)"))


def start_longjob(r):
    r.send(b"import rp2_core1_hazards; rp2_core1_hazards.main('longjob')\r")
    _, ok = r.read_until(b"READY", 10)
    return ok


def after_reset(r, label):
    """Wait for the reboot banner, then the prompt after it (a ``main.py`` on
    the board runs first), then check a thread can run on core 1."""
    t = time.monotonic()
    buf, ok = r.read_until(b"soft reboot", 5)
    if not ok:
        print("%s: no 'soft reboot' within 5 s (%r)" % (label, buf[-80:]))
        return False
    # With no main.py the prompt can arrive in the same read as the banner.
    rest = buf.split(b"soft reboot", 1)[1]
    if PROMPT in rest:
        buf, ok = rest, True
    else:
        buf, ok = r.read_until(PROMPT, 30)
        buf = rest + buf
    if not ok:
        print("%s: no prompt within 30 s after the soft reboot (%r)" % (label, buf[-80:]))
        return False
    ms = (time.monotonic() - t) * 1000
    text, ok = r.line(THREAD_PROBE, b"THREAD")
    ran = ok and "THREAD ran" in text
    show("%s: prompt after %.0f ms, thread probe" % (label, ms), text)
    return ran


def interrupt_cases(port, resets):
    r = Repl(port)
    if not r.prompt():
        print("no REPL prompt")
        return
    print("== Ctrl-C during a job")
    if not start_longjob(r):
        print("longjob didn't print READY")
        return
    time.sleep(1)
    r.send(b"\x03")
    buf, ok = r.read_until(PROMPT, 5)
    show("after Ctrl-C (prompt %s)" % ("back" if ok else "NOT back in 5 s"), buf.decode(errors="replace"))
    if ok:
        text, _ = r.line(THREAD_PROBE, b"THREAD")
        show("thread probe, job still running", text)
        text, _ = r.line(GC_PROBE, b"GC ")
        show("gc.collect() beside it", text)

    print("== soft reset (Ctrl-D) with the job still running")
    r.send(b"\x04")
    first = after_reset(r, "reset 0")

    print("== %d more resets: longjob, Ctrl-C, Ctrl-D, 0-0.3 s apart" % resets)
    good = 1 if first else 0
    for i in range(1, resets + 1):
        if not start_longjob(r):
            print("reset %d: longjob didn't start" % i)
            r.prompt()
            continue
        time.sleep(random.uniform(0, 0.3))
        r.send(b"\x03")
        time.sleep(random.uniform(0, 0.3))
        r.send(b"\x04")
        if after_reset(r, "reset %d" % i):
            good += 1
    print("RESULT interrupt soft_resets=%d clean=%d" % (resets + 1, good))
    r.prompt()


@click.command(help=__doc__.splitlines()[0],
               context_settings={"help_option_names": ["-h", "--help"]})
@click.option("-d", "--device", default="/dev/ttyACM0", show_default=True)
@click.option("--cases", default=",".join(CASES), show_default=True,
              help="Comma-separated board cases to run.")
@click.option("--resets", type=int, default=10, show_default=True,
              help="Random Ctrl-C/Ctrl-D soft resets after the first.")
@click.option("--no-cases", is_flag=True, help="Skip the board cases.")
@click.option("--no-interrupt", is_flag=True, help="Skip the Ctrl-C and soft-reset checks.")
def main(device, cases, resets, no_cases, no_interrupt):
    out = mpremote(device, "cp", BOARD_SCRIPT, ":rp2_core1_hazards.py")
    if out.returncode:
        sys.exit("copy failed: " + out.stderr)
    if not no_cases:
        run_cases(device, [c for c in cases.split(",") if c])
    if not no_interrupt:
        interrupt_cases(device, resets)


if __name__ == "__main__":
    main()
