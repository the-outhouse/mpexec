# Repro for split-heap growth racing a second allocating thread (no-GIL
# builds). The esp32 heap starts at ~64 KB and MICROPY_GC_SPLIT_HEAP_AUTO adds
# areas as it fills. In gc_alloc() that path runs gc_try_add_heap() and then
# searches and marks the allocation table without the GC lock, and finally
# unlocks a lock it may not hold -- releasing it under another allocating
# thread. Two threads hand out the same block. See
# docs/todos/esp32-long-soak.md ("Start-up crash").
#
# Both threads grow their own live set of distinct objects to ~LIVE bytes,
# forcing the heap to grow repeatedly while both allocate, then check every
# object. Run it from a fresh soft reset so the heap starts small:
#
#   mpremote soft-reset run tests/ad-hoc/grow-race.py
import _thread, time, gc

LIVE = 6 * 1024 * 1024   # per thread


def main():
    def build(tag, n_bytes):
        live = []
        made = 0
        i = 0
        while made < n_bytes:
            s = "%s%d_%d" % (tag, i, i * 7)
            b = bytes((i + j) & 0xFF for j in range(24))
            live.append((i, s, b))
            made += 64 + len(s)
            i += 1
        return live

    def check(tag, live):
        bad = 0
        for i, s, b in live:
            if s != "%s%d_%d" % (tag, i, i * 7) or b != bytes((i + j) & 0xFF for j in range(24)):
                bad += 1
        return bad

    res = {"done": False, "bad": None, "n": 0, "exc": None}

    def worker(build, check, res):
        try:
            live = build("w", LIVE)
            res["n"] = len(live)
            res["bad"] = check("w", live)
        except Exception as e:
            res["exc"] = repr(e)
        res["done"] = True

    t0 = time.ticks_ms()
    _thread.start_new_thread(worker, (build, check, res))
    mine = build("m", LIVE)
    bad = check("m", mine)
    while not res["done"]:
        time.sleep_ms(10)
    print("GROW main_n=%d main_bad=%d worker_n=%d worker_bad=%s exc=%s ms=%d" % (
        len(mine), bad, res["n"], res["bad"], res["exc"], time.ticks_diff(time.ticks_ms(), t0)))


if __name__ == "__main__":
    main()
