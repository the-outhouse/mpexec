# Original idea: a universal MicroPython executor

**Captured:** 2026-11-14, from experience with the Outhouse Framework.

## The pitch

Consume a work queue and run it on the best execution lane the board has:
another core if there is one, threads if they help, cooperative asyncio
otherwise. Abstract the details so application code just says "run this off the
loop". The Pico 2 (and the ESP32) have a second core that a single asyncio loop
never touches.

## Why a separate project

The Outhouse Framework runs everything (sensors, broker, web, LCD, cron,
crypto) on one cooperative asyncio loop driven by its `LoopRunner`. Any
synchronous burst stalls the lot: a pure-Python Ed25519 verify is ~700 ms on the
RP2350, and `asyncio.wait_for` can't preempt it (see the Outhouse Framework's
`docs/todos/event-loop-isolation.md`). The `LoopRunner` isolates *errors* per
ticker, but not *time*: one slow `tick()` blocks every sibling. mpexec is the
standalone piece that manages the cores, so the Outhouse Framework (and anything
else) can take it as a dependency.

## The approach

- **asyncio gives concurrency, never parallelism.** One loop, one thread, one
  core. Using another core means running work *outside* the loop and bridging
  results back.
- **Detect real parallelism, not just `_thread`.** There are three cases:
  - no `_thread`: cooperative only;
  - `_thread` with a GIL (esp32, unix): timesliced;
  - `_thread` with no GIL on two cores (rp2): genuinely parallel.

  The stock esp32 port counts as timesliced even on dual-core chips (see below).
- **rp2 offers exactly one extra thread, on core 1, with no GIL.** One worker,
  not a pool. Shared state needs explicit locks, and the heap and GC are shared.
- **esp32's stock port holds Python to one core twice over.** `_thread` threads
  are created with `xTaskCreatePinnedToCore` on `MP_TASK_COREID`, the same core
  as the main task, and the port runs with a GIL. Threads there keep the loop
  responsive but add no throughput. Getting Python onto the other core takes
  custom firmware that both repins the worker *and* drops the GIL. See
  [esp32.md](esp32.md) and
  [../todos/esp32-pinned-core.md](../todos/esp32-pinned-core.md).
- **The worker blocks on a lock and never polls.** An idle core 1 is truly idle.
  Shutdown is a sentinel in the queue, because a flag can't wake a blocked
  `get()`.
- **Results come back through `ThreadSafeFlag`.** It's built into MicroPython's
  asyncio, so no extra library is needed. A pump task on the loop resolves each
  job, so the worker never touches loop-owned objects.
- **`submit()` returns a `Job` that resolves on *completion*,** the same on
  every backend, including the cooperative fallback.
- **Generator jobs make one job work well everywhere.** A job that `yield`s at
  convenient points is drained at full speed on another core. When it has to
  share a single core, it hands the loop back at those points.
- **Jobs are CPU-bound work, bytes in and bytes out.** Waiting on a bus, on
  hardware or on time belongs on the loop (see the README's "What is *not* a
  job").
