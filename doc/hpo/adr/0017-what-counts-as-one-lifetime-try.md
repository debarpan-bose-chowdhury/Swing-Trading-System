# 17. What counts as one lifetime try

Date: 13 Dec 2026

## Status

Accepted (build decision, Tasks 10 and 11). Refines spec call 10.

Amended (27 Dec 2026, docs audit): the risk and analyst configs, `apply_params`, `regime.minRows` and `strategy.singlePath`
are gone. The key is now the sha256 of `{"strategy": the run's label (NAME.SETTINGS, or an overlay's strategy.label),
"settings": every resolved Strategy SDK setting the try runs with, "costs": the cost model, "account": the account file's
SHA-256}` (`try_key` in `hpo/adapters/swing.py`), so the same design under another `account.json` is another try, and a
cost overlay still counts as its own try.

## Context

The deflated Sharpe's N is the number of distinct settings ever tried for a strategy. Two studies that try the same
settings must count once; a universe or write-off overlay (which only changes the data the run sees) is a run condition,
not a new try. Counting too few makes the check too easy; counting too many only makes it stricter.

## Decision

A try's key is the sha256 of the canonical JSON (keys sorted, no spaces, ASCII, whole floats written as ints) of
`{"strategy": name, "risk": risk config minus "paths" and "costs", "analyst": analyst config minus "paths"}`, taken after
`apply_params`. So any setting `apply_params` raises, such as `regime.minRows`, is part of the key.

- Universe and write-off overlays (`backtest/config/compare/*`) don't change the key.
- Run settings outside the risk and analyst configs (`engine`, `execution`, `fill`, `capital`, `strategy.singlePath`)
  don't change the key. A study fixes them through its overlays, and the config fingerprint (ADR 0016) holds them steady.
- A cost ablation under `analyst.costs`, such as `half_slippage.json`, counts as its own try. Looking at a strategy under
  another cost model is another look, and counting more is the conservative side for the deflated Sharpe.

## Consequences

- A try re-run after a crash adds the same key again, which changes nothing.
- A failed try (the backtest raised) adds no key; an infeasible try (it ran but broke a cap) does.
- Plateau runs add keys like any other try.
