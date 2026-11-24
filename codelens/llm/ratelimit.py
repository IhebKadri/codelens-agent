"""Thread-safe per-provider rate limiting and cooldown bookkeeping."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Iterable


class RateLimiter:
    """Sliding-window limiter with a minimum interval between requests.

    ``wait(provider)`` blocks until the provider may be called, then records the
    call.  Providers that do not consume quota (the deterministic ``mock``
    provider) are exempt by default; callers still invoke ``wait`` uniformly.

    A cooldown can be armed after a 429/503 response.  ``is_cooling_down`` lets
    the client skip such a provider during failover instead of blocking on it.
    """

    def __init__(
        self,
        rpm: int = 25,
        min_interval: float | None = None,
        window: float = 60.0,
        exempt: Iterable[str] = ("mock",),
    ) -> None:
        # 60 RPM is a generous hard ceiling; higher values only cause 429s.
        self.rpm = max(1, min(60, int(rpm)))
        self.window = float(window)
        self.min_interval = (
            float(min_interval)
            if min_interval is not None
            else self.window / self.rpm
        )
        self.exempt = frozenset(str(name).lower() for name in exempt)
        self._lock = threading.RLock()
        self._events: dict[str, deque[float]] = {}
        self._last: dict[str, float] = {}
        self._cooldown_until: dict[str, float] = {}

    def _name(self, provider: str) -> str:
        return str(provider).lower()

    def set_cooldown(self, provider: str, seconds: float = 60.0) -> None:
        """Block ``provider`` for at least ``seconds`` from now."""

        name = self._name(provider)
        with self._lock:
            until = time.monotonic() + max(0.0, float(seconds))
            self._cooldown_until[name] = max(self._cooldown_until.get(name, 0.0), until)

    def cooldown_remaining(self, provider: str) -> float:
        """Seconds left in the provider cooldown (zero when available)."""

        name = self._name(provider)
        with self._lock:
            return max(0.0, self._cooldown_until.get(name, 0.0) - time.monotonic())

    def is_cooling_down(self, provider: str) -> bool:
        return self.cooldown_remaining(provider) > 0.0

    def clear_cooldowns(self) -> None:
        with self._lock:
            self._cooldown_until.clear()

    def wait(self, provider: str) -> None:
        """Block until the provider has quota, then consume one slot."""

        name = self._name(provider)
        if name in self.exempt:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                events = self._events.setdefault(name, deque())
                while events and events[0] <= now - self.window:
                    events.popleft()

                delay = 0.0
                cooldown_end = self._cooldown_until.get(name, 0.0)
                if cooldown_end > now:
                    delay = max(delay, cooldown_end - now)
                last = self._last.get(name)
                if last is not None:
                    delay = max(delay, self.min_interval - (now - last))
                if events and len(events) >= self.rpm:
                    delay = max(delay, events[0] + self.window - now)

                if delay <= 1e-9 and len(events) < self.rpm:
                    events.append(now)
                    self._last[name] = now
                    return
            # Cap each sleep so a changed cooldown/window is noticed promptly.
            time.sleep(min(max(delay, 0.001), self.window))
