# Fast repro for the no-GIL soak crash (docs/todos/esp32-long-soak.md, "First
# crash"): can a collection on one core free objects that the other core holds
# only in registers, or in stack it hasn't spilled yet, mid dict-resize?
#
# The worker builds many small dicts with fresh str keys and checks every key
# and value back. The main thread collects back to back, plus a little
# allocation so freed blocks are reused (and zeroed) quickly.
#
#   mode "rehash":  d = {} and insert, so each dict resizes ~8 times
#                   (mp_map_rehash, where old_table is held only in a local).
#   mode "fixed":   d = dict.fromkeys(keys), which allocates exactly len(keys)
#                   slots, then the values are stored: the same keys and
#                   stores, with no resize at all. The control.
#   mode "churn":   the soak's churn job (the one that crashed), checked. The
#                   main thread allocates against a ~160 KB live set with a
#                   small gc.threshold(), so collections come from automatic
#                   GC and the worker keeps running between them. Most
#                   collections then find the worker spinning on the GC lock.
#
#   mpremote cp tests/ad-hoc/gc-race.py :gc_race.py + exec "import gc_race; gc_race.main('churn', 120)"   # the repro
#   mpremote run tests/ad-hoc/gc-race.py                    # rehash, 120 s
#   mpremote cp tests/ad-hoc/gc-race.py :gc_race.py + exec "import gc_race; gc_race.main('fixed', 120)"
#
# A panic (Guru Meditation / HardFault) is the expected failure. A wrong key
# or value, or an exception, counts as an error. All state is local or passed
# in: no globals are added while the worker runs.
import _thread, time, gc

N_KEYS = 24
THRESHOLD = 32 * 1024   # churn mode: auto-collect every 32 KB allocated


def main(mode="rehash", seconds=120, live_n=1000):
    # live_n: churn mode's live set (~180 KB at 1000; use 250 on a ~160 KB heap).
    def build_rehash(seed, n):
        d = {}
        for i in range(n):
            d["r%d_%d" % (seed, i)] = i
        return d

    def build_fixed(seed, n):
        d = dict.fromkeys(["r%d_%d" % (seed, i) for i in range(n)])
        for i in range(n):
            d["r%d_%d" % (seed, i)] = i
        return d

    def check(d, seed, n):
        if len(d) != n:
            return "len %d" % len(d)
        for k, v in d.items():
            if type(k) is not str or type(v) is not int or k != "r%d_%d" % (seed, v):
                return "bad item %r=%r" % (k, v)
        return None

    def build_churn(seed, n):
        d = {}
        for i in range(200):
            d["k%d_%d" % (seed, i)] = [i, bytes(16 + i % 32), str(i * seed)]
        return d

    def check_churn(d, seed, n):
        if len(d) != 200:
            return "len %d" % len(d)
        for k, v in d.items():
            i = v[0]
            if (type(k) is not str or k != "k%d_%d" % (seed, i) or len(v[1]) != 16 + i % 32
                    or v[2] != str(i * seed)):
                return "bad item %r=%r" % (k, v)
        return None

    build = {"rehash": build_rehash, "fixed": build_fixed, "churn": build_churn}[mode]
    if mode == "churn":
        check = check_churn
    stop = [False]
    stats = {"iters": 0, "errors": 0, "first": None, "done": False}

    def worker(build, check, stop, stats):
        n = 0
        try:
            while not stop[0]:
                seed = (n & 0xFFF) + 1
                bad = check(build(seed, N_KEYS), seed, N_KEYS)
                if bad:
                    stats["errors"] += 1
                    if stats["first"] is None:
                        stats["first"] = "iter %d: %s" % (n, bad)
                n += 1
                stats["iters"] = n
        except Exception as e:
            stats["errors"] += 1
            stats["first"] = "exception %r" % (e,)
        stats["done"] = True

    print("gc-race mode=%s seconds=%d" % (mode, seconds))
    live = [bytearray(64 + (i * 37) % 192) for i in range(live_n)] if mode == "churn" else None
    if mode == "churn":
        gc.threshold(THRESHOLD)
    _thread.start_new_thread(worker, (build, check, stop, stats))
    t0 = last = time.ticks_ms()
    collects = 0
    try:
        while time.ticks_diff(time.ticks_ms(), t0) < seconds * 1000 and not stats["done"]:
            if mode == "churn":
                for _ in range(20):
                    live[(collects * 7919) % live_n] = bytearray(64 + collects % 192)
                    junk = {"a": [collects, str(collects)], "b": "x" * (collects % 50)}
                    collects += 1   # here: loop iterations, not collections
            else:
                junk = [bytes(16 + i % 48) for i in range(40)]
                gc.collect()
                collects += 1
            if time.ticks_diff(time.ticks_ms(), last) >= 10000:
                last = time.ticks_ms()
                print("t=%3ds worker=%d errors=%d collects=%d" % (
                    time.ticks_diff(last, t0) // 1000, stats["iters"], stats["errors"], collects))
    finally:
        stop[0] = True
        while not stats["done"]:
            time.sleep_ms(10)
        if mode == "churn":
            gc.threshold(-1)
    print("RESULT mode=%s iters=%d errors=%d collects=%d first=%s" % (
        mode, stats["iters"], stats["errors"], collects, stats["first"]))


if __name__ == "__main__":
    main()
