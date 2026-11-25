# rp2 (RP2350): poll stops sleeping while an lwIP socket is open

**Status:** draft, not filed. Cause confirmed with a build (2026-11-20), and
a fix that keeps E2's software spinlocks tested on the W6100-EVB-Pico2
(2026-11-21, the fork's `rp2350-e2-safe-spinlock` branch) and the Pico 2 W
(2026-11-25, the fork's `mpexec-v1.29`: `poll-spin.py` with a socket open
~850 passes/s against stock v1.29.0's ~54,000, and the core-1 loop 3.32 s
with or without it, against 3.42 → 4.65 s).
Reproduced on stock v1.28.0, v1.29.0 and the v1.30.0-preview.298.g7622af7285
nightly (Arm and RISC-V), and WIZnet's v1.27 and v1.29 lwIP builds. To file
at <https://github.com/micropython/micropython/issues>.

## What it means here

- **The Outhouse Framework's own board (the Pico 2 W) is affected, mpexec or
  not.** Whenever a socket is open, which is always on a node, core 0 runs
  flat out instead of sleeping in asyncio's poll. That costs power, and it
  slows whatever runs on core 1.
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
`STACK=lwip SW_SPIN_LOCKS=0`), with `tests/ad-hoc/poll-spin.py` (its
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
fork's `v1.29.0-mpexec.1` release. The spinlock helpers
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

## Draft for upstream

Ready to paste. Swap `SSID` and `KEY` for a real network before running it.

---

**Title:** rp2 (RP2350): `select.poll` / asyncio stops sleeping while an lwIP socket is in the poll set

**Port, boards, firmware**
- rp2, RP2350, both the Arm and the RISC-V builds.
- Pico 2 W: stock v1.28.0 and v1.29.0, and the nightly
  v1.30.0-preview.298.g7622af7285 (2026-11-17), Arm and RISC-V.
- W6100-EVB-Pico2: WIZnet's v1.27.0 and v1.29.0 builds.
- Not affected: RP2040 (W5500-EVB-Pico, stock v1.29.0) and ESP32-C5
  (stock v1.29.0).

**What happens**

With a listening lwIP socket registered, `poll.ipoll(timeout)` stops
sleeping between its internal passes. It still returns at the normal rate,
but a Python object registered beside the socket has its `ioctl` called
about 40,000–63,000 times a second, against about 850 without the socket.
So core 0 runs flat out whenever a socket is open. That costs power, and it
slows anything on core 1: a loop there takes up to 2.7× as long, and 1.3×
even when it doesn't allocate. asyncio waits on `select.poll`, so every asyncio program with a socket
open is affected.

**Reproduction** (Pico 2 W; the W6100 board shows the same with `network.WIZNET6K`)

```python
import io, select, socket, time, network

class Counter(io.IOBase):
    def __init__(self): self.n = 0
    def ioctl(self, req, arg):
        self.n += 1
        return 0

wlan = network.WLAN(network.STA_IF); wlan.active(True)
wlan.connect("SSID", "KEY")
while not wlan.isconnected():
    time.sleep_ms(100)

s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", 7820)); s.listen(1); s.setblocking(False)

for with_sock in (False, True):
    c = Counter(); p = select.poll(); p.register(c, select.POLLIN)
    if with_sock:
        p.register(s, select.POLLIN)
    t = time.ticks_ms(); calls = 0
    while time.ticks_diff(time.ticks_ms(), t) < 1000:
        p.ipoll(5); calls += 1
    print("socket=%d ipoll/s=%d ioctl/s=%d" % (with_sock, calls, c.n))
```

On the nightly (Arm):

```
socket=0 ipoll/s=200 ioctl/s=852
socket=1 ipoll/s=200 ioctl/s=58960
```

**Results**

| Board | Firmware | `ioctl` calls a second, no socket → socket |
|---|---|---|
| Pico 2 W (RP2350, Arm) | v1.28.0 | ~855 → ~38,500 |
| Pico 2 W (RP2350, Arm) | v1.29.0 | ~850 → ~54,300 |
| Pico 2 W (RP2350, Arm) | v1.30.0-preview.298 | ~850 → ~59,000 |
| Pico 2 W (RP2350, RISC-V) | v1.30.0-preview.298 | ~850 → ~63,300 |
| W6100-EVB-Pico2 (RP2350, Arm) | WIZnet v1.27.0 | ~850 → ~50,400 |
| W6100-EVB-Pico2 (RP2350, Arm) | WIZnet v1.29.0 | ~850 → ~52,500 |
| W5500-EVB-Pico (RP2040) | v1.29.0 | ~860 → ~860 |
| ESP32-C5 | v1.29.0 | ~230 → ~200 |

`ipoll/s` is 200 in every case: it's the passes inside each call that
multiply. Two network drivers spin on RP2350: CYW43 (Pico 2 W) and WIZnet
over SPI (W6100).

**Effect on the other core.** A loop on core 1 (`_thread`), timed while
core 0 calls `ipoll(5)` on an `asyncio.ThreadSafeFlag`, alone and then with
the socket added. On the Pico 2 W the loop was `x += i * i` 300,000 times,
which allocates a bignum on most passes. On the W6100 it's also
`x = (x + i) & 0xFFFF` a million times, which doesn't allocate at all:

| Board | Firmware | Loop | Flag | Flag + socket |
|---|---|---|---|---|
| Pico 2 W (Arm) | v1.28.0 | allocating | 5.9 s | 16.1 s |
| Pico 2 W (Arm) | v1.29.0 | allocating | 5.9 s | 9.0 s |
| Pico 2 W (Arm) | v1.30.0-preview.298 | allocating | 5.8 s | 8.8 s |
| Pico 2 W (RISC-V) | v1.30.0-preview.298 | allocating | 5.4 s | 9.2 s |
| W6100-EVB-Pico2 | WIZnet v1.29.0 | allocating | 5.9 s | 8.4 s |
| W6100-EVB-Pico2 | WIZnet v1.29.0 | allocation-free | 3.33 s | 4.38 s |

**Cause (confirmed by building with hardware spinlocks)**

At `7622af7285` with pico-sdk `079c6f39`:
- The non-POSIX `poll_set_poll_until_ready_or_timeout()` in
  `extmod/modselect.c` calls `poll_set_poll_once()` and then
  `mp_event_wait_ms()`, which is `best_effort_wfe_or_timeout()` on rp2.
- Polling an lwIP socket takes and releases the lwIP lock:
  `lwip_lock_acquire()` → `pendsv_suspend()` → `pendsv_mutex`.
- `pendsv.c` uses a "nowait" mutex for this, so that the CPU event bit isn't
  set inside `mp_wfe_or_timeout()`'s loop, and `recursive_mutex_nowait_exit()`
  leaves out the SEV.
- But on RP2350 the pico-sdk defaults to software spinlocks
  (`PICO_USE_SW_SPIN_LOCKS`, because of erratum RP2350-E2). Its `lock_core.h`
  says `spin_lock_blocking()` "already posts an event to the current core:
  ldaexb/strex on Arm, amoor.w.aq on RISC-V". So every pass sets the event
  bit through the spinlock itself, and the next WFE returns at once.
  RP2040's SIO hardware spinlocks don't post an event.

To check, we built the same source (WIZnet's v1.29.0 for the
W6100-EVB-Pico2, pico-sdk 2.3.0) a second time with
`PICO_USE_SW_SPIN_LOCKS=0`. Nothing else changed:

| Build | `ioctl`/s, no socket → socket | allocation-free core-1 loop, flag → flag + socket |
|---|---|---|
| default (software spinlocks) | ~850 → ~52,500 | 3.33 → 4.38 s |
| `PICO_USE_SW_SPIN_LOCKS=0` | ~850 → ~850 | 3.31 → 3.31 s |

That build brings E2 back, so it isn't the fix.

**A fix that keeps E2's workaround** (commit [`0bf17266c`](https://github.com/the-outhouse/micropython/commit/0bf17266c),
on top of the one in #<rp2-atomic-section-sev>; we'll open it as a PR;
tested on Arm, not RISC-V)

The pico-sdk keeps software spinlocks. Only MicroPython's own mutexes in
`ports/rp2/mutex_extra.{c,h}` change: the "nowait" recursive mutexes
(`pendsv_mutex`, the GC mutex) and the atomic section's mutex guard their
state with one hardware spinlock from the E2-safe set (31), taken by reading
its SIO register, which posts no event. With software spinlocks selected
nothing else in the pico-sdk uses the hardware ones. On RP2040 the change
compiles to the same pico-sdk calls as before. The helpers are
`__force_inline`, because otherwise GCC put them in flash behind veneers and
the GC mutex got slower.

On the W6100-EVB-Pico2 with WIZnet's v1.29.0 lwIP build:

| Build | `ioctl`/s with a socket, core 1 busy | allocation-free core-1 loop, flag → flag + socket |
|---|---|---|
| default | ~44,100 | 3.33 → 4.38 s |
| with the patch | ~854 | 3.38 → 3.38 s |

Both cores taking the atomic section 200,000 times each lose no increments.
A 10-minute mixed load (threads, GC, lwIP echo traffic) ran with no errors.
We're happy to test a branch on these boards.

---
