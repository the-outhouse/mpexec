# Why is the handshake crypto slower on the worker than on the loop?
#
# Times sensor-node.py's job (an Ed25519 cert verify plus an X25519 key
# exchange) under different loads on the loop's core, to separate the
# candidate causes:
#   - the other core simply running Python (shared flash cache / bus),
#   - the other core allocating (the GC lock, and collections it triggers),
#   - mpexec's own hand-off,
#   - the asyncio loop and the network on the loop's core.
#
# Needs what sensor-node-host.py deploys: /lib/crypto (.mpy) and /node.json.
#   mpremote connect PORT cp tests/ad-hoc/crypto-bench.py :crypto_bench.py \
#       + exec "import crypto_bench; crypto_bench.main()"
# main(reps=3, cases=None, net=False): cases is a list of names from CASES.
import gc, json, time

try:
    import _thread
except ImportError:
    _thread = None

from binascii import unhexlify
from crypto import cert as _cert, derive as _derive
from crypto import ed25519, sha512  # noqa: F401  (imported on the main core)


def load():
    with open("/node.json") as f:
        cfg = json.load(f)
    # The node's own cert is CA-signed, so verifying it costs the same as a
    # peer's, and an ECDH with its own public key costs the same as with a peer's.
    return cfg["cert"], cfg["trust_key"], unhexlify(cfg["priv"])   # trust key stays hex, as in sensor-node.py


def job(c, trust, priv):
    assert _cert.verify_cert(c, trust)
    return _derive.derive_pairwise_key(priv, unhexlify(c["pub"]), c["board_id"], "bench-peer")


# ---- what the main core does while the worker runs the job ----

def load_sleep(stop):
    while not stop[0]:
        time.sleep_ms(5)


def load_spin(stop):           # Python, no allocation
    n = 0
    while not stop[0]:
        for i in range(200):
            n += i


def load_alloc(stop):          # Python, allocating like a busy loop
    while not stop[0]:
        for i in range(50):
            b = bytearray(64)
            s = [i, i + 1, b]
        del b, s


LIVE = []


def load_alloc_live(stop):     # the same, with ~60 KB of small objects kept live
    LIVE[:] = [[i, str(i)] for i in range(2000)]
    try:
        load_alloc(stop)
    finally:
        LIVE[:] = []


def load_collect(stop):        # collections back to back: the worst case for a shared GC
    while not stop[0]:
        gc.collect()


def thread_case(load_fn, args):
    """The job on a raw _thread (core 1 on rp2), the load on this core."""
    res, stop = [], [False]
    lock = _thread.allocate_lock()
    lock.acquire()

    def worker():
        t = time.ticks_ms()
        job(*args)
        res.append(time.ticks_diff(time.ticks_ms(), t))
        stop[0] = True
        lock.release()

    _thread.start_new_thread(worker, ())
    load_fn(stop)
    lock.acquire()
    return res[0]


def blocking_case(args):
    t = time.ticks_ms()
    job(*args)
    return time.ticks_diff(time.ticks_ms(), t)


def mpexec_case(args, heartbeat, busy=False, servers=0):
    from mpexec import Executor
    from mpexec.compat import asyncio
    out = {}

    async def hb(stop):
        while not stop[0]:
            await asyncio.sleep_ms(heartbeat)
            if busy:                      # what sensor-node's loop does per tick: a small dict to JSON
                json.dumps({"topic": "sensor.temp", "seq": 1, "value": 20.0})

    async def run():
        stop = [False]
        tasks = [asyncio.create_task(hb(stop))] if heartbeat else []
        # Listening sockets the loop has to poll, as sensor-node's has (its
        # listener plus its links), with nobody connecting.
        srv = []
        for i in range(servers):
            srv.append(await asyncio.start_server(lambda r, w: None, "0.0.0.0", 7600 + i))
        async with Executor() as ex:
            t = time.ticks_ms()
            await ex.run(job, *args)
            out["ms"] = time.ticks_diff(time.ticks_ms(), t)
        stop[0] = True
        for t in tasks:
            await t
        for v in srv:
            v.close()
            await v.wait_closed()

    asyncio.new_event_loop()
    asyncio.run(run())
    return out["ms"]


def lan_up():
    import network
    nic = (getattr(network, "WIZNET6K", None) or network.WIZNET5K)()   # W6100 or W5500 EVB-Pico
    nic.active(True)
    nic.ipconfig(dhcp4=True)
    for _ in range(100):
        if nic.isconnected() and nic.ipconfig("addr4")[0] != "0.0.0.0":
            return nic.ipconfig("addr4")[0]
        time.sleep_ms(100)
    return None


CASES = {
    "blocking": lambda a: blocking_case(a),
    "thread-sleep": lambda a: thread_case(load_sleep, a),
    "thread-spin": lambda a: thread_case(load_spin, a),
    "thread-alloc": lambda a: thread_case(load_alloc, a),
    "thread-alloc-live": lambda a: thread_case(load_alloc_live, a),
    "thread-collect": lambda a: thread_case(load_collect, a),
    "mpexec-idle": lambda a: mpexec_case(a, 0),
    "mpexec-hb5": lambda a: mpexec_case(a, 5),
    "mpexec-busy": lambda a: mpexec_case(a, 5, True),
    "mpexec-listen1": lambda a: mpexec_case(a, 5, servers=1),
    "mpexec-listen4": lambda a: mpexec_case(a, 5, servers=4),
}


def main(reps=3, cases=None, net=False):
    args = load()
    if net:
        print("ip", lan_up())
    gc.collect()
    print("mem_free", gc.mem_free())
    job(*args)                            # warm up: imports, qstrs, caches
    for name in cases or list(CASES):
        times = []
        for _ in range(reps):
            gc.collect()
            times.append(CASES[name](args))
        print("BENCH %-17s %s  mean %d ms" % (name, times, sum(times) // len(times)))
