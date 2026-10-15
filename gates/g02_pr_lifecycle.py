#!/usr/bin/env python3
"""G2 — a PR is not a delivery, and a merge sha is not a plan.

Opening a PR says nothing about the work landing. Two things are refused: a
run that ends right after opening one (no test, no review, no handoff), and any
writeback that claims `merge_commit_sha` or `done` before a `pr_merged` event
exists. The sha is evidence that a merge happened; writing it earlier claims a
merge that did not.

Refuses: pr_created with nothing after it · merge_commit_sha / done written
before pr_merged.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, has, run_cli, seqs  # noqa: E402

GATE_ID = "G2"
GATE_NAME = "pr_lifecycle"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug")
GATE_STOPS = "declaring done right after opening a PR, or writing a merge sha before the merge"
BOUNCE_TARGET = "orchestrator"

MERGE_CLAIM_FIELDS = ("merge_commit_sha", "merge_sha", "done", "status", "state")
POST_PR_EVIDENCE = ("test_run", "review_verdict", "handoff_enqueued", "pr_merged",
                    "phase_completed", "iteration_completed")


def check(events: list[dict], workspace=None) -> GateResult:
    if not has(events, "pr_created"):
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="no PR opened in this run; nothing to police")

    problems: list[str] = []

    pr_seq = max(seqs(events, "pr_created"))
    after = [e for e in events if isinstance(e.get("seq"), int) and e["seq"] > pr_seq]
    if not any(e.get("action") in POST_PR_EVIDENCE for e in after):
        problems.append(
            "pr_created is the last thing that happened — no test, review or handoff after it"
        )

    merged_seqs = seqs(events, "pr_merged")
    for e in events_with_writeback_claims(events):
        field = str((e.get("data") or {}).get("field", ""))
        if field not in MERGE_CLAIM_FIELDS:
            continue
        val = str((e.get("data") or {}).get("value", "")).lower()
        claims_merge = field.startswith("merge") or val in ("done", "merged", "closed")
        if not claims_merge:
            continue
        s = e.get("seq")
        if not merged_seqs or (isinstance(s, int) and s < min(merged_seqs)):
            problems.append(
                f"writeback {field}={val!r} at seq {s} precedes any pr_merged event"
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

    return [
        Case("no-pr-vacuous-pass", [wb_note], True),
        Case("pr-then-test", [pr, test], True),
        Case("pr-then-merged-then-sha", [pr, test, merged, wb_sha], True),
        Case("pr-as-final-act", [pr], False),
        Case("sha-before-merge", [pr, wb_sha, test], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
