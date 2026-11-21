# How often select.poll's internal passes run while waiting, and what that
# costs core 1 (docs/issues/rp2350-poll-spin.md). No mpexec: plain _thread and
# select.poll, so it's the repro for the upstream report.
#   mpremote connect PORT run tests/ad-hoc/poll-spin.py
# Needs the network: WIZnet Ethernet (lwIP or TOE build), or WiFi from
# /wifi.json. Two parts, each without and then with a listening socket:
# - "SPIN": a Python pollable's ioctl calls a second while core 0 calls
#   ipoll(5), with core 1 idle and then running a busy loop. ~850/s means poll
#   sleeps between passes; tens of thousands means it spins.
# - "CORE1": an allocation-free loop on core 1, timed while core 0 waits in
#   ipoll(5) on an asyncio.ThreadSafeFlag (as asyncio does).
import io, os, select, socket, time, network, _thread, asyncio

wiz = getattr(network, "WIZNET6K", None) or getattr(network, "WIZNET5K", None)
if wiz:
    nic = wiz(); nic.active(True)
    if hasattr(nic, "ipconfig"):
        nic.ipconfig(dhcp4=True)
    else:                      # WIZnet TOE build: ifconfig only
        nic.ifconfig("dhcp")
else:
    import json
    c = json.load(open("/wifi.json"))
    nic = network.WLAN(network.STA_IF); nic.active(True)
    if not nic.isconnected():
        nic.connect(c["ssid"], c["key"])
def addr():
    return nic.ipconfig("addr4")[0] if hasattr(nic, "ipconfig") else nic.ifconfig()[0]
while not (nic.isconnected() and addr() != "0.0.0.0"):
    time.sleep_ms(100)
if not wiz:
    nic.config(pm=nic.PM_NONE)
print("board", os.uname().machine, os.uname().version, "ip", addr())

s = socket.socket()
try:
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
except OSError:                # stock MicroPython's WIZnet TOE mode: EINVAL
    pass
s.bind(("0.0.0.0", 7820)); s.listen(1)
try:
    s.setblocking(False)
except OSError:                # stock TOE has no settimeout; poll still works
    pass

class Counter(io.IOBase):
    def __init__(self): self.n = 0
    def ioctl(self, req, arg):
        self.n += 1
        return 0

state = {"run": False, "done": True, "ms": 0}

def busy():                    # core 1: spin until told to stop
    while state["run"]:
        pass
    state["done"] = True

def timed(n):                  # core 1: one allocation-free loop, timed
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
    time.sleep_ms(20)          # let the thread exit before the next one starts

for with_sock in (False, True):
    for core1 in (False, True):
        if core1:
            state["run"] = True; start(busy); time.sleep_ms(50)
        c = Counter(); p = select.poll(); p.register(c, select.POLLIN)
        if with_sock:
            p.register(s, select.POLLIN)
        t = time.ticks_ms(); calls = 0
        while time.ticks_diff(time.ticks_ms(), t) < 1000:
            p.ipoll(5); calls += 1
        if core1:
            state["run"] = False; join()
        print("SPIN socket=%d core1=%d ipoll/s=%d ioctl/s=%d" % (with_sock, core1, calls, c.n))

N = 1000000
for with_sock in (False, True):
    flag = asyncio.ThreadSafeFlag()
    p = select.poll(); p.register(flag, select.POLLIN)
    if with_sock:
        p.register(s, select.POLLIN)
    runs = []
    for _ in range(3):
        start(timed, N)
        while not state["done"]:
            p.ipoll(5)
        runs.append(state["ms"]); time.sleep_ms(20)
    print("CORE1 socket=%d loop %s ms" % (with_sock, runs))
s.close()
