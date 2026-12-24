# News layer: user guide

How to ask what a price move was, and what the answer is worth. How it is built is in [architecture.md](architecture.md).

## 1. What it does

`news/` answers one question about one stock on one day: what was this price move? It reads the exchange's own announcements
and the papers, and says demerger, bonus, split, crash or rally, with a confidence. It stores nothing, needs no key and no home
folder, and knows nothing of the rest of the system. It never gives a ratio: the caller measures that from prices.

## 2. Install

The news layer is its own uv project (ADR 0002), like the risk manager. In cmd, in the repository folder:

```
uv sync --frozen --project news
```

Market data's update imports it in market data's own environment, which already has all it needs, so the daily run needs nothing new.

## 3. Commands

```
uv run --project news python -m news verify VEDL 2026-04-30 2.67 --name "Vedanta Limited"
uv run --project news python -m news check
```

`verify SYMBOL DAY K [--name NAME]`: K is the close before divided by the day's price, 2 for a halving, 0.5 for a doubling. Give
`--name` as papers write it; without it only the symbol is searched. The answer is one line, then the items it rests on.
`check` (or `--check`) checks the imports and names the sources: no network, no writes.

From code: `from news.api import Claim, verify`; `verify(Claim(symbol, name, day, k))` gives a `Verdict` (`kind`, `confidence`,
`confirmed`, `evidence`, `failed`). It never raises for a source that fails.

## 4. Read the answer

| Confidence | Means |
|---|---|
| 0 | nothing readable was published, or no source could be asked (the line names those) |
| 0.5 | one publisher says so: not confirmed |
| 0.75 | two separate publishers: confirmed |
| more | three (0.88), four (0.94) and so on |

## 5. Who uses it

Market data only (`doc/marketdata/guide.md`, section 8a): before it stores a split only the prices show, on the day of a move over 30%
in a liquid stock, and in `recheck-actions`.

## 6. Run the tests

```
uv run --project news pytest -c news/pyproject.toml tests/news
```

## 7. Known limits

- It reads headlines, not articles. A headline that says neither the company's name nor what happened is not counted.
- Google News is thin for small companies and before about 2012; there "nothing found" is common and proves nothing.
- Google turns away an address that asks too much. Two sources are few: while Google refuses, the exchange alone can confirm nothing.

## 8. Troubleshooting

| You see | Do |
|---|---|
| `not asked: google`, and `HTTP 503` or `HTTP 429` in the log | Google is refusing this address for now. The run did not ask it again. Try later; for one stock, look it up and use `marketdata add-action` |
| `not asked: nse` | NSE's site is down or blocks this network (it blocks most addresses outside India) |
| `nothing found` for a move you know of | Give `--name` as papers write it |

## 9. Exit codes

| Code | Meaning |
|---|---|
| 0 | confirmed, or the check passed |
| 1 | failed or a usage error |
| 3 | not confirmed |
