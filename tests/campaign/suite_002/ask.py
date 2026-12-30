"""Suite 2's table of answers: one row asks a layer's own code one question and states the answer, worked out by hand."""

from __future__ import annotations

import json
from dataclasses import dataclass

from tests.campaign.bench import SECRET_VARS, Context, case, check


@dataclass(frozen=True)
class Raises:
    """The question must be refused with an error of this kind whose text holds `word`."""

    word: str
    kind: str = "ValueError"


@dataclass(frozen=True)
class Row:
    angle: str
    title: str
    code: str  # the last line sets r
    want: object
    severity: str = "medium"


# what the layer's process prints: {"r": ...}, or {"raised": kind, "text": ...}
FRAME = '''
import math
def _plain(x):
    if x is None or isinstance(x, (str, bool)):
        return x
    if isinstance(x, dict):
        return {str(k): _plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set, frozenset)):
        return [_plain(v) for v in (sorted(x) if isinstance(x, (set, frozenset)) else x)]
    if hasattr(x, "item"):
        return _plain(x.item())
    if isinstance(x, float) and not math.isfinite(x):
        return str(x)
    return x if isinstance(x, (int, float)) else str(x)
try:
    exec(compile(_CODE, "<case>", "exec"), globals())
    print(json.dumps({"r": _plain(r)}))
except Exception as e:
    print(json.dumps({"raised": type(e).__name__, "kinds": [k.__name__ for k in type(e).__mro__], "text": str(e)}))
'''


def same(got: object, want: object, tol: float) -> bool:
    """got equals want: numbers within tol (True is no 1), lists and objects item by item."""
    if isinstance(want, bool) or isinstance(got, bool) or want is None or isinstance(want, str):
        return got is want or (type(got) is type(want) and got == want)
    if isinstance(want, int | float):
        return isinstance(got, int | float) and abs(got - want) <= tol
    if isinstance(want, dict):
        return isinstance(got, dict) and got.keys() == want.keys() and all(same(got[k], v, tol) for k, v in want.items())
    return isinstance(got, list) and len(got) == len(want) and all(same(g, w, tol) for g, w in zip(got, want, strict=True))


def table(prefix: str, first: int, area: str, project: str, prelude: str, rows: list[Row], tol: float = 1e-6) -> None:
    """Register one case per row, numbered from `first`."""
    for n, row in enumerate(rows, first):
        def fn(ctx: Context, row: Row = row) -> None:
            got = ctx.api(project, f"{prelude}\n_CODE = {row.code!r}\n{FRAME}", env=ctx.env(**dict.fromkeys(SECRET_VARS)))
            if isinstance(row.want, Raises):
                check("raised" in got, f"answered {json.dumps(got.get('r'))[:300]} instead of refusing", f"refuse it, naming {row.want.word}")
                check(row.want.kind in got["kinds"] and row.want.word in got["text"], f"{got['raised']}: {got['text'][:300]}",
                      f"a {row.want.kind} that names {row.want.word}")
                return
            check("raised" not in got, f"{got.get('raised')}: {got.get('text', '')[:300]}", "answer, do not fail")
            check(same(got["r"], row.want, tol), f"got {json.dumps(got['r'])[:500]}", f"want {json.dumps(row.want)[:500]}")

        want = f"refused, naming {row.want.word}" if isinstance(row.want, Raises) else f"{json.dumps(row.want)[:200]}"
        case(f"{prefix}-{n:03d}", area=area, angle=row.angle, title=row.title, expected=want, severity=row.severity)(fn)
