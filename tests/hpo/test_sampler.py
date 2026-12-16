"""The sampler: every asked point is on the space's grid, meets its constraints and is new (never a tried point or one
already asked in the batch), the same seed, history and batch give the same asks, a study resumed from its history asks
what a straight run asks (also when the fallback to an untried grid point fires), every kind reaches every feasible point
of a small space before it gives fewer points, a used-up space gives fewer points (possibly none) instead of repeats,
failed tries are told as failed and cap-breaking tries as infeasible, and history that the space no longer holds is
refused."""

import itertools
import json
import math

import pytest
from optuna.trial import TrialState

from hpo.core.sampler import SAMPLERS, OptunaSampler, make_sampler
from hpo.core.space import Choice, FloatParam, IntParam, LinearConstraint, SearchSpace, SpaceError

THREE = SearchSpace((IntParam("a", 63, 189, 21), FloatParam("w", 0.2, 0.6, 0.1), Choice("c", ("x", "y", "z"))), ())
W_GRID = [0.2, 0.3, 0.4, 0.5, 0.6]
SIX = SearchSpace((FloatParam("w", 0.1, 0.2, 0.1), Choice("c", ("x", "y", "z"))), ())
SIX_POINTS = {(w, c) for w in (0.1, 0.2) for c in ("x", "y", "z")}
LOWER = SearchSpace((IntParam("a", 0, 6), IntParam("b", 0, 6), Choice("c", ("x", "y"))), (LinearConstraint({"a": 1.0, "b": -1.0}, None, 0.0),))
TRIANGLE = SearchSpace((IntParam("a", 0, 10), IntParam("b", 0, 10)), (LinearConstraint({"a": 1.0, "b": -1.0}, None, 0.0),))
MIXED = SearchSpace((IntParam("a", 84, 168, 42), FloatParam("w", 0.3, 0.5, 0.1), Choice("c", ("x", "y", "z"))), ())
SMALL_TRIANGLE = SearchSpace((IntParam("a", 0, 6), IntParam("b", 0, 6)), (LinearConstraint({"a": 1.0, "b": -1.0}, None, 0.0),))


def _objective(point: dict) -> float:
    return -abs(point["a"] - 126) / 63 - abs(point["w"] - 0.4) + (0.2 if point["c"] == "y" else 0.0)


def _six(point: dict) -> tuple:
    return (point["w"], point["c"])


def _lower(point: dict) -> float | None:
    if point["a"] == 1:
        return None
    if point["b"] == 5:
        return -math.inf
    return float(point["a"] + point["b"]) - (0.5 if point["c"] == "y" else 0.0)


def _triangle(point: dict) -> float:
    return float(point["a"] + point["b"])


def _key(point: dict) -> tuple:
    return tuple(sorted(point.items()))


def _run(space, kind, seed, batches, size, history=None, first=0, objective=_objective):
    history = list(history or [])
    asked = []
    for batch in range(first, first + batches):
        points = make_sampler(space, kind, seed, history, batch).ask(size)
        asked += points
        history += [(p, objective(p)) for p in points]
    return asked, history


def _fallbacks(sampler) -> list[dict]:
    """The points a sampler took from its fallback: the trials it enqueued in its Optuna study."""
    return [t.params for t in sampler._study.trials if "fixed_params" in t.system_attrs]


def test_points_on_grid():
    asked, _ = _run(THREE, "tpe", 1, 10, 10)
    assert len(asked) == len({_key(p) for p in asked}) == 100
    for point in asked:
        assert THREE.contains(point), point
        assert point["w"] in W_GRID and repr(point["w"]) in {repr(v) for v in W_GRID}
        assert type(point["a"]) is int and type(point["w"]) is float


def test_deterministic():
    _, history = _run(THREE, "tpe", 3, 2, 6)
    for kind in SAMPLERS:
        first, again = (make_sampler(THREE, kind, 7, history, 2).ask(4) for _ in range(2))
        assert first == again, kind


def test_seed_and_batch_change_the_asks():
    base = make_sampler(THREE, "random", 7, [], 0).ask(5)
    assert make_sampler(THREE, "random", 8, [], 0).ask(5) != base
    assert make_sampler(THREE, "random", 7, [], 1).ask(5) != base


def test_resume_equals_straight():
    for space, objective in ((THREE, _objective), (LOWER, _lower)):
        for kind in SAMPLERS:
            straight, _ = _run(space, kind, 5, 4, 3, objective=objective)
            half, history = _run(space, kind, 5, 2, 3, objective=objective)
            stored = json.loads(json.dumps([[p, v] for p, v in history]))
            rest, _ = _run(space, kind, 5, 2, 3, history=[(p, v) for p, v in stored], first=2, objective=objective)
            assert len(straight) == 12 and half + rest == straight, (kind, space)


def _values(p) -> list:
    if isinstance(p, IntParam):
        return list(range(p.low, p.high + 1, p.step))
    if isinstance(p, FloatParam):
        return [round(p.low + i * p.step, 12) for i in range(round((p.high - p.low) / p.step) + 1)]
    return list(p.choices)


def test_tpe_and_cmaes_reach_every_feasible_point_before_ending_short():
    for space, objective in ((MIXED, _objective), (SMALL_TRIANGLE, _triangle)):
        params = space.params
        grid = [dict(zip(space.names(), v, strict=True)) for v in itertools.product(*(_values(p) for p in params))]
        feasible = {_key(p) for p in grid if space.contains(p)}
        for kind in ("tpe", "cmaes"):
            asked, history, batch = [], [], 0
            while points := make_sampler(space, kind, 1, history, batch).ask(8):
                assert all(space.contains(p) for p in points), kind
                asked += points
                history += [(p, objective(p)) for p in points]
                batch += 1
                assert len(points) == 8 or len(asked) == len(feasible), (kind, len(asked))
            assert len(asked) == len({_key(p) for p in asked}) and {_key(p) for p in asked} == feasible, (kind, len(asked))


def test_fallback_resume_equals_straight():
    for kind in ("tpe", "cmaes"):
        straight, history = _run(TRIANGLE, kind, 3, 4, 8, objective=_triangle)
        stored = [(p, v) for p, v in json.loads(json.dumps([[p, v] for p, v in history[:16]]))]
        resumed, fired = [], 0
        for batch in (2, 3):
            sampler = make_sampler(TRIANGLE, kind, 3, stored, batch)
            points = sampler.ask(8)
            assert all(params in points for params in _fallbacks(sampler)), kind
            fired += len(_fallbacks(sampler))
            resumed += points
            stored += [(p, _triangle(p)) for p in points]
        assert fired > 0 and len(straight) == 32 and straight[16:] == resumed, (kind, fired)


def test_fallback_on_a_space_too_big_to_list():
    big = SearchSpace(tuple(IntParam(f"p{i}", 0, 99) for i in range(4)), ())
    history = [({f"p{i}": i for i in range(4)}, 1.0)]
    first = OptunaSampler(big, "tpe", 3, history)._fallback()
    assert first == OptunaSampler(big, "tpe", 3, history)._fallback() and big.contains(first) and first != history[0][0]
    assert OptunaSampler(big, "tpe", 4, history)._fallback() != first
    floats = SearchSpace((FloatParam("x", 0.0, 1.0), FloatParam("y", 0.01, 10.0, log=True)), (LinearConstraint({"x": 1.0, "y": 1.0}, None, 0.1),))
    sampler = make_sampler(floats, "random", 1, [], 0)
    points = sampler.ask(4)
    assert _fallbacks(sampler) and all(point in points for point in _fallbacks(sampler))
    assert all(floats.contains(point) and point == {k: round(v, 12) for k, v in point.items()} for point in points)
    corner = SearchSpace(big.params, (LinearConstraint({f"p{i}": 1.0 for i in range(4)}, None, 0.0),))
    zeros = {f"p{i}": 0 for i in range(4)}
    assert OptunaSampler(corner, "tpe", 3, [(zeros, 1.0)])._fallback() is None
    assert make_sampler(corner, "tpe", 3, [(zeros, 1.0)], 0).ask(2) == []


def test_no_repeats_within_a_batch_or_against_history():
    for kind in SAMPLERS:
        first = make_sampler(SIX, kind, 3, [], 0).ask(4)
        assert len(first) == 4 and len({_six(p) for p in first}) == 4, (kind, first)
        history = [(first[0], None), (first[1], -math.inf), (first[2], 0.5), (first[3], 0.2)]
        second = make_sampler(SIX, kind, 3, history, 1).ask(4)
        assert len(second) == len({_six(p) for p in second}) == 2, (kind, second)
        assert {_six(p) for p in second} == SIX_POINTS - {_six(p) for p in first}, kind


def test_a_used_up_space_gives_fewer_points_instead_of_repeats():
    for kind in SAMPLERS:
        asked, history = [], []
        for batch in range(4):
            points = make_sampler(SIX, kind, 1, history, batch).ask(4)
            assert len({_six(p) for p in points}) == len(points), (kind, points)
            asked += points
            history += [(p, float(p["w"])) for p in points]
        assert len(asked) == len({_six(p) for p in asked}) == 6, (kind, asked)
        full = [({"w": w, "c": c}, 1.0) for w, c in sorted(SIX_POINTS)]
        assert make_sampler(SIX, kind, 1, full, 9).ask(3) == [], kind


def test_repeats_are_found_after_grid_rounding():
    history = [({"w": 0.1000000000001, "c": c}, 1.0) for c in ("x", "y", "z")] + [({"w": 0.19999999999999998, "c": c}, 1.0) for c in ("x", "y")]
    for kind in SAMPLERS:
        assert make_sampler(SIX, kind, 2, history, 0).ask(3) == [{"w": 0.2, "c": "z"}], kind
    space = SearchSpace((FloatParam("x", 0.0, 1.0),), ())
    sampler = make_sampler(space, "random", 1, [], 0)
    (point,) = sampler.ask(1)
    sampler.tell({"x": point["x"] + 1e-13}, 0.5)
    assert sampler.ask(1) != [point]


def test_grid_covers_all():
    space = SearchSpace((IntParam("a", 1, 2), Choice("c", ("x", "y", "z"))), ())
    points = make_sampler(space, "grid", 1, [], 0).ask(7)
    assert sorted((p["a"], p["c"]) for p in points) == [(a, c) for a in (1, 2) for c in ("x", "y", "z")]
    assert make_sampler(space, "grid", 1, [(p, 1.0) for p in points], 1).ask(1) == []
    sampler = make_sampler(space, "grid", 1, [(p, 1.0) for p in points[:4]], 1)
    assert sorted(map(str, sampler.ask(3))) == sorted(map(str, points[4:]))
    assert sampler.ask(1) == []


def test_grid_order_follows_seed():
    space = SearchSpace((IntParam("a", 1, 4), IntParam("b", 1, 4)), ())
    first, again = (make_sampler(space, "grid", 1, [], 0).ask(16) for _ in range(2))
    assert first == again
    assert make_sampler(space, "grid", 1, [], 0).ask(16) != make_sampler(space, "grid", 2, [], 0).ask(16)


def test_grid_skips_points_that_break_constraints_and_tried_points():
    space = SearchSpace((IntParam("a", 0, 3), IntParam("b", 0, 3)), (LinearConstraint({"a": 1.0, "b": -1.0}, None, 0.0),))
    tried = [({"a": 0, "b": 0}, None), ({"a": 1, "b": 3}, math.nan), ({"a": 2, "b": 2}, -math.inf), ({"a": 0, "b": 3}, 0.5)]
    points = make_sampler(space, "grid", 4, tried, 0).ask(6)
    assert all(space.contains(p) for p in points)
    assert {(p["a"], p["b"]) for p in points} == {(a, b) for a in range(4) for b in range(4) if a <= b} - {(0, 0), (1, 3), (2, 2), (0, 3)}


def test_grid_float_values_are_exact():
    space = SearchSpace((FloatParam("w", 0.2, 0.6, 0.1),), ())
    assert sorted(p["w"] for p in make_sampler(space, "grid", 1, [], 0).ask(5)) == W_GRID


def test_grid_refuses_a_float_without_step():
    space = SearchSpace((FloatParam("w", 0.1, 1.0),), ())
    with pytest.raises(SpaceError, match="^w: the grid sampler needs a step on every float setting$"):
        make_sampler(space, "grid", 1, [], 0)


def test_grid_refuses_a_grid_too_big_to_list():
    space = SearchSpace(tuple(IntParam(f"p{i}", 0, 99) for i in range(4)), ())
    with pytest.raises(SpaceError, match="^the grid has 100000000 points, more than 100000; narrow the settings or use another sampler$"):
        make_sampler(space, "grid", 1, [], 0)


def test_tell_marks_asked_points_so_grid_moves_on():
    space = SearchSpace((IntParam("a", 1, 3),), ())
    sampler = make_sampler(space, "grid", 1, [], 0)
    first = sampler.ask(2)
    for point in first:
        sampler.tell(point, 1.0)
    (last,) = sampler.ask(1)
    assert sorted([p["a"] for p in first] + [last["a"]]) == [1, 2, 3]


def test_constraint_respected():
    space = SearchSpace((IntParam("a", 0, 10), IntParam("b", 0, 10)), (LinearConstraint({"a": 1.0, "b": -1.0}, None, 0.0),))
    for kind in ("tpe", "random", "cmaes"):
        asked, _ = _run(space, kind, 2, 5, 10, objective=lambda p: float(p["a"] + p["b"]))
        assert len(asked) == len({(p["a"], p["b"]) for p in asked}) == 50, kind
        assert all(p["a"] - p["b"] <= 0 for p in asked), kind


def test_constraint_that_no_point_meets():
    space = SearchSpace((IntParam("a", 0, 10), IntParam("b", 0, 10)), (LinearConstraint({"a": 1.0, "b": 1.0}, 0.2, 0.8),))
    for kind in SAMPLERS:
        with pytest.raises(SpaceError, match="could not find a point that meets the constraints"):
            make_sampler(space, kind, 1, [], 0).ask(1)


def test_rejected_points_rank_below_every_finished_try_by_violation():
    history = [({"a": 0, "b": 3, "c": "x"}, 0.5), ({"a": 2, "b": 2, "c": "y"}, -0.2)]
    for kind in ("tpe", "random", "cmaes"):
        sampler = make_sampler(LOWER, kind, 4, history, 0)
        sampler.ask(10)
        rejected = [t for t in sampler._study.trials if "space" in t.constraints]
        assert rejected, kind
        for t in rejected:
            assert t.constraints["space"] > 0 and t.value == pytest.approx(-0.2 - t.constraints["space"]), kind
    sampler = make_sampler(LOWER, "random", 4, [], 0)
    sampler.ask(10)
    assert all(t.value == pytest.approx(-t.constraints["space"]) for t in sampler._study.trials if "space" in t.constraints)


def test_history_values_are_told_by_kind():
    points = [{"a": 0, "b": b, "c": "x"} for b in (1, 2, 3)] + [{"a": 1, "b": 3, "c": "x"}]
    history = list(zip(points, (None, -math.inf, 0.5, -0.2), strict=True))
    for kind in SAMPLERS:
        failed, capped, scored, low = make_sampler(LOWER, kind, 1, history, 0)._study.trials[:4]
        assert failed.state == TrialState.FAIL, kind
        assert capped.state == TrialState.COMPLETE and capped.constraints == {"cap": 1.0} and capped.value < -0.2, kind
        assert (scored.state, scored.value, scored.constraints, low.value) == (TrialState.COMPLETE, 0.5, {}, -0.2), kind


def test_cmaes_runs():
    space = SearchSpace((FloatParam("x", -1.0, 1.0), FloatParam("y", 0.01, 10.0, log=True)), ())
    points = make_sampler(space, "cmaes", 1, [], 0).ask(4)
    assert len(points) == 4 and all(space.contains(p) for p in points)
    assert all(p["x"] == round(p["x"], 12) and p["y"] == round(p["y"], 12) for p in points)


def test_cmaes_learns_from_history_across_batches():
    space = SearchSpace((FloatParam("x", -1.0, 1.0), FloatParam("y", -1.0, 1.0)), ())
    asked, _ = _run(space, "cmaes", 3, 8, 8, objective=lambda p: -((p["x"] - 0.7) ** 2 + (p["y"] + 0.5) ** 2))
    last = asked[-8:]
    assert all(space.contains(p) for p in asked)
    assert sum((p["x"] - 0.7) ** 2 + (p["y"] + 0.5) ** 2 for p in last) / 8 < 0.1


def test_choice_values_round_trip():
    space = SearchSpace((Choice("flag", (True, False)), Choice("mode", ("fast", "slow")), IntParam("n", 1, 3)), ())
    for kind in ("tpe", "random", "grid"):
        asked, history = _run(space, kind, 1, 2, 3, objective=lambda p: float(p["flag"]) + p["n"])
        stored = json.loads(json.dumps([[p, v] for p, v in history]))
        more = make_sampler(space, kind, 1, [(p, v) for p, v in stored], 2).ask(3)
        for point in asked + more:
            assert type(point["flag"]) is bool and point["mode"] in ("fast", "slow"), (kind, point)


def test_history_outside_space_is_refused():
    narrowed = THREE.narrow({"a": {"low": 84, "high": 147}})
    history = [({"a": 63, "w": 0.3, "c": "x"}, 0.1)]
    with pytest.raises(SpaceError, match=r"outside the search space \(was the study narrowed\?\): \{'a': 63,"):
        make_sampler(narrowed, "tpe", 1, history, 0)
    with pytest.raises(SpaceError, match=r"outside the search space \(was the study narrowed\?\): .*'zz': 1\}$"):
        make_sampler(THREE, "tpe", 1, [({"a": 63, "w": 0.3, "c": "x", "zz": 1}, 0.1)], 0)


def test_failed_and_non_finite_history_is_accepted():
    history = [({"a": 63, "w": 0.3, "c": "x"}, None), ({"a": 84, "w": 0.4, "c": "y"}, math.nan), ({"a": 105, "w": 0.5, "c": "z"}, -math.inf)]
    for kind in SAMPLERS:
        assert all(THREE.contains(p) for p in make_sampler(THREE, kind, 1, history, 0).ask(2)), kind


def test_unknown_kind_names_the_allowed_samplers():
    with pytest.raises(SpaceError, match="tpe, random, grid, cmaes"):
        make_sampler(THREE, "anneal", 1, [], 0)
    with pytest.raises(SpaceError, match="tpe, random, grid, cmaes"):
        OptunaSampler(THREE, "anneal", 1)


def test_large_seed_is_accepted():
    assert THREE.contains(make_sampler(THREE, "tpe", 10**9, [], 7).ask(1)[0])
