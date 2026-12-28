"""The daily run's test world (app.services.run on the Strategy SDK): the live helpers' store, record and RISK_HOME (tests.app.live_helpers.Env)
with a STRATEGY_HOME holding `tester`, a small SDK strategy whose behaviour its settings choose, and an account that runs it.

tester: the day's cap-bucket universe, scored by the last close (ties by name), the top_n bought at equal weights with a stop
stop_pct under the close; sell_all sells every holding; fail makes the score section raise (SECTION_ERROR); at_close plans its
orders at the close (CLOSE_NOT_LIVE in a daily run); spoil puts a numpy number into a stored object of its memory; rebalance daily,
on Fridays or never. Its memory counts its runs (ctx.state["runs"])
and its facts report a regime (active BULL), so the record's Valued row carries it."""

import argparse
import copy
import json
import os
import textwrap
from datetime import datetime
from unittest import mock

from app.core.clock import IST
from app.files import read_json_or_none
from app.services import run as live_run
from app.services.common import Report
from risk.home import code_entries
from risk.store.sqlite import RiskStore
from strategy_sdk import api as sdk
from tests.app.live_helpers import ACCOUNT, FRIDAY, LOG, NOW, Env

TESTER = textwrap.dedent('''
    from datetime import date

    from strategy_sdk import Exit, ExitPlan, Param, Ranked, RankRow, RunPlan, Strategy, Target, Targets, Universe


    class Tester(Strategy):
        name = "tester"
        version = "1.0.0"
        params = {
            "top_n": Param.int(0, 5, default=2),
            "stop_pct": Param.float(0.01, 0.5, default=0.1),
            "rebalance": Param.choice(("daily", "friday", "never"), default="daily"),
            "sell_all": Param.bool(default=False),
            "fail": Param.bool(default=False),
            "at_close": Param.bool(default=False),
            "spoil": Param.bool(default=False),
        }
        warmup_days = 5

        def schedule(self, ctx):
            day = date.fromisoformat(ctx.day)
            rebalance = self.p.rebalance == "daily" or (self.p.rebalance == "friday" and day.weekday() == 4)
            ctx.state["runs"] = ctx.state.get("runs", 0) + 1
            ctx.report("regime", {"raw": "BULL", "active": "BULL"})
            return RunPlan(True, rebalance, ctx.calendar.execution_date(day).isoformat(), "close" if self.p.at_close else "open",
                           reason=f"{self.p.rebalance} schedule")

        def universe(self, ctx):
            groups = ctx.universe("cap_buckets")
            members = {t: b for b, ts in groups.items() for t in ts}
            return Universe(members, source="cap_buckets", empty_reason="" if members else "no stock in the cap buckets")

        def score(self, ctx, universe):
            if self.p.spoil:
                import numpy as np

                ctx.state["seen"] = {"n": 1}
                ctx.state["seen"]["n"] = np.int64(2)
            if self.p.fail:
                raise RuntimeError("tester was told to fail")
            px = ctx.prices(tickers=sorted(universe.members), days=1)
            return px.iloc[-1].dropna()

        def rank(self, ctx, scores, universe):
            order = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
            return Ranked(tuple(RankRow(t, universe.members[t], float(s), i + 1, "new" if i < self.p.top_n else "out")
                                for i, (t, s) in enumerate(order)))

        def exits(self, ctx):
            held = ctx.held()
            close = {t: h.close for t, h in held.items()}
            stops = {t: round(c * (1 - self.p.stop_pct), 2) for t, c in close.items() if c}
            sells = {t: Exit("SELL_ALL", priority=1) for t in held} if self.p.sell_all else {}
            return ExitPlan(sells, stops)

        def weights(self, ctx, ranked, exits):
            picked = ranked.picked() if ranked else ()
            if not picked:
                return Targets((), cash_reason="nothing picked")
            last = ctx.prices(tickers=[r.ticker for r in picked], days=1).iloc[-1]
            return Targets(tuple(Target(r.ticker, r.group, weight=0.9 / len(picked), reason="PICK", priority=5,
                                        stop=round(float(last[r.ticker]) * (1 - self.p.stop_pct), 2)) for r in picked))
''')
SETTINGS = {"strategy": "tester", "params": {}}
DAILY_ACCOUNT = copy.deepcopy(ACCOUNT) | {"live": {"strategy": "tester", "pin": "1.0.x", "values": "values/tester_daily.json", "since": None}}


def settings(**params) -> dict:
    return {"strategy": "tester", "params": dict(params)}


class DailyEnv(Env):
    """Env with STRATEGY_HOME/tester and an account that runs it live (values/tester_daily.json, its default settings)."""

    def strategy_home(self):  # noqa: ANN201 - Path
        home = self.root / "strategies"
        if not (home / "tester").exists():
            (home / "tester").mkdir(parents=True)
            (home / "tester" / "strategy.py").write_text(TESTER, encoding="utf-8")
            env = mock.patch.dict(os.environ, {"STRATEGY_HOME": str(home)})
            env.start()
            self.addCleanup(env.stop)
        return home

    def values_of(self, strategy: str) -> dict:
        return copy.deepcopy(SETTINGS) if strategy == "tester" else {"strategy": strategy, "params": {}}

    def account(self, accept: bool = True, values: dict | None = None, **changes) -> dict:
        """Write RISK_HOME's account.json (DAILY_ACCOUNT with top-level keys replaced) and the settings files it names (tester's
        defaults, or values: path -> document), and accept them with each strategy's code fingerprint as `python -m risk accept`
        records them (accept False: leave them unaccepted)."""
        home = self.strategy_home()
        doc = copy.deepcopy(DAILY_ACCOUNT) | changes
        self._doc = doc
        (self.risk_home / "values").mkdir(parents=True, exist_ok=True)
        (self.risk_home / "account.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
        texts = {}
        for ref in [doc["live"], *doc["paper"]]:
            body = (values or {}).get(ref["values"]) or self.values_of(ref["strategy"])
            texts[ref["values"]] = json.dumps(body, indent=2)
            (self.risk_home / ref["values"]).write_text(texts[ref["values"]], encoding="utf-8")
        if accept:
            names = dict.fromkeys(r["strategy"] for r in [doc["live"], *doc["paper"]])
            prints = {n: sdk.fingerprint(n, home) for n in names if (home / n).exists()}
            with RiskStore.open(self.risk_home, readonly=False) as store:
                last = store.accepted()
                store.accept((self.risk_home / "account.json").read_text(encoding="utf-8"), texts | code_entries(prints), datetime.now(IST),
                             expected_version=None if last is None else last.version_no)
        return doc

    def run_risk(self, now: datetime = NOW, force: bool = False) -> Report:
        self.mark_nav_history()
        report = Report("run")
        live_run.run(self.cfg, now, LOG, report, argparse.Namespace(force=force, check=False), self.md)
        return report

    def memory(self, portfolio: str = "live") -> dict | None:
        """The saved strategy memory file of portfolio (STRATEGY_HOME/_state), None before its first run."""
        return read_json_or_none(self.strategy_home() / "_state" / f"{portfolio}.json")

    def paper_signals(self, label: str, day: str = FRIDAY) -> dict | None:
        return read_json_or_none(self.risk / "paper" / label / "signals" / f"signals_{day}.json")

    def shadow_signals(self, day: str = FRIDAY) -> dict | None:
        return read_json_or_none(self.risk / "shadow" / "signals" / f"signals_{day}.json")
