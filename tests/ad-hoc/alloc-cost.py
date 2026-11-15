# Single-thread cost of allocation: the halves of parallel-check.py plus two
# other allocating loops, 3 runs each after a gc.collect(). Compare builds
# (stock, no-GIL) on the same board; see docs/todos/esp32-gc-lock.md.
import time, sys, os, gc

def noalloc(n):
    x = 0
    for i in range(n):
        x = (x + i) & 0xFFFF
    return x

def alloc(n):
    x = 0
    for i in range(n):
        b = bytes(8)
        x = (x + len(b)) & 0xFFFF
    return x

def bignum(n):
    x = 1
    for i in range(n):
        x = x * 3 + i
        if x > 1 << 256:
            x >>= 200
    return x

def lists(n):
    for i in range(n):
        l = [i, i, i]
        l.append(i)
    return l

print(os.uname().machine, sys.implementation._thread)
for name, f, n in (("noalloc", noalloc, 300000), ("alloc", alloc, 100000),
                   ("bignum", bignum, 100000), ("lists", lists, 100000)):
    r = []
    for _ in range(3):
        gc.collect()
        t = time.ticks_ms(); f(n); r.append(time.ticks_diff(time.ticks_ms(), t))
    print("%-8s %s ms" % (name, r))
