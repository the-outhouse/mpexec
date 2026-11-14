# Deploy / freeze tooling

**Status:** idea (captured 2026-11-14)
**Area:** `deploy.py`

`deploy.py` here is deliberately minimal: it walks `src/`, skips `__pycache__`
and `*.md`, makes the dirs and `mpremote fs cp`s each file. The Outhouse
Framework's `tools/deploy/` does much more (per-board config matching, keys, stale-file
pruning, `--minify`, `--mpy` with an ABI check and shadowing-source removal),
and `tools/freeze/` builds frozen firmware.

Borrow pieces when they're needed:

- **`--mpy`**, once the package grows: precompiled bytecode removes the
  import-time parse cost. Carry over the three rules that are load-bearing over
  there: delete the shadowing `.py`, check the mpy ABI first, and pass `-s` so
  the compile is deterministic.
- **Stale pruning**, once modules get renamed or removed.
- **Freeze**, for the esp32 pinned-core firmware
  ([esp32-pinned-core.md](esp32-pinned-core.md)), or to put `mpexec` in flash
  on a heap-tight board.

There are no per-board configs, keys or secrets here; mpexec is a library plus
a demo, so that machinery shouldn't be copied wholesale.
