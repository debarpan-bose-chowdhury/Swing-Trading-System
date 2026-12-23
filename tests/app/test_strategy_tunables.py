"""Strategy-side tunables: live_rules' 29 settings, the simple strategy's 7, path writing and reading,
applying a parameter set through the app's validators, and the simple design's fixed settings. No study tunes an account limit
(name caps, heat, cash buffer, minimum orders, drawdown): those are account.json's."""

import ast
import copy
import json
import unittest
from pathlib import Path

from app.strategy.live_rules import LiveRules
from app.strategy.registry import CLASSES
from app.strategy.simple import Simple
from app.strategy.tunable import LinearConstraint, TunableParam, as_plain, owned, read_value, unowned, write_paths
from tests.app.strategy_helpers import OLD_OVERLAYS, live_configs, overlaid

ROOT = Path(__file__).resolve().parents[2]
REGIMES = ("BULL", "TREND", "WEAK", "BEAR")


SIMPLE_DESIGNS = (("simple.json",), ("simple.json", "simple_keep30.json"), ("simple.json", "simple_no_small.json"))


class PathTests(unittest.TestCase):
    CFG = {"a": {"x": {"n": 1}, "y": {"n": 1}}, "levels": [{"d": 0.1}, {"d": 0.2}], "s": 3}

    def test_write_fans_out_over_stars_and_indexes_lists(self):
        cfg = copy.deepcopy(self.CFG)
        write_paths(cfg, ("a.*.n", "levels.1.d"), 7)
        self.assertEqual(cfg, {"a": {"x": {"n": 7}, "y": {"n": 7}}, "levels": [{"d": 0.1}, {"d": 7}], "s": 3})

    def test_write_to_a_missing_path_raises_key_error_and_writes_nothing(self):
        for paths in (("s", "a.*.missing"), ("levels.5.d",), ("nope",), ("s.deeper",)):
            cfg = copy.deepcopy(self.CFG)
            with self.subTest(paths=paths), self.assertRaises(KeyError):
                write_paths(cfg, paths, 9)
            self.assertEqual(cfg, self.CFG)

    def test_read_needs_every_match_to_agree(self):
        self.assertEqual(read_value(self.CFG, ("a.*.n",)), 1)
        self.assertEqual(read_value(self.CFG, ("levels.0.d",)), 0.1)
        with self.assertRaises(ValueError):
            read_value(self.CFG, ("levels.*.d",))
        with self.assertRaises(KeyError):
            read_value(self.CFG, ("a.*.missing",))


class PlainShapeTests(unittest.TestCase):
    def test_as_plain_writes_only_the_keys_each_kind_takes(self):
        params = (TunableParam("n", "analyst", ("x.n",), "int", 1, 9, 2), TunableParam("f", "risk", ("x.f",), "float", 0.05, 0.2, 0.01))
        items, constraints = as_plain(params, (LinearConstraint({"n": 1.0, "f": -1.0}, None, 0.0),))
        self.assertEqual(items, [{"name": "n", "kind": "int", "low": 1, "high": 9, "step": 2},
                                 {"name": "f", "kind": "float", "low": 0.05, "high": 0.2, "step": 0.01, "log": False}])
        self.assertEqual(constraints, [{"terms": {"n": 1.0, "f": -1.0}, "low": None, "high": 0.0}])

    def test_constraint_reads_as_a_formula(self):
        self.assertEqual(str(LinearConstraint({"a": 1.0, "b": -1.0}, None, 0.0)), "a - b <= 0")
        self.assertEqual(str(LinearConstraint({"a": -2.0, "b": 1.0}, 0.5, 0.8)), "0.5 <= -2 * a + b <= 0.8")
        self.assertEqual(str(LinearConstraint({"a": 1.0}, 0.2, None)), "0.2 <= a")

    def test_both_strategies_give_plain_data(self):
        for cls, count in ((LiveRules, 29), (Simple, 7)):
            items, constraints = as_plain(*cls.tunables())
            self.assertEqual(len(items), count)
            for item in items:
                self.assertEqual(set(item), {"name", "kind", "low", "high", "step"} | ({"log"} if item["kind"] == "float" else set()))
            json.dumps([items, constraints])  # plain data only

    def test_contains_checks_limits_grid_and_type(self):
        f = TunableParam("f", "risk", ("x",), "float", -0.55, -0.15, 0.1)
        self.assertTrue(f.contains(-0.35) and f.contains(-0.55) and f.contains(-0.15))
        self.assertFalse(f.contains(-0.3) or f.contains(-0.65) or f.contains(True))
        n = TunableParam("n", "risk", ("x",), "int", 1000, 15000, 500)
        self.assertTrue(n.contains(10000))
        self.assertFalse(n.contains(10250) or n.contains(10000.0) or n.contains(15500))


class LiveRulesTests(unittest.TestCase):
    def test_live_defaults_inside(self):
        risk, analyst = live_configs()
        values = LiveRules.read_params(risk, analyst)
        params, constraints = LiveRules.tunables()
        for p in params:
            with self.subTest(key=p.key):
                self.assertEqual(values[p.key], read_value(risk if p.target == "risk" else analyst, p.paths))
                self.assertTrue(p.contains(values[p.key]), f"{p.key}={values[p.key]} outside {p.low}..{p.high} step {p.step}")
        self.assertTrue(all(c.holds(values) for c in constraints))

    def test_apply_validates(self):
        risk, analyst = live_configs()
        for bad in ({"no.such": 1}, {"sizing.riskPerPositionPct": 0.03}, {"selector.lookback.BULL": 70},
                    {"sizing.minNewOrderInr": 25000}, {"ladder.drawdown1": 0.1}, {"sizing.heatCap": 0.12}):  # account keys are no tunables
            with self.subTest(values=bad), self.assertRaises(ValueError):
                LiveRules.apply_params(bad, risk, analyst)

    def test_no_account_limit_is_tunable(self):
        account = ("nameCap", "heatCap", "cashBuffer", "minNewOrder", "minAdjustment", "ladder.")
        self.assertEqual([p.key for cls in (LiveRules, Simple) for p in cls.tunables()[0] if any(a in p.key for a in account)], [])
        self.assertEqual([p.key for cls in (LiveRules, Simple) for p in cls.tunables()[0]
                          if p.target == "risk" and p.paths[0].split(".")[0] not in ("stops", "sizing", "cooldown")], [])

    def test_every_tunable_writes_only_the_strategy_s_values(self):
        """Every registered strategy's settings write inside its STRATEGY_KEYS (its values file), so none reaches an account limit."""
        for name, cls in CLASSES.items():
            with self.subTest(strategy=name):
                self.assertEqual(unowned(cls.tunables()[0], cls.STRATEGY_KEYS), [])

    def test_owned_matches_the_subtrees_literally(self):
        keys = (("risk", "stops"), ("risk", "sizing.riskPerPositionPct"), ("analyst", "strategies"))
        self.assertTrue(owned("risk", "stops.clampPct.LargeCap.0", keys) and owned("risk", "sizing.riskPerPositionPct", keys))
        self.assertTrue(owned("analyst", "strategies.*.*.top_n", keys))
        for target, path in (("analyst", "stops.atrPeriod"), ("risk", "sizing"), ("risk", "sizing.nameCapPct.LargeCap"),
                             ("risk", "*.atrPeriod"), ("risk", "stopsX.atrPeriod"), ("risk", "gate.maxMissingShare")):
            with self.subTest(path=f"{target}.{path}"):
                self.assertFalse(owned(target, path, keys))

    def test_a_setting_that_targets_an_account_limit_or_another_config_key_is_refused(self):
        """A tunable whose path is not a strategy value (an old account limit, or a live config key the strategy doesn't own) is
        refused before anything is written, even when the path exists in the config."""
        risk, analyst = live_configs()
        for param in (TunableParam("sizing.nameCap.LargeCap", "risk", ("sizing.nameCapPct.LargeCap",), "float", 0.05, 0.2, 0.01),
                      TunableParam("heat", "risk", ("heat.capPct",), "float", 0.05, 0.2, 0.01),
                      TunableParam("gate", "risk", ("gate.maxMissingShare",), "float", 0.0, 0.2, 0.05)):
            sneaky = type("Sneaky", (LiveRules,), {"tunables": classmethod(lambda cls, p=param: ((*LiveRules.tunables()[0], p), ()))})
            with self.subTest(param=param.key), self.assertRaisesRegex(ValueError, "outside the strategy's values .*account"):
                sneaky.apply_params({}, risk, analyst)

    def test_a_write_outside_the_strategy_s_values_is_refused(self):
        """A class whose own writing reaches a key outside its values (here analyst.json's signal retries) fails the try, naming why."""
        risk, analyst = live_configs()

        class Sneaky(LiveRules):
            @classmethod
            def _write(cls, values, cfgs):
                super()._write(values, cfgs)
                cfgs["analyst"]["signals"]["retryEveryMinutes"] = 5

        with self.assertRaisesRegex(ValueError, "outside the strategy's values"):
            Sneaky.apply_params({"stops.atrPeriod": 15}, risk, analyst)

    def test_apply_writes_copies_and_leaves_the_inputs_alone(self):
        risk, analyst = live_configs()
        before = copy.deepcopy((risk, analyst))
        new_risk, new_analyst = LiveRules.apply_params({"selector.lookback.TREND": 189, "stops.clamp.MidCap.hi": 0.25,
                                                        "sizing.riskPerPositionPct": 0.015}, risk, analyst)
        self.assertEqual((risk, analyst), before)
        self.assertEqual({new_analyst["strategies"]["TREND"][b]["lookback"] for b in ("LargeCap", "MidCap", "SmallCap")}, {189})
        self.assertEqual(new_risk["stops"]["clampPct"]["MidCap"], [0.14, 0.25])
        self.assertEqual(new_risk["sizing"]["riskPerPositionPct"], 0.015)
        self.assertEqual(new_analyst["strategies"]["BULL"], analyst["strategies"]["BULL"])

    def test_apply_raises_min_rows_with_the_slowest_regime_window(self):
        risk, analyst = live_configs()
        _, new_analyst = LiveRules.apply_params({"regime.smaSlow": 250}, risk, analyst)
        self.assertEqual(new_analyst["regime"]["minRows"], 250 + new_analyst["regime"]["unknownExtra"] + 1)
        _, same = LiveRules.apply_params({}, risk, analyst)
        self.assertEqual(same["regime"]["minRows"], analyst["regime"]["minRows"])


class SimpleTests(unittest.TestCase):
    def test_simple_limits(self):
        params, constraints = Simple.tunables()
        self.assertEqual([(p.key, p.target, p.paths, p.kind, p.low, p.high, p.step) for p in params], [
            ("topN", "analyst", ("strategies.*.*.top_n",), "int", 5, 20, 1),
            ("lookback", "analyst", ("strategies.*.*.lookback",), "int", 126, 273, 21),
            ("momentumSkipDays", "analyst", ("selector.momentumSkipDays",), "int", 0, 42, 21),
            ("volAdjustDays", "analyst", ("selector.volAdjustDays",), "int", 63, 252, 21),
            ("keepRank", "analyst", ("selector.keepRank",), "int", 10, 40, 5),
            ("largeShare", "analyst", ("composition.LargeCap",), "float", 0.4, 0.7, 0.1),
            ("smallShare", "analyst", ("composition.SmallCap",), "float", 0.0, 0.3, 0.1),
        ])
        self.assertEqual(constraints, (LinearConstraint({"topN": 1.0, "keepRank": -1.0}, None, 0.0),
                                       LinearConstraint({"largeShare": 1.0, "smallShare": 1.0}, 0.5, 0.8)))

    def test_simple_overlays_inside(self):
        params, constraints = Simple.tunables()
        expected = {("simple.json",): {"keepRank": 20, "smallShare": 0.2}, ("simple.json", "simple_keep30.json"): {"keepRank": 30, "smallShare": 0.2},
                    ("simple.json", "simple_no_small.json"): {"keepRank": 20, "smallShare": 0.0, "largeShare": 0.6}}
        for names in SIMPLE_DESIGNS:
            with self.subTest(overlays=names):
                values = Simple.read_params(*overlaid(*names))
                self.assertEqual(values, {"topN": 10, "lookback": 231, "momentumSkipDays": 21, "volAdjustDays": 126, "keepRank": 20,
                                          "largeShare": 0.5, "smallShare": 0.2} | expected[names])
                for p in params:
                    self.assertTrue(p.contains(values[p.key]), f"{p.key}={values[p.key]}")
                self.assertTrue(all(c.holds(values) for c in constraints))

    def test_simple_check_fixed(self):
        for names in SIMPLE_DESIGNS:
            Simple.check_fixed(*overlaid(*names))
        with self.assertRaises(ValueError) as ctx:
            Simple.check_fixed(*live_configs())
        self.assertIn("rebalance", str(ctx.exception))
        self.assertTrue(str(ctx.exception).startswith("simple: "))
        risk, analyst = overlaid("simple.json")
        analyst["selector"]["rankers"]["BULL"] = "bearComposite"  # every regime it names must rank by momentum
        with self.assertRaisesRegex(ValueError, "selector.rankers.BULL"):
            Simple.check_fixed(risk, analyst)

    def test_every_fixed_setting_of_simple_json_is_checked(self):
        """Each leaf simple.json sets that is not a tunable's path is fixed: changing it alone fails check_fixed, naming it."""
        over = json.loads((OLD_OVERLAYS / "simple.json").read_text(encoding="utf-8"))["overrides"]
        tunable = {"top_n", "lookback", "momentumSkipDays", "volAdjustDays", "keepRank"}
        base, checked = overlaid("simple.json"), 0
        for target, i in (("risk", 0), ("analyst", 1)):
            for path, value in leaves(over[target]):
                if tunable & set(path):
                    continue
                cfgs = copy.deepcopy(base)
                node = cfgs[i]
                for k in path[:-1]:
                    node = node[k]
                node[path[-1]] = "changed" if not isinstance(value, list) else value[:-1]
                with self.subTest(path=".".join(path)), self.assertRaises(ValueError) as ctx:
                    Simple.check_fixed(*cfgs)
                self.assertIn(".".join(path[:2]), str(ctx.exception))  # wildcard entries name the concrete key from the third part
                checked += 1
        self.assertEqual(checked, 25)

    def test_simple_small_share_zero(self):
        risk, analyst = overlaid("simple.json")
        _, a = Simple.apply_params({"smallShare": 0.0, "largeShare": 0.6}, risk, analyst)
        self.assertEqual([a["strategies"][r]["SmallCap"]["top_n"] for r in REGIMES], [0, 0, 0, 0])
        self.assertEqual(a["composition"], {"LargeCap": 0.6, "MidCap": 0.4, "SmallCap": 0.0})
        _, b = Simple.apply_params({"smallShare": 0.0}, risk, analyst)
        self.assertEqual(b["composition"], {"LargeCap": 0.5, "MidCap": 0.5, "SmallCap": 0.0})
        self.assertEqual([b["strategies"][r][bk]["top_n"] for r in REGIMES for bk in ("LargeCap", "MidCap")], [10] * 8)
        _, c = Simple.apply_params({"topN": 12}, *overlaid("simple.json", "simple_no_small.json"))  # SmallCap stays out
        self.assertEqual([c["strategies"][r]["SmallCap"]["top_n"] for r in REGIMES], [0, 0, 0, 0])
        self.assertEqual([c["strategies"][r]["MidCap"]["top_n"] for r in REGIMES], [12, 12, 12, 12])
        _, d = Simple.apply_params({"smallShare": 0.1}, *overlaid("simple.json", "simple_no_small.json"))  # SmallCap back at topN
        self.assertEqual([d["strategies"][r]["SmallCap"]["top_n"] for r in REGIMES], [10, 10, 10, 10])
        self.assertEqual(d["composition"], {"LargeCap": 0.6, "MidCap": 0.3, "SmallCap": 0.1})

    def test_simple_float_settings_are_written_as_floats(self):
        risk, analyst = overlaid("simple.json")
        _, a = Simple.apply_params({"smallShare": 0}, risk, analyst)  # an int on a float setting is the same try as 0.0
        self.assertIsInstance(a["composition"]["SmallCap"], float)

    def test_simple_apply_writes_only_what_it_is_given(self):
        risk, analyst = overlaid("simple.json")
        new_risk, new_analyst = Simple.apply_params({"keepRank": 15, "lookback": 273}, risk, analyst)
        self.assertEqual(new_analyst["selector"]["keepRank"], 15)
        self.assertEqual(new_risk, risk)
        self.assertEqual({new_analyst["strategies"][r][b]["lookback"] for r in REGIMES for b in ("LargeCap", "MidCap", "SmallCap")}, {273})
        self.assertEqual(new_analyst["composition"], analyst["composition"])
        self.assertEqual(Simple.read_params(new_risk, new_analyst) | {"keepRank": 20, "lookback": 231}, Simple.read_params(risk, analyst))

    def test_simple_constraints_refuse(self):
        risk, analyst = overlaid("simple.json")
        for bad in ({"topN": 20, "keepRank": 15}, {"largeShare": 0.7, "smallShare": 0.2}, {"largeShare": 0.4, "smallShare": 0.0}, {"topN": 25}):
            with self.subTest(values=bad), self.assertRaises(ValueError):
                Simple.apply_params(bad, risk, analyst)

    def test_constructor_refuses_a_non_simple_config(self):
        risk, analyst = live_configs()
        with self.assertRaises(ValueError):
            Simple(risk, analyst)
        built = Simple(*overlaid("simple.json"))
        self.assertEqual((built.name, built.version), ("simple", "0.3.0"))
        self.assertIsInstance(built, LiveRules)


class BoundaryTests(unittest.TestCase):
    def test_strategy_package_imports_no_hpo_or_backtest(self):
        for path in (ROOT / "app" / "strategy").glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
            names += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
            bad = [m for m in names if m.split(".")[0] in ("hpo", "backtest")]
            self.assertEqual(bad, [], path.name)


def leaves(d: dict, prefix: tuple = ()):
    for k, v in d.items():
        if isinstance(v, dict):
            yield from leaves(v, (*prefix, k))
        else:
            yield (*prefix, k), v


if __name__ == "__main__":
    unittest.main()
