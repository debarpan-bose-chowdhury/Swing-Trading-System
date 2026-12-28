"""The machine tier's disk probe on this machine."""

from health.adapters.disk import LocalDisk


def test_a_folder_has_a_drive_and_free_space(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    a, b = LocalDisk().volume(str(tmp_path / "a")), LocalDisk().volume(str(tmp_path / "b"))
    assert a.key == b.key and a.name == b.name and a.free_bytes > 0


def test_a_missing_folder_has_none(tmp_path):
    assert LocalDisk().volume(str(tmp_path / "gone")) is None
    (tmp_path / "file").write_text("x")
    assert LocalDisk().volume(str(tmp_path / "file")) is None
