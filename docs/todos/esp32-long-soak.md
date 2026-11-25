# Long soak of the no-GIL ESP32-P4 firmware

**Status:** DONE 2026-11-18: **go**, on the Olimex P4 (Ethernet, no C6),
recorded in [esp32-pinned-core.md](esp32-pinned-core.md#decision-2026-11-18).
This was the go/no-go for the `mpexec parallel` build.
**Board:** Olimex ESP32-P4-DevKit (pre-rev3, Ethernet, no C6), spin-GC-lock build
**Relates to:** [esp32-pinned-core.md](esp32-pinned-core.md) (step 3 of its
suggested order), [esp32-gc-lock.md](esp32-gc-lock.md),
[../../firmware/esp32/README.md](../../firmware/esp32/README.md)

In short:
- The soak found two crashes in the patched build, both fixed in
  the fork's `esp32-mpexec-parallel` branch, each with a repro:
  - [the collector scanning a running core](#the-collector-scans-a-running-core),
    fixed by cooperative stop-the-world safepoints;
  - [unlocked heap growth in `gc_alloc()`](#start-up-crash-unlocked-heap-growth),
    an upstream bug that only bites without the GIL, since fixed upstream too.
- On the fixed build, a 10 h overnight run had 1.18M jobs, 0 errors, no
  events and a flat heap, with echo at 390–401 KB/s. 20 resets under traffic
  (15 soft, 5 hard) were clean.
- Against stock under the same load, the parallel build ran 17× the jobs,
  15 % more echo and ~20× fewer late heartbeat ticks ([results](#runs)).
- Neither build meets the heartbeat criteria, which flat-out echo makes
  unreachable, so the heartbeat is judged against stock.
- A Pico 2 ran the same collector race (`gc-race.py churn`) for 12 h clean:
  132,884 worker iterations, 44.4M collections, 0 errors
  (`soak-logs/20261116-pico2-gc-race-overnight.log`).

## What the 180 s `gc-soak.py` doesn't cover

- **The real mpexec path.** `gc-soak.py` uses a bare `_thread`. Production
  jobs go through `Executor` → `ThreadBackend`: the `WorkQueue` lock, the
  done-list and the `ThreadSafeFlag` hand-off from core 0 to the loop on
  core 1.
- **Network on the loop while the worker runs.** lwIP (`tcpip` task, priority
  18) and the EMAC RX task have no core affinity in this build. They preempt
  whichever core they land on, including the worker's.
- **Long C calls in a job** (`hashlib` over a large buffer). The GC lock is
  held only around allocations, but these change how often each core needs the
  heap.
- **Time.** Rare interleavings, heap fragmentation, and the loop's own heap and
  qstr pool growing over hours.
- **Worker lifecycle.** `Executor.stop()` and a new `start()`: thread exit,
  core 0 freed, a new thread pinned again.

## Harness

There are two scripts, both in `tests/ad-hoc/`.

### `long-soak.py` (board)

An asyncio program that runs until it is stopped. It asserts
`probe().threading == "parallel"` on the patched build and runs on stock
too (as `timesliced`), as a control.

- **Jobs** through `Executor(backend="thread")`, in a fixed rotation. Each has
  a known expected result, so every job is checked:
  - `churn`: the `gc-soak.py` dict of lists, bytes and strs. It allocates a
    lot.
  - `noalloc`: an integer loop.
  - `bignum`: as in `alloc-cost.py`, checked against a precomputed value.
  - `digest`: `hashlib.sha256` over a 64 KB `bytes` built from the job's
    seed. That is one long C call.
  - `qstr`: interns fresh names (`exec` into a local dict), so it takes the
    qstr lock from core 0. It cycles through 2,000 names, so the qstr pool
    stops growing within minutes (see [what costs the loop](#what-costs-the-loop)).

  Jobs are bytes in, bytes out, and all state is passed in, as in
  `gc-soak.py`. No globals are added while the worker runs.
- **Worker restarts:** every 15 minutes, `stop()` the executor (letting queued
  jobs finish) and start a new one.
- **Loop tasks on core 1:**
  - A 5 ms heartbeat. It records worst lateness per minute, plus a count of
    ticks over 10 / 20 / 50 ms and a 1 ms lateness histogram, which the host
    merges into a p99 per hour.
  - A TCP echo server (`asyncio.start_server`, port 7007). It counts bytes and
    connections.
  - Loop-side garbage plus a ~160 KB live set that is replaced piece by piece,
    so the heap stays at gc-tuning's "heavy" size and fragments over time.
- **Report:** one `SOAK {json}` line every 60 s. It has `ticks_ms`, jobs done
  and errors per kind, the first error's details, heartbeat worst and the
  bucket counts for the minute, bytes echoed, open connections, `mem_free`,
  executor restarts, and on the patched build the stop-the-world counters
  (`esp32.gc_stop_stats()`). Every 10 minutes it runs `gc.collect()` first
  and reports `mem_free` as the heap floor, which is what to look at for
  leaks.
- `IN_FLIGHT = 2` jobs are kept outstanding.

### `long-soak-host.py` (CPython on the dev host)

```shell
python tests/ad-hoc/long-soak-host.py --hours 1 --expect timesliced --label stock
python tests/ad-hoc/long-soak-host.py --hours 8 --expect parallel --label nogil --decode
python tests/ad-hoc/long-soak-host.py --local --minutes 2   # harness self-test on CPython
```

- **Serial:** opens the board's port with pyserial (already in the venv
  through mpremote). It copies `long-soak.py` to `:long_soak.py`,
  soft-resets, interrupts `main.py` and runs `import long_soak` from the
  friendly REPL, so run `./deploy.py` first. It writes every raw line,
  timestamped, to a log. Raw lines are needed because a panic prints its
  backtrace to the console and then reboots
  (`CONFIG_ESP_SYSTEM_PANIC_PRINT_REBOOT`, no coredump). After a CRASH or
  HANG it starts the soak again, so one run can count several crashes.
- **Traffic:** 4 TCP clients to the board's echo port. Each sends payloads of
  random length (1–8 KB) carrying a sequence number and a CRC, checks every
  echo, and records round-trip time. Each client reconnects every few minutes,
  so sockets are opened and closed throughout. `--gap-ms 0` (the default)
  runs them flat out, which saturates the loop on both builds.
- **Watchdogs:**
  - no `SOAK` line for 3 minutes → **HANG**.
  - a boot banner, `Guru Meditation`, `rst:`, or `ticks_ms` going backwards →
    **CRASH**.
  - a failed echo → **NET**, except in the first 15 s after a start (ARP
    after a reboot). A NET event within 30 s of the host's USB-dock Ethernet
    (r8152) dropping off USB, read from the kernel journal, counts as
    `NET_HOST` and doesn't fail the go/no-go.

  Each event saves the surrounding log lines. `--decode` runs
  `riscv32-esp-elf-addr2line` (in the IDF container) on every code address in
  the events. Save `micropython.elf` and the fork commit's hash next to the log
  before the run, because the build directory gets overwritten. A CRASH's
  context in `events.log` is only the last 60 lines and misses the top of the
  register dump, so take MEPC/RA from `serial.log`.
- **Summary** at the end, or on Ctrl-C: duration, jobs per kind, errors,
  events, the heap-floor trend (MB/hour), heartbeat worst and p99 per hour,
  echo throughput and RTT.
- **Logs:** in `tests/ad-hoc/soak-logs/` (gitignored). The summary goes into
  the docs.

## Crashes and fixes

### The collector scans a running core

The symptom: a load access fault on the worker (core 0) in `mp_map_lookup()`
(`MTVAL 0x0000000c`, a NULL type pointer), within ~23 min of soak runtime,
on a dict local to the `churn` job. `tests/ad-hoc/gc-race.py churn`
reproduces it in about a minute: the worker runs the same checked `churn`
while the main thread allocates against a ~160 KB live set with
`gc.threshold(32 KB)`. Its dumps land in `mp_map_rehash()` →
`m_del(old_table)` → `gc_free()`, on a table a collection on core 1 had
already freed.

**Cause.** `mp_thread_gc_others()` scans the worker's whole stack region, but
while the worker keeps executing, and it never sees the worker's registers.
`mp_map_rehash()` sets `map->table = new_table` and then copies entries out
of `old_table`, which is now held only in a local. That local lives in a
callee-saved register and is on the stack only while the loop is inside
`mp_map_lookup()`. The copy loop doesn't allocate, so the GC lock doesn't
hold it back. A collection during the loop misses `old_table`, and the keys
not yet moved, whenever its scan lands between calls. Under the GIL this
can't happen: the other thread is a blocked FreeRTOS task, and the context
switch saved its registers to its stack.

The rehash is just the first window found. Any C code holding a heap pointer
in a register or a short-lived stack slot while the other core collects is
exposed, so the other core has to be stopped for the mark
(stop-the-world).

**Why not stop it from an ISR.** Parking the other core with
`esp_ipc_isr_call()` works, but both cores then have interrupts off for the
whole mark. Marking ~2 MB of small live objects takes ~240 ms, and 60,000 of
them (363 ms) hard-reset the board through the 300 ms interrupt watchdog
(`rst:0x7 HP_SYS_HP_WDT_RESET`); Ethernet, timers and the tick stop long
before that. (`esp_ipc_isr_stall_other_cpu()` alone wouldn't do either: the
RISC-V IPC handler doesn't save the `s` registers, where `old_table` sits.)

**The fix: cooperative safepoints** (in the `esp32-mpexec-parallel` branch). Every other
Python thread parks *itself* in a FreeRTOS wait, so interrupts stay on and
no watchdog is involved. Each thread is in one of three states:
- RUNNING: it may touch the heap.
- SAFE: between `MP_THREAD_GIL_EXIT()` and `MP_THREAD_GIL_ENTER()`, the 44
  places where the GIL build releases the GIL (blocking I/O, sleeps, the
  event-poll hook, lock waits). EXIT stores the caller's `s0`–`s11` (via the
  leaf `gc_helper_get_regs_and_sp()`), and ENTER waits while a collection is
  marking. Waits on any `mp_thread_mutex` are safe regions too, so a thread
  blocked on the qstr lock can't hold up a collector that owns it.
- PARKED: it saw the stop request at a safepoint and blocked on its own
  semaphore. Blocking saved all its registers onto its stack.

The safepoints are the VM's periodic check (`MP_THREAD_GC_SAFEPOINT()` in
`vm.c`, where the GIL build bounces the GIL) and the GC-lock wait. The
collector takes the GC lock, then `thread_mutex`, sets the request, and waits
until no other thread is RUNNING. It marks, then clears the request and wakes
the parked threads before the sweep and the finalisers. Thread and collector
use seq_cst store-then-load (Dekker), so at least one of them always sees the
other. The `py/` changes are `MP_THREAD_GC_SAFEPOINT()`, ports being able to
define the GIL macros without a GIL, and a `gc_stop_state` pointer in
`mp_state_thread_t`.

The cost: with no collection running, a load and a branch at each VM check.
With one, the collector waits for the longest stretch between safepoints, for
example a C call that neither allocates nor blocks (`hashlib` over 64 KB).
Native/viper code only stops when it allocates. Measured over the soaks,
safepoint waits peak at ~3 ms.

Results on the P4:
- `gc-race.py churn`: 6 × 120 s clean (~860–905 iterations a run). Before
  the fix it crashed in 2 of 3 runs.
- 60,000-object heap with the worker running: a 362 ms collection, no reset.
- Light-heap `gc.collect()`: 63 → 109 µs median with a worker running.
- Main thread holding fresh objects across `time.sleep_ms(1)` and lock
  calls while the worker churns: 6 × 30 s clean.

rp2's `gc_collect()` has the same shape: it marks core 1's stack block while
core 1 runs, and nothing pauses core 1. But a Pico 2 ran `gc-race.py churn`
for 12 h with 0 errors, where the P4 crashed within ~1,200 iterations, so
rp2 isn't shown to be affected. Possible reasons, untested: the Cortex-M33
spends less time in the window, the P4's PSRAM heap sits behind per-core
caches, or rp2's 456 KB heap collects on a different rhythm. The rp2
analogue of a stop-the-world is `multicore_lockout_start_blocking()`, which
`rp2_flash.c` already uses.

### Start-up crash: unlocked heap growth

The symptom: 2 of 7 soak starts panicked within ~200 ms of `SOAK-START`,
in each case with two live allocations overlapping (for
example `str_modulo_format` → `arg_as_int` reading a NULL argument out of a
tuple just built).

**Cause:** upstream `gc_alloc()` with `MICROPY_GC_SPLIT_HEAP_AUTO`. The
esp32 heap starts at ~64 KB and grows on demand. When a search fails after a
collection, `gc_alloc()` does `GC_EXIT()`, calls `gc_try_add_heap()` (which
walks and extends the area list without the lock), then `continue`s. That
searches and *marks* the allocation table without the lock, and finally
`GC_EXIT()`s a lock it doesn't hold. If the other thread holds it at that
moment, the stray unlock releases it under that thread, and both threads can
take the same block. With the GIL the GC lock macros are no-ops, and rp2
doesn't use split-heap-auto, so nobody hit it before. The heap grows in a
session's first moments, which is why only starts crashed.
`gc.mem_free()` includes the room the heap can still grow into, so it
doesn't show the growth.

**The fix** (in the fork's `esp32-mpexec-parallel` branch): call `gc_try_add_heap()` with the GC lock still
held, and keep holding it through the `continue`. It is released only on the
two paths that leave the loop. Upstream fixed it the same way, independently,
in micropython#19918 (merged 2026-11-18, `578d35d4`): see
[../issues/gc-split-heap-auto-lock.md](../issues/gc-split-heap-auto-lock.md).

**Repro:** `tests/ad-hoc/grow-race.py` (run after a soft reset). Two threads
each build a ~6 MB live set of distinct objects, forcing ~10 heap growths
while both allocate, then check every object. Without the fix 3 of 6 runs
failed (one panic, two corrupted objects); with it, 8 of 8 ran clean. The
crash depends on timing, so counting soak starts can't tell builds apart; the
repro can.

## Runs

All on the fixed build (safepoints plus the `gc_alloc` fix) unless marked
stock, with 4 echo clients flat out.

0. **Ethernet.** An IP101 PHY on MDC 31 / MDIO 52 / reset 51, address 1, with
   the 50 MHz clock coming from the PHY into GPIO50. See
   [hardware-verification.md](hardware-verification.md#ethernet-on-the-p4-2026-11-16).
1. **Control: stock firmware, 1 h** (`20261116-175146-stock`). 0 errors, no
   events, 6,716 jobs, 3 worker restarts. Echo 352 KB/s, RTT p50/p99
   52/160 ms. Heartbeat worst 234 ms, p99 50 ms, 2,058 ticks over 50 ms.
   Heap floor −1.9 %/h.
2. **Patched, 1 h** (`20261117-170349-p4-fullmix-qstr2000-1h`, the host on
   the laptop's own Ethernet port):

   | | stock | parallel |
   |---|---|---|
   | jobs | 6,716 | 117,122 (6.6/s per kind) |
   | echo KB/s | 352 | **404** |
   | RTT p50/p99/max ms | 52/160/– | 50/100/259 |
   | heartbeat worst / p99 ms | 234 / 50 | 104 / 37 |
   | ticks > 50 ms | 2,058 | 95 |

   0 errors, no events, 3 worker restarts, heap floor flat (−0.08 %/h). There
   were 15,826 collections (5,769 started by the worker, 10,057 by the
   loop). The worker's stopped the loop 2.4 % of the time and the loop's own
   4.6 %. Safepoint waits peaked at 2.6 ms, and stops at 26 ms.
3. **Resets under traffic** (2026-11-17). Each cycle started `long_soak` (all
   five job kinds), ran 4 echo clients flat out for a random 20–60 s, then
   reset with the traffic still flowing:
   - 15 soft resets (Ctrl-C, then Ctrl-D within 0–0.3 s): all came back
     without a reboot, `ticks_ms` rising across starts, no panic, abort or
     backtrace;
   - 5 hard resets (`esptool chip-id`): each booted and started the soak
     again.

   This covers the soft-reset path in `mp_thread_deinit()` while jobs and
   sockets are busy.
4. **Overnight, 10 h** (`20261117-185142-run4-overnight-qstr2000`, to
   2026-11-18 04:51):
   - 1,183,014 jobs (6.5–6.6/s per kind, steady every hour);
   - 0 errors, no events of any kind, 1 start, 39 worker restarts;
   - heap floor flat (+1,110 B/h, 0.003 %/h);
   - echo 390–401 KB/s each hour, RTT p50/p99 51/100 ms;
   - heartbeat worst per hour 110–126 ms, p99 37 ms, about 100 ticks over
     50 ms per hour (stock's 1 h: 2,058);
   - collections stopped the loop about 7 % of the time; safepoint waits
     peaked at 3.1 ms and stops at 27 ms, with no drift over the 10 h.

   Six of the hours had one echo round trip of 1.1–1.5 s while the heartbeat
   stayed under 126 ms, so the loop wasn't blocked: probably a TCP retransmit
   on the link.

### What costs the loop

Job kinds one at a time, 15 min each (`kinds-*` logs, chosen with
`--board-opts '{"kinds": [...]}'`):

| jobs | build | jobs/s | echo KB/s | RTT p50/p99 ms | hb p99 ms | ticks >20 ms |
|---|---|---|---|---|---|---|
| none | parallel | – | 519 | 40/77 | 22 | 1,198 |
| none | stock | – | 485 | 49/82 | 23 | 1,596 |
| noalloc | parallel | 22.0 | 509 | 40/82 | 25 | 2,086 |
| noalloc | stock | 1.2 | 484 | 49/82 | 23 | 1,438 |
| churn | parallel | 43.4 | 426 | 50/95 | 31 | 4,144 |
| churn | stock | 24.9 | 326 | 60/119 | 42 | 9,129 |

| jobs (parallel) | jobs/s | echo KB/s | RTT p50/p99 ms | ticks >50 ms |
|---|---|---|---|---|
| digest | 109.2 | 430 | 51/94 | 13 |
| bignum | 21.9 | 380 | 54/102 | 25 |
| qstr, 40,000-name pool | 18.7 | 179 | 106/210 | 4,983 |
| qstr, 2,000-name pool | 74.3 | 418 | 49/90 | 10 |

- **Pure compute on the worker costs the loop nothing.** Heap churn costs
  some echo on both builds, less on parallel.
- **A large qstr pool slows every new string on both cores.** Pools added at
  run time aren't sorted, so `qstr_find_strn()` (`py/qstr.c`) scans every
  entry, and `mp_obj_new_str()` calls it for every new string, to reuse an
  existing qstr. With 40,000 names interned, every string either core makes
  pays for a 40,000-entry scan. With 2,000, both cores interning flat out
  leave echo at 418 KB/s, so the qstr lock itself isn't a bottleneck. For
  mpexec users: a job that interns an unbounded set of names (`getattr` with
  generated names, keys built at run time) slows every string on both cores,
  and the names are never freed.
- **The loop's own collections:** with no jobs, its mark phases take 3.9 % of
  the time (3,579 collections in 15 min, about 9 ms each), from the echo and
  loop churn alone. Across the 1 h runs, the stop-the-world counter shows
  collections stopping the loop under 1–7 % of the time, and the collector
  never waiting more than ~3 ms for a safepoint.

## Go when

- 0 job check errors and 0 exceptions, on both the job side and the loop side.
- 0 HANG, CRASH or NET events.
- Heap floor flat: drift under ~1% per hour after the first hour (fragmentation
  settling).
- Job throughput per kind and echo throughput steady from the first hour to
  the last, with echo throughput no worse than stock's.
- Heartbeat worst per hour ≤ ~25 ms. That is the heavy-heap `gc-tuning.py`
  worst (18 ms) plus margin for network bursts. No tick over 50 ms.

The overnight run passes all of these except the two heartbeat limits, which
stock fails by more under the same flat-out echo.

On a failure: keep the log and the elf, decode the backtrace, rerun with the
failing job kind alone to narrow it down, then shorten the run until it
reproduces in minutes.

## Not in scope

- WiFi through a C6. This board has none, and a P4 + C6 run isn't planned.
- Sockets or hardware from a job. Jobs keep the bytes-in, bytes-out rule
  (`docs/todos/rp2-core1-hazards.md`). A negative test of what goes wrong if
  a job breaks that rule is a separate idea.
- The `caps.py` marker (DONE 2026-11-18, [esp32-pinned-core.md](esp32-pinned-core.md#mpexec-side)).
