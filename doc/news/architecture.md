# News layer: architecture (arc42)

How the news layer is built, for whoever changes it. How to use it is in [guide.md](guide.md); each decision's reasons are in the
[decision records](adr/).

## 1. Introduction and goals

### What it does

Says what one price move was (demerger, bonus, split, crash or rally) from what the exchange and the papers published, with a
confidence, because market actions are not always available in structured form. It gives no ratio, stores nothing and decides
nothing: its caller does.

### Quality goals

| Priority | Goal | How |
|---|---|---|
| 1 | Never confirm what is not so | Two separate publishers, each naming the company, dated near the move, with a ratio that fits it |
| 2 | Never stop the caller | A source that fails is named in the verdict; `verify` does not raise for it |
| 3 | Never confuse "nothing found" with "not asked" | `Verdict.failed` |
| 4 | Easy to add a source | One adapter module and one line in `news.api.SOURCES` |

### Stakeholders

Deba (asks by hand, reads the update's notes); market data (its one caller).

## 2. Constraints

- `news/` imports the standard library and `requests` only; `news/core/` the standard library only; the network is reached in
  `news/adapters/` only (`tests/news/test_boundary.py`).
- Only `marketdata/services/` imports it, through `news.api` (`tests/app/test_conventions.py`), so the read API, the portfolio, the
  risk manager and the live images never load it.
- Free sources without a key.

## 3. Context and scope

```
  marketdata.services (update, backfill, recheck-actions)      you: python -m news verify
                      |                                                  |
                      v                                                  v
                 news.api.verify(Claim) ---> Verdict (kind, confidence, evidence, failed)
                      |
          +-----------+------------+
          v                        v
  NSE announcements        Google News RSS
```

| Neighbour | What passes |
|---|---|
| Market data | in: symbol, company name, day, the move; out: the verdict. The ratio is measured by market data |
| NSE, Google News | the stock and the days round the move, never who asks or what they hold |

## 4. Solution strategy

| Goal | Approach |
|---|---|
| Testable rules | The judging is pure: lines in, verdict out |
| Trust | Headlines are data. They can only choose one of five words; nothing in them is run, stored as a price or followed |

## 5. Building blocks

| File | Holds |
|---|---|
| `news/core/models.py` | `Claim` (the move), `Item` (a published line), `Verdict` |
| `news/core/judge.py` | The rules |
| `news/core/ports.py` | `Source`: what an adapter must do |
| `news/adapters/nse.py`, `google.py` | One source each |
| `news/adapters/web.py` | The one GET: pause, size limit, refusals |
| `news/api.py` | `verify` and the names callers use |
| `news/cli.py`, `errors.py` | The command; its copy of the exit codes and parser |

### The rules (`news/core/judge.py`)

- An item counts when it names the company, is dated from 7 days before to 4 after the move, and has the words of an event. A split
  or bonus whose own ratio is more than 15% off the move does not count.
- Confidence is 1 - 0.5^(separate publishers), the exchange counting as one: one voice gives 0.5 and confirms nothing, two give 0.75
  and do.
- A confirmed demerger, bonus or split beats "crash", because papers call an ex-demerger fall a slump.

## 6. Runtime view

`verify` asks each source in turn, collects its items, notes the ones that failed, and judges. Calls to one host are a pause apart
(NSE 1 s, Google 5 s). NSE's API wants the cookies of its home page: on a 401 or 403 the home page is fetched once and the call
made again. A host that answers 403, 429 or 503 is not asked again by that process, and neither is NSE when the call made
again after the home page still gets 401 or 403.

## 7. Deployment

`Dockerfile.market` copies it beside `marketdata/`. No other image has it. On Beast the scheduled update runs it in market data's
environment; its own environment is for the command and the tests.

## 8. Cross-cutting concepts

- **Errors:** `news.errors.Unavailable` for a source that could not be asked; any other failure of a source is treated the same.
- **Limits:** 20 s a call, 5 MB an answer.
- **Logging:** one warning a failure, with the source, the stock, the day and the reason.

## 9. Decisions

See [adr/](adr/): what the news may confirm (0001), its own uv project (0002).

## 10. Quality scenarios

| Scenario | Response |
|---|---|
| VEDL goes ex-demerger and papers say "crash 60%" | demerger, when two publishers name it |
| ZEEL falls 33% on a called-off merger | crash; market data books no split |
| Google refuses | asked once, then left alone; the verdict says `not asked: google` |
| A source changes its format | named as failed; the other is still read |

## 11. Risks and technical debt

- Two sources, and Google's is unofficial: when it refuses, nothing can be confirmed, and market data falls back to its own rules
  (marketdata ADR 0007). A third source is one adapter.
- The words are English and matched by pattern, so an odd headline can be missed or misread; two publishers must agree for that to
  matter.

## 12. Glossary

| Term | Meaning |
|---|---|
| Move (k) | the close before divided by the day's price |
| Publisher | the paper that wrote a line, or NSE; one publisher is one voice however often it writes |
| Price-only split | a split market data infers from prices because no source lists it |
