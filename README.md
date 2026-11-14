# mpexec

Run work off the MicroPython asyncio loop, on the best lane the board has.

asyncio is one loop on one core: any synchronous burst (crypto, parsing,
rendering) freezes every other task. mpexec probes what the firmware can really
do and picks a backend:

| Board | What you get | Backend chosen by `"auto"` |
|---|---|---|
| Pico / Pico 2 (rp2) | One extra thread **on core 1**, no GIL: real parallelism | `thread` |
| ESP32, unix port, CPython | Threads sharing the interpreter via a GIL: no extra throughput, but a long job can't freeze the loop | `thread` (or `inline` with `allow_timesliced=False`) |
| No `_thread` in the firmware | Cooperative only | `inline` |

```python
import asyncio
from mpexec import Executor

def crunch(data):
    total = 0
    for i, b in enumerate(data):
        if i % 256 == 0:
            yield               # optional: lets one core share with the loop
        total += b
    return total

async def main():
    async with Executor() as ex:
        print(ex.caps, ex.backend, ex.parallel)
        print(await ex.run(crunch, bytes(range(256)) * 100))

asyncio.run(main())
```

## Jobs

- A job is a **plain function** or a **generator function**, never `async def`.
- A generator job's `yield`s are ignored on another core, where it runs at full
  speed. On the `inline` backend the loop gets control back at a `yield` once
  `slice_ms` (default 10) has passed. Its `return` value is the result.
- A plain function on the `inline` backend blocks the loop until it returns.
- Exceptions are re-raised in the awaiter. Jobs complete in submission order.
- Pass data by value and return a fresh result: on rp2 nothing protects objects
  shared between the cores. Keep hardware, networking and file I/O on core 0.
  See `docs/todos/rp2-core1-hazards.md`.

## Running

```shell
pip install -r requirements.in              # mpremote, mpy-cross
python src/main.py                          # desktop demo: loop lag per backend
python tests/run_tests.py                   # unit tests (CPython)
./deploy.py                                 # copy src/ to the board
mpremote run tests/ad-hoc/probe-caps.py     # what does this board really offer?
mpremote run src/main.py                    # the demo, on the board
```

Flashing MicroPython onto a Pico 2 / ESP32 is covered in `../pico2-boiler/README.md`.
