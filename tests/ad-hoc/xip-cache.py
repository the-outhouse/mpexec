# Does core 0's poll spin slow core 1 through the shared XIP flash cache?
# (docs/notes/rp2-poll-spin-timelines.md). No mpexec: plain _thread and
# select.poll.
#   mpremote connect PORT run tests/ad-hoc/xip-cache.py
# Core 1 runs a fixed loop twice: as bytecode, which runs the VM from flash
# through the XIP cache both cores share, and as viper, which is native code
# in the RAM heap and fetches nothing from flash. Meanwhile core 0 does one of:
# - "sleep": ipoll(5) on a do-nothing pollable. Poll sleeps (~850 passes/s).
# - "busy": the same Python loop as core 1. Two cores running the same VM code.
# - "atomic": ipoll(5) on a pollable that takes the atomic section (#20064).
# - "socket": ipoll(5) on the pollable plus a listening lwIP socket (#20063,
#   RP2350 only).
# - "flag+socket": ipoll(5) on an asyncio.ThreadSafeFlag plus the socket.
# The socket cases need the network: WIZnet Ethernet or WiFi from /wifi.json;
# without it they're skipped. The XIP counters (CTR_HIT, CTR_ACC) count both
# cores' accesses. If the bytecode loop slows in a spin case while the viper
# loop doesn't, and misses/s rise, it's the cache. If the viper loop slows too,
# it's something else.
import io, os, select, socket, time, machine, network, _thread, asyncio

RP2350 = "RP2350" in os.uname().machine
XIP_CTRL = 0x400C8000 if RP2350 else 0x14000000   # pico-sdk addressmap.h
CTR_HIT = XIP_CTRL + 0x0C      # hits; write any value to clear
CTR_ACC = XIP_CTRL + 0x10      # all XIP accesses, hit or not; same

def xip_clear():
    machine.mem32[CTR_HIT] = 0
    machine.mem32[CTR_ACC] = 0

def xip_read():                # (accesses, misses); the counters saturate
    hit = machine.mem32[CTR_HIT] & 0xFFFFFFFF
    acc = machine.mem32[CTR_ACC] & 0xFFFFFFFF
    return acc, acc - hit, acc == 0xFFFFFFFF

def net_up(timeout_ms=15000):
    wiz = getattr(network, "WIZNET6K", None) or getattr(network, "WIZNET5K", None)
    if wiz:
        nic = wiz(); nic.active(True)
        if hasattr(nic, "ipconfig"):
            nic.ipconfig(dhcp4=True)
        else:                  # WIZnet TOE build: ifconfig only
            nic.ifconfig("dhcp")
    else:
        try:
            import json
            c = json.load(open("/wifi.json"))
        except OSError:
            return None
        nic = network.WLAN(network.STA_IF); nic.active(True)
        if not nic.isconnected():
            nic.connect(c["ssid"], c["key"])
    def addr():
        return nic.ipconfig("addr4")[0] if hasattr(nic, "ipconfig") else nic.ifconfig()[0]
    t = time.ticks_ms()
    while not (nic.isconnected() and addr() != "0.0.0.0"):
        if time.ticks_diff(time.ticks_ms(), t) > timeout_ms:
            return None
        time.sleep_ms(100)
    if not wiz:
        nic.config(pm=nic.PM_NONE)
    s = socket.socket()
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    except OSError:            # stock MicroPython's WIZnet TOE mode: EINVAL
        pass
    s.bind(("0.0.0.0", 7820)); s.listen(1)
    try:
        s.setblocking(False)
    except OSError:
        pass
    print("ip", addr())
    return s

class Plain(io.IOBase):         # counts poll's passes, does nothing else
    def __init__(self): self.n = 0
    def ioctl(self, req, arg):
        self.n += 1
        return 0

class Atomic(io.IOBase):        # counts passes, enters and leaves the atomic section
    def __init__(self): self.n = 0
    def ioctl(self, req, arg):
        self.n += 1
        machine.enable_irq(machine.disable_irq())
        return 0

state = {"done": True, "ms": 0}

def bytecode_job(n):            # core 1: the VM, from flash
    t = time.ticks_ms(); x = 0
    for i in range(n):
        x = (x + i) & 0xFFFF    # stays a small int: no allocation, no GC lock
    state["ms"] = time.ticks_diff(time.ticks_ms(), t)
    state["done"] = True

viper_loop = None
try:                            # compiled at run time, so a port without viper still runs
    exec("""
@micropython.viper
def viper_loop(n: int) -> int:
    x = 0
    i = 0
    while i < n:
        x = (x + i) & 0xFFFF
        i += 1
    return x
""")
except Exception as e:
    print("no viper:", e)

def viper_job(n):               # core 1: native code in RAM
    t = time.ticks_ms()
    viper_loop(n)
    state["ms"] = time.ticks_diff(time.ticks_ms(), t)
    state["done"] = True

def core0_busy():               # core 0: the same VM code as core 1
    x = 0; i = 0
    while not state["done"]:
        x = (x + i) & 0xFFFF; i += 1

def core0_poll(objs):           # core 0: wait in poll, as asyncio does
    p = select.poll()
    for o in objs:
        p.register(o, select.POLLIN)
    while not state["done"]:
        p.ipoll(5)

def run(job, n, scenario, objs):
    counter = objs[0] if objs and hasattr(objs[0], "n") else None
    state["done"] = False
    xip_clear()
    _thread.start_new_thread(job, (n,))
    t = time.ticks_ms()
    if scenario == "busy":
        core0_busy()
    else:
        core0_poll(objs)
    secs = time.ticks_diff(time.ticks_ms(), t) / 1000
    acc, miss, sat = xip_read()
    time.sleep_ms(20)          # let the thread exit before the next one starts
    passes = "%d" % int(counter.n / secs) if counter else "-"
    print("XIP %-11s %-8s core1=%5d ms  passes/s=%6s  acc/s=%9d  miss/s=%8d  hit=%5.1f%%%s" % (
        scenario, job.__name__[:-4], state["ms"], passes, int(acc / secs), int(miss / secs),
        100 * (acc - miss) / acc if acc else 0, "  SATURATED" if sat else ""))

def calibrate(fn, n, target_ms=3000):   # on core 0, alone
    t = time.ticks_ms(); fn(n)
    ms = max(1, time.ticks_diff(time.ticks_ms(), t))
    return n * target_ms // ms

print("board", os.uname().machine, os.uname().version)
sock = net_up()
if sock is None:
    print("no network: socket cases skipped")

def bc_alone(n):
    x = 0
    for i in range(n):
        x = (x + i) & 0xFFFF
N_BC = calibrate(bc_alone, 200000)
N_VIPER = calibrate(viper_loop, 2000000) if viper_loop else 0
print("N bytecode=%d viper=%d" % (N_BC, N_VIPER))

scenarios = [("sleep", lambda: [Plain()]), ("busy", lambda: []),
             ("atomic", lambda: [Atomic()])]
if sock is not None:
    scenarios += [("socket", lambda: [Plain(), sock]),
                  ("flag+socket", lambda: [asyncio.ThreadSafeFlag(), sock])]
jobs = [(bytecode_job, N_BC)]
if viper_loop:
    jobs.append((viper_job, N_VIPER))

for rep in range(2):
    for name, make in scenarios:
        for job, n in jobs:
            run(job, n, name, make())
if sock is not None:
    sock.close()
