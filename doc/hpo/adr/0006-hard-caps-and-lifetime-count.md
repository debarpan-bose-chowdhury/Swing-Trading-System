# 6. Hard caps of 8 settings and 200 tries; reports show lifetime tries

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026).

## Context

More settings and more tries make a lucky best result more likely, and cost hours on Beast. A best value shown alone
hides how many looks it took.

## Decision

A study tunes at most 8 settings and runs at most 200 search tries; `load_study` refuses more. Every report shows the
strategy's lifetime try count next to the best value.

## Consequences

- A study that needs more must be split, which shows in the lifetime count.
- The plateau check adds at most 16 runs (two neighbours per setting) on top of the 200.
- The summary line reads, for example: "postTax.cagr: best 0.1541 after 3 tries in this study, 10 lifetime tries for
  momentum_rotation, holdout opened 0 times".
