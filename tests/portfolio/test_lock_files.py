"""portfolio.files' lock: lock files that are no text or that another program is reading."""

from portfolio import files
from portfolio.errors import Busy
from tests.awkward_locks import check_awkward_lock_files


def test_lock_files_that_are_no_text_or_in_use_are_got_past(tmp_path, monkeypatch):
    check_awkward_lock_files(files, Busy, tmp_path, monkeypatch)
