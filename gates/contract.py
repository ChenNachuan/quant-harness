#!/usr/bin/env python3
"""The squad's edges, checked.

Every role has a `contract.yaml` beside its `agent.yaml`: what it needs before
it can start, what it must leave behind before it can hand off, and who it may
hand to. Prose says the same things and nobody enforces it, which is how a
task reaches an agent missing the one input that made it actionable and the
run spends its whole budget discovering that.

    python3 gates/contract.py --agent dev  --phase pre  [--workspace .] [--json]
    python3 gates/contract.py --agent test --phase post [--workspace .] [--json]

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
                                                  HARNESS_DIR / "scripts" / "sync-agents.py")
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
    """A contract that escapes the declared vocabulary is refused, not half-read.

    Only `inputs_required`/`produces_required` used to be checked, so a typo in
    an `any_of` item or a `cross_field_constraints.when.kind` made `satisfied`
    return False and `check_constraints` quietly skip the rule: the contract
    passed with its constraint switched off. Every nested `kind` is validated
    now, so a misspelling is refused at authoring time rather than firing
    silently on every run.
    """
    for key in ("inputs_required", "produces_required", "hand_off_to"):
        if key not in doc:
            raise ContractError(f"{path}: missing {key!r}")

    def _row(r, where):
        if not isinstance(r, dict) or "key" not in r or "kind" not in r:
            raise ContractError(f"{path}: every {where} entry needs key and kind")
        if r["kind"] not in CONTRACT_KINDS:
            raise ContractError(
                f"{path}: {r['key']!r} has kind {r['kind']!r}, "
                f"not one of {list(CONTRACT_KINDS)}")
        if "equals" in r and r["kind"] == "trace_event":
            raise ContractError(
                f"{path}: {r['key']!r} is a trace_event and carries no value "
                f"to compare; drop the equals")

    for section in ("inputs_required", "produces_required"):
        rows = doc[section]
        if not isinstance(rows, list):
            raise ContractError(f"{path}: {section} must be a list")
        for r in rows:
            _row(r, section)

    if not isinstance(doc["hand_off_to"], list) or not doc["hand_off_to"]:
        raise ContractError(f"{path}: hand_off_to must be a non-empty list")

    for g in doc.get("any_of") or []:
        if not isinstance(g, dict):
            raise ContractError(f"{path}: any_of entries must be maps")
        for r in g.get("items") or []:
            _row(r, f"any_of[{g.get('name')!r}]")

    for r in doc.get("cross_field_constraints") or []:
        if not isinstance(r, dict):
            raise ContractError(f"{path}: cross_field_constraints entries must be maps")
        for side in ("when", "then"):
            if not isinstance(r.get(side), dict):
                raise ContractError(f"{path}: constraint {r.get('name')!r} needs a {side}")
            _row(r[side], f"constraint {r.get('name')!r}.{side}")


# ── evidence lookups (Q4: trace + ctx, never prose) ──────────────────────────


def _events(workspace, issue_key: str | None = None) -> list[dict]:
    try:
        from gates import _lib as gates_lib
        return gates_lib.read_events(workspace, issue_key=issue_key)
    except Exception:  # noqa: BLE001 - no trace yet is not a contract failure
        return []


def _issue_key_of(events: list[dict]) -> str | None:
    """Which issue this run is on, said by the run itself.

    `task_started.issue_key` is the authoritative statement; a writeback's
    `issue_id` is the fallback. Never inferred from filenames or ordering.
    """
    key = None
    for e in events:
        d = e.get("data") or {}
        if e.get("action") == "task_started" and d.get("issue_key"):
            key = str(d["issue_key"])
        elif e.get("action") == "writeback" and d.get("issue_id") and key is None:
            key = str(d["issue_id"])
    return key


def _ctx_doc(workspace, events=None) -> dict | None:
    """This run's context document — never "the first one alphabetically".

    A workspace holds one context per issue. Returning the first `*.json` with
    an `issue` key meant a run on ZZZ-2 could be graded against AAA-1's
    acceptance criteria: the check read the wrong issue's answer sheet and
    passed on someone else's work.

    With no issue key on the trace and more than one document, there is no
    honest way to pick — so nothing is returned and `ctx_field` rows report
    the context as missing. A wrong context is worse than no context.
    """
    env = os.environ.get("QUANT_CONTEXT_DIR")
    roots = []
    if env:
        roots.append(Path(env))
    if workspace:
        ws = Path(workspace)
        roots += [ws / "issue-context", ws.parent / "issue-context"]
    # The env root and the workspace root are usually the same directory.
    # Counting the same document twice made "exactly one" unreachable and the
    # single-document case fell through to "cannot pick" every time.
    seen_roots: set = set()
    want = _issue_key_of(list(events or []))
    docs: list[dict] = []
    seen_docs: set = set()
    for root in roots:
        key_root = str(root)
        if key_root in seen_roots or not root.is_dir():
            continue
        seen_roots.add(key_root)
        for p in sorted(root.glob("*.json")):
            if p.name in ("index.json", "roster.json"):
                continue
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(doc, dict) and "issue" in doc:
                ident = doc.get("issue")
                ident = (str(ident.get("key") or ident.get("id") or "")
                         if isinstance(ident, dict) else str(ident or ""))
                if ident in seen_docs:
                    continue
                seen_docs.add(ident)
                docs.append(doc)
    if not docs:
        return None
    if want:
        for doc in docs:
            iss = doc.get("issue")
            ident = str((iss or {}).get("key") or (iss or {}).get("id") or "") \
                if isinstance(iss, dict) else str(iss or "")
            if ident == want:
                return doc
        return None
    return docs[0] if len(docs) == 1 else None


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


def _value_of(entry: dict, events: list[dict], meta: dict, ctx: dict | None,
              workspace, actor=None):
    """The value this entry reads, and the event it came from (or None).

    `actor` scopes the search to events that role emitted. It is None for
    `inputs_required`, which are upstream's facts and must not be scoped away.
    """
    key = str(entry.get("key") or "")
    kind = str(entry.get("kind") or "")

    if kind == "trace_event":
        hit = [e for e in events if e.get("action") == key
               and (actor is None or e.get("actor") == actor)]
        return (hit[-1] if hit else None), (hit[-1] if hit else None)

    if kind == "trace_field":
        act, _, field = key.partition(".")
        eq = entry.get("equals")
        first_v, first_e = None, None
        for e in reversed(events):
            if e.get("action") != act:
                continue
            if actor is not None and e.get("actor") != actor:
                continue
            v = (e.get("data") or {}).get(field)
            if v not in (None, ""):
                if first_e is None:
                    first_v, first_e = v, e
                # `writeback` is a multiplexed key-value channel (field=...),
                # so a later comment writeback must not shadow an earlier
                # named writeback such as `ac_judgements`.
                if act == "writeback" and eq is not None:
                    if str(v) == str(eq):
                        return v, e
                else:
                    return v, e
        return first_v, first_e

    if kind == "metadata":
        return meta.get(key), None

    if kind == "ctx_field":
        return _dig(ctx or {}, key), None

    if kind == "artifact":
        return Path(workspace or ".") / key, None

    return None, None


def _matches(entry: dict, value, event) -> bool:
    """Presence, plus `equals` when the entry names a value to compare.

    `equals` was ignored here on `trace_field` and `metadata`, so a `when`
    premise fired on *any* non-empty value: review's "needs-changes-has-a-count"
    demanded must_fix_count >= 1 from a clean approval, and dev's single-turn
    rule fired for every delivery mode. A premise that cannot be false is not a
    premise.
    """
    if value in (None, "", [], {}):
        return False
    if entry.get("kind") == "artifact":
        return getattr(value, "exists", lambda: False)()
    eq = entry.get("equals")
    if eq is None:
        return True
    return str(value) == str(eq)


def satisfied(entry: dict, events: list[dict], meta: dict, ctx: dict | None,
              workspace, actor=None) -> tuple[bool, str]:
    """Is this requirement met? Returns (ok, what was found)."""
    key = str(entry.get("key") or "")
    kind = str(entry.get("kind") or "")

    if kind == "trace_event":
        hit = [e for e in events if e.get("action") == key
               and (actor is None or e.get("actor") == actor)]
        return bool(hit), f"{len(hit)} {key} event(s)"

    value, event = _value_of(entry, events, meta, ctx, workspace, actor)
    shown = value if kind != "artifact" else str(value)
    if _matches(entry, value, event):
        return True, f"{key}={shown!r}"
    eq = entry.get("equals")
    if eq is not None and value not in (None, "", [], {}) and str(value) != str(eq):
        return False, f"{key}={shown!r}, expected {eq!r}"
    return False, f"metadata {key}={shown!r}" if kind == "metadata" else f"no {key}"


def _as_bool(v) -> bool:
    return str(v).strip().lower() in {"1", "true", "yes", "on"}


def _as_int(v, default=None):
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return default


def check_any_of(groups, events, meta, ctx, workspace, actor=None, phase=None) -> list[str]:
    """`any_of` is OR semantics: at_least N of the listed alternatives hold.

    Scoped to `actor` like `produces_required`: an alternative is "did *this*
    role do it", not "did it happen somewhere in the shared trace". With the
    scope missing and `equals` ignored, orchestrator's "routed through plan or
    dev" was satisfied by any handoff with any target at all.
    """
    problems = []
    for g in groups or []:
        if not isinstance(g, dict):
            continue
        name = str(g.get("name") or "?")
        # `phase` lets a contract state an alternative on the input side too
        # -- dev-debug needs "some failure evidence", which is either a failing
        # test run or a review that found defects, and neither alone is always
        # there. Defaults to post, where it has always been used.
        if str(g.get("phase", "post")) != (phase or "post"):
            continue
        need = _as_int(g.get("at_least"), 1) or 1
        items = [i for i in (g.get("items") or []) if isinstance(i, dict)]
        hits = []
        for it in items:
            ok, _ = satisfied(it, events, meta, ctx, workspace, actor)
            if ok:
                hits.append(str(it.get("key")))
        if len(hits) < need:
            problems.append(
                f"any_of {name!r}: {len(hits)} of {len(items)} alternatives hold, "
                f"need {need} ({', '.join(str(i.get('key')) for i in items)})"
            )
    return problems


def check_constraints(rows, events, meta, ctx, workspace) -> list[str]:
    """`when`/`then`: a cross-field rule, checked only when its premise holds.

    When both sides name the same action they resolve to the **same event** —
    the one that satisfied the premise. Reading the last event with that action
    mixed sources: a review that said `needs_changes` and was superseded by an
    approval left `then` reading the approval's `must_fix_count` (0) and
    refusing a run that was in fact clean. The premise picks the event, and the
    conclusion is about that event.
    """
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
        when_act = str(when.get("key") or "").partition(".")[0]
        then_act, _, then_field = key.partition(".")
        src = _value_of(when, events, meta, ctx, workspace)[1]

        if src is not None and kind == "trace_field" and then_act == when_act:
            val = (src.get("data") or {}).get(then_field)
        else:
            val, _ = _value_of(then, events, meta, ctx, workspace)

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


def check_contract(agent: str, phase: str, workspace=None, issue_key: str | None = None) -> dict:
    """One phase's requirements, and what is missing."""
    if phase not in ("pre", "post"):
        raise ContractError(f"phase must be pre or post, got {phase!r}")
    doc = load_contract(agent)
    events = _events(workspace, issue_key)
    meta = _metadata_map(events)
    ctx = _ctx_doc(workspace, events)

    if phase == "pre":
        rows = doc["inputs_required"]
    else:
        rows = doc["produces_required"]

    missing, found = [], []
    # `produces_required` is what THIS role leaves behind. It used to match any
    # event with that action anywhere in the shared trace, so `--agent test
    # --phase post` passed on dev's test_run and the role produced nothing.
    # `inputs_required` stays unscoped: those are upstream's facts.
    out_actor = agent if phase == "post" else None
    for r in rows:
        ok, evidence = satisfied(r, events, meta, ctx, workspace, out_actor)
        if ok:
            found.append({"key": r["key"], "evidence": evidence})
        else:
            missing.append({"key": r["key"], "kind": r["kind"],
                            "from": r.get("from"), "why": evidence})

    problems = [f"{m['key']} ({m['kind']}) — {m['why']}" for m in missing]
    # `any_of` is judged in the phase it names (post by default). Running an
    # output-side claim at `pre` made every fresh issue's first
    # `contract.py --phase pre` fail on a dispatch the role had not made yet.
    problems += check_any_of(doc.get("any_of"), events, meta, ctx, workspace,
                             agent if phase == "post" else None, phase)
    problems += check_constraints(doc.get("cross_field_constraints"),
                                  events, meta, ctx, workspace)

    # A handoff must name someone this role is allowed to hand to. Only the
    # ones this role emitted: validating every handoff in the shared trace
    # against one role's hand_off_to charged every role with everyone else's
    # dispatches, so an orchestrator -> plan -> dev run read as "handoff to
    # ['plan'], outside plan's hand_off_to" and nothing could satisfy its own
    # contract.
    allowed = [str(x) for x in doc["hand_off_to"]]
    bad_hands = []
    for e in events:
        if e.get("action") != "handoff_enqueued":
            continue
        if e.get("actor") != agent:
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


def _issue_identity(workspace, events=None, issue_key: str | None = None) -> str:
    """Who this run is for, as one string.

    The run's own trace says it first (`task_started.issue_key`, the
    authoritative statement). When the run never got that far -- which is
    exactly the case where an escalation is emitted -- the issue context
    document says it instead. Both are statements the run was handed, so
    neither is a guess at read time.
    """
    if issue_key:
        from gates import _lib as gates_lib
        return gates_lib._ctx_alias_map(workspace).get(issue_key, issue_key)
    events = list(events if events is not None else _events(workspace))
    who = (_issue_key_of(events) or "").strip()
    if who:
        return who
    ctx = _ctx_doc(workspace, events)
    iss = (ctx or {}).get("issue")
    return str(iss.get("key") or iss.get("id") or "").strip() \
        if isinstance(iss, dict) else str(iss or "").strip()


def emit_escalate(agent: str, missing: list[dict], workspace, issue_key: str | None = None) -> None:
    """A run that cannot start records why, rather than starting badly."""
    tools = HARNESS_DIR / "tools"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    try:
        import trace_writer  # noqa: E402

        keys = ", ".join(m["key"] for m in missing)
        # An escalation about this run has to name the run's issue -- the
        # writer refuses an event that names none, because read time would
        # have to guess which issue it is about. `_issue_identity` asks the
        # run's own trace, then its issue context document.
        who = _issue_identity(workspace, issue_key=issue_key)
        payload = {
            "reason_code": ESCALATE_REASON,
            "evidence_path": f"contract:{agent}:missing {keys}",
        }
        if who:
            payload["issue_key"] = who
        trace_writer.main([
            "emit", "--workspace", str(workspace or "."), "--phase", "M-1",
            "--actor", agent, "--action", "escalate_request",
            "--data", json.dumps(payload, ensure_ascii=False),
        ])
    except Exception:  # noqa: BLE001 - recording must not mask the refusal
        pass


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="gates/contract")
    p.add_argument("--agent", required=True)
    p.add_argument("--phase", required=True, choices=("pre", "post"))
    p.add_argument("--workspace")
    p.add_argument("--issue", help="issue key for per-issue trace (or set QUANT_ISSUE_KEY)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-escalate", action="store_true",
                   help="report the gap without emitting an escalate_request")
    a = p.parse_args(argv)

    issue_key = a.issue or os.environ.get("QUANT_ISSUE_KEY") or None
    try:
        res = check_contract(a.agent, a.phase, a.workspace, issue_key=issue_key)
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
        emit_escalate(a.agent, res["missing"], a.workspace, issue_key=issue_key)
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
