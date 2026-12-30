# Evaluator: user guide

What the Evaluator works out, where its settings are, and how to check it. How it is built is in [architecture.md](architecture.md).

## 1. What it does

`evaluator/` owns every figure and verdict of a strategy's results, live or backtest (Deba, 28 Dec 2026):

- the statistics: returns, risk, risk-adjusted ratios, drawdowns, the benchmark comparison, trade and rule figures;
- the rolling windows and the pass rule (a strategy passes when it beats the taxed benchmark in enough windows and on the holdout);
- the one capital-gains tax rule, for the live weekly estimate and the backtest's post-tax curve alike;
- the four overfitting checks that gate an HPO study's best try.

Other layers ask it through `evaluator.api` and it answers. It reads only its own settings and asks the portfolio (`portfolio.api`)
for the lot facts: the FIFO pieces of a fill list, the 12-month holding rule and the delivery STT rate. It writes no file: the Engine
writes the weekly stats and tax files in ENGINE_HOME, the backtest its report, HPO its study report.

| Who asks | For what |
|---|---|
| The Engine's evaluate stage (`python -m app evaluate`) | the weekly statistics and the tax estimate, on the week's last trading session |
| The backtest (`python -m backtest.run`, `backtest.xcheck`) | the run's metrics, its tax by year, the post-tax curve, the windows, the verdict |
| HPO (`python -m hpo`) | the four overfitting checks on the study's best try |

The holdout's lock stays the backtest's (`backtest/holdout.json`); the search, the try ledger and its caps stay HPO's.

## 2. Install

On Beast, in cmd, in the repository folder:

```
uv sync --frozen --project evaluator
```

The Engine, the backtest and HPO import it in their own environments; this environment is for its tests and its health command.

## 3. Settings

One file, [evaluator/config.json](../../evaluator/config.json), with four blocks:

| Block | Holds |
|---|---|
| `evaluator` | `benchmark` (the market data store's index name: its total return index is what the live stats and the backtest compare against), `riskFreeRatePct` (an annual fraction, 0.055 for 5.5%), `tradingDaysPerYear` (at most 366), `minObs` (a window with fewer sessions is flagged `LOW_SAMPLE`), `bearRegime` |
| `tax` | `schedule`: dated rows, each in force from its `from` date (rates by sale date, the exemption and cess of the row in force at the financial year's end); the last row is today's rates. `confirmed`: false marks every backtest report a draft |
| `pass` | `windowYears`, `stepYears`, `windowPassShare` |
| `overfitting` | `pboMax`, `deflatedSharpeMin`, `retentionMin`, `plateauMin` |

To change a value for your machine only, put a JSON file with the blocks to replace outside the repository and point
`EVALUATOR_CONFIG` at it. A block in the overlay replaces the packaged block whole; an unknown block is refused by name. Changing any
value changes the backtest's config hash and an HPO study's fingerprint, so a study will not resume across the change.

## 4. The tax rule

The taxed gain of each sale is its net P&L with the securities transaction tax of both sides added back: the law allows STT as no
cost of a capital gain (section 48). Within a financial year, short-term losses offset long-term gains, long-term losses offset
nothing, and the long-term exemption applies once. It is an estimate, not tax advice: surcharge, loss carry-forward, the 2018
grandfathering, dividend income tax and indexation are not modelled.

## 5. Commands

```
uv run --project evaluator python -m evaluator check
uv run --project evaluator python -m evaluator health
uv run --project evaluator python -m evaluator health --dry-run
```

- `check`: loads and checks the settings (with any overlay) and prints them; exit 1 names the first bad value.
- `health`: ready when the settings check and the portfolio answers its lot facts. `--dry-run` also works out the fixed sample's tax
  and CAGR (`evaluator/sample/health.json`) and compares them with the values worked by hand. `--json` and `--ci` as every layer.

## 6. Tests

```
uv run --project evaluator pytest -c evaluator/pyproject.toml tests/evaluator
```
