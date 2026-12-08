# WIZnet TOE firmware: poll never wakes, no backlog, closes go unseen

**Status:** parked (2026-12-02): not filed, and not to be filed with WIZnet
(see [Where to report it](#where-to-report-it)). Found 2026-11-19, with a fix (the fork's
`wiznet-toe-sockets` branch) tested on the W6100-EVB-Pico2 and the
W5500-EVB-Pico-PoE (2026-11-20). Images for both boards, with the rp2 fixes
too, are in the fork's `v1.29.0-wiznet-mpexec.2` release. Found on WIZnet's
v1.29.0-WIZnet-timeout TOE build for the W6100-EVB-Pico2
(`TOE-W6100_EVB_PICO2-v1.29.0-preview.uf2`, sha256 `4694d10d…a9c42b`,
source `fix-wiznet-timeout` @ `7395f7408`, still its latest).

## Where to report it

Checked 2026-12-02.

- **Not WIZnet's repo.** WIZnet-ioNIC/WIZnet-EVB-Pico-micropython has
  issues and discussions turned off, and its one pull request (#1,
  2026-10-05) has had no response.
- **The code is moving into MicroPython.** WIZnet is merging its TOE
  socket work into upstream's `extmod/network_wiznet5k.c` (there's no
  `network_wiznet6k.c` upstream): #19713 (merged 2026-09-17) switched it to
  upstream ioLibrary; **micropython#19985** (open since 2026-11-20, by
  `wiznet-grace`, no review yet) brings in `fix-wiznet-timeout`'s socket
  timeouts, `b""` and `POLLHUP` after a peer close, `setsockopt()`, DNS
  timeouts and static `ifconfig()`; #19984 adds the EVB-Pico2 boards and
  the W6100-EVB-Pico.
- **Against the findings below:** #19985 may cover 4 (`POLLHUP` on a peer
  close) and 6 (timeouts); nothing in it touches 1 (poll never wakes), 3
  (no backlog) or 5 (no FIN). 2 is micropython#20064.
- **The fix doesn't apply as is:** `8ccbcb943` is against WIZnet's
  `network_wiznet6k.c`, not upstream's `network_wiznet5k.c`.

**When picked up:**
1. Build upstream master with #19985 in TOE mode (`MICROPY_PY_LWIP=0`) for
   the W5500-EVB-Pico (mpfreezer builds a PR head with `--repo` and
   `--ref` naming a branch that holds it; check whether the W6100 builds
   before #19984 merges), and
   rerun `toe-poll.py` and `echo-stall` to see which findings remain.
2. Post what's left as a comment on #19985, linking #20064 for the spin.
3. Port the fix onto upstream's `network_wiznet5k.c` as a follow-up PR once
   #19985 settles.

"TOE" builds use the chip's own TCP/IP stack (the TCP offload engine)
through the socket calls in `extmod/network_wiznet6k.c`, with no lwIP on the
RP2350. They're fast: an echo to one client runs at ~380 KB/s, against ~100
for the lwIP build, with no loop stalls
([rp2-lwip-send-stall.md](rp2-lwip-send-stall.md)). But on WIZnet's build an
asyncio server serves one client at a time and never sees a client leave.
A plain `select.poll` server (`tests/ad-hoc/toe-poll.py`, with
`toe-poll-host.py`) splits that into the driver bugs below.

## What it means here

- **WIZnet's TOE build isn't usable for the Outhouse Framework's servers.**
- **The patched build is.** `firmware/rp2/wiznet-toe/` builds WIZnet's
  source with the fix. With it, 4 asyncio clients get
  ~101 KB/s each (~400 KB/s in all) with the loop's worst lateness at 17 ms
  on the W6100 (~79 KB/s each and 18 ms on the RP2040 W5500),
  no lost bytes and every close seen, where lwIP stalls for 10 s and drops
  data. Results are in [its README](../../firmware/rp2/wiznet-toe/README.md#results-w6100-evb-pico2-2026-11-19).
- **Limits that stay:** 8 chip sockets in all (connections, a server's
  spare listeners, outgoing connections, DNS and DHCP share them), and 2 KB
  of chip buffer per socket each way.

## Findings

From `toe-poll.py` runs on 2026-11-19 (W6100-EVB-Pico2, wired Ethernet), and
the source at `7395f7408`. Function names are from `network_wiznet6k.c`,
which the W6100 boards use; `network_wiznet5k.c` has the same code.

1. **`poll()` doesn't wake when data arrives.** It only notices on its
   timeout, so data waits up to the full timeout: 2 s with `poll(2000)`, and
   20 echoes to one client took 39 s. rp2's `poll` checks each object once,
   then sleeps in `mp_event_wait_ms()` until an interrupt (in
   `extmod/modselect.c`). lwIP builds get one from the chip's INTn pin and
   lwIP's timer; the TOE build sets up neither. An asyncio loop with no
   timers would wait forever.
2. **…except that with core 1 running it spins.** Every chip access takes
   MicroPython's atomic section (`wizchip_cris_enter`). With a thread on
   core 1, that's a recursive mutex whose release
   (`recursive_mutex_exit_and_restore_interrupts()` in
   `ports/rp2/mutex_extra.c`) sends a SEV, so poll's WFE returns at once.
   With a listening socket in the poll set, poll then makes 14,000–27,000
   passes a second, each reading the chip over SPI, and an allocation-free
   loop on core 1 runs 23 % (W6100) to 39 % (W5500) slower. It happens on RP2040 (W5500) as well
   as RP2350 (W6100), and building with hardware spinlocks doesn't change
   it, so it isn't [rp2350-poll-spin.md](rp2350-poll-spin.md). It's
   MicroPython's ([rp2-atomic-section-sev.md](rp2-atomic-section-sev.md));
   stock MicroPython's WIZNET5K in TOE mode spins the same way.
3. **No backlog: other clients are refused until `accept()` runs.**
   `wiznet6k_socket_accept()` turns the listening chip socket into the
   connection and only then opens a new listener. Meanwhile the chip has
   nothing listening on the port, so every connect is refused. With 4
   clients connecting together, 3 were refused at once. And the listener
   reads as ready only when it holds received bytes, so a client that
   connects and waits for the server to speak first holds the gap open
   indefinitely.
4. **A client's close is never seen.** `wiznet6k_socket_ioctl()` reports
   `POLLIN` only when `Sn_RX_RSR` is non-zero, not in `SOCK_CLOSE_WAIT` or
   `SOCK_CLOSED`, so the read that would return `b""` never happens. A
   closed client's socket stays registered with no event, until the chip's 8
   sockets run out. (`recv()` itself does return `b""` on a closed socket;
   it's only never called.)
5. **The board's close doesn't send a FIN.** `close()` goes to ioLibrary's
   `close()`, which issues `Sn_CR_CLOSE` only, and the driver never calls
   `disconnect()` (`Sn_CR_DISCON`). Clients that had sent a final message saw
   either nothing (a 3 s timeout) or a reset, about half each.
6. **A non-blocking listener turns blocking after the first accept.** The
   reopened listener keeps `timeout=0` in the socket object, but its new
   chip socket's entry in `socket_timeout_ms[]` is reset to blocking
   (`wiznet6k_socket_socket()`), and `accept()` reads the table. A second
   `accept()` with nothing pending blocked for 5.2–6 s until the next
   client, instead of raising `EAGAIN`.

Smaller ones, from the source:
- `accept()` returns the board's own port as the peer's
  (`('192.168.1.141', 7008)`): it reads `Sn_PORTR`, not `Sn_DPORTR`.
- When `recv()` or `send()` finds the peer gone, it closes the chip socket
  itself but leaves its number in the socket object. The object's own
  `close()` (or its finaliser) later closes that number again, which by then
  may belong to another socket; and polling it reads that socket's state.
- DNS always uses chip socket 2 and DHCP socket 1, whatever holds them.

## The fix

The `wiznet-toe-sockets` branch, in the TOE half of
`network_wiznet6k.c` only, with the details in
[its README](../../firmware/rp2/wiznet-toe/README.md#what-the-fix-changes):
- each poll of a socket arms a 2 ms one-shot soft timer, so poll wakes to
  re-read the chip (1);
- each socket's poll result comes from the chip at most once a millisecond,
  so the passes in between post no event and poll sleeps (2);
- a listening socket keeps up to `min(backlog, 4)` chip sockets listening on
  its port, accepts from whichever has a connection, and tops up from free
  chip sockets (3);
- a listener is readable once a connection waits, and a connection once its
  peer has closed or reset (3, 4);
- `close()` sends a FIN and frees the chip socket when the handshake ends
  (5);
- the listener's timeout lives with the server, not a chip socket (6);
- the smaller ones: `Sn_DPORTR`, a closed socket forgets its number, and DNS
  and DHCP claim a free chip socket.

Without the patch, workarounds are a short periodic task in the loop (for
1), clients that retry refused connects and speak first (3), and idle
timeouts on both sides (4, 5).

## Draft for WIZnet

Written for WIZnet's repo, which takes no issues; kept as the basis for
the comment on #19985 once the findings are rechecked there.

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

**Cause, from the source** (`extmod/network_wiznet6k.c`; `network_wiznet5k.c` has the same code)

1. rp2's `poll` (`extmod/modselect.c`, the non-POSIX path) checks each
   object once, then sleeps in `mp_event_wait_ms()` until an interrupt.
   Nothing in TOE mode interrupts when the chip has data or a state change.
   (With a thread on core 1 the opposite happens: every chip access takes
   MicroPython's atomic section, whose mutex sends a SEV on release, so poll
   spins at 14,000–27,000 passes a second reading the chip.)
2. `wiznet6k_socket_accept()` turns the listening chip socket into the
   connection and opens a new listener only then, so there's no backlog.
3. `wiznet6k_socket_ioctl()` sets `MP_STREAM_POLL_RD` only if
   `getSn_RX_RSR() != 0`: not for a listener whose socket is
   `SOCK_ESTABLISHED` with nothing received yet, nor in `SOCK_CLOSE_WAIT` or
   `SOCK_CLOSED`, where `recv()` would return 0.
4. `wiznet6k_socket_close()` calls ioLibrary's `close()` (`Sn_CR_CLOSE`)
   without `disconnect()` (`Sn_CR_DISCON`), so no FIN is sent.
5. In accept, the new listener's `wiznet6k_socket_socket()` resets
   `socket_timeout_ms[sn]` to blocking.

And the peer port is read with `getSn_PORTR()` rather than `getSn_DPORTR()`.

**A fix**, one commit on `7395f7408`
([`8ccbcb943`](https://github.com/the-outhouse/micropython/commit/8ccbcb943), which we can open as a PR), tested on
a W6100-EVB-Pico2 and a W5500-EVB-Pico (the W5500 boards build the same
driver). In the TOE half of `network_wiznet6k.c` only, it:
- arms a 2 ms one-shot soft timer on each socket poll, so poll wakes to
  re-read the chip, and reads each socket's state from the chip at most once
  a millisecond, so poll doesn't spin with core 1 running;
- keeps up to `min(backlog, 4)` chip sockets listening per listening socket,
  topped up from free ones;
- reports a listener readable once a connection waits, and a connection
  once its peer closed;
- sends a FIN on close, and frees the chip socket when the handshake ends;
- keeps the listener's timeout, reports `Sn_DPORTR`, forgets a closed
  socket's number, and gives DNS and DHCP a free chip socket rather than
  sockets 2 and 1.

With it, the reproduction above gives: all connects accepted, data noticed
as it arrives, the real peer ports, `EAGAIN` from the second `accept()`, and
`a`'s close seen at once. An asyncio echo server with 4 clients sending
1–8 KB ran at ~101 KB/s per client (~400 KB/s in all) for 2 minutes, with
every byte returned and every close seen; on the unpatched build 3 of the 4
are refused.

On the W5500-EVB-Pico (RP2040) the same tests pass, at ~79 KB/s per client
with 4 clients.

We're happy to test a branch on a W6100-EVB-Pico2 or a W5500-EVB-Pico.

---
