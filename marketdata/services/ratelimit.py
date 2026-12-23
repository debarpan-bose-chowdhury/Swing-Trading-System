"""Rate limits, the circuit breaker and retries for source calls.

Clocks and sleeps are injectable; a None default resolves time.monotonic / time.sleep at call time, so tests can patch them.
"""

import random
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence

from marketdata.core.models import SourceLimits
from marketdata.errors import NoData, NotPublished, Paused, SourceError

HOUR = 3600.0


class TokenBucket:
    """Spaces calls by max(1 / calls_per_second, min_gap_seconds) and keeps an hour's cost within hourly_budget, sleeping as needed.

    The gap runs from the later of a call's start (take) and its end (done).
    """

    def __init__(self, limits: SourceLimits, clock: Callable[[], float] | None = None, sleep: Callable[[float], None] | None = None):
        self.limits = limits
        self._clock = clock
        self._sleep = sleep
        self._gap = max(1.0 / limits.calls_per_second, limits.min_gap_seconds)
        self._next: float | None = None
        self._window: deque[tuple[float, int]] = deque()  # (time, cost) of calls in the last hour
        self._used = 0
        self._lock = threading.Lock()

    def take(self, cost: int = 1) -> None:
        """Wait until a call costing `cost` requests against the hourly budget may go, then count it."""
        budget = self.limits.hourly_budget
        if cost < 0:
            raise ValueError(f"a call can't cost {cost}")
        if budget is not None and cost > budget:
            raise ValueError(f"a call costing {cost} can never fit an hourly budget of {budget}")
        clock = self._clock or time.monotonic
        sleep = self._sleep or time.sleep
        with self._lock:
            while True:
                now = clock()
                while self._window and self._window[0][0] + HOUR <= now:
                    self._used -= self._window.popleft()[1]
                wait = 0.0 if self._next is None else self._next - now
                if budget is not None and self._used + cost > budget:
                    wait = max(wait, self._budget_frees_at(budget - cost) - now)
                if wait <= 0:
                    break
                sleep(wait)
            self._window.append((now, cost))
            self._used += cost
            self._next = now + self._gap

    def done(self) -> None:
        """Mark the end of a call: the next call waits a full gap from now.

        HttpClient calls it after every request. Providers that don't use HttpClient (Yahoo through yfinance) must call it
        after each batch, as today's fetcher waits 15 s after a batch ends.
        """
        clock = self._clock or time.monotonic
        with self._lock:
            end = clock() + self._gap
            self._next = end if self._next is None else max(self._next, end)

    def _budget_frees_at(self, allowed: int) -> float:
        """When enough of the hour's calls expire that at most `allowed` requests remain counted."""
        used = self._used
        for at, cost in self._window:
            used -= cost
            if used <= allowed:
                return at + HOUR
        return self._window[-1][0] + HOUR


class Breaker:
    """Opens after trip_after rate-limited results in a row and stays open for the run.

    A success resets the streak; a failure that isn't a rate limit neither counts nor resets it. Safe to share between threads.
    """

    def __init__(self, trip_after: int = 5):
        self.trip_after = trip_after
        self._open = False
        self._streak = 0
        self._lock = threading.Lock()

    @property
    def open(self) -> bool:
        with self._lock:
            return self._open

    def record(self, ok: bool, rate_limited: bool = False) -> None:
        with self._lock:
            if ok:
                self._streak = 0
            elif rate_limited:
                self._streak += 1
                if self._streak >= self.trip_after:
                    self._open = True


def retry[T](call: Callable[[], T], attempts: int = 3, backoff: Sequence[float] = (2, 4, 8), jitter: float = 0.25,
             sleep: Callable[[float], None] | None = None) -> T:
    """Call `call()`, retrying a SourceError with backoff (each delay ± jitter); NotPublished, NoData and Paused are raised at once."""
    if attempts < 1:
        raise ValueError(f"attempts must be >= 1, got {attempts}")
    if not 0 <= jitter < 1:
        raise ValueError(f"jitter must be in [0, 1), got {jitter}")
    for attempt in range(attempts):
        try:
            return call()
        except (NotPublished, NoData, Paused):
            raise
        except SourceError:
            if attempt == attempts - 1:
                raise
            delay = backoff[min(attempt, len(backoff) - 1)] * random.uniform(1 - jitter, 1 + jitter)
            (sleep or time.sleep)(delay)
