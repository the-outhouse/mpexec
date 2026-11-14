# Verify the capability table on real boards

**Status:** not started (captured 2026-11-14)
**Area:** `src/lib/mpexec/caps.py`, `tests/ad-hoc/probe-caps.py`, `src/main.py`

`caps.py` encodes what the port sources say. None of it has been run on
hardware yet. For each board, deploy (`./deploy.py`) then:

```shell
mpremote run tests/ad-hoc/probe-caps.py   # raw facts + which core the worker is on
mpremote run src/main.py                  # loop lag per backend under a CPU job
```

Paste the output below and correct `caps.py` wherever it disagrees.

| | Pico 2 (RP2350) | Pico (RP2040) | d1mini (ESP32) | single-core ESP32 (C3/C6) |
|---|---|---|---|---|
| Firmware | | | | |
| `sys.implementation._thread` | expect `"unsafe"` | expect `"unsafe"` | expect `"GIL"` | expect `"GIL"` |
| `ThreadSafeFlag` present | | | | |
| `probe()` threading | expect parallel | expect parallel | expect timesliced | expect timesliced |
| worker core (SIO CPUID) | expect 1 | expect 1 | n/a | n/a |
| main.py worst lag: inline gen / thread / inline blocking | | | | |

## Questions the run should answer

- Is `sys.implementation._thread` really there (MicroPython ≥ 1.21), and are
  the values exactly `"GIL"` / `"unsafe"`? If not, `_gil()` falls back on
  `sys.platform` — check that fallback is right too.
- Does the WIZnet 1.27 build of the Pico 2 firmware include `_thread`?
- On esp32, does a CPU-bound thread job really leave the loop responsive (GIL
  hand-over every few bytecodes), or does FreeRTOS scheduling starve it? This
  is what justifies `allow_timesliced=True` as the default.
- On rp2, how much does a `gc.collect()` on one core stall the other? Measure
  with an allocation-heavy job against an allocation-free one.
- Default thread stack size: is it enough for a recursive or deep job, and
  should `ThreadBackend` call `_thread.stack_size()` explicitly?
