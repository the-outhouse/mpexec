# rp2: poll spins when its wait loop takes the atomic section with core 1 running

**Status:** filed as
[micropython#20064](https://github.com/micropython/micropython/issues/20064)
(2026-12-02), beside #20063 ([rp2350-poll-spin.md](rp2350-poll-spin.md)).
A fix tested on RP2040 and RP2350 (the fork's `rp2-atomic-nowait` branch; RP2350 also needs
`rp2350-e2-safe-spinlock` from [rp2350-poll-spin.md](rp2350-poll-spin.md),
tested 2026-11-21; both are in the fork's `v1.29.0-mpexec.3` release). Reproduced on stock v1.29.0
(micropython.org's W5500-EVB-Pico image, and v1.29.0 built in TOE mode) and
WIZnet's v1.29 builds. Next: one PR with both fixes.

## What it means here

- **mpexec is what triggers it.** The spin needs a thread on core 1, which
  is what mpexec's thread backend puts there. Then anything that enters and
  leaves MicroPython's atomic section in `select.poll`'s wait makes core 0
  spin and slows the worker.
- **The worker is slowed through the XIP flash cache.** Each spinning pass
  runs a path larger than the 16 KB cache both cores share, so core 0
  misses ~700,000 times a second, and core 1's fetches from flash slow
  down with it: on the Pico 2 W (stock v1.29.0, `tests/ad-hoc/xip-cache.py`)
  a bytecode loop on core 1 runs 1.39× slower, while the same loop as viper
  (native code in RAM) isn't slowed. Not measured on RP2040, whose VM runs
  from flash through the same kind of cache
  ([rp2-poll-spin-timelines.md](../notes/rp2-poll-spin-timelines.md)).
- **Where that happens in practice:** WIZnet's TOE drivers take the atomic
  section around every chip access, so a TOE socket in the poll set spins
  poll. That's true of stock MicroPython's `network_wiznet5k.c` and of
  WIZnet's `network_wiznet6k.c`. The `wiznet-toe-sockets` fix sidesteps it by reading
  each socket's state from the chip at most once a millisecond
  ([wiznet-toe-sockets.md](wiznet-toe-sockets.md)). lwIP builds don't take
  the atomic section in poll, so lwIP alone doesn't show this.
- **On RP2350 it stacks with [rp2350-poll-spin.md](rp2350-poll-spin.md).**
  Removing the SEV fixes RP2040, but on RP2350 taking the software spinlock
  under the mutex posts an event anyway. That issue's fix (`rp2350-e2-safe-spinlock`)
  puts the atomic mutex on an E2-safe hardware spinlock. With both fixes,
  RP2350 makes ~851 passes a second with core 1 busy, and core 1 isn't
  slowed.

## The cause

At v1.29.0 (`0fd6c57`):

- `select.poll` without POSIX poll checks each object, then sleeps in
  `mp_event_wait_ms()` → `mp_wfe_or_timeout()`, a WFE (`extmod/modselect.c`).
- On rp2, `MICROPY_BEGIN_ATOMIC_SECTION()` is
  `mp_thread_begin_atomic_section()` (`ports/rp2/mpthreadport.c`). Until
  core 1 starts that's a plain interrupt disable. After, it's
  `recursive_mutex_enter_blocking_and_disable_interrupts(&atomic_mutex)`.
- The matching `recursive_mutex_exit_and_restore_interrupts()`
  (`ports/rp2/mutex_extra.c`) releases with
  `lock_internal_spin_unlock_with_notify()`, which is `spin_unlock()` plus
  `__sev()`. That SEV sets the event flag on core 0 too, so poll's next WFE
  returns at once and the loop runs again: a spin, for as long as each pass
  takes the atomic section.
- The SEV is there to wake a waiter: the enter blocks with
  `lock_internal_spin_unlock_with_wait()`, a WFE. `pendsv.c` already avoids
  this for its own mutex with the "nowait" variants (waiter spins on
  try-enter, exit has no SEV), for the same reason.

## The fix (branch `rp2-atomic-nowait`)

The atomic mutex gets the "nowait" treatment: in
`recursive_mutex_enter_blocking_and_disable_interrupts()` the waiter releases
the spinlock and retries instead of WFE-ing, and
`recursive_mutex_exit_and_restore_interrupts()` drops the SEV. Atomic
sections are short, so the waiter's spin is short too. Tested (2026-11-21;
the core-1 loop is `x = (x + i) & 0xFFFF` a million times, which doesn't
allocate, so the slowdown isn't the GC):

| board | build | pollable that takes the atomic section, core 1 busy | core-1 loop, plain → that pollable |
|---|---|---|---|
| W5500-EVB-Pico (RP2040) | stock v1.29.0 | ~23,800 polls/s | 6.41 → 7.97 s |
| W5500-EVB-Pico (RP2040) | v1.29.0 + patch | ~814 | 6.36 → 6.40 s |
| W6100-EVB-Pico2 (RP2350) | WIZnet v1.29 lwIP | ~34,500 | 3.34 → 4.69 s |
| W6100-EVB-Pico2 (RP2350) | the same, hardware spinlocks | ~32,500 | 3.32 → 4.67 s |
| W6100-EVB-Pico2 (RP2350) | + patch | ~35,700 | 3.38 → 4.60 s |
| W6100-EVB-Pico2 (RP2350) | + patch, hardware spinlocks | ~830 | 3.34 → 3.34 s |
| W6100-EVB-Pico2 (RP2350) | + patch + `rp2350-e2-safe-spinlock` | ~860 | 3.38 → 3.38 s |

The same patch on stock v1.29.0 in TOE mode with a listening socket
(`tests/ad-hoc/poll-spin.py`): ~855 polls/s with core 1 busy instead of
~17,600, and the core-1 loop 6.42 s instead of 8.31 s (6.37 s with no
socket). Both cores
incrementing a counter inside `disable_irq()`/`enable_irq()`, 200,000 times
each: no increments lost, and 5.1 s against 6.2 s unpatched on RP2040
(3.3 s against 3.2 s on RP2350).
