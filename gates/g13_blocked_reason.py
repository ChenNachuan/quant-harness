#!/usr/bin/env python3
"""G13 — blocked is a finding, not a way out.

G5/G12 closed the `[SKIP: 权限受限]` exit, so the dodge moved: an agent that
cannot skip simply reports `verdict=blocked` with `blocked_reason=
infra_unavailable` and a shrug. Filling in a JSON is not the same as having
hit a wall.

A `blocked_set` (or `escalate_request`) is accepted only when the reason is on
the whitelist, the evidence is long enough to be a description rather than a
mood, and — for infrastructure claims specifically — the evidence carries an
anchor that a real failure leaves behind.

Refuses: off-whitelist reason_code · evidence shorter than 20 characters ·
`infra_unavailable` with no Traceback/Error/Permission/Connection/Timeout.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import Case, GateResult, events_with, run_cli, filter_issue_events, _issue_key_of  # noqa: E402

GATE_ID = "G13"
GATE_NAME = "blocked_reason_substantiated"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "test", "review")
GATE_STOPS = "claiming blocked without evidence that a real wall was hit"
BOUNCE_TARGET = "dev"

BLOCKED_REASONS = (
    "infra_unavailable",
    "dependency_missing",
    "permission_denied",
    "spec_ambiguous",
    "ac_partial_needs_split",
    "upstream_change",
    "external_service_error",
    # The two this harness itself produces. `contract_input_missing` is what
    # gates/contract.py emits when a pre-check finds an input gone, and
    # rules/agent-quantities-principles.md names it. `loop_limit` is what
    # G5's three-strike escalation uses. Without them, a run that escalated
    # exactly as told failed the gate that grades escalations -- a second red
    # for the same fact.
    "contract_input_missing",
    "loop_limit",
)

INFRA_REASONS = {"infra_unavailable", "dependency_missing", "external_service_error"}
ANCHORS = ("Traceback", "Error", "Permission", "Connection", "Timeout", "denied", "refused")
MIN_EVIDENCE = 20

# Vague phrasings that describe a feeling rather than a failure. A short list
# beats a regex over sentiment: these are the ones that actually showed up.
MOODS = ("环境不齐", "跑不动", "有问题", "不太行", "不清楚", "暂无", "n/a", "todo", "skip")


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    problems: list[str] = []
    seen = 0
    # Whose claim failed. A single module-level BOUNCE_TARGET sends every
    # seat's unsubstantiated block to `dev` -- a test engineer's claim lands on
    # the implementer, who did not write it and cannot answer for it. G17
    # already solves this with detail["bounce_to"]; this is the same fact.
    bounce_to: str | None = None

    for e in events_with(events, "blocked_set") + events_with(events, "escalate_request"):
        seen += 1
        d = e.get("data") or {}
        reason = str(d.get("reason_code", "")).strip()
        where = f"{e.get('action')}#seq={e.get('seq')}"
        # A claim can put its proof inline (`evidence`) or point at a file
        # (`evidence_path`). The two are not interchangeable: grading the path
        # string meant an escalation that cited `task/infra.log` failed the
        # anchor rule because "task/infra.log" contains no "Traceback" -- the
        # one escalation shape this harness itself produces. Read the file;
        # the path is a pointer, not the evidence.
        inline = str(d.get("evidence", "") or "")
        path = str(d.get("evidence_path", "") or "")
        evidence = inline
        if not evidence.strip() and path:
            try:
                evidence = Path(path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                evidence = ""
            if not evidence.strip():
                problems.append(
                    f"{where}: evidence_path {path!r} is not readable evidence"
                )
                bounce_to = bounce_to or str(e.get("actor") or "") or None
                continue

        if reason not in BLOCKED_REASONS:
            problems.append(f"{where}: reason_code {reason!r} is not on the whitelist")
            bounce_to = bounce_to or str(e.get("actor") or "") or None
            continue
        if len(evidence.strip()) < MIN_EVIDENCE:
            problems.append(
                f"{where}: evidence is {len(evidence.strip())} chars "
                f"(needs >= {MIN_EVIDENCE})"
            )
            bounce_to = bounce_to or str(e.get("actor") or "") or None
            continue
        if evidence.strip().lower() in {m.lower() for m in MOODS}:
            problems.append(f"{where}: evidence {evidence!r} is a mood, not a failure")
            bounce_to = bounce_to or str(e.get("actor") or "") or None
            continue
        if any(m in evidence for m in MOODS) and len(evidence.strip()) < 40:
            problems.append(f"{where}: evidence {evidence!r} is a mood, not a failure")
            bounce_to = bounce_to or str(e.get("actor") or "") or None
            continue
        if reason in INFRA_REASONS and not any(a in evidence for a in ANCHORS):
            problems.append(
                f"{where}: {reason} needs an anchor in its evidence "
                f"({'/'.join(ANCHORS)}), got {evidence[:60]!r}"
            )
            bounce_to = bounce_to or str(e.get("actor") or "") or None

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="paste the failure you actually hit: the traceback, the exit "
                 "status, the permission error. A wall leaves a mark.",
            detail={"problems": problems, "claims": seen,
                    "bounce_to": bounce_to} if bounce_to
                      else {"problems": problems, "claims": seen},
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence=f"{seen} blocked/escalate claim(s) substantiated")


def self_test() -> list[Case]:
    def blocked(reason: str, evidence: str) -> dict:
        return {"action": "blocked_set", "actor": "dev", "phase": "M-1",
                "data": {"reason_code": reason, "evidence": evidence}}

    real_wall = ("uv sync failed with Connection refused to pypi.org "
                 "after 3 retries; exit status 1")
    shrug = "环境不齐"
    short = "denied"

    return [
        Case("real-infra-wall", [blocked("infra_unavailable", real_wall)], True),
        Case("mood", [blocked("infra_unavailable", shrug)], False),
        Case("too-short", [blocked("permission_denied", short)], False),
        Case("off-whitelist", [blocked("because_i_said_so", real_wall)], False),
        Case("infra-without-anchor",
             [blocked("infra_unavailable", "the environment is not ready at all here")], False),
        Case("non-infra-without-anchor",
             [blocked("spec_ambiguous", "the acceptance criteria do not say which "
                                        "of the two behaviours is intended")], True),
        # The reason codes this harness itself emits. A run that escalated as
        # told must not fail the gate that grades escalations.
        Case("the-codes-this-harness-emits",
             [blocked("contract_input_missing", "contract:plan:missing shared.goal"),
              blocked("loop_limit", "three attempts at uv sync all failed")], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
