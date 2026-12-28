# 20. Engines are chosen by name

Date: 13 Dec 2026

## Status

Accepted (build decision, Task 13, from Deba's ask that any strategy and any backtest engine can use the HPO engine).

## Context

The core talks to a backtest engine only through its three ports (ADR 0007), but the command line was wired to the swing
adapter: it built the study's setup from `hpo/adapters/swing.py` and printed the `backtest.run` holdout command. A second
engine would have needed its own command line or an edit to `hpo/run.py`.

## Decision

- `hpo/engines.py` defines an `Engine`: `build_setup(spec)` gives the study's `Setup` (the three ports, the evaluator
  factory, the in-sample start, the candidate's overrides and a fingerprint of the configs), `holdout_command(spec,
  candidate, openings)` gives the command that opens the holdout for a candidate (None for an engine without a holdout),
  `seeds()` gives the designs already run by hand for `seed-ledger`, and `errors` lists the engine's own refusals.
- `ENGINES` maps a name to `"module:attribute"`. `load_engine` imports only the engine a study names, so the command line
  imports no engine until a study asks for one. `"swing"` is `hpo.adapters.swing:ENGINE`.
- A study file may name its `engine`. The core accepts any name of lower case letters, digits and `_`, and knows no engine
  names; the command line runs a study that names none on `swing` and refuses an unknown name (exit 1, listing the known
  ones).
- The store records the engine with the study, so a resume, gate or report under another engine is refused.
- The command line's own rules stay engine-free: the shell quoting (`shell_arg`), the refusal of paths holding `"` or `%`,
  the exit codes and Ctrl-C.

## Consequences

- A new engine is one adapter module with an `Engine` object and one line in `ENGINES` (guide section 14).
- Existing study files stay valid and run on `swing`. A store started before the engine was recorded is refused, since
  its recorded study has no engine; no such store exists outside the tests.
- `seed-ledger` seeds every registered engine's designs. It first copies, under each strategy, the tries of the names it
  replaced, which an engine may give through an optional `carried_over()` (not part of the `Engine` protocol); the swing
  engine gives no designs for a strategy that carries names.
- The lifetime ledger is keyed by strategy name, so two engines that tune a strategy of the same name share its count.
  Counting more is the conservative side for the deflated Sharpe.
- `tests/hpo/test_cli.py` runs a study end to end on a fake engine registered in the test, with the swing entry made
  unloadable, and `tests/hpo/test_engines.py` checks that `hpo/run.py` imports nothing from `backtest` and nothing from
  `app` but `app.cli`.
- Amended 15 Dec 2026 (fix PR, P0-4): `hpo/run.py` may import `app.cli`, the exit codes every command shares, and nothing
  else from `app`. `app/cli.py` imports only the standard library (`tests/hpo/test_engines.py` checks it), so the command
  line gains no dependency an engine would have to install.
- Amended 28 Dec 2026 (Engine rebuild): `hpo/run.py` imports nothing from `app`: its exit codes are its own copy, `hpo/errors.py`
  (`tests/app/test_conventions.py` keeps it equal to `app/cli.py`), and an engine names its "not ready yet" errors in `gates`.
