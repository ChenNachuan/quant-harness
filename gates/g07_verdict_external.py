#!/usr/bin/env python3
"""G7 — a verdict is derived, never self-awarded.

The whole system exists because "I ran the tests and they pass" is a claim.
This gate refuses any pass that is not backed by the two things that make a
pass mean something: a real test run that exited 0, and an independent review
that approved. An agent writing `verdict: pass` into its own trace carries no
weight.

Refuses: a pass verdict with no passing test_run · a pass verdict with no
approved review_verdict · hard_gates_run(all_passed) with nothing run.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, has, run_cli, seqs  # noqa: E402

GATE_ID = "G7"
GATE_NAME = "verdict_from_external_facts"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "an agent grading its own work and calling it a pass"
BOUNCE_TARGET = "review"

PASS_WORDS = {"pass", "passed", "approve", "approved", "ok", "done"}
APPROVED = {"approved", "approved_with_caveats"}


def _is_pass(value) -> bool:
    return str(value or "").strip().lower() in PASS_WORDS


def _passing_tests(events: list[dict]) -> list[dict]:
    out = []
    for e in events_with(events, "test_run"):
        d = e.get("data") or {}
        try:
            if int(d.get("exit_code", 1)) == 0 and int(d.get("failed_count", 1)) == 0:
                out.append(e)
        except (TypeError, ValueError):
            continue
    return out


def check(events: list[dict], workspace=None) -> GateResult:
    problems: list[str] = []

    claims: list[tuple[int, str]] = []
    for e in events_with(events, "iteration_completed"):
        d = e.get("data") or {}
        if _is_pass(d.get("verdict")):
            claims.append((e.get("seq") or 0, f"iteration_completed#seq={e.get('seq')}"))
    for e in events_with(events, "hard_gates_run"):
        d = e.get("data") or {}
        if d.get("all_passed") is True:
            claims.append((e.get("seq") or 0, f"hard_gates_run#seq={e.get('seq')}"))
    for e in events_with(events, "plan_reviewed"):
        d = e.get("data") or {}
        if _is_pass(d.get("verdict")):
            claims.append((e.get("seq") or 0, f"plan_reviewed#seq={e.get('seq')}"))

    if claims:
        good_tests = _passing_tests(events)
        approvals = [e for e in events_with(events, "review_verdict")
                     if str((e.get("data") or {}).get("verdict", "")).lower() in APPROVED]

        for seq, where in claims:
            if not good_tests:
                problems.append(
                    f"{where} claims a pass but no test_run exited 0 with failed_count 0"
                )
                break
            if not approvals:
                problems.append(
                    f"{where} claims a pass but no review_verdict is "
                    f"{sorted(APPROVED)}"
                )
                break

    for e in events_with(events, "hard_gates_run"):
        d = e.get("data") or {}
        if d.get("all_passed") is True and not has(events, "test_run"):
            problems.append("hard_gates_run claims all_passed but nothing was run")

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="emit the evidence and let gates/verdict.py derive the verdict; "
                 "you do not get to award yourself a pass",
            detail={"problems": problems, "claims": [c[1] for c in claims]},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(claims)} pass claim(s), all backed by test and review"
        if claims else "no pass claimed in this run",
    )


def self_test() -> list[Case]:
    good_test = {"action": "test_run", "actor": "dev", "phase": "P3",
                 "data": {"cmd": "pytest", "exit_code": 0, "log_path": "t.log",
                          "test_count": 3, "failed_count": 0}}
    bad_test = {"action": "test_run", "actor": "dev", "phase": "P3",
                "data": {"cmd": "pytest", "exit_code": 1, "log_path": "t.log",
                         "test_count": 3, "failed_count": 2}}
    approval = {"action": "review_verdict", "actor": "review", "phase": "P4",
                "data": {"verdict": "approved", "findings_count": 0, "must_fix_count": 0}}
    reject = {"action": "review_verdict", "actor": "review", "phase": "P4",
              "data": {"verdict": "needs_changes", "findings_count": 2, "must_fix_count": 1}}
    pass_round = {"action": "iteration_completed", "actor": "dev", "phase": "P5",
                  "data": {"round": 1, "verdict": "pass"}}
    all_passed = {"action": "hard_gates_run", "actor": "orchestrator", "phase": "P7",
                  "data": {"all_passed": True, "verification_level": "external"}}

    return [
        Case("no-claim-vacuous", [good_test], True),
        Case("claim-backed-by-both", [good_test, approval, pass_round], True),
        Case("claim-without-passing-test", [bad_test, approval, pass_round], False),
        Case("claim-without-approval", [good_test, reject, pass_round], False),
        Case("all-passed-without-any-test", [all_passed], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
