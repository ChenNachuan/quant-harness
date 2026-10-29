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
    filter_issue_events, _issue_key_of,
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


#: The only writebacks that mean a dispatch reached the issue. `bin/post-comment`
#: writes these two; a trace also carries `status_done`, `assignment`,
#: `comment_gate_override` and more, and letting any of them close a handoff is
#: how a dispatch that never left reads as sent — and how a real fan-out gets
#: masked by an unrelated write landing between two handoffs.
DELIVERY_FIELDS = {"comment", "pr_url"}


def _delivered_at(handoff: dict, writes: list[dict], next_seq: int | None = None) -> int | None:
    """Seq of the writeback that carried *this* handoff to the issue, or None.

    A handoff's proof of delivery is a delivery writeback that came after it.
    Real ones carry `comment=<uuid>` and `pr_url=<url>` — neither contains the
    target's name — so name-matching is not a delivery test.

    Three cuts keep one writeback from closing every dispatch in the run. When
    the handoff carries a `comment` id, that id is an exact link — a substring
    is not a match, because `beef` is not `dead-beef-cafe`. When it does not,
    the delivery has to land in the window this handoff owns (after it, before
    the next handoff) *and* come from the actor who drafted the handoff: the
    dispatcher is the one who posts it. The first later writeback from anyone,
    anywhere in the trace, used to deliver a draft that was never sent.
    """
    seq = handoff.get("seq") or 0
    want = str((handoff.get("data") or {}).get("comment") or "")
    who = str(handoff.get("actor") or "")
    for w in writes:
        s = w.get("seq") or 0
        if s <= seq:
            continue
        if next_seq is not None and s >= next_seq:
            break
        wd = w.get("data") or {}
        if str(wd.get("field") or "") not in DELIVERY_FIELDS:
            continue
        val = str(wd.get("value") or "")
        if want:
            # An exact link, or nothing.
            if want == val:
                return w.get("seq")
            continue
        # No id to match on: the writer has to be the dispatcher. A writeback
        # from another seat is someone else's note, not this handoff reaching
        # the issue.
        if who and str(w.get("actor") or "") != who:
            continue
        return w.get("seq")
    return None


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del workspace  # decides from the trace alone
    hands = _handoffs(events)
    if not hands:
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence="no dispatch in this run",
        )

    problems: list[str] = []
    writes = [e for e in events if e.get("action") == "writeback"]
    # The window a handoff owns runs to the next handoff. A delivery that lands
    # after that belongs to the later dispatch, not this one.
    ordered = sorted(hands, key=lambda e: e.get("seq") or 0)
    next_after: dict[int, int | None] = {}
    for a, b in zip(ordered, ordered[1:]):
        next_after[id(a)] = b.get("seq")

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
        # dropped. Delivery is a writeback AFTER it — `post-comment` records
        # `comment=<uuid>` and `pr_url=<url>`, and neither names the target, so
        # matching on the agent name is how a delivered handoff reads as
        # undelivered. When the handoff carries its own comment id, that id is
        # the precise link and is used instead. Otherwise the delivery must
        # land before the next handoff — one writeback does not deliver two.
        delivered_at = _delivered_at(e, writes, next_after.get(id(e)))
        if delivered_at is None:
            problems.append(
                f"seq {seq}: handoff to {target!r} with no writeback behind "
                f"it — drafted but never delivered"
            )

    # One dispatch, one target — but a *dispatch*, not a whole run. Dev ->
    # Test -> Review moves the work along and names a different seat each
    # time; summing the run calls that a fan-out and fails every workflow that
    # spans more than one role. What is a fan-out is dispatching the next
    # handoff while the previous one is still open: two runs live on one issue
    # at once. (Multica's pending-task dedup is thread-scoped, so that is the
    # real cost.) A handoff delivered before the next is dispatched is a
    # delegation chain.
    delivered_at = {id(e): _delivered_at(e, writes, next_after.get(id(e)))
                    for e in hands}
    for prev, nxt in zip(hands, hands[1:]):
        if delivered_at[id(prev)] is None:
            continue  # already reported as undelivered
        if (nxt.get("seq") or 0) < delivered_at[id(prev)]:
            problems.append(
                f"seq {prev.get('seq')} -> {nxt.get('seq')}: handoff to "
                f"{(prev.get('data') or {}).get('next_agent')!r} is still open "
                f"when {(nxt.get('data') or {}).get('next_agent')!r} is "
                f"dispatched — a fan-out, not a delegation"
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
              # Both handoffs delivered by the same later write, so neither is
              # skipped as undelivered and the pairwise loop reaches the
              # concurrency test: h2 is dispatched at 2, before h1's delivery
              # at 3.
              ev("writeback", "orchestrator", 3, field="comment",
                 value="c1 c2", target="K", issue_id="K")], False),
        # An unrelated write is not delivery. Traces carry status_done,
        # assignment, comment_gate_override and more; letting any of them
        # close a handoff is how a dispatch that never left reads as sent.
        make("an-unrelated-writeback-is-not-delivery",
             [ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="dev", reason="x"),
              ev("writeback", "orchestrator", 2, field="status_done",
                 value="done", target="K", issue_id="K")], False),
        # The real shape. `post-comment` writes `comment=<uuid>` and
        # `pr_url=<url>`; neither contains an agent name. Matching the target
        # against that blob is how a delivered handoff reads as undelivered.
        make("delivered-by-comment-id",
             [ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="test", reason="x"),
              ev("writeback", "orchestrator", 2, field="comment",
                 value="01a1-dead-beef", target="K", issue_id="K")], True),
        # Dev -> Test -> Review is a workflow, not a fan-out. Each handoff is
        # delivered before the next is dispatched; the targets differ because
        # the work moves, not because it forked.
        make("sequential-workflow-is-not-a-fan-out",
             [ev("handoff_enqueued", "orchestrator", 1,
                 next_agent="test", reason="x"),
              ev("writeback", "orchestrator", 2, field="comment",
                 value="c-1", target="K", issue_id="K"),
              ev("handoff_enqueued", "orchestrator", 3,
                 next_agent="review", reason="y"),
              ev("writeback", "orchestrator", 4, field="comment",
                 value="c-2", target="K", issue_id="K")], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
