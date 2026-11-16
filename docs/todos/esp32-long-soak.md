# Long soak of the no-GIL ESP32-P4 firmware

**Status:** planned 2026-11-15. This is the go/no-go for the `mpexec parallel`
build. Run 0 (Ethernet) and the harness done 2026-11-16. A first shakedown on
the patched build crashed once ([below](#first-crash-2026-11-16)). Next: run 1
(stock control), then chase the crash.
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

Suspected cause: **the collector can't see the other core's live
references.** `mp_thread_gc_others()` scans the other thread's stack memory,
but not its CPU registers, and it does so while that thread is still running
and writing to its stack. Under the GIL that is safe, because a waiting thread
has spilled its registers. Without the GIL, `mp_map_rehash()` is a concrete
window: it installs `new_table`, then copies entries out of `old_table`, which
is now referenced only by a local. That loop doesn't allocate, so it never
waits on the GC lock. A collection on core 1 at that moment frees the keys not
yet moved. rp2's `mp_thread_gc_others()` has the same gap in principle: it
marks core 1's stack block, not its registers.

A likely fix is stop-the-world: park the other core for the whole collection
(on esp32, e.g. `esp_ipc_isr_stall_other_cpu()`, whose interrupt saves the
parked task's registers onto its own stack before `gc_others` scans it). Watch
for deadlocks on locks the parked core might hold (`thread_mutex`, the qstr
lock). Before any fix:

- Reproduce in minutes: `churn` alone, small dicts that rehash often, and
  frequent collections (a small `gc.threshold()`, or a loop-side
  `gc.collect()` every few ms).
- Confirm the mechanism, for example by running the same repro with the
  worker's dict pre-sized so it never rehashes.
- Check whether the same repro breaks rp2 (`docs/todos/rp2-core1-hazards.md`).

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
