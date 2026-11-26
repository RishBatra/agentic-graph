"""
async_runner.py - run async code (Google ADK agents) from normal, synchronous code (Streamlit).

The problem
-----------
ADK agents are `async` (runner.run_async). Streamlit scripts are plain synchronous code
that re-runs top to bottom on every click. The obvious fix, `asyncio.run(...)`, creates and
then CLOSES a new event loop each call. LiteLLM/httpx keep connections tied to the loop
they were created on, so the second call fails with "Event loop is closed".

The fix
-------
Start ONE event loop in a background thread, keep it alive for the life of the process,
and send every coroutine to it. `run_async(coro)` blocks until the result is ready.
"""

import asyncio
import threading
from typing import Any, Coroutine

_loop: asyncio.AbstractEventLoop | None = None
_lock = threading.Lock()


def _get_loop() -> asyncio.AbstractEventLoop:
    """Create the background loop on first use, then reuse it."""
    global _loop
    with _lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            thread = threading.Thread(target=_loop.run_forever, name="adk-event-loop", daemon=True)
            thread.start()
        return _loop


def run_async(coro: Coroutine) -> Any:
    """Run `coro` on the shared background loop and wait for its result.

    Example:
        reply = run_async(agent_caller.call("hello"))
    """
    future = asyncio.run_coroutine_threadsafe(coro, _get_loop())
    return future.result()  # re-raises any exception from inside the coroutine
