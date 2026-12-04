# rp2 poll spins: what happens, step by step

Both upstream issues end the same way: on core 0, `select.poll`'s wait
executes a WFE that should sleep but returns at once, because something in
the same pass set core 0's own event flag. They differ in what sets it.

- **micropython#20063** ([rp2350-poll-spin.md](../issues/rp2350-poll-spin.md)):
  RP2350 only, any lwIP socket in the poll set, core 1 not needed. The
  pico-sdk's software spinlock sets the flag as a side effect.
- **micropython#20064** ([rp2-atomic-section-sev.md](../issues/rp2-atomic-section-sev.md)):
  RP2040 and RP2350, a thread on core 1, and something in the poll pass
  that takes the atomic section. The atomic mutex's release sends an
  explicit SEV.

Source references are to v1.29.0 (`0fd6c57`) and the pico-sdk it pins
(`98a542c`). The fixes are on the fork's `rp2350-e2-safe-spinlock` and
`rp2-atomic-nowait` branches, both in `v1.29.0-mpexec.3`.

## Terms

- **SIO** (single-cycle I/O): registers each core reaches in one cycle,
  off the main bus. It holds the 32 hardware spinlocks: reading one claims
  it (non-zero means you got it), writing it releases it. These are plain
  register accesses and don't touch the event flag.
- **WFE / SEV**: WFE sleeps until the core's event flag is set (or an
  interrupt arrives), then clears it. If the flag is already set, WFE
  clears it and returns without sleeping. SEV sets the flag on both cores,
  the sender included.
- **Erratum RP2350-E2**: writes to other SIO registers can release most of
  the RP2350's hardware spinlocks. The pico-sdk lists 5–7, 10–11 and 26–31
  as unaffected, and by default (`PICO_USE_SW_SPIN_LOCKS`) builds every
  spinlock on RP2350 in software instead: an exclusive load/store on a byte
  in RAM (`ldaexb`/`strexb` on Arm, `amoor.w.aq` on RISC-V). On RP2350,
  taking one sets the core's event flag (pico-sdk#1812).
- **Recursive mutex**: an `owner` and an `enter_count`, guarded by a
  spinlock that's held only for the few instructions that read and update
  them.

## #20063: an lwIP socket on RP2350

The scenario is `tests/ad-hoc/poll-spin.py`'s SPIN part: a listening lwIP
socket that nobody connects to, and a `Counter` pollable whose `ioctl` just
counts, registered in one `select.poll`. No thread on core 1. Core 0 calls
`p.ipoll(5)` in a loop for a second. An asyncio program with a socket open
does the same: its loop waits in `ipoll()`.

### One `ipoll(5)` call on core 0

1. `ipoll(5)` enters `poll_set_poll_until_ready_or_timeout()`'s loop
   (`extmod/modselect.c`) with a 5 ms deadline.
2. **The check:** `poll_set_poll_once()` calls each object's `ioctl`.
   `Counter.ioctl` counts one pass and returns 0.
3. **The socket's check:** `lwip_socket_ioctl()` (`extmod/modlwip.c`)
   starts with `MICROPY_PY_LWIP_ENTER`, which on rp2 is
   `lwip_lock_acquire()` → `pendsv_suspend()` (`ports/rp2/mpnetworkport.c`,
   `ports/rp2/pendsv.c`).
4. **Enter `pendsv_mutex`:** `pendsv_suspend()` →
   `mp_thread_recursive_mutex_lock()` → `recursive_mutex_nowait_enter_blocking()`
   → the pico-sdk's `recursive_mutex_try_enter()`. That takes the mutex's
   spinlock with `spin_lock_blocking()`.
5. **The spinlock sets the event flag.** On RP2350 with software
   spinlocks, `spin_lock_blocking()` is `SW_SPIN_LOCK_LOCK`, an
   `ldaexb`/`strexb` loop on a byte in RAM. Taking it sets core 0's event
   flag. The mutex's owner and count are updated and the spinlock is
   released.
6. The socket isn't ready (nobody is connecting), so `ioctl` reports
   nothing.
7. **Leave `pendsv_mutex`:** `MICROPY_PY_LWIP_EXIT` → `lwip_lock_release()`
   → `pendsv_resume()` → `recursive_mutex_nowait_exit()`
   (`ports/rp2/mutex_extra.c`). This is the pico-sdk's
   `recursive_mutex_exit()` with the SEV left out, so that
   `pendsv_mutex` doesn't set the event flag; `pendsv.c` says so. But it
   still takes the mutex's spinlock with `spin_lock_blocking()`, which sets
   the flag again (step 5).
8. Nothing is ready and the deadline hasn't passed.
9. **The wait:** `mp_event_wait_ms()` → `mp_wfe_or_timeout()` sets an
   alarm for the time left and executes WFE.
10. **WFE doesn't sleep.** The flag from steps 5 and 7 is set, so WFE
    clears it and returns at once.
11. Back to step 2: the same two spinlock takes set the flag again, and the
    WFE falls through again. This repeats until the 5 ms are up: about
    52,500 passes a second on the W6100-EVB-Pico2 and 54,000 on the Pico 2
    W, against about 850 with no socket.
12. `ipoll` returns with nothing ready, and Python calls it again.

### Core 1

13. Core 1 plays no part. If a thread runs there (`poll-spin.py`'s CORE1
    part), it's slowed while core 0 spins: 3.42 → 4.65 s for a fixed loop
    on the Pico 2 W. It's slowed through the XIP flash cache (see "Why core
    1 slows" below). That slowdown is how mpexec's benchmarks exposed the
    spin. Without core 1 the only symptom is core 0 running flat out: more
    power, no visible error.

### For comparison

- **RP2040:** `spin_lock_blocking()` reads an SIO spinlock register, which
  doesn't set the event flag. With the nowait exit's SEV left out, nothing
  sets it, and step 10's WFE sleeps until the next interrupt, about every
  millisecond.
- **RP2350 built with `PICO_USE_SW_SPIN_LOCKS=0`:** the same as RP2040,
  about 850 passes a second, but erratum E2 is back. A test build, not a
  fix.
- **With the fix (`rp2350-e2-safe-spinlock`):** MicroPython's own mutexes
  (`pendsv_mutex`, the GC mutex, the atomic mutex) guard their owner and
  count with hardware spinlock 31, which is E2-safe, taken by reading its
  SIO register. That needs a copy of `recursive_mutex_try_enter()` on that
  lock (step 4). Steps 5 and 7 no longer set the flag, step 10's WFE
  sleeps, and poll makes about 850 passes a second with the socket open.
  The pico-sdk keeps its software spinlocks for everything else.

## #20064: the atomic section with a thread on core 1

The scenario is `tests/ad-hoc/atomic-spin.py` on RP2040: no network, an
`Atomic` pollable whose `ioctl` does
`machine.enable_irq(machine.disable_irq())`, which is the atomic section.
A WIZnet TOE socket does the same in C around every chip access.

### Why the atomic section is a mutex, and where the SEV comes from

The atomic section promises that nothing else touches the state it guards
until it ends. With only core 0 running MicroPython, the only thing that
can cut in is an interrupt on the same core, so disabling interrupts is
enough. With a thread on core 1 it isn't: rp2 has no GIL, and disabling
interrupts on core 0 doesn't stop core 1 entering its own atomic section
on the same state. So both cores take `atomic_mutex`, with interrupts off
as well. It's a recursive mutex because atomic sections nest; its owner
and count let a core re-enter without deadlocking itself. The switch is
correct and needed.

The SEV comes from how a pico-sdk mutex waits. A core that finds the mutex
taken sleeps in WFE, so the release must send an SEV to wake it, and it
sends one every time, whether or not anyone is waiting.

Two locks are involved:

| | the mutex | the spinlock under it |
|---|---|---|
| Held for | the whole atomic section | a few instructions, while the mutex's owner and count are updated |
| Protects | MicroPython's state | the mutex's own fields |
| Sets core 0's event flag | on release, with the SEV (all chips) | when taken, on RP2350's software spinlocks (#20063) |

`rp2-atomic-nowait` fixes the mutex: a waiter retries instead of sleeping,
so the release needs no SEV. That's the design `pendsv.c` already uses for
`pendsv_mutex`, and it's safe because atomic sections run with interrupts
off and are kept short, so a waiter only spins briefly. On RP2040 that's
the whole fix. `rp2350-e2-safe-spinlock` fixes the spinlock, moving it to
E2-safe hardware spinlock 31. That's #20063's fix, which #20064 needs only
on RP2350.

### Setup

1. **Core 0** calls `_thread.start_new_thread(busy)`. `mp_thread_create()`
   sets `core1_entry` and launches core 1 (`ports/rp2/mpthreadport.c`).
   While `core1_entry` is set, which is until the thread returns,
   `mp_thread_begin_atomic_section()` takes the recursive `atomic_mutex`
   instead of only disabling interrupts.
2. **Core 1** runs `while state["run"]: pass`. rp2 has no GIL, so it never
   yields or hands anything back. It doesn't take the atomic section. By
   the code, an idle thread (blocked on a lock) would count the same; the
   measurements were taken with core 1 busy.

### One `ipoll(5)` call on core 0

3. `ipoll(5)` enters `poll_set_poll_until_ready_or_timeout()`'s loop with
   a 5 ms deadline.
4. **The check:** `poll_set_poll_once()` calls `Atomic.ioctl`.
5. **Enter:** `disable_irq()` → `mp_thread_begin_atomic_section()`.
   `core1_entry` is set, so it calls
   `recursive_mutex_enter_blocking_and_disable_interrupts(&atomic_mutex)`:
   take the mutex's spinlock, set the owner to core 0 and the count to 1,
   release the spinlock. Interrupts stay off.
6. **Exit:** `enable_irq()` → `mp_thread_end_atomic_section()`. The mutex
   has an owner, so it calls `recursive_mutex_exit_and_restore_interrupts()`
   (`ports/rp2/mutex_extra.c`): take the spinlock, set the count to 0,
   clear the owner, then `lock_internal_spin_unlock_with_notify()`, which
   is `spin_unlock()` followed by `__sev()`.
7. **The SEV sets the event flag on both cores**, core 0 included. It's
   there to wake a core waiting in step 5's enter, which blocks with a WFE.
   Nobody is waiting, but it's sent every time.
8. `ioctl` returns 0. Nothing is ready and the deadline hasn't passed.
9. **The wait:** `mp_event_wait_ms()` → `mp_wfe_or_timeout()` sets an
   alarm and executes WFE.
10. **WFE doesn't sleep.** The flag from step 7 is set, so WFE clears it
    and returns at once.
11. Back to step 4: the same SEV, the same instant WFE, until the 5 ms are
    up. About 24,000 passes a second on RP2040 instead of about 850.
12. `ipoll` returns with nothing ready, and Python calls it again.

### Core 1

13. Each SEV sets core 1's event flag too, which does nothing because core
    1 isn't in a WFE. Its loop still runs slower while core 0 spins: 6.41 →
    7.97 s on the W5500-EVB-Pico, up to 1.6×, through the XIP flash cache
    (see "Why core 1 slows" below).

### For comparison

- **No thread on core 1:** step 5 is `save_and_disable_interrupts()` and
  step 6 is `restore_interrupts()`. No mutex, no SEV, and step 10's WFE
  sleeps until the next interrupt: about 850 passes a second.
- **With the fix (`rp2-atomic-nowait`):** step 6 releases without the SEV.
  A core that finds the mutex taken in step 5 releases the spinlock and
  retries instead of waiting in WFE, so it needs no wake-up. Atomic
  sections are short, so the retrying is too. About 814 passes a second
  on RP2040.
- **RP2350:** without the SEV, steps 5 and 6 still take a software
  spinlock, which sets the flag (#20063, step 5). It needs both fixes: the
  SEV removed alone gives about 35,700 passes a second, both about 860.

## Side by side

| | #20063 | #20064 |
|---|---|---|
| Chips | RP2350 | RP2040 and RP2350 |
| In the poll set | an lwIP socket | anything that takes the atomic section (a WIZnet TOE socket, `disable_irq()`) |
| Needs a thread on core 1 | no | yes: it turns the atomic section into a mutex |
| What sets core 0's event flag | taking a software spinlock, a side effect (steps 5 and 7) | the SEV in the mutex's release (step 7) |
| Sent by | core 0, in its own poll pass | core 0, in its own poll pass |
| Fix | MicroPython's mutexes on E2-safe hardware spinlock 31 | the atomic mutex made nowait: no SEV, waiters retry |

## Why core 1 slows: the XIP flash cache

rp2 runs the bytecode VM from flash, through one 16 KB XIP cache that both
cores share. The spinning poll path (`modselect`, `modlwip`, the mutex code,
the VM's call path for a Python pollable) is larger than the cache, so core
0 keeps missing, and core 1's own fetches from flash slow down with it.

`tests/ad-hoc/xip-cache.py` on the Pico 2 W, stock v1.29.0 (2026-12-04):
core 1 runs a fixed loop as bytecode (from flash) and as viper (native code
in RAM, no flash fetches), while core 0 sleeps in poll, runs a Python loop,
or spins. The XIP counters cover both cores.

| core 0 | poll passes/s | core 1, bytecode | core 1, viper | XIP misses/s, bytecode run | XIP misses/s, viper run |
|---|---|---|---|---|---|
| sleeps in poll | ~850 | 3.08 s | 2.99 s | ~34,000 | ~29,000 |
| a Python loop | – | 3.24 s (1.05×) | 3.00 s | ~850 | ~930 |
| spins: atomic section (#20064) | ~37,000 | 4.27 s (1.39×) | 3.00 s | ~843,000 | ~711,000 |
| spins: lwIP socket (#20063) | ~47,700 | 4.67 s (1.52×) | 3.00 s | ~1,032,000 | ~900,000 |
| spins: `ThreadSafeFlag` + socket | – | 4.18 s (1.36×) | 3.00 s | ~806,000 | ~732,000 |

- **Only core 1's flash fetches are slowed.** The viper loop takes the same
  time in every case, so it isn't RAM, bus or lock contention.
- **The spin makes core 0 miss 700,000–900,000 times a second** (the viper
  runs, where core 1 makes no XIP accesses), about 17 misses per pass in the
  socket case. With core 1 running bytecode, misses rise by another
  130,000–150,000 a second, and core 1 pays for them.
- **A busy core 0 alone costs 5%:** a tight Python loop fits in the cache.
  What hurts is the spin running a long path through different code on
  every pass.
- **Not separated:** whether core 1 misses because core 0 evicts its lines,
  or waits behind core 0's misses at the flash interface. Both are XIP; the
  counters can't tell them apart.
- **With both fixes** (`v1.29.0-mpexec.3`), poll sleeps in every case,
  core 1's bytecode loop takes 3.05–3.07 s, and misses stay at
  20,000–44,000 a second.
- **Not measured on RP2040.** Its VM runs from flash through the same kind
  of cache, so #20064's slowdown there is likely the same.

## esp32

Neither applies, by the source (not measured). Its atomic section is a
FreeRTOS critical section (`portENTER_CRITICAL`/`portEXIT_CRITICAL` in
`ports/esp32/mphalport.h`) that signals nothing on exit, and with threads
enabled its poll waits in `ulTaskNotifyTake(pdFALSE, 1)`
(`ports/esp32/mpconfigport.h`), a FreeRTOS block for up to one tick that
only a task notification ends early. Nothing like an SEV can end it.
