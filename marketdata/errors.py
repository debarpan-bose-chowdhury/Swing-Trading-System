"""Errors the market data module raises, and its exit codes (CONVENTIONS §1, the table in CLAUDE.md): the one place they are
defined, used by the CLI, the run's result and the check/status verdict."""

OK = 0  # done
FAILED = 1  # failed, or a usage error
BUSY = 2  # another writer holds the store: the next trigger retries
GATE = 3  # gate not met: behind, history not backfilled, or no store yet


class MarketDataError(Exception):
    """Base of every market data error."""


class SourceError(MarketDataError):
    """A source failed to give what was asked."""

    def __init__(self, source: str, reason: str, status: int | None = None):
        super().__init__(f"{source}: {reason}")
        self.source = source
        self.reason = reason
        self.status = status


class BodyError(SourceError):
    """The source answered with an error of its own in the body (HttpClient's body_error): a code and message, never a secret."""


class RateLimited(SourceError):
    """The source refused a call for its rate limit."""


class NotPublished(SourceError):
    """The day's file isn't out yet."""


class NoData(SourceError):
    """The source has no data for that day (NSE's 404 for a past day's file, or a `<day>.missing` marker): not a failure, never retried;
    an empty answer, which on a session every source has nothing for means a holiday the calendar lacks."""


class Paused(SourceError):
    """The source is not called again this run: its circuit breaker opened, or the provider stopped itself (e.g. a refused login)."""


class Busy(MarketDataError):
    """Another writer holds the store lock."""


def session_span(days: list[str]) -> str:
    """Sessions (ISO dates) named for a message: the one, or the first and last ("2026-11-02 .. 2026-11-30"), never all of them
    (after weeks offline a list would fill the line)."""
    first, last = min(days), max(days)
    return first if first == last else f"{first} .. {last}"


class Stale(MarketDataError):
    """The store is behind: these final sessions are missing (all of them in missing_sessions; the message names the count, the
    first and the last)."""

    def __init__(self, missing_sessions: list[str]):
        super().__init__(f"store is missing {len(missing_sessions)} session(s): {session_span(missing_sessions)}")
        self.missing_sessions = missing_sessions


class NotBackfilled(Stale):
    """The stored history can't be trusted yet: no backfill has covered the configured start, or sessions inside it hold no bars. A
    Stale, so a guard that stops on Stale stops here too; the cure is a backfill, which the daily update never runs."""

    def __init__(self, problems: list[str]):
        MarketDataError.__init__(self, "; ".join(problems))
        self.problems = problems
        self.missing_sessions: list[str] = []
