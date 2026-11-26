#!/usr/bin/env python3
"""Drive tests/ad-hoc/sensor-node.py on a board: the host plays the Outhouse
bus around it (a hub the node dials and busmon-style peers that dial in), with
throwaway test keys. Logs in tests/ad-hoc/soak-logs/<start>-node-<label>/.

    python tests/ad-hoc/sensor-node-host.py -d /dev/ttyUSB0 --outhouse DIR \\
        --mode thread --minutes 30 --label patched-thread

--outhouse is a checkout of the Outhouse Framework: its src/lib/crypto/ is
compiled with mpy-cross and copied to the board's /lib/crypto. The board needs
mpexec deployed and /wifi.json. Ctrl-C ends the run and still writes the summary.

The keys are made fresh each run (a throwaway Ed25519 CA, X25519 board keys)
and are never the fleet's.
"""
import hashlib
import hmac
import importlib.util
import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types

import click
from cryptography.hazmat.primitives.asymmetric import ed25519, x25519
from cryptography.hazmat.primitives import serialization

HERE = os.path.dirname(os.path.abspath(__file__))
BOARD_SCRIPT = os.path.join(HERE, "sensor-node.py")
CRYPTO_FILES = ("__init__", "cert", "derive", "hmac", "ed25519", "sha512", "x25519")
CERT_V = "outhouse/board-key/v1"
VERB, PATH = "CONNECT", "/peer/handshake"
HIST_BINS = 51

_spec = importlib.util.spec_from_file_location("long_soak_host", os.path.join(HERE, "long-soak-host.py"))
lsh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lsh)


# ---------------------------------------------------------------- keys

def raw(pub):
    return pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def priv_raw(priv):
    return priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                              serialization.NoEncryption())


class Ident:
    def __init__(self, ca, board_id, env):
        self.priv = x25519.X25519PrivateKey.generate()
        cert = {"v": CERT_V, "board_id": board_id, "env": env,
                "pub": raw(self.priv.public_key()).hex(), "issued_at": "2026-11-18T00:00:00Z"}
        payload = "\n".join([cert["v"], cert["board_id"], cert["env"], cert["pub"],
                             cert["issued_at"]]).encode()
        cert["sig"] = ca.sign(payload).hex()
        self.cert = cert
        self.id = board_id


def verify_cert(trust, cert):
    payload = "\n".join([cert["v"], cert["board_id"], cert["env"], cert["pub"],
                         cert["issued_at"]]).encode()
    try:
        trust.verify(bytes.fromhex(cert["sig"]), payload)
        return True
    except Exception:
        return False


def pairwise(me, peer_cert):
    shared = me.priv.exchange(x25519.X25519PublicKey.from_public_bytes(bytes.fromhex(peer_cert["pub"])))
    low, high = sorted((me.id, peer_cert["board_id"]))
    info = b"outhouse/peer-psk/v1|" + low.encode() + b"|" + high.encode()
    prk = hmac.new(bytes(32), shared, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()


def mac(k, *parts):
    return hmac.new(k, "\n".join(str(p) for p in parts).encode(), hashlib.sha256).hexdigest()


# ---------------------------------------------------------------- framing

def send(sock, obj):
    data = json.dumps(obj).encode()
    sock.sendall(len(data).to_bytes(4, "big") + data)


def recv_exact(sock, n):
    b = b""
    while len(b) < n:
        c = sock.recv(n - len(b))
        if not c:
            raise EOFError
        b += c
    return b


def recv(sock):
    return json.loads(recv_exact(sock, int.from_bytes(recv_exact(sock, 4), "big")))


# ---------------------------------------------------------------- the bus

class Bus:
    """Hub (the node dials it) and busmon peers (they dial the node)."""

    def __init__(self, log, trust, hub, busmon, args):
        self.log = log
        self.trust = trust
        self.hub = hub
        self.busmon = busmon
        self.args = args
        self.board_ip = None
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        with self.lock:
            m = dict(hs_ok=0, hs_fail=0, hs_ms=[], rtt_ms=[], cmd_sent=0, cmd_lost=0,
                     temp_gap_ms=[], msgs=0, bad_mac=0, busmon_ok=0, busmon_fail=0,
                     busmon_hs_ms=[])
            old, self.m = getattr(self, "m", None), m
        return old

    def add(self, key, v=1):
        with self.lock:
            if isinstance(self.m[key], list):
                self.m[key].append(v)
            else:
                self.m[key] += v

    def start(self):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", self.args.hub_port))
        srv.listen(4)
        threading.Thread(target=self._accept, args=(srv,), daemon=True).start()
        for i in range(self.args.busmons):
            threading.Thread(target=self._busmon, args=(i,), daemon=True).start()

    # ---- hub: listener side of the handshake, then commands every 2 s ----

    def _accept(self, srv):
        while True:
            c, _ = srv.accept()
            threading.Thread(target=self._hub_link, args=(c,), daemon=True).start()

    def _hub_link(self, c):
        c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        c.settimeout(30)
        t0 = time.time()
        try:
            send(c, {"cert": self.hub.cert})
            hello = recv(c)
            peer = hello["cert"]
            if not verify_cert(self.trust, peer):
                raise ValueError("bad cert")
            k = pairwise(self.hub, peer)
            if hello["sig"] != mac(k, VERB, PATH, hello["ts"], hello["nonce"]):
                raise ValueError("bad hello mac")
            body = json.dumps({"board_id": self.hub.id, "env": "hub"})
            send(c, {"cert": self.hub.cert, "body": body, "sig": mac(k, body, hello["nonce"])})
        except Exception as e:
            self.add("hs_fail")
            self.log.event("HS-FAIL", "hub: %r" % e, context=False)
            c.close()
            return
        self.add("hs_ok")
        self.add("hs_ms", (time.time() - t0) * 1000)
        self._tail(c, k, self.args.hub_hold_s, commands=True)

    def _tail(self, c, k, hold_s, commands):
        end = time.time() + hold_s
        pending = {}
        last_temp = None
        seq = 0
        next_cmd = time.time() + 2
        c.settimeout(0.2)
        try:
            while time.time() < end:
                now = time.time()
                if commands and now >= next_cmd:
                    seq += 1
                    send(c, {"topic": "command.device.relay", "seq": seq,
                             "mac": mac(k, "command.device.relay", seq)})
                    pending[seq] = now
                    self.add("cmd_sent")
                    next_cmd = now + 2
                try:
                    f = recv(c)
                except socket.timeout:
                    continue
                now = time.time()
                self.add("msgs")
                if f.get("mac") != mac(k, f["topic"], f["seq"], f["t"]):
                    self.add("bad_mac")
                if f["topic"] == "sensor.temp":
                    if last_temp is not None:
                        self.add("temp_gap_ms", (now - last_temp) * 1000)
                    last_temp = now
                elif f["topic"] == "device.relay":
                    sent = pending.pop(f["value"].get("ack"), None)
                    if sent is not None:
                        self.add("rtt_ms", (now - sent) * 1000)
        except (OSError, EOFError, ValueError) as e:
            self.log.event("LINK", "dropped early: %r" % e, context=False)
        finally:
            self.add("cmd_lost", len(pending))
            c.close()

    # ---- busmon: dialer side, every busmon_every s ----

    def _busmon(self, i):
        time.sleep(5 + i * self.args.busmon_every / max(1, self.args.busmons))
        while True:
            if self.board_ip:
                self._busmon_once()
            time.sleep(self.args.busmon_every)

    def _busmon_once(self):
        t0 = time.time()
        try:
            c = socket.create_connection((self.board_ip, self.args.node_port), timeout=30)
            c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as e:
            self.add("busmon_fail")
            self.log.event("HS-FAIL", "busmon connect: %r" % e, context=False)
            return
        try:
            opening = recv(c)
            peer = opening["cert"]
            if not verify_cert(self.trust, peer):
                raise ValueError("bad cert")
            k = pairwise(self.busmon, peer)
            n = os.urandom(16).hex()
            ts = int(time.time())
            send(c, {"cert": self.busmon.cert, "ts": ts, "nonce": n,
                     "sig": mac(k, VERB, PATH, ts, n)})
            ack = recv(c)
            if ack["sig"] != mac(k, ack["body"], n):
                raise ValueError("bad ack")
        except Exception as e:
            self.add("busmon_fail")
            self.log.event("HS-FAIL", "busmon: %r" % e, context=False)
            c.close()
            return
        self.add("busmon_ok")
        self.add("busmon_hs_ms", (time.time() - t0) * 1000)
        self._tail(c, k, self.args.busmon_hold_s, commands=False)


# ---------------------------------------------------------------- setup

def host_ip(toward):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect((toward, 9))
    ip = s.getsockname()[0]
    s.close()
    return ip


def repl_put(port, files):
    """Copy (src, dest) files through the friendly REPL, for boards where
    mpremote can't get a raw REPL (the D1 mini after a soak). Resets the board
    through RTS first, then sends one line at a time and waits for the prompt."""
    import serial
    s = serial.Serial(port, 115200, timeout=0.1)

    def line(text, timeout=5):
        s.write(text.encode() + b"\r\n")
        got = b""
        end = time.time() + timeout
        while not got.endswith(b">>> ") and time.time() < end:
            got += s.read(4096)
        if not got.endswith(b">>> "):
            sys.exit("no prompt after %r: %r" % (text[:40], got[-200:]))
        return got.decode(errors="replace")

    s.dtr = False
    s.rts = True
    time.sleep(0.2)
    s.rts = False
    time.sleep(4)
    s.read(100000)
    s.write(b"\x03")
    time.sleep(0.3)
    s.read(100000)
    line("import os")
    for d in sorted({os.path.dirname(dest) for _, dest in files} - {""}):
        line("try: os.mkdir(%r)\r\nexcept OSError: pass\r\n" % d)
    for src, dest in files:
        with open(src, "rb") as f:
            data = f.read()
        line("f=open(%r,'wb')" % dest)
        for i in range(0, len(data), 256):
            line("f.write(%r)" % data[i:i + 256])
        line("f.close()")
        out = line("print('SIZE', os.stat(%r)[6])" % dest)
        if "SIZE %d" % len(data) not in out:
            sys.exit("copy of %s failed: %s" % (dest, out[-200:]))
    s.close()


def deploy(port, outhouse, cfg, via_repl):
    src = os.path.join(outhouse, "src", "lib", "crypto")
    with tempfile.TemporaryDirectory() as d:
        files = []
        for name in CRYPTO_FILES:
            out = os.path.join(d, name + ".mpy")
            subprocess.run(["mpy-cross", "-O2", "-s", "lib/crypto/%s.py" % name, "-o", out,
                            os.path.join(src, name + ".py")], check=True)
            files.append((out, "lib/crypto/%s.mpy" % name))
        node = os.path.join(d, "node.json")
        with open(node, "w") as f:
            json.dump(cfg, f)
        files += [(node, "node.json"), (BOARD_SCRIPT, "sensor_node.py")]
        if via_repl:
            repl_put(port, files)
            return
        subprocess.run(["mpremote", "connect", port, "fs", "mkdir", ":lib/crypto"],
                       capture_output=True)
        cmds = []
        for local, dest in files:
            cmds += ["fs", "cp", local, ":" + dest, "+"]
        subprocess.run(["mpremote", "connect", port] + cmds[:-1], check=True)


# ---------------------------------------------------------------- summary

def pct(xs, q):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(q * len(xs)))], 1) if xs else None


def hpct(h, q):
    n = sum(h)
    if not n:
        return None
    acc = 0
    for i, c in enumerate(h):
        acc += c
        if acc >= q * n:
            return i
    return len(h) - 1


def merge(into, h):
    for i, c in enumerate(h):
        into[i] += c


def summarize(rows, start, log):
    lines = []
    out = {"start": start, "minutes": []}
    hdr = ("min  hs ok/fail  crypto ms min/mean/max  hb worst/p99/>20  touch worst/>40  temp late"
           "  host: hs ms p50/max  cmd rtt p50/p99/max  temp gap max  busmon ok/fail  floor")
    lines.append(hdr)
    tot = {"hb": [0] * HIST_BINS, "touch": [0] * HIST_BINS}
    allr = {"crypto": [], "rtt": [], "gap": [], "hs": [], "errors": 0, "fails": 0,
            "hb_worst": 0, "touch_worst": 0, "bad_mac": 0, "cmd_lost": 0}
    prev_ok = prev_fail = 0
    for i, (b, h) in enumerate(rows):
        hs = b["hs"]                     # running totals on the board
        ok = hs["dial"][0] + hs["listen"][0] - prev_ok
        fail = hs["dial"][1] + hs["listen"][1] - prev_fail
        prev_ok += ok
        prev_fail += fail
        c = b["crypto_ms"]
        hb = b["hist"].get("hb", [0] * HIST_BINS)
        th = b["hist"].get("touch", [0] * HIST_BINS)
        merge(tot["hb"], hb)
        merge(tot["touch"], th)
        allr["crypto"] += c
        allr["rtt"] += h["rtt_ms"]
        allr["gap"] += h["temp_gap_ms"]
        allr["hs"] += h["hs_ms"] + h["busmon_hs_ms"]
        allr["errors"] = b["errors"]
        allr["fails"] += fail + h["hs_fail"] + h["busmon_fail"]
        allr["hb_worst"] = max(allr["hb_worst"], b["worst"].get("hb", 0))
        allr["touch_worst"] = max(allr["touch_worst"], b["worst"].get("touch", 0))
        allr["bad_mac"] += h["bad_mac"]
        allr["cmd_lost"] += h["cmd_lost"]
        lines.append("%3d  %5d/%-4d  %5s/%5s/%5s        %4d/%3s/%-5d   %4d/%-5d     %4d"
                     "        %6s/%-6s      %6s/%6s/%-6s  %7s       %3d/%-3d      %s" % (
                         i + 1, ok, fail,
                         min(c) if c else "-", round(sum(c) / len(c)) if c else "-", max(c) if c else "-",
                         b["worst"].get("hb", 0), hpct(hb, 0.99), sum(hb[21:]),
                         b["worst"].get("touch", 0), sum(th[41:]), b["worst"].get("temp", 0),
                         pct(h["hs_ms"] + h["busmon_hs_ms"], 0.5), pct(h["hs_ms"] + h["busmon_hs_ms"], 1),
                         pct(h["rtt_ms"], 0.5), pct(h["rtt_ms"], 0.99), pct(h["rtt_ms"], 1),
                         pct(h["temp_gap_ms"], 1), h["busmon_ok"], h["busmon_fail"], b.get("floor")))
        out["minutes"].append({"board": b, "host": h})
    c = allr["crypto"]
    tail = {
        "handshakes": len(c), "handshake_failures": allr["fails"], "board_errors": allr["errors"],
        "crypto_ms_mean": round(sum(c) / len(c)) if c else None, "crypto_ms_max": max(c) if c else None,
        "hb_worst": allr["hb_worst"], "hb_p99": hpct(tot["hb"], 0.99), "hb_over_20": sum(tot["hb"][21:]),
        "hb_over_50": tot["hb"][-1], "touch_worst": allr["touch_worst"],
        "touch_over_40": sum(tot["touch"][41:]),
        "host_hs_ms_p50": pct(allr["hs"], 0.5), "cmd_rtt_p50": pct(allr["rtt"], 0.5),
        "cmd_rtt_p99": pct(allr["rtt"], 0.99), "cmd_rtt_max": pct(allr["rtt"], 1),
        "temp_gap_max": pct(allr["gap"], 1), "bad_mac": allr["bad_mac"], "cmd_lost": allr["cmd_lost"],
    }
    out["total"] = tail
    lines.append("")
    lines.append("total " + json.dumps(tail))
    text = "\n".join(lines)
    print(text)
    with open(os.path.join(log.dir, "summary.txt"), "w") as f:
        f.write(text + "\n")
    with open(os.path.join(log.dir, "summary.json"), "w") as f:
        json.dump(out, f, indent=1)


# ---------------------------------------------------------------- main

@click.command(help=__doc__.split("\n\n")[0],
               context_settings={"help_option_names": ["-h", "--help"]})
@click.option("-d", "--device", default="/dev/ttyUSB0", show_default=True)
@click.option("--outhouse", required=True, help="Checkout of the Outhouse Framework.")
@click.option("--mode", type=click.Choice(("thread", "blocking")), default="thread", show_default=True)
@click.option("--minutes", type=float, default=10, show_default=True)
@click.option("--label", default="")
@click.option("--hub-port", type=int, default=7444, show_default=True)
@click.option("--node-port", type=int, default=7445, show_default=True)
@click.option("--hub-hold-s", type=float, default=30, show_default=True,
              help="Hub drops the node's link after this.")
@click.option("--busmons", type=int, default=2, show_default=True)
@click.option("--busmon-every", type=float, default=20, show_default=True)
@click.option("--busmon-hold-s", type=float, default=10, show_default=True)
@click.option("--touch-pin", type=int, default=4, show_default=True)
@click.option("--board-ip", default="192.168.1.123", show_default=True,
              help="For the host's own address lookup.")
@click.option("--no-copy", is_flag=True)
@click.option("--copy-via-repl", is_flag=True,
              help="Copy through the friendly REPL when mpremote can't get a raw REPL.")
def main(**kw):
    args = types.SimpleNamespace(**kw)

    start = time.strftime("%Y%m%d-%H%M%S")
    log = lsh.Log(os.path.join(HERE, "soak-logs", "%s-node-%s" % (start, args.label or args.mode)))
    ca = ed25519.Ed25519PrivateKey.generate()
    trust = ca.public_key()
    node = Ident(ca, "node-under-test", "sensor-node")
    hub = Ident(ca, "hub-host", "hub")
    busmon = Ident(ca, "busmon-host", "busmon")
    cfg = {"cert": node.cert, "priv": priv_raw(node.priv).hex(), "trust_key": raw(trust).hex(),
           "hub_host": host_ip(args.board_ip), "hub_port": args.hub_port,
           "listen_port": args.node_port, "touch_pin": args.touch_pin}
    if not args.no_copy:
        deploy(args.device, args.outhouse, cfg, args.copy_via_repl)
    with open(os.path.join(log.dir, "args.json"), "w") as f:
        json.dump(vars(args), f, indent=1)

    bus = Bus(log, trust, hub, busmon, args)
    bus.start()
    lines = queue.Queue()
    board = lsh.Serial(args.device, log, lines)
    board.module = "sensor_node"
    board.opts = json.dumps({"mode": args.mode})
    if not board.launch():
        sys.exit("no REPL prompt")
    rows = []
    end = time.time() + args.minutes * 60 + 20
    try:
        while time.time() < end:
            try:
                t, text = lines.get(timeout=1)
            except queue.Empty:
                continue
            log.line(t, text)
            if text.startswith("NODE-START "):
                st = json.loads(text[11:])
                bus.board_ip = st["ip"]
                bus.reset()
                print(text, flush=True)
            elif text.startswith("NODE "):
                b = json.loads(text[5:])
                rows.append((b, bus.reset()))
                print("min %d: hs %s crypto %s hb worst %s touch worst %s errors %d floor %s" % (
                    len(rows), b["hs"], b["crypto_ms"], b["worst"].get("hb"),
                    b["worst"].get("touch"), b["errors"], b.get("floor")), flush=True)
            elif lsh.CRASH_RE.search(text) or "Error" in text:
                log.event("BOARD", text)
    except KeyboardInterrupt:
        pass
    board.stop()
    summarize(rows, start, log)


if __name__ == "__main__":
    main()
