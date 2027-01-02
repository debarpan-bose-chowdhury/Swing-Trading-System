# Review findings, second pass

Started 2026-12-29 on commit 50cee57. Nothing here is fixed: each one is discussed with Deba first.
Checked: "run" = shown by running the code; "read" = seen in the text only, still to be proved.
The ids R-EN, R-PF and so on in progress.md come from the first pass; their descriptions are not in this repository.

| Id | File | Severity | Checked | Finding |
|---|---|---|---|---|
| R2-001 | `tests/netguard.py` | low | run | FIXED 2026-12-29 on review/fixes. The network block lets `socket.gethostbyname` and UDP `sendto` through, though CONVENTIONS section 10 says name lookups are refused. |
| R2-002 | `tests/cli_run.py` | low | run | FIXED 2026-12-29 on review/fixes. `run()` gives the text back as the exit code for `SystemExit("text")`; Python itself exits 1 and prints it on stderr. |
| R2-003 | `.gitignore` | medium | run | FIXED 2026-12-29 on review/fixes. `portfolio.sqlite`, `risk.sqlite`, `marketdata.duckdb`, `cash_flows.csv`, `seed_positions.csv`, `account.json` and `graphify-out/` are not ignored, and the repository is public. The homes sit outside it, so this is a second guard only. |
| R2-004 | `README.md`, `.env.example` | low | run | No code loads `.env` or `analyst.env`; they work only through the shell or Docker. Market data and the portfolio read the credentials file. The old `C:\ProgramData\ticker-pipeline` path is still named. |
| R2-005 | `.github/workflows/build.yml`, `.github/workflows/ci-cd.yml` | low | run | No `concurrency` group, so two pushes can deploy at once; no dependabot config. |
| R2-006 | `.github/workflows/ci-cd.yml`, `.github/workflows/image-scan.yml` | medium | read | CLOSED 2026-12-29: Deba keeps it as it is. The shared workflows are called at `@main` while they are given registry secrets. CONVENTIONS section 16 records this as Deba's decision, so it is a risk to confirm, not a defect. |
| R2-007 | `.github/workflows/ci-cd.yml` | low | read | The CI job installs with an unpinned `pip install`, not the lock. |
| R2-008 | `pyproject.toml` | low | read | FIXED 2026-12-29 on review/fixes. `packages.find` lists app, marketdata, portfolio and risk only, though app imports evaluator and strategy_sdk, and marketdata imports news. Matters only for a non-editable install. |
| R2-009 | `tests/regression.py` | low | read | FIXED 2026-12-29 on review/fixes. A suite has no time limit, and a run with no coverage data raises instead of writing a summary. |
| R2-010 | `tests/pids.py` | low | read | Windows can reuse the process id that `dead_pid` returns, so a lock test could fail by chance. |
| R2-011 | `tests/test_one_place.py` | low | read | FIXED 2026-12-29 on review/fixes. The one-place check skips evaluator, health, news and strategy_sdk for `risk.json`, and leaves out `portfolio/config.json`, news and most of `marketdata/config.json`. |
| R2-012 | `.claude/settings.local.json` | low | run | A personal settings file is tracked in git, with rules for files that no longer exist (`app/data/analyst`). |
| R2-013 | `marketdata/services/compare.py` | low | run | FIXED 2026-12-29 on review/fixes. `split_check` accepts a jump within 25% of the ratio, so for bonuses of 1:3 and smaller an already adjusted series is reported as "unadjusted". Affects the `verify` report only, not stored prices. |
| R2-014 | `README.md` | medium | run | FIXED 2026-12-29 on review/fixes. The health service section says to start it with `python -m app`, which exits 1 with a usage error. The command is `python -m health serve`. |
| R2-015 | `doc/strategy_sdk/tutorial.md` | low | read | FIXED 2026-12-29 on review/fixes. Step 9 says paper signals are under `app\data\risk\paper\`; the Engine writes them under `ENGINE_HOME`. |
| R2-016 | `doc/CONVENTIONS.md` | low | run | FIXED 2026-12-29 on review/fixes. Says there are eight uv projects; there are eleven (app, evaluator and health are missing). The first line and the first-party list leave out evaluator and health too. |
| R2-017 | `pyproject.toml` | low | run | FIXED 2026-12-29 on review/fixes. `known-first-party` leaves out evaluator. |
| R2-018 | `uv.lock`, `app/uv.lock`, `backtest/uv.lock` | low | run | 20 packages differ in version between the locks. The Engine runs python-dateutil 4.0.0 and the backtest 2.9.0, a major version apart. Effect on results not tested. |
| R2-019 | `risk/core/ports.py` | medium | read | FIXED 2026-12-29 (Deba: block it; risk ADR 0015), on review/fixes. A stock on NSE's ASM list whose stage cannot be read (stored as 0) may still be bought; a GSM stock with an unreadable stage is blocked. Documented, so a decision for Deba: block it, or keep it. |
| R2-020 | `risk/cli.py` | low | read | `risk verify` exits 0 when a strategy's code changed since accept; it only prints it. The daily run would stop. The tests expect this. |
| R2-021 | `risk/core/checks.py` | high | run | FIXED 2026-12-29 (Deba: count it; risk ADR 0015), on review/fixes. A holding with no close today (suspended) counts in NAV but not in the invested or heat totals. With 50% invested and a 50% cap, a buy of 50,000 is refused; with one holding suspended the same buy is approved and exposure becomes 55%. The invested, drawdown and volatility caps share that total. The docs say only priced holdings count, not that a cap can be passed. |
| R2-022 | `tests/app/fixtures/old_overlays/simple.json`, `tests/app/fixtures/old_overlays/simple_keep30.json`, `tests/app/fixtures/old_overlays/simple_no_small.json` | low | run | FIXED 2026-12-29 on review/fixes. Dead files: no tracked file names the folder and no code reads `tests/app/fixtures`. |
| R2-023 | `tests/hpo/test_cli.py` | medium | run | FIXED 2026-12-29 on review/fixes. A test needs the committed `hpo/tries.json` to hold exactly 74 tries, all from the two old names. The ledger is meant to grow and be committed, so the first new try of a real study makes the test, and CI, fail. Checked in memory with one added try. |
| R2-024 | `tests/hpo/test_swing_adapter.py` | low | run | FIXED 2026-12-29 on review/fixes. `test_config_fingerprint_sees_the_strategy_s_files` adds a line to the shared sample strategy's `book.py` and restores only the settings file, so later tests in the session run on a changed strategy. |
| R2-025 | `tests/campaign/bench.py` | medium | run | FIXED 2026-12-29 on review/fixes. The read-only guard applies only when all five homes are the real ones. A read case that redirects one home could run `portfolio sync` on the real portfolio. Every case in suite 1 was read: none does this. Fix before suite 2 is written. |
| R2-026 | `tests/campaign/bench.py` | medium | run | FIXED 2026-12-29 on review/fixes. The summary says amounts and quantities are hidden and that it can be shared. "bought 1200 RELIANCE", "cash 9500.25" and "cash 1,00,000" pass through unchanged: only plain numbers of five digits or more, and amounts with a rupee mark, are hidden. |
| R2-027 | `tests/campaign/__main__.py` | medium | run | FIXED 2026-12-29 on review/fixes. `--fresh` ignores a failed delete. With `results.jsonl` open in another program, the old results stay and their cases are counted as finished. |
| R2-028 | `tests/campaign/__main__.py` | low | run | FIXED 2026-12-29 on review/fixes. An unknown word after `--only` runs no case and exits 0, as if all had passed. |
| R2-029 | `tests/campaign/__main__.py` | low | read | FIXED 2026-12-29 on review/fixes. The 20:00 to midnight window is checked only at the start, so a long run can go on into it and report the scheduled tasks' own writes as defects. |
| R2-030 | `tests/campaign/bench.py` | low | run | FIXED 2026-12-29 on review/fixes. The check on the real homes does not see the databases' `-wal` files, and the tables by angle and by area leave out case errors. |
| R2-031 | `marketdata/services/backfill.py` | low | read | FIXED 2026-12-29 on review/fixes. A backfill resumed during the index step asks 2007 to 2010 again (about 25 minutes here): their holidays are inferred only after that step, so each still counts as a missing session. |
| R2-032 | `tests/campaign/` | low | run | FIXED 2026-12-29 on review/fixes. The branch fails two convention tests that main passes: README.md, progress.md and findings.md sit outside `doc/` (`test_one_doc_root`), and five `noqa` lines give no reason (`test_exceptions_have_reasons`). Fix before the branch is merged. |
| R2-033 | `tests/app/test_live_run.py` | medium | run | FIXED 2026-12-29 on review/fixes. `test_a_session_that_hangs_is_stopped_and_the_run_goes_on` fails on Windows, on main too: the pretend strategy writes a file, which the low integrity level refuses, so it stops with an error and never hangs. Stopping a hung session is therefore not proved on Windows, where the Engine runs. |
| R2-034 | `tests/app/test_health.py` | low | run | FIXED 2026-12-29 on review/fixes. `test_a_status_file_or_calendar_that_does_not_read` fails on a machine that has a market data store, on main too: it expects none, and without `MARKETDATA_HOME` the default `C:\MarketData` is read. |
| R2-035 | `tests/backtest/engine/test_holdout.py` | medium | run | FIXED 2026-12-29 on review/fixes. `test_seeded_repo_file` needs `start` in the committed `backtest/holdout.json` to be empty, so the start Deba pinned (2024-12-11) makes the test, and CI, fail once it is committed. |
| R2-036 | `tests/marketdata/test_health.py` | low | run | FIXED 2026-12-29 on review/fixes. `test_beast_without_a_store_fails_and_names_the_home` fails on a machine with the "MarketData Update" task installed, on main too: the report then holds a scheduled task check the test does not expect. |
| R2-037 | `marketdata/providers/yahoo.py`, `marketdata/services/backfill.py` | medium | run | FIXED 2026-12-29 on review/fixes. When Yahoo fails for part of a batch, the missing stocks are taken as having no corporate actions, no issue is logged and the span is marked as checked, so no later backfill asks again. In the 2026-12-29 rebuild 100 stocks that still trade got "possibly delisted" and all 100 answered an hour later; the store lacks 47 dividends in 23 of them, and 2 small 1.05 adjustments (JISLJALEQS 2011-11-08, JUBLPHARMA 2010-11-25). |

## Suite 1 (run on Beast 2026-12-29)

### Fixed on review/fixes

| Cases | What was wrong |
|---|---|
| S1-BT-106, S1-BT-105 | A dividend on the day of a split or bonus was adjusted twice. A stored dividend is now always per share held before that day. Moves results. |
| S1-EV-023, S1-EV-045, S1-EV-024 | A benchmark missing some days was annualised over fewer days, or lost a day's move. Moves results only when it misses days. |
| S1-EV-019 | Sales before April 2008 were taxed at the later 15%; the 10% row from 2007-04-01 is added. Moves results. |
| S1-EV-034, S1-EV-063, S1-EV-065, S1-EV-066 | Drawdown of a NAV below zero; the architecture's function list; unknown tax keys and a settings file that is no object. |
| S1-DATA-018, S1-DATA-024, S1-DATA-035 | 2009-05-18, a halted session with 578 stocks, was refused as too short. Stored by the next backfill. |
| S1-DATA-038, S1-DATA-040, S1-DATA-041, S1-BT-019, S1-EN-043 | Missing holidays of 2009 and 2010, Muhurat days not marked special, next year's holidays not asked for in December. |
| S1-MD-069, S1-MD-072, S1-MD-075, S1-MD-082, S1-MD-085, S1-MD-095 | A damaged store in health, a refused backfill leaving a home, a newer schema, wrong value types, commands missing in CLAUDE.md, imports past the API. |
| S1-PF-065, S1-PF-077, S1-PF-084 | A late missed sale held back as an overdue credit, an emptied record replaced by a new one, check silent on a missing OPENING row. |
| S1-RK-041, S1-RK-044, S1-RK-045, S1-RK-057, S1-RK-082, S1-RK-083 | Imports past the API, guide gaps, `accept` running strategy code with the secrets in reach, no backup hint, status failing on a broken record. |
| S1-HL-018, S1-HL-021, S1-HL-024, S1-EN-005 | A layer's child process stretching the time limit, an infinite limit accepted, a Python warning hiding the failed check. |
| S1-HPO-038, S1-HPO-044 | Keys lost from the tries ledger went unnoticed; a lock without a process id did not say to delete it. |
| S1-SDK-045, S1-SDK-054, S1-SDK-062 | A doubled key without its file name, a docstring that promised too much, a wrong schema type accepted. |
| S1-BT-026, S1-BT-028, S1-BT-062, S1-BT-076, S1-BT-094, S1-BT-095, S1-BT-102 | Imports past the API, a config hash that depended on the folder, an overlay's output path, checks without a store or a market cap list. |

Asked for by Deba in the same round: after an update that ended without an error, the scheduled repeats do nothing.

### The case was wrong, not the system

S1-PF-047 (it wanted the scheduled task to run from the clone under test), S1-RK-015, S1-RK-027, S1-RK-040, S1-DATA-046, S1-DATA-063, S1-DATA-064, S1-DATA-065, S1-DATA-066, S1-EN-083, S1-SDK-021.

### Open

| Cases | State |
|---|---|
| S1-BT-024, S1-BT-084, S1-PF-053, S1-EX-012 | For Deba to decide: membership look-ahead, a backtest's strategy seeing the other homes, currency-option stamp duty, the tax hold-back's gain in a locked run. |
| S1-DATA-049, S1-DATA-070 | Data: 34 stored splits the prices don't show, 3 actions learnt late. |
| S1-RK-055 | The strategy's file on Beast had been changed after `accept`; it is restored, and the case runs again. |
| S1-EN-046, S1-EN-090, S1-HL-027 | The Engine's tasks are installed since 2026-12-30: run again. |
| S1-HPO-008, S1-HPO-010 | The checks of all HPO studies take 296 s, past HPO health's limit, so health fails. For Deba to decide. |
| S1-BT-085 | 939 s against a limit of 900 s. For Deba to decide. |

### Put right in the real store on 2026-12-30

S1-DATA-018, 024, 035, 038, 040, 041 (the special days and holidays, by the backfill), S1-DATA-043, 044 and 048 (dividends in the wrong
share basis, GENESYS's dividend, ORIENTCER's doubled split). All ten affected cases passed afterwards.

## Suite 2 (run on Beast 2026-12-30: 500 cases, 476 passed, 24 defects)

### Fixed on review/fixes-2

| Cases | What was wrong |
|---|---|
| S2-BT-002, S2-EV-031 | A date as a number or a week date (`2007-W13-7`) was accepted, though days are compared as YYYY-MM-DD text. |
| S2-BT-011, S2-BT-052, S2-EV-039 | An infinite capital, slippage or tax exemption was accepted. |
| S2-BT-007, S2-BT-021, S2-BT-028, S2-BT-034 | `true` counted as the number 1. |
| S2-BT-035, S2-BT-038, S2-BT-064 | A broken pattern, a size group that does not exist, and the word "off" for a true/false switch. |
| S2-EN-003, S2-EN-006, S2-EN-028 | `placeholders` of null; a key left out was not named with its block; a line break in a mail address ended the stage instead of failing the mail. |
| S2-EV-019, S2-HL-007 | A benchmark of spaces, a package name ending in a line break. |
| S2-SDK-009 | A whole number between two steps of a wide range was taken as on the grid. |
| S2-RK-025, S2-RK-027, S2-EN-009, S2-EV-014 | Limits agreed by Deba 2026-12-30: participation at most 25%, lists at most 30 days old, `maxMissingShare` below 1, at most 366 trading days a year. |
| S2-MD-045 | Agreed by Deba 2026-12-30: a dividend silences the price-jump warning only for the fall it explains. |
| S2-RK-042 | Decided by Deba 2026-12-30: a low drawdown multiplier stays allowed; `check` and `accept` now warn. The case expects that. |

## Suite 3 (run on Beast 2026-12-30: 500 cases, 416 passed, 84 defects)

A new angle: one wrong value at a time in each settings file, broken files, input files, command lines and rules.

### Fixed on review/fixes-3

| Cases | What was wrong |
|---|---|
| S3-MD-001, 002, 006, 007, 041 | Market data dates and times in another form (`20070917`, a week date, an hour alone, another time zone, a word) were accepted. |
| S3-MD-012, 024, 025, 071 | Null for a block or a list ended in a traceback. |
| S3-MD-013, 014, 016, 018, 019 | Lock ages and waits of 0, below 0 or without end. |
| S3-MD-021, 022, 027 | An order that is empty, names a source twice, or names one without that data. |
| S3-MD-031 to 040 | Source limits that can't be kept: a rate of 0, below 0, infinite or NaN, no or part of a symbol a call, a budget of 0 or text. |
| S3-MD-043 to 051, 053 to 061 | Breaker, quality and sample check numbers out of range, percent typed for a fraction among them. |
| S3-MD-062 to 065, 068, 072, 074 to 076 | Index names, two cap buckets with one floor, folders, the mail port and addresses. |
| S3-PF-006, 015, 018, 019, 031, 041, 046 | Portfolio: a sync before the close, ignored symbols in small letters, a holdings field twice or empty, addresses, a rate in percent, a date typed day first. |
| S3-PF-048, 053 to 057, S3-PFC-027 | Portfolio: broker waits, retries and log-in tries without end or in parts, no retry waits, a slippage group that does not exist. |
| S3-PFL-021, S3-PFL-027 | A column given twice was read from the last one; the same move twice was not refused. |
| S3-HPO-009, S3-HPO-017 | A seed above what the sampler takes, and a strategy name of spaces. |
| S3-MDF-004, S3-PFF-004, S3-BTF-004 | A settings file holding a list ended in a traceback. |
| S3-EVF-006 to 008, S3-HLF-006, 007, S3-HPOF-006, 007 | A file with a byte order mark was refused; one nested too deeply, or not UTF-8, was not named. |
| S3-ENA-002 | `app run --forc` was taken as `--force`. No command guesses a cut option now. |
| S3-NWA-001 | `news verify` did not name the bad day. |

The rerun on the fixed code passed all but S3-EVF-007, whose own test file was wrong: the evaluator takes a block whole, and the case gave one
key of `pass`. The case is corrected.

## Suite 4 (run on Beast 2026-12-30: 500 cases, 455 passed, 45 defects)

Angle: spoiled answers from the outside sources, records the layers keep, odd calls of the read interfaces, and layers that must agree.

| Cases | What was wrong |
|---|---|
| S4-LST-003 to 005, S4-ACT-005, 006, 010, S4-NWS-010 | A page, a renamed column or an answer without its data was read as "no stocks", "no actions" or "nothing found". |
| S4-SUB-003, 005, 006, 017 | "Rs 1,100" was a dividend of Rs 1; the second dividend of a line was lost; "Spin Off" was no demerger. |
| S4-BHV-024, 025, S4-IDX-013 | A file cut off in its last row gave half a row or a traceback. The whole file is refused now and asked for again. |
| S4-CAP-004, 005, S4-TRI-003, S4-SRV-006, S4-SMA-029, S4-BRK-028, 043 | `nan`, infinity, true and 99:99:99 were kept as a market cap, an index value, a band, a lot, a price or a time. |
| S4-ACT-007, 008, S4-CAP-016, 017, S4-HOL-006, S4-SMA-010, 028, S4-BRK-002, 003 | An answer of another shape ended in a traceback, not in the source's error. |
| S4-CAP-019, 020 | The market cap zip was fetched from any address the list named, also without encryption. Only NSE's own site over https is asked. |
| S4-BHV-005, S4-ACT-011, S4-EVT-007, S4-BRK-006, S4-NWS-005 | A space after a name made a second stock, a null name a stock called None; the status text "false" was a success; one bad date hid every headline. |
| S4-MEM-014 to 016, S4-EVT-013, S4-RSK-012 | Portfolios `Live` and `live` shared one memory file (the second name is refused now); impossible days, a withdrawal below zero and a review with NaN were taken. |
| S4-ASK-018, S4-SDK-019 | `rankMinObs` above `rankWindow` gave empty groups; a no-trade band of NaN was off without a word. |
| S4-AGL-007 | The daily run looked back a fixed time for a stock's usual traded value, the backtest as far as it needs. The daily run does the same now. |

The rerun on the fixed code passed all but S4-ASK-017: a ranking window of 0 was refused by the new check, but in the name of `rankMinObs`.
It names `rankWindow` now.

The new code was run on NSE's real answers (stock list, holidays, market caps, and the corporate actions of 2007 to 2026): all read. It reads
194 of 38,982 action texts otherwise than the old code, each a line with two dividends or more. The store held only the first of them
(TCS on 17 January 2025: Rs 10 of Rs 76). Twelve of those texts ("Dividend - Final Rs 5 And Special Rs 2.50") were found by this check, not by a case.

## Suite 5 (run on Beast 2026-12-31: 500 cases, 448 passed, 52 defects)

Angle: the parts asked alone. The Engine's own pieces, NSE's old wordings, the health contract, the tuning space, the portfolio's
arithmetic and copies, and the backtest's clock, orders, holdout, feed and report.

| Cases | What was wrong |
|---|---|
| S5-WRD-001 to 033 | NSE's short forms ("Agm/Div-Rs.4.50 Per Sh", "Bon", "Fv Spl"), "Rs12" without a space and a dividend without "Rs" were read as nothing or in part. |
| S5-HLD-010, 011 | A holdout start written "11-12-2024", or empty, was taken: as text it lies before every day. |
| S5-FOL-008 to 010 | A signal file without its orders ended in a bare KeyError; a part of a share was cut to a whole one. |
| S5-WOR-003 | The return index fell back to 1.0 after all the money was taken out and some paid in again: a drawdown that never was. |
| S5-WIN-003 | A Saturday session's last try was Sunday 07:00, though Friday's task repeats until Monday 08:00. |
| S5-CPY-008 | `unrealised_pct` in `holdings.csv` was a fraction with two decimals, `pl_pct` in the journal a percentage. Both are percentages now. |
| S5-HRD-011 to 013, 015, S5-STA-007, 008 | A health answer or a status file of another shape was taken (NaN, a key given twice) or ended in a traceback. |
| S5-WIN-014, S5-EHM-015, S5-PAG-009, 010, S5-SPC-014 | 20261230 passed as a date; a path on another drive gave an unclear error; "nan" and "-0" on the page; a NaN bound never bound. |

The new reader was run on NSE's 38,982 action rows of 2007 to 2026: 1,536 give more than before, and none gives anything else. 47 rows that
name one still give nothing: they tell no amount, misprint it, or hand out debentures, preference shares or DVRs.

Found beside the cases, while the stored dividends were checked: NSE gives each stock's face value of today in every row, so a dividend
told in percent (most of 2007 to 2009) of a share split since was stored 2, 5 or 10 times too low. The reader now takes the face value
of the day, from the first split after it. Two of the new wordings' patterns went slow on a very long line; they no longer do.

## Suite 6 (run on Beast 2027-01-01: 500 cases, 469 passed, 31 defects)

Angle: what no case had asked by name. Reversals and rarer moves of the book, a strategy's day, the store's joins, the locks, the
evaluator's figures, the press, very long lines, refills, memberships and forced sells.

| Cases | What was wrong |
|---|---|
| S6-BOK-043, 044 | Shares sold on the ex-date, or before the dividend was known, earned none in the record. |
| S6-LPF, LHP, LAP-001 to 003 | A lock or take-over file holding bytes that are no text crashed the portfolio, the tuning and the Engine. |
| S6-FIG-032 | `signalFollowedRate` was always 0 for a weekly strategy: last Friday's signal was left out, and today's has no fills yet. |
| S6-FIG-022 to 024 | `expectancyInr` counted break-even trades as losses and was empty with winners only. It is the mean now, as in the backtest. |
| S6-FIG-006 | The same return every day gave a gigantic Sharpe ratio out of rounding. |
| S6-JOI-010 | A company renamed from A to B and back to A became two. No company in the real store did this. |
| S6-NWS-001, 002, 005 to 007 | "Mahindra & Mahindra" was never found, any "Dr." was Dr. Reddy's, a time of day was a ratio, and a bonus with a split on one day was never confirmed. |
| S6-TUN-016 | A very long error text held the tuning's page up for minutes. |
| S6-UNI-015, S6-MAP-003, 009 | A list that is not UTF-8 was refused without its name; an error after an empty line named the wrong one. |
| S6-FIL-002 | A store filled backwards dated a rename some days early. |
| S6-CON-011 | A market port refusing a late read with the wrong error ended the check in that error. |

Left as it is, Deba's choice of 1 January 2027: a futures contract can enter the strategy's part (S6-BOK-025, 026), and news of one
"Bank of ..." counts for another (S6-NWS-009). The cases now state that behaviour.

Found beside the cases: several tuning runs at once could end in "used by another process", as the take-over file's removal was tried
only once. All four copies of the lock now try for a second.

## Suite 7 (run on Beast 2027-01-01: 500 cases, 497 passed, 3 defects)

Angle: rules that must hold for any input, each tried on many random examples (a fixed seed each, 200 for most).

| Case | What was wrong |
|---|---|
| S7-REC-040 | A dividend learned after a later split was paid on the split's shares: five times too much for a 1:5. A late demerger's value left the same way. |
| S7-NEW-001 | Of two unconfirmed facts in the news, the one that came first was the verdict. |
| S7-SET-009 | A setting a rounding hair off its step (3 x 0.1) was refused at its limit and taken between the limits. |

## Suite 8 (run on Beast 2027-01-01: 500 cases, 476 passed, 24 defects)

Angle: a fact that reaches the record late must leave the book that was told in time; and every limit at its exact edge.

| Case | What was wrong |
|---|---|
| S8-BOK-027, 029, S8-LAT-015, 016, 039, 040, 055, 056 | A bonus learned after shares were sold on or after its ex-date left out the bonus shares of those sold. |
| S8-LAT-021, 022, 044, 045, 059, 060 | A demerger learned after such a sale: the sold shares kept the whole cost, and the value that left was too small. |
| S8-LAT-012, 017, 036, 041 | A dividend booked before an earlier split or bonus was known stayed paid on the old share count. |
| S8-LAT-009, 018, 024 | A late dividend, bonus or demerger went to the part that holds the shares now, not the one that held them then. |
| S8-BOK-046 | A fall of exactly 15% raised the alarm for more than 15%. |
| S8-SDK-035 | A change of exactly the no-trade band's width was traded. |
| S8-SIM-006 | The backtest's volume cap (off by default) lost a share at 7%, 29% and others. |

Left as it is (ADR 0009): a split learned late leaves a sale made since its ex-date in the old shares' units.

## Suite 9 (run on Beast 2027-01-01: 500 cases, 496 passed, 4 defects)

Angle: lives over many days; weeks and months of the sync, the store, the limits, a strategy's memory, backtests and studies.

| Case | What was wrong |
|---|---|
| S9-DAY-065, 066 | Shares sold while the bonus shares were on their way: the sync took the missing ones for a sale it had not seen, and booked it at a guessed price. |
| S9-LIF-078, 079 | One old sale of more than was held stopped every later entry from being taken back. |

## Suite 10 (run on Beast 2027-01-02: 500 cases, 500 passed)

Angle: two things at once; two happenings on one day, two facts about one stock, two programs at the same moment, two troubles in one mail.

Two defects showed while the cases were being tried out. Both were fixed with suite 9's (PR 65), before this run:

| Case | What was wrong |
|---|---|
| S10-GUE-027, 048, 049 | After a guessed split and a sale of more than the old share count, the store's own split or bonus stopped every later sync. |
| S10-SEE-006, 013, 019, 024, 028, 031, 034, 035, 037 | The daily mail never named a day whose index close was carried: the line was made before the index was read. |

Left as it is: if the guessed ratio and the real one differ and shares were sold in between, the sync can still stop.

## Suite 11 (run on Beast 2027-01-02: 500 cases, 478 passed, 22 failed cases, 9 defects)

Angle: after something went wrong; a backup put back, files of an older version, the turn of the year and of the tax year, a full disk.

| Case | What was wrong |
|---|---|
| S11-OLD-001, 003, 006, 009, 011, 013, 014, 016, 024 | A record an older version had kept through a split, an oversold sale, a move or a go-live failed `verify`. |
| S11-AGN-029, 053, 090 | The record put back from before the Engine's evening: the Engine called the day finished, its orders stayed lost, and the next day's purchase went to the own part without a word. |
| S11-RST-035 | A small purchase and a bonus not heard of yet, seen on one day: the new shares were counted twice. |
| S11-RST-073 | The risk record's restore hint did not say to move the journal beside it away. |
| S11-RST-049, 077 | A missing record did not name its newest backup. |
| S11-FUL-057 | A risk backup that failed on a full disk left an empty file, then named as the newest backup. |
| S11-FUL-045, 049 | A full disk during the portfolio's backup failed the sync instead of giving a line in its mail. |
| S11-FUL-051, 053 | A full disk while the risk record was written was reported as "cannot rollback". |
| S11-FUL-070 | A report page that could not be written was never written later. |

After the fixes: 500 of 500. Four cases' own code was corrected with them: S11-AGN-029 and 090 now ask for the mail line that names the lost
evening (after a restore the order itself can't be known), the S11-OLD kit leaves out the new layout number, and S11-RST-073 follows the new hint;
its kit also waits for the killed program to end.

Left as it is: if the guessed ratio and the real one differ and shares were sold in between, the sync can still stop (as in suite 10).

## Suite 12 (run on Beast 2027-01-02: 500 cases, 487 passed, 13 failed cases, 3 defects, and 1 found by a backtest)

Angle: the computer was off, late, or asked twice. Not fixed yet: to be discussed first.

| Case | What is wrong |
|---|---|
| S12-MIS-007, 017, 018, 021, 031, 032, 033, 035, 049, S12-REP-068 | Shares traded unseen in a stock that also splits or gives a bonus around then: the new shares are counted twice, `CREDIT_OVERDUE` stays and the share count never comes right. |
| S12-MIS-080, 081 | After an absence, a first sync that runs before the market data has caught up: the next one looks back only `actionGraceDays`, so an older dividend is never booked and nothing says so, and an older bonus is booked as a guessed split with the old purchase dates. |
| S12-REP-078 | `show-limits` without a risk record does not name the newest backup. |
| Backtest of `momentum_rotation` on `regime_weekly`, from 2018-03-06 | The cushion drawdown rule can stop all buying without locking. At a 28.0% drawdown (limit 30%) the cap was 9.1%, so every buy was below the smallest new order (3% of NAV). With nothing held the NAV can't move, so the cap stays there; a restart needs a lock, which needs a cap of exactly 0, and nothing names the state. |

## Checks with no finding

- All 11 locks: every package comes from PyPI, every file has a hash, and `uv lock --check` passes for each.
- Every test that CONVENTIONS names exists.
- Tutorial step 1 (`new`, then `check`) works in an empty strategy folder.
- `marketdata/providers/yahoo.py`: no defect found by reading; how a row with a missing volume is treated still needs a case.
- The 8 risk test files that were only skimmed (2,473 lines): read in full, no defect in the tests themselves. No test covers a buy while a holding is suspended (R2-021).
- The app, hpo, marketdata and backtest test files: read, no other defect in the tests themselves. Four long frozen marketdata files were seen only in part.
- The 747 cases of suite 1: read, not run. Every case that redirects a home and is marked as reading only runs read-only commands.
