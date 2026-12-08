# rp2 (RP2350): poll stops sleeping while an lwIP socket is open

**Status:** filed as
[micropython#20063](https://github.com/micropython/micropython/issues/20063)
(2026-12-02). Cause confirmed with a build (2026-11-20), and
a fix that keeps E2's software spinlocks tested on the W6100-EVB-Pico2
(2026-11-21, the fork's `rp2350-e2-safe-spinlock` branch) and the Pico 2 W
(2026-11-25, the fork's `mpexec-v1.29`: `poll-spin.py` with a socket open
~850 passes/s against stock v1.29.0's ~54,000, and the core-1 loop 3.32 s
with or without it, against 3.42 → 4.65 s).
Reproduced on stock v1.28.0, v1.29.0 and the v1.30.0-preview.298.g7622af7285
nightly (Arm and RISC-V), and WIZnet's v1.27 and v1.29 lwIP builds.

## Upstream context (checked 2026-12-02)

- **The mechanism is already known.** pico-sdk#1812 (closed 2024-09-30):
  on RP2350 the software spinlocks' `ldaexb`/`strexb` set the event flag,
  a quirk of the RP2350 silicon. In that thread `peterharperuk` named this
  path: "inserting a soft timer calls `pendsv_suspend` which uses a
  recursive mutex which also uses spinlocks".
- **Fixed for the sleep timer only.** PR #16454 (merged 2025-05-12) moved
  `mp_wfe_or_timeout()` back to the pico-sdk's alarm pool, which closed
  #16562 ("On RP2350 `time.sleep_ms` is a busy wait loop").
- **What's left is this case,** not reported: polling an lwIP socket takes
  `pendsv_mutex` through `pendsv_suspend()` on every pass, so the WFE never
  sleeps. Master is unchanged here: `mutex_extra.c` and `pendsv.c` are
  untouched since, and the pico-sdk is still `079c6f39`. The 2026-11-02
  `modselect.c` commits only touch `register()`.

**Next:** one PR with this fix and #20064's
([rp2-atomic-section-sev.md](rp2-atomic-section-sev.md)); `0bf17266c` sits
on `rp2-atomic-nowait`.

## What it means here

- **The Outhouse Framework's own board (the Pico 2 W) is affected, mpexec or
  not.** Whenever a socket is open, which is always on a node, core 0 runs
  flat out instead of sleeping in asyncio's poll. That costs power, and it
  slows whatever runs on core 1.
- **Core 1 is slowed through the XIP flash cache.** The spin path is larger
  than the 16 KB cache both cores share, so core 0 misses ~900,000 times a
  second, and core 1's own fetches from flash slow down with it: on the
  Pico 2 W (stock v1.29.0, `tests/ad-hoc/xip-cache.py`) a bytecode loop on
  core 1 runs 1.52× slower with a socket open, while the same loop as viper
  (native code in RAM) isn't slowed at all. So any core-1 job running from
  flash, bytecode or C, pays it
  ([rp2-poll-spin-timelines.md](../notes/rp2-poll-spin-timelines.md)).
- **mpexec's share is worked around.** A pump waiting on a
  `ThreadSafeFlag`, a Python pollable, runs Python on each of those extra
  passes. So on RP2350 `Executor(pump_ms="auto")` polls the done-list on a
  5 ms timer instead (`Capabilities.flag_spins`). That roughly halves the
  slowdown (`docs/todos/hardware-verification.md`, the W6100-EVB-Pico2 run).
  What's left is the spin itself, which only a fix in MicroPython removes.
- **On a fixed firmware the flag is the better pump.** With the fix below,
  `pump-bench.py` ran the core-1 job in the same time with a socket open as
  without (1.04 s), the 5 ms timer pump took 1.06 s, and the flag's round
  trip is 1.2 ms against the timer's 6.4 ms. Once a release has the fix,
  `flag_spins` should check the firmware version, so the flag comes back.
- **WIZnet's TOE firmware spins for a different reason**, on RP2040 as well,
  and only with core 1 running: the atomic section's release sends a SEV
  ([rp2-atomic-section-sev.md](rp2-atomic-section-sev.md)). On RP2350 that
  fix also needs this one, since the atomic mutex sits on a software
  spinlock too.

## The cause

At the nightly's commit (`7622af7285`, pico-sdk `079c6f39`), and WIZnet's
`7395f7408` (pico-sdk 2.3.0):

1. Without POSIX `poll`, `poll_set_poll_until_ready_or_timeout()`
   (`extmod/modselect.c`) loops: `poll_set_poll_once()`, then
   `mp_event_wait_ms()`. On rp2 that's `mp_wfe_or_timeout()` →
   `best_effort_wfe_or_timeout()`, a WFE.
2. Polling an lwIP socket takes and releases the lwIP lock:
   `lwip_lock_acquire()` → `pendsv_suspend()` → a recursive mutex
   (`ports/rp2/pendsv.c`).
3. The port knows that mutex must not set the event bit. `pendsv.c` says:
   "Important to use a 'nowait' mutex here as softtimer updates PendSV from
   the loop of mp_wfe_or_timeout(), where we don't want the CPU event bit to
   be set". So `recursive_mutex_nowait_exit()` (`ports/rp2/mutex_extra.c`)
   leaves out the SEV that the pico-sdk's `recursive_mutex_exit()` sends.
4. On RP2350, though, the pico-sdk uses software spinlocks by default
   (`PICO_USE_SW_SPIN_LOCKS`, because of erratum RP2350-E2). Its own
   `lock_core.h` says "spin_lock_blocking() already posts an event to the
   current core: ldaexb/strex on Arm, amoor.w.aq on RISC-V". So taking the
   mutex's spinlock sets the event bit anyway, the nowait exit can't help,
   and the next WFE falls straight through. On RP2040 the spinlocks are SIO
   hardware and post no event, so RP2040 doesn't spin.

**The test.** WIZnet's v1.29 lwIP build for the W6100-EVB-Pico2, built
twice from the same source, once as is and once with
`PICO_USE_SW_SPIN_LOCKS=0` (`firmware/rp2/wiznet-toe/build.sh` with
`STACK=lwip SW_SPIN_LOCKS=0`; that script is gone, and
`firmware/rp2/wiznet-toe/README.md` says how to build it now), with `tests/ad-hoc/poll-spin.py` (its
core-1 loop doesn't allocate, so the slowdown isn't the GC):

| build | `ioctl`/s, no socket → socket | core-1 loop, flag → flag + socket |
|---|---|---|
| software spinlocks (as shipped) | ~850 → ~52,500 | 3.33 → 4.38 s |
| hardware spinlocks | ~850 → ~850 | 3.31 → 3.31 s |

The same with core 1 busy: ~44,100 against ~860. With hardware spinlocks
poll sleeps exactly as it does on RP2040. That build isn't a fix, because
it brings E2 back.

## The fix (branch `rp2350-e2-safe-spinlock`)

The pico-sdk keeps its software spinlocks. Only MicroPython's own mutexes
in `ports/rp2/mutex_extra.{c,h}` change: the "nowait" recursive mutexes
(`pendsv_mutex`, the GC mutex) and the atomic section's mutex. They guard
their state with one hardware spinlock from the pico-sdk's E2-safe set
(number 31, `MICROPY_RP2_MUTEX_HW_SPIN_LOCK_NUM`), taken by reading its SIO
register, which posts no event. That needs a copy of
`recursive_mutex_try_enter()` on that lock. With software spinlocks
selected, nothing else in the pico-sdk touches the hardware ones. The bootrom's
locks are separate. On RP2040 it compiles to the same pico-sdk calls as before.

It sits on top of [rp2-atomic-section-sev.md](rp2-atomic-section-sev.md)'s
`rp2-atomic-nowait`; the two together fix both spins, and both are in the
fork's `v1.29.0-mpexec.3` release. The spinlock helpers
must be `__force_inline`. Left as `static inline`, GCC emitted them once in
flash, and every GC lock from a RAM function went out through a veneer: an
allocating loop on core 1 ran 9 % slower on RP2040.

Tested on the W6100-EVB-Pico2 (WIZnet's v1.29 lwIP build) and the
W5500-EVB-Pico (stock v1.29.0 source, TOE mode), 2026-11-21:

| | stock | `PICO_USE_SW_SPIN_LOCKS=0` | both fixes |
|---|---|---|---|
| RP2350, `ioctl`/s with an lwIP socket, core 1 busy | ~44,100 | ~860 | ~850 |
| RP2350, `ioctl`/s with an atomic-section pollable, core 1 busy | ~34,500 | ~32,600 | ~851 |
| RP2350, core-1 loop, no socket → socket | 3.33 → 4.38 s | 3.31 → 3.31 s | 3.38 → 3.38 s |
| RP2350, `pump-bench` flag pump, no socket → socket | 1.03 → 1.35 s | – | 1.04 → 1.04 s |
| RP2040, `ioctl`/s with a TOE socket, core 1 busy | ~17,600 | – | ~832 |
| RP2040, core-1 loop, no socket → socket | 6.37 → 8.31 s | – | 6.36 → 6.42 s |

The core-1 loops don't allocate (`x = (x + i) & 0xFFFF`).

- **Mutual exclusion:** both cores increment a counter inside
  `disable_irq()`/`enable_irq()` 200,000 times each. Nothing is lost:
  2.90 s on RP2350 (3.22 s stock), 5.09 s on RP2040 (6.24 s stock).
- **mpexec's soak** (`--profile common`, 10 min, W6100, lwIP): 0 errors, no
  events, 4.4 jobs/s per kind against 2.9 on WIZnet's 1.27 lwIP build, echo
  62.3 KB/s against 47.9, RTT p99 64 ms, heartbeat worst 38 ms
  (`soak-logs/20261121-102524-w6100-lwip-e2-safe-inlined-common`).
- **Pico 2 W** (CYW43 WiFi, `mpexec-v1.29`, 2026-11-25): with a socket
  open, ~850 passes/s against stock v1.29.0's ~54,000, and the core-1 loop
  3.32 s with or without the socket (stock: 3.42 → 4.65 s).
- **Not tested:** the RISC-V build.
