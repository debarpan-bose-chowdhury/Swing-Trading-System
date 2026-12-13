# 14. A JSON report and one self-contained HTML page, built with the standard library

Date: 2026-12-12

## Status

Accepted (Deba asked for an HTML report plus JSON, design §2 and §9).

## Context

A verdict needs a report that can be read without the code, kept next to the run and compared later. Plotting and templating
libraries would add dependencies (a non-goal), and a page that loads scripts from the internet leaks that a run was opened and
breaks offline.

## Decision

`backtest/engine/report.py` writes `backtest/data/runs/<run>.json` (`schemaVersion` 2, plain JSON types, NaN as null) and the
same name `.html`: one file with inline CSS and inline SVG charts, no scripts and no web addresses (a value holding one is left
out of the page and stays in the JSON). Every piece of text is escaped. The first line is the verdict. Light and dark follow the
reader's `prefers-color-scheme`. Charts draw at most 1,000 points per line. The trade list uses plain `details`/`summary`
elements.

## Consequences

- No new dependency; the page opens anywhere, offline.
- No interactive charts (zoom, hover); the JSON holds every number for other tools.
- The page's look in a real browser, light and dark, is checked by opening a real run's `.html` (guide, parity check).
