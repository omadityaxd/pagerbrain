"""Keep the machine awake during an eval, and notice when it slept anyway.

A suspended laptop freezes the lab, the agent and their clocks' meaning partway through an
incident, so a run that slept measures nothing.
"""

from __future__ import annotations

import contextlib
import sys
import threading
import time
from collections.abc import Callable, Iterator
from types import TracebackType

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001
TICK_S = 5.0
SUSPENDED_GAP_S = 60.0


@contextlib.contextmanager
def keep_awake() -> Iterator[None]:
    """Asks Windows not to idle into sleep until the block ends (the screen may turn off).

    It changes no settings. It cannot stop a closed lid, and on battery Windows may ignore it.
    """
    if sys.platform != "win32":
        yield
        return
    import ctypes

    ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
    try:
        yield
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS)


class SuspendWatch:
    """A background ticker: a long gap between two ticks means the machine was suspended."""

    def __init__(self, clock: Callable[[], float] = time.time, tick_s: float = TICK_S) -> None:
        self._clock = clock
        self._tick_s = tick_s
        self._last = clock()
        self._longest = 0.0
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        while not self._done.wait(self._tick_s):
            self.tick()

    def tick(self) -> None:
        now = self._clock()
        self._longest = max(self._longest, now - self._last)
        self._last = now

    @property
    def suspended_s(self) -> float:
        """The longest time the machine was suspended, or 0."""
        self.tick()
        return self._longest if self._longest > SUSPENDED_GAP_S else 0.0

    def __enter__(self) -> SuspendWatch:
        self._last = self._clock()
        self._thread.start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self._done.set()
        self._thread.join()
