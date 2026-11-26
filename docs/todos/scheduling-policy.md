# Scheduling policy beyond one FIFO lane

**Status:** DONE 2026-11-26 (captured 2026-11-14). Cancel, back-pressure,
urgent jobs and stats are in, and checked on a Pico 2 W and a
W5500-EVB-Pico (RP2040) with `tests/ad-hoc/scheduling-check.py`. Core 0
helping out and per-job affinity were decided against (below).
**Area:** `src/lib/mpexec/backends.py`, `executor.py`, `workqueue.py`, `job.py`

There is still one worker and one lane. What changed is what goes into it
and how it is accounted for.

## What's in

- **Cancel.** `job.cancel()`. A queued job is taken off the queue and never
  runs: it returns True and the awaiter gets `asyncio.CancelledError`. A
  running job can't be preempted, so it returns False. A running *generator*
  job is still asked to stop, and does so at its next `yield`: the generator
  is closed and it fails with `CancelledError` too. If it returns first, its
  result stands. `job.cancelled()` tells which happened.
  - Across cores with no GIL, the queued case is safe because
    `WorkQueue.remove()` takes the job back under the same mutex that the
    worker's `get()` pops under, so exactly one of them gets it. The stop
    request is a single flag the loop sets and the worker reads at each
    `yield`.
  - On the boards: 1,200 jobs, about 330 of them cancelled while core 1 was
    draining the queue. Every job ended exactly once, no cancelled job had
    started, no result was wrong and none hung.
- **Back-pressure.** `Executor(max_jobs=N)` caps the jobs submitted and not
  yet finished (queued or running). At the cap, `submit()` raises
  `QueueFull`, so a caller can shed the work (the Outhouse Framework's
  handshake flood). `await run()` waits for room instead. Cancelling a
  queued job frees its slot. `active()` and `full()` show where it stands.
- **Urgent jobs.** `submit_urgent()` / `run_urgent()` go ahead of every
  normal job not yet started. Each lane stays FIFO. `WorkQueue` has two
  lists, drained urgent-first under one mutex, and the inline backend has
  the same.
- **Stats.** Each job records `wait_ms` (submitted to started) and `run_ms`
  (started to finished). The worker writes the start and end ticks before
  the done-list hand-off, like the result. `ex.stats(reset=False)` returns
  `submitted`, `rejected`, `completed`, `failed`, `cancelled`,
  `worst_wait_ms`, `worst_run_ms` and `total_run_ms`, counted on the loop
  as each job finishes.
  - Allocation isn't counted. With one heap shared by both cores,
    `gc.mem_free()` around a job measures the loop's garbage as well as the
    job's. A job that allocates shows up as loop stalls, which
    `tests/ad-hoc/gc-stall.py` measures ([rp2-core1-hazards.md](rp2-core1-hazards.md)).

## Decided against

- **Core 0 helps out** (running queued generator jobs on the loop when core 1
  is backed up). It puts job work on the loop exactly when the loop is
  busiest, which is what mpexec exists to prevent. It only helps generator
  jobs, and they would finish out of order. For a flood, the answer is to
  shed work (`max_jobs`), not to spend the loop on it. Revisit if a real
  workload shows core 1 saturated while core 0 sits idle.
- **Per-job affinity** (`submit(fn, lane="loop")`). A second
  `Executor(backend="inline")` already is that lane. It doesn't use
  `_thread`, so it runs beside the thread executor, with its own queue,
  cancel, `max_jobs` and stats (`ExecutorTest`,
  `test_inline_executor_runs_alongside_as_a_loop_lane`). An argument on
  `submit()` would also clash with the job's own keyword arguments.
