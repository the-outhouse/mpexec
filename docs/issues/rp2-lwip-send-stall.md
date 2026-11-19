# rp2: a TCP write blocks the asyncio loop for ~10 s with 3+ busy connections

**Status:** draft, not filed (2026-11-19). Reproduced on stock v1.29.0 (Pico 2
W, WiFi), the v1.30.0-preview.298.g7622af7285 nightly (Pico 2 W), and
WIZnet's v1.27.0 and v1.29.0-WIZnet-timeout lwIP builds (W6100-EVB-Pico2,
Ethernet). To file at <https://github.com/micropython/micropython/issues>.

This was listed as a WIZnet candidate (`docs/boards/README.md`, "Known
limits"). Rechecked on 2026-11-19, it turned out to be rp2's lwIP in
MicroPython: the Pico 2 W on WiFi stalls just like the W6100.

## What it means here

- **The Outhouse Framework is affected on every rp2 board**, mpexec or not.
  With 3 or more connections each exchanging a few KB, a `write`/`drain`
  can hold the whole loop for 10 s, or 20 s when two retry loops run back
  to back. Clients time out and reconnect. 1–2 busy connections, or small
  messages (256 B to 2 KB), stay clean.
- **The limit of 5 connections at once is real** (`MEMP_NUM_TCP_PCB` is 5,
  and a 6th connect times out), but the listener recovers once one closes.
  An earlier note blamed a "dead listener" on the firmware. That was the
  test's own echo server, which called `writer.close()` without
  `await writer.wait_closed()`: on MicroPython `close()` is a no-op, so each
  short connection leaked a socket until a garbage collection. The
  Outhouse Framework's `src/lib/net/streams.py` already awaits
  `wait_closed()`, and so do mpexec's ad-hoc scripts.
- **What to do until it's fixed:** keep to one or two busy connections per
  node, and keep messages small. A firmware with bigger lwIP pools would
  help, since the RP2350 has room for them, but that means building our own.
- **WIZnet's TOE build** (the chip's own TCP stack, no lwIP) doesn't stall,
  and pushes ~380 KB/s to one client against lwIP's ~100. But it can't serve
  concurrent connections from asyncio: see
  [README.md](README.md#candidates).

## Results

`tests/ad-hoc/echo-stall.py` on the board, `echo-stall-host.py` on the host
(wired Ethernet; the Pico 2 W over WiFi), clients sending 1–8 KB payloads.
The loop's worst lateness is from the board's 5 ms heartbeat.

| board, firmware | 1 client | 2 clients | 3 clients | 4 clients |
|---|---|---|---|---|
| W6100, WIZnet v1.27.0 | 18 ms | 57 ms | **10.3 s** | **10.5 s** |
| W6100, WIZnet v1.29.0 lwIP | 16 ms | 103 ms | **10.0 s** | **10.4–20.0 s** |
| Pico 2 W, stock v1.28.0 | 7 ms | 55 ms | **10.0 s** | **10.5 s** |
| Pico 2 W, stock v1.29.0 | 47 ms | 53–56 ms | **10.0–10.7 s** | **10.5–10.7 s** |
| Pico 2 W, nightly v1.30.0-preview.298 | 7 ms | 8 ms | **10.4 s** | **10.0 s** |

- With 3–4 clients, round trips reach 10–16 s and 1–4 clients time out
  (15 s) in each run. 4 × 256 B and 3 × 2 KB ran clean on every build.
  2 × 8 KB was clean except for a 1.5 s stall on the nightly.
- One 60 s run of 3 clients on stock v1.29.0 only reached 1.5 s, so it's
  intermittent; every other 3- or 4-client run hit 10 s.
- The nightly has upstream's `6e79dcf9cc` ("Poll the stack while waiting for
  TCP send memory", PR #19627). It raised one client's throughput from 87 to
  140 KB/s but didn't stop the stalls.

## Likely cause, from the source (not proven)

- `lwip_tcp_send()` (`extmod/modlwip.c`): when `tcp_write()` returns
  `ERR_MEM`, it retries for up to 10 s, even on a non-blocking socket (its
  own comment says so). asyncio's writes go through it, so the loop is held
  for the whole time. Up to v1.29.0 it slept 50 ms per retry; since
  `6e79dcf9cc` it calls `poll_sockets()`.
- rp2's lwIP pools are small (`extmod/lwip-include/lwipopts_common.h`, the
  middle preset, plus lwIP defaults): `MEMP_NUM_TCP_SEG` 32 for all
  connections, `TCP_SND_QUEUELEN` 32 per connection (so one can take the
  whole pool), `PBUF_POOL_SIZE` 16 receive buffers, `MEMP_NUM_TCP_PCB` 5.
- So, on our reading, a few connections with several KB in flight use up the
  32 segments, and the next write hits `ERR_MEM`. While the loop sits in the
  retry, nobody reads the other connections. Their incoming data fills all
  16 receive buffers, so incoming ACKs have nowhere to land, no segment is
  ever freed, and the retry runs out its 10 s. That would explain why
  polling during the retry (`6e79dcf9cc`) doesn't help, and why the stalls
  last 10.0–10.7 s, or 20 s when two writes in a row retry.

## Draft for upstream

Ready to paste.

---

**Title:** rp2: with 3+ busy TCP connections, a socket write blocks the asyncio loop for ~10 s

**Port, boards, firmware**
- rp2, RP2350 (Arm).
- Pico 2 W (CYW43 WiFi): stock v1.28.0, v1.29.0, and the nightly
  v1.30.0-preview.298.g7622af7285 (2026-11-17).
- W6100-EVB-Pico2 (WIZnet Ethernet): WIZnet's v1.27.0 and v1.29.0 builds
  with lwIP.

**What happens**

An asyncio echo server with 3 or 4 clients, each sending 1–8 KB messages and
waiting for the echo, freezes for 10.0–10.7 s every 20–60 s (20 s when it
happens twice in a row). The whole loop stops: a 5 ms heartbeat task is
10 s late, and clients time out. With 1–2 clients, or 256 B–2 KB messages, it
runs clean.

**Reproduction**

On the board (any network that gives an address; WIZnet boards use
`network.WIZNET6K()`):

```python
import asyncio, network, time
nic = network.WLAN(network.STA_IF); nic.active(True)
nic.config(pm=nic.PM_NONE); nic.connect("SSID", "KEY")
while not nic.isconnected():
    time.sleep_ms(100)
print("IP", nic.ipconfig("addr4")[0])

worst = 0
async def echo(r, w):
    try:
        while True:
            d = await r.read(2048)
            if not d:
                break
            w.write(d)
            await w.drain()
    except Exception as e:
        print("echo", repr(e))
    w.close()
    await w.wait_closed()

async def heartbeat():
    global worst
    t = time.ticks_ms()
    while True:
        await asyncio.sleep_ms(5)
        n = time.ticks_ms(); worst = max(worst, time.ticks_diff(n, t) - 5); t = n

async def main():
    global worst
    await asyncio.start_server(echo, "0.0.0.0", 7008)
    asyncio.create_task(heartbeat())
    while True:
        await asyncio.sleep(10)
        print("loop worst late", worst, "ms"); worst = 0

asyncio.run(main())
```

On a PC, 4 clients (CPython):

```python
import os, random, socket, sys, threading, time
ip, n, dur = sys.argv[1], 4, 90
def client(i):
    s = socket.create_connection((ip, 7008), timeout=15)
    end = time.time() + dur
    while time.time() < end:
        p = os.urandom(random.randint(1024, 8192)); t = time.time(); s.sendall(p)
        got = b""
        while len(got) < len(p):
            got += s.recv(len(p) - len(got))
        if time.time() - t > 1:
            print("client %d: round trip %.1f s" % (i, time.time() - t))
ts = [threading.Thread(target=client, args=(i,)) for i in range(n)]
[t.start() for t in ts]; [t.join() for t in ts]
```

The board prints `loop worst late 10450 ms` (or similar) within a minute or
two, and clients report 10–15 s round trips or time out.

**Results** (worst loop lateness in each run)

| Board, firmware | 1 client | 2 clients | 3 clients | 4 clients |
|---|---|---|---|---|
| Pico 2 W, v1.28.0 | 7 ms | 55 ms | 10.0 s | 10.5 s |
| Pico 2 W, v1.29.0 | 47 ms | 53–56 ms | 10.0–10.7 s | 10.5–10.7 s |
| Pico 2 W, v1.30.0-preview.298 | 7 ms | 8 ms | 10.4 s | 10.0 s |
| W6100-EVB-Pico2, WIZnet v1.29.0 (lwIP) | 16 ms | 103 ms | 10.0 s | 10.4–20.0 s |

The nightly includes 6e79dcf9cc ("Poll the stack while waiting for TCP send
memory"), which made one connection faster (87 → 140 KB/s) but didn't stop
the stalls.

**Likely cause (from reading the source, not proven)**

- `lwip_tcp_send()` in `extmod/modlwip.c` retries `tcp_write()` on
  `ERR_MEM` for up to 10 s, even for a non-blocking socket, so an asyncio
  write holds the loop for that long.
- rp2 uses small pools: `MEMP_NUM_TCP_SEG` 32 shared by all connections,
  with `TCP_SND_QUEUELEN` 32 per connection, and `PBUF_POOL_SIZE` 16.
- So, on our reading: a few connections with several KB in flight use up the
  segments. While the loop is stuck in the retry, the other connections'
  incoming data is never read and fills the 16 receive buffers. Incoming
  ACKs are then dropped, nothing frees a segment, and the retry runs out its
  10 s.

Possible directions: return `MP_EAGAIN` from a non-blocking socket instead of
retrying (with the bytes not yet written, so asyncio's `drain()` waits on
`POLLOUT`); larger `MEMP_NUM_TCP_SEG`/`PBUF_POOL_SIZE` on RP2350, which has
520 KB of RAM; or limiting `TCP_SND_QUEUELEN` per connection so that one
connection can't take the whole segment pool. We're happy to test a branch
on these boards.

---
