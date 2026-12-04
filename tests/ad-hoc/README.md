# Ad-hoc tests

On-device scripts for things the unit tests (`tests/lib/`) can't check:
real cores, real heaps, real networks. Each script's header says how to run
it and how to read its output. The results they produced are in
`docs/boards/README.md`, `docs/todos/hardware-verification.md` and
`docs/issues/`.

## Running them

Use the runner, which prepares the board and runs each kind of script the
right way:

```shell
python tests/run_adhoc.py --list                       # every test and how it runs
python tests/run_adhoc.py -d PORT probe-caps           # plain script
python tests/run_adhoc.py -d PORT gc-race churn 120    # main(*ARGS); key=value for keywords
python tests/run_adhoc.py -d PORT rp2-core1-hazards --cases exc   # host driver, gets -d PORT
python tests/run_adhoc.py -d PORT echo-stall 3 60      # board script + host driver on its IP
python tests/run_adhoc.py -d PORT --log long-soak --profile common
```

Before each run it syncs `src/lib/mpexec` to `/lib/mpexec` (only changed
files, by sha256, and deletes stale ones), deletes copies of these scripts
left in the board's root, and deletes a `/main.py` that is the demo
(`--keep-main` keeps it): it runs on every soft reset and holds core 1.
`--no-sync` skips all that. `--log` also writes the output to `soak-logs/`.

By hand, without the runner:

- **Plain scripts:** `mpremote connect PORT run tests/ad-hoc/NAME.py`.
- **Scripts with a `main()`:** copy them over and import, for example
  `mpremote connect PORT cp tests/ad-hoc/pump-bench.py :pump_bench.py + exec "import pump_bench; pump_bench.main()"`.
- **Scripts that import `mpexec`** (marked mpexec below): deploy the library
  first with `./deploy.py -d PORT`.
- **Network scripts:** they use WIZnet Ethernet if the board has it,
  otherwise WiFi from `/wifi.json` (`{"ssid": ..., "key": ...}`).
- **`*-host.py` scripts** run on the host and drive or load the board-side
  script of the same name.
- **Logs:** the soak and node drivers write to `soak-logs/` (gitignored).

## Contents

### Board probes

| Script | What it does | What you get |
|---|---|---|
| [probe-caps.py](probe-caps.py) | Prints the facts `mpexec.probe()` reads (`sys.implementation`, `uname`, `_thread`, `ThreadSafeFlag`), what mpexec concludes, and on rp2 which core the worker really runs on. mpexec | A new board's capability line for `hardware-verification.md`, and whether `probe()` reads it right |
| [parallel-check.py](parallel-check.py) | Runs an allocation-free loop and an allocating loop alone, then on two threads at once | The real parallel speed-up: ~2× means two cores, ~1× a GIL or one core. Allocating work shows what the GC lock costs |
| [alloc-cost.py](alloc-cost.py) | Times allocating loops on one thread, 3 runs each | What a firmware change (no-GIL, GC locking) costs single-threaded code. Compare two builds on the same board |

### GC and threads

| Script | What it does | What you get |
|---|---|---|
| [gc-stall.py](gc-stall.py) | Both cores run tight loops and record their worst gap while one or the other allocates, and with a large live heap. mpexec | How long a collection on one core stalls the other |
| [gc-tuning.py](gc-tuning.py) | A 5 ms heartbeat on the loop while core 1 allocates, under several `gc.threshold()` settings and with a `gc.collect()` before each hand-off. mpexec | Whether GC tuning reduces loop stalls from a worker's garbage |
| [gc-soak.py](gc-soak.py) | Both threads build and check dicts while collecting, for a given time | Whether cross-core GC corrupts anything: errors or a crash mean it does |
| [gc-race.py](gc-race.py) | Fast repro of the no-GIL soak crash: dict resizes on one core while the other collects (`rehash`, `fixed` control, `churn`) | A panic within minutes on an affected build, none on a fixed one |
| [rp2-core1-hazards.py](rp2-core1-hazards.py) + [rp2-core1-hazards-host.py](rp2-core1-hazards-host.py) | What a job on core 1 can and can't do: its stack depth, exceptions (`SystemExit`), globals read during a dict resize, flash writes from either core, `Pin.irq` registered on either core, the ADC from both cores, and (host) Ctrl-C and soft resets mid-job. mpexec | The rows of `docs/todos/rp2-core1-hazards.md`. The host runs every case from a fresh soft reset and reports a hang |
| [grow-race.py](grow-race.py) | Two threads grow distinct live sets from a fresh soft reset, so the split heap grows while both allocate | The split-heap-auto growth race (`docs/issues/gc-split-heap-auto-lock.md`): duplicate blocks or a crash if present |
| [repl-hang.py](repl-hang.py) + [repl-hang-host.py](repl-hang-host.py) | Rounds of a short job in one `mpremote exec` (on a thread, or `--no-thread`), then a plain command in the next; hard-resets through RTS after a hang. `--wdt S` arms `machine.WDT` and saves its panic (which tasks were running); `--drain` uses `tests/mpremote_drain.py`, the fix. Run with `--no-sync` | `HANGS n / rounds`: 0 on stock and on the P4, several in 20 on the D1 mini with the classic ESP32 `.1`/`.2` builds, whose longer banner sets off a CP2102 replay, 0 with `--drain`, and 0 on `.3` (126-byte banner) (`docs/todos/esp32-repl-hang.md`) |
| [scheduling-check.py](scheduling-check.py) | Cancel (queued, and a running generator), `max_jobs`, urgent jobs and stats on the real worker, then 1,200 jobs with every other one cancelled while core 1 drains the queue. mpexec | `ALL OK`, or which check failed: on the race, any job that hung, ran after being cancelled, or ended twice |

### Soaks

| Script | What it does | What you get |
|---|---|---|
| [long-soak.py](long-soak.py) + [long-soak-host.py](long-soak-host.py) | Mixed jobs through the real `Executor` beside a 5 ms heartbeat, a TCP echo server and heap churn. The host copies the script over, generates echo traffic, logs and restarts after crashes. `--profile common` gives every board the same load. mpexec | Jobs per hour, errors, crashes, heartbeat worst/p99, echo KB/s and RTT, and the heap slope: the rows of the soak table in `docs/boards/README.md` |
| [sensor-node.py](sensor-node.py) + [sensor-node-host.py](sensor-node-host.py) | A sensor node (temperature, touch switch) that joins an Outhouse bus played by the host, running the handshake crypto blocking on the loop or on the worker (`--mode thread`). Needs an Outhouse Framework checkout for the crypto. mpexec | What moving real crypto off the loop does to touch latency and sensor reads, against doing it blocking |
| [crypto-bench.py](crypto-bench.py) | Times the node's handshake job under single loads on the loop's core: idle, the other core running or allocating, mpexec's hand-off, the network | Which of those makes the worker's crypto slower than the loop's |

### Network and poll

| Script | What it does | What you get |
|---|---|---|
| [echo-stall.py](echo-stall.py) + [echo-stall-host.py](echo-stall-host.py) | A bare asyncio echo server and heartbeat (no mpexec), loaded by N host clients that check every byte | The rp2 lwIP write stall (`docs/issues/rp2-lwip-send-stall.md`): 10 s stalls and missing bytes with 3+ clients, or none. Also per-client throughput on any firmware |
| [toe-poll.py](toe-poll.py) + [toe-poll-host.py](toe-poll-host.py) | A plain `select.poll` echo server for WIZnet's TOE firmware that logs every poll event, accept, recv and close. The host runs one case per run (`held`, `byeclose`, `peerclose`, `silent`, `four`, `serial`) | Which socket behaviours work on a TOE build: backlog, close seen, FIN sent, socket reuse (`docs/issues/wiznet-toe-sockets.md`) |
| [pump-bench.py](pump-bench.py) | The thread backend's flag pump against timer pumps, with and without a listening socket: a core-1 job, the round trip of a trivial job, and heartbeat gaps. mpexec | Which pump `Executor(pump_ms=...)` should use on this board and firmware |
| [poll-spin.py](poll-spin.py) | Counts `select.poll`'s passes a second with and without a listening socket, core 1 idle and busy, and times a core-1 loop meanwhile | Whether poll spins with a socket open (`docs/issues/rp2350-poll-spin.md`): ~850 passes/s is normal, tens of thousands is a spin |
| [atomic-spin.py](atomic-spin.py) | The same count for a pollable that enters and leaves the atomic section (`machine.disable_irq()`). No network | Whether the atomic section's release wakes poll with core 1 running (`docs/issues/rp2-atomic-section-sev.md`). It runs on any rp2 firmware, so it's the quickest check of a fix |
| [xip-cache.py](xip-cache.py) | Times a core-1 loop as bytecode (the VM, from flash) and as viper (native code in RAM) while core 0 sleeps in poll, runs Python, or spins (atomic section, lwIP socket, `ThreadSafeFlag` + socket), reading the XIP cache's hit and access counters | Whether core 0's spin slows core 1 through the shared XIP flash cache (`docs/notes/rp2-poll-spin-timelines.md`): if the bytecode loop slows while the viper one doesn't, and misses/s rise, it's the cache. The socket cases need the network |
