# Verify the capability table on real boards

**Status:** in progress: Pico 2 W done 2026-11-14, Pico (RP2040) and ESP32-P4 (stock, no C6) done 2026-11-15, ESP32-C5 (stock) and a classic ESP32 (D1 mini, stock and patched) 2026-11-18. The summary tables and the common soak are in [../boards/README.md](../boards/README.md)
**Area:** `src/lib/mpexec/caps.py`, `tests/ad-hoc/probe-caps.py`, `src/main.py`

`caps.py` encodes what the port sources say. None of it has been run on
hardware yet. For each board, deploy (`./deploy.py`) then:

```shell
mpremote run tests/ad-hoc/probe-caps.py   # raw facts + which core the worker is on
mpremote run src/main.py                  # loop lag per backend under a CPU job
```

Paste the output below and correct `caps.py` wherever it disagrees.

| | Pico 2 (RP2350) | Pico (RP2040) | ESP32-P4 (Olimex DevKit, no C6) | d1mini (ESP32) | single-core ESP32 (C3/C6) |
|---|---|---|---|---|---|
| Firmware | 1.28.0 `RPI_PICO2_W` (2026-04-06) | 1.27.0 `RPI_PICO` (2025-12-09) | 1.29.0 `ESP32_GENERIC_P4-PRE_REV3` (2026-08-24) | | |
| `sys.implementation._thread` | `"unsafe"` ✓ | `"unsafe"` ✓ | `"GIL"` ✓ | expect `"GIL"` | expect `"GIL"` |
| `ThreadSafeFlag` present | yes | yes | yes | | |
| `probe()` threading | parallel ✓ | parallel ✓ | timesliced, cores=2 ✓ | expect timesliced | expect timesliced |
| worker core (SIO CPUID) | 1 ✓ (loop on 0) | 1 ✓ (loop on 0) | n/a | n/a | n/a |
| main.py worst lag: inline gen / thread / inline blocking | 18 / 1 / 1338 ms | 24 / 2 / 2789 ms | 8 / 11 / 944 ms | | |

## Pico 2 W run (2026-11-14)

```
implementation : (name='micropython', version=(1, 28, 0, ''), _machine='Raspberry Pi Pico 2 W with RP2350', _mpy=7942, _build='RPI_PICO2_W', _thread='unsafe')
platform       : rp2
uname          : (sysname='rp2', nodename='rp2', release='1.28.0', version='v1.28.0 on 2026-04-06 (GNU 14.2.0 MinSizeRel)', machine='Raspberry Pi Pico 2 W with RP2350')
_thread impl   : unsafe
_thread        : present, stack_size = 0
ThreadSafeFlag : True
mem_free       : 448624
mpexec caps    : Capabilities(platform='rp2', threads=True, gil=False, cores=2, threading='parallel')
backend        : thread (parallel)
loop core      : 0
worker core    : 1
```

```
inline  count_primes           result=2262   job=  1412 ms  worst loop lag=   18 ms
thread  count_primes           result=2262   job=  1396 ms  worst loop lag=    1 ms
inline  count_primes_blocking  result=None   job=  1358 ms  worst loop lag= 1338 ms
```

`caps.py` needs no changes for this board. Running on core 1 costs no
throughput (1396 vs 1412 ms). `result=None` on the blocking row is expected:
the demo's plain-function wrapper throws away the generator's return value.
This was the stock Pico 2 W 1.28 build, not the WIZnet 1.27 build, so the
WIZnet question below is still open. `stack_size()` returned 0, meaning the
port default.

## Pico (RP2040) run (2026-11-15)

```
implementation : (name='micropython', version=(1, 27, 0, ''), _machine='Raspberry Pi Pico with RP2040', _mpy=4870, _build='RPI_PICO', _thread='unsafe')
platform       : rp2
uname          : (sysname='rp2', nodename='rp2', release='1.27.0', version='v1.27.0 on 2025-12-09 (GNU 14.2.0 MinSizeRel)', machine='Raspberry Pi Pico with RP2040')
_thread impl   : unsafe
_thread        : present, stack_size = 0
ThreadSafeFlag : True
mem_free       : 237648
mpexec caps    : Capabilities(platform='rp2', threads=True, gil=False, cores=2, threading='parallel')
backend        : thread (parallel)
loop core      : 0
worker core    : 1
```

```
inline  count_primes           result=2262   job=  2990 ms  worst loop lag=   24 ms
thread  count_primes           result=2262   job=  2979 ms  worst loop lag=    2 ms
inline  count_primes_blocking  result=None   job=  2811 ms  worst loop lag= 2789 ms
```

`caps.py` needs no changes for the RP2040 either. It is about 2× slower than
the RP2350 on the same job, and has ~238 KB free versus ~449 KB.

## W6100-EVB-Pico2 (2026-11-16)

WIZnet's RP2350 board with a W6100 Ethernet chip, the Outhouse Framework's
kind of hardware. It shipped running a Pico SDK demo (USB `2e8a:0009`). A
1200-baud open of `/dev/ttyACM0` dropped it into BOOTSEL without the button.
From there, WIZnet's `W6100_EVB_PICO2-v1.27.0.uf2` was copied onto the
`RP2350` drive.

```
implementation : (name='micropython', version=(1, 27, 0, ''), _machine='W6100-EVB-Pico2 with RP2350', _build='W6100_EVB_PICO2', _thread='unsafe')
uname          : (..., version='v1.27.0-WIZnet on 2025-12-30 (GNU 13.2.1 MinSizeRel)', machine='W6100-EVB-Pico2 with RP2350')
mem_free       : 456688
```

With mpexec deployed, `probe()` gives `Capabilities(platform='rp2',
threads=True, gil=False, cores=2, threading='parallel')`. The worker runs on
core 1 and the loop on core 0, as on the Pico 2 W. `gc-race.py churn` ran
clean for 10 min, then for 12 h overnight: 132,884 worker iterations, 44.4M
collections, 0 errors, finishing 2026-11-17 (see
[esp32-long-soak.md](esp32-long-soak.md#first-crash-2026-11-16)). The W6100
came up on 2026-11-17. `network.WIZNET6K()` with no arguments knows the
board's SPI pins. `ipconfig(dhcp4=True)` gave an address in about 2 s, and
the host pinged it at about 1 ms. `long-soak.py`'s `lan_up()` uses this. After
a soft reset with the interface already active, the driver printed
`wiznet6k_send_ethernet: fatal error -5` once, and DHCP still worked.
Pulsing RSTn (GP20) before the constructor didn't stop it. A likelier cause
is the first frame going out before the freshly reset chip's raw socket is
open (-5 would be ioLibrary's `SOCKERR_SOCKMODE`); the driver then takes the
netif down and back up.

**Loop stalls under echo traffic (2026-11-17).** With 4 echo clients
(`long-soak-host.py`, `pico2-smoke` and `pico2-nojobs` logs), the asyncio
loop stalls for over 10 s every 20–60 s. Each time all 4 clients time out
together, the heartbeat's worst is 10.4–10.7 s, and echo runs at about
60–100 KB/s. The host's dock didn't drop. It happens with **no jobs**
(`{"kinds": []}`, worker idle), so it isn't mpexec's worker. It looks like a
C-level wait in the WIZnet driver or its lwIP glue on core 0. One bare asyncio
echo attempt (no mpexec) left the board unresponsive. mpremote couldn't
interrupt it and it stopped answering ping, so it needed a hard reset.

After the reset, the bare test (asyncio echo server plus a 5 ms heartbeat,
no mpexec or threads; host clients sending 1–8 KB payloads) reproduced it:
- 1 client, 60 s: loop worst 1–13 ms, RTT worst 0.31 s, ~66 KB/s.
- 4 concurrent clients, 120 s: three loop stalls of 10.1–10.8 s, many RTTs of
  1–2 s, worst 21.5 s; 3 of 4 clients timed out; ~87 KB/s total.
So it's the WIZnet 1.27 firmware's networking under concurrent connections,
not mpexec. It also affects the Outhouse Framework on this board whether or
not it uses mpexec. The ~10 s length suggests a driver timeout. The
soft-reset `-5` shows up here too, as expected when the chip isn't reset.

**mpexec soak with 1 client (2026-11-17,** `pico2-1c-smoke`, `pico2-1c-1h`;
`long-soak-host.py --clients 1`, small-heap profile). The 10 min smoke and the
1 h run were both clean.
- 1 h: 37,410 checked jobs (2.1/s per kind), 0 errors, 3 worker restarts.
- Heap floor flat: 343,680 → 342,816, -0.66 %/h.
- Echo about 69 KB/s, RTT p50/p99 66/128 ms, max 568 ms.
- Heartbeat worst 70 ms, p99 44 ms, 648 ticks over 50 ms.
- 1 NET event, which was the host dock dropping (14:08:49).
So mpexec's worker on core 1 runs fine beside a WIZnet socket on core 0. The
limit is the firmware's networking with concurrent connections (above).

**Where the 10 s comes from (2026-11-17).** The W6100 source is the
`WIZnet-EVB-Pico-micropython` branch of WIZnet-ioNIC's
`WIZnet-EVB-Pico-micropython` repo (driver `extmod/network_wiznet6k.c`, chip
library in the `lib/wiznet6k` submodule, upstream ioLibrary_Driver). The board's
1.27 build is older than that branch: there, a failed send prints `error %d`
and leaves the netif up. The wait isn't in the driver. It's in
`extmod/modlwip.c` `lwip_tcp_send()`: when `tcp_write()` returns `ERR_MEM` it
retries 200 times with `mp_hal_delay_ms(50)` in between, 10 s in all, even on a
non-blocking socket (its own comment says so). An asyncio `write`/`drain`
therefore holds the whole loop for up to 10 s. rp2 uses the middle preset in
`extmod/lwip-include/lwipopts_common.h`:
- `MEM_SIZE` 8,000 bytes, the lwIP heap shared by every connection;
- `TCP_SND_BUF` 6,400 bytes per connection;
- `TCP_MSS` 800, `MEMP_NUM_TCP_SEG` 32;
- writes are copied into that heap (`TCP_WRITE_FLAG_COPY`).
So a few connections with several KB each in flight can use up the heap. The
bare test over the laptop's own port (both boards power-cycled, no `-5` this
time), 120 s per case:

| clients × payload | result |
|---|---|
| 1 × 1–8 KB | clean, worst RTT 0.22 s, 100 KB/s |
| 2 × 1–8 KB | clean, worst RTT 0.50 s, 77 KB/s each |
| 3 × 1–8 KB | one 10.0 s loop stall, 1 client timed out |
| 4 × 1–8 KB | 10.0 and 10.9 s stalls, 2 clients timed out, RTT worst 27.8 s |
| 4 × 256 B | clean, worst RTT 0.05 s, loop worst 12 ms |
| 3 × 2 KB | clean, worst RTT 0.24 s, 72 KB/s each, loop worst 29 ms |
| 2 × 8 KB | clean, worst RTT 0.36 s, 108 KB/s each, loop worst 61 ms |
| 4 × 1 KB | 3 of 4 clients couldn't connect (15 s timeout); the 4th ran clean (see the note below the list of settings) |

Having the echo server write in 512-byte chunks (with `drain()` after each)
made it **worse**, which rules out "the heap is full of bytes":
- 4 × 1–8 KB: 10.0 s and 20.0 s stalls (two retry loops back to back), all
  clients timed out, about 5 KB/s each;
- 3 × 1–8 KB: 20.0 s and 11.9 s stalls, and 2 of the 3 couldn't connect.

What fits every case is the **segment count**. The settings (the first from
`lwipopts_common.h`, the rest lwIP defaults that rp2 doesn't override):
- `MEMP_NUM_TCP_SEG` = 32: queued TCP segments, shared by **all**
  connections;
- `TCP_SND_QUEUELEN` = 4 × 6400 / 800 = 32 per connection, so one connection
  may take the whole pool;
- `PBUF_POOL_SIZE` = 16 receive buffers;
- `MEMP_NUM_TCP_PCB` = 5 connections, closing ones included.

Every write takes at least one segment, and an 800-byte MSS splits larger ones.
- 4 × 256 B and 3 × 2 KB stay well under 32 segments. 2 × 8 KB is about 22.
- 3–4 connections with up to 8 KB each go over 32, and so do small chunks.

Likely, from the code but not proven: once the loop sits in the retry loop,
nothing reads the sockets. The other clients' data then fills all 16 receive
buffers, so `wiznet6k_poll()`'s `pbuf_alloc` fails and incoming ACKs are
dropped. No segment is ever freed until the 10 s run out.

**Correction (2026-11-19):** the connect failures came from the bare test's
echo server, not the firmware. It called `writer.close()` without
`await writer.wait_closed()`, and on MicroPython `close()` is a no-op, so each
connection leaked its socket until a garbage collection. With the fix, short
connections no longer use up the 5 slots, and the listener recovers after
a 6th connect fails.

**Rechecked 2026-11-19 on current builds** (`tests/ad-hoc/echo-stall.py`):
the stall isn't WIZnet's. The Pico 2 W on WiFi stalls the same way, on stock
1.28, 1.29 and the 1.30 nightly, which has upstream's change to the retry
loop. So do WIZnet's v1.27.0 and v1.29.0 lwIP builds. Results and the report
to file are in [../issues/rp2-lwip-send-stall.md](../issues/rp2-lwip-send-stall.md).
WIZnet's v1.29.0-WIZnet-timeout lwIP build (sha256 `0a2a6e6c…09256afad8`)
no longer prints the spurious `fatal error -5`. Its TOE build (the chip's
own TCP stack, `4694d10d…a9c42b`) doesn't stall, but serves only one asyncio
connection at a time ([../issues/wiznet-toe-sockets.md](../issues/wiznet-toe-sockets.md)).
The board is now on the v1.29.0 lwIP build.

**Timed on 2026-11-19** (Pico 2 W, stock v1.29.0 and the nightly): every
stall is a single socket `write()` of up to 2 KB taking exactly 10 s, the
`ERR_MEM` retry's limit in `lwip_tcp_send()`. When that limit runs out, the
write returns the full length but has sent nothing, so the connection
silently loses those bytes. Ten 10 s writes in five runs, ten clients short
by exactly those lengths. Details and the fix are in the same issue file.

For the Outhouse Framework on this firmware:
- keep to one or two busy TCP connections, and few writes in flight per
  connection;
- one large write is better than many small ones;
- only a firmware rebuild with a bigger `MEMP_NUM_TCP_SEG`, `PBUF_POOL_SIZE`
  and `MEMP_NUM_TCP_PCB` (or WIZnet's TCP offload stack instead of lwIP)
  fixes it.

`-5` is ioLibrary's `SOCKERR_SOCKMODE` (`sendto` checks `Sn_MR`): after a soft
reset, socket 0 isn't in MACRAW mode when the first frame goes out, which
fits the chip not being reset along with MicroPython.

**Common runs and the sensor node (2026-11-18).** With mpexec redeployed:
- `src/main.py`: thread backend worst loop lag 1 ms, blocking 1,320 ms (job
  about 1.37 s).
- `parallel-check.py`: no-alloc 935 → 1,061 ms for two (1.76×), alloc
  2,446 → 2,980 ms (1.64×).
- `gc-race.py churn`, 300 s: 919 iterations, 0 errors.
- Common soak (`--profile common`, 2 clients), 10 min smoke then 1 h
  (`20261118-193551-w6100-common`): 52,485 jobs, 0 errors, no events, 3 worker
  restarts, heartbeat worst 51 ms / p99 26 ms, one tick over 50 ms, echo
  47.9 KB/s, RTT p50/p99 15.7/71.7 ms. Heap floor 408, 409, 408, 400, 400 KB.
  Then 6 h (`20261118-220252-w6100-common-6h`, to 2026-11-19 04:02): 319,137
  jobs (3.0/s per kind every hour), 0 errors, no events, 23 worker restarts,
  heartbeat worst 50–56 ms / p99 26 ms each hour, 1–3 ticks over 50 ms an
  hour, echo ~47 KB/s, RTT p50/p99 15.8/71.5 ms. The floor, sampled every
  10 min, wanders between 399.6 and 409.2 KB with no trend (+430 B/h): flat.
  Two clients stay under the segment limit above, so no 10 s stalls.
- Sensor node (`sensor-node.py`, W6100 bring-up and the ADC 4 temperature
  sensor added, no touch pad), 12 min per mode, 0 failures: on the worker,
  crypto 3,765 ms per handshake, touch-poll worst 33 ms, hub command RTT p99
  29 ms; blocking, crypto 1,589 ms, touch-poll worst 1,652 ms, RTT p99
  1,271 ms. The node used 4 TCP connections at peak, within the 5 allowed.
  The worker's crypto is 2.4× slower than blocking, against ~1.1× on the P4.

**Why the worker's crypto is slow on the W6100 (2026-11-18).** Timed inside
the worker (`job_ms` in sensor-node's report), the job itself takes 3.5 s in
the node; queueing behind an overlapping handshake adds ~1 s now and then.
`tests/ad-hoc/crypto-bench.py` times the same job under single loads:

| on core 0 while core 1 runs the job | job |
|---|---|
| nothing (job on core 0, blocking) | 1,510 ms |
| sleeping (raw `_thread`) | 1,526 ms |
| Python, no allocation | 2,015 ms |
| Python, allocating | 2,380–2,463 ms |
| the same, ~60 KB kept live | 2,817 ms |
| back-to-back `gc.collect()` | never finished (5 min) |
| mpexec, idle loop / 5 ms heartbeat | 1,519 / 1,706 ms |
| mpexec, 5 ms heartbeat, network up | 1,726 ms |
| mpexec, 5 ms heartbeat, **one listening socket** | **3,366 ms** |

So core 1 is as fast as core 0 (both run the same Arm image), and the GC is
not the cause. One socket in asyncio's poll set is. Narrowed down with an
allocation-free job on a raw `_thread` (7.7 s alone):
- raw `ipoll(5)` on a listening socket: 8.2 s;
- asyncio with a server and no `ThreadSafeFlag`: 8.8 s;
- raw `ipoll(5)` on the socket **plus a `ThreadSafeFlag`**: 16.9 s. mpexec's
  pump waits on one, so the loop always has it.

Counting `ioctl` calls on a Python pollable: with no socket in the set it is
polled ~850 times a second; with one lwIP socket added, **~50,000 times a
second**, while `ipoll(5)` itself still returns 200 times a second. So
`poll_set_poll_until_ready_or_timeout()` (extmod/modselect.c) no longer
sleeps between passes: its `mp_event_wait_ms()` WFE returns at once. The
pass is then a busy loop, and every pass calls `ThreadSafeFlag`'s ioctl,
which is Python. Core 0 running ~50k small Python calls a second is what
slows core 1. Why the WFE returns is in "the likely cause" below.

What follows:
- It isn't specific to mpexec: any asyncio program with a socket open spins
  core 0 (power, not just speed). **It's RP2350.** The same count on every
  board (2026-11-19), with an allocation-free job on the other core timed
  with a `ThreadSafeFlag` polled, then the flag plus a listening socket:

  | board | chip | firmware | polls/s, no socket → socket | job, flag → flag + socket |
  |---|---|---|---|---|
  | W6100-EVB-Pico2 | RP2350 | WIZnet 1.27 | ~850 → ~50,400 | 7.7 → 16.9 s (raw thread) |
  | Pico 2 W | RP2350 | stock 1.28 | ~850 → ~39,400 | 5.9 → 16.1 s |
  | Pico 2 W | RP2350 | stock 1.29 | ~850 → ~54,300 | 5.9 → 9.0 s |
  | W5500-EVB-Pico-PoE | RP2040 | stock 1.29 | ~860 → ~860 | no change |
  | ESP32-C5 | C5 | stock 1.29 | ~230 → ~200 | 4.8 → 5.1 s |
  | Pico 2 W | RP2350 (Arm) | nightly 1.30.0-preview.298 | ~850 → ~59,000 | 5.8 → 8.8 s |
  | Pico 2 W | RP2350 (RISC-V) | nightly 1.30.0-preview.298 | ~850 → ~63,300 | 5.4 → 9.2 s |

  Both network drivers (WIZnet over SPI, CYW43 WiFi), every version tried
  (the nightly is v1.30.0-preview.298.g7622af7285, 2026-11-17, sha256
  `b2068d27…f402e1a10` Arm, `21e955b9…f6d205df7` RISC-V) and both of the
  RP2350's core types spin. RP2040 and ESP32 don't. The Pico 2 W was put back
  on its 1.28 image afterwards; the stock images are in `firmware/rp2/stock/`
  (1.28 sha256 `686f0d0b…7300fce4`, 1.29 `c49c7ed9…29c4530e`).

  **The likely cause, from the source** (not tested with a build). An earlier
  note here blamed the SEV a mutex release sends. That can't be the whole
  story: the pico-sdk sends that SEV on RP2040 too. And the lwIP lock's mutex
  (`pendsv_mutex`) leaves it out on purpose, so that the CPU event bit stays
  clear inside `mp_wfe_or_timeout()`. What differs on RP2350 is the spinlock
  under the mutex. Because of erratum E2 the pico-sdk uses software spinlocks
  there, and by its own comment taking one "posts an event to the current
  core" (LDAEX/STREX on Arm, `amoor.w.aq` on RISC-V). So each poll of the
  socket sets the event bit, and the next WFE returns at once. RP2040's
  hardware spinlocks post no event. The Pico 2 W is the Outhouse Framework's
  own board, so this matters there whether or not it uses mpexec. The full
  trail and the report to file are in
  [../issues/rp2350-poll-spin.md](../issues/rp2350-poll-spin.md).
- The worker still keeps the loop responsive; only the handshake is slower.
- **Fixed on mpexec's side (2026-11-19): the timer pump.** On RP2350
  (`Capabilities.flag_spins`), `Executor(pump_ms="auto")` gives the thread
  backend `pump_ms=5`: while jobs are outstanding the pump checks the
  done-list every 5 ms, and while none are it parks on a loop-side
  `asyncio.Event` that `submit()` sets. No `ThreadSafeFlag`, so nothing
  Python sits in the poll set. `pump_ms=None` forces the flag back. The
  socket's own spin stays: that's MicroPython's, not mpexec's.

  Allocation-free job on core 1 (3 runs each, all within 0.2 %), the round
  trip of a trivial job, and the worst gap of a 5 ms heartbeat task:

  | board | pump | job, no socket | job, 1 listening socket | trivial job round trip p50 / max |
  |---|---|---|---|---|
  | W6100 (1.27) | flag | 8.15 s | **16.80 s** | 1.5 / 2.0 ms |
  | W6100 | timer 2 ms | 9.39 s | 10.57 s | 3.8 / 4.0 ms |
  | W6100 | **timer 5 ms** | 8.59 s | **9.25 s** | 6.9 / 7.3 ms |
  | W6100 | timer 10 ms | 8.31 s | 8.88 s | 11.3 / 12.6 ms |
  | Pico 2 W (1.28) | flag | 6.85 s | **16.37 s** | 1.5 / 1.9 ms |
  | Pico 2 W | timer 2 ms | 8.05 s | 10.23 s | 3.5 / 4.0 ms |
  | Pico 2 W | **timer 5 ms** | 7.28 s | **8.57 s** | 6.0 / 7.4 ms |
  | Pico 2 W | timer 10 ms | 6.99 s | 8.21 s | 11.4 / 12.7 ms |

  The heartbeat's worst gap was 12–17 ms in every case. With a socket open,
  which is how the Outhouse Framework always runs, 5 ms halves the job time
  (−45 % on the W6100, −48 % on the Pico 2 W) for about 5 ms more latency on
  each result. Without a socket it costs 5–6 %, because each wake runs the
  loop. 2 ms wakes too often, and 10 ms gains little more for twice the latency.

  The handshake crypto on the W6100 (`crypto-bench.py`, network up, timer
  pump; the earlier flag numbers are from the table above): one listening
  socket **2,026 ms (was 3,366)**, four 2,027 ms. The blocking job takes
  1,498 ms, so the worker now costs 35 % rather than 125 %. The idle cases
  cost a little more than before: idle loop 1,698 ms (was 1,519), 5 ms
  heartbeat 1,823 (was 1,706). The pump table comes from
  `tests/ad-hoc/pump-bench.py`.

  The sensor node, 12 min in worker mode with the timer pump:

  | | W6100, flag (2026-11-18) | W6100, timer | Pico 2 W, timer | Pico 2 W, blocking |
  |---|---|---|---|---|
  | job in the worker, mean | 3,482 ms | **2,219 ms** | 2,302 ms | – |
  | handshake crypto wait, mean / max | 3,765 / 4,556 ms | **2,522 / 3,437 ms** | 2,848 / 3,416 ms | 1,563 / 1,605 ms |
  | handshakes, failures | 63, 0 | 66, 0 | 66, 0 | 68, 0 |
  | heartbeat worst / p99 | 38 / 3 ms | 42 / 4 ms | 33 / 3 ms | 1,613 / 1 ms |
  | touch worst, polls over 40 ms | 33 ms, 0 | 41 ms, 1 | 33 ms, 0 | 1,611 ms, 68 |
  | hub command RTT p50 / p99 | 9.4 / 29.0 ms | 9.0 / 17.5 ms | 9.4 / 22.7 ms | 9.5 / 1,304 ms |
  | longest temperature gap | 1.06 s | 1.05 s | 1.04 s | 2.11 s |

  The job inside the worker is 36 % faster on the W6100. It's now 1.4× the
  blocking time (1,589 ms there), where before it was 2.2×. The node stays as
  responsive as before. The wait is longer than the job because handshakes
  overlap and queue on the one worker. The blocking Pico 2 W column is the
  baseline: the same crypto stalls the loop by 1.6 s each time. Logs:
  `soak-logs/20261119-{093418-node-w6100-thread-timerpump,093420-node-pico2w-thread,094647-node-pico2w-blocking}`.

  Reviewing the pump also turned up a stop race in both pumps. The pump
  checked `_stopped` after draining the done-list, so a last job that landed
  between the two could be left unresolved. It now reads `_stopped` first.
  A check that stops right after a burst of 1–8 quick jobs, 150 rounds per
  pump, left 0 jobs unresolved on both boards. That check doesn't show the
  race happened before the fix; it was found by reading the code.

## W5500-EVB-Pico-PoE (2026-11-18)

WIZnet's RP2040 board with a W5500 and PoE. It shipped running a Pico SDK
demo (USB `2e8a:000a`); a 1200-baud open dropped it into BOOTSEL. The
micropython.org builds are in `firmware/rp2/stock/`:
- `W5500_EVB_PICO-20260824-v1.29.0.uf2`, sha256 `642db4f7…ad51b7637`, the
  right one;
- `W5100S_EVB_PICO-20260824-v1.29.0.uf2`, sha256 `1d8e0221…c9b8f17`. Flashed
  by mistake first: `network.WIZNET5K()` hangs in C against a W5500 (nothing
  printed), the USB stops taking input, and only a power cycle recovers it.
  Check the chip on the board before picking the build.

```
implementation : (name='micropython', version=(1, 29, 0, ''), _machine='W5500-EVB-Pico with RP2040', _mpy=4870, _build='W5500_EVB_PICO', _thread='unsafe')
mem_free       : 192368
mpexec caps    : Capabilities(platform='rp2', threads=True, gil=False, cores=2, pinned=True, threading='parallel')
```

`network.WIZNET5K()` with no arguments knows the pins; DHCP took 2.2 s.
`long-soak.py`, `sensor-node.py` and `crypto-bench.py` now take either
WIZnet driver.
- `src/main.py`: thread backend worst loop lag 1 ms, blocking 2,911 ms (job
  ~3 s).
- `parallel-check.py`: no-alloc 1,901 → 1,956 ms for two (1.94×), alloc
  3,627 → 4,140 ms (1.75×).
- `gc-race.py churn`, 300 s, `live_n` 250: 1,077 iterations, 0 errors.
- Common soak, 10 min smoke then 1 h (`20261118-222011-w5500-common`; under
  200 KB free, so `long-soak.py` picks the tiny sizes): 35,141 jobs, 0 errors,
  no events, 3 worker restarts, heartbeat worst 58 ms / p99 31 ms, 8 ticks
  over 50 ms, echo 40.4 KB/s, RTT p50/p99 20.3/79.1 ms, heap floor 143.6 →
  143.4 KB (flat).
- Sensor node, 12 min per mode, 0 failures: on the worker, handshake wait
  4,106 ms (job alone 3,724 ms; 25 of 63 overlapped), touch-poll worst 42 ms,
  RTT p99 32 ms; blocking, crypto 3,081 ms, touch-poll worst 3,138 ms, RTT
  p99 2,599 ms.
- `crypto-bench.py`: blocking 2,864 ms, raw thread 2,903, mpexec with a 5 ms
  heartbeat 3,313, the same plus one listening socket 3,416 ms. The poll
  count stays at ~860 a second with a socket open: no spin, unlike the W6100.

## GC stall between cores (Pico 2 W, 2026-11-14)

`tests/ad-hoc/gc-stall.py`: each core runs a tight loop for 1 s and records its
worst gap between iterations. "Light" heap is ~22 KB live; "heavy" adds 4000
small bytearrays (~167 KB live).

| scenario | light: core0 / core1 | heavy: core0 / core1 |
|---|---|---|
| baseline, one core alone | 31 / 32 µs | 32 / 36 µs |
| both cores, neither allocates | 47 / 11 µs | 46 / 11 µs |
| core 1 allocates (auto GC) | 38 / 6900 µs | 45 / 22123 µs |
| core 0 allocates (auto GC) | 6601 / 18 µs | 21794 / 18 µs |
| both allocate | 5869 / 5870 µs | 19533 / 19524 µs |
| core 0 `gc.collect()` back to back, core 1 no-alloc | 1935 / 37 µs | 19843 / 38 µs |
| core 0 `gc.collect()` back to back, core 1 allocates | 1723 / 3410 µs | 17670 / 35332 µs |
| asyncio heartbeat (5 ms) lateness, core 1 idle | 584 µs | 487 µs |
| asyncio heartbeat, core 1 no-alloc | 619 µs | 619 µs |
| asyncio heartbeat, core 1 allocates | 4699 µs | 20144 µs |

What it shows:

- **A collection doesn't stop the other core. It only blocks that core's next
  allocation.** Code that doesn't allocate runs at baseline jitter (≤47 µs)
  while the other core collects.
- **The asyncio loop does allocate**, so in practice it is stalled for the
  length of one collection whenever a core-1 job's allocations trigger one:
  ~5 ms with a small live heap, ~20 ms with ~167 KB live. This matches the
  thread row in `main.py` (1 ms lag), whose job is allocation-free.
- **Collection time scales with live data** (forced collect: 1.9 ms at 22 KB
  live, 20 ms at 167 KB live). How much the job allocates sets how often the
  loop stalls. How much the whole program keeps alive sets how long each stall
  is.
- Back-to-back collections can make an allocating core wait for two in a row
  (35 ms worst case on the heavy heap).
- Running both cores costs ~8% loop throughput (≈99.8k → 92k iterations/s),
  probably from memory contention. That's small.

### Does `gc.threshold()` or a pre-handoff `gc.collect()` help?

`tests/ad-hoc/gc-tuning.py`: a 5 ms asyncio heartbeat on core 0 while core 1
runs allocating jobs. **long** = one job allocating 256 B buffers for 1 s.
**short** = 60 jobs of 24 KB each, with the loop making 8 KB of its own
garbage between them. "pre" = `gc.collect()` on the loop right before each
handoff. "stalls" = heartbeat ticks more than 2 ms late. Two runs agreed
closely. These are the second run's numbers.

| case | light heap: worst / stalls / work | heavy heap: worst / stalls / work |
|---|---|---|
| long, default threshold | 6.4 ms / 12 / 17765 allocs | 18.6 ms / 34 / 17986 allocs |
| long, `threshold(65536)` | 2.7 ms / 9 / 7809 | 17.0 ms / 43 / 7195 |
| long, `threshold(16384)` | **0.6 ms / 0** / 10848 | 15.7 ms / 39 / 2316 |
| long, `threshold(4096)` | 3.1 ms / 1 / 6938 | 15.9 ms / 48 of 53 ticks / 726 |
| short, default | 8.0 ms / 16 / 1091 ms total | 19.4 ms / 20 / 1206 ms |
| short, default + pre | 8.4 ms / 60 / 1681 ms | 27.4 ms / 69 / 2664 ms |
| short, `threshold(16384)` | 3.9 ms / 22 / 1397 ms | 30.3 ms / 185 / 5159 ms |
| short, `threshold(4096)` | 6.3 ms / 42 / 1798 ms | 55.2 ms / 440 / 11303 ms |

- **A pre-handoff collect never helps.** The collect runs on the loop, so it
  just moves the stall onto core 0 and pays it on *every* handoff: stall count
  goes to one per job (60), the worst case is no better, and the work takes
  50–120% longer. Don't add it to mpexec.
- **`gc.threshold()` only helps when the live heap is small.** At ~22 KB live,
  `threshold(16384)` brought the long job's worst stall from 6.4 ms to under
  1 ms (no stalls over 2 ms), but cost ~40% of the job's allocation throughput.
  A small live heap makes each collection cheap, so collecting more often
  means shorter stalls.
- **With a large live heap a threshold makes things worse.** Each collection
  costs ~15–20 ms whatever the threshold, because marking the live data
  dominates. Collecting more often only multiplies the stalls: at
  `threshold(4096)` almost every tick was late, the long job managed 4% of its
  default throughput, and the short workload took 9× longer.
- So neither is a safe default for mpexec. The levers that work are
  allocation-free jobs and keeping the program's live heap small. A
  per-application `gc.threshold()` is worth trying only if the live heap is
  known to be small, and should be measured on that application.

### RP2040 (Pico, 1.27, 2026-11-15)

Same scripts, single run. The "heavy" heap is the same ~167 KB live, but on
this board that is ~70% of the heap (37% on the Pico 2), so it's a harsher
case.

`gc-stall.py`:

| scenario | light: core0 / core1 | heavy: core0 / core1 |
|---|---|---|
| baseline, one core alone | 26 / 87 µs | 29 / 94 µs |
| both cores, neither allocates | 85 / 20 µs | 105 / 82 µs |
| core 1 allocates (auto GC) | 88 / 7170 µs | 90 / 33311 µs |
| core 0 `gc.collect()` back to back, core 1 allocates | 2220 / 2261 µs | 29130 / 58218 µs |
| asyncio heartbeat, core 1 no-alloc | 1011 µs | 1324 µs |
| asyncio heartbeat, core 1 allocates | 7585 µs | 31509 µs |

`gc-tuning.py`:

| case | light heap: worst / stalls / work | heavy heap: worst / stalls / work |
|---|---|---|
| long, default threshold | 7.1 ms / 10 / 7423 allocs | 31.8 ms / 44 / 5496 allocs |
| long, `threshold(65536)` | 4.5 ms / 17 / 4874 | 29.8 ms / 37 / 4488 |
| long, `threshold(16384)` | 3.7 ms / 53 / 6166 | 28.7 ms / 45 / 1315 |
| long, `threshold(4096)` | 5.9 ms / 95 / 3610 | 28.9 ms / 31 of 35 ticks / 461 |
| short, default | 10.1 ms / 42 / 1685 ms total | 41.5 ms / 113 / 2866 ms |
| short, default + pre | 10.5 ms / 60 / 2170 ms | 42.9 ms / 97 / 3524 ms |
| short, `threshold(16384)` | 8.1 ms / 73 / 2011 ms | 43.7 ms / 263 / 7376 ms |
| short, `threshold(4096)` | 11.1 ms / 198 / 2838 ms | 93.4 ms / 437 / 18106 ms |

- The core finding is the same: a collection blocks only the other core's
  allocations, and the asyncio loop allocates, so an allocating core-1 job
  stalls the loop for a whole collection: ~7 ms with a small live heap,
  ~31 ms with 167 KB live.
- **Here `gc.threshold()` doesn't help even with a small live heap.**
  `threshold(16384)` lowered the worst stall (7.1 → 3.7 ms) but raised the
  number of ticks over 2 ms from 10 to 53, because a collection on the RP2040
  costs about 2–3 ms even with little live data. The one good result on the
  Pico 2 doesn't carry over.
- A pre-handoff collect is no better than on the Pico 2.
- Both conclusions above hold more strongly on this board: allocation-free
  jobs and a small live heap are the only reliable levers.

## ESP32-P4 run (Olimex ESP32-P4-DevKit, 2026-11-15)

The board is an ESP32-P4NRW32 module (2× 400 MHz RISC-V, 32 MB PSRAM, 16 MB
flash) with Ethernet and **no radio coprocessor**. Its boot log reports
`chip revision: v1.3`. The P4 changed a lot at revision 3.0, so pre-rev3
silicon (part numbers without the `X` suffix) needs MicroPython's `PRE_REV3`
variants. With no C6, that is plain
`ESP32_GENERIC_P4-PRE_REV3-20260824-v1.29.0.bin`, flashed at **0x2000**:

```shell
esptool --port /dev/ttyACM0 erase-flash
esptool --port /dev/ttyACM0 --baud 460800 write-flash 0x2000 ESP32_GENERIC_P4-PRE_REV3-20260824-v1.29.0.bin
```

It shipped with Olimex's `camera_spi_lcd` ESP-IDF demo, which is why mpremote
hung: there was no REPL to answer.

```
implementation : (name='micropython', version=(1, 29, 0, ''), _machine='Generic ESP32P4 with pre revision 3 chip with ESP32-P4', _mpy=143110, _build='ESP32_GENERIC_P4-PRE_REV3', _thread='GIL')
platform       : esp32
uname          : (sysname='esp32', nodename='esp32', release='1.29.0', version='v1.29.0 on 2026-08-24', machine='Generic ESP32P4 with pre revision 3 chip with ESP32-P4')
_thread impl   : GIL
_thread        : present, stack_size = 0
ThreadSafeFlag : True
mem_free       : 33088944
mpexec caps    : Capabilities(platform='esp32', threads=True, gil=True, cores=2, threading='timesliced')
backend        : thread
loop core      : None
worker core    : None
```

```
inline  count_primes           result=2262   job=   977 ms  worst loop lag=    8 ms
thread  count_primes           result=2262   job=   983 ms  worst loop lag=   11 ms
inline  count_primes_blocking  result=None   job=   964 ms  worst loop lag=  944 ms
```

- **`caps.py` needs no changes.** The machine string has *two* `" with "`s
  (`"Generic ESP32P4 with pre revision 3 chip with ESP32-P4"`). Splitting on
  the last one, as `_esp32_cores()` does, gives `ESP32-P4` and 2 cores. A
  split on the first one would not.
- **A GIL-timesliced thread does keep the loop responsive.** A CPU-bound
  thread job left 11 ms of worst lag against 944 ms run blocking on the loop.
  FreeRTOS doesn't starve the loop, which backs `allow_timesliced=True` as
  the default.
- **That 11 ms is mostly asyncio, not the thread.** `time.sleep_ms(5)` is
  accurate to 8 µs, but `await asyncio.sleep_ms(5)` takes up to 10.7 ms with
  no threads at all, and 14.7 ms with a thread spinning. asyncio's poll wait
  seems to round up to the 10 ms FreeRTOS tick. So on esp32, ~10 ms is the
  floor for any loop-lag number, not a cost of mpexec.
- Python heap is ~33 MB (PSRAM). The same job is ~1.4× faster than the
  RP2350 and ~3× faster than the RP2040, on one core.

### GC on the P4 (stock, GIL)

Same scripts as the Picos. Here "core0"/"core1" are the script's labels for
the main thread and the worker thread. On stock firmware **both run on CPU 1**
and take turns under the GIL. These numbers are the baseline for a patched
build, not a cross-core measurement.

`gc-stall.py`:

| scenario | light: core0 / core1 | heavy: core0 / core1 |
|---|---|---|
| baseline, one thread alone | 30 / 34 µs | 38 / 39 µs |
| both threads, neither allocates | 209 / 209 µs (≈59.6k iters each vs 119k alone) | 524 / 559 µs |
| core 1 allocates (auto GC) | 2167 / 791 µs | 8320 / 6915 µs |
| both allocate | 2142 / 2019 µs | 10362 / 10258 µs |
| core 0 `gc.collect()` back to back, core 1 no-alloc | 401 / **696473** µs | 6175 / **390610** µs |
| core 0 `gc.collect()` back to back, core 1 allocates | 404 / 305283 µs | 6236 / 196662 µs |
| asyncio heartbeat (5 ms) lateness, core 1 idle | 5001 µs | 6078 µs |
| asyncio heartbeat, core 1 no-alloc | 9883 µs | 9974 µs |
| asyncio heartbeat, core 1 allocates | 9739 µs | 11083 µs |

`gc-tuning.py` (the ">2 ms stalls" column is meaningless here: the ~10 ms
asyncio floor makes almost every tick count):

| case | light heap: worst / work | heavy heap: worst / work |
|---|---|---|
| long, default threshold | 11.1 ms / 21962 allocs | 9.5 ms / 28128 allocs |
| long, `threshold(65536)` | 9.5 ms / 22120 | 10.1 ms / 19972 |
| long, `threshold(16384)` | 13.6 ms / 25649 | 21.0 ms / 6684 |
| long, `threshold(4096)` | 284.5 ms / 21088 | 78.7 ms / 1931 |
| short, default | 13.9 ms / 2230 ms total | 17.6 ms / 1919 ms |
| short, default + pre | 12.8 ms / 2210 ms | 13.8 ms / 2359 ms |
| short, `threshold(16384)` | 14.0 ms / 2000 ms | 18.5 ms / 3130 ms |
| short, `threshold(4096)` | 14.0 ms / 2400 ms | 56.3 ms / 6200 ms |

- **No parallelism on stock firmware**, as expected. Two non-allocating
  threads each get half the iterations one gets alone.
- **Collections are cheap despite the 33 MB heap.** A forced collect takes
  ~0.4 ms with ~16 KB live and ~6 ms with ~160 KB live, against 1.9 / 20 ms
  on the Pico 2. Marking live data dominates, and a mostly empty PSRAM heap
  doesn't slow it down much. A large *live* PSRAM heap is still untested.
- **A thread running mostly C can starve the other thread for hundreds of
  ms.** A back-to-back `gc.collect()` loop runs very few bytecodes, so the GIL
  is rarely handed over (every 32 VM jumps). The other thread waited up to
  696 ms. The same applies to any job spending long stretches in one C call
  (a big `bytes` op, a native crypto primitive without
  `MP_THREAD_GIL_EXIT()`). A pure-Python job hands the GIL over often, which
  is what `main.py` shows. The `threshold(4096)` 284 ms worst case is
  probably the same effect.
- **`gc.threshold()` and a pre-handoff collect don't help here either.**
  Small thresholds made things much worse. Under the GIL a collection
  already only runs while the other thread is paused, so there's nothing to
  overlap.

### Ethernet on the P4 (2026-11-16)

`network.LAN` has no board defaults on `ESP32_GENERIC_P4`. From the Rev D1
schematic (`HARDWARE/ESP32-P4-DevKit-Rev.D1/ESP32-P4-DevKit_Rev_D1.pdf` in
Olimex's `ESP32-P4-DevKit` repo), the PHY is an **IP101GRR** with its own
25 MHz crystal. The PHY drives the 50 MHz RMII clock *into* the P4 on GPIO50.
MDC is GPIO31, MDIO GPIO52, and `PHY_RSTN` GPIO51. The RMII data pins
(TXD0/TXD1/TX_EN = 34/35/49, RXD0/RXD1/CRS_DV = 29/30/28) are the IDF's P4
defaults, so they need no arguments. Olimex's `iperf` demo `sdkconfig` agrees
(IP101, PHY address 1).

```python
import network, machine
lan = network.LAN(mdc=machine.Pin(31), mdio=machine.Pin(52), power=machine.Pin(51),
                  phy_type=network.PHY_IP101, phy_addr=1,
                  ref_clk=machine.Pin(50), ref_clk_mode=machine.Pin.IN)
lan.active(True)   # DHCP; isconnected() after ~2 s
```

Run on the patched `mpexec parallel` build, since the LAN driver is the same in
both builds. It got a DHCP lease in 2 s, and a host ping gave 0% loss and
1.6 ms average RTT.

## ESP32-C5 run (2026-11-18)

An ESP32-C5NR4 (revision 1.0): one 240 MHz RISC-V core plus an LP core,
dual-band WiFi 6, 4 MB embedded PSRAM. Stock `ESP32_GENERIC_C5` v1.29.0
(`firmware/esp32/stock/`, sha256 `24a9d43e…bdc77d0`), erased and flashed at
0x2000.
- `probe-caps.py`: machine `ESP32C5 module with ESP32-C5`, `_thread='GIL'`,
  `Capabilities(..., gil=True, cores=1, pinned=False, threading='timesliced')`.
  The core count comes from the real machine string. Heap 4.1 MB (PSRAM), so
  the soak's small-heap profile stays off.
- `src/main.py` (a job of about 1.26 s):

  | backend | worst loop lag |
  |---|---|
  | inline, generator that yields | 14 ms |
  | **thread (GIL, same core)** | **8 ms** |
  | inline, plain blocking function | 1,228 ms |

  So on a single core, the thread backend still keeps the loop responsive,
  and the job takes no longer.
- WiFi via `long-soak.py`'s new `wifi_up()`. It reads `/wifi.json`, which the
  host copies from `~/.config/mpexec/wifi.json`, never the repo. It also turns
  power save off. Connected in 2.8 s at −56 dBm, ping 1.6 ms.
- Soak, 4 echo clients flat out over WiFi, all five job kinds:
  `20261118-084311-c5-smoke` (10 min) and `20261118-085337-c5-1h`. The 1 h
  run: 5,051 jobs (0.3/s per kind), 0 errors, no events, 3 worker restarts,
  heap floor flat (−0.2 %/h). Echo 196 KB/s, RTT p50/p99 85/219 ms. Heartbeat
  worst 185 ms, p99 50 ms, 15,701 ticks over 50 ms.
  The job rate is close to the stock P4's (0.37/s per kind), as expected with
  a GIL: one interpreter thread runs at a time on either chip. Here the jobs,
  the echo server and the WiFi stack all share one core, so the heartbeat is
  worse than on the P4.
- Common soak (`--profile common`, 2 echo clients, 2026-11-19,
  `20261119-081526-c5-common`): 11,395 jobs (0.6/s per kind), 0 errors, no
  events, 3 worker restarts, heap floor flat (4,074,592 → 4,074,480 B,
  −470 B/h). Echo 70.9 KB/s, RTT p50/p99 15.3/30.8 ms. Heartbeat worst 87 ms,
  p99 20 ms, 57 ticks over 50 ms. That's about two thirds of the stock P4's
  jobs (17,146) on one core shared with WiFi, and its heartbeat p99 is the
  lowest after the P4's.

## D1 mini ESP32 run (2026-11-18)

ESP32-D0WD-V3, 2× Xtensa 240 MHz, no PSRAM, WiFi. Stock `ESP32_GENERIC`
v1.29.0 (`firmware/esp32/stock/`, sha256 `e67ad601…bd95f6`) and the mpexec
parallel `ESP32_GENERIC` `MPEXEC` build, both at 0x1000. mpremote often can't
get a raw REPL on this board after a soak, so these were run from the friendly
REPL over pyserial (`import demo`, `import pcheck`).

| | stock | mpexec parallel |
|---|---|---|
| `probe()` | `gil=True, pinned=False`, timesliced | `gil=False, pinned=True`, **parallel** |
| `main.py` inline generator | 17 ms / 2,716 ms | 19 ms / 2,467 ms |
| `main.py` thread | 11 ms / 2,657 ms | **10 ms / 2,300 ms** |
| `main.py` inline blocking | 2,508 ms | 2,257 ms |
| `parallel-check.py` no-alloc | 1.00× | 1.38× |
| `parallel-check.py` alloc | 0.99× | 1.67× (1.71× on an earlier run) |

(worst loop lag / job time.) The no-alloc gain is smaller than the P4's
1.99×, because core 0 also runs the WiFi stack. The patched build is about
10 % faster single-threaded too, which is as on the P4: the GIL's hand-over
checks are gone. Soaks: [../boards/README.md](../boards/README.md#the-common-soak).

## Questions the run should answer

- ~~Is `sys.implementation._thread` really there (MicroPython ≥ 1.21), and are
  the values exactly `"GIL"` / `"unsafe"`?~~ Yes: `"unsafe"` on both Picos,
  `"GIL"` on the P4. The `sys.platform` fallback hasn't been exercised.
- Does the WIZnet 1.27 build of the Pico 2 firmware include `_thread`?
- ~~On esp32, does a CPU-bound thread job really leave the loop responsive (GIL
  hand-over every few bytecodes), or does FreeRTOS scheduling starve it?~~
  Responsive for pure-Python jobs (11 ms worst lag on the P4, mostly asyncio's
  10 ms tick floor). Jobs that sit in long C calls can starve it, see "GC on
  the P4" above.
- ~~On rp2, how much does a `gc.collect()` on one core stall the other?~~
  Answered on the Pico 2 W, see "GC stall between cores" above.
- Default thread stack size: is it enough for a recursive or deep job, and
  should `ThreadBackend` call `_thread.stack_size()` explicitly?
