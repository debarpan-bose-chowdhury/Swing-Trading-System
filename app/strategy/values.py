"""Values files: a strategy's own settings, kept apart from the risk and analyst configs so each setting lives in one place (R4).

A values file is {"risk": {...}, "analyst": {...}} holding exactly the subtrees the strategy class lists in STRATEGY_KEYS, as
(config, dotted path) pairs. split() takes them out of full configs, remove() gives the configs without them, and merge() puts a
values file back into base configs, refusing a key that is in both (naming its dotted path). Nothing here reads or writes a file.
"""

import copy

PARTS = ("risk", "analyst")


def _get(cfg: dict, part: str, path: str):
    node = cfg
    for i, key in enumerate(path.split(".")):
        if not isinstance(node, dict) or key not in node:
            raise ValueError(f"{part}.{'.'.join(path.split('.')[:i + 1])}: missing (a setting the strategy owns)")
        node = node[key]
    return node


def _put(cfg: dict, path: str, value) -> None:
    *parents, last = path.split(".")
    node = cfg
    for key in parents:
        node = node.setdefault(key, {})
    node[last] = value


def split(risk_cfg: dict, analyst_cfg: dict, strategy_cls: type) -> dict:
    """{"risk": {...}, "analyst": {...}}: copies of the subtrees in strategy_cls.STRATEGY_KEYS, nested as in the configs.
    ValueError naming a listed path the configs don't hold."""
    cfgs, out = {"risk": risk_cfg, "analyst": analyst_cfg}, {part: {} for part in PARTS}
    for part, path in strategy_cls.STRATEGY_KEYS:
        _put(out[part], path, copy.deepcopy(_get(cfgs[part], part, path)))
    return out


def remove(risk_cfg: dict, analyst_cfg: dict, strategy_cls: type) -> tuple[dict, dict]:
    """(risk, analyst): copies of the configs without the strategy's subtrees (a parent they leave empty goes too)."""
    cfgs = {"risk": copy.deepcopy(risk_cfg), "analyst": copy.deepcopy(analyst_cfg)}
    for part, path in strategy_cls.STRATEGY_KEYS:
        _get(cfgs[part], part, path)
        keys = path.split(".")
        chain = [cfgs[part]]
        for key in keys[:-1]:
            chain.append(chain[-1][key])
        del chain[-1][keys[-1]]
        for node, key in zip(reversed(chain[:-1]), reversed(keys[:-1]), strict=True):
            if node[key]:
                break
            del node[key]
    return cfgs["risk"], cfgs["analyst"]


def _insert(base: dict, values: dict, where: str) -> None:
    for key, value in values.items():
        path = f"{where}.{key}"
        if key not in base:
            base[key] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(base[key], dict):
            _insert(base[key], value, path)
        else:
            raise ValueError(f"{path}: set in both the config and the strategy's values; a setting lives in one place")


def merge_part(base: dict, values: dict, part: str) -> dict:
    """A copy of one base config (part "risk" or "analyst") with that part of the values file inserted. ValueError naming the
    dotted path of a key set in both, or a part of the values other than risk and analyst."""
    unknown = sorted(set(values) - set(PARTS))
    if unknown:
        raise ValueError(f"values: unknown part {', '.join(unknown)} (only risk and analyst)")
    out = copy.deepcopy(base)
    _insert(out, values.get(part, {}), part)
    return out


def merge(base_risk: dict, base_analyst: dict, values: dict) -> tuple[dict, dict]:
    """(risk, analyst): copies of the base configs with the values file's subtrees inserted (merge_part of each)."""
    return merge_part(base_risk, values, "risk"), merge_part(base_analyst, values, "analyst")
