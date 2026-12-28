# 1. Each layer answers for its own health

Date: 2026-12-28

## Status

Accepted (Deba, 28 Dec 2026: "I need a seperate health check layer which will check the functionallity and health of all the
layers." and "This health check will determine weather the ci cd pipeline pass or fails."; the eleven answers in the design doc).

## Context

Before this, a layer's `--check` or `status` said how it stood, each in its own words and exit codes, and the only health endpoint
was the Engine's HTTPS `/health`, which said only that the service was up. Nothing put the layers together, and CI's images
smoke-ran `--help`.

## Decision

- `health/` is its own uv project on the standard library only. It imports no layer and no layer imports it.
- Every layer has a `health` command (`python -m <layer> health [--json] [--ci] [--dry-run]`, the Engine's `python -m app health`) in
  one shared JSON format; the health layer runs each in that layer's own environment with a time limit.
- Five kinds of check (ready, fresh, intact, works, machine); works only on demand, on a fixed sample, writing only to a temporary
  folder.
- Four levels, the worst wins: ok and degraded exit 0 (degraded named), failed 1, could not tell 3.
- Freshness from each layer's own run record against its own schedule.
- On Beast by hand only; in CI a `health` job, and each batch image's smoke-run is its layer's `health --ci`.
- The summary is on screen only: no saved report, no home folder, no mail.
- Disk: degraded under 20 GB free, failed under 5 GB.
- The HTTPS `/health` server moves here as `python -m health serve`, same URL, port and answer.
- It keeps its own copy of the exit codes and the parser (`health/errors.py`), checked against `app/cli.py`.

## Consequences

- A new layer adds a `health` command, an entry in `health/config.json` and its project to CI's `health` job.
- Each layer keeps a few lines of report helpers of its own (CONVENTIONS §16).
- `python -m app serve` is gone; the service image runs `python -m health serve`.
