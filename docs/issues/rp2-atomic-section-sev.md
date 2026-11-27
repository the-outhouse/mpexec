# rp2: poll spins when its wait loop takes the atomic section with core 1 running

**Status:** draft, not filed (2026-11-20), with a fix tested on RP2040 and
RP2350 (the fork's `rp2-atomic-nowait` branch; RP2350 also needs
`rp2350-e2-safe-spinlock` from [rp2350-poll-spin.md](rp2350-poll-spin.md),
tested 2026-11-21; both are in the fork's `v1.29.0-mpexec.3` release). Reproduced on stock v1.29.0
(micropython.org's W5500-EVB-Pico image, and v1.29.0 built in TOE mode) and
WIZnet's v1.29 builds. To file at
<https://github.com/micropython/micropython/issues>, beside
[rp2350-poll-spin.md](rp2350-poll-spin.md).

## What it means here

- **mpexec is what triggers it.** The spin needs a thread on core 1, which
  is what mpexec's thread backend puts there. Then anything that enters and
  leaves MicroPython's atomic section in `select.poll`'s wait makes core 0
  spin and slows the worker.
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

## Draft for upstream

Ready to paste.

---

**Title:** rp2: `select.poll` spins while core 1 runs if the poll loop enters the atomic section

**Port, boards, firmware**
- rp2, RP2040 and RP2350.
- W5500-EVB-Pico (RP2040): stock v1.29.0, and v1.29.0 built with
  `MICROPY_PY_LWIP=0` (WIZNET5K in TOE mode).
- W6100-EVB-Pico2 (RP2350): WIZnet's v1.29 build (the same `ports/rp2`
  and `extmod/modselect.c` as v1.29.0).

**What happens**

Once a thread runs on core 1, anything in `select.poll`'s wait loop that
enters and leaves `MICROPY_BEGIN/END_ATOMIC_SECTION()` stops poll from
sleeping: it makes ~24,000 (RP2040) to ~35,000 (RP2350) passes a second
instead of ~850. Core 0 runs flat out, and an allocation-free loop on
core 1 runs 1.2–1.4× slower. With core 1 idle it doesn't happen.

A real case: WIZNET5K in TOE mode (`MICROPY_PY_LWIP=0`) takes the atomic
section around every chip access, so a listening socket in the poll set is
enough: ~17,600 passes a second, and an allocation-free core-1 loop takes
8.31 s instead of 6.37 s.

**Reproduction** (any rp2 board, no network)

```python
import io, select, time, machine, _thread

class Atomic(io.IOBase):
    def __init__(self): self.n = 0
    def ioctl(self, req, arg):
        self.n += 1
        machine.enable_irq(machine.disable_irq())
        return 0

run = [True]
def busy():
    while run[0]:
        pass

for core1 in (False, True):
    if core1:
        _thread.start_new_thread(busy, ()); time.sleep_ms(50)
    c = Atomic(); p = select.poll(); p.register(c, select.POLLIN)
    t = time.ticks_ms()
    while time.ticks_diff(time.ticks_ms(), t) < 1000:
        p.ipoll(5)
    print("core1=%d ioctl/s=%d" % (core1, c.n))
run[0] = False
```

On the W5500-EVB-Pico, stock v1.29.0:

```
core1=0 ioctl/s=823
core1=1 ioctl/s=23889
```

The same class without the `disable_irq()`/`enable_irq()` line gives ~830
both times.

**Cause**

With core 1 running, `mp_thread_end_atomic_section()` calls
`recursive_mutex_exit_and_restore_interrupts()` (`ports/rp2/mutex_extra.c`),
which ends with `lock_internal_spin_unlock_with_notify()`: `spin_unlock()`
and `__sev()`. The SEV sets core 0's event flag, so the WFE in
`mp_wfe_or_timeout()` (via `mp_event_wait_ms()` in
`poll_set_poll_until_ready_or_timeout()`) returns at once. `pendsv.c`
already uses "nowait" mutex functions for `pendsv_mutex` for this reason.

**Fix**

Commit [`5d5fc8b7d`](https://github.com/the-outhouse/micropython/commit/5d5fc8b7d) on v1.29.0 (we'll open it as a
PR). It gives the atomic mutex the same treatment: the waiter in
`recursive_mutex_enter_blocking_and_disable_interrupts()` spins on the
spinlock instead of WFE-ing, and the exit drops the SEV:

```diff
--- a/ports/rp2/mutex_extra.c
+++ b/ports/rp2/mutex_extra.c
@@ -20,7 +20,10 @@ uint32_t __time_critical_func(recursive_mutex_enter_blocking_and_disable_interru
             assert(total); // check for overflow
             return save;
         }
-        lock_internal_spin_unlock_with_wait(&mtx->core, save);
+        // Spin rather than WFE, so that the exit below needn't SEV (which
+        // would wake mp_wfe_or_timeout() in select.poll's wait).
+        spin_unlock(mtx->core.spin_lock, save);
+        tight_loop_contents();
     } while (true);
 }
 
@@ -31,7 +34,8 @@ void __time_critical_func(recursive_mutex_exit_and_restore_interrupts)(recursive
     if (!--mtx->enter_count) {
         mtx->owner = LOCK_INVALID_OWNER_ID;
     }
-    lock_internal_spin_unlock_with_notify(&mtx->core, save);
+    // No SEV: a waiter in the enter above spins rather than WFEs.
+    spin_unlock(mtx->core.spin_lock, save);
 }
```

With it, RP2040: ~814 passes a second with core 1 busy, and the core-1 loop
6.40 s against 6.36 s. With both cores incrementing a counter inside
`disable_irq()`/`enable_irq()` 200,000 times each, no increments are lost.

On RP2350 the patch alone doesn't help, because of #<rp2350-poll-spin>:
taking the mutex's software spinlock (`PICO_USE_SW_SPIN_LOCKS`, erratum E2)
posts an event itself. With the patch and `PICO_USE_SW_SPIN_LOCKS=0`
(only for testing, it brings E2 back), RP2350 gives ~830 passes a second and
no slowdown on core 1. The fix proposed there (MicroPython's own mutexes on
one hardware spinlock from the E2-safe set, the pico-sdk left on software
spinlocks) completes this one: ~851 passes a second on RP2350, no slowdown.

---
