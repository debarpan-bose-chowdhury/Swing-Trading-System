"""What HPO asks the Evaluator (evaluator.api only): the four overfitting checks, with their limits from evaluator/config.json
overfitting, that gate a study's best try. HPO keeps the search, the ledger and its own caps."""

from hpo.core.ports import OverfittingChecks


def overfitting() -> OverfittingChecks:
    from evaluator import api

    return api.overfitting()
