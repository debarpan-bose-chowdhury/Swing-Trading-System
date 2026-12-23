"""marketdata/files.py, the module's copy of app/fileio.py's writer and JSON reader (CONVENTIONS §3): what the shared contract
(tests/hpo/test_fileio_contract.py) tests on app.fileio alone, tested here on marketdata's copy."""

import re

import pytest

from marketdata import files


def test_read_json_names_the_file_in_every_error(tmp_path):
    good, twice, broken, folder = tmp_path / "good.json", tmp_path / "twice.json", tmp_path / "broken.json", tmp_path / "folder"
    good.write_text('{"a": [1]}', encoding="utf-8")
    twice.write_text('{"a": {"b": 1, "b": 2}}', encoding="utf-8")
    broken.write_text('{"a": ', encoding="utf-8")
    folder.mkdir()
    assert files.read_json(good) == {"a": [1]}
    for path, error, text in ((tmp_path / "nope.json", FileNotFoundError, "nope.json: no such file"),
                              (twice, ValueError, "twice.json: b: named twice in one object"),
                              (broken, ValueError, "broken.json: invalid JSON: Expecting value (line 1 column 7)"),
                              (folder, IsADirectoryError, "folder: a folder, not a file")):
        with pytest.raises(error) as raised:
            files.read_json(path)
        assert str(path) in str(raised.value) and text in str(raised.value)


def test_a_write_refused_for_good_says_the_file_is_open_in_another_program(tmp_path, monkeypatch):
    def denied(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(files.os, "replace", denied)
    monkeypatch.setattr(files.time, "sleep", lambda seconds: None)
    with pytest.raises(PermissionError, match=f"^{re.escape(str(tmp_path / 'a.csv'))} is open in another program$"):
        files.write_text_atomic(tmp_path / "a.csv", "x")
    assert list(tmp_path.iterdir()) == []
