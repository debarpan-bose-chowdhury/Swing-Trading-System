"""The cost rates the tests charge with: the costs block of portfolio/config/costs.json, read as the portfolio reads its costsFile
(a file, never an import of app/: the portfolio's suite runs in its own environment)."""

from pathlib import Path

from portfolio.files import read_json

COSTS = read_json(Path(__file__).resolve().parents[2] / "portfolio" / "config" / "costs.json")["costs"]
