#!/usr/bin/env python3
"""G28 — a stage that finished opens the next one.

QUANT-3 held eleven development sub-issues cut from the roadmap. They all
completed. The roadmap stopped. Nothing looked wrong: the children were
`done`, the parent was `done`, and every check on the way out was green.

What was missing was the *absence* of the next thing. Two facts combined to
make it invisible:

- the children were created without `--stage`, so they all sat in `unstaged`
  and the platform's stage barrier never had a wake point at all;
- nothing anywhere asked "a stage finished — where is the next one?"

The first is fixed at creation time (`bin/mc issue-create` refuses a child
with no `--stage`). This gate is the second: it looks for the shape that
means the chain has quietly stopped.

Like G25, the rule is stated as an absence, because that is the only shape
that catches it. A completed stage with no children in the following stage
is a finding, not a rest state.

Refuses: a fully-`done` stage whose successor stage has no sub-issues.

**Data source (cross-issue).** G28 scans the entire `.multica/task/execution_traces/`
directory (plus the shared legacy file) for a `writeback` event with field
`roadmap_children` — a snapshot of the tracker's sub-issue stages written by
`bin/orch-reconcile roadmap-scan`. This is a cross-issue judgement: a single
run's trace cannot see the parent roadmap's children.

The producer needs the roadmap's **extent** — how many stages the table
defines — and takes it from the tracker's `roadmap_stages` metadata (or
`--known-stages`). It will not invent one: `max(observed stages)` would call
the highest stage the legitimate end, which is exactly the shape that hid
QUANT-3. Without a recorded extent it writes nothing and says so, and this
gate honestly reports "no roadmap snapshot on record".
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    Case,
    GateResult,
    load_writer,
    run_cli,
)

GATE_ID = "G28"
GATE_NAME = "roadmap_advanced"
GATE_OWNERS = ("orchestrator", "plan")
GATE_STOPS = "a roadmap that finished a stage and never opened the next one"
BOUNCE_TARGET = "orchestrator"

#: Statuses that mean a sub-issue is finished. `cancelled` counts: a stage
#: that was called off is not a stage waiting to grow.
DONE_STATUSES = {"done", "cancelled"}

#: The writeback field carrying the tree this gate reads. Written by whoever
#: scans the tracker (`bin/orch-reconcile`, or the orchestrator on a tracker
#: wake) so the decision is made from recorded facts, not from a live guess.
SNAPSHOT_FIELD = "roadmap_children"


def stage_gaps(stages: dict[int, list[str]], known: int) -> list[str]:
    """Pure: which stages finished and never opened their successor?

    `stages` maps a stage ordinal to the statuses of its children.
    `known` is the highest stage the roadmap defines, so a last stage that
    completes is a legitimate end rather than a gap.
    """
    out: list[str] = []
    for n in sorted(stages):
        kids = stages[n]
        if not kids:
            continue
        if any(s not in DONE_STATUSES for s in kids):
            continue
        if n >= known:
            continue
        if stages.get(n + 1):
            continue
        out.append(
            f"stage {n} is complete ({len(kids)} child/ren) and stage {n + 1} "
            f"has none"
        )
    return out


def parse_snapshot(raw) -> tuple[dict[int, list[str]], int] | None:
    """Decode a `roadmap_children` snapshot into (stages, known)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, dict):
        return None
    stages_raw = raw.get("stages")
    known = raw.get("known_stages")
    if not isinstance(stages_raw, dict) or not isinstance(known, int):
        return None
    stages: dict[int, list[str]] = {}
    for k, v in stages_raw.items():
        try:
            n = int(k)
        except (TypeError, ValueError):
            continue
        if isinstance(v, list):
            stages[n] = [str(s) for s in v]
    return stages, known


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    # Prefer snapshots in the caller-provided `events` (already scoped to
    # `issue_key` when one was given). Only scan the workspace's other
    # per-issue/shared traces as a fallback when `events` has no snapshot,
    # so another roadmap's writeback cannot override this issue's snapshot.
    all_events = list(events)
    has_snapshot_in_events = any(
        e.get("action") == "writeback"
        and str((e.get("data") or {}).get("field") or "") == SNAPSHOT_FIELD
        for e in all_events
    )
    if workspace and not has_snapshot_in_events and issue_key is None:
        w = load_writer()
        traces_dir = Path(workspace) / ".multica" / "task" / "execution_traces"
        if traces_dir.is_dir():
            for p in sorted(traces_dir.glob("*.jsonl")):
                all_events.extend(w.read_trace(p))
        # Shared legacy file as fallback
        shared = w.trace_path(workspace)
        if shared.is_file():
            all_events.extend(w.read_trace(shared))

    problems: list[str] = []
    snapshot = None
    seen_field = False
    unreadable = False

    for e in all_events:
        if e.get("action") != "writeback":
            continue
        d = e.get("data") or {}
        if str(d.get("field") or "") != SNAPSHOT_FIELD:
            continue
        # "The feed wrote something" and "what it wrote decodes" are two
        # facts. Collapsing them into one `snapshot is None` let a truncated
        # JSON or a `stages` that is not a dict walk the same branch as
        # "this run is not driving a roadmap" -- a gate that is supposed to
        # catch a stage that never opened the next one, silently passing on a
        # feed it could not read.
        seen_field = True
        parsed = parse_snapshot(d.get("value"))
        if parsed is None:
            unreadable = True
        else:
            snapshot = parsed
            unreadable = False

    if seen_field and (snapshot is None or unreadable):
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence=f"{SNAPSHOT_FIELD} is on record but unreadable — the "
                     f"roadmap feed is wired and broken, not absent",
            hint="re-emit the snapshot as "
                 '{"stages": {"1": ["done", "todo"]}, "known_stages": 2} — '
                 "the values are child STATUS strings; a feed that cannot be "
                 "read is a finding, not a silence",
            detail={"snapshot": None, "unreadable": True, "bounce_to": "orchestrator"},
        )

    if snapshot is None:
        # Nothing on record about the roadmap: this run is not driving one.
        # Silence here is honest — the gate cannot see a gap it was never told
        # about, and inventing one would bounce every ordinary run at the
        # orchestrator.
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence="no roadmap snapshot on record — nothing to advance",
            detail={"snapshot": None},
        )

    stages, known = snapshot
    gaps = stage_gaps(stages, known)
    problems.extend(gaps)

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="read docs/ROADMAP.md's stage table and open the next stage's "
                 "sub-issues with $HARNESS_ROOT/bin/mc issue-create --title \"...\" "
                 "--parent <tracker> --stage <n>. --title is required; "
                 "without it issue-create refuses before it talks to the "
                 "tracker. A finished stage with no successor is how a "
                 "roadmap stops looking alive",
            detail={"problems": problems, "stages": sorted(stages),
                    "known_stages": known, "bounce_to": "orchestrator"},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(stages)} stage(s) on record through {known}, no gap",
        detail={"stages": sorted(stages), "known_stages": known},
    )


def self_test() -> list[Case]:
    def wb(stages: dict[int, list[str]], known: int) -> dict:
        return {"action": "writeback", "actor": "orchestrator", "phase": "P0",
                "seq": 1, "data": {"field": SNAPSHOT_FIELD, "target": "ctx",
                                   "issue_id": "K",
                                   "value": json.dumps({"stages": stages,
                                                        "known_stages": known})}}

    def make(label: str, events, expect_pass: bool) -> Case:
        return Case(label, events, expect_pass)

    return [
        make("no-roadmap-on-record", [], True),
        make("mid-stage-nothing-to-advance",
             [wb({1: ["done", "done"], 2: ["in_progress"]}, 4)], True),
        make("stage-finished-and-opened-the-next",
             [wb({1: ["done", "done"], 2: ["todo"]}, 4)], True),
        make("qu-3-stopped-after-s3",
             [wb({1: ["done"] * 3, 2: ["done"], 3: ["done"] * 3}, 13)], False),
        make("the-last-stage-is-a-legitimate-end",
             [wb({1: ["done", "done"]}, 1)], True),
        make("a-cancelled-stage-still-advances",
             [wb({1: ["done", "cancelled"], 2: []}, 3)], False),
        make("an-empty-stage-is-not-complete",
             [wb({1: [], 2: []}, 4)], True),
        # A feed that is wired and cannot be read is a finding. It used to
        # share the "no snapshot at all" branch and pass, which meant the
        # first data fault after the feed went live was swallowed whole.
        make("unreadable-snapshot-is-a-broken-feed",
             [{"action": "writeback", "actor": "orchestrator", "phase": "P0",
               "seq": 1, "data": {"field": SNAPSHOT_FIELD, "target": "ctx",
                                  "issue_id": "K", "value": "not json"}}], False),
        # Never written at all is the honest "this run is not driving one".
        make("no-snapshot-is-not-a-finding",
             [{"action": "writeback", "actor": "orchestrator", "phase": "P0",
               "seq": 1, "data": {"field": "note", "target": "ctx",
                                  "issue_id": "K", "value": "hi"}}], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
