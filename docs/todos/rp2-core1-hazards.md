# What a job may safely do on rp2's core 1

**Status:** measured 2026-11-25 on a Pico 2 W and a W5500-EVB-Pico (RP2040).
**Next:** decide the two mpexec changes in [What mpexec should do](#what-mpexec-should-do)
(the worker's stack size and `BaseException` in a job), then fold the job
rules into the README.
**Area:** `src/lib/mpexec/backends.py` (`ThreadBackend`), `src/lib/mpexec/job.py`, README
**Evidence:** [`tests/ad-hoc/rp2-core1-hazards.py`](../../tests/ad-hoc/rp2-core1-hazards.py) +
[`rp2-core1-hazards-host.py`](../../tests/ad-hoc/rp2-core1-hazards-host.py),
GC numbers in [hardware-verification.md](hardware-verification.md#gc-stall-between-cores-pico-2-w-2026-11-14)

rp2 runs the worker with no GIL, which is the point, but also the risk. The
README's job rules (by value in, fresh result out; hardware, sockets and
files on core 0) are the user-facing checklist. This is the evidence behind
them, and the hazards they don't yet mention.

Boards: Pico 2 W on the fork's `mpexec-v1.29` (`fb3c5ba0ca`), W5500-EVB-Pico
on a 1.29 WIZnet build (`85932cfca5`). Both gave the same results.

## Summary

| Hazard | Pico 2 W | RP2040 | Rule |
|---|---|---|---|
| C stack of a job (default 4 KB) | 9 levels of recursion (core 0: 36) | 7 (core 0: 19) | Deep recursion, nested parsers and deep call chains raise `RuntimeError` on the worker |
| Same, with `_thread.stack_size(16 * 1024)` | 50 | 44 | Costs 16 KB of heap while the worker runs |
| `SystemExit` (or any non-`Exception`) in a job | worker dies; awaiter and `stop()` wait for ever | same | Don't call `sys.exit()` in a job |
| `ValueError`, `MemoryError` in a job | re-raised in the awaiter; next job runs | same | fine |
| Global looked up while the loop adds globals to the same dict | 1,682 `NameError`s in 400k lookups | 1,834 | A job's module must not gain globals while it runs |
| Flash write on core 0, job running | job paused up to 36 ms per write | 32 ms | Writing a file pauses the other core |
| Flash write in a job | loop paused up to 38 ms per write; file correct | 34 ms | Works, but stalls the loop the same way. Keep it on core 0 |
| `Pin.irq` registered from a job | 0 of 20 edges handled, soft or hard | same | Register IRQs on core 0 |
| `Pin.irq` registered on core 0, pin toggled by a job | 20 of 20, handler on core 0 | same | fine |
| ADC read on both cores at once | 2 reads in 200k from the other channel; ADC0 reads ~90 counts high | 33 in 200k | One core owns each peripheral |
| Ctrl-C during a job | REPL back; job keeps running on core 1 (`core1 in use`); `gc.collect()` fine beside it | same | Ctrl-C only interrupts core 0 |
| Soft reset (Ctrl-D) during an allocating job | 11 of 11 clean, new thread runs after | 11 of 11 | fine |

## The hazards

- **The worker's stack is 4 KB.** rp2's `mp_thread_create` gives a thread
  4 KB unless `_thread.stack_size()` says otherwise, and mpexec doesn't set
  it. That is 7–9 levels of plain Python recursion, a quarter of core 0's.
  It's a clean `RuntimeError: maximum recursion depth exceeded`, not a crash,
  but crypto, JSON or a recursive parser that runs fine on the loop can fail
  on the worker. The stack comes from the GC heap (`m_new`), and 16 KB gives
  44–50 levels.
- **A job that raises `SystemExit` kills the worker.** `Job.run()` catches
  `Exception` only. `SystemExit` (and `KeyboardInterrupt`, `GeneratorExit`)
  end the worker thread instead. The job never finishes, so its awaiter, every
  job behind it and `stop()` wait for ever, and core 1 is free again with
  nobody to tell.
- **Shared heap and GC.** A collection on either core blocks only the other
  core's *allocations*. The loop allocates, though, so each collection an
  allocating job triggers stalls the loop for that collection's full length:
  ~5 ms with a small live heap, ~20 ms with ~167 KB live (RP2040: ~7 ms and
  ~31 ms). An allocation-free job costs the loop nothing. Hot paths should
  preallocate (`bytearray`, `memoryview`). `gc.collect()` before a hand-off
  and `gc.threshold()` make it worse
  ([hardware-verification.md](hardware-verification.md#does-gcthreshold-or-a-pre-handoff-gccollect-help)).
- **Shared mutable objects, including a module's globals.** No GIL means a
  dict or list touched by both cores can be read mid-resize. A job's own
  global lookups count: with the loop adding names to the job's globals dict,
  about 1 lookup in 230 raised `NameError` on both boards (the ESP32 no-GIL
  build fails the same way, [esp32-pinned-core.md](esp32-pinned-core.md)).
  Define jobs in a module that has finished importing, pass what they need as
  arguments, and return a fresh result. mpexec itself only shares the `Job`,
  written by the worker before the done-list hand-off and read by the loop
  after it.
- **Flash writes pause the other core.** Both cores register for the
  pico-sdk's multicore lockout (`mpthreadport.c`), so a flash erase or write
  from either core stops the other for its duration: up to 32–38 ms per 4 KB
  file rewrite here. A job writing a file works and the data is right, but it
  stalls the loop as badly as the loop writing it would stall the job. Keep
  file I/O on core 0, where it is at least visible.
- **Pin IRQs only work registered from core 0.** `gpio_set_irq_enabled` sets
  the *calling* core's interrupt enables, and only core 0 has `IO_IRQ_BANK0`
  enabled in its NVIC (`machine_pin_init`). An IRQ registered from a job is
  silently dead, soft or hard, even after the job ends. Registering on core 0
  and toggling from a job is fine: the handler runs on core 0.
- **Peripherals aren't locked between cores.** The ADC is
  `adc_select_input()` then `adc_read()` with nothing around them, so two
  cores reading different channels occasionally get the other's channel
  (1 in 100k on the Pico 2 W, 1 in 6k on the RP2040), and one core's channel
  switching shifts the other's readings. I2C, SPI and UART objects have the
  same lack of locking. WIZnet's driver also takes the atomic section around
  every chip access ([../issues/rp2-atomic-section-sev.md](../issues/rp2-atomic-section-sev.md)).
  Give each peripheral to one core, and networking to core 0.
- **Ctrl-C only interrupts core 0.** The loop stops and the REPL comes back,
  but the job keeps running on core 1, so a new `Executor` gets `OSError:
  core1 in use` until it finishes or a soft reset. Soft reset is safe:
  `mp_thread_deinit` takes the GC lock before resetting core 1, and 22 resets
  mid-allocation came back clean with a working core 1.
- **Not tested:** a hard fault on core 1 (it would need a deliberately bad
  `machine.mem32` write). It is expected to take the whole board down.

## What mpexec should do

- **Give the worker a bigger stack.** `ThreadBackend.start()` could call
  `_thread.stack_size()` (say 16 KB, configurable through `Executor`) before
  `start_new_thread`, then put it back. The 16 KB comes out of the heap only
  while the worker runs.
- **Catch `BaseException` in `Job.run()`**, so a stray `sys.exit()` reaches
  the awaiter instead of killing the worker. The loop side's
  `run_cooperative` should stay as it is, so Ctrl-C still stops the loop.
- **Document the rest** in the README's job rules: no `sys.exit()`, IRQs and
  peripherals on core 0, no file writes in a job, jobs in a fully imported
  module.
- ~~A debug mode warning about jobs that allocate.~~ That's the per-job stats
  in [scheduling-policy.md](scheduling-policy.md).
- ~~`gc.collect()` on core 0 before each hand-off.~~ Measured: it makes
  things worse, see the GC hazard above.

## ESP32

The no-GIL `mpexec parallel` build shares the shared-globals hazard (seen
first there) and the GC stall. Its worker stack, flash, IRQ and peripheral
behaviour are different code and haven't been measured.
