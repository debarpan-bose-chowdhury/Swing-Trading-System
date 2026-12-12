"""NSE trading calendar (weekends and holidays from nse_calendar.json, plus special sessions) and the rebalance schedule."""

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd


class Calendar:
    def __init__(self, path: str | Path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        self.holidays = set(data.get("holidays", []))
        self.special = set(data.get("specialSessions", []))

    def is_trading_day(self, day: date | str) -> bool:
        day = date.fromisoformat(str(day))
        if day.isoformat() in self.special:
            return True
        return day.weekday() < 5 and day.isoformat() not in self.holidays

    def days(self, start: date, end: date) -> list[date]:
        return [start + timedelta(n) for n in range((end - start).days + 1) if self.is_trading_day(start + timedelta(n))]

    def last_final_session(self, now: datetime, final_after: str) -> date:
        """Most recent trading day whose session is final (today only after final_after)."""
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


def scheduled(day: date | str, schedule: str) -> bool:
    """Is the weekly rebalance date `day` one the portfolio is rebalanced on? weekly: every one; monthly: the last one of its month."""
    d = date.fromisoformat(day) if isinstance(day, str) else day
    return schedule == "weekly" or (d + timedelta(days=7)).month != d.month
