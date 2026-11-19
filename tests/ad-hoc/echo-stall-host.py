# Host side of tests/ad-hoc/echo-stall.py: N concurrent echo clients (one
# thread each) sending random payloads of LO-HI bytes (default 1-8 KB) for
# SECONDS, checking every echo. Prints any round trip over 1 s, then per client
# the messages, KB/s and worst round trip.
#   python tests/ad-hoc/echo-stall-host.py BOARD_IP N SECONDS [LO HI]
import socket, sys, time, os, random, threading
ip = sys.argv[1]; n = int(sys.argv[2]); dur = float(sys.argv[3])
lo = int(sys.argv[4]) if len(sys.argv) > 4 else 1024; hi = int(sys.argv[5]) if len(sys.argv) > 5 else 8192
end = time.time() + dur; stats = []
def client(i):
    worst = 0; cnt = 0; nbytes = 0
    try:
        s = socket.create_connection((ip, 7008), timeout=15)
        while time.time() < end:
            p = os.urandom(random.randint(lo, hi)); t = time.time(); s.sendall(p); got = b""
            while len(got) < len(p):
                c = s.recv(len(p) - len(got))
                if not c: raise RuntimeError("closed")
                got += c
            if got != p: raise RuntimeError("mismatch")
            rt = time.time() - t; worst = max(worst, rt); cnt += 1; nbytes += len(p)
            if rt > 1: print("client %d slow rtt %.1f s at %s" % (i, rt, time.strftime("%T")), flush=True)
    except Exception as e:
        print("client %d %r at %s" % (i, e, time.strftime("%T")), flush=True)
    stats.append((i, cnt, nbytes, worst))
ts = [threading.Thread(target=client, args=(i,)) for i in range(n)]
[t.start() for t in ts]; [t.join() for t in ts]
for i, cnt, nb, w in sorted(stats):
    print("client %d msgs %d %.0f KB/s worst rtt %.2f s" % (i, cnt, nb / 1024 / dur, w))
