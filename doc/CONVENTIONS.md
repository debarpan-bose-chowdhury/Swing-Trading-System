# Conventions

Applies to `app/`, `backtest/`, `evaluator/`, `health/`, `hpo/`, `marketdata/`, `news/`, `portfolio/`, `risk/`, `strategy_sdk/`, `tests/`, `doc/` and CI. Ruff and test checks fail CI; "review" blocks approval. A deviation needs a recorded exception (§16).

Some rules name a check that the follow-up work adds (PR-W and PR-H). Until it lands, such a rule binds new code through review.

## 1. Exit codes

The one exit table is in CLAUDE.md, "Exit codes" (§11): codes 0 done, 1 failed, 2 busy, 3 gate not met, each with its operator action.

Task Scheduler can't act on a code: stages retry through their repeat triggers. Scheduled tasks call `.venv\Scripts\python.exe -m <module>` (or the wrapper), never `uv run`, which exits 1 or 2 on its own errors.

`app/cli.py` holds the constants and `Busy`, `Gate`, `Refused` once, and maps exceptions to codes; `hpo/run.py` maps `hpo/core`'s `Busy` (§16) to 2; standalone `marketdata/` holds its own constants once, in `marketdata/errors.py` (§16).

*Check:* `test_exit_table_matches_claude_md`; `test_conventions::test_no_literal_exit` (no `sys.exit(<int>)` or `SystemExit(<int>)` outside `app/cli.py`).

## 2. Command lines

- **Entry point.** Run as `python -m <package>.<module>`; defines `main(argv: list[str] | None = None) -> int` and calls `sys.exit(main())`. The Engine's stages are the exception: `python -m app <stage>` (`app/__main__.py`) runs `app.services.surveillance` and `app.services.evaluate`, which call `app.services.stage.run_stage` at module level, and `app.services.run`, which calls `sys.exit(guard.supervise())` (the run in a second process).
- **Parsing.** `app.cli.parser(prog)`: argparse, unknown flags refused, usage error exits 1, `--help` exits 0, kebab-case flags.
- **`--check`.** No network, no writes; calls the real run's side-effect-free `validate`.
- **Order.** Side effects (writes, locks, holdout pins, mail) come only after every validation and refusal, for compare after every plan's. The parent pins; workers never do. Read-only modes write nothing and take no lock.
- **Paths.** A missing path is refused by name; a wildcard is refused (cmd does not expand it); where documented, a folder means its sorted `*.json` files.

*Check:* `test_cli_contract.py` in the app, backtest, hpo, news, portfolio and risk suites, over their `__main__` modules: `--help` 0; `--bogus` 1 and no writes; `--check` no writes. `tests/marketdata/` and `tests/strategy_sdk/` have no such file: market data's `test_cli.py` checks `--help` 0 and usage errors 1, and no test checks the SDK's command line this way.

## 3. File I/O

All writes in `app/`, `backtest/`, `marketdata/`, `portfolio/` and `strategy_sdk/` go through `app/fileio.py` (standalone `marketdata/`, `portfolio/` and `strategy_sdk/` through their copies, `marketdata/files.py`, `portfolio/files.py` and `strategy_sdk/files.py` (writes only), §16); `risk/` writes only its own SQLite file, `RISK_HOME/risk.sqlite`, and its backups, `RISK_HOME/backups/risk_<day>.sqlite` after each accept and review (kept 30 days), with the stdlib `sqlite3` (never account.json or a values file):
- **Atomic write:** per-PID temp file, fsync, `os.replace`, retry on `PermissionError` (message: `<path> is open in another program`), temp file removed on failure.
- **Lock (`exclusive_lock`):** a lock with a live PID is never taken over, whatever its age or the clock says, unless that process started more than 2 s after the lock was last written: it can't have written it, so the PID was reused (a power cut, then a restart). The start is Windows' process creation time (`GetProcessTimes`), a stamp the clock can't move afterwards, compared with the lock's mtime; where it can't be read (not Windows, access denied, the process gone) a live PID stays busy, and a lock this process holds is never taken over. One with a dead PID or a reused one, or holding no PID and written before the last boot, is stale and is taken over under a `<lock>.takeover` guard, only if unchanged, with a warning naming the old PID (routed to the stage's log). The guard holds the taker's PID and a guard left behind is judged the same way: a stale one is removed with a warning, a live one or one holding no PID written since the boot gives exit 2. Exit 2 from a lock older than `staleAfterHours` logs the holder's PID. *Known limits:* off Windows a reused PID is busy until the lock is removed by hand (Linux keeps a process start in ticks since the boot, and the boot time it is read against moves with every clock step, which would bring back two holders); and on Windows a clock stepped back more than 2 s between a holder's start and its lock write makes that lock read as a reused PID (marketdata's `refresh()` never dates its lock back).
- **`read_json`:** names the file in its errors and refuses duplicate keys.
- **`read_json_or_none`** (`app/files.py`): only for state files that may be missing or unreadable, which give `None`; configs and every other input use `read_json`.
- **Storage swaps:** build aside, rename through `.old`, and recover leftovers on start.

*Check:*
- `test_conventions::test_raw_writes` flags `os.replace`, `os.rename`, `shutil.move`, `.write_text`, `.write_bytes`, `.to_csv(path)`, `.to_parquet(path)` and write-mode `open` outside `fileio` and the allowlist.
- `tests/hpo/test_fileio_contract.py` runs the same write, JSON and lock cases against `app.fileio`, `hpo.core`, marketdata (`marketdata.files`, `marketdata.storage.lock`) and `portfolio.files`; the reused-PID rule runs against all four (start-time probe `_started` injected; a real child process on every platform); stale-after and the before-boot rule run against app, marketdata and the portfolio, not `hpo.core`.
- A 7-hour-old lock with a live PID gives `Busy`.

## 4. Logging and output

- stdlib `logging`, one `getLogger(__name__)` per module; `app/services/stage.py` sets it up before the config loads.
- Log files `<package>_<stage>_<YYYY-MM-DD>.log`, IST date. The console gets one line per record (stdout; stderr for a read-only run); the traceback goes to the log.
- `print` only for a CLI's own result.

*Check:* ruff `T20`; `per-file-ignores` for CLI modules only.

## 5. Configuration and errors

- **Loading.** Every JSON config loads through `read_json`, then a validator that refuses unknown keys at any depth, including overlay keys and `--set` paths.
- **Error format.** Errors read `<file>: <key.path or row N>: <problem>`, on one line.
- **Price files.** A file lacking the expected columns or with bad dates is refused by name; a row with an empty or non-numeric field, or a price ≤ 0, is dropped and counted in a warning naming the ticker.
- **Key names.** New keys are camelCase with a unit suffix (`…Inr`, `…Days`).
- **Live values.** The values in `app/config/*`, `evaluator/config.json`, `portfolio/config/costs.json` and `marketdata/config.json` `liveBuckets` are the owner's; a code PR never changes them (moving one, value unchanged, is not a change).

*Check:* per config, an unknown-key test expecting file and key in the message; the D-9 rows as tests; review for values.

## 6. Naming

- **Python:** snake_case; CapWords classes.
- **Exceptions:** short nouns (`Busy`, `Gate`), no `Error` suffix (§16), each meaning defined once.
- **Other:** camelCase JSON keys, kebab-case flags, dated files `<name>_<YYYY-MM-DD>.<ext>`.

*Check:* review.

## 7. Layout and layers

- **Packages.** One top-level package per component (`app`, `backtest`, `evaluator`, `health`, `hpo`, `marketdata`, `news`, `portfolio`, `risk`, `strategy_sdk`; the sample strategy in `examples/`); tests in `tests/<component>/`, docs in `doc/<component>/`, the Engine's config in `app/config/`, other config in `<component>/config/` or `<component>/config.json`.
- **Import direction.** One way: `hpo` → `backtest` → `app`.
  - `app` imports none of the others, unless the Dockerfiles copy that package.
  - `app/cli.py` imports only the stdlib; `app/fileio.py` only the stdlib and `app.cli` (for `Busy`).
  - `hpo/core` imports only the stdlib, numpy, pandas and optuna (ADR hpo-0007).
  - `marketdata/` imports at most `app.cli` and `app.fileio`; if fully standalone, it records an exception and joins the contract tests.
  - `portfolio/` is standalone (ADR portfolio-0011): nothing from `app/`, `backtest/` or `hpo/`, and `marketdata.api` only, only in `portfolio/adapters/marketdata.py`; it keeps its own copies of the exit codes, the writer and lock, and the charge formula, joined to the contract tests; `portfolio/core` imports only the stdlib (ADR portfolio-0008).
  - `risk/` is standalone like the portfolio: nothing from `app/`, `backtest/` or `hpo/`, market data only through `marketdata.api` and the portfolio only through its public modules; it keeps its own copy of the exit codes (`risk/errors.py`); `risk/core` imports only the stdlib.
  - `news/` is standalone: only the stdlib and `requests`, `news/core` only the stdlib; only `marketdata/services/` imports it, through `news.api`; it keeps its own copy of the exit codes (`news/errors.py`, ADR news-0002).
  - `strategy_sdk/` is standalone: nothing from `app/`, `backtest/`, `hpo/`, `risk/`, the portfolio or market data; `strategy_sdk/core`
    imports only the stdlib, numpy and pandas. `app`, `backtest`, `hpo` and `risk` use it only through `strategy_sdk.api` and its
    public names; a strategy only through `strategy_sdk`'s public names, and it never imports `risk`.
  - `health/` is standalone and imports only the stdlib, `health/core` only the stdlib and itself (ADR health-0001); no layer
    imports it. It asks each layer's own `health` command (`python -m <layer> health --json`) in that layer's own environment.
  - `app`, `backtest` and `hpo` reach the portfolio only through `portfolio.api`, `portfolio.adapters`, `portfolio.sim` and `portfolio.core`, never its store, services or config.
- **One implementation per rule** (calendar, drawdown, costs, the portfolio record); a second copy is deleted or recorded as an exception.
- **No third HTML report renderer** beyond the backtest's, HPO's and the daily run's (§16).

*Check:* `test_conventions::test_layers`, `tests/health/test_boundary.py`, `test_conventions::test_one_record`, `test_conventions::test_fileio_imports_only_the_standard_library_and_the_cli`, `tests/hpo/test_boundary.py`, `tests/portfolio/test_boundary.py`, review.

## 8. Docstrings

- **Required:** every module and package has a docstring: plain sentences, summary first.
- **Not used:** Args or Returns sections.
- **Public functions** in `app/cli.py`, `app/fileio.py`, `app/services/stage.py` and `marketdata/` have docstrings.

*Check:* ruff `D100` and `D104` (tests excluded); review for function docstrings.

## 9. Type hints

- **Return types:** every public function has one.
- **Argument types:** required in `app/cli.py`, `app/fileio.py`, `app/services/stage.py`, `marketdata/` and `hpo/core` (§16); elsewhere added when a file is rewritten, never in a sweep.

*Check:* ruff `ANN201` (tests excluded); ruff `ANN001` in `app/cli.py`, `app/fileio.py`, `app/services/stage.py` and `marketdata/` (every other file is in its `per-file-ignores`).

## 10. Tests

- **Layout.** `tests/<component>/test_<module or area>.py`; new tests are plain pytest functions (§16). A bug fix adds a regression test whose docstring states the defect.
- **Markers.** `slow` is the only marker (oracles, end-to-end runs, tests over 2 s); `--strict-markers` is on.
- **No network.** Each suite's `conftest.py` uses the autouse `block_network` fixture (`tests/netguard.py`), which refuses non-loopback connects and name lookups, clears the proxy variables and stops curl_cffi; a blocked curl_cffi attempt fails the test even if the caller swallows it.
- **Commands.** Run from the repo root, always naming the path:
  - `uv run pytest tests/app`
  - `uv run --project backtest pytest -c backtest/pyproject.toml tests/backtest`
  - `uv run --project hpo pytest -c hpo/pyproject.toml tests/hpo`
  - `marketdata` the same way; after PR-W, `uv run pytest tests/<component>` for every suite.
  - Add `-m "not slow"` for a quick loop; CI runs everything.
  - The whole system at once: `uv run --frozen --no-sync python -m tests.regression`, every suite of CI's matrix with one coverage
    measurement across them, each package held to 95% (line and branch).
- **Moving results.** A change that moves a default backtest or live-report number starts its commit subject with `moves-results:`, has a known-value test and is listed in the PR description.

*Check:* pytest config, `test_conventions::test_suites_use_netguard`, review.

## 11. Docs

- **One root:** `doc/<component>/{guide,architecture}.md` and `doc/<component>/adr/`.
- **Single source.** CLAUDE.md is the one place for commands, rules and the exit table; README links to it. Each component edits only its own section.
- **Keep out:** plans or specs of finished work, test counts, "ships with" values (link the file).
- **Owner decisions** are ADRs marked "Accepted (Deba)".

*Check:* `test_conventions::test_doc_claims` (claims about shipped files) and `test_conventions::test_one_doc_root`.

## 12. Packaging and locks

- Today: eleven uv projects (the root, `app`, `backtest`, `evaluator`, `health`, `hpo`, `marketdata`, `news`, `portfolio`, `risk`, `strategy_sdk`), each with a `dev` group; after PR-W, one workspace (members `backtest`, `hpo`, `marketdata`), one `uv.lock`, root `dev` group.
- **Lock conflicts.** Never hand-merge a lock: take either side, then `uv lock`.
- **Installs.** Nothing is built from source, so no setup script runs. CI installs with `uv sync --frozen --no-build --no-install-project --no-install-local` and runs with `uv run --frozen --no-sync`; Docker uses `uv sync --frozen` with `UV_NO_BUILD=1` and installs only the app (`--no-dev --no-install-project`).
- **uv version.** 0.11.32, the version that wrote the locks; `build.yml` pins it in both `setup-uv` steps (`version`) and the three batch Dockerfiles (`Dockerfile.live`, `Dockerfile.market`, `Dockerfile.portfolio`) in their `pip install uv==` line. Lock with the same version; a change of version moves the pin and relocks in one commit.

*Check:* `uv lock --check` in CI; the image smoke job.

## 13. Lint and format

- **Config.** Root `pyproject.toml`; ruff pinned in the root `dev` group; line length 160.
- **Rules.** `E, F, W, I, B, C4, SIM, UP, PLW, D100, D104, T20, ANN201`, plus `ANN001` where scoped. `BLE001` is added in PR-H.
- **First-party packages:** `app`, `backtest`, `evaluator`, `health`, `hpo`, `marketdata`, `news`, `portfolio`, `risk`, `strategy_sdk`, `tests` (`known-first-party` in the root `pyproject.toml`).
- **Format.** `ruff format`, adopted in PR-W.

*Check:* `ruff check` in CI.

## 14. CI

- **`build.yml`** runs on every PR, any target:
  - `lint`: ruff, plus `uv lock --check` for each lock;
  - `test`: one matrix line per component, each writing `coverage-<component>.xml`;
  - `health`: makes every layer's environment and runs `python -m health --ci --dry-run`: each layer's own health command, its dry
    run on the fixed sample included; a failed or could-not-tell layer fails the pipeline (doc/health/guide.md);
  - `sonar`: reads every coverage report.
- **A new component** adds one matrix line and one Sonar report path; a new layer also adds its `health` command, its entry in
  `health/config.json` and its project to the `health` job.
- **`ci-cd.yml`'s batch images** smoke-run their layer's `health --ci`.
- **`ci-cd.yml`** runs on pushes and pull requests to `main`: it builds the images, deploys `/health` to staging and runs the DAST scan (same-repo pull requests too); only a push to `main` deploys to production.
- **Actions** are pinned by SHA (exception in §16).

*Check:* review of workflow diffs; the PR's own checks.

## 15. Git and PRs

- One change per commit, with its test. A fix branch is cut from its target and PRs into it.
- Shared files (`pyproject.toml`, `uv.lock`, `build.yml`, CLAUDE.md) change in their own small commits.
- Never commit secrets or the owner's personal files; never hand-edit `backtest/holdout.json` or `hpo/tries.json`.

*Check:* review.

## 16. Exceptions

Record every exception twice: at the site (a `# noqa: <CODE> <reason>` comment or a `(path, reason)` allowlist entry in `test_conventions.py`), and as a row below.

A suppression without a reason fails `test_conventions::test_exceptions_have_reasons`. A new row needs both architects, or the owner where it rests on an owner decision.

| Rule | Scope | Reason | Decided |
|---|---|---|---|
| §3, §1 | `hpo/core/files.py`, `store.py` | Engine independent of repo code (ADR hpo-0007); the contract test keeps behaviour equal, bar the app-only lock-age rules | Deba (ADR) |
| §6 no `Error` suffix | exception names | House style | Architects |
| §10 pytest style | existing `TestCase` files | No churn | Architects |
| §5 key names | existing `app/config` keys | The owner's files | Deba |
| §9 `ANN001` | `hpo/core` | 30 gaps, fixed in PR-H | Architects |
| §13 format | whole repo | Adopted in PR-W, after `marketdata/` | Architects |
| §14 SHA pin | `CI-CD@main` reusable workflows | The owner's pipeline and update model | Deba |
| §7 standalone; §1, §3 | `marketdata/errors.py`, `marketdata/files.py`, `marketdata/storage/lock.py` | Fully standalone: `marketdata/` imports nothing from `app/` (`tests/marketdata/test_boundary.py`), so it keeps its own exit constants and its own copies of the writer, the JSON reader and the lock (`marketdata/storage/lock.py`, the writer lock); the contract test runs the write, JSON and lock cases against the copies | Deba (ADR marketdata-0005) |
| §7 standalone; §1, §3 | `portfolio/errors.py`, `portfolio/files.py`, `portfolio/core/charges.py`, `portfolio/services/schedule.py`, `portfolio/services/mailer.py` | Standalone like `marketdata/`: `portfolio/` imports nothing from `app/` and only `marketdata.api` from market data (`tests/portfolio/test_boundary.py`, `test_layers`), so it keeps its own exit constants, writer, JSON reader and lock (the contract test runs every case against them), the charges formula (the one cost model: the backtest, the fills and the live run use it; the rates are in `portfolio/config/costs.json`), and its own copy of the task layout (`tests/portfolio/test_schedule.py` compares it with market data's) | Deba (ADR portfolio-0011) |
| §7 standalone; §3 | `strategy_sdk/files.py` | The SDK imports nothing from the rest of the repository (ADR strategy_sdk-0004, `tests/risk/test_boundary.py`), so it keeps its own atomic writer for strategy memory and `new` (the contract test runs every write case against it) | Deba (Dec 23: "It should be a independent entity") |
| §7 standalone; §1 | `risk/errors.py` | Standalone like the portfolio: `risk/` imports nothing from `app/`, `backtest/` or `hpo/` (`test_conventions::test_layers`), so it keeps its own copy of what it uses: `OK`, `FAILED` (it takes no lock and waits on nothing, so no busy or gate), `Refused` and the parser; `test_conventions::test_the_risk_managers_copy_keeps_apps_exit_codes` keeps the codes equal to `app/cli.py`'s | Deba (risk design, Dec 22) |
| §7 standalone; §1 | `news/errors.py` | Standalone like the risk manager (ADR news-0002): its own copy of `OK`, `FAILED`, `GATE` (it takes no lock) and the parser; `test_conventions::test_the_news_layers_copy_keeps_apps_exit_codes` keeps the codes equal to `app/cli.py`'s | Deba (Dec 25: "similar structure and Standards as that of hpo, backtest and other newly built layer") |
| §7 one implementation | `news/adapters/web.py` (the NSE cookie warm-up) | Standalone (ADR news-0002): it may not import market data's client (`marketdata/providers/http.py`), so it keeps its own 401/403 home-page warm-up, the same rule; `tests/news/test_sources.py` checks it | Deba (ADR news-0002) |
| §7 standalone; §1 | `health/errors.py` | Standalone like the news layer (ADR health-0001): its own copy of `OK`, `FAILED`, `GATE` and the parser; `test_conventions::test_the_health_layers_copy_keeps_apps_exit_codes` keeps the codes equal to `app/cli.py`'s | Deba (Dec 28: "Each layer's own command") |
| §7 one implementation | each layer's `health.py` (`_check`, `report`, `exit_code`, `lines`) | Each layer answers the health contract itself and may not import the health layer or another layer (Deba's rule: "Every layer do its job and no other layer will do the job of other layer"), so each keeps these few lines; every layer's `tests/<layer>/test_health.py` checks its report with the contract's own reader (`health.core.model.parse`) | Deba (Dec 28: "Each layer's own command") |
| §7 no third HTML renderer | `app/adapters/page.py` | The daily run's page with each stock's trail (Strategy SDK design S12): `app/` may not import the backtest's or HPO's renderer, and the page is a plain table per portfolio with no chart | Deba (Dec 24: "Own renderer, rule exception") |
