"""Time sources for the autonomy kernel.

Every time-dependent decision (retry backoff, lease expiry, audit timestamps) flows
through a single :class:`Clock`, so a whole PDCA cycle can be replayed deterministically:
with :class:`FakeClock` the same input always yields byte-identical ledger and audit
rows, which is what makes an autonomous loop auditable after the fact.

The kernel never moves time forward on its own — only an external actor (the real
world, or a test) advances :class:`FakeClock`. Hidden time travel would make a retry
schedule unreproducible.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol, runtime_checkable


@runtime_checkable
class Clock(Protocol):
    """Read-only source of epoch milliseconds."""

    def now_ms(self) -> int:
        """Current time in milliseconds since the Unix epoch."""
        ...


class SystemClock:
    """Wall-clock time from the host.

    ``source`` is injectable so tests can pin "now" without monkeypatching modules.
    """

    def __init__(self, source: Callable[[], float] = time.time) -> None:
        self._source = source

    def now_ms(self) -> int:
        return int(self._source() * 1000)


class FakeClock:
    """Manually advanced clock; time only moves when a caller asks for it."""

    def __init__(self, start_ms: int = 0) -> None:
        if start_ms < 0:
            raise ValueError("start_ms must be >= 0")
        self._now_ms = start_ms

    def now_ms(self) -> int:
        return self._now_ms

    def advance(self, delta_ms: int) -> int:
        """Move time forward; returns the new ``now``."""
        if delta_ms < 0:
            raise ValueError("cannot move time backwards")
        self._now_ms += delta_ms
        return self._now_ms

    def set(self, when_ms: int) -> int:
        """Jump to an absolute time; never allowed to rewind."""
        if when_ms < self._now_ms:
            raise ValueError("cannot move time backwards")
        self._now_ms = when_ms
        return self._now_ms


def backoff_ms(attempt: int, *, base_ms: int, cap_ms: int) -> int:
    """Deterministic exponential backoff for the ``attempt``-th failure (1-based).

    No jitter: a jittered schedule cannot be replayed, and the kernel prefers an
    auditable retry plan over one that merely spreads load. ``base_ms == 0`` means no
    delay at all, which is the fail-closed default for an unset deployment.
    """
    if attempt < 1:
        raise ValueError("attempt must be >= 1")
    if base_ms <= 0:
        return 0
    growth = base_ms << min(attempt - 1, 20)
    if cap_ms <= 0:
        return growth
    return min(growth, cap_ms)
