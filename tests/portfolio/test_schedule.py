"""The portfolio's own copy of the Task Scheduler helper (portfolio/services/schedule.py, ADR 0010 and 0011): the task's XML (three
triggers, the at-least-once settings, the portfolio environment's own Python) and the schtasks calls, made through a fake runner:
no schtasks is ever run here. The layout is market data's (its ADR 0004), so the two tasks are also compared line for line."""

import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from portfolio import cli
from portfolio.services import schedule

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
REPO = PureWindowsPath(r"C:\Users\deba\OneDrive - Personal\swing-trading-system")
PYTHON = REPO / "portfolio" / ".venv" / "Scripts" / "python.exe"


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
    assert [t.tag.split("}")[1] for t in triggers] == ["CalendarTrigger", "CalendarTrigger", "BootTrigger", "LogonTrigger"]
    daily, last = triggers[0], triggers.pop(1)
    assert text(last, "t:StartBoundary").endswith("T23:58:00+05:30")  # after MCX and NCO close at 23:55
    assert [c.tag.split("}")[1] for c in last] == ["StartBoundary", "Enabled", "ScheduleByDay"]
    assert text(daily, "t:StartBoundary").endswith("T16:30:00+05:30")  # IST, whatever the PC's own time zone
    assert [c.tag.split("}")[1] for c in daily] == ["Repetition", "StartBoundary", "Enabled", "ScheduleByDay"]
    assert text(daily, "t:Repetition/t:Interval") == "PT30M" and text(daily, "t:Repetition/t:Duration") == "PT7H0M"  # to 23:30
    assert text(daily, "t:Repetition/t:StopAtDurationEnd") == "false"
    assert text(triggers[1], "t:Delay") == "PT5M" and text(triggers[2], "t:Delay") == "PT2M"
    assert text(triggers[2], "t:UserId") == r"BEAST\deba"
    assert text(root, "t:Principals/t:Principal/t:LogonType") == "S4U" and text(root, "t:Principals/t:Principal/t:UserId") == r"BEAST\deba"
    s = "t:Settings/"
    assert text(root, s + "t:StartWhenAvailable") == "true"
    assert text(root, s + "t:WakeToRun") == "true"
    assert text(root, s + "t:MultipleInstancesPolicy") == "IgnoreNew"  # a boot or log-on trigger never starts a second run
    assert text(root, s + "t:ExecutionTimeLimit") == "PT4H"
    assert text(root, s + "t:RestartOnFailure/t:Interval") == "PT30M" and text(root, s + "t:RestartOnFailure/t:Count") == "6"
    assert text(root, s + "t:DisallowStartIfOnBatteries") == "false" and text(root, s + "t:StopIfGoingOnBatteries") == "false"
    assert text(root, "t:Actions/t:Exec/t:Command") == f'"{PYTHON}"'  # the portfolio venv's python, quoted (the path has spaces)
    assert text(root, "t:Actions/t:Exec/t:Arguments") == "-m portfolio sync --scheduled"
    assert text(root, "t:Actions/t:Exec/t:WorkingDirectory") == str(REPO)


def test_the_layout_is_market_datas_but_for_the_command_and_its_window():
    """The copy keeps market data's settings: only the command, the start, the retry window, the description and the 23:58 run differ."""
    marketdata = pytest.importorskip("marketdata.services.schedule")  # in the portfolio's own environment market data's copy is there too

    def masked(xml: str) -> list[str]:
        root = parsed(xml)
        calendar = root.findall("t:Triggers/t:CalendarTrigger", NS)
        if len(calendar) == 2:  # ours only: the run after the commodity close
            root.find("t:Triggers", NS).remove(calendar[1])
        for path in ("t:RegistrationInfo/t:Description", "t:Actions/t:Exec/t:Command", "t:Actions/t:Exec/t:Arguments",
                     "t:Triggers/t:CalendarTrigger/t:Repetition/t:Duration", "t:Triggers/t:CalendarTrigger/t:StartBoundary"):
            root.find(path, NS).text = "-"
        return ET.tostring(root, encoding="unicode").splitlines()

    ours = schedule.task_xml(["py"], REPO, at="20:30", user=r"BEAST\deba")
    theirs = marketdata.task_xml(["py"], REPO, at="20:30", user=r"BEAST\deba")
    assert masked(ours) == masked(theirs)


def test_task_xml_at_and_quoting():
    root = parsed(schedule.task_xml([r"C:\Program Files\py\python.exe"], PureWindowsPath(r"C:\a&b"), at="21:05"))
    assert text(root, "t:Triggers/t:CalendarTrigger/t:StartBoundary").endswith("T21:05:00+05:30")
    assert text(root, "t:Actions/t:Exec/t:Command") == r'"C:\Program Files\py\python.exe"'
    assert root.find("t:Principals/t:Principal/t:UserId", NS) is None  # no user given: schtasks registers it for the caller
    for bad in ("25:00", "8:30", "20:3", "noon", "23:15"):
        with pytest.raises(ValueError):
            schedule.task_xml(["py"], REPO, at=bad)


def test_python_cmd_is_the_portfolio_venvs_python():
    assert schedule.python_cmd(REPO, on_windows=True) == [str(PYTHON)]
    assert schedule.python_cmd(PurePosixPath("/home/deba/sts"), on_windows=False) == ["/home/deba/sts/portfolio/.venv/bin/python"]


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
    assert argv == ["schtasks", "/Create", "/TN", "Portfolio Sync", "/XML", str(path), "/F"]
    assert data[:2] == b"\xff\xfe" and data.decode("utf-16") == xml  # UTF-16 with its byte order mark, as schtasks /XML requires
    assert not path.exists()  # the temporary file is removed
    assert "SUCCESS" in capsys.readouterr().out


def test_install_failure_returns_1_and_says_why(capsys):
    runner = Runner(code=1)
    assert schedule.install(schedule.task_xml(["py"], REPO), runner, on_windows=True) == 1
    out = capsys.readouterr()
    assert "Access is denied" in out.out + out.err and "administrator" in (out.out + out.err)
    assert not runner.files[0][0].exists()


def test_show_and_remove_call_schtasks():
    runner = Runner()
    assert schedule.show(runner, on_windows=True) == 0 and schedule.remove(runner, on_windows=True) == 0
    assert runner.calls == [["schtasks", "/Query", "/TN", "Portfolio Sync", "/V", "/FO", "LIST"], ["schtasks", "/Delete", "/TN", "Portfolio Sync", "/F"]]


def test_off_windows_nothing_runs_and_each_returns_1(capsys):
    runner = Runner()
    xml = schedule.task_xml(["py"], REPO)
    assert schedule.install(xml, runner, on_windows=False) == 1
    out = capsys.readouterr().out
    assert "Windows only" in out and xml in out
    assert schedule.show(runner, on_windows=False, xml=xml) == 1 and xml in capsys.readouterr().out
    assert schedule.remove(runner, on_windows=False) == 1 and "Windows only" in capsys.readouterr().out
    assert runner.calls == []


def test_install_refuses_while_the_portfolio_environment_is_missing(tmp_path, monkeypatch, capsys):
    """The task runs portfolio\\.venv's Python: installed before `uv sync --project portfolio`, every start would fail to launch
    and nothing would say so, so install refuses and names the command."""
    monkeypatch.setattr(cli.config, "REPO", tmp_path)
    monkeypatch.setattr(schedule, "windows", lambda: True)
    monkeypatch.setattr(schedule, "install", lambda xml: pytest.fail("installed a task whose Python is missing"))
    assert cli.main(["schedule", "--install"], env={"USERNAME": "deba"}) == 1
    assert "uv sync --frozen --project portfolio" in capsys.readouterr().err
    python = Path(schedule.python_cmd(tmp_path)[0])
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    monkeypatch.setattr(schedule, "install", lambda xml: 0)
    assert cli.main(["schedule", "--install"], env={"USERNAME": "deba"}) == 0
