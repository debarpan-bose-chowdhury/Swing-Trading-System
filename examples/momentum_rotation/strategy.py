"""momentum_rotation: rotate into the stocks with the strongest momentum inside each size group (large, mid and small caps), with
how many stocks, how far back momentum looks and how they are ranked set per market regime (from the index's averages and
momentum), an ATR trailing stop on every holding, a cap on how much is invested in each regime, a hold-back of sells near a stock's
first anniversary for the long-term tax rate, and buys sized by risk (a fixed share of the portfolio lost if the stop is hit).

Two settings files (settings/):
  regime_weekly.json         rebalances every week; a regime decides each group's picks and lookback; a bear market ranks by a
                             defensive score; ATR stops (the strategy the live stage ran as live_rules)
  vol_adjusted_monthly.json  rebalances monthly on 12-1 month momentum divided by 6-month volatility, the same rules in every
                             regime, a held stock stays while it ranks in the top 20, stops so wide they rarely trigger (was simple)

The account's limits (name caps, heat, cash buffer, drawdown cap, minimum orders, surveillance) are the risk manager's: the strategy
reads its room from ctx.limits to size its buys, and the risk manager reviews every order."""

from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd

from strategy_sdk import Exit, ExitPlan, Param, Ranked, RankRow, RunPlan, SettingsInvalid, Strategy, StrategyCheckFailed, Target, Targets, Universe
from strategy_sdk.core.context import SessionContext

from . import book, regime, select

REGIMES = ("BULL", "TREND", "WEAK", "BEAR")
BUCKETS = ("LargeCap", "MidCap", "SmallCap")  # the size groups, largest first (the regime cap sells the smaller ones first)
UNIVERSE = "cap_buckets"  # the market data layer's size groups on the day, by market cap
RANKERS = ("momentum", "bear_composite")


def _per_group() -> dict[str, Param]:
    defaults = {"BULL": (2, 126), "TREND": (4, 168), "WEAK": (6, 84), "BEAR": (8, 63)}
    out = {}
    for r in REGIMES:
        for b in BUCKETS:
            key = f"{r.lower()}_{b.lower()}"
            top, look = defaults[r]
            out[f"{key}_top_n"] = Param.int(0, 30, default=top, doc=f"stocks to hold in {b} in a {r} market (0: none)")
            out[f"{key}_lookback"] = Param.int(21, 273, step=21, default=look, doc=f"momentum window in sessions, {b} in a {r} market")
            out[f"{key}_trend_ma"] = Param.int(0, 250, step=25, default=150,
                                               doc=f"a pick must close above this many sessions' average ({b}, {r}; 0: no test)")
    return out


PARAMS: dict[str, Param] = {
    "schedule": Param.choice(("weekly", "monthly"), default="weekly", doc="rebalance every week, or on the last week of a month"),
    "share_largecap": Param.float(0.0, 1.0, step=0.05, default=0.5, doc="LargeCap's share of the invested money"),
    "share_midcap": Param.float(0.0, 1.0, step=0.05, default=0.3, doc="MidCap's share of the invested money"),
    "share_smallcap": Param.float(0.0, 1.0, step=0.05, default=0.2, doc="SmallCap's share of the invested money"),
    **_per_group(),
    "regime_index": Param.choice(("NIFTY 50",), default="NIFTY 50", doc="the index the regime is read from"),
    "regime_persistence_weeks": Param.int(1, 12, default=4, doc="weeks a new regime must last before it takes over (BEAR: at once)"),
    "regime_min_rows": Param.int(50, 600, default=210, doc="index closes needed before a rebalance"),
    "regime_sma_fast": Param.int(5, 150, default=50, doc="the regime's fast average, sessions"),
    "regime_sma_slow": Param.int(50, 400, default=200, doc="the regime's slow average, sessions"),
    "regime_momentum_days": Param.int(5, 252, default=63, doc="the regime's momentum window, sessions"),
    "regime_momentum_threshold": Param.float(-0.2, 0.2, step=0.01, default=0.0, doc="BULL needs the index's momentum above this"),
    "regime_unknown_extra": Param.int(0, 60, default=9, doc="closes past the slowest window before a regime is known"),
    "momentum_skip_days": Param.int(0, 63, step=21, default=0, doc="latest sessions momentum leaves out (21: 12-1 month momentum)"),
    "min_momentum": Param.float(-1.0, 1.0, step=0.05, default=0.0, doc="a pick's momentum must be above this"),
    "trend_buffer": Param.float(0.0, 0.2, step=0.01, default=0.0, doc="a pick must close this much above its trend average"),
    "vol_adjust_days": Param.int(0, 252, step=21, default=0, doc="rank by momentum / volatility over this many sessions (0: off)"),
    "keep_rank": Param.int(0, 60, default=0, doc="a held stock stays while it ranks this high (0: only while picked)"),
    "liquidity_days": Param.int(1, 120, default=20, doc="sessions of traded value the liquidity test reads"),
    "min_adv_cr": Param.float(0.0, 100.0, step=1.0, default=10.0, doc="the least daily traded value, crore rupees"),
    "liquidity_statistic": Param.choice(("median", "mean"), default="median", doc="how the daily traded values are averaged"),
    **{f"ranker_{r.lower()}": Param.choice(RANKERS, default="bear_composite" if r == "BEAR" else "momentum",
                                          doc=f"how picks are ranked in a {r} market") for r in REGIMES},
    "bear_mom20": Param.float(-1.0, 1.0, step=0.05, default=0.4, doc="bear score weight: short-window return"),
    "bear_mom63": Param.float(-1.0, 1.0, step=0.05, default=0.35, doc="bear score weight: long-window return"),
    "bear_hit20": Param.float(-1.0, 1.0, step=0.05, default=0.2, doc="bear score weight: share of up days"),
    "bear_vol20": Param.float(-1.0, 1.0, step=0.05, default=-0.35, doc="bear score weight: volatility"),
    "bear_dd63": Param.float(-1.0, 1.0, step=0.05, default=0.1, doc="bear score weight: drawdown from the high"),
    "bear_short_days": Param.int(5, 252, default=20, doc="bear score: short return window"),
    "bear_long_days": Param.int(5, 252, default=63, doc="bear score: long return window"),
    "bear_hit_days": Param.int(5, 252, default=20, doc="bear score: up-day window"),
    "bear_vol_days": Param.int(5, 252, default=20, doc="bear score: volatility window"),
    "bear_dd_days": Param.int(5, 252, default=63, doc="bear score: drawdown window"),
    "bear_confirm_threshold": Param.float(-0.2, 0.2, step=0.01, default=0.0,
                                          doc="bear ranking puts stocks with both returns above this first"),
    "risk_per_position": Param.float(0.0025, 1.0, step=0.0025, default=0.0125,
                                     doc="share of the portfolio a new buy loses if its stop is hit (sizes the buy)"),
    "band_relative": Param.float(0.0, 1.0, step=0.005, default=0.25, doc="no-trade band: share of the target weight"),
    "band_absolute": Param.float(0.0, 0.2, step=0.005, default=0.025, doc="no-trade band: share of the portfolio"),
    "band_floor": Param.float(0.0, 0.2, step=0.005, default=0.025, doc="no-trade band: the least band, share of the portfolio"),
    "atr_period": Param.int(5, 60, default=20, doc="ATR window, sessions"),
    "atr_multiplier": Param.float(0.5, 10.0, step=0.25, default=3.5, doc="trailing stop width in ATRs"),
    "stop_largecap_low": Param.float(0.01, 0.99, step=0.01, default=0.10, doc="LargeCap stop width, least share of the high"),
    "stop_largecap_high": Param.float(0.01, 0.99, step=0.01, default=0.18, doc="LargeCap stop width, most share of the high"),
    "stop_midcap_low": Param.float(0.01, 0.99, step=0.01, default=0.14, doc="MidCap stop width, least share of the high"),
    "stop_midcap_high": Param.float(0.01, 0.99, step=0.01, default=0.22, doc="MidCap stop width, most share of the high"),
    "stop_smallcap_low": Param.float(0.01, 0.99, step=0.01, default=0.18, doc="SmallCap stop width, least share of the high"),
    "stop_smallcap_high": Param.float(0.01, 0.99, step=0.01, default=0.28, doc="SmallCap stop width, most share of the high"),
    "bucket_fallback": Param.choice(BUCKETS, default="SmallCap", doc="the group of a held stock no group holds today"),
    "cooldown_days": Param.int(0, 60, default=10, doc="sessions after a stop before the stock may be bought again"),
    "reentry_above_stop_close": Param.bool(default=True, doc="after the cooldown, buy again only above the stop day's close"),
    **{f"cap_{r.lower()}": Param.float(0.0, 1.0, step=0.05, default=1.0, doc=f"most of the portfolio invested in a {r} market")
       for r in (*REGIMES, "Unknown")},
    "tax_deferral": Param.bool(default=True, doc="hold back a dropped stock near its first anniversary for the long-term rate"),
    "tax_window_days": Param.int(0, 365, default=28, doc="days before the anniversary a hold-back may start"),
    "tax_min_gain": Param.float(0.0, 1.0, step=0.01, default=0.10, doc="the least gain a hold-back needs"),
    "tax_require_above_trend": Param.bool(default=True, doc="a hold-back needs the price above its trend average"),
    "tax_trend_days": Param.int(20, 400, default=150, doc="the hold-back's trend average, sessions"),
}


class MomentumRotation(Strategy):
    name = "momentum_rotation"
    version = "1.0.0"
    params = PARAMS
    warmup_days = 260

    def __init__(self, settings: dict | None = None) -> None:
        super().__init__(settings)
        total = self.p.share_largecap + self.p.share_midcap + self.p.share_smallcap
        if abs(total - 1.0) > 1e-6:
            raise SettingsInvalid(f"momentum_rotation: the group shares add up to {total:.4f}, not 1")
        clamp = {b: (self.p[f"stop_{b.lower()}_low"], self.p[f"stop_{b.lower()}_high"]) for b in BUCKETS}
        for b, (lo, hi) in clamp.items():
            if lo > hi:
                raise SettingsInvalid(f"momentum_rotation: stop_{b.lower()}_low {lo} is above stop_{b.lower()}_high {hi}")
        self.rules = SimpleNamespace(**self.p.as_dict(), buckets=BUCKETS, clamp=clamp)  # what book.py reads

    # --- settings, grouped -------------------------------------------------------------------------------------------------
    def shares(self) -> dict[str, float]:
        return {b: self.p[f"share_{b.lower()}"] for b in BUCKETS}

    def group(self, regime_name: str, bucket: str) -> dict | None:
        """The regime's settings for a group: top_n, lookback, trend_ma; None for a regime with none (Unknown)."""
        if regime_name not in REGIMES:
            return None
        key = f"{regime_name.lower()}_{bucket.lower()}"
        return {"top_n": self.p[f"{key}_top_n"], "lookback": self.p[f"{key}_lookback"], "trend_ma": self.p[f"{key}_trend_ma"]}

    def allocated(self, regime_name: str) -> list[str]:
        """The groups the regime buys in: a group setting with top_n above 0 and a share above 0."""
        return [b for b in BUCKETS if (g := self.group(regime_name, b)) and g["top_n"] > 0 and self.shares()[b] > 0]

    def rows_needed(self) -> int:
        """Sessions of prices the selection reads: the longest window any group needs, plus a margin."""
        groups = [self.group(r, b) for r in REGIMES for b in BUCKETS]
        need = max(max(g["trend_ma"] + 5, g["lookback"] + self.p.momentum_skip_days + 2) for g in groups)
        return max(need, select.bear_rows(self.bear_windows()), self.p.liquidity_days, self.p.vol_adjust_days + 2) + 5

    def history_sessions(self) -> int:
        """The most sessions of history these settings read: the selection's windows (rows_needed), the regime's (min_rows), the
        ATR, the hold-back's trend average, and the warm-up."""
        p = self.p
        return max(self.rows_needed(), self.min_rows(), p.atr_period + 1, p.tax_trend_days + 1, self.warmup_days)

    def bear_windows(self) -> dict[str, int]:
        return {k: self.p[f"bear_{k}_days"] for k in ("short", "long", "hit", "vol", "dd")}

    def bear_weights(self) -> dict[str, float]:
        return {k: self.p[f"bear_{k}"] for k in ("mom20", "mom63", "hit20", "vol20", "dd63")}

    def min_rows(self) -> int:
        """Index closes a rebalance needs: the setting, raised to what the slowest regime window needs."""
        p = self.p
        return max(p.regime_min_rows, max(p.regime_sma_slow, p.regime_momentum_days) + p.regime_unknown_extra + 1)

    # --- sections ----------------------------------------------------------------------------------------------------------
    def schedule(self, ctx: SessionContext) -> RunPlan:
        """Every session runs (stops are watched daily). A rebalance is the week's last session, on the schedule, once the
        regime's weekly row for it exists; a rebalance day whose regime buys in no group only sells."""
        p, today = self.p, date.fromisoformat(ctx.day)
        cal = ctx.calendar
        week_end = cal.live_rebalance_date(today) == today
        closes = ctx.index(p.regime_index)
        series = closes.copy()
        series.index = pd.DatetimeIndex(series.index)
        rows = regime.rows_as_of(series, ctx.day, today.weekday() >= 5 or week_end, p.regime_persistence_weeks,
                                 (p.regime_sma_fast, p.regime_sma_slow, p.regime_momentum_days), p.regime_momentum_threshold,
                                 p.regime_unknown_extra)
        now = {"raw": rows[-1][1], "active": rows[-1][2], "pending": rows[-1][3], "pending_days": rows[-1][4], "week": rows[-1][0]} \
            if rows else {"raw": regime.UNKNOWN, "active": regime.UNKNOWN}
        ctx.report("regime", now)
        targets_day = bool(week_end and cal.scheduled(ctx.day, p.schedule) and rows and rows[-1][0] == ctx.day)
        if targets_day and len(closes) < self.min_rows():
            raise StrategyCheckFailed("SHORT_HISTORY", f"{p.regime_index} has {len(closes)} closes, a rebalance needs {self.min_rows()}")
        groups = self.allocated(now["active"]) if targets_day else []
        ctx.scratch.update(regime=now, targets_day=targets_day, groups=groups)
        execute_on = cal.execution_date(today).isoformat()
        ready = now["active"] != regime.UNKNOWN  # nothing can be picked before the regime is known
        if targets_day and not groups:
            return RunPlan(True, False, execute_on, "open", f"rebalance day, but a {now['active']} market buys in no group: sells only",
                           ready)
        return RunPlan(True, targets_day, execute_on, "open", f"{p.schedule} rebalance" if targets_day else "stops and sells only", ready)

    def _members(self, ctx: SessionContext) -> dict:
        if "members" not in ctx.scratch:
            ctx.scratch["members"] = ctx.universe(UNIVERSE)
        return ctx.scratch["members"]

    def universe(self, ctx: SessionContext) -> Universe:
        """Each group the regime buys in, as of the day: a stock needs a row today, the full history and enough trading. With none
        eligible (early in the data, for one), the day still rebalances: holdings not picked are sold as today's strategy does."""
        p, members, active = self.p, self._members(ctx), ctx.scratch["regime"]["active"]
        rows, seen, kept, left = self.rows_needed(), set(), {}, {}
        found = {}
        for b in ctx.scratch["groups"]:
            g = self.group(active, b)
            names = []
            for t in members.get(b, ()):
                if t in seen:
                    ctx.warn(f"TWO_GROUPS:{t}")  # a stock is ranked in its first group only
                else:
                    names.append(t)
            seen.update(names)
            adj, value = select.window(ctx, names, rows)
            gate = select.gates(adj, value, ctx.day, g["lookback"], g["trend_ma"], p.momentum_skip_days, p.vol_adjust_days,
                                p.liquidity_days, p.liquidity_statistic, p.min_adv_cr)
            found[b] = gate
            for t in names:
                if not gate.has_row.get(t, False):
                    left[t] = f"no row on {ctx.day}"
                elif gate.short or not gate.complete.get(t, False):
                    left[t] = "not enough history"
                elif not gate.liquid.get(t, False):
                    left[t] = f"illiquid: {p.liquidity_statistic} traded value {gate.frame.adv[t]:.1f} crore, below {p.min_adv_cr:g}"
                else:
                    kept[t] = b
        ctx.scratch["gates"] = found
        why = "" if kept else f"no stock in {', '.join(ctx.scratch['groups'])} has a row today, the full history and enough trading"
        return Universe(kept, left, source=f"{UNIVERSE} on {ctx.day}, {active} market", empty_reason=why)

    def score(self, ctx: SessionContext, universe: Universe) -> pd.Series:
        """Each stock's ranking value: momentum (per unit of volatility when vol_adjust_days is set), or in a regime ranked by
        the bear composite, that score (a stock without its full window is left out)."""
        active, gates, out, tiers = ctx.scratch["regime"]["active"], ctx.scratch["gates"], [], {}
        for b, names in universe.groups().items():
            if self.p[f"ranker_{active.lower()}"] == "bear_composite":
                score, tier = select.bear_scores(gates[b].hist, names, self.bear_weights(), self.bear_windows(),
                                                 self.p.bear_confirm_threshold)
                keep = np.isfinite(score)  # a zero price makes a return infinite: bad data, not a score
                tiers.update(tier[keep].to_dict())
                out.append(score[keep])
            else:
                out.append(gates[b].frame.rankBy[names])
        ctx.scratch["tiers"] = tiers
        return pd.concat(out) if out else pd.Series(dtype=float)

    def rank(self, ctx: SessionContext, scores: pd.Series, universe: Universe) -> Ranked:
        """In each group: the stocks with momentum above min_momentum and a close above their trend average, best first; the top
        top_n are picked, and the next ones up to keep_rank are a reserve a held stock may stay in."""
        p, active, gates = self.p, ctx.scratch["regime"]["active"], ctx.scratch["gates"]
        held = {h.ticker for h in ctx.holdings}
        picks, tops, orders, failed = {}, {}, {}, {}
        for b, members in universe.groups().items():
            names = [t for t in members if t in scores.index]
            f = gates[b].frame.loc[names]
            ok = (f.momentum > p.min_momentum) & (f.price > f.trendMa * (1 + p.trend_buffer))
            good = f[ok]
            if p[f"ranker_{active.lower()}"] == "bear_composite":
                order = select.order_bear(scores[good.index], pd.Series(ctx.scratch["tiers"])[good.index])
            else:
                order = select.order_momentum(good)
            top_n = self.group(active, b)["top_n"]
            orders[b], tops[b] = order, top_n
            picks[b] = order[:max(top_n, p.keep_rank)]
            failed[b] = {t: ("momentum not above the minimum" if f.momentum[t] <= p.min_momentum else "below its trend average")
                         for t in f.index[~ok]}
        chosen = select.keep_held(picks, tops, held)
        rows = []
        for b, order in orders.items():
            pos = {t: i + 1 for i, t in enumerate(order)}
            for t in order:
                if t in chosen[b]:
                    rows.append(RankRow(t, b, float(scores[t]), pos[t], "kept" if t in held else "new"))
                elif t in picks[b]:
                    rows.append(RankRow(t, b, float(scores[t]), pos[t], "out", f"reserve: ranks {pos[t]}, not held"))
                else:
                    rows.append(RankRow(t, b, float(scores[t]), pos[t], "out", f"ranks {pos[t]}, below the {tops[b]} picked"))
            rest = sorted(failed[b], key=lambda t: (-scores[t], t))
            rows += [RankRow(t, b, float(scores[t]), len(order) + i + 1, "out", failed[b][t]) for i, t in enumerate(rest)]
        return Ranked(tuple(rows))

    def exits(self, ctx: SessionContext) -> ExitPlan:
        """Stops, the regime's cap, and on a rebalance day the stocks no longer picked (with the tax hold-back) and the trims."""
        p, st = self.rules, ctx.state
        state = {"positions": dict(st.get("positions", {})), "cooldown": dict(st.get("cooldown", {})),
                 "deferred": dict(st.get("deferred", {})), "last_good": st.get("last_good")}
        held, positions = book.holdings(ctx, p, state, self._members(ctx))
        by = {x["ticker"]: x for x in held}
        active = ctx.scratch["regime"]["active"]
        cap = self.p[f"cap_{active.lower()}"] if active in REGIMES else self.p.cap_unknown
        nav = ctx.nav
        cands = book.new_cands()
        for x in held:
            if x["has_row"] and x["breach"]:
                book.add(cands, x["ticker"], "STOP", x["qty"], x["breach"])
        book.reduce_to_cap(ctx, p, held, cap, nav, cands, {"regime": active, "finalCap": cap})
        tgts, topups = [], {}
        if ctx.scratch["targets_day"]:
            picks = {b: [] for b in BUCKETS}
            for r in (ctx.ranked.picked() if ctx.ranked else ()):
                picks[r.group].append({"ticker": r.ticker, "rank": r.rank})
            selected = {t["ticker"] for ps in picks.values() for t in ps}
            drops = {x["ticker"]: self._drop_reason(active, x["bucket"]) for x in held if x["ticker"] not in selected}
            tgts = book.size_targets(ctx, p, picks, self.shares(), cap, nav)
            holds, deferred, topups = book.plan_sells(ctx, p, held, state, cands, tgts, drops, nav)
        else:
            holds, deferred = book.deferrals(ctx, p, held, state, cands, None)
        sells = book.resolve(cands, by)
        ctx.scratch.update(held=held, sells=sells, tgts=tgts, topups=topups, cap=cap, cooldown=dict(state["cooldown"]))
        cool = {t: r for t, r in state["cooldown"].items() if r["trigger_date"] >= book.iso_minus(ctx.day, 52 * 7)}
        for t, s in sells.items():
            if s["reason"] == "STOP" and t not in cool:
                cool[t] = {"trigger_date": ctx.day, "release_after": book.add_sessions(ctx.calendar, ctx.day, self.p.cooldown_days)}
        st.update(positions=positions, cooldown=cool, deferred=deferred, last_good=ctx.day)
        order = sorted(sells.items(), key=lambda kv: (kv[1]["priority"], kv[0]))
        exits = {t: Exit(s["reason"], s["qty"], s["priority"], s["detail"], by[t]["bucket"]) for t, s in order}
        notes = {h["ticker"]: f"held back for the long-term tax rate until {h['release']}" for h in holds}
        return ExitPlan(exits, book.raw_stops(held), notes)

    def _drop_reason(self, active: str, bucket: str) -> str:
        if active == regime.UNKNOWN:
            return "UNKNOWN_REGIME"
        if bucket not in BUCKETS:
            return "NO_ALLOCATION"
        g = self.group(active, bucket)
        return "NOT_SELECTED" if g and g["top_n"] > 0 and self.shares().get(bucket, 0) > 0 else "NO_ALLOCATION"

    def weights(self, ctx: SessionContext, ranked: Ranked | None, exits: ExitPlan) -> Targets:
        """Buys of new picks and top-ups of held picks below target, in funding order, each with its stop."""
        s = ctx.scratch
        held = {x["ticker"]: x for x in s["held"]}
        raw = book.raw_stops(s["held"])
        bought, blocked = book.buys(ctx, self.rules, s["held"], s["sells"], s["cooldown"], s["tgts"], s["topups"], ctx.nav, s["cap"])
        entries = {b["ticker"] for b in bought if b["kind"] == "ENTRY"}
        ctx.state["cooldown"] = {t: r for t, r in ctx.state.get("cooldown", {}).items() if t not in entries}
        items = []
        for b in bought:
            t, now = b["ticker"], held[b["ticker"]]["qty"] if b["ticker"] in held else 0
            stop = b["stop"] if b["kind"] == "ENTRY" else raw.get(t, round(b["close"], 2) * (1 - round(b["s"], 4)))
            items.append(Target(t, b["bucket"], shares=now + b["qty"], reason=b["kind"], priority=book.BUY_PRIORITY, stop=stop,
                                detail=b["detail"]))
        notes = {x["ticker"]: f"{x['intent'].lower()} not bought: {x['reason']}" for x in blocked}
        why = ""
        if not items:
            why = "no buy today: " + (", ".join(f"{x['ticker']} {x['reason']}" for x in blocked) if blocked
                                       else f"no stock passed the selection in a {s['regime']['active']} market")
        return Targets(tuple(items), None, notes, why)
