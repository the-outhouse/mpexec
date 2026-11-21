# select.poll spins when something in its wait loop enters and leaves
# MicroPython's atomic section while core 1 runs (docs/issues/rp2-atomic-section-sev.md;
# this is its repro). No network and no mpexec: stock firmware is
# enough. On rp2, machine.disable_irq()/enable_irq() are
# MICROPY_BEGIN/END_ATOMIC_SECTION. With core 1 running, the end is
# recursive_mutex_exit_and_restore_interrupts(), which sends a SEV, so poll's
# WFE returns at once and the next pass runs straight away.
#   mpremote connect PORT run tests/ad-hoc/atomic-spin.py
# "SPIN": ioctl calls a second while core 0 calls ipoll(5). ~850/s means poll
# sleeps between passes. "CORE1": an allocation-free loop on core 1, timed
# while core 0 waits in ipoll(5) on each pollable.
import io, os, select, time, machine, _thread

class Plain(io.IOBase):         # the control: does nothing
    def __init__(self): self.n = 0
    def ioctl(self, req, arg):
        self.n += 1
        return 0

class Atomic(io.IOBase):        # enters and leaves the atomic section
    def __init__(self): self.n = 0
    def ioctl(self, req, arg):
        self.n += 1
        machine.enable_irq(machine.disable_irq())
        return 0

state = {"run": False, "done": True, "ms": 0}

def busy():
    while state["run"]:
        pass
    state["done"] = True

def timed(n):
    t = time.ticks_ms(); x = 0
    for i in range(n):
        x = (x + i) & 0xFFFF    # stays a small int: no allocation, no GC lock
    state["ms"] = time.ticks_diff(time.ticks_ms(), t)
    state["done"] = True

def start(fn, *args):
    state["done"] = False
    _thread.start_new_thread(fn, args)

def join():
    while not state["done"]:
        time.sleep_ms(1)
    time.sleep_ms(20)

print("board", os.uname().machine, os.uname().version)
for cls in (Plain, Atomic):
    for core1 in (False, True):
        if core1:
            state["run"] = True; start(busy); time.sleep_ms(50)
        c = cls(); p = select.poll(); p.register(c, select.POLLIN)
        t = time.ticks_ms(); calls = 0
        while time.ticks_diff(time.ticks_ms(), t) < 1000:
            p.ipoll(5); calls += 1
        if core1:
            state["run"] = False; join()
        print("SPIN %-6s core1=%d ipoll/s=%d ioctl/s=%d" % (cls.__name__, core1, calls, c.n))

N = 1000000
for cls in (Plain, Atomic):
    p = select.poll(); p.register(cls(), select.POLLIN)
    runs = []
    for _ in range(3):
        start(timed, N)
        while not state["done"]:
            p.ipoll(5)
        runs.append(state["ms"]); time.sleep_ms(20)
    print("CORE1 %-6s loop %s ms" % (cls.__name__, runs))
