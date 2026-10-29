#!/usr/bin/env python3
"""G29 — plan does not commit to a cut while the description is still open.

The failure shape is silent. A human is asked for the missing sections, says
"looks fine" in a comment, and never pastes anything — the description sits
half-filled, and nothing downstream can tell "the human chose not to fill it"
from "nobody made sure it was filled". That is an action assumed to happen
automatically with no check that refuses when it does not, which is exactly
what this harness exists to replace.

So the settlement is a FACT in the trace, not a feeling in a comment. `plan`
runs `bin/plan-intake`, gets the gaps, asks the human ONCE, and writes back
`description_backfill`:

  filled     every required section is present and no longer scaffolding
  declined   the human answered and chose not to fill them
  pending    the gaps are still open

Gates read the trace, never the issue body, so this gate checks the record —
not the prose. A commitment with no settlement, or with `pending`, is a refusal.

"Commitment" is deliberately the same pair G25 accepts as proof that planning
happened: `plan_finalized`, or `plan` writing `assignment`. G25 lets work start
on the second alone, so stopping only the `plan_finalized` path leaves that
door open — plan could write the allocation and never settle the description.

The description body itself is human-owned and is never rewritten by a tool or
an agent (see templates/issue-description.md). This gate does not ask for that
to change; it only insists the outcome is written down.

Refuses: a plan commitment with no `description_backfill` · one still `pending`.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    authored_value,
    Case,
    GateResult,
    ev,
    events_with,
    run_cli,
    filter_issue_events, _issue_key_of,
)

GATE_ID = "G29"
GATE_NAME = "plan_description_settled"
GATE_OWNERS = ("plan", "orchestrator")
GATE_STOPS = "a plan that committed to a cut while the description was still open"
BOUNCE_TARGET = "plan"

#: The metadata field `plan` writes back after the one-round checklist.
META_DESCRIPTION_BACKFILL = "description_backfill"

#: The two values that mean "settled". `pending` and absence both mean open.
SETTLED = ("filled", "declined")


def _backfill_value(events: list[dict]) -> str | None:
    """Last `description_backfill` written back, or None. Mirrors the
    "last writeback wins" rule the other gates read metadata with.

    The actor has to match the value's meaning, not just sit on a two-name
    allowlist. "filled" is plan's settlement; "declined" is a person choosing
    not to fill it. Accepting `plan|human` for both let one seat settle for
    the other -- a human who pasted nothing was recorded as having filled it,
    and a plan that never asked anyone declined on their behalf. Either is a
    settlement nobody made.

    Which seat may write which value is declared once, in
    `_lib.AUTHORITATIVE_PAIRS`, and read through `_lib.authored_value` -- the
    same helper `_committed` uses. Two functions with two ideas of who is
    allowed is how the two drift.
    """
    raw = authored_value(events, META_DESCRIPTION_BACKFILL)
    return None if raw is None else str(raw)


def _committed(events: list[dict]) -> list[str]:
    """Reasons to believe plan committed to a cut. Mirrors G25's `_planned`:
    either artefact is enough, and only `plan` may write the allocation — an
    orchestrator that writes `assignment` has re-derived the cut, which is
    G25's refusal, not this one's.
    """
    out: list[str] = []
    for e in events:
        # Only `plan` commits the cut — same filter as G25's `_planned`, applied
        # to BOTH branches. An orchestrator-written `plan_finalized` is G25's
        # failure shape, not this gate's: refusing it here would bounce to `plan`
        # work that plan never owned.
        if str(e.get("actor") or "") != "plan":
            continue
        if e.get("action") == "plan_finalized":
            out.append(f"plan_finalized@{e.get('seq')}")
            continue
        if e.get("action") != "writeback":
            continue
        d = e.get("data") or {}
        if d.get("field") == "assignment":
            out.append(f"assignment@{e.get('seq')}")
    return out


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    commitments = _committed(events)
    if not commitments:
        # Nothing to enforce. A run that never planned is G25's refusal, not
        # this one — a gate must stop its own failure shape and no other's.
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="no plan commitment yet; nothing to settle")

    value = _backfill_value(events)
    if value in SETTLED:
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence=f"{commitments[0]} with description_backfill={value!r}")

    if value is None:
        hint = (f"{META_DESCRIPTION_BACKFILL} was never written back — run "
                "bin/plan-intake, ask the human once, then record filled or "
                "declined")
    else:
        hint = (f"{META_DESCRIPTION_BACKFILL}={value!r} is still open — close "
                "it with filled (the sections are there) or declined (the "
                "human chose not to fill them)")
    return GateResult(
        gate=GATE_ID, passed=False,
        evidence=f"{commitments[0]} with description_backfill={value!r}",
        hint=hint,
        detail={"reject_reason": "description_not_settled",
                "description_backfill": value,
                "commitments": commitments},
    )


def self_test() -> list[Case]:
    """Fixtures name the failure shape, not the function."""
    return [
        Case("no-plan-finalized-yet", [], True,
             note="nothing to enforce; G25 covers working without a plan"),
        # The seat is named on purpose. `ev`'s default is `dev`, and a
        # description the dev backfilled is not the settlement plan owes --
        # the field is one `plan` writes after its checklist, and a decline
        # is a person's call.
        Case("plan-finalized-description-settled",
             [ev("plan_finalized", actor="plan"), ev("writeback", actor="plan",
                 field=META_DESCRIPTION_BACKFILL, value="filled")],
             True),
        Case("plan-finalized-human-declined",
             [ev("plan_finalized", actor="plan"), ev("writeback", actor="human",
                 field=META_DESCRIPTION_BACKFILL, value="declined")],
             True,
             note="a human choosing not to fill is a settlement, not a gap"),
        Case("backfill-by-another-seat-is-not-a-settlement",
             [ev("plan_finalized", actor="plan"), ev("writeback", actor="dev",
                 field=META_DESCRIPTION_BACKFILL, value="filled")],
             False,
             note="anyone could settle the description otherwise"),
        # The actor has to match the value's meaning. "filled" is plan's
        # settlement; "declined" is a person choosing not to fill it. Allowing
        # `plan|human` for both let one seat settle for the other -- a human
        # pasting nothing and a plan declining on their behalf are neither the
        # settlement this gate is waiting for.
        Case("human-filled-is-not-a-settlement",
             [ev("plan_finalized", actor="plan"), ev("writeback", actor="human",
                 field=META_DESCRIPTION_BACKFILL, value="filled")],
             False,
             note="'filled' is plan's to write; a human does not settle by saying so"),
        Case("plan-declined-is-not-a-settlement",
             [ev("plan_finalized", actor="plan"), ev("writeback", actor="plan",
                 field=META_DESCRIPTION_BACKFILL, value="declined")],
             False,
             note="'declined' is a person's call; plan cannot choose not to fill on their behalf"),
        Case("plan-finalized-description-stale",
             [ev("plan_finalized", actor="plan")],
             False,
             note="the human confirmed but nothing was pasted"),
        Case("plan-finalized-no-decline-record",
             [ev("plan_finalized", actor="plan"), ev("writeback", actor="plan",
                 field=META_DESCRIPTION_BACKFILL, value="pending")],
             False),
        # G25 accepts an `assignment` writeback in place of `plan_finalized`, so
        # the commitment can land BEFORE the settlement. Closing only the
        # `plan_finalized` path leaves that door open.
        Case("assignment-committed-description-open",
             [ev("writeback", actor="plan", field="assignment", value="[]")],
             False,
             note="G25 will let work start here; the description never settled"),
        Case("assignment-after-settlement",
             [ev("writeback", actor="plan",
                 field=META_DESCRIPTION_BACKFILL, value="filled"),
              ev("writeback", actor="plan", field="assignment", value="[]")],
             True),
        Case("assignment-by-another-actor-is-not-plan-committing",
             [ev("writeback", actor="orchestrator", field="assignment", value="[]")],
             True,
             note="only plan commits the cut; G25 already refuses anyone else"),
        Case("plan-finalized-by-wrong-seat",
             [ev("plan_finalized", actor="orchestrator")],
             True,
             note="G25 owns a plan_finalized from the wrong seat, not this gate"),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
