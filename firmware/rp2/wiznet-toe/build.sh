#!/usr/bin/env bash
# Build WIZnet's TOE firmware (the chip's own TCP/IP stack, MICROPY_PY_LWIP=0)
# for a WIZnet EVB-Pico board, from WIZnet's v1.29.0-WIZnet-timeout source,
# with toe-sockets.patch applied (see README.md next to this script).
#
#   firmware/rp2/wiznet-toe/build.sh                 # W6100-EVB-Pico2, patched
#   PATCH=0 firmware/rp2/wiznet-toe/build.sh         # the same source, unpatched
#
# The image lands in firmware/rp2/build/TOE-<BOARD>-<patched|stock>.uf2.
#
# Needs podman (or docker via RUNTIME=docker) and network access. The source
# is cached in firmware/rp2/build/wiznet, which is gitignored; delete it to
# start clean. The toolchain image is built from the Containerfile here.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="${REPO:-https://github.com/WIZnet-ioNIC/WIZnet-EVB-Pico-micropython}"
BRANCH="${BRANCH:-fix-wiznet-timeout}"
REF="${REF:-7395f74085f9fd49b583985495d1b28de289d987}"   # the v1.29.0-WIZnet-timeout release
BOARD="${BOARD:-W6100_EVB_PICO2}"
PATCH="${PATCH:-1}"
RUNTIME="${RUNTIME:-podman}"
IMAGE="${IMAGE:-mpexec-rp2-build}"
WORK="$HERE/../build"
SRC="$WORK/wiznet"

mkdir -p "$WORK"
if ! "$RUNTIME" image exists "$IMAGE" 2>/dev/null; then
    "$RUNTIME" build -q -t "$IMAGE" -f "$HERE/Containerfile" "$HERE"
fi
if [ ! -d "$SRC/.git" ]; then
    git init -q "$SRC"
    git -C "$SRC" remote add origin "$REPO"
    git -C "$SRC" fetch -q --depth 50 origin "$BRANCH"
fi
git -C "$SRC" checkout -q -f "$REF"
git -C "$SRC" checkout -q -- extmod ports    # drop any earlier patch or TOE edit

# TOE: the board files hard-code lwIP.
sed -i 's/^set(MICROPY_PY_LWIP 1)/set(MICROPY_PY_LWIP 0)/' "$SRC/ports/rp2/boards/$BOARD/mpconfigboard.cmake"
grep -q '^set(MICROPY_PY_LWIP 0)' "$SRC/ports/rp2/boards/$BOARD/mpconfigboard.cmake"
LABEL=stock
if [ "$PATCH" = 1 ]; then
    git -C "$SRC" apply "$HERE/toe-sockets.patch"
    LABEL=patched
fi

"$RUNTIME" run --rm -v "$SRC:/mp:Z" -e BOARD="$BOARD" "$IMAGE" bash -c '
    set -euo pipefail
    git config --global --add safe.directory "*"
    make -C /mp/mpy-cross -j"$(nproc)" >/dev/null
    make -C /mp/ports/rp2 BOARD="$BOARD" submodules >/dev/null
    make -C /mp/ports/rp2 BOARD="$BOARD" -j"$(nproc)" 2>&1 | grep -E "warning|error|Error" | grep -v "^make" || true
'

OUT="$WORK/TOE-$BOARD-$LABEL.uf2"
cp "$SRC/ports/rp2/build-$BOARD/firmware.uf2" "$OUT"
echo "Built $OUT"
sha256sum "$OUT"
