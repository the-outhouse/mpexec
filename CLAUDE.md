# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

`mpexec` is a MicroPython library that runs work off the asyncio loop on the
best execution lane a board offers: core 1 on rp2 (Pico / Pico 2, no GIL, truly
parallel), a GIL-timesliced thread on esp32/unix/CPython, or cooperatively on the
loop when `_thread` is absent. It was split out of the Outhouse Framework,
whose single asyncio loop and `LoopRunner` let one slow tick or a 700 ms crypto
verify stall everything. See `docs/notes/original-idea.md` for the background
and the approach. The Outhouse Framework is the intended first consumer. Its side
of that (the handshake crypto as the first jobs) is the Outhouse Framework's
`docs/todos/mpexec-integration.md`, not a todo here.

In docs, call it "the Outhouse Framework" and don't use relative paths to its
repo (no `../pico2-boiler`): name its files as "the Outhouse Framework's
`docs/...`".

Target is the latest MicroPython 1.29 on every board (stock v1.29.0, or the
vendor's newest 1.29 build, such as WIZnet's on its EVB-Pico boards); CPython
is the dev/test host. Pure Python, no build step.

## Layout

- `src/lib/mpexec/` — the library. It deploys to `/lib/mpexec` on the board, so
  it's imported as `import mpexec` (`/lib` is on MicroPython's `sys.path`). Tests
  and `src/main.py` put `src/lib` on the path to match.
- `src/main.py` — demo: loop lag per backend under a CPU-bound job.
- `tests/lib/mpexec/*Test.py` — unittest suite (`tests/PackageTest.py` checks the PyPI packages). `tests/ad-hoc/` holds on-device
  scripts, listed with what each one tells you in `tests/ad-hoc/README.md`
  (keep it current when adding one) (`probe-caps.py`, `gc-stall.py`, `gc-tuning.py`, `parallel-check.py`,
  `gc-soak.py`, `alloc-cost.py`, `gc-race.py`, `grow-race.py`), `rp2-core1-hazards.py`
  plus `rp2-core1-hazards-host.py` (what a core-1 job can and can't do, Ctrl-C
  and soft resets mid-job), `repl-hang.py` plus `repl-hang-host.py` (the D1 mini's serial link replaying
  data under `mpremote` with the classic ESP32 mpexec build), `scheduling-check.py` (cancel, `max_jobs`, urgent
  jobs and stats on the real worker, cancels racing core 1), plus the long soak:
  `long-soak.py` runs on the board and `long-soak-host.py` drives it from the
  host (`--profile common` for the same load on every board); `sensor-node.py`
  plus `sensor-node-host.py` run the Outhouse handshake crypto blocking or on
  the worker beside a touch/temperature node, `crypto-bench.py` times
  that crypto under single loads, `pump-bench.py` compares the thread
  backend's flag and timer pumps, `poll-spin.py` counts `select.poll`'s
  passes with a socket open and core 1 idle or busy (the RP2350 spin),
  `atomic-spin.py` does the same for a pollable that takes the atomic
  section (no network), `xip-cache.py` times a core-1 loop as bytecode and
  as viper while core 0 spins, reading the XIP cache's counters, and `echo-stall.py` plus
  `echo-stall-host.py` reproduce rp2's ~10 s lwIP write stall and the bytes
  it drops, `toe-poll.py` plus `toe-poll-host.py` take WIZnet's TOE
  build's sockets apart with a plain `select.poll` server (logs in `tests/ad-hoc/soak-logs/`, gitignored).
- Firmware source lives in the fork
  [the-outhouse/micropython](https://github.com/the-outhouse/micropython),
  one branch per fix: `rp2-atomic-nowait` (the fix in
  `docs/issues/rp2-atomic-section-sev.md`), `rp2350-e2-safe-spinlock` on top
  of it (`docs/issues/rp2350-poll-spin.md`), `rp2-mpexec-mark`,
  `esp32-mpexec-parallel`, `wiznet-boards` (WIZnet's EVB boards),
  `wiznet-toe-sockets` (`docs/issues/wiznet-toe-sockets.md`) and
  `wiznet-toe-variant`. Boards run `develop-1.29`: `v1.29.0` with every fix
  branch merged in (`--no-ff`, not cherry-picked), released as
  `v1.29.0-outhouse.N` tags. The older integration branches `mpexec-v1.29`
  and `mpexec-wiznet-v1.29` and their `v1.29.0-mpexec.N` /
  `v1.29.0-wiznet-mpexec.N` releases are superseded. Every build keeps
  `, mpexec` after the MCU name (`caps.py` relies on it).
- `firmware/` — builds are [mpfreezer](https://pypi.org/project/mpfreezer/)
  specs, one per image: `esp32/ESP32_GENERIC_P4-PRE_REV3_MPEXEC.yaml` and
  `esp32/ESP32_GENERIC-MPEXEC.yaml` (the experimental no-GIL "mpexec
  parallel" firmware, `_thread` on core 0), `rp2/RPI_PICO2_W.yaml`, and
  `rp2/W6100_EVB_PICO2-TOE.yaml` and `rp2/W5500_EVB_PICO-TOE.yaml` (WIZnet
  boards in TOE mode, the chip's own TCP stack; TOE is a board variant).
  Each builds the fork at the current `v1.29.0-outhouse.N` with
  `freeze: []`: nothing of mpexec's is frozen (`docs/todos/tooling.md`).
  `mpfreezer build firmware/<port>/<spec>.yaml` writes the image to
  `firmware/<port>/build/` (gitignored); `--ref`, `--repo`, `--board`,
  `--variant` and `--micropython` build other refs, clones, boards and local
  edits (`firmware/rp2/wiznet-toe/README.md`). `firmware/esp32/README.md`
  and `firmware/rp2/wiznet-toe/README.md` say what the esp32 and TOE changes
  do. `firmware/<chip>/stock/` holds stock micropython.org images to go back
  to (the WIZnet RP2040 boards', the Pico 2 W's 1.29 and 1.28, and the
  esp32 boards'). `firmware/release/<tag>/` stages release images and notes
  for `gh release` (gitignored).
- `docs/boards/` — the per-board results tables (`README.md`), how to test a
  new board (`testing.md`, the `--profile common` soak) and how to build the
  second-core ESP32 firmware (`second-core.md`). Keep the tables current when a
  board is run.
- `docs/notes/` — background. `docs/todos/` — one sketch per idea with a
  **Status:** line, indexed in `docs/todos/README.md`. `docs/issues/` — bugs in
  other projects (MicroPython, pico-sdk, vendor firmware) found while testing,
  one per file with a **Status:** line and the report to file upstream,
  indexed in `docs/issues/README.md`.

## Architecture (`src/lib/mpexec/`)

- `compat.py` — the only place that branches on MicroPython vs CPython:
  `_thread` (may be `None`), `ticks_ms`/`ticks_diff`, and `ThreadSafeFlag`
  (built into MicroPython's asyncio; a `call_soon_threadsafe` shim on CPython
  that must be constructed inside the running loop).
- `caps.py` — `probe()` returns `Capabilities(platform, threads, gil, cores,
  pinned)` whose `threading` is `parallel` / `timesliced` / `none`. GIL comes from
  `sys.implementation._thread` (`"GIL"`/`"unsafe"`) with a `sys.platform`
  fallback; esp32 core count comes from the MCU part of `os.uname().machine`
  (`"<board> with <mcu>"`; a P4 board name can mention its C6 coprocessor).
  `pinned` (threads run off the loop's core) is always true except on esp32,
  where it needs the `mpexec` marker in `machine` from `firmware/esp32/`.
  Stock esp32 keeps threads on the loop's core, so a GIL-off build without
  the marker reads as `timesliced`. `firmware` is `mpexec` when `machine`
  has the marker (`, mpexec` after the MCU name on rp2 and esp32, so
  `machine` is stock plus the marker; esp32 builds up to `.2` had
  `mpexec parallel` in the board name instead),
  otherwise `stock` for a release tag or nightly in `os.uname().version`
  and `custom` for any other `git describe` (`-dirty`, a bare hash).
  Verified on a Pico 2 W (1.28), a Pico RP2040 (1.27) and an Olimex
  ESP32-P4-DevKit (1.29 `PRE_REV3`, no C6), the ESP32 target
  (`docs/todos/hardware-verification.md`, `docs/todos/esp32-pinned-core.md`).
- `workqueue.py` — `WorkQueue`: single consumer, two FIFOs (urgent drained
  first). The worker *blocks* on a lock when the queue is empty (no polling).
  `_waiting` makes `put()` release `_avail` only when it's held, because
  releasing an unlocked lock raises on MicroPython. `remove()` takes an item
  back under the same mutex `get()` pops under, so a cancel and the worker
  can't both get a job.
- `job.py` — `Job`: plain or generator function. `run()` (thread side) drains
  a generator to its `return` value; `run_cooperative(slice_ms)` (loop side)
  `await asyncio.sleep(0)`s at the job's yields once `slice_ms` has passed.
  `run()` catches `BaseException`, so a `SystemExit` reaches the awaiter instead
  of ending the worker. `cancel()` unqueues a pending job (via the backend's
  `remove`) or sets `_stop`, which a running generator job checks at each
  `yield`. The worker stamps `started_ms`/`ended_ms` (`wait_ms`, `run_ms`)
  before the hand-off. `_finish()` calls the executor's `_on_done`, which keeps
  the `max_jobs` count and `stats()`. Coroutine jobs are rejected on CPython. On MicroPython they're
  indistinguishable from generators, so don't pass them. Results are read via
  `await job.wait()`. `Job` deliberately has no `__await__`, because that can't
  be written portably across the two runtimes.
- `backends.py` — `ThreadBackend`: one worker thread (core 1 on rp2) fed by
  the `WorkQueue`. Finished jobs go onto a lock-guarded done-list plus one
  `ThreadSafeFlag`. A pump task on the loop resolves each job's `asyncio.Event`,
  so the worker never touches loop-owned objects. With `pump_ms` set, the
  pump instead checks the done-list on that timer while jobs are outstanding,
  and parks on a loop-side `asyncio.Event` that `submit()` sets when none are,
  so nothing of mpexec's sits in asyncio's poll set. `stop()` queues a sentinel:
  queued jobs still run, and the thread exits (freeing core 1).
  `InlineBackend` runs jobs one at a time in a loop task. Both backends take
  `submit(job, urgent)` and `remove(job)`.
- `executor.py` — `Executor(backend="auto"|"thread"|"inline", caps=None,
  allow_timesliced=True, slice_ms=10, pump_ms="auto", stack_size="auto",
  max_jobs=None)`. `submit()`/`submit_urgent()` raise `QueueFull` at
  `max_jobs` (jobs queued or running); `run()`/`run_urgent()` wait for room.
  `start()` must be called inside the running loop (or use `async with`).
  `submit()` returns a `Job`; `await run()` returns the result. `caps=`
  injects a fake board for tests. `pump_ms="auto"` uses the timer pump
  (`RP2350_PUMP_MS`, 5 ms) when `caps.flag_spins` (rp2 with RP2350 in
  `os.uname().machine`, kept in `caps.machine`): there, with a socket open,
  the loop's poll spins through a `ThreadSafeFlag`'s Python ioctl ~50k times
  a second and slows core 1 up to 2.7× (`docs/todos/hardware-verification.md`).
  `stack_size="auto"` starts the worker with `WORKER_STACK_SIZE` (16 KB) on
  MicroPython, whose own ~4 KB allows only 7–9 levels of recursion on rp2,
  and keeps CPython's default (it refuses under 32 KB). It's decided on the
  runtime, not `caps`, so a fake rp2 on CPython still works
  (`docs/todos/rp2-core1-hazards.md`).

Constraints that shape the design:

- **rp2 allows exactly one extra thread.** One `ThreadBackend` per board at a
  time, and nothing else may be using core 1.
- **No GIL on rp2.** Only the `Job` crosses cores, written before the done-list
  hand-off and read after it. Jobs should be bytes in, bytes out, and not touch
  hardware, sockets (WIZnet stays on core 0) or flash.
  `docs/todos/rp2-core1-hazards.md`.

## Commands

```shell
python tests/run_tests.py        # discovers tests/**/*Test.py
python tests/run_tests.py -v
python src/main.py               # desktop demo
./deploy.py [-d /dev/ttyACM0] [--dry-run] [--run]   # mpremote copy of src/
python tests/run_adhoc.py --list                    # the on-device tests
python tests/run_adhoc.py -d /dev/ttyACM0 [--log] NAME [ARGS...]
mpfreezer build firmware/rp2/RPI_PICO2_W.yaml          # a firmware image (podman)
```

`deploy.py` is intentionally minimal (skips `__pycache__/`, `*.md`), and it
copies the demo `main.py`. For tests use `tests/run_adhoc.py`: it syncs
`/lib/mpexec` by sha256 (deleting stale files), clears old script copies and
the demo `main.py` from the board's root, then runs the script the way it
needs (plain `mpremote run`, `main(*ARGS)`, its `-host.py` driver with
`-d PORT`, or the board script plus a host driver on its `IP` line). A board
script with a `main()` must not call it at import (guard it with
`if __name__ == "__main__":`). Its helpers are unit tested in
`tests/RunAdhocTest.py`.

`run_adhoc` runs mpremote through `tests/mpremote_drain.py`, which reads the
port until the board is quiet before closing it. On the D1 mini's CP2102,
more than 130 bytes arriving at a closed port (the mpexec build's banner
after mpremote's final Ctrl-B) make the link replay old data on the next
open (`docs/todos/esp32-repl-hang.md`).

Host-side scripts take their arguments with click (in `requirements.in`), not
argparse. `run_adhoc` treats a `-host.py` with a `click.option("-d", ...)`
as a driver that talks to the board over serial. Any other `-host.py` takes
the board's IP as its first argument.

## Releasing

mpexec is on PyPI so the Outhouse Framework can pin a version. The wheel
holds only `src/lib/mpexec/` (installed as `mpexec/`), and the sdist adds
`README.md`, `LICENSE`, `pyproject.toml` and hatchling's `.gitignore`;
`tests/PackageTest.py` builds both and fails on anything else. The version
lives in one place, `__version__` in `src/lib/mpexec/__init__.py`.

To release: bump `__version__`, commit, then push a tag that is the version
number (`git tag 0.1.0 && git push origin 0.1.0`). `.github/workflows/publish.yml`
checks the tag against `__version__`, runs the tests, builds, and uploads
through PyPI's trusted publishing (no token; the PyPI project lists
`the-outhouse/mpexec`, `publish.yml` and the `pypi` environment). A version
can't be uploaded twice, so a bad release needs a new number.
