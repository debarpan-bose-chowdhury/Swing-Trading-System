"""Shared port contract checks: every provider test calls check_<port> for each port its source claims.

Each check asks the source once, asserts the port's promises (declared columns, ISO dates, no duplicate keys, dates inside the range
asked, numeric columns of a numeric dtype, name / limits / credentials set) and returns the answer, so the test can go on to check
values.
"""

from datetime import date

import pandas as pd

from marketdata.core.models import BAR_COLS, CAP_COLS, SURV_COLS, TRI_COLS, Action, Instrument, SourceLimits
from marketdata.core.ports import CorporateActions, DailyBars, Holidays, IndexBars, Instruments, MarketCaps, Source, Surveillance, TotalReturn

TEXT_COLS = ("symbol", "date", "index", "list", "stage")  # every other frame column is a number
SURV_LISTS = ("ASM", "GSM", "T2T", "BAND")


def _iso(value) -> bool:
    try:
        return isinstance(value, str) and len(value) == 10 and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def check_source(source) -> None:
    assert isinstance(source, Source), f"{source!r} lacks name, limits or credentials"
    assert isinstance(source.name, str) and source.name, "name must be a non-empty string"
    assert isinstance(source.limits, SourceLimits), f"{source.name}: limits must be a SourceLimits"
    assert isinstance(source.credentials, tuple) and all(isinstance(c, str) for c in source.credentials), f"{source.name}: credentials must be a tuple of names"


def _check_frame(df, cols: tuple[str, ...], key: list[str], date_col: str, start: str, end: str, who: str) -> pd.DataFrame:
    assert isinstance(df, pd.DataFrame), f"{who}: not a DataFrame"
    assert tuple(df.columns) == cols, f"{who}: columns {list(df.columns)}, want {list(cols)}"
    bad = [d for d in df[date_col] if not _iso(d)]
    assert not bad, f"{who}: dates not ISO text: {bad[:3]}"
    outside = sorted({d for d in df[date_col] if not start <= d <= end})
    assert not outside, f"{who}: dates outside {start}..{end}: {outside[:3]}"
    text = [c for c in cols if c not in TEXT_COLS and not pd.api.types.is_numeric_dtype(df[c])]
    assert not text, f"{who}: columns not numeric: {[(c, str(df[c].dtype)) for c in text]}"
    dup = df[df.duplicated(key, keep=False)]
    assert dup.empty, f"{who}: duplicate {key}: {dup[key].head(3).values.tolist()}"
    return df


def check_daily_bars(source, day: str, symbols: list[str] | None = None) -> pd.DataFrame:
    check_source(source)
    assert isinstance(source, DailyBars), f"{source.name} is not a DailyBars source"
    assert isinstance(source.whole_market, bool), f"{source.name}: whole_market must be a bool"
    df = _check_frame(source.bars(day, symbols), BAR_COLS, ["symbol", "date"], "date", day, day, f"{source.name}.bars")
    if symbols is not None:
        extra = sorted(set(df.symbol) - set(symbols))
        assert not extra, f"{source.name}.bars: symbols not asked for: {extra[:3]}"
    return df


def check_history(source, symbol: str, start: str, end: str) -> pd.DataFrame:
    check_source(source)
    assert isinstance(source, DailyBars), f"{source.name} is not a DailyBars source"
    df = _check_frame(source.history(symbol, start, end), BAR_COLS, ["symbol", "date"], "date", start, end, f"{source.name}.history")
    assert set(df.symbol) <= {symbol}, f"{source.name}.history: other symbols {sorted(set(df.symbol) - {symbol})[:3]}"
    return df


def check_index_bars(source, name: str, start: str, end: str) -> pd.DataFrame:
    check_source(source)
    assert isinstance(source, IndexBars), f"{source.name} is not an IndexBars source"
    df = _check_frame(source.index_bars(name, start, end), BAR_COLS, ["symbol", "date"], "date", start, end, f"{source.name}.index_bars")
    assert set(df.symbol) <= {name}, f"{source.name}.index_bars: other names {sorted(set(df.symbol) - {name})[:3]}"
    return df


def check_actions(source, start: str, end: str, symbols: list[str] | None = None) -> list[Action]:
    check_source(source)
    assert isinstance(source, CorporateActions), f"{source.name} is not a CorporateActions source"
    acts = source.actions(start, end, symbols)
    assert isinstance(acts, list) and all(isinstance(a, Action) for a in acts), f"{source.name}.actions: not a list of Action"
    outside = [a for a in acts if not start <= a.ex_date <= end]
    assert not outside, f"{source.name}.actions: ex-dates outside {start}..{end}: {outside[:3]}"
    keys = [(a.symbol, a.ex_date, a.kind) for a in acts]
    assert len(keys) == len(set(keys)), f"{source.name}.actions: duplicate (symbol, ex_date, kind)"
    if symbols is not None:
        extra = sorted({a.symbol for a in acts} - set(symbols))
        assert not extra, f"{source.name}.actions: symbols not asked for: {extra[:3]}"
    return acts


def check_instruments(source, as_of: str) -> list[Instrument]:
    check_source(source)
    assert isinstance(source, Instruments), f"{source.name} is not an Instruments source"
    got = source.instruments(as_of)
    assert isinstance(got, list) and all(isinstance(i, Instrument) for i in got), f"{source.name}.instruments: not a list of Instrument"
    keys = [(i.kind, i.symbol) for i in got]
    assert len(keys) == len(set(keys)), f"{source.name}.instruments: duplicate (kind, symbol)"
    late = [i.symbol for i in got if i.listed is not None and i.listed > as_of]
    assert not late, f"{source.name}.instruments: listed after {as_of}: {late[:3]}"
    return got


def check_caps(source, day: str) -> pd.DataFrame:
    check_source(source)
    assert isinstance(source, MarketCaps), f"{source.name} is not a MarketCaps source"
    df = _check_frame(source.caps(day), CAP_COLS, ["symbol", "date"], "date", day, day, f"{source.name}.caps")
    assert (df.market_cap > 0).all(), f"{source.name}.caps: a market cap is not positive"
    return df


def check_holidays(source, year: int) -> dict[str, str]:
    check_source(source)
    assert isinstance(source, Holidays), f"{source.name} is not a Holidays source"
    got = source.holidays(year)
    assert isinstance(got, dict), f"{source.name}.holidays: not a dict"
    bad = [d for d in got if not _iso(d) or int(d[:4]) != year]
    assert not bad, f"{source.name}.holidays: dates not ISO or outside {year}: {bad[:3]}"
    odd = sorted(set(got.values()) - {"holiday", "special"})
    assert not odd, f"{source.name}.holidays: statuses {odd}"
    return got


def check_surveillance(source, day: str) -> pd.DataFrame:
    check_source(source)
    assert isinstance(source, Surveillance), f"{source.name} is not a Surveillance source"
    df = _check_frame(source.lists(day), SURV_COLS, ["date", "list", "symbol"], "date", day, day, f"{source.name}.lists")
    odd = sorted(set(df["list"]) - set(SURV_LISTS))
    assert not odd, f"{source.name}.lists: lists {odd}, want only {list(SURV_LISTS)}"
    return df


def check_tri(source, name: str, start: str, end: str) -> pd.DataFrame:
    check_source(source)
    assert isinstance(source, TotalReturn), f"{source.name} is not a TotalReturn source"
    df = _check_frame(source.tri(name, start, end), TRI_COLS, ["index", "date"], "date", start, end, f"{source.name}.tri")
    assert set(df["index"]) <= {name}, f"{source.name}.tri: other names {sorted(set(df['index']) - {name})[:3]}"
    return df
