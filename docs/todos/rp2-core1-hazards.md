# What a job may safely do on rp2's core 1

**Status:** idea (captured 2026-11-14)
**Area:** `src/lib/mpexec/backends.py` (`ThreadBackend`), user docs
**Prereq:** [hardware-verification.md](hardware-verification.md)

rp2 runs the worker with no GIL, which is the point, but also the risk. Known
or suspected hazards (all to confirm on hardware):

- **Shared heap and GC.** *Measured on the Pico 2 W*
  ([hardware-verification.md](hardware-verification.md)): a collection on
  either core blocks only the other core's *allocations*, not its execution.
  The asyncio loop allocates, though, so each collection an allocating job
  triggers stalls the loop for that collection's full length: ~5 ms with a
  small live heap, ~20 ms with ~167 KB live (RP2040: ~7 ms and ~31 ms). An allocation-free job costs the
  loop nothing. Hot paths should preallocate (`bytearray`, `memoryview`) and
  the best jobs are "bytes in, bytes out".
- **Shared mutable objects.** No GIL means a list or dict touched by both cores
  can be corrupted. Jobs should take arguments by value and return a fresh
  result. mpexec only shares the `Job` itself, written by the worker before the
  done-list hand-off and read by the loop after it.
- **Flash writes pause the other core.** Writing to the filesystem (logging,
  config) from either side briefly freezes both. Keep file I/O off core 1.
- **Peripherals.** Pin IRQs registered from core 1 are reportedly unsupported on
  the RP2350, and the WIZnet SPI socket stack isn't built for two-core use: all
  networking stays on core 0.
- **Exceptions on core 1** are caught and re-raised in the awaiter, but a hard
  fault there can take the whole board down, and Ctrl-C only interrupts core 0.

## Possible mpexec responses

- Document a "core-1-safe job" checklist in the README (start here).
- A debug mode that wraps the job in `gc.mem_free()` before/after and warns if
  it allocated more than N bytes.
- ~~Optionally run `gc.collect()` on core 0 just before handing a job over.~~
  Measured: it makes things worse, because it stalls the loop on every handoff.
  `gc.threshold()` helped only on the Pico 2 with a small live heap. On the
  RP2040 it didn't help at all, and on both boards it hurts badly with a
  large live heap, so mpexec shouldn't set it either. Details in
  [hardware-verification.md](hardware-verification.md).
