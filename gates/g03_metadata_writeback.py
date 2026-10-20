#!/usr/bin/env python3
"""G3 — what a phase produced has to reach the issue, not just the trace.

A run that opened a PR and never wrote `pr_url` back leaves the next agent and
the scoring system looking at nothing. The trace proves the work happened; the
writeback is what makes it visible outside this run. Both have to be there.

Refuses: pr_created with no writeback carrying that URL · a development run
with no writeback at all.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, has, run_cli  # noqa: E402

GATE_ID = "G3"
GATE_NAME = "phase_outputs_written_back"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "delivering work that never reaches the issue record"
BOUNCE_TARGET = "dev"


def check(events: list[dict], workspace=None) -> GateResult:
    prs = events_with(events, "pr_created")
    writes = events_with(events, "writeback")
    problems: list[str] = []

    if prs:
        pr_urls = {str((e.get("data") or {}).get("url", "")) for e in prs}
        # Exact values, not a substring of a concatenation: a writeback for
        # https://x/pr/10 used to satisfy the check for https://x/pr/1.
        written_values = {
            str((e.get("data") or {}).get("value", ""))
            for e in writes
            if str((e.get("data") or {}).get("field", "")) in ("pr_url", "url", "comment")
        }
        if not any(u and u in written_values for u in pr_urls):
            problems.append(
                "a PR was opened but no writeback carries its URL — the issue record will not show it"
            )

    if has(events, "code_changed") and not writes:
        problems.append("development run produced no writeback at all")

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="use `bin/post-comment` or `bin/ctx` so the output lands on the issue, "
                 "and emit a matching writeback event",
            detail={"problems": problems, "writebacks": len(writes)},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(writes)} writeback(s) recorded"
                 + (f"; PR url present" if prs else ""),
    )


def self_test() -> list[Case]:
    pr = {"action": "pr_created", "actor": "dev", "phase": "P6",
          "data": {"url": "https://x/pr/1", "target_branch": "develop",
                   "source_branch": "f", "sha": "abc"}}
    code = {"action": "code_changed", "actor": "dev", "phase": "P2",
            "data": {"files": ["a.py"], "diff_stat": {"additions": 1, "deletions": 0}}}
    wb_url = {"action": "writeback", "actor": "dev", "phase": "P7",
              "data": {"field": "pr_url", "value": "https://x/pr/1",
                       "target": "multica", "issue_id": "QUANT-1"}}
    wb_other = {"action": "writeback", "actor": "dev", "phase": "P7",
                "data": {"field": "note", "value": "hi", "target": "multica",
                         "issue_id": "QUANT-1"}}
    return [
        Case("pr-and-url-written-back", [pr, wb_url], True),
        Case("pr-without-url-writeback", [pr, wb_other], False),
        Case("code-without-any-writeback", [code], False),
        Case("analysis-writeback-only", [wb_other], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
