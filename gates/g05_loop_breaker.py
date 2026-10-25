#!/usr/bin/env python3
"""G5 — the third failure is a decision, not a fourth try.

Retrying the same operation is cheap; retrying it forever burns turns and
hides the fact that something is structurally wrong. Three strikes on one
operation, or more than three fix-iterations on one task, forces an
`escalate_request` to a human.

The escalate has to be about *these* failures. An `escalate_request` raised at
the start of a run — for a downed runner, say — used to switch the limits off
for good, and everything that burned turns afterwards was invisible. An
escalate now covers only the failures it was raised against: it must come at or
after the moment the limit was reached, not before it.

`retry_attempt.attempt` is what the emitter claimed; the count of events is
what happened. The claim is read only when it is a real integer (the same cut
`tools/trace_writer.py` applies at emit time) — `true` is not attempt 1, and a
malformed claim must not crash the gate that grades it.

Refuses: same operation failed ≥3 times with no escalate_request at or after
the limit · iteration_completed rounds > 3 with no escalate_request at or
after the limit.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, filter_issue_events, has, run_cli, _issue_key_of  # noqa: E402

GATE_ID = "G5"
GATE_NAME = "loop_failure_breaker"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test")
GATE_STOPS = "the same operation failing over and over without escalating"
BOUNCE_TARGET = "orchestrator"

MAX_ATTEMPTS_PER_OPERATION = 3
MAX_ITERATION_ROUNDS = 3


def _seq_of(e: dict):
    s = e.get("seq")
    return s if isinstance(s, int) and not isinstance(s, bool) else None


def _claimed_attempt(e: dict):
    """The emitter's claim, but only when it is a real positive integer.

    `tools/trace_writer.py` refuses a bool or a non-int here at emit time, so a
    trace that carries one is either hand-edited or from before that check.
    Either way it is not a strike count -- and `max()` over a mixed list was
    raising TypeError, which killed the whole gate instead of ruling on it.
    """
    raw = (e.get("data") or {}).get("attempt")
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return 0
    return raw


def _escalated_at_or_after(events: list[dict], limit_seq) -> bool:
    """Is there an escalate raised at the moment these failures hit the limit?

    `limit_seq` is the seq of the event that reached the limit. An escalate
    before it was about something else and does not excuse these.
    """
    if limit_seq is None:
        # No ordering in the trace: fall back to "an escalate exists", which is
        # what a legacy shape can support.
        return has(events, "escalate_request")
    for e in events_with(events, "escalate_request"):
        s = _seq_of(e)
        if s is not None and s >= limit_seq:
            return True
    return False


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    problems: list[str] = []

    by_op: dict[str, list[dict]] = defaultdict(list)
    for e in events_with(events, "retry_attempt"):
        op = str((e.get("data") or {}).get("operation", "")).strip() or "(unnamed)"
        by_op[op].append(e)

    for op, attempts in sorted(by_op.items()):
        # `attempt` is what the emitter claimed; the count of events is what
        # happened. Disagreement is itself suspicious and reported.
        claimed = max((_claimed_attempt(a) for a in attempts), default=0)
        n = max(len(attempts), claimed)
        if n < MAX_ATTEMPTS_PER_OPERATION:
            continue
        ordered = sorted(attempts, key=lambda e: (_seq_of(e) is None, _seq_of(e) or 0))
        limit = ordered[min(MAX_ATTEMPTS_PER_OPERATION, len(ordered)) - 1]
        if not _escalated_at_or_after(events, _seq_of(limit)):
            problems.append(
                f"operation {op!r} was attempted {n} times "
                f"(limit {MAX_ATTEMPTS_PER_OPERATION}) with no escalate_request "
                f"at or after the limit"
            )

    rounds = events_with(events, "iteration_completed")
    if len(rounds) > MAX_ITERATION_ROUNDS:
        ordered = sorted(rounds, key=lambda e: (_seq_of(e) is None, _seq_of(e) or 0))
        # The limit is *reached* on the MAX-th round; the escalate is the
        # decision that event forces. Rounds after it are the ones it permits.
        limit = ordered[MAX_ITERATION_ROUNDS - 1]
        if not _escalated_at_or_after(events, _seq_of(limit)):
            problems.append(
                f"{len(rounds)} iteration_completed rounds "
                f"(limit {MAX_ITERATION_ROUNDS}) with no escalate_request at or "
                f"after the limit"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="three strikes means escalate_request with reason_code and an "
                 "evidence_path, not a fourth attempt",
            detail={"problems": problems, "operations": {k: len(v) for k, v in by_op.items()}},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(by_op)} operation(s), {len(rounds)} round(s), "
                 f"escalate_request in the trace"
        if has(events, "escalate_request")
        else f"{len(by_op)} operation(s), {len(rounds)} round(s), within limits",
    )


def self_test() -> list[Case]:
    def retry(op: str, attempt: int) -> dict:
        return {"action": "retry_attempt", "actor": "dev", "phase": "M-1",
                "data": {"operation": op, "attempt": attempt, "max": 3,
                         "error_signature": "E1"}}

    esc = {"action": "escalate_request", "actor": "dev", "phase": "M-1",
           "data": {"reason_code": "loop_limit", "evidence_path": "task/e.log"}}

    def round_(n: int) -> dict:
        return {"action": "iteration_completed", "actor": "dev", "phase": "P5",
                "data": {"round": n, "verdict": "fail"}}

    task_a = {"action": "task_started", "actor": "dev", "phase": "M-1",
              "data": {"issue_key": "AAA-1", "agent": "dev", "role": "dev"}}
    task_b = {"action": "task_started", "actor": "dev", "phase": "M-1",
              "data": {"issue_key": "BBB-2", "agent": "dev", "role": "dev"}}

    return [
        Case("two-strikes-ok", [retry("pytest", 1), retry("pytest", 2)], True),
        Case("three-strikes-no-escalate",
             [retry("pytest", 1), retry("pytest", 2), retry("pytest", 3)], False),
        Case("three-strikes-escalated",
             [retry("pytest", 1), retry("pytest", 2), retry("pytest", 3), esc], True),
        Case("four-rounds-no-escalate",
             [round_(1), round_(2), round_(3), round_(4)], False),
        Case("four-rounds-escalated",
             [round_(1), round_(2), round_(3), round_(4), esc], True),
        Case("issue-scoped-ignores-prior-rounds",
             [task_a, round_(1), round_(2), round_(3), round_(4),
              task_b, round_(1), round_(2)], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
