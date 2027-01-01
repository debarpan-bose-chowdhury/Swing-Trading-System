"""Suite 10: two things at once. The last defects showed only when two happenings met; here they are made to meet, layer by layer.

Plan, 500 cases (the prefix names the module):
- pairs (S10-PAR, 112): any two happenings in one stock, on one day or one after the other, through the real daily sync.
- guesses (S10-GUE, 57): what the sync guessed (a missed buy, an estimated sale, an inferred split) when the truth arrives, after more trades.
- chain (S10-CHN, 83): one made-up market through store, strategy, risk, record and report; each layer must tell the same facts.
- together (S10-TWO, 70): two programs at the same moment: readers during a write, two writers, one killed at every step.
- sameday (S10-MKT, 73): two facts about one stock on one day in the market data: split and dividend, rename and split, refusal and repair.
- limits (S10-RSK, 67): two rules that bite at once: caps, heat, halts, surveillance, tax deferral, drawdown.
- shown (S10-SEE, 38): what a person reads when two things went wrong: digests, pages and mails name both, and no secret.
"""

from tests.campaign.suite_010 import chain, guesses, limits, locks, pairs, sameday, shown, together  # noqa: F401 - importing a module registers its cases
