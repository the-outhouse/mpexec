# WIZnet TOE firmware: poll never wakes, no backlog, closes go unseen

**Status:** draft, not filed (2026-11-19). Found on WIZnet's
v1.29.0-WIZnet-timeout TOE build for the W6100-EVB-Pico2
(`TOE-W6100_EVB_PICO2-v1.29.0-preview.uf2`, sha256 `4694d10d…a9c42b`,
source `fix-wiznet-timeout` @ `7395f7408`). To file at
<https://github.com/WIZnet-ioNIC/WIZnet-EVB-Pico-micropython/issues>.

"TOE" builds use the chip's own TCP/IP stack (the TCP offload engine)
through `extmod/network_wiznet5k.c`'s socket calls, with no lwIP on the
RP2350. They're fast: an echo to one client ran at ~380 KB/s, against ~100
for the lwIP build, with no loop stalls
([rp2-lwip-send-stall.md](rp2-lwip-send-stall.md)). But an asyncio server on
them serves one client at a time and never sees a client leave. A plain
`select.poll` server (`tests/ad-hoc/toe-poll.py`, with
`toe-poll-host.py`) splits that into five driver bugs.

## What it means here

- **Not usable for the Outhouse Framework's servers as it is**, so the
  W6100 stays on WIZnet's lwIP build.
- **It works for one long-lived connection that the client opens and
  speaks on first**, kept moving by a short periodic task (the 5 ms
  heartbeat in `echo-stall.py` is what gave ~380 KB/s). Even then a closed
  peer is never noticed, and the board's own close doesn't tell the peer.
- **Getting the speed with several clients needs the driver fixed.** The
  fixes look small (below). Building WIZnet's fork ourselves to try them is
  the next step if we want TOE.

## Findings

From `toe-poll.py` runs on 2026-11-19 (W6100-EVB-Pico2, wired Ethernet), and
the source at `7395f7408`:

1. **`poll()` doesn't wake when data arrives.** It only notices on its
   timeout, so data waits up to the full timeout: 2 s with `poll(2000)`, and
   20 echoes to one client took 39 s. rp2's `poll` checks each object once,
   then sleeps in `mp_event_wait_ms()` until something posts an event (in
   `extmod/modselect.c`). lwIP builds post one from the network interrupt;
   the TOE build posts nothing. An asyncio loop with no timers would wait
   forever.
2. **No backlog: other clients are refused until `accept()` runs.**
   `wiznet5k_socket_accept()` turns the listening chip socket into the
   connection and only then opens a new listener. Meanwhile the chip has
   nothing listening on the port, so every connect is refused. With 4
   clients connecting together, 3 were refused at once. And the listener
   reads as ready only when it holds received bytes, so a client that
   connects and waits for the server to speak first holds the gap open
   indefinitely.
3. **A client's close is never seen.** `wiznet5k_socket_ioctl()` reports
   `POLLIN` only when `Sn_RX_RSR` is non-zero, not in `SOCK_CLOSE_WAIT` or
   `SOCK_CLOSED`, so the read that would return `b""` never happens. In the
   runs, a closed client's socket stayed registered with no event for as
   long as we watched (4–12 s, and for good in the asyncio runs), until the
   chip's 8 sockets ran out. (`recv()` itself does return `b""` on a closed
   socket; it's only never called.)
4. **The board's close doesn't send a FIN.** `close()` goes to ioLibrary's
   `close()`, which issues `Sn_CR_CLOSE` only, and the driver never calls
   `disconnect()` (`Sn_CR_DISCON`). Clients that had sent a final message saw
   either nothing (a 3 s timeout) or a reset, about half each.
5. **A non-blocking listener turns blocking after the first accept.** The
   reopened listener keeps `timeout=0` in the socket object, but its new
   chip socket's entry in `socket_timeout_ms[]` is reset to blocking
   (`wiznet5k_socket_socket()`), and `accept()` reads the table. A second
   `accept()` with nothing pending blocked for 5.2–6 s until the next
   client, instead of raising `EAGAIN`.

Also, `accept()` returns the board's own port as the peer's
(`('192.168.1.141', 7008)`): it reads `Sn_PORT`, not `Sn_DPORT`.

## Workarounds (untested unless said)

- For 1: keep a short periodic task (2–5 ms) in the asyncio loop, so its
  poll timeout stays short. Tested: it's what the 5 ms heartbeat did. It
  costs CPU and adds up to that period to each wake-up.
- For 2: clients retry refused connects, and speak first.
- For 3: an idle timeout per connection, or a periodic non-blocking
  `recv()` probe, which returns `b""` once the peer has gone.
- For 4: peers need their own idle timeouts.
- For 5: call `srv.setblocking(False)` again after each `accept()`, which
  rewrites the table entry for the new chip socket. asyncio's `start_server`
  doesn't, but only calls `accept()` once poll says ready, so it rarely
  matters there.

## Draft for WIZnet

Ready to paste.

---

**Title:** TOE build: poll() doesn't wake on socket events, listener has no backlog, closes aren't seen

**Firmware:** v1.29.0-WIZnet-timeout, TOE build for W6100-EVB-Pico2
(`TOE-W6100_EVB_PICO2-v1.29.0-preview.uf2`, `fix-wiznet-timeout` @
7395f7408).

**What happens**

An asyncio server on the TOE build serves only one client at a time, and
never notices a client disconnecting, until the chip's sockets run out.
With plain `select.poll`, it comes down to these:

1. `poll()` returns only on its timeout, never when data arrives.
2. While a new connection waits for `accept()`, other connects are refused.
3. A client's close never makes the socket readable.
4. `socket.close()` sends no FIN.
5. After one `accept()`, a non-blocking listening socket blocks in
   `accept()`.

Also, `accept()` reports the local port as the peer's port.

**Reproduction**

On the board:

```python
import network, select, socket, time
nic = network.WIZNET6K(); nic.active(True); nic.ifconfig("dhcp")
while not (nic.isconnected() and nic.ifconfig()[0] != "0.0.0.0"):
    time.sleep_ms(100)
print("IP", nic.ifconfig()[0])
srv = socket.socket(); srv.setblocking(False)
srv.bind(("0.0.0.0", 7008)); srv.listen(5)
p = select.poll(); p.register(srv, select.POLLIN)
t0 = time.ticks_ms(); first = True
def now():
    return time.ticks_diff(time.ticks_ms(), t0)
while True:
    evs = p.poll(5000)
    print(now(), "poll returned", len(evs), "events")
    for s, ev in evs:
        if s is srv:
            c, a = srv.accept(); c.setblocking(False); p.register(c, select.POLLIN)
            print(now(), "accepted, peer", a, repr(srv))
            if first:
                first = False; t = time.ticks_ms()
                try:
                    srv.accept(); r = "got a connection"
                except OSError as e:
                    r = repr(e)
                print(now(), "accept() on the non-blocking listener, nothing pending:",
                      r, "after", time.ticks_diff(time.ticks_ms(), t), "ms")
        else:
            d = s.recv(512); print(now(), "recv", d)
            if d:
                s.send(d)
            else:
                p.unregister(s); s.close()
```

On a PC (CPython), started just after the board prints its IP:

```python
import socket, sys, time
ip = sys.argv[1]; t0 = time.time()
def say(*a):
    print("%.1f s" % (time.time() - t0), *a, flush=True)
a = socket.create_connection((ip, 7008), timeout=15); a.sendall(b"hello")
say("a connected and sent")
for i in range(3):
    try:
        socket.create_connection((ip, 7008), timeout=5); say("b connected")
    except OSError as e:
        say("b:", repr(e))
time.sleep(8)
c = socket.create_connection((ip, 7008), timeout=5); c.sendall(b"c"); say("c connected and sent")
say("a echo:", a.recv(16))
a.close(); say("a closed")
time.sleep(12); say("done")
```

Output (PC, then board):

```
0.0 s a connected and sent
0.0 s b: ConnectionRefusedError(111, 'Connection refused')
0.0 s b: ConnectionRefusedError(111, 'Connection refused')
0.0 s b: ConnectionRefusedError(111, 'Connection refused')
8.0 s c connected and sent
8.0 s a echo: b'hello'
8.0 s a closed
20.0 s done
```

```
5000 poll returned 1 events
5001 accepted, peer ('192.168.1.141', 7008) <socket fd=1 timeout=0 domain=1 type=1 proto=0 bound=false>
10222 accept() on the non-blocking listener, nothing pending: got a connection after 5221 ms
10222 poll returned 1 events
10223 recv b'hello'
15223 poll returned 0 events
20223 poll returned 0 events
```

- `a`'s data arrived at once, but `poll(5000)` returned only at its
  timeout (1).
- `b` was refused while `a` waited for `accept()` (2).
- The peer is reported with port 7008, the server's own.
- The second `accept()` blocked for 5.2 s until `c` connected, although the
  socket reports `timeout=0` (5).
- `a` closed at 8 s, and later polls return no event for it (3).

With asyncio the effects are: one client served at a time, each wake-up
delayed to the next timer, and handler tasks that never end.

**Cause, from the source**

1. rp2's `poll` (`extmod/modselect.c`, the non-POSIX path) checks each
   object once, then sleeps in `mp_event_wait_ms()`. Nothing in the TOE
   driver posts an event when the chip has data or a state change. Polling
   the chip's interrupt status in a soft timer or on the INTn pin, and
   posting an event, would wake it.
2. `wiznet5k_socket_accept()` turns the listening chip socket into the
   connection and opens a new listener only then. Several chip sockets can
   listen on the same port, so keeping `backlog` of them in `SOCK_LISTEN`
   would give a real backlog. Readiness of the listener could also be
   reported on `SOCK_ESTABLISHED`, not on received bytes, so a client that
   waits for the server to speak first is accepted.
3. `wiznet5k_socket_ioctl()` sets `MP_STREAM_POLL_RD` only if
   `getSn_RX_RSR() != 0`. It could also set it (and `MP_STREAM_POLL_HUP`)
   when `getSn_SR()` is `SOCK_CLOSE_WAIT` or `SOCK_CLOSED`; `recv()` already
   returns 0 then.
4. `wiznet5k_socket_close()` calls ioLibrary's `close()` (`Sn_CR_CLOSE`)
   without `disconnect()` (`Sn_CR_DISCON`) first, so no FIN is sent.
5. In accept, the new listener's `wiznet5k_socket_socket()` resets
   `socket_timeout_ms[sn]` to blocking. Copying the old socket's `timeout`
   into the new entry would keep it non-blocking.

And for the peer address, `getSn_DPORT()` rather than `getSn_PORT()`.

We're happy to test a branch on a W6100-EVB-Pico2.

---
