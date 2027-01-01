"""Suite 7's table of rules: one row states what must hold for any input, and tries it on many random examples (a fixed seed each)."""

from tests.campaign.suite_002.ask import Row

HOLDS = "holds"
HOLD = '''
import random as _random
def near(a, b, tol=1e-6):
    """a equals b: numbers within tol (relative above 1), lists and objects item by item."""
    import numbers
    if isinstance(a, (bool, str, type(None))) or isinstance(b, (bool, str, type(None))): return type(a) is type(b) and a == b
    if isinstance(a, numbers.Real) and isinstance(b, numbers.Real): return a == b or (a != a and b != b) or abs(a - b) <= tol * max(1.0, abs(a), abs(b))
    if isinstance(a, dict) and isinstance(b, dict): return a.keys() == b.keys() and all(near(a[k], b[k], tol) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)): return len(a) == len(b) and all(near(x, y, tol) for x, y in zip(a, b))
    return bool(a == b)
def hold(f, n=200):
    """f(g) gives (left, right), which must be equal, or True. The first example that breaks the rule is named."""
    for seed in range(n):
        x = f(_random.Random(seed))
        if not (near(*x) if isinstance(x, tuple) else bool(x)): return f"broken by example {seed}: {str(x)[:300]}"
    return "holds"
def refused(f, *a, kind=ValueError, **k):
    try: f(*a, **k)
    except kind: return True
    return False
'''


def law(angle: str, title: str, body: str, severity: str = "high", n: int = 200) -> Row:
    """One rule. body: the lines of f(g), where g is the example's own random source; it returns (left, right) or whether the rule holds."""
    lines = "\n    ".join(body.split("\n"))
    return Row(angle, title, f"def f(g):\n    {lines}\nr = hold(f, {n})", HOLDS, severity)
