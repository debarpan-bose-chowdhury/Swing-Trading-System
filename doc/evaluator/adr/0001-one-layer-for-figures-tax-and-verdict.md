# 1. One layer for the figures, the tax and the verdict

Date: 2026-12-28. Status: accepted.

## Context

The live weekly statistics and tax estimate lived in the Engine (`app/report`), the backtest's metrics, windows, verdict and tax in
`backtest/`, and the overfitting checks in HPO's core. The backtest imported the Engine's statistics; the two tax rules differed (the
live one added STT back, the backtest's did not); the live stats compared against the price index, the backtest against the total
return index. Deba's rule: every layer does its own job, and the others ask it for the output.

## Decision

A standalone `evaluator/` layer owns the figures, the rolling windows, the pass rule, the one tax rule and the post-tax curve, and the
four overfitting checks (Deba's answers, 28 Dec 2026). It has its own environment and settings file (`evaluator/config.json`), asks
the portfolio for the lot facts through `portfolio.api`, and writes nothing. The backtest keeps the simulation and the holdout's
lock; HPO keeps the search and its ledger; the Engine keeps its evaluate stage, which reads its record and hands it over.

## Consequences

- The backtest's tax is now slightly higher (STT added back); new reports differ from old ones by that much.
- The backtest's config hash and HPO's fingerprint hold the Evaluator's settings, so a study made before the move will not resume.
- The live stats compare against the Nifty 50 TRI; a week with no TRI in the store reports empty benchmark figures and says so.
