# A plain select.poll echo server (no asyncio) for WIZnet's TOE firmware,
# logging every poll event, accept, recv and send with the chip socket number
# (fd=), to see what asyncio sees. Drive it with toe-poll-host.py.
#   mpremote connect PORT run tests/ad-hoc/toe-poll.py
# Lines: "EV <name> fd <n> mask <m>", "ACCEPT ...", "RECV <name> <len or exc>",
# "SEND <name> <sent> of <len>", "CLOSE <name>", and every 2 s "IDLE" with
# the sockets still registered. A message starting b"BYE" makes the board
# close that connection itself.
import network, select, socket, time
t0 = time.ticks_ms()
nic = network.WIZNET6K(); nic.active(True)
if hasattr(nic, "ipconfig"):
    nic.ipconfig(dhcp4=True)
else:                       # TOE build: ifconfig only
    nic.ifconfig("dhcp")
def addr():
    return nic.ipconfig("addr4")[0] if hasattr(nic, "ipconfig") else nic.ifconfig()[0]
while not (nic.isconnected() and addr() != "0.0.0.0"):
    time.sleep_ms(100)
print("IP", addr(), "after", time.ticks_diff(time.ticks_ms(), t0), "ms")

def fd(s):
    r = repr(s)             # "<socket fd=N timeout=T ...>"
    i = r.find("fd=")
    return r[i + 3:r.find(" ", i)] if i >= 0 else "?"

def ms():
    return time.ticks_diff(time.ticks_ms(), t0)

srv = socket.socket()
srv.setblocking(False)
srv.bind(("0.0.0.0", 7008))
srv.listen(5)
print("LISTEN", repr(srv))
p = select.poll()
p.register(srv, select.POLLIN)
names = {id(srv): "srv"}; socks = {}; n = 0; last = ms()
while True:
    evs = p.poll(2000)
    if not evs and ms() - last >= 2000:
        last = ms()
        print("IDLE", ms(), "srv fd", fd(srv), "conns", [(k, fd(s)) for k, s in socks.items()])
    for s, m in evs:
        name = names.get(id(s), "?")
        print("EV", ms(), name, "fd", fd(s), "mask", m)
        if s is srv:
            try:
                c, a = srv.accept()
            except OSError as e:
                print("ACCEPT failed", repr(e), "srv now fd", fd(srv)); continue
            n += 1; cn = "c%d" % n
            try:
                c.setblocking(False)
            except OSError as e:
                print("SETBLOCKING", cn, repr(e))
            names[id(c)] = cn; socks[cn] = c
            p.register(c, select.POLLIN)
            print("ACCEPT", cn, "fd", fd(c), "from", a, "srv now fd", fd(srv), repr(srv))
            continue
        if m & ~select.POLLIN:
            print("FLAGS", name, "mask", m)
        try:
            d = s.recv(2048)
        except OSError as e:
            print("RECV", name, repr(e)); d = None
            if e.errno == 11:   # EAGAIN: poll said readable, recv disagreed
                continue
        if not d:
            print("RECV", name, "b'' -> CLOSE" if d == b"" else "error -> CLOSE")
            p.unregister(s); del socks[name]; s.close(); continue
        print("RECV", name, len(d))
        if d.startswith(b"BYE"):    # the client asks the board to close its side
            print("CLOSE", name, "on request"); p.unregister(s); del socks[name]; s.close()
            print("  srv fd", fd(srv), "conns", [(k, fd(x)) for k, x in socks.items()]); continue
        off = 0; t = ms()
        while off < len(d):
            try:
                k = s.send(d[off:])
            except OSError as e:
                if e.errno == 11:
                    time.sleep_ms(1); continue
                print("SEND", name, repr(e)); break
            off += k or 0
        print("SEND", name, off, "of", len(d), "in", ms() - t, "ms")
