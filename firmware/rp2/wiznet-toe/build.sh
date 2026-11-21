#!/usr/bin/env bash
# Build WIZnet's TOE firmware (the chip's own TCP/IP stack, MICROPY_PY_LWIP=0)
# for a WIZnet EVB-Pico board, from WIZnet's v1.29.0-WIZnet-timeout source,
# with toe-sockets.patch applied (see README.md next to this script).
#
#   firmware/rp2/wiznet-toe/build.sh                 # W6100-EVB-Pico2, patched
#   PATCH=0 firmware/rp2/wiznet-toe/build.sh         # the same source, unpatched
#   STACK=lwip firmware/rp2/wiznet-toe/build.sh      # WIZnet's lwIP build (no patch)
#   SW_SPIN_LOCKS=0 ...                               # RP2350 hardware spinlocks
#
#   UPSTREAM=1 PATCH=0 BOARD=W5500_EVB_PICO ...       # stock MicroPython v1.29.0 instead
#   EXTRA_PATCH="firmware/rp2/atomic-nowait.patch firmware/rp2/e2-safe-spinlock.patch" ...
#                                                     # more patches on top, in order
#
# The image lands in firmware/rp2/build/[UPSTREAM-]<TOE|LWIP>-<BOARD>-<patched|stock>[-hwspin].uf2.
# UPSTREAM=1 builds micropython/micropython at v1.29.0 (source cached in
# firmware/rp2/build/upstream). Its W5500/W5100S boards use network_wiznet5k.c,
# which toe-sockets.patch doesn't cover, so use PATCH=0 there.
# SW_SPIN_LOCKS=0 builds with PICO_USE_SW_SPIN_LOCKS=0: the SIO spinlocks
# the pico-sdk avoids on RP2350 because of erratum RP2350-E2. Only for testing
# docs/issues/rp2350-poll-spin.md.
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
STACK="${STACK:-toe}"
SW_SPIN_LOCKS="${SW_SPIN_LOCKS:-}"
RUNTIME="${RUNTIME:-podman}"
IMAGE="${IMAGE:-mpexec-rp2-build}"
WORK="$HERE/../build"
SRC="$WORK/wiznet"
NAME_PREFIX=""
if [ "${UPSTREAM:-0}" = 1 ]; then
    REPO=https://github.com/micropython/micropython
    BRANCH=refs/tags/v1.29.0:refs/tags/v1.29.0
    REF=v1.29.0
    SRC="$WORK/upstream"
    NAME_PREFIX=UPSTREAM-
fi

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

BOARD_CMAKE="$SRC/ports/rp2/boards/$BOARD/mpconfigboard.cmake"
LABEL=stock
if [ "$STACK" = toe ]; then
    # TOE: the board files hard-code lwIP.
    PREFIX=TOE
    sed -i 's/^set(MICROPY_PY_LWIP 1)/set(MICROPY_PY_LWIP 0)/' "$BOARD_CMAKE"
    grep -q '^set(MICROPY_PY_LWIP 0)' "$BOARD_CMAKE"
    if [ "$PATCH" = 1 ]; then
        git -C "$SRC" apply "$HERE/toe-sockets.patch"
        LABEL=patched
    fi
else
    PREFIX=LWIP    # the board as WIZnet ships it; the patch only touches TOE code
    grep -q '^set(MICROPY_PY_LWIP 1)' "$BOARD_CMAKE"
fi
for extra in ${EXTRA_PATCH:-}; do    # more patches on top, in order (space-separated)
    git -C "$SRC" apply "$(realpath "$extra")"
    LABEL="$LABEL-$(basename "$extra" .patch)"
done
if [ "$SW_SPIN_LOCKS" = 0 ]; then
    echo 'list(APPEND MICROPY_DEF_BOARD PICO_USE_SW_SPIN_LOCKS=0)' >> "$BOARD_CMAKE"
    LABEL="$LABEL-hwspin"
fi

"$RUNTIME" run --rm -v "$SRC:/mp:Z" -e BOARD="$BOARD" "$IMAGE" bash -c '
    set -euo pipefail
    git config --global --add safe.directory "*"
    make -C /mp/mpy-cross -j"$(nproc)" >/dev/null
    make -C /mp/ports/rp2 BOARD="$BOARD" submodules >/dev/null
    rm -rf /mp/ports/rp2/build-"$BOARD"    # a cached build would keep the old defines
    make -C /mp/ports/rp2 BOARD="$BOARD" -j"$(nproc)" 2>&1 | grep -E "warning|error|Error" | grep -v "^make" || true
'

OUT="$WORK/$NAME_PREFIX$PREFIX-$BOARD-$LABEL.uf2"
cp "$SRC/ports/rp2/build-$BOARD/firmware.uf2" "$OUT"
echo "Built $OUT"
sha256sum "$OUT"
