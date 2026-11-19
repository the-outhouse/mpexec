# Long soak: mixed jobs through the real Executor, with loop-side load (a 5 ms
# heartbeat, a TCP echo server and heap churn), for as long as it is left
# running. See docs/todos/esp32-long-soak.md.
#
# Normally started by long-soak-host.py, which copies this file to the board
# as /long_soak.py and runs `import long_soak` from the REPL. Then it prints
# one `SOAK {json}` line a minute until Ctrl-C. It also runs on CPython
# (`python tests/ad-hoc/long-soak.py [--fast]`, Ethernet skipped), which is how
# the harness itself is tested.
#
# Jobs keep the bytes-in, bytes-out rule: all state is passed in, no globals
# are added while the worker runs, and nothing touches hardware or sockets.
import sys, gc

if sys.implementation.name != "micropython":
    import os
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src", "lib"))

import json
from mpexec import Executor, probe
from mpexec.compat import asyncio, ticks_ms, ticks_diff

try:
    import hashlib
except ImportError:
    hashlib = None

PORT = 7007
REPORT_MS = 60000
FLOOR_EVERY = 10          # reports; a gc.collect() first, then mem_free is the heap floor
RESTART_MS = 15 * 60000   # executor stop() + new start()
IN_FLIGHT = 2             # jobs kept outstanding, so the worker never waits on the loop
HEARTBEAT_MS = 5
HIST_BINS = 51            # lateness histogram, 1 ms bins; the last bin is >= 50 ms
LIVE_N = 1000             # ~160 KB live set on the loop, replaced piece by piece
QSTR_POOL = 2000          # distinct names the qstr job interns before it repeats.
                          # Run-time qstr pools aren't sorted, so every lookup (and every
                          # new str: mp_obj_new_str checks for an existing qstr) scans
                          # all of them. A 40000 pool cut the P4's echo by more than half.
QSTR_PER_JOB = 20
DIGEST_LEN = 65536
CHURN_N = 200             # dict entries per churn job
ECHO_READ = 4096

if "--fast" in getattr(sys, "argv", ()):   # CPython harness test: minutes, not hours
    REPORT_MS, RESTART_MS = 5000, 12000


def opts():
    # Set by long-soak-host.py --board-opts before `import long_soak`.
    # Read it as a bare name: MicroPython keeps names set on `builtins` in an
    # override dict that getattr(builtins, ...) doesn't see.
    try:
        return SOAK_OPTS or {}  # noqa: F821
    except NameError:
        return {}


OPTS = opts()

# Small heaps (rp2: ~450 KB free) get smaller sizes: qstrs are never freed,
# so the default pool alone would fill the heap. Recorded in SOAK-START.
_free = gc.mem_free() if hasattr(gc, "mem_free") else None
SMALL = OPTS.get("small", _free is not None and _free < 2 * 1024 * 1024)
if SMALL:
    LIVE_N = 250          # ~40 KB live set
    DIGEST_LEN = 8192
# Tiny heaps: an ESP32 without PSRAM has ~100 KB free once WiFi is up (the
# d1mini). The same jobs and loop load, scaled down; the host should send small
# echo payloads too (long-soak-host.py --payload 128 1024).
TINY = OPTS.get("tiny", _free is not None and _free < 200 * 1024)
if TINY:
    LIVE_N = 60           # ~10 KB live set
    DIGEST_LEN = 2048
    QSTR_POOL = 300
    CHURN_N = 50
    ECHO_READ = 1024


def mem_free():
    f = getattr(gc, "mem_free", None)
    return f() if f else None


def gc_stops():
    # Per core that started the collection: (n, wait_over_10ms, wait_max_us,
    # wait_sum_us, stop_max_us, stop_sum_us), reset on each read. Only the
    # mpexec parallel build has esp32.gc_stop_stats().
    try:
        import esp32
        return [list(c) for c in esp32.gc_stop_stats(True)]
    except (ImportError, AttributeError):
        return None


# ---- jobs (worker side). Each takes ints/bytes, returns an int or bytes. ----

def job_churn(seed):
    d = {}
    for i in range(CHURN_N):
        d["k%d_%d" % (seed, i)] = [i, bytes(16 + i % 32), str(i * seed)]
    s = 0
    for k, v in d.items():
        s += v[0] + len(v[1]) + int(v[2]) // seed
    return s


def job_noalloc(n):
    x = 0
    for i in range(n):
        x = (x + i * 7) & 0xFFFF
    return x


def job_bignum(n):
    x = 1
    for i in range(n):
        x = x * 3 + i
        if x > 1 << 256:
            x >>= 200
    return x


def job_digest(seed, base):
    # One long C call over 64 KB. `base` is shared but only ever read.
    h = hashlib.sha256(bytes((seed,)) * 16)
    h.update(base)
    return h.digest()


def job_qstr(start):
    names = ["q%d" % ((start + i) % QSTR_POOL) for i in range(QSTR_PER_JOB)]
    src = "\n".join("%s = %d" % (n, i) for i, n in enumerate(names))
    d = {}
    exec(src, d)
    return sum(d[n] for n in names)


def make_jobs():
    """(name, fn, args_for(n), expected(n)) for the rotation. The expected
    values are computed here, on the loop, before any worker starts."""
    base = bytes(range(256)) * (DIGEST_LEN // 256)
    churn_exp = {s: job_churn(s) for s in range(1, 8)}
    noalloc_exp = job_noalloc(20000)
    bignum_exp = job_bignum(3000)
    qstr_exp = sum(range(QSTR_PER_JOB))
    jobs = [
        ("churn", job_churn, lambda n: (n % 7 + 1,), lambda n: churn_exp[n % 7 + 1]),
        ("noalloc", job_noalloc, lambda n: (20000,), lambda n: noalloc_exp),
        ("bignum", job_bignum, lambda n: (3000,), lambda n: bignum_exp),
        ("qstr", job_qstr, lambda n: ((n * QSTR_PER_JOB) % QSTR_POOL,), lambda n: qstr_exp),
    ]
    if hashlib is not None:
        digest_exp = {s: job_digest(s, base) for s in range(1, 8)}
        jobs.append(("digest", job_digest, lambda n: (n % 7 + 1, base),
                     lambda n: digest_exp[n % 7 + 1]))
    return jobs


# ---- loop side ----

class Soak:
    def __init__(self):
        self.t0 = ticks_ms()
        self.jobs = make_jobs()
        kinds = OPTS.get("kinds")      # e.g. ["churn"]; [] runs no jobs at all
        if kinds is not None:
            self.jobs = [j for j in self.jobs if j[0] in kinds]
        self.done = {j[0]: 0 for j in self.jobs}
        self.errors = {j[0]: 0 for j in self.jobs}
        self.first_error = None
        self.loop_errors = 0
        self.first_loop_error = None
        self.seq = 0
        self.ex = None
        self.running = asyncio.Event()
        self.restarts = 0
        self.hist = [0] * HIST_BINS
        self.hb_worst = 0
        self.echo_bytes = 0
        self.conns_open = 0
        self.conns_total = 0
        self.reports = 0

    def error(self, kind, detail):
        if kind is None:
            self.loop_errors += 1
            if self.first_loop_error is None:
                self.first_loop_error = detail
        else:
            self.errors[kind] += 1
            if self.first_error is None:
                self.first_error = detail

    def loop_exception(self, loop, context):
        exc = context.get("exception")
        self.error(None, {"t": ticks_diff(ticks_ms(), self.t0),
                          "msg": str(context.get("message")), "exc": repr(exc)})

    async def slot(self):
        while True:
            await self.running.wait()
            n = self.seq
            self.seq += 1
            name, fn, args_for, expected = self.jobs[n % len(self.jobs)]
            cycle = n // len(self.jobs)
            try:
                got = await self.ex.submit(fn, *args_for(cycle)).wait()
            except Exception as e:
                self.error(name, {"t": ticks_diff(ticks_ms(), self.t0), "kind": name,
                                  "n": cycle, "exc": repr(e)})
                continue
            if got != expected(cycle):
                self.error(name, {"t": ticks_diff(ticks_ms(), self.t0), "kind": name,
                                  "n": cycle, "got": repr(got)[:80],
                                  "want": repr(expected(cycle))[:80]})
            else:
                self.done[name] += 1

    async def restarter(self):
        while True:
            await asyncio.sleep(RESTART_MS / 1000)
            self.running.clear()
            await self.ex.stop()        # queued jobs finish; the worker thread exits
            self.ex = Executor(backend="thread")
            self.ex.start()
            self.restarts += 1
            self.running.set()

    async def guard(self, name, fn):
        # A loop-side exception is counted, then the task starts over, so one
        # failure shows up in the report instead of ending the soak.
        while True:
            try:
                await fn()
            except Exception as e:
                self.error(None, {"t": ticks_diff(ticks_ms(), self.t0), "task": name,
                                  "exc": repr(e)})
                await asyncio.sleep(1)

    async def heartbeat(self):
        due = ticks_ms() + HEARTBEAT_MS
        while True:
            await asyncio.sleep(HEARTBEAT_MS / 1000)
            now = ticks_ms()
            late = ticks_diff(now, due)
            if late < 0:
                late = 0
            self.hist[late if late < HIST_BINS else HIST_BINS - 1] += 1
            if late > self.hb_worst:
                self.hb_worst = late
            due = now + HEARTBEAT_MS

    async def churn(self):
        # Garbage plus a live set that is replaced piece by piece, so the heap
        # stays at a realistic size and fragments over time.
        live = [bytearray(64 + (i * 37) % 192) for i in range(LIVE_N)]
        i = 0
        while True:
            for _ in range(20):
                live[(i * 7919) % LIVE_N] = bytearray(64 + (i * 37) % 192)
                junk = {"a": [i, str(i)], "b": "x" * (i % 50)}
                i += 1
            await asyncio.sleep(0.01)

    async def echo(self, reader, writer):
        self.conns_open += 1
        self.conns_total += 1
        try:
            while True:
                data = await reader.read(ECHO_READ)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
                self.echo_bytes += len(data)
        except OSError:
            pass   # a client reset; the host side decides whether that's an error
        finally:
            self.conns_open -= 1
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def reporter(self):
        while True:
            await asyncio.sleep(REPORT_MS / 1000)
            self.reports += 1
            r = {
                "ticks_ms": ticks_ms(),
                "up_s": ticks_diff(ticks_ms(), self.t0) // 1000,
                "done": self.done, "errors": self.errors, "first_error": self.first_error,
                "loop_errors": self.loop_errors, "first_loop_error": self.first_loop_error,
                "hb_worst": self.hb_worst, "hist": self.hist,
                "echo_bytes": self.echo_bytes, "conns_open": self.conns_open,
                "conns_total": self.conns_total, "restarts": self.restarts,
                "pending": self.ex.pending() if self.ex else None,
                "mem_free": mem_free(),
                "gc_stops": gc_stops(),
            }
            if self.reports % FLOOR_EVERY == 0:
                gc.collect()
                r["floor"] = mem_free()
            print("SOAK " + json.dumps(r))
            self.hist = [0] * HIST_BINS
            self.hb_worst = 0

    async def gc_probe(self):
        # mem_free() only rises when a collection frees something: print each
        # rise in the first 3 s, to see whether collections happen at start.
        last = mem_free()
        while ticks_diff(ticks_ms(), self.t0) < 3000:
            await asyncio.sleep(0.01)
            now = mem_free()
            if now is not None and last is not None and now > last + 1024:
                print("SOAK-GC t=%d freed=%d" % (ticks_diff(ticks_ms(), self.t0), now - last))
            last = now

    async def run(self, lan_ip):
        asyncio.get_event_loop().set_exception_handler(self.loop_exception)
        caps = probe()
        self.ex = Executor(backend="thread")
        self.ex.start()
        server = await asyncio.start_server(self.echo, "0.0.0.0", PORT)
        if OPTS.get("precollect", True):
            gc.collect()
        print("SOAK-START " + json.dumps({
            "ticks_ms": ticks_ms(), "threading": caps.threading, "cores": caps.cores,
            "platform": caps.platform, "machine": machine_name(), "ip": lan_ip,
            "port": PORT, "kinds": [j[0] for j in self.jobs], "floor": mem_free(),
            "opts": OPTS, "small": SMALL, "tiny": TINY}))
        self.t0 = ticks_ms()
        if OPTS.get("gc_probe"):
            asyncio.create_task(self.gc_probe())
        self.running.set()
        tasks = [asyncio.create_task(self.guard("slot", self.slot))
                 for _ in range(IN_FLIGHT if self.jobs else 0)]
        for name in ("restarter", "heartbeat", "churn", "reporter"):
            tasks.append(asyncio.create_task(self.guard(name, getattr(self, name))))
        try:
            await asyncio.gather(*tasks)
        finally:
            server.close()


def machine_name():
    try:
        import os
        return os.uname().machine
    except (ImportError, AttributeError):
        return sys.platform


def wifi_up(network, time):
    """WiFi, when the board has a /wifi.json ({"ssid": ..., "key": ...}).
    The host copies it there from ~/.config/mpexec/wifi.json (never the repo).
    Returns the address, None when it didn't connect, or False when there is
    no /wifi.json."""
    try:
        with open("/wifi.json") as f:
            cfg = json.load(f)
    except OSError:
        return False
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        wlan.connect(cfg["ssid"], cfg["key"])
    for _ in range(300):
        if wlan.isconnected() and wlan.ipconfig("addr4")[0] != "0.0.0.0":
            # Power save adds tens of ms of latency to every packet.
            try:
                wlan.config(pm=wlan.PM_NONE)
            except (AttributeError, ValueError):
                pass
            return wlan.ipconfig("addr4")[0]
        time.sleep_ms(100)
    return None


def lan_up():
    """The board's network: WiFi when /wifi.json exists, else Ethernet (the
    W6100-EVB-Pico2's W6100 or the Olimex ESP32-P4-DevKit's IP101 PHY; see
    docs/todos/hardware-verification.md). None when there is none."""
    try:
        import network, machine, time
    except ImportError:
        return "127.0.0.1"
    if hasattr(network, "WLAN"):
        ip = wifi_up(network, time)
        if ip is not False:
            return ip
    wiznet = getattr(network, "WIZNET6K", None) or getattr(network, "WIZNET5K", None)
    if wiznet:
        # W6100-EVB-Pico2 (WIZnet's build, WIZNET6K) and W5500-EVB-Pico
        # (micropython.org build, WIZNET5K): the default constructor knows
        # the board's SPI pins. DHCP; docs/todos/hardware-verification.md.
        # WIZnet's TOE builds (the chip's own TCP stack) have ifconfig only.
        nic = wiznet()
        nic.active(True)
        toe = not hasattr(nic, "ipconfig")
        if toe:
            nic.ifconfig("dhcp")
        else:
            nic.ipconfig(dhcp4=True)
        for _ in range(100):
            ip = nic.ifconfig()[0] if toe else nic.ipconfig("addr4")[0]
            if nic.isconnected() and ip != "0.0.0.0":
                return ip
            time.sleep_ms(100)
        return None
    if not hasattr(network, "LAN"):
        return None
    lan = network.LAN(mdc=machine.Pin(31), mdio=machine.Pin(52), power=machine.Pin(51),
                      phy_type=network.PHY_IP101, phy_addr=1,
                      ref_clk=machine.Pin(50), ref_clk_mode=machine.Pin.IN)
    lan.active(True)
    for _ in range(100):
        if lan.isconnected():
            return lan.ipconfig("addr4")[0]
        time.sleep_ms(100)
    return None


def main():
    ip = lan_up()
    # MicroPython's asyncio.run() keeps any tasks left in the queue by an
    # interrupted program (main.py's demo, say); a new loop drops them.
    if sys.implementation.name == "micropython":
        asyncio.new_event_loop()
    try:
        asyncio.run(Soak().run(ip))
    except KeyboardInterrupt:
        print("SOAK-STOP")


main()
