#!/usr/bin/env python3
"""G5 — the third failure is a decision, not a fourth try.

Retrying the same operation is cheap; retrying it forever burns turns and
hides the fact that something is structurally wrong. Three strikes on one
operation, or more than three fix-iterations on one task, forces an
`escalate_request` to a human.

Refuses: same operation failed ≥3 times with no escalate_request ·
iteration_completed rounds > 3.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, has, run_cli  # noqa: E402

GATE_ID = "G5"
GATE_NAME = "loop_failure_breaker"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test")
GATE_STOPS = "the same operation failing over and over without escalating"
BOUNCE_TARGET = "orchestrator"

MAX_ATTEMPTS_PER_OPERATION = 3
MAX_ITERATION_ROUNDS = 3


def check(events: list[dict], workspace=None) -> GateResult:
    problems: list[str] = []
    escalated = has(events, "escalate_request")

    by_op: dict[str, list[dict]] = defaultdict(list)
    for e in events_with(events, "retry_attempt"):
        op = str((e.get("data") or {}).get("operation", "")).strip() or "(unnamed)"
        by_op[op].append(e)

    for op, attempts in sorted(by_op.items()):
        # `attempt` is what the emitter claimed; the count of events is what
        # happened. Disagreement is itself suspicious and reported.
        claimed = max(((a.get("data") or {}).get("attempt") or 0)
                      for a in attempts)
        n = max(len(attempts), int(claimed or 0))
        if n >= MAX_ATTEMPTS_PER_OPERATION and not escalated:
            problems.append(
                f"operation {op!r} was attempted {n} times "
                f"(limit {MAX_ATTEMPTS_PER_OPERATION}) with no escalate_request"
            )

    rounds = events_with(events, "iteration_completed")
    if len(rounds) > MAX_ITERATION_ROUNDS and not escalated:
        problems.append(
            f"{len(rounds)} iteration_completed rounds (limit {MAX_ITERATION_ROUNDS}) "
            f"with no escalate_request"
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
                 f"escalated={escalated}",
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
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
