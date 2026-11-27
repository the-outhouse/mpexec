"""A short job for repl-hang-host.py, run once per round.

    python tests/run_adhoc.py -d PORT --no-sync repl-hang [--rounds 20] [--no-thread]

``--no-sync`` because the script doesn't use mpexec, and the sync itself
can find the link already stuck before the host's first reset.

The host runs ``main()`` in one ``mpremote exec`` and checks that the board
still answers the next one. With the classic ESP32 ``mpexec parallel`` build
the D1 mini's CP2102 link often gets stuck replaying the board's last output,
with or without a thread, so mpremote times out
(docs/todos/esp32-repl-hang.md). ``main(True)`` does the job on a thread and
waits for the result. ``main(False)`` does it on the main thread.
"""
import _thread
import time


def work():
    x = 0
    for i in range(20000):
        x += i
    return x


def main(thread=True):
    if not thread:
        print("DONE", work())
        return
    done = []
    _thread.start_new_thread(lambda: done.append(work()), ())
    while not done:
        time.sleep_ms(1)
    print("DONE", done[0])
