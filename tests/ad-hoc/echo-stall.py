# A bare asyncio echo server plus a 5 ms heartbeat: no mpexec, no threads.
# With 3 or more busy clients, a write blocks the whole loop for ~10 s on rp2
# (docs/issues/rp2-lwip-send-stall.md). Runs on a WIZnet EVB-Pico (lwIP or TOE
# build) or a Pico 2 W (WiFi from /wifi.json). Every 10 s it prints
# "REP worst_ms <loop lateness> kb <echoed> live <open handlers> accepted <total>
# write_ms <slowest socket write> drain_ms <slowest drain()>", any socket write
# or drain() over 500 ms at once as "SLOW write|drain <ms> len <bytes> conn <n>
# ret <what the write returned>", and "CONN <n> claimed written <bytes>" when
# a connection ends. Each chunk goes to the socket's own write() first (as
# Stream.write() does when nothing is buffered), so a stall in lwIP's
# lwip_tcp_send() shows up as a slow write; drain() awaits POLLOUT, which
# yields to the loop. A write that takes 10 s returns the full length but
# sends nothing: compare "claimed written" with what echo-stall-host.py
# received.
#   mpremote connect PORT run tests/ad-hoc/echo-stall.py
# then, on the host: python tests/ad-hoc/echo-stall-host.py BOARD_IP 3 60
import asyncio, network, time, machine
t0 = time.ticks_ms()
wiz = getattr(network, "WIZNET6K", None) or getattr(network, "WIZNET5K", None)
if wiz:
    nic = wiz(); nic.active(True)
    if hasattr(nic, "ipconfig"):
        nic.ipconfig(dhcp4=True)
    else:                      # WIZnet TOE build: the chip's own stack, ifconfig only
        nic.ifconfig("dhcp")
else:
    import json
    c = json.load(open("/wifi.json"))
    nic = network.WLAN(network.STA_IF); nic.active(True); nic.config(pm=nic.PM_NONE)
    if not nic.isconnected():
        nic.connect(c["ssid"], c["key"])
def addr():
    return nic.ipconfig("addr4")[0] if hasattr(nic, "ipconfig") else nic.ifconfig()[0]
while not (nic.isconnected() and addr() != "0.0.0.0"):
    time.sleep_ms(100)
print("IP", addr(), "after", time.ticks_diff(time.ticks_ms(), t0), "ms")
worst = 0; nbytes = 0; live = 0; accepted = 0; wmax = 0; dmax = 0
async def echo(r, w):
    global nbytes, live, accepted, wmax, dmax
    live += 1; accepted += 1; me = accepted; sent = 0
    try:
        while True:
            d = await r.read(2048)
            if not d: break
            nbytes += len(d)
            t = time.ticks_ms()
            try:
                n = w.s.write(d); ret = n   # None: would block
            except OSError as e:
                n = None; ret = repr(e)
            dt = time.ticks_diff(time.ticks_ms(), t)
            wmax = max(wmax, dt)
            if dt > 500: print("SLOW write", dt, "len", len(d), "conn", me, "ret", ret)
            if n is None or n < len(d): w.write(d[n or 0:])   # the rest goes via drain()
            sent += len(d)
            t = time.ticks_ms(); await w.drain(); dt = time.ticks_diff(time.ticks_ms(), t)
            dmax = max(dmax, dt)
            if dt > 500: print("SLOW drain", dt, "len", len(d), "conn", me)
    except Exception as e:
        print("echo exc", repr(e))
    live -= 1
    print("CONN", me, "claimed written", sent)
    w.close()
    await w.wait_closed()      # MicroPython asyncio: close() is a no-op; this closes the socket
async def hb():
    global worst
    t = time.ticks_ms()
    while True:
        await asyncio.sleep_ms(5)
        n = time.ticks_ms(); late = time.ticks_diff(n, t) - 5; t = n
        if late > worst: worst = late
async def rep():
    global worst, nbytes, wmax, dmax
    while True:
        await asyncio.sleep(10)
        print("REP worst_ms", worst, "kb", nbytes // 1024, "live", live, "accepted", accepted,
              "write_ms", wmax, "drain_ms", dmax); worst = 0; nbytes = 0; wmax = 0; dmax = 0
async def main():
    await asyncio.start_server(echo, "0.0.0.0", 7008)
    asyncio.create_task(hb()); await rep()
asyncio.run(main())
