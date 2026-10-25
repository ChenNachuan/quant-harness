#!/usr/bin/env python3
"""G6 — a half-finished acceptance set is not a delivery.

LCL-12: a task to build 24 indicator × 8 market combinations was cut to 8 and
handed over as if complete. The plan declared the criteria; the delivery did
not cover them. This gate compares the declared acceptance count against the
evidence actually produced.

Evidence is counted, not merely present. A failing `test_run` concludes
nothing; the same command run twice is one point, not two; and evidence
emitted *after* the PR cannot be what the PR was opened against. Only
conclusive, distinct evidence inside the plan's own window counts toward the
plan's count, and the "PR opened while still short" rule only ever looks at
what existed before the PR.

`blocked_set` with `reason_code=ac_partial_needs_split` is the documented
escape hatch: it is a half-delivery *announced* as one, routed to the leader
for the cut, and it is what the hint and the rules both name. It is read.

Refuses: plan declares N criteria but fewer than N conclusive distinct
evidence points exist since that plan · pr_created while the evidence is still
short of the plan and the run is not blocked on a split.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, filter_issue_events, has, run_cli, _issue_key_of  # noqa: E402

GATE_ID = "G6"
GATE_NAME = "ac_completeness"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "handing over work that covers only part of the acceptance criteria"
BOUNCE_TARGET = "dev"

# Each of these is one concrete piece of evidence that a criterion was met --
# and only when it concludes something. A red test is a finding, not coverage.
EVIDENCE_EVENTS = ("test_run", "review_verdict", "iteration_completed", "hard_gates_run")

APPROVED = {"approved", "approved_with_caveats"}
PASS_WORDS = {"pass", "passed", "approve", "approved", "ok", "done"}

# The documented escape: a half-delivery announced as one, routed to the leader
# for the cut. rules/agent-quantities-principles.md names this reason code.
AC_SPLIT_REASON = "ac_partial_needs_split"


def _seq_of(e: dict):
    s = e.get("seq")
    return s if isinstance(s, int) and not isinstance(s, bool) else None


def _concludes(e: dict) -> bool:
    """Does this event say a criterion was met, rather than merely attempted?"""
    d = e.get("data") or {}
    action = e.get("action")
    if action == "test_run":
        try:
            return int(d.get("exit_code", 1)) == 0 and int(d.get("failed_count", 1)) == 0
        except (TypeError, ValueError):
            return False
    if action == "review_verdict":
        return str(d.get("verdict", "")).lower() in APPROVED
    if action == "iteration_completed":
        return str(d.get("verdict", "")).lower() in PASS_WORDS
    if action == "hard_gates_run":
        return d.get("all_passed") is True
    return False


def _identity(e: dict) -> tuple:
    """A stable key, so the same piece of evidence counted twice is one point."""
    d = e.get("data") or {}
    action = e.get("action")
    if action == "test_run":
        return (action, d.get("log_path"), d.get("cmd"))
    if action == "review_verdict":
        return (action, e.get("actor"), d.get("verdict"))
    return (action, e.get("actor"), _seq_of(e))


def _coverable(events: list[dict], plan_seq, pr_seq) -> list[dict]:
    """Conclusive, distinct evidence inside the plan's window, up to the PR.

    Anything before the plan that declared the criteria is about a different
    plan; anything after the PR cannot be what the PR was opened against.
    """
    out: list[dict] = []
    seen: set[tuple] = set()
    for e in events:
        if e.get("action") not in EVIDENCE_EVENTS or not _concludes(e):
            continue
        s = _seq_of(e)
        if plan_seq is not None and s is not None and s <= plan_seq:
            continue
        if pr_seq is not None and s is not None and s >= pr_seq:
            continue
        key = _identity(e)
        if key in seen:
            continue
        seen.add(key)
        out.append(e)
    return out


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    plans = events_with(events, "plan_drafted")
    if not plans:
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="no plan_drafted; nothing declares an AC count")

    ac_count = 0
    plan_seq = None
    for p in plans:
        try:
            ac_count = max(ac_count, int((p.get("data") or {}).get("ac_count") or 0))
        except (TypeError, ValueError):
            return GateResult(gate=GATE_ID, passed=False,
                              evidence="plan_drafted.ac_count is not an integer",
                              hint="emit ac_count as a positive integer")
        s = _seq_of(p)
        if s is not None and (plan_seq is None or s > plan_seq):
            plan_seq = s
    if ac_count <= 0:
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="plan declares no acceptance criteria")

    prs = events_with(events, "pr_created")
    pr_seq = None
    for e in prs:
        s = _seq_of(e)
        if s is not None and (pr_seq is None or s < pr_seq):
            pr_seq = s

    blocked_split = any(
        (e.get("data") or {}).get("reason_code") == AC_SPLIT_REASON
        for e in events_with(events, "blocked_set")
    )

    # What the delivery is judged against: the evidence the plan's criteria
    # could be built from, which never includes what came after the PR.
    covered_now = len(_coverable(events, plan_seq, None))
    covered_before_pr = len(_coverable(events, plan_seq, pr_seq))

    # The escape is the whole gate, not half of it. A run that says "this is a
    # partial, split it" is not claiming a delivery -- it is asking the leader
    # for the cut. Bouncing it anyway would punish the one honest move the
    # rules name.
    if blocked_split:
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence=f"{covered_now} of {ac_count} criteria evidenced, and the "
                     f"run is blocked on {AC_SPLIT_REASON} -- the cut is the "
                     f"leader's call, not a half-delivery",
            detail={"ac_count": ac_count, "evidence": covered_now,
                    "evidence_before_pr": covered_before_pr,
                    "declared_partial": True},
        )

    problems: list[str] = []

    if covered_now < ac_count:
        problems.append(
            f"plan declares {ac_count} acceptance criteria but only "
            f"{covered_now} conclusive distinct evidence point(s) exist "
            f"since that plan ({', '.join(EVIDENCE_EVENTS)}, and only the ones "
            f"that conclude)"
        )
    if prs and covered_before_pr < ac_count and not blocked_split:
        problems.append(
            f"PR opened while only {covered_before_pr} of {ac_count} criteria "
            f"were evidenced before it — that is a half-delivery"
        )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="cover every criterion before opening the PR, or set "
                 "blocked_reason=ac_partial_needs_split and let the leader "
                 "decide the cut",
            detail={"ac_count": ac_count, "evidence": covered_now,
                    "evidence_before_pr": covered_before_pr,
                    "problems": problems},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{covered_now} conclusive distinct evidence point(s) cover "
                 f"{ac_count} criteria"
        + (f"; {covered_before_pr} of them landed before the PR" if prs else ""),
    )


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
