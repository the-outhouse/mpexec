# Scheduling policy beyond one FIFO lane

**Status:** idea (captured 2026-11-14)
**Area:** `src/lib/mpexec/backends.py`, `executor.py`, `workqueue.py`

Today there is one lane and one strict FIFO. Ideas, roughly in the order they
would matter:

- **Cancel queued jobs.** `Job.cancel()` succeeds only while `PENDING`: the
  worker skips it and the awaiter gets `asyncio.CancelledError`. A running job
  on core 1 can't be preempted, but a generator job could check a flag at each
  `yield`.
- **Back-pressure.** `Executor(max_pending=N)`: `submit()` raises (or an
  `async submit` waits) when the queue is full, so a flood can't eat the heap.
  The Outhouse Framework's handshake DoS is the motivating case.
- **Priorities.** Two queues (urgent, bulk) drained urgent-first. Cheap to add
  to `WorkQueue`.
- **Core 0 helps out.** When core 1 is busy and the queue is deep, core 0 could
  run *generator* jobs cooperatively between loop tasks (work stealing). This
  trades loop latency for throughput, so it must be opt-in per job. It's the
  only way to use both cores for the *same* job queue.
- **Affinity.** `submit(fn, lane="loop")` to force a job inline even on a
  parallel board, for work that must touch core-0-only hardware but should
  still be scheduled and accounted for by the executor.
- **Stats.** Per-job queue wait and run time, for tuning `slice_ms` and spotting
  jobs that allocate (see [rp2-core1-hazards.md](rp2-core1-hazards.md)).
