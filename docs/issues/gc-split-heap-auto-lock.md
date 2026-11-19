# py/gc: heap growth runs unlocked, then releases a lock it doesn't hold

**Status:** fixed upstream, not by us. It was
[micropython#19918](https://github.com/micropython/micropython/pull/19918),
merged 2026-11-18 as `578d35d4`, and will be in the first nightly after
v1.30.0-preview.298 (2026-11-17), which doesn't have it, and in v1.30.0.
Nothing to file.

## The bug

With `MICROPY_GC_SPLIT_HEAP_AUTO` (esp32), the heap starts small and grows on
demand. When `gc_alloc()` finds no room even after a collection, it:

1. calls `GC_EXIT()`,
2. calls `gc_try_add_heap()`, which walks and extends the area list,
3. `continue`s, searching and marking the allocation table,
4. and on success calls `GC_EXIT()` again.

Steps 2 and 3 run without the GC lock, and step 4 releases a lock this
thread no longer holds. If the other core holds it at that moment, the stray
release frees it under that core. Both cores can then take the same block,
and two live objects overlap. On the patched ESP32-P4 that showed up as a
Guru Meditation panic (a NULL read out of a tuple that had just been built)
or as corrupted dict entries, in 2 of 7 soak starts, always within ~200 ms of
starting while the heap was growing.

The GC lock is only real with threads and no GIL. Stock esp32 has a GIL, rp2
(no GIL) doesn't use split-heap-auto, and webassembly has no threads. So no
stock build was affected, only builds like mpexec's no-GIL `mpexec parallel`
firmware. The full story is in
[../todos/esp32-long-soak.md](../todos/esp32-long-soak.md#start-up-crash-unlocked-heap-growth-2026-11-16).

## What it means here

- `firmware/esp32/mpexec-parallel.patch` carries its own fix, which is
  equivalent to the upstream one. Both keep the GC lock held from the failed
  search through `gc_try_add_heap()` and the retried search, and release it
  only on the paths that leave the loop.
- **When the patch is rebased onto a version with `578d35d4`** (v1.30.0, or a
  nightly after 2026-11-17), drop the patch's `gc_alloc()` hunk, because it
  will conflict with the upstream code. Then rerun `tests/ad-hoc/grow-race.py`
  on the P4 to confirm the upstream fix holds under the no-GIL build. Before
  the fix, 3 of 6 runs failed; with ours, 8 of 8 ran clean.
