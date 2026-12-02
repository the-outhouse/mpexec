# Mpexec
## A Micropython Executor for The Outhouse Framework
(The Outhouse Framework is PNoT for Peanuts)

Our objective here is to hand off long-running processes e.g. cryptographic handshake that would otherwise block other tasks from running concurrently. We noticed that the
latest microcontrollers have additional cores but can we tap that resource in MicroPython? Mpexec will run work off the MicroPython asyncio loop, choosing the best lane the board has.

Asyncio is one loop on one core: any synchronous burst (crypto, parsing,
rendering) freezes every other task. mpexec probes what the firmware can really
do and picks a backend:

| Board | What you get | Backend chosen by `"auto"` |
|---|---|---|
| Pico / Pico 2 (rp2) | One extra thread **on core 1**, no GIL: real parallelism | `thread` |
| ESP32 with the `mpexec parallel` firmware (`firmware/esp32/`, experimental) | Like rp2: the worker on core 0, the loop on core 1, no GIL | `thread` |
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
- Exceptions are re-raised in the awaiter. Jobs start in submission order,
  except urgent ones (below).

### Scheduling

There's one worker, so jobs queue. The executor gives you some control over
that queue:

```python
from mpexec import Executor, QueueFull

ex = Executor(max_jobs=8)            # at most 8 jobs queued or running
try:
    job = ex.submit(verify, pub, msg, sig)
except QueueFull:
    ...                              # shed the work; `await ex.run(...)` waits for room instead
ex.submit_urgent(fn, *args)          # ahead of every normal job not yet started
job.cancel()                         # True: it was queued and never runs
print(job.wait_ms, job.run_ms, ex.stats())
```

- `job.cancel()` on a running job returns False. A running *generator* job
  still stops at its next `yield`. Either way, a cancelled job's awaiter gets
  `asyncio.CancelledError`, and `job.cancelled()` tells you it happened.
- `ex.stats(reset=False)` counts jobs submitted, rejected, completed, failed
  and cancelled, with the worst wait and run times.
- For work that has to stay on the loop but should still be queued and
  counted, run a second `Executor(backend="inline")` beside the thread one.

### On another core

On rp2 (and the ESP32 `mpexec parallel` firmware) a job runs on the other
core with no GIL. These rules come from measurements on a Pico 2 W and an
RP2040 (`docs/todos/rp2-core1-hazards.md`):

- **Pass data by value and return a fresh result.** Nothing protects objects
  shared between the cores. A dict or list the loop is changing can be read
  mid-resize.
- **Define jobs in a module that has finished importing.** A job's global
  lookups go to its module's dict. If the loop is still adding globals there,
  about 1 lookup in 230 raises `NameError`.
- **Allocate as little as you can.** Each collection that a job's garbage
  triggers stalls the loop for the whole collection, 5–30 ms depending on the
  live heap. Preallocate (`bytearray`, `memoryview`). A job that doesn't
  allocate costs the loop nothing.
- **No file writes in a job.** A flash write from either core pauses the
  other one, by ~35 ms per 4 KB write. Write files on the loop, and expect
  them to pause a running job.
- **Register pin IRQs on core 0.** An IRQ registered from a job never fires,
  soft or hard. One registered on the loop fires fine when a job toggles
  the pin, and its handler runs on core 0.
- **Recursion is limited.** The worker gets a 16 KB stack: ~45–50 levels of
  Python recursion on rp2, about what the loop gets. Pass
  `Executor(stack_size=...)` for more (on rp2 it comes out of the heap while
  the worker runs).
- **`sys.exit()` in a job reaches the awaiter**, and then ends the program
  as it would on the loop. Awaited through `asyncio.wait_for()`, it escapes
  the event loop.
- **Ctrl-C stops only the loop.** The job carries on running on core 1, so
  a new `Executor` gets `OSError: core1 in use` until the job finishes. A
  soft reset (Ctrl-D) frees core 1 safely.
- **Keep hardware and networking on core 0.** See the rules of thumb below.

## What is *not* a job

mpexec is for **CPU-bound** work: the loop is stalled because Python is busy
computing. If the stall comes from waiting on a bus, on hardware or on time
passing, a second core doesn't help and usually hurts. There is one worker per
board and it runs jobs strictly in order, so a job that sits waiting holds up
every job queued behind it.

| Workload | Bound by | Use instead |
|---|---|---|
| Signature verify, ECDH, hashing, parsing a fetched payload | CPU | **a job** |
| Character-LCD redraw over I2C | bus transfers | on core 0: write only what changed, batch the bytes into a few `writeto` calls, `await asyncio.sleep(0)` between rows |
| Piezo tune, LED pattern, any timed output sequence | time | PWM for the waveform + `await asyncio.sleep_ms()` between steps; `machine.Timer` or rp2 PIO if the timing must survive a stalled loop |
| Sensor reads, sockets, flash writes | hardware I/O | stay on core 0 (see the hazards doc) |
| Anything that runs "forever" (a supervisor, a polling loop) | — | its own asyncio task; a job that never returns blocks the worker for good |

Rules of thumb:

- **Don't share a peripheral across cores.** `machine.I2C` / `SPI` / `ADC`
  objects have no locking between cores. A job that touches the LCD's bus
  will corrupt transactions from anything core 0 has on the same bus. Even
  the ADC mixes up channels: with both cores reading, 1–16 reads in 100k
  come back from the other core's channel.
- **Don't pass a bound method of a live object.** `executor.run(manager.tick)`
  runs `tick` on core 1 while core 0 keeps reading and writing the same
  manager's dicts and lists, with no GIL in between. Give the job a snapshot
  and let it return fresh data, then apply that data on the loop.
- **Don't sleep in a job.** `time.sleep_ms` on the worker does free the CPU, but
  it holds the only lane while it waits. A job that needs to wait has been
  split in the wrong place: do the waiting on the loop and submit only the
  computation.

## Running

```shell
pip install -r requirements.txt             # mpremote, mpy-cross
python src/main.py                          # desktop demo: loop lag per backend
python tests/run_tests.py                   # unit tests (CPython)
./deploy.py                                 # copy src/ to the board
python tests/run_adhoc.py probe-caps        # what does this board really offer?
mpremote run src/main.py                    # the demo, on the board
```

Results for every board tested so far, and how to test a new one or give an
ESP32 its second core, are in [docs/boards/](https://github.com/the-outhouse/mpexec/blob/master/docs/boards/README.md).

Flashing MicroPython onto a Pico 2 / ESP32 is covered in the Outhouse Framework's README.

## Running the Ad-hoc Test Suite

The unit tests run on CPython. The scripts in [tests/ad-hoc/](https://github.com/the-outhouse/mpexec/blob/master/tests/ad-hoc/README.md)
run on a real board and show what it actually does: real cores, GC pauses,
flash, IRQs, network stalls and long soaks. Run them with `tests/run_adhoc.py`:

```shell
python tests/run_adhoc.py --list                                  # every test and how it runs
python tests/run_adhoc.py -d /dev/ttyACM0 probe-caps              # a plain board script
python tests/run_adhoc.py -d /dev/ttyACM0 gc-race churn 120       # calls main('churn', 120)
python tests/run_adhoc.py -d /dev/ttyACM0 rp2-core1-hazards --cases exc   # a host driver
python tests/run_adhoc.py -d /dev/ttyACM0 echo-stall 3 60         # board script + host load over the network
python tests/run_adhoc.py -d /dev/ttyACM0 --log long-soak --profile common
```

You don't need to deploy first. Before each run, the runner gets the board
ready:

- **The library:** copies `src/lib/mpexec` to `/lib/mpexec`, but only files
  whose sha256 has changed, and deletes files no longer in `src/`.
- **The board's root:** deletes copies of ad-hoc scripts left there by earlier
  runs. It also deletes the demo `/main.py`, which runs on every soft reset
  and keeps core 1 busy (`--keep-main` keeps it).

Then it runs the test the way that script needs:

| Script | How it runs |
|---|---|
| plain | `mpremote run` |
| has a `main()` | copied over and called with ARGS: Python literals, or strings; `key=value` for keyword arguments |
| `NAME-host.py` that takes `-d` | run on the host with `-d PORT` and ARGS; it drives the board over serial |
| `NAME-host.py` that takes the board's IP | starts `NAME.py` on the board, waits for its `IP` line, then runs the host driver against that address |

Anything after the test's name goes to the test, including options such as
`--cases`. `--no-sync` leaves the board's files alone. `--log` also writes the
output to `tests/ad-hoc/soak-logs/` (gitignored), named after the time, the
test and the board.

Network tests use WIZnet Ethernet if the board has it, and otherwise WiFi
from `/wifi.json` (`{"ssid": ..., "key": ...}`). What each script tells you
is listed in [tests/ad-hoc/README.md](https://github.com/the-outhouse/mpexec/blob/master/tests/ad-hoc/README.md). How to run a
new board through them is in [docs/boards/testing.md](https://github.com/the-outhouse/mpexec/blob/master/docs/boards/testing.md).
