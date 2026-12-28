# 4. The strategy's process is walled

Date: 2026-12-28

## Status

Accepted (Deba, 2026-12-28: "Code walls plus no writes"). Builds on risk ADR 0014 (each session in a process of its own).

## Context

The strategy's process had a denylist environment (any secret not named reached it), no memory limit, an unbounded pipe message and
the user's full write rights: it could write `RISK_HOME`, the portfolio record and the signal files (risk ADR 0014, "Not closed: files").

## Decision

- **Environment allowlist** (`app/adapters/session.py`, `ALLOWED`): only what Python and the system need to start.
- **Memory cap**: the Windows job that ties the process to the run also caps what it and its children commit (`MEMORY_LIMIT`, 4 GB).
- **Pipe cap**: the run reads no message over `MAX_MESSAGE` (16 MB); a longer one is that portfolio's failed check.
- **No writes**: on Windows the process lowers itself to the low integrity level before the strategy's code is loaded
  (`processes.no_writes`). No process can raise it again; files of the user (medium level) can be read, not written. If lowering fails
  the process ends and that portfolio has a failed day: it never runs a strategy with write rights.

## Consequences

- A strategy cannot keep files of its own; its memory between days is what its session returns (the SDK's state), saved by the Engine.
- The Windows parts are tested on Beast only (CI is Linux). On Linux the container's limits apply.
- Reads and the network stay open; the accepted code fingerprint stays the guard.
