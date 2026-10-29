#!/usr/bin/env python3
"""Derive a verdict from the trace. The agent does not get a vote.

Decentralised on purpose: there is no single place an agent can reach to flip
its grade. The verdict is a function of the events, and the events are facts
with a closed action set and system-assigned ordering.

    python3 gates/verdict.py --workspace . [--json] [--out verdict.json]

exit 0 pass · exit 1 reject · exit 2 refused

What it does:
  1. Infers `task_type` from the events (never from a field the agent set).
  2. Looks up that type's `must_have_actions`. Any one missing is a veto —
     there is no partial pass.
  3. Runs the gates that speak to the verdict and records which of them
     disagreed.
  4. Writes `verdict.json` with the evidence it used, so a reader can see why.

A `verdict=pass` written by an agent into its own trace is ignored entirely;
that claim is checked by G7, not consumed here.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates import _lib  # noqa: E402

GATE_DIR = Path(__file__).resolve().parent

# What a type of work must have produced before a pass is even considered.
MUST_HAVE: dict[str, tuple[str, ...]] = {
    "development": ("task_started", "plan_drafted", "code_changed", "test_run",
                    "pr_created"),
    "analysis": ("task_started", "context_read", "writeback"),
    # A run that stopped on a wall identifies its work and claims no delivery.
    # Whether it really hit one (blocked_set or escalate_request) is G1's call
    # -- one rule, one owner -- so the must-have here is just the identity.
    "blocked": ("task_started",),
    "unknown": ("task_started",),
}

#: Actions required only when the work took that shape. `plan_drafted` is one:
#: `finalize.mode_of` calls a trace with no plan on record `legacy_reconcile`,
#: and the rules say a direct dispatch "still has to close"
#: (`rules/agent-quantities-principles.md`, the legacy_reconcile row). Asking
#: for it unconditionally is asking for evidence the work never promised — a
#: contradiction, not a check. `mode_of` already knows the difference; this
#: is where the requirement starts listening to it.
SHAPE_BOUND: dict[str, tuple[str, ...]] = {
    "development": ("plan_drafted",),
}


def required_actions(task_type: str, events: list[dict]) -> tuple[str, ...]:
    """What this run must have produced, given the shape it actually took."""
    need = MUST_HAVE[task_type]
    from gates.finalize import mode_of  # local: gates enumerate this module
    if mode_of(events) != "legacy_reconcile":
        return need
    skip = set(SHAPE_BOUND.get(task_type, ()))
    return tuple(a for a in need if a not in skip)

# Gates whose disagreement vetoes a pass. The rest inform the report but do not
# decide — otherwise a run cannot finish anything at all.
VETO_GATES = ("G1", "G2", "G6", "G7", "G14")


# One implementation of the inference, over in G1. Two copies of the same rule
# drift, and a verdict derived from one shape while the gate graded another is
# a rule with two answers.
from gates.g01_task_type import infer_task_type  # noqa: E402


def run_gates(events: list[dict], workspace, issue_key=None) -> list[dict]:
    out = []
    for mod in sorted(_lib.iter_gate_modules(), key=lambda m: getattr(m, "GATE_ID", "")):
        gid = getattr(mod, "GATE_ID", "?")
        try:
            res = mod.check(events, workspace, issue_key=issue_key)
        except Exception as exc:  # noqa: BLE001
            out.append(_lib.apply_bypass(
                {"gate": gid, "passed": False, "error": repr(exc)}, events, gid))
            continue
        # `effective` is the runner's signal and this is a runner. Computing it
        # here rather than only in `run_cli` is what stops a human override
        # meaning one thing at the gate CLI and another in the verdict.
        out.append(_lib.apply_bypass(res.to_json(), events, gid))
    return out


def compute(events: list[dict], workspace=None, issue_key=None) -> dict:
    # Events are already scoped: per-issue traces contain only this issue's
    # events.  No post-hoc filtering needed.
    task_type = infer_task_type(events)
    missing = [a for a in required_actions(task_type, events)
               if not _lib.has(events, a)]

    gate_results = run_gates(events, workspace, issue_key=issue_key)
    by_id = {g["gate"]: g for g in gate_results}
    # Veto on `effective`, not raw `passed`. A gate a human overruled is a
    # fact the runner already knows about; vetoing it here made the verdict
    # disagree with the close-out it is meant to grade.
    vetoed = [g for gid, g in sorted(by_id.items())
              if gid in VETO_GATES and g.get("effective") == "fail"]

    reasons: list[str] = []
    if missing:
        reasons.append("missing required actions: " + ", ".join(missing))
    for g in vetoed:
        reasons.append(f"{g['gate']} failed: {g.get('evidence', '')}")

    unverified = [g["gate"] for g in gate_results
                  if g.get("passed") and "unverified" in str(g.get("evidence", "")).lower()]

    # An override must be on the record. Derived from the events, the same
    # list finalize's close-out surfaces — including overrides on a check
    # *inside* a gate (H1 under G15), which never set `bypassed` on the gate
    # and so vanished from a payload-based collect. `missing_actions` is
    # deliberately not influenced: a missing event is not a gate failure and
    # is nobody's to waive.
    ids = list(by_id)
    for g in gate_results:
        ids.extend(str(c.get("name") or "")
                   for c in (g.get("detail") or {}).get("checks", []) if isinstance(c, dict))
    overrides = _lib.live_bypasses_for([i for i in ids if i], events)

    verdict = "pass" if not reasons else "reject"
    return {
        "verdict": verdict,
        "task_type": task_type,
        "missing_actions": missing,
        "reasons": reasons,
        "unverified": unverified,
        "live_bypasses": overrides,
        "gates": gate_results,
        "derived_from": _lib.seqs(events),
        "event_count": len(events),
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="gates/verdict")
    p.add_argument("--workspace")
    p.add_argument("--trace")
    p.add_argument("--issue", help="issue key to scope the verdict to")
    p.add_argument("--json", action="store_true")
    p.add_argument("--out", help="also write the verdict JSON here")
    a = p.parse_args(argv)

    if not a.workspace and not a.trace:
        print("verdict: need --workspace or --trace", file=sys.stderr)
        return 2

    issue_key = a.issue or os.environ.get("QUANT_ISSUE_KEY") or None
    events = _lib.read_events(a.workspace, a.trace, issue_key=issue_key)
    # Derive key from events when not set — the documented invocation
    # (gates/verdict.py --workspace .) must still scope to one issue.
    if issue_key is None and a.workspace and not a.trace:
        derived = _lib._issue_key_of(events)
        if derived:
            derived = _lib._ctx_alias_map(a.workspace).get(derived, derived)
            per_issue = _lib.read_events(a.workspace, issue_key=derived)
            if per_issue:
                events = per_issue
                issue_key = derived
    result = compute(events, a.workspace, issue_key=issue_key)

    if a.out:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                       encoding="utf-8")

    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"verdict: {result['verdict']}  task_type={result['task_type']}  "
              f"events={result['event_count']}")
        for r in result["reasons"]:
            print(f"  - {r}")
        if result["unverified"]:
            print("  unverified: " + ", ".join(result["unverified"]))

    return 0 if result["verdict"] == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
