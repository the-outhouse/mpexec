#!/usr/bin/env python3
"""Drive tests/ad-hoc/long-soak.py on a board: serial log, echo traffic,
watchdogs and a summary. See docs/todos/esp32-long-soak.md.

    python tests/ad-hoc/long-soak-host.py --hours 1 --expect timesliced --label stock --elf none
    systemd-inhibit --what=sleep:idle python tests/ad-hoc/long-soak-host.py --hours 8 --expect parallel --label nogil
    python tests/ad-hoc/long-soak-host.py --local --minutes 2      # test the harness on CPython
    python tests/ad-hoc/long-soak-host.py -d /dev/ttyUSB0 --hours 1 --profile common --label d1mini-stock --elf none
                                    # the same load on every board, to compare them

Ctrl-C ends the run early and still writes the summary. Logs go to
tests/ad-hoc/soak-logs/<start>-<label>/: serial.log (every raw line, with a
host timestamp), events.log, summary.txt / summary.json, and for a board run
the firmware elf and git hashes it was started with.

The board needs mpexec deployed (./deploy.py) and Ethernet plugged in. This
script copies long-soak.py to the board as /long_soak.py and runs
`import long_soak` from the friendly REPL. After a crash it waits for the
reboot and starts the soak again, so an overnight run keeps going and counts
the crashes.
"""
import bisect
import json
import os
import queue
import random
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import types
import zlib

import click

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, "..", ".."))
BOARD_SCRIPT = os.path.join(HERE, "long-soak.py")
# The P4 firmware's spec; --elf defaults to its build in mpfreezer's cache.
P4_SPEC = os.path.join(ROOT, "firmware", "esp32", "ESP32_GENERIC_P4-PRE_REV3_MPEXEC.yaml")
IDF_IMAGE = os.environ.get("IDF_IMAGE", "docker.io/espressif/idf:v5.5.2")

CRASH_RE = re.compile(r"Guru Meditation|^rst:|ESP-ROM:|abort\(\) was called|Backtrace:|"
                      r"^MicroPython v\d|^Traceback \(most recent call last\)")
ADDR_RE = re.compile(r"0x4[0-9a-fA-F]{7}")
RTT_BINS = 20000     # 0.1 ms bins, the last one is >= 2 s
HIST_BINS = 51       # must match long-soak.py

# Loads. "default" sizes the board side by its free heap (full, SMALL or TINY in
# long-soak.py), so numbers from boards of different sizes don't compare.
# "common" forces long-soak.py's TINY sizes everywhere, with light echo traffic.
PROFILES = {
    "default": {"clients": 4, "payload": (1024, 8192), "board_opts": {}},
    "common": {"clients": 2, "payload": (128, 1024), "board_opts": {"tiny": True}},
}
GRACE_S = 15         # after a (re)start, echo failures aren't NET events yet


# ---------------------------------------------------------------- logging

class Log:
    def __init__(self, path):
        self.dir = path
        os.makedirs(path, exist_ok=True)
        self.serial = open(os.path.join(path, "serial.log"), "a", buffering=1)
        self.events_f = open(os.path.join(path, "events.log"), "a", buffering=1)
        self.recent = []        # (host time, line) for event context
        self.lock = threading.Lock()
        self.events = []        # (host time, kind, detail)

    def line(self, t, text):
        with self.lock:
            self.serial.write("%s %s\n" % (stamp(t), text))
            self.recent.append((t, text))
            del self.recent[:-200]

    def event(self, kind, detail, context=True):
        t = time.time()
        with self.lock:
            self.events.append((t, kind, detail))
            self.events_f.write("=== %s %s: %s\n" % (stamp(t), kind, detail))
            if context:
                for lt, text in self.recent[-60:]:
                    self.events_f.write("    %s %s\n" % (stamp(lt), text))
        print("[%s] %s: %s" % (stamp(t), kind, detail), flush=True)


def stamp(t):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) + ".%03d" % (t % 1 * 1000)


# ---------------------------------------------------------------- the board

class Serial:
    """The board's REPL over pyserial: line reader thread plus the
    keystrokes that (re)start the soak."""

    def __init__(self, port, log, lines):
        import serial
        self.serial = serial
        self.port = port
        self.s = serial.Serial(port, 115200, timeout=0.2)
        self.log = log
        self.lines = lines
        self.buf = b""
        self.prompt = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        while True:
            try:
                chunk = self.s.read(4096)
            except Exception as e:   # unplugged, or the USB device re-enumerated on reset
                self.lines.put((time.time(), "HOST serial error: %r" % e))
                self._reopen()
                continue
            if not chunk:
                if self.buf.endswith(b">>> "):
                    self.prompt.set()
                continue
            self.buf += chunk
            while b"\n" in self.buf:
                raw, self.buf = self.buf.split(b"\n", 1)
                self.lines.put((time.time(), raw.rstrip(b"\r").decode("utf-8", "replace")))
            if self.buf.endswith(b">>> "):
                self.prompt.set()

    def _reopen(self):
        try:
            self.s.close()
        except Exception:
            pass
        while True:
            time.sleep(1)
            try:
                self.s = self.serial.Serial(self.port, 115200, timeout=0.2)
                self.lines.put((time.time(), "HOST serial reopened"))
                return
            except Exception:
                pass

    def write(self, data):
        try:
            self.s.write(data)
        except Exception:
            pass   # the reader thread is reopening the port

    opts = None
    module = "long_soak"     # the board script to import

    def launch(self, timeout=60):
        """Get a prompt, then soft reset from the raw REPL: a clean heap, no
        leftover worker, and boot.py/main.py are skipped. (Interrupting a
        running main.py instead leaves its asyncio tasks queued, and
        MicroPython's asyncio.run() would resume them inside the soak.) Then
        back to the friendly REPL and start the soak."""
        end = time.time() + timeout
        self.prompt.clear()
        while not self.prompt.wait(0.5):
            self.write(b"\x03")
            if time.time() > end:
                return False
        self.write(b"\x01")          # raw REPL
        time.sleep(0.5)
        self.write(b"\x04")          # soft reset; stays in the raw REPL
        time.sleep(1.5)
        self.prompt.clear()
        self.write(b"\x02")          # friendly REPL
        while not self.prompt.wait(0.5):
            if time.time() > end:
                return False
            self.write(b"\x02")
        if self.opts:
            self.write(("import builtins, json; builtins.SOAK_OPTS = json.loads(%r)\r\n"
                        % self.opts).encode())
            time.sleep(0.3)
        self.write(b"import %s\r\n" % self.module.encode())
        return True

    def stop(self):
        self.write(b"\x03")
        time.sleep(2)
        self.write(b"\x03\x04")   # soft reset frees the worker thread / core


class Local:
    """CPython stand-in for the board, to test the harness itself."""

    def __init__(self, log, lines):
        self.log = log
        self.lines = lines
        self.p = None

    def launch(self, timeout=60):
        self.p = subprocess.Popen([sys.executable, "-u", BOARD_SCRIPT, "--fast"],
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        threading.Thread(target=self._read, args=(self.p,), daemon=True).start()
        return True

    def _read(self, p):
        for raw in p.stdout:
            self.lines.put((time.time(), raw.rstrip(b"\r\n").decode("utf-8", "replace")))

    def stop(self):
        if self.p:
            self.p.terminate()
            self.p.wait()


def copy_script(port):
    subprocess.run(["mpremote", "connect", port, "fs", "cp", BOARD_SCRIPT, ":long_soak.py"],
                   check=True)


def default_elf(spec=P4_SPEC):
    """The spec's micropython.elf in mpfreezer's cache, or "none" if it isn't built.

    mpfreezer builds in a worktree per commit, so this is the build of the
    commit the spec's ref was last fetched at (no network).
    """
    try:
        from mpfreezer import cache, config
        spec = config.build_spec(config.resolve(spec))
        root = cache.cache_dir()
        sha = cache.cached_commit(root, spec["micropython_ref"], source=spec["micropython_repo"])
    except (ImportError, ValueError, OSError):
        return "none"
    if not sha:
        return "none"
    build = "build-" + spec["board"] + ("-" + spec["variant"] if spec["variant"] else "")
    elf = os.path.join(cache.worktree_dir(root, sha), "ports", "esp32", build, "micropython.elf")
    return elf if os.path.exists(elf) else "none"


def save_build_info(log, elf):
    info = {}
    # The elf sits in the firmware's checkout (mpfreezer's worktree), so its git
    # says which commit, and whether anything in it was edited.
    fw_src = os.path.dirname(elf) if elf != "none" else None
    for key, cmd in (("repo_head", ["git", "-C", ROOT, "rev-parse", "HEAD"]),
                     ("repo_dirty", ["git", "-C", ROOT, "status", "--porcelain"]),
                     ("firmware_head", ["git", "-C", fw_src, "rev-parse", "HEAD"]),
                     ("firmware_dirty", ["git", "-C", fw_src, "status", "--porcelain", "--untracked-files=no"])):
        if fw_src is None and key.startswith("firmware"):
            continue
        try:
            info[key] = subprocess.run(cmd, capture_output=True, text=True).stdout.strip()
        except OSError:
            pass
    info["elf"] = elf
    if elf != "none" and os.path.exists(elf):
        shutil.copy2(elf, os.path.join(log.dir, "micropython.elf"))
        info["elf_mtime"] = stamp(os.path.getmtime(elf))
    with open(os.path.join(log.dir, "build.json"), "w") as f:
        json.dump(info, f, indent=2)


# ---------------------------------------------------------------- echo traffic

class Traffic:
    def __init__(self, log, n, reconnect_s, gap_ms, payload=(1024, 8192)):
        self.log = log
        self.payload = payload
        self.n = n
        self.reconnect_s = reconnect_s
        self.gap = gap_ms / 1000
        self.addr = None
        self.up = threading.Event()      # cleared while the board is down / relaunching
        self.up_since = 0.0              # failures in the first GRACE_S after a start are ARP etc.
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.hours = {}                  # hour -> {"bytes", "msgs", "rtt": [bins], "rtt_max"}
        self.t0 = time.time()

    def start(self):
        for i in range(self.n):
            threading.Thread(target=self._client, args=(i,), daemon=True).start()

    def _bucket(self):
        h = int((time.time() - self.t0) // 3600)
        b = self.hours.get(h)
        if b is None:
            b = self.hours[h] = {"bytes": 0, "msgs": 0, "rtt": [0] * RTT_BINS, "rtt_max": 0.0}
        return b

    def _client(self, cid):
        rnd = random.Random(cid)
        seq = 0
        while not self.stop.is_set():
            if not self.up.wait(1):
                continue
            sock = None
            try:
                sock = socket.create_connection(self.addr, timeout=10)
                sock.settimeout(10)
                until = time.time() + rnd.uniform(*self.reconnect_s)
                while time.time() < until and self.up.is_set() and not self.stop.is_set():
                    body = rnd.randbytes(rnd.randint(*self.payload) - 12)
                    head = struct.pack("<II", seq, len(body))
                    msg = head + body + struct.pack("<I", zlib.crc32(head + body))
                    t = time.perf_counter()
                    sock.sendall(msg)
                    got = bytearray()
                    while len(got) < len(msg):
                        chunk = sock.recv(len(msg) - len(got))
                        if not chunk:
                            raise ConnectionError("closed after %d of %d bytes" % (len(got), len(msg)))
                        got += chunk
                    rtt = (time.perf_counter() - t) * 1000
                    if got != msg:
                        bad = struct.unpack("<I", bytes(got[-4:]))[0] != zlib.crc32(bytes(got[:-4]))
                        raise ValueError("echo mismatch seq=%d len=%d crc_bad=%s" % (seq, len(msg), bad))
                    with self.lock:
                        b = self._bucket()
                        b["bytes"] += len(msg)
                        b["msgs"] += 1
                        b["rtt"][min(int(rtt * 10), RTT_BINS - 1)] += 1
                        b["rtt_max"] = max(b["rtt_max"], rtt)
                    seq += 1
                    if self.gap:
                        time.sleep(self.gap)
            except (OSError, ValueError) as e:
                if (self.up.is_set() and not self.stop.is_set()
                        and time.time() - self.up_since > GRACE_S):
                    self.log.event("NET", "client %d: %r" % (cid, e))
                time.sleep(1)
            finally:
                if sock:
                    sock.close()


# ---------------------------------------------------------------- the run

class Run:
    def __init__(self, args, log, board, traffic):
        self.args = args
        self.log = log
        self.board = board
        self.traffic = traffic
        self.lines = board.lines
        self.records = []          # (host time, boot, SOAK dict)
        self.starts = []           # (host time, SOAK-START dict)
        self.boot = 0
        self.last_soak = None
        self.last_ticks = None
        self.down = True           # launching, crashed or hung: until the next SOAK-START
        self.launched = None
        self.t0 = time.time()

    def go(self, seconds):
        self.relaunch(first=True)
        end = self.t0 + seconds
        try:
            while time.time() < end:
                try:
                    t, text = self.lines.get(timeout=1)
                except queue.Empty:
                    self.check_hang()
                    continue
                self.log.line(t, text)
                self.handle(t, text)
                self.check_hang()
        except KeyboardInterrupt:
            print("\nCtrl-C: stopping", flush=True)
        self.traffic.stop.set()
        self.traffic.up.clear()
        self.board.stop()

    def handle(self, t, text):
        if text.startswith("SOAK-START ") or text.startswith("SOAK "):
            try:
                d = json.loads(text.split(" ", 1)[1])
            except ValueError:
                # A torn line (the host stalled or the USB buffer overflowed).
                self.log.event("HOST", "unparseable line: %r" % text[:120], context=False)
                return
        if text.startswith("SOAK-START "):
            self.starts.append((t, d))
            self.boot = len(self.starts)
            self.last_soak = t
            self.last_ticks = d["ticks_ms"]
            self.down = False
            if self.args.expect and d["threading"] != self.args.expect:
                self.log.event("CONFIG", "threading=%s, expected %s" % (d["threading"], self.args.expect))
            if not d.get("ip"):
                self.log.event("CONFIG", "no IP: Ethernet down, no echo traffic")
            else:
                self.traffic.addr = (d["ip"], d["port"])
                self.traffic.up_since = time.time()
                self.traffic.up.set()
            print("[%s] start #%d: %s, %s, ip=%s" % (stamp(t), self.boot, d["machine"],
                                                     d["threading"], d.get("ip")), flush=True)
        elif text.startswith("SOAK "):
            if self.last_ticks is not None and d["ticks_ms"] < self.last_ticks and not self.down:
                self.crash("ticks_ms went backwards (%d -> %d)" % (self.last_ticks, d["ticks_ms"]))
                return
            self.last_ticks = d["ticks_ms"]
            self.last_soak = t
            self.records.append((t, self.boot, d))
            errs = sum(d["errors"].values()) + d["loop_errors"]
            print("[%s] up %5.1f min  jobs %s  errors %d  hb_worst %d ms  floor %s  conns %d" % (
                stamp(t), d["up_s"] / 60, sum(d["done"].values()), errs, d["hb_worst"],
                d.get("floor", "-"), d["conns_open"]), flush=True)
            prev = self.prev_record(d)
            if errs and (prev is None or errs > sum(prev["errors"].values()) + prev["loop_errors"]):
                self.log.event("ERROR", "jobs %s loop %d first=%s loop_first=%s" % (
                    d["errors"], d["loop_errors"], d["first_error"], d["first_loop_error"]))
        elif text.startswith("SOAK-STOP"):
            pass
        elif CRASH_RE.search(text) and not self.down:
            self.crash(text.strip())

    def prev_record(self, d):
        same = [r for (_, b, r) in self.records[:-1] if b == self.boot]
        return same[-1] if same else None

    def crash(self, why):
        self.down = True
        self.traffic.up.clear()
        # Let the panic dump and boot log arrive before saving the context.
        end = time.time() + 5
        while time.time() < end:
            try:
                t, text = self.lines.get(timeout=0.5)
                self.log.line(t, text)
            except queue.Empty:
                pass
        self.log.event("CRASH", why)
        self.relaunch()

    def check_hang(self):
        if self.down:
            if self.launched and time.time() - self.launched > self.args.hang_s:
                self.log.event("HOST", "no SOAK-START %d s after launch, retrying" % (
                    time.time() - self.launched))
                self.relaunch()
            return
        if time.time() - self.last_soak > self.args.hang_s:
            self.down = True
            self.traffic.up.clear()
            self.log.event("HANG", "no SOAK line for %d s" % (time.time() - self.last_soak))
            self.relaunch()

    def relaunch(self, first=False):
        if not first:
            time.sleep(3)
        if isinstance(self.board, Local) and not first:
            self.board.stop()
        self.down = True
        if not self.board.launch():
            self.log.event("HOST", "could not get a REPL prompt to (re)start the soak", context=False)
        self.launched = time.time()


# ---------------------------------------------------------------- summary

def pct(hist, q):
    total = sum(hist)
    if not total:
        return None
    acc, want = 0, q * total
    for i, c in enumerate(hist):
        acc += c
        if acc >= want:
            return i
    return len(hist) - 1


def slope(points):
    if len(points) < 2:
        return None
    n = len(points)
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    den = sum((p[0] - mx) ** 2 for p in points)
    return sum((p[0] - mx) * (p[1] - my) for p in points) / den if den else None


def host_usb_drops(since):
    """Times the host's USB Ethernet adapter (r8152, in the dock) dropped off
    the bus since `since` (epoch s), from the kernel journal; empty if it
    can't be read. Only that driver: a board's own USB disconnect (a crash
    reboot) must not excuse its NET events."""
    try:
        out = subprocess.run(
            ["journalctl", "-k", "-o", "short-unix", "--no-pager",
             "--since", "@%d" % int(since), "--grep", "r8152.*USB disconnect"],
            capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    drops = []
    for line in out.splitlines():
        try:
            drops.append(float(line.split()[0]))
        except (ValueError, IndexError):
            pass
    return drops


def summarize(run, traffic, log):
    t_end = time.time()
    hours = {}
    def hb(h):
        return hours.setdefault(h, {"done": {}, "errors": {}, "loop_errors": 0, "hist": [0] * HIST_BINS,
                                    "hb_worst": 0, "echo_bytes": 0, "minutes": 0,
                                    "secs": 0, "restarts": 0,
                                    "gc": [[0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0]]})
    prev = {}
    floors = []
    first_errors = []
    for t, boot, d in run.records:
        h = int((t - run.t0) // 3600)
        b = hb(h)
        p = prev.get(boot)
        for key in ("done", "errors"):
            for k, v in d[key].items():
                b[key][k] = b[key].get(k, 0) + v - (p[key][k] if p else 0)
        b["loop_errors"] += d["loop_errors"] - (p["loop_errors"] if p else 0)
        b["echo_bytes"] += d["echo_bytes"] - (p["echo_bytes"] if p else 0)
        b["hist"] = [x + y for x, y in zip(b["hist"], d["hist"])]
        b["hb_worst"] = max(b["hb_worst"], d["hb_worst"])
        b["minutes"] += 1
        b["secs"] += d["up_s"] - (p["up_s"] if p else 0)
        b["restarts"] += d["restarts"] - (p["restarts"] if p else 0)
        for core, st in enumerate(d.get("gc_stops") or []):
            # (n, wait_over_10ms, wait_max_us, wait_sum_us, stop_max_us, stop_sum_us),
            # reset on each report.
            g = b["gc"][core]
            for i in (0, 1, 3, 5):
                g[i] += st[i]
            for i in (2, 4):
                g[i] = max(g[i], st[i])
        if d.get("floor") is not None:
            floors.append(((t - run.t0) / 3600, d["floor"]))
        for k in ("first_error", "first_loop_error"):
            if d.get(k) and d[k] not in first_errors:
                first_errors.append(d[k])
        prev[boot] = d

    # A NET event up to 30 s after the host's USB Ethernet adapter dropped
    # off the bus (the dev laptop's USB-C dock does now and then) is the
    # host's, not the board's: count it as NET_HOST.
    drops = host_usb_drops(run.t0)
    events = {}
    for t, kind, _ in log.events:
        if kind == "NET" and any(0 <= t - d <= 30 for d in drops):
            kind = "NET_HOST"
        events[kind] = events.get(kind, 0) + 1
    settled = [p for p in floors if p[0] >= 1] or floors
    s = slope(settled)
    mean_floor = sum(p[1] for p in settled) / len(settled) if settled else None

    per_hour = []
    for h in sorted(set(hours) | set(traffic.hours)):
        b = hours.get(h) or hb(h)
        tb = traffic.hours.get(h, {"bytes": 0, "msgs": 0, "rtt": [0] * RTT_BINS, "rtt_max": 0.0})
        secs = max(b["secs"], 1)
        hist = b["hist"]
        p50, p99 = pct(tb["rtt"], 0.5), pct(tb["rtt"], 0.99)
        per_hour.append({
            "hour": h, "minutes": b["minutes"],
            "jobs_per_s": {k: round(v / secs, 1) for k, v in sorted(b["done"].items())},
            "job_errors": sum(b["errors"].values()), "loop_errors": b["loop_errors"],
            "restarts": b["restarts"],
            "hb_worst_ms": b["hb_worst"], "hb_p99_ms": pct(hist, 0.99),
            "hb_over_10": sum(hist[11:]), "hb_over_20": sum(hist[21:]), "hb_over_50": hist[50],
            "echo_board_kb_s": round(b["echo_bytes"] / secs / 1024, 1),
            "echo_host_kb_s": round(tb["bytes"] / secs / 1024, 1), "echo_msgs": tb["msgs"],
            "rtt_p50_ms": p50 / 10 if p50 is not None else None,
            "rtt_p99_ms": p99 / 10 if p99 is not None else None,
            "rtt_max_ms": round(tb["rtt_max"], 1),
            "gc_stops": [{"n": g[0], "wait_over_10ms": g[1], "wait_max_ms": g[2] / 1000,
                          "wait_mean_ms": round(g[3] / g[0] / 1000, 2) if g[0] else None,
                          "stop_max_ms": g[4] / 1000,
                          "stop_mean_ms": round(g[5] / g[0] / 1000, 2) if g[0] else None,
                          "stopped_pct": round(100 * g[5] / 1e6 / secs, 1)}
                         for g in b["gc"]],
        })

    total_done, total_err = {}, 0
    restarts = sum(b["restarts"] for b in hours.values())
    for b in hours.values():
        for k, v in b["done"].items():
            total_done[k] = total_done.get(k, 0) + v
        total_err += sum(b["errors"].values()) + b["loop_errors"]
    summary = {
        "log_dir": log.dir, "duration_h": round((t_end - run.t0) / 3600, 2),
        "starts": len(run.starts), "first_start": run.starts[0][1] if run.starts else None,
        "jobs": total_done, "worker_restarts": restarts, "errors": total_err, "first_errors": first_errors[:5],
        "events": events,
        "heap_floor_first": floors[0][1] if floors else None,
        "heap_floor_last": floors[-1][1] if floors else None,
        "heap_floor_slope_b_per_h": round(s) if s is not None else None,
        "heap_floor_slope_pct_per_h": round(100 * s / mean_floor, 3) if s is not None and mean_floor else None,
        "per_hour": per_hour,
    }
    hrs = [p for p in per_hour if p["minutes"]]
    summary["go"] = {
        "no_errors": total_err == 0,
        "no_events": not any(k in events for k in ("HANG", "CRASH", "NET")),
        "heap_flat": summary["heap_floor_slope_pct_per_h"] is not None
                     and abs(summary["heap_floor_slope_pct_per_h"]) < 1,
        "hb_worst_le_25": all(p["hb_worst_ms"] <= 25 for p in hrs) if hrs else False,
        "no_tick_over_50": all(p["hb_over_50"] == 0 for p in hrs) if hrs else False,
    }

    with open(os.path.join(log.dir, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    lines = [
        "log      %s" % log.dir,
        "duration %.2f h, %d start(s), board: %s" % (
            summary["duration_h"], summary["starts"],
            run.starts[0][1]["machine"] + ", " + run.starts[0][1]["threading"] if run.starts else "-"),
        "jobs     %s, worker restarts %d" % (total_done, restarts),
        "errors   %d  %s" % (total_err, first_errors[:3] if first_errors else ""),
        "events   %s" % (events or "none"),
        "heap     floor %s -> %s, slope %s B/h (%s %%/h, from hour 1 on)" % (
            summary["heap_floor_first"], summary["heap_floor_last"],
            summary["heap_floor_slope_b_per_h"], summary["heap_floor_slope_pct_per_h"]),
        "",
        "hour  min  jobs/s (per kind)                                 err  hb worst/p99  >10/>20/>50   echo KB/s  rtt p50/p99/max ms",
    ]
    for p in per_hour:
        lines.append("%4d %4d  %-50s %4d  %4s / %-4s  %s/%s/%s  %9s  %s/%s/%s" % (
            p["hour"], p["minutes"], " ".join("%s=%s" % kv for kv in p["jobs_per_s"].items()),
            p["job_errors"] + p["loop_errors"], p["hb_worst_ms"], p["hb_p99_ms"],
            p["hb_over_10"], p["hb_over_20"], p["hb_over_50"], p["echo_host_kb_s"],
            p["rtt_p50_ms"], p["rtt_p99_ms"], p["rtt_max_ms"]))
    if any(g["n"] for p in per_hour for g in p["gc_stops"]):
        lines += ["", "gc stops by starting core (0 = worker, 1 = loop): n, waits >10 ms, "
                  "wait max/mean ms, stop max/mean ms, % of time stopped"]
        for p in per_hour:
            lines.append("%4d  " % p["hour"] + "   ".join(
                "c%d %6d %4d  %7.1f/%-5s  %7.1f/%-5s  %4s%%" % (
                    c, g["n"], g["wait_over_10ms"], g["wait_max_ms"], g["wait_mean_ms"],
                    g["stop_max_ms"], g["stop_mean_ms"], g["stopped_pct"])
                for c, g in enumerate(p["gc_stops"])))
    lines += ["", "go/no-go %s" % ", ".join("%s=%s" % kv for kv in summary["go"].items())]
    text = "\n".join(lines)
    with open(os.path.join(log.dir, "summary.txt"), "w") as f:
        f.write(text + "\n")
    print("\n" + text, flush=True)


def decode_crashes(log):
    """addr2line every code address in the crash contexts, in the IDF container."""
    elf = os.path.join(log.dir, "micropython.elf")
    with open(os.path.join(log.dir, "events.log")) as f:
        addrs = sorted(set(ADDR_RE.findall(f.read())))
    if not addrs or not os.path.exists(elf):
        return
    cmd = ["podman", "run", "--rm", "-v", "%s:/l:Z" % log.dir, IDF_IMAGE, "bash", "-c",
           '. "$IDF_PATH/export.sh" >/dev/null; riscv32-esp-elf-addr2line -pfiaC -e /l/micropython.elf '
           + " ".join(addrs)]
    out = subprocess.run(cmd, capture_output=True, text=True)
    with open(os.path.join(log.dir, "decode.txt"), "w") as f:
        f.write(out.stdout + out.stderr)
    print("decoded %d addresses -> %s" % (len(addrs), os.path.join(log.dir, "decode.txt")))


@click.command(help=__doc__.split("\n\n")[0],
               context_settings={"help_option_names": ["-h", "--help"]})
@click.option("-d", "--device", default="/dev/ttyACM0", show_default=True)
@click.option("--hours", type=float)
@click.option("--minutes", type=float)
@click.option("--expect", type=click.Choice(("parallel", "timesliced")),
              help="The threading probe() must report (a CONFIG event otherwise).")
@click.option("--label", default="")
@click.option("--profile", type=click.Choice(sorted(PROFILES)), default="default", show_default=True,
              help="'common': the same load on every board, sized for the smallest "
                   "(a d1mini: ~100 KB free); use it to compare boards.")
@click.option("--clients", type=int, help="Echo clients (profile default).")
@click.option("--payload", type=int, nargs=2, metavar="LO HI",
              help="Echo message size range in bytes (profile default).")
@click.option("--gap-ms", type=float, default=0, help="Pause between echoes per client (0: flat out).")
@click.option("--no-copy", is_flag=True, help="Don't copy long-soak.py to the board first.")
@click.option("--decode", is_flag=True, help="addr2line crash addresses afterwards (podman).")
@click.option("--local", is_flag=True, help="Run the board script on CPython instead.")
@click.option("--board-opts", help="JSON options for long-soak.py, e.g. '{\"precollect\": false}'.")
@click.option("--elf", default=default_elf, show_default="the P4 spec's build, if any",
              help="Firmware elf to keep with the log, or 'none' (stock).")
def main(**kw):
    args = types.SimpleNamespace(**kw)
    prof = PROFILES[args.profile]
    args.clients = args.clients or prof["clients"]
    args.payload = args.payload or prof["payload"]
    opts = dict(prof["board_opts"])
    opts.update(json.loads(args.board_opts) if args.board_opts else {})
    args.board_opts = json.dumps(opts) if opts else None
    seconds = (args.hours or 0) * 3600 + (args.minutes or 0) * 60 or 3600

    name = time.strftime("%Y%m%d-%H%M%S") + ("-" + args.label if args.label else "")
    log = Log(os.path.join(HERE, "soak-logs", name))
    lines = queue.Queue()
    if args.local:
        board = Local(log, lines)
        args.hang_s = 20
        reconnect = (10, 20)
    else:
        save_build_info(log, args.elf)
        if not args.no_copy:
            copy_script(args.device)
        board = Serial(args.device, log, lines)
        board.opts = args.board_opts
        args.hang_s = 180
        reconnect = (120, 300)
    board.lines = lines
    traffic = Traffic(log, args.clients, reconnect, args.gap_ms, tuple(args.payload))
    traffic.start()
    run = Run(args, log, board, traffic)
    print("soak for %.2f h, logging to %s" % (seconds / 3600, log.dir), flush=True)
    run.go(seconds)
    summarize(run, traffic, log)
    if args.decode:
        decode_crashes(log)


if __name__ == "__main__":
    main()
