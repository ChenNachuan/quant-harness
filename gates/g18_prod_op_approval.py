#!/usr/bin/env python3
"""G18 — a high-risk production operation ran because a person said it could.

G10 keeps a pull request off `main`. It says nothing about the operations
that are worse than a bad merge: backfilling historical data, a DDL against
production, merging to a release branch, triggering a recalculation, touching
live-trading config, writing a production store. Those have consequences a
review cannot take back.

The rule is not "be careful". It is "there is a record of a person saying
yes, and it came first".

  prod_op_approved[operation, by, reason, ticket, expires_at]
  prod_op_executed[operation, target, exit_code]

Approval is a precondition, not an override, so the two events are separate
and their order is the point: an approval written after the fact is a
cover-up, not a permission. The approver must be a `human` — an agent that
approves its own production work has approved nothing.

Refuses: a production operation with no matching approval · one approved only
after it ran · one approved by an agent · one whose approval has expired ·
one approved for a different operation.
"""

from __future__ import annotations

import datetime as _dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    _as_date,
    Case,
    GateResult,
    run_cli,
    filter_issue_events, _issue_key_of,
)

GATE_ID = "G18"
GATE_NAME = "prod_op_approval"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug", "finalize")
GATE_STOPS = "an irreversible production side effect that nobody authorised"
BOUNCE_TARGET = "human"

# Closed on purpose. An operation nobody enumerated is exactly the one that
# needs asking about, not the one that slips through.
PROD_OPS = (
    "backfill",         # re-writing historical market or position data
    "prod_ddl",         # schema change against a production store
    "prod_merge",       # merge into a production / release branch
    "recalc",           # triggering a downstream recalculation
    "live_config",      # live-trading configuration
    "prod_data_write",  # any write to a production data store
)

HUMAN = "human"


def _today(now=None) -> str:
    return now or _dt.datetime.now(_dt.timezone.utc).date().isoformat()


def _today_date(now=None) -> "_dt.date":
    """`_today` as a date. One comparison type, no lexicographic accident."""
    import datetime as _d
    raw = _today(now)
    try:
        return _d.date.fromisoformat(raw)
    except ValueError:
        return _d.datetime.now(_d.timezone.utc).date()


def approval_for(events: list[dict], operation: str, before_seq: int | None = None,
                 now=None) -> dict | None:
    """The live human approval for `operation`, if one exists.

    Live means: issued by a human, not expired, and — when `before_seq` is
    given — issued before the operation it authorises. Newest wins.
    """
    today = _today(now)
    live = None
    for e in events:
        if e.get("action") != "prod_op_approved":
            continue
        d = e.get("data") or {}
        if d.get("operation") != operation:
            continue
        if e.get("actor") != HUMAN:
            continue
        if before_seq is not None and (e.get("seq") or 0) >= before_seq:
            continue
        # A date, not a string to sort. `"9999-99-99"` and `"zzz"` both sort
        # after the present lexicographically and made a malformed approval
        # immortal -- the same defect as g11's #128 and g22's #140. A
        # malformed expiry is not a live approval.
        exp = _as_date(d.get("expires_at"))
        if exp is None or exp < _today_date(now):
            continue
        live = dict(d)
        live["seq"] = e.get("seq")
    return live


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    del workspace  # this gate decides from the trace alone
    executed = [e for e in events if e.get("action") == "prod_op_executed"]
    if not executed:
        return GateResult(
            gate=GATE_ID, passed=True,
            evidence="no production operation in this run",
        )

    problems: list[str] = []
    approved_ops: set[str] = set()
    for e in executed:
        d = e.get("data") or {}
        op = str(d.get("operation") or "")
        seq = e.get("seq")
        if op not in PROD_OPS:
            problems.append(
                f"seq {seq}: operation {op!r} is not in the closed set "
                f"{list(PROD_OPS)} — an unenumerated production action is "
                f"exactly what needs asking about"
            )
            continue
        approved = approval_for(events, op, before_seq=seq)
        if approved is None:
            # Say which failure it was: never approved, or only after the fact.
            after = approval_for(events, op, before_seq=None)
            if after:
                problems.append(
                    f"seq {seq}: {op} ran before its approval (approval is "
                    f"seq {after.get('seq')}) — permission written after the "
                    f"fact is not permission"
                )
            else:
                problems.append(f"seq {seq}: {op} ran with no human approval")
        else:
            approved_ops.add(op)

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="`bin/prod-approve grant <issue> --operation <op> --by <you> "
                 "--reason \"…\" --ticket <ref> --expires-at YYYY-MM-DD` — "
                 "every flag is required, and run it before the operation, "
                 "not after",
            detail={"problems": problems, "executed": len(executed),
                    "approved_ops": sorted(approved_ops), "bounce_to": "human"},
        )
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"{len(executed)} production operation(s), all pre-authorised",
        detail={"executed": len(executed), "approved_ops": sorted(approved_ops)},
    )


def self_test() -> list[Case]:
    def ev(action: str, actor: str, seq: int, **data) -> dict:
        return {"action": action, "actor": actor, "phase": "M-1", "seq": seq,
                "data": data}

    def make(label: str, events, expect_pass: bool) -> Case:
        return Case(label, events, expect_pass)

    approved = ev("prod_op_approved", "human", 1,
                  operation="backfill", by="nachuan",
                  reason="rerun of the 2026-10-01 window, HUM-4",
                  ticket="HUM-4", expires_at="2099-12-31")
    executed = ev("prod_op_executed", "dev", 2,
                  operation="backfill", target="positions/2026-10-01", exit_code=0)

    return [
        make("no-prod-op", [], True),
        make("approved-then-run", [approved, executed], True),
        make("ran-with-no-approval",
             [ev("prod_op_executed", "dev", 1,
                 operation="prod_ddl", target="public.orders", exit_code=0)], False),
        make("approval-after-the-fact",
             [executed, dict(approved, seq=3)], False),
        make("approved-by-an-agent",
             [ev("prod_op_approved", "dev", 1,
                 operation="backfill", by="dev", reason="looks safe",
                 ticket="x", expires_at="2099-12-31"),
              executed], False),
        make("approval-expired",
             [ev("prod_op_approved", "human", 1,
                 operation="backfill", by="nachuan", reason="old",
                 ticket="HUM-1", expires_at="2020-01-01"),
              executed], False),
        make("approval-for-a-different-op",
             [ev("prod_op_approved", "human", 1,
                 operation="recalc", by="nachuan", reason="nav recalc",
                 ticket="HUM-2", expires_at="2099-12-31"),
              executed], False),
        make("unenumerated-operation",
             [ev("prod_op_approved", "human", 1,
                 operation="drop_everything", by="nachuan", reason="x",
                 ticket="HUM-3", expires_at="2099-12-31"),
              ev("prod_op_executed", "dev", 2,
                 operation="drop_everything", target="*", exit_code=0)], False),
        make("two-ops-one-approved",
             [approved, executed,
              ev("prod_op_executed", "dev", 3,
                 operation="prod_merge", target="release/2026.10", exit_code=0)], False),
        make("failed-attempt-still-needs-approval",
             [ev("prod_op_executed", "dev", 1,
                 operation="backfill", target="positions/x", exit_code=1)], False),
        # A malformed `expires_at` is not a live approval. `str(x) < today`
        # sorted "9999-99-99" and "zzz" after the present and made a typo'd
        # approval immortal -- the same defect as g11's #128 and g22's #140.
        make("malformed-expiry-is-not-live",
             [ev("prod_op_executed", "dev", 1,
                 operation="backfill", target="positions/x", exit_code=0),
              ev("prod_op_approved", "human", 2, operation="backfill",
                 by="HUM-1", reason="r", ticket="T",
                 expires_at="9999-99-99")], False),
        make("garbage-expiry-is-not-live",
             [ev("prod_op_executed", "dev", 1,
                 operation="backfill", target="positions/x", exit_code=0),
              ev("prod_op_approved", "human", 2, operation="backfill",
                 by="HUM-1", reason="r", ticket="T",
                 expires_at="zzz")], False),
        make("missing-expiry-is-not-live",
             [ev("prod_op_executed", "dev", 1,
                 operation="backfill", target="positions/x", exit_code=0),
              ev("prod_op_approved", "human", 2, operation="backfill",
                 by="HUM-1", reason="r", ticket="T")], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))
