# Use mpexec from the Outhouse Framework

**Status:** idea (captured 2026-11-14)
**Area (in the Outhouse Framework):** `lib/crypto/`, `lib/net/signing.py`,
`lib/runtime/loop_runner.py`, `lib/services.py`
**Relates to:** the Outhouse Framework's `docs/todos/event-loop-isolation.md` (option 2,
"crypto worker thread", is exactly this) and `docs/todos/loop-runner.md`

## Shape

The Outhouse Framework ships `lib/mpexec/` as a vendored dependency (like Microdot), builds one
`Executor` as a DI service at startup (one per board: rp2 allows one extra
thread) and starts it inside its loop.

## First customer: handshake crypto

Ed25519 verify (~700 ms) and X25519 ECDH (~351 ms) on the RP2350 are pure
Python, take bytes in and return bytes out, and touch no hardware. They are the
ideal core-1 job:

```python
ok = await executor.run(ed25519.verify, pub, msg, sig)
```

Turning the ladder loops into generators (`yield` every *k* iterations) makes
the same code cooperative on boards without a usable second core. That is
event-loop-isolation's option 1 and option 2 at once. A token bucket is still
needed against floods: a saturated core 1 is better than a frozen core 0, but it
still means a queue that grows without limit.

## Later: heavy LoopRunner ticks

`LoopRunner` entries are `(tick, gateway, interval, name, before)`. A per-entry
`offload=True` could run `tick()` through the executor and publish on return:

```python
events = await executor.run(tick) if offload else tick()
```

Only for ticks that are pure computation. Most Outhouse Framework ticks touch hardware
(OneWire, SPI, the broker), which must stay on core 0 (see
[rp2-core1-hazards.md](rp2-core1-hazards.md)). The datasource JSON parsing is a
candidate, *after* its I/O has been done on core 0.

Two things this rules out:

- **`tick` as a bound method.** `manager.tick` closes over manager state that
  core 0 also reads (the web UI, broker handlers). On rp2 there's no GIL, so an
  offloaded tick has to be rewritten as a pure function (snapshot in, events
  out). Adding an `offload=True` flag isn't enough on its own.
- **The LCD and the piezo.** Both looked like candidates, but neither is
  CPU-bound. The LCD redraw waits on I2C (about 500 single-byte `writeto`s per
  full 20×4 paint), and a tune is timed output. Both are fixed on core 0 (see
  the README's "What is *not* a job" section, and in the Outhouse Framework,
  `docs/todos/lcd-i2c-render.md` and `docs/todos/piezo-async.md`).
