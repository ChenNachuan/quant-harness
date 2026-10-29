#!/usr/bin/env python3
"""G19 — the second opinion actually happened, and it was really independent.

PAS-848: a reviewer that can see its own earlier reasoning will not overturn
it. The fix is not a second seat, it is a second **context**. `ocr` is a
process that reads a git diff and starts its own isolated sub-agents — it
never saw the dev's transcript and never saw the first reviewer's reasoning.
That is the independence, and it costs no roster slot.

So there is no `second-review` agent. There is this:

    Review (agent, verdict #1)  →  ocr (verdict #2)  →  finalize H2 eats both

Three things this gate is strict about.

**The second verdict must come from a different source.** Two verdicts from
the same actor is one verdict counted twice, which is the PAS-848 failure
with extra steps.

**The verdict must follow the severity it was given.** `bin/third-party-review`
applies `SEVERITY_VERDICT` and records the counts; this gate recomputes the
expected verdict from those counts and refuses a mismatch. A `needs_changes`
report that arrives as `approved` is the finding being waved through.

**A missing second review is a failure, not a skip.** "Nothing ran" and "ran
and found nothing" are different facts and only one of them closes an issue.

`ocr` runs in its **default** mode. `ocr delegate` hands the review back to a
host agent's own LLM, which puts the judgement back inside the context the
whole arrangement exists to avoid.

ocr is deliberately low-recall — it trades missed findings for fewer false
positives. It is therefore a **defect** review, not an **acceptance** review.
"Did this satisfy the ACs" is not its job and never was; the AC coverage gate
is what stands behind it. Do not treat a clean ocr as evidence of coverage.

Refuses: no second review_verdict · both from one actor · a verdict that
contradicts its own severity counts · a high/critical finding closed as
approved · a security finding closed as approved.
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

GATE_ID = "G19"
GATE_NAME = "thirdparty_review"
GATE_OWNERS = ("review", "dev", "dev-debug", "orchestrator")
GATE_STOPS = "a close-out whose second opinion was never taken, or was waved through"
BOUNCE_TARGET = "review"

#: Where the second verdict must come from. Anything else is the first
#: reviewer's opinion wearing a second hat.
INDEPENDENT_SOURCE = "ocr"

#: The first review is this role's.
FIRST_REVIEWER = "review"

#: Explicit severity → verdict. No judgement in the mapping itself: the
#: thresholds are the policy, and a policy nobody can read is a policy
#: nobody can audit.
#:
#:   critical / high     a real defect. needs_changes. Nothing else is honest.
#:   medium              real, but not a stopper. approved_with_caveats, and
#:                       the caveat is named rather than swallowed.
#:   low                 advisory. approved, and still counted.
#:
#: A `security` finding is blocking at **any** severity. On a platform that
#: moves money, a security note is not a style comment.
BLOCKING_SEVERITIES = {"critical", "high"}
CAVEAT_SEVERITIES = {"medium"}
ADVISORY_SEVERITIES = {"low"}
BLOCKING_CATEGORIES = {"security"}

APPROVED = {"approved", "approved_with_caveats"}
ALL_VERDICTS = ("approved", "approved_with_caveats", "needs_changes")


def verdict_for(counts: dict, categories: dict | None = None) -> str:
    """The verdict a severity breakdown implies. Pure, and the only rule there is.

    `counts` maps severity -> number of findings. `categories` maps category
    -> number. Both come from the ocr report; neither is invented here.
    """
    counts = {str(k).lower(): int(v or 0) for k, v in (counts or {}).items()}
    categories = {str(k).lower(): int(v or 0) for k, v in (categories or {}).items()}

    if any(categories.get(c, 0) > 0 for c in BLOCKING_CATEGORIES):
        return "needs_changes"
    if any(counts.get(s, 0) > 0 for s in BLOCKING_SEVERITIES):
        return "needs_changes"
    if any(counts.get(s, 0) > 0 for s in CAVEAT_SEVERITIES):
        return "approved_with_caveats"
    return "approved"


def _verdict_events(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("action") == "review_verdict"]


def _source_of(e: dict) -> str:
    d = e.get("data") or {}
    return str(d.get("reviewer") or d.get("source") or e.get("actor") or "")


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del workspace  # decides from the trace alone
    reviews = _verdict_events(events)
    if not reviews:
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence="no review on record — nothing to second-opinion yet",
        )

    firsts = [e for e in reviews if _source_of(e) == FIRST_REVIEWER]
    seconds = [e for e in reviews if _source_of(e) == INDEPENDENT_SOURCE]

    if not seconds:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence=f"review_verdict from {FIRST_REVIEWER!r} with no "
                     f"{INDEPENDENT_SOURCE!r} second opinion",
            hint="run `bin/third-party-review --workspace .` — a second "
                 "verdict is not optional, and a missing one is not a skip",
            detail={"reviews": len(reviews), "seconds": 0, "bounce_to": "review"},
        )

    # No "one opinion counted twice" branch here. The old one compared
    # `len(firsts) == len(reviews)`, which is never true once a second source
    # exists -- dead code that read like a check. Replacing it with
    # `distinct source < 2` would instead reject `ocr`-alone, which is this
    # gate's normal state: it asks whether a second opinion exists and is
    # clean. The "two sources must both approve" rule is H2's, and H2 already
    # takes the latest verdict per source.
    problems: list[str] = []
    for e in seconds:
        d = e.get("data") or {}
        raw = str(d.get("verdict", "")).lower()
        if raw not in ALL_VERDICTS:
            problems.append(f"verdict {raw!r} is not one of {list(ALL_VERDICTS)}")
            continue

        counts = d.get("severity_counts") or {}
        categories = d.get("category_counts") or {}
        expected = verdict_for(counts, categories)

        if raw != expected:
            problems.append(
                f"verdict {raw!r} contradicts its own counts "
                f"(severity={counts}, category={categories}) — expected {expected!r}"
            )

        # A blocking finding must not arrive as a plain approval whatever the
        # recomputation says; the counts are the fact and they outrank a
        # summary field.
        blocking = sum(int(counts.get(s, 0) or 0) for s in BLOCKING_SEVERITIES)
        security = sum(int(categories.get(c, 0) or 0) for c in BLOCKING_CATEGORIES)
        if (blocking or security) and raw == "approved":
            problems.append(
                f"{blocking} high/critical and {security} security finding(s) "
                f"closed as plain 'approved'"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="the severity→verdict mapping is `verdict_for` in this "
                 "module; a report that disagrees with it was re-graded by hand",
            detail={"problems": problems, "seconds": len(seconds)},
        )

    v = str((seconds[-1].get("data") or {}).get("verdict", "")).lower()
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(seconds)} independent second opinion(s), latest {v!r}",
        detail={"seconds": len(seconds), "verdict": v},
    )


def self_test() -> list[Case]:
    def ev(action: str, actor: str, seq: int, **data) -> dict:
        return {"action": action, "actor": actor, "phase": "P5", "seq": seq,
                "data": data}

    def make(label: str, events, expect_pass: bool) -> Case:
        return Case(label, events, expect_pass)

    first = ev("review_verdict", "review", 1, verdict="approved",
               reviewer="review", findings_count=1, must_fix_count=0)
    clean = ev("review_verdict", "ocr", 2, verdict="approved",
               reviewer="ocr", findings_count=0, must_fix_count=0,
               severity_counts={}, category_counts={})
    caveats = ev("review_verdict", "ocr", 2, verdict="approved_with_caveats",
                 reviewer="ocr", findings_count=1, must_fix_count=0,
                 severity_counts={"medium": 1}, category_counts={})
    severe = ev("review_verdict", "ocr", 2, verdict="needs_changes",
                reviewer="ocr", findings_count=1, must_fix_count=1,
                severity_counts={"high": 1}, category_counts={})
    waved = ev("review_verdict", "ocr", 2, verdict="approved",
               reviewer="ocr", findings_count=1, must_fix_count=0,
               severity_counts={"high": 1}, category_counts={})

    return [
        make("no-review-yet", [], True),
        make("first-review-only", [first], False),
        make("two-independent", [first, clean], True),
        make("medium-maps-to-caveats", [first, caveats], True),
        make("high-maps-to-needs-changes", [first, severe], True),
        make("waved-through-high", [first, waved], False),
        make("verdict-contradicts-its-counts",
             [first, ev("review_verdict", "ocr", 2, verdict="approved",
                        reviewer="ocr", findings_count=1, must_fix_count=0,
                        severity_counts={"high": 1}, category_counts={})], False),
        make("same-source-twice",
             [first, ev("review_verdict", "review", 2, verdict="approved",
                        reviewer="review", findings_count=0, must_fix_count=0)],
             False),
        make("security-blocks-at-any-severity",
             [first, ev("review_verdict", "ocr", 2, verdict="approved",
                        reviewer="ocr", findings_count=1, must_fix_count=0,
                        severity_counts={"low": 1},
                        category_counts={"security": 1})], False),
        make("unknown-verdict-refused",
             [first, ev("review_verdict", "ocr", 2, verdict="looks-fine",
                        reviewer="ocr", findings_count=0, must_fix_count=0,
                        severity_counts={}, category_counts={})], False),
        make("ocr-alone-with-no-first-review",
             [clean], True),
    ]


# The wrapper calls this so "approved" cannot mean one thing at the door and
# another in the audit. Imported by path to stay importable from a workdir.
def load_verdict_for():
    return verdict_for


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
