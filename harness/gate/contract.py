#!/usr/bin/env python3
"""The squad's edges, checked.

Every role has a `contract.yaml` beside its `agent.yaml`: what it needs before
it can start, what it must leave behind before it can hand off, and who it may
hand to. Prose says the same things and nobody enforces it, which is how a
task reaches an agent missing the one input that made it actionable and the
run spends its whole budget discovering that.

    python3 gate/contract.py --agent dev  --phase pre  [--workspace .] [--json]
    python3 gate/contract.py --agent test --phase post [--workspace .] [--json]

    exit 0 satisfied · exit 1 a requirement is missing · exit 2 refused

**Missing input stops the work.** `pre` that fails emits
`escalate_request[reason_code=contract_input_missing]` and exits 1 — the
agent does not start, because starting without an input is how a run burns
its budget re-deriving something upstream already had.

Sources are dual on purpose (Q4): facts live in the trace, judgements live in
the issue context, and "upstream delivered" means both. Checking only the
trace misses judgement-shaped inputs — what a review verdict *meant*; checking
only comments goes back to prose nobody can verify.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

GATE_DIR = Path(__file__).resolve().parent
HARNESS_DIR = GATE_DIR.parent
sys.path.insert(0, str(HARNESS_DIR))

CONTRACT_KINDS = ("trace_event", "trace_field", "ctx_field", "metadata", "artifact")

ESCALATE_REASON = "contract_input_missing"


class ContractError(Exception):
    pass


# ── reading the contract ─────────────────────────────────────────────────────


def load_contract(agent: str) -> dict:
    path = HARNESS_DIR / "agents" / agent / "contract.yaml"
    if not path.is_file():
        raise ContractError(f"no contract for {agent!r} at {path}")
    spec = importlib.util.spec_from_file_location("sync_agents",
                                                  HARNESS_DIR.parent / "scripts" / "sync-agents.py")
    if spec is None or spec.loader is None:
        raise ContractError("cannot load the template reader")
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:  # noqa: BLE001
        raise ContractError(f"template reader failed: {exc}") from exc
    doc = mod.parse_template(path.read_text(encoding="utf-8"), str(path))
    if not isinstance(doc, dict):
        raise ContractError(f"{path}: contract must be a map")
    _validate_shape(doc, str(path))
    return doc


def _validate_shape(doc: dict, path: str) -> None:
    """A contract that escapes the declared vocabulary is refused, not half-read."""
    for key in ("inputs_required", "produces_required", "hand_off_to"):
        if key not in doc:
            raise ContractError(f"{path}: missing {key!r}")
    for section in ("inputs_required", "produces_required"):
        rows = doc[section]
        if not isinstance(rows, list):
            raise ContractError(f"{path}: {section} must be a list")
        for r in rows:
            if not isinstance(r, dict) or "key" not in r or "kind" not in r:
                raise ContractError(f"{path}: every {section} entry needs key and kind")
            if r["kind"] not in CONTRACT_KINDS:
                raise ContractError(
                    f"{path}: {r['key']!r} has kind {r['kind']!r}, "
                    f"not one of {list(CONTRACT_KINDS)}")
    if not isinstance(doc["hand_off_to"], list) or not doc["hand_off_to"]:
        raise ContractError(f"{path}: hand_off_to must be a non-empty list")


# ── evidence lookups (Q4: trace + ctx, never prose) ──────────────────────────


def _events(workspace) -> list[dict]:
    tools = HARNESS_DIR / "tools"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    import trace_writer  # noqa: E402

    try:
        return trace_writer.read_trace(trace_writer.trace_path(workspace))
    except Exception:  # noqa: BLE001 - no trace yet is not a contract failure
        return []


def _ctx_doc(workspace) -> dict | None:
    env = os.environ.get("QUANT_CONTEXT_DIR")
    roots = []
    if env:
        roots.append(Path(env))
    if workspace:
        ws = Path(workspace)
        roots += [ws / "issue-context", ws.parent / "issue-context"]
    for root in roots:
        if not root.is_dir():
            continue
        for p in sorted(root.glob("*.json")):
            if p.name in ("index.json", "roster.json"):
                continue
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(doc, dict) and "issue" in doc:
                return doc
    return None


def _metadata_map(events: list[dict]) -> dict:
    """Metadata as the gates see it: the last writeback per field."""
    out = {}
    for e in events:
        if e.get("action") != "writeback":
            continue
        d = e.get("data") or {}
        f = d.get("field")
        if f:
            out[str(f)] = d.get("value")
    return out


def _dig(doc, dotted: str):
    cur = doc
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def satisfied(entry: dict, events: list[dict], meta: dict, ctx: dict | None,
              workspace) -> tuple[bool, str]:
    """Is this requirement met? Returns (ok, what was found)."""
    key = str(entry.get("key") or "")
    kind = str(entry.get("kind") or "")

    if kind == "trace_event":
        hit = [e for e in events if e.get("action") == key]
        return bool(hit), f"{len(hit)} {key} event(s)"

    if kind == "trace_field":
        act, _, field = key.partition(".")
        for e in events:
            if e.get("action") == act:
                v = (e.get("data") or {}).get(field)
                if v not in (None, ""):
                    return True, f"{act}.{field}={v!r}"
        return False, f"no {key} on any {act} event"

    if kind == "metadata":
        v = meta.get(key)
        return v not in (None, ""), f"metadata {key}={v!r}"

    if kind == "ctx_field":
        v = _dig(ctx or {}, key)
        if v in (None, "", [], {}):
            return False, f"ctx {key} is empty"
        return True, f"ctx {key} present"

    if kind == "artifact":
        p = Path(workspace or ".") / key
        return p.exists(), f"{p}"

    return False, f"unknown kind {kind!r}"


def _as_bool(v) -> bool:
    return str(v).strip().lower() in {"1", "true", "yes", "on"}


def _as_int(v, default=None):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def check_any_of(groups, events, meta, ctx, workspace) -> list[str]:
    """`any_of` is OR semantics: at_least N of the listed alternatives hold."""
    problems = []
    for g in groups or []:
        if not isinstance(g, dict):
            continue
        name = str(g.get("name") or "?")
        need = _as_int(g.get("at_least"), 1) or 1
        items = [i for i in (g.get("items") or []) if isinstance(i, dict)]
        hits = []
        for it in items:
            ok, _ = satisfied(it, events, meta, ctx, workspace)
            if ok:
                hits.append(str(it.get("key")))
        if len(hits) < need:
            problems.append(
                f"any_of {name!r}: {len(hits)} of {len(items)} alternatives hold, "
                f"need {need} ({', '.join(str(i.get('key')) for i in items)})"
            )
    return problems


def check_constraints(rows, events, meta, ctx, workspace) -> list[str]:
    """`when`/`then`: a cross-field rule, checked only when its premise holds."""
    problems = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        name = str(r.get("name") or "?")
        when, then = r.get("when"), r.get("then")
        if not isinstance(when, dict) or not isinstance(then, dict):
            problems.append(f"constraint {name!r} needs a when and a then")
            continue
        ok, _ = satisfied(when, events, meta, ctx, workspace)
        if not ok:
            continue

        key = str(then.get("key") or "")
        kind = str(then.get("kind") or "")
        if kind == "trace_field":
            act, _, field = key.partition(".")
            val = None
            for e in events:
                if e.get("action") == act:
                    val = (e.get("data") or {}).get(field)
        elif kind == "metadata":
            val = meta.get(key)
        else:
            val = None

        if "equals" in then and str(val) != str(then.get("equals")):
            problems.append(f"constraint {name!r}: {key}={val!r}, expected {then.get('equals')!r}")
        if "min" in then:
            n = _as_int(val, -1)
            if n is None or n < _as_int(then.get("min"), 0):
                problems.append(f"constraint {name!r}: {key}={val!r}, expected >= {then.get('min')}")
        if "max" in then:
            n = _as_int(val, 10 ** 9)
            if n is None or n > _as_int(then.get("max"), 0):
                problems.append(f"constraint {name!r}: {key}={val!r}, expected <= {then.get('max')}")
        if "present" in then:
            has = val not in (None, "", [], {})
            if has != _as_bool(then.get("present")):
                problems.append(f"constraint {name!r}: {key} present={has}")
    return problems


# ── the check itself ─────────────────────────────────────────────────────────


def check_contract(agent: str, phase: str, workspace=None) -> dict:
    """One phase's requirements, and what is missing."""
    if phase not in ("pre", "post"):
        raise ContractError(f"phase must be pre or post, got {phase!r}")
    doc = load_contract(agent)
    events = _events(workspace)
    meta = _metadata_map(events)
    ctx = _ctx_doc(workspace)

    if phase == "pre":
        rows = doc["inputs_required"]
    else:
        rows = doc["produces_required"]

    missing, found = [], []
    for r in rows:
        ok, evidence = satisfied(r, events, meta, ctx, workspace)
        if ok:
            found.append({"key": r["key"], "evidence": evidence})
        else:
            missing.append({"key": r["key"], "kind": r["kind"],
                            "from": r.get("from"), "why": evidence})

    problems = [f"{m['key']} ({m['kind']}) — {m['why']}" for m in missing]
    problems += check_any_of(doc.get("any_of"), events, meta, ctx, workspace)
    problems += check_constraints(doc.get("cross_field_constraints"),
                                  events, meta, ctx, workspace)

    # A handoff must name someone this role is allowed to hand to.
    allowed = [str(x) for x in doc["hand_off_to"]]
    bad_hands = []
    for e in events:
        if e.get("action") != "handoff_enqueued":
            continue
        nxt = str((e.get("data") or {}).get("next_agent") or "")
        if nxt and nxt not in allowed:
            bad_hands.append(nxt)
    if bad_hands:
        problems.append(
            f"handoff to {sorted(set(bad_hands))}, outside this role's hand_off_to {allowed}"
        )

    return {
        "agent": agent,
        "phase": phase,
        "passed": not problems,
        "problems": problems,
        "missing": missing,
        "found": found,
        "hand_off_to": allowed,
        "bounce_to": "orchestrator" if phase == "pre" else agent,
    }


def emit_escalate(agent: str, missing: list[dict], workspace) -> None:
    """A run that cannot start records why, rather than starting badly."""
    tools = HARNESS_DIR / "tools"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    try:
        import trace_writer  # noqa: E402

        keys = ", ".join(m["key"] for m in missing)
        trace_writer.main([
            "emit", "--workspace", str(workspace or "."), "--phase", "M-1",
            "--actor", agent, "--action", "escalate_request",
            "--data", json.dumps({
                "reason_code": ESCALATE_REASON,
                "evidence_path": f"contract:{agent}:missing {keys}",
            }, ensure_ascii=False),
        ])
    except Exception:  # noqa: BLE001 - recording must not mask the refusal
        pass


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="gate/contract")
    p.add_argument("--agent", required=True)
    p.add_argument("--phase", required=True, choices=("pre", "post"))
    p.add_argument("--workspace")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-escalate", action="store_true",
                   help="report the gap without emitting an escalate_request")
    a = p.parse_args(argv)

    try:
        res = check_contract(a.agent, a.phase, a.workspace)
    except ContractError as exc:
        print(f"contract: {exc}", file=sys.stderr)
        return 2

    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        mark = "ok  " if res["passed"] else "FAIL"
        print(f"{mark} contract {res['agent']} [{res['phase']}] "
              f"{len(res['found'])} satisfied, {len(res['missing'])} missing")
        for f in res["found"]:
            print(f"     ok   {f['key']}: {f['evidence']}")
        for m in res["missing"]:
            print(f"     miss {m['key']} ({m['kind']}) from {m.get('from')}: {m['why']}")
        for pr in res["problems"]:
            if not pr.startswith(tuple(f"{m['key']} " for m in res["missing"])):
                print(f"     FAIL {pr}")
        if not res["passed"]:
            print(f"     bounce_to: {res['bounce_to']}")

    if not res["passed"] and res["phase"] == "pre" and not a.no_escalate:
        emit_escalate(a.agent, res["missing"], a.workspace)
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
