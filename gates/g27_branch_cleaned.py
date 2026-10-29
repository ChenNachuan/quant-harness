#!/usr/bin/env python3
"""G27 — the branch a PR came from is gone once the PR is in.

Sixteen merged pull requests on the product repo left sixteen `agent/*`
branches behind. Nothing deleted them: `finalize` ran `gh pr merge --merge`
and stopped. The repo filled with the husks of delivered work, and after a
few weeks nobody could tell a live branch from a corpse without checking
each one's PR by hand.

The fix is not "remember to tidy up". It is that deleting is an action with
evidence, like merging. `pr_created` already carries `source_branch` — the
name is on the trace — so there is no ambiguity about which ref is in
question, and a `branch_deleted` event is what says the ref was actually
removed.

Ordering matters and is checked by other gates: merge, then delete, then
`pr_merged`, then `done`. This gate asks the simpler question — once a PR is
merged, did anyone clean up the branch it came from?

A human who deletes the branch by hand is recorded as `human`, which is
honest. An agent that merges and walks away is not.

Refuses: a `pr_merged` whose source branch has no `branch_deleted` · a
`branch_deleted` from an actor that is not `finalize` or `human`.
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

GATE_ID = "G27"
GATE_NAME = "branch_cleaned"
GATE_OWNERS = ("finalize", "dev", "test", "review")
GATE_STOPS = "a merged PR whose source branch was left behind"
BOUNCE_TARGET = "finalize"

#: Who may delete the branch. `finalize` is the closer; a person cleaning up
#: by hand is a fact, not a violation, and is recorded as `human`.
DELETERS = {"finalize", "human"}


def _branch_of(e: dict) -> str:
    return str((e.get("data") or {}).get("source_branch") or "").strip()


def _deleted_branch(e: dict) -> str:
    return str((e.get("data") or {}).get("branch") or "").strip()


def _who(e: dict) -> str:
    return str(e.get("actor") or "")


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del workspace  # decides from the trace alone
    problems: list[str] = []

    created = {_branch_of(e): str((e.get("data") or {}).get("url") or "")
               for e in events if e.get("action") == "pr_created"}
    branches_made = {b for b in created if b}
    merged_prs = [e for e in events if e.get("action") == "pr_merged"]
    deleted = {_deleted_branch(e) for e in events
               if e.get("action") == "branch_deleted"}
    deleted.discard("")

    # Only the branches whose PR actually merged are delivered and owed a
    # deletion. `pr_merged` carries no `source_branch`, so the link is the PR
    # url: `pr_created.url` <-> `pr_merged.url`. Demanding every branch ever
    # created be deleted the moment any PR merged refused legitimate work — a
    # second, still-open PR's branch read as "merged and never deleted".
    merged_urls = {str((e.get("data") or {}).get("url") or "")
                   for e in merged_prs}
    merged_urls.discard("")
    delivered = {branch for branch, url in created.items()
                 if branch and url in merged_urls}

    for e in events:
        if e.get("action") != "branch_deleted":
            continue
        who = _who(e)
        if who not in DELETERS:
            problems.append(
                f"seq {e.get('seq')}: branch_deleted from {who!r} — only "
                f"{sorted(DELETERS)} may delete a delivered branch"
            )

    for branch in sorted(delivered):
        if branch not in deleted:
            problems.append(
                f"branch {branch!r} was merged and never deleted — the "
                f"repo keeps the husk of delivered work"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="merge with --delete-branch, or delete every pr_created's "
                 "source_branch and record it as a branch_deleted event. An "
                 "already-deleted branch is a success, not a failure",
            detail={"problems": problems, "created": sorted(branches_made),
                    "deleted": sorted(deleted), "merges": len(merged_prs),
                    "bounce_to": "finalize"},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(branches_made)} source branch(es), {len(merged_prs)} "
                 f"merge(s), {len(deleted)} deletion(s) — nothing left behind",
        detail={"created": sorted(branches_made), "deleted": sorted(deleted),
                "merges": len(merged_prs)},
    )


def self_test() -> list[Case]:
    def ev(action: str, actor: str, seq: int, **data) -> dict:
        return {"action": action, "actor": actor, "phase": "P7", "seq": seq,
                "data": data}

    def make(label: str, events, expect_pass: bool) -> Case:
        return Case(label, events, expect_pass)

    pr = ev("pr_created", "dev", 1, url="https://github.com/o/r/pull/9",
            target_branch="develop", source_branch="agent/dev/QUANT-18-x",
            sha="abc123")
    merged = ev("pr_merged", "finalize", 3,
                url="https://github.com/o/r/pull/9", merge_commit_sha="def456")
    cleaned = ev("branch_deleted", "finalize", 2,
                 branch="agent/dev/QUANT-18-x",
                 url="https://github.com/o/r/pull/9")

    return [
        make("nothing-to-clean", [], True),
        make("merged-and-cleaned", [pr, cleaned, merged], True),
        make("a-human-tidied-up",
             [pr, merged,
              ev("branch_deleted", "human", 4, branch="agent/dev/QUANT-18-x",
                 url="https://github.com/o/r/pull/9")], True),
        make("sixteen-husks-left-behind", [pr, merged], False),
        make("deleted-the-wrong-branch",
             [pr, merged,
              ev("branch_deleted", "finalize", 4, branch="agent/dev/other",
                 url="https://github.com/o/r/pull/9")], False),
        make("dev-deleted-the-branch",
             [pr,
              ev("branch_deleted", "dev", 2, branch="agent/dev/QUANT-18-x",
                 url="https://github.com/o/r/pull/9"),
              merged], False),
        make("open-pr-needs-no-cleanup-yet", [pr], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
