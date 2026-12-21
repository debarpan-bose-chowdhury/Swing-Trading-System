# 4. Corporate actions from the market data store

Date: 2026-12-21

## Status

Accepted (Deba, 21 Dec 2026). Decided: Deba ("From the store").

## Context

The ledger copied the broker's quantity and average after a split, losing the lots' dates, and dividends counted only if
typed into the cash-flow file. The market data store already holds raw prices with splits, bonus issues and dividends.

## Decision

Each sync books the store's splits, bonus issues and dividends with ex-dates since the last sync for the held tickers, on
each lot. The broker's holdings stay a cross-check: a gap that a split or bonus explains is never booked as a missed buy or
sell (ADR 0009 says how it settles). The shadow gets the same actions.

## Consequences

- Lots keep their dates through splits and bonuses; dividends need no typing (DIVIDEND rows are refused).
- Dividends are credited on the ex-date at the gross amount, ahead of the bank's net payment.
- The live-against-shadow comparison stays fair.
