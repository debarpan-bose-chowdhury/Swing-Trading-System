"""The verdict over every layer: each layer's answer read against the contract, the machine's free disk, the worst status and the
exit code (ok and degraded 0, failed 1, could not tell 3), and the lines the health check prints."""

from collections.abc import Sequence
from dataclasses import dataclass

from health.core.model import MACHINE, Check, LayerReport, Malformed, Status, parse, worst
from health.core.ports import Answer, DiskProbe, LayerProbe, LayerSpec

OK, FAILED, GATE = 0, 1, 3  # = health.errors (core imports nothing outside itself and the standard library)
GIB = 1024**3
NO_COMMAND = ("invalid choice: 'health'", "cannot be directly executed")  # argparse without the subcommand; a package with no __main__


@dataclass(frozen=True)
class DiskLimits:
    """Free space below degraded_gb is degraded, below failed_gb failed."""

    degraded_gb: float
    failed_gb: float


def exit_code(status: Status) -> int:
    """The repo's exit code for a verdict: ok and degraded 0, failed 1, could not tell 3."""
    return {Status.FAILED: FAILED, Status.UNKNOWN: GATE}.get(status, OK)


def read_answer(spec: LayerSpec, answer: Answer, mode: str, dry_run: bool) -> LayerReport:
    """A layer's report from its answer. Could not be run, or has no health command: one unknown check. No valid report: one failed
    check naming the contract rule. A valid report whose exit code does not match its own checks gets one more failed check."""
    if answer.error:
        return _one(spec.name, mode, Status.UNKNOWN, answer.error)
    if answer.returncode == FAILED and any(sign in answer.stderr_tail for sign in NO_COMMAND):
        return _one(spec.name, mode, Status.UNKNOWN, f"{spec.module} has no health command yet")
    try:
        report = parse(answer.stdout, spec.name, mode, dry_run)
    except Malformed as e:
        tail = f"; stderr: {answer.stderr_tail}" if answer.stderr_tail else ""
        return _one(spec.name, mode, Status.FAILED, f"no valid health report (exit {answer.returncode}): {e}{tail}")
    if answer.returncode != exit_code(report.status):
        extra = Check("health command", "ready", Status.FAILED,
                      f"exited {answer.returncode}, but its checks say {report.status.value} (exit {exit_code(report.status)})")
        return LayerReport(report.layer, report.mode, (*report.checks, extra), report.paths)
    return report


def _one(layer: str, mode: str, status: Status, detail: str) -> LayerReport:
    return LayerReport(layer, mode, (Check("health command", "ready", status, detail[:300].replace("\n", " ")),))


def machine_checks(paths: Sequence[str], disk: DiskProbe, limits: DiskLimits) -> tuple[Check, ...]:
    """One disk check for each drive under paths (each drive once, naming its folders). A folder that does not exist is left to the
    layer that named it (its own ready check)."""
    drives: dict[str, tuple[object, list[str]]] = {}
    for p in dict.fromkeys(paths):
        v = disk.volume(p)
        if v is not None:
            drives.setdefault(v.key, (v, []))[1].append(p)
    checks = []
    for v, folders in drives.values():
        free = v.free_bytes / GIB
        status = Status.FAILED if free < limits.failed_gb else Status.DEGRADED if free < limits.degraded_gb else Status.OK
        checks.append(Check(f"disk {v.name}", MACHINE, status,
                            f"{free:,.1f} GB free (degraded under {limits.degraded_gb:g}, failed under {limits.failed_gb:g}) for {', '.join(folders)}",
                            {"freeGb": round(free, 1)}))
    return tuple(checks)


@dataclass(frozen=True)
class SystemReport:
    """Every layer's report and the machine's checks."""

    mode: str
    layers: tuple[LayerReport, ...]
    machine: tuple[Check, ...]

    @property
    def status(self) -> Status:
        """The worst of every layer and the machine."""
        return worst([r.status for r in self.layers] + [c.status for c in self.machine])

    @property
    def exit_code(self) -> int:
        """The health check's exit code."""
        return exit_code(self.status)

    def to_dict(self) -> dict:
        """The whole report as JSON (python -m health --json)."""
        return {"mode": self.mode, "status": self.status.value, "exitCode": self.exit_code,
                "layers": [r.to_dict() for r in self.layers], "machine": [c.to_dict() for c in self.machine]}

    def lines(self) -> list[str]:
        """The summary: one line for the verdict, one per layer and for the machine, then each check that is not ok."""
        counts = {s: sum(r.status is s for r in self.layers) for s in Status}
        tally = ", ".join(f"{n} {s.value}" for s, n in counts.items() if n)
        out = [f"health ({self.mode}): {self.status.value}, exit {self.exit_code}: {len(self.layers)} layers ({tally})"]
        width = max([len(r.layer) for r in self.layers] + ([len(MACHINE)] if self.machine else []))
        for r in self.layers:
            out.append(f"  {r.layer:<{width}}  {r.status.value}")
            out += _details(r.checks)
        if self.machine:
            out.append(f"  {MACHINE:<{width}}  {worst([c.status for c in self.machine]).value}")
            out += _details(self.machine)
        return out


def _details(checks: Sequence[Check]) -> list[str]:
    bad = sorted((c for c in checks if c.status is not Status.OK), key=lambda c: -c.status.rank)
    return [f"      {c.status.value:<8} {c.tier:<7} {c.name}: {c.detail}" for c in bad]


def run(specs: Sequence[LayerSpec], probe: LayerProbe, disk: DiskProbe, limits: DiskLimits, mode: str, dry_run: bool, repo: str) -> SystemReport:
    """Ask each layer in turn, then measure the drives under the folders they named and the repo's (ci mode: no machine checks)."""
    reports = tuple(read_answer(s, probe.ask(s, mode, dry_run), mode, dry_run) for s in specs)
    machine = () if mode == "ci" else machine_checks([repo, *(p for r in reports for p in r.paths)], disk, limits)
    return SystemReport(mode, reports, machine)
