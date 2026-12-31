"""Search space: limits, the step grid, constraints, narrowing, subsets, neighbours and the plain-data form."""

import math

import pytest

from hpo.core.space import Choice, FloatParam, IntParam, LinearConstraint, SearchSpace, SpaceError, space_from_plain


def test_narrow_inside_limits():
    space = SearchSpace((IntParam("a", 63, 189, 21),), ())
    (a,) = space.narrow({"a": {"low": 84, "high": 147}}).params
    assert (a.low, a.high, a.step) == (84, 147, 21)


def test_narrow_empty_override_keeps_limits():
    space = SearchSpace((IntParam("a", 63, 189, 21), FloatParam("w", 0.2, 0.6, 0.1)), ())
    assert space.narrow({"a": {}}) == space
    assert space.narrow({}) == space


def test_narrow_refuses_widen_and_off_grid():
    space = SearchSpace((IntParam("a", 63, 189, 21),), ())
    with pytest.raises(SpaceError, match=r"^a: 210 is outside the strategy's limits 63\.\.189$"):
        space.narrow({"a": {"high": 210}})
    with pytest.raises(SpaceError, match="^a: 70 is not on the step grid from 63 by 21$"):
        space.narrow({"a": {"low": 70}})


def test_narrow_refuses_other_keys_unknown_names_and_crossed_limits():
    space = SearchSpace((IntParam("a", 63, 189, 21), Choice("c", ("x", "y"))), ())
    with pytest.raises(SpaceError, match=r"^a: only low and high can be narrowed \(got step\)$"):
        space.narrow({"a": {"step": 42}})
    with pytest.raises(SpaceError, match="^can't narrow unknown settings: zz$"):
        space.narrow({"zz": {"low": 1}})
    with pytest.raises(SpaceError, match="^a: low 147 is above high 84$"):
        space.narrow({"a": {"low": 147, "high": 84}})
    with pytest.raises(SpaceError, match="^c: a choice has no low or high to narrow$"):
        space.narrow({"c": {"low": "x"}})


def test_narrow_float_stays_on_grid_and_rounds():
    space = SearchSpace((FloatParam("w", 0.2, 0.6, 0.1),), ())
    (w,) = space.narrow({"w": {"low": 0.1 + 0.2, "high": 0.5}}).params
    assert (w.low, w.high, w.step) == (0.3, 0.5, 0.1)
    with pytest.raises(SpaceError, match=r"^w: 0\.35 is not on the step grid from 0\.2 by 0\.1$"):
        space.narrow({"w": {"low": 0.35}})


def test_float_grid_tolerance():
    space = SearchSpace((FloatParam("w", 0.2, 0.6, 0.1),), ())
    assert space.contains({"w": 0.30000000000000004})
    assert not space.contains({"w": 0.35})


def test_contains_limits_types_and_names():
    space = SearchSpace((IntParam("a", 1, 4), FloatParam("f", 0.0, 1.0), Choice("c", ("x", "y"))), ())
    assert space.contains({"a": 4, "f": 0.37, "c": "y"})
    assert not space.contains({"a": 5, "f": 0.37, "c": "y"})
    assert not space.contains({"a": 2, "f": 1.5, "c": "y"})
    assert not space.contains({"a": 2, "f": 0.5, "c": "z"})
    assert not space.contains({"a": 2.5, "f": 0.5, "c": "x"})
    assert not space.contains({"a": True, "f": 0.5, "c": "x"})
    assert not space.contains({"a": 2, "f": 0.5})
    assert not space.contains({"a": 2, "f": 0.5, "c": "x", "zz": 1})


def test_constraint():
    space = SearchSpace((IntParam("a", 1, 10), IntParam("b", 1, 10)), (LinearConstraint({"a": 1, "b": -1}, None, 0),))
    assert space.contains({"a": 2, "b": 3})
    assert not space.contains({"a": 4, "b": 3})


def test_neighbours():
    space = SearchSpace((IntParam("a", 1, 4), IntParam("b", 10, 40, 5)), ())
    assert space.neighbours({"a": 1, "b": 40}) == [{"a": 2, "b": 40}, {"a": 1, "b": 35}]

    inner = space.neighbours({"a": 2, "b": 25})
    assert inner == [{"a": 3, "b": 25}, {"a": 1, "b": 25}, {"a": 2, "b": 30}, {"a": 2, "b": 20}]
    assert len(inner) <= 2 * len(space.names())


def test_neighbours_drop_constraint_breakers():
    space = SearchSpace((IntParam("a", 1, 4), IntParam("b", 10, 40, 5)), (LinearConstraint({"a": 10, "b": -1}, None, 0),))
    assert space.neighbours({"a": 3, "b": 30}) == [{"a": 2, "b": 30}, {"a": 3, "b": 35}]


def test_neighbours_float_and_choice():
    space = SearchSpace((FloatParam("g", 0.0, 1.0), FloatParam("w", 0.2, 0.6, 0.1), Choice("c", ("x", "y", "z"))), ())
    found = space.neighbours({"g": 0.95, "w": 0.2, "c": "y"})
    assert found == [
        {"g": 1.0, "w": 0.2, "c": "y"},
        {"g": 0.85, "w": 0.2, "c": "y"},
        {"g": 0.95, "w": 0.3, "c": "y"},
        {"g": 0.95, "w": 0.2, "c": "z"},
        {"g": 0.95, "w": 0.2, "c": "x"},
    ]


def test_neighbours_refuse_a_point_outside_the_space():
    space = SearchSpace((IntParam("a", 1, 4), Choice("c", ("x", "y"))), ())
    with pytest.raises(SpaceError):
        space.neighbours({"a": 5, "c": "x"})
    with pytest.raises(SpaceError):
        space.neighbours({"a": 1, "c": "z"})


def test_subset_unknown_name():
    space = SearchSpace((IntParam("a", 1, 4),), ())
    with pytest.raises(SpaceError, match="^unknown settings: zz$"):
        space.subset(["zz"])


def test_subset_keeps_order_given_and_inner_constraints():
    inner = LinearConstraint({"a": 1, "b": -1}, None, 0)
    space = SearchSpace((IntParam("a", 1, 4), IntParam("b", 1, 4), IntParam("c", 1, 4)), (inner,))
    sub = space.subset(["b", "a"])
    assert sub.names() == ["b", "a"]
    assert sub.constraints == (inner,)


def test_subset_folds_untuned_terms_into_bounds():
    mixed = LinearConstraint({"a": 1, "b": 2, "c": -1}, 4, 9)
    space = SearchSpace((IntParam("a", 1, 10), IntParam("b", 1, 4), IntParam("c", 1, 4)), (mixed,))
    sub = space.subset(["a"], fixed={"b": 2, "c": 3})
    assert sub.constraints == (LinearConstraint({"a": 1}, 3, 8),)
    assert not sub.contains({"a": 2})
    assert sub.contains({"a": 3})
    assert sub.contains({"a": 8})
    assert not sub.contains({"a": 9})


def test_subset_folds_one_sided_bound():
    mixed = LinearConstraint({"a": 1, "b": -1}, None, 0)
    space = SearchSpace((IntParam("a", 1, 4), IntParam("b", 1, 4)), (mixed,))
    sub = space.subset(["a"], fixed={"b": 2})
    assert sub.constraints == (LinearConstraint({"a": 1}, None, 2),)
    assert sub.contains({"a": 2})
    assert not sub.contains({"a": 3})


def test_subset_mixed_constraint_needs_fixed_values():
    mixed = LinearConstraint({"a": 1, "b": -1, "c": 1}, None, 0)
    space = SearchSpace((IntParam("a", 1, 4), IntParam("b", 1, 4), IntParam("c", 1, 4)), (mixed,))
    with pytest.raises(SpaceError, match="^constraint over a, b, c: no fixed value for untuned b, c$"):
        space.subset(["a"])
    with pytest.raises(SpaceError, match="^constraint over a, b, c: no fixed value for untuned c$"):
        space.subset(["a"], fixed={"b": 2})
    with pytest.raises(SpaceError, match="^constraint over a, b, c: fixed value of c is not a number$"):
        space.subset(["a"], fixed={"b": 2, "c": "x"})


def test_subset_drops_constraint_wholly_outside():
    outside = LinearConstraint({"b": 1, "c": 1}, None, 5)
    space = SearchSpace((IntParam("a", 1, 4), IntParam("b", 1, 4), IntParam("c", 1, 4)), (outside,))
    assert space.subset(["a"]).constraints == ()
    assert space.subset(["a"], fixed={"b": 4, "c": 4}).constraints == ()


def test_space_refuses_bad_definitions():
    with pytest.raises(SpaceError, match="^a: setting named twice$"):
        SearchSpace((IntParam("a", 1, 4), IntParam("a", 1, 4)), ())
    with pytest.raises(SpaceError, match="unknown setting zz$"):
        SearchSpace((IntParam("a", 1, 4),), (LinearConstraint({"zz": 1}, 0, 1),))
    with pytest.raises(SpaceError, match=r"^a: needs step >= 1 and low <= high \(got 5\.\.1 step 1\)$"):
        IntParam("a", 5, 1)
    with pytest.raises(SpaceError, match="^a: high 10 is not on the step grid from 1 by 4$"):
        IntParam("a", 1, 10, 4)
    with pytest.raises(SpaceError, match="^w: a log-scale setting can't have a step$"):
        FloatParam("w", 0.1, 1.0, 0.1, log=True)
    with pytest.raises(SpaceError, match="^c: needs at least one choice$"):
        Choice("c", ())
    with pytest.raises(SpaceError):
        LinearConstraint({"a": 1}, None, None)


def test_space_from_plain():
    space = space_from_plain(
        [
            {"name": "a", "kind": "int", "low": 63, "high": 189, "step": 21},
            {"name": "n", "kind": "int", "low": 1, "high": 4},
            {"name": "w", "kind": "float", "low": 0.2, "high": 0.6, "step": 0.1},
            {"name": "r", "kind": "float", "low": 0.001, "high": 1.0, "log": True},
            {"name": "c", "kind": "choice", "choices": ["x", "y"]},
        ],
        [{"terms": {"a": 1, "n": -1}, "high": 200}],
    )
    assert space.params == (
        IntParam("a", 63, 189, 21),
        IntParam("n", 1, 4, 1),
        FloatParam("w", 0.2, 0.6, 0.1),
        FloatParam("r", 0.001, 1.0, None, True),
        Choice("c", ("x", "y")),
    )
    assert space.constraints == (LinearConstraint({"a": 1.0, "n": -1.0}, None, 200),)


def test_space_from_plain_refuses_unknown_kind_and_keys():
    with pytest.raises(SpaceError, match=r"^a: unknown kind 'bool' \(int, float or choice\)$"):
        space_from_plain([{"name": "a", "kind": "bool"}], [])
    with pytest.raises(SpaceError, match="^a: int setting doesn't take choices$"):
        space_from_plain([{"name": "a", "kind": "int", "low": 1, "high": 4, "choices": ["x"]}], [])
    with pytest.raises(SpaceError, match="a: int setting doesn't take zz"):
        space_from_plain([{"name": "a", "kind": "int", "low": 1, "high": 4, "zz": None}], [])
    with pytest.raises(SpaceError, match="unknown keys op"):
        space_from_plain([{"name": "a", "kind": "int", "low": 1, "high": 4}], [{"terms": {"a": 1}, "high": 2, "op": "le"}])
    for coefficient in (True, "1", None):
        with pytest.raises(SpaceError, match="coefficients must be numbers"):
            space_from_plain([{"name": "a", "kind": "int", "low": 1, "high": 4}], [{"terms": {"a": coefficient}, "high": 2}])


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: IntParam("a", 1.5, 4), "^a: low, high and step must be whole numbers$"),
        (lambda: FloatParam("w", 1.0, 0.0), r"^w: needs finite low <= high \(got 1\.0\.\.0\.0\)$"),
        (lambda: FloatParam("w", 0.0, float("inf")), "needs finite low <= high"),
        (lambda: FloatParam("w", 0.0, 1.0, 0.0), r"^w: step must be a positive number \(got 0\.0\)$"),
        (lambda: FloatParam("w", 0.0, 1.0, "x"), "step must be a positive number"),
        (lambda: FloatParam("w", 0.0, 1.0, 0.3), "^w: high 1.0 is not on the step grid from 0.0 by 0.3$"),
        (lambda: FloatParam("w", 0.0, 1.0, log=True), "^w: a log-scale setting needs low > 0$"),
        (lambda: Choice("c", ("x", "y", "x")), "^c: choices repeat a value$"),
        (lambda: LinearConstraint({}, 0, 1), "^a constraint needs at least one term$"),
        (lambda: LinearConstraint({"a": 1}, 2, 1), "low 2 is above high 1"),
        (lambda: SearchSpace(("a",), ()), "^not a setting: 'a'$"),
        (lambda: SearchSpace((IntParam("a", 1, 4),), ("c",)), "^not a constraint: 'c'$"),
        (lambda: SearchSpace((Choice("c", ("x",)),), (LinearConstraint({"c": 1}, 0, 1),)), "c is a choice, not a number"),
    ],
)
def test_a_bad_setting_or_constraint_is_refused_naming_why(make, message):
    with pytest.raises(SpaceError, match=message):
        make()


def test_narrowing_refuses_bad_limits_by_kind():
    space = SearchSpace((IntParam("n", 1, 9, 2), FloatParam("w", 0.0, 1.0, 0.25), Choice("c", ("x", "y"))), ())
    for over, message in (({"n": {"low": 1.5}}, r"limits must be whole numbers \(got 1\.5\)"),
                          ({"w": {"low": "a"}}, r"limits must be numbers \(got 'a'\)"),
                          ({"w": {"high": 2.0}}, "2.0 is outside the strategy's limits 0.0..1.0"),
                          ({"w": {"low": 0.1}}, "0.1 is not on the step grid"),
                          ({"w": {"low": 0.75, "high": 0.25}}, "low 0.75 is above high 0.25"),
                          ({"c": {"low": "x"}}, "a choice has no low or high to narrow")):
        with pytest.raises(SpaceError, match=message):
            space.narrow(over)


def test_points_outside_a_setting_are_not_in_it():
    w = FloatParam("w", 0.0, 1.0, 0.25)
    assert not w.contains("0.5") and not w.contains(1.5) and w.contains(0.5)
    space = SearchSpace((IntParam("n", 1, 3),), ())
    assert not space.contains({"n": 2, "extra": 1})
    assert not space.contains({"n": 9})
    with pytest.raises(SpaceError, match=r"settings named twice: \['n', 'n'\]"):
        space.subset(["n", "n"])


def test_plain_settings_need_their_parts():
    with pytest.raises(SpaceError, match="^c: a choice needs choices$"):
        space_from_plain([{"name": "c", "kind": "choice"}], [])
    with pytest.raises(SpaceError, match="^a: needs low and high$"):
        space_from_plain([{"name": "a", "kind": "int", "low": 1}], [])


@pytest.mark.parametrize("bounds", [(math.nan, None), (None, math.nan), (0, math.inf), ("1", None)])
def test_a_constraint_bound_that_is_no_number_is_refused(bounds):
    with pytest.raises(SpaceError, match="bounds must be numbers"):
        LinearConstraint({"a": 1.0}, *bounds)
