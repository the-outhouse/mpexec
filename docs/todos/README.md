# Todos

Sketches for work not yet done, one file per idea, each opening with a
**Status:** line. When one lands, mark it DONE with the date (its decisions
become the record), or fold the useful background into `docs/notes/`.

Work on the Outhouse Framework's side (using mpexec there) is out of scope
here and lives in its own todos, e.g. its `docs/todos/mpexec-integration.md`.

## Current sketches

- [hardware-verification.md](hardware-verification.md) — run
  `tests/ad-hoc/probe-caps.py` and `src/main.py` on each board and confirm what
  `caps.py` assumes (the `sys.implementation._thread` values, core counts, the
  worker really being on core 1). DONE 2026-11-25, all matching: Pico 2 W,
  Pico (RP2040), W6100-EVB-Pico2, W5500-EVB-Pico-PoE, ESP32-P4 (no C6),
  ESP32-C5 and a classic ESP32 (D1 mini).
- [rp2-core1-hazards.md](rp2-core1-hazards.md) — what is and isn't safe to do
  from a job on core 1. Measured 2026-11-25 on the Pico 2 W and RP2040:
  globals racing dict resizes, flash writes pausing the other core, dead IRQs
  registered from core 1, unlocked peripherals. Fixed in mpexec: the worker's
  4 KB stack (now 16 KB) and `SystemExit` killing the worker. DONE 2026-11-25:
  the rules are in the README.
- [scheduling-policy.md](scheduling-policy.md) — DONE 2026-11-26: beyond one
  FIFO lane. `job.cancel()`, `Executor(max_jobs=)` with `QueueFull`,
  `submit_urgent()`, and per-job and executor stats, checked across cores on
  the Pico 2 W and RP2040. Core 0 helping out and per-job affinity were
  decided against (a second inline `Executor` is the loop lane).
- [esp32-pinned-core.md](esp32-pinned-core.md) — custom esp32 firmware (worker
  pinned to the other core, GIL off) so Python runs on both cores. Running on
  an Olimex ESP32-P4-DevKit: 1.99× on allocation-free jobs, 1.91× on
  allocating ones. DONE 2026-11-25: **go** (2026-11-18) as opt-in
  experimental firmware, with the `caps.py` marker.
- [esp32-long-soak.md](esp32-long-soak.md) — DONE 2026-11-18, **go**: the
  go/no-go soak for the no-GIL P4 build. The shakedown found two crashes, each
  with a repro and a fix in the fork's `esp32-mpexec-parallel` branch: the collector scanning a running core
  (fixed with cooperative stop-the-world safepoints), and an upstream
  `gc_alloc()` bug where heap growth runs unlocked. On the fixed build a 10 h
  overnight run and 20 resets under traffic were clean. Against stock: about 17× the
  jobs, more echo throughput, and about 1/20 the late heartbeat ticks.
- [esp32-gc-lock.md](esp32-gc-lock.md) — DONE 2026-11-15: the no-GIL
  firmware's GC lock is now a spinning CAS lock like rp2's, replacing a
  FreeRTOS recursive mutex. Allocation dropped from 2–3× stock to ~1.1×.
- [esp32-repl-hang.md](esp32-repl-hang.md) — DONE 2026-11-27 for mpexec's
  tools. The D1 mini's CP2102 link (or Linux's `cp210x`) replays data at
  ~600 KB/s when more than 130 bytes arrive while the port is closed, and
  mpexec's longer friendly banner (135 bytes, stock 109) arrives just after
  mpremote closes it. Not a firmware bug. `run_adhoc` now drains the port
  before closing (`tests/mpremote_drain.py`), and from `.3` the esp32
  builds keep the stock board name with `, mpexec` after the MCU, as rp2
  does (126 bytes). Still open: chip or driver, an upstream report, and a
  `.3` run on the D1 mini.
- [tooling.md](tooling.md) — DONE 2026-11-26: stale-file pruning is in
  `tests/run_adhoc.py`, which syncs `/lib/mpexec` by sha256 and clears old
  script copies before each on-device test. `--mpy` and freezing aren't
  needed here.
