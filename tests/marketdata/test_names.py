"""Symbols as of a day: the read API names each instrument by the symbol it held on its cut, and older symbols lead to it."""

import pandas as pd

from marketdata.core.names import kept_links, names_at, older_names


def links(*rows) -> pd.DataFrame:
    """rows: (old, new, date[, inferred[, refused]])."""
    full = [(*r, *(False, False)[len(r) - 3 :]) for r in rows]
    return pd.DataFrame(full, columns=["old", "new", "date", "inferred", "refused"])


def instruments(*rows) -> pd.DataFrame:
    return pd.DataFrame(rows, columns=["instrument_id", "symbol", "first"])


CHAIN = links(("A", "B", "2010-05-03"), ("B", "C", "2015-06-01"))


def test_a_chain_is_walked_back_to_the_symbol_held_on_the_cut():
    inst = instruments((1, "C", "2008-01-01"))
    assert [names_at(inst, CHAIN, cut)[1] for cut in ("2009-01-01", "2010-05-02", "2010-05-03", "2015-05-29", "2015-06-01", None)] == [
        "A",
        "A",
        "B",
        "B",
        "C",
        "C",
    ]


def test_a_link_before_the_instruments_first_bar_is_not_its_own():
    """A reuser of B (first bar 2016) never held A: the old A -> B link belongs to the company that is C now."""
    inst = instruments((1, "C", "2008-01-01"), (2, "B", "2016-01-04"))
    assert names_at(inst, CHAIN, "2017-01-02") == {1: "C", 2: "B"}
    assert names_at(inst, CHAIN, "2012-01-02")[1] == "B"


def test_refused_links_are_ignored_and_an_exact_link_beats_a_later_inferred_one():
    t = links(("A", "X", "2012-01-02", True), ("A", "B", "2011-01-03"), ("Z", "B", "2009-01-01", False, True))
    kept = kept_links(t)
    assert kept[["old", "new"]].values.tolist() == [["A", "B"]]
    inst = instruments((1, "B", "2005-01-03"))
    assert names_at(inst, kept, "2010-01-01") == {1: "A"}  # the refused Z -> B link never names it Z


def test_older_names_resolve_within_the_cut_only():
    assert older_names(CHAIN, None) == {"A": "C", "B": "C"}
    assert older_names(CHAIN, "2012-01-02") == {"A": "B"}
    assert older_names(CHAIN, "2009-01-01") == {}


def test_two_links_into_one_symbol_walk_back_newest_first():
    t = links(("A", "C", "2010-01-04"), ("B", "C", "2012-01-02"))
    inst = instruments((1, "C", "2005-01-03"))
    assert names_at(inst, t, "2011-01-03")[1] == "B"
    assert names_at(inst, t, "2009-01-01")[1] == "B"  # dates fall along the walk: B -> C is the newest step back; nothing led into B
