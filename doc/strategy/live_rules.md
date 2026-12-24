# The live_rules strategy

The rules of the default strategy, `live_rules` (version 1.0.0, `app/strategy/live_rules/`): what it buys and sells, how many
shares and why. They came from the strategy sections of the old Risk Manager design (Oct 2026), corrected to the code as it is
now. The account's limits (drawdown cap, heat cap, name caps, cash buffer, minimum orders, liquidity, surveillance) are not here:
they are the risk manager's, which reviews every order this strategy sends ([../risk/guide.md](../risk/guide.md)). The strategy
sizes inside the room the risk manager shows it (`View.limits()`), and the review enforces the limits anyway.

`simple` (version 0.3.0) runs these same rules on other values (monthly 12-1 momentum over volatility, no ATR stops or regime
caps; `app/strategy/simple.py`).

## 1. Where it runs

- **Live:** `python -m app.live.run` calls `decide()` (`app/strategy/live_rules/rules.py`) once a trading day for the live
  portfolio, the shadow and each paper strategy, with the values accepted in `RISK_HOME` (account.json's `live.values`).
- **Backtest and HPO:** `LiveRules.on_session` (`strategy.py`) calls the same `decide()` with its state kept in memory and
  `app/strategy/live_rules/values.json` (plus a run's overrides).
- **Targets:** on a rebalance day the Analyst's selection (`app/analyst/selector.py`, regime from `app/analyst/regime.py`) names
  the stocks per cap bucket; live it is the targets file of `python -m app.analyst.signals`, in a backtest the same code on the
  session's data.

## 2. Its settings

All in its values file (live: `RISK_HOME\values\live_rules.json`; backtest: `app/strategy/live_rules/values.json`), exactly these
(its `STRATEGY_KEYS`):

| Part | Setting | Default | What it does |
|---|---|---|---|
| risk | `stops.atrPeriod` | 20 | True ranges in the ATR (a simple mean) |
| risk | `stops.atrMultiplier` | 3.5 | Stop width in ATRs |
| risk | `stops.clampPct` | Large 10-18%, Mid 14-22%, Small 18-28% | The width's floor and ceiling as a share of the high-water mark, per bucket |
| risk | `stops.bucketFallback` | SmallCap | The bucket of a held stock never seen in a bucket |
| risk | `stops.atrMethod`, `priceBasis` | sma, AdjClose | Only these are implemented |
| risk | `sizing.riskPerPositionPct` | 0.0125 | Rupees risked to the stop per name, as a share of NAV |
| risk | `sizing.noTradeBand` | relative 0.25, absolutePct 0.025, floorPct 0.025 | How far off target a held name may drift before it is resized |
| risk | `cooldown.stopTradingDays` | 10 | Trading days after a STOP before re-entry |
| risk | `cooldown.reentryAboveStopClose` | true | Re-entry also needs the close above the stop day's close |
| risk | `exposure.regimeCap` | 1.0 for every regime | The most of NAV invested in each active regime |
| risk | `tax.deferral` | enabled, windowDays 28, minGainPct 0.10, requireAboveTrend, trendDays 150 | Holding a dropped name to its 12-month mark (section 7) |
| analyst | `composition` | Large 0.5, Mid 0.3, Small 0.2 | Each bucket's share of the invested room |
| analyst | `rebalance` | weekly, monday_open | When targets are built and executed |
| analyst | `regime` | `^NSEI`, persistence 4 weeks, SMA 50/200, momentum 63 days | The regime classification |
| analyst | `strategies` | top_n, lookback and stock_trend_ma per regime and bucket | How many names, ranked over which window |
| analyst | `selector` | liquidity, momentum, the BEAR score | The selection's own settings |

## 3. The day, in order (`decide`)

1. **NAV.** The strategy part's NAV is its holdings at the session's raw close plus its cash, both from the portfolio record; the
   time-weighted index steps from the last NAV row with the day's external cash flows taken out (`portfolio.core.valuation`), so a
   deposit is not a gain. A NAV change of more than 15% with no cash flow warns `NAV_JUMP`; it never blocks the run.
2. **Holdings and stops** (section 4) for every held stock, with a breach check.
3. **Exits:** a STOP for each breach; the regime cap cut (section 5); ASM and likely-lower-circuit warnings.
4. **On a rebalance day with targets:** KEEP, ADD and DROP against the book (section 6), deferrals (section 7), trims and top-ups,
   then the buys (section 8). On other days only the existing deferrals are checked again.
5. **One SELL per stock** (section 9), then the buys; the cooldown table updated (section 10).
6. **The signal** (section 11) and each holding's stop in raw price, which the risk manager's review uses.

## 4. Stop engine (`stops.py`)

Applies to every held stock with a price row today, every run, on adjusted prices.

**Adjusted prices.** f = AdjClose / Close each day; adjusted High and Low are High × f and Low × f; the true range uses them. ATR
is the simple mean of the last `atrPeriod` true ranges: it needs `atrPeriod` + 1 rows, else the width is the bucket's ceiling and
the run warns `ATR_UNAVAILABLE:<stock>`.

**Replay.** Each run replays the stock from its track start to today, with no stored stop:

```
hwm(t)   = max(AdjClose from track start to t)
width(t) = max(lo_b x hwm(t), min(k x ATR(t), hi_b x hwm(t)))      lo_b, hi_b from stops.clampPct for the bucket
stop(t)  = max(stop(t-1), hwm(t) - width(t))                       a stop never moves down
```

A STOP on day t is AdjClose(t) at or below stop(t); the track start's own bar can never trigger. Every bar after the last good
run's day up to today is checked, so a breach on a missed day still triggers (`lateBreach` true). A STOP repeats every run
until the book no longer holds the stock.

**Worked example.** SmallCap, k = 3.5, clamp 18% to 28%, ATR Rs 9, highest AdjClose Rs 300: 3.5 × 9 = 31.5 is below 18% of 300
= 54, so the width is 54 and the stop **Rs 246**. A close of Rs 245 sells the whole position.

**Track start.** The record's entry date when it has one; else the first day the strategy saw the position (source FIRST_RUN).
**Bucket of a held stock:** the live cap bucket holding it today, else the one stored for it, else `bucketFallback` with a
warning `BUCKET_FALLBACK:<stock>`.

**The stop sent with a buy** (raw price, for the risk manager's heat cap): for a new name close × (1 − width); for a top-up the
holding's current stop. Holdings' stops go to the review as close × AdjClose stop ÷ AdjClose.

## 5. Regime cap

The strategy's own cap is `exposure.regimeCap` of the active regime (1.0 for every regime by default, so it never binds). When the
holdings not already being sold are worth more than that cap × NAV, it sells, highest risk first: risk = value × (AdjClose − stop)
÷ AdjClose ÷ NAV, ties going to the smaller bucket, then the ticker; whole positions while they fit the excess, then one trim of
the next if it reaches the risk manager's top-up minimum, else a warning `CAP_NOT_REACHED`. Reason `REGIME_CAP`.

The drawdown cap and surveillance exits are the risk manager's sells, not this strategy's (risk ADR 0006).

## 6. Weekly delta and DROP reasons (`sizing.py`)

On a rebalance day, against the book: a selected stock held is a KEEP, a selected stock not held an ADD, a held stock not
selected a DROP. With a reserve (`selector.keepRank`) a held stock keeps its place while it ranks within selected plus reserve,
and the free places go to the best-ranked stocks not held, up to top_n. A DROP's reason:

| Reason | When |
|---|---|
| `DROP_UNKNOWN_REGIME` | The active regime is Unknown |
| `DROP_NO_ALLOCATION` | Its bucket has composition 0, is missing from the targets, or has top_n 0 |
| `DROP_NOT_SELECTED` | Otherwise (the only one that may be deferred, section 7) |

## 7. Tax deferral (`tax_deferral.py`)

A `NOT_SELECTED` DROP is held (`HOLD_DEFERRED`, listed in `holds` and the state's deferred table) instead of sold when all hold:

- deferral is enabled and the record's entry date is known;
- the 12-month anniversary of the entry date is at most `windowDays` (28) days away, and not reached;
- the unrealised gain, AdjClose over the average cost, is at least `minGainPct` (10%);
- with `requireAboveTrend`, AdjClose is above its own `trendDays` (150) day average of AdjClose.

A deferred stock is checked again every run: on or after the anniversary it is sold as `DROP_DEFERRED_RELEASED` (the signal is
written on the anniversary so the sale falls after the 12-month mark); below its trend average it is sold as `DROP_NOT_SELECTED`
with `deferralEnded: BELOW_TREND`; re-selected on a rebalance day it simply becomes a KEEP. A stock that also has a STOP or a
regime-cap sale is sold at once, with that reason first. Other DROP reasons are never deferred. The deferral uses the record's
running entry date for the position; the record's lots give the tax.

## 8. Targets and buys

**Target per selected stock,** in funding order (buckets by composition weight, largest first; stocks by rank):

1. Nominal width s = clamp(k × ATR ÷ AdjClose, lo_b, hi_b), the stop width as a share of price.
2. Risk target N = `riskPerPositionPct` × NAV ÷ s.
3. N capped at the risk manager's name cap for the bucket (in rupees); `limitedBy` NAME_CAP.
4. Invested room = the regime cap × NAV, and at most the risk manager's invested cap × its base. If a bucket's targets add up to
   more than its composition weight × the room, they are scaled down together (`limitedBy` BUCKET_BUDGET); what is left stays cash.

A stock with no price row today is skipped (`NO_ROW:<stock>`). If the risk manager's new-order minimum is above a bucket's name
cap, the run warns `MIN_ORDER_ABOVE_NAME_CAP:<bucket>`: no new order there can reach the minimum.

**Worked example.** NAV Rs 7,00,000; SmallCap; price Rs 250; ATR Rs 9 (3.6%). 3.5 × 3.6% = 12.6% is below the 18% floor, so s =
18%. N = 1.25% × 7,00,000 ÷ 0.18 = Rs 48,611, above a 6% name cap of Rs 42,000, so N = Rs 42,000: **168 shares**.

**KEEP resizing.** A held, selected stock is resized only when its gap to target, as a share of NAV, is more than
max(`relative` × target weight, `absolutePct`, `floorPct`) and at least the top-up minimum: overweight sells the excess
(`REBALANCE_TRIM`), underweight tops up (`TOPUP`). Example: target weight 8%, band max(2%, 2.5%) = 2.5 points; at 10.6% it is
trimmed, at 10.4% left alone.

**Buys,** in funding order, each the least of:

- its target (ENTRY) or its shortfall (TOPUP);
- the cash left, less buy charges: the risk manager's cash room plus this run's sale proceeds after charges (`INSUFFICIENT_CASH`);
- the invested room left after this run's sales (`EXPOSURE_CAP`);
- the risk manager's heat room plus the heat this run's sales free, over the width s (`HEAT_CAP`).

Quantity = floor(rupees ÷ close). A buy of 0 shares, or below the risk manager's minimum (new for an ENTRY, top-up for a TOPUP), is
not sent and is listed in `blocked` with the binding reason, `ZERO_QTY` or `BELOW_MIN_NOTIONAL`. A stock being sold today is not
bought. With no risk manager limits (a strategy run outside the review) a target is uncapped and has no minimum; the review still
trims or refuses each order.

## 9. One SELL per stock

All sell candidates of a stock become one SELL: its reason is the one of highest priority, the others go in `detail.alsoTriggered`;
its quantity is the largest candidate's, at most the holding (kind EXIT when it is the whole holding, else TRIM).

| Priority | Reasons |
|---|---|
| 1 | `STOP` |
| 3 | `REGIME_CAP` |
| 4 | `DROP_NOT_SELECTED`, `DROP_NO_ALLOCATION`, `DROP_UNKNOWN_REGIME`, `DROP_DEFERRED_RELEASED` |
| 5 | `REBALANCE_TRIM` |
| 6 | every BUY (`ENTRY`, `TOPUP`) |

The risk manager's own sells (`RISK_SURVEILLANCE`, `RISK_DRAWDOWN`, `RISK_VOLATILITY`, `RISK_INVESTED_CAP`) come before all of
these in the reviewed signal file.

## 10. Cooldown and after a stop-out

A STOP adds a row to the cooldown table: the trigger day and `release_after`, `stopTradingDays` trading days on. An ENTRY of that
stock is blocked `COOLDOWN` until the day is after `release_after` and, with `reentryAboveStopClose`, its AdjClose is above the
stop day's AdjClose (both read from today's history, so a split in between is in the same units). The row goes after the first
ENTRY of the stock, and rows older than 52 weeks are dropped. A DROP has no cooldown. Cash freed by a stop-out stays cash: buys
are made only on rebalance days.

## 11. The signal (schema 1)

What `decide()` returns as `signal`: `asOf`, `executionDate` (the next session) and `executionAt` (open), `weekly`, `regime`,
`nav` (NAV, cash, positions value, invested share, index), `exposure.regimeCap` and `finalCap`, `surveillance` status, `actions`,
`holds`, `blocked`, `positions` (each with its stop, stop distance, high-water mark and track start), `untracked` (your own
part) and `warnings`. Its ladder, drawdown and heat figures are null: the live run fills them from the review and writes the
schema-2 file you trade from (risk guide §9).

Each action: `ticker`, `bucket`, `side`, `kind` (ENTRY, TOPUP, TRIM, EXIT), `qty`, `refPriceInr` (today's raw close),
`notionalInr`, `reason`, `estChargesInr` (the Analyst's cost model), `priority` and `detail` (the rule trace: stop price and breach
date, rank, stop width, `limitedBy`, `stopPriceAtEntry`, `alsoTriggered`). No order type or limit price: you choose those.

## 12. Warnings it raises

`NAV_JUMP`, `NO_ROW:<stock>` (no price today), `ATR_UNAVAILABLE:<stock>`, `BUCKET_FALLBACK:<stock>`, `UNKNOWN_BUCKET:<bucket>`,
`ASM:<stock>` (a held stock on ASM stage 1 or more), `LOWER_CIRCUIT_LIKELY:<stock>` (today's fall reached its band less 0.1 point,
so a sale may not fill), `MIN_ORDER_ABOVE_NAME_CAP:<bucket>`, `CAP_NOT_REACHED:<rupees>`.
