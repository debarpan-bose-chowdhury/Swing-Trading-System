"""The shared atomic writer: bytes land whole and text with LF line ends, no temp file is left behind, and the final replace is
retried while Windows still has the file open, giving up with the path named and the temp removed. The JSON reader refuses
a name given twice in one object, at any depth."""

import os

import pytest

from hpo.core import files
from hpo.core.files import DuplicateName, loads_unique, write_bytes_atomic, write_text_atomic


def test_writes_the_text_whole_with_lf_line_ends(tmp_path):
    path = tmp_path / "out" / "a.json"
    assert write_text_atomic(path, "one\ntwo\n") == path
    assert path.read_bytes() == b"one\ntwo\n"
    assert sorted(p.name for p in path.parent.iterdir()) == ["a.json"]


def test_writes_bytes_whole(tmp_path):
    path = tmp_path / "out" / "a.parquet"
    assert write_bytes_atomic(path, b"PAR1\r\n\x00") == path
    assert path.read_bytes() == b"PAR1\r\n\x00"
    assert sorted(p.name for p in path.parent.iterdir()) == ["a.parquet"]


def test_replaces_an_existing_file(tmp_path):
    path = tmp_path / "a.txt"
    path.write_text("old", encoding="utf-8")
    write_text_atomic(path, "new · ü")
    assert path.read_text(encoding="utf-8") == "new · ü"


def test_encoding_is_honoured(tmp_path):
    path = tmp_path / "a.txt"
    with pytest.raises(UnicodeEncodeError):
        write_text_atomic(path, "ü", encoding="ascii")
    assert list(tmp_path.iterdir()) == []


def test_replace_is_retried_while_the_file_is_in_use(tmp_path, monkeypatch):
    path = tmp_path / "tries.json"
    real_replace = os.replace
    failures = [PermissionError("in use"), PermissionError("in use")]
    sleeps = []

    def flaky(source, target):
        if failures:
            raise failures.pop()
        real_replace(source, target)

    monkeypatch.setattr(files.os, "replace", flaky)
    monkeypatch.setattr(files.time, "sleep", sleeps.append)
    write_text_atomic(path, "{}\n")
    assert sleeps == [0.05, 0.1]
    assert path.read_text(encoding="utf-8") == "{}\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tries.json"]


def test_replace_gives_up_naming_the_path(tmp_path, monkeypatch):
    path = tmp_path / "tries.json"
    sleeps = []

    def denied(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(files.os, "replace", denied)
    monkeypatch.setattr(files.time, "sleep", sleeps.append)
    with pytest.raises(PermissionError, match="tries.json"):
        write_text_atomic(path, "{}\n")
    assert sleeps == [0.05, 0.1, 0.2, 0.4, 0.4, 0.4, 0.4, 0.4, 0.4]
    assert list(tmp_path.iterdir()) == []


def test_other_errors_are_not_retried(tmp_path, monkeypatch):
    sleeps = []

    def broken(source, target):
        raise OSError("disk gone")

    monkeypatch.setattr(files.os, "replace", broken)
    monkeypatch.setattr(files.time, "sleep", sleeps.append)
    with pytest.raises(OSError, match="disk gone"):
        write_text_atomic(tmp_path / "a.txt", "x")
    assert sleeps == []
    assert list(tmp_path.iterdir()) == []


def test_loads_unique_refuses_a_name_given_twice_at_any_depth():
    assert loads_unique('{"a": {"b": 1}, "c": [{"d": 2}]}') == {"a": {"b": 1}, "c": [{"d": 2}]}
    for text, name in (('{"a": 1, "a": 2}', "a"), ('{"x": [{"b": 1, "b": 1}]}', "b")):
        with pytest.raises(DuplicateName) as raised:
            loads_unique(text)
        assert raised.value.args == (name,)
