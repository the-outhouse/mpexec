"""On-device probe: what does this board's firmware actually offer?

    mpremote run tests/ad-hoc/probe-caps.py

Prints the raw facts the capability probe relies on, what mpexec concludes
from them, and — on rp2 — which core the executor's worker really runs on
(read from the SIO CPUID register, 0 or 1). Paste the output into
docs/todos/hardware-verification.md.
"""
import sys
import os
import gc

print("implementation :", sys.implementation)
print("platform       :", sys.platform)
print("uname          :", os.uname())
print("_thread impl   :", getattr(sys.implementation, "_thread", "<absent>"))
try:
    import _thread
    print("_thread        : present, stack_size =", _thread.stack_size())
except ImportError:
    print("_thread        : ABSENT")
try:
    import asyncio
    print("ThreadSafeFlag :", hasattr(asyncio, "ThreadSafeFlag"))
except ImportError:
    print("asyncio        : ABSENT")
gc.collect()
print("mem_free       :", gc.mem_free())

from mpexec import Executor, probe

caps = probe()
print("mpexec caps    :", caps)
print("firmware       :", caps.firmware)


def core_id():
    if sys.platform == "rp2":
        import machine
        return machine.mem32[0xd0000000]   # SIO CPUID
    return None


async def main():
    async with Executor() as ex:
        print("backend        :", ex.backend, "(parallel)" if ex.parallel else "")
        print("loop core      :", core_id())
        print("worker core    :", await ex.run(core_id))


asyncio.run(main())
