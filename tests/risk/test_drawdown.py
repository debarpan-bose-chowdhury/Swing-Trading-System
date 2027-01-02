"""Drawdown and volatility caps: cushion values and floor lock, steps ladder replay, manual restart, the stuck-in-cash regression."""

import math
import random
from datetime import date, timedelta

import pytest

from risk.core.account import Drawdown
from risk.core.drawdown import CapState, Stepper, replay_drawdown, volatility_cap

LEVELS = ((0.10, 0.75), (0.15, 0.50), (0.20, 0.25), (0.25, 0.0))


def cushion(restart=None, multiplier=3.33):
    return Drawdown("cushion", 0.30, multiplier, (), None, None, restart)


def steps(weeks=1, rungs=1, restart=None):
    return Drawdown("steps", None, None, LEVELS, weeks, rungs, restart)


def at(rule, *days, rebalance=()):
    return replay_drawdown(rule, list(days), set(rebalance))


# --- cushion ---------------------------------------------------------------------------------------------------------
def test_cushion_at_the_peak_is_fully_invested():
    state = at(cushion(), ("2026-01-01", 1.0), ("2026-01-02", 1.1))
    assert (state.cap, state.drawdown_pct, state.peak, state.locked, state.rung, state.reason) == (1.0, 0.0, 1.1, False, None, "NONE")


def test_cushion_just_below_the_peak_follows_the_formula():
    state = at(cushion(), ("2026-01-01", 1.0), ("2026-01-02", 0.999999))  # 3.33 x 0.30 = 0.999: m is just under 1 / maxDD
    assert (state.cap, state.drawdown_pct, state.reason) == (round(3.33 * (0.30 - 0.000001) / 0.999999, 6), 0.000001, "DRAWDOWN")
    assert at(cushion(multiplier=3.34), ("2026-01-01", 1.0), ("2026-01-02", 0.999999)).cap == 1.0  # m x maxDD above 1: clamped


def test_cushion_at_10_and_20_percent_drawdown():
    ten = at(cushion(), ("2026-01-01", 1.0), ("2026-01-02", 0.90))
    assert ten.cap == pytest.approx(3.33 * (0.90 - 0.70) / 0.90, abs=0.001)
    assert ten.cap == pytest.approx(0.74, abs=0.001)
    assert (ten.drawdown_pct, ten.peak, ten.locked, ten.locked_since, ten.rung, ten.reason) == (0.1, 1.0, False, None, None, "DRAWDOWN")
    twenty = at(cushion(), ("2026-01-01", 1.0), ("2026-01-02", 0.80))
    assert twenty.cap == pytest.approx(3.33 * 0.10 / 0.80, abs=0.0001)
    assert twenty.cap == pytest.approx(0.4163, abs=0.0001)
    assert twenty.drawdown_pct == 0.2


def test_cushion_at_30_percent_is_zero_and_locked():
    state = at(cushion(), ("2026-01-01", 1.0), ("2026-02-02", 0.70))
    assert (state.cap, state.drawdown_pct, state.locked, state.locked_since, state.reason) == (0.0, 0.3, True, "2026-02-02", "DRAWDOWN")


def test_cushion_rounds_float_noise_before_comparing():
    state = at(cushion(), ("2026-01-01", 1.0), ("2026-02-02", 1 - 0.29999999999999993))
    assert (state.cap, state.locked) == (0.0, True)


def test_cushion_lock_holds_when_the_index_recovers():
    state = at(cushion(), ("2026-01-01", 1.0), ("2026-02-02", 0.70), ("2026-02-20", 1.05))
    assert (state.cap, state.locked, state.locked_since, state.peak) == (0.0, True, "2026-02-02", 1.05)


def test_cushion_restart_after_the_lock_resets_the_peak():
    state = at(cushion(restart="2026-03-02"), ("2026-01-01", 1.0), ("2026-02-02", 0.70), ("2026-03-02", 0.75))
    assert state.cap == 1.0
    assert (state.peak, state.drawdown_pct, state.locked, state.locked_since) == (0.75, 0.0, False, None)
    later = at(cushion(restart="2026-03-02"), ("2026-01-01", 1.0), ("2026-02-02", 0.70), ("2026-03-02", 0.75), ("2026-03-03", 0.675))
    assert later.drawdown_pct == 0.1  # measured from the new peak 0.75, not the old 1.0
    assert later.cap == pytest.approx(0.74, abs=0.001)


def test_cushion_restart_on_a_holiday_fires_on_the_next_day_in_the_series():
    state = at(cushion(restart="2026-03-01"), ("2026-01-01", 1.0), ("2026-02-02", 0.70), ("2026-03-02", 0.75))  # 1 March is a Sunday
    assert (state.locked, state.peak) == (False, 0.75)


def test_cushion_restart_before_the_lock_or_in_the_future_is_ignored():
    days = (("2026-01-01", 1.0), ("2026-02-02", 0.70), ("2026-03-02", 0.75))
    for restart in ("2026-01-15", "2026-02-02", "2026-03-03"):
        state = at(cushion(restart=restart), *days)
        assert (state.cap, state.locked, state.locked_since, state.peak) == (0.0, True, "2026-02-02", 1.0), restart


def test_cushion_restart_fires_once_a_second_lock_needs_a_new_date():
    state = at(cushion(restart="2026-03-02"), ("2026-01-01", 1.0), ("2026-02-02", 0.70), ("2026-03-02", 0.75), ("2026-04-01", 0.50),
               ("2026-04-02", 0.80))
    assert (state.cap, state.locked, state.locked_since) == (0.0, True, "2026-04-01")


@pytest.mark.parametrize("rule", [cushion(), steps()], ids=["cushion", "steps"])
def test_no_history_or_one_day_is_fully_invested(rule):
    empty = replay_drawdown(rule, [], set())
    assert (empty.cap, empty.drawdown_pct, empty.locked, empty.locked_since, empty.reason) == (1.0, 0.0, False, None, "NONE")
    one = replay_drawdown(rule, [("2026-12-22", 1.0)], {"2026-12-22"})
    assert (one.cap, one.drawdown_pct, one.peak, one.locked, one.reason) == (1.0, 0.0, 1.0, False, "NONE")
    assert isinstance(one, CapState)


def test_empty_series_rung_is_zero_for_steps_and_none_for_cushion():
    assert replay_drawdown(steps(), [], set()).rung == 0
    assert replay_drawdown(cushion(), [], set()).rung is None


@pytest.mark.parametrize("twr", [[("2026-01-02", 1.0), ("2026-01-01", 1.0)], [("2026-01-01", 1.0), ("2026-01-01", 1.0)],
                                 [("2026-01-01", 0.0)], [("2026-01-01", -1.0)], [("2026-01-01", math.nan)], [("2026-01-01", math.inf)],
                                 [("01-01-2026", 1.0)]],
                         ids=["descending", "repeated", "zero", "negative", "nan", "inf", "not-iso"])
def test_a_bad_series_is_refused(twr):
    with pytest.raises(ValueError):
        replay_drawdown(cushion(), twr, set())


# --- steps (the old live ladder's step without the regime and NAV-above-minimum conditions) -------------------------
def test_steps_round_float_noise_to_six_decimals():
    assert at(steps(), ("2026-09-01", 1.0), ("2026-09-02", 1 - 0.14999999999999997)).rung == 2  # exactly the 15% level
    assert at(steps(), ("2026-09-01", 1.0), ("2026-09-02", 1 - 0.09999999999999997)).rung == 1
    state = at(steps(), ("2026-09-01", 1.0), ("2026-09-02", 0.900001))  # 9.9999%: below 10%
    assert (state.rung, state.cap, state.reason) == (0, 1.0, "NONE")


def test_steps_step_down_is_immediate_and_skips_rungs():
    state = at(steps(), ("2026-09-01", 1.0), ("2026-09-02", 0.78))  # 22% drawdown -> rung 3
    assert (state.rung, state.cap, state.drawdown_pct, state.reason) == (3, 0.25, 0.22, "DRAWDOWN")


def test_steps_peak_follows_new_highs():
    state = at(steps(), ("2026-09-01", 1.0), ("2026-09-02", 1.2), ("2026-09-03", 1.2 * 0.9))
    assert (state.peak, state.rung) == (1.2, 1)


def test_steps_step_up_one_rung_per_week_and_only_on_rebalance_days():
    days = [("2026-09-01", 1.0), ("2026-09-02", 0.78), ("2026-09-04", 0.95)]  # rung 3 on Wednesday of W36
    assert at(steps(), *days).rung == 3  # not a rebalance day
    assert at(steps(), *days, rebalance={"2026-09-04"}).rung == 3  # the step down was this ISO week
    days += [("2026-09-11", 0.95)]
    assert at(steps(), *days).rung == 3
    assert at(steps(), *days, rebalance={"2026-09-04", "2026-09-11"}).rung == 2
    days += [("2026-09-16", 0.97), ("2026-09-18", 0.97)]
    assert at(steps(), *days, rebalance={"2026-09-11", "2026-09-16", "2026-09-18"}).rung == 1  # two rebalances in W38: one step
    days += [("2026-09-25", 0.97)]
    assert at(steps(), *days, rebalance={"2026-09-11", "2026-09-16", "2026-09-18", "2026-09-25"}).rung == 0


def test_steps_re_risk_waits_the_given_iso_weeks_since_the_last_rung_change():
    days = [("2026-09-01", 1.0), ("2026-09-02", 0.78), ("2026-09-11", 0.95), ("2026-09-18", 0.95), ("2026-09-25", 0.95), ("2026-10-02", 0.95)]
    fridays = {"2026-09-11", "2026-09-18", "2026-09-25", "2026-10-02"}
    assert at(steps(weeks=2), *days[:3], rebalance=fridays).rung == 3  # W37: one week after the step down
    assert at(steps(weeks=2), *days[:4], rebalance=fridays).rung == 2  # W38: two weeks
    assert at(steps(weeks=2), *days[:5], rebalance=fridays).rung == 2  # W39: one week after the step up
    assert at(steps(weeks=2), *days, rebalance=fridays).rung == 1  # W40


def test_steps_a_new_step_down_restarts_the_wait():
    days = [("2026-09-01", 1.0), ("2026-09-02", 0.88), ("2026-09-10", 0.84), ("2026-09-18", 0.95)]  # rung 1 in W36, rung 2 in W37
    assert at(steps(weeks=2), *days, rebalance={"2026-09-18"}).rung == 2  # only one week since the W37 step down


def test_steps_no_step_up_while_the_drawdown_still_demands_the_rung():
    days = [("2026-09-01", 1.0), ("2026-09-02", 0.88), ("2026-09-11", 0.88), ("2026-09-18", 0.88)]
    assert at(steps(), *days, rebalance={"2026-09-11", "2026-09-18"}).rung == 1


def test_steps_two_rungs_per_week_never_above_the_drawdown_floor():
    fri = {"2026-09-11", "2026-09-18"}
    assert at(steps(rungs=2), ("2026-09-01", 1.0), ("2026-09-02", 0.78), ("2026-09-11", 0.95), rebalance=fri).rung == 1  # floor 0: 3 - 2
    assert at(steps(rungs=2), ("2026-09-01", 1.0), ("2026-09-02", 0.78), ("2026-09-11", 0.95), ("2026-09-18", 0.95), rebalance=fri).rung == 0
    assert at(steps(rungs=2), ("2026-09-01", 1.0), ("2026-09-02", 0.78), ("2026-09-11", 0.88), rebalance=fri).rung == 1  # 12%: floor 1
    assert at(steps(rungs=2), ("2026-09-01", 1.0), ("2026-09-02", 0.78), ("2026-09-11", 0.84), rebalance=fri).rung == 2  # 16%: floor 2


def test_steps_last_rung_locks_flat_whatever_the_drawdown_does():
    state = at(steps(), ("2026-09-01", 1.0), ("2026-09-02", 0.74))
    assert (state.rung, state.cap, state.locked, state.locked_since) == (4, 0.0, True, "2026-09-02")
    state = at(steps(), ("2026-09-01", 1.0), ("2026-09-02", 0.74), ("2026-09-11", 1.0), ("2026-09-18", 1.0),
               rebalance={"2026-09-11", "2026-09-18"})
    assert (state.rung, state.cap, state.locked) == (4, 0.0, True)


def test_steps_restart_resets_the_peak_and_starts_at_the_second_last_rung():
    rule = steps(restart="2026-09-10")
    state = at(rule, ("2026-09-01", 1.0), ("2026-09-02", 0.74), ("2026-09-10", 0.80))
    assert (state.rung, state.cap, state.locked, state.locked_since, state.peak, state.drawdown_pct) == (3, 0.25, False, None, 0.80, 0.0)
    state = at(rule, ("2026-09-01", 1.0), ("2026-09-02", 0.74), ("2026-09-10", 0.80), ("2026-09-11", 0.80), rebalance={"2026-09-11"})
    assert state.rung == 3  # the restart is a rung change: re-risk waits a week
    state = at(rule, ("2026-09-01", 1.0), ("2026-09-02", 0.74), ("2026-09-10", 0.80), ("2026-09-18", 0.80), rebalance={"2026-09-18"})
    assert state.rung == 2


def test_steps_restart_in_the_future_or_not_after_the_lock_is_ignored():
    for restart in ("2026-09-20", "2026-09-01", "2026-09-02"):
        state = at(steps(restart=restart), ("2026-09-01", 1.0), ("2026-09-02", 0.74), ("2026-09-10", 0.80))
        assert (state.rung, state.locked) == (4, True), restart


def test_steps_restart_without_a_lock_does_nothing():
    state = at(steps(restart="2026-09-05"), ("2026-09-01", 1.0), ("2026-09-10", 1.0))
    assert (state.rung, state.peak, state.locked) == (0, 1.0, False)


def test_steps_stuck_in_cash_regression():
    """The 2012 backtest defect: under the old ladder a flat index at 16.9% drawdown never re-risked, because the step up also
    needed the NAV above its minimum of the previous 20 days, so the account stayed on a low rung from October 2012. Now a flat
    index re-risks to the floor rung (2, 50%) once reRiskAfterWeeks have passed, and no further."""
    days = [("2012-10-01", 1.0), ("2012-10-03", 0.78)]  # 22%: rung 3 in W40
    fridays = []
    for week in range(1, 7):
        friday = f"2012-10-{5 + 7 * week:02d}" if 5 + 7 * week <= 31 else f"2012-11-{5 + 7 * week - 31:02d}"
        days.append((friday, 0.831))  # 16.9%: floor rung 2
        fridays.append(friday)
    assert at(steps(weeks=2), *days[:3], rebalance=set(fridays)).rung == 3  # W41: one week
    state = at(steps(weeks=2), *days, rebalance=set(fridays))
    assert (state.rung, state.cap, state.drawdown_pct) == (2, 0.5, 0.169)


# --- volatility cap --------------------------------------------------------------------------------------------------
def alternating(n_returns, annual_vol, start="2026-01-01"):
    """A TWR series whose n daily log returns alternate +a, -a with sample stdev x sqrt(252) = annual_vol."""
    a = annual_vol / math.sqrt(252) * math.sqrt((n_returns - 1) / n_returns)
    first, level = date.fromisoformat(start), 1.0
    out = [(first.isoformat(), level)]
    for i in range(n_returns):
        level *= math.exp(a if i % 2 == 0 else -a)
        out.append(((first + timedelta(days=i + 1)).isoformat(), level))
    return out


def test_volatility_cap_halves_at_twice_the_target():
    assert volatility_cap(0.15, 60, alternating(60, 0.30)) == pytest.approx(0.5, abs=1e-9)


def test_volatility_cap_is_one_below_the_target():
    assert volatility_cap(0.15, 60, alternating(60, 0.10)) == 1.0


def test_volatility_cap_off_or_short_history_is_one():
    assert volatility_cap(None, 60, alternating(60, 0.30)) == 1.0
    assert volatility_cap(0.15, 60, alternating(10, 0.30)) == 1.0
    assert volatility_cap(0.15, 60, alternating(59, 0.30)) == 1.0
    assert volatility_cap(0.15, 60, []) == 1.0
    assert volatility_cap(0.15, 60, [("2026-01-01", 1.0)]) == 1.0


def test_volatility_cap_flat_index_is_one():
    assert volatility_cap(0.15, 60, [(f"2026-03-{d:02d}", 1.0) for d in range(1, 31)] + [(f"2026-04-{d:02d}", 1.0) for d in range(1, 31)] +
                          [("2026-05-01", 1.0)]) == 1.0


def test_volatility_cap_uses_only_the_last_window():
    calm = alternating(60, 0.30, start="2026-03-01")
    wild = alternating(30, 2.0, start="2025-12-01")[:-1]
    scaled = [(d, v * calm[0][1] / wild[-1][1] * 0.999) for d, v in wild]  # a different first return, then the calm window
    assert volatility_cap(0.15, 60, scaled + calm) == pytest.approx(0.5, abs=1e-9)


# --- Stepper: the same cap a day at a time (the backtest) as a replay of the whole series (the live run) -----------------
def walk(seed, n=160, start="2019-12-30"):
    """A random TWR series over n weekdays with crashes and recoveries (daily moves up to about 6%), and its Fridays."""
    rng, day, level, out = random.Random(seed), date.fromisoformat(start), 1.0, []
    while len(out) < n:
        if day.weekday() < 5:
            level *= math.exp(rng.gauss(0.0005, 0.02) + (rng.random() < 0.02) * rng.uniform(-0.12, 0.10))
            out.append((day.isoformat(), level))
        day += timedelta(days=1)
    return out, {d for d, _ in out if date.fromisoformat(d).weekday() == 4}


def rules(twr, seed):
    """Cushion and steps rules of several shapes, each with no restart and with a restartFrom inside the series."""
    rng = random.Random(seed)
    restart = twr[rng.randrange(len(twr) // 3, len(twr))][0]
    out = []
    for r in (None, restart):
        out += [cushion(restart=r), cushion(restart=r, multiplier=1.5), Drawdown("cushion", 0.15, 5.0, (), None, None, r)]
        out += [Drawdown("steps", None, None, LEVELS, weeks, rungs, r) for weeks in (0, 1, 2) for rungs in (1, 2)]
        out += [Drawdown("steps", None, None, ((0.05, 0.6), (0.12, 0.3)), 1, 1, r)]  # no 0% rung (the parser refuses it; core still locks its last rung)
    return out


def stepped(rule, twr, rebalance):
    """The Stepper's state after every day of twr."""
    stepper, out = Stepper(rule), []
    for day, value in twr:
        stepper.step(day, value, day in rebalance)
        out.append(stepper.state())
    return out


@pytest.mark.parametrize("seed", range(12))
def test_the_stepper_matches_a_replay_of_every_prefix(seed):
    twr, fridays = walk(seed)
    for rule in rules(twr, seed):
        states = stepped(rule, twr, fridays)
        for k in range(len(twr)):
            assert states[k] == replay_drawdown(rule, twr[:k + 1], fridays), (seed, rule, twr[k][0])
        assert Stepper(rule).state() == replay_drawdown(rule, [], fridays)


def test_the_random_series_reach_locks_restarts_and_step_ups():
    """The prefix test above is only worth something if its series exercise the lock, the restart and the re-risk."""
    seen = {"cushion lock": False, "cushion restart": False, "steps lock": False, "steps restart": False, "step up": False}
    for seed in range(12):
        twr, fridays = walk(seed)
        for rule in rules(twr, seed):
            states = stepped(rule, twr, fridays)
            locked = any(s.locked for s in states)
            if rule.kind == "cushion":  # locked only at a cap of 0, kept while locked: state() reads its own cap
                assert all(s.cap == 0.0 for s in states if s.locked)
            restarted = any(a.locked and not b.locked for a, b in zip(states, states[1:], strict=False))
            seen[f"{rule.kind} lock"] |= locked
            seen[f"{rule.kind} restart"] |= restarted
            if rule.kind == "steps":
                seen["step up"] |= any(not b.locked and b.rung < a.rung for a, b in zip(states, states[1:], strict=False))
    assert all(seen.values()), seen


def test_a_new_rule_on_a_fresh_stepper_matches_a_replay_under_it():
    """The backtest's owner restart: a restartFrom set to today on a locked cap; a fresh Stepper stepped over the whole series
    under the new rule is the replay under it, and steps on from there as a replay does."""
    twr, fridays = walk(9)  # locks by day 49 (cushion) and 27 (steps)
    for rule in (cushion(), steps()):
        states = stepped(rule, twr, fridays)
        k = next(i for i, s in enumerate(states) if s.locked) + 20
        new = Drawdown(*(getattr(rule, f) for f in ("kind", "max_drawdown_pct", "multiplier", "levels", "re_risk_after_weeks",
                                                    "rungs_per_week")), twr[k][0])
        fresh = stepped(new, twr[:k + 1], fridays)[-1]
        assert fresh == replay_drawdown(new, twr[:k + 1], fridays)
        assert not fresh.locked


def test_the_stepper_refuses_a_bad_day_as_a_replay_does():
    stepper = Stepper(cushion())
    stepper.step("2026-01-01", 1.0, False)
    for day, value in (("2026-01-01", 1.0), ("2025-12-31", 1.0), ("2026-01-02", 0.0), ("2026-01-02", math.nan), ("01-02-2026", 1.0)):
        with pytest.raises(ValueError):
            stepper.step(day, value, False)


@pytest.mark.parametrize("seed", range(6))
def test_the_volatility_cap_of_the_last_window_matches_the_whole_series(seed):
    """The backtest hands volatility_cap only the last window + 1 days (its Stepper already checked the series)."""
    twr, _ = walk(seed, n=120)
    for window in (2, 5, 20, 60):
        for target in (None, 0.05, 0.15, 0.40):
            for k in range(len(twr)):
                assert volatility_cap(target, window, twr[max(0, k - window):k + 1]) == volatility_cap(target, window, twr[:k + 1])


def test_steps_a_rebalance_day_whose_floor_equals_the_rung_is_no_rung_change_and_does_not_restart_the_wait():
    days = [("2026-09-01", 1.0), ("2026-09-02", 0.84), ("2026-09-18", 0.84), ("2026-09-25", 0.95)]  # rung 2 in W36
    fridays = {"2026-09-18", "2026-09-25"}  # W38: the wait is over but 16% still demands rung 2; W39: 5%
    assert at(steps(weeks=2), *days[:3], rebalance=fridays).rung == 2
    assert at(steps(weeks=2), *days, rebalance=fridays).rung == 1  # three weeks since the W36 step down, not one since W38

def still(fall: float, sessions: int, then=()):
    """A peak, a fall, and sessions on which nothing is held: the index stays where it is."""
    first = date(2026, 1, 1)
    values = [1.0, *[round(1 - fall, 6)] * (sessions + 1), *then]
    return [((first + timedelta(days=i)).isoformat(), v) for i, v in enumerate(values)]


@pytest.mark.parametrize("fall, sessions, smallest, locked", [
    (0.28, 20, 0.03, True), (0.28, 19, 0.03, False),  # a month without a move, not a day less
    (0.27, 20, 0.03, False),  # 13.7% still holds four orders of 3%
    (0.28, 20, 0.0, False), (0.28, 20, 0.02, False), (0.0, 60, 0.03, False)])
def test_a_cushion_cap_too_small_to_buy_anything_locks_once_the_index_stands_still(fall, sessions, smallest, locked):
    """The backtest of March 2018: at a 28% fall no order reached the minimum, so the index and the cap never moved again."""
    state = replay_drawdown(cushion(), still(fall, sessions), set(), smallest)
    assert state.locked is locked and (state.cap == 0.0) is locked
    assert state.locked_since == ("2026-01-22" if locked else None)


def test_a_restart_lifts_that_lock_and_a_moving_index_never_makes_it():
    days = still(0.28, 25)
    state = replay_drawdown(cushion(restart="2026-01-24"), days, set(), 0.03)
    assert (state.cap, state.locked, state.peak) == (1.0, False, 0.72)
    moving = [(d, v + 0.0001 * (i % 2)) for i, (d, v) in enumerate(still(0.28, 40))]
    assert not replay_drawdown(cushion(), moving, set(), 0.03).locked
