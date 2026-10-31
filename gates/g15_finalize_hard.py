#!/usr/bin/env python3
"""G15 — the close-out is mechanical too.

`finalize.py` already refuses to ask an LLM whether a PR is merged. This gate
puts that refusal into the gate set so the same standard applies whether a run
closes out through finalize or is graded later from its trace.

H1 PR status · H2 review verdict · H3 metadata written back · H4 no open
block · H5 iteration count. Any failure is a failure; there is no weighted
score and no "mostly done".

A hard check a **human** has overridden is not counted as a failure — the
person already decided, and there is nobody left to bounce to. It is never
silently dropped: the override stays on the check (`bypassed`), and the
evidence names who overruled what. The check's own verdict is not rewritten;
`passed` is what the gate found, `effective` is what a runner acts on.

Refuses: any of the seven objective checks failing, and not overridden.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, apply_bypass, run_cli  # noqa: E402

GATE_ID = "G15"
GATE_NAME = "finalize_hard_checks"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "a close-out that any of the seven objective checks would refuse"
BOUNCE_TARGET = "finalize"


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    from gates import finalize  # local import: finalize pulls in gh shelling

    results = finalize.run_all(events, use_gh=False, workspace=workspace, issue_key=issue_key)
    # Act on `effective`, the same signal finalize's own close-out and the
    # gate CLI use. Grading on raw `passed` meant a check a human had already
    # overruled still bounced the close-out — three tools, three answers to
    # "did this gate pass?". The override stays visible on the check: it is a
    # second fact, not a rewrite of the first.
    for r in results:
        apply_bypass(r, events, str(r.get("name") or ""))

    failed = [r for r in results if r.get("effective") == "fail"]
    overridden = [r for r in results if r.get("bypassed")]

    if failed:
        # Routing was already on the result -- `bounce_to`, `reject_reason` --
        # and it went into `detail`, which nothing reads aloud. A gate that
        # knows where the work goes back to and prints only `name: evidence`
        # is half a gate: the runner is parked with a verdict and no way out.
        routed = []
        for r in failed:
            to = r.get("bounce_to")
            why = r.get("why") or ""
            if to:
                line = f"{r['name']} → bounce to {to}"
                if why:
                    line += f": {why}"
                routed.append(line)
        hint = "hard checks are not negotiable; fix the fact, do not argue with it"
        if routed:
            hint += " — " + "; ".join(routed)
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(f"{r['name']}: {r['evidence']}" for r in failed),
            hint=hint,
            detail={"checks": results},
            repair_hint=routed[0] if routed else "",
            suggestions=routed,
        )
    note = ""
    if overridden:
        note = "; " + "; ".join(
            f"{r['name']} overridden by "
            f"{r['bypassed'].get('by') or r['bypassed'].get('set_by')}"
            for r in overridden)
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence="; ".join(f"{r['name']} ok" for r in results) + note,
        detail={"checks": results},
    )


def self_test() -> list[Case]:
    def e(action: str, actor: str = "dev", phase: str = "P3", **data) -> dict:
        return {"action": action, "actor": actor, "phase": phase, "data": data}

    pr = e("pr_created", phase="P6", url="https://github.com/o/r/pull/1",
           target_branch="develop", source_branch="f", sha="abc")
    merged = e("pr_merged", actor="orchestrator", phase="P7",
               url="https://github.com/o/r/pull/1", merge_commit_sha="dead")
    rev = e("review_verdict", actor="review", phase="P4", verdict="approved",
            reviewer="review", findings_count=0, must_fix_count=0)
    # The second opinion is a separate source. Two verdicts from one actor is
    # one opinion counted twice, which is the failure this arrangement exists
    # to prevent — so the clean fixture carries both.
    ocr_rev = e("review_verdict", actor="ocr", phase="P4", verdict="approved",
                reviewer="ocr", findings_count=0, must_fix_count=0,
                severity_counts={}, category_counts={})
    wb = e("writeback", phase="P7", field="pr_url",
           value="https://github.com/o/r/pull/1", target="multica", issue_id="Q1")
    code = e("code_changed", phase="P2", files=["a.py"],
             diff_stat={"additions": 1, "deletions": 0})
    test = e("test_run", phase="P3", cmd="pytest", exit_code=0,
             log_path="t.log", test_count=1, failed_count=0)
    round_ok = e("iteration_completed", phase="P5", round=1, verdict="pass")
    five_rounds = [e("iteration_completed", phase="P5", round=i, verdict="fail")
                   for i in range(1, 6)]
    block = e("blocked_set", phase="M-1", reason_code="infra_unavailable",
              evidence="uv sync failed with Connection refused to pypi.org")

    def _routing_renders(events):
        r = check(events, workspace=None)
        missing = [t for t in ("bounce to", "after the cap this is a decision")
                   if t not in r.hint]
        return GateResult(
            gate=GATE_ID, passed=not missing,
            evidence=("hint carries the routing" if not missing
                      else f"hint is silent about {missing}"),
            detail={"hint": r.hint, "repair_hint": r.repair_hint,
                    "suggestions": r.suggestions},
        )

    clean = [code, test, rev, ocr_rev, round_ok, pr, merged, wb]
    return [
        Case("all-pass", clean, True),
        Case("H1-pr-target-main",
             [code, test, rev, ocr_rev, round_ok,
              e("pr_created", phase="P6", url="https://github.com/o/r/pull/1",
                target_branch="main", source_branch="f", sha="abc"),
              merged, wb], False),
        Case("H2-no-review", [code, test, round_ok, pr, merged, wb], False),
        Case("H2-one-source-only", [code, test, rev, round_ok, pr, merged, wb], False),
        # A superseded grade is history. The latest verdict per reviewer is
        # the standing one — `needs_changes` then `approved` is a pass.
        Case("H2-stale-verdict-superseded",
             [code, test,
              e("review_verdict", actor="review", phase="P4", verdict="needs_changes",
                reviewer="review", findings_count=1, must_fix_count=1),
              rev, ocr_rev, round_ok, pr, merged, wb], True),
        # The reverse order is not a pass: the standing grade is the later one.
        Case("H2-later-verdict-needs-changes",
             [code, test, rev,
              e("review_verdict", actor="review", phase="P5", verdict="needs_changes",
                reviewer="review", findings_count=1, must_fix_count=1),
              ocr_rev, round_ok, pr, merged, wb], False),
        Case("H3-no-writeback", [code, test, rev, ocr_rev, round_ok, pr, merged], False),
        Case("H4-open-block", clean + [block], False),
        Case("H5-too-many-rounds",
             [code, test, rev, ocr_rev] + five_rounds + [pr, merged, wb], False),
        # Routing has to reach the sentence a human reads. It used to stop at
        # `detail`, so H5 reported "4 rounds exceeds 3" and never said the cap
        # is a decision for the orchestrator rather than another attempt.
        Case("routing-reaches-the-hint", [], True,
             check_fn=lambda _ev, _ws: _routing_renders(
                 [code, test, rev, ocr_rev] + five_rounds + [pr, merged, wb])),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
