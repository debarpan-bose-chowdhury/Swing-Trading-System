"""The main test record on a later trading day (`--continue`): the real account and the real store, as the daily use goes."""

from __future__ import annotations

import subprocess
import sys
from datetime import date, timedelta

from tests.portfolio_e2e.bench import Bench, Notebook, now_ist
from tests.portfolio_e2e.scenarios import Account, compare_with_broker


def next_day(b: Bench, nb: Notebook, acct: Account, state: dict) -> None:
    today = now_ist().date().isoformat()
    last = state.get("live_last", state.get("day1"))
    nb.start(f"23. The live-test record on {today} (last synced {last})")
    before = {r["ticker"] + "/" + r["part"]: r for r in b.export("holdings.csv")}
    nb.step("python -m portfolio sync")
    code, out, err = b.run("sync")
    nb.expect(code == 0, "the sync exits 0", f"exit {code}: {out[-600:]}{err[-600:]}")
    gaps = [d for d in _between(last, today) if d in acct.trading_days]
    if gaps:
        nb.expect("Trading days with no sync" in out, "it names the trading days that had no sync", out[-600:], severity="low")
    st = b.status()
    nb.expect((st.get("lastSync") or {}).get("day") == today, "status shows today's sync", st.get("lastSync"))
    compare_with_broker(nb, st, acct, out, "after the sync the record holds exactly what Angel One holds today")
    broker = {t: q for t, (q, _) in acct.holdings.items()}
    changed = sorted(t for t in broker if broker[t] != state.get("broker", {}).get(t)) + sorted(set(state.get("broker", {})) - set(broker))
    if changed:
        nb.note("holdings that changed at Angel One since the last run (real trades or actions): " + ", ".join(changed))
        trades = [line for line in out.splitlines() if line.startswith(("MISSED_BUY", "MISSED_SELL", "AWAITING", "INFERRED", "Recorded"))]
        nb.note("the sync's lines about them: " + " | ".join(trades[:8]))
    after = {r["ticker"] + "/" + r["part"]: r for r in b.export("holdings.csv")}
    grew = [k for k in after if k in before and before[k]["days_held"] and after[k]["days_held"]
            and int(after[k]["days_held"]) <= int(before[k]["days_held"])]
    nb.expect(not grew or last == today, "days held grow from one day to the next", grew)
    code, out, err = b.run("verify")
    nb.expect(code == 0, "the record verifies", f"exit {code}: {out}{err}")

    nb.start("24. The daily task")
    if sys.platform != "win32":
        nb.note("not on Windows: the Task Scheduler task cannot be read here")
        return
    r = subprocess.run(["schtasks", "/Query", "/TN", "Portfolio Sync", "/V", "/FO", "LIST"], capture_output=True, text=True, check=False)
    if r.returncode != 0:
        nb.note("the Portfolio Sync task is not installed (python -m portfolio schedule --install, cmd as administrator)")
        return
    nb.step("read the task's last run in Task Scheduler")
    fields = {k.strip(): v.strip() for k, _, v in (line.partition(":") for line in r.stdout.splitlines()) if v}
    nb.expect("-m portfolio sync --scheduled" in r.stdout, "the task runs python -m portfolio sync --scheduled", fields.get("Task To Run"))
    last_result = fields.get("Last Result")
    if last_result in ("267011", "267009"):  # SCHED_S_TASK_HAS_NOT_RUN, SCHED_S_TASK_RUNNING
        nb.note(f"the task has not finished a run yet (Last Result {last_result})")
    else:
        nb.expect(last_result in ("0", None), "its last run ended with 0", last_result)
    nb.note(f"last run {fields.get('Last Run Time')}, next run {fields.get('Next Run Time')}")


def _between(start: str, end: str) -> list[str]:
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    return [(d0 + timedelta(n)).isoformat() for n in range(1, (d1 - d0).days)]
