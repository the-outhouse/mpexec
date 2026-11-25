#!/usr/bin/env bash
# Build rp2 firmware for a WIZnet EVB-Pico board from the-outhouse/micropython
# (see ../../fork-checkout.sh), by default in TOE mode: the chip's own TCP/IP
# stack, MICROPY_PY_LWIP=0 (see README.md next to this script).
#
#   firmware/rp2/wiznet-toe/build.sh                  # W6100-EVB-Pico2, TOE, mpexec-wiznet-v1.29
#   BOARD=W5500_EVB_PICO firmware/rp2/wiznet-toe/build.sh   # W5500-EVB-Pico(-PoE), RP2040
#   STACK=lwip ...                                    # the board's lwIP build instead
#   SW_SPIN_LOCKS=0 ...                               # RP2350 hardware spinlocks (testing only)
#
#   REF=wiznet-toe-sockets~1 ...                      # WIZnet's v1.29.0-WIZnet-timeout, unfixed
#   REF=wiznet-toe-sockets ...                        # WIZnet's + the TOE fix alone
#   REF=v1.29.0 BOARD=W5500_EVB_PICO ...              # stock MicroPython
#   REF=mpexec-v1.29 BOARD=W5500_EVB_PICO ...         # v1.29.0 + the rp2 fixes
#
# REF is a branch, tag or commit of the fork, or an upstream or WIZnet tag.
# The WIZnet-based refs (mpexec-wiznet-v1.29, wiznet-toe-sockets) carry the
# W6100 boards and network_wiznet6k.c; stock MicroPython has the W5500 and
# W5100S boards, whose network_wiznet5k.c the TOE fix doesn't cover.
#
# The image lands in firmware/rp2/build/<TOE|LWIP>-<BOARD>-<REF>[-hwspin].uf2.
# SW_SPIN_LOCKS=0 builds with PICO_USE_SW_SPIN_LOCKS=0: the SIO spinlocks the
# pico-sdk avoids on RP2350 because of erratum RP2350-E2. Only for testing
# docs/issues/rp2350-poll-spin.md.
#
# Needs podman (or docker via RUNTIME=docker) and network access. The source
# is cached in firmware/rp2/build/micropython, which is gitignored; delete it
# to start clean. The toolchain image is built from the Containerfile here.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/../../fork-checkout.sh"
REF="${REF:-mpexec-wiznet-v1.29}"
BOARD="${BOARD:-W6100_EVB_PICO2}"
STACK="${STACK:-toe}"
SW_SPIN_LOCKS="${SW_SPIN_LOCKS:-}"
RUNTIME="${RUNTIME:-podman}"
IMAGE="${IMAGE:-mpexec-rp2-build}"
WORK="$HERE/../build"
SRC="$WORK/micropython"

mkdir -p "$WORK"
if ! "$RUNTIME" image exists "$IMAGE" 2>/dev/null; then
    "$RUNTIME" build -q -t "$IMAGE" -f "$HERE/Containerfile" "$HERE"
fi
fork_checkout "$SRC" "$REF"

BOARD_CMAKE="$SRC/ports/rp2/boards/$BOARD/mpconfigboard.cmake"
LABEL="$(ref_label "$REF")"
if [ "$STACK" = toe ]; then
    # TOE: the board files hard-code lwIP.
    PREFIX=TOE
    sed -i 's/^set(MICROPY_PY_LWIP \(1\|ON\))/set(MICROPY_PY_LWIP 0)/' "$BOARD_CMAKE"
    grep -q '^set(MICROPY_PY_LWIP 0)' "$BOARD_CMAKE"
else
    PREFIX=LWIP    # the board as it ships (WIZnet boards say 1, the Pico W boards ON)
    grep -q '^set(MICROPY_PY_LWIP \(1\|ON\))' "$BOARD_CMAKE"
fi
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

OUT="$WORK/$PREFIX-$BOARD-$LABEL.uf2"
cp "$SRC/ports/rp2/build-$BOARD/firmware.uf2" "$OUT"
echo "Built $OUT"
sha256sum "$OUT"
