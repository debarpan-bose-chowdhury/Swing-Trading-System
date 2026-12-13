"""The sampler: every asked point is on the space's grid and meets its constraints, the same seed, history and batch give
the same asks, a study resumed from its history asks what a straight run asks, the grid covers every point once, and
history that the space no longer holds is refused."""

import json
import math

import pytest

from hpo.core.sampler import SAMPLERS, OptunaSampler, make_sampler
from hpo.core.space import Choice, FloatParam, IntParam, LinearConstraint, SearchSpace, SpaceError

THREE = SearchSpace((IntParam("a", 63, 189, 21), FloatParam("w", 0.2, 0.6, 0.1), Choice("c", ("x", "y", "z"))), ())
W_GRID = [0.2, 0.3, 0.4, 0.5, 0.6]


def _objective(point: dict) -> float:
    return -abs(point["a"] - 126) / 63 - abs(point["w"] - 0.4) + (0.2 if point["c"] == "y" else 0.0)


def _run(space, kind, seed, batches, size, history=None, first=0, objective=_objective):
    history = list(history or [])
    asked = []
    for batch in range(first, first + batches):
        points = make_sampler(space, kind, seed, history, batch).ask(size)
        asked += points
        history += [(p, objective(p)) for p in points]
    return asked, history


def test_points_on_grid():
    asked, _ = _run(THREE, "tpe", 1, 10, 10)
    assert len(asked) == 100
    for point in asked:
        assert THREE.contains(point), point
        assert point["w"] in W_GRID and repr(point["w"]) in {repr(v) for v in W_GRID}
        assert type(point["a"]) is int and type(point["w"]) is float


def test_deterministic():
    _, history = _run(THREE, "tpe", 3, 2, 6)
    for kind in SAMPLERS:
        assert make_sampler(THREE, kind, 7, history, 2).ask(4) == make_sampler(THREE, kind, 7, history, 2).ask(4), kind


def test_seed_and_batch_change_the_asks():
    base = make_sampler(THREE, "random", 7, [], 0).ask(5)
    assert make_sampler(THREE, "random", 8, [], 0).ask(5) != base
    assert make_sampler(THREE, "random", 7, [], 1).ask(5) != base


def test_resume_equals_straight():
    for kind in SAMPLERS:
        straight, _ = _run(THREE, kind, 5, 4, 3)
        half, history = _run(THREE, kind, 5, 2, 3)
        stored = json.loads(json.dumps([[p, v] for p, v in history]))
        rest, _ = _run(THREE, kind, 5, 2, 3, history=[(p, v) for p, v in stored], first=2)
        assert half + rest == straight, kind


def test_grid_covers_all():
    space = SearchSpace((IntParam("a", 1, 2), Choice("c", ("x", "y", "z"))), ())
    points = make_sampler(space, "grid", 1, [], 0).ask(6)
    assert sorted((p["a"], p["c"]) for p in points) == [(a, c) for a in (1, 2) for c in ("x", "y", "z")]
    with pytest.raises(SpaceError, match="grid"):
        make_sampler(space, "grid", 1, [(p, 1.0) for p in points], 1).ask(1)
    with pytest.raises(SpaceError, match="grid"):
        make_sampler(space, "grid", 1, [], 0).ask(7)


def test_grid_order_follows_seed():
    space = SearchSpace((IntParam("a", 1, 4), IntParam("b", 1, 4)), ())
    assert make_sampler(space, "grid", 1, [], 0).ask(16) == make_sampler(space, "grid", 1, [], 0).ask(16)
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
    with pytest.raises(SpaceError, match="w"):
        make_sampler(space, "grid", 1, [], 0)


def test_grid_refuses_a_grid_too_big_to_list():
    space = SearchSpace(tuple(IntParam(f"p{i}", 0, 99) for i in range(4)), ())
    with pytest.raises(SpaceError, match="narrow"):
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
        assert len(asked) == 50
        assert all(p["a"] - p["b"] <= 0 for p in asked), kind


def test_constraint_that_no_point_meets():
    space = SearchSpace((IntParam("a", 0, 10), IntParam("b", 0, 10)), (LinearConstraint({"a": 1.0, "b": 1.0}, 0.2, 0.8),))
    with pytest.raises(SpaceError, match="could not find a point that meets the constraints"):
        make_sampler(space, "random", 1, [], 0).ask(1)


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
    with pytest.raises(SpaceError, match="63"):
        make_sampler(narrowed, "tpe", 1, history, 0)
    with pytest.raises(SpaceError, match="zz"):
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
