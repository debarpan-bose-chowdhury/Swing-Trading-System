# 10. Branch and build process

Date: 13 Dec 2026

## Status

Accepted (Deba, 13 Dec 2026).

## Context

The HPO engine needs the new backtest engine, which was still on its own branch. The work is large enough that mistakes
in one step would spread to the next.

## Decision

Build on a new branch, `claude/hpo-engine`, from `claude/backtest-core-rewrite`; it merges after that branch. Work in
order: design, plan, then one build step at a time, each reviewed by a fresh reviewer; then a final Ponytail review and a
cleanup run; a pull request only after Deba says yes.

## Consequences

- The branch carries the backtest branch's changes until that merges.
- Each step's decisions are kept in the build ledger and, where they shape the design, in ADRs 0014 to 0019.
- Nothing is pushed until Deba agrees.
- The backtest branch merged into `refactor-layers` (pull request 31) while the HPO work was being built, and the remote
  branch was deleted. The HPO branch was moved onto `refactor-layers`, so its pull request goes there.
