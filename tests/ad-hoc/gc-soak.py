# Cross-core GC soak. All state is local or passed in: no globals are added
# while the worker runs (concurrent dict resize is unsafe without a GIL).
import _thread, time, gc, sys

def main(SECONDS):
    def churn(seed):
        d = {}
        for i in range(200):
            d["k%d_%d" % (seed, i)] = [i, bytes(16 + i % 32), str(i * seed)]
        s = 0
        for k, v in d.items():
            s += v[0] + len(v[1]) + int(v[2]) // seed
        return s

    EXP = {}
    for s in range(1, 8):
        EXP[s] = sum(i + 16 + i % 32 + (i * s) // s for i in range(200))

    stop = [False]
    stats = {"w_iters": 0, "w_errors": 0, "w_done": False, "w_exc": None}

    def worker(churn, EXP, stop, stats):
        n = 0
        try:
            while not stop[0]:
                seed = n % 7 + 1
                if churn(seed) != EXP[seed]:
                    stats["w_errors"] += 1
                n += 1
        except Exception as e:
            stats["w_exc"] = repr(e)
        stats["w_iters"] = n
        stats["w_done"] = True

    keep = [bytearray(16) for _ in range(4000)]
    _thread.start_new_thread(worker, (churn, EXP, stop, stats))
    t0 = time.ticks_ms(); n = 0; errors = 0; last = t0; exc = None
    try:
        while time.ticks_diff(time.ticks_ms(), t0) < SECONDS * 1000:
            seed = n % 7 + 1
            if churn(seed) != EXP[seed]:
                errors += 1
            keep[n % len(keep)] = bytearray(16 + n % 8)
            n += 1
            if time.ticks_diff(time.ticks_ms(), last) > 30000:
                last = time.ticks_ms()
                print("t=%3ds main=%d errs=%d worker_alive=%s mem_free=%d" % (
                    time.ticks_diff(last, t0) // 1000, n, errors, not stats["w_done"], gc.mem_free()))
    except Exception as e:
        exc = repr(e)
    stop[0] = True
    while not stats["w_done"]:
        time.sleep_ms(10)
    print("main  : iters=%d errors=%d exc=%s" % (n, errors, exc))
    print("worker:", stats)

if __name__ == "__main__":
    main(180)
