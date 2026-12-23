# 2. Lots, sold oldest first

Date: 2026-12-21

## Status

Accepted (Deba, 21 Dec 2026). Decided: Deba ("Lots, oldest first").

## Context

The ledgers kept one average cost per holding, so a top-up's shares took the first buy's date and the long-term test used
the wrong date. Shares in a demat account are sold first in, first out (CBDT Circular 768 of 1998).

## Decision

Every buy is a lot with its own date, price and charges. A sale reduces the oldest lots first, one realised piece per lot.
A split rescales each lot and keeps its date; a bonus is a zero-cost lot dated the ex-date. Next to the lots, each position
keeps the running average cost and holding start exactly as before.

## Consequences

- Tax and the journal use each lot's own date; the journal has one row per lot piece of a sale.
- A strategy's stops, sizing and tax deferral see the same average and start as before, so no decision or backtest number
  changes.
- A partial sale's realised P&L differs from an average-cost figure; over a full exit the total is the same.
