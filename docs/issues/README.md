# Upstream issues

Bugs found while testing mpexec that belong to someone else's project:
MicroPython, the pico-sdk, a vendor's firmware. One file per issue. Each
opens with a **Status:** line (draft, filed with a link, or fixed in a named
release), then says what it means for mpexec and the Outhouse Framework, then
gives the report as it was (or will be) filed upstream, ready to paste.

The evidence behind each one stays in `docs/todos/hardware-verification.md`
and `tests/ad-hoc/`; the issue file links to it rather than repeating it.

## Issues

- [rp2350-poll-spin.md](rp2350-poll-spin.md) — MicroPython, rp2: on RP2350,
  asyncio's poll stops sleeping while an lwIP socket is open, so core 0 runs
  flat out and core 1 slows by up to 2.7×. Still in the v1.30.0 nightly, Arm
  and RISC-V. mpexec works around its share (the timer pump). **Status:**
  draft, not filed.

## Candidates

- The W6100-EVB-Pico2's WIZnet v1.27.0 build: 5 TCP sockets at most, and
  10 s `ERR_MEM` stalls with 4 or more busy connections (`docs/boards/README.md`,
  "Known limits"). To check on a current WIZnet build before writing it up.
