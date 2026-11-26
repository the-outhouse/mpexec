# Host side of tests/ad-hoc/toe-poll.py: one case per run (restart the board
# script between cases, so each starts from a fresh listener).
#   python tests/ad-hoc/toe-poll-host.py BOARD_IP CASE
# Cases:
#   held     a stays open; can b connect and echo beside it?
#   byeclose a asks the board to close (BYE), then b connects
#   peerclose a closes from the host side; is it seen? then b tries to connect
#   silent   a connects and stays silent 3 s before sending (accept readiness)
#   four     4 clients open together, 20 rounds of 4 KB echoes in turn
#   serial   10 short connections in a row, each closed with BYE
import os, socket, time

import click

ip = None; T0 = time.time()

def say(*a):
    print("%6.1f" % (time.time() - T0), *a, flush=True)

def conn(name):
    try:
        s = socket.create_connection((ip, 7008), timeout=3); say(name, "connected"); return s
    except Exception as e:
        say(name, "connect failed:", repr(e)); return None

def echo(s, name, size=64, quiet=False):
    p = os.urandom(size); got = b""
    try:
        s.sendall(p)
        while len(got) < len(p):
            c = s.recv(len(p) - len(got))
            if not c: say(name, "closed by board"); return False
            got += c
    except Exception as e:
        say(name, "echo of", size, "failed:", repr(e), "got", len(got)); return False
    ok = got == p
    if not (quiet and ok): say(name, "echo of", size, "ok" if ok else "MISMATCH")
    return ok

def bye(s, name):
    s.sendall(b"BYE"); s.settimeout(3)
    try:
        say(name, "after BYE, recv gives", s.recv(16))
    except Exception as e:
        say(name, "after BYE:", repr(e))
    s.close()

def retry(name, n=5):
    for i in range(n):
        s = conn("%s try %d" % (name, i + 1))
        if s: return s
        time.sleep(1)

CASES = ("held", "byeclose", "peerclose", "silent", "four", "serial")


@click.command(context_settings={"help_option_names": ["-h", "--help"]})
@click.argument("board_ip")
@click.argument("which", metavar="CASE", type=click.Choice(CASES))
def main(board_ip, which):
    """Run one CASE against toe-poll.py on BOARD_IP (cases above)."""
    global ip, T0
    ip = board_ip; T0 = time.time()
    if which == "held":
        a = conn("a"); echo(a, "a"); b = conn("b")
        if b: echo(b, "b"); echo(a, "a"); echo(b, "b"); bye(b, "b")
        bye(a, "a")
    elif which == "byeclose":
        a = conn("a"); echo(a, "a"); bye(a, "a"); time.sleep(1)
        b = retry("b")
        if b: echo(b, "b"); bye(b, "b")
    elif which == "peerclose":
        a = conn("a"); echo(a, "a"); a.close(); say("a closed by host; waiting 4 s"); time.sleep(4)
        b = retry("b")
        if b: echo(b, "b"); bye(b, "b")
    elif which == "silent":
        a = conn("a"); say("a silent for 3 s"); time.sleep(3); echo(a, "a"); bye(a, "a")
    elif which == "four":
        cs = [conn("c%d" % i) for i in range(4)]; good = [0] * 4; dead = set(); t = time.time()
        for i, s in enumerate(cs):
            if s is None: dead.add(i)
        for r in range(20):
            for i, s in enumerate(cs):
                if i in dead: continue
                if echo(s, "c%d" % i, 4096, quiet=True): good[i] += 1
                else: dead.add(i)
        say("good echoes per client", good, "in %.1f s" % (time.time() - t))
        for i, s in enumerate(cs):
            if s and i not in dead: bye(s, "c%d" % i)
    elif which == "serial":
        for i in range(10):
            s = conn("s%d" % i)
            if s: echo(s, "s%d" % i); bye(s, "s%d" % i)
            time.sleep(0.3)
    say("=== done")


if __name__ == "__main__":
    main()
