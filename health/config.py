"""health/config.json: the layers the health check asks, in order (name, the module whose health command answers, the folder of
its own environment, its time limits) and the machine check's disk limits. Read once per run; an unknown key, a duplicate key or a
bad value is refused as `<file>: <key.path>: <problem>` (CONVENTIONS §5)."""

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

from health.core.ports import LayerSpec
from health.core.verdict import DiskLimits
from health.errors import Refused

DEFAULT = Path(__file__).with_name("config.json")
_NAME = re.compile(r"[a-z][a-z0-9_]*")
_LAYER_KEYS = {"name", "module", "project", "timeoutSeconds", "dryRunTimeoutSeconds"}


@dataclass(frozen=True)
class Config:
    """The layers, in the order they are asked, and the disk limits."""

    layers: tuple[LayerSpec, ...]
    disk: DiskLimits


def load(path: Path = DEFAULT) -> Config:
    """The config at path, checked."""
    try:
        doc = json.loads(path.read_bytes(), object_pairs_hook=lambda pairs: _no_duplicates(pairs, path))
    except OSError as e:
        raise Refused(f"{path}: cannot be read ({e.strerror or e})") from None
    except RecursionError:
        raise Refused(f"{path}: not valid JSON (nested too deeply)") from None
    except ValueError as e:
        raise Refused(f"{path}: {e}") from None
    return parse(doc, str(path))


def parse(doc: object, where: str) -> Config:
    """A config from its JSON document; where names the file in errors."""
    _keys(doc, {"layers", "disk"}, where, "")
    layers = doc["layers"]
    if not isinstance(layers, list) or not layers:
        raise Refused(f"{where}: layers: a non-empty list expected")
    specs = tuple(_layer(item, where, f"layers[{i}]") for i, item in enumerate(layers))
    for attr in ("name", "module"):
        seen = [getattr(s, attr) for s in specs]
        if len(set(seen)) != len(seen):
            raise Refused(f"{where}: layers: {attr} {sorted({v for v in seen if seen.count(v) > 1})[0]!r} repeats")
    disk = doc["disk"]
    _keys(disk, {"degradedBelowGb", "failedBelowGb"}, where, "disk")
    degraded, failed = (_number(disk[k], where, f"disk.{k}") for k in ("degradedBelowGb", "failedBelowGb"))
    if failed > degraded:
        raise Refused(f"{where}: disk.failedBelowGb: {failed:g} is above degradedBelowGb {degraded:g}")
    return Config(specs, DiskLimits(degraded, failed))


def _layer(item: object, where: str, key: str) -> LayerSpec:
    _keys(item, _LAYER_KEYS, where, key)
    for k in ("name", "module", "project"):
        if not isinstance(item[k], str) or not _NAME.fullmatch(item[k]):
            raise Refused(f"{where}: {key}.{k}: {item[k]!r} is not a package name")
    timeout, dry = (_number(item[k], where, f"{key}.{k}") for k in ("timeoutSeconds", "dryRunTimeoutSeconds"))
    if timeout <= 0 or dry <= 0:
        raise Refused(f"{where}: {key}: time limits must be above 0")
    return LayerSpec(item["name"], item["module"], item["project"], timeout, dry)


def _number(value: object, where: str, key: str) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise Refused(f"{where}: {key}: {value!r} is not a number of at least 0")
    return float(value)


def _keys(doc: object, expected: set[str], where: str, key: str) -> None:
    at = f"{key}: " if key else ""
    if not isinstance(doc, dict):
        raise Refused(f"{where}: {at}an object expected")
    if extra := doc.keys() - expected:
        raise Refused(f"{where}: {key + '.' if key else ''}{sorted(extra)[0]}: unknown key")
    if missing := expected - doc.keys():
        raise Refused(f"{where}: {at}missing {', '.join(sorted(missing))}")


def _no_duplicates(pairs: list[tuple[str, object]], path: Path) -> dict:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError(f"duplicate key {sorted({k for k in keys if keys.count(k) > 1})[0]!r}")
    return dict(pairs)
