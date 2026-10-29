#!/usr/bin/env python3
"""G4 — a phase is complete when its evidence is complete.

`phase_completed` is a claim. This gate refuses the claim unless the phase
actually contains work: at least one evidence event emitted inside that phase,
and a plan with a real acceptance count for the phases that need one. An agent
cannot write `[SKIP: 理由]` and walk past — the skip has to be a real
`blocked_set` with an anchor, or the phase is not complete.

Refuses: phase_completed with no work in that phase · plan_drafted with
ac_count 0 on a development run.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, has, run_cli, filter_issue_events, _issue_key_of  # noqa: E402

GATE_ID = "G4"
GATE_NAME = "checklist_completeness"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test")
GATE_STOPS = "marking a phase done when it contains no work"
BOUNCE_TARGET = "orchestrator"

# Events that prove a phase did something. Administrative bookkeeping does not
# count: a phase cannot be completed by completing it.
EVIDENCE_ACTIONS = {
    "P0": ("task_started", "context_read"),
    "P1": ("plan_drafted", "plan_reviewed"),
    "P2": ("code_changed", "code_compiled"),
    "P3": ("test_run",),
    "P4": ("test_run", "review_verdict", "iteration_completed"),
    "P5": ("iteration_completed", "retry_attempt"),
    "P6": ("pr_created", "pr_merged", "handoff_enqueued"),
    "P7": ("hard_gates_run", "writeback", "escalate_request"),
    "K1": ("context_read", "plan_drafted"),
    "M-1": ("escalate_request", "blocked_set", "retry_attempt"),
}
COMPLETABLE = set(EVIDENCE_ACTIONS)


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    problems: list[str] = []

    for done in events_with(events, "phase_completed"):
        data = done.get("data") or {}
        # The event's own `phase` is the validated one; `data.phase` is not
        # checked by trace_writer at all. A mismatch used to `continue` past
        # the whole check -- a rubber stamp that dodges inspection by lying
        # about which phase it is stamping.
        phase = done.get("phase")
        claimed = data.get("phase")
        if claimed is not None and claimed != phase:
            problems.append(
                f"phase_completed at seq {done.get('seq')} says phase "
                f"{claimed!r} in its data but is recorded as {phase!r}"
            )
        if phase not in COMPLETABLE:
            continue
        # Evidence must already have existed when the phase was closed.
        # Scanning the whole phase let the work happen afterwards and the
        # stamp go on first -- which is the opposite of what this gate's own
        # hint says to do.
        done_seq = done.get("seq")
        in_phase = []
        for e in events:
            if e.get("phase") != phase or e.get("action") == "phase_completed":
                continue
            s = e.get("seq")
            if (isinstance(done_seq, int) and isinstance(s, int)
                    and not isinstance(done_seq, bool) and not isinstance(s, bool)
                    and s > done_seq):
                continue
            in_phase.append(e)
        allowed = set(EVIDENCE_ACTIONS[phase])
        if not any(e.get("action") in allowed for e in in_phase):
            problems.append(
                f"phase {phase} marked completed at seq {done.get('seq')} "
                f"but had none of {sorted(allowed)} before that"
            )
        if data.get("duration_sec") is not None:
            try:
                if float(data["duration_sec"]) <= 0:
                    problems.append(f"phase {phase} completed with duration_sec={data['duration_sec']}")
            except (TypeError, ValueError):
                problems.append(f"phase {phase} has a non-numeric duration_sec")

    if has(events, "code_changed"):
        for p in events_with(events, "plan_drafted"):
            ac = (p.get("data") or {}).get("ac_count")
            try:
                if int(ac) <= 0:
                    problems.append("plan_drafted with ac_count<=0 on a development run")
            except (TypeError, ValueError):
                problems.append("plan_drafted.ac_count is not a positive integer")

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="emit the phase's evidence events before phase_completed; "
                 "an unearned skip is a blocked_set with an anchored reason",
            detail={"problems": problems},
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence="every completed phase carries its evidence")


def self_test() -> list[Case]:
    return [
        Case("phase-with-work", [
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
            {"action": "phase_completed", "actor": "dev", "phase": "P2",
             "data": {"phase": "P2", "duration_sec": 12}},
        ], True),
        Case("phase-rubber-stamped", [
            {"action": "phase_completed", "actor": "dev", "phase": "P2",
             "data": {"phase": "P2", "duration_sec": 12}},
        ], False),
        Case("phase-zero-duration", [
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
            {"action": "phase_completed", "actor": "dev", "phase": "P2",
             "data": {"phase": "P2", "duration_sec": 0}},
        ], False),
        Case("dev-plan-without-ac", [
            {"action": "plan_drafted", "actor": "dev", "phase": "P1",
             "data": {"path": "task/plan.md", "sections": 4, "ac_count": 0}},
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
        ], False),
        Case("dev-plan-with-ac", [
            {"action": "plan_drafted", "actor": "dev", "phase": "P1",
             "data": {"path": "task/plan.md", "sections": 4, "ac_count": 3}},
            {"action": "code_changed", "actor": "dev", "phase": "P2",
             "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}},
        ], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
