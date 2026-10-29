#!/usr/bin/env python3
"""G24 — one role merges, and one role writes done.

The design has said this since the beginning: *"Finalize alone writes
`done`."* It was in `orchestrator/instructions.md`, in the README, and in the
gate docstrings, and nothing enforced it. Live runs ended with a human
merging and a human flipping the status, because the sentence has no
consequence.

A monopoly that is not enforced is not a monopoly. So:

  `pr_merged` may be emitted by `finalize` or by `human` — nobody else.
  `status=done` the same. A human who closes an issue by hand is recorded as
  `human`, which is honest; an agent that declares its own work done is not.
  That is `CLOSER_ACTORS` below, and it is the rule.

And it has to be *seen* to be policed. A merge with no close-out on the trace
is refused here, not waved through: "0 close-out(s), all from the closer" is
not a pass, it is this gate doing nothing.

Why it matters beyond tidiness. The merge is where a change stops being
reversible by a reviewer and starts being the world's problem. The `done`
flip is where the acceptance loop ends and the gates stop running. Both are
exactly the moments a run should not be able to reach by declaring itself
finished — which is the failure mode this whole harness exists to refuse.

Refuses: a `pr_merged` from an actor that is not finalize or human · a
`status=done` writeback from an actor that is not finalize.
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

GATE_ID = "G24"
GATE_NAME = "finalize_monopoly"
GATE_OWNERS = ("finalize", "orchestrator", "dev", "dev-debug")
GATE_STOPS = "a merge or a done written by someone who is not the closer"
BOUNCE_TARGET = "human"

#: The property is that no agent closes its own work. A human operating the
#: tracker by hand is a fact, not a violation, and is recorded as `human` —
#: which is what makes the exception auditable instead of invisible.
CLOSER_ACTORS = {"finalize", "human"}

#: The writeback that records the terminal status. `bin/mc status <key> done`
#: writes the issue record; the trace carries the same fact so the gates can
#: see who did it.
DONE_FIELDS = {"status_done", "status", "issue_status"}
DONE_VALUE = "done"


def _who(e: dict) -> str:
    return str(e.get("actor") or "")


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del workspace  # decides from the trace alone
    problems: list[str] = []

    merges = [e for e in events if e.get("action") == "pr_merged"]
    for e in merges:
        who = _who(e)
        if who not in CLOSER_ACTORS:
            problems.append(
                f"seq {e.get('seq')}: pr_merged from {who!r} — only "
                f"{sorted(CLOSER_ACTORS)} may merge"
            )

    dones = []
    for e in events:
        if e.get("action") != "writeback":
            continue
        d = e.get("data") or {}
        field = str(d.get("field") or "")
        value = str(d.get("value") or "").strip().lower()
        if field in DONE_FIELDS and value == DONE_VALUE:
            dones.append(e)
    for e in dones:
        who = _who(e)
        if who not in CLOSER_ACTORS:
            problems.append(
                f"seq {e.get('seq')}: status=done written by {who!r} — only "
                f"{sorted(CLOSER_ACTORS)} may close an issue"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="finalize is the only seat that merges and the only one that "
                 "writes done. A human closing an issue by hand is recorded "
                 "as `human`; an agent declaring its own work finished is not",
            detail={"problems": problems, "merges": len(merges),
                    "dones": len(dones), "bounce_to": "human"},
        )

    # Existence. A merge with nothing on the trace saying who closed is a
    # close-out this gate cannot police — and reporting "0 close-out(s), all
    # from the closer" for it is how a monopoly becomes decoration. Either the
    # close-out was recorded, or the run did not finish it.
    if merges and not dones:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence=f"{len(merges)} merge(s) on the trace with no close-out "
                     f"writeback — the close is missing its evidence",
            hint="NOT a refusal to close: the work is closed, one write is "
                 "missing. Add it and re-run -- python3 $HARNESS_ROOT/tools/trace_writer.py "
                 "writeback --workspace . --actor finalize --field status_done "
                 "--value done --target <key> --issue-id <id>. --actor is the "
                 "seat that closed: use `human`, not `finalize`, when a "
                 "person closed it — recording the wrong seat mis-attributes "
                 "the close and destroys the auditability this gate exists for. "
                 "`$HARNESS_ROOT/bin/mc status <key> done` moves the issue record and is "
                 "not the evidence, so it does not count. "
                 "See agents/finalize/instructions.md step 5.",
            detail={"merges": len(merges), "dones": 0, "bounce_to": "finalize"},
        )

    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(merges)} merge(s), {len(dones)} close-out(s), all from "
                 f"the closer",
        detail={"merges": len(merges), "dones": len(dones)},
    )


def self_test() -> list[Case]:
    def ev(action: str, actor: str, seq: int, **data) -> dict:
        return {"action": action, "actor": actor, "phase": "P7", "seq": seq,
                "data": data}

    def make(label: str, events, expect_pass: bool) -> Case:
        return Case(label, events, expect_pass)

    merged = ev("pr_merged", "finalize", 2,
                url="https://github.com/o/r/pull/9", merge_commit_sha="abc")
    done = ev("writeback", "finalize", 3, field="status_done", value="done",
              target="K", issue_id="K")

    return [
        make("nothing-to-police", [], True),
        make("finalize-merges-and-closes", [merged, done], True),
        make("a-human-closes-by-hand",
             [ev("pr_merged", "human", 2,
                 url="https://github.com/o/r/pull/9", merge_commit_sha="abc"),
              ev("writeback", "human", 3, field="status_done", value="done",
                 target="K", issue_id="K")], True),
        make("dev-merges-its-own-work",
             [ev("pr_merged", "dev", 2,
                 url="https://github.com/o/r/pull/9", merge_commit_sha="abc"),
              done], False),
        make("orchestrator-declares-done",
             [merged,
              ev("writeback", "orchestrator", 3,
                 field="status_done", value="done",
                 target="K", issue_id="K")], False),
        make("test-declares-done",
             [merged,
              ev("writeback", "test", 3, field="status", value="Done",
                 target="K", issue_id="K")], False),
        make("an-unrelated-writeback-is-not-a-close-out",
             [merged, done,
              ev("writeback", "dev", 4, field="pr_url",
                 value="https://github.com/o/r/pull/9",
                 target="K", issue_id="K")], True),
        # A merge with nothing on the trace saying who closed is the gap this
        # gate exists to refuse. Without this the monopoly is policed only when
        # someone happened to record it, which is no monopoly at all.
        make("a-merge-with-no-close-out-on-the-trace", [merged], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
