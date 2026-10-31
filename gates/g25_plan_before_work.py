#!/usr/bin/env python3
"""G25 — nobody works before someone plans.

The design made plan the fixed first step after an issue lands: plan decides
how the work is cut and who does each piece, and writes both into `assignment`.
Orchestrator then only reads that and sends one mention per task.

QUANT-18 showed what happens when that is a sentence and not a gate. Orchestrator
looked at a two-line documentation fix, wrote *"skipping Plan"* in a comment,
and dispatched Dev directly. Nothing failed. G23 passed, because G23 only
checks an allocation that exists — with no allocation on record it reports
"no allocation on record" and moves on. The chain had skipped its first link
and every downstream check was still green.

So the property is stated as an absence, which is the only way to catch it:
a handoff to a worker seat must have a plan behind it. A handoff to `plan` or
back to `orchestrator` never does — that is the first move, not work.

Refuses: a `handoff_enqueued` to a worker with no `plan_finalized` and no
`assignment` written by `plan` before it.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    Case,
    GateResult,
    run_cli,
    filter_issue_events, _issue_key_of,
)

GATE_ID = "G25"
GATE_NAME = "plan_before_work"
GATE_OWNERS = ("orchestrator", "plan")
GATE_STOPS = "work that started before anyone planned it"
BOUNCE_TARGET = "plan"

#: Seats that execute a task someone else allocated. A handoff to one of these
#: without a plan is the failure. `plan` is the seat being handed the planning
#: job and `orchestrator` is the routing seat; neither waits for an allocation.
WORKER_TARGETS = ("dev", "dev-debug", "test", "review", "finalize")

#: Who is allowed to have done the planning. An orchestrator that writes
#: `assignment` itself has re-derived the cut — the thing plan exists to do once.
PLANNER = "plan"


def _planned(events: list[dict], before_seq) -> list[str]:
    """Reasons to believe planning happened strictly before `before_seq`.

    Three kinds, and the third is the escape hatch for a change too small to
    cut. `plan_equivalent` is written by `bin/plan-intake` after it reads the
    description and finds 完成定义 + 边界 + 红线 all filled — a spec a worker
    can execute against. It is never self-declared: an agent that could write
    "this is a small change" would make the exception the rule, which is the
    failure this gate exists to stop.
    """
    out: list[str] = []
    for e in events:
        seq = e.get("seq")
        if isinstance(seq, int) and isinstance(before_seq, int) and seq >= before_seq:
            continue
        who = str(e.get("actor") or "")
        if who != PLANNER:
            continue
        if e.get("action") == "plan_finalized":
            out.append(f"plan_finalized@{seq}")
            continue
        if e.get("action") == "writeback":
            field = str((e.get("data") or {}).get("field") or "")
            if field == "assignment":
                out.append(f"assignment@{seq}")
            elif field == "plan_equivalent" and \
                    str((e.get("data") or {}).get("value") or "").lower() in ("true", "yes", "1"):
                out.append(f"plan_equivalent@{seq}")
    return out


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del workspace  # decides from the trace alone
    problems: list[str] = []
    checked = 0

    for e in events:
        if e.get("action") != "handoff_enqueued":
            continue
        d = e.get("data") or {}
        target = str(d.get("next_agent") or "").strip()
        if target not in WORKER_TARGETS:
            continue
        checked += 1
        seq = e.get("seq")
        if not _planned(events, seq):
            problems.append(
                f"seq {seq}: dispatched to {target!r} with no plan behind it — "
                f"no {PLANNER} `plan_finalized` and no `assignment` before this"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="plan is the first step and it is not optional. Wake it before "
                 "any worker, even for a one-line change — the size of the task "
                 "is not what decides whether it needs cutting",
            detail={"problems": problems, "checked": checked,
                    "bounce_to": "plan"},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{checked} worker dispatch(es), all with a plan behind them",
        detail={"checked": checked},
    )


def self_test() -> list[Case]:
    def ev(action: str, actor: str, seq: int, **data) -> dict:
        return {"action": action, "actor": actor, "phase": "P0", "seq": seq,
                "data": data}

    def dispatch(target: str, seq: int) -> dict:
        return ev("handoff_enqueued", "orchestrator", seq, next_agent=target,
                  reason="allocated", comment="c1")

    def make(label: str, events, expect_pass: bool) -> Case:
        return Case(label, events, expect_pass)

    planned = ev("plan_finalized", "plan", 1,
                 delivery_mode="strict", recommended_mode="strict",
                 total_estimate_min=30, iteration_count=1)

    return [
        make("nothing-dispatched", [], True),
        make("plan-is-the-first-move-itself",
             [dispatch("plan", 1),
              ev("handoff_enqueued", "plan", 2, next_agent="orchestrator",
                 reason="allocation written", comment="c2")], True),
        make("planned-then-dispatched",
             [planned, dispatch("dev", 2)], True),
        make("assignment-counts-as-planning",
             [ev("writeback", "plan", 1, field="assignment",
                 value=json.dumps([{"task": "T1", "agent": "dev",
                                    "brief_ref": "ac#1"}]),
                 target="K", issue_id="K"),
              dispatch("dev", 2)], True),
        make("orchestrator-skipped-plan",
             [dispatch("dev", 1),
              ev("writeback", "orchestrator", 2, field="assignment",
                 value="[]", target="K", issue_id="K")], False),
        make("one-line-doc-fix-still-needs-a-plan",
             [dispatch("dev", 1)], False),
        make("plan-after-the-work-does-not-count",
             [dispatch("dev", 1), planned], False),
        make("planned-by-the-wrong-seat",
             [ev("plan_finalized", "orchestrator", 1,
                 delivery_mode="strict", recommended_mode="strict",
                 total_estimate_min=5, iteration_count=1),
              dispatch("dev", 2)], False),
        make("handoff-back-to-orchestrator-needs-no-plan",
             [ev("handoff_enqueued", "dev", 1, next_agent="orchestrator",
                 reason="blocked", comment="c1")], True),
        # Direction B: a description that already carries 完成定义 + 边界 +
        # 红线 is a spec, and the cut is bookkeeping. `bin/plan-intake` writes
        # the marker after reading the text -- not the agent, which would call
        # everything a small change and make this exception the rule.
        make("plan-equivalent-counts-as-planning",
             [ev("writeback", "plan", 1, field="plan_equivalent", value="true",
                 target="K", issue_id="K"),
              dispatch("dev", 2)], True),
        make("plan-equivalent-from-the-wrong-seat-does-not-count",
             [ev("writeback", "dev", 1, field="plan_equivalent", value="true",
                 target="K", issue_id="K"),
              dispatch("dev", 2)], False),
        make("plan-equivalent-saying-false-is-not-an-excuse",
             [ev("writeback", "plan", 1, field="plan_equivalent", value="false",
                 target="K", issue_id="K"),
              dispatch("dev", 2)], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
