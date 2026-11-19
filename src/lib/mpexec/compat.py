"""Shims that let the same executor code run on MicroPython and CPython.

MicroPython is the target; CPython is the desktop dev/test host. Everything
port-specific the rest of the package needs is resolved here, once, so the
backends never branch on the implementation themselves.
"""
import sys
import time

import asyncio   # MicroPython >= 1.20 aliases uasyncio as asyncio

try:
    import _thread
except ImportError:   # many firmware builds omit it
    _thread = None

MICROPYTHON = sys.implementation.name == "micropython"


if hasattr(time, "ticks_ms"):
    ticks_ms = time.ticks_ms
    ticks_diff = time.ticks_diff
else:
    def ticks_ms():
        return int(time.monotonic() * 1000)

    def ticks_diff(a, b):
        return a - b


if hasattr(asyncio, "sleep_ms"):
    sleep_ms = asyncio.sleep_ms
else:
    def sleep_ms(ms):
        return asyncio.sleep(ms / 1000)


if hasattr(asyncio, "ThreadSafeFlag"):
    ThreadSafeFlag = asyncio.ThreadSafeFlag
else:
    class ThreadSafeFlag:
        """CPython stand-in for MicroPython's ``asyncio.ThreadSafeFlag``.

        ``set()`` may be called from any thread; ``wait()`` is awaited on the
        loop and auto-clears, matching the MicroPython semantics. Must be
        constructed inside the running loop it will signal.
        """

        def __init__(self):
            self._loop = asyncio.get_running_loop()
            self._event = asyncio.Event()

        def set(self):
            try:
                self._loop.call_soon_threadsafe(self._event.set)
            except RuntimeError:   # loop already closed
                pass

        def clear(self):
            self._event.clear()

        async def wait(self):
            await self._event.wait()
            self._event.clear()
