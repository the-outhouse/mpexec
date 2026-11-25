# Boards: what mpexec gets on each one

Every board mpexec has been run on, the same checks on each. To add a board,
follow [testing.md](testing.md). To give an ESP32 the second core, see
[second-core.md](second-core.md). The raw output and the investigations behind
these numbers are in [../todos/hardware-verification.md](../todos/hardware-verification.md),
[../todos/esp32-long-soak.md](../todos/esp32-long-soak.md) and
[../todos/esp32-pinned-core.md](../todos/esp32-pinned-core.md).

## What each board offers

`threading` is what `probe()` reports, so it is the lane mpexec's `"auto"`
backend picks:

- **parallel**: the worker runs Python on the other core, at the same time as
  the loop. Jobs add throughput, and the loop stays responsive.
- **timesliced**: the worker is a thread that shares the loop's core (or takes
  turns with it under the GIL). The loop stays responsive, but there's no extra
  throughput.
- **none**: no `_thread`; jobs run cooperatively on the loop.

| Board | Chip, cores | Python heap free | Network | Firmware | `threading` | Loop lag, thread / blocking | Two-thread speed-up, no-alloc / alloc |
|---|---|---|---|---|---|---|---|
| Pico 2 W | RP2350, 2× Arm 150 MHz | 449 KB | WiFi | stock 1.28 | **parallel** | 1 / 1,338 ms | not run |
| Pico 2 W | RP2350, 2× Arm 150 MHz | 442 KB | WiFi | `mpexec-v1.29` (fork) | **parallel** | 1 / 1,394 ms | 1.90× / 1.80× |
| W6100-EVB-Pico2 | RP2350, 2× Arm 150 MHz | 457 KB | W6100 Ethernet | WIZnet 1.27 | **parallel** | 1 / 1,320 ms | 1.76× / 1.64× |
| Pico | RP2040, 2× M0+ 125 MHz | 238 KB | none | stock 1.27 | **parallel** | 2 / 2,789 ms | not run |
| W5500-EVB-Pico-PoE | RP2040, 2× M0+ 125 MHz | 192 KB | W5500 Ethernet | stock 1.29 | **parallel** | 1 / 2,911 ms | 1.94× / 1.75× |
| Olimex ESP32-P4-DevKit (no C6) | P4 rev 1.3, 2× RISC-V 400 MHz | 33 MB (PSRAM) | Ethernet | stock 1.29 `PRE_REV3` | timesliced | 11 / 944 ms | 1.00× / 0.99× |
| Olimex ESP32-P4-DevKit (no C6) | P4 rev 1.3, 2× RISC-V 400 MHz | 33 MB (PSRAM) | Ethernet | **mpexec parallel** 1.29 | **parallel** | 2 / 776 ms | 1.99× / 1.91× |
| ESP32-C5 dev board | C5, 1× RISC-V 240 MHz | 4.1 MB (PSRAM) | WiFi | stock 1.29 | timesliced | 8 / 1,228 ms | n/a (one core) |
| D1 mini ESP32 | ESP32-D0WD-V3, 2× Xtensa 240 MHz | 92 KB with WiFi up | WiFi | stock 1.29 | timesliced | 11 / 2,508 ms | 1.00× / 0.99× |
| D1 mini ESP32 | ESP32-D0WD-V3, 2× Xtensa 240 MHz | 104 KB with WiFi up | WiFi | **mpexec parallel** 1.29 | **parallel** | 10 / 2,257 ms | 1.38× / 1.67–1.71× |

"Loop lag" is `src/main.py`'s worst asyncio lag with a CPU-bound job (about
1.4 s on the Pico 2 and W6100, 2.9 s on the RP2040 boards, 1 s on the P4,
2.5 s on the D1 mini),
run on the thread backend or as a plain function on the loop. On esp32,
about 10 ms of it is asyncio's tick, not the job. "Speed-up" is
`tests/ad-hoc/parallel-check.py`: two copies of a job at once, against one.
2.00× is perfect. On the D1 mini, core 0 also runs WiFi, which takes some of
the gain. "not run" means that test hasn't been done on that board yet
([testing.md](testing.md), step 3). Free heap is `gc.mem_free()` on a
fresh boot. On the D1 mini it's taken after WiFi is up, because WiFi takes a
big share of so small a heap.

## The common soak

`long-soak-host.py --profile common` gives every board the same load,
sized for the smallest heap (the D1 mini). It runs all five job kinds through
the executor, plus, on the loop, a 5 ms heartbeat, heap churn and 2 echo
clients sending 128–1,024 B messages. Numbers in this table compare across
boards; numbers from the default profile don't, because that one sizes the load
to each board's heap.

| Board | Firmware | Length | Jobs/h | Errors | Events | Heartbeat worst / p99 | Ticks > 50 ms | Echo KB/s | RTT p50 / p99 | Heap slope |
|---|---|---|---|---|---|---|---|---|---|---|
| ESP32-P4 | mpexec parallel | 1 h | 153,852 | 0 | none | 71 / 12 ms | 61 | 129.6 | 7.5 / 17.5 ms | +1.2 KB/h (flat) |
| ESP32-P4 | stock | 1 h | 17,146 | 0 | none | 65 / 7 ms | 57 | 174.8 | 6.3 / 12.4 ms | flat |
| D1 mini | stock | 10 min smoke | 3,400 | 0 | none | 93 / 35 ms | 62 | 34.1 | 35 / 63 ms | – |
| D1 mini | stock | 1 h | 3,572 | 0 | none | 100 / 36 ms | 419 | 30.0 | 36.6 / 64.8 ms | +2.1 KB/h (rising, not a leak) |
| D1 mini | mpexec parallel | 1 h | 39,647 | 0 | none | 112 / 47 ms | 651 | 23.3 | 46.2 / 82.9 ms | settles at 71–73 KB, as stock |
| ESP32-C5 | stock | 1 h | 11,395 | 0 | none | 87 / 20 ms | 57 | 70.9 | 15.3 / 30.8 ms | flat (−0.5 KB/h of 4.07 MB) |
| W6100-EVB-Pico2 | WIZnet 1.27 | 1 h | 52,485 | 0 | none | 51 / 26 ms | 1 | 47.9 | 15.7 / 71.7 ms | flat: 400–409 KB over 6 h |
| W6100-EVB-Pico2 | patched TOE 1.29 | 10 h, 4 clients | 715,556 | 0 | none | 53 / 27 ms | 6 | 131 | 17.0 / 34.2 ms | flat (+264 B/h) |
| W5500-EVB-Pico-PoE | stock 1.29 | 1 h | 35,141 | 0 | none | 58 / 31 ms | 8 | 40.4 | 20.3 / 79.1 ms | flat (143 KB) |
| W5500-EVB-Pico-PoE | patched TOE 1.29 | 10 min smoke | ~37,800 | 0 | none | 47 / 30 ms | 0 | 73.6 | 17.4 / 38.0 ms | – |

Events are crashes, hangs and network failures. The go/no-go checks are no
errors, no events, and a flat heap floor. The D1 mini's floor is sampled every
10 min, and on both firmwares it wanders between 71 and 74 KB. So the harness's
slope, which leans on the first sample, says "rising" for stock and "falling"
for patched, and neither is a leak. The W6100's floor stepped from 408 to
400 KB in its 1 h run. A 6 h run settled it (2026-11-19,
`20261118-220252-w6100-common-6h`): the floor wanders between 399.6 and
409.2 KB with no trend (+430 B/h), with 319,137 jobs, 0 errors, no events,
heartbeat worst 56 ms, p99 26 ms in every hour. The C5's ran on 2026-11-19, the rest on 2026-11-18. Logs:
`soak-logs/20261118-{115637-p4-patched,125721-p4-stock,120050-d1mini-stock,130210-d1mini-patched,193551-w6100,222011-w5500}-common` and `soak-logs/20261119-081526-c5-common`.

The two WIZnet boards are parallel on stock firmware, since rp2 has no GIL.
At 150 MHz the W6100-EVB-Pico2 (RP2350) runs 52,485 jobs an hour, a third of
the patched P4 and a little more than the patched D1 mini, with one tick over
50 ms in the hour. The W5500-EVB-Pico-PoE (RP2040 at 125 MHz) runs 35,141,
about two thirds of that, with a flat heap. The 2 echo clients stay within the
W6100 firmware's connection limits (see "Known limits"), so it had none of the
10 s stalls that 4 clients cause.

What it shows, stock against patched, under the same load:

| | ESP32-P4 stock → patched | D1 mini stock → patched |
|---|---|---|
| Jobs/h | 17,146 → 153,852 (**9.0×**) | 3,572 → 39,647 (**11.1×**) |
| Echo | 175 → 130 KB/s (−26 %) | 30.0 → 23.3 KB/s (−22 %) |
| RTT p50 | 6.3 → 7.5 ms | 36.6 → 46.2 ms |
| Heartbeat p99 | 7 → 12 ms | 36 → 47 ms |
| Ticks > 10 ms | 560 → 11,490 | 114,124 → 109,633 |
| GC stop-the-world, % of time (worker + loop) | none on stock → 6.5 % + 3.0 % | none on stock → 6.2 % + 3.6 % |

- **The second core is real throughput.** About 10× the jobs on both chips.
  That's more than a second core alone would explain, because on stock the
  worker only runs when the loop hands over the GIL, and the loop is rarely
  idle.
- **The loop pays a little for it.** A worker allocating 10× as fast causes
  about 10× the collections. Each one stops both cores for a few ms (up to
  3.4 ms on the P4, 13.8 ms on the D1 mini), so echo throughput drops by about
  a quarter and the tail latency grows. The loop stays responsive: no
  heartbeat tick is late by more than about 110 ms on either firmware.
- **On the D1 mini, the loop's lateness is mostly WiFi**, not mpexec. Stock has
  as many ticks over 10 ms as patched does.
- Under the heavier default load, which is only possible on the P4, patched
  beat stock on echo as well (17× the jobs, 15 % more echo). There, stock's
  GIL hand-overs cost the loop more than the GC stops do.

For a node whose loop must stay quick, keep the jobs' allocation low. An
allocation-free job causes no collections, so it barely touches the loop.

## Parallel usage: a sensor node joining the bus

The realistic case, from `tests/ad-hoc/sensor-node.py`: a node polls a touch
pad every 20 ms as a switch, reads its temperature every second, and puts both
on the Outhouse bus. It joins the bus, and accepts busmon peers, with the
Outhouse Framework's own handshake: an Ed25519 verify of the peer's cert, then
an X25519 key exchange, both in pure Python (its `lib/crypto/`, compiled to
`.mpy`). The host (`sensor-node-host.py`) plays the hub and two busmon peers,
with throwaway test keys. The hub drops the node's link every 30 s and a busmon
dials in every 20 s, so the node does about 6 handshakes a minute while it
answers a hub command every 2 s. The crypto runs either **blocking** on the
loop, as the Outhouse Framework does today, or on an mpexec **worker**. Each
run is 12 minutes. All runs on 2026-11-18, logs `soak-logs/20261118-*-node-*`.

| ESP32-P4 (~70 handshakes per run) | patched, worker | stock, worker | patched, blocking | stock, blocking |
|---|---|---|---|---|
| Crypto per handshake | 970 ms | 1,044 ms | 897 ms | 845 ms |
| Touch poll late, worst | **91 ms** | 130 ms | 1,244 ms | 1,189 ms |
| Touch polls > 40 ms late | **33** | 273 | 103 | 103 |
| Heartbeat (5 ms) p99 | **13 ms** | 28 ms | 15 ms | 11 ms |
| Longest gap between temperature readings (1 s nominal) | 1.33 s | 1.33 s | 2.15 s | 2.15 s |
| Hub commands lost | 0 | 0 | 1 | 2 |

| D1 mini (~66 handshakes per run) | patched, worker | stock, worker | patched, blocking | stock, blocking |
|---|---|---|---|---|
| Crypto per handshake | 2,835 ms | 2,870 ms | 2,194 ms | 2,159 ms |
| Touch poll late, worst | **117 ms** | 277 ms | 2,461 ms | 2,457 ms |
| Touch polls > 40 ms late | **45** | 1,192 | 137 | 102 |
| Heartbeat (5 ms) p99 | **18 ms** | 50 ms | 17 ms | 17 ms |
| Longest gap between temperature readings (1 s nominal) | 1.35 s | 1.46 s | 3.37 s | 3.30 s |
| Hub commands lost | 1 | 0 | 11 (WiFi) | 0 |

| W6100-EVB-Pico2 (~65 handshakes per run) | stock, worker | stock, blocking |
|---|---|---|
| Crypto per handshake | 3,765 ms | 1,589 ms |
| Touch poll late, worst | **33 ms** | 1,652 ms |
| Touch polls > 40 ms late | **0** | 66 |
| Heartbeat (5 ms) p99 | 3 ms | 1 ms |
| Longest gap between temperature readings (1 s nominal) | 1.06 s | 2.58 s |
| Hub command round trip, p50 / p99 | **9.4 / 29 ms** | 9.2 / 1,271 ms |
| Hub commands lost | 0 | 0 |

| W5500-EVB-Pico-PoE (~65 handshakes per run) | stock, worker | stock, blocking |
|---|---|---|
| Crypto per handshake | 4,106 ms (job alone 3,724) | 3,081 ms |
| Touch poll late, worst | **42 ms** | 3,138 ms |
| Touch polls > 40 ms late | **1** | 66 |
| Heartbeat (5 ms) p99 | 11 ms | 5 ms |
| Longest gap between temperature readings (1 s nominal) | 1.05 s | 4.10 s |
| Hub command round trip, p50 / p99 | **13.5 / 32 ms** | 13.9 / 2,599 ms |
| Hub commands lost | 0 | 0 |

The rp2 boards have no touch pad, so their touch task only measures how late
each 20 ms poll runs. Their temperature is the chip's on-chip sensor. Their
runs came after the `TCP_NODELAY` fix, so they include the command round
trips. "Crypto per handshake" is the handshake's wait for its key, so on the
worker it includes queueing behind an overlapping handshake (25 of the
W5500's 63 found one running); the job alone is timed inside the worker.
Both ran on 2026-11-18 over Ethernet, logs
`soak-logs/20261118-*-node-{w6100,w5500}-*`.

0 handshake failures and 0 board errors in every run, except as noted. The
patched blocking run on the D1 mini lost its WiFi at 11 minutes, when the
access point disappeared (the board's scan stopped finding it), so it has 57
handshakes, and its lost commands are from that. Neither the P4 nor this
board crashed.

- **Blocking on the loop freezes the node for the whole handshake**: about
  1.2 s on the P4 and 2.5 s on the D1 mini, about 6 times a minute. Touch
  presses and temperature readings wait behind the crypto, and the hub's
  commands queue up.
- **On a worker, the freeze goes away on either firmware.** The worst touch
  delay drops 9–14× on the P4 and 9–21× on the D1 mini; the top of each range
  is the patched firmware.
- **The second core is what makes the D1 mini usable.** On stock, the worker
  shares the loop's core under the GIL, so 1,192 touch polls ran more than
  40 ms late, and the worst was 277 ms. On patched, 45 ran late, and the worst
  was 117 ms. On the P4 the difference is smaller (273 to 33), because its
  cores are faster and it has no WiFi on core 0.
- **The WIZnet boards are the cleanest worker case**: rp2 is parallel on
  stock firmware, and the network is on the loop's core. With the crypto on
  the worker, at most 1 touch poll ran more than 40 ms late, and hub commands
  came back in 29–32 ms at p99. Blocking, they took up to 1.3 s on the W6100
  and 2.6 s on the slower RP2040 W5500.
- **The crypto takes about 30 % longer on the D1 mini's worker** than when it
  blocks the loop. It shares core 0 with WiFi, or, on stock, takes turns with
  the loop. On the W5500 the job takes 21 % longer. On the W6100 it takes
  2.3× as long (3.5 s against 1.6 s): with a socket open, MicroPython on
  RP2350 stops sleeping in asyncio's poll and spins core 0 through mpexec's
  `ThreadSafeFlag` ~50,000 times a second, which slows core 1. The Pico 2 W
  does the same; the RP2040 W5500 and the ESP32s don't
  ([details](../todos/hardware-verification.md)). mpexec now avoids the
  flag on RP2350 (the timer pump, 2026-11-19): the job in the W6100's worker
  takes 2,219 ms (was 3,482), 1.4× the blocking time, and the handshake wait
  2,522 ms (was 3,765). On the Pico 2 W it's 2,302 ms against 1,563
  blocking (`soak-logs/20261119-{093418-node-w6100-thread-timerpump,093420-node-pico2w-thread,094647-node-pico2w-blocking}`).
  The tables above are from before the fix. A slower
  handshake is the right trade on every board, because the node stays
  responsive while it runs.

The ESP32 tables leave out the hub-command round trips. A Nagle /
delayed-ACK interaction in the host harness added up to ~107 ms to each, in
every mode.
With `TCP_NODELAY` on the host's sockets, fixed since, the stock P4 worker case
gives 10 ms p50 and 141 ms p99.

## Earlier soaks at each board's own size

These used the default profile, which sizes the load to the board's heap. So
they show each board's stability, not a comparison between boards.

| Board | Firmware | Run | Result |
|---|---|---|---|
| ESP32-P4 | mpexec parallel | 10 h overnight, full mix | 1,183,014 jobs, 0 errors, no events, heap +1.1 KB/h; 17× stock's job rate with more echo throughput |
| ESP32-P4 | mpexec parallel | 15 soft + 5 hard resets under traffic | 20 of 20 came back clean |
| ESP32-C5 | stock | 1 h, 4 clients | 5,051 jobs, 0 errors, no events, heap flat |
| W6100-EVB-Pico2 | WIZnet 1.27 | 1 h, 1 client | 37,410 jobs, 0 errors, heap flat. With 4 clients the WIZnet firmware stalls the loop for ~10 s, with or without mpexec |
| W5500-EVB-Pico-PoE | stock 1.29 | 1 h, 2 clients, tiny sizes (the common run) | 35,141 jobs, 0 errors, no events, heap floor flat at 142–144 KB |
| D1 mini | stock | 1 h, 2 clients, tiny sizes (the common run) | 3,572 jobs, 0 errors, no events, heap floor 71–74 KB |
| D1 mini | mpexec parallel | 1 h, 2 clients, tiny sizes (the common run) | 39,647 jobs (11× stock), 0 errors, no events, heap floor 71–73 KB |

The D1 mini's and the W5500's own size is the common load (both have under
200 KB free), so their rows repeat the common runs. The larger load ran out of memory on both firmwares (`MemoryError` on a
4 KB echo buffer with 1–8 KB messages). Below 200 KB free, `long-soak.py` now
picks the tiny sizes itself, and the D1 mini needs `--profile common` (or
`--clients 2 --payload 128 1024`) on the host side too.

## Known limits

- **One worker per board.** rp2 allows one extra thread, and the ESP32
  firmware pins one worker to core 0.
- **Jobs are bytes in, bytes out.** They don't touch hardware, sockets or
  flash, because the network stack stays on the loop's core
  ([../todos/rp2-core1-hazards.md](../todos/rp2-core1-hazards.md)).
- **rp2's lwIP stalls the loop for ~10 s with 3 or more busy TCP
  connections, then drops the stalled write's data**, and allows 5
  connections at once. The write returns as if it had sent everything, so
  the peer is left missing up to 2 KB. It's MicroPython's lwIP binding, not
  the network driver: the W6100 (WIZnet 1.27 and 1.29) and the Pico 2 W on
  WiFi (stock 1.28, 1.29 and the 1.30 nightly) behave the same
  ([../issues/rp2-lwip-send-stall.md](../issues/rp2-lwip-send-stall.md)).
  It affects the Outhouse Framework on every rp2 board, mpexec or not: keep
  to 1–2 busy connections and small messages, and frame messages so a lost
  chunk shows up as an error. The W5500 (RP2040) wasn't
  tested beyond the 2-client soak. The results above are from WIZnet's 1.27
  lwIP build; the W6100 now runs the patched TOE firmware (next point).
- **On WIZnet boards, the patched TOE firmware avoids lwIP altogether.**
  `firmware/rp2/wiznet-toe/` builds WIZnet's TOE firmware (TCP on the
  Ethernet chip) with a patch that makes its sockets work under asyncio. On
  the W6100, 4 echo clients get ~101 KB/s each with no stalls or lost bytes,
  one gets ~380 KB/s, and up to 8 connections fit, against lwIP's 5. The
  RP2040 W5500 builds the same driver and passes the same tests: 4 clients
  at ~79 KB/s each, and in the soak echo 73.6 KB/s against 40.4 on stock
  1.29 lwIP, RTT p99 38 ms against 79 (10 min). A 10 h
  mpexec soak with 4 clients ran with 0 errors and a flat heap
  ([../../firmware/rp2/wiznet-toe/README.md](../../firmware/rp2/wiznet-toe/README.md)).
  WIZnet's own TOE build serves one asyncio client at a time
  ([../issues/wiznet-toe-sockets.md](../issues/wiznet-toe-sockets.md)).
- **RP2350 spins core 0 while a socket is open** (the W6100 and the Pico 2 W,
  on 1.27–1.29 and the 1.30 nightly): asyncio's poll stops sleeping, which
  costs power and slows a worker on core 1 by up to 2.7×. RP2040 and ESP32 don't
  ([../todos/hardware-verification.md](../todos/hardware-verification.md)).
  mpexec's share is fixed: on RP2350 the pump polls on a 5 ms timer instead
  of a `ThreadSafeFlag`, which cuts the slowdown to about 1.1–1.25× for up to
  ~7 ms more latency per result (`pump_ms=None` restores the flag). The
  socket's own spin is MicroPython's and stays, still in the v1.30.0 nightly
  on both Arm and RISC-V. The upstream report is drafted in
  [../issues/rp2350-poll-spin.md](../issues/rp2350-poll-spin.md).
- **The ESP32 mpexec parallel firmware is experimental**: opt-in, and checked
  on the P4 and the D1 mini only.
