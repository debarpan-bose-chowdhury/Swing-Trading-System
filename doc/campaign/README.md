# Review campaign

Deba's full review and test campaign (Dec 28 2026): every file reviewed (Ponytail), and test suites run on Beast against the real
system until five suite runs in a row find no defect.

- `progress.md`: every tracked file on main (2de7883) and its review state.
- `findings.md`: the review's findings and their state.
- `tests/campaign/bench.py`, `tests/campaign/__main__.py`: the runner (`python -m tests.campaign --help`).
- `tests/campaign/suite_NNN/`: one package per suite, one module per area.

Flow per suite: cases written while the files are reviewed -> cases reviewed (specialist and Ponytail) -> run on Beast ->
defects -> discussed with Deba -> final design -> fix (PR) -> Ponytail review -> re-run -> next suite, aimed at the defects found
(or a new angle when none were). The run's summary (`C:\ReviewCampaign\suite_NNN\summary.md`) hides amounts and secrets.
