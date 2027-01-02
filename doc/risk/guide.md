# Risk manager: user guide

The risk manager sits between every strategy and the orders. Each day it checks every order a strategy wants against the limits
you wrote in `account.json`, approves it, cuts it down or refuses it, and adds sell orders of its own when the account breaks a
limit (a stock on a surveillance list, too much invested after a drawdown). You place the orders by hand, as before. This guide is
for running it on Beast; how it is built is in [architecture.md](architecture.md), and why in the [decision records](adr/).
Strategies are written on the Strategy SDK ([../strategy_sdk/guide.md](../strategy_sdk/guide.md)); the sample, momentum_rotation,
is in [../strategy_sdk/examples.md](../strategy_sdk/examples.md).

Contents: 1 What it does · 2 Install · 3 RISK_HOME · 4 account.json, key by key · 5 The drawdown rule · 6 Values files ·
7 Commands · 8 When account.json changed and was not accepted · 9 The daily order · 10 What the review does to orders ·
11 Recovery · 12 Troubleshooting · 13 Exit codes

## 1. What it does

- **It reviews every order.** The live strategy, each paper strategy, the shadow portfolio and every backtest send their orders
  through the same review (`risk.core`). Each order comes out APPROVED, TRIMMED (fewer shares, and the rule that cut it),
  REFUSED (and the rule that stopped it) or MERGED (a strategy sell inside the risk manager's larger sell of the same stock).
- **It sells on its own.** A held stock on an exit list (GSM, trade-for-trade) is sold whole; when more is invested than the
  drawdown cap allows, the riskiest holdings are sold first. Those orders carry a reason starting `RISK_` and go out even when the
  strategy wanted to buy or hold the stock (ADR 0006).
- **It reads only your limits and the facts.** Your limits are `account.json`; the facts are the portfolio record (holdings, cash,
  NAV and its time-weighted index) and the market data store (closes, average traded value, cap buckets, surveillance lists).
- **Your edits count only once accepted.** A change to `account.json` or a values file is used only after
  `python -m risk accept`, which shows you the change and asks you to type `yes` (ADR 0007).
- **Your own part is never sold.** Holdings the record keeps in your own part are not the strategy's and never touched.

What it does not do:

- It holds no strategy rule: no stops, ranking, sizing targets or tax deferral (ADR 0001). Those are the strategy's.
- It places no order and has no broker access. It only shapes the signal file you trade from.
- It never writes `account.json` or a values file. Only you do, in Notepad or any editor.
- It trades only NSE delivery shares. That is fixed in code, not a setting.

## 2. Install

The risk manager is its own uv project (ADR 0009), like the portfolio. In cmd, in the repository folder:

```
git pull
uv sync --frozen
uv sync --frozen --project risk
```

The repository's own environment (`.venv`) also holds the risk manager, because the live run and the backtest import
it. Run the commands below with `uv run --project risk python -m risk ...`; `.venv\Scripts\python.exe -m risk ...` works too.

## 3. RISK_HOME

Everything the risk manager reads or writes lives in one folder, named by the `RISK_HOME` environment variable. There is no
default: every command and the live run refuse to start while it is unset. It must be an absolute
path outside the repository (which is public) and outside OneDrive (a sync client can lock or roll back a file mid-write);
either is refused by name.

Set it once for your user and open a new cmd window (the scheduled tasks run as your user, so they see it too):

```
setx RISK_HOME C:\Risk
```

```
C:\Risk\
  account.json           your limits (section 4); you edit it, nothing else writes it
  values\
    regime_weekly.json          the live entry's settings file (section 6)
    vol_adjusted_monthly.json   one file per paper entry
  risk.sqlite            the record: every accepted version and every day's review; never edit it by hand
  backups\               risk_<day>.sqlite after every accept and every review, kept 30 days (section 11)
```

## 4. account.json, key by key

Write it in Notepad and save it as UTF-8. Every key below is required unless it says optional; an unknown key, a key given twice,
a wrong type or a value out of range is refused by its path (for example `drawdown.multiplier: must be > 0`), and every problem
is listed at once. A half-saved file is refused as not valid JSON; it is never read as defaults. Percentages are fractions:
`0.10` is 10%. A complete file (backtest/config/accounts/default.json holds the same, with `"since": null`):

```json
{
  "version": 1,
  "live": {"strategy": "momentum_rotation", "pin": "1.0.x", "values": "values/regime_weekly.json", "since": "2027-01-04"},
  "paper": [{"strategy": "momentum_rotation", "pin": "1.0.x", "values": "values/vol_adjusted_monthly.json", "startCapitalInr": 100000}],
  "tradingState": "active",
  "capitalCapInr": null,
  "drawdown": {"kind": "cushion", "maxDrawdownPct": 0.30, "multiplier": 3.33, "restartFrom": null},
  "volatilityCap": {"targetPct": null, "windowDays": 60},
  "maxInvestedPct": 1.0,
  "heatCapPct": 0.12,
  "cashBufferPct": 0.02,
  "minOrder": {"newInr": 25000, "adjustInr": 10000, "newPctOfNav": 0.03, "adjustPctOfNav": 0.015},
  "maxOrderInr": null,
  "maxOrdersPerDay": null,
  "nameCapPct": {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06},
  "liquidity": {"advDays": 20, "maxParticipationPct": {"LargeCap": 0.01, "MidCap": 0.01, "SmallCap": 0.005}},
  "surveillance": {"blockEntryBandPct": 5, "exitOn": ["GSM", "T2T"], "maxListAgeDays": 3},
  "doNotTrade": []
}
```

"Base" below means the capital buys are sized on: the strategy part's NAV, or `capitalCapInr` when that is set and lower.

| Key | Type (example) | What it does | Used by |
|---|---|---|---|
| `version` | 1 | The schema this risk manager reads; anything else is refused | the loader |
| `live.strategy` | name (`momentum_rotation`) | The strategy that trades the live portfolio: a folder in `STRATEGY_HOME` (Strategy SDK); its code is locked at accept | the live run |
| `live.pin` | `x.y.z` or `x.y.x` (`1.0.x`) | The strategy version it must be: `1.0.x` takes any 1.0.*, `1.0.3` only 1.0.3; a mismatch stops the run naming both | the live run |
| `live.values` | path (`values/regime_weekly.json`) | Its settings file, inside RISK_HOME, with forward slashes, under `values/`, ending `.json` (section 6); the entry's label is the strategy and this file's name (`momentum_rotation.regime_weekly`) | the live run |
| `live.since` | date or null | The day this strategy starts; recorded as its go-live in the portfolio record (portfolio ADR 0013). A date after the run day stops the run | the live run |
| `paper` | list (may be `[]`) | Strategies run on paper, each on its own record portfolio `paper-<label>`, reviewed under these same limits | the live run |
| `paper[].strategy`, `pin`, `values` | as for live | Each label (strategy and settings file) once, and not the live entry's: the live strategy may also run on paper with another settings file | the live run |
| `paper[].startCapitalInr` | rupees > 0 (`100000`) | The paper portfolio's opening cash on its first run | the live run |
| `paper[].since` | date (optional) | Its go-live day; else its first run day | the live run |
| `tradingState` | `"active"`, `"sellsOnly"`, `"halted"` | active: normal. sellsOnly: every buy refused, sells go out. halted: no order at all, the risk manager's own sells included (their verdicts still show what it would have sold) | `TRADING_STATE` |
| `capitalCapInr` | rupees > 0 or null | Sizes buys on the lower of NAV and this figure (name cap, heat, cash buffer, minimums, room under the invested cap). A NAV grown past it is never sold down | every buy check |
| `drawdown` | object | The drawdown cap on the invested share (section 5) | `INVESTED_CAP`, `RISK_DRAWDOWN` |
| `volatilityCap.targetPct` | fraction or null (`null` = off) | Caps the invested share at target ÷ the index's realised yearly volatility (section 5) | `INVESTED_CAP`, `RISK_VOLATILITY` |
| `volatilityCap.windowDays` | whole number ≥ 2 (`60`) | Daily returns the volatility is measured over | as above |
| `maxInvestedPct` | fraction (`1.0`) | The most of NAV ever invested, whatever the drawdown | `INVESTED_CAP`, `RISK_INVESTED_CAP` |
| `heatCapPct` | fraction (`0.12`) | Open risk: every holding's rupees down to its stop (a holding with no stop counts at full value) plus the buy's, at most this share of base. A buy without a stop is refused | `HEAT_CAP`, `NO_STOP`, `BAD_STOP` |
| `cashBufferPct` | fraction (`0.02`) | Cash kept back: a buy and its charges must fit in cash less this share of base, plus today's sale proceeds after charges. 0 is refused (a fraction must be above 0): write `0.001` for almost none | `CASH` |
| `minOrder.newInr`, `newPctOfNav` | rupees, fraction (`25000`, `0.03`) | A buy of a stock the strategy part does not hold is dropped below the lower of the two | `MIN_ORDER` |
| `minOrder.adjustInr`, `adjustPctOfNav` | rupees, fraction (`10000`, `0.015`) | The same for a top-up; also the smallest trim the drawdown cut makes | `MIN_ORDER`, the cap cut |
| `maxOrderInr` | rupees > 0 or null | The largest buy in rupees | `MAX_ORDER` |
| `maxOrdersPerDay` | whole number ≥ 1 or null | Buys past this count in a day are dropped; the strategy's sells count toward it but are never dropped; the risk manager's own sells do not count | `MAX_ORDERS_PER_DAY` |
| `nameCapPct` | a fraction per bucket | One stock's position after a buy, at most this share of base for its cap bucket (the store's live bucket; a stock in none gets SmallCap's). Trims buys only, never forces a sale | `NAME_CAP` |
| `liquidity.advDays` | whole number ≥ 1 (`20`) | Sessions the average traded value (median of close × volume) is taken over | `LIQUIDITY` |
| `liquidity.maxParticipationPct` | a fraction per bucket, at most `0.25` | A buy is at most this share of that average; no average known is no buy | `LIQUIDITY` |
| `surveillance.blockEntryBandPct` | 2, 5, 10 or 20 (percent, not a fraction) | No buy of a stock whose price band is this or tighter | `SURVEILLANCE` |
| `surveillance.exitOn` | list of `"GSM"`, `"T2T"` | A held stock on one of these lists is sold whole (GSM, T2T and ASM each block a buy, ASM at any stage, an unreadable one too) | `RISK_SURVEILLANCE` |
| `surveillance.maxListAgeDays` | whole number, 0 to 30 (`3`) | Trading days the newest stored lists may be old; older (or none) refuses every buy and makes no surveillance sell | `NO_SURVEILLANCE_DATA` |
| `doNotTrade` | NSE symbols in capitals (`["M&M"]`) | Never bought | `DO_NOT_TRADE` |

## 5. The drawdown rule

The drawdown is measured on the strategy part's time-weighted NAV index (so a deposit or withdrawal is not a gain or a loss),
from its highest point since the last restart. The invested cap of the day is the lowest of `maxInvestedPct`, the drawdown cap
and the volatility cap. When the holdings are worth more than that cap × NAV (after the strategy's own sells of the day), the
risk manager sells the excess, riskiest first (section 10).

**Cushion (the default, `"kind": "cushion"`, ADR 0008).** With `m` the multiplier and `maxDD` the largest drawdown you accept:

```
cap = min(1, m x (NAV - (1 - maxDD) x peak) / NAV)       on the index: m x (maxDD - drawdown) / (1 - drawdown)
```

At a new high the cap is `m x maxDD`: a multiplier below `1 / maxDD` never invests 100%. That is allowed; `check` and `accept` warn.

With `maxDD` 0.30 and `m` 3.33: 100% at a new high, 74% at a 10% drawdown, 42% at 20%, 0% at 30%. The cap moves every day with
the index, up as well as down, so the account re-risks as it recovers, with no waiting rule.

- **The floor locks.** When the cap reaches 0% the account is flat and stays flat, whatever the market does, until you restart it.
- **A cap too small to buy anything locks too.** Just above the floor every order can fall under the minimum: nothing is bought, the
  index stands still, and the cap with it. So when the cap holds fewer than four smallest orders (4 × `minOrder.newPctOfNav`, 12% at
  the default 3%) and the index has not moved for 20 sessions, the cap locks at 0%. The mail's `DRAWDOWN_LOCKED` line says since when.
- **Choosing m.** The cap is 100% only while the drawdown is at most (m × maxDD − 1) ÷ (m − 1). With m × maxDD at 1 or below
  (3.33 × 0.30 = 0.999) the cap starts falling at the first dip below the peak; with m = 5 and maxDD 0.30 it holds 100% until a
  12.5% drawdown, then falls faster. So pick m at least 1 ÷ maxDD (3.34 for 30%) if you want room for an ordinary dip. At a new
  high the cap is 100% whatever m is.

**Restart after the lock (only from 0%).** Set `drawdown.restartFrom` to a date after the day the lock began and on or before the
day you want to start again, then `python -m risk accept`. On that day the peak is reset to the index of that day, the cap goes
back to 100% (cushion) and the strategy can buy again. A `restartFrom` that is not after the lock is ignored, and it acts once: a
later lock starts after it, so you set a new date for the next one. Leave it `null` otherwise. The day the lock began is in the
signal file (`limits.drawdown.lockedSince`; `ladder.flatLocked` is true while locked).

**Steps (`"kind": "steps"`).** The old ladder, kept for comparison runs: `levels` is 1 to 6 rungs of
`{"drawdownPct": ..., "maxInvestedPct": ...}` (drawdowns rising, invested shares falling, the last must be 0: it locks until a `restartFrom`),
`reRiskAfterWeeks` and `rungsPerWeek` (whole numbers ≥ 1), and the optional `restartFrom`. It steps down at once; on a weekly
rebalance day, once `reRiskAfterWeeks` ISO weeks have passed since the last rung change, it steps up `rungsPerWeek` rungs, never
above what the drawdown allows; the last rung locks flat, and a restart resets the peak and resumes on the second-last rung. It has
no regime condition (ADR 0011). The cushion and steps keys do not mix: the other kind's keys are unknown keys.

**Volatility cap (off by default).** `cap = min(1, targetPct ÷ (standard deviation of the last windowDays daily log returns of the
index × √252))`. 100% while it is off or the index has fewer than `windowDays` returns.

To compare the rules on history before you choose: [the backtest guide, section 5.1](../backtest/guide.md).

## 6. Values files

A strategy's settings live in its settings file in `RISK_HOME\values\`, named by `values` in account.json with forward slashes
(`values/regime_weekly.json`). It is accepted together with account.json: a change to it also needs `python -m risk accept`.

It holds one strategy's settings and nothing else: `{"strategy": "momentum_rotation", "params": {...}}`. Each key must be one of
the strategy's declared settings, of its type and inside its range; a key left out takes its default. An unknown key, a wrong type
or a value out of range stops the run naming the file and the key, so an account limit can never come in through it (ADR 0004).

Start from the strategy's own settings files:

```
mkdir %RISK_HOME%\values
copy %STRATEGY_HOME%\momentum_rotation\settings\regime_weekly.json %RISK_HOME%\values\regime_weekly.json
copy %STRATEGY_HOME%\momentum_rotation\settings\vol_adjusted_monthly.json %RISK_HOME%\values\vol_adjusted_monthly.json
```

`accept` also records the code fingerprint of every strategy the account names (Strategy SDK ADR 0003): an edit to a strategy's
folder in `STRATEGY_HOME` stops the run, naming the strategy, until you accept again. Before it asks, it loads each entry with its
values file as the daily run will, through the Strategy SDK, and refuses (nothing recorded) a strategy that does not import or
whose own setup fails, settings it does not allow, another strategy's values file, or a pin its version does not match. A `since`
after today is accepted with a note: the run stops on each day before it.

## 7. Commands

Run from the repository folder. None of them writes account.json or a values file; only `accept` writes, to `risk.sqlite` and a copy of it in
`backups\risk_<day>.sqlite` (copies older than 30 days are removed). A read-only command that finds a half-written commit (a
writer killed mid-commit) opens `risk.sqlite` once for writing, which rolls that commit back.

```
uv run --project risk python -m risk check
uv run --project risk python -m risk accept
uv run --project risk python -m risk status
uv run --project risk python -m risk status --json
uv run --project risk python -m risk verify
uv run --project risk python -m risk show-limits
uv run --project risk python -m risk show-limits --portfolio momentum_rotation.vol_adjusted_monthly
```

| Command | What it does | Exit 0 | Exit 1 |
|---|---|---|---|
| `check` (or `--check`) | Reads RISK_HOME, account.json and its values files as a run reads them; no network, no writes. Says whether the files are the accepted version and, when they are, whether each strategy's code in `STRATEGY_HOME` is still the one fingerprinted at accept; warns about `doNotTrade` symbols the market data store has never listed | the files read (accepted or not: it says which) | a file does not read, RISK_HOME refused, the record does not verify |
| `accept` | Checks the files and loads each entry as the daily run will, prints the change against the last accepted version (a diff per changed file), asks `Type yes to accept:` and records them as the next version. There is no flag that skips the question | accepted, or nothing to accept | anything but `yes`, a file refused (nothing recorded), the record does not verify, or another accept was recorded since the diff was shown |
| `status` | The accepted version in force, when it was accepted, whether the files still match it, whether the record verifies, whether each strategy's code is still the one fingerprinted at accept (`strategy code:`), the live and paper strategies and the trading state. `--json`: one object with `home`, `acceptedVersion`, `acceptedAt`, `verified`, `filesMatch`, `codeMatch`, `code`, `live`, `paper`, `tradingState` | always, even when the files changed or `risk.sqlite` does not open | RISK_HOME refused |
| `verify` | Walks the record's hash chains, checks its triggers, and that the files are the last accepted version | the record verifies and the files match | a problem, one line each |
| `health [--json] [--ci] [--dry-run]` | This layer's own health, which `python -m health` asks: RISK_HOME, the accepted files and the code lock (`--ci`: the sample account only; `--dry-run`: also reviews a fixed sample in memory). No network, no writes | ok or degraded | failed (3: could not tell) |
| `show-limits [--portfolio NAME]` | The accepted limits for `live` (default) or a paper strategy, one per line. The rupee figures of the day are in the signal file's `limits` | shown | nothing accepted, or no such portfolio |

An accept, in short (the diff's context lines left out):

```
C:\...\Swing-Trading-System> uv run --project risk python -m risk accept
--- account.json (accepted version 3)
+++ account.json (current)
@@ -5 +5 @@
-  "drawdown": {"kind": "cushion", "maxDrawdownPct": 0.30, "multiplier": 3.33, "restartFrom": null},
+  "drawdown": {"kind": "cushion", "maxDrawdownPct": 0.30, "multiplier": 3.33, "restartFrom": "2027-03-01"},
Type yes to accept: yes
accepted version 4 (sha256 5c1f0e2a9b7d): the next run uses it; backup risk_2027-02-26.sqlite
```

## 8. When account.json changed and was not accepted

The live run checks the files before anything else. If account.json or a values file differs from the last accepted version, is
missing or broken, nothing is accepted yet, or the record does not verify, the run writes nothing: no signal file, no record
entry. It exits 1 and the digest mail (subject `[Risk] run FAILED <date>`) carries a line starting `ACCOUNT_NOT_ACCEPTED:` that
names the changed files or strategy and what to do.

Fix: look at the change (`python -m risk accept` shows it), then type `yes`, or put the file back as it was. Then run the day by
hand, `.venv\Scripts\python.exe -m app.services.run`, or let the next scheduled retry do it.



## 9. The daily order

| When (IST) | What | Command |
|---|---|---|
| 16:30, retried to 23:30 | The portfolio sync records the day's fills | `portfolio sync --scheduled` (its own task) |
| 20:30, retried to 23:30 | The market data update stores the day's prices and surveillance lists | `marketdata update` (its own task) |
| 20:15, retried to 22:15 | The surveillance counts, once the lists are stored | `python -m app.services.surveillance` |
| 21:45 Mon-Thu, retried to 08:00 (Friday's to Monday 08:00) | The live run: each strategy the account names decides on its own schedule, the risk manager reviews, the signal files and the day's HTML page are written | `python -m app.services.run` |
| 22:30 Mon-Fri, retried to 08:00 | NAV checks, weekly statistics and the tax estimate | `python -m app evaluate` |
| Next morning | **You place the orders by hand** from `ENGINE_HOME\signals\signals_<date>.json`, the `RISK_*` sells included | |

The live run, for the live portfolio, then the shadow, then each paper entry: loads the strategy named in the accepted
account.json with its accepted settings (refusing code changed since accept); runs one Strategy SDK session (the strategy sizes its
buys inside the room `ctx.limits` shows it); reviews its orders; and writes the signal file (schema 3, with the session's trail). Each action in the file is an order to place:
the approved and trimmed strategy orders and the risk manager's own sells (`detail.riskManager: true`). The file also lists every
`verdicts` entry, the `riskSells`, the day's `limits` in rupees and the accepted `account` version. Paper signal files are in
`ENGINE_HOME\paper\<label>\signals\` and are never traded.

## 10. What the review does to orders

Per portfolio and day, in this order:

1. **Trading state.** halted: nothing goes out. sellsOnly: buys are refused.
2. **The risk manager's sells.** Held strategy stocks on an `exitOn` list are sold whole (`RISK_SURVEILLANCE`). Then, if the
   holdings left after the strategy's sells are worth more than the invested cap × NAV, the excess is sold: holdings with no
   stop first (largest first), then by rupees at risk down to the stop, ties going to the smaller cap bucket, then the ticker;
   whole stocks while they fit the excess, then one trim if it reaches the top-up minimum, else a warning `CAP_NOT_REACHED`. A stock with no close today counts
   at its last close but can't be sold: what it alone keeps above the cap is warned `CAP_NOT_REACHED` too.
   The reason names the cap that binds: `RISK_DRAWDOWN`, `RISK_VOLATILITY` or `RISK_INVESTED_CAP`. A strategy buy of the same
   stock is refused `RISK_OVERRIDE`; a strategy sell at least as large goes out instead, a smaller one is `MERGED`
   (`MERGED_INTO_RISK_SELL`: its shares are part of the risk sell).
3. **The strategy's sells.** Only the strategy part is sold, at most what it holds (`HELD_QTY` trims, `OWN_PART` and `NOT_HELD`
   refuse).
4. **The strategy's buys,** in its order of priority, through the checks in this order: `TRADING_STATE`, `NO_CAPITAL`,
   `DO_NOT_TRADE`, `SURVEILLANCE` (or `NO_SURVEILLANCE_DATA`), `NO_STOP`, `NO_PRICE`, `BAD_STOP`, `NAME_CAP`, `INVESTED_CAP`,
   `HEAT_CAP`, `LIQUIDITY`, `CASH`, `MAX_ORDER`, `MIN_ORDER`, `MAX_ORDERS_PER_DAY`. A check may only lower the quantity; the
   verdict names the last one that cut it. A malformed order or a second order for one stock is refused `BAD_ORDER`.

Warnings you may see: `SURVEILLANCE_STALE` (lists too old: no buys, no surveillance sells), `NO_ROW:<stock>` (no close today: kept,
never sold on a missing price, and still counted in the invested and heat caps at its last close), `UNKNOWN_BUCKET:<stock>`, `NO_ADV:<stock>`, `OWN_PART_FLAGGED:<stock>` (your own holding is on an
exit list: not sold, your call), `CAP_NOT_REACHED:<rupees>`, `NO_CAPITAL`, `SMALL_SELL:<stock>` (a partial sale
below the smallest top-up: its charges weigh much; it is still sent).

## 11. Recovery

- **`verify` fails, or a run says the record does not verify.** `risk.sqlite` was edited by hand or damaged. Every write is
  refused and the live run stops until it verifies. Every accept and every live run's review leaves a copy in
  `%RISK_HOME%\backups\risk_<day>.sqlite` (kept 30 days, the newest always), and a failed `verify` names the newest one. With no
  run going, move `risk.sqlite-journal` away when it is there (SQLite would write the old file's pages into the new one), copy it over
  `%RISK_HOME%\risk.sqlite` and run `verify`; reviews recorded after that copy are lost (the signal files
  keep them). With no copy: move the damaged file out of RISK_HOME (keep it), then `python -m risk accept`, which starts
  a new record at version 1. The signal files already written keep the old version number and hash, so the history is not lost.
- **Restarting after a 0% lock.** Section 5: set `drawdown.restartFrom`, accept, and the next run buys again.
- **A paper strategy failed.** The live signals are written; the run is marked partial and the digest names the paper strategy and
  the error. Fix its entry or values file and accept; the next run tries it again.
- **You stopped trading for a while.** Set `"tradingState": "sellsOnly"` (only sells) or `"halted"` (nothing), accept; set it back
  to `"active"` and accept again when you return.

## 12. Troubleshooting

| Message or symptom | What to do |
|---|---|
| `RISK_HOME is not set` | `setx RISK_HOME C:\Risk` and open a new window (section 3) |
| `RISK_HOME must be outside OneDrive` / `outside the repository` / `an absolute path` | Choose another folder, for example `C:\Risk` |
| `account.json refused (n problems):` with key paths | Fix each named key (section 4); the whole file is refused until all are right |
| `unknown key: ...` | A typo or a key of the other drawdown kind; remove or rename it |
| `account: not valid JSON (line l, column c: ...)` | The file was saved half-way or has a stray comma; fix that line |
| `values/...: not found at ...` | Create the values file account.json names, or fix its path (forward slashes, under `values/`) |
| `...: unknown settings ...` | Remove that key from the settings file; a limit belongs in account.json |
| `nothing accepted yet: run python -m risk accept` | Run `accept` once |
| `account.json changed since accepted version n` | Section 8 |
| `pin ... does not match ... version ...` | Change the pin to the version the code has and accept, or run the pinned version |
| `since ... is after the run day` | Set `since` to the day the strategy starts (on or before the run day) and accept |
| `accept: accepted version n was recorded since the change was shown` | Another accept ran in between; run `accept` again to see the change against it |
| `... does not verify (...)` | Section 11 |
| `ACCOUNT_NOT_ACCEPTED` in the mail | Section 8 |
| Every buy refused `NO_SURVEILLANCE_DATA` | The store's lists are older than `maxListAgeDays`: run `marketdata update`, check `marketdata status` |
| Buys refused `MIN_ORDER` on a small account | The minimum is the lower of the rupee figure and the NAV share; lower `minOrder` and accept |
| Nothing bought for weeks after a fall | The drawdown cap is at 0% and locked (`DRAWDOWN_LOCKED` in the mail); section 5, restart |

## 13. Exit codes

0 done, or nothing to do · 1 failed, refused, not accepted, or a usage error. The risk commands never exit 2 or 3. The same table
as every command in the repository (CLAUDE.md); `risk/errors.py` is the risk manager's copy of `app/cli.py`'s codes.
