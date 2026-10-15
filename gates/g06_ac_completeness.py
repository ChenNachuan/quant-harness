#!/usr/bin/env python3
"""G6 — a half-finished acceptance set is not a delivery.

LCL-12: a task to build 24 indicator × 8 market combinations was cut to 8 and
handed over as if complete. The plan declared the criteria; the delivery did
not cover them. This gate compares the declared acceptance count against the
evidence actually produced.

Refuses: plan declares N criteria but fewer than N distinct evidence points
exist · pr_created while the evidence is still short of the plan.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, has, run_cli  # noqa: E402

GATE_ID = "G6"
GATE_NAME = "ac_completeness"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "handing over work that covers only part of the acceptance criteria"
BOUNCE_TARGET = "dev"

# Each of these is one concrete piece of evidence that a criterion was met.
EVIDENCE_EVENTS = ("test_run", "review_verdict", "iteration_completed", "hard_gates_run")


def check(events: list[dict], workspace=None) -> GateResult:
    plans = events_with(events, "plan_drafted")
    if not plans:
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="no plan_drafted; nothing declares an AC count")

    ac_count = 0
    for p in plans:
        try:
            ac_count = max(ac_count, int((p.get("data") or {}).get("ac_count") or 0))
        except (TypeError, ValueError):
            return GateResult(gate=GATE_ID, passed=False,
                              evidence="plan_drafted.ac_count is not an integer",
                              hint="emit ac_count as a positive integer")
    if ac_count <= 0:
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="plan declares no acceptance criteria")

    evidence = [e for e in events if e.get("action") in EVIDENCE_EVENTS]
    covered = len(evidence)
    problems: list[str] = []

    if covered < ac_count:
        problems.append(
            f"plan declares {ac_count} acceptance criteria but only {covered} "
            f"evidence events exist ({', '.join(EVIDENCE_EVENTS)})"
        )
    if has(events, "pr_created") and covered < ac_count:
        problems.append(
            "PR opened while the evidence is still short of the plan — "
            "that is a half-delivery"
        )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="cover every criterion, or set blocked_reason="
                 "ac_partial_needs_split and let the leader decide the cut",
            detail={"ac_count": ac_count, "evidence": covered, "problems": problems},
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence=f"{covered} evidence events cover {ac_count} criteria")


def self_test() -> list[Case]:
    plan = {"action": "plan_drafted", "actor": "dev", "phase": "P1",
            "data": {"path": "task/plan.md", "sections": 5, "ac_count": 3}}
    test = {"action": "test_run", "actor": "dev", "phase": "P3",
            "data": {"cmd": "pytest", "exit_code": 0, "log_path": "t.log",
                     "test_count": 3, "failed_count": 0}}
    rev = {"action": "review_verdict", "actor": "review", "phase": "P4",
           "data": {"verdict": "approved", "findings_count": 0, "must_fix_count": 0}}
    it = {"action": "iteration_completed", "actor": "dev", "phase": "P5",
          "data": {"round": 1, "verdict": "pass"}}
    pr = {"action": "pr_created", "actor": "dev", "phase": "P6",
          "data": {"url": "https://x/pr/1", "target_branch": "develop",
                   "source_branch": "f", "sha": "abc"}}

    return [
        Case("no-plan-vacuous", [test], True),
        Case("plan-covered-by-three", [plan, test, rev, it], True),
        Case("plan-short", [plan, test], False),
        Case("pr-opened-while-short", [plan, test, pr], False),
        Case("pr-after-full-evidence", [plan, test, rev, it, pr], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
