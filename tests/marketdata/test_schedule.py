"""The Task Scheduler helper: the task's XML (three triggers, the settings of spec 6.9, the exact command) and the schtasks calls, made
through a fake runner: no schtasks is ever run here."""

import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from marketdata.services import schedule

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
REPO = PureWindowsPath(r"C:\Users\deba\OneDrive - Personal\swing-trading-system")
PYTHON = REPO / "marketdata" / ".venv" / "Scripts" / "python.exe"


def parsed(xml: str) -> ET.Element:
    return ET.fromstring(xml.encode("utf-16"))


def text(root: ET.Element, path: str) -> str:
    found = root.find(path, NS)
    assert found is not None, path
    return (found.text or "").strip()


def test_task_xml_settings():
    xml = schedule.task_xml(schedule.python_cmd(REPO, on_windows=True), REPO, user=r"BEAST\deba")
    assert xml.startswith('<?xml version="1.0" encoding="UTF-16"?>')
    root = parsed(xml)
    assert root.tag == f"{{{NS['t']}}}Task" and root.get("version") == "1.2"
    triggers = list(root.find("t:Triggers", NS))
    assert [t.tag.split("}")[1] for t in triggers] == ["CalendarTrigger", "BootTrigger", "LogonTrigger"]
    daily = triggers[0]
    assert text(daily, "t:StartBoundary").endswith("T20:30:00+05:30")  # IST, whatever the PC's own time zone
    assert text(daily, "t:ScheduleByDay/t:DaysInterval") == "1"
    # every 30 minutes for 3 hours (20:30 to 23:30 IST): a late NSE file, a today-only list or a failed run gets the evening's retries,
    # whatever RestartOnFailure makes of the exit code; Repetition first, in the order Task Scheduler exports a CalendarTrigger
    assert [c.tag.split("}")[1] for c in daily] == ["Repetition", "StartBoundary", "Enabled", "ScheduleByDay"]
    assert text(daily, "t:Repetition/t:Interval") == "PT30M" and text(daily, "t:Repetition/t:Duration") == "PT3H"
    assert text(daily, "t:Repetition/t:StopAtDurationEnd") == "false"
    assert text(triggers[2], "t:UserId") == r"BEAST\deba"
    assert text(root, "t:Principals/t:Principal/t:LogonType") == "S4U" and text(root, "t:Principals/t:Principal/t:UserId") == r"BEAST\deba"
    s = "t:Settings/"
    assert text(root, s + "t:StartWhenAvailable") == "true"
    assert text(root, s + "t:WakeToRun") == "true"
    assert text(root, s + "t:MultipleInstancesPolicy") == "IgnoreNew"  # a boot or logon trigger never starts a second run
    assert text(root, s + "t:ExecutionTimeLimit") == "PT4H"
    assert text(root, s + "t:RestartOnFailure/t:Interval") == "PT30M" and text(root, s + "t:RestartOnFailure/t:Count") == "6"
    assert text(root, s + "t:DisallowStartIfOnBatteries") == "false" and text(root, s + "t:StopIfGoingOnBatteries") == "false"
    assert text(root, "t:Actions/t:Exec/t:Command") == f'"{PYTHON}"'  # the venv's python, quoted (the path has spaces)
    assert text(root, "t:Actions/t:Exec/t:Arguments") == "-m marketdata update --scheduled"
    assert text(root, "t:Actions/t:Exec/t:WorkingDirectory") == str(REPO)  # the repo root, where the marketdata package is found


def test_task_xml_at_and_quoting():
    root = parsed(
        schedule.task_xml([r"C:\Program Files\uv\uv.exe", "run", "--project", r"C:\a&b\marketdata", "python"], PureWindowsPath(r"C:\a&b"), at="21:05")
    )
    assert text(root, "t:Triggers/t:CalendarTrigger/t:StartBoundary").endswith("T21:05:00+05:30")
    assert text(root, "t:Actions/t:Exec/t:Command") == r'"C:\Program Files\uv\uv.exe"'
    assert r"C:\a&b\marketdata" in text(root, "t:Actions/t:Exec/t:Arguments")
    assert root.find("t:Principals/t:Principal/t:UserId", NS) is None  # no user given: schtasks registers it for the caller
    for bad in ("25:00", "8:30", "20:3", "noon"):
        with pytest.raises(ValueError):
            schedule.task_xml(["uv"], REPO, at=bad)


def test_python_cmd_is_the_venv_python_never_uv_run():
    """The task ran `uv run`, which exits 1 or 2 on its own errors and syncs at run time; scheduled tasks call the venv's python."""
    assert schedule.python_cmd(REPO, on_windows=True) == [r"C:\Users\deba\OneDrive - Personal\swing-trading-system\marketdata\.venv\Scripts\python.exe"]
    assert schedule.python_cmd(PurePosixPath("/home/deba/sts"), on_windows=False) == ["/home/deba/sts/marketdata/.venv/bin/python"]


class Runner:
    def __init__(self, code: int = 0):
        self.calls, self.files, self.code = [], [], code

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess:
        self.calls.append(argv)
        if "/XML" in argv:
            path = Path(argv[argv.index("/XML") + 1])
            self.files.append((path, path.read_bytes()))
        return subprocess.CompletedProcess(argv, self.code, "SUCCESS: done" if self.code == 0 else "", "ERROR: Access is denied." if self.code else "")


def test_install_calls_schtasks(capsys):
    xml = schedule.task_xml(schedule.python_cmd(REPO, on_windows=True), REPO)
    runner = Runner()
    assert schedule.install(xml, runner, on_windows=True) == 0
    [argv] = runner.calls
    path, data = runner.files[0]
    assert argv == ["schtasks", "/Create", "/TN", "MarketData Update", "/XML", str(path), "/F"]
    assert data[:2] == b"\xff\xfe" and data.decode("utf-16") == xml  # UTF-16 with its byte order mark, as schtasks /XML requires
    assert ET.fromstring(data).find("t:Settings/t:WakeToRun", NS).text == "true"
    assert not path.exists()  # the temporary file is removed
    assert "SUCCESS" in capsys.readouterr().out


def test_install_failure_returns_1_and_says_why(capsys):
    runner = Runner(code=1)
    assert schedule.install(schedule.task_xml(["uv"], REPO), runner, on_windows=True) == 1
    out = capsys.readouterr()
    assert "Access is denied" in out.out + out.err and "administrator" in (out.out + out.err)
    assert not runner.files[0][0].exists()


def test_show_and_remove_call_schtasks():
    runner = Runner()
    assert schedule.show(runner, on_windows=True) == 0 and schedule.remove(runner, on_windows=True) == 0
    assert runner.calls == [["schtasks", "/Query", "/TN", "MarketData Update", "/V", "/FO", "LIST"], ["schtasks", "/Delete", "/TN", "MarketData Update", "/F"]]


def test_off_windows_nothing_runs_and_each_returns_1(capsys):
    runner = Runner()
    xml = schedule.task_xml(["uv"], REPO)
    assert schedule.install(xml, runner, on_windows=False) == 1
    out = capsys.readouterr().out
    assert "Windows only" in out and xml in out
    assert schedule.show(runner, on_windows=False, xml=xml) == 1 and xml in capsys.readouterr().out
    assert schedule.remove(runner, on_windows=False) == 1 and "Windows only" in capsys.readouterr().out
    assert runner.calls == []
