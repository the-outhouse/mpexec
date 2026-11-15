# A cheaper GC lock for the no-GIL esp32 firmware

**Status:** next (captured 2026-11-15)
**Area:** `firmware/esp32-p4/mpexec-parallel.patch` (`ports/esp32/mpthreadport.[ch]`)
**Relates to:** [esp32-pinned-core.md](esp32-pinned-core.md#results-on-the-olimex-esp32-p4-devkit-2026-11-15),
[../../firmware/esp32-p4/README.md](../../firmware/esp32-p4/README.md)

## The problem

With the GIL off, every heap operation in `py/gc.c` (`gc_alloc`, `gc_free`,
`gc_realloc`, collection: 13 `GC_ENTER()` sites) takes the GC lock. On a GIL
build those macros compile to nothing. The patch implements the lock as a
FreeRTOS recursive mutex (`xSemaphoreTakeRecursive` / `GiveRecursive`), and
on the Olimex P4 that is expensive:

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
   `firmware/esp32-p4/stock/ESP32_GENERIC_P4-PRE_REV3-20260824-v1.29.0.bin`
   and ran `tests/ad-hoc/parallel-check.py` three times (spread ≤ 3 ms):
   `alloc` 770 ms alone, `noalloc` 607 ms alone, both ~1.0× with two
   threads. The target for single-thread allocation is therefore ~770 ms
   (≤ ~925 ms for "within 20%"). The patched build is at 1528 ms. Without
   the GIL, the allocation-free loop is 12% faster than stock but the
   allocating one is 2× slower, so each `bytes(8)` costs about 7.6 µs more
   than on stock.
2. **Check that the lock is the whole cost.** Build a throwaway variant whose
   recursive-mutex functions do nothing (safe only single-threaded) and run
   the single-thread halves of `parallel-check.py`. If allocation then matches
   stock, the lock explains all of the 3× slowdown. If not, find what else
   the no-GIL build adds before changing the lock (e.g. `mp_thread_get_state()`
   through FreeRTOS TLS).
3. **Implement the spin lock** in the patch (replacing the
   `xSemaphoreCreateRecursiveMutexStatic` version), rebuild with
   `firmware/esp32-p4/build.sh` and flash.
4. **Re-measure:** `parallel-check.py`, `src/main.py`, `gc-stall.py`,
   `gc-tuning.py`, then `gc-soak.py` and the soft-reset loop (15 resets with a
   live allocating / qstr-interning / allocation-free worker, checking
   `ticks_ms` to rule out a silent reboot).
5. **Write up** the results in [esp32-pinned-core.md](esp32-pinned-core.md),
   then move on to the hours-long soak, which should run on the cheaper lock.

## Done when

- Single-thread allocation on the patched build is within ~20% of stock.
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
