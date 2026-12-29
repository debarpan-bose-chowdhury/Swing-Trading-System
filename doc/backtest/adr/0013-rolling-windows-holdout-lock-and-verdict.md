# 13. Rolling windows, a locked holdout and the verdict rule

Date: 2026-12-12

## Status

Accepted (Deba's choice for overfitting and the verdict, 12 Dec 2026).

Amended (27 Dec 2026, docs audit): the label's default is `<strategy.name>.<settings>` (e.g. `momentum_rotation.regime_weekly`,
`backtest/config.py` `strategy_label`), so `--strategy NAME` that changes the class keys the run as `NAME.<settings>`, and
`--settings` with another file drops the config's label the same way. The recorded openings are
`momentum_rotation.regime_weekly`, `momentum_rotation.vol_adjusted_monthly` and its `_keep30` and `_no_small` variants (the old
`live_rules`, `simple`, `simple_keep30`, `simple_no_small`); the overlays are `backtest/config/vol_adjusted_monthly*.json`, and
`vol_adjusted_monthly.json` sets no label. The committed `backtest/holdout.json` holds the start, 2024-12-11 (Dec 29, 2026: a start each
checkout pinned for itself was lost to a merge on the trading PC and differed between checkouts). `backtest.parity` no longer exists.

## Context

Every design tried so far lost to the Nifty over 2008 to 2026. Running a strategy again and again over the same history and
keeping the best variant overfits it. One overall CAGR also hides whether a strategy won in most periods or in one lucky span.

## Decision

- **Windows.** 3-year windows (`evaluation.windowYears`) stepped 1 year (`evaluation.stepYears`), cut from one continuous
  post-tax curve before the holdout; each window starts with whatever the strategy held. In each window the benchmark is a
  buy-and-hold of the Nifty 50 TRI bought with the strategy's post-tax value at the window's start and taxed on exit at its end.
- **Holdout.** The last `evaluation.holdoutDays` (730) calendar days of data, its start pinned in `backtest/holdout.json`
  (committed) the first time a run needs it and fixed afterwards. A run without `--open-holdout` ends the day before the start,
  and the data, dividends and TRI it gets are cut there, so nothing on or after the start can be read. `--open-holdout` runs
  through the end of the data, scores the holdout and records the opening (date, version, config hash, result) under the
  strategy's label (`strategy.label`, default `strategy.name`; amended 2026-12-13, see below); a later opening needs
  `--reopen-holdout "<reason>"`, and the opening number and reason are on the report's first line. `live_rules`, `simple`,
  `simple_keep30` and `simple_no_small` are recorded as already opened, because their earlier runs went through 2026.
- **Verdict.** Pass only when, after charges and tax, the strategy beats the taxed benchmark on the holdout AND in at least
  `evaluation.windowPassShare` (0.6) of the windows. Until the holdout is opened the verdict reads "windows: passed/failed,
  holdout: not opened".

## Consequences

- Windows overlap and come from one run, so they are not independent tests; the report says so.
- The lock is only as strong as the committed file: deleting or editing `backtest/holdout.json` would reset it, and git
  history shows that. A changed config or version is the same strategy unless its label changes.
- The holdout start does not move as data grows, so the holdout gets longer over time.
- `backtest.parity` is exempt (it compares targets with the live app's stored files and reports no returns);
  `backtest.xcheck` prints performance, so it stops at the holdout start too.

## Amendment (2026-12-13): the holdout key is the strategy label

The simple designs run the `live_rules` class, so keyed by `strategy.name` their recorded openings (`simple`, `simple_keep30`,
`simple_no_small`) could never be matched. The key is now `strategy.label` (a non-empty text of letters, digits, `.`, `_` and
`-`; default `strategy.name`). The label is also the manifest's `strategy` (the manifest's `strategyClass` keeps
`strategy.name`), the strategy named under the report's verdict line and part of the run file name
(`run_<label>_<start>_<end>_<hash>`). `simple.json`, `simple_keep30.json` and `simple_no_small.json` set their own labels.
A label names the class it was set with: `--strategy NAME` that changes the class away from the config's `strategy.name` drops
the config's label, so the run is keyed by NAME (to key another class under its own label, set both `strategy.name` and
`strategy.label` in an overlay).

## Amendment (2026-12-13): an opening needs the TRI, and the verdict's tax asymmetry is disclosed

- The pass rule is "beats the Nifty 50 TRI", so `--open-holdout` is refused when no TRI is imported (the run would fall back
  to the price index and spend the one-time opening on the weaker benchmark). The refusal comes before anything is pinned or
  recorded.
- The two sides of the verdict are not taxed alike: the benchmark is taxed as if sold at each window or holdout end, while the
  strategy's post-tax curve is charged only the tax realised by each 31 March. This tilts pass/fail toward the strategy (small
  for short holds, larger for long ones). Every report says so; the computation is unchanged. The proper fix, valuing the
  strategy as if liquidated at each window's start and end, is listed under the risks (architecture section 11).
