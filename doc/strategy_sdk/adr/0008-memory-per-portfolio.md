# 8. A strategy's memory is kept per portfolio

Date: 2026-12-23

## Status

Accepted (design S9 and 6.5, approved by Deba 2026-12-23).

## Context

A strategy keeps facts between sessions (a cooldown date, the last regime). The live entry, its shadow and each paper entry run the same code on different books, so one memory would mix them.

## Decision

- `ctx.state` is the only memory; plain JSON.
- A backtest keeps it in its `SessionRunner`; the daily run in `STRATEGY_HOME/_state/<portfolio>.json` (`strategy_sdk.store`), written after the record and before the signal file, with the memory from before the day so a rerun of the day starts where the first run started.
- A portfolio's first run, or a lost file, reports `STATE_NEW`; a new strategy or settings file on a portfolio starts fresh (`STATE_RESET`); a new version reads the old memory (`STATE_CARRIED`).

## Consequences

- Holdings never run on another portfolio's memory, and a lost memory is never silent.
