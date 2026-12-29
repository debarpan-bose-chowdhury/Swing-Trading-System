# Review campaign progress

Main at commit 2de7883. One row per tracked file (749 files). Status: Not reviewed / Reviewed. Findings: Ponytail and specialist findings, by defect id.

| # | File | Layer | Kind | Lines | Status | Reviewed on | Findings |
|---|---|---|---|---|---|---|---|
| 1 | `.claude/settings.json` | .claude | config | 18 | Reviewed | 2026-12-29 |  |
| 2 | `.claude/settings.local.json` | .claude | config | 17 | Reviewed | 2026-12-29 | R2-012 |
| 3 | `.github/workflows/build.yml` | .github | config | 144 | Reviewed | 2026-12-29 | R2-005 |
| 4 | `.github/workflows/ci-cd.yml` | .github | config | 112 | Reviewed | 2026-12-29 | R2-005, R2-006, R2-007 |
| 5 | `.github/workflows/image-scan.yml` | .github | config | 21 | Reviewed | 2026-12-29 | R2-006 |
| 6 | `.vscode/settings.json` | .vscode | config | 6 | Reviewed | 2026-12-29 |  |
| 7 | `app/__init__.py` | app | code | 1 | Reviewed | 2026-12-28 |  |
| 8 | `app/__main__.py` | app | code | 98 | Reviewed | 2026-12-28 | R-EN-001, R-EN-009 |
| 9 | `app/adapters/__init__.py` | app | code | 2 | Reviewed | 2026-12-28 |  |
| 10 | `app/adapters/mailer.py` | app | code | 35 | Reviewed | 2026-12-28 | R-EN-007 |
| 11 | `app/adapters/market.py` | app | code | 123 | Reviewed | 2026-12-28 |  |
| 12 | `app/adapters/market_port.py` | app | code | 161 | Reviewed | 2026-12-28 |  |
| 13 | `app/adapters/page.py` | app | code | 124 | Reviewed | 2026-12-28 |  |
| 14 | `app/adapters/processes.py` | app | code | 96 | Reviewed | 2026-12-28 | R-EN-004 |
| 15 | `app/adapters/record.py` | app | code | 136 | Reviewed | 2026-12-28 |  |
| 16 | `app/adapters/schedule.py` | app | code | 196 | Reviewed | 2026-12-28 | R-EN-013 |
| 17 | `app/adapters/session.py` | app | code | 305 | Reviewed | 2026-12-28 | R-EN-012 |
| 18 | `app/adapters/strategy_process.py` | app | code | 168 | Reviewed | 2026-12-28 |  |
| 19 | `app/api.py` | app | code | 32 | Reviewed | 2026-12-28 | R-EN-009 |
| 20 | `app/cli.py` | app | code | 61 | Reviewed | 2026-12-28 |  |
| 21 | `app/config/engine.json` | app | config | 13 | Reviewed | 2026-12-28 |  |
| 22 | `app/core/__init__.py` | app | code | 2 | Reviewed | 2026-12-28 |  |
| 23 | `app/core/clock.py` | app | code | 18 | Reviewed | 2026-12-28 |  |
| 24 | `app/core/home.py` | app | code | 38 | Reviewed | 2026-12-28 |  |
| 25 | `app/core/window.py` | app | code | 20 | Reviewed | 2026-12-28 |  |
| 26 | `app/fileio.py` | app | code | 427 | Reviewed | 2026-12-28 | R-EN-013 |
| 27 | `app/files.py` | app | code | 58 | Reviewed | 2026-12-28 |  |
| 28 | `app/health.py` | app | code | 233 | Reviewed | 2026-12-28 | R-EN-002, R-EN-014, R-EN-015 |
| 29 | `app/pyproject.toml` | app | config | 30 | Reviewed | 2026-12-28 |  |
| 30 | `app/services/__init__.py` | app | code | 3 | Reviewed | 2026-12-28 |  |
| 31 | `app/services/common.py` | app | code | 194 | Reviewed | 2026-12-28 | R-EN-006, R-EN-008 |
| 32 | `app/services/evaluate.py` | app | code | 146 | Reviewed | 2026-12-28 |  |
| 33 | `app/services/guard.py` | app | code | 89 | Reviewed | 2026-12-28 | R-EN-004 |
| 34 | `app/services/run.py` | app | code | 784 | Reviewed | 2026-12-28 | R-EN-003, R-EN-005 |
| 35 | `app/services/shadow.py` | app | code | 66 | Reviewed | 2026-12-28 |  |
| 36 | `app/services/signal.py` | app | code | 58 | Reviewed | 2026-12-28 |  |
| 37 | `app/services/stage.py` | app | code | 205 | Reviewed | 2026-12-28 | R-EN-007, R-EN-013 |
| 38 | `app/services/surveillance.py` | app | code | 62 | Reviewed | 2026-12-28 | R-EN-010, R-EN-011 |
| 39 | `app/uv.lock` | app | config | 1108 | Reviewed | 2026-12-29 | R2-018 |
| 40 | `backtest/__init__.py` | backtest | code | 2 | Reviewed | 2026-12-28 | R-BT-012 |
| 41 | `backtest/__main__.py` | backtest | code | 8 | Reviewed | 2026-12-28 |  |
| 42 | `backtest/bench.py` | backtest | code | 236 | Reviewed | 2026-12-28 | R-BT-010 |
| 43 | `backtest/checks.py` | backtest | code | 156 | Reviewed | 2026-12-28 | R-BT-007, R-BT-008, R-BT-012 |
| 44 | `backtest/config.py` | backtest | code | 442 | Reviewed | 2026-12-28 | R-BT-002, R-BT-003, R-BT-011 |
| 45 | `backtest/config/ablate/cash_in_bear.json` | backtest | config | 8 | Reviewed | 2026-12-28 |  |
| 46 | `backtest/config/ablate/half_slippage.json` | backtest | config | 10 | Reviewed | 2026-12-28 |  |
| 47 | `backtest/config/ablate/no_drawdown.json` | backtest | config | 4 | Reviewed | 2026-12-28 |  |
| 48 | `backtest/config/ablate/no_drawdown_no_stops.json` | backtest | config | 15 | Reviewed | 2026-12-28 |  |
| 49 | `backtest/config/ablate/no_heat_cap.json` | backtest | config | 4 | Reviewed | 2026-12-28 |  |
| 50 | `backtest/config/ablate/no_stops.json` | backtest | config | 15 | Reviewed | 2026-12-28 |  |
| 51 | `backtest/config/ablate/same_strategy_12_1.json` | backtest | config | 44 | Reviewed | 2026-12-28 |  |
| 52 | `backtest/config/ablate/shipped.json` | backtest | config | 3 | Reviewed | 2026-12-28 |  |
| 53 | `backtest/config/accounts/compare_drawdown/cushion.json` | backtest | config | 62 | Reviewed | 2026-12-28 | R-BT-015 |
| 54 | `backtest/config/accounts/compare_drawdown/cushion_m5.json` | backtest | config | 62 | Reviewed | 2026-12-28 |  |
| 55 | `backtest/config/accounts/compare_drawdown/cushion_vol20.json` | backtest | config | 62 | Reviewed | 2026-12-28 |  |
| 56 | `backtest/config/accounts/compare_drawdown/none.json` | backtest | config | 62 | Reviewed | 2026-12-28 | R-BT-015 |
| 57 | `backtest/config/accounts/compare_drawdown/steps.json` | backtest | config | 80 | Reviewed | 2026-12-28 |  |
| 58 | `backtest/config/accounts/default.json` | backtest | config | 19 | Reviewed | 2026-12-28 |  |
| 59 | `backtest/config/accounts/no_drawdown.json` | backtest | config | 62 | Reviewed | 2026-12-28 | R-BT-015 |
| 60 | `backtest/config/accounts/no_drawdown_no_heat_cap.json` | backtest | config | 62 | Reviewed | 2026-12-28 |  |
| 61 | `backtest/config/accounts/no_heat_cap.json` | backtest | config | 62 | Reviewed | 2026-12-28 |  |
| 62 | `backtest/config/backtest.json` | backtest | config | 34 | Reviewed | 2026-12-28 | R-BT-005 |
| 63 | `backtest/config/compare/pit_0.json` | backtest | config | 1 | Reviewed | 2026-12-28 |  |
| 64 | `backtest/config/compare/pit_100.json` | backtest | config | 1 | Reviewed | 2026-12-28 |  |
| 65 | `backtest/config/compare/pit_50.json` | backtest | config | 1 | Reviewed | 2026-12-28 |  |
| 66 | `backtest/config/compare/today.json` | backtest | config | 1 | Reviewed | 2026-12-28 |  |
| 67 | `backtest/config/symbol_map.csv` | backtest | data | 1 | Reviewed | 2026-12-28 | R-BT-011 |
| 68 | `backtest/config/vol_adjusted_monthly.json` | backtest | config | 6 | Reviewed | 2026-12-28 |  |
| 69 | `backtest/config/vol_adjusted_monthly_keep30.json` | backtest | config | 9 | Reviewed | 2026-12-28 |  |
| 70 | `backtest/config/vol_adjusted_monthly_no_small.json` | backtest | config | 15 | Reviewed | 2026-12-28 |  |
| 71 | `backtest/data.py` | backtest | code | 185 | Reviewed | 2026-12-28 | R-BT-005, R-BT-007 |
| 72 | `backtest/diagnose.py` | backtest | code | 123 | Reviewed | 2026-12-28 |  |
| 73 | `backtest/dividends.py` | backtest | code | 24 | Reviewed | 2026-12-28 | R-BT-012 |
| 74 | `backtest/engine/__init__.py` | backtest | code | 2 | Reviewed | 2026-12-28 |  |
| 75 | `backtest/engine/broker.py` | backtest | code | 149 | Reviewed | 2026-12-28 |  |
| 76 | `backtest/engine/clock.py` | backtest | code | 71 | Reviewed | 2026-12-28 |  |
| 77 | `backtest/engine/execution.py` | backtest | code | 146 | Reviewed | 2026-12-28 |  |
| 78 | `backtest/engine/feed.py` | backtest | code | 147 | Reviewed | 2026-12-28 | R-BT-011, R-BT-014 |
| 79 | `backtest/engine/holdout.py` | backtest | code | 89 | Reviewed | 2026-12-28 | R-BT-001, R-BT-018 |
| 80 | `backtest/engine/loop.py` | backtest | code | 283 | Reviewed | 2026-12-28 | R-BT-011, R-BT-019 |
| 81 | `backtest/engine/orders.py` | backtest | code | 32 | Reviewed | 2026-12-28 |  |
| 82 | `backtest/engine/report.py` | backtest | code | 661 | Reviewed | 2026-12-28 | R-BT-020 |
| 83 | `backtest/engine/risk_facts.py` | backtest | code | 154 | Reviewed | 2026-12-28 | R-BT-006, R-BT-014 |
| 84 | `backtest/engine/sdk_strategy.py` | backtest | code | 197 | Reviewed | 2026-12-28 | R-BT-004, R-BT-006, R-BT-009, R-BT-021 |
| 85 | `backtest/errors.py` | backtest | code | 61 | Reviewed | 2026-12-28 |  |
| 86 | `backtest/files.py` | backtest | code | 134 | Reviewed | 2026-12-28 |  |
| 87 | `backtest/health.py` | backtest | code | 172 | Reviewed | 2026-12-28 |  |
| 88 | `backtest/holdout.json` | backtest | config | 41 | Reviewed | 2026-12-28 | R-BT-001 |
| 89 | `backtest/pit.py` | backtest | code | 94 | Reviewed | 2026-12-28 | R-BT-007, R-BT-011, R-BT-012 |
| 90 | `backtest/pyproject.toml` | backtest | config | 24 | Reviewed | 2026-12-28 |  |
| 91 | `backtest/run.py` | backtest | code | 777 | Reviewed | 2026-12-28 | R-BT-002, R-BT-003, R-BT-009, R-BT-011 |
| 92 | `backtest/surv_proxy.py` | backtest | code | 177 | Reviewed | 2026-12-28 | R-BT-010, R-BT-017 |
| 93 | `backtest/uv.lock` | backtest | config | 1116 | Reviewed | 2026-12-29 | R2-018 |
| 94 | `backtest/workers.py` | backtest | code | 22 | Reviewed | 2026-12-28 |  |
| 95 | `backtest/xcheck.py` | backtest | code | 260 | Reviewed | 2026-12-28 | R-BT-013 |
| 96 | `doc/CONVENTIONS.md` | doc | doc | 195 | Reviewed | 2026-12-29 | R2-016 |
| 97 | `doc/LOCAL_SETUP.md` | doc | doc | 227 | Reviewed | 2026-12-29 |  |
| 98 | `doc/app/adr/0001-the-engine-runs-the-day-only.md` | doc/app | doc | 30 | Reviewed | 2026-12-28 | R-EN-013 |
| 99 | `doc/app/adr/0002-own-home-environment-and-tasks.md` | doc/app | doc | 28 | Reviewed | 2026-12-28 |  |
| 100 | `doc/app/adr/0003-engine-json-holds-the-engines-keys.md` | doc/app | doc | 27 | Reviewed | 2026-12-28 | R-EN-013 |
| 101 | `doc/app/adr/0004-the-strategys-process-is-walled.md` | doc/app | doc | 27 | Reviewed | 2026-12-28 | R-EN-004, R-EN-012 |
| 102 | `doc/app/adr/0005-other-layers-through-their-api.md` | doc/app | doc | 26 | Reviewed | 2026-12-28 | R-EN-013 |
| 103 | `doc/app/architecture.md` | doc/app | doc | 140 | Reviewed | 2026-12-28 | R-EN-013 |
| 104 | `doc/app/guide.md` | doc/app | doc | 78 | Reviewed | 2026-12-28 | R-EN-004, R-EN-013 |
| 105 | `doc/backtest/adr/0001-rewrite-the-core.md` | doc/backtest | doc | 53 | Reviewed | 2026-12-28 |  |
| 106 | `doc/backtest/adr/0002-event-driven-daily-loop.md` | doc/backtest | doc | 56 | Reviewed | 2026-12-28 |  |
| 107 | `doc/backtest/adr/0003-next-open-fills.md` | doc/backtest | doc | 44 | Reviewed | 2026-12-28 | R-BT-012 |
| 108 | `doc/backtest/adr/0004-strategy-protocol-in-app.md` | doc/backtest | doc | 43 | Reviewed | 2026-12-28 | R-BT-012 |
| 109 | `doc/backtest/adr/0005-injection-over-patching.md` | doc/backtest | doc | 42 | Reviewed | 2026-12-28 |  |
| 110 | `doc/backtest/adr/0006-numpy-stop-path-rebuilt-daily.md` | doc/backtest | doc | 41 | Reviewed | 2026-12-28 |  |
| 111 | `doc/backtest/adr/0007-realism-off-by-default-and-compat-profile.md` | doc/backtest | doc | 46 | Reviewed | 2026-12-28 |  |
| 112 | `doc/backtest/adr/0008-volume-cap-and-remainder-replacement.md` | doc/backtest | doc | 35 | Reviewed | 2026-12-28 |  |
| 113 | `doc/backtest/adr/0009-circuit-locks-inferred-from-prices.md` | doc/backtest | doc | 38 | Reviewed | 2026-12-28 |  |
| 114 | `doc/backtest/adr/0010-square-root-slippage.md` | doc/backtest | doc | 33 | Reviewed | 2026-12-28 | R-BT-014 |
| 115 | `doc/backtest/adr/0011-paise-rounding.md` | doc/backtest | doc | 28 | Reviewed | 2026-12-28 |  |
| 116 | `doc/backtest/adr/0012-point-in-time-verdict-universe.md` | doc/backtest | doc | 35 | Reviewed | 2026-12-28 | R-BT-012 |
| 117 | `doc/backtest/adr/0013-rolling-windows-holdout-lock-and-verdict.md` | doc/backtest | doc | 66 | Reviewed | 2026-12-28 | R-BT-001 |
| 118 | `doc/backtest/adr/0014-stdlib-html-report.md` | doc/backtest | doc | 27 | Reviewed | 2026-12-28 |  |
| 119 | `doc/backtest/adr/0015-delisted-name-write-off-uses-series-end.md` | doc/backtest | doc | 39 | Reviewed | 2026-12-28 |  |
| 120 | `doc/backtest/architecture.md` | doc/backtest | doc | 363 | Reviewed | 2026-12-28 | R-BT-001, R-BT-012 |
| 121 | `doc/backtest/guide.md` | doc/backtest | doc | 417 | Reviewed | 2026-12-28 | R-BT-001, R-BT-008, R-BT-012 |
| 122 | `doc/backtest/history.md` | doc/backtest | doc | 261 | Reviewed | 2026-12-28 |  |
| 123 | `doc/evaluator/adr/0001-one-layer-for-figures-tax-and-verdict.md` | doc/evaluator | doc | 23 | Reviewed | 2026-12-28 | R-EV-002 |
| 124 | `doc/evaluator/architecture.md` | doc/evaluator | doc | 33 | Reviewed | 2026-12-28 | R-EV-013 |
| 125 | `doc/evaluator/guide.md` | doc/evaluator | doc | 74 | Reviewed | 2026-12-28 | R-EV-015 |
| 126 | `doc/health/adr/0001-each-layer-answers-for-its-own-health.md` | doc/health | doc | 35 | Reviewed | 2026-12-28 |  |
| 127 | `doc/health/architecture.md` | doc/health | doc | 51 | Reviewed | 2026-12-28 |  |
| 128 | `doc/health/guide.md` | doc/health | doc | 85 | Reviewed | 2026-12-28 |  |
| 129 | `doc/hpo/adr/0001-analyse-engines-from-public-code.md` | doc/hpo | doc | 27 | Reviewed | 2026-12-28 |  |
| 130 | `doc/hpo/adr/0002-optuna-behind-our-own-interface.md` | doc/hpo | doc | 29 | Reviewed | 2026-12-28 |  |
| 131 | `doc/hpo/adr/0003-strategies-own-their-limits.md` | doc/hpo | doc | 36 | Reviewed | 2026-12-28 |  |
| 132 | `doc/hpo/adr/0004-one-goal-per-study.md` | doc/hpo | doc | 38 | Reviewed | 2026-12-28 |  |
| 133 | `doc/hpo/adr/0005-tune-before-the-holdout-then-four-checks.md` | doc/hpo | doc | 38 | Reviewed | 2026-12-28 |  |
| 134 | `doc/hpo/adr/0006-hard-caps-and-lifetime-count.md` | doc/hpo | doc | 24 | Reviewed | 2026-12-28 |  |
| 135 | `doc/hpo/adr/0007-separate-package-with-ports-and-adapters.md` | doc/hpo | doc | 38 | Reviewed | 2026-12-28 |  |
| 136 | `doc/hpo/adr/0008-reopen-holdout-under-strategy-name.md` | doc/hpo | doc | 31 | Reviewed | 2026-12-28 |  |
| 137 | `doc/hpo/adr/0009-live-rules-and-simple-first.md` | doc/hpo | doc | 31 | Reviewed | 2026-12-28 |  |
| 138 | `doc/hpo/adr/0010-branch-and-build-process.md` | doc/hpo | doc | 26 | Reviewed | 2026-12-28 |  |
| 139 | `doc/hpo/adr/0011-own-store-is-the-source-of-truth.md` | doc/hpo | doc | 28 | Reviewed | 2026-12-28 |  |
| 140 | `doc/hpo/adr/0012-only-the-backtest-cli-opens-the-holdout.md` | doc/hpo | doc | 26 | Reviewed | 2026-12-28 |  |
| 141 | `doc/hpo/adr/0013-lifetime-try-ledger-committed.md` | doc/hpo | doc | 42 | Reviewed | 2026-12-28 |  |
| 142 | `doc/hpo/adr/0014-overlays-may-set-tuned-settings.md` | doc/hpo | doc | 45 | Reviewed | 2026-12-28 |  |
| 143 | `doc/hpo/adr/0015-stuck-in-cash-caps.md` | doc/hpo | doc | 37 | Reviewed | 2026-12-28 |  |
| 144 | `doc/hpo/adr/0016-store-records-its-conditions.md` | doc/hpo | doc | 49 | Reviewed | 2026-12-28 | R-HPO-007 |
| 145 | `doc/hpo/adr/0017-what-counts-as-one-lifetime-try.md` | doc/hpo | doc | 37 | Reviewed | 2026-12-28 |  |
| 146 | `doc/hpo/adr/0018-evaluator-skips-prepare-and-preloads-data.md` | doc/hpo | doc | 31 | Reviewed | 2026-12-28 |  |
| 147 | `doc/hpo/adr/0019-busy-first-exit-codes-cmd-safe-paths.md` | doc/hpo | doc | 30 | Reviewed | 2026-12-28 |  |
| 148 | `doc/hpo/adr/0020-engines-are-chosen-by-name.md` | doc/hpo | doc | 47 | Reviewed | 2026-12-28 |  |
| 149 | `doc/hpo/architecture.md` | doc/hpo | doc | 449 | Reviewed | 2026-12-28 | R-HPO-005, R-HPO-006 |
| 150 | `doc/hpo/guide.md` | doc/hpo | doc | 456 | Reviewed | 2026-12-28 | R-HPO-003, R-HPO-004 |
| 151 | `doc/marketdata/adr/0001-duckdb-single-store.md` | doc/marketdata | doc | 38 | Reviewed | 2026-12-28 |  |
| 152 | `doc/marketdata/adr/0002-raw-prices-and-computed-adjustments.md` | doc/marketdata | doc | 34 | Reviewed | 2026-12-28 |  |
| 153 | `doc/marketdata/adr/0003-integer-instrument-ids-with-symbol-links.md` | doc/marketdata | doc | 50 | Reviewed | 2026-12-28 |  |
| 154 | `doc/marketdata/adr/0004-native-scheduled-run-with-catch-up.md` | doc/marketdata | doc | 45 | Reviewed | 2026-12-28 |  |
| 155 | `doc/marketdata/adr/0005-standalone-package.md` | doc/marketdata | doc | 47 | Reviewed | 2026-12-28 |  |
| 156 | `doc/marketdata/adr/0006-frozen-in-sample-prices.md` | doc/marketdata | doc | 29 | Reviewed | 2026-12-28 |  |
| 157 | `doc/marketdata/adr/0007-demergers-and-checked-splits.md` | doc/marketdata | doc | 36 | Reviewed | 2026-12-28 |  |
| 158 | `doc/marketdata/architecture.md` | doc/marketdata | doc | 399 | Reviewed | 2026-12-28 | R-MD-010 |
| 159 | `doc/marketdata/guide.md` | doc/marketdata | doc | 344 | Reviewed | 2026-12-28 |  |
| 160 | `doc/news/adr/0001-news-confirms-what-prices-only-suggest.md` | doc/news | doc | 31 | Reviewed | 2026-12-28 |  |
| 161 | `doc/news/adr/0002-news-is-its-own-uv-project.md` | doc/news | doc | 25 | Reviewed | 2026-12-28 |  |
| 162 | `doc/news/architecture.md` | doc/news | doc | 124 | Reviewed | 2026-12-28 |  |
| 163 | `doc/news/guide.md` | doc/news | doc | 75 | Reviewed | 2026-12-28 |  |
| 164 | `doc/portfolio/adr/0001-one-package-owns-the-whole-record.md` | doc/portfolio | doc | 30 | Reviewed | 2026-12-28 | R-PF-013 |
| 165 | `doc/portfolio/adr/0002-lots-sold-oldest-first.md` | doc/portfolio | doc | 25 | Reviewed | 2026-12-28 |  |
| 166 | `doc/portfolio/adr/0003-sqlite-outside-onedrive.md` | doc/portfolio | doc | 24 | Reviewed | 2026-12-28 |  |
| 167 | `doc/portfolio/adr/0004-corporate-actions-from-the-store.md` | doc/portfolio | doc | 24 | Reviewed | 2026-12-28 |  |
| 168 | `doc/portfolio/adr/0005-record-everything-in-two-parts.md` | doc/portfolio | doc | 40 | Reviewed | 2026-12-28 | R-PF-007, R-PF-013 |
| 169 | `doc/portfolio/adr/0006-start-fresh.md` | doc/portfolio | doc | 27 | Reviewed | 2026-12-28 |  |
| 170 | `doc/portfolio/adr/0007-event-log-with-reversals.md` | doc/portfolio | doc | 25 | Reviewed | 2026-12-28 | R-PF-014 |
| 171 | `doc/portfolio/adr/0008-one-public-api.md` | doc/portfolio | doc | 23 | Reviewed | 2026-12-28 |  |
| 172 | `doc/portfolio/adr/0009-split-and-bonus-settling.md` | doc/portfolio | doc | 66 | Reviewed | 2026-12-28 | R-PF-001 |
| 173 | `doc/portfolio/adr/0010-the-sync-runs-at-least-once-a-day.md` | doc/portfolio | doc | 49 | Reviewed | 2026-12-28 |  |
| 174 | `doc/portfolio/adr/0011-standalone-package.md` | doc/portfolio | doc | 52 | Reviewed | 2026-12-28 | R-PF-013 |
| 175 | `doc/portfolio/adr/0012-every-instrument.md` | doc/portfolio | doc | 73 | Reviewed | 2026-12-28 | R-PF-008, R-PF-013 |
| 176 | `doc/portfolio/adr/0013-go-live-dates.md` | doc/portfolio | doc | 38 | Reviewed | 2026-12-28 | R-PF-013 |
| 177 | `doc/portfolio/adr/0014-demergers.md` | doc/portfolio | doc | 26 | Reviewed | 2026-12-28 |  |
| 178 | `doc/portfolio/architecture.md` | doc/portfolio | doc | 198 | Reviewed | 2026-12-28 | R-PF-008 |
| 179 | `doc/portfolio/guide.md` | doc/portfolio | doc | 296 | Reviewed | 2026-12-28 | R-PF-002, R-PF-004, R-PF-014, R-PF-016 |
| 180 | `doc/risk/adr/0001-no-strategy-rule-in-the-risk-manager.md` | doc/risk | doc | 35 | Reviewed | 2026-12-28 |  |
| 181 | `doc/risk/adr/0002-account-json-hand-edited-decides-strategies.md` | doc/risk | doc | 34 | Reviewed | 2026-12-28 | R-RK-008 |
| 182 | `doc/risk/adr/0003-additions-and-clash-resolutions.md` | doc/risk | doc | 43 | Reviewed | 2026-12-28 |  |
| 183 | `doc/risk/adr/0004-every-setting-in-one-place.md` | doc/risk | doc | 34 | Reviewed | 2026-12-28 |  |
| 184 | `doc/risk/adr/0005-rebuilt-from-scratch-portfolio-stays.md` | doc/risk | doc | 30 | Reviewed | 2026-12-28 | R-RK-002 |
| 185 | `doc/risk/adr/0006-risk-manager-writes-forced-sells.md` | doc/risk | doc | 34 | Reviewed | 2026-12-28 |  |
| 186 | `doc/risk/adr/0007-accept-command.md` | doc/risk | doc | 37 | Reviewed | 2026-12-28 | R-RK-008 |
| 187 | `doc/risk/adr/0008-cushion-rule-over-the-stepped-ladder.md` | doc/risk | doc | 40 | Reviewed | 2026-12-28 |  |
| 188 | `doc/risk/adr/0009-risk-is-its-own-uv-project.md` | doc/risk | doc | 35 | Reviewed | 2026-12-28 |  |
| 189 | `doc/risk/adr/0010-retire-live-rules-sizing-v1.md` | doc/risk | doc | 28 | Reviewed | 2026-12-28 |  |
| 190 | `doc/risk/adr/0011-no-regime-condition-on-re-risking.md` | doc/risk | doc | 29 | Reviewed | 2026-12-28 | R-RK-006 |
| 191 | `doc/risk/adr/0012-queued-orders-re-reviewed-each-session.md` | doc/risk | doc | 27 | Reviewed | 2026-12-28 |  |
| 192 | `doc/risk/adr/0013-shadow-reviewed-under-the-account.md` | doc/risk | doc | 24 | Reviewed | 2026-12-28 |  |
| 193 | `doc/risk/adr/0014-each-strategy-session-in-its-own-process.md` | doc/risk | doc | 43 | Reviewed | 2026-12-28 | R-RK-001, R-RK-008 |
| 194 | `doc/risk/architecture.md` | doc/risk | doc | 322 | Reviewed | 2026-12-28 | R-RK-001, R-RK-002, R-RK-008 |
| 195 | `doc/risk/guide.md` | doc/risk | doc | 326 | Reviewed | 2026-12-28 | R-RK-003, R-RK-004, R-RK-005, R-RK-007 |
| 196 | `doc/strategy_sdk/adr/0001-ten-required-sections-and-building-blocks.md` | doc/strategy_sdk | doc | 24 | Reviewed | 2026-12-28 |  |
| 197 | `doc/strategy_sdk/adr/0002-strategies-live-in-strategy-home.md` | doc/strategy_sdk | doc | 24 | Reviewed | 2026-12-28 |  |
| 198 | `doc/strategy_sdk/adr/0003-code-lock-at-risk-accept.md` | doc/strategy_sdk | doc | 22 | Reviewed | 2026-12-28 |  |
| 199 | `doc/strategy_sdk/adr/0004-one-job-per-layer.md` | doc/strategy_sdk | doc | 22 | Reviewed | 2026-12-28 | R-SDK-010 |
| 200 | `doc/strategy_sdk/adr/0005-sample-strategy-in-examples.md` | doc/strategy_sdk | doc | 22 | Reviewed | 2026-12-28 |  |
| 201 | `doc/strategy_sdk/adr/0006-a-failed-check-stops-one-strategy.md` | doc/strategy_sdk | doc | 22 | Reviewed | 2026-12-28 |  |
| 202 | `doc/strategy_sdk/adr/0007-pass-or-fail-is-not-the-sdks.md` | doc/strategy_sdk | doc | 20 | Reviewed | 2026-12-28 | R-SDK-010 |
| 203 | `doc/strategy_sdk/adr/0008-memory-per-portfolio.md` | doc/strategy_sdk | doc | 21 | Reviewed | 2026-12-28 |  |
| 204 | `doc/strategy_sdk/adr/0009-cash-with-a-reason.md` | doc/strategy_sdk | doc | 20 | Reviewed | 2026-12-28 |  |
| 205 | `doc/strategy_sdk/adr/0010-rebalance-days-per-strategy.md` | doc/strategy_sdk | doc | 20 | Reviewed | 2026-12-28 |  |
| 206 | `doc/strategy_sdk/adr/0011-a-daily-html-page.md` | doc/strategy_sdk | doc | 22 | Reviewed | 2026-12-28 | R-SDK-009 |
| 207 | `doc/strategy_sdk/architecture.md` | doc/strategy_sdk | doc | 179 | Reviewed | 2026-12-28 | R-SDK-004, R-SDK-010 |
| 208 | `doc/strategy_sdk/examples.md` | doc/strategy_sdk | doc | 37 | Reviewed | 2026-12-28 |  |
| 209 | `doc/strategy_sdk/guide.md` | doc/strategy_sdk | doc | 233 | Reviewed | 2026-12-28 | R-SDK-004, R-SDK-009, R-SDK-011 |
| 210 | `doc/strategy_sdk/tutorial.md` | doc/strategy_sdk | doc | 136 | Reviewed | 2026-12-29 | R2-015 |
| 211 | `evaluator/__init__.py` | evaluator | code | 1 | Reviewed | 2026-12-28 |  |
| 212 | `evaluator/__main__.py` | evaluator | code | 7 | Reviewed | 2026-12-28 | R-EV-011 |
| 213 | `evaluator/adapters/__init__.py` | evaluator | code | 1 | Reviewed | 2026-12-28 |  |
| 214 | `evaluator/adapters/portfolio.py` | evaluator | code | 30 | Reviewed | 2026-12-28 |  |
| 215 | `evaluator/api.py` | evaluator | code | 109 | Reviewed | 2026-12-28 | R-EV-013 |
| 216 | `evaluator/cli.py` | evaluator | code | 43 | Reviewed | 2026-12-28 | R-EV-012 |
| 217 | `evaluator/config.json` | evaluator | config | 14 | Reviewed | 2026-12-28 | R-EV-004 |
| 218 | `evaluator/config.py` | evaluator | code | 100 | Reviewed | 2026-12-28 | R-EV-003, R-EV-012 |
| 219 | `evaluator/core/__init__.py` | evaluator | code | 1 | Reviewed | 2026-12-28 |  |
| 220 | `evaluator/core/metrics.py` | evaluator | code | 203 | Reviewed | 2026-12-28 | R-EV-001, R-EV-008, R-EV-010, R-EV-014 |
| 221 | `evaluator/core/overfitting.py` | evaluator | code | 192 | Reviewed | 2026-12-28 | R-EV-014 |
| 222 | `evaluator/core/stats.py` | evaluator | code | 228 | Reviewed | 2026-12-28 | R-EV-002, R-EV-009, R-EV-017 |
| 223 | `evaluator/core/tax.py` | evaluator | code | 174 | Reviewed | 2026-12-28 | R-EV-004, R-EV-005, R-EV-006, R-EV-016 |
| 224 | `evaluator/core/verdict.py` | evaluator | code | 100 | Reviewed | 2026-12-28 | R-EV-001, R-EV-007 |
| 225 | `evaluator/health.py` | evaluator | code | 69 | Reviewed | 2026-12-28 |  |
| 226 | `evaluator/pyproject.toml` | evaluator | config | 28 | Reviewed | 2026-12-28 |  |
| 227 | `evaluator/sample/health.json` | evaluator | config | 42 | Reviewed | 2026-12-28 |  |
| 228 | `evaluator/uv.lock` | evaluator | config | 386 | Reviewed | 2026-12-29 |  |
| 229 | `examples/momentum_rotation/book.py` | examples | code | 374 | Reviewed | 2026-12-28 | R-EX-001, R-EX-004 |
| 230 | `examples/momentum_rotation/regime.py` | examples | code | 58 | Reviewed | 2026-12-28 |  |
| 231 | `examples/momentum_rotation/select.py` | examples | code | 102 | Reviewed | 2026-12-28 |  |
| 232 | `examples/momentum_rotation/settings/regime_weekly.json` | examples | config | 101 | Reviewed | 2026-12-28 |  |
| 233 | `examples/momentum_rotation/settings/vol_adjusted_monthly.json` | examples | config | 101 | Reviewed | 2026-12-28 |  |
| 234 | `examples/momentum_rotation/strategy.py` | examples | code | 344 | Reviewed | 2026-12-28 | R-EX-002 |
| 235 | `health/__init__.py` | health | code | 3 | Reviewed | 2026-12-28 |  |
| 236 | `health/__main__.py` | health | code | 8 | Reviewed | 2026-12-28 |  |
| 237 | `health/adapters/__init__.py` | health | code | 1 | Reviewed | 2026-12-28 |  |
| 238 | `health/adapters/disk.py` | health | code | 27 | Reviewed | 2026-12-28 |  |
| 239 | `health/adapters/process.py` | health | code | 56 | Reviewed | 2026-12-28 | R-HL-001 |
| 240 | `health/cli.py` | health | code | 76 | Reviewed | 2026-12-28 |  |
| 241 | `health/config.json` | health | config | 14 | Reviewed | 2026-12-28 |  |
| 242 | `health/config.py` | health | code | 88 | Reviewed | 2026-12-28 | R-HL-002 |
| 243 | `health/core/__init__.py` | health | code | 2 | Reviewed | 2026-12-28 |  |
| 244 | `health/core/model.py` | health | code | 161 | Reviewed | 2026-12-28 |  |
| 245 | `health/core/ports.py` | health | code | 52 | Reviewed | 2026-12-28 |  |
| 246 | `health/core/verdict.py` | health | code | 116 | Reviewed | 2026-12-28 |  |
| 247 | `health/errors.py` | health | code | 28 | Reviewed | 2026-12-28 |  |
| 248 | `health/pyproject.toml` | health | config | 23 | Reviewed | 2026-12-28 |  |
| 249 | `health/serve.py` | health | code | 68 | Reviewed | 2026-12-28 | R-HL-003 |
| 250 | `health/uv.lock` | health | config | 208 | Reviewed | 2026-12-29 |  |
| 251 | `hpo/__init__.py` | hpo | code | 1 | Reviewed | 2026-12-28 |  |
| 252 | `hpo/__main__.py` | hpo | code | 8 | Reviewed | 2026-12-28 |  |
| 253 | `hpo/adapters/__init__.py` | hpo | code | 1 | Reviewed | 2026-12-28 |  |
| 254 | `hpo/adapters/evaluator.py` | hpo | code | 10 | Reviewed | 2026-12-28 |  |
| 255 | `hpo/adapters/swing.py` | hpo | code | 536 | Reviewed | 2026-12-28 | R-HPO-001, R-HPO-009 |
| 256 | `hpo/core/__init__.py` | hpo | code | 2 | Reviewed | 2026-12-28 |  |
| 257 | `hpo/core/files.py` | hpo | code | 70 | Reviewed | 2026-12-28 | R-HPO-010 |
| 258 | `hpo/core/objectives.py` | hpo | code | 67 | Reviewed | 2026-12-28 | R-HPO-012 |
| 259 | `hpo/core/ports.py` | hpo | code | 79 | Reviewed | 2026-12-28 |  |
| 260 | `hpo/core/report.py` | hpo | code | 524 | Reviewed | 2026-12-28 |  |
| 261 | `hpo/core/runner.py` | hpo | code | 507 | Reviewed | 2026-12-28 | R-HPO-002 |
| 262 | `hpo/core/sampler.py` | hpo | code | 332 | Reviewed | 2026-12-28 |  |
| 263 | `hpo/core/space.py` | hpo | code | 304 | Reviewed | 2026-12-28 |  |
| 264 | `hpo/core/store.py` | hpo | code | 461 | Reviewed | 2026-12-28 | R-HPO-011 |
| 265 | `hpo/core/study.py` | hpo | code | 167 | Reviewed | 2026-12-28 | R-HPO-004 |
| 266 | `hpo/core/tries.py` | hpo | code | 113 | Reviewed | 2026-12-28 | R-HPO-002 |
| 267 | `hpo/engines.py` | hpo | code | 75 | Reviewed | 2026-12-28 |  |
| 268 | `hpo/errors.py` | hpo | code | 60 | Reviewed | 2026-12-28 |  |
| 269 | `hpo/hand_run_designs.json` | hpo | config | 47 | Reviewed | 2026-12-28 |  |
| 270 | `hpo/health.py` | hpo | code | 161 | Reviewed | 2026-12-28 | R-HPO-008 |
| 271 | `hpo/pyproject.toml` | hpo | config | 33 | Reviewed | 2026-12-28 |  |
| 272 | `hpo/run.py` | hpo | code | 366 | Reviewed | 2026-12-28 | R-HPO-003 |
| 273 | `hpo/studies/vol_adjusted_monthly_core_v1.json` | hpo | config | 49 | Reviewed | 2026-12-28 |  |
| 274 | `hpo/tries.json` | hpo | config | 158 | Reviewed | 2026-12-28 |  |
| 275 | `hpo/uv.lock` | hpo | config | 1494 | Reviewed | 2026-12-29 |  |
| 276 | `marketdata/__init__.py` | marketdata | code | 1 | Reviewed | 2026-12-28 |  |
| 277 | `marketdata/__main__.py` | marketdata | code | 17 | Reviewed | 2026-12-28 |  |
| 278 | `marketdata/api.py` | marketdata | code | 325 | Reviewed | 2026-12-28 | R-MD-012 |
| 279 | `marketdata/cli.py` | marketdata | code | 373 | Reviewed | 2026-12-28 | R-MD-011, R-MD-015 |
| 280 | `marketdata/config.json` | marketdata | config | 74 | Reviewed | 2026-12-28 |  |
| 281 | `marketdata/config.py` | marketdata | code | 281 | Reviewed | 2026-12-28 | R-MD-013 |
| 282 | `marketdata/core/__init__.py` | marketdata | code | 1 | Reviewed | 2026-12-28 |  |
| 283 | `marketdata/core/adjust.py` | marketdata | code | 268 | Reviewed | 2026-12-28 |  |
| 284 | `marketdata/core/calendar.py` | marketdata | code | 99 | Reviewed | 2026-12-28 | R-MD-005 |
| 285 | `marketdata/core/links.py` | marketdata | code | 74 | Reviewed | 2026-12-28 |  |
| 286 | `marketdata/core/models.py` | marketdata | code | 144 | Reviewed | 2026-12-28 |  |
| 287 | `marketdata/core/names.py` | marketdata | code | 46 | Reviewed | 2026-12-28 |  |
| 288 | `marketdata/core/ports.py` | marketdata | code | 103 | Reviewed | 2026-12-28 |  |
| 289 | `marketdata/core/universe.py` | marketdata | code | 271 | Reviewed | 2026-12-28 | R-MD-007 |
| 290 | `marketdata/core/validate.py` | marketdata | code | 181 | Reviewed | 2026-12-28 | R-MD-010 |
| 291 | `marketdata/credentials.env.example` | marketdata | data | 17 | Reviewed | 2026-12-28 |  |
| 292 | `marketdata/credentials.py` | marketdata | code | 10 | Reviewed | 2026-12-28 |  |
| 293 | `marketdata/errors.py` | marketdata | code | 53 | Reviewed | 2026-12-28 |  |
| 294 | `marketdata/files.py` | marketdata | code | 102 | Reviewed | 2026-12-28 |  |
| 295 | `marketdata/health.py` | marketdata | code | 145 | Reviewed | 2026-12-28 | R-MD-001, R-MD-008 |
| 296 | `marketdata/providers/__init__.py` | marketdata | code | 1 | Reviewed | 2026-12-28 |  |
| 297 | `marketdata/providers/http.py` | marketdata | code | 224 | Reviewed | 2026-12-28 |  |
| 298 | `marketdata/providers/niftyindices.py` | marketdata | code | 193 | Reviewed | 2026-12-28 |  |
| 299 | `marketdata/providers/nse_bhav.py` | marketdata | code | 230 | Reviewed | 2026-12-28 |  |
| 300 | `marketdata/providers/nse_common.py` | marketdata | code | 65 | Reviewed | 2026-12-28 |  |
| 301 | `marketdata/providers/nse_files.py` | marketdata | code | 292 | Reviewed | 2026-12-28 |  |
| 302 | `marketdata/providers/nse_site.py` | marketdata | code | 445 | Reviewed | 2026-12-28 | R-MD-003, R-MD-004 |
| 303 | `marketdata/providers/smartapi.py` | marketdata | code | 333 | Reviewed | 2026-12-28 |  |
| 304 | `marketdata/providers/yahoo.py` | marketdata | code | 320 | Reviewed | 2026-12-29 |  |
| 305 | `marketdata/pyproject.toml` | marketdata | config | 27 | Reviewed | 2026-12-28 |  |
| 306 | `marketdata/read/__init__.py` | marketdata | code | 1 | Reviewed | 2026-12-28 |  |
| 307 | `marketdata/read/checks.py` | marketdata | code | 36 | Reviewed | 2026-12-28 |  |
| 308 | `marketdata/read/factors.py` | marketdata | code | 103 | Reviewed | 2026-12-28 |  |
| 309 | `marketdata/read/report.py` | marketdata | code | 128 | Reviewed | 2026-12-28 |  |
| 310 | `marketdata/read/shared.py` | marketdata | code | 140 | Reviewed | 2026-12-28 |  |
| 311 | `marketdata/read/status.py` | marketdata | code | 128 | Reviewed | 2026-12-28 |  |
| 312 | `marketdata/read/view.py` | marketdata | code | 104 | Reviewed | 2026-12-28 |  |
| 313 | `marketdata/runlog.py` | marketdata | code | 134 | Reviewed | 2026-12-28 | R-MD-009 |
| 314 | `marketdata/services/__init__.py` | marketdata | code | 1 | Reviewed | 2026-12-28 |  |
| 315 | `marketdata/services/actions.py` | marketdata | code | 347 | Reviewed | 2026-12-28 | R-MD-003 |
| 316 | `marketdata/services/agreement.py` | marketdata | code | 55 | Reviewed | 2026-12-28 |  |
| 317 | `marketdata/services/backfill.py` | marketdata | code | 351 | Reviewed | 2026-12-28 |  |
| 318 | `marketdata/services/barstep.py` | marketdata | code | 97 | Reviewed | 2026-12-28 |  |
| 319 | `marketdata/services/compare.py` | marketdata | code | 1407 | Reviewed | 2026-12-29 | R2-013 |
| 320 | `marketdata/services/contracts.py` | marketdata | code | 108 | Reviewed | 2026-12-28 |  |
| 321 | `marketdata/services/daypass.py` | marketdata | code | 247 | Reviewed | 2026-12-28 |  |
| 322 | `marketdata/services/history.py` | marketdata | code | 72 | Reviewed | 2026-12-28 |  |
| 323 | `marketdata/services/mailer.py` | marketdata | code | 63 | Reviewed | 2026-12-28 | R-MD-018 |
| 324 | `marketdata/services/owner.py` | marketdata | code | 107 | Reviewed | 2026-12-28 |  |
| 325 | `marketdata/services/ratelimit.py` | marketdata | code | 122 | Reviewed | 2026-12-28 |  |
| 326 | `marketdata/services/recheck.py` | marketdata | code | 187 | Reviewed | 2026-12-28 | R-MD-016 |
| 327 | `marketdata/services/reference.py` | marketdata | code | 189 | Reviewed | 2026-12-28 | R-MD-006 |
| 328 | `marketdata/services/routing.py` | marketdata | code | 287 | Reviewed | 2026-12-28 |  |
| 329 | `marketdata/services/run.py` | marketdata | code | 283 | Reviewed | 2026-12-28 |  |
| 330 | `marketdata/services/schedule.py` | marketdata | code | 186 | Reviewed | 2026-12-28 |  |
| 331 | `marketdata/services/steps.py` | marketdata | code | 222 | Reviewed | 2026-12-28 |  |
| 332 | `marketdata/services/symbols.py` | marketdata | code | 99 | Reviewed | 2026-12-28 |  |
| 333 | `marketdata/services/tri_file.py` | marketdata | code | 53 | Reviewed | 2026-12-28 |  |
| 334 | `marketdata/services/update.py` | marketdata | code | 128 | Reviewed | 2026-12-28 |  |
| 335 | `marketdata/storage/__init__.py` | marketdata | code | 1 | Reviewed | 2026-12-28 |  |
| 336 | `marketdata/storage/duckdb_store.py` | marketdata | code | 1421 | Reviewed | 2026-12-28 | R-MD-001, R-MD-002 |
| 337 | `marketdata/storage/lock.py` | marketdata | code | 400 | Reviewed | 2026-12-28 |  |
| 338 | `marketdata/storage/migrations.py` | marketdata | code | 50 | Reviewed | 2026-12-28 | R-MD-002 |
| 339 | `marketdata/storage/schema.sql` | marketdata | data | 131 | Reviewed | 2026-12-28 |  |
| 340 | `marketdata/storage/schema_002_run_kind.sql` | marketdata | data | 3 | Reviewed | 2026-12-28 |  |
| 341 | `marketdata/storage/schema_003_run_running.sql` | marketdata | data | 3 | Reviewed | 2026-12-28 |  |
| 342 | `marketdata/storage/schema_004_demerger.sql` | marketdata | data | 15 | Reviewed | 2026-12-28 |  |
| 343 | `marketdata/uv.lock` | marketdata | config | 1107 | Reviewed | 2026-12-29 |  |
| 344 | `news/__init__.py` | news | code | 1 | Reviewed | 2026-12-28 |  |
| 345 | `news/__main__.py` | news | code | 8 | Reviewed | 2026-12-28 |  |
| 346 | `news/adapters/__init__.py` | news | code | 1 | Reviewed | 2026-12-28 |  |
| 347 | `news/adapters/google.py` | news | code | 23 | Reviewed | 2026-12-28 |  |
| 348 | `news/adapters/nse.py` | news | code | 21 | Reviewed | 2026-12-28 |  |
| 349 | `news/adapters/web.py` | news | code | 61 | Reviewed | 2026-12-28 | R-MD-017 |
| 350 | `news/api.py` | news | code | 28 | Reviewed | 2026-12-28 |  |
| 351 | `news/cli.py` | news | code | 62 | Reviewed | 2026-12-28 |  |
| 352 | `news/core/__init__.py` | news | code | 1 | Reviewed | 2026-12-28 |  |
| 353 | `news/core/judge.py` | news | code | 90 | Reviewed | 2026-12-28 |  |
| 354 | `news/core/models.py` | news | code | 53 | Reviewed | 2026-12-28 |  |
| 355 | `news/core/ports.py` | news | code | 12 | Reviewed | 2026-12-28 |  |
| 356 | `news/errors.py` | news | code | 28 | Reviewed | 2026-12-28 |  |
| 357 | `news/health.py` | news | code | 55 | Reviewed | 2026-12-28 |  |
| 358 | `news/pyproject.toml` | news | config | 26 | Reviewed | 2026-12-28 |  |
| 359 | `news/sample/health.json` | news | config | 8 | Reviewed | 2026-12-28 |  |
| 360 | `news/uv.lock` | news | config | 396 | Reviewed | 2026-12-29 |  |
| 361 | `portfolio/__init__.py` | portfolio | code | 1 | Reviewed | 2026-12-28 |  |
| 362 | `portfolio/__main__.py` | portfolio | code | 8 | Reviewed | 2026-12-28 |  |
| 363 | `portfolio/adapters/__init__.py` | portfolio | code | 1 | Reviewed | 2026-12-28 | R-PF-015 |
| 364 | `portfolio/adapters/angelone.py` | portfolio | code | 374 | Reviewed | 2026-12-28 | R-PF-003 |
| 365 | `portfolio/adapters/marketdata.py` | portfolio | code | 143 | Reviewed | 2026-12-28 |  |
| 366 | `portfolio/api.py` | portfolio | code | 249 | Reviewed | 2026-12-28 | R-PF-004, R-PF-016, R-PF-015 |
| 367 | `portfolio/cli.py` | portfolio | code | 299 | Reviewed | 2026-12-28 | R-PF-002 |
| 368 | `portfolio/config.json` | portfolio | config | 103 | Reviewed | 2026-12-28 | R-PF-003, R-PF-010 |
| 369 | `portfolio/config.py` | portfolio | code | 153 | Reviewed | 2026-12-28 | R-PF-006 |
| 370 | `portfolio/config/costs.json` | portfolio | config | 24 | Reviewed | 2026-12-28 | R-PF-011 |
| 371 | `portfolio/core/__init__.py` | portfolio | code | 1 | Reviewed | 2026-12-28 |  |
| 372 | `portfolio/core/book.py` | portfolio | code | 525 | Reviewed | 2026-12-28 | R-PF-017 |
| 373 | `portfolio/core/charges.py` | portfolio | code | 185 | Reviewed | 2026-12-28 | R-PF-008, R-PF-009 |
| 374 | `portfolio/core/events.py` | portfolio | code | 178 | Reviewed | 2026-12-28 |  |
| 375 | `portfolio/core/fills.py` | portfolio | code | 34 | Reviewed | 2026-12-28 |  |
| 376 | `portfolio/core/instruments.py` | portfolio | code | 105 | Reviewed | 2026-12-28 |  |
| 377 | `portfolio/core/lots.py` | portfolio | code | 158 | Reviewed | 2026-12-28 |  |
| 378 | `portfolio/core/money.py` | portfolio | code | 18 | Reviewed | 2026-12-28 |  |
| 379 | `portfolio/core/ports.py` | portfolio | code | 64 | Reviewed | 2026-12-28 |  |
| 380 | `portfolio/core/reconcile.py` | portfolio | code | 226 | Reviewed | 2026-12-28 | R-PF-001, R-PF-005 |
| 381 | `portfolio/core/routing.py` | portfolio | code | 74 | Reviewed | 2026-12-28 | R-PF-007 |
| 382 | `portfolio/core/valuation.py` | portfolio | code | 37 | Reviewed | 2026-12-28 |  |
| 383 | `portfolio/core/view.py` | portfolio | code | 155 | Reviewed | 2026-12-28 |  |
| 384 | `portfolio/credentials.py` | portfolio | code | 56 | Reviewed | 2026-12-28 |  |
| 385 | `portfolio/errors.py` | portfolio | code | 45 | Reviewed | 2026-12-28 |  |
| 386 | `portfolio/files.py` | portfolio | code | 426 | Reviewed | 2026-12-28 |  |
| 387 | `portfolio/health.py` | portfolio | code | 166 | Reviewed | 2026-12-28 | R-PF-012 |
| 388 | `portfolio/pyproject.toml` | portfolio | config | 28 | Reviewed | 2026-12-28 |  |
| 389 | `portfolio/sample/health.json` | portfolio | config | 8 | Reviewed | 2026-12-28 |  |
| 390 | `portfolio/services/__init__.py` | portfolio | code | 1 | Reviewed | 2026-12-28 |  |
| 391 | `portfolio/services/exports.py` | portfolio | code | 129 | Reviewed | 2026-12-28 | R-PF-017 |
| 392 | `portfolio/services/inputs.py` | portfolio | code | 293 | Reviewed | 2026-12-28 | R-PF-004, R-PF-005 |
| 393 | `portfolio/services/mailer.py` | portfolio | code | 50 | Reviewed | 2026-12-28 |  |
| 394 | `portfolio/services/probe.py` | portfolio | code | 41 | Reviewed | 2026-12-28 |  |
| 395 | `portfolio/services/schedule.py` | portfolio | code | 197 | Reviewed | 2026-12-28 |  |
| 396 | `portfolio/services/simulate.py` | portfolio | code | 136 | Reviewed | 2026-12-28 |  |
| 397 | `portfolio/services/sync.py` | portfolio | code | 595 | Reviewed | 2026-12-28 | R-PF-001, R-PF-008, R-PF-015, R-PF-017 |
| 398 | `portfolio/sim.py` | portfolio | code | 185 | Reviewed | 2026-12-28 |  |
| 399 | `portfolio/store/__init__.py` | portfolio | code | 1 | Reviewed | 2026-12-28 |  |
| 400 | `portfolio/store/replay.py` | portfolio | code | 110 | Reviewed | 2026-12-28 | R-PF-017 |
| 401 | `portfolio/store/sqlite.py` | portfolio | code | 336 | Reviewed | 2026-12-28 | R-PF-002, R-PF-014 |
| 402 | `portfolio/uv.lock` | portfolio | config | 1108 | Reviewed | 2026-12-29 |  |
| 403 | `risk/__init__.py` | risk | code | 1 | Reviewed | 2026-12-28 |  |
| 404 | `risk/__main__.py` | risk | code | 8 | Reviewed | 2026-12-28 |  |
| 405 | `risk/adapters/__init__.py` | risk | code | 3 | Reviewed | 2026-12-28 |  |
| 406 | `risk/adapters/marketdata.py` | risk | code | 105 | Reviewed | 2026-12-28 | R-RK-010, R-RK-012 |
| 407 | `risk/adapters/portfolio.py` | risk | code | 89 | Reviewed | 2026-12-28 | R-RK-002, R-RK-015 |
| 408 | `risk/adapters/strategies.py` | risk | code | 48 | Reviewed | 2026-12-28 | R-RK-001 |
| 409 | `risk/api.py` | risk | code | 114 | Reviewed | 2026-12-28 |  |
| 410 | `risk/cli.py` | risk | code | 359 | Reviewed | 2026-12-28 | R-RK-001, R-RK-004, R-RK-005, R-RK-011, R2-020 |
| 411 | `risk/core/__init__.py` | risk | code | 1 | Reviewed | 2026-12-28 |  |
| 412 | `risk/core/account.py` | risk | code | 530 | Reviewed | 2026-12-28 |  |
| 413 | `risk/core/checks.py` | risk | code | 328 | Reviewed | 2026-12-28 | R-RK-013, R2-021 |
| 414 | `risk/core/drawdown.py` | risk | code | 178 | Reviewed | 2026-12-28 | R-RK-010 |
| 415 | `risk/core/figures.py` | risk | code | 20 | Reviewed | 2026-12-28 | R-RK-006 |
| 416 | `risk/core/forced.py` | risk | code | 87 | Reviewed | 2026-12-28 |  |
| 417 | `risk/core/manager.py` | risk | code | 215 | Reviewed | 2026-12-28 |  |
| 418 | `risk/core/ports.py` | risk | code | 105 | Reviewed | 2026-12-28 | R2-019 |
| 419 | `risk/errors.py` | risk | code | 28 | Reviewed | 2026-12-28 |  |
| 420 | `risk/health.py` | risk | code | 129 | Reviewed | 2026-12-28 | R-RK-007, R-RK-009 |
| 421 | `risk/home.py` | risk | code | 164 | Reviewed | 2026-12-28 | R-RK-011 |
| 422 | `risk/pyproject.toml` | risk | config | 31 | Reviewed | 2026-12-28 |  |
| 423 | `risk/sample/health.json` | risk | config | 99 | Reviewed | 2026-12-28 | R-RK-014 |
| 424 | `risk/store/__init__.py` | risk | code | 1 | Reviewed | 2026-12-28 |  |
| 425 | `risk/store/sqlite.py` | risk | code | 410 | Reviewed | 2026-12-28 |  |
| 426 | `risk/uv.lock` | risk | config | 1108 | Reviewed | 2026-12-29 |  |
| 427 | `.dockerignore` | root | config | 29 | Reviewed | 2026-12-29 |  |
| 428 | `.env.example` | root | config | 17 | Reviewed | 2026-12-29 | R2-004 |
| 429 | `.gitattributes` | root | config | 1 | Reviewed | 2026-12-29 |  |
| 430 | `.gitignore` | root | config | 22 | Reviewed | 2026-12-29 | R2-003 |
| 431 | `CLAUDE.md` | root | doc | 128 | Reviewed | 2026-12-29 |  |
| 432 | `Dockerfile` | root | config | 21 | Reviewed | 2026-12-29 |  |
| 433 | `Dockerfile.live` | root | config | 43 | Reviewed | 2026-12-29 |  |
| 434 | `Dockerfile.market` | root | config | 32 | Reviewed | 2026-12-29 |  |
| 435 | `Dockerfile.portfolio` | root | config | 35 | Reviewed | 2026-12-29 |  |
| 436 | `LICENSE` | root | data | 21 | Reviewed | 2026-12-29 |  |
| 437 | `README.md` | root | doc | 291 | Reviewed | 2026-12-29 | R2-004, R2-014 |
| 438 | `docker-compose.staging.yml` | root | config | 17 | Reviewed | 2026-12-29 |  |
| 439 | `docker-compose.yml` | root | config | 17 | Reviewed | 2026-12-29 |  |
| 440 | `pyproject.toml` | root | config | 48 | Reviewed | 2026-12-29 | R2-008, R2-017 |
| 441 | `sonar-project.properties` | root | config | 13 | Reviewed | 2026-12-29 |  |
| 442 | `uv.lock` | root | config | 1117 | Reviewed | 2026-12-29 | R2-018 |
| 443 | `strategy_sdk/__init__.py` | strategy_sdk | code | 31 | Reviewed | 2026-12-28 |  |
| 444 | `strategy_sdk/__main__.py` | strategy_sdk | code | 7 | Reviewed | 2026-12-28 |  |
| 445 | `strategy_sdk/api.py` | strategy_sdk | code | 91 | Reviewed | 2026-12-28 |  |
| 446 | `strategy_sdk/cli.py` | strategy_sdk | code | 94 | Reviewed | 2026-12-28 | R-SDK-006, R-SDK-011 |
| 447 | `strategy_sdk/contract.py` | strategy_sdk | code | 91 | Reviewed | 2026-12-28 |  |
| 448 | `strategy_sdk/core/__init__.py` | strategy_sdk | code | 2 | Reviewed | 2026-12-28 |  |
| 449 | `strategy_sdk/core/checks.py` | strategy_sdk | code | 60 | Reviewed | 2026-12-28 |  |
| 450 | `strategy_sdk/core/context.py` | strategy_sdk | code | 264 | Reviewed | 2026-12-28 | R-SDK-004, R-SDK-007 |
| 451 | `strategy_sdk/core/errors.py` | strategy_sdk | code | 42 | Reviewed | 2026-12-28 |  |
| 452 | `strategy_sdk/core/fingerprint.py` | strategy_sdk | code | 50 | Reviewed | 2026-12-28 |  |
| 453 | `strategy_sdk/core/params.py` | strategy_sdk | code | 188 | Reviewed | 2026-12-28 | R-SDK-007 |
| 454 | `strategy_sdk/core/pipeline.py` | strategy_sdk | code | 361 | Reviewed | 2026-12-28 | R-SDK-007, R-SDK-008 |
| 455 | `strategy_sdk/core/ranking.py` | strategy_sdk | code | 117 | Reviewed | 2026-12-28 |  |
| 456 | `strategy_sdk/core/schedules.py` | strategy_sdk | code | 98 | Reviewed | 2026-12-28 |  |
| 457 | `strategy_sdk/core/scores.py` | strategy_sdk | code | 83 | Reviewed | 2026-12-28 | R-SDK-012 |
| 458 | `strategy_sdk/core/signals.py` | strategy_sdk | code | 98 | Reviewed | 2026-12-28 | R-SDK-007 |
| 459 | `strategy_sdk/core/state.py` | strategy_sdk | code | 118 | Reviewed | 2026-12-28 |  |
| 460 | `strategy_sdk/core/strategy.py` | strategy_sdk | code | 138 | Reviewed | 2026-12-28 |  |
| 461 | `strategy_sdk/core/trace.py` | strategy_sdk | code | 56 | Reviewed | 2026-12-28 |  |
| 462 | `strategy_sdk/core/types.py` | strategy_sdk | code | 271 | Reviewed | 2026-12-28 | R-SDK-007 |
| 463 | `strategy_sdk/core/universes.py` | strategy_sdk | code | 205 | Reviewed | 2026-12-28 | R-SDK-007 |
| 464 | `strategy_sdk/files.py` | strategy_sdk | code | 54 | Reviewed | 2026-12-28 |  |
| 465 | `strategy_sdk/health.py` | strategy_sdk | code | 156 | Reviewed | 2026-12-28 |  |
| 466 | `strategy_sdk/loader.py` | strategy_sdk | code | 303 | Reviewed | 2026-12-28 | R-SDK-002, R-SDK-005 |
| 467 | `strategy_sdk/pyproject.toml` | strategy_sdk | config | 28 | Reviewed | 2026-12-28 |  |
| 468 | `strategy_sdk/runner.py` | strategy_sdk | code | 44 | Reviewed | 2026-12-28 |  |
| 469 | `strategy_sdk/store.py` | strategy_sdk | code | 129 | Reviewed | 2026-12-28 | R-SDK-003 |
| 470 | `strategy_sdk/template.py` | strategy_sdk | code | 53 | Reviewed | 2026-12-28 | R-SDK-001 |
| 471 | `strategy_sdk/uv.lock` | strategy_sdk | config | 386 | Reviewed | 2026-12-29 |  |
| 472 | `tests/__init__.py` | tests | test | 0 | Reviewed | 2026-12-29 |  |
| 473 | `tests/cli_run.py` | tests | test | 42 | Reviewed | 2026-12-29 | R2-002 |
| 474 | `tests/netguard.py` | tests | test | 73 | Reviewed | 2026-12-29 | R2-001 |
| 475 | `tests/pids.py` | tests | test | 9 | Reviewed | 2026-12-29 | R2-010 |
| 476 | `tests/regression.py` | tests | test | 158 | Reviewed | 2026-12-29 | R2-009 |
| 477 | `tests/strategy_home.py` | tests | test | 47 | Reviewed | 2026-12-29 |  |
| 478 | `tests/test_one_place.py` | tests | test | 90 | Reviewed | 2026-12-29 | R2-011 |
| 479 | `tests/app/__init__.py` | tests/app | test | 0 | Reviewed | 2026-12-28 |  |
| 480 | `tests/app/conftest.py` | tests/app | test | 15 | Reviewed | 2026-12-28 |  |
| 481 | `tests/app/daily_helpers.py` | tests/app | test | 152 | Reviewed | 2026-12-29 |  |
| 482 | `tests/app/fixtures/old_overlays/simple.json` | tests/app | test | 127 | Reviewed | 2026-12-29 | R2-022 |
| 483 | `tests/app/fixtures/old_overlays/simple_keep30.json` | tests/app | test | 11 | Reviewed | 2026-12-29 | R2-022 |
| 484 | `tests/app/fixtures/old_overlays/simple_no_small.json` | tests/app | test | 19 | Reviewed | 2026-12-29 | R2-022 |
| 485 | `tests/app/live_helpers.py` | tests/app | test | 330 | Reviewed | 2026-12-29 |  |
| 486 | `tests/app/store_helpers.py` | tests/app | test | 122 | Reviewed | 2026-12-29 |  |
| 487 | `tests/app/test_boundary.py` | tests/app | test | 67 | Reviewed | 2026-12-28 |  |
| 488 | `tests/app/test_cli_contract.py` | tests/app | test | 71 | Reviewed | 2026-12-28 |  |
| 489 | `tests/app/test_conventions.py` | tests/app | test | 475 | Reviewed | 2026-12-28 | R-EN-005 |
| 490 | `tests/app/test_engine.py` | tests/app | test | 447 | Reviewed | 2026-12-28 | R-EN-016 |
| 491 | `tests/app/test_evaluate_stage.py` | tests/app | test | 247 | Reviewed | 2026-12-29 |  |
| 492 | `tests/app/test_health.py` | tests/app | test | 192 | Reviewed | 2026-12-28 |  |
| 493 | `tests/app/test_live_common.py` | tests/app | test | 355 | Reviewed | 2026-12-29 |  |
| 494 | `tests/app/test_live_guard.py` | tests/app | test | 149 | Reviewed | 2026-12-28 |  |
| 495 | `tests/app/test_live_market_port.py` | tests/app | test | 136 | Reviewed | 2026-12-29 |  |
| 496 | `tests/app/test_live_run.py` | tests/app | test | 896 | Reviewed | 2026-12-29 |  |
| 497 | `tests/app/test_live_run_stage.py` | tests/app | test | 534 | Reviewed | 2026-12-29 |  |
| 498 | `tests/app/test_live_session.py` | tests/app | test | 89 | Reviewed | 2026-12-29 |  |
| 499 | `tests/app/test_live_shadow.py` | tests/app | test | 273 | Reviewed | 2026-12-29 |  |
| 500 | `tests/app/test_live_surveillance.py` | tests/app | test | 130 | Reviewed | 2026-12-29 |  |
| 501 | `tests/app/test_netguard.py` | tests/app | test | 19 | Reviewed | 2026-12-28 |  |
| 502 | `tests/app/test_regression.py` | tests/app | test | 46 | Reviewed | 2026-12-28 |  |
| 503 | `tests/app/test_report_daily.py` | tests/app | test | 60 | Reviewed | 2026-12-28 |  |
| 504 | `tests/app/test_shared_files.py` | tests/app | test | 130 | Reviewed | 2026-12-28 |  |
| 505 | `tests/app/test_shared_market.py` | tests/app | test | 172 | Reviewed | 2026-12-29 |  |
| 506 | `tests/app/test_shared_record_nav.py` | tests/app | test | 71 | Reviewed | 2026-12-29 |  |
| 507 | `tests/app/test_stage_runner.py` | tests/app | test | 215 | Reviewed | 2026-12-29 |  |
| 508 | `tests/backtest/__init__.py` | tests/backtest | test | 0 | Reviewed | 2026-12-28 |  |
| 509 | `tests/backtest/conftest.py` | tests/backtest | test | 26 | Reviewed | 2026-12-28 |  |
| 510 | `tests/backtest/engine/__init__.py` | tests/backtest | test | 0 | Reviewed | 2026-12-28 |  |
| 511 | `tests/backtest/engine/golden.json` | tests/backtest | test | 1 | Reviewed | 2026-12-29 |  |
| 512 | `tests/backtest/engine/old_core.json` | tests/backtest | test | 1 | Reviewed | 2026-12-29 |  |
| 513 | `tests/backtest/engine/test_broker.py` | tests/backtest | test | 382 | Reviewed | 2026-12-28 |  |
| 514 | `tests/backtest/engine/test_clock.py` | tests/backtest | test | 165 | Reviewed | 2026-12-28 |  |
| 515 | `tests/backtest/engine/test_evaluator_parity.py` | tests/backtest | test | 37 | Reviewed | 2026-12-28 |  |
| 516 | `tests/backtest/engine/test_execution.py` | tests/backtest | test | 226 | Reviewed | 2026-12-28 |  |
| 517 | `tests/backtest/engine/test_feed.py` | tests/backtest | test | 161 | Reviewed | 2026-12-28 |  |
| 518 | `tests/backtest/engine/test_golden.py` | tests/backtest | test | 345 | Reviewed | 2026-12-28 |  |
| 519 | `tests/backtest/engine/test_holdout.py` | tests/backtest | test | 113 | Reviewed | 2026-12-28 |  |
| 520 | `tests/backtest/engine/test_ledger.py` | tests/backtest | test | 293 | Reviewed | 2026-12-28 |  |
| 521 | `tests/backtest/engine/test_report.py` | tests/backtest | test | 305 | Reviewed | 2026-12-28 |  |
| 522 | `tests/backtest/engine/test_risk_facts.py` | tests/backtest | test | 152 | Reviewed | 2026-12-28 |  |
| 523 | `tests/backtest/engine/test_risk_in_loop.py` | tests/backtest | test | 383 | Reviewed | 2026-12-28 |  |
| 524 | `tests/backtest/engine/test_runner.py` | tests/backtest | test | 893 | Reviewed | 2026-12-28 |  |
| 525 | `tests/backtest/engine/test_sdk_strategy.py` | tests/backtest | test | 167 | Reviewed | 2026-12-28 |  |
| 526 | `tests/backtest/engine/test_sim_pieces.py` | tests/backtest | test | 15 | Reviewed | 2026-12-28 |  |
| 527 | `tests/backtest/engine/test_view_portfolio.py` | tests/backtest | test | 100 | Reviewed | 2026-12-28 |  |
| 528 | `tests/backtest/fixtures/frozen/old_loader_pit.json` | tests/backtest | test | 642 | Reviewed | 2026-12-29 |  |
| 529 | `tests/backtest/helpers.py` | tests/backtest | test | 358 | Reviewed | 2026-12-28 |  |
| 530 | `tests/backtest/test_bench.py` | tests/backtest | test | 41 | Reviewed | 2026-12-28 |  |
| 531 | `tests/backtest/test_checks.py` | tests/backtest | test | 121 | Reviewed | 2026-12-28 |  |
| 532 | `tests/backtest/test_cli_contract.py` | tests/backtest | test | 64 | Reviewed | 2026-12-28 | R-BT-016 |
| 533 | `tests/backtest/test_compare_args.py` | tests/backtest | test | 27 | Reviewed | 2026-12-28 |  |
| 534 | `tests/backtest/test_config.py` | tests/backtest | test | 309 | Reviewed | 2026-12-28 |  |
| 535 | `tests/backtest/test_data.py` | tests/backtest | test | 161 | Reviewed | 2026-12-28 |  |
| 536 | `tests/backtest/test_diagnose.py` | tests/backtest | test | 111 | Reviewed | 2026-12-28 |  |
| 537 | `tests/backtest/test_health.py` | tests/backtest | test | 85 | Reviewed | 2026-12-28 |  |
| 538 | `tests/backtest/test_holdout_refusals.py` | tests/backtest | test | 90 | Reviewed | 2026-12-28 |  |
| 539 | `tests/backtest/test_marketdata_parity.py` | tests/backtest | test | 120 | Reviewed | 2026-12-28 |  |
| 540 | `tests/backtest/test_phase4.py` | tests/backtest | test | 78 | Reviewed | 2026-12-28 |  |
| 541 | `tests/backtest/test_pit.py` | tests/backtest | test | 92 | Reviewed | 2026-12-28 |  |
| 542 | `tests/backtest/test_surv_proxy.py` | tests/backtest | test | 64 | Reviewed | 2026-12-28 |  |
| 543 | `tests/backtest/test_xcheck.py` | tests/backtest | test | 118 | Reviewed | 2026-12-28 | R-BT-016 |
| 544 | `tests/evaluator/__init__.py` | tests/evaluator | test | 0 | Reviewed | 2026-12-28 |  |
| 545 | `tests/evaluator/conftest.py` | tests/evaluator | test | 3 | Reviewed | 2026-12-28 |  |
| 546 | `tests/evaluator/test_boundary.py` | tests/evaluator | test | 46 | Reviewed | 2026-12-28 |  |
| 547 | `tests/evaluator/test_config.py` | tests/evaluator | test | 68 | Reviewed | 2026-12-28 | R-EV-003 |
| 548 | `tests/evaluator/test_health.py` | tests/evaluator | test | 48 | Reviewed | 2026-12-28 |  |
| 549 | `tests/evaluator/test_metrics.py` | tests/evaluator | test | 218 | Reviewed | 2026-12-29 |  |
| 550 | `tests/evaluator/test_overfitting.py` | tests/evaluator | test | 195 | Reviewed | 2026-12-28 | R-EV-018 |
| 551 | `tests/evaluator/test_stats.py` | tests/evaluator | test | 296 | Reviewed | 2026-12-29 | R-EV-002 |
| 552 | `tests/evaluator/test_tax.py` | tests/evaluator | test | 183 | Reviewed | 2026-12-28 |  |
| 553 | `tests/evaluator/test_verdict.py` | tests/evaluator | test | 151 | Reviewed | 2026-12-28 | R-EV-001 |
| 554 | `tests/examples/__init__.py` | tests/examples | test | 0 | Reviewed | 2026-12-28 |  |
| 555 | `tests/examples/conftest.py` | tests/examples | test | 3 | Reviewed | 2026-12-28 |  |
| 556 | `tests/examples/coverage.ini` | tests/examples | test | 12 | Reviewed | 2026-12-28 |  |
| 557 | `tests/examples/daily_bench.py` | tests/examples | test | 299 | Reviewed | 2026-12-28 |  |
| 558 | `tests/examples/test_daily_bench.py` | tests/examples | test | 107 | Reviewed | 2026-12-28 |  |
| 559 | `tests/examples/test_live_vs_backtest_port.py` | tests/examples | test | 68 | Reviewed | 2026-12-28 | R-EX-001 |
| 560 | `tests/examples/test_momentum_rotation.py` | tests/examples | test | 237 | Reviewed | 2026-12-28 | R-EX-005 |
| 561 | `tests/examples/test_sample_week.py` | tests/examples | test | 102 | Reviewed | 2026-12-28 |  |
| 562 | `tests/health/__init__.py` | tests/health | test | 0 | Reviewed | 2026-12-28 |  |
| 563 | `tests/health/conftest.py` | tests/health | test | 3 | Reviewed | 2026-12-28 |  |
| 564 | `tests/health/fakes.py` | tests/health | test | 50 | Reviewed | 2026-12-28 |  |
| 565 | `tests/health/test_boundary.py` | tests/health | test | 28 | Reviewed | 2026-12-28 |  |
| 566 | `tests/health/test_cli.py` | tests/health | test | 57 | Reviewed | 2026-12-28 |  |
| 567 | `tests/health/test_cli_contract.py` | tests/health | test | 31 | Reviewed | 2026-12-28 |  |
| 568 | `tests/health/test_config.py` | tests/health | test | 53 | Reviewed | 2026-12-28 | R-HL-002 |
| 569 | `tests/health/test_disk.py` | tests/health | test | 16 | Reviewed | 2026-12-28 |  |
| 570 | `tests/health/test_model.py` | tests/health | test | 79 | Reviewed | 2026-12-28 |  |
| 571 | `tests/health/test_process.py` | tests/health | test | 64 | Reviewed | 2026-12-28 | R-HL-001 |
| 572 | `tests/health/test_serve.py` | tests/health | test | 184 | Reviewed | 2026-12-28 |  |
| 573 | `tests/health/test_verdict.py` | tests/health | test | 72 | Reviewed | 2026-12-28 |  |
| 574 | `tests/hpo/__init__.py` | tests/hpo | test | 0 | Reviewed | 2026-12-28 |  |
| 575 | `tests/hpo/conftest.py` | tests/hpo | test | 26 | Reviewed | 2026-12-29 |  |
| 576 | `tests/hpo/fakes.py` | tests/hpo | test | 132 | Reviewed | 2026-12-29 |  |
| 577 | `tests/hpo/test_boundary.py` | tests/hpo | test | 61 | Reviewed | 2026-12-29 |  |
| 578 | `tests/hpo/test_cli.py` | tests/hpo | test | 789 | Reviewed | 2026-12-29 | R2-023 |
| 579 | `tests/hpo/test_cli_contract.py` | tests/hpo | test | 31 | Reviewed | 2026-12-28 |  |
| 580 | `tests/hpo/test_engines.py` | tests/hpo | test | 58 | Reviewed | 2026-12-29 |  |
| 581 | `tests/hpo/test_fileio_contract.py` | tests/hpo | test | 692 | Reviewed | 2026-12-29 |  |
| 582 | `tests/hpo/test_health.py` | tests/hpo | test | 86 | Reviewed | 2026-12-29 |  |
| 583 | `tests/hpo/test_objectives.py` | tests/hpo | test | 111 | Reviewed | 2026-12-29 |  |
| 584 | `tests/hpo/test_report.py` | tests/hpo | test | 384 | Reviewed | 2026-12-29 |  |
| 585 | `tests/hpo/test_runner.py` | tests/hpo | test | 729 | Reviewed | 2026-12-29 |  |
| 586 | `tests/hpo/test_sampler.py` | tests/hpo | test | 328 | Reviewed | 2026-12-29 |  |
| 587 | `tests/hpo/test_space.py` | tests/hpo | test | 259 | Reviewed | 2026-12-29 |  |
| 588 | `tests/hpo/test_store.py` | tests/hpo | test | 373 | Reviewed | 2026-12-29 |  |
| 589 | `tests/hpo/test_study.py` | tests/hpo | test | 166 | Reviewed | 2026-12-29 |  |
| 590 | `tests/hpo/test_swing_adapter.py` | tests/hpo | test | 578 | Reviewed | 2026-12-29 | R2-024 |
| 591 | `tests/hpo/test_tries.py` | tests/hpo | test | 308 | Reviewed | 2026-12-29 |  |
| 592 | `tests/marketdata/__init__.py` | tests/marketdata | test | 0 | Reviewed | 2026-12-28 |  |
| 593 | `tests/marketdata/conftest.py` | tests/marketdata | test | 4 | Reviewed | 2026-12-28 | R-MDT-003 |
| 594 | `tests/marketdata/contract.py` | tests/marketdata | test | 135 | Reviewed | 2026-12-28 | R-MDT-016 |
| 595 | `tests/marketdata/fakes.py` | tests/marketdata | test | 325 | Reviewed | 2026-12-28 |  |
| 596 | `tests/marketdata/fixtures/frozen/old_adjuster.json` | tests/marketdata | test | 1 | Reviewed | 2026-12-29 | R-MDT-009 |
| 597 | `tests/marketdata/fixtures/frozen/old_links.json` | tests/marketdata | test | 1 | Reviewed | 2026-12-29 | R-MDT-009 |
| 598 | `tests/marketdata/fixtures/frozen/old_live_buckets.json` | tests/marketdata | test | 1 | Reviewed | 2026-12-29 | R-MDT-009 |
| 599 | `tests/marketdata/fixtures/frozen/old_pit_membership.json` | tests/marketdata | test | 1 | Reviewed | 2026-12-29 | R-MDT-009 |
| 600 | `tests/marketdata/fixtures/frozen/old_tri_csv.json` | tests/marketdata | test | 1 | Reviewed | 2026-12-29 | R-MDT-009 |
| 601 | `tests/marketdata/fixtures/frozen/old_validator.json` | tests/marketdata | test | 1 | Reviewed | 2026-12-28 | R-MDT-009 |
| 602 | `tests/marketdata/fixtures/niftyindices/NIFTY50_TRI_2023-12-20_2024-01-12.csv` | tests/marketdata | test | 18 | Reviewed | 2026-12-29 |  |
| 603 | `tests/marketdata/fixtures/niftyindices/tri_answer.json` | tests/marketdata | test | 1 | Reviewed | 2026-12-29 |  |
| 604 | `tests/marketdata/fixtures/nse/BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv` | tests/marketdata | test | 8 | Reviewed | 2026-12-29 |  |
| 605 | `tests/marketdata/fixtures/nse/EQUITY_L.csv` | tests/marketdata | test | 5 | Reviewed | 2026-12-29 |  |
| 606 | `tests/marketdata/fixtures/nse/MCAP08072024.csv` | tests/marketdata | test | 5 | Reviewed | 2026-12-29 |  |
| 607 | `tests/marketdata/fixtures/nse/cm05JUL2024bhav.csv` | tests/marketdata | test | 8 | Reviewed | 2026-12-29 |  |
| 608 | `tests/marketdata/fixtures/nse/cm17SEP2007bhav.csv` | tests/marketdata | test | 3 | Reviewed | 2026-12-29 |  |
| 609 | `tests/marketdata/fixtures/nse/corporate_actions.json` | tests/marketdata | test | 8 | Reviewed | 2026-12-29 |  |
| 610 | `tests/marketdata/fixtures/nse/daily_reports.json` | tests/marketdata | test | 5 | Reviewed | 2026-12-29 |  |
| 611 | `tests/marketdata/fixtures/nse/holiday_master_2020.json` | tests/marketdata | test | 5 | Reviewed | 2026-12-28 |  |
| 612 | `tests/marketdata/fixtures/nse/ind_close_all_08072024.csv` | tests/marketdata | test | 4 | Reviewed | 2026-12-29 |  |
| 613 | `tests/marketdata/fixtures/nse/reportASM.csv` | tests/marketdata | test | 4 | Reviewed | 2026-12-29 |  |
| 614 | `tests/marketdata/fixtures/nse/reportGSM.csv` | tests/marketdata | test | 2 | Reviewed | 2026-12-28 |  |
| 615 | `tests/marketdata/fixtures/nse/sec_list.csv` | tests/marketdata | test | 4 | Reviewed | 2026-12-28 |  |
| 616 | `tests/marketdata/fixtures/nse/series_change.csv` | tests/marketdata | test | 4 | Reviewed | 2026-12-29 |  |
| 617 | `tests/marketdata/fixtures/nse/split_days.csv` | tests/marketdata | test | 93 | Reviewed | 2026-12-29 |  |
| 618 | `tests/marketdata/fixtures/nse/symbolchange.csv` | tests/marketdata | test | 9 | Reviewed | 2026-12-29 |  |
| 619 | `tests/marketdata/fixtures/smartapi/OpenAPIScripMaster.json` | tests/marketdata | test | 12 | Reviewed | 2026-12-29 |  |
| 620 | `tests/marketdata/fixtures/smartapi/candles_sbin_2024-01.json` | tests/marketdata | test | 5 | Reviewed | 2026-12-29 |  |
| 621 | `tests/marketdata/fixtures/smartapi/login.json` | tests/marketdata | test | 1 | Reviewed | 2026-12-29 |  |
| 622 | `tests/marketdata/nse_fakes.py` | tests/marketdata | test | 68 | Reviewed | 2026-12-28 |  |
| 623 | `tests/marketdata/test_adjust.py` | tests/marketdata | test | 393 | Reviewed | 2026-12-28 | R-MDT-007, R-MDT-009 |
| 624 | `tests/marketdata/test_agreement.py` | tests/marketdata | test | 54 | Reviewed | 2026-12-28 |  |
| 625 | `tests/marketdata/test_api.py` | tests/marketdata | test | 439 | Reviewed | 2026-12-28 | R-MDT-004, R-MDT-008 |
| 626 | `tests/marketdata/test_api_sessions.py` | tests/marketdata | test | 159 | Reviewed | 2026-12-28 |  |
| 627 | `tests/marketdata/test_backfill.py` | tests/marketdata | test | 220 | Reviewed | 2026-12-28 | R-MDT-014 |
| 628 | `tests/marketdata/test_backfill_holes.py` | tests/marketdata | test | 147 | Reviewed | 2026-12-28 |  |
| 629 | `tests/marketdata/test_backfill_marks.py` | tests/marketdata | test | 111 | Reviewed | 2026-12-28 |  |
| 630 | `tests/marketdata/test_backfill_missing.py` | tests/marketdata | test | 203 | Reviewed | 2026-12-28 | R-MDT-014 |
| 631 | `tests/marketdata/test_backfill_nodata.py` | tests/marketdata | test | 112 | Reviewed | 2026-12-28 |  |
| 632 | `tests/marketdata/test_boundary.py` | tests/marketdata | test | 61 | Reviewed | 2026-12-28 | R-MDT-005, R-MDT-006 |
| 633 | `tests/marketdata/test_calendar.py` | tests/marketdata | test | 162 | Reviewed | 2026-12-28 | R-MDT-012 |
| 634 | `tests/marketdata/test_cli.py` | tests/marketdata | test | 381 | Reviewed | 2026-12-28 |  |
| 635 | `tests/marketdata/test_cli_log.py` | tests/marketdata | test | 272 | Reviewed | 2026-12-28 | R-MDT-015 |
| 636 | `tests/marketdata/test_cli_maintenance.py` | tests/marketdata | test | 105 | Reviewed | 2026-12-28 |  |
| 637 | `tests/marketdata/test_compare.py` | tests/marketdata | test | 928 | Reviewed | 2026-12-28 |  |
| 638 | `tests/marketdata/test_contracts.py` | tests/marketdata | test | 420 | Reviewed | 2026-12-28 | R-MDT-002, R-MDT-003 |
| 639 | `tests/marketdata/test_credentials.py` | tests/marketdata | test | 75 | Reviewed | 2026-12-28 | R-MDT-013 |
| 640 | `tests/marketdata/test_derivatives_ready.py` | tests/marketdata | test | 103 | Reviewed | 2026-12-28 | R-MDT-002, R-MDT-003 |
| 641 | `tests/marketdata/test_factors.py` | tests/marketdata | test | 71 | Reviewed | 2026-12-28 |  |
| 642 | `tests/marketdata/test_files.py` | tests/marketdata | test | 35 | Reviewed | 2026-12-28 |  |
| 643 | `tests/marketdata/test_health.py` | tests/marketdata | test | 96 | Reviewed | 2026-12-28 |  |
| 644 | `tests/marketdata/test_http.py` | tests/marketdata | test | 292 | Reviewed | 2026-12-29 |  |
| 645 | `tests/marketdata/test_links.py` | tests/marketdata | test | 100 | Reviewed | 2026-12-28 | R-MDT-009 |
| 646 | `tests/marketdata/test_lock.py` | tests/marketdata | test | 225 | Reviewed | 2026-12-28 |  |
| 647 | `tests/marketdata/test_mail.py` | tests/marketdata | test | 93 | Reviewed | 2026-12-28 |  |
| 648 | `tests/marketdata/test_main.py` | tests/marketdata | test | 17 | Reviewed | 2026-12-28 |  |
| 649 | `tests/marketdata/test_market_events.py` | tests/marketdata | test | 434 | Reviewed | 2026-12-28 | R-MDT-001, R-MDT-011 |
| 650 | `tests/marketdata/test_models.py` | tests/marketdata | test | 132 | Reviewed | 2026-12-28 | R-MDT-017 |
| 651 | `tests/marketdata/test_names.py` | tests/marketdata | test | 58 | Reviewed | 2026-12-28 |  |
| 652 | `tests/marketdata/test_newest_day_funds.py` | tests/marketdata | test | 138 | Reviewed | 2026-12-29 |  |
| 653 | `tests/marketdata/test_niftyindices.py` | tests/marketdata | test | 191 | Reviewed | 2026-12-28 | R-MDT-009 |
| 654 | `tests/marketdata/test_nse_files.py` | tests/marketdata | test | 179 | Reviewed | 2026-12-29 |  |
| 655 | `tests/marketdata/test_nse_files_edges.py` | tests/marketdata | test | 174 | Reviewed | 2026-12-29 |  |
| 656 | `tests/marketdata/test_nse_site.py` | tests/marketdata | test | 347 | Reviewed | 2026-12-29 |  |
| 657 | `tests/marketdata/test_ratelimit.py` | tests/marketdata | test | 197 | Reviewed | 2026-12-29 |  |
| 658 | `tests/marketdata/test_routing.py` | tests/marketdata | test | 474 | Reviewed | 2026-12-29 |  |
| 659 | `tests/marketdata/test_schedule.py` | tests/marketdata | test | 122 | Reviewed | 2026-12-29 |  |
| 660 | `tests/marketdata/test_smartapi.py` | tests/marketdata | test | 456 | Reviewed | 2026-12-29 |  |
| 661 | `tests/marketdata/test_store.py` | tests/marketdata | test | 1121 | Reviewed | 2026-12-29 | R-MDT-010 |
| 662 | `tests/marketdata/test_store_reads.py` | tests/marketdata | test | 124 | Reviewed | 2026-12-28 |  |
| 663 | `tests/marketdata/test_surveillance_lists.py` | tests/marketdata | test | 23 | Reviewed | 2026-12-28 |  |
| 664 | `tests/marketdata/test_symbol_changes.py` | tests/marketdata | test | 419 | Reviewed | 2026-12-29 |  |
| 665 | `tests/marketdata/test_universe.py` | tests/marketdata | test | 475 | Reviewed | 2026-12-28 | R-MDT-009 |
| 666 | `tests/marketdata/test_update.py` | tests/marketdata | test | 521 | Reviewed | 2026-12-29 | R-MDT-010 |
| 667 | `tests/marketdata/test_update_catchup.py` | tests/marketdata | test | 448 | Reviewed | 2026-12-29 |  |
| 668 | `tests/marketdata/test_update_refusals.py` | tests/marketdata | test | 101 | Reviewed | 2026-12-29 |  |
| 669 | `tests/marketdata/test_validate.py` | tests/marketdata | test | 330 | Reviewed | 2026-12-28 | R-MDT-009 |
| 670 | `tests/marketdata/test_yahoo.py` | tests/marketdata | test | 387 | Reviewed | 2026-12-29 |  |
| 671 | `tests/news/__init__.py` | tests/news | test | 0 | Reviewed | 2026-12-28 |  |
| 672 | `tests/news/conftest.py` | tests/news | test | 3 | Reviewed | 2026-12-28 |  |
| 673 | `tests/news/test_boundary.py` | tests/news | test | 29 | Reviewed | 2026-12-28 | R-MDT-019 |
| 674 | `tests/news/test_cli_contract.py` | tests/news | test | 47 | Reviewed | 2026-12-28 |  |
| 675 | `tests/news/test_health.py` | tests/news | test | 38 | Reviewed | 2026-12-28 |  |
| 676 | `tests/news/test_judge.py` | tests/news | test | 68 | Reviewed | 2026-12-28 | R-MDT-018 |
| 677 | `tests/news/test_sources.py` | tests/news | test | 146 | Reviewed | 2026-12-28 |  |
| 678 | `tests/portfolio/__init__.py` | tests/portfolio | test | 1 | Reviewed | 2026-12-28 |  |
| 679 | `tests/portfolio/conftest.py` | tests/portfolio | test | 3 | Reviewed | 2026-12-28 |  |
| 680 | `tests/portfolio/costs_fixture.py` | tests/portfolio | test | 8 | Reviewed | 2026-12-28 |  |
| 681 | `tests/portfolio/test_adapters.py` | tests/portfolio | test | 222 | Reviewed | 2026-12-29 |  |
| 682 | `tests/portfolio/test_angelone.py` | tests/portfolio | test | 193 | Reviewed | 2026-12-28 |  |
| 683 | `tests/portfolio/test_api.py` | tests/portfolio | test | 126 | Reviewed | 2026-12-29 |  |
| 684 | `tests/portfolio/test_book.py` | tests/portfolio | test | 229 | Reviewed | 2026-12-29 |  |
| 685 | `tests/portfolio/test_book_random.py` | tests/portfolio | test | 51 | Reviewed | 2026-12-28 |  |
| 686 | `tests/portfolio/test_boundary.py` | tests/portfolio | test | 94 | Reviewed | 2026-12-28 |  |
| 687 | `tests/portfolio/test_cli_contract.py` | tests/portfolio | test | 388 | Reviewed | 2026-12-29 |  |
| 688 | `tests/portfolio/test_config.py` | tests/portfolio | test | 112 | Reviewed | 2026-12-29 |  |
| 689 | `tests/portfolio/test_cost_model.py` | tests/portfolio | test | 76 | Reviewed | 2026-12-28 |  |
| 690 | `tests/portfolio/test_demerger.py` | tests/portfolio | test | 78 | Reviewed | 2026-12-29 |  |
| 691 | `tests/portfolio/test_events.py` | tests/portfolio | test | 109 | Reviewed | 2026-12-28 |  |
| 692 | `tests/portfolio/test_exports.py` | tests/portfolio | test | 58 | Reviewed | 2026-12-29 |  |
| 693 | `tests/portfolio/test_fills.py` | tests/portfolio | test | 71 | Reviewed | 2026-12-29 |  |
| 694 | `tests/portfolio/test_go_live.py` | tests/portfolio | test | 57 | Reviewed | 2026-12-29 |  |
| 695 | `tests/portfolio/test_health.py` | tests/portfolio | test | 112 | Reviewed | 2026-12-29 |  |
| 696 | `tests/portfolio/test_inputs.py` | tests/portfolio | test | 170 | Reviewed | 2026-12-29 |  |
| 697 | `tests/portfolio/test_instruments.py` | tests/portfolio | test | 332 | Reviewed | 2026-12-29 |  |
| 698 | `tests/portfolio/test_lots.py` | tests/portfolio | test | 112 | Reviewed | 2026-12-29 |  |
| 699 | `tests/portfolio/test_mailer.py` | tests/portfolio | test | 70 | Reviewed | 2026-12-29 |  |
| 700 | `tests/portfolio/test_probe.py` | tests/portfolio | test | 94 | Reviewed | 2026-12-29 |  |
| 701 | `tests/portfolio/test_qa_findings.py` | tests/portfolio | test | 571 | Reviewed | 2026-12-29 |  |
| 702 | `tests/portfolio/test_reconcile.py` | tests/portfolio | test | 187 | Reviewed | 2026-12-28 | R-PF-001 |
| 703 | `tests/portfolio/test_routing.py` | tests/portfolio | test | 157 | Reviewed | 2026-12-29 |  |
| 704 | `tests/portfolio/test_schedule.py` | tests/portfolio | test | 153 | Reviewed | 2026-12-29 |  |
| 705 | `tests/portfolio/test_simulate.py` | tests/portfolio | test | 95 | Reviewed | 2026-12-29 |  |
| 706 | `tests/portfolio/test_store_sqlite.py` | tests/portfolio | test | 280 | Reviewed | 2026-12-28 | R-PF-002 |
| 707 | `tests/portfolio/test_sync.py` | tests/portfolio | test | 546 | Reviewed | 2026-12-29 |  |
| 708 | `tests/portfolio/test_valuation.py` | tests/portfolio | test | 45 | Reviewed | 2026-12-29 |  |
| 709 | `tests/portfolio/test_view.py` | tests/portfolio | test | 96 | Reviewed | 2026-12-29 |  |
| 710 | `tests/portfolio_e2e/__init__.py` | tests/portfolio_e2e | test | 1 | Reviewed | 2026-12-28 |  |
| 711 | `tests/portfolio_e2e/__main__.py` | tests/portfolio_e2e | test | 122 | Reviewed | 2026-12-28 |  |
| 712 | `tests/portfolio_e2e/bench.py` | tests/portfolio_e2e | test | 335 | Reviewed | 2026-12-28 |  |
| 713 | `tests/portfolio_e2e/corporate.py` | tests/portfolio_e2e | test | 206 | Reviewed | 2026-12-28 | R-PF-017 |
| 714 | `tests/portfolio_e2e/later.py` | tests/portfolio_e2e | test | 61 | Reviewed | 2026-12-28 | R-PF-017 |
| 715 | `tests/portfolio_e2e/scenarios.py` | tests/portfolio_e2e | test | 478 | Reviewed | 2026-12-28 | R-PF-018 |
| 716 | `tests/risk/__init__.py` | tests/risk | test | 1 | Reviewed | 2026-12-28 |  |
| 717 | `tests/risk/conftest.py` | tests/risk | test | 3 | Reviewed | 2026-12-28 |  |
| 718 | `tests/risk/factory.py` | tests/risk | test | 87 | Reviewed | 2026-12-28 | R-RK-014 |
| 719 | `tests/risk/homes.py` | tests/risk | test | 77 | Reviewed | 2026-12-28 | R-RK-014 |
| 720 | `tests/risk/test_account.py` | tests/risk | test | 420 | Reviewed | 2026-12-29 |  |
| 721 | `tests/risk/test_adapters.py` | tests/risk | test | 228 | Reviewed | 2026-12-29 |  |
| 722 | `tests/risk/test_api.py` | tests/risk | test | 88 | Reviewed | 2026-12-28 |  |
| 723 | `tests/risk/test_boundary.py` | tests/risk | test | 90 | Reviewed | 2026-12-28 | R-RK-002 |
| 724 | `tests/risk/test_checks.py` | tests/risk | test | 252 | Reviewed | 2026-12-28 |  |
| 725 | `tests/risk/test_cli.py` | tests/risk | test | 338 | Reviewed | 2026-12-29 |  |
| 726 | `tests/risk/test_cli_contract.py` | tests/risk | test | 62 | Reviewed | 2026-12-28 |  |
| 727 | `tests/risk/test_code_lock.py` | tests/risk | test | 145 | Reviewed | 2026-12-29 |  |
| 728 | `tests/risk/test_drawdown.py` | tests/risk | test | 354 | Reviewed | 2026-12-29 |  |
| 729 | `tests/risk/test_figures.py` | tests/risk | test | 29 | Reviewed | 2026-12-28 | R-RK-014 |
| 730 | `tests/risk/test_forced.py` | tests/risk | test | 265 | Reviewed | 2026-12-29 |  |
| 731 | `tests/risk/test_health.py` | tests/risk | test | 97 | Reviewed | 2026-12-28 |  |
| 732 | `tests/risk/test_manager.py` | tests/risk | test | 147 | Reviewed | 2026-12-29 |  |
| 733 | `tests/risk/test_store.py` | tests/risk | test | 576 | Reviewed | 2026-12-29 |  |
| 734 | `tests/strategy_sdk/__init__.py` | tests/strategy_sdk | test | 0 | Reviewed | 2026-12-28 | R-SDK-011 |
| 735 | `tests/strategy_sdk/conftest.py` | tests/strategy_sdk | test | 3 | Reviewed | 2026-12-29 |  |
| 736 | `tests/strategy_sdk/helpers.py` | tests/strategy_sdk | test | 122 | Reviewed | 2026-12-29 |  |
| 737 | `tests/strategy_sdk/test_blocks.py` | tests/strategy_sdk | test | 478 | Reviewed | 2026-12-29 |  |
| 738 | `tests/strategy_sdk/test_boundary.py` | tests/strategy_sdk | test | 48 | Reviewed | 2026-12-29 |  |
| 739 | `tests/strategy_sdk/test_contract.py` | tests/strategy_sdk | test | 63 | Reviewed | 2026-12-28 |  |
| 740 | `tests/strategy_sdk/test_hardening.py` | tests/strategy_sdk | test | 284 | Reviewed | 2026-12-29 |  |
| 741 | `tests/strategy_sdk/test_health.py` | tests/strategy_sdk | test | 85 | Reviewed | 2026-12-29 |  |
| 742 | `tests/strategy_sdk/test_loader.py` | tests/strategy_sdk | test | 436 | Reviewed | 2026-12-29 |  |
| 743 | `tests/strategy_sdk/test_params.py` | tests/strategy_sdk | test | 90 | Reviewed | 2026-12-29 |  |
| 744 | `tests/strategy_sdk/test_pipeline.py` | tests/strategy_sdk | test | 734 | Reviewed | 2026-12-29 |  |
| 745 | `tests/strategy_sdk/test_runner.py` | tests/strategy_sdk | test | 82 | Reviewed | 2026-12-29 |  |
| 746 | `tests/strategy_sdk/test_state_context.py` | tests/strategy_sdk | test | 131 | Reviewed | 2026-12-29 |  |
| 747 | `tests/strategy_sdk/test_store.py` | tests/strategy_sdk | test | 139 | Reviewed | 2026-12-29 |  |
| 748 | `tests/strategy_sdk/test_strategy.py` | tests/strategy_sdk | test | 68 | Reviewed | 2026-12-29 |  |
| 749 | `tests/strategy_sdk/test_types.py` | tests/strategy_sdk | test | 44 | Reviewed | 2026-12-29 |  |
| 750 | `tests/campaign/README.md` | tests/campaign | test | 12 | Reviewed | 2026-12-29 |  |
| 751 | `tests/campaign/__init__.py` | tests/campaign | test | 1 | Reviewed | 2026-12-29 |  |
| 752 | `tests/campaign/__main__.py` | tests/campaign | test | 137 | Reviewed | 2026-12-29 | R2-027, R2-028, R2-029 |
| 753 | `tests/campaign/bench.py` | tests/campaign | test | 369 | Reviewed | 2026-12-29 | R2-025, R2-026, R2-030 |
| 754 | `tests/campaign/progress.md` | tests/campaign | test | 755 | Reviewed | 2026-12-29 |  |
| 755 | `tests/campaign/suite_001/__init__.py` | tests/campaign | test | 13 | Reviewed | 2026-12-29 |  |
| 756 | `tests/campaign/suite_001/backtest.py` | tests/campaign | test | 1994 | Reviewed | 2026-12-29 |  |
| 757 | `tests/campaign/suite_001/engine.py` | tests/campaign | test | 2123 | Reviewed | 2026-12-29 |  |
| 758 | `tests/campaign/suite_001/evaluator.py` | tests/campaign | test | 905 | Reviewed | 2026-12-29 |  |
| 759 | `tests/campaign/suite_001/hpo_sdk.py` | tests/campaign | test | 2397 | Reviewed | 2026-12-29 |  |
| 760 | `tests/campaign/suite_001/marketdata.py` | tests/campaign | test | 2049 | Reviewed | 2026-12-29 |  |
| 761 | `tests/campaign/suite_001/marketdata_data.py` | tests/campaign | test | 1202 | Reviewed | 2026-12-29 |  |
| 762 | `tests/campaign/suite_001/portfolio.py` | tests/campaign | test | 1794 | Reviewed | 2026-12-29 |  |
| 763 | `tests/campaign/suite_001/risk.py` | tests/campaign | test | 1490 | Reviewed | 2026-12-29 |  |
| 764 | `tests/campaign/suite_001/system.py` | tests/campaign | test | 29 | Reviewed | 2026-12-29 |  |
