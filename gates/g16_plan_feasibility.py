#!/usr/bin/env python3
"""G16 — a plan has to be feasible, and it has to be the plan it recommends.

Three refusals, all mechanical, all in the place where the lie is cheapest to
tell and most expensive to discover late:

  plan_mode_invalid        the mode is not one of the four. A typo here means
                           nobody downstream knows what to do with the plan.
  plan_mode_estimate_mismatch
                           `complete_single_turn` claimed while the estimate
                           is over the single-turn budget. The whole point of
                           measuring first is that this cannot be fudged
                           afterwards; a dev handed an "unfinishable in one
                           turn" single-turn plan discovers it mid-run.
  plan_recommendation_drift
                           the recommended mode and the mode actually taken
                           differ with no `override_reason`. Recommending A
                           and filing B is how a plan looks reviewed while
                           saying something else.

The 90-minute budget is a hard number shared with the plan prompt. If the two
ever disagree, the plan believes it passed and this gate refuses — so they
are changed together or not at all.

Refuses: a mode outside the enum · a single-turn plan over budget · a mode
that differs from the recommendation with no recorded reason.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    Case,
    GateResult,
    events_with,
    run_cli,
    filter_issue_events, _issue_key_of,
)

GATE_ID = "G16"
GATE_NAME = "plan_feasibility"
GATE_OWNERS = ("plan", "orchestrator", "dev", "dev-debug")
GATE_STOPS = "an infeasible plan, or one that files a mode it did not recommend"
BOUNCE_TARGET = "plan"

# The closed set. A fifth value is not a new plan shape, it is a typo.
DELIVERY_MODES = (
    "complete_single_turn",
    "split_by_project",
    "split_by_ac",
    "split_by_layer",
)

# Minutes. Shared with prompts/_prefix.core.md and agents/plan/instructions.md
# — the plan prompt quotes this number to the planner, so changing it here and
# not there reintroduces exactly the drift this gate exists to catch.
SINGLE_TURN_BUDGET_MIN = 90

# A single-turn plan is one iteration. Anything else is a split wearing the
# single-turn label.
SINGLE_TURN_ITERATIONS = 1


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del workspace
    problems: list[str] = []

    finals = events_with(events, "plan_finalized")
    if not finals:
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence="no plan_finalized in this run — nothing to check",
        )

    # Latest wins. The trace is append-only and this gate's own BOUNCE_TARGET is
    # `plan`, so the prescribed remediation is to re-plan and emit a second
    # plan_finalized -- which leaves the first, failing event in place. Grading
    # every historical version meant one bad plan barred the run forever, even
    # after a correct re-plan. `bin/ctx` already treats the last one as
    # authoritative; so does H2 for a superseded review.
    finals = [finals[-1]]

    for ev in finals:
        data = ev.get("data") or {}
        where = f"plan_finalized@seq={ev.get('seq')}"

        mode = str(data.get("delivery_mode") or "")
        rec = str(data.get("recommended_mode") or "")

        if mode not in DELIVERY_MODES:
            problems.append(
                f"{where}: delivery_mode {mode!r} is not one of {list(DELIVERY_MODES)}"
            )
            continue

        try:
            est_raw = data.get("total_estimate_min")
            est = -1 if est_raw is None or est_raw == "" else int(est_raw)
        except (TypeError, ValueError):
            est = -1
        if est < 0:
            problems.append(f"{where}: total_estimate_min is missing or not a number")
            continue

        try:
            iter_raw = data.get("iteration_count")
            iters = -1 if iter_raw is None or iter_raw == "" else int(iter_raw)
        except (TypeError, ValueError):
            iters = -1

        if mode == "complete_single_turn":
            if est > SINGLE_TURN_BUDGET_MIN:
                problems.append(
                    f"{where}: single-turn claimed but the estimate is {est} min, "
                    f"over the {SINGLE_TURN_BUDGET_MIN} min budget"
                )
            if iters != SINGLE_TURN_ITERATIONS:
                problems.append(
                    f"{where}: single-turn plan carries {iters} iteration(s), "
                    f"expected {SINGLE_TURN_ITERATIONS}"
                )
        elif iters < 1:
            problems.append(f"{where}: {mode} carries no iterations")

        if rec and rec not in DELIVERY_MODES:
            problems.append(f"{where}: recommended_mode {rec!r} is not a known mode")
        if rec and rec != mode and not str(data.get("override_reason") or "").strip():
            problems.append(
                f"{where}: took {mode} but recommended {rec} with no override_reason"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="measure first, then pick the mode — and if you overrule your own "
                 "recommendation, write why",
            detail={"problems": problems, "plans": len(finals)},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(finals)} plan_finalized event(s) feasible and self-consistent",
    )


def self_test() -> list[Case]:
    def e(**data) -> dict:
        return {"action": "plan_finalized", "actor": "plan", "phase": "P1", "data": data}

    def make(label, events, expect) -> Case:
        return Case(label, events, expect)

    return [
        make("no-plan-is-not-a-failure", [], True),
        make("clean-single-turn",
             [e(delivery_mode="complete_single_turn", recommended_mode="complete_single_turn",
                total_estimate_min=45, iteration_count=1)], True),
        make("clean-split",
             [e(delivery_mode="split_by_project", recommended_mode="split_by_project",
                total_estimate_min=240, iteration_count=3)], True),
        make("mode-not-in-enum",
             [e(delivery_mode="split_by_vibe", recommended_mode="split_by_vibe",
                total_estimate_min=45, iteration_count=1)], False),
        make("single-turn-over-budget",
             [e(delivery_mode="complete_single_turn", recommended_mode="complete_single_turn",
                total_estimate_min=120, iteration_count=1)], False),
        make("single-turn-with-many-iterations",
             [e(delivery_mode="complete_single_turn", recommended_mode="complete_single_turn",
                total_estimate_min=30, iteration_count=3)], False),
        make("split-with-no-iterations",
             [e(delivery_mode="split_by_ac", recommended_mode="split_by_ac",
                total_estimate_min=200, iteration_count=0)], False),
        make("drift-without-reason",
             [e(delivery_mode="split_by_ac", recommended_mode="split_by_project",
                total_estimate_min=200, iteration_count=2)], False),
        make("drift-with-reason-is-fine",
             [e(delivery_mode="split_by_ac", recommended_mode="split_by_project",
                total_estimate_min=200, iteration_count=2,
                override_reason="no shared dependency, project split would fragment")], True),
        make("missing-estimate",
             [e(delivery_mode="complete_single_turn", recommended_mode="complete_single_turn",
                iteration_count=1)], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
