# Evaluator: architecture

How the Evaluator is built. What it does and how to run it is in [guide.md](guide.md).

## 1. Layout

| Path | Is |
|---|---|
| `evaluator/api.py` | the one way in: `settings`, `metrics`, `cagr`, `per_year`, `stress`, `tax_by_year`, `post_tax_curve`, `buy_and_hold_after_tax`, `windows`, `verdict`, `overfitting`, `weekly_stats`, `tax_estimate` |
| `evaluator/core/` | the pure maths, standard library, numpy and pandas only: `stats.py` (performance, risk, the live report), `metrics.py` (a run's metrics), `verdict.py` (windows, pass or fail), `tax.py` (the one tax rule), `overfitting.py` (the four checks) |
| `evaluator/adapters/portfolio.py` | what it asks the portfolio, through `portfolio.api` only, imported lazily |
| `evaluator/config.py`, `config.json` | its settings and their checks |
| `evaluator/health.py`, `cli.py` | `python -m evaluator health` and `check` |

## 2. Rules

- One job (Deba's rule: every layer does its job, and others ask it for the output). The Engine, the backtest and HPO no longer
  work out a figure, a tax or a verdict themselves.
- Inputs in, answers out. Every input is passed in (NAV histories, fills, signal files, the benchmark's total return index); the
  Evaluator reads no other layer's files and writes none. Each function takes the loaded settings (`cfg`) so a caller reads them once.
- Lots are the portfolio's. The FIFO pieces (`portfolio.sim.fifo_pieces`, asked through `portfolio.api`) and the holding rule (`portfolio.core.lots.holding_is_long`) are
  the record's own rules, so the tax, the round-trip figures and the live record cut lots the same way.
- `tests/evaluator/test_boundary.py` checks the core's imports, that only the adapter asks another layer, and that nothing writes a
  file; `tests/app/test_conventions.py` checks that other layers reach it through `evaluator.api` only.

## 3. Where it came from

Moved on 28 Dec 2026, values unchanged: `app/report/evaluator.py` and `app/report/tax.py` (the live stats and estimate),
`backtest/engine/analyzer.py`, the windows and verdict of `backtest/engine/evaluation.py` and `backtest/tax.py` (the backtest's
figures and tax), and `hpo/core/gate.py` (the overfitting checks, whose limits were code defaults and are now
`evaluator/config.json` `overfitting`). The two tax rules became one, on the dated schedule, with STT added back for both; before,
the backtest left it deducted and its tax was slightly too low. The live weekly stats now compare against the Nifty 50 total return
index, as the backtest does, and run on the week's last trading session.
