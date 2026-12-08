# Deploy / freeze tooling

**Status:** DONE 2026-11-26 (captured 2026-11-14). Stale-file pruning is in
`tests/run_adhoc.py`, which prepares the board before each on-device test.
`--mpy` and freezing aren't needed here.
**Area:** `deploy.py`, `tests/run_adhoc.py`

`deploy.py` here is deliberately minimal: it walks `src/`, skips `__pycache__`
and `*.md`, makes the dirs and `mpremote fs cp`s each file. The Outhouse
Framework's `tools/deploy/` does much more (per-board config matching, keys,
stale-file pruning, `--minify`, `--mpy`), and `tools/freeze/` builds frozen
firmware. There are no per-board configs, keys or secrets here; mpexec is a
library plus a demo, so that machinery shouldn't be copied wholesale.

- **Stale pruning:** in `tests/run_adhoc.py`, where the stale files actually
  build up. Before each run it lists `/lib/mpexec` and the board's root with
  sha256 hashes in one `exec`. It copies only library files that changed,
  deletes library files and directories no longer in `src/`, and deletes
  copies of ad-hoc scripts left in the root and a demo `/main.py`. The plan
  is pure functions, unit tested in `tests/RunAdhocTest.py`.
- **`--mpy`:** not needed. The package is small and imports quickly.
- **Freeze:** not needed here (decided 2026-11-18). The Outhouse Framework's
  freeze tool freezes mpexec along with the app that uses it, so the two
  always ship together. Its P4 build must start from the fork (since
  2026-12-08 a `v1.29.0-outhouse.N` release of `develop-1.29`) and keep the
  `, mpexec` marker in `MICROPY_HW_MCU_NAME`.
  That is the marker `caps.py` checks
  ([esp32-pinned-core.md](esp32-pinned-core.md#mpexec-side)); without it, the
  build reads as `timesliced`.
