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
| W6100-EVB-Pico2 | RP2350, 2× Arm 150 MHz | 457 KB | W6100 Ethernet | WIZnet 1.27 | **parallel** | not run | not run |
| Pico | RP2040, 2× M0+ 125 MHz | 238 KB | none | stock 1.27 | **parallel** | 2 / 2,789 ms | not run |
| Olimex ESP32-P4-DevKit (no C6) | P4 rev 1.3, 2× RISC-V 400 MHz | 33 MB (PSRAM) | Ethernet | stock 1.29 `PRE_REV3` | timesliced | 11 / 944 ms | 1.00× / 0.99× |
| Olimex ESP32-P4-DevKit (no C6) | P4 rev 1.3, 2× RISC-V 400 MHz | 33 MB (PSRAM) | Ethernet | **mpexec parallel** 1.29 | **parallel** | 2 / 776 ms | 1.99× / 1.91× |
| ESP32-C5 dev board | C5, 1× RISC-V 240 MHz | 4.1 MB (PSRAM) | WiFi | stock 1.29 | timesliced | 8 / 1,228 ms | n/a (one core) |
| D1 mini ESP32 | ESP32-D0WD-V3, 2× Xtensa 240 MHz | 92 KB with WiFi up | WiFi | stock 1.29 | timesliced | 11 / 2,508 ms | 1.00× / 0.99× |
| D1 mini ESP32 | ESP32-D0WD-V3, 2× Xtensa 240 MHz | 104 KB with WiFi up | WiFi | **mpexec parallel** 1.29 | **parallel** | 10 / 2,257 ms | 1.38× / 1.67–1.71× |

"Loop lag" is `src/main.py`'s worst asyncio lag with a CPU-bound job (about
1.4 s on the Pico 2, 1 s on the P4, 2.5 s on the D1 mini),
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
| ESP32-C5 | stock | 1 h | *to run* | | | | | | | |
| W6100-EVB-Pico2 | WIZnet 1.27 | 1 h | *to run* | | | | | | | |

Events are crashes, hangs and network failures. The go/no-go checks are no
errors, no events, and a flat heap floor. The D1 mini's floor is sampled every
10 min, and on both firmwares it wanders between 71 and 74 KB. So the harness's
slope, which leans on the first sample, says "rising" for stock and "falling"
for patched, and neither is a leak. All runs on 2026-11-18. Logs:
`soak-logs/20261118-{115637-p4-patched,125721-p4-stock,120050-d1mini-stock,130210-d1mini-patched}-common`.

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

## Earlier soaks at each board's own size

These used the default profile, which sizes the load to the board's heap. So
they show each board's stability, not a comparison between boards.

| Board | Firmware | Run | Result |
|---|---|---|---|
| ESP32-P4 | mpexec parallel | 10 h overnight, full mix | 1,183,014 jobs, 0 errors, no events, heap +1.1 KB/h; 17× stock's job rate with more echo throughput |
| ESP32-P4 | mpexec parallel | 15 soft + 5 hard resets under traffic | 20 of 20 came back clean |
| ESP32-C5 | stock | 1 h, 4 clients | 5,051 jobs, 0 errors, no events, heap flat |
| W6100-EVB-Pico2 | WIZnet 1.27 | 1 h, 1 client | 37,410 jobs, 0 errors, heap flat. With 4 clients the WIZnet firmware stalls the loop for ~10 s, with or without mpexec |
| D1 mini | stock | 1 h, 2 clients, tiny sizes (the common run) | 3,572 jobs, 0 errors, no events, heap floor 71–74 KB |
| D1 mini | mpexec parallel | 1 h, 2 clients, tiny sizes (the common run) | 39,647 jobs (11× stock), 0 errors, no events, heap floor 71–73 KB |

The D1 mini's own size is the common load, so its rows repeat the common
runs. The larger load ran out of memory on both firmwares (`MemoryError` on a
4 KB echo buffer with 1–8 KB messages). Below 200 KB free, `long-soak.py` now
picks the tiny sizes itself, and the D1 mini needs `--profile common` (or
`--clients 2 --payload 128 1024`) on the host side too.

## Known limits

- **One worker per board.** rp2 allows one extra thread, and the ESP32
  firmware pins one worker to core 0.
- **Jobs are bytes in, bytes out.** They don't touch hardware, sockets or
  flash, because the network stack stays on the loop's core
  ([../todos/rp2-core1-hazards.md](../todos/rp2-core1-hazards.md)).
- **WIZnet 1.27 boards**: 5 TCP sockets in all, and ~10 s loop stalls with 4
  or more busy connections. This is a firmware limit that affects the Outhouse
  Framework too.
- **The ESP32 mpexec parallel firmware is experimental**: opt-in, and checked
  on the P4 and the D1 mini only.
