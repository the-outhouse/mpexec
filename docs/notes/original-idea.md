# Original idea: a universal MicroPython executor

**Captured:** 2026-11-14, from the DeepSeek conversation saved alongside this
file (`Universal MicroPython executor - DeepSeek.pdf`) and the Outhouse
experience in `../pico2-boiler`.

## The pitch

Consume a work queue and run it on the best execution lane the board has:
another core if there is one, threads if they help, cooperative asyncio
otherwise. Abstract the details so application code just says "run this off the
loop". The Pico 2 (and the ESP32) have a second core that a single asyncio loop
never touches.

## Why a separate project

Outhouse (`../pico2-boiler`) runs everything — sensors, broker, web, LCD, cron,
crypto — on one cooperative asyncio loop driven by its `LoopRunner`. Any
synchronous burst stalls the lot: a pure-Python Ed25519 verify is ~700 ms on the
RP2350 and `asyncio.wait_for` can't preempt it (see that repo's
`docs/todos/event-loop-isolation.md`). The LoopRunner isolates *errors* per
ticker, but not *time*: one slow `tick()` blocks every sibling. mpexec is the
standalone piece that manages the cores, so Outhouse (and anything else) can
take it as a dependency.

## What the conversation settled

- **asyncio gives concurrency, never parallelism.** One loop, one thread, one
  core. Using another core means running work *outside* the loop and bridging
  results back.
- **Detect real parallelism, not just `_thread`.** Three cases: no `_thread`
  (cooperative only); `_thread` with a GIL (esp32, unix: timesliced); `_thread`
  with no GIL on two cores (rp2: genuinely parallel).
- **rp2 offers exactly one extra thread, on core 1, with no GIL.** One worker,
  not a pool. Shared state needs explicit locks; the heap and GC are shared.
- **esp32's stock port pins MicroPython to one core and uses a GIL.** Threads
  there keep a loop responsive but add no throughput. Pinning a worker to the
  other core needs custom firmware (`xTaskCreatePinnedToCore` in
  `ports/esp32/mpthreadport.c`), and even then the GIL serialises Python —
  only C code that releases the GIL runs in parallel. See
  [../todos/esp32-pinned-core.md](../todos/esp32-pinned-core.md).
- **The worker blocks on a lock, never polls.** The first sketch in the PDF
  used `sleep_ms(1)` polling; the later answer corrected it. Shutdown is a
  sentinel in the queue, because a flag can't wake a blocked `get()`.
- **Results come back via `ThreadSafeFlag`.** Built into MicroPython's asyncio
  now, so Peter Hinch's `threadsafe` library isn't required for this.

## Corrections to the transcript

- Its first `Executor` treated esp32 as "multicore safe" and its first worker
  polled. Both were walked back later in the same conversation.
- It said esp32 creates `_thread` tasks unpinned via `xTaskCreate`. The source
  says otherwise: they're already pinned with `xTaskCreatePinnedToCore` to
  `MP_TASK_COREID`, the same core as the main task (core 1). Repinning alone
  doesn't help. The GIL has to go too. See
  [../todos/esp32-pinned-core.md](../todos/esp32-pinned-core.md).
- It suggested the asyncio fallback `submit()` returns a task that resolves when
  the job is *queued*. mpexec's `submit()` returns a `Job` that resolves on
  *completion*, the same on every backend.
- It didn't cover how to make a job behave well on a single core. mpexec's
  answer is **generator jobs**: a job that `yield`s at convenient points is
  drained at full speed on another core and hands the loop back at those points
  when it has to share one.
