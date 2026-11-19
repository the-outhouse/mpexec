# rp2 (RP2350): poll stops sleeping while an lwIP socket is open

**Status:** draft, not filed (2026-11-19). Reproduced on stock v1.28.0,
v1.29.0 and the v1.30.0-preview.298.g7622af7285 nightly (Arm and RISC-V).
To file at <https://github.com/micropython/micropython/issues>.

## What it means here

- **The Outhouse Framework's own board (the Pico 2 W) is affected, mpexec or
  not.** Whenever a socket is open, which is always on a node, core 0 runs
  flat out instead of sleeping in asyncio's poll. That costs power, and it
  slows whatever runs on core 1.
- **mpexec's share is worked around.** A pump waiting on a
  `ThreadSafeFlag`, a Python pollable, runs Python on each of those extra
  passes. So on RP2350 `Executor(pump_ms="auto")` polls the done-list on a
  5 ms timer instead (`Capabilities.flag_spins`). That roughly halves the
  slowdown (`docs/todos/hardware-verification.md`, the W6100-EVB-Pico2 run).
  What's left is the spin itself, which only a fix in MicroPython removes.
- **When it's fixed upstream**, rerun `tests/ad-hoc/pump-bench.py` on the
  fixed firmware. If the flag is as fast as the timer there, `flag_spins`
  should check the firmware version, so the flag (lower latency) comes back.

## The likely cause, from the source

Read at the nightly's commit (`7622af7285`, pico-sdk `079c6f39`). It has not
been tested by building a firmware, so the report calls it a likely cause.

1. Without POSIX `poll`, `poll_set_poll_until_ready_or_timeout()`
   (`extmod/modselect.c`) loops: `poll_set_poll_once()`, then
   `mp_event_wait_ms()`. On rp2 that's `mp_wfe_or_timeout()` →
   `best_effort_wfe_or_timeout()`, a WFE.
2. Polling an lwIP socket takes and releases the lwIP lock:
   `lwip_lock_acquire()` → `pendsv_suspend()` → a recursive mutex
   (`ports/rp2/pendsv.c`).
3. The port knows that mutex must not set the event bit. `pendsv.c` says:
   "Important to use a 'nowait' mutex here as softtimer updates PendSV from
   the loop of mp_wfe_or_timeout(), where we don't want the CPU event bit to
   be set". So `recursive_mutex_nowait_exit()` (`ports/rp2/mutex_extra.c`)
   leaves out the SEV that the pico-sdk's `recursive_mutex_exit()` sends.
4. On RP2350, though, the pico-sdk uses software spinlocks by default
   (`PICO_USE_SW_SPIN_LOCKS`, because of erratum RP2350-E2). Its own
   `lock_core.h` says "spin_lock_blocking() already posts an event to the
   current core: ldaexb/strex on Arm, amoor.w.aq on RISC-V". So taking the
   mutex's spinlock sets the event bit anyway, the nowait exit can't help,
   and the next WFE falls straight through. On RP2040 the spinlocks are SIO
   hardware and post no event, which fits RP2040 not spinning.

The same mutex guards `pendsv_suspend()` everywhere, so any Python pollable
in the set is polled on every pass. The `ThreadSafeFlag` was one; the
`Counter` in the reproduction below is another.

**Any pico-sdk mutex does it, not just lwIP's.** WIZnet's TOE firmware has
no lwIP (the Ethernet chip runs TCP), and spins the same way with a
listening socket in the poll set: ~27,000 passes a second. But only while a
thread runs on core 1. Its driver takes MicroPython's atomic section around
every chip access, and `mp_thread_begin_atomic_section()` is a plain
interrupt disable until core 1 starts, then
`recursive_mutex_enter_blocking_and_disable_interrupts()`. With nothing on
core 1 it doesn't spin (4 passes a second). That fits the spinlock
explanation, and means the fix belongs below lwIP
([wiznet-toe-sockets.md](wiznet-toe-sockets.md)).

## Draft for upstream

Ready to paste. Swap `SSID` and `KEY` for a real network before running it.

---

**Title:** rp2 (RP2350): `select.poll` / asyncio stops sleeping while an lwIP socket is in the poll set

**Port, boards, firmware**
- rp2, RP2350, both the Arm and the RISC-V builds.
- Pico 2 W: stock v1.28.0 and v1.29.0, and the nightly
  v1.30.0-preview.298.g7622af7285 (2026-11-17), Arm and RISC-V.
- W6100-EVB-Pico2: WIZnet's v1.27.0 build.
- Not affected: RP2040 (W5500-EVB-Pico, stock v1.29.0) and ESP32-C5
  (stock v1.29.0).

**What happens**

With a listening lwIP socket registered, `poll.ipoll(timeout)` stops
sleeping between its internal passes. It still returns at the normal rate,
but a Python object registered beside the socket has its `ioctl` called
about 40,000–63,000 times a second, against about 850 without the socket.
So core 0 runs flat out whenever a socket is open. That costs power, and it
slows anything on core 1: an allocation-free loop there takes up to 2.7× as
long. asyncio waits on `select.poll`, so every asyncio program with a socket
open is affected.

**Reproduction** (Pico 2 W; the W6100 board shows the same with `network.WIZNET6K`)

```python
import io, select, socket, time, network

class Counter(io.IOBase):
    def __init__(self): self.n = 0
    def ioctl(self, req, arg):
        self.n += 1
        return 0

wlan = network.WLAN(network.STA_IF); wlan.active(True)
wlan.connect("SSID", "KEY")
while not wlan.isconnected():
    time.sleep_ms(100)

s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", 7820)); s.listen(1); s.setblocking(False)

for with_sock in (False, True):
    c = Counter(); p = select.poll(); p.register(c, select.POLLIN)
    if with_sock:
        p.register(s, select.POLLIN)
    t = time.ticks_ms(); calls = 0
    while time.ticks_diff(time.ticks_ms(), t) < 1000:
        p.ipoll(5); calls += 1
    print("socket=%d ipoll/s=%d ioctl/s=%d" % (with_sock, calls, c.n))
```

On the nightly (Arm):

```
socket=0 ipoll/s=200 ioctl/s=852
socket=1 ipoll/s=200 ioctl/s=58960
```

**Results**

| Board | Firmware | `ioctl` calls a second, no socket → socket |
|---|---|---|
| Pico 2 W (RP2350, Arm) | v1.28.0 | ~855 → ~38,500 |
| Pico 2 W (RP2350, Arm) | v1.29.0 | ~850 → ~54,300 |
| Pico 2 W (RP2350, Arm) | v1.30.0-preview.298 | ~850 → ~59,000 |
| Pico 2 W (RP2350, RISC-V) | v1.30.0-preview.298 | ~850 → ~63,300 |
| W6100-EVB-Pico2 (RP2350, Arm) | WIZnet v1.27.0 | ~850 → ~50,400 |
| W5500-EVB-Pico (RP2040) | v1.29.0 | ~860 → ~860 |
| ESP32-C5 | v1.29.0 | ~230 → ~200 |

`ipoll/s` is 200 in every case: it's the passes inside each call that
multiply. Two network drivers spin on RP2350: CYW43 (Pico 2 W) and WIZnet
over SPI (W6100).

**Effect on the other core.** An allocation-free loop on core 1
(`_thread`), while core 0 calls `ipoll(5)` on an `asyncio.ThreadSafeFlag`,
alone and then with the socket added:

| Board | Firmware | Flag | Flag + socket |
|---|---|---|---|
| Pico 2 W (Arm) | v1.28.0 | 5.9 s | 16.1 s |
| Pico 2 W (Arm) | v1.29.0 | 5.9 s | 9.0 s |
| Pico 2 W (Arm) | v1.30.0-preview.298 | 5.8 s | 8.8 s |
| Pico 2 W (RISC-V) | v1.30.0-preview.298 | 5.4 s | 9.2 s |

**Likely cause (from reading the source, not tested)**

At `7622af7285` with pico-sdk `079c6f39`:
- The non-POSIX `poll_set_poll_until_ready_or_timeout()` in
  `extmod/modselect.c` calls `poll_set_poll_once()` and then
  `mp_event_wait_ms()`, which is `best_effort_wfe_or_timeout()` on rp2.
- Polling an lwIP socket takes and releases the lwIP lock:
  `lwip_lock_acquire()` → `pendsv_suspend()` → `pendsv_mutex`.
- `pendsv.c` uses a "nowait" mutex for this, so that the CPU event bit isn't
  set inside `mp_wfe_or_timeout()`'s loop, and `recursive_mutex_nowait_exit()`
  leaves out the SEV.
- But on RP2350 the pico-sdk defaults to software spinlocks
  (`PICO_USE_SW_SPIN_LOCKS`, because of erratum RP2350-E2). Its `lock_core.h`
  says `spin_lock_blocking()` "already posts an event to the current core:
  ldaexb/strex on Arm, amoor.w.aq on RISC-V".
- So, on our reading, every pass sets the event bit through the spinlock
  itself, and the next WFE returns at once. RP2040's SIO hardware spinlocks
  don't post an event, which would explain why RP2040 sleeps normally.
- It isn't lwIP-specific. WIZnet's TOE firmware for the W6100-EVB-Pico2
  (no lwIP; the chip runs TCP) spins the same way, at ~27,000 passes a
  second with a listening socket, but only once a thread runs on core 1:
  its driver takes the atomic section around each chip access, and
  `mp_thread_begin_atomic_section()` only becomes a pico-sdk recursive
  mutex when core 1 is running. Without a thread: 4 passes a second.

Building with `PICO_USE_SW_SPIN_LOCKS=0` should tell whether that's right,
though it brings back E2. Another fix might be to give `pendsv_mutex` a
hardware spinlock whose number doesn't alias a writable SIO register (the
pico-sdk lists 5–7, 10–11 and 26–31). We haven't tried either. We're happy
to test a branch on these boards.

---
