"""The lifetime try ledger: adding is idempotent per key, the file only grows, its bytes are fixed, a missing file counts
zero, a malformed one is refused, and every add re-reads the file under the lock."""

import json

import pytest

from hpo.core.store import Busy, exclusive_lock
from hpo.core.tries import TryLedger

A = "a" * 64
B = "b" * 64
C = "c" * 64


def test_add_is_idempotent(tmp_path):
    ledger = TryLedger(tmp_path / "tries.json")
    assert ledger.add("LiveRules", [A, A]) == 1
    assert ledger.add("LiveRules", [A]) == 1
    assert ledger.add("LiveRules", [A, B]) == 2
    assert ledger.count("LiveRules") == 2
    assert ledger.keys("LiveRules") == {A, B}
    assert TryLedger(tmp_path / "tries.json").count("LiveRules") == 2


def test_only_grows(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    ledger.add("LiveRules", [A, B])
    path.write_text(json.dumps({"strategies": {"LiveRules": [A]}}), encoding="ascii")
    before = path.read_bytes()

    with pytest.raises(RuntimeError, match="tries ledger shrank"):
        ledger.add("LiveRules", [C])
    assert path.read_bytes() == before


def test_only_grows_after_a_read(tmp_path):
    path = tmp_path / "tries.json"
    TryLedger(path).add("LiveRules", [A, B])
    reader = TryLedger(path)
    assert reader.count("LiveRules") == 2
    path.write_text(json.dumps({"strategies": {"LiveRules": [B]}}), encoding="ascii")

    with pytest.raises(RuntimeError, match="tries ledger shrank"):
        reader.add("Simple", [C])


def test_a_strategy_disappearing_counts_as_shrinking(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    ledger.add("LiveRules", [A])
    ledger.add("Simple", [B])
    path.write_text(json.dumps({"strategies": {"Simple": [B]}}), encoding="ascii")

    with pytest.raises(RuntimeError, match="tries ledger shrank"):
        ledger.add("Simple", [C])


def test_a_deleted_file_counts_as_shrinking(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    ledger.add("LiveRules", [A])
    path.unlink()

    with pytest.raises(RuntimeError, match="tries ledger shrank"):
        ledger.add("LiveRules", [B])
    assert not path.exists()


def test_format(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    ledger.add("Simple", [C, A])
    ledger.add("LiveRules", [B])

    expected = '{\n  "strategies": {\n    "LiveRules": [\n      "' + B + '"\n    ],\n    "Simple": [\n      "' + A + '",\n      "' + C + '"\n    ]\n  }\n}\n'
    assert path.read_bytes() == expected.encode("ascii")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tries.json"]


def test_missing_file_counts_zero(tmp_path):
    ledger = TryLedger(tmp_path / "tries.json")
    assert ledger.count("LiveRules") == 0
    assert ledger.keys("LiveRules") == set()
    assert not (tmp_path / "tries.json").exists()


def test_adding_nothing_new_does_not_rewrite(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    assert ledger.add("LiveRules", []) == 0
    assert not path.exists()

    ledger.add("LiveRules", [A])
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))  # still valid JSON; a rewrite would restore the \n bytes
    before = path.read_bytes()
    assert ledger.add("LiveRules", [A]) == 1
    assert path.read_bytes() == before


def test_add_merges_what_another_run_added(tmp_path):
    path = tmp_path / "tries.json"
    first = TryLedger(path)
    second = TryLedger(path)
    first.add("LiveRules", [A])
    second.add("LiveRules", [B])

    assert first.add("LiveRules", [C]) == 3
    assert TryLedger(path).keys("LiveRules") == {A, B, C}


def test_add_is_refused_while_the_lock_is_held(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    with exclusive_lock(tmp_path / "tries.json.lock"):
        with pytest.raises(Busy):
            ledger.add("LiveRules", [A])
    assert not path.exists()
    assert ledger.add("LiveRules", [A]) == 1
    assert not (tmp_path / "tries.json.lock").exists()


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        "{}",
        '{"strategies": []}',
        '{"strategies": {}, "extra": 1}',
        '{"strategies": {"LiveRules": "abc"}}',
        '{"strategies": {"LiveRules": [1]}}',
        '{"strategies": {"LiveRules": [""]}}',
        '{"strategies": {"": ["abc"]}}',
    ],
)
def test_malformed_file_is_refused(tmp_path, text):
    path = tmp_path / "tries.json"
    path.write_text(text, encoding="ascii")
    ledger = TryLedger(path)

    with pytest.raises(ValueError, match="tries.json"):
        ledger.count("LiveRules")
    with pytest.raises(ValueError, match="tries.json"):
        ledger.add("LiveRules", [A])
    assert path.read_text(encoding="ascii") == text


def test_undecodable_file_is_refused(tmp_path):
    path = tmp_path / "tries.json"
    path.write_bytes(b'{"strategies": {"\xff": []}}')
    with pytest.raises(ValueError, match="tries.json"):
        TryLedger(path).count("LiveRules")


@pytest.mark.parametrize("strategy", ["", "   ", " LiveRules", 3, None])
def test_bad_strategy_names_are_refused(tmp_path, strategy):
    ledger = TryLedger(tmp_path / "tries.json")
    with pytest.raises(ValueError):
        ledger.add(strategy, [A])
    with pytest.raises(ValueError):
        ledger.count(strategy)
    assert not (tmp_path / "tries.json").exists()


@pytest.mark.parametrize("keys", [[""], [None], [7], [A, ""], A])
def test_bad_keys_are_refused(tmp_path, keys):
    ledger = TryLedger(tmp_path / "tries.json")
    with pytest.raises(ValueError):
        ledger.add("LiveRules", keys)
    assert not (tmp_path / "tries.json").exists()
