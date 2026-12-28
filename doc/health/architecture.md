# Health layer: architecture

What it is built of and why. How to use it is in [guide.md](guide.md); the decisions are in [adr/](adr/).

## 1. Goal

One verdict on every layer's health, on Beast and in CI, without any layer doing another's job (Deba's rule: "Every layer do its job
and no other layer will do the job of other layer. The other layer can request another layer for the output."). So each layer
answers for itself through its own `health` command, and the health layer only asks and puts the answers together.

## 2. Building blocks

| Part | Does |
|---|---|
| `health/core/model.py` | The contract (schema `health/1`): the four levels, a check, a layer's report, and `parse`, which reads one layer's answer and refuses one that breaks the contract |
| `health/core/verdict.py` | One layer's answer to a level (no answer, no command, a broken answer, an exit code that does not match), the machine's disk checks and the whole report |
| `health/core/ports.py` | What the core asks of the outside: a layer probe and a disk probe |
| `health/adapters/process.py` | Runs `python -m <module> health --json [--ci] [--dry-run]` with the layer's own `<layer>/.venv` python, from the repository folder, with a time limit |
| `health/adapters/disk.py` | The free space of the drive under each folder a layer names |
| `health/config.py`, `health/config.json` | The layers in order, their modules and environments, the time limits and the disk limits |
| `health/cli.py` | `python -m health`, `check` and `serve`; the summary on screen |
| `health/serve.py` | The HTTPS `/health` server, moved here from the Engine unchanged in behaviour |
| `<layer>/health.py` | Each layer's own checks and report, behind its `health` command |

`health/` imports only the standard library, and `health/core` only the standard library and itself (`tests/health/test_boundary.py`).
No layer imports the health layer (`test_conventions::test_layers`); each layer's tests read its report with `health.core.model.parse`.

## 3. The contract

A layer's command prints one JSON object: `schema` (`health/1`), `layer`, `mode` (`beast` or `ci`), `checks` and `paths` (the folders
it writes to, for the disk check). Each check has a `name`, a `tier` (`ready`, `fresh`, `intact`, `works`), a `status` (`ok`,
`degraded`, `unknown`, `failed`), a one-line `detail` and plain `data`. In `ci` mode there are no fresh or intact checks and no paths;
works checks come only with `--dry-run`, and then at least one. The command exits 0 for ok and degraded, 1 for failed and 3 for
could-not-tell, the worst check's.

## 4. Each layer's checks

| Layer | ready | fresh | intact | works (fixed sample) |
|---|---|---|---|---|
| marketdata | config, credentials, scheduled task | the store's own verdict against its update schedule | (in the store's verdict) | a fresh store in a temporary folder |
| news | its sources | none (no schedule) | none (no record) | the judge on a recorded crash |
| portfolio | config, inputs, scheduled task | the last sync against its window | the record verifies | the simulated ledger on sample fills |
| risk | home, accepted account, trading state, strategy code | none | the record verifies | a review of two sample orders |
| strategy_sdk | home, strategies load | none | none | one session of the template |
| engine (`app`) | home, every stage's `--check`, scheduled tasks | each stage's last run against its scheduled window | the live signal file is the one the run wrote | one session in the Engine's own strategy process |
| backtest | config and overlays, `backtest.run --check` | none | none | the day loop over four rising stocks |
| hpo | study files, each study's `--check` | none | the try ledger reads | the sampler and store on a one-setting space |

## 5. Why this way

See [adr/0001](adr/0001-each-layer-answers-for-its-own-health.md).
