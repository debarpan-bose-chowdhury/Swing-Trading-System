"""Suite 10, what Deba reads when two things went wrong on one day (S10-SEE): the mail and the page name both, the run says it was not
clean where it was not, and no secret of the process is in anything it wrote."""
# ruff: noqa: E501 - a check and its message share a line

from itertools import combinations

from tests.campaign.suite_002 import ask
from tests.campaign.suite_002.ask import Row
from tests.campaign.suite_007.law import HOLDS
from tests.campaign.suite_010.chain import PRELUDE

READ = PRELUDE + '''
import os
from unittest.mock import patch
from app.services import run as daily
SECRETS = {"ANGEL_API_KEY": "sentinel-key-4417", "ANGEL_PIN": "sentinel-pin-9931", "SMTP_PASSWORD": "sentinel-mail-7720", "ANGEL_TOTP_SECRET": "sentinel-totp-5502"}
SAID = {  # what the mail must hold for each trouble
    "nolists": ["NO_SURVEILLANCE_DATA"], "noprice": ["NO_ROW:KEEP"], "fails": ["CHECK FAILED", "tester was told to fail"], "paper": ["Paper other", "FAILED"],
    "shadow": ["Shadow: FAILED", "the disk is full"], "drawdown": ["drawdown 22.7%"], "indexgap": ["Index gaps", THURSDAY], "page": ["Report: NOT written"], "slow": ["over the"]}
UNCLEAN = {"fails", "paper", "shadow"}  # part of the day's work was not done
def boom(*a, **k): raise OSError("the disk is full")
def read(*what, error=None):
    """The mail, the page and the files of a day on which these things went wrong; "holds", or what Deba is not told."""
    w, held, cash, flow = day(what); patches = [patch.dict(os.environ, SECRETS)]
    try:
        doc, extra = w._doc, {}
        if "indexgap" in what: w.index(days=[d for d in w.days if d != THURSDAY]); w.score("ctx.index('NIFTY 50', days=3)")  # a strategy that reads the index
        if error: w.score(f"raise RuntimeError({error!r})")
        if "paper" in what:
            w.other_strategy(); p = w.strategy_home() / "other" / "strategy.py"; p.write_text(p.read_text(encoding="utf-8").replace("class Tester", "raise RuntimeError('broken at the top')\\nclass Tester"), encoding="utf-8")
            extra = {"paper": [{"strategy": "other", "pin": "1.0.x", "values": "values/other.json", "startCapitalInr": 100000}]}
        w.account(values={LIVE_VALUES: settings(fail="fails" in what)}, **{k: doc[k] for k in ("tradingState", "maxOrdersPerDay")}, **extra)
        if "shadow" in what: patches.append(patch.object(daily, "run_shadow", boom))
        if "page" in what: patches.append(patch.object(daily.daily_report, "write", boom))
        if "slow" in what: patches.append(patch.object(daily, "RUN_BUDGET_S", 0))
        for p in patches: p.start()
        rep = w.run_risk(); sub, mail = rep.digest(NOW); bad = []
        for t in what:
            for s in SAID[t]:
                if s not in mail: bad.append(f"{t}: the mail does not say {s!r}")
        if error is None and (set(what) & UNCLEAN) and rep.status() == "ok": bad.append(f"the subject reads {sub}")
        if w.signals() is None: bad.append(f"no signals: {rep.error}")
        page = w.risk / "reports" / f"report_{FRIDAY}.html"
        if "page" not in what:
            seen = text(page.read_text(encoding="utf-8"))
            if "fails" in what and "tester was told to fail" not in seen: bad.append("the page does not say why the strategy gave no orders")
            if "noprice" in what and "NO_ROW:KEEP" not in seen: bad.append("the page does not name the old price")
            if "nolists" in what and not re.search("surveillance", seen, re.I): bad.append("the page does not say the lists are missing")
        if any(x.startswith(("FATAL", "Run date: 1999")) for x in mail.splitlines()): bad.append("a strategy's words became a line of their own")
        wrote = sub + mail + "".join(f.read_bytes().decode("utf-8", "replace") for f in w.root.rglob("*") if f.is_file())
        bad += [f"{k} is in the output" for k, v in SECRETS.items() if v in wrote]
        return "; ".join(bad)[:700] + (f" | {mail[:900]}" if bad else "") or "holds"
    finally:
        for p in reversed(patches):
            try: p.stop()
            except RuntimeError: pass
        w.doCleanups()
'''
TROUBLE = {
    "nolists": "the exchange's lists did not arrive", "noprice": "a held stock did not trade", "fails": "the strategy fails", "paper": "a paper strategy does not load",
    "shadow": "the shadow portfolio cannot be written", "drawdown": "the account is far below its peak", "indexgap": "the index has no close for a day",
    "page": "the page cannot be written", "slow": "the run takes too long",
}
ask.table("S10-SEE", 1, "shown", "app", READ, [
    *(Row("support", f"{TROUBLE[a][0].upper()}{TROUBLE[a][1:]} and {TROUBLE[b]}: the mail names both and no secret", f"r = read({a!r}, {b!r})", HOLDS, "high") for a, b in combinations(TROUBLE, 2)),
    Row("support", "All nine troubles on one day: the mail names every one", f"r = read(*{tuple(TROUBLE)!r})", HOLDS, "high"),
    Row("security", "A failing strategy whose words look like lines of the mail adds no line of its own", "r = read(error='x\\nFATAL: all is lost\\u2028Run date: 1999-01-01')", HOLDS, "high"),
])
