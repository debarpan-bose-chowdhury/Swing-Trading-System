"""Rate limits, the circuit breaker and retries: driven by a fake clock, so nothing sleeps for real."""

import time

import pytest

from marketdata.core.models import SourceLimits
from marketdata.errors import NoData, NotPublished, Paused, RateLimited, SourceError
from marketdata.services import ratelimit
from marketdata.services.ratelimit import Breaker, TokenBucket, retry


class FakeTime:
    """A clock that only moves when something sleeps."""

    def __init__(self, start: float = 1000.0):
        self.now = start
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def take_times(bucket: TokenBucket, fake: FakeTime, n: int, cost: int = 1) -> list[float]:
    times = []
    for _ in range(n):
        bucket.take(cost)
        times.append(fake.now)
    return times


def test_bucket_spacing():
    fake = FakeTime()
    smartapi = TokenBucket(SourceLimits(calls_per_second=3, min_gap_seconds=0.4), clock=fake.clock, sleep=fake.sleep)
    times = take_times(smartapi, fake, 10)
    assert times[0] == 1000.0, "the first call goes at once"
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert min(gaps) >= 0.4 - 1e-9 and max(gaps) <= 0.4 + 1e-9

    fake = FakeTime()
    nse_files = TokenBucket(SourceLimits(calls_per_second=2), clock=fake.clock, sleep=fake.sleep)
    times = take_times(nse_files, fake, 5)
    assert [round(b - a, 9) for a, b in zip(times, times[1:], strict=False)] == [0.5] * 4

    fake = FakeTime()
    bucket = TokenBucket(SourceLimits(calls_per_second=2), clock=fake.clock, sleep=fake.sleep)
    bucket.take()
    fake.now += 10  # a quiet spell: the next call goes at once
    bucket.take()
    assert fake.sleeps == []


def test_hourly_budget_blocks():
    fake = FakeTime()
    bucket = TokenBucket(SourceLimits(calls_per_second=100, hourly_budget=5), clock=fake.clock, sleep=fake.sleep)
    times = take_times(bucket, fake, 6)
    assert times[4] - times[0] < 1
    assert times[5] == pytest.approx(times[0] + 3600)

    # Yahoo: one batch of 50 every 15 s and 2,000 requests an hour, so the 41st batch waits for the hour to roll.
    fake = FakeTime()
    yahoo = TokenBucket(SourceLimits(calls_per_second=1 / 15, rows_per_call=50, hourly_budget=2000), clock=fake.clock, sleep=fake.sleep)
    times = take_times(yahoo, fake, 41, cost=50)
    assert min(b - a for a, b in zip(times, times[1:], strict=False)) >= 15 - 1e-9
    assert times[39] - times[0] < 3600
    assert times[40] == pytest.approx(times[0] + 3600)

    with pytest.raises(ValueError):
        yahoo.take(2001)

    # Mixed costs: a call of 50 needs only the 60-cost call to expire, not the later 30-cost one.
    fake = FakeTime()
    bucket = TokenBucket(SourceLimits(calls_per_second=100, hourly_budget=100), clock=fake.clock, sleep=fake.sleep)
    first = take_times(bucket, fake, 1, cost=60)[0]
    fake.now += 100  # keep the two candidate answers (first + 3600, second + 3600) far apart
    second = take_times(bucket, fake, 1, cost=30)[0]
    assert second - first == pytest.approx(100)
    assert take_times(bucket, fake, 1, cost=50)[0] == pytest.approx(first + 3600, abs=1e-6)


def test_gap_measured_from_end_of_call():
    fake = FakeTime()
    yahoo = TokenBucket(SourceLimits(calls_per_second=1 / 15, rows_per_call=50, hourly_budget=2000), clock=fake.clock, sleep=fake.sleep)
    yahoo.take(50)
    fake.now += 10  # the batch takes 10 s
    yahoo.done()
    yahoo.take(50)
    assert fake.now == pytest.approx(1000 + 10 + 15), "the next batch waits a full gap after the previous one ended"

    fake = FakeTime()
    quick = TokenBucket(SourceLimits(calls_per_second=2), clock=fake.clock, sleep=fake.sleep)
    quick.take()
    fake.now += 0.1
    quick.done()
    quick.take()
    assert fake.now == pytest.approx(1000.6), "a quick call: the gap runs from its end"

    fake = FakeTime()
    idle = TokenBucket(SourceLimits(calls_per_second=2), clock=fake.clock, sleep=fake.sleep)
    idle.done()  # done before any take only sets the gap from now
    idle.take()
    assert fake.now == pytest.approx(1000.5)


def test_bad_arguments_rejected():
    bucket = TokenBucket(SourceLimits(calls_per_second=2), clock=FakeTime().clock, sleep=lambda s: pytest.fail("slept"))
    with pytest.raises(ValueError):
        bucket.take(-1)
    calls = []
    for kw in ({"jitter": 1.0}, {"jitter": -0.1}, {"jitter": 1.5}, {"attempts": 0}, {"attempts": -2}):
        with pytest.raises(ValueError):
            retry(lambda: calls.append(1), sleep=lambda s: pytest.fail("slept"), **kw)
    assert calls == [], "bad arguments are rejected before any call"
    assert retry(lambda: "ok", jitter=0.0, attempts=1) == "ok"


def test_breaker_trips_after_five_rate_limits():
    breaker = Breaker()
    for _ in range(4):
        breaker.record(ok=False, rate_limited=True)
    breaker.record(ok=True, rate_limited=False)  # a success resets the streak
    for _ in range(4):
        breaker.record(ok=False, rate_limited=True)
    breaker.record(ok=False, rate_limited=False)  # another failure neither counts nor resets
    assert not breaker.open
    breaker.record(ok=False, rate_limited=True)
    assert breaker.open
    breaker.record(ok=True, rate_limited=False)
    assert breaker.open, "an open breaker stays open for the run"

    small = Breaker(trip_after=2)
    small.record(ok=False, rate_limited=True)
    small.record(ok=False, rate_limited=True)
    assert small.open


def test_retry_backoff_and_not_published():
    fake = FakeTime()
    outcomes = [SourceError("nse_files", "HTTP 503"), RateLimited("nse_files", "HTTP 429"), b"done"]

    def call():
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    assert retry(call, sleep=fake.sleep) == b"done"
    assert len(fake.sleeps) == 2
    assert 1.5 <= fake.sleeps[0] <= 2.5 and 3.0 <= fake.sleeps[1] <= 5.0

    fake = FakeTime()
    calls = []

    def always_fails():
        calls.append(1)
        raise SourceError("yahoo", f"failure {len(calls)}")

    with pytest.raises(SourceError, match="failure 3"):
        retry(always_fails, attempts=3, sleep=fake.sleep)
    assert len(calls) == 3 and len(fake.sleeps) == 2

    for error in (NotPublished("nse_files", "not out yet"), NoData("nse_files", "no file", 404), Paused("smartapi", "paused"), ValueError("a bug")):
        fake = FakeTime()
        calls.clear()

        def fails_once(error=error):
            calls.append(1)
            raise error

        with pytest.raises(type(error)):
            retry(fails_once, sleep=fake.sleep)
        assert len(calls) == 1 and fake.sleeps == []


def test_default_sleep_and_clock_resolved_at_call_time(monkeypatch):
    fake = FakeTime()
    monkeypatch.setattr(time, "sleep", fake.sleep)
    monkeypatch.setattr(time, "monotonic", fake.clock)
    bucket = TokenBucket(SourceLimits(calls_per_second=2))
    bucket.take()
    bucket.take()
    assert fake.sleeps == [0.5]

    outcomes = [SourceError("x", "once"), "ok"]

    def call():
        out = outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    assert ratelimit.retry(call) == "ok"
    assert len(fake.sleeps) == 2
