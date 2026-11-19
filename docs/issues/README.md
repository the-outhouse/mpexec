# Upstream issues

Bugs found while testing mpexec that belong to someone else's project:
MicroPython, the pico-sdk, a vendor's firmware. One file per issue. Each
opens with a **Status:** line (draft, filed with a link, or fixed in a named
release), then says what it means for mpexec and the Outhouse Framework, then
gives the report as it was (or will be) filed upstream, ready to paste.

The evidence behind each one stays in `docs/todos/hardware-verification.md`
and `tests/ad-hoc/`; the issue file links to it rather than repeating it.

## Issues

- [rp2350-poll-spin.md](rp2350-poll-spin.md) — MicroPython, rp2: on RP2350,
  asyncio's poll stops sleeping while an lwIP socket is open, so core 0 runs
  flat out and core 1 slows by up to 2.7×. Still in the v1.30.0 nightly, Arm
  and RISC-V. mpexec works around its share (the timer pump). **Status:**
  draft, not filed.
- [gc-split-heap-auto-lock.md](gc-split-heap-auto-lock.md) — MicroPython,
  `py/gc.c`: with split-heap-auto and no GIL, growing the heap ran unlocked
  and then released a GC lock it didn't hold, so both cores could take the
  same block (the patched P4's start-up Guru Meditation). **Status:** fixed
  upstream in micropython#19918 (merged 2026-11-18), not by us; drop the
  patch's own fix when rebasing.

- [rp2-lwip-send-stall.md](rp2-lwip-send-stall.md) — MicroPython,
  `extmod/modlwip.c` (rp2): with 3+ busy TCP connections a socket write
  blocks the asyncio loop for 10 s waiting for lwIP memory, then returns
  the full length without sending anything, so the stream silently loses
  those bytes. Stock 1.28, 1.29 and the 1.30 nightly on the Pico 2 W, and
  WIZnet's 1.27 and 1.29 lwIP builds on the W6100; the loss checked on 1.29
  and the nightly, and the same code is on master. It was listed here as a
  WIZnet candidate until 2026-11-19. **Status:** draft, not filed.

## Candidates

- WIZnet's TOE build (v1.29.0-WIZnet-timeout, `TOE-W6100_EVB_PICO2`, the
  chip's own TCP stack): an asyncio server serves only one connection at a
  time. Other clients connect and get no data, and a closed connection is
  never seen (the handler count only rises), until the chip's 8 sockets run
  out and connections are refused. One client gets ~380 KB/s with no
  stalls. Part of it is visible in the driver
  (`extmod/network_wiznet5k.c`, `wiznet5k_socket_ioctl()`): poll reports
  readable only when the chip holds received bytes, never when the peer has
  closed (`SOCK_CLOSE_WAIT` with nothing left to read), so asyncio's read
  never wakes to see the end of the stream. And `wiznet5k_socket_accept()`
  turns the listening socket into the connection, then opens a new
  listener, so there's no backlog. Why other clients get no data at all
  isn't clear yet. To narrow down to a plain `select.poll` repro before
  reporting it to WIZnet (`WIZnet-ioNIC/WIZnet-EVB-Pico-micropython`).
