# The thread backend's two pumps (ThreadSafeFlag, or the done-list polled on a
# timer) with and without a listening socket. On RP2350 the flag costs core 1
# up to 2.7x once a socket is open (docs/todos/hardware-verification.md).
# Per case: an allocation-free job on core 1 (x3), the round trip of a
# trivial job (x50), and the worst gap of a 5 ms heartbeat task.
# Needs the network: WIZnet Ethernet, or WiFi from /wifi.json.
#   mpremote connect PORT cp tests/ad-hoc/pump-bench.py :pump_bench.py \
#       + exec "import pump_bench; pump_bench.main()"
# main(n=300000, modes=(None, "auto", 2, 10)): None is the flag, "auto" the
# Executor's own choice, a number a timer of that many ms.
import time, json, network, gc
from mpexec import Executor
from mpexec.compat import asyncio

def noalloc(n):
    t = time.ticks_ms(); x = 0
    for i in range(n):
        x = (x + i) & 0xFFFF    # stays a small int: no allocation, no GC lock
    return time.ticks_diff(time.ticks_ms(), t)

def nop():
    return 0

def net_up():
    wiz = getattr(network, "WIZNET6K", None) or getattr(network, "WIZNET5K", None)
    if wiz:
        nic = wiz(); nic.active(True); nic.ipconfig(dhcp4=True)
    else:
        c = json.load(open("/wifi.json"))
        nic = network.WLAN(network.STA_IF); nic.active(True)
        if not nic.isconnected():
            nic.connect(c["ssid"], c["key"])
    for _ in range(150):
        if nic.isconnected() and nic.ipconfig("addr4")[0] != "0.0.0.0":
            break
        time.sleep_ms(100)
    if not wiz:
        nic.config(pm=nic.PM_NONE)
    return nic.ipconfig("addr4")[0]

async def case(pump_ms, sockets, n):
    srv = []
    for i in range(sockets):
        srv.append(await asyncio.start_server(lambda r, w: None, "0.0.0.0", 7700 + i))
    stop = [False]; worst = [0]
    async def hb():
        last = time.ticks_ms()
        while not stop[0]:
            await asyncio.sleep_ms(5)
            now = time.ticks_ms(); worst[0] = max(worst[0], time.ticks_diff(now, last)); last = now
    beat = asyncio.create_task(hb())
    async with Executor(pump_ms=pump_ms) as ex:
        mode = "flag" if ex._backend.pump_ms is None else "timer%d" % ex._backend.pump_ms
        jobs = []
        for _ in range(3):
            jobs.append(await ex.run(noalloc, n))
        rt = []
        for _ in range(50):
            t = time.ticks_us(); await ex.run(nop); rt.append(time.ticks_diff(time.ticks_us(), t))
        rt.sort()
    stop[0] = True; await beat
    for v in srv:
        v.close(); await v.wait_closed()
    print("PUMP %-7s sockets=%d job %s ms  rtt p50/max %.1f/%.1f ms  hb worst %d ms"
          % (mode, sockets, jobs, rt[25] / 1000, rt[-1] / 1000, worst[0]))

def main(n=300000, modes=(None, "auto", 2, 10)):
    import os
    print("board", os.uname().machine, os.uname().release, "ip", net_up())
    for sockets in (0, 1):
        for m in modes:
            gc.collect(); asyncio.new_event_loop()
            asyncio.run(case(m, sockets, n))
