#!/usr/bin/env python3
"""G2 — a PR is not a delivery, and a merge sha is not a plan.

Opening a PR says nothing about the work landing. Two things are refused: a
run that ends right after opening one (no test, no review, no handoff), and any
writeback that claims `merge_commit_sha` or `done` before a `pr_merged` event
exists. The sha is evidence that a merge happened; writing it earlier claims a
merge that did not.

A merge claim is checked against *the merge it names*, not against "a merge
happened at some point". On an issue with more than one PR, a writeback
carrying the sha of a PR that has not merged yet used to pass as soon as any
earlier PR merged. The claim's value has to match a real `pr_merged` — its
`merge_commit_sha` or its `url`.

The canonical close-out is `field=status_done, value=done` (what G24's
`DONE_FIELDS` and the finalize hint both use). It claims the work is finished
and merged, so it is a merge claim like any other — writing it before any
`pr_merged` is claiming a merge that did not happen. The same rule runs
whether or not a `pr_created` is on the record: a finalize turn that only
wrote the close-out is exactly the case that used to walk through the early
return.

And `phase_completed` is not post-PR evidence. A phase cannot be completed by
completing it — G4 says so in as many words — so `pr_created` followed only by
a self-declared `phase_completed` is still a PR with nothing after it.

Refuses: pr_created with nothing real after it · any writeback claiming a
merge (merge_commit_sha / merge_sha / status_done / issue_status / done /
status / state=merged|done|closed) whose value matches no `pr_merged`.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, filter_issue_events, has, run_cli, seqs, _issue_key_of  # noqa: E402

GATE_ID = "G2"
GATE_NAME = "pr_lifecycle"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug")
GATE_STOPS = "declaring done right after opening a PR, or writing a merge sha before the merge"
BOUNCE_TARGET = "orchestrator"

# A writeback in any of these fields can claim the merge happened. The
# canonical close-out is `status_done=done` -- G24's DONE_FIELDS and the
# finalize hint both name it -- and `issue_status` is its sibling.
MERGE_CLAIM_FIELDS = ("merge_commit_sha", "merge_sha", "merge_url",
                      "status_done", "issue_status",
                      "done", "status", "state")
# What counts as work after the PR. `phase_completed` is not in here: it is an
# administrative self-declaration (see G4), and letting it stand is how a PR
# looked followed by "real evidence".
POST_PR_EVIDENCE = ("test_run", "review_verdict", "handoff_enqueued", "pr_merged",
                    "iteration_completed")


def _merged_values(events: list[dict]) -> set[str]:
    """What a merge claim may name: the shas and urls of real pr_merged events."""
    out: set[str] = set()
    for e in events_with(events, "pr_merged"):
        d = e.get("data") or {}
        for key in ("merge_commit_sha", "merge_sha", "url"):
            v = d.get(key)
            if v:
                out.add(str(v))
    return out


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    problems: list[str] = []

    # The merge-claim rule runs unconditionally. A writeback that says "done"
    # or carries a merge sha is claiming a merge, PR on the record or not.
    known = _merged_values(events)
    for e in events_with_writeback_claims(events):
        field = str((e.get("data") or {}).get("field", ""))
        if field not in MERGE_CLAIM_FIELDS:
            continue
        val = str((e.get("data") or {}).get("value", ""))
        low = val.lower()
        # `status_done=done` is the canonical close-out (G24's DONE_FIELDS).
        # G24 treats status_done, status, and issue_status as equivalent
        # close-out spellings.  A done close-out written before any pr_merged
        # is premature.  Ordering is by seq; with no seq information, fall
        # back to "any pr_merged exists".
        if field in ("status_done", "status", "issue_status") and low == "done":
            wb_seq = e.get("seq")
            wb_seq = wb_seq if isinstance(wb_seq, int) and not isinstance(wb_seq, bool) else None
            merged_before = False
            for m in events_with(events, "pr_merged"):
                m_seq = m.get("seq")
                m_seq = m_seq if isinstance(m_seq, int) and not isinstance(m_seq, bool) else None
                if wb_seq is not None and m_seq is not None:
                    if m_seq < wb_seq:
                        merged_before = True
                        break
                else:
                    merged_before = True  # no ordering info — legacy fallback
                    break
            if merged_before:
                continue
        claims_merge = (field.startswith("merge")
                        or field in ("status_done", "issue_status")
                        or low in ("done", "merged", "closed"))
        if not claims_merge:
            continue
        if val in known or low in known:
            continue
        problems.append(
            f"writeback {field}={val!r} at seq {e.get('seq')} claims a merge, "
            f"but no pr_merged event carries that value"
        )

    if not has(events, "pr_created"):
        if problems:
            return GateResult(
                gate=GATE_ID, passed=False,
                evidence="; ".join(problems),
                hint="write merge_commit_sha / status_done only from the "
                     "pr_merged event that records it",
                detail={"problems": problems},
            )
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="no PR opened and no merge claimed")

    pr_seq = max(seqs(events, "pr_created"))
    after = [e for e in events if isinstance(e.get("seq"), int) and e["seq"] > pr_seq]
    if not any(e.get("action") in POST_PR_EVIDENCE for e in after):
        problems.append(
            "pr_created is the last thing that happened — no test, review or handoff after it"
        )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="open the PR, then test / review / hand off; write merge_commit_sha only from pr_merged",
            detail={"problems": problems},
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence=f"pr_created at seq {pr_seq} is followed by real evidence")


def events_with_writeback_claims(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("action") == "writeback"]


def self_test() -> list[Case]:
    pr = {"action": "pr_created", "actor": "dev", "phase": "P6",
          "data": {"url": "https://x/pr/1", "target_branch": "develop",
                   "source_branch": "f", "sha": "abc"}}
    test = {"action": "test_run", "actor": "dev", "phase": "P3",
            "data": {"cmd": "pytest", "exit_code": 0, "log_path": "task/t.log",
                     "test_count": 1, "failed_count": 0}}
    merged = {"action": "pr_merged", "actor": "orchestrator", "phase": "P7",
              "data": {"url": "https://x/pr/1", "merge_commit_sha": "deadbeef"}}
    wb_sha = {"action": "writeback", "actor": "dev", "phase": "P7",
              "data": {"field": "merge_commit_sha", "value": "deadbeef",
                       "target": "multica", "issue_id": "QUANT-1"}}
    wb_note = {"action": "writeback", "actor": "dev", "phase": "P7",
               "data": {"field": "note", "value": "x", "target": "multica",
                        "issue_id": "QUANT-1"}}
    wb_done = {"action": "writeback", "actor": "dev", "phase": "P7",
               "data": {"field": "status_done", "value": "done",
                        "target": "multica", "issue_id": "QUANT-1"}}

    return [
        Case("no-pr-vacuous-pass", [wb_note], True),
        Case("pr-then-test", [pr, test], True),
        Case("pr-then-merged-then-sha", [pr, test, merged, wb_sha], True),
        Case("pr-as-final-act", [pr], False),
        Case("sha-before-merge", [pr, wb_sha, test], False),
        Case("status-done-after-merge", [pr, test, merged, wb_done], True),
        Case("status-done-before-merge", [pr, wb_done, test], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
