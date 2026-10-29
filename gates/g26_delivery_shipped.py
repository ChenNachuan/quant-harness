#!/usr/bin/env python3
"""G26 — a change that was made has to land somewhere durable.

QUANT-18 was a two-line documentation correction. Dev edited
`docs/ROADMAP.md`, reported "done" with the verification commands in a
comment, and stopped. The branch was never committed, never pushed, no PR was
opened. The diff lived only in that run's workdir, which is thrown away.

Review then read that uncommitted diff and passed it. Every check on the way
out was green, and the only place the change existed was a directory nobody
would look at again.

That is not a process nicety. A change nobody can retrieve is not a change —
it is a claim. The whole harness exists to refuse claims, and this is the
claim it was missing: *I did the work*.

So: if code was touched, something durable must hold it. A PR is that
something; the trace's `pr_created` is the record that it exists.

Refuses: a `code_changed` with no `pr_created` behind it · a `pr_created`
carrying no URL · code changed after the PR already merged.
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

GATE_ID = "G26"
GATE_NAME = "delivery_shipped"
GATE_OWNERS = ("dev", "dev-debug", "test", "review", "finalize")
GATE_STOPS = "a change that was made and then left in a directory nobody keeps"
BOUNCE_TARGET = "dev"


def _seq(e: dict):
    v = e.get("seq")
    return v if isinstance(v, int) else None


def _files(e: dict) -> list[str]:
    raw = (e.get("data") or {}).get("files") or []
    return [str(f) for f in raw] if isinstance(raw, list) else [str(raw)]


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del workspace  # decides from the trace alone
    problems: list[str] = []

    changed = [e for e in events if e.get("action") == "code_changed"]
    created = [e for e in events if e.get("action") == "pr_created"]
    merged = [e for e in events if e.get("action") == "pr_merged"]

    if changed and not created:
        touched = sorted({f for e in changed for f in _files(e)})
        problems.append(
            f"{len(changed)} code_changed event(s) and no pr_created — "
            f"{', '.join(touched[:6]) or 'the diff'} was made and never shipped"
        )

    for e in created:
        url = str((e.get("data") or {}).get("url") or "").strip()
        if not url:
            problems.append(
                f"seq {_seq(e)}: pr_created with no url — a PR that cannot be "
                f"opened is not a delivery"
            )

    if merged and created:
        last_merge = max((_seq(e) for e in merged if _seq(e) is not None),
                         default=None)
        if last_merge is not None:
            for e in changed:
                s = _seq(e)
                if s is not None and s > last_merge:
                    problems.append(
                        f"seq {s}: code changed after the PR merged at seq "
                        f"{last_merge} — that change shipped nowhere"
                    )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="open the PR before you say you are done. `git diff` in your "
                 "workdir is not a delivery; `pr_created` with a URL is",
            detail={"problems": problems, "changed": len(changed),
                    "created": len(created), "merged": len(merged),
                    "bounce_to": "dev"},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(changed)} change event(s), {len(created)} PR(s), "
                 f"{len(merged)} merge(s) — nothing left in a workdir",
        detail={"changed": len(changed), "created": len(created),
                "merged": len(merged)},
    )


def self_test() -> list[Case]:
    def ev(action: str, actor: str, seq: int, **data) -> dict:
        return {"action": action, "actor": actor, "phase": "P2", "seq": seq,
                "data": data}

    def make(label: str, events, expect_pass: bool) -> Case:
        return Case(label, events, expect_pass)

    change = ev("code_changed", "dev", 1,
                files=["docs/ROADMAP.md"], diff_stat="docs/ROADMAP.md | +2 -2")
    pr = ev("pr_created", "dev", 2,
            url="https://github.com/o/r/pull/9", target_branch="develop",
            source_branch="agent/dev/x", sha="abc123")
    merged = ev("pr_merged", "finalize", 3,
                url="https://github.com/o/r/pull/9", merge_commit_sha="def456")

    return [
        make("nothing-to-ship", [], True),
        make("change-and-pr", [change, pr], True),
        make("change-pr-merge", [change, pr, merged], True),
        make("qu-18-changed-docs-and-shipped-nothing", [change], False),
        make("pr-without-a-url",
             [change,
              ev("pr_created", "dev", 2, url="  ",
                 target_branch="develop", source_branch="s", sha="a")], False),
        make("changed-after-the-merge",
             [change, pr, merged,
              ev("code_changed", "dev", 4, files=["core/types.py"],
                 diff_stat="core/types.py | +1 -1")], False),
        make("pr-without-any-change-is-fine",
             [pr], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
