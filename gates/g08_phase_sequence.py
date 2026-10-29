#!/usr/bin/env python3
"""G8 — a phase does not open until the previous one is evidenced.

Phase progression used to live in prompt prose ("do P1 before P2"), which
nothing could check. This gate holds a table of the strong evidence each phase
requires; if a phase appears in the trace without it, the run may not advance
into a later phase.

Evidence is cut to the phase it belongs to. Judging the ladder against every
action emitted anywhere in the run let one phase borrow another's work: a
`test_run` from P3 satisfied P4, and P7's own `phase_completed` satisfied the
requirement that P7 carry evidence -- which is a phase being completed by
completing it. Each rung now counts only the events whose `phase` field is that
rung, and `phase_completed` is not evidence of anything.

Refuses: a phase inside the run's ladder carries none of its own required
events.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, run_cli, filter_issue_events, _issue_key_of  # noqa: E402

GATE_ID = "G8"
GATE_NAME = "phase_evidence_sequence"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test")
GATE_STOPS = "entering a phase the previous one never earned"
BOUNCE_TARGET = "orchestrator"

# Ordered ladder. Each entry: phase -> the events that must exist by the time
# a later phase appears. M-1 is exempt: it is where failures land, and it can
# happen at any time.
PHASE_ORDER = ("P0", "P1", "P2", "P3", "P4", "P5", "P6", "P7")

PHASE_REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "P0": ("task_started", "context_read"),
    "P1": ("plan_drafted",),
    "P2": ("code_changed", "code_compiled"),
    "P3": ("test_run",),
    "P4": ("review_verdict", "test_run"),
    "P5": ("iteration_completed",),
    "P6": ("pr_created", "handoff_enqueued"),
    "P7": ("writeback", "hard_gates_run", "escalate_request"),
}

EXEMPT = {"M-1", "K1"}


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    present = {e.get("phase") for e in events if e.get("phase") in PHASE_ORDER}
    if not present:
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="no ordered phase in the trace")

    # The ladder runs from the lowest phase this run actually entered to the
    # highest. A follow-up turn that only tests starts at P3 and is not asked
    # to evidence P0-P2 — but a run that starts at P0 and reaches P3 has been
    # through P1 and P2 and must show it.
    low = min(PHASE_ORDER.index(p) for p in present)
    frontier = max(PHASE_ORDER.index(p) for p in present)

    # Each rung is judged on its own events. Borrowing P3's test_run to cover
    # P4 is how a skipped phase looked evidenced.
    actions_in: dict[str, set[str]] = {}
    for e in events:
        ph = e.get("phase")
        if ph in PHASE_ORDER:
            actions_in.setdefault(ph, set()).add(e.get("action"))

    problems: list[str] = []

    for idx in range(low, frontier + 1):
        phase = PHASE_ORDER[idx]
        required = PHASE_REQUIREMENTS[phase]
        if not any(a in actions_in.get(phase, set()) for a in required):
            problems.append(
                f"phase {phase} is inside the run's ladder "
                f"({PHASE_ORDER[low]}..{PHASE_ORDER[frontier]}) but carries none "
                f"of {list(required)} of its own — that is a skipped phase"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="emit the phase's strong evidence before moving on; "
                 "PHASE_REQUIREMENTS is the table, not the prompt",
            detail={"low": PHASE_ORDER[low], "frontier": PHASE_ORDER[frontier],
                    "problems": problems},
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence=f"ladder {PHASE_ORDER[low]}..{PHASE_ORDER[frontier]} "
                               f"carries its evidence")


def self_test() -> list[Case]:
    def e(action: str, phase: str, **data) -> dict:
        return {"action": action, "actor": "dev", "phase": phase, "data": data}

    full = [
        e("task_started", "P0", issue_key="Q1", agent="dev", role="dev"),
        e("plan_drafted", "P1", path="p.md", sections=3, ac_count=2),
        e("code_changed", "P2", files=["a.py"], diff_stat={"additions": 1, "deletions": 0}),
        e("test_run", "P3", cmd="pytest", exit_code=0, log_path="t.log",
          test_count=2, failed_count=0),
    ]
    return [
        Case("ladder-through-P3", full, True),
        Case("skipped-P1-plan", [
            e("task_started", "P0", issue_key="Q1", agent="dev", role="dev"),
            e("code_changed", "P2", files=["a.py"], diff_stat={"additions": 1, "deletions": 0}),
            e("test_run", "P3", cmd="pytest", exit_code=0, log_path="t.log",
              test_count=1, failed_count=0),
        ], False),
        Case("only-P0", [full[0]], True),
        # A follow-up turn that only tests starts its ladder at P3 and is not
        # asked to re-evidence P0-P2 it never owned.
        Case("followup-turn-starts-at-P3", [
            e("test_run", "P3", cmd="pytest", exit_code=0, log_path="t.log",
              test_count=4, failed_count=0),
        ], True),
        # The sharper form: a plan existed but produced nothing, while the run
        # pushed on into code.
        Case("P1-entered-but-empty", [
            e("task_started", "P0", issue_key="Q1", agent="dev", role="dev"),
            {"action": "phase_completed", "actor": "dev", "phase": "P1",
             "data": {"phase": "P1", "duration_sec": 3}},
            e("code_changed", "P2", files=["a.py"], diff_stat={"additions": 1, "deletions": 0}),
        ], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
