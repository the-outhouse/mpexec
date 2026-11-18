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
| Pico 2 W | RP2350, 2× Arm 150 MHz | 449 KB | WiFi | stock 1.28 | **parallel** | 1 / 1,338 ms | – |
| W6100-EVB-Pico2 | RP2350, 2× Arm 150 MHz | 457 KB | W6100 Ethernet | WIZnet 1.27 | **parallel** | – | – |
| Pico | RP2040, 2× M0+ 125 MHz | 238 KB | none | stock 1.27 | **parallel** | 2 / 2,789 ms | – |
| Olimex ESP32-P4-DevKit (no C6) | P4 rev 1.3, 2× RISC-V 400 MHz | 33 MB (PSRAM) | Ethernet | stock 1.29 `PRE_REV3` | timesliced | 11 / 944 ms | 1.00× / 0.99× |
| | | | | **mpexec parallel** 1.29 | **parallel** | – | 1.99× / 1.91× |
| ESP32-C5 dev board | C5, 1× RISC-V 240 MHz | 4.1 MB (PSRAM) | WiFi | stock 1.29 | timesliced | 8 / 1,228 ms | n/a (one core) |
| D1 mini ESP32 | ESP32-D0WD-V3, 2× Xtensa 240 MHz | 92 KB with WiFi up | WiFi | stock 1.29 | timesliced | – | – |
| | | | | **mpexec parallel** 1.29 | **parallel** | 10 ms (thread) | 1.38× / 1.71× |

"Loop lag" is `src/main.py`'s worst asyncio lag with a ~1 s CPU-bound job,
run on the thread backend or as a plain function on the loop. On esp32,
about 10 ms of it is asyncio's tick, not the job. "Speed-up" is
`tests/ad-hoc/parallel-check.py`: two copies of a job at once, against one.
2.00× is perfect. On the D1 mini, core 0 also runs WiFi, which takes some of
the gain.

## The common soak

`long-soak-host.py --profile common` gives every board the same load,
sized for the smallest heap (the D1 mini). It runs all five job kinds through
the executor, plus, on the loop, a 5 ms heartbeat, heap churn and 2 echo
clients sending 128–1,024 B messages. Numbers in this table compare across
boards; numbers from the default profile don't, because that one sizes the load
to each board's heap.

| Board | Firmware | Length | Jobs/h | Errors | Events | Heartbeat worst / p99 | Ticks > 50 ms | Echo KB/s | RTT p50 / p99 | Heap slope |
|---|---|---|---|---|---|---|---|---|---|---|
| ESP32-P4 | mpexec parallel | 1 h | *running* | | | | | | | |
| ESP32-P4 | stock | 1 h | *to run* | | | | | | | |
| D1 mini | stock | 10 min smoke | 3,400 | 0 | none | 93 / 35 ms | 62 | 34.1 | 35 / 63 ms | – |
| D1 mini | stock | 1 h | *running* | | | | | | | |
| D1 mini | mpexec parallel | 1 h | *to run* | | | | | | | |
| ESP32-C5 | stock | 1 h | *to run* | | | | | | | |
| W6100-EVB-Pico2 | WIZnet 1.27 | 1 h | *to run* | | | | | | | |

Events are crashes, hangs and network failures. The go/no-go checks are no
errors, no events, and a flat heap floor.

## Earlier soaks at each board's own size

These used the default profile, so they show each board's stability, not a
comparison between boards.

| Board | Firmware | Run | Result |
|---|---|---|---|
| ESP32-P4 | mpexec parallel | 10 h overnight, full mix | 1,183,014 jobs, 0 errors, no events, heap +1.1 KB/h; 17× stock's job rate with more echo throughput |
| ESP32-P4 | mpexec parallel | 15 soft + 5 hard resets under traffic | 20 of 20 came back clean |
| ESP32-C5 | stock | 1 h, 4 clients | 5,051 jobs, 0 errors, no events, heap flat |
| W6100-EVB-Pico2 | WIZnet 1.27 | 1 h, 1 client | 37,410 jobs, 0 errors, heap flat. With 4 clients the WIZnet firmware stalls the loop for ~10 s, with or without mpexec |
| D1 mini | either | default load | doesn't fit in 92 KB on either firmware (`MemoryError`), which is why the common profile exists |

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
