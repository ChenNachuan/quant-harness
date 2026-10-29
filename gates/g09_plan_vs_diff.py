#!/usr/bin/env python3
"""G9 — the files you said you would change are the files you changed.

LLMs drift when asked to align a plan against a diff by eye. This gate does it
mechanically: it reads the declared file list from the plan and compares it
with the files actually changed. The reviewer takes the script's output as the
finding and does not go grepping.

The plan file is `plan_drafted.path`. Files are read from the first heading
named `## Files` / `## 文件` / `## Changed`, one path per line, optional `- `/
`* ` bullet.

Refuses: declared-but-missing (said you would change it, did not) ·
actual-but-undeclared (changed it, never said) · plan path that does not exist.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, has, run_cli, filter_issue_events, _issue_key_of  # noqa: E402

GATE_ID = "G9"
GATE_NAME = "plan_matches_diff"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "review")
GATE_STOPS = "a plan that says one thing and a diff that does another"
BOUNCE_TARGET = "plan"

SECTION_RE = re.compile(r"^\s{0,3}#{1,6}\s+(files?|changed|改动|文件|变更)\s*$", re.I)
BULLET_RE = re.compile(r"^\s*[-*+]\s+")
PATHISH_RE = re.compile(r"^[\w./\-]+$")


def declared_files(plan_text: str) -> list[str]:
    out: list[str] = []
    in_section = False
    for line in plan_text.splitlines():
        if SECTION_RE.match(line):
            in_section = True
            continue
        if in_section and re.match(r"^\s{0,3}#{1,6}\s+", line):
            break
        if not in_section:
            continue
        s = BULLET_RE.sub("", line).strip().strip("`").strip()
        if s and PATHISH_RE.match(s):
            out.append(s)
    return out


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    plans = events_with(events, "plan_drafted")
    changes = events_with(events, "code_changed")
    if not plans or not changes:
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="no plan-and-change pair to align")

    root = Path(workspace) if workspace else Path.cwd()
    declared: set[str] = set()
    missing_plan: list[str] = []

    for p in plans:
        rel = str((p.get("data") or {}).get("path", "")).strip()
        if not rel:
            continue
        f = Path(rel)
        if not f.is_absolute():
            f = root / rel
        if not f.is_file():
            missing_plan.append(rel)
            continue
        for d in declared_files(f.read_text(encoding="utf-8")):
            declared.add(d.lstrip("./"))

    actual: set[str] = set()
    for c in changes:
        for f in (c.get("data") or {}).get("files") or []:
            actual.add(str(f).lstrip("./"))

    if not declared:
        # A missing plan file and a plan file with no `## Files` heading are
        # two different failures with two different fixes. Telling someone
        # "add a ## Files section" when the file is not there at all sends
        # them to edit a thing they cannot open.
        if missing_plan:
            return GateResult(
                gate=GATE_ID, passed=False,
                evidence=f"plan file {missing_plan} does not exist — nothing "
                         f"declares what will change",
                hint="write the plan first; `## Files` belongs in it",
                detail={"missing_plan": missing_plan},
            )
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="plan file has no `## Files` section listing what will change",
            hint="declare the files under a `## Files` heading so this can be checked",
            detail={"missing_plan": missing_plan},
        )

    declared_but_missing = sorted(declared - actual)
    actual_but_undeclared = sorted(actual - declared)

    problems: list[str] = []
    if missing_plan:
        problems.append("plan_drafted.path does not exist: " + ", ".join(missing_plan))
    if declared_but_missing:
        problems.append("declared_but_missing: " + ", ".join(declared_but_missing))
    if actual_but_undeclared:
        problems.append("actual_but_undeclared: " + ", ".join(actual_but_undeclared))

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="drift — " + "; ".join(problems),
            hint="either change the declared files or update the plan; "
                 "the reviewer reads this output instead of the diff",
            detail={
                "verdict_hint": "drift",
                "declared_but_missing": declared_but_missing,
                "actual_but_undeclared": actual_but_undeclared,
            },
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence=f"clean — {len(declared)} declared file(s) match the diff",
                      detail={"verdict_hint": "clean"})


def self_test() -> list[Case]:
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="g09-"))
    good = tmp / "plan_ok.md"
    good.write_text("# Plan\n\n## Files\n- src/a.py\n- tests/test_a.py\n", encoding="utf-8")
    partial = tmp / "plan_partial.md"
    partial.write_text("# Plan\n\n## Files\n- src/a.py\n- src/b.py\n", encoding="utf-8")

    def plan(path: Path) -> dict:
        return {"action": "plan_drafted", "actor": "dev", "phase": "P1",
                "data": {"path": str(path), "sections": 2, "ac_count": 1}}

    def code(*files: str) -> dict:
        return {"action": "code_changed", "actor": "dev", "phase": "P2",
                "data": {"files": list(files),
                         "diff_stat": {"additions": 1, "deletions": 0}}}

    return [
        Case("clean", [plan(good), code("src/a.py", "tests/test_a.py")], True,
             workspace=Path(tempfile.gettempdir())),
        Case("declared-but-missing", [plan(partial), code("src/a.py")], False,
             workspace=Path(tempfile.gettempdir())),
        Case("actual-but-undeclared", [plan(good), code("src/a.py", "tests/test_a.py", "src/zz.py")],
             False, workspace=Path(tempfile.gettempdir())),
        Case("no-plan-no-change", [], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
