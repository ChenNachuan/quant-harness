#!/usr/bin/env python3
"""G17 — a run that did work leaves its judgement behind.

The issue context is the squad's shared memory, and two different things go
in it. Facts — mr_url, phase, iteration_count — are derived from the trace by
`bin/ctx distill` and cost nothing to get right. Judgement — what you decided,
what you found, what you would tell the next agent — is not derivable, and it
is the reason the file exists at all.

An agent that writes no judgement section is not "done and tidy". It is a run
the next agent cannot learn from. This gate refuses that.

The empty section is the tell: `log[]` gets an entry because `post-comment`
writes it for you, and `agents.<name>.notes` stays empty because nobody
wrote it. A log entry proves the run happened; a judgement entry proves
something was understood.

Two windows cut who and what is judged. Only the roles this gate owns are
asked for a write-up: `ocr` is a review process with no ctx section, and
`finalize` closes the run against the issue record rather than the shared
memory — demanding a journal from either is asking a hammer to keep notes.
And the document is *this* issue's, matched by the `issue_key` the run itself
declared, not whichever json happened to sort first in a directory shared
across issues.

Refuses: a run that emitted work events and left no judgement — no summary
slot for its actor, and no note in that actor's ctx section.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    Case,
    GateResult,
    run_cli,
)

GATE_ID = "G17"
GATE_NAME = "ctx_judgement_written"
GATE_OWNERS = ("plan", "dev", "dev-debug", "test", "review", "orchestrator")
GATE_STOPS = "a run that did work and left nothing the next agent could learn from"
BOUNCE_TARGET = "dev"

# Events that mean the agent did something worth writing down. A run of pure
# bookkeeping — reading, dispatching, recording — is not judged by this gate.
WORK_ACTIONS = (
    "code_changed", "code_compiled", "test_run", "plan_drafted", "plan_finalized",
    "review_verdict", "pr_created", "pr_merged", "escalate_request", "blocked_set",
)

# Who is judged: the seats this gate owns, and nobody else. `ocr` is a review
# process and `human` is a person -- neither owns a ctx section. `finalize`
# closes out against the issue record and is not in GATE_OWNERS; it is not
# asked here either. A positive cut, so an unknown actor string cannot walk in.
JUDGED_ACTORS = frozenset(GATE_OWNERS)


def _issue_key_of(events: list[dict]) -> str | None:
    """Which issue this run is for, as the trace itself says."""
    for e in events:
        if e.get("action") != "task_started":
            continue
        d = e.get("data") or {}
        key = d.get("issue_key") or d.get("issue_id")
        if key:
            return str(key)
    return None


def _matches(doc: dict, issue_key: str) -> bool:
    issue = doc.get("issue") or {}
    if not isinstance(issue, dict):
        return False
    return str(issue.get("key") or "") == issue_key or str(issue.get("id") or "") == issue_key


def _find_ctx(workspace, events: list[dict], issue_key: str | None = None) -> dict | None:
    """Locate *this* issue's context document, if one is reachable.

    The directory is shared across issues, so taking the first `*.json` with an
    `issue` key in it read whichever issue happened to sort first -- a run could
    be graded on another issue's write-up and pass. The key comes from the
    trace's own `task_started`; a run that never said which issue it is falls
    back to the old "first doc" behaviour rather than being refused outright.
    """
    if issue_key is None:
        issue_key = _issue_key_of(events)

    candidates: list[Path] = []
    env = os.environ.get("QUANT_CONTEXT_DIR")
    if env:
        candidates.append(Path(env))
    if workspace:
        ws = Path(workspace)
        candidates.append(ws / "issue-context")
        candidates.append(ws.parent / "issue-context")

    for root in candidates:
        if not root.is_dir():
            continue
        for p in sorted(root.glob("*.json")):
            if p.name in ("index.json", "roster.json"):
                continue
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not (isinstance(doc, dict) and "issue" in doc):
                continue
            if issue_key is None or _matches(doc, issue_key):
                return doc
    return None


def has_judgement(doc: dict, actor: str) -> bool:
    """Did this actor leave anything only it could have written?"""
    if not actor:
        return False
    per = ((doc.get("summary") or {}).get("per_agent") or {})
    text = str(per.get(actor) or "").strip()
    if text:
        return True
    notes = ((doc.get("agents") or {}).get(actor) or {}).get("notes") or []
    for n in notes:
        if isinstance(n, dict) and str(n.get("text") or "").strip():
            return True
    return False


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    # itself (latest task_started wins, with a writeback fallback), so let it
    # decide rather than using the module-local first-wins helper here.
    workers = [e for e in events if e.get("action") in WORK_ACTIONS]
    if not workers:
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence="no work events in this run — nothing to write up",
        )

    actors = sorted({str(e.get("actor") or "") for e in workers} & JUDGED_ACTORS - {""})
    if not actors:
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence="no seat this gate owns worked in this run",
            detail={"actors": []},
        )

    doc = _find_ctx(workspace, events, issue_key=issue_key)
    if doc is None:
        from gates.g01_task_type import infer_task_type
        if infer_task_type(events) == "development":
            return GateResult(
                gate=GATE_ID, passed=False,
                evidence="development run has no issue context file reachable from this workspace",
                hint="`bin/ctx init <key> --title \"…\"` and write `bin/ctx summary` / `bin/ctx note`",
                detail={"actors": actors, "ctx_found": False, "bounce_to": actors[0]},
            )
        # Non-development runs without a reachable context file are allowed.
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence="no issue context file reachable from this workspace",
            detail={"actors": actors, "ctx_found": False},
        )

    missing = [a for a in actors if not has_judgement(doc, a)]
    if missing:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="worked but left no judgement for: " + ", ".join(missing),
            hint="`bin/ctx summary <key> --agent <you> --text \"…\"` or "
                 "`bin/ctx note <key> --agent <you> --text \"…\"` — the log entry "
                 "post-comment writes is not this",
            # Which actor skipped the write-up is only known here, so name
            # them rather than falling back to the module default.
            detail={"missing": missing, "ctx_found": True, "bounce_to": missing[0]},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(actors)} actor(s) left judgement in the context",
        detail={"actors": actors},
    )


def self_test() -> list[Case]:
    def e(action: str, actor: str = "dev", **data) -> dict:
        return {"action": action, "actor": actor, "phase": "P2", "data": data}

    def make(label: str, events, expect: bool, doc=None) -> Case:
        def probe(_events, ws, _doc=doc):
            if _doc is not None:
                # Stand in for the context lookup.
                return check(_events, ws) if _doc is False else _check_with(_doc, _events)
            return check(_events, ws)
        return Case(label, events, expect, check_fn=probe)

    def _check_with(doc, events):
        workers = [x for x in events if x.get("action") in WORK_ACTIONS]
        actors = sorted({str(x.get("actor") or "") for x in workers} & JUDGED_ACTORS - {""})
        if not workers:
            return GateResult(gate=GATE_ID, passed=True, evidence="no work")
        missing = [a for a in actors if not has_judgement(doc, a)]
        if missing:
            return GateResult(gate=GATE_ID, passed=False,
                              evidence="worked but left no judgement for: " + ", ".join(missing))
        return GateResult(gate=GATE_ID, passed=True, evidence="judgement present")

    def _check_empty_ws(_events, _ws):
        import tempfile
        prev = os.environ.pop("QUANT_CONTEXT_DIR", None)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                return check(_events, tmp)
        finally:
            if prev is not None:
                os.environ["QUANT_CONTEXT_DIR"] = prev

    no_ctx = {"issue": {}, "summary": {"per_agent": {}}, "agents": {}}
    with_summary = {"issue": {}, "summary": {"per_agent": {"dev": "found the root cause"}},
                    "agents": {}}
    with_notes = {"issue": {}, "summary": {},
                  "agents": {"dev": {"role": "dev", "state": "done",
                                     "notes": [{"at": "t", "text": "fixed the parser"}]}}}

    return [
        make("no-work-events", [], True, doc=no_ctx),
        make("worked-left-nothing",
             [e("test_run", cmd="pytest", exit_code=0, log_path="t",
                test_count=1, failed_count=0)], False, doc=no_ctx),
        make("summary-slot-counts",
             [e("test_run", cmd="pytest", exit_code=0, log_path="t",
                test_count=1, failed_count=0)], True, doc=with_summary),
        make("ctx-note-counts",
             [e("code_changed", files=["a.py"], diff_stat="x")], True, doc=with_notes),
        make("human-actor-is-not-judged",
             [e("test_run", actor="human", cmd="pytest", exit_code=0, log_path="t",
                test_count=1, failed_count=0)], True, doc=no_ctx),
        Case("development-missing-ctx",
             [e("code_changed", files=["a.py"], diff_stat="x")],
             False, check_fn=_check_empty_ws),
        Case("non-development-missing-ctx",
             [e("escalate_request", reason_code="x", evidence_path="p")],
             True, check_fn=_check_empty_ws),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
