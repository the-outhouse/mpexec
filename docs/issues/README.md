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
  set the event bit, and a build with hardware spinlocks doesn't spin.
  mpexec works around its share (the timer pump). **Status:** draft, not
  filed.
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
  and the nightly, and the same code is on master. **Status:** draft, not
  filed.

- [wiznet-toe-sockets.md](wiznet-toe-sockets.md) — WIZnet's TOE firmware
  (v1.29.0-WIZnet-timeout, W6100-EVB-Pico2, the chip's own TCP stack):
  `poll()` never wakes on socket events, the listener has no backlog (other
  connects are refused until `accept()` runs), a client's close is never
  seen, `close()` sends no FIN, and a non-blocking listener turns blocking
  after one accept; with core 1 running, poll spins instead. That's why an
  asyncio server on it serves one client at a time, though that one gets
  ~380 KB/s. `firmware/rp2/wiznet-toe/toe-sockets.patch` fixes all of it
  (tested on the W6100: 4 clients at ~101 KB/s each, no lost bytes; and on
  the RP2040 W5500, which builds the same driver: ~79 KB/s each).
  **Status:** draft, not filed, with a tested patch.

## Candidates

- MicroPython, rp2 (`ports/rp2/mutex_extra.c`): with core 1 running,
  `mp_thread_end_atomic_section()` releases its mutex with
  `lock_internal_spin_unlock_with_notify()`, a SEV. Anything that takes the
  atomic section inside `select.poll`'s wait loop makes the WFE return at
  once, so poll spins. On RP2040 and RP2350 alike, with any spinlock type.
  Seen through WIZnet's TOE driver (`wizchip_cris_enter`): stock TOE spins
  at ~14,000 (W5500, RP2040) and ~23,000 (W6100) passes a second with core 1
  busy, and core 1 runs 33–60 % slower (`tests/ad-hoc/poll-spin.py`). Stock
  MicroPython's `network_wiznet5k.c` takes the atomic section the same way,
  so its TOE builds should too (untested). Worth filing once there's a
  repro on stock firmware; the TOE patch avoids it by caching poll results.
