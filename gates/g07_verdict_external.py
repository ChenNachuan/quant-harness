#!/usr/bin/env python3
"""G7 — a verdict is derived, never self-awarded.

The whole system exists because "I ran the tests and they pass" is a claim.
This gate refuses any pass that is not backed by the two things that make a
pass mean something: a real test run that exited 0, and an independent review
that approved. An agent writing `verdict: pass` into its own trace carries no
weight.

The backing has to be *current*. A test that passed before the code changed is
evidence about the old code; counting it for a claim made afterwards is how a
stale green vouches for work nobody has run. Each claim is therefore judged
against evidence in the window `(last code_changed before it, the claim]` --
after the code it grades, and not from the future.

`plan_reviewed` is not a work-pass claim. It is a review of a plan, at P2,
before any code exists; folding it in here demanded a passing test and an
approving review of work that has not been written yet.

Refuses: a pass verdict with no passing test_run since the last code change ·
a pass verdict with no approved review_verdict in that same window ·
hard_gates_run(all_passed) with nothing run.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, filter_issue_events, has, run_cli, seqs, _issue_key_of  # noqa: E402

GATE_ID = "G7"
GATE_NAME = "verdict_from_external_facts"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "an agent grading its own work and calling it a pass"
BOUNCE_TARGET = "review"

PASS_WORDS = {"pass", "passed", "approve", "approved", "ok", "done"}
APPROVED = {"approved", "approved_with_caveats"}


def _is_pass(value) -> bool:
    return str(value or "").strip().lower() in PASS_WORDS


def _seq_of(e: dict):
    s = e.get("seq")
    return s if isinstance(s, int) and not isinstance(s, bool) else None


def _is_passing_test(e: dict) -> bool:
    d = e.get("data") or {}
    try:
        return int(d.get("exit_code", 1)) == 0 and int(d.get("failed_count", 1)) == 0
    except (TypeError, ValueError):
        return False


def _last_change_before(events: list[dict], claim_seq) -> int:
    """The seq of the most recent code_changed at or before `claim_seq`.

    Everything from there up to the claim is the window this claim is about:
    evidence older than it grades code that no longer exists.
    """
    floor = 0
    for e in events_with(events, "code_changed"):
        s = _seq_of(e)
        if s is not None and claim_seq is not None and s <= claim_seq and s > floor:
            floor = s
    return floor


def _window(events: list[dict], claim_seq) -> list[dict]:
    # No ordering, no window. A trace that carries no seq is a legacy shape and
    # is judged the way it always was; one that does carry seq is cut strictly.
    if claim_seq is None or not any(_seq_of(e) is not None for e in events):
        return list(events)
    floor = _last_change_before(events, claim_seq)
    return [e for e in events
            if (_seq_of(e) is not None) and floor < _seq_of(e) <= claim_seq]


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    problems: list[str] = []

    # A work-pass claim: this code passed. plan_reviewed is not one -- it is a
    # plan review, emitted at P2 before any code exists.
    claims: list[tuple[int | None, str]] = []
    for e in events_with(events, "iteration_completed"):
        d = e.get("data") or {}
        if _is_pass(d.get("verdict")):
            claims.append((_seq_of(e), f"iteration_completed#seq={e.get('seq')}"))
    for e in events_with(events, "hard_gates_run"):
        d = e.get("data") or {}
        if d.get("all_passed") is True:
            claims.append((_seq_of(e), f"hard_gates_run#seq={e.get('seq')}"))

    for seq, where in claims:
        win = _window(events, seq)
        good_tests = [e for e in events_with(win, "test_run") if _is_passing_test(e)]
        approvals = [e for e in events_with(win, "review_verdict")
                     if str((e.get("data") or {}).get("verdict", "")).lower() in APPROVED]
        if not good_tests:
            problems.append(
                f"{where} claims a pass but no test_run exited 0 with failed_count 0 "
                f"after the last code change"
            )
            continue
        if not approvals:
            problems.append(
                f"{where} claims a pass but no review_verdict is {sorted(APPROVED)} "
                f"after the last code change"
            )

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
