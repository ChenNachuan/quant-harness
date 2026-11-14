#!/usr/bin/env python3
"""Acceptance-verdict record emitter.

The acceptance layer of a close-out needs per-AC judgements in a shape
Finalize can roll up. No seat produced them until now — the test seat
verified the criteria and said so in prose, which is not a record. This
tool validates the items and writes them as a `writeback` trace event
with `field=ac_judgements`, the shape `gates/finalize.py:ac_rollup` reads.

Each item: {ac_id, verdict: pass|reject|unclear, reason, evidence_ref}.
`unclear` is treated as reject downstream. `evidence_ref` must name
something real — not "see above", "n/a", "none", "见上文".

Usage:
  acceptance-verdict --workspace . --issue-id QUANT-24 \\
      --items '[{"ac_id":"AC-1","verdict":"pass","reason":"...","evidence_ref":".multica/task/test.log"}]'
  acceptance-verdict --workspace . --issue-id QUANT-24 --items-file ./items.json

exit 0 ok · exit 2 refused (malformed items)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

VALID_VERDICTS = frozenset({"pass", "reject", "unclear"})

#: A placeholder reference is not evidence. These are the shapes agents
#: reach for when they have nothing to point at.
PLACEHOLDER_REFS = frozenset({"", "见上文", "see above", "n/a", "none", "-", "tbd", "todo"})

#: Minimum length for `reason` — a verdict with no reason is a coin flip.
MIN_REASON_LEN = 3

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class VerdictError(Exception):
    """A refusal. Always exit 2."""


def validate_item(raw: dict) -> dict:
    """Return a normalised item, or raise VerdictError.

    The shape is what `gates/finalize.py:ac_rollup` expects. A missing
    field or an out-of-set verdict is refused here so the caller cannot
    write a record that Finalize will reject at close-out.
    """
    if not isinstance(raw, dict):
        raise VerdictError(f"item is {type(raw).__name__}, not an object: {raw!r}")

    ac_id = str(raw.get("ac_id") or "").strip()
    if not ac_id:
        raise VerdictError(f"item missing ac_id: {raw!r}")

    verdict = str(raw.get("verdict") or "").strip().lower()
    if verdict not in VALID_VERDICTS:
        raise VerdictError(
            f"item {ac_id}: verdict {raw.get('verdict')!r} is not one of "
            f"{sorted(VALID_VERDICTS)}"
        )

    reason = str(raw.get("reason") or "").strip()
    if len(reason) < MIN_REASON_LEN:
        raise VerdictError(
            f"item {ac_id}: reason {reason!r} is too short — a verdict "
            f"without a reason is a coin flip"
        )

    evidence_ref = str(raw.get("evidence_ref") or "").strip()
    if evidence_ref.lower() in PLACEHOLDER_REFS:
        raise VerdictError(
            f"item {ac_id}: evidence_ref {evidence_ref!r} is a placeholder — "
            f"point at a real log or file"
        )

    return {
        "ac_id": ac_id,
        "verdict": verdict,
        "reason": reason,
        "evidence_ref": evidence_ref,
    }


def validate_items(raw: list) -> list[dict]:
    """Validate a list of items. Raises on the first bad one."""
    if not isinstance(raw, list):
        raise VerdictError(f"--items must be a JSON array, got {type(raw).__name__}")
    if not raw:
        raise VerdictError("--items is empty — a record with no judgements is not a record")
    seen = set()
    out = []
    for i, item in enumerate(raw):
        normalised = validate_item(item)
        if normalised["ac_id"] in seen:
            raise VerdictError(f"duplicate ac_id: {normalised['ac_id']}")
        seen.add(normalised["ac_id"])
        out.append(normalised)
    return out


def emit_writeback(workspace: str, issue_id: str, items: list[dict],
                   actor: str, phase: str = "P3") -> int:
    """Write the record as a writeback trace event via trace_writer."""
    root = Path(__file__).resolve().parent.parent
    tw = root / "tools" / "trace_writer.py"
    if not tw.is_file():
        print(f"acceptance-verdict: trace_writer not found at {tw}", file=sys.stderr)
        return 2

    ws_env = os.environ.get("QUANT_WORKSPACE") or workspace or "."
    value = json.dumps(items, ensure_ascii=False)
    try:
        result = subprocess.run(
            [sys.executable, "-I", str(tw), "writeback",
             "--workspace", ws_env, "--phase", phase,
             "--actor", actor,
             "--field", "ac_judgements", "--value", value,
             "--issue-id", issue_id, "--target", "issue"],
            capture_output=True, text=True,
        )
    except OSError as exc:
        print(f"acceptance-verdict: {exc}", file=sys.stderr)
        return 2

    if result.returncode != 0:
        print(result.stderr.strip() or "trace_writer writeback failed", file=sys.stderr)
        return 2

    if result.stdout.strip():
        print(result.stdout.strip())
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="acceptance-verdict",
        description="Validate per-AC judgements and emit the writeback record.",
    )
    p.add_argument("--workspace", default=".", help="task working directory")
    p.add_argument("--issue-id", required=True, help="issue key or UUID")
    p.add_argument("--items", help="JSON array of judgement items")
    p.add_argument("--items-file", help="file containing the JSON array")
    p.add_argument("--actor", default="test",
                   help="trace actor (default: test — the seat that judges ACs)")
    p.add_argument("--phase", default="P3", help="trace phase (default: P3)")
    ns = p.parse_args(argv)

    raw = None
    if ns.items_file:
        try:
            raw = json.loads(Path(ns.items_file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"acceptance-verdict: {exc}", file=sys.stderr)
            return 2
    elif ns.items:
        try:
            raw = json.loads(ns.items)
        except json.JSONDecodeError as exc:
            print(f"acceptance-verdict: --items is not valid JSON: {exc}", file=sys.stderr)
            return 2
    else:
        print("acceptance-verdict: --items or --items-file is required", file=sys.stderr)
        return 2

    try:
        items = validate_items(raw)
    except VerdictError as exc:
        print(f"acceptance-verdict: {exc}", file=sys.stderr)
        return 2

    return emit_writeback(ns.workspace, ns.issue_id, items, ns.actor, ns.phase)


if __name__ == "__main__":
    sys.exit(main())
