"""The credentials file: a placeholder the user fills in, kept out of git, read under the environment."""

import subprocess
from pathlib import Path

from marketdata.config import CREDENTIALS_FILE, load_env

FAKE = "ANGEL_API_KEY=fake-key\nANGEL_CLIENT_CODE='FAKE01'\n# a comment\n\nANGEL_MPIN=\"0000\"\nANGEL_TOTP_SECRET=<your TOTP secret>\n"


def test_file_values_fill_what_the_environment_leaves_unset(tmp_path: Path) -> None:
    f = tmp_path / "credentials.env"
    f.write_text(FAKE, encoding="utf-8")
    env = load_env({"ANGEL_API_KEY": "from-env", "OTHER": "x"}, path=f)
    assert env["ANGEL_API_KEY"] == "from-env"  # a set environment variable wins
    assert env["ANGEL_CLIENT_CODE"] == "FAKE01"  # quotes stripped
    assert env["ANGEL_MPIN"] == "0000"
    assert env["OTHER"] == "x"
    assert "ANGEL_TOTP_SECRET" not in env  # still a placeholder: treated as unset


def test_a_placeholder_in_the_environment_does_not_hide_the_file(tmp_path: Path) -> None:
    f = tmp_path / "credentials.env"
    f.write_text("SMTP_USER=me@example.com\n", encoding="utf-8")
    assert load_env({"SMTP_USER": "<set at deployment>"}, path=f)["SMTP_USER"] == "me@example.com"


def test_no_file_means_the_environment_alone(tmp_path: Path) -> None:
    assert load_env({"A": "1"}, path=tmp_path / "absent.env") == {"A": "1"}


def test_the_file_named_by_marketdata_credentials_is_used(tmp_path: Path) -> None:
    f = tmp_path / "elsewhere.env"
    f.write_text("ANGEL_MPIN=1234\n", encoding="utf-8")
    assert load_env({"MARKETDATA_CREDENTIALS": str(f)})["ANGEL_MPIN"] == "1234"


def test_unknown_names_and_bad_lines_are_ignored_without_their_values(tmp_path: Path, caplog) -> None:
    f = tmp_path / "credentials.env"
    f.write_text("PATH=/evil\nnot a line\nANGEL_MPIN=4321\n", encoding="utf-8")
    env = load_env({"PATH": "/usr/bin"}, path=f)
    assert env["PATH"] == "/usr/bin" and env["ANGEL_MPIN"] == "4321"
    assert "/evil" not in caplog.text and "4321" not in caplog.text


def test_the_template_is_committed_and_the_real_file_is_git_ignored() -> None:
    root = Path(__file__).resolve().parents[2]
    template = CREDENTIALS_FILE.with_name("credentials.env.example")
    assert template.is_file()
    names = {line.split("=", 1)[0] for line in template.read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#")}
    assert {"ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_MPIN", "ANGEL_TOTP_SECRET"} <= names
    assert load_env({}, path=template) == {}  # every value in the template is a placeholder
    ignored = subprocess.run(["git", "check-ignore", "-q", str(CREDENTIALS_FILE)], check=False, cwd=root).returncode
    assert ignored == 0
    assert subprocess.run(["git", "check-ignore", "-q", str(template)], check=False, cwd=root).returncode == 1
