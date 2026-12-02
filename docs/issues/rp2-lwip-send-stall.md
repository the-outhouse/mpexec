# modlwip: a TCP write that waits 10 s for memory blocks the loop, then drops its data

**Status:** raised upstream (2026-12-02). The stall is micropython#19704
(and #19746 for timed sockets), fixed in PR #19705, under review. The data
loss, which those miss, is a comment on that PR with the fix
([#issuecomment-7341153990](https://github.com/micropython/micropython/pull/19705#issuecomment-7341153990)).
Reproduced on stock v1.29.0 (Pico 2 W, WiFi), the
v1.30.0-preview.298.g7622af7285 nightly (Pico 2 W), and WIZnet's v1.27.0
and v1.29.0-WIZnet-timeout lwIP builds (W6100-EVB-Pico2, Ethernet). The
data loss was checked on stock v1.29.0 and the nightly, and current master
has the same code.

It's in MicroPython's lwIP binding (`extmod/modlwip.c`), which rp2 uses,
not in a network driver: the Pico 2 W on WiFi and the W6100 on Ethernet
behave the same.

There are two problems, in the same function, `lwip_tcp_send()`:

1. **The stall.** When lwIP has no memory to queue the data, a socket write
   retries for up to 10 s, even on a non-blocking socket, so an asyncio write
   holds the whole loop. With 3 or more busy connections, rp2's small lwIP
   pools run out, and the memory often doesn't come back for the whole 10 s.
2. **The data loss.** When the 10 s run out, the write returns the full
   length as if it had sent everything, but nothing was queued. Those bytes
   are gone and the stream carries on without them. This is the worse of the
   two: a lost chunk silently corrupts whatever protocol is on top.

## What it means here

- **The Outhouse Framework is affected on every rp2 board**, mpexec or not.
  With 3 or more connections each exchanging a few KB, a write can hold the
  loop for 10 s, or 20 s when two in a row hit the limit. Then that write's
  bytes are lost, so the peer waits for data that never comes, times out, or
  misreads the stream. 1–2 busy connections, or small messages (256 B to
  2 KB), stay clean.
- **What to do until it's fixed:**
  - keep to one or two busy connections per node, and keep messages small;
  - frame messages with a length and a timeout, so a lost chunk shows up as
    an error rather than a misread;
  - optionally, time each socket write: one that took 10 s has lost its
    data, so close that connection rather than carry on with a broken
    stream.

  A firmware with bigger lwIP pools would make the limit less likely to be
  hit (the RP2350 has room for them), but that means building our own.
- **rp2 allows 5 TCP connections at once** (`MEMP_NUM_TCP_PCB`); a 6th
  connect times out, and the listener recovers once one closes. Closing
  counts only after `await writer.wait_closed()`: on MicroPython
  `writer.close()` alone is a no-op, and the socket stays open until a
  garbage collection. The Outhouse Framework's `src/lib/net/streams.py`
  already awaits it, and so do mpexec's ad-hoc scripts.
- **WIZnet's TOE build** (the chip's own TCP stack, no lwIP) has neither
  problem, and pushes ~380 KB/s to one client against lwIP's ~100. But it
  can't serve concurrent connections from asyncio: see
  [wiznet-toe-sockets.md](wiznet-toe-sockets.md).

## Results

`tests/ad-hoc/echo-stall.py` on the board, `echo-stall-host.py` on the host
(wired Ethernet; the Pico 2 W over WiFi), clients sending 1–8 KB payloads.

**The stall**, as the loop's worst lateness from the board's 5 ms heartbeat:

| board, firmware | 1 client | 2 clients | 3 clients | 4 clients |
|---|---|---|---|---|
| W6100, WIZnet v1.27.0 | 18 ms | 57 ms | **10.3 s** | **10.5 s** |
| W6100, WIZnet v1.29.0 lwIP | 16 ms | 103 ms | **10.0 s** | **10.4–20.0 s** |
| Pico 2 W, stock v1.28.0 | 7 ms | 55 ms | **10.0 s** | **10.5 s** |
| Pico 2 W, stock v1.29.0 | 47 ms | 53–56 ms | **10.0–10.7 s** | **10.5–10.7 s** |
| Pico 2 W, nightly v1.30.0-preview.298 | 7 ms | 8 ms | **10.4 s** | **10.0 s** |

- With 3–4 clients, round trips reach 10–16 s. 4 × 256 B and 3 × 2 KB ran
  clean on every build. 2 × 8 KB was clean except for a 1.5 s stall on the
  nightly.
- One 60 s run of 3 clients on stock v1.29.0 only reached 1.5 s, so it's
  intermittent; every other 3- or 4-client run hit 10 s.
- The nightly has upstream's `6e79dcf9cc` ("Poll the stack while waiting for
  TCP send memory", PR #19627). It raised one client's throughput from 87 to
  140 KB/s but didn't stop the stalls.
- On v1.29.0, the slowest write in nearly every 10 s window is 51–52 ms,
  even with 2 clients: one 50 ms retry, so running out of memory is routine
  there and only becomes a stall when it lasts.

**Where the time goes** (2026-11-19, Pico 2 W, stock v1.29.0 and the
nightly). The board script times each socket write. Every stall is one
`write()` of 0.8–2 KB that takes 10,000 ms (10,001 ms on the nightly), which
is the retry's limit. Each of those returned the full length, with no
exception.

**The data loss.** The host clients use a 60 s timeout, which outlasts any
stall, and the board counts the bytes each connection's writes claimed to
send:

| firmware, run | 10 s writes | clients missing bytes | missing |
|---|---|---|---|
| v1.29.0, 4 × 120 s | 2 | 2 of 4 | 2,048 and 2,048 |
| v1.29.0, 4 × 90 s | 2 | 2 of 4 | 2,048 and 2,048 |
| nightly, 4 × 120 s | 2 | 2 of 4 | 2,048 and 2,048 |
| nightly, 4 × 120 s | 2 | 2 of 4 | 1,268 and 2,048 |
| v1.29.0, 4 × 120 s, the draft's scripts below | 2 | 2 of 4 | 2,048 and 2,048 |

- Each short client is missing exactly the length of a 10 s write on its
  own connection, and the board's "claimed written" equals what that
  client sent. Waiting another 60 s brings nothing.
- Writes that took 0.5–5 s (the memory came back in time) lost nothing.
- The clients that lost nothing ran on at full speed to the end, so only
  the connection whose write hit the limit is damaged.

## Cause

From `extmod/modlwip.c`, matching the results above:

- `lwip_tcp_send()` calls `tcp_write()`. On `ERR_MEM` it calls
  `tcp_output()` and tries again, for up to 10 s, even on a non-blocking
  socket (its own comment says so). Up to v1.29.0 that's 200 tries with
  `mp_hal_delay_ms(50)` between; since `6e79dcf9cc` it calls
  `poll_sockets()` and checks the time.
- **The loss:** when time runs out, the loop exits right after
  `err = tcp_output(...)`, which is `ERR_OK`. So `err` no longer holds
  `ERR_MEM`, and the function goes on to return `write_len`. The last
  `tcp_write()` failed, so none of those bytes were queued. Both the v1.29.0
  loop and master's have this exit.
- **The fix for the loss:** keep `tcp_output()`'s result in its own
  variable (`err_t out`, copied into `err` only when it fails), so `err`
  still holds `tcp_write()`'s `ERR_MEM` at the timeout and the caller gets
  `ENOMEM`. That covers both forms of the loop.
- The only way a write returns the full length after exactly the 10 s limit
  is that exit, so the stall is in this retry, not in the wait for send
  buffer before it (which returns `EAGAIN` on a non-blocking socket).
- **Why the memory doesn't come back, from reading the code (not
  proven):** rp2's lwIP pools are small (`extmod/lwip-include/lwipopts_common.h`,
  the middle preset, plus lwIP defaults). They are `MEMP_NUM_TCP_SEG` 32 for
  all connections, `TCP_SND_QUEUELEN` 32 per connection (so one can take the
  whole pool), `PBUF_POOL_SIZE` 16 receive buffers and `MEMP_NUM_TCP_PCB` 5.
  A few connections with several KB in flight use up the 32 segments. While
  the loop sits in the retry, nobody reads the other connections. Their
  incoming data fills all 16 receive buffers, so incoming ACKs have nowhere
  to land and no segment is freed. That would also explain why polling
  during the retry (`6e79dcf9cc`) doesn't help.

## Draft for a separate issue

Kept in case the loss needs its own issue (if #19705 stalls, or lands
without the fix).

---

**Title:** extmod/modlwip: a TCP send that waits 10 s for memory returns success but drops the data (and blocks a non-blocking socket)

**Port, boards, firmware**
- rp2, RP2350 (Arm).
- Pico 2 W (CYW43 WiFi): stock v1.28.0, v1.29.0, and the nightly
  v1.30.0-preview.298.g7622af7285 (2026-11-17).
- W6100-EVB-Pico2 (WIZnet Ethernet): WIZnet's v1.27.0 and v1.29.0 builds
  with lwIP.

**What happens**

An asyncio echo server with 3 or 4 clients, each sending 1–8 KB messages and
waiting for the echo:

1. Every 20–60 s, one `sock.write()` of up to 2 KB takes 10,000 ms. The
   socket is non-blocking (asyncio's), but the whole loop stops: a 5 ms
   heartbeat task is 10 s late.
2. That write then returns the full length, but the bytes are never sent.
   The client is missing exactly that many bytes, for good (a 60 s timeout
   doesn't bring them), while the board believes it echoed everything.

With 1–2 clients, or 256 B–2 KB messages, it runs clean.

**Cause**

In `lwip_tcp_send()`, the `ERR_MEM` retry loop ends on the 10 s limit right
after `err = tcp_output(...)`, which is `ERR_OK`:

```c
    for (;;) {
        err = tcp_write(socket->pcb.tcp, buf, write_len, TCP_WRITE_FLAG_COPY);
        if (err != ERR_MEM) {
            break;
        }
        err = tcp_output(socket->pcb.tcp);
        if (err != ERR_OK) {
            break;
        }
        if (mp_hal_ticks_ms() - write_start > 10000U) {
            break;              // err is ERR_OK here, but nothing was queued
        }
        ...
    }
    ...
    return write_len;           // reported as sent
```

v1.29.0's `for (int i = 0; i < 200; ++i)` loop ends the same way. The fix
for the loss is to keep `tcp_output()`'s result in its own variable, so
`err` still holds `tcp_write()`'s `ERR_MEM` when the loop ends and the
caller gets `ENOMEM`:

```c
        err_t out = tcp_output(socket->pcb.tcp);
        if (out != ERR_OK) {
            err = out;
            break;
        }
```

The 10 s block on a non-blocking socket is the other half: #19704, with
`EAGAIN` on `ERR_MEM` in PR #19705.

Why the memory doesn't come back on rp2, from reading the code: the pools are
small (`MEMP_NUM_TCP_SEG` 32 shared by all connections, `TCP_SND_QUEUELEN`
32 per connection, `PBUF_POOL_SIZE` 16). While the loop is stuck in the
retry, the other connections' incoming data isn't read and fills the 16
receive buffers, so incoming ACKs are dropped and nothing frees a segment.
Larger pools on RP2350 (520 KB of RAM) would make it rarer.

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

conns = 0
async def echo(r, w):
    global conns
    conns += 1; me = conns; sent = 0
    try:
        while True:
            d = await r.read(2048)
            if not d:
                break
            t = time.ticks_ms()
            n = w.s.write(d)            # what Stream.write() does first
            dt = time.ticks_diff(time.ticks_ms(), t)
            if dt > 500:
                print("conn", me, "write of", len(d), "took", dt, "ms, returned", n)
            if n is None or n < len(d):
                w.write(d[n or 0:])
            await w.drain()
            sent += len(d)
    except Exception as e:
        print("echo", repr(e))
    print("conn", me, "claimed written", sent)
    w.close()
    await w.wait_closed()

async def main():
    await asyncio.start_server(echo, "0.0.0.0", 7008)
    while True:
        await asyncio.sleep(10)

asyncio.run(main())
```

On a PC, 4 clients (CPython):

```python
import os, random, socket, sys, threading, time
ip, n, dur = sys.argv[1], 4, 120
def client(i):
    s = socket.create_connection((ip, 7008), timeout=60)
    sent = got_total = 0; got = b""
    end = time.time() + dur
    try:
        while time.time() < end:
            p = os.urandom(random.randint(1024, 8192)); s.sendall(p); sent += len(p)
            got = b""
            while len(got) < len(p):
                got += s.recv(len(p) - len(got))
            got_total += len(got)
    except Exception as e:
        got_total += len(got)
        print("client %d %r" % (i, e))
    print("client %d sent %d got back %d (%d missing)" % (i, sent, got_total, sent - got_total))
    s.close()
ts = [threading.Thread(target=client, args=(i,)) for i in range(n)]
[t.start() for t in ts]; [t.join() for t in ts]
```

Typical output: the board prints `conn 3 write of 2048 took 10000 ms,
returned 2048`, and the client on that connection times out with
`(2048 missing)`. Its `sent` matches the board's `claimed written`.

**Results**

| Board, firmware | 1 client | 2 clients | 3 clients | 4 clients |
|---|---|---|---|---|
| Pico 2 W, v1.28.0 | 7 ms | 55 ms | 10.0 s | 10.5 s |
| Pico 2 W, v1.29.0 | 47 ms | 53–56 ms | 10.0–10.7 s | 10.5–10.7 s |
| Pico 2 W, v1.30.0-preview.298 | 7 ms | 8 ms | 10.4 s | 10.0 s |
| W6100-EVB-Pico2, WIZnet v1.29.0 (lwIP) | 16 ms | 103 ms | 10.0 s | 10.4–20.0 s |

(Worst loop lateness in each run.) In five 4-client runs on v1.29.0 and the
nightly there were ten writes of exactly 10 s, and ten clients came up
short by exactly those writes' lengths (1,268 or 2,048 bytes). The nightly
includes 6e79dcf9cc ("Poll the stack while waiting for TCP send memory"),
which made one connection faster (87 → 140 KB/s) but didn't stop the stalls.

We're happy to test a branch on these boards.

---
