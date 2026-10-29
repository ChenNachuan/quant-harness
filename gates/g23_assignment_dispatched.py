#!/usr/bin/env python3
"""G23 — what was allocated got dispatched.

Plan decides how the work is cut and who does each piece, and writes both
into the `assignment` metadata. Orchestrator reads it and sends one mention
per task. That split is the whole point of having a planner: the decision is
made once, in one place, and the dispatch just follows it.

Which creates a new way to fail quietly. If the allocation is written and the
mention never goes out, nothing looks wrong — plan's metadata is complete,
the issue is still `in_progress`, and the chain has simply stopped. This gate
is what turns that into a finding.

Refuses: an `assignment` entry with no `agent` · one naming an agent that is
not a roster role · one with no `brief_ref` (a task nobody can look up) · a
task that was allocated and never handed off.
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

GATE_ID = "G23"
GATE_NAME = "assignment_dispatched"
GATE_OWNERS = ("orchestrator", "plan")
GATE_STOPS = "work that was allocated and never handed to anyone"
BOUNCE_TARGET = "orchestrator"

#: Who an allocation may name. Same closed set as the dispatch gate — an
#: allocation to a seat nobody runs is an allocation into the void.
ROSTER_ROLES = ("plan", "dev", "dev-debug", "test", "review", "finalize",
                "orchestrator")


def _assignments(events: list[dict]):
    """The allocation, as the plan last wrote it -- and what went wrong reading it.

    `assignment` is a JSON list. It reaches the trace through a `writeback`
    the same way every other metadata key does, so the gates read one source.

    Last write wins: a re-plan replaces the allocation, and accumulating every
    version left stale tasks on the hook for dispatches nobody owes any more.
    A value that cannot be parsed is a *finding*, not a skip -- silently
    treating a truncated writeback as "no allocation on record" is how the
    whole dispatch check walked away from a hand-edited trace.
    """
    chosen = None
    problems: list[str] = []
    for e in events:
        if e.get("action") != "writeback":
            continue
        # `assignment` is the cut, and only plan makes it. Reading any seat's
        # writeback let an orchestrator re-derive the allocation and have this
        # gate enforce it -- the same refusal G25 and G29 already make.
        if str(e.get("actor") or "") != "plan":
            continue
        d = e.get("data") or {}
        if str(d.get("field") or "") != "assignment":
            continue
        raw = d.get("value")
        try:
            parsed = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, json.JSONDecodeError) as exc:
            problems.append(
                f"assignment at seq {e.get('seq')} is not readable JSON: {exc}"
            )
            continue
        if isinstance(parsed, dict):
            parsed = parsed.get("items") or parsed.get("tasks")
        if not isinstance(parsed, list):
            problems.append(
                f"assignment at seq {e.get('seq')} is not a list of tasks"
            )
            continue
        chosen = (e, [i for i in parsed if isinstance(i, dict)])
    if chosen is None:
        return [], problems
    return chosen[1], problems


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del workspace  # decides from the trace alone
    tasks, read_problems = _assignments(events)
    problems: list[str] = list(read_problems)
    if not tasks:
        if problems:
            return GateResult(
                gate=GATE_ID, passed=False,
                evidence="; ".join(problems),
                hint="emit `assignment` as a JSON list of "
                     "{task, agent, brief_ref} — an unreadable allocation is "
                     "not an absent one",
                detail={"problems": problems},
            )
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="no allocation on record")

    # A handoff dispatches *one* task, and only a task allocated before it.
    # Set-membership said "dev was handed something once" and marked every
    # task on dev dispatched; a handoff from an earlier phase did the same to
    # work allocated later. Count them, in order.
    alloc_seq = None
    for e in events:
        d = e.get("data") or {}
        if e.get("action") == "writeback" and str(d.get("field") or "") == "assignment":
            s = e.get("seq")
            if isinstance(s, int) and not isinstance(s, bool):
                alloc_seq = s

    from collections import Counter
    handed: Counter[str] = Counter()
    for e in events:
        if e.get("action") != "handoff_enqueued":
            continue
        s = e.get("seq")
        if alloc_seq is not None and isinstance(s, int) and not isinstance(s, bool):
            if s <= alloc_seq:
                continue
        agent = str((e.get("data") or {}).get("next_agent") or "").strip()
        if agent:
            handed[agent] += 1

    dispatched = 0
    for i, t in enumerate(tasks):
        name = str(t.get("task") or t.get("id") or f"#{i}")
        agent = str(t.get("agent") or "").strip()
        brief = str(t.get("brief_ref") or "").strip()

        if not agent:
            problems.append(f"{name}: allocated to nobody")
            continue
        if agent not in ROSTER_ROLES:
            problems.append(
                f"{name}: allocated to {agent!r}, which is not one of "
                f"{list(ROSTER_ROLES)}"
            )
            continue
        if not brief:
            problems.append(
                f"{name}: no brief_ref — a task nobody can look up is a task "
                f"nobody can do"
            )

        if handed[agent] > 0:
            handed[agent] -= 1
            dispatched += 1
        else:
            problems.append(
                f"{name}: allocated to {agent!r} and never handed off — the "
                f"chain stopped at the plan"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="plan writes `assignment`; the orchestrator sends one "
                 "mention per entry. A task that is planned but not dispatched "
                 "looks exactly like a task in progress",
            detail={"problems": problems, "tasks": len(tasks),
                    "dispatched": dispatched, "bounce_to": "orchestrator"},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(tasks)} allocated task(s), all dispatched",
        detail={"tasks": len(tasks), "dispatched": dispatched},
    )


def self_test() -> list[Case]:
    def ev(action: str, actor: str, seq: int, **data) -> dict:
        return {"action": action, "actor": actor, "phase": "P0", "seq": seq,
                "data": data}

    def alloc(*tasks) -> dict:
        return ev("writeback", "plan", 1, field="assignment",
                  value=json.dumps(list(tasks)),
                  target="K", issue_id="K")

    def hand(agent: str, seq: int = 2) -> dict:
        return ev("handoff_enqueued", "orchestrator", seq,
                  next_agent=agent, reason="allocated", comment="c1")

    def make(label: str, events, expect_pass: bool) -> Case:
        return Case(label, events, expect_pass)

    ok_task = {"task": "S3-T3", "agent": "dev", "brief_ref": "ac#2"}

    return [
        make("no-allocation", [], True),
        make("allocated-and-dispatched", [alloc(ok_task), hand("dev")], True),
        make("allocated-never-dispatched", [alloc(ok_task)], False),
        make("allocated-to-nobody",
             [alloc({"task": "S3-T3", "brief_ref": "ac#2"}), hand("dev")], False),
        make("allocated-to-a-non-role",
             [alloc({"task": "S3-T3", "agent": "data-scientist",
                     "brief_ref": "ac#2"}),
              hand("data-scientist")], False),
        make("no-brief-ref",
             [alloc({"task": "S3-T3", "agent": "dev"}), hand("dev")], False),
        make("one-of-two-dispatched",
             [alloc(ok_task, {"task": "S3-T4", "agent": "test",
                              "brief_ref": "ac#3"}),
              hand("dev")], False),
        make("both-dispatched",
             [alloc(ok_task, {"task": "S3-T4", "agent": "test",
                              "brief_ref": "ac#3"}),
              hand("dev", 2), hand("test", 3)], True),
        # `assignment` is the cut, and only plan makes it. Reading any seat's
        # writeback let an orchestrator re-derive the allocation and have this
        # gate enforce it -- the same refusal G25/G29 make, missing here.
        # `assignment` is the cut, and only plan makes it. An orchestrator's
        # writeback is not the allocation -- and it must not *replace* one
        # either. Last-write-wins across actors let a later orchestrator write
        # stand in for plan's cut and have this gate enforce a re-derived one,
        # the same refusal G25 and G29 already make.
        make("another-seat-cannot-vouch-for-a-cut",
             [ev("writeback", "orchestrator", 1, field="assignment",
                 value=json.dumps([{"task": "t", "agent": "dev",
                                    "brief_ref": "ac#1"}]),
                 target="K", issue_id="K"),
              hand("dev")], True),
        make("another-seat-cannot-replace-the-cut",
             [alloc(ok_task),
              ev("writeback", "orchestrator", 2, field="assignment",
                 value=json.dumps([{"task": "t", "agent": "dev",
                                    "brief_ref": "ac#1"}]),
                 target="K", issue_id="K"),
              hand("dev")], True),
        make("another-seat-cannot-rescue-an-undispatched-cut",
             [alloc({"task": "S3-T3", "agent": "test", "brief_ref": "ac#2"}),
              ev("writeback", "orchestrator", 2, field="assignment",
                 value=json.dumps([{"task": "t", "agent": "dev",
                                    "brief_ref": "ac#1"}]),
                 target="K", issue_id="K"),
              hand("dev")], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
