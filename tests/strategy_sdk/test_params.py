import math

import pytest

from strategy_sdk import Param, Settings, SettingsInvalid


class TestDeclaration:
    def test_int_float_choice_bool(self):
        assert Param.int(1, 10, default=3).grid() == tuple(range(1, 11))
        assert Param.int(63, 273, step=21, default=126).grid()[:3] == (63, 84, 105)
        assert Param.float(0.0, 1.0, step=0.25, default=0.5).grid() == (0.0, 0.25, 0.5, 0.75, 1.0)
        assert Param.float(0.0, 1.0, default=0.5).grid() is None
        assert Param.choice(("weekly", "monthly"), default="weekly").grid() == ("weekly", "monthly")
        assert Param.bool(default=True).grid() == (False, True)

    @pytest.mark.parametrize("make, text", [
        (lambda: Param.int(5, 1, default=3), "above high"),
        (lambda: Param.int(1, 5, default=3, step=0), "step must be above 0"),
        (lambda: Param.int(1.0, 5, default=3), "whole numbers"),
        (lambda: Param.float(0, math.inf, default=1.0), "finite"),
        (lambda: Param.float(0, 1, default=0.5, step=-0.1), "step must be above 0"),
        (lambda: Param.choice((), default="a"), "at least one option"),
        (lambda: Param.choice(("a", "a"), default="a"), "repeat"),
        (lambda: Param.int(1, 5, default=9), "outside"),
        (lambda: Param.int(0, 10, step=5, default=3), "off the grid"),
        (lambda: Param.choice(("a",), default="b"), "must be one of"),
        (lambda: Param.bool(default=1), "true or false"),
        (lambda: Param("text", "x"), "kind must be one of"),
    ])
    def test_bad_declarations_refused(self, make, text):
        with pytest.raises(SettingsInvalid, match=text):
            make()


class TestCheck:
    def test_int_refuses_float_and_bool(self):
        p = Param.int(1, 10, default=3)
        assert p.check("n", 4) == 4
        for bad in (4.0, True, "4", None):
            with pytest.raises(SettingsInvalid, match="n: must be a whole number"):
                p.check("n", bad)

    def test_float_takes_int_refuses_bool_nan_inf(self):
        p = Param.float(0.0, 10.0, default=1.0)
        assert p.check("x", 2) == 2.0 and isinstance(p.check("x", 2), float)
        for bad in (True, math.nan, math.inf, "1"):
            with pytest.raises(SettingsInvalid, match="x: must be a finite number"):
                p.check("x", bad)

    def test_float_grid_tolerates_binary_fractions(self):
        p = Param.float(0.0, 1.0, step=0.1, default=0.3)
        assert p.check("x", 0.1 + 0.2) == pytest.approx(0.3)
        with pytest.raises(SettingsInvalid, match="off the grid"):
            p.check("x", 0.35)

    def test_a_whole_number_off_a_wide_grid_is_refused(self):
        """The float tolerance grows with the range: on a wide whole-number grid it let a value between two steps through."""
        p = Param.int(0, 10**10, step=5, default=0)
        assert p.check("x", 10**10 - 5) == 10**10 - 5
        with pytest.raises(SettingsInvalid, match="off the grid"):
            p.check("x", 10**10 - 4)

    def test_range_named(self):
        with pytest.raises(SettingsInvalid, match=r"top_n: 50 is outside 1..20"):
            Param.int(1, 20, default=4).check("top_n", 50)

    def test_choice_keeps_types_apart(self):
        p = Param.choice((1, "1"), default=1)
        assert p.check("c", "1") == "1"
        with pytest.raises(SettingsInvalid):
            Param.choice((1, 2), default=1).check("c", True)


class TestSettings:
    PARAMS = {"top_n": Param.int(1, 20, default=4), "mode": Param.choice(("a", "b"), default="a")}

    def test_defaults_and_given(self):
        s = Settings.build(self.PARAMS, {"top_n": 7}, where="demo")
        assert (s.top_n, s.mode, s["top_n"], dict(s), len(s)) == (7, "a", 7, {"top_n": 7, "mode": "a"}, 2)
        assert s.as_dict() == {"top_n": 7, "mode": "a"}

    def test_unknown_keys_all_named(self):
        with pytest.raises(SettingsInvalid, match=r"demo: unknown settings topN, zzz \(declared: mode, top_n\)"):
            Settings.build(self.PARAMS, {"topN": 1, "zzz": 2}, where="demo")

    def test_bad_value_names_where_and_setting(self):
        with pytest.raises(SettingsInvalid, match=r"demo: mode: must be one of"):
            Settings.build(self.PARAMS, {"mode": "c"}, where="demo")

    def test_read_only(self):
        s = Settings.build(self.PARAMS, None, where="demo")
        with pytest.raises(AttributeError, match="read-only"):
            s.top_n = 3
        with pytest.raises(AttributeError, match="no setting 'nope'"):
            _ = s.nope
        assert "top_n" in repr(s)


def test_a_rounding_hair_is_forgiven_at_the_limits_too():
    """3 x 0.1 is 0.30000000000000004: taken between the limits, refused at one (campaign suite 7)."""
    p = Param.float(0.0, 0.3, default=0.0, step=0.1)
    assert p.check("a", 3 * 0.1) == 0.3 and p.check("a", -1e-12) == 0.0
    for v in (0.3001, 0.4, -0.0001):
        with pytest.raises(SettingsInvalid, match="outside 0.0..0.3"):
            p.check("a", v)
    with pytest.raises(SettingsInvalid, match="outside"):
        Param.float(0.0, 0.3, default=0.0).check("a", 3 * 0.1)  # no steps, no grid to be a hair off
