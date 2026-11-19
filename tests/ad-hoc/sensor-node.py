# Sensor node: a realistic small-board workload for the second core.
#
# The use case is a d1mini that reads a temperature, uses a touch pad as a
# switch, and puts both on the Outhouse bus. Joining the bus takes the Outhouse
# Framework's peer handshake (cert-first, then HELLO and ACK; see its
# lib/net/core/handshake.py). The expensive half is pure-Python crypto: an
# Ed25519 verify of the peer's cert plus an X25519 ECDH. Today that runs on the
# asyncio loop and blocks the touch poll, the sensor reads and every other link
# while it runs. Here it can run on an mpexec worker instead (mode "thread"),
# on the other core with the mpexec parallel firmware.
#
# The board plays both roles at once:
#   - dialer: it joins the hub (the host), streams readings and switch events,
#     and answers the hub's commands. The hub drops the link now and then, so
#     the board rejoins with a fresh handshake (no key cache).
#   - listener: busmon-style peers (also the host) dial in, handshake, tail the
#     node's messages for a while and leave.
#
# Started by sensor-node-host.py, which puts the crypto modules (compiled to
# .mpy) in /lib/crypto, throwaway test keys in /node.json, and this file as
# /sensor_node.py. Prints one `NODE {json}` line a minute until Ctrl-C.
import sys, gc, json

from mpexec import Executor, probe
from mpexec.compat import asyncio, ticks_ms, ticks_diff

from binascii import hexlify, unhexlify
from crypto import cert as _cert, derive as _derive
from crypto.hmac import hmac_sha256
# cert.verify_cert imports ed25519 lazily. Import it here, on the loop, so the
# worker never runs an import (that would change sys.modules from the other core).
from crypto import ed25519, sha512  # noqa: F401

REPORT_MS = 60000
HEARTBEAT_MS = 5
TOUCH_MS = 20             # a touch switch is polled; this is its response time
TEMP_MS = 1000
HIST_BINS = 51            # 1 ms bins; the last one is >= 50 ms
MAX_FRAME = 4096
VERB, PATH = "CONNECT", "/peer/handshake"


def opts():
    try:
        return SOAK_OPTS or {}  # noqa: F821  (set by the host before import)
    except NameError:
        return {}


OPTS = opts()
MODE = OPTS.get("mode", "thread")      # "thread": the crypto runs on mpexec; "blocking": on the loop


def mem_free():
    f = getattr(gc, "mem_free", None)
    return f() if f else None


def gc_stops():
    try:
        import esp32
        return [list(c) for c in esp32.gc_stop_stats(True)]
    except (ImportError, AttributeError):
        return None


# ---- the job: bytes and plain dicts in, bytes out; nothing shared is written ----

def peer_key(peer_cert, trust_key, priv, self_id):
    """Verify the peer's CA-signed cert, then derive the pairwise key K. This is
    the ~1 s of pure-Python crypto per handshake. None when the cert is bad."""
    if not _cert.verify_cert(peer_cert, trust_key):
        return None
    return _derive.derive_pairwise_key(priv, unhexlify(peer_cert["pub"]),
                                       self_id, peer_cert["board_id"])


def timed_peer_key(*args):
    t = ticks_ms()
    k = peer_key(*args)
    return k, ticks_diff(ticks_ms(), t)


# ---- framing (the Outhouse Framework's lib/net/core/frames.py format) ----

async def write_frame(writer, obj):
    data = json.dumps(obj).encode()
    writer.write(len(data).to_bytes(4, "big") + data)
    await writer.drain()


async def read_frame(reader, limit=MAX_FRAME):
    n = int.from_bytes(await reader.readexactly(4), "big")
    if n <= 0 or n > limit:
        raise ValueError("frame length")
    return json.loads(await reader.readexactly(n))


def mac(k, *parts):
    return hexlify(hmac_sha256(k, "\n".join(str(p) for p in parts))).decode()


def nonce():
    import os
    return hexlify(os.urandom(16)).decode()


class Stats:
    def __init__(self):
        self.hist = {}
        self.worst = {}

    def late(self, name, ms):
        h = self.hist.get(name)
        if h is None:
            h = self.hist[name] = [0] * HIST_BINS
            self.worst[name] = 0
        h[ms if ms < HIST_BINS else HIST_BINS - 1] += 1
        if ms > self.worst[name]:
            self.worst[name] = ms

    def take(self):
        r = {"hist": self.hist, "worst": self.worst}
        self.hist, self.worst = {}, {}
        return r


class Node:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cert = cfg["cert"]
        self.id = self.cert["board_id"]
        self.priv = unhexlify(cfg["priv"])
        self.trust = cfg["trust_key"]
        self.ex = None
        self.links = []            # (writer, k) of authenticated links
        self.seq = 0
        self.stats = Stats()
        self.hs = {"dial": [0, 0], "listen": [0, 0]}     # ok, failed
        self.crypto_ms = []        # per handshake, this minute
        self.job_ms = []           # the job alone, this minute
        self.inflight = 0
        self.overlap = 0           # running total
        self.hs_ms = []            # whole handshake, this minute
        self.sent = 0
        self.commands = 0
        self.touches = 0
        self.switch = False
        self.temp = None
        self.errors = 0
        self.first_error = None
        self.t0 = ticks_ms()

    def error(self, where, e):
        self.errors += 1
        if self.first_error is None:
            self.first_error = {"t": ticks_diff(ticks_ms(), self.t0), "where": where, "exc": repr(e)}

    async def crypto(self, peer_cert):
        """crypto_ms is the handshake's wait for its key, queueing included;
        job_ms is the job alone, timed where it runs; overlap counts the
        handshakes that found another one's crypto still running."""
        t = ticks_ms()
        if self.inflight:
            self.overlap += 1
        self.inflight += 1
        try:
            if MODE == "thread":
                k, ms = await self.ex.run(timed_peer_key, peer_cert, self.trust, self.priv, self.id)
            else:
                k, ms = timed_peer_key(peer_cert, self.trust, self.priv, self.id)
        finally:
            self.inflight -= 1
        self.crypto_ms.append(ticks_diff(ticks_ms(), t))
        self.job_ms.append(ms)
        return k

    # ---- the handshake, both roles ----

    async def dial_handshake(self, reader, writer):
        opening = await read_frame(reader)
        peer = opening["cert"]
        k = await self.crypto(peer)
        if k is None:
            return None
        ts, n = ticks_ms(), nonce()
        await write_frame(writer, {"cert": self.cert, "ts": ts, "nonce": n,
                                   "sig": mac(k, VERB, PATH, ts, n)})
        ack = await read_frame(reader)
        if ack.get("sig") != mac(k, ack.get("body", ""), n):
            return None
        return k

    async def listen_handshake(self, reader, writer):
        await write_frame(writer, {"cert": self.cert})
        hello = await read_frame(reader)
        k = await self.crypto(hello["cert"])
        if k is None or hello.get("sig") != mac(k, VERB, PATH, hello["ts"], hello["nonce"]):
            return None
        body = json.dumps({"board_id": self.id, "env": self.cert["env"]})
        await write_frame(writer, {"cert": self.cert, "body": body, "sig": mac(k, body, hello["nonce"])})
        return k

    async def publish(self, topic, value):
        self.seq += 1
        msg = {"topic": topic, "value": value, "seq": self.seq, "t": ticks_ms()}
        for writer, k in list(self.links):
            m = dict(msg)
            m["mac"] = mac(k, topic, m["seq"], m["t"])
            try:
                await write_frame(writer, m)
                self.sent += 1
            except OSError:
                pass    # its reader sees the close and drops the link

    async def serve_link(self, reader, writer, k):
        link = (writer, k)
        self.links.append(link)
        try:
            await self.publish("device.switch", {"on": self.switch})
            while True:
                f = await read_frame(reader)
                if f.get("mac") != mac(k, f.get("topic"), f.get("seq")):
                    raise ValueError("bad mac")
                if f.get("topic") == "command.device.relay":
                    self.commands += 1
                    await self.publish("device.relay", {"ack": f["seq"]})
        finally:
            self.links.remove(link)

    async def link(self, role, reader, writer):
        t = ticks_ms()
        try:
            k = await asyncio.wait_for((self.dial_handshake if role == "dial" else
                                        self.listen_handshake)(reader, writer), 30)
            self.hs[role][0 if k else 1] += 1
            if k:
                self.hs_ms.append(ticks_diff(ticks_ms(), t))
                await self.serve_link(reader, writer, k)
        except (OSError, EOFError, ValueError, KeyError, asyncio.TimeoutError) as e:
            if not isinstance(e, (OSError, EOFError)):   # a dropped link is normal here
                self.error(role, e)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def dialer(self):
        while True:
            try:
                reader, writer = await asyncio.open_connection(self.cfg["hub_host"], self.cfg["hub_port"])
            except OSError:
                await asyncio.sleep(2)
                continue
            await self.link("dial", reader, writer)
            await asyncio.sleep(1)

    async def accept(self, reader, writer):
        await self.link("listen", reader, writer)

    # ---- sensors and the loop's own timing ----

    async def heartbeat(self):
        due = ticks_ms() + HEARTBEAT_MS
        while True:
            await asyncio.sleep_ms(HEARTBEAT_MS)
            now = ticks_ms()
            self.stats.late("hb", max(0, ticks_diff(now, due)))
            due = now + HEARTBEAT_MS

    async def touch(self):
        pad = None
        try:
            from machine import TouchPad, Pin
            pad = TouchPad(Pin(self.cfg.get("touch_pin", 4)))
            base = pad.read()
        except (ImportError, ValueError, OSError):
            base = None
        pressed = False
        due = ticks_ms() + TOUCH_MS
        while True:
            await asyncio.sleep_ms(TOUCH_MS)
            now = ticks_ms()
            self.stats.late("touch", max(0, ticks_diff(now, due)))
            due = now + TOUCH_MS
            if pad is None:
                continue
            v = pad.read()
            down = v < base * 2 // 3       # a finger lowers the count
            if down and not pressed:
                self.touches += 1
                self.switch = not self.switch
                await self.publish("interrupt.touch.click", {"on": self.switch})
            elif not down:
                base = (base * 15 + v) // 16
            pressed = down

    async def temperature(self):
        read = None
        try:
            import esp32
            read = getattr(esp32, "mcu_temperature", None)
            if read is None:
                raw = esp32.raw_temperature          # classic ESP32: Fahrenheit, raw

                def read():
                    return round((raw() - 32) / 1.8, 1)
        except (ImportError, AttributeError):
            read = None
        if read is None:
            try:                                     # rp2: the on-chip sensor on ADC 4
                from machine import ADC
                adc = ADC(4)

                def read():
                    return round(27 - (adc.read_u16() * 3.3 / 65535 - 0.706) / 0.001721, 1)
            except (ImportError, ValueError):
                read = None                          # no on-chip sensor: a fixed reading
        due = ticks_ms() + TEMP_MS
        while True:
            await asyncio.sleep_ms(TEMP_MS)
            now = ticks_ms()
            self.stats.late("temp", max(0, ticks_diff(now, due)))
            due = now + TEMP_MS
            self.temp = read() if read else 20.0
            await self.publish("sensor.temp", {"value": self.temp})

    async def reporter(self):
        while True:
            await asyncio.sleep_ms(REPORT_MS)
            r = {"up_s": ticks_diff(ticks_ms(), self.t0) // 1000, "mode": MODE,
                 "hs": self.hs, "crypto_ms": self.crypto_ms, "job_ms": self.job_ms,
                 "overlap": self.overlap, "hs_ms": self.hs_ms,
                 "links": len(self.links), "sent": self.sent, "commands": self.commands,
                 "touches": self.touches, "temp": self.temp, "errors": self.errors,
                 "first_error": self.first_error, "mem_free": mem_free(),
                 "gc_stops": gc_stops()}
            r.update(self.stats.take())
            gc.collect()
            r["floor"] = mem_free()
            print("NODE " + json.dumps(r))
            self.crypto_ms, self.job_ms, self.hs_ms = [], [], []

    async def guard(self, name, fn):
        while True:
            try:
                await fn()
            except Exception as e:
                self.error(name, e)
                await asyncio.sleep(1)

    async def run(self, ip):
        caps = probe()
        self.ex = Executor(backend="thread")
        self.ex.start()
        server = await asyncio.start_server(self.accept, "0.0.0.0", self.cfg["listen_port"])
        gc.collect()
        print("NODE-START " + json.dumps({
            "threading": caps.threading, "cores": caps.cores, "machine": machine_name(),
            "ip": ip, "port": self.cfg["listen_port"], "mode": MODE, "floor": mem_free(),
            "sha512_native": sha512.is_native()}))
        self.t0 = ticks_ms()
        tasks = [asyncio.create_task(self.guard(n, getattr(self, n)))
                 for n in ("dialer", "heartbeat", "touch", "temperature", "reporter")]
        try:
            await asyncio.gather(*tasks)
        finally:
            server.close()


def machine_name():
    import os
    return os.uname().machine


def lan_up():
    """WiFi when /wifi.json ({"ssid": ..., "key": ...}) exists, else Ethernet:
    a WIZnet EVB-Pico's W6100/W5500 or the Olimex ESP32-P4-DevKit's IP101. The
    same as long-soak.py's lan_up(), which can't be imported: importing
    long_soak runs the soak."""
    import network, machine, time
    try:
        with open("/wifi.json") as f:
            cfg = json.load(f)
    except OSError:
        cfg = None
    if cfg and hasattr(network, "WLAN"):
        nic = network.WLAN(network.STA_IF)
        nic.active(True)
        if not nic.isconnected():
            nic.connect(cfg["ssid"], cfg["key"])
    elif hasattr(network, "WIZNET6K") or hasattr(network, "WIZNET5K"):
        # W6100 or W5500/W5100S EVB-Pico: the board's SPI pins by default
        nic = (getattr(network, "WIZNET6K", None) or network.WIZNET5K)()
        nic.active(True)
        if hasattr(nic, "ipconfig"):
            nic.ipconfig(dhcp4=True)
        else:                            # WIZnet's TOE builds: ifconfig only
            nic.ifconfig("dhcp")
    else:
        nic = network.LAN(mdc=machine.Pin(31), mdio=machine.Pin(52), power=machine.Pin(51),
                          phy_type=network.PHY_IP101, phy_addr=1,
                          ref_clk=machine.Pin(50), ref_clk_mode=machine.Pin.IN)
        nic.active(True)
    def addr():
        return nic.ipconfig("addr4")[0] if hasattr(nic, "ipconfig") else nic.ifconfig()[0]
    for _ in range(300):
        if nic.isconnected() and addr() != "0.0.0.0":
            try:
                nic.config(pm=nic.PM_NONE)       # WiFi power save adds tens of ms per packet
            except (AttributeError, ValueError):
                pass
            return addr()
        time.sleep_ms(100)
    return None


def main():
    ip = lan_up()
    with open("/node.json") as f:
        cfg = json.load(f)
    asyncio.new_event_loop()
    try:
        asyncio.run(Node(cfg).run(ip))
    except KeyboardInterrupt:
        print("NODE-STOP")


main()
