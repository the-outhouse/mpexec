# Host side of tests/ad-hoc/echo-stall.py: N concurrent echo clients (one
# thread each) sending random payloads of LO-HI bytes (default 1-8 KB) for
# SECONDS, checking every echo. Prints any round trip over 1 s, then per client
# the messages, KB/s, worst round trip, and the bytes it sent and got back.
# The 60 s socket timeout outlasts any stall, so a client that times out is
# missing bytes for good: compare "sent" with the board's "claimed written".
#   python tests/ad-hoc/echo-stall-host.py BOARD_IP N SECONDS [LO HI]
import os, random, socket, threading, time

import click


def client(i, ip, end, lo, hi, stats):
    worst = 0; cnt = 0; sent = 0; recvd = 0; err = ""
    try:
        s = socket.create_connection((ip, 7008), timeout=60)
        while time.time() < end:
            p = os.urandom(random.randint(lo, hi)); t = time.time(); s.sendall(p); sent += len(p); got = b""
            while len(got) < len(p):
                c = s.recv(len(p) - len(got))
                if not c: raise RuntimeError("closed")
                got += c; recvd += len(c)
            if got != p: raise RuntimeError("mismatch")
            rt = time.time() - t; worst = max(worst, rt); cnt += 1
            if rt > 1: print("client %d slow rtt %.1f s at %s" % (i, rt, time.strftime("%T")), flush=True)
        s.close()
    except Exception as e:
        err = " %r at %s" % (e, time.strftime("%T"))
    stats.append((i, cnt, recvd, worst, sent, err))


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("board_ip")
@click.argument("n", type=int)
@click.argument("seconds", type=float)
@click.argument("lo", type=int, default=1024)
@click.argument("hi", type=int, default=8192)
def main(board_ip, n, seconds, lo, hi):
    """N echo clients against echo-stall.py on BOARD_IP for SECONDS."""
    end = time.time() + seconds; stats = []
    ts = [threading.Thread(target=client, args=(i, board_ip, end, lo, hi, stats)) for i in range(n)]
    [t.start() for t in ts]; [t.join() for t in ts]
    for i, cnt, recvd, w, sent, err in sorted(stats):
        print("client %d msgs %d %.0f KB/s worst rtt %.2f s, sent %d got back %d (%d missing)%s"
              % (i, cnt, recvd / 1024 / seconds, w, sent, recvd, sent - recvd, err))


if __name__ == "__main__":
    main()
