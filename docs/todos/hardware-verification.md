# Verify the capability table on real boards

**Status:** in progress: Pico 2 W done 2026-11-14, Pico (RP2040) done 2026-11-15, ESP32 not run (captured 2026-11-14)
**Area:** `src/lib/mpexec/caps.py`, `tests/ad-hoc/probe-caps.py`, `src/main.py`

`caps.py` encodes what the port sources say. None of it has been run on
hardware yet. For each board, deploy (`./deploy.py`) then:

```shell
mpremote run tests/ad-hoc/probe-caps.py   # raw facts + which core the worker is on
mpremote run src/main.py                  # loop lag per backend under a CPU job
```

Paste the output below and correct `caps.py` wherever it disagrees.

| | Pico 2 (RP2350) | Pico (RP2040) | ESP32-P4 + C6 | d1mini (ESP32) | single-core ESP32 (C3/C6) |
|---|---|---|---|---|---|
| Firmware | 1.28.0 `RPI_PICO2_W` (2026-04-06) | 1.27.0 `RPI_PICO` (2025-12-09) | stock `ESP32_GENERIC_P4` C6 WiFi | | |
| `sys.implementation._thread` | `"unsafe"` ✓ | `"unsafe"` ✓ | expect `"GIL"` | expect `"GIL"` | expect `"GIL"` |
| `ThreadSafeFlag` present | yes | yes | | | |
| `probe()` threading | parallel ✓ | parallel ✓ | expect timesliced, cores=2 | expect timesliced | expect timesliced |
| worker core (SIO CPUID) | 1 ✓ (loop on 0) | 1 ✓ (loop on 0) | n/a | n/a | n/a |
| main.py worst lag: inline gen / thread / inline blocking | 18 / 1 / 1338 ms | 24 / 2 / 2789 ms | | | |

## Pico 2 W run (2026-11-14)

```
implementation : (name='micropython', version=(1, 28, 0, ''), _machine='Raspberry Pi Pico 2 W with RP2350', _mpy=7942, _build='RPI_PICO2_W', _thread='unsafe')
platform       : rp2
uname          : (sysname='rp2', nodename='rp2', release='1.28.0', version='v1.28.0 on 2026-04-06 (GNU 14.2.0 MinSizeRel)', machine='Raspberry Pi Pico 2 W with RP2350')
_thread impl   : unsafe
_thread        : present, stack_size = 0
ThreadSafeFlag : True
mem_free       : 448624
mpexec caps    : Capabilities(platform='rp2', threads=True, gil=False, cores=2, threading='parallel')
backend        : thread (parallel)
loop core      : 0
worker core    : 1
```

```
inline  count_primes           result=2262   job=  1412 ms  worst loop lag=   18 ms
thread  count_primes           result=2262   job=  1396 ms  worst loop lag=    1 ms
inline  count_primes_blocking  result=None   job=  1358 ms  worst loop lag= 1338 ms
```

`caps.py` needs no changes for this board. Running on core 1 costs no
throughput (1396 vs 1412 ms). `result=None` on the blocking row is expected:
the demo's plain-function wrapper throws away the generator's return value.
This was the stock Pico 2 W 1.28 build, not the WIZnet 1.27 build, so the
WIZnet question below is still open. `stack_size()` returned 0, meaning the
port default.

## Pico (RP2040) run (2026-11-15)

```
implementation : (name='micropython', version=(1, 27, 0, ''), _machine='Raspberry Pi Pico with RP2040', _mpy=4870, _build='RPI_PICO', _thread='unsafe')
platform       : rp2
uname          : (sysname='rp2', nodename='rp2', release='1.27.0', version='v1.27.0 on 2025-12-09 (GNU 14.2.0 MinSizeRel)', machine='Raspberry Pi Pico with RP2040')
_thread impl   : unsafe
_thread        : present, stack_size = 0
ThreadSafeFlag : True
mem_free       : 237648
mpexec caps    : Capabilities(platform='rp2', threads=True, gil=False, cores=2, threading='parallel')
backend        : thread (parallel)
loop core      : 0
worker core    : 1
```

```
inline  count_primes           result=2262   job=  2990 ms  worst loop lag=   24 ms
thread  count_primes           result=2262   job=  2979 ms  worst loop lag=    2 ms
inline  count_primes_blocking  result=None   job=  2811 ms  worst loop lag= 2789 ms
```

`caps.py` needs no changes for the RP2040 either. It is about 2× slower than
the RP2350 on the same job, and has ~238 KB free versus ~449 KB.

## GC stall between cores (Pico 2 W, 2026-11-14)

`tests/ad-hoc/gc-stall.py`: each core runs a tight loop for 1 s and records its
worst gap between iterations. "Light" heap is ~22 KB live; "heavy" adds 4000
small bytearrays (~167 KB live).

| scenario | light: core0 / core1 | heavy: core0 / core1 |
|---|---|---|
| baseline, one core alone | 31 / 32 µs | 32 / 36 µs |
| both cores, neither allocates | 47 / 11 µs | 46 / 11 µs |
| core 1 allocates (auto GC) | 38 / 6900 µs | 45 / 22123 µs |
| core 0 allocates (auto GC) | 6601 / 18 µs | 21794 / 18 µs |
| both allocate | 5869 / 5870 µs | 19533 / 19524 µs |
| core 0 `gc.collect()` back to back, core 1 no-alloc | 1935 / 37 µs | 19843 / 38 µs |
| core 0 `gc.collect()` back to back, core 1 allocates | 1723 / 3410 µs | 17670 / 35332 µs |
| asyncio heartbeat (5 ms) lateness, core 1 idle | 584 µs | 487 µs |
| asyncio heartbeat, core 1 no-alloc | 619 µs | 619 µs |
| asyncio heartbeat, core 1 allocates | 4699 µs | 20144 µs |

What it shows:

- **A collection doesn't stop the other core. It only blocks that core's next
  allocation.** Code that doesn't allocate runs at baseline jitter (≤47 µs)
  while the other core collects.
- **The asyncio loop does allocate**, so in practice it is stalled for the
  length of one collection whenever a core-1 job's allocations trigger one:
  ~5 ms with a small live heap, ~20 ms with ~167 KB live. This matches the
  thread row in `main.py` (1 ms lag), whose job is allocation-free.
- **Collection time scales with live data** (forced collect: 1.9 ms at 22 KB
  live, 20 ms at 167 KB live). How much the job allocates sets how often the
  loop stalls. How much the whole program keeps alive sets how long each stall
  is.
- Back-to-back collections can make an allocating core wait for two in a row
  (35 ms worst case on the heavy heap).
- Running both cores costs ~8% loop throughput (≈99.8k → 92k iterations/s),
  probably from memory contention. That's small.

### Does `gc.threshold()` or a pre-handoff `gc.collect()` help?

`tests/ad-hoc/gc-tuning.py`: a 5 ms asyncio heartbeat on core 0 while core 1
runs allocating jobs. **long** = one job allocating 256 B buffers for 1 s.
**short** = 60 jobs of 24 KB each, with the loop making 8 KB of its own
garbage between them. "pre" = `gc.collect()` on the loop right before each
handoff. "stalls" = heartbeat ticks more than 2 ms late. Two runs agreed
closely. These are the second run's numbers.

| case | light heap: worst / stalls / work | heavy heap: worst / stalls / work |
|---|---|---|
| long, default threshold | 6.4 ms / 12 / 17765 allocs | 18.6 ms / 34 / 17986 allocs |
| long, `threshold(65536)` | 2.7 ms / 9 / 7809 | 17.0 ms / 43 / 7195 |
| long, `threshold(16384)` | **0.6 ms / 0** / 10848 | 15.7 ms / 39 / 2316 |
| long, `threshold(4096)` | 3.1 ms / 1 / 6938 | 15.9 ms / 48 of 53 ticks / 726 |
| short, default | 8.0 ms / 16 / 1091 ms total | 19.4 ms / 20 / 1206 ms |
| short, default + pre | 8.4 ms / 60 / 1681 ms | 27.4 ms / 69 / 2664 ms |
| short, `threshold(16384)` | 3.9 ms / 22 / 1397 ms | 30.3 ms / 185 / 5159 ms |
| short, `threshold(4096)` | 6.3 ms / 42 / 1798 ms | 55.2 ms / 440 / 11303 ms |

- **A pre-handoff collect never helps.** The collect runs on the loop, so it
  just moves the stall onto core 0 and pays it on *every* handoff: stall count
  goes to one per job (60), the worst case is no better, and the work takes
  50–120% longer. Don't add it to mpexec.
- **`gc.threshold()` only helps when the live heap is small.** At ~22 KB live,
  `threshold(16384)` brought the long job's worst stall from 6.4 ms to under
  1 ms (no stalls over 2 ms), but cost ~40% of the job's allocation throughput.
  A small live heap makes each collection cheap, so collecting more often
  means shorter stalls.
- **With a large live heap a threshold makes things worse.** Each collection
  costs ~15–20 ms whatever the threshold, because marking the live data
  dominates. Collecting more often only multiplies the stalls: at
  `threshold(4096)` almost every tick was late, the long job managed 4% of its
  default throughput, and the short workload took 9× longer.
- So neither is a safe default for mpexec. The levers that work are
  allocation-free jobs and keeping the program's live heap small. A
  per-application `gc.threshold()` is worth trying only if the live heap is
  known to be small, and should be measured on that application.

### RP2040 (Pico, 1.27, 2026-11-15)

Same scripts, single run. The "heavy" heap is the same ~167 KB live, but on
this board that is ~70% of the heap (37% on the Pico 2), so it's a harsher
case.

`gc-stall.py`:

| scenario | light: core0 / core1 | heavy: core0 / core1 |
|---|---|---|
| baseline, one core alone | 26 / 87 µs | 29 / 94 µs |
| both cores, neither allocates | 85 / 20 µs | 105 / 82 µs |
| core 1 allocates (auto GC) | 88 / 7170 µs | 90 / 33311 µs |
| core 0 `gc.collect()` back to back, core 1 allocates | 2220 / 2261 µs | 29130 / 58218 µs |
| asyncio heartbeat, core 1 no-alloc | 1011 µs | 1324 µs |
| asyncio heartbeat, core 1 allocates | 7585 µs | 31509 µs |

`gc-tuning.py`:

| case | light heap: worst / stalls / work | heavy heap: worst / stalls / work |
|---|---|---|
| long, default threshold | 7.1 ms / 10 / 7423 allocs | 31.8 ms / 44 / 5496 allocs |
| long, `threshold(65536)` | 4.5 ms / 17 / 4874 | 29.8 ms / 37 / 4488 |
| long, `threshold(16384)` | 3.7 ms / 53 / 6166 | 28.7 ms / 45 / 1315 |
| long, `threshold(4096)` | 5.9 ms / 95 / 3610 | 28.9 ms / 31 of 35 ticks / 461 |
| short, default | 10.1 ms / 42 / 1685 ms total | 41.5 ms / 113 / 2866 ms |
| short, default + pre | 10.5 ms / 60 / 2170 ms | 42.9 ms / 97 / 3524 ms |
| short, `threshold(16384)` | 8.1 ms / 73 / 2011 ms | 43.7 ms / 263 / 7376 ms |
| short, `threshold(4096)` | 11.1 ms / 198 / 2838 ms | 93.4 ms / 437 / 18106 ms |

- The core finding is the same: a collection blocks only the other core's
  allocations, and the asyncio loop allocates, so an allocating core-1 job
  stalls the loop for a whole collection: ~7 ms with a small live heap,
  ~31 ms with 167 KB live.
- **Here `gc.threshold()` doesn't help even with a small live heap.**
  `threshold(16384)` lowered the worst stall (7.1 → 3.7 ms) but raised the
  number of ticks over 2 ms from 10 to 53, because a collection on the RP2040
  costs about 2–3 ms even with little live data. The one good result on the
  Pico 2 doesn't carry over.
- A pre-handoff collect is no better than on the Pico 2.
- Both conclusions above hold more strongly on this board: allocation-free
  jobs and a small live heap are the only reliable levers.

## Questions the run should answer

- Is `sys.implementation._thread` really there (MicroPython ≥ 1.21), and are
  the values exactly `"GIL"` / `"unsafe"`? If not, `_gil()` falls back on
  `sys.platform` — check that fallback is right too.
- Does the WIZnet 1.27 build of the Pico 2 firmware include `_thread`?
- On esp32, does a CPU-bound thread job really leave the loop responsive (GIL
  hand-over every few bytecodes), or does FreeRTOS scheduling starve it? This
  is what justifies `allow_timesliced=True` as the default.
- ~~On rp2, how much does a `gc.collect()` on one core stall the other?~~
  Answered on the Pico 2 W, see "GC stall between cores" below.
- Default thread stack size: is it enough for a recursive or deep job, and
  should `ThreadBackend` call `_thread.stack_size()` explicitly?
