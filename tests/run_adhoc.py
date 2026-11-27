#!/usr/bin/env python3
"""Prepare a board and run one of the on-device tests in tests/ad-hoc/.

    python tests/run_adhoc.py --list
    python tests/run_adhoc.py [-d PORT] [--log] [--no-sync] [--keep-main] NAME [ARGS...]

NAME is a script in tests/ad-hoc/, with or without ``.py`` (``gc-race``,
``rp2-core1-hazards``). First the board is synced:

- ``src/lib/mpexec`` goes to ``/lib/mpexec``, copying only files whose
  sha256 differs and deleting files (and directories) that are no longer in
  ``src/``;
- copies of ad-hoc scripts left in the board's root by earlier runs are
  deleted;
- a ``/main.py`` identical to ``src/main.py`` (the demo, which ``deploy.py``
  copies) is deleted unless ``--keep-main``. It runs on every soft reset and
  holds core 1 for seconds, which gets in the way of tests.

Then the test runs, chosen by what the script is:

- ``NAME-host.py`` that takes ``-d``: the host driver runs with ``-d PORT``
  and ARGS (it copies its own board script).
- ``NAME-host.py`` that takes ``BOARD_IP``: ``NAME.py`` starts on the board,
  its ``IP <addr>`` line is awaited, the host driver runs with the address
  and ARGS, and the board script is stopped when the host is done.
- a board script with ``def main(``: copied as ``name_with_underscores.py``
  and run as ``main(*ARGS)``. Each ARG is a Python literal if it parses as
  one, else a string; ``key=value`` passes a keyword argument.
- anything else: ``mpremote run`` (no ARGS).

``--log`` also writes the output to ``tests/ad-hoc/soak-logs/`` (gitignored),
named with the time, the test and the board.

mpremote runs through ``tests/mpremote_drain.py``, which reads the port
until the board is quiet before closing it. On a CP2102 (the D1 mini), more
than 130 bytes arriving while the port is closed, such as the banner the
board prints after mpremote's final Ctrl-B, make the link replay old data
after the next open (docs/todos/esp32-repl-hang.md). On a CP210x port, each
call is also preceded by a check for a replay left by something else (plain
mpremote, a host driver). If there is one, the board is hard-reset through
RTS, with the port held open through the boot, which clears it.
"""
import ast
import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time

import click
import serial
from serial.tools import list_ports

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADHOC = os.path.join(ROOT, "tests", "ad-hoc")
LOGS = os.path.join(ADHOC, "soak-logs")
LIB_SRC = os.path.join(ROOT, "src", "lib", "mpexec")
LIB_DST = "/lib/mpexec"
DEMO_MAIN = os.path.join(ROOT, "src", "main.py")
SKIP_DIRS = {"__pycache__"}
SKIP_EXT = (".md", ".pyc")
IP_WAIT_S = 60
CP210X_VID = 0x10C4
REPLAY_PROBE_S = 0.2
REPLAY_BYTES = 4096    # 115200 baud carries ~2.3 KB in REPLAY_PROBE_S; a replay ~120 KB
BOOT_S = 4
MPREMOTE = [sys.executable, os.path.join(ROOT, "tests", "mpremote_drain.py")]
BOARD_GRACE_S = 3      # board output still wanted after the host finishes

HOST, NETWORK, MAIN, PLAIN = "host", "network", "main", "plain"

# Runs on the board: hashes of /lib/mpexec and of the root's .py files.
BOARD_LISTING = r"""
import os, sys, hashlib, binascii, json
def h(p):
    s = hashlib.sha256()
    with open(p, 'rb') as f:
        while True:
            b = f.read(1024)
            if not b:
                break
            s.update(b)
    return binascii.hexlify(s.digest()).decode()
def walk(d, files, dirs):
    try:
        entries = list(os.ilistdir(d))
    except OSError:
        return
    dirs.append(d)
    for e in entries:
        p = d + '/' + e[0]
        if e[1] == 0x4000:
            walk(p, files, dirs)
        else:
            files[p] = h(p)
files = {}
dirs = []
walk('%s', files, dirs)
root = {}
for e in os.ilistdir('/'):
    if e[1] != 0x4000 and e[0].endswith('.py'):
        root['/' + e[0]] = h('/' + e[0])
print('LISTING' + json.dumps({'lib': files, 'dirs': dirs, 'root': root,
                              'machine': sys.implementation._machine,
                              'has_lib': 'lib' in os.listdir('/')}))
""" % LIB_DST


# ---- pure helpers (unit tested in tests/RunAdhocTest.py) ---------------------

def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def local_lib():
    """{board path: sha256} for what should be in /lib/mpexec."""
    out = {}
    for here, subdirs, names in os.walk(LIB_SRC):
        subdirs[:] = sorted(d for d in subdirs if d not in SKIP_DIRS)
        rel = os.path.relpath(here, LIB_SRC)
        for n in sorted(names):
            if n.endswith(SKIP_EXT):
                continue
            board = LIB_DST + ("" if rel == "." else "/" + rel.replace(os.sep, "/")) + "/" + n
            out[board] = sha256_file(os.path.join(here, n))
    return out


def plan_sync(local, remote, remote_dirs, existing=()):
    """What to do to make the board's library match ``local``.

    ``remote`` maps board paths under /lib/mpexec to their sha256,
    ``remote_dirs`` lists the directories there, and ``existing`` names other
    directories known to exist (``/lib``). Returns (mkdirs, copies, removes,
    rmdirs): directories to create (parents first), board paths to copy,
    board paths to delete, and directories to delete (deepest first)."""
    want_dirs = set()
    for path in local:
        parts = path.split("/")[1:-1]          # '', 'lib', 'mpexec', ... -> dirs
        for i in range(1, len(parts) + 1):
            want_dirs.add("/" + "/".join(parts[:i]))
    have_dirs = set(remote_dirs) | set(existing)
    if remote_dirs:
        have_dirs.add("/lib")        # /lib/mpexec exists, so /lib does
    mkdirs = sorted((d for d in want_dirs if d not in have_dirs), key=len)
    copies = sorted(p for p, digest in local.items() if remote.get(p) != digest)
    removes = sorted(p for p in remote if p not in local)
    rmdirs = sorted((d for d in remote_dirs if d not in want_dirs), key=len, reverse=True)
    return mkdirs, copies, removes, rmdirs


def module_name(name):
    return name.replace("-", "_")


def board_copy_names(scripts):
    """Root file names an earlier run (or a host driver) may have left."""
    return {"/" + module_name(n) + ".py" for n in scripts}


def stale_root(root, scripts, demo_digest, keep_main):
    """Root files to delete before a run."""
    ours = board_copy_names(scripts)
    out = sorted(p for p in root if p in ours)
    if not keep_main and root.get("/main.py") == demo_digest:
        out.append("/main.py")
    return out


def parse_main_args(args):
    """ARGS -> (positional, keyword), each value a Python literal if it is
    one, else the string itself."""
    def value(text):
        try:
            return ast.literal_eval(text)
        except (ValueError, SyntaxError):
            return text
    pos, kw = [], {}
    for a in args:
        m = re.match(r"^([A-Za-z_]\w*)=(.*)$", a, re.S)
        if m:
            kw[m.group(1)] = value(m.group(2))
        else:
            if kw:
                raise ValueError("positional argument %r after a keyword one" % a)
            pos.append(value(a))
    return pos, kw


def main_call(module, args):
    pos, kw = parse_main_args(args)
    parts = [repr(v) for v in pos] + ["%s=%r" % (k, v) for k, v in kw.items()]
    return "import {0}; {0}.main({1})".format(module, ", ".join(parts))


def scripts():
    """Board-side script names in tests/ad-hoc/, without .py."""
    return sorted(f[:-3] for f in os.listdir(ADHOC)
                  if f.endswith(".py") and not f.endswith("-host.py"))


def mode_of(name):
    host = os.path.join(ADHOC, name + "-host.py")
    if os.path.exists(host):
        with open(host) as f:
            text = f.read()
        return HOST if re.search(r"""click\.option\(\s*["']-d["']""", text) else NETWORK
    with open(os.path.join(ADHOC, name + ".py")) as f:
        return MAIN if re.search(r"^def main\(", f.read(), re.M) else PLAIN


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


# ---- board and process plumbing ---------------------------------------------

class Output:
    """Prints lines and, with --log, writes them to a file too."""

    def __init__(self):
        self.f = None
        self.lock = threading.Lock()

    def open(self, path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.f = open(path, "w")
        print("logging to", os.path.relpath(path, ROOT))

    def line(self, text):
        with self.lock:
            print(text, flush=True)
            if self.f:
                self.f.write(text + "\n")
                self.f.flush()


def is_replay(nbytes, secs):
    """More bytes than the UART could have carried: the link is replaying."""
    return nbytes > REPLAY_BYTES * secs / REPLAY_PROBE_S


_cp210x = {}


def is_cp210x(port):
    if port not in _cp210x:
        dev = os.path.realpath(port)
        _cp210x[port] = any(p.vid == CP210X_VID and os.path.realpath(p.device) == dev
                            for p in list_ports.comports())
    return _cp210x[port]


def clear_replay(port):
    """On a CP210x port, hard-reset the board if the link is replaying."""
    if not is_cp210x(port):
        return
    for _ in range(2):
        with serial.Serial(port, 115200, timeout=0.05) as s:   # opening doesn't reset
            t0 = time.time()
            n = 0
            while time.time() - t0 < REPLAY_PROBE_S:
                n += len(s.read(65536))
            if not is_replay(n, time.time() - t0):
                return
            print("(%s replaying old data, %d bytes in %.1f s: hard reset)"
                  % (port, n, time.time() - t0), file=sys.stderr, flush=True)
            s.dtr = False
            s.rts = True       # EN low on esptool's auto-reset circuit
            time.sleep(0.2)
            s.rts = False
            # Read the boot output with the port open: arriving while closed,
            # it would set off a new replay.
            t0 = time.time()
            while time.time() - t0 < BOOT_S:
                s.read(65536)
            s.dtr = s.rts = True   # as pyserial opened it, so closing can't reset


def mpremote(port, *args, check=True, timeout=120):
    clear_replay(port)
    r = subprocess.run([*MPREMOTE, "connect", port, *args], capture_output=True,
                       text=True, timeout=timeout)
    if check and r.returncode:
        sys.exit("mpremote %s failed:\n%s%s" % (" ".join(args[:2]), r.stdout, r.stderr))
    return r


def board_listing(port):
    out = mpremote(port, "exec", BOARD_LISTING).stdout
    for line in out.splitlines():
        if line.startswith("LISTING"):
            return json.loads(line[len("LISTING"):])
    sys.exit("no listing from the board:\n" + out)


def sync(port, name, keep_main, out):
    listing = board_listing(port)
    mkdirs, copies, removes, rmdirs = plan_sync(
        local_lib(), listing["lib"], listing["dirs"], ["/lib"] if listing["has_lib"] else [])
    stale = stale_root(listing["root"], scripts(), sha256_file(DEMO_MAIN), keep_main)
    cmds = []
    for d in mkdirs:
        cmds += ["fs", "mkdir", ":" + d, "+"]
    for p in copies:
        local = os.path.join(LIB_SRC, p[len(LIB_DST) + 1:].replace("/", os.sep))
        cmds += ["fs", "cp", local, ":" + p, "+"]
    for p in removes + stale:
        cmds += ["fs", "rm", ":" + p, "+"]
    for d in rmdirs:
        cmds += ["fs", "rmdir", ":" + d, "+"]
    if cmds:
        mpremote(port, *cmds[:-1])
    unchanged = len(local_lib()) - len(copies)
    out.line("sync: %s; mpexec %d copied, %d unchanged, %d removed%s%s" % (
        listing["machine"], len(copies), unchanged, len(removes),
        "; removed from root: " + ", ".join(stale) if stale else "",
        "; dirs removed: " + ", ".join(rmdirs) if rmdirs else ""))
    return listing["machine"]


def stream(cmd, out, prefix=""):
    """Run ``cmd``, passing each output line to ``out``; returns the exit code."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         bufsize=1)
    try:
        for line in p.stdout:
            out.line(prefix + line.rstrip("\n"))
    except KeyboardInterrupt:
        p.terminate()
    return p.wait()


def run_network(port, name, args, out):
    clear_replay(port)
    board = subprocess.Popen([*MPREMOTE, "connect", port, "run", os.path.join(ADHOC, name + ".py")],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    ip = []
    got_ip = threading.Event()

    def pump():
        for line in board.stdout:
            line = line.rstrip("\n")
            out.line("board: " + line)
            m = re.match(r"^IP (\S+)", line)
            if m and not ip:
                ip.append(m.group(1))
                got_ip.set()
        got_ip.set()

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    try:
        if not got_ip.wait(IP_WAIT_S) or not ip:
            out.line("no 'IP <addr>' from the board within %d s" % IP_WAIT_S)
            return 1
        code = stream([sys.executable, os.path.join(ADHOC, name + "-host.py"), ip[0], *args],
                      out, "host: ")
        time.sleep(BOARD_GRACE_S)
        return code
    finally:
        board.terminate()
        board.wait()


def run(port, name, args, out):
    mode = mode_of(name)
    path = os.path.join(ADHOC, name + ".py")
    if mode == HOST:
        clear_replay(port)
        return stream([sys.executable, os.path.join(ADHOC, name + "-host.py"), "-d", port, *args], out)
    if mode == NETWORK:
        return run_network(port, name, args, out)
    if mode == MAIN:
        module = module_name(name)
        mpremote(port, "fs", "cp", path, ":%s.py" % module)
        clear_replay(port)
        return stream([*MPREMOTE, "connect", port, "exec", main_call(module, args)], out)
    if args:
        sys.exit("%s.py has no main(), so it takes no arguments" % name)
    clear_replay(port)
    return stream([*MPREMOTE, "connect", port, "run", path], out)


@click.command(help=__doc__.splitlines()[0],
               context_settings={"help_option_names": ["-h", "--help"],
                                 "ignore_unknown_options": True,
                                 "allow_interspersed_args": False})
@click.option("-d", "--device", default="/dev/ttyACM0", show_default=True)
@click.option("--list", "list_", is_flag=True, help="List the tests and how each runs.")
@click.option("--log", is_flag=True, help="Also write the output to soak-logs/.")
@click.option("--no-sync", is_flag=True, help="Don't touch the board's files first.")
@click.option("--keep-main", is_flag=True, help="Keep the demo /main.py.")
@click.argument("name", required=False)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def main(device, list_, log, no_sync, keep_main, name, args):
    if list_:
        for n in scripts():
            click.echo("%-22s %s" % (n, mode_of(n)))
        return
    if not name:
        raise click.UsageError("NAME is required (see --list)")
    name = name[:-3] if name.endswith(".py") else name
    if name.endswith("-host"):
        name = name[:-5]
    if name not in scripts():
        raise click.UsageError("no tests/ad-hoc/%s.py (see --list)" % name)

    args = list(args)
    out = Output()
    machine = None if no_sync else sync(device, name, keep_main, out)
    if log:
        board = slug(machine or device)
        out.open(os.path.join(LOGS, "%s-%s-%s.log" % (time.strftime("%Y%m%d-%H%M%S"), name, board)))
        out.line("run_adhoc: %s %s on %s (%s)" % (name, " ".join(args), device, machine))
    sys.exit(run(device, name, args, out))


if __name__ == "__main__":
    main()
