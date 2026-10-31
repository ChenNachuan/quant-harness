#!/usr/bin/env python3
"""Shared machinery for the hard gates.

Every gate is a module exposing:

    GATE_ID       "G7"
    GATE_NAME     "verdict_from_external_facts"
    GATE_OWNERS   ("dev", "dev-debug", ...)    # agents whose prompt must cite it
    GATE_STOPS    "what this gate refuses"     # one line, used by the rules doc
    BOUNCE_TARGET "dev"                        # who absorbs the failure
    check(events, workspace) -> GateResult
    self_test() -> list[Case]                  # fixtures, so verify.sh can run it

and nothing else. `run_cli` supplies the uniform command line:

    python3 gates/gNN_name.py --workspace <ws> [--trace <path>] [--json]
      exit 0 pass · exit 1 fail · exit 2 refused
    python3 gates/gNN_name.py --self-test
      exit 0 all fixtures behaved · exit 1 a fixture disagreed

G11 reads GATE_OWNERS across this package; a gate that does not declare its
owners is an orphan gate, which is itself a failure (PAS-848/850). It also
checks BOUNCE_TARGET: a gate that says what it stops but not where the work
goes back to parks the run in place waiting for a person. The check may
narrow the target per case by putting `bounce_to` in `GateResult.detail`,
for instance G17 bouncing to whichever actor left no judgement.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import inspect
import json
import os
import re
import pkgutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

GATE_DIR = Path(__file__).resolve().parent
HARNESS_DIR = GATE_DIR.parent

# ── delivery route ───────────────────────────────────────────────────────────
# Agent PRs land on the integration branch. `main` is not a delivery route —
# it is where the integration branch is merged by the role that closes the
# issue. One constant, because `{"main", "master"}` used to be copied into
# two files and would have drifted.

INTEGRATION_BRANCH = "develop"
FORBIDDEN_BASES = {"main", "master"}
RELEASE_PREFIX = "release/"


def base_is_deliverable(base: str) -> bool:
    """Is this a branch an agent may open a PR against?"""
    b = (base or "").strip().lower()
    if not b or b in FORBIDDEN_BASES:
        return False
    return b == INTEGRATION_BRANCH or b.startswith(RELEASE_PREFIX)


# ── bounce routing ────────────────────────────────────────────────────────────
# A gate that fails and says nothing about where the work goes back to leaves
# a run parked. GATE_STOPS is the "what"; this is the "who". Closed enum on
# purpose: a bounce to a role nobody runs is a bounce into the void.


BOUNCE_TARGETS = (
    "plan",        # the plan is infeasible, drifted, or is the artefact to fix
    "dev",         # the code, the diff, the write-back, the retarget
    "dev-debug",   # a real defect found while working, to be root-caused
    "test",        # the test is the artefact that is wrong or missing
    "review",      # the grade needs an external eye
    "orchestrator",# sequencing, lifecycle, loop-breaking, dispatch decisions
    "finalize",    # the close-out is what was refused
    "human",       # the harness itself has to change — agents cannot edit it
)

#: What to write back when nothing better is known. Chosen so a runner can
#: always hand the result to someone who can look, rather than dropping it.
DEFAULT_BOUNCE_TARGET = "human"


def resolve_bounce(module, result=None) -> str:
    """Where a failed gate sends its work.

    A check that knows better than the module default names the target in
    `GateResult.detail["bounce_to"]` — G17 does, because which actor left no
    judgement is only known at check time. An out-of-enum override falls back
    to the module default rather than inventing a role.
    """
    if result is not None:
        override = (result.detail or {}).get("bounce_to")
        if override in BOUNCE_TARGETS:
            return override
    target = getattr(module, "BOUNCE_TARGET", None)
    return target if target in BOUNCE_TARGETS else DEFAULT_BOUNCE_TARGET


# ── the human escape hatch ────────────────────────────────────────────────────
# A gate that misjudges would otherwise deadlock the whole issue, so a person
# can override one — on the record. The override is a trace event like every
# other fact, carries who authorised it and why, and has to expire. An override
# that is silent, or permanent, is worse than the deadlock it was meant to fix.


def _as_date(raw):
    """A `YYYY-MM-DD` string as a date, or None.

    Not `str(x) < today`: that compares lexicographically, so `"zzz"` and
    `"9999-99-99"` never sorted before the present and a malformed expiry made
    the waiver immortal.
    """
    import datetime as _dt

    if isinstance(raw, bool) or not isinstance(raw, str):
        return None
    try:
        return _dt.date.fromisoformat(raw)
    except ValueError:
        return None


#: Writeback fields that carry a PR URL. One list: g03 and finalize H3 asked
#: the same question with two answers (g03 also accepted `comment`, which
#: holds a comment id, never a URL), and two copies of one rule drift.
PR_URL_FIELDS = ("pr_url", "url")


def pr_url_written_back(prs: list[dict], writes: list[dict]) -> bool:
    """Did some PR's URL get written back, exactly?

    Exact values, never a substring of a concatenation. PR URLs are
    hierarchical paths with a shared prefix — `.../pull/1` is a prefix of
    `.../pull/10`, `/pull/19`, `/pull/100` — so a blob match let one PR's
    URL vouch for another's and a run that never wrote its URL back passed.
    A URL is a whole value; "was this URL written back" is set membership.

    One definition for g03 and finalize H3. A hard gate and its twin that
    disagree is a gate that can be talked out of its own verdict.
    """
    want = {str((e.get("data") or {}).get("url", "")) for e in prs}
    written = {
        str((e.get("data") or {}).get("value", ""))
        for e in writes
        if str((e.get("data") or {}).get("field", "")) in PR_URL_FIELDS
    }
    return any(u and u in written for u in want)


def live_allowance(entries: list[dict], today) -> tuple[list[dict], list[str]]:
    """Split a time-boxed whitelist into what is still in force and what is not.

    `(live, problems)`. `live` holds the entry dicts within their window;
    `problems` names every entry that is expired or cannot be dated. The
    caller keeps its own keying — g11 on `(gate, owner)`, g22 on `target` —
    so this owns only the date question.

    The whole value of a whitelist is that it is time-boxed, so an
    `expires_at` that is missing or unparsable is a **finding**, not a
    permanent pass. `str(x) < today` sorted `"zzz"` and `"9999-99-99"` after
    the present and made a malformed waiver immortal.

    `today` is a `datetime.date`. Callers holding an isoformat string parse
    it first — one comparison, one type, no lexicographic accident.
    """
    live: list[dict] = []
    problems: list[str] = []
    for w in entries or []:
        if not isinstance(w, dict):
            problems.append(f"allowance entry is not a map: {w!r}")
            continue
        exp = _as_date(w.get("expires_at"))
        who = w.get("target", (w.get("gate"), w.get("owner")))
        if exp is None:
            problems.append(
                f"allowance for {who!r} has no usable expires_at "
                f"({w.get('expires_at')!r}) — a whitelist entry that cannot "
                f"expire is not a time-box"
            )
            continue
        if exp >= today:
            live.append(w)
        else:
            problems.append(f"allowance for {who!r} expired {exp.isoformat()}")
    return live, problems


def handoff_covers_pr(handoff: dict, pr: dict) -> bool:
    """Does this handoff say *that* PR went somewhere?

    A `handoff_enqueued` is a routing event: orchestrator dispatches, dev
    hands to review, review hands to finalize. Only some of those are
    statements about a PR, and the ones that are say which one. Matching on
    that is exact (`pr_url`, or `source_branch`) — never "some handoff
    happened somewhere in this run".

    A handoff that names no PR covers no PR. That is not harshness: a routing
    event was never a delivery statement, and treating it as one made every
    unmerged PR in a run look handed-off the moment anyone dispatched
    anything.
    """
    hd = handoff.get("data") or {}
    pd = pr.get("data") or {}
    url = str(hd.get("pr_url") or "").strip()
    if url and url == str(pd.get("url") or "").strip():
        return True
    branch = str(hd.get("source_branch") or "").strip()
    return bool(branch and branch == str(pd.get("source_branch") or "").strip())


def live_bypasses_for(ids, events: list[dict]) -> list[dict]:
    """Every override in force for any of `ids`, deduped.

    Derived from the events, not from gate payloads. An override on a check
    *inside* a gate (H1 under G15) never sets `bypassed` on the gate itself,
    so collecting from payloads silently dropped exactly the ones a reader
    most needs to see. "What has a person overruled" is a fact about the
    trace; ask the trace.

    One list, surfaced by finalize's close-out and by `gates/verdict` alike.
    An override nobody sees is a hole.
    """
    found: dict[str, dict] = {}
    for n in ids:
        b = live_bypass(events, str(n))
        if b:
            found[str(n)] = b
    return list(found.values())


def apply_bypass(payload: dict, events: list[dict], gate_id: str,
                 aliases: tuple = ()) -> dict:
    """Fill `bypassed`/`effective` on a gate payload. One rule, every runner.

    The human escape hatch is a second, separate fact about what to DO with a
    failure — it never rewrites what the gate DECIDED. `passed` stays the
    gate's verdict; `effective` is what a runner acts on.

    This used to be computed in `run_cli` alone, while G15 graded on raw
    `passed` and `verdict.compute` vetoed on raw `passed`. One human override
    therefore produced three answers to "did this gate pass?" depending on
    which tool asked. Every consumer calls this.
    """
    gid = payload.get("gate") or gate_id
    if payload.get("passed"):
        payload.setdefault("effective", "pass")
        return payload
    by = live_bypass(events, gid)
    if by is None:
        for alt in aliases:
            by = live_bypass(events, alt)
            if by is not None:
                break
    if by:
        payload["bypassed"] = by
        payload["effective"] = "pass"
    else:
        payload["effective"] = "fail"
    return payload


#: Who may write each authoritative field. Trace is append-only and the
#: reader cannot know whether the writer was trustworthy, so a claim is only
#: as good as the seat that made it. Each of these has exactly one meaning
#: whose owner is named by the field's semantics — not by whoever got there
#: first.
#:
#: `description_backfill` is keyed by (actor, value) rather than actor alone,
#: because the two values answer to two different authorities: `filled` is
#: plan reporting that it filled the gaps in, `declined` is a person choosing
#: not to. Accepting one actor for both let one seat answer for the other.
AUTHORITATIVE_WRITERS: dict = {
    "assignment": ("plan",),
    "plan_finalized": ("plan",),
    "gate_bypass_set": ("human",),
    "gate_bypass_cleared": ("human",),
}

#: Value-keyed fields: field -> {(actor, value): ...}. Anything not listed is
#: not a settlement this gate will accept.
AUTHORITATIVE_PAIRS: dict = {
    "description_backfill": {("plan", "filled"), ("human", "declined")},
}


def authored_value(events: list[dict], field: str):
    """The last value written for `field` by whoever is allowed to write it.

    One filter for every gate that reads an authoritative field. They used to
    each decide for themselves — some filtered, some did not — so an
    orchestrator could re-derive the allocation and have it enforced, or
    settle a description on plan's behalf.
    """
    allowed = AUTHORITATIVE_WRITERS.get(field)
    pairs = AUTHORITATIVE_PAIRS.get(field)
    value = None
    for e in events:
        if e.get("action") != "writeback":
            continue
        d = e.get("data") or {}
        if d.get("field") != field:
            continue
        actor = str(e.get("actor") or "")
        raw = d.get("value")
        if pairs is not None:
            if (actor, str(raw or "")) in pairs:
                value = raw
            continue
        if allowed is not None and actor not in allowed:
            continue
        value = raw
    return value


def live_bypass(events: list[dict], gate_id: str, now=None):
    """The bypass in force for `gate_id`, or None.

    Live means: **set by a person**, set for this gate, not cleared since, and
    not past its `expires_at`. Newest wins. A cleared or expired entry is
    history, not permission.

    The actor is the whole point. An agent that can write `gate_bypass_set`
    can turn any failing gate green without going near `bin/gate-bypass`, so
    this checks who wrote it and not merely that someone did. `trace_writer`
    refuses the action from a non-human at the door; this is the same rule on
    the read side, because a trace is append-only and the reader cannot assume
    the writer was this code.
    """
    w = load_writer()
    human = w.HUMAN_ACTOR

    if isinstance(now, str):
        today = _as_date(now)
    elif now is not None:
        today = now
    else:
        import datetime as _dt
        today = _dt.datetime.now(_dt.timezone.utc).date()
    if today is None:
        import datetime as _dt
        today = _dt.datetime.now(_dt.timezone.utc).date()

    live = None
    for e in events:
        if e.get("actor") != human:
            continue
        if e.get("action") == "gate_bypass_set":
            d = e.get("data") or {}
            if d.get("gate") != gate_id:
                continue
            expires = _as_date(d.get("expires_at"))
            if expires is None or expires < today:
                continue
            live = dict(d)
            live["set_by"] = e.get("actor")
            live["seq"] = e.get("seq")
        elif e.get("action") == "gate_bypass_cleared":
            d = e.get("data") or {}
            if live and d.get("gate") == gate_id:
                live = None
    return live


# ── result ───────────────────────────────────────────────────────────────────


@dataclass
class GateResult:
    gate: str
    passed: bool
    evidence: str = ""
    hint: str = ""
    detail: dict = field(default_factory=dict)
    # A gate that stops work and says only "it failed" is half a gate: the
    # runner is parked with a verdict and no way out. `repair_hint` is the one
    # sentence naming what to do about it; `suggestions` are the concrete
    # candidate actions when there is more than one. Both are advice about the
    # work, not about the judgement -- `passed` is what the gate decided and
    # nothing here softens it.
    repair_hint: str = ""
    suggestions: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {
            "gate": self.gate,
            "passed": self.passed,
            "evidence": self.evidence,
            "hint": self.hint,
            "detail": self.detail,
            "repair_hint": self.repair_hint,
            "suggestions": self.suggestions,
        }


@dataclass
class Case:
    """A self-test fixture: a trace, an optional workspace, and the verdict.

    `check_fn` overrides `module.check` for gates that do not decide from a
    trace (G11 inspects the harness itself). It receives the built events and
    must return a GateResult.
    """

    label: str
    events: list[dict]
    expect_pass: bool
    workspace: Path | None = None
    note: str = ""
    check_fn: Callable | None = None


# ── trace access ─────────────────────────────────────────────────────────────
# Gates import the writer rather than re-parsing jsonl: one reader, one set of
# skip-a-corrupt-line rules, one notion of seq order.


def load_writer():
    tools = HARNESS_DIR / "tools"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    import trace_writer  # noqa: E402

    return trace_writer


def read_events(workspace: str | Path | None = None, trace: str | Path | None = None) -> list[dict]:
    w = load_writer()
    if trace is not None:
        return w.read_trace(Path(trace))
    if workspace is None:
        return []
    return w.read_trace(w.trace_path(workspace))


def _assembly_roots() -> list[Path]:
    """Roots that may hold the assembled ``quant-context.env``, best first.

    daemon-harness.sh writes that file next to the assembled ``bin/``, i.e. at
    the assembly root (HARNESS_ROOT).  ``Path(__file__).parent.parent`` is that
    root only when the assembled ``gates/`` copy is imported — importing the
    checkout's copy (tests, ``python3 gates/gNN_*.py`` from the repo) points at
    the checkout, which never owns the file.  The daemon names the assembly
    root in the environment, so honour those names before falling back to the
    running file's own tree.
    """
    out: list[Path] = []
    for name in ("HARNESS_ROOT", "MULTICA_TASK_WORKSPACES_ROOT", "MULTICA_WORKSPACE_DIR"):
        v = os.environ.get(name)
        if v:
            out.append(Path(v).expanduser())
    out.append(Path(__file__).resolve().parent.parent)
    return out


def _ctx_dir() -> Path:
    """Resolve the directory holding issue-context files.

    Reuses ``bin/ctx``'s resolution order: ``$QUANT_CONTEXT_DIR``, then
    ``quant-context.env`` at the assembly root (HARNESS_ROOT — written by
    daemon-harness.sh next to ``bin/``), then the per-user fallback.  Passing
    ``workspace`` alone does not reach the real docs — they live at
    ``HARNESS_ROOT/issue-context/``.
    """
    env = os.environ.get("QUANT_CONTEXT_DIR")
    if env:
        return Path(env).expanduser()
    for root in _assembly_roots():
        envfile = root / "quant-context.env"
        if not envfile.is_file():
            continue
        for line in envfile.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == "QUANT_CONTEXT_DIR":
                return Path(v.strip().strip("'\"")).expanduser()
    return Path.home() / "multica-issue-context"


def _ctx_issue_mapping(current_key: str, workspace: str | Path | None = None) -> set[str]:
    """Return the alias set from the issue's context document, if reachable.

    The context doc carries both spellings (``issue.key`` and ``issue.id``)
    so it is the authoritative UUID↔identifier bridge — the same pattern as
    ``g17._matches``.  Returns an empty set when no doc is found.
    """
    import json as _json
    out: set[str] = set()
    candidates: list[Path] = [_ctx_dir()]
    if workspace:
        ws = Path(workspace)
        candidates.append(ws / "issue-context")
        candidates.append(ws.parent / "issue-context")
    candidates.append(Path("issue-context"))
    candidates.append(Path("../issue-context"))
    for root in candidates:
        if not root.is_dir():
            continue
        for p in sorted(root.glob("*.json")):
            if p.name in ("index.json", "roster.json"):
                continue
            try:
                doc = _json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not (isinstance(doc, dict) and "issue" in doc):
                continue
            issue = doc.get("issue") or {}
            if not isinstance(issue, dict):
                continue
            key = str(issue.get("key") or "")
            iid = str(issue.get("id") or "")
            if key == current_key or iid == current_key:
                if key:
                    out.add(key)
                if iid:
                    out.add(iid)
                return out
    return out


def _issue_key_of(events: list[dict]) -> str | None:
    """Which issue this run is on, said by the run itself.

    ``task_started.issue_key`` is the authoritative statement (latest wins).
    When no ``task_started`` exists the latest ``writeback.issue_id`` is the
    fallback.  Never inferred from filenames or ordering.
    """
    key = None
    wb_key = None
    for e in events:
        d = e.get("data") or {}
        if e.get("action") == "task_started" and d.get("issue_key"):
            key = str(d["issue_key"])
        elif e.get("action") == "writeback" and d.get("issue_id"):
            wb_key = str(d["issue_id"])
    return key if key is not None else wb_key


def filter_issue_events(events: list[dict], issue_key: str | None = None,
                         workspace: str | Path | None = None) -> list[dict]:
    """Scope a shared trace to one issue's slice of it.

    A workspace holds one trace file for every issue that ran in it. An
    unscoped gate grades the current issue against every historical event —
    the same wrong-answer-sheet failure ``_ctx_doc`` documents.  This narrows
    the event list to the current issue.

    Production spells issue identity in two namespaces: ``task_started.issue_key``
    is the identifier (``QUANT-34``) while ``writeback.issue_id`` is the UUID
    (``01a17010-…``).  A single ``current_key`` cannot match both, so the
    filter bridges the gap with an alias set (same idea as ``g17._matches``):

    - ``context_read.issue_key`` values (identifier namespace).
    - The issue's context document, which carries both ``issue.key`` and
      ``issue.id`` — the authoritative UUID↔identifier bridge.

    Events with identity (``issue_key`` or ``issue_id``) are kept only when
    they match the alias set — both inside and outside the window.  A foreign
    writeback naming another issue must not leak into the rollup even when it
    falls inside the current segment.  Events without identity
    (iteration_completed, pr_created, …) are kept only inside the window.

    Callers should pass *issue_key* explicitly (plumbed from the gate main).
    When it is None the latest ``task_started.issue_key`` is used — the run's
    own claim about which issue it is on.  With no ``task_started`` the latest
    ``writeback.issue_id`` is used; without even that the events are returned
    unchanged.
    """
    if not events:
        return list(events)

    # Determine current_key: explicit parameter, then trace-derived.
    current_key = issue_key
    if current_key is None:
        current_key = _issue_key_of(events)

    if current_key is None:
        return list(events)

    # ── Build alias set: the UUID↔identifier bridge ───────────────────────
    # The bridge's two spellings (key + UUID from the context doc) are what
    # the *window* predicate matches against — not the raw current_key string
    # (a UUID --issue would never open a window for task_started.issue_key)
    # and not the full alias set (context_read values are not window anchors).
    bridge = _ctx_issue_mapping(current_key, workspace)
    window_keys: set[str] = {current_key} | bridge

    aliases: set[str] = {current_key}

    # Context doc: authoritative UUID↔identifier bridge.
    # Do NOT harvest context_read.issue_key values — they come from every
    # issue sharing the trace and would let foreign events pass identity.
    aliases |= bridge

    def _identity_matches(d: dict) -> bool:
        for fld in ("issue_key", "issue_id"):
            v = d.get(fld)
            if v is not None and str(v) in aliases:
                return True
        return False

    # Human-authority events carry no issue_key/issue_id and are written
    # before task_started (prod-approve grant, gate-bypass set).  They must
    # survive filtering regardless of window position — they authorise the
    # run, they do not belong to it.  Only the identity-less form is exempt;
    # an identity-bearing one falls through to the identity check below.
    HUMAN_AUTHORITY = {"prod_op_approved", "gate_bypass_set", "gate_bypass_cleared"}

    def _is_human_authority(e: dict) -> bool:
        return e.get("action") in HUMAN_AUTHORITY

    def _identity_less(e: dict) -> bool:
        d = e.get("data") or {}
        return d.get("issue_key") is None and d.get("issue_id") is None

    # ── Window-based filtering with identity check ────────────────────────
    out: list[dict] = []
    in_window = False
    window_opened = False
    for e in events:
        d = e.get("data") or {}

        # Identity-less human-authority events always survive — they
        # authorise the run from outside it.
        if _is_human_authority(e) and _identity_less(e):
            out.append(e)
            continue

        # Track segment boundaries via task_started.  Only the current
        # issue's task_started opens a window and is kept.  Match against
        # the bridge's two spellings so --issue <UUID> still opens a window
        # for task_started.issue_key="QUANT-34".
        if e.get("action") == "task_started" and d.get("issue_key"):
            k = str(d["issue_key"])
            in_window = (k in window_keys)
            if in_window:
                window_opened = True
                out.append(e)
            continue

        if d.get("issue_key") is not None or d.get("issue_id") is not None:
            # Identity match against alias set — both inside and outside
            # the window.  A foreign writeback naming another issue must
            # not leak into the rollup even in the current segment.
            if _identity_matches(d):
                out.append(e)
            continue

        # No identity — keep only inside the current issue's window.
        if in_window:
            out.append(e)

    # Fallback: when no task_started for the current issue opened a window
    # (other issues' task_started are the only boundaries, or current_key
    # matches none), there is no honest boundary.  Keep identity-less events
    # rather than emitting a partial slice — same rule as the no-task_started
    # path.  Identity-bearing events are still checked against the alias set.
    if not window_opened:
        out = []
        for e in events:
            if _is_human_authority(e) and _identity_less(e):
                out.append(e)
                continue
            d = e.get("data") or {}
            if d.get("issue_key") is not None or d.get("issue_id") is not None:
                if _identity_matches(d):
                    out.append(e)
            else:
                out.append(e)  # no identity, no boundary — keep

    return out


def events_with(events: list[dict], action: str) -> list[dict]:
    return [e for e in events if e.get("action") == action]


def is_int_count(raw) -> bool:
    """True if raw is a real integer count — not a bool, not a float.

    `int(True)` is 1 and `int(3.9)` is 3, so coercing with `int()` would
    accept `test_count: true` as one collected test. Shared by the writer
    (emit path) and G14 (judgment path) so one payload is never refused
    on the way in and accepted on the way out.
    """
    return isinstance(raw, int) and not isinstance(raw, bool)


def has(events: list[dict], action: str) -> bool:
    return bool(events_with(events, action))


def seqs(events: list[dict], action: str | None = None) -> list[int]:
    out = []
    for e in events if action is None else events_with(events, action):
        s = e.get("seq")
        if isinstance(s, int):
            out.append(s)
    return out


# ── fixtures ─────────────────────────────────────────────────────────────────


def ev(action: str, seq: int = 0, actor: str = "dev", phase: str = "P2",
       **data) -> dict:
    """Build a well-formed event for self-tests.

    `seq` defaults to 0 and is fixed up by `build`, so a fixture lists events
    in order and does not have to count.
    """
    return {"seq": seq, "phase": phase, "actor": actor, "action": action, "data": data}


def build(events: list[dict]) -> list[dict]:
    out = []
    for i, e in enumerate(events, 1):
        e = dict(e)
        e.setdefault("ts", f"2026-01-01T00:00:{i:02d}Z")
        e["seq"] = i
        out.append(e)
    return out


# ── CLI contract ─────────────────────────────────────────────────────────────


def _invoke_check(module, events, workspace, **extra):
    """Call `check` with the shared arguments plus the optional ones it takes.

    Gates agree on `check(events, workspace, issue_key=…)`. A gate may take
    more -- G14 takes `repo_root` so it can find a checkout that is not the
    workspace -- and is given it; a gate that does not is called without it.
    The contract is the shared arguments, not identical arity, and a flag no
    gate reads is still a flag the operator can set without it exploding.
    """
    params = inspect.signature(module.check).parameters
    if not any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        extra = {k: v for k, v in extra.items() if k in params}
    return module.check(events, workspace, **extra)


def run_cli(module, argv: list[str] | None = None) -> int:
    gid = getattr(module, "GATE_ID", "?")

    p = argparse.ArgumentParser(prog=f"gates/{gid}")
    p.add_argument("--workspace", help="task working directory")
    p.add_argument("--issue", help="issue key for this run (or set QUANT_ISSUE_KEY)")
    p.add_argument("--trace", help="explicit trace path (otherwise <workspace>/task/…)")
    p.add_argument("--repo-root",
                   help="the checkout the change was made in, when it is not "
                        "the workspace (read by the gates that resolve files)")
    p.add_argument("--json", action="store_true", help="machine-readable result")
    p.add_argument("--self-test", action="store_true", help="run the built-in fixtures")
    a = p.parse_args(argv)

    if a.self_test:
        return _run_self_test(module)

    if not a.workspace and not a.trace:
        print(f"{gid}: need --workspace or --trace", file=sys.stderr)
        return 2

    issue_key = a.issue or os.environ.get("QUANT_ISSUE_KEY") or None

    try:
        events = read_events(a.workspace, a.trace)
    except Exception as exc:  # noqa: BLE001 - a gate must report, not crash
        print(f"{gid}: cannot read trace: {exc}", file=sys.stderr)
        return 2

    try:
        result = _invoke_check(module, events, a.workspace,
                               issue_key=issue_key, repo_root=a.repo_root)
    except Exception as exc:  # noqa: BLE001
        print(f"{gid}: check raised {exc!r}", file=sys.stderr)
        return 2

    # A failure that names nobody is a parked run. Carry the target on the
    # result so a runner can act without re-deriving it from prose. Assign
    # rather than setdefault: an off-enum override must not leak through.
    result.detail["bounce_to"] = resolve_bounce(module, result)

    # The human escape hatch, in `_lib.apply_bypass` where G15 and verdict
    # see the same rule. `passed` stays what the gate decided.
    payload = apply_bypass(result.to_json(), events, gid)
    bypass = payload.get("bypassed")

    if a.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        if bypass:
            print(f"BYPASS {gid} {module.GATE_NAME}: {result.evidence}")
            print(f"     gate said: fail — bypassed by {bypass.get('by') or bypass.get('set_by')}")
            print(f"     reason: {bypass.get('reason')}")
            print(f"     evidence: {bypass.get('evidence')}")
            print(f"     expires_at: {bypass.get('expires_at')}")
        else:
            mark = "ok  " if result.passed else "FAIL"
            print(f"{mark} {gid} {module.GATE_NAME}: {result.evidence}")
            if not result.passed and result.hint:
                print(f"     hint: {result.hint}")
            if not result.passed:
                print(f"     bounce_to: {result.detail['bounce_to']}")
    return 0 if payload["effective"] == "pass" else 1


def _run_self_test(module) -> int:
    cases: list[Case] = getattr(module, "self_test", lambda: [])()
    if not cases:
        print(f"{module.GATE_ID}: no self-test fixtures", file=sys.stderr)
        return 2

    failed = 0
    for case in cases:
        events = build(case.events)
        fn = case.check_fn or module.check
        try:
            result = fn(events, case.workspace)
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {module.GATE_ID} [{case.label}] raised {exc!r}")
            failed += 1
            continue
        if not isinstance(result, GateResult):
            print(f"FAIL {module.GATE_ID} [{case.label}] returned {type(result).__name__}")
            failed += 1
            continue
        ok = result.passed == case.expect_pass
        if ok:
            print(f"ok   {module.GATE_ID} [{case.label}] -> {result.passed}")
        else:
            failed += 1
            print(f"FAIL {module.GATE_ID} [{case.label}] "
                  f"expected {case.expect_pass} got {result.passed}"
                  f"  evidence={result.evidence!r}")
    return 1 if failed else 0


# ── package walking (G11 uses this) ──────────────────────────────────────────


def iter_gate_modules():
    """Yield every gate module in this package, in name order."""
    for info in sorted(pkgutil.iter_modules([str(GATE_DIR)]), key=lambda i: i.name):
        name = info.name
        if not name.startswith("g") or name == "gates":
            continue
        if not (name[1:2].isdigit() or name.startswith("g0")):
            continue
        yield importlib.import_module(f"gates.{name}")


def iter_all_modules():
    for info in sorted(pkgutil.iter_modules([str(GATE_DIR)]), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        yield importlib.import_module(f"gates.{info.name}")


# ── assembled prompts (G11/G12 inspect what the agent actually reads) ────────


def _sync_agents():
    """The rollout script, loaded from its path (it has a hyphen in the name).

    Both the tier reader and the assembler come from here on purpose: G11/G12
    must inspect the exact prompt sync-agents will push, not a reconstruction
    of it. Two assemblers is how a prefix silently ends up in one and not the
    other.
    """
    script = HARNESS_DIR / "scripts" / "sync-agents.py"
    spec = importlib.util.spec_from_file_location("quant_sync_agents", script)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {script}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def prompt_tiers(agent_dir: Path) -> list[str]:
    """AGENT_PREFIX_TIERS from an agent.yaml, via sync-agents' own reader."""
    mod = _sync_agents()
    meta = mod.parse_template(
        (agent_dir / "agent.yaml").read_text(encoding="utf-8"),
        str(agent_dir / "agent.yaml"),
    )
    mc = meta.get("multica") or {}
    tiers = mc.get("AGENT_PREFIX_TIERS") or []
    return [str(t) for t in tiers]


def gate_mentioned(text: str, gate_id: str, module: str) -> bool:
    """Does the text name this gate at all? One shape set for both readers.

    Three forms, and only three: the id as a whole token (`G9`, never `G1`
    inside `G12`), the dotted module path, and the filesystem path form.
    `G12._invoked` recognises exactly this set and additionally requires a
    command shape -- the two predicates are cut from one definition on purpose,
    because a "mentioned" set wider than the "invoked" set silently swallows
    the prose-claims-it cases G12 exists to catch.
    """
    if re.search(rf"(?<![A-Za-z0-9_]){re.escape(gate_id)}(?![A-Za-z0-9_])", text):
        return True
    dotted = module.replace(".", "/")
    return dotted in text or f"{dotted}.py" in text


def assemble_prompt_owner_layers(agent_dir: Path) -> str:
    """The seat's own layers of the prompt: non-core prefixes + its brief.

    `assemble_prompt` puts `_prefix.core.md` in front of every agent, and that
    file's tail used to list every gate as a copyable `python3 gates/gNN_*.py`
    line. Grading that assembled text asked "does this owner wire its gates?"
    against a document that answered yes for everyone, for every gate -- so
    G11's `_cited` and G12's `_invoked` returned true for all of them and both
    gates were permanently green while nobody wired anything. The tail now
    runs the set as a glob, which answers yes just as loudly.

    The core layer is the runbook for running the whole set. It is not evidence
    that a *seat* wired the gates it owns. What is evidence is the layers that
    belong to that seat: the worker/dev tier prefixes and its own instructions.
    """
    mod = _sync_agents()
    tiers = [t for t in prompt_tiers(agent_dir) if t != "core"]
    return mod.assemble_prompt(agent_dir, tiers)


def owner_gate_claim(agent_dir: Path) -> str:
    """Alias kept for the callers; the judge object is the seat's own layers."""
    return assemble_prompt_owner_layers(agent_dir)


def owner_brief(agent_dir: Path) -> str:
    """The role's own instructions, with no shared prefix.

    `assemble_prompt` is prefixes + this file, and the prefixes are shared by
    every role. G11/G12 grading the assembled result meant the bulk gate list
    in `_prefix.core.md` cited every gate for everybody, and every owner read
    as wired. What those two gates own is what *this* role says about the
    gates -- which is this file and nothing else.
    """
    p = agent_dir / "instructions.md"
    if not p.is_file():
        return ""
    return p.read_text(encoding="utf-8")


def assemble_prompt(agent_dir: Path) -> str:
    """Prefixes in declared order, then the agent's own prompt.

    Delegates to sync-agents' own assembler so the prompt G11/G12 grade is
    byte-for-byte the one that reaches Multica.
    """
    mod = _sync_agents()
    meta = mod.parse_template(
        (agent_dir / "agent.yaml").read_text(encoding="utf-8"),
        str(agent_dir / "agent.yaml"),
    )
    tiers = [str(t) for t in (meta.get("multica") or {}).get("AGENT_PREFIX_TIERS") or []]
    return mod.assemble_prompt(agent_dir, tiers)


def iter_agent_dirs() -> list[Path]:
    root = HARNESS_DIR / "agents"
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "agent.yaml").is_file())
