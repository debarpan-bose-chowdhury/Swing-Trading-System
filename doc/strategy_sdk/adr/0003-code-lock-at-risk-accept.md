# 3. A strategy's code is locked at `python -m risk accept`

Date: 2026-12-23

## Status

Accepted (Deba, 2026-12-23). Decided: Deba chose to lock code at accept ("Lock code at accept").

## Context

account.json and its settings files were already accepted with a typed yes (risk ADR 0007), but the code they name could change under the same version number with nothing to show it.

## Decision

- `python -m risk accept` records, with the account version, a fingerprint (sha256 over every file in the folder, `strategy_sdk.core.fingerprint`) of each strategy the account names.
- The daily run fingerprints each named strategy before importing any of it and refuses one whose fingerprint differs: exit 1 and `ACCOUNT_NOT_ACCEPTED` naming the strategy. Then it loads the code through the SDK's own finder from `.py` source only and fingerprints again; a folder that changed in between is refused.
- The version pin in account.json still applies on top.

## Consequences

- An edit is harmless until accepted, and every accepted version is kept with its fingerprints.
- The lock is a guard, not a sandbox: a strategy is Python. The private folder and the lock keep unknown code out.
