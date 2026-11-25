#!/usr/bin/env bash
# Build the mpexec "parallel" firmware for a dual-core ESP32 board: MicroPython
# with no GIL and _thread pinned to core 0 (see README.md next to this script).
# BOARD and VARIANT pick one of the MPEXEC variants; the P4 by default. The
# source is the-outhouse/micropython at REF (see ../fork-checkout.sh): by
# default mpexec-v1.29, which has the esp32-mpexec-parallel branch merged.
#
#   firmware/esp32/build.sh                              # ESP32-P4 (pre-rev3)
#   BOARD=ESP32_GENERIC VARIANT=MPEXEC firmware/esp32/build.sh   # classic ESP32
#   REF=esp32-mpexec-parallel ...                        # the esp32 branch alone
#
# The image lands in firmware/esp32/build/firmware-<BOARD>-<VARIANT>.bin, and
# the script prints the esptool line to flash it.
#
# Needs podman (or docker via RUNTIME=docker) and network access. The
# MicroPython checkout is cached in firmware/esp32/build/micropython, which is
# gitignored; delete it to start clean.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/../fork-checkout.sh"
REF="${REF:-mpexec-v1.29}"
IDF_IMAGE="${IDF_IMAGE:-docker.io/espressif/idf:v5.5.2}"
BOARD="${BOARD:-ESP32_GENERIC_P4}"
VARIANT="${VARIANT:-PRE_REV3_MPEXEC}"
RUNTIME="${RUNTIME:-podman}"
WORK="$HERE/build"
MP="$WORK/micropython"

mkdir -p "$WORK"
fork_checkout "$MP" "$REF"

# Notes on the container script:
# - The image's idf-component-manager (2.4.2) can't resolve esp_hosted 2.7.0's
#   manifest ("Missing required kconfig option after retry"); 2.5.x can.
# - `make submodules` is run without BOARD, as MicroPython's CI does.
"$RUNTIME" run --rm -v "$MP:/mp:Z" -e BOARD="$BOARD" -e VARIANT="$VARIANT" "$IDF_IMAGE" bash -c '
    set -euo pipefail
    . "$IDF_PATH/export.sh" >/dev/null
    python -m pip install -q -U "idf-component-manager<3"
    make -C /mp/mpy-cross -j"$(nproc)"
    cd /mp/ports/esp32
    make submodules
    make -j"$(nproc)" BOARD="$BOARD" BOARD_VARIANT="$VARIANT"
'

OUT="$WORK/firmware-$BOARD-$VARIANT.bin"
case "$BOARD" in          # the bootloader's offset, as on micropython.org's download pages
    ESP32_GENERIC|ESP32_GENERIC_S2) OFFSET=0x1000 ;;
    ESP32_GENERIC_P4|ESP32_GENERIC_C5) OFFSET=0x2000 ;;
    *) OFFSET=0x0 ;;      # S3, C3, C6, ...: check the board's download page
esac
cp "$MP/ports/esp32/build-$BOARD-$VARIANT/firmware.bin" "$OUT"
echo
echo "Built $OUT. Flash with:"
echo "  esptool --port /dev/ttyACM0 --baud 460800 write-flash $OFFSET $OUT"
