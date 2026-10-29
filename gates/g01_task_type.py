#!/usr/bin/env python3
"""G1 — task_type must match what the trace actually did.

The type is derived from the events, never declared. A run that changed code
and opened a PR is a development run and must carry development evidence; a run
that only wrote back to the issue is an analysis run and must not be shipping
code. A self-declared type is ignored entirely.

A run that stopped on a wall is not "unidentified work". `blocked_set` and
`escalate_request` are conclusions — they name what stopped the run and route
it — and a trace of `task_started` + `blocked_set` + `escalate_request` is the
shape of a run that tried and hit something. Calling that `unknown` and then
refusing it for "carries events but none that identify the work" punished the
one outcome the blocked path exists for. It infers `blocked` now, and `blocked`
demands no delivery, because it is not claiming one.

Refuses: analysis declared while code changed · development with no delivery ·
code changed with no test · a trace with events that identify nothing at all.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, has, run_cli, filter_issue_events, _issue_key_of  # noqa: E402

GATE_ID = "G1"
GATE_NAME = "task_type_matches_evidence"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "a run whose declared task_type contradicts the events it emitted"
BOUNCE_TARGET = "orchestrator"


def infer_task_type(events: list[dict]) -> str:
    """Derive the type from facts. There is no input field for it.

    This is the one implementation; `gates/verdict.py` reads it from here. Two
    copies of the same inference drift, and a verdict derived from one shape
    while the gate graded another is a rule with two answers.
    """
    if has(events, "code_changed"):
        return "development"
    if has(events, "pr_created"):
        return "development"
    if has(events, "writeback") or has(events, "handoff_enqueued"):
        return "analysis"
    if has(events, "blocked_set") or has(events, "escalate_request"):
        return "blocked"
    return "unknown"


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    raw = events
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    if raw and not events:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="no event in this trace belongs to the issue being graded "
                     f"(issue_key={issue_key!r}) — refusing to grade an empty slice",
            hint="pass --issue / QUANT_ISSUE_KEY in the spelling the trace's "
                 "task_started.issue_key uses",
        )
    task_type = infer_task_type(events)
    problems: list[str] = []

    if task_type == "development":
        if not has(events, "pr_created") and not has(events, "handoff_enqueued"):
            problems.append("development run has neither pr_created nor handoff_enqueued")
        if not has(events, "test_run"):
            problems.append("development run emitted no test_run")
    elif task_type == "analysis":
        # No branch here for code_changed / pr_created: `infer_task_type`
        # returns `development` the moment either is present, so those two
        # could never co-occur with `analysis`. They were dead code that read
        # like a check.
        pass
    elif task_type == "blocked":
        # A wall is a conclusion, not a blank. It claims no delivery, so it is
        # owed none -- but it must be a wall and not a quiet walk-away.
        if not has(events, "blocked_set") and not has(events, "escalate_request"):
            problems.append("blocked run has neither blocked_set nor escalate_request")
    elif task_type == "unknown":
        if events:
            problems.append("trace carries events but none that identify the work")

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence=f"task_type={task_type}: " + "; ".join(problems),
            hint="derive the type from what you did, then make the evidence match it",
            detail={"task_type": task_type, "problems": problems},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"task_type={task_type} is consistent with {len(events)} events",
        detail={"task_type": task_type},
    )


def self_test() -> list[Case]:
    return [
        Case("analysis-only-writeback", [
            {"action": "task_started", "actor": "review", "phase": "P0",
             "data": {"issue_key": "QUANT-1", "agent": "review", "role": "review"}},
            {"action": "writeback", "actor": "review", "phase": "P7",
             "data": {"field": "note", "value": "x", "target": "multica", "issue_id": "QUANT-1"}},
        ], True),
        Case("analysis-but-code-changed", [
            {"action": "writeback", "actor": "review", "phase": "P7",
             "data": {"field": "note", "value": "x", "target": "multica", "issue_id": "QUANT-1"}},
            {"action": "code_changed", "actor": "review", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
        ], False),
        Case("development-complete", [
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
            {"action": "test_run", "actor": "dev", "phase": "P3",
             "data": {"cmd": "pytest", "exit_code": 0, "log_path": "task/t.log",
                      "test_count": 3, "failed_count": 0}},
            {"action": "pr_created", "actor": "dev", "phase": "P6",
             "data": {"url": "https://x/pr/1", "target_branch": "develop",
                      "source_branch": "f", "sha": "abc"}},
        ], True),
        Case("development-no-test", [
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
            {"action": "pr_created", "actor": "dev", "phase": "P6",
             "data": {"url": "https://x/pr/1", "target_branch": "develop",
                      "source_branch": "f", "sha": "abc"}},
        ], False),
        Case("development-no-delivery", [
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
            {"action": "test_run", "actor": "dev", "phase": "P3",
             "data": {"cmd": "pytest", "exit_code": 0, "log_path": "task/t.log",
                      "test_count": 1, "failed_count": 0}},
        ], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
