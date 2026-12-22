"""The market data store as the portfolio's source of corporate actions and prices (the only module here that imports
marketdata). Raw prices and raw share ratios, because the live record holds the shares the broker holds.

- `actions`: each split, bonus and dividend with its ex-date in (after, upto] for the tickers named, as events with source
  STORE_ACTION and the key `ACT-<ticker>-<ex_date>-<kind>`, so a sync that sees one twice adds it once. A split or bonus
  carries the ex-date's close (else the last one before it), at which a fraction of a share is paid in cash.
- `closes`, `day_bar`: the day's close, and its (low, high, close), for valuation and for pricing a missed buy.
- `is_trading_day`, `symbols`: the NSE calendar, and the stock symbols the store knows (to read a broker symbol).
- `open_market`, `broker_secrets`: the store opened read-only as marketdata's own config says, and the Angel One secrets
  (ANGEL_*) from the environment or marketdata/credentials.env: the same account and the same file market data uses.
"""

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from app.cli import Gate
from portfolio.adapters.angelone import BROKER_SECRETS
from portfolio.core.events import Event

if TYPE_CHECKING:
    from marketdata.api import MarketData


def open_market() -> "MarketData":
    """The market data store (marketdata.api.MarketData), read-only; the caller closes it. No store yet is app.cli.Gate (exit 3:
    run the market data backfill first); its update holding the store past the reader's wait is Gate too (the next try reads)."""
    from marketdata.api import MarketData  # here, so importing the portfolio does not load DuckDB

    try:
        return MarketData.open()
    except FileNotFoundError as e:  # with marketdata's config loaded, only the store file can be missing
        raise Gate(f"no market data store yet ({e}); run python -m marketdata backfill first") from None


@contextmanager
def reading() -> Iterator[None]:
    """Turn marketdata's Busy (its update holds the store) into app.cli.Gate for the block."""
    from marketdata.errors import Busy

    try:
        yield
    except Busy as e:
        raise Gate(f"the market data update holds the store: {e}; the next try reads it") from None


def broker_secrets(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """{name: value} of BROKER_SECRETS; ValueError naming each one missing or still a <placeholder> (values never shown)."""
    from marketdata import config
    from marketdata.credentials import unset

    found = config.load_env(env)
    missing = [n for n in BROKER_SECRETS if unset(found.get(n))]
    if missing:
        raise ValueError(f"missing or placeholder secrets: {', '.join(missing)} (set them in the environment or marketdata/credentials.env)")
    return {n: found[n].strip() for n in BROKER_SECRETS}

KINDS = {"split": "Split", "bonus": "Bonus", "dividend": "Dividend"}
ORDER = {"Dividend": 0, "Split": 1, "Bonus": 2}
LOOKBACK_DAYS = 30


class StoreActions:
    def __init__(self, md, portfolio: str = "live"):
        """md: a marketdata.api.MarketData (or a view of it) the caller opened and closes."""
        self.md, self.portfolio = md, portfolio

    def actions(self, tickers: Iterable[str], after: str, upto: str) -> list[Event]:
        """Asked one ticker at a time, so each event names the ticker the book holds even when the store knows the stock by a
        newer name. On one ex-date a dividend comes before a split or bonus (its amount is per share before them)."""
        events = []
        for ticker in sorted(set(tickers)):
            frame = self.md.actions([ticker], start=after, end=upto, basis="raw")
            for r in frame[frame.ex_date > after].itertuples(index=False):
                kind = KINDS[r.kind]
                if kind == "Dividend":
                    payload = {"ticker": ticker, "perShare": float(r.amount)}
                else:
                    payload = {"ticker": ticker, "ratio": float(r.ratio)}
                    close = self._close_by(ticker, r.ex_date)
                    if close:
                        payload["close"] = close
                events.append(Event(self.portfolio, "strategy", r.ex_date, kind, f"ACT-{ticker}-{r.ex_date}-{r.kind}", payload, "STORE_ACTION"))
        return sorted(events, key=lambda e: (e.day, e.get("ticker"), ORDER[e.kind]))

    def _close_by(self, ticker: str, day: str) -> float | None:
        """The last raw close on or before day within LOOKBACK_DAYS (the ex-date's own when the store has it), at which a fraction
        of a share is paid; None when the stock has no bar in that window (the fraction is then flagged, not paid)."""
        start = (date.fromisoformat(day) - timedelta(days=LOOKBACK_DAYS)).isoformat()
        bars = self.md.bars([ticker], start=start, end=day, adjust="raw")
        return float(bars.close.iloc[-1]) if len(bars) else None

    def is_trading_day(self, day: str) -> bool:
        return bool(self.md.calendar().is_trading_day(day))

    def next_trading_day(self, day: str) -> str:
        """The first trading day after day."""
        d = date.fromisoformat(day) + timedelta(days=1)
        while not self.is_trading_day(d.isoformat()):
            d += timedelta(days=1)
        return d.isoformat()

    def symbols(self) -> frozenset[str]:
        return frozenset(self.md.instruments("equity").symbol)

    def close_on(self, ticker: str, day: str) -> float | None:
        """The last raw close of ticker on or before day (within the look-back), or None."""
        return self._close_by(ticker, day)

    def closes(self, tickers: Iterable[str], day: str) -> dict[str, float]:
        """ticker -> its raw close on day (a ticker that did not trade that day is left out)."""
        names = sorted(set(tickers))
        if not names:
            return {}
        bars = self.md.bars(names, start=day, end=day, adjust="raw")
        return {r.symbol: float(r.close) for r in bars.itertuples(index=False)}

    def day_bar(self, ticker: str, day: str) -> tuple[float, float, float] | None:
        """(low, high, close) of ticker on day, raw, or None when it has no bar that day."""
        bars = self.md.bars([ticker], start=day, end=day, adjust="raw")
        if bars.empty:
            return None
        r = bars.iloc[0]
        return float(r.low), float(r.high), float(r.close)


TASK = "Portfolio Sync"
SYNC_UNTIL = 23 * 60 + 30  # the last retry, 23:30 IST: the day's tradebook is gone at midnight


def sync_repeat(at: str) -> dict[str, str]:
    """Every 30 minutes from `at` (HH:MM IST) until 23:30; ValueError when `at` leaves no half hour before then."""
    h, _, m = at.partition(":")
    if not (h.isdigit() and m.isdigit() and len(m) == 2 and int(h) < 24 and int(m) < 60):
        raise ValueError(f"--at must be HH:MM IST, got {at!r}")
    left = SYNC_UNTIL - (int(h) * 60 + int(m))
    if left < 30:
        raise ValueError(f"--at {at}: the task retries until 23:30 IST, so start it by 23:00")
    return {"Interval": "PT30M", "Duration": f"PT{left // 60}H{left % 60}M", "StopAtDurationEnd": "false"}


def sync_task_xml(repo: Path, at: str, user: str | None) -> str:
    """The Windows Task Scheduler task of the daily sync, laid out as market data's own (marketdata.services.schedule, its ADR
    0004): daily at `at` IST and every 30 minutes until 23:30, at start-up and at log-on, missed starts run when the PC is back;
    the action is the root environment's Python running `-m portfolio sync --scheduled` in repo."""
    from marketdata.services import schedule

    python = repo / ".venv" / ("Scripts/python.exe" if schedule.windows() else "bin/python")
    return schedule.task_xml([str(python)], repo, at, user=user, command=["-m", "portfolio", "sync", "--scheduled"], repeat=sync_repeat(at),
                             about="Portfolio daily sync with Angel One (python -m portfolio sync)")


def sync_task(action: str, xml: str) -> int:
    """install, show or remove the task (schtasks; off Windows it prints the XML and returns 1)."""
    from marketdata.services import schedule

    if action == "install":
        return schedule.install(xml, task=TASK)
    return schedule.show(xml=xml, task=TASK) if action == "show" else schedule.remove(task=TASK)


def send_mail(mail: dict | None, subject: str, body: str, env: Mapping[str, str]) -> bool:
    """The sync's digest through market data's mailer: SMTP with STARTTLS, credentials only from SMTP_USER and SMTP_PASSWORD,
    best effort (a failed or unset send is logged, never fails the sync)."""
    from marketdata.services import mailer

    return mailer.send(mail, subject, body, env)
