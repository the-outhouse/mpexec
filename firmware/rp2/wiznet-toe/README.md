# WIZnet TOE firmware with working sockets

WIZnet's TOE firmware for its EVB-Pico boards runs TCP on the Ethernet chip
itself (the TCP offload engine), with no lwIP on the RP2350. One client gets
~380 KB/s with no loop stalls, against ~100 KB/s and 10 s stalls on lwIP
([../../../docs/issues/rp2-lwip-send-stall.md](../../../docs/issues/rp2-lwip-send-stall.md)).
But WIZnet's socket driver can't serve concurrent connections from asyncio
([../../../docs/issues/wiznet-toe-sockets.md](../../../docs/issues/wiznet-toe-sockets.md)).
The fix is the `wiznet-toe-sockets` branch of
[the-outhouse/micropython](https://github.com/the-outhouse/micropython), in
`extmod/network_wiznet6k.c`. Images for the W6100-EVB-Pico2 and
W5500-EVB-Pico, with the rp2 fixes too, are attached to the fork's
[`v1.29.0-wiznet-mpexec.2`](https://github.com/the-outhouse/micropython/releases/tag/v1.29.0-wiznet-mpexec.2) release.

**Status:** tested on the W6100-EVB-Pico2 (2026-11-19, including a 10 h
soak) and the W5500-EVB-Pico-PoE (2026-11-20), not yet offered to
WIZnet. Built from WIZnet's v1.29.0-WIZnet-timeout source (`fix-wiznet-timeout`
@ `7395f7408`, pico-sdk `98a542c1a`). The default build,
`mpexec-wiznet-v1.29` (that source with the TOE fix and the rp2 fixes,
`85932cfca`), passes on both boards (2026-11-25): all six `toe-poll.py`
cases, `atomic-spin.py` at ~820 passes/s with core 1 busy, and
`poll-spin.py` at ~1,800/s with a socket open, as in the results below.
Other WIZnet boards build the same driver but are untested.

Since 2026-12-08 the fix is in the fork's `develop-1.29`, `v1.29.0` with
every fix the fork carries merged in, WIZnet's boards included. Its first
release, `v1.29.0-outhouse.1`, passes all six `toe-poll.py` cases on the
W6100-EVB-Pico2.

## Build and flash

The build is [mpfreezer](https://pypi.org/project/mpfreezer/) (podman or
docker, and git), from a spec in `firmware/rp2/`:

```shell
mpfreezer build firmware/rp2/W6100_EVB_PICO2-TOE.yaml     # W6100-EVB-Pico2, TOE
mpfreezer build firmware/rp2/W5500_EVB_PICO-TOE.yaml      # W5500-EVB-Pico(-PoE), RP2040
mpfreezer build firmware/rp2/W6100_EVB_PICO2-TOE.yaml --board W5500_EVB_PICO2 \
    --out firmware/rp2/build/W5500_EVB_PICO2-TOE.uf2      # another WIZnet board (untested)
mpfreezer build firmware/rp2/W6100_EVB_PICO2-TOE.yaml --variant '' \
    --out firmware/rp2/build/W6100_EVB_PICO2-lwip.uf2     # the lwIP build of the same source
mpfreezer build firmware/rp2/W6100_EVB_PICO2-TOE.yaml --repo ~/code/micropython \
    --ref my-branch --out ...                             # a branch of a local clone, unpushed
```

The image lands in `firmware/rp2/build/` (gitignored). Each spec builds the
fork at `v1.29.0-outhouse.1` from mpfreezer's cache, so a rebuild is
incremental. `--ref` takes any branch, tag or commit of the fork, `--repo`
another repo. To try a change, commit it on a branch of the fork and build
that. TOE is a board variant (`mpconfigvariant_TOE.cmake`, which sets
`MICROPY_PY_LWIP 0` after the board's own file), so `--variant ''` is the
board as WIZnet ships it. Refs from before the variant (`wiznet-toe-sockets`,
WIZnet's own tags, stock `v1.29.0`) have no `TOE`: build one of those in TOE
mode from a clone with `set(MICROPY_PY_LWIP 0)` in the board's
`mpconfigboard.cmake`, through `--micropython`, as below.

Every WIZnet board in WIZnet's source, the W5500 and W5100S ones included,
builds `extmod/network_wiznet6k.c` (`network.WIZNET6K`), so the fix
applies to all of them. Stock MicroPython's W5500 and W5100S boards use the
older `network_wiznet5k.c` (`network.WIZNET5K`) instead, which the fix
doesn't touch. In TOE mode that driver can't serve asyncio at all: its
`settimeout()` is a TODO that always raises `EINVAL`, so `setblocking(False)`
fails.

The hardware-spinlock build for
[rp2350-poll-spin.md](../../../docs/issues/rp2350-poll-spin.md) (testing
only: it brings back erratum RP2350-E2) is a local edit: in a clone of the
fork, append `list(APPEND MICROPY_DEF_BOARD PICO_USE_SW_SPIN_LOCKS=0)` to the
board's `mpconfigboard.cmake` and build that checkout as it is with
`--micropython ~/code/micropython`.

To flash: hold BOOTSEL (or `mpremote bootloader`), and copy the UF2 onto the
`RP2350` drive (`RPI-RP2` on an RP2040 board). The filesystem is kept. Bring the network up with
`ifconfig`, since TOE builds have no `ipconfig`:

```python
import network
nic = network.WIZNET6K(); nic.active(True); nic.ifconfig("dhcp")
```

## What the fix changes

All in the TOE half of `extmod/network_wiznet6k.c`; the lwIP build is
untouched.

- **`poll()` wakes up.** The chip doesn't interrupt in TOE mode, so poll
  used to notice a socket event only when its own timeout ran out. Each poll
  of a socket now arms a one-shot 2 ms soft timer (`WIZNET6K_POLL_MS`), whose
  interrupt ends poll's wait so it reads the chip again. Nothing runs while
  nobody polls.
- **No spin with core 1 running.** Every chip access takes MicroPython's
  atomic section, which with core 1 running is a mutex that sends a SEV on
  release, so poll's WFE returned at once and it spun (~23,000 passes a
  second on the W6100, ~14,000 on the W5500). Each socket's poll result is now
  read from the chip at most once a millisecond, and cleared when a recv,
  send, accept or close changes it.
- **A real backlog.** A listening socket is now a server record (`fileno`
  64+) that keeps up to `min(backlog, 4)` chip sockets listening on its port
  (`WIZNET6K_MAX_LISTEN`). `accept()` takes whichever has a connection, and
  the server tops itself up from free chip sockets. Before, the one
  listening chip socket became the connection, and every connect until the
  next `accept()` was refused. A new socket that finds no free chip socket
  takes back a spare listener.
- **Readable means what asyncio expects.** A listener is readable as soon
  as a connection is waiting, even before the client sends anything (before,
  only once it had sent data). A connection whose peer closed or reset
  (`SOCK_CLOSE_WAIT`/`SOCK_CLOSED`) is readable, so asyncio's read sees the
  end of the stream (before, it waited forever).
- **`close()` sends a FIN** (`Sn_CR_DISCON`) on a connected socket, and the
  chip socket is freed once the handshake finishes. Before, `Sn_CR_CLOSE`
  dropped the connection without telling the peer.
- **A closed socket forgets its chip socket number**, so a second close (the
  finaliser) or a poll can't touch a chip socket that has been reused.
  `recv()`/`send()` no longer close the chip socket themselves when the peer
  goes; `close()` does.
- **A listener stays non-blocking** after an accept (its timeout used to be
  reset to blocking when it moved to a new chip socket).
- **`accept()` returns the peer's port** (`Sn_DPORT`), not the board's.
- **DNS and DHCP claim a free chip socket** instead of using sockets 2 and 1
  whatever holds them.

## Results (W6100-EVB-Pico2, 2026-11-19)

The asyncio echo test (`tests/ad-hoc/echo-stall.py`, clients sending 1–8 KB,
checking every byte), per client:

| clients | lwIP (WIZnet v1.29) | stock TOE | patched TOE |
|---|---|---|---|
| 1 | ~100 KB/s | ~380 KB/s | 370–384 KB/s |
| 2 | ~100 KB/s | 1 served, 1 refused | 201 KB/s |
| 3 | 10 s stalls, lost bytes | 1 served, 2 refused | 133 KB/s |
| 4 | 10–20 s stalls, lost bytes | 1 served, 3 refused | 101–104 KB/s, loop worst 17 ms |

- Every byte came back in every patched run, with no write over 500 ms, and
  the board saw every client close. The same held with no timer task in the
  loop at all, which on stock TOE never wakes.
- `tests/ad-hoc/toe-poll.py` (a plain `select.poll` server): 4 clients
  connecting together are all accepted, a client's close is seen at once,
  every board-side close reaches the client as end of stream, and 10
  connections in a row reuse two chip sockets.
- Up to 8 connections at once (every chip socket, against lwIP's 5). With
  all 8 in use, DNS and outgoing connects fail with `EMFILE`; with 6 held,
  an outgoing connection and a DNS lookup worked beside the server.
- mpexec's soak (`long-soak-host.py --profile common`, worker on core 1,
  all five job kinds), 10 min each, both with 0 errors and no events:

  | | lwIP (WIZnet 1.27, 1 h) | patched TOE, 2 clients | patched TOE, 4 clients |
  |---|---|---|---|
  | jobs/s per kind | 2.9 | 4.1 | 4.0 |
  | echo | 47.9 KB/s | 129 KB/s | 146 KB/s |
  | RTT p50 / p99 | 15.7 / 71.7 ms | 8.1 / 27.1 ms | 16.6 / 36.1 ms |
  | heartbeat worst / p99 | 51 / 26 ms | 35 / 21 ms | 46 / 27 ms |
  | ticks over 50 ms | 1 | 0 | 0 |

  Logs: `soak-logs/20261119-203206-w6100-toe-patched-common` and
  `20261119-204210-w6100-toe-patched-4c`.
- The same soak with 4 clients for 10 h
  (`soak-logs/20261119-212157-w6100-toe-patched-overnight`): 715,556 jobs
  (4.0/s per kind every hour), 0 errors, no events, 1 start, 39 worker
  restarts. Each hour: echo 128–135 KB/s, RTT p50/p99 17/34 ms, heartbeat
  worst 48–53 ms / p99 26–27 ms, 0–1 ticks over 50 ms (6 in all). The heap
  floor is flat (425,216 → 426,640 B, +264 B/h). Against lwIP's 6 h run with
  2 clients: 3.0 jobs/s per kind, echo ~47 KB/s, RTT p99 71.5 ms, heartbeat
  worst 50–56 ms.
- Cost: with a listening socket in the poll set, poll wakes about 1,000
  times a second while waiting. An allocation-free loop on core 1 runs 1.7 %
  slower with the socket open, against 23 % on stock TOE (which spins).

## Results (W5500-EVB-Pico-PoE, 2026-11-20)

The same fix, `BOARD=W5500_EVB_PICO` (RP2040 at 125 MHz, W5500: 8
sockets, 2 KB each way). It builds unchanged.

- `echo-stall.py`, 30 s per case, every byte back, no write over 2 ms:

  | clients | per client | loop worst |
  |---|---|---|
  | 1 | 297 KB/s | 9 ms |
  | 2 | 157–159 KB/s | 12 ms |
  | 3 | 104–105 KB/s | 15 ms |
  | 4 | 78–79 KB/s | 18 ms |

- `toe-poll.py`: all six host cases pass (held, byeclose, peerclose,
  silent, four, serial), as on the W6100.
- `poll-spin.py` with a listening socket and core 1 busy: ~1,800 `ioctl`/s
  (stock TOE: ~13,900). An allocation-free core-1 loop runs 3.5 % slower
  with the socket open (stock TOE: 39 %); the 1 kHz wake costs more on the
  slower chip.
- mpexec's soak (`--profile common`), 10 min each, 0 errors, no events:

  | | stock 1.29 lwIP (1 h) | patched TOE, 2 clients | patched TOE, 4 clients |
  |---|---|---|---|
  | jobs/s per kind | 2.0 | 2.1 | 2.1 |
  | echo | 40.4 KB/s | 73.6 KB/s | 86.1 KB/s |
  | RTT p50 / p99 | 20.3 / 79.1 ms | 17.4 / 38.0 ms | 26.0 / 51.9 ms |
  | heartbeat worst / p99 | 58 / 31 ms | 47 / 30 ms | 52 / 34 ms |
  | ticks over 50 ms | 8 | 0 | 2 |

  Logs: `soak-logs/20261120-163831-w5500-toe-patched-common` and
  `20261120-164835-w5500-toe-patched-4c`.

## Limits

- 8 chip sockets in all, shared by connections, a server's spare
  listeners, outgoing connections, DNS and DHCP. A node that makes outgoing
  connections should keep a socket free.
- 2 KB of chip buffer per socket each way (WIZnet's split of the W6100's
  and W5500's 16 KB), so one `send()` queues at most 2 KB. The W5100S has
  4 sockets, not 8.
- Up to 2 ms more latency on a wake-up than an interrupt would give. The
  chip's INTn pin (GP21 on this board) could make it event-driven, but a
  socket nobody polls would hold the pin low and hide the others' events.
- Like WIZnet's driver, not safe to use from two cores at once. mpexec's
  jobs don't touch sockets anyway.
