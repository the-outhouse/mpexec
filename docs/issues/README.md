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
  and RISC-V. Cause confirmed: the pico-sdk's software spinlocks (erratum E2)
  set the event bit. Fix tested on the W6100 and the Pico 2 W: MicroPython's own mutexes on
  one E2-safe hardware spinlock (the fork's `rp2350-e2-safe-spinlock`), the
  rest left on software spinlocks. mpexec works around its share (the timer
  pump). **Status:** filed as micropython#20063.
- [gc-split-heap-auto-lock.md](gc-split-heap-auto-lock.md) — MicroPython,
  `py/gc.c`: with split-heap-auto and no GIL, growing the heap ran unlocked
  and then released a GC lock it didn't hold, so both cores could take the
  same block (the patched P4's start-up Guru Meditation). **Status:** fixed
  upstream in micropython#19918 (merged 2026-11-18), not by us; drop the
  `esp32-mpexec-parallel` branch's own fix when rebasing.

- [rp2-lwip-send-stall.md](rp2-lwip-send-stall.md) — MicroPython,
  `extmod/modlwip.c` (rp2): with 3+ busy TCP connections a socket write
  blocks the asyncio loop for 10 s waiting for lwIP memory, then returns
  the full length without sending anything, so the stream silently loses
  those bytes. Stock 1.28, 1.29 and the 1.30 nightly on the Pico 2 W, and
  WIZnet's 1.27 and 1.29 lwIP builds on the W6100; the loss checked on 1.29
  and the nightly, and the same code is on master. **Status:** raised on
  PR #19705 (the stall is #19704).

- [wiznet-toe-sockets.md](wiznet-toe-sockets.md) — WIZnet's TOE firmware
  (v1.29.0-WIZnet-timeout, W6100-EVB-Pico2, the chip's own TCP stack):
  `poll()` never wakes on socket events, the listener has no backlog (other
  connects are refused until `accept()` runs), a client's close is never
  seen, `close()` sends no FIN, and a non-blocking listener turns blocking
  after one accept; with core 1 running, poll spins instead. That's why an
  asyncio server on it serves one client at a time, though that one gets
  ~380 KB/s. The fork's `wiznet-toe-sockets` branch fixes all of it
  (tested on the W6100: 4 clients at ~101 KB/s each, no lost bytes; and on
  the RP2040 W5500, which builds the same driver: ~79 KB/s each).
  **Status:** parked: WIZnet's repo takes no issues, and the code is
  moving upstream (micropython#19985); recheck there first.

- [rp2-atomic-section-sev.md](rp2-atomic-section-sev.md) — MicroPython,
  `ports/rp2/mutex_extra.c`: with core 1 running, leaving the atomic
  section sends a SEV, so anything that takes it in `select.poll`'s wait
  (stock WIZNET5K in TOE mode, or just `machine.disable_irq()` in a
  pollable) makes poll spin, ~24,000–35,000 passes a second, and core 1
  runs up to 1.6× slower. RP2040 and RP2350. A no-network repro on stock
  v1.29.0, and a fix tested on both chips (the fork's `rp2-atomic-nowait`;
  RP2350 also needs the poll-spin fix; the two are tested together).
  **Status:** filed as micropython#20064.

## Candidates

None open.
