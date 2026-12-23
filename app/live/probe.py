"""Probe (manual): fetch the candidate NSE list pages and print the file locations and column names found, never cookies.

A diagnostic: the lists the Risk Manager uses now come from the market data store (marketdata's nse_site source), so run
`python -m app.live.probe --check-nse` when that source's lists look wrong, to see what NSE's pages serve today.
"""

import csv
import io
import json
import re
import sys

from app import cli
from app.live.common import load_config
from app.shared.http import NseClient

NSE_HOME = "https://www.nseindia.com"  # fetched first so the session carries NSE's cookies

# UNVERIFIED candidate pages (NSE blocks scripted requests and no file location was confirmed in the research pass).
CANDIDATES = {
    "asm": "https://www.nseindia.com/api/reportASM?csv=true",
    "gsm": "https://www.nseindia.com/api/reportGSM?csv=true",
    "t2t": "https://nsearchives.nseindia.com/content/equities/series_change.csv",
    "bands": "https://nsearchives.nseindia.com/content/equities/sec_list.csv",
}
LINK = re.compile(r"""["'(]([^"'()\s]+\.(?:csv|json|xlsx?|zip))""", re.I)


def describe(name: str, payload: bytes) -> list[str]:
    """What a fetched page or file shows: JSON keys, CSV header, or the data links an HTML page mentions."""
    text = payload.decode("utf-8-sig", errors="replace")
    head = text.lstrip()[:1]
    if head in "{[":
        try:
            data = json.loads(text)
            rows = data if isinstance(data, list) else next((v for v in data.values() if isinstance(v, list)), [])
            return [f"{name}: JSON {'list' if isinstance(data, list) else 'object keys ' + ', '.join(map(str, data))}"] + (
                [f"{name}: first row columns: {', '.join(map(str, rows[0]))}"] if rows and isinstance(rows[0], dict) else [])
        except ValueError:
            pass
    if head == "<":
        links = sorted(set(LINK.findall(text)))
        return [f"{name}: HTML page, {len(links)} data link(s)"] + [f"{name}:   {link}" for link in links[:20]]
    header = next(csv.reader(io.StringIO(text)), [])
    return [f"{name}: CSV columns: {', '.join(c.strip() for c in header)}"]


def run(argv: list[str]) -> int:
    parser = cli.parser("app.live.probe")
    parser.add_argument("--check-nse", action="store_true", required=True)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--url", action="append", default=[], help="an extra page or file to describe (repeatable)")
    args = parser.parse_args(argv)
    if args.check:
        try:
            load_config("probe")
        except Exception as e:
            print(f"probe: check FAILED: {e!r}", file=sys.stderr)
            return 1
        print("probe: check ok")
        return 0
    cfg = load_config("probe")
    client = NseClient({"maxRetries": cfg["surveillance"]["maxRetries"], "backoffSeconds": cfg["surveillance"]["backoffSeconds"]})
    try:
        client.get(NSE_HOME)  # picks up the session cookies (never printed)
    except Exception as e:  # the home page itself often answers 403 (marketdata/providers/http.py): the sources still answer
        print(f"NSE home page not reachable ({type(e).__name__}); checking the sources anyway")
    targets = dict(CANDIDATES) | {f"url{i}": u for i, u in enumerate(args.url, 1)}
    failed = 0
    for name, url in targets.items():
        try:
            print(*describe(name, client.get(url)), sep="\n")
        except Exception as e:
            print(f"{name}: failed {url}: {type(e).__name__}")
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
