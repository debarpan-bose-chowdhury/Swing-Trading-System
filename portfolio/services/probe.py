"""The broker probe (`python -m portfolio probe`): log in to Angel One and list the field names (and value types, never values) each
read endpoint returns, and flag a field the readers rely on (portfolio.adapters.angelone.EXPECTED) that is missing. Run it by hand
before go-live and after any Angel One change. It writes nothing and sends no email. (It was app.analyst.probe --check-broker
until the old strategy layer was removed: the broker client is the portfolio's, so its probe is too.)"""

from collections.abc import Callable

from portfolio.adapters.angelone import EXPECTED, BrokerError

ENDPOINTS = ("holdings", "positions", "tradebook", "funds")


def describe(rows) -> dict[str, set]:  # noqa: ANN001 - a list of rows, or one dict (funds)
    """field -> set of value type names across the rows (a funds response is one dict)."""
    out: dict[str, set] = {}
    for row in [rows] if isinstance(rows, dict) else rows:
        for key, value in row.items():
            out.setdefault(key, set()).add(type(value).__name__)
    return out


def probe(broker, out: Callable[[str], None] = print) -> int:  # noqa: ANN001 - the logged-in AngelOne client
    """Print each endpoint's row count and field types; the number of problems (endpoint failures and missing expected fields)."""
    problems = 0
    for name in ENDPOINTS:
        try:
            rows = getattr(broker, name)()
        except BrokerError as e:
            out(f"{name}: FAILED {e.code}")
            problems += 1
            continue
        fields = describe(rows)
        out(f"{name}: {1 if isinstance(rows, dict) else len(rows)} row(s)")
        for field in sorted(fields):
            out(f"  {field}: {'/'.join(sorted(fields[field]))}")
        if not fields:
            out("  no rows, so the field names cannot be confirmed now; run again on a day with data")
        elif missing := [f for f in EXPECTED[name] if f not in fields]:
            out(f"  MISSING expected fields: {', '.join(missing)}")
            problems += 1
    return problems
