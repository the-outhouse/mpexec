# Parallel speed-up for an allocation-free job and an allocating one.
import _thread, time, sys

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

def measure(name, f, n):
    t = time.ticks_ms(); f(n); alone = time.ticks_diff(time.ticks_ms(), t)
    done = []
    def worker():
        t = time.ticks_ms(); f(n); done.append(time.ticks_diff(time.ticks_ms(), t))
    t = time.ticks_ms()
    _thread.start_new_thread(worker, ())
    f(n)
    while not done:
        time.sleep_ms(1)
    both = time.ticks_diff(time.ticks_ms(), t)
    print("%-8s alone %5d ms   two at once %5d ms wall   speed-up %.2fx" % (name, alone, both, 2 * alone / both))

print(sys.implementation._build, sys.implementation._thread)
measure("noalloc", noalloc, 300000)
measure("alloc", alloc, 100000)
