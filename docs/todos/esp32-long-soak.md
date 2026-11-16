# Long soak of the no-GIL ESP32-P4 firmware

**Status:** planned 2026-11-15. This is the go/no-go for the `mpexec parallel`
build. Run 0 (Ethernet) and the harness done 2026-11-16. A first shakedown on
the patched build crashed, and it now reproduces in about a minute with
`gc-race.py`. The collector scans the worker core while it runs
([below](#first-crash-2026-11-16)). Fix 1 parks the other core in an ISR during
marking. It cures the repro but trips the interrupt watchdog once marking
passes ~300 ms. Next: cooperative safepoints. The Pico 2 ran 10 min clean (an
overnight run is going). The soak runs are blocked until the fix.
**Board:** Olimex ESP32-P4-DevKit (pre-rev3, Ethernet, no C6), spin-GC-lock build
**Relates to:** [esp32-pinned-core.md](esp32-pinned-core.md) (step 3 of its
suggested order), [esp32-gc-lock.md](esp32-gc-lock.md),
[../../firmware/esp32-p4/README.md](../../firmware/esp32-p4/README.md)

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
  The `qstr` job cycles through 40 000 names, so the qstr pool stops growing
  early in hour 1.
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

### Next: cooperative safepoints

To stop the world without an ISR, the other thread parks *itself* in a
FreeRTOS wait. The context switch saves all its registers to its stack,
interrupts stay on, and no watchdog is involved. The collector raises a
stop request and waits until every other running thread is parked or in a
safe region. A thread checks the request at:
- the VM's periodic check (where the GIL build bounces the GIL every
  `MICROPY_PY_THREAD_GIL_VM_DIVISOR` jumps),
- the GC-lock wait,
- the existing `MP_THREAD_GIL_EXIT()`/`MP_THREAD_GIL_ENTER()` pairs around
  blocking calls. These are no-ops without the GIL, and they would become
  "entering/leaving a safe region". A thread blocked in C counts as parked,
  and on the way out it waits if a collection is running.

Without a collection, the cost is a load and a branch at each check. With
one, the collector waits for the longest stretch between checks (a long C
call such as `hashlib` over 64 KB). In effect this is a reader/writer lock that
is only contended during GC: Python threads hold it shared and the collector
takes it exclusively. It touches `py/` (the VM hook and the GIL macros) as
well as the port, so it is a bigger patch, and the obvious candidate to
upstream.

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

## Runs

0. **Bring up Ethernet.** DONE 2026-11-16: an IP101 PHY on MDC 31 / MDIO 52 /
   reset 51, address 1, with the 50 MHz clock coming from the PHY into GPIO50.
   DHCP worked and the host can ping the board. See
   [hardware-verification.md](hardware-verification.md#ethernet-on-the-p4-2026-11-16).
1. **Control: stock firmware, 1 h.** The harness must report 0 errors. Any
   error here is a harness bug. The run also gives the stock echo throughput
   and heartbeat numbers.
2. **Patched: 10 min smoke, then 1 h.**
3. **Patched: overnight, ≥ 8 h.**
4. **Afterwards:** the 15-reset loop again, plus a few soft resets while host
   traffic is flowing.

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
- The `caps.py` marker ([esp32-pinned-core.md](esp32-pinned-core.md)).
