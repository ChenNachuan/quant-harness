#!/usr/bin/env python3
"""G20 — a dispatch actually left the building, addressed to someone real.

The orchestrator's output is a *decision* — who to wake, and why. Every other
gate in this set looks at a deliverable: a diff, a test run, a review verdict.
This one looks at the only artefact the orchestration layer produces, because
that layer is where errors fan out and where the gate coverage was thinnest.

The model-quality argument follows from that. A small model's characteristic
failure is not bad code, it is a mention that does not fire: a bare `@Name`
posts as text and wakes nobody, and the chain stops **silently**. `bin/mention`
and `guard-mention.sh` stop that at post time. This gate is the backstop at
the record level — it catches the dispatch that was drafted and never
delivered, whatever blocked it.

Refuses: a `handoff_enqueued` naming a non-roster target · one naming nobody ·
one with no writeback behind it (drafted, never sent) · one whose target is
the actor itself · a fan-out of several targets in one dispatch.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    Case,
    GateResult,
    run_cli,
)

GATE_ID = "G20"
GATE_NAME = "dispatch_mention_valid"
GATE_OWNERS = ("orchestrator",)
GATE_STOPS = "a dispatch that named nobody, named someone unreal, or never left"
BOUNCE_TARGET = "orchestrator"

#: Who a handoff may address. Closed on purpose: a free-text name in this
#: field is how a dispatch reaches a roster that does not have that seat —
#: PAS-1289's same-name-other-squad failure, one step earlier.
DISPATCH_TARGETS = (
    "plan", "dev", "dev-debug", "test", "review", "finalize", "orchestrator",
)

#: Roles that produce a comment rather than a queue. A handoff to one of these
#: is a routing mistake, not a delivery.
NON_DISPATCHABLE = {"human", "ocr"}


def _handoffs(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("action") == "handoff_enqueued"]


def _writeback_blob(events: list[dict]) -> str:
    return " ".join(
        f"{(e.get('data') or {}).get('field', '')}="
        f"{(e.get('data') or {}).get('value', '')}"
        for e in events if e.get("action") == "writeback"
    )


def check(events: list[dict], workspace=None) -> GateResult:
    del workspace  # decides from the trace alone
    hands = _handoffs(events)
    if not hands:
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence="no dispatch in this run",
        )

    problems: list[str] = []
    blob = _writeback_blob(events)

    for e in hands:
        d = e.get("data") or {}
        seq = e.get("seq")
        actor = str(e.get("actor") or "")
        raw = d.get("next_agent")
        target = str(raw or "").strip()

        if not target:
            problems.append(f"seq {seq}: handoff names no next_agent")
            continue

        if target in NON_DISPATCHABLE:
            problems.append(
                f"seq {seq}: handoff to {target!r}, which is not a seat anyone "
                f"runs — a dispatch has to reach a roster role"
            )
            continue

        if target not in DISPATCH_TARGETS:
            problems.append(
                f"seq {seq}: next_agent {target!r} is not one of "
                f"{list(DISPATCH_TARGETS)} — a free-text name here is how a "
                f"dispatch reaches a roster that does not have that seat"
            )
            continue

        if actor and target == actor:
            problems.append(
                f"seq {seq}: {actor} dispatched to itself — a self-mention "
                f"is a loop, not a handoff"
            )

        # A handoff that never reached the issue is a dispatch drafted and
        # dropped. This is the record-level form of the bare-@Name failure:
        # the intent existed, the comment did not. Only real strings count —
        # `"" in blob` is true for every blob.
        markers = [m for m in (target, str(d.get("comment") or "")) if m]
        if not any(m in blob for m in markers):
            problems.append(
                f"seq {seq}: handoff to {target!r} with no writeback behind "
                f"it — drafted but never delivered"
            )

    # One dispatch, one target. Multica's pending-task dedup is thread-scoped,
    # so several targets in one handoff is several parallel runs on one issue.
    if len(hands) > 1:
        targets = {str((e.get("data") or {}).get("next_agent") or "") for e in hands}
        if len(targets) > 1:
            problems.append(
                f"{len(hands)} handoffs naming {len(targets)} different targets "
                f"in one run — a fan-out, not a delegation"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="`bin/mention agent <Name>` builds the only form that wakes "
                 "someone, and `bin/post-comment --delegate <Name>` records "
                 "one handoff — a bare @Name posts as text and wakes nobody",
            detail={"problems": problems, "handoffs": len(hands),
                    "bounce_to": "orchestrator"},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(hands)} dispatch(es), addressed and delivered",
        detail={"handoffs": len(hands)},
    )


def self_test() -> list[Case]:
    def ev(action: str, actor: str, seq: int, **data) -> dict:
        return {"action": action, "actor": actor, "phase": "P0", "seq": seq,
                "data": data}

    def make(label: str, events, expect_pass: bool) -> Case:
        return Case(label, events, expect_pass)

    delivered = [
        ev("handoff_enqueued", "orchestrator", 1,
           next_agent="dev", reason="iteration 1 ready", comment="c1"),
        ev("writeback", "orchestrator", 2, field="comment", value="c1",
           target="QUANT-1", issue_id="QUANT-1"),
        ev("writeback", "orchestrator", 3, field="handoff", value="dev",
           target="QUANT-1", issue_id="QUANT-1"),
    ]

    return [
        make("no-dispatch", [], True),
        make("addressed-and-delivered", delivered, True),
        make("names-nobody",
             [ev("handoff_enqueued", "orchestrator", 1, next_agent="", reason="x")],
             False),
        make("names-a-non-roster-seat",
             [ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="data-scientist", reason="x")], False),
        make("names-a-non-dispatchable",
             [ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="human", reason="x")], False),
        make("drafted-never-delivered",
             [ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="dev", reason="x")], False),
        make("self-mention-is-a-loop",
             [ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="orchestrator", reason="x"),
              ev("writeback", "orchestrator", 2, field="handoff",
                 value="orchestrator", target="K", issue_id="K")], False),
        make("fan-out-in-one-run",
             [ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="dev", reason="x", comment="c1"),
              ev("handoff_enqueued", "orchestrator", 2,
                 next_agent="test", reason="y", comment="c2"),
              ev("writeback", "orchestrator", 3, field="handoff",
                 value="dev test", target="K", issue_id="K")], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
