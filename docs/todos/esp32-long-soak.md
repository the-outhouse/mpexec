# Long soak of the no-GIL ESP32-P4 firmware

**Status:** DONE 2026-11-18: go, on the Olimex P4 (Ethernet, no C6). Planned
2026-11-15. This is the go/no-go for the `mpexec parallel` build. Run 0 (Ethernet), the harness and run 1 (stock control, 1 h, clean) done
2026-11-16. The shakedown found two separate crashes in the patched build. Both
now have repros and fixes in `mpexec-parallel.patch`:
- [the collector scanning a running core](#first-crash-2026-11-16), fixed by
  cooperative stop-the-world safepoints ([fix 2](#fix-2-cooperative-safepoints-2026-11-16));
- [unlocked heap growth in `gc_alloc()`](#start-up-crash-unlocked-heap-growth-2026-11-16),
  an upstream bug that only bites without the GIL.

Run 2 (fixed build, 10 min smoke then 1 h) was clean on 2026-11-16, with 4.9× stock's
job rate but 41% less echo throughput. Run 3 (10 h overnight) was clean on the
board side: 0 errors, no crash or hang, heap flat. Its only events were host
USB-dock drops. The echo gap turned out to be the test's own qstr job (a
40,000-name pool makes every new string slow on both cores). With a
2,000-name pool, the full mix beat stock on every number on 2026-11-17: 17× the
jobs, 404 vs 352 KB/s echo, and 95 vs 2,058 heartbeat ticks over 50 ms
([results](#runs)). On 2026-11-17/18, 20 resets under traffic (15 soft, 5
hard) and a 10 h overnight run with the fixed pool were clean: 1.18M jobs,
0 errors, no events, heap flat, echo 390–401 KB/s. Both builds fail the
heartbeat criteria, which flat-out echo makes unreachable, so judge the
heartbeat against stock under the same load (95–112 vs 2,058 ticks over 50 ms
per hour). **Verdict: go**, recorded in
[esp32-pinned-core.md](esp32-pinned-core.md#decision-2026-11-18). A Pico 2 ran `gc-race.py churn` for 12 h overnight, finishing
2026-11-17 02:12: clean, with 132,884 worker iterations, 44.4M collections and
0 errors (`soak-logs/20261116-pico2-gc-race-overnight.log`).
**Board:** Olimex ESP32-P4-DevKit (pre-rev3, Ethernet, no C6), spin-GC-lock build
**Relates to:** [esp32-pinned-core.md](esp32-pinned-core.md) (step 3 of its
suggested order), [esp32-gc-lock.md](esp32-gc-lock.md),
[../../firmware/esp32/README.md](../../firmware/esp32/README.md)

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
    qstr lock from core 0.

  Jobs are bytes in, bytes out, and all state is passed in, as in
  `gc-soak.py`. No globals are added while the worker runs.
- **Worker restarts:** every 15 minutes, `stop()` the executor (letting queued
  jobs finish) and start a new one.
- **Loop tasks on core 1:**
  - A 5 ms heartbeat. It records worst lateness per minute, plus a count of
    ticks over 10 / 20 / 50 ms.
  - A TCP echo server (`asyncio.start_server`, port 7007). It counts bytes and
    connections.
  - Loop-side garbage plus a ~160 KB live set that is replaced piece by piece,
    so the heap stays at gc-tuning's "heavy" size and fragments over time.
- **Report:** one `SOAK {json}` line every 60 s. It has `ticks_ms`, jobs done
  and errors per kind, the first error's details, heartbeat worst and the
  bucket counts for the minute, bytes echoed, open connections, `mem_free`,
  and executor restarts. Every 10 minutes it runs `gc.collect()` first and
  reports `mem_free` as the heap floor, which is what to look at for leaks.

### `long-soak-host.py` (CPython on the dev host)

- **Serial:** opens `/dev/ttyACM0` with pyserial (already in the venv through
  mpremote) and starts `long_soak` from the friendly REPL. It writes every raw
  line, timestamped, to a log. Raw lines are needed because a panic prints its
  backtrace to the console and then reboots
  (`CONFIG_ESP_SYSTEM_PANIC_PRINT_REBOOT`, no coredump).
- **Traffic:** 4 TCP clients to the board's echo port. Each sends payloads of
  random length (1–8 KB) carrying a sequence number and a CRC, checks every
  echo, and records round-trip time. Each client reconnects every few minutes,
  so sockets are opened and closed throughout.
- **Watchdogs:**
  - no `SOAK` line for 3 minutes → **HANG**.
  - a boot banner, `Guru Meditation`, `rst:`, or `ticks_ms` going backwards →
    **CRASH**.
  - a failed echo → **NET**.

  Each event saves the surrounding log lines. A CRASH backtrace is decoded
  with `riscv32-esp-elf-addr2line` in the IDF container. Before the run, save
  `micropython.elf` and the patch's git hash next to the log, because the
  build directory gets overwritten.
- **Summary** at the end, or on Ctrl-C: duration, jobs per kind, errors,
  events, the heap-floor trend (MB/hour), heartbeat worst and p99 per hour,
  echo throughput and RTT.
- **Logs:** in `tests/ad-hoc/soak-logs/` (add it to `.gitignore`). The
  summary goes into the docs.

### As built (2026-11-16)

```shell
python tests/ad-hoc/long-soak-host.py --hours 1 --expect timesliced --label stock
python tests/ad-hoc/long-soak-host.py --hours 8 --expect parallel --label nogil --decode
python tests/ad-hoc/long-soak-host.py --local --minutes 2   # harness self-test on CPython
```

- The board script `import`s mpexec from `/lib`, so run `./deploy.py` first.
  The host copies `long-soak.py` to `:long_soak.py`, soft-resets, interrupts
  `main.py` and runs `import long_soak`. After a CRASH or HANG it does the same
  again, so one run can count several crashes. Echo failures in the first 15 s
  after a start (ARP after a reboot) are not NET events.
- `IN_FLIGHT = 2` jobs are kept outstanding. The heartbeat reports a 1 ms
  lateness histogram each minute, and the host merges it into a p99 per hour.
  The `qstr` job cycles through 2,000 names, so the qstr pool stops growing
  within minutes. (It was 40,000 until 2026-11-17, which slowed every new
  string on both cores; see the job-kind A/B under run 2.)
- `--gap-ms 0` (the default) runs the echo clients flat out. Flat-out echo
  saturates the loop: in a 20 min run on the patched build, heartbeat p99 was
  50 ms (worst 803 ms) at 242 KB/s, and only ~12 jobs/s got submitted. Run 1
  shows whether stock does the same. If it does, the heartbeat go criteria
  need either a `--gap-ms` that leaves the loop some headroom or new limits.
- A CRASH's context in `events.log` is only the last 60 lines and misses the
  top of the register dump. Take MEPC/RA from `serial.log`. `--decode` runs
  addr2line on every code address in the events.

### First crash (2026-11-16)

In a 3.5 min shakedown on the patched build, the soak panicked 5 s after its
first start:

```
Guru Meditation Error: Core 0 panic'ed (Load access fault)   MTVAL 0x0000000c
mp_obj_equal_not_equal  py/obj.c:268
mp_map_lookup           py/map.c:278
mp_obj_dict_store / dict_subscr  py/objdict.c:664 / 237
mp_execute_bytecode ... fun_bc_call ... thread_entry  py/modthread.c:183
```

The worker (core 0) was in `churn`'s `d["k..."] = [...]`, on a dict local to
the job. The fault read offset 12 of a NULL type pointer, meaning a dict key
whose memory had already been freed and re-zeroed. The relaunched soak ran
3 min, then a separate 20 min run ran clean (13 800 jobs, one worker restart),
so it is rare: one crash in ~23 min of patched runtime.

**Reproduced in about a minute** with `tests/ad-hoc/gc-race.py` in `churn` mode. The
worker runs this same `churn`, checked, and the main thread allocates against
a ~160 KB live set with `gc.threshold(32 KB)`. Three 120 s runs crashed at
~15 s and ~45 s, and one ran clean. The second dump is more specific:

```
mp_map_lookup  py/map.c:315 (table full: rehash)
  → mp_map_rehash → m_del(old_table) → gc_free  py/gc.c:1081   MTVAL 0x10
```

The worker faulted while freeing the old table of a dict it was resizing. The
table had already been freed, by a collection on core 1. The first crash fits
the same story: keys that only the old table still referenced were freed and
their blocks reused as zeroed `bytes`/`bytearray`.

**Cause: the collector scans a core that is still running.**
`mp_thread_gc_others()` scans the worker's whole stack region, but it does so
while the worker keeps executing, and it never sees the worker's registers.
`mp_map_rehash()` sets `map->table = new_table` and then copies entries out of
`old_table`, which is now held only in a local. That local lives in a
callee-saved register and is on the stack only while the loop is inside
`mp_map_lookup()`. The copy loop doesn't allocate, so the GC lock doesn't hold
it back. A collection that runs during the loop misses `old_table` (and the
keys not yet moved) whenever its scan of the worker's stack lands between
calls. Under the GIL this can't happen, because the other thread is a blocked
FreeRTOS task and the context switch saves its registers to its stack.

The rehash is just the first window the soak found. Any C code holding a heap
pointer in a register or a short-lived stack slot while the other core
collects is exposed. So spilling registers in the GC-lock wait path is not
enough, and the other core has to be stopped for the collection
(stop-the-world).

### Fix 1: park the other core in an IPC ISR (2026-11-16)

This is in `mpexec-parallel.patch` now. Two new hooks in `py/gc.c` are empty
by default: `MICROPY_GC_HOOK_COLLECT_START()` runs right after the GC lock is
taken, before any root is marked, and `MICROPY_GC_HOOK_MARK_DONE()` runs after
marking, before finalisers and the sweep. If another Python thread is running,
the esp32 port uses them to:

1. take `thread_mutex` (GC lock first, then `thread_mutex`, the order
   `mp_thread_deinit()` already uses),
2. mask this core's interrupts,
3. `esp_ipc_isr_call()` a park routine onto the other core. It stores
   `s0`–`s11` where `mp_thread_gc_others()` scans them, then spins until it
   is released.

`esp_ipc_isr_stall_other_cpu()` alone would not have been enough. The RISC-V
IPC handler pushes only `a0`–`a7`, `t0`–`t6` and `ra` onto the interrupted
stack, and the rehash's `old_table` sits in a callee-saved `s` register. The
collector keeps its own interrupts masked because the IPC ISR (level 4/5)
preempts critical sections, so the parked core may hold the kernel spinlock.
IDF's stall uses the same rule.

Results on the P4:
- `gc-race.py churn` ran 3 × 120 s clean: 2,528 checked iterations. The old
  build crashed in 2 of 3 runs, so a clean result like this had a ~1.5%
  chance under the old behaviour. Throughput is unchanged (~843 iterations a
  run, against 834).
- The park adds ~40 µs to a light-heap `gc.collect()` (62 → 100 µs median).

**But it doesn't scale to the P4's heap.** Marking ~2 MB of small live objects
(`[[i, str(i), bytes(8)] for i in range(40000)]`) takes 238 ms. With 60 000
of them it takes 363 ms, and with the worker running, that **hard-reset the
board** (`rst:0x7 HP_SYS_HP_WDT_RESET`). For the whole mark both cores have
interrupts off, and the interrupt watchdog is 300 ms
(`CONFIG_ESP_INT_WDT_TIMEOUT_MS`, checking both CPUs). Long before the
watchdog fires, Ethernet, timers and the tick stop for the length of the mark.
So fix 1 is safe only while marking stays well under 300 ms, which on this
33 MB heap means about 2 MB of live objects.

### Fix 2: cooperative safepoints (2026-11-16)

Fix 2 replaces fix 1 in `mpexec-parallel.patch`. To stop the world without
an ISR, every other Python thread parks *itself* in a FreeRTOS wait, so
interrupts stay on and no watchdog is involved. Each thread is in one of three
states:
- RUNNING: it may touch the heap.
- SAFE: between `MP_THREAD_GIL_EXIT()` and `MP_THREAD_GIL_ENTER()`, the 44
  places where the GIL build releases the GIL (blocking I/O, sleeps, the
  event-poll hook, lock waits). They are no-ops without the GIL today; now
  EXIT stores the caller's `s0`–`s11` (via the leaf
  `gc_helper_get_regs_and_sp()`), and ENTER waits while a collection is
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
Native/viper code only stops when it allocates.

Results on the P4:
- `gc-race.py churn`: 3 × 120 s clean, and again 3 × 120 s with the heap fix
  below. ~860–905 iterations a run, against 843 with fix 1.
- 60 000-object heap with the worker running: 362 ms collection with no
  reset. Fix 1 reset the board here.
- Light-heap `gc.collect()`: 63 → 109 µs median with a worker running.
- Main thread holding fresh objects across `time.sleep_ms(1)` and lock
  calls while the worker churns: 6 × 30 s clean.

rp2's `gc_collect()` has the same shape: it marks core 1's stack block while
core 1 runs, and nothing pauses core 1. **But the repro didn't crash a Pico 2
in 10 min** (W6100-EVB-Pico2, WIZnet's MicroPython 1.27.0 build, 2026-11-16).
It made 1,829 checked `churn` iterations with zero errors. At the P4's rate (two
crashes in ~1,200 iterations), a clean run that long has a ~5% chance, so rp2
is much less exposed, though not shown to be safe. Possible reasons, untested:
- the Cortex-M33 code spends less time in the window;
- the P4's heap is in PSRAM behind per-core caches, and their coherence
  between cores hasn't been checked;
- rp2's 456 KB heap gives a different collection rhythm.
An overnight `gc-race.py churn` on the Pico 2 would settle whether rp2 is
affected at all. The rp2 analogue of the stall is
`multicore_lockout_start_blocking()`, which `rp2_flash.c` already uses.

Earlier `gc-race.py` modes ran clean: `rehash` (24-key dicts, back-to-back
`gc.collect()`) did 120 s and 214 K collections. The worker barely ran
between collections, and its tables were too small for a long copy loop.

### Start-up crash: unlocked heap growth (2026-11-16)

With fix 2 in place, 2 of 7 soak starts still panicked within ~200 ms of
`SOAK-START`. Both crashes had the same PC: `str_modulo_format` →
`arg_as_int` read a NULL argument out of a tuple that had just been built.
Fix 1 showed it too: 1 of 10 starts, a `churn` dict slot holding ASCII key
bytes (`MTVAL 0x345f3…`). In both, two live allocations overlapped.

The cause is upstream `gc_alloc()` with `MICROPY_GC_SPLIT_HEAP_AUTO`. The
esp32 heap starts at ~64 KB and grows on demand. When a search fails after a
collection, `gc_alloc()` does `GC_EXIT()`, calls `gc_try_add_heap()` (which
walks and extends the area list without the lock), then `continue`s. That
searches and *marks* the allocation table without the lock, and finally
`GC_EXIT()`s a lock it doesn't hold. If the other thread holds it at that
moment, the stray unlock releases it under that thread, and both threads can
take the same block. With the GIL the GC lock macros are no-ops, and rp2
doesn't use split-heap-auto, so nobody hit it before. The heap grows in a
session's first moments, which is why only starts crashed. `gc.mem_free()`
includes the room the heap can still grow into, so step 1's probe saw
nothing.

The fix (in the patch): call `gc_try_add_heap()` with the GC lock still held,
and keep holding it through the `continue`. It is released only on the two
paths that leave the loop. Upstream fixed it the same way, independently, in
micropython#19918 (merged 2026-11-18, `578d35d4`): see
[../issues/gc-split-heap-auto-lock.md](../issues/gc-split-heap-auto-lock.md).

Repro: `tests/ad-hoc/grow-race.py` (run after a soft reset). Two threads each
build a ~6 MB live set of distinct objects, forcing ~10 heap growths while
both allocate, then check every object. Before the fix 3 of 6 runs failed (one
panic, two corrupted objects). After it, 8 of 8 ran clean.

An A/B over 10 soak starts per build: the pre-fix build had 0 crashes, fix 1
had 1 (the start crash above), and fix 2 before the heap fix had 0 more in 34
starts after the first 2 of 7. The crash depends on timing, so start counts
alone can't separate builds. The repro can.

## Runs

0. **Bring up Ethernet.** DONE 2026-11-16: an IP101 PHY on MDC 31 / MDIO 52 /
   reset 51, address 1, with the 50 MHz clock coming from the PHY into GPIO50.
   DHCP worked and the host can ping the board. See
   [hardware-verification.md](hardware-verification.md#ethernet-on-the-p4-2026-11-16).
1. **Control: stock firmware, 1 h.** The harness must report 0 errors. Any
   error here is a harness bug. The run also gives the stock echo throughput
   and heartbeat numbers.
   DONE 2026-11-16 (`20261116-175146-stock`): 0 errors, no events, 6,716 jobs
   and 3 worker restarts. Echo ran at 352 KB/s with RTT p50/p99 52/160 ms.
   The heartbeat worst was 234 ms, p99 50 ms, with 2,058 ticks over 50 ms.
   The heap floor fell 1.9 %/h.
   Flat-out echo saturates the loop even on stock, so the heartbeat limits
   below are unreachable as written.
2. **Patched: 10 min smoke, then 1 h.** DONE 2026-11-16 on the fixed build
   (safepoints plus the `gc_alloc` fix). The smoke (`20261116-210206-run2-smoke`)
   was clean. The 1 h run (`20261116-211221-run2-1h`) had 0 errors, no events,
   33,090 jobs (4.9× stock) and 3 worker restarts.
   The heap floor drifted -0.12 %/h (flat).
   Echo ran at 208 KB/s, 41% below stock, with RTT p50/p99 84/182 ms and a
   1.3 s max. The heartbeat worst was 265 ms, p99 50 ms, with 9,935 ticks over 50 ms.
   Core pinning is ruled out (checked in the build's sdkconfig and IDF v5.5.2).
   `emac_rx` (priority 15, `ETH_MAC_DEFAULT_CONFIG` leaves
   `ETH_MAC_FLAG_PIN_TO_CORE` unset) and `tiT` (lwIP, priority 18,
   `LWIP_TCPIP_TASK_AFFINITY_NO_AFFINITY`) are unpinned. Both preempt
   `mp_task` (core 1) and the worker (core 0), which run at priority 1.
   Suspects still to measure:
   - Collector waits on safepoints. A collection from the loop waits until the
     worker reaches a safepoint. A long C call, such as `sha256` over 64 KB or
     a big bignum op, has no safepoint and isn't a safe region. The 1.3 s RTT
     max fits this. Measure by adding a max-wait counter to
     `mp_thread_gc_pause_others`.
   - More collections. The worker allocates about 5× as fast, and every
     collection pauses the loop.
   - PSRAM/cache contention: both cores now run against the PSRAM heap at once.

   **Measured 2026-11-17** (`20261117-090843-gcstops-1h`), using a stop-the-world
   counter (`esp32.gc_stop_stats()`, reported in each `SOAK` line). In 1 h
   there were 766 collections: 331 started by the worker and 435 by the loop.
   - Waits on safepoints: max 2.3 ms, mean 0.2–0.3 ms, none over 10 ms.
   - Stops (other thread parked until the mark is done): max 85 ms, mean
     34–39 ms, 0.8 % of the time in all.
   So the first two suspects are out. The collector never waits long for a
   safepoint, and collections stop the loop less than 1 % of the time, yet the
   loop had 15,958 heartbeat ticks over 50 ms late. That points at contention
   (PSRAM/cache) or the loop's own load. The same run (0 errors) again had echo
   at 196 KB/s.
   It also had 2 NET timeouts, from single clients 35 s and 65 s after start,
   with a 4.3 s RTT max. The host's dock didn't drop then. Not explained yet.

   **Job-kind A/B, 2026-11-17** (`kinds-*` logs, 15 min each, chosen with
   `--board-opts '{"kinds": [...]}'`):

   | jobs | build | jobs/s | echo KB/s | RTT p50/p99 ms | hb p99 ms | ticks >20 ms |
   |---|---|---|---|---|---|---|
   | none | parallel | – | 519 | 40/77 | 22 | 1,198 |
   | none | stock | – | 485 | 49/82 | 23 | 1,596 |
   | noalloc | parallel | 22.0 | 509 | 40/82 | 25 | 2,086 |
   | noalloc | stock | 1.2 | 484 | 49/82 | 23 | 1,438 |
   | churn | parallel | 43.4 | 426 | 50/95 | 31 | 4,144 |
   | churn | stock | 24.9 | 326 | 60/119 | 42 | 9,129 |

   With noalloc or churn alone, the parallel build matches or beats stock on
   both throughput and echo. Pure compute on core 0 costs the loop nothing, so
   this isn't CPU or cache contention. Heap churn costs some echo on both
   builds, and less on parallel. So the full mix's echo deficit (196 vs 352 KB/s)
   comes from `digest`, `bignum` or `qstr`. Candidates are the SHA peripheral's
   lock or DMA, and the qstr lock.

   Those three alone, parallel build, 15 min each:

   | jobs | jobs/s | echo KB/s | RTT p50/p99 ms | ticks >50 ms |
   |---|---|---|---|---|
   | digest | 109.2 | 430 | 51/94 | 13 |
   | bignum | 21.9 | 380 | 54/102 | 25 |
   | qstr, 40000-name pool | 18.7 | 179 | 106/210 | 4,983 |
   | qstr, 2000-name pool | 74.3 | 418 | 49/90 | 10 |

   **The cause is the test's qstr pool, not parallelism.** Pools added at run
   time aren't sorted, so `qstr_find_strn()` scans every entry
   (`py/qstr.c`). `mp_obj_new_str()` calls it for every new string, to reuse an
   existing qstr. With 40,000 names interned, which the parallel build reaches
   within 2 minutes, every string either core makes pays for a 40,000-entry
   scan. Stock interned too slowly to get there within its hour. With a
   2,000-name pool, both cores interning flat out leave echo at 418 KB/s, so
   the qstr lock isn't a bottleneck. `long-soak.py`'s default pool is now 2,000.
   For mpexec users: a job that interns an unbounded set of names (for example
   `getattr` with generated names, or keys built at run time) slows every
   string on both cores, and the names are never freed.
   With no jobs, the loop's own mark phases still take 3.9 % of the time:
   3,579 collections in 15 min, about 9 ms each, from the echo and loop churn
   alone.
   The churn run's 2 NET incidents were dock drops again (11:07, 11:20). They
   happen in the daytime too.

   **Full mix with the 2,000-name pool, 1 h, 2026-11-17**
   (`20261117-170349-p4-fullmix-qstr2000-1h`). The host was on the laptop's
   own Ethernet port, not the dock.

   | | stock (run 1) | parallel, 40,000 pool (run 2) | parallel, 2,000 pool |
   |---|---|---|---|
   | jobs | 6,716 | 33,090 | 117,122 (6.6/s per kind) |
   | echo KB/s | 352 | 208 | **404** |
   | RTT p50/p99/max ms | 52/160/– | 84/182/1,300 | 50/100/259 |
   | heartbeat worst / p99 ms | 234 / 50 | 265 / 50 | 104 / 37 |
   | ticks > 50 ms | 2,058 | 9,935 | 95 |

   It had 0 errors, no events, 1 start, 3 worker restarts, and a flat heap
   floor (-0.08 %/h). There were 15,826 collections, 5,769 started by the
   worker and 10,057 by the loop. The worker's stopped the loop 2.4 % of the
   time and the loop's own took 4.6 %. Safepoint waits peaked at 2.6 ms, and
   stops at 26 ms.
   So with the qstr pool fixed, **the parallel build beats stock on every
   number**: 17× the jobs, 15 % more echo, and fewer late heartbeat ticks.
   It still fails the ≤ 25 ms heartbeat and no-tick-over-50 ms criteria.
   Stock fails those too, by more, because flat-out echo saturates the loop
   (step 1).
3. **Patched: overnight, ≥ 8 h.** Started 2026-11-16 23:04 for 10 h
   (`20261116-230414-run3-overnight`). DONE 2026-11-17 09:04: 293,456
   jobs, 0 errors, no CRASH or HANG, 1 start and 39 worker restarts. Heap floor
   flat (+265 B/h). Throughput steady from hour 1 to the end: 1.6 jobs/s per
   kind (1.9 in hour 0), echo about 185 KB/s, RTT p50/p99 101/196 ms.
   The heartbeat worst per hour was 257–328 ms, p99 50 ms.
   Passes everything except the heartbeat and echo-vs-stock criteria
   (see the run 2 suspects) and the NET events below.
   There were 28 NET events: 7 incidents of all 4 clients timing out together.
   All seven are the host's fault: each one is 10 s (the client timeout) after
   the host's Lenovo USB-C dock (its wired link to the switch) dropped off the USB bus and came back
   (`usb 2-3: USB disconnect` in the kernel log, taking its r8152 Ethernet with
   it). The board kept running through each one, with its heartbeat worst at
   about 140 ms.
   Since 2026-11-17 the harness's summary counts a NET event as `NET_HOST`
   when it comes within 30 s of the dock's r8152 adapter dropping off USB
   (from the kernel journal). `NET_HOST` events don't fail the go/no-go.
4. **Afterwards:** the 15-reset loop again, plus a few soft resets while host
   traffic is flowing.
   DONE 2026-11-17 18:27–18:51, parallel build, 2,000-name pool. Each cycle
   started `long_soak` (all five job kinds), ran 4 echo clients flat out for a
   random 20–60 s (1,900–5,000 echoes), then reset with the traffic still
   flowing. The driver was a scratch script, not checked in.
   - 15 soft resets (Ctrl-C, then Ctrl-D within 0–0.3 s): all came back
     without a reboot. Each SOAK-START's `ticks_ms` was higher than the
     last, and the console showed no panic, abort or backtrace.
   - 5 hard resets (`esptool chip-id`, which resets the chip): each one booted
     and started the soak again.
   This covers the soft-reset path in `mp_thread_deinit()`, which panicked in
   the patch's first version, while jobs and sockets are busy.
5. **Overnight with the 2,000-name pool.** Started 2026-11-17 18:51 for 10 h
   (`20261117-185142-run4-overnight-qstr2000`), the host on the laptop's own
   Ethernet port. DONE 2026-11-18 04:51:
   - 1,183,014 jobs (6.5–6.6/s per kind, steady every hour);
   - 0 errors, no events of any kind, 1 start, 39 worker restarts;
   - heap floor flat (+1,110 B/h, 0.003 %/h).
   Echo held 390–401 KB/s each hour (stock: 352), RTT p50/p99 51/100 ms.
   The heartbeat worst per hour was 110–126 ms, p99 37 ms, about 100 ticks
   over 50 ms per hour (stock's 1 h: 2,058). Collections stopped the loop
   about 7 % of the time (2.5 % started by the worker, 4.6 % by the loop).
   Safepoint waits peaked at 3.1 ms and stops at 27 ms, with no drift over
   the 10 h. Six of the hours had one echo round trip of 1.1–1.5 s, but the
   heartbeat never went over 126 ms, so the loop wasn't blocked that long.
   It's probably a TCP retransmit on the link, not looked into further.
   Passes every go criterion except the two heartbeat limits, which stock
   fails by more (see step 1).

## Go when (run 3)

- 0 job check errors and 0 exceptions, on both the job side and the loop side.
- 0 HANG, CRASH or NET events.
- Heap floor flat: drift under ~1% per hour after the first hour (fragmentation
  settling).
- Job throughput per kind and echo throughput steady from the first hour to
  the last, with echo throughput no worse than stock's.
- Heartbeat worst per hour ≤ ~25 ms. That is the heavy-heap `gc-tuning.py`
  worst (18 ms) plus margin for network bursts. No tick over 50 ms.

On a failure: keep the log and the elf, decode the backtrace, rerun with the
failing job kind alone to narrow it down, then shorten the run until it
reproduces in minutes.

## Not in scope

- WiFi through a C6. This board has none. The P4 + C6 target board gets its own
  run when it arrives.
- Sockets or hardware from a job. Jobs keep the bytes-in, bytes-out rule
  (`docs/todos/rp2-core1-hazards.md`). A negative test of what goes wrong if
  a job breaks that rule is a separate idea.
- The `caps.py` marker (DONE 2026-11-18, [esp32-pinned-core.md](esp32-pinned-core.md#mpexec-side)).
