"""The rules (news.core.judge): what counts as a voice, which kind wins, what a headline must say."""

import pytest

from news.api import Claim, Item
from news.core.judge import judge, ratio_in

VEDL = Claim("VEDL", "Vedanta Limited", "2026-04-30", 2.67)
DAY = VEDL.day


def said(*lines: tuple[str, str]) -> list[Item]:
    return [Item(DAY, text, who) for who, text in lines]


def test_one_voice_confirms_nothing_and_two_do():
    one = judge(VEDL, said(("NSE", "VEDL: scheme of demerger effective")))
    assert (one.kind, one.confidence, one.confirmed) == ("demerger", 0.5, False)
    again = judge(VEDL, said(("Mint", "Vedanta demerger: record date"), ("Mint", "Vedanta demerger explained")))
    assert again.confidence == 0.5  # one publisher twice is still one voice
    two = judge(VEDL, said(("NSE", "VEDL: scheme of demerger effective"), ("Mint", "Vedanta shares adjust for demerger")))
    assert (two.kind, two.confidence, two.confirmed) == ("demerger", 0.75, True)


def test_a_confirmed_demerger_beats_more_papers_that_call_it_a_crash():
    v = judge(VEDL, said(("A", "Vedanta demerger today"), ("B", "Vedanta trades ex demerger"), ("C", "Vedanta shares crash 60%"),
                         ("D", "Vedanta plunges"), ("E", "Vedanta tanks")))  # fmt: skip
    assert v.kind == "demerger" and v.confirmed


def test_one_voice_for_a_split_beats_one_for_a_crash():
    """A tie went to whichever item came first, so one paper's "shares fall" ahead of NSE's split notice made the verdict a crash, and
    market data then left a real large split out, which reads as a loss."""
    nestle = Claim("NESTLEIND", "Nestle India", DAY, 10.0)
    v = judge(nestle, said(("Mint", "Nestle India shares fall 90%? No, it is a quirk"), ("NSE", "NESTLEIND: sub-division from Rs 10 to Re 1")))
    assert (v.kind, v.confidence) == ("split", 0.5)


def test_a_crash_is_a_crash():
    zee = Claim("ZEEL", "Zee Entertainment Enterprises Limited", "2024-01-23", 1.49)
    v = judge(zee, [Item("2024-01-23", "Zee Entertainment shares plunge 30% as merger is off", "Mint"), Item("2024-01-23", "Zee Entertainment crashes", "ET")])
    assert (v.kind, v.confirmed) == ("crash", True)


def test_a_split_whose_own_ratio_does_not_match_the_move_does_not_count():
    c = Claim("AAA", "Alpha Widgets Ltd", "2026-01-05", 1.5)
    assert judge(c, [Item("2026-01-05", "Alpha Widgets stock split 1:10 today", "A")]).kind is None
    five = Claim("AAA", "Alpha Widgets Ltd", "2026-01-05", 5.1)
    assert judge(five, [Item("2026-01-05", "Alpha Widgets stock split from Rs 10 to Rs 2", "A")]).kind == "split"


@pytest.mark.parametrize(("text", "kind", "want"), [
    ("split in the ratio 1:5", "split", 5.0), ("a 10-for-1 split", "split", 10.0), ("from Rs 10/- to Rs 2/-", "split", 5.0),
    ("bonus issue 1:1", "bonus", 2.0), ("bonus 1:2", "bonus", 1.5), ("bonus 0:1", "bonus", None), ("bonus issue", "bonus", None),
])  # fmt: skip
def test_ratio_in(text, kind, want):
    assert ratio_in(text, kind) == want


def test_old_items_and_other_companies_are_not_read():
    items = [Item("2026-03-01", "Vedanta demerger approved", "A"), Item(DAY, "Tata Motors demerger", "B"), Item(DAY, "Vedantam school demerger", "C")]
    assert judge(VEDL, items).kind is None


@pytest.mark.parametrize("bad", [("", "2026-01-05", 2.0), ("A", "2026-1-5", 2.0), ("A", "2026-13-01", 2.0),
                                 ("A", "2026-01-05", 0.0), ("A", "2026-01-05", float("inf"))])
def test_a_bad_claim_is_refused(bad):
    with pytest.raises(ValueError, match="a claim needs .*" + (bad[1] if bad[0] else "")):
        Claim(bad[0], None, *bad[1:])


@pytest.mark.parametrize("name, symbol, text, kind", [
    ("Mahindra & Mahindra Limited", "M&M", "Mahindra & Mahindra shares crash", "crash"),
    ("Mahindra & Mahindra Limited", "M&M", "Mahindra and Mahindra shares crash", "crash"),
    ("Mahindra & Mahindra Limited", "M&M", "Tech Mahindra shares crash", None),
    ("Dr. Reddy's Laboratories Limited", "DRREDDY", "Dr Reddy\u2019s shares crash", "crash"),
    ("Dr. Reddy's Laboratories Limited", "DRREDDY", "Shares crash as Dr. Rao resigns", None),
])  # fmt: skip
def test_a_company_is_found_as_papers_write_it(name, symbol, text, kind):
    assert judge(Claim(symbol, name, DAY, 1.25), said(("Mint", text))).kind == kind


def test_a_time_of_day_is_no_ratio():
    assert ratio_in("stock split: trading starts at 10:30 am", "split") is None
    assert ratio_in("9:15 am: ex-split 1:10 today", "split") == 10
    assert ratio_in("bonus 1:10", "bonus") == 1.1


def test_a_bonus_and_a_split_of_one_day_are_read_together():
    text = "Vedanta turns ex-split 1:5 and ex-bonus 1:1"
    assert judge(Claim("VEDL", "Vedanta Limited", DAY, 10.0), said(("Mint", text))).kind == "bonus"
    assert judge(Claim("VEDL", "Vedanta Limited", DAY, 3.0), said(("Mint", text))).kind is None  # neither one nor both


def test_of_two_unconfirmed_facts_the_order_of_the_news_does_not_decide():
    """The one that came first was the verdict (campaign suite 7)."""
    said_ = [("Mint", "Zen Technologies demerger takes effect"), ("ET", "Zen Technologies stock split in the ratio 1:5")]
    claim = Claim("ZENTEC", "Zen Technologies Limited", DAY, 5.0)
    assert [judge(claim, said(*x)).kind for x in (said_, said_[::-1])] == ["demerger", "demerger"]
