# A cheaper GC lock for the no-GIL esp32 firmware

**Status:** DONE 2026-11-15 (captured 2026-11-15). The spin lock is in
the fork's `esp32-mpexec-parallel` branch, and every "done when" item is met. The hours-long soak
continues in [esp32-pinned-core.md](esp32-pinned-core.md).
**Area:** the fork's `esp32-mpexec-parallel` branch (`ports/esp32/mpthreadport.[ch]`)
**Relates to:** [esp32-pinned-core.md](esp32-pinned-core.md#results-on-the-olimex-esp32-p4-devkit-2026-11-15),
[../../firmware/esp32/README.md](../../firmware/esp32/README.md)

## The problem

With the GIL off, every heap operation in `py/gc.c` (`gc_alloc`, `gc_free`,
`gc_realloc`, collection: 13 `GC_ENTER()` sites) takes the GC lock. On a GIL
build those macros compile to nothing. The first build implemented the lock as a
FreeRTOS recursive mutex (`xSemaphoreTakeRecursive` / `GiveRecursive`), and
on the Olimex P4 that was expensive:

| measurement | stock (GIL) | patched |
|---|---|---|
| bignum-accumulating loop, one thread | 1091 ms | 3147 ms (~3× slower) |
| `bytes(8)` loop ×100k, one thread | 770 ms | 1528 ms (~2× slower) |
| same, two threads at once | 0.99× | 1.06× speed-up |
| allocation-free loop ×300k, one thread | 607 ms | 535 ms |
| same, two threads at once | 1.00× | 1.99× |

Allocation-free jobs scale perfectly. Allocating ones gain nothing, and even
single-threaded code that allocates is much slower than on stock firmware.
That makes the no-GIL build a regression for ordinary code, not only for jobs.

Why FreeRTOS's mutex is heavy here: each take and give goes through the
queue machinery inside a critical section (on SMP IDF that is a cross-core
spinlock with interrupts off), does priority-inheritance bookkeeping, and
manages a waiter list. We need none of that. All MicroPython threads run at
the same priority (`ESP_TASK_PRIO_MIN + 1`), the lock is never taken from an
ISR (esp32 pin IRQs are soft, i.e. scheduled), and almost every hold is a
short allocation.

## The plan: a spinning recursive lock, as on rp2

rp2 doesn't use a sleeping mutex for the GC either. Its
`mp_thread_recursive_mutex_t` is `recursive_mutex_nowait_t`
(`ports/rp2/mutex_extra.[ch]`), which busy-waits in
`recursive_mutex_nowait_enter_blocking()` until `try_enter` succeeds. Do the
same on esp32 with an owner word and a count, using ESP-IDF's
`esp_cpu_compare_and_set()` (native CAS on Xtensa and RISC-V):

```c
typedef struct _mp_thread_recursive_mutex_t {
    volatile uint32_t owner;    // TaskHandle_t of the holder, 0 = free
    uint32_t count;             // only touched by the owner
} mp_thread_recursive_mutex_t;

void mp_thread_recursive_mutex_init(mp_thread_recursive_mutex_t *m) {
    m->count = 0;
    __atomic_store_n(&m->owner, 0, __ATOMIC_RELEASE);
}

int mp_thread_recursive_mutex_lock(mp_thread_recursive_mutex_t *m, int wait) {
    uint32_t self = (uint32_t)xTaskGetCurrentTaskHandle();
    if (m->owner == self) {             // only we ever write our own handle
        ++m->count;
        return 1;
    }
    while (!esp_cpu_compare_and_set(&m->owner, 0, self)) {
        if (!wait) {
            return 0;
        }
        taskYIELD();                    // let an equal-priority task on this core run
    }
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    m->count = 1;
    return 1;
}

void mp_thread_recursive_mutex_unlock(mp_thread_recursive_mutex_t *m) {
    if (--m->count == 0) {
        __atomic_store_n(&m->owner, 0, __ATOMIC_RELEASE);
    }
}
```

Why it should be safe and cheap:

- **Uncontended, it is one CAS on take and one store on release.** No critical
  section, no interrupts disabled, no scheduler call.
- **Contended, the waiter spins.** The holder is either allocating (µs) or
  collecting (≤ ~7 ms on the P4 with ~160 KB live). Either way the waiting core
  can't make Python progress without the lock, so spinning wastes only power.
  `taskYIELD()` lets equal-priority tasks on that core run. Higher-priority
  ones (lwIP, esp_hosted, drivers) preempt it anyway. The IDLE watchdog check
  is already off in `sdkconfig.base`.
- **No priority inversion.** Every MicroPython thread has the same priority,
  and on this build they are on different cores.
- **Soft reset gets simpler.** There's no waiter list, so the "give wakes a
  deleted task" panic can't happen. `mp_thread_deinit()` still re-initialises
  the lock, in case a deleted task held it.
- **Don't use `portENTER_CRITICAL` / `portMUX`.** They disable interrupts on
  the holding core, and a collection can hold the lock for milliseconds.

The qstr and thread-list locks stay FreeRTOS binary semaphores. They are
taken rarely (interning a new string, starting or ending a thread), so they
don't matter for speed.

## Steps

1. **Baseline on stock.** DONE 2026-11-15. Flashed stock
   `firmware/esp32/stock/ESP32_GENERIC_P4-PRE_REV3-20260824-v1.29.0.bin`
   and ran `tests/ad-hoc/parallel-check.py` three times (spread ≤ 3 ms):
   `alloc` 770 ms alone, `noalloc` 607 ms alone, both ~1.0× with two
   threads. The target for single-thread allocation is therefore ~770 ms
   (≤ ~925 ms for "within 20%"). The patched build is at 1528 ms. Without
   the GIL, the allocation-free loop is 12% faster than stock but the
   allocating one is 2× slower, so each `bytes(8)` costs about 7.6 µs more
   than on stock.
2. **Check that the lock is the whole cost.** DONE 2026-11-15: it is.
   A throwaway `PRE_REV3_MPEXEC_NOLOCK` variant (made in the build
   checkout only, not on the branch) compiled the three recursive-mutex
   functions to no-ops. `tests/ad-hoc/alloc-cost.py`, single-threaded,
   median of 3 runs (spread ≤ 3 ms):

   | loop | stock (GIL) | no GIL, no-op lock | no GIL, FreeRTOS lock |
   |---|---|---|---|
   | `noalloc` ×300k | 608 ms | 532 ms | 534 ms |
   | `alloc` (`bytes(8)`) ×100k | 701 ms | 681 ms | 1505 ms |
   | `bignum` ×100k | 868 ms | 841 ms | 2497 ms |
   | `lists` ×100k | 436 ms | 422 ms | 1264 ms |

   With the lock as a no-op, the no-GIL build is 2–4% faster than stock on
   allocating loops and 12% faster on allocation-free ones, so nothing else
   in it adds cost. The FreeRTOS mutex adds ~8.3 µs per iteration to both
   `alloc` and `lists`, and ~16.6 µs to `bignum`. That is about 2.1–2.9×
   stock. Target for step 4: close to the no-op column.

   `alloc-cost.py` runs a `gc.collect()` before each loop, so its stock
   `alloc` (701 ms) is lower than `parallel-check.py`'s (770 ms). Compare
   builds with the same script.

3. **Implement the spin lock** in the fork's `esp32-mpexec-parallel` branch (replacing the
   `xSemaphoreCreateRecursiveMutexStatic` version), rebuild with
   `firmware/esp32/build.sh` and flash. DONE 2026-11-15. It is the code above, using `esp_cpu_compare_and_set()`. Checked in the
   IDF v5.5.2 source: on RISC-V that is a bare `lr.w`/`sc.w` loop with no
   `.aq`/`.rl` and no `"memory"` clobber. The acquire fence after taking the
   lock and the release store on unlock are therefore both required, as
   hardware fences and as compiler barriers. `mp_state_ctx` (and so the
   lock) is at `0x4ff1cda8`, in internal L2MEM, and
   `CONFIG_SPIRAM_ALLOW_BSS_SEG_EXTERNAL_MEMORY` is off. The P4 builds with
   `rv32imafc`, so it has the atomic extension.
   `xTaskGetCurrentTaskHandle()` masks interrupts for two instructions on SMP,
   which is cheap. First numbers (step 4 does the full set): `alloc-cost.py`
   `noalloc` 534, `alloc` 762, `bignum` 1001, `lists` 502 ms.
   `parallel-check.py` `alloc` is 774 ms alone, and two at once is **1.91×**
   (was 1.06×). One `gc-soak.py` pass (180 s): 0 errors, no crash, heap
   stable, 7,998 + 8,036 rounds.
4. **Re-measure:** `parallel-check.py`, `src/main.py`, `gc-stall.py`,
   `gc-tuning.py`, then `gc-soak.py` and the soft-reset loop (15 resets with a
   live allocating / qstr-interning / allocation-free worker, checking
   `ticks_ms` to rule out a silent reboot). DONE 2026-11-15, on the
   spin-lock build with the current `/lib/mpexec` deployed. Every "done
   when" item is met.

   - `src/main.py` (worst loop lag / job time, 2 runs): inline generator
     8–10 ms / 807 ms, thread **2 ms** / 803 ms, inline blocking 776 ms /
     796 ms. Thread lag was 10 ms on the FreeRTOS-lock build. Job times
     hardly move, because `count_primes` allocates little.
   - `gc-stall.py`:

     | scenario | light heap (16 KB live) | heavy heap (160 KB live) |
     |---|---|---|
     | baseline, one core alone (core0 / core1) | 12 / 48 µs | 24 / 67 µs |
     | both no-alloc, iterations each (vs alone) | 128.5k (131.9k) | 129.2k (131.7k) |
     | one core allocates: its worst / other core's worst | 689 / 14 µs | 7010 / 55 µs |
     | both allocate, iterations each (vs one alone) | 12.1k (20.1k) | 9.9k (26.7k) |
     | core0 `gc.collect()` loop: other core's worst | 49 µs | 84 µs |
     | heartbeat lateness, core1 idle / no-alloc / allocates | 8.7 / 5.0 / **5.5 ms** | 6.4 / 5.1 / **11.0 ms** |

     The allocating-worker heartbeat is 5.5 / 11.0 ms (was 5.6 / 12.6). With
     two allocating loops the shared heap and lock show: on the light heap
     two loops do 24k iterations together against 20k for one. That is
     collections, not lock overhead, since `parallel-check.py`'s less
     garbage-heavy `alloc` gets 1.91×. The idle 8.7 ms is one late tick out
     of 100 (asyncio's 10 ms tick rounding). The floor is ~5 ms.
   - `gc-tuning.py` (2 runs; first time on a no-GIL build). The ">2 ms
     stalls" column is meaningless on esp32, because of the asyncio floor.

     | case | light: worst / work | heavy: worst / work |
     |---|---|---|
     | long, default threshold | 7.7 ms / 22.5k allocs | 11.3–18.1 ms / 27.8–29.2k |
     | long, `threshold(65536)` | 5.6 ms / 24.0k | 17.2–18.0 ms / 20.8–21.7k |
     | long, `threshold(16384)` | 5.5 ms / 26.7k | 17.4–17.5 ms / 7.9k |
     | long, `threshold(4096)` | 5.2 ms / 21.2k | 16.4–17.6 ms / 1.9–2.1k |
     | short, default | 7.4 ms / 1800 ms | 16.9–17.8 ms / 1.8 s |
     | short, default + pre | 7.2 ms / 1800 ms | 14.3–14.7 ms / 2.0 s |
     | short, `threshold(4096)` | 6.9 ms / 1800 ms | 37.2 ms / 5.9 s |

     Compared with stock (`hardware-verification.md`), the light heap is
     better everywhere (stock 9.5–284 ms). On the heavy heap the worst case
     is 11–18 ms against stock's 9.5–10 ms for `long`. A heartbeat that
     allocates while the worker collects (~6–7 ms at 160 KB live) waits for
     the whole collection, and two can stack on top of the 5 ms floor. On
     stock the GIL interleaves them instead. That comes from sharing one heap
     across cores, not from the lock type. As on stock, `gc.threshold()`
     doesn't help. A pre-handoff collect trims ~3 ms off the heavy `short`
     case.
   - `gc-soak.py` (180 s, one run in step 3 on this build): 0 errors, no
     crash, heap stable, 7,998 + 8,036 checked rounds.
   - Soft resets: 15 in a row, each with a live core-0 worker, cycling
     allocating (`bytes(64)` + list), qstr-interning (`exec` of new names,
     ~3.7k iterations/s) and allocation-free. All came back, and `ticks_ms`
     kept rising (831588 → 838297), so there was no silent reboot. Heap
     afterwards: 33.09 MB free.

5. **Write up** the results in [esp32-pinned-core.md](esp32-pinned-core.md),
   then move on to the hours-long soak, which should run on the cheaper lock. DONE 2026-11-15.

## Done when

- Single-thread allocation on the patched build is within ~20% of stock
  (`alloc-cost.py`: `alloc` ≤ ~840 ms, `bignum` ≤ ~1040 ms).
- Two allocating threads beat 1.06×. They still share one lock, so expect
  well under 2×. The gain is the non-allocating part of each job.
- Soak and soft-reset results are unchanged (0 errors, no panics).
- The loop's worst heartbeat lateness with an allocating worker is no worse
  than the current 5.6 ms (light heap) / 12.6 ms (heavy heap).

## Things to check while doing it

- **Where the lock lives.** `esp_cpu_compare_and_set()` on Xtensa falls back to
  an interrupts-off path for PSRAM addresses. The lock is in `mp_state_ctx`
  (internal `.bss`), but confirm it isn't moved to external RAM
  (`EXT_RAM_BSS_ATTR`, `CONFIG_SPIRAM_ALLOW_BSS_SEG_EXTERNAL_MEMORY`).
- **Memory ordering on the P4's RISC-V.** Check that `esp_cpu_compare_and_set()`
  gives acquire semantics, or keep the explicit fence above.
- **Same-core use.** With stock pinning and no GIL (not our variant), both
  threads would share a core. `taskYIELD()` must then actually hand over to
  the holder, which works because the threads have equal priority.
- **Beyond the lock.** If allocating jobs are still slow, the next lever is
  fewer `GC_ENTER()`s per allocation, e.g. per-thread allocation caches. That
  is a change to `py/gc.c`, so it's upstream territory, not a port patch.
