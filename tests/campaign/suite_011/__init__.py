"""Suite 11: recovery and upkeep. What happens rarely and matters most then: a file is lost, the code is newer than the data, the year
turns, the disk is full, old files are cleared away.

Plan, 500 cases (the prefix names the module):
- restore (S11-RST, 107): a record, a risk file, a strategy's memory or the store put back from a backup of some days ago; what is lost is
  named, what the broker and the sources still know comes back, and the next days go on.
- older (S11-OLD, 59): files an older version wrote, read and carried on by this one; files of a newer version are refused, untouched.
- turn (S11-TRN, 91): the year and the tax year turn: trading days, missing holidays, tax rates and exemptions, leap days, yearly figures.
- full (S11-FUL, 76): a write fails at every place a layer writes; the old file stays whole, the message names it, the next run does the rest.
- tidy (S11-TDY, 38): what the clean-ups keep and what they remove, to the day.
- again (S11-AGN, 129): the days after something was put back: the record twice in a month, the owner's files, the Engine's evening, the
  store, the other portfolios of the record.
"""

from tests.campaign.suite_011 import again, full, older, restore, tidy, turn  # noqa: F401 - importing a module registers its cases
