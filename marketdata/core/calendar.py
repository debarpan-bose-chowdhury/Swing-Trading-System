"""NSE trading calendar (weekends, holidays and special sessions from a day map) and the rebalance schedule."""

from datetime import date, datetime, time, timedelta, timezone

import pandas as pd

IST = timezone(timedelta(hours=5, minutes=30))  # India has no DST
STATUSES = ("trading", "holiday", "special")
# Sessions NSE held on a weekend or a holiday that its holiday list doesn't carry (Budget days, disaster-recovery drills, Muhurat). A
# backfill adds those of its range (services.reference.special_sessions_step).
# The weekends are every one from 2007-09-22 to 2026-12-24 with a price file in NSE's archive (all asked on 2026-12-25).
# shortcut: a hand-kept list, add a session NSE announces by circular; upgrade when NSE serves them as data.
SPECIAL_SESSIONS = ("2009-10-17", "2010-02-06", "2012-01-07", "2012-03-03", "2012-04-28", "2012-09-08", "2013-05-11", "2014-03-22", "2015-02-28",
                    "2020-02-01", "2024-01-20", "2024-03-02", "2024-05-18", "2025-02-01", "2025-10-21", "2026-02-01",
                    # Muhurat on a weekday that is a normal trading day otherwise unlisted: sessions already, with an evening of their own
                    "2012-11-13", "2014-10-23", "2015-11-11", "2017-10-19", "2018-11-07", "2021-11-04", "2022-10-24", "2024-11-01")  # fmt: skip

# Real sessions NSE halted for the day: their file is whole, though it holds fewer stocks than quality.minStocksPerDay
HALTED_SESSIONS = ("2009-05-18",)  # the 2009 election result: two upper circuits, 578 stocks traded, NIFTY 50 up 17.7%


class Calendar:
    """days maps ISO date -> "trading" | "holiday" | "special"; an unlisted weekday is open, an unlisted weekend closed."""

    def __init__(self, days: dict[str, str]):
        bad = {d: s for d, s in days.items() if s not in STATUSES}
        if bad:
            sample = dict(list(bad.items())[:3])
            raise ValueError(f"calendar status must be one of {STATUSES}: {len(bad)} bad entries, e.g. {sample}")
        self.holidays = {d for d, s in days.items() if s == "holiday"}
        self.open = {d for d, s in days.items() if s != "holiday"}
        self.special = {d for d, s in days.items() if s == "special"}  # a special session (Muhurat, a weekend session): its own hours

    def is_trading_day(self, day: date | str) -> bool:
        day = date.fromisoformat(str(day))
        if day.isoformat() in self.open:
            return True
        return day.weekday() < 5 and day.isoformat() not in self.holidays

    def is_special_day(self, day: date | str) -> bool:
        """Whether day has a special session (status "special"), whose hours may differ from the normal day's, such as the
        evening Muhurat session."""
        return date.fromisoformat(str(day)).isoformat() in self.special

    def days(self, start: date, end: date) -> list[date]:
        return [start + timedelta(n) for n in range((end - start).days + 1) if self.is_trading_day(start + timedelta(n))]

    def sessions_between(self, after: str | None, through: str) -> list[str]:
        """Trading days after `after` up to and including `through`, as ISO text. after=None (nothing stored) is refused."""
        if after is None:
            raise ValueError("no stored sessions: run backfill first")
        start = date.fromisoformat(after) + timedelta(days=1)
        return [d.isoformat() for d in self.days(start, date.fromisoformat(through))]

    def add_sessions(self, day: date, n: int) -> date:
        """The n-th trading day after day (n = 1: the next one); day itself when n is 0."""
        for _ in range(n):
            day += timedelta(days=1)
            while not self.is_trading_day(day):
                day += timedelta(days=1)
        return day

    def last_final_session(self, now: datetime, final_after: str = "20:00") -> date:
        """Most recent trading day whose session is final (today only from final_after IST). now must be timezone aware."""
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone aware")
        now = now.astimezone(IST)
        day = now.date()
        if not (self.is_trading_day(day) and now.time() >= time.fromisoformat(final_after)):
            day -= timedelta(days=1)
            while not self.is_trading_day(day):
                day -= timedelta(days=1)
        return day

    def live_rebalance_date(self, today: date) -> date | None:
        """Last Monday-Friday NSE trading day of today's ISO week, None when the week has none."""
        monday = today - timedelta(days=today.weekday())
        week = [monday + timedelta(days=n) for n in range(5)]
        return next((d for d in reversed(week) if self.is_trading_day(d)), None)

    def scheduled(self, day: date | str, schedule: str) -> bool:
        """Is the weekly rebalance date `day` one the portfolio is rebalanced on? weekly: every one; monthly: the last one of its
        month, i.e. the next week that has a rebalance date has it in another month (a holiday can move a week's date either way)."""
        if schedule == "weekly":
            return True
        d = date.fromisoformat(str(day))
        monday = d + timedelta(days=7 - d.weekday())
        while (following := self.live_rebalance_date(monday)) is None:
            monday += timedelta(days=7)
        return following.month != d.month

    def execution_date(self, rebalance: date) -> date:
        """First Monday-Friday NSE trading day after the rebalance date (the order is placed at its open)."""
        day = rebalance + timedelta(days=1)
        while day.weekday() >= 5 or not self.is_trading_day(day):
            day += timedelta(days=1)
        return day


def rebalance_dates(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Last Monday-Friday date present in each ISO week (weekend special sessions are ignored)."""
    days = index[index.weekday < 5]
    iso = days.isocalendar()
    return pd.DatetimeIndex(pd.Series(days, index=days).groupby([iso.year.to_numpy(), iso.week.to_numpy()]).max().sort_values())
