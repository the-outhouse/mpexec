#!/usr/bin/env python3
"""Copy src/ to a MicroPython board with mpremote.

    ./deploy.py                   # auto-detect the board
    ./deploy.py -d /dev/ttyACM0   # target a specific serial device
    ./deploy.py --dry-run         # list what would be copied; copy nothing
    ./deploy.py --run             # run main.py after copying (output streams back)

Skips __pycache__/ and *.md, which the Outhouse Framework learnt the hard way
roughly doubles a naive `mpremote cp -r`. Deliberately minimal — see
docs/todos/tooling.md for when to borrow the Outhouse Framework's full deploy tool.

Requires the project's dependencies (pip install -r requirements.in).
"""
import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "src")
SKIP_DIRS = {"__pycache__", ".claude"}
SKIP_EXT = (".md", ".pyc")


def staged():
    """(dirs, files) relative to src/, in copy order."""
    dirs, files = [], []
    for here, subdirs, names in os.walk(SRC):
        subdirs[:] = sorted(d for d in subdirs if d not in SKIP_DIRS)
        rel = os.path.relpath(here, SRC)
        if rel != ".":
            dirs.append(rel)
        files.extend(os.path.normpath(os.path.join(rel, n)) for n in sorted(names)
                     if not n.endswith(SKIP_EXT))
    return dirs, files


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-d", "--device", help="serial device (default: auto)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--run", action="store_true", help="run main.py afterwards")
    args = parser.parse_args()

    dirs, files = staged()
    if args.dry_run:
        print("\n".join(files))
        return

    cmd = ["mpremote"]
    if args.device:
        cmd += ["connect", args.device]
    # `fs cp` won't create parent dirs and `fs mkdir` fails on existing ones,
    # so make the tree on-device first, tolerating dirs that already exist.
    mkdirs = "import os\nfor d in {!r}:\n try: os.mkdir(d)\n except OSError: pass".format(dirs)
    cmd += ["exec", mkdirs]
    for f in files:
        cmd += ["+", "fs", "cp", os.path.join(SRC, f), ":" + f]
    if args.run:
        cmd += ["+", "run", os.path.join(SRC, "main.py")]
    else:
        cmd += ["+", "soft-reset"]
    sys.exit(subprocess.call(cmd))


if __name__ == "__main__":
    main()
