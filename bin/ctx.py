#!/usr/bin/env python3
"""Issue-context memory for the quant platform harness.

One JSON file per issue. Every write goes through this program, is validated
against harness/schemas/issue-context.schema.json, and is applied atomically
under a per-issue flock. The model never hand-edits these files.

Invoked as `bin/ctx` (a bash trampoline that runs this under `python3 -I` so
std library imports cannot be shadowed by a planted module in the caller's
working directory).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

# Fallback location when neither QUANT_CONTEXT_DIR nor the assembled
# quant-context.env points anywhere. daemon-harness.sh writes the real path.
DEFAULT_CONTEXT_DIR = Path.home() / "multica-issue-context"

# actions and agent states are fixed vocabularies; keep in sync with the schema.
ACTIONS = (
    "created",
    "routed",
    "delegated",
    "started",
    "updated",
    "completed",
    "blocked",
    "escalated",
)
STATES = ("idle", "in_progress", "blocked", "done")

# ── volume caps ──────────────────────────────────────────────────────────────
# A context file that grows with the issue is the same failure mode as a
# comment history that grows with the issue: every agent pays to re-read the
# whole thing on every wake. The whole point of this file is to be a bounded
# distillate, so the bound is structural, not aspirational.
#
#   structured        in-place overwrite, never appends history
#   summary           fixed length per slot, overwritten not appended
#   recent_comments   rolling N, each truncated
#
# total ceiling is therefore constant in the number of comments and the age of
# the issue. If a value blows past its cap it is truncated at write time, and
# `stale` is raised only when a truncation actually lost content.
MAX_RECENT_COMMENTS = 8        # kept per issue
MAX_RECENT_HUMAN = 5           # human-authored ones, kept longer
MAX_RECENT_CHARS = 500         # per comment body
MAX_SUMMARY_CHARS = 80         # per per-agent summary slot
MAX_GLOBAL_SUMMARY_CHARS = 100
MAX_NOTES_PER_AGENT = 10       # rolling, oldest dropped
MAX_NOTE_CHARS = 400

# The two lists `enforce_caps` used to skip entirely. A ceiling that exists in
# only one place is not a ceiling -- `ctx validate` is the only check on a
# hand-edited context, and it reads the schema, not this file -- so these three
# are mirrored into schemas/issue-context.schema.json and verified to match.
MAX_LOG_ENTRIES = 50           # rolling, oldest dropped
MAX_LOG_SUMMARY_CHARS = 200    # per log entry
MAX_HUMAN_DECISIONS = 5        # rolling, oldest dropped
MAX_HUMAN_DECISION_CHARS = 500

# The one place a timestamp shape is written. The schema carries the same
# pattern; `format: date-time` is an annotation this validator does not read.
TS_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$"

def roll_recent(rows: list) -> list:
    """The recent window: at most MAX_RECENT_COMMENTS rows, humans kept longer.

    One rule, one implementation. `_recent_into` used `humans[-5:] +
    agents[-3:]`, which reserved five slots for humans whether or not any
    human had spoken -- an all-agent conversation kept 3 of 8 and the other
    five sat empty. `enforce_caps` used `rows[-8:]`, which let a crowd of
    human rows fill all eight. Both were in this file, and neither is the
    documented "≤ 8 rows, human rows kept longer".

    Humans take their slots first (up to MAX_RECENT_HUMAN); whatever is left
    goes to agents. The window is never over the ceiling and never throws
    away a slot a human did not use.
    """
    humans = [r for r in rows if isinstance(r, dict) and r.get("human")]
    agents = [r for r in rows if not (isinstance(r, dict) and r.get("human"))]
    kept_humans = humans[-MAX_RECENT_HUMAN:]
    slots_left = MAX_RECENT_COMMENTS - len(kept_humans)
    kept = kept_humans + agents[-slots_left:] if slots_left > 0 else kept_humans
    kept.sort(key=lambda r: (r.get("at") if isinstance(r, dict) else "") or "")
    return kept


AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]*$")
ISSUE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


class CtxError(Exception):
    """A user-facing failure. Printed to stderr, exit code 2."""


# ── schema validation ────────────────────────────────────────────────────────
# A deliberate subset of JSON Schema draft-07: enough to reject unknown fields
# and type drift, small enough that the validator is auditable. We do not pull
# in jsonschema because the daemon image has no third-party Python packages.


def _type_ok(value: Any, types: list[str]) -> bool:
    for t in types:
        if t == "object" and isinstance(value, dict):
            return True
        if t == "array" and isinstance(value, list):
            return True
        if t == "string" and isinstance(value, str):
            return True
        if t == "integer" and isinstance(value, int) and not isinstance(value, bool):
            return True
        if t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        if t == "boolean" and isinstance(value, bool):
            return True
        if t == "null" and value is None:
            return True
    return False


def _validate(value: Any, schema: dict, path: str, errors: list[str]) -> None:
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}, got {value!r}")
        return

    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']!r}")
        return

    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not _type_ok(value, types):
            errors.append(f"{path}: expected {'|'.join(types)}, got {type(value).__name__}")
            return

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: string shorter than {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: string longer than {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: {value!r} does not match {schema['pattern']!r}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: needs at least {schema['minItems']} items")
        # `minItems` was here and `maxItems` was not, which meant the schema
        # could not express a ceiling at all. The writer truncated; the only
        # check on a hand-edited file could not refuse. Same shape, other end.
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(
                f"{path}: more than {schema['maxItems']} items (got {len(value)})"
            )
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for i, item in enumerate(value):
                _validate(item, item_schema, f"{path}[{i}]", errors)

    if isinstance(value, dict):
        if "propertyNames" in schema:
            for name in value:
                _validate(name, schema["propertyNames"], f"{path}.<{name}>", errors)

        for req in schema.get("required", []):
            if req not in value:
                errors.append(f"{path}: missing required field {req!r}")

        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)

        for key, item in value.items():
            if key in props:
                _validate(item, props[key], f"{path}.{key}", errors)
            elif extra is False:
                errors.append(f"{path}: unknown field {key!r}")
            elif isinstance(extra, dict):
                _validate(item, extra, f"{path}.{key}", errors)


def load_schema() -> dict:
    """Read the schema that ships beside the assembled bin/."""
    candidates = [
        Path(__file__).resolve().parent.parent / "schemas" / "issue-context.schema.json",
        Path(os.environ.get("QUANT_SCHEMA", "")) if os.environ.get("QUANT_SCHEMA") else None,
    ]
    for cand in candidates:
        if cand and cand.is_file():
            return json.loads(cand.read_text(encoding="utf-8"))
    raise CtxError("issue-context.schema.json not found next to bin/")


def validate_doc(doc: Any) -> None:
    schema = load_schema()
    errors: list[str] = []
    _validate(doc, schema, "$", errors)
    if errors:
        raise CtxError("context failed validation:\n  " + "\n  ".join(errors))


# ── paths, locking, atomic write ─────────────────────────────────────────────


def context_dir() -> Path:
    """Resolve the directory holding issue context files.

    Order: $QUANT_CONTEXT_DIR, then quant-context.env next to bin/ (written by
    daemon-harness.sh at assembly time), then the per-user fallback.
    """
    env = os.environ.get("QUANT_CONTEXT_DIR")
    if env:
        return Path(env).expanduser()

    envfile = Path(__file__).resolve().parent.parent / "quant-context.env"
    if envfile.is_file():
        for line in envfile.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == "QUANT_CONTEXT_DIR":
                return Path(v.strip().strip("'\"")).expanduser()

    return DEFAULT_CONTEXT_DIR


def index_path() -> Path:
    return context_dir() / "index.json"


def lock_path_for(key: str) -> Path:
    d = context_dir() / ".locks"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{key}.lock"


def file_for(key: str) -> Path:
    return context_dir() / f"{key}.json"


class IssueLock:
    """Per-issue flock. ctx writes are rare and short; blocking is fine."""

    def __init__(self, key: str) -> None:
        self.path = lock_path_for(key)
        self._fh = None

    def __enter__(self) -> "IssueLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(self.path, "a+", encoding="utf-8")
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None


def atomic_write(path: Path, text: str) -> None:
    """Write via a same-directory temp file + rename, so readers never see a
    torn file. Renaming within one directory is atomic on POSIX."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def read_doc(key: str) -> dict:
    path = file_for(key)
    if not path.is_file():
        raise CtxError(f"no context for issue {key!r} (expected {path}); run `ctx init` first")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise CtxError(f"{path} is not valid JSON: {exc}") from exc
    return doc


def enforce_caps(doc: dict) -> dict:
    """Truncate and roll every growing list to its ceiling. In place.

    Called on every write, so the bound cannot be forgotten. A truncation that
    actually lost content raises `stale` so the reader knows the distillate is
    not complete — silently cutting history is exactly the failure this file
    exists to prevent.
    """
    lost = False

    for section in ("summary", "recent_comments"):
        blk = doc.get(section)
        if not isinstance(blk, dict):
            continue
        if section == "summary":
            g = str(blk.get("global") or "")
            if len(g) > MAX_GLOBAL_SUMMARY_CHARS:
                blk["global"] = g[:MAX_GLOBAL_SUMMARY_CHARS]
                lost = True
            per = blk.get("per_agent")
            if isinstance(per, dict):
                for name, text in list(per.items()):
                    s = str(text or "")
                    if len(s) > MAX_SUMMARY_CHARS:
                        per[name] = s[:MAX_SUMMARY_CHARS]
                        lost = True
        else:
            rows = blk.get("comments")
            if isinstance(rows, list):
                rolled = roll_recent(rows)
                if len(rolled) < len(rows):
                    blk["comments"] = rolled
                    lost = True

    recent = doc.get("recent_comments")
    if isinstance(recent, dict):
        rows = recent.get("comments")
        if isinstance(rows, list):
            kept = []
            for r in rows:
                if not isinstance(r, dict):
                    continue
                body = str(r.get("content") or r.get("text") or "")
                if len(body) > MAX_RECENT_CHARS:
                    r = dict(r)
                    r["content"] = body[:MAX_RECENT_CHARS]
                    lost = True
                kept.append(r)
            recent["comments"] = kept

    agents = doc.get("agents")
    if isinstance(agents, dict):
        for sec in agents.values():
            if not isinstance(sec, dict):
                continue
            notes = sec.get("notes")
            if isinstance(notes, list) and len(notes) > MAX_NOTES_PER_AGENT:
                sec["notes"] = notes[-MAX_NOTES_PER_AGENT:]
                lost = True
            for n in sec.get("notes") or []:
                if isinstance(n, dict):
                    t = str(n.get("text") or "")
                    if len(t) > MAX_NOTE_CHARS:
                        n["text"] = t[:MAX_NOTE_CHARS]
                        lost = True

    # The two lists this function used to skip. `log` was append-only with no
    # ceiling at all -- post-comment writes one entry per comment -- so the
    # "total ceiling is constant" claim above was false for it. `human_decisions`
    # was rolled in the one command that appends it and nowhere else, so a
    # hand-edited document carried the unbounded version past every check.
    log = doc.get("log")
    if isinstance(log, list) and len(log) > MAX_LOG_ENTRIES:
        doc["log"] = log[-MAX_LOG_ENTRIES:]
        lost = True
    for e in (doc.get("log") or []):
        if isinstance(e, dict):
            sm = str(e.get("summary") or "")
            if len(sm) > MAX_LOG_SUMMARY_CHARS:
                e["summary"] = sm[:MAX_LOG_SUMMARY_CHARS]
                lost = True

    sm = doc.get("summary")
    if isinstance(sm, dict):
        hist = sm.get("human_decisions")
        if isinstance(hist, list) and len(hist) > MAX_HUMAN_DECISIONS:
            sm["human_decisions"] = hist[-MAX_HUMAN_DECISIONS:]
            lost = True
        for n in sm.get("human_decisions") or []:
            if isinstance(n, dict):
                t = str(n.get("text") or "")
                if len(t) > MAX_HUMAN_DECISION_CHARS:
                    n["text"] = t[:MAX_HUMAN_DECISION_CHARS]
                    lost = True

    if lost:
        doc.setdefault("summary", {})["stale"] = True
    return doc


def write_doc(key: str, doc: dict) -> None:
    doc.setdefault("issue", {})["updated_at"] = now_iso()
    enforce_caps(doc)
    validate_doc(doc)
    atomic_write(file_for(key), json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def load_index() -> dict[str, str]:
    p = index_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def save_index(index: dict[str, str]) -> None:
    atomic_write(index_path(), json.dumps(index, indent=2, ensure_ascii=False) + "\n")


def resolve_key(ref: str) -> str:
    """Accept either an issue key (DEV-1) or a Multica issue UUID."""
    ref = ref.strip()
    if not ref:
        raise CtxError("empty issue reference")

    index = load_index()
    if ref in index:
        return index[ref]
    if file_for(ref).is_file():
        return ref

    # Fall back to a scan: the file name is the key, the body carries both.
    dirp = context_dir()
    if dirp.is_dir():
        for cand in sorted(dirp.glob("*.json")):
            if cand.name == "index.json":
                continue
            try:
                doc = json.loads(cand.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            issue = doc.get("issue") or {}
            if issue.get("key") == ref or issue.get("id") == ref:
                return cand.stem

    raise CtxError(f"unknown issue {ref!r}; run `ctx init` first")


def task_id() -> str | None:
    return os.environ.get("MULTICA_TASK_ID") or os.environ.get("QUANT_TASK_ID") or None


# ── commands ─────────────────────────────────────────────────────────────────


def cmd_init(args: argparse.Namespace) -> int:
    key = args.key
    if not ISSUE_KEY_RE.match(key):
        raise CtxError(f"issue key {key!r} must match {ISSUE_KEY_RE.pattern}")

    with IssueLock(key):
        path = file_for(key)
        if path.exists() and not args.force:
            raise CtxError(f"{path} already exists; use --force to reinitialise")

        ts = now_iso()
        doc = {
            "version": SCHEMA_VERSION,
            "issue": {
                "key": key,
                "id": args.id,
                "title": args.title or "",
                "created_at": ts,
                "updated_at": ts,
            },
            "shared": {
                "goal": args.goal or "",
                "acceptance": [],
                "constraints": [],
                "decisions": [],
                "artifacts": [],
            },
            "agents": {},
            "log": [
                {
                    "at": ts,
                    "agent": args.agent,
                    "action": "created",
                    "comment": None,
                    "task_id": task_id(),
                    "summary": f"context initialised for {key}",
                }
            ],
        }
        write_doc(key, doc)

        index = load_index()
        index[args.id] = key
        save_index(index)

    print(path)
    return 0


def cmd_get(args: argparse.Namespace) -> int:
    key = resolve_key(args.key)
    doc = read_doc(key)

    section = args.section
    if not section:
        out: Any = doc
    elif section == "shared":
        out = doc["shared"]
    elif section == "log":
        out = doc["log"]
    elif section == "agents":
        out = doc["agents"]
    elif section.startswith("agents."):
        name = section.split(".", 1)[1]
        if name not in doc["agents"]:
            raise CtxError(f"agent {name!r} has no section on {key}")
        out = doc["agents"][name]
    elif section == "issue":
        out = doc["issue"]
    else:
        raise CtxError(f"unknown section {section!r}")

    if args.json or section:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        # Human default: a short digest rather than the whole document.
        issue = doc["issue"]
        shared = doc["shared"]
        print(f"{issue['key']}  {issue['title']}")
        print(f"  goal: {shared['goal'] or '(unset)'}")
        print(f"  acceptance: {len(shared['acceptance'])}  constraints: {len(shared['constraints'])}")
        print(f"  decisions: {len(shared['decisions'])}  artifacts: {len(shared['artifacts'])}")
        print(f"  agents: {', '.join(sorted(doc['agents'])) or '(none)'}")
        print(f"  log entries: {len(doc['log'])}")
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    key = resolve_key(args.key)
    with IssueLock(key):
        doc = read_doc(key)
        field = args.field
        if field not in ("goal", "acceptance", "constraints"):
            raise CtxError("--key must be one of goal|acceptance|constraints")

        if field == "goal":
            doc["shared"]["goal"] = args.value
        elif field == "acceptance":
            if args.remove:
                doc["shared"]["acceptance"] = [
                    x for x in doc["shared"]["acceptance"] if x != args.value
                ]
            else:
                doc["shared"]["acceptance"].append(args.value)
        else:
            if args.remove:
                doc["shared"]["constraints"] = [
                    x for x in doc["shared"]["constraints"] if x != args.value
                ]
            else:
                doc["shared"]["constraints"].append(args.value)
        write_doc(key, doc)
    return 0


def _ensure_agent(doc: dict, name: str, role: str | None) -> dict:
    if not AGENT_NAME_RE.match(name):
        raise CtxError(f"agent name {name!r} must match {AGENT_NAME_RE.pattern}")
    agents = doc.setdefault("agents", {})
    if name not in agents:
        agents[name] = {"role": role or name, "state": "idle", "notes": []}
    elif role:
        agents[name]["role"] = role
    return agents[name]


def cmd_note(args: argparse.Namespace) -> int:
    key = resolve_key(args.key)
    with IssueLock(key):
        doc = read_doc(key)
        agent = _ensure_agent(doc, args.agent, args.role)
        agent["notes"].append(
            {
                "at": now_iso(),
                "comment": args.comment,
                "text": args.text,
            }
        )
        write_doc(key, doc)
    return 0


def cmd_decision(args: argparse.Namespace) -> int:
    key = resolve_key(args.key)
    with IssueLock(key):
        doc = read_doc(key)
        doc["shared"]["decisions"].append(
            {
                "at": now_iso(),
                "by": args.by,
                "comment": args.comment,
                "decision": args.decision,
            }
        )
        write_doc(key, doc)
    return 0


def cmd_artifact(args: argparse.Namespace) -> int:
    key = resolve_key(args.key)
    with IssueLock(key):
        doc = read_doc(key)
        doc["shared"]["artifacts"].append(
            {
                "at": now_iso(),
                "path": args.path,
                "by": args.by,
                "comment": args.comment,
            }
        )
        write_doc(key, doc)
    return 0


def cmd_state(args: argparse.Namespace) -> int:
    key = resolve_key(args.key)
    if args.state not in STATES:
        raise CtxError(f"state must be one of {'|'.join(STATES)}")
    with IssueLock(key):
        doc = read_doc(key)
        agent = _ensure_agent(doc, args.agent, args.role)
        agent["state"] = args.state
        write_doc(key, doc)
    return 0


def cmd_log(args: argparse.Namespace) -> int:
    key = resolve_key(args.key)
    if args.action not in ACTIONS:
        raise CtxError(f"action must be one of {'|'.join(ACTIONS)}")
    with IssueLock(key):
        doc = read_doc(key)
        _ensure_agent(doc, args.agent, args.role)
        doc["log"].append(
            {
                "at": now_iso(),
                "agent": args.agent,
                "action": args.action,
                "comment": args.comment,
                "task_id": args.task or task_id(),
                "summary": args.summary,
            }
        )
        write_doc(key, doc)
    return 0


# Files the tools keep in the context directory that are not issue contexts.
# validate() must not treat them as documents to schema-check.
RESERVED_CONTEXT_FILES = {"index.json", "roster.json"}


def cmd_validate(args: argparse.Namespace) -> int:
    if args.key:
        keys = [resolve_key(args.key)]
    else:
        dirp = context_dir()
        if not dirp.is_dir():
            print(f"no context dir at {dirp}")
            return 0
        keys = sorted(
            p.stem
            for p in dirp.glob("*.json")
            if p.name not in RESERVED_CONTEXT_FILES and not p.name.startswith(".")
        )

    failed = 0
    for key in keys:
        try:
            validate_doc(read_doc(key))
            print(f"ok   {key}")
        except CtxError as exc:
            failed += 1
            print(f"FAIL {key}\n  {exc}", file=sys.stderr)
    return 1 if failed else 0


def cmd_has_log(args: argparse.Namespace) -> int:
    """Exit 0 when this task run already left a trace in the issue log.

    Used by hooks/require-context.sh so 'did this run do any work' is a fact
    the log records, not something the model asserts.
    """
    key = resolve_key(args.key)
    doc = read_doc(key)
    tid = args.task or task_id()
    if not tid:
        raise CtxError("no task id (set MULTICA_TASK_ID or pass --task)")

    for entry in doc.get("log", []):
        if entry.get("task_id") == tid:
            if args.agent and entry.get("agent") != args.agent:
                continue
            return 0
    return 1


def cmd_path(args: argparse.Namespace) -> int:
    print(file_for(resolve_key(args.key)))
    return 0


def cmd_dir(_args: argparse.Namespace) -> int:
    print(context_dir())
    return 0


# ── argparse wiring ──────────────────────────────────────────────────────────


def cmd_distill(args: argparse.Namespace) -> int:
    """Derive `structured` from the trace and issue metadata. Zero LLM.

    Facts a machine can read should never be typed by an agent. Doing so is
    both wasted effort and a second source of truth that will disagree with
    the trace the gates actually use.
    """
    key = resolve_key(args.key)
    # Read-modify-write under the lock, like every other writer. `atomic_write`
    # prevents a torn file; it does not prevent a lost update -- two writers
    # reading before either saves is how a `ctx log` entry vanished under a
    # concurrent `distill`.
    with IssueLock(key):
        return _distill_into(key, args)


def _trace_files(trace):
    """Every trace file behind a `--trace` argument, whatever the layout.

    A workspace used to hold one `.multica/task/execution_trace.jsonl`. It now holds
    one file per issue under `.multica/task/execution_traces/`. Accept the old file,
    any single file, or the directory that holds them -- and when the old
    path is named but is no longer where the writer puts anything, look in
    the directory beside it rather than return no facts at all. "Read the
    trace the gates use" has to keep meaning that while the writer changes
    shape underneath it.
    """
    if trace is None:
        return []
    if trace.is_file():
        out = [trace]
        sub = trace.parent / "execution_traces"
        if trace.name == "execution_trace.jsonl" and sub.is_dir():
            out += sorted(sub.glob("*.jsonl"))
        return out
    if not trace.is_dir():
        if not trace.name:
            return []
        trace = trace.parent
        if not trace.is_dir():
            return []
    out = sorted(trace.glob("*.jsonl"))
    sub = trace / "execution_traces"
    if sub.is_dir():
        out += sorted(sub.glob("*.jsonl"))
    return out


def _read_distill_events(key: str, trace: Path | None) -> list[dict]:
    if trace is None:
        return []
    root = str(Path(__file__).resolve().parent.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from gates import _lib as gates_lib

    resolved = trace.expanduser().resolve()
    ws: Path | None = None
    if resolved.name == "execution_trace.jsonl" and resolved.parent.name == "task" and resolved.parent.parent.name == ".multica":
        ws = resolved.parent.parent.parent
    elif resolved.is_dir() and resolved.name == "task" and resolved.parent.name == ".multica":
        ws = resolved.parent.parent
    elif resolved.is_dir() and resolved.name == "execution_traces" and resolved.parent.name == "task" and resolved.parent.parent.name == ".multica":
        ws = resolved.parent.parent.parent
    elif resolved.is_dir() and (resolved / ".multica" / "task").is_dir():
        ws = resolved
    if ws is not None:
        scoped = gates_lib.read_events(ws, issue_key=key)
        if scoped:
            return scoped
        # Legacy single-issue / test fixtures may pass a key that differs from
        # the trace's issue_key (e.g. verify.sh: DEV-3 distilling from K.jsonl).
        # Only fall back when the workspace holds at most one per-issue file.
        per_dir = ws / ".multica" / "task" / "execution_traces"
        per_files = list(per_dir.glob("*.jsonl")) if per_dir.is_dir() else []
        if len(per_files) <= 1:
            return gates_lib.read_events(ws)
        return []

    groups: list[list[dict]] = []
    for src in _trace_files(trace):
        group: list[dict] = []
        for line in src.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                group.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        if group:
            groups.append(group)
    return gates_lib._merge_and_order(*groups)


def _distill_into(key: str, args: argparse.Namespace) -> int:
    doc = read_doc(key)

    events = _read_distill_events(key, Path(args.trace) if args.trace else None)

    meta: dict = {}
    if args.metadata:
        try:
            raw = json.loads(Path(args.metadata).read_text(encoding="utf-8"))
            meta = raw if isinstance(raw, dict) else {}
        except (OSError, json.JSONDecodeError) as exc:
            raise CtxError(f"cannot read metadata file: {exc}") from exc

    def last(action: str) -> dict:
        for e in reversed(events):
            if e.get("action") == action:
                return e.get("data") or {}
        return {}

    structured: dict = {
        "event_count": len(events),
        "actions_seen": sorted({e.get("action") for e in events if e.get("action")}),
    }
    pr = last("pr_created")
    if pr:
        structured["mr_url"] = pr.get("url")
        structured["mr_target_branch"] = pr.get("target_branch")
    merged = last("pr_merged")
    if merged:
        structured["merge_commit_sha"] = merged.get("merge_commit_sha")
    tf = last("plan_finalized")
    if tf:
        structured["delivery_mode"] = tf.get("delivery_mode")
        structured["iteration_count"] = tf.get("iteration_count")
    tr = last("test_run")
    if tr:
        structured["last_test"] = {
            "cmd": tr.get("cmd"),
            "exit_code": tr.get("exit_code"),
            "failed_count": tr.get("failed_count"),
        }
    rounds = [e.get("data", {}).get("round") for e in events
              if e.get("action") == "iteration_completed"]
    rounds = [r for r in rounds if isinstance(r, int)]
    if rounds:
        structured["iteration_rounds"] = max(rounds)
    seqs = [e.get("seq") for e in events if isinstance(e.get("seq"), int)]
    if seqs:
        structured["last_seq"] = max(seqs)

    # Metadata wins for issue-level facts it already owns. Overwrite in place;
    # this layer never accumulates history.
    for k in ("task_type", "pr_url", "merge_commit_sha", "delivery_mode",
              "mr_iteration_plan", "mr_entries"):
        if k in meta and meta[k] not in (None, ""):
            structured[k] = meta[k]

    doc["structured"] = structured
    write_doc(key, doc)
    print(json.dumps(structured, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_summary(args: argparse.Namespace) -> int:
    """Write one summary slot. Facts are `distill`; this is judgement."""
    key = resolve_key(args.key)
    with IssueLock(key):
        return _summary_into(key, args)


def _summary_into(key: str, args: argparse.Namespace) -> int:
    doc = read_doc(key)
    block = doc.setdefault("summary", {})

    if args.global_text is not None:
        block["global"] = args.global_text
    if args.agent:
        if args.text is None:
            raise CtxError("--agent needs --text")
        # Same rule the schema states for the slot name. A malformed key used
        # to be written, validate cleanly, and then be invisible to G17 (which
        # looks up `summary.per_agent[actor]`) -- the agent wrote judgement and
        # the gate reported it missing.
        if not AGENT_NAME_RE.match(args.agent):
            raise CtxError(f"--agent {args.agent!r} must match {AGENT_NAME_RE.pattern}")
        block.setdefault("per_agent", {})[args.agent] = args.text
    if args.human_decision is not None:
        entry: dict[str, Any] = {"at": now_iso(), "text": args.human_decision}
        if args.comment:
            entry["comment"] = args.comment
        # `enforce_caps` bounds `global` and `per_agent`; this list was the one
        # value appended with no cap at all, and `cmd_brief` renders every
        # entry. Keep the most recent, the same window `recent_comments` uses.
        hist = block.setdefault("human_decisions", [])
        hist.append(entry)
        del hist[:-MAX_RECENT_HUMAN]

    write_doc(key, doc)
    return 0


def cmd_recent(args: argparse.Namespace) -> int:
    """Record a comment into the bounded window, not the full history."""
    key = resolve_key(args.key)
    with IssueLock(key):
        return _recent_into(key, args)


def _recent_into(key: str, args: argparse.Namespace) -> int:
    doc = read_doc(key)
    block = doc.setdefault("recent_comments", {})
    rows = block.setdefault("comments", [])
    rows.append({
        "at": now_iso(),
        "author": args.author,
        "human": bool(args.human),
        "comment": args.comment,
        "content": args.text,
    })
    # The same roll enforce_caps applies. One rule, one implementation.
    block["comments"] = roll_recent(rows)
    write_doc(key, doc)
    return 0


def cmd_brief(args: argparse.Namespace) -> int:
    """The condensed view a wake should read instead of the comment history.

    This is the cost lever. A wake that reads this reads a few kilobytes; one
    that reads `issue comment list` reads the whole stream, and a long issue
    makes that the dominant line on the bill.
    """
    key = resolve_key(args.key)
    doc = read_doc(key)
    s = doc.get("structured") or {}
    sm = doc.get("summary") or {}
    out = {
        "issue": {k: (doc.get("issue") or {}).get(k) for k in ("key", "title")},
        "structured": s,
        "summary": {
            "global": sm.get("global"),
            "per_agent": sm.get("per_agent") or {},
            "human_decisions": sm.get("human_decisions") or [],
            "stale": bool(sm.get("stale")),
        },
        "recent": [
            {"at": r.get("at"), "author": r.get("author"), "content": r.get("content")}
            for r in (doc.get("recent_comments") or {}).get("comments") or []
        ],
        "agents": {
            name: {"state": (sec or {}).get("state"), "notes": len((sec or {}).get("notes") or [])}
            for name, sec in (doc.get("agents") or {}).items()
        },
    }
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"# {out['issue'].get('key')} {out['issue'].get('title') or ''}".rstrip())
        if sm.get("global"):
            print(f"\n{sm['global']}")
        if s:
            print("\n## structured")
            for k, v in s.items():
                print(f"  {k}: {v}")
        if sm.get("per_agent"):
            print("\n## per agent")
            for name, text in sm["per_agent"].items():
                print(f"  {name}: {text}")
        if sm.get("human_decisions"):
            print("\n## human decisions")
            for d in sm["human_decisions"]:
                print(f"  - {d.get('text')}")
        if out["recent"]:
            print("\n## recent")
            for r in out["recent"]:
                print(f"  [{r['author']}] {r['content']}")
        if sm.get("stale"):
            print("\n(stale: a cap truncated content — read the raw comments)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ctx", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_key(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("key", help="issue key (DEV-1) or Multica issue UUID")

    def add_comment(sp: argparse.ArgumentParser) -> None:
        sp.add_argument(
            "--comment",
            default=None,
            help="Multica comment UUID this entry came from (nullable)",
        )

    def add_agent(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--agent", required=True, help="agent name")
        sp.add_argument("--role", default=None, help="role override for a new section")

    sp = sub.add_parser("init", help="create the context file for an issue")
    add_key(sp)
    sp.add_argument("--id", required=True, help="Multica issue UUID")
    sp.add_argument("--title", default="", help="issue title")
    sp.add_argument("--goal", default="", help="initial shared goal")
    sp.add_argument("--agent", default="intake", help="agent performing the init")
    sp.add_argument("--force", action="store_true", help="overwrite an existing file")
    sp.set_defaults(func=cmd_init)

    sp = sub.add_parser("get", help="read an issue context")
    add_key(sp)
    sp.add_argument(
        "--section",
        default=None,
        help="shared | agents | agents.<name> | log | issue (default: digest)",
    )
    sp.add_argument("--json", action="store_true", help="print the full document as JSON")
    sp.set_defaults(func=cmd_get)

    sp = sub.add_parser("set", help="set a shared field")
    add_key(sp)
    sp.add_argument("--key", dest="field", required=True, help="goal|acceptance|constraints")
    sp.add_argument("--value", required=True)
    sp.add_argument("--remove", action="store_true", help="drop this value from a list field")
    sp.set_defaults(func=cmd_set)

    sp = sub.add_parser("note", help="append a note to an agent's own section")
    add_key(sp)
    add_agent(sp)
    sp.add_argument("--text", required=True)
    add_comment(sp)
    sp.set_defaults(func=cmd_note)

    sp = sub.add_parser("decision", help="record a settled decision in shared")
    add_key(sp)
    sp.add_argument("--by", required=True, help="agent that made the call")
    sp.add_argument("--decision", required=True)
    add_comment(sp)
    sp.set_defaults(func=cmd_decision)

    sp = sub.add_parser("artifact", help="record an artifact in shared")
    add_key(sp)
    sp.add_argument("--path", required=True)
    sp.add_argument("--by", required=True)
    add_comment(sp)
    sp.set_defaults(func=cmd_artifact)

    sp = sub.add_parser("state", help="set an agent's state on the issue")
    add_key(sp)
    add_agent(sp)
    sp.add_argument("--state", required=True, help="|".join(STATES))
    sp.set_defaults(func=cmd_state)

    sp = sub.add_parser("log", help="append an audit entry")
    add_key(sp)
    add_agent(sp)
    sp.add_argument("--action", required=True, help="|".join(ACTIONS))
    sp.add_argument("--summary", required=True)
    add_comment(sp)
    sp.add_argument("--task", default=None, help="task id (defaults to MULTICA_TASK_ID)")
    sp.set_defaults(func=cmd_log)

    sp = sub.add_parser("validate", help="validate one or all context files")
    sp.add_argument("key", nargs="?", default=None)
    sp.set_defaults(func=cmd_validate)

    sp = sub.add_parser("has-log", help="exit 0 if this task run left a log entry")
    add_key(sp)
    sp.add_argument("--task", default=None)
    sp.add_argument("--agent", default=None)
    sp.set_defaults(func=cmd_has_log)

    sp = sub.add_parser("path", help="print the context file path for an issue")
    add_key(sp)
    sp.set_defaults(func=cmd_path)

    sp = sub.add_parser("dir", help="print the context directory")
    sp.set_defaults(func=cmd_dir)

    sp = sub.add_parser(
        "distill",
        help="derive the structured facts layer from trace and metadata (no LLM)",
    )
    add_key(sp)
    sp.add_argument("--trace", help="path to execution_trace.jsonl")
    sp.add_argument("--metadata", help="path to a JSON file of issue metadata")
    sp.set_defaults(func=cmd_distill)

    sp = sub.add_parser("summary", help="write a summary slot (judgement, capped)")
    add_key(sp)
    sp.add_argument("--global", dest="global_text", help="the issue as a whole")
    sp.add_argument("--agent", help="whose slot, for --text")
    sp.add_argument("--text", help="that agent's own short summary")
    sp.add_argument("--human-decision", dest="human_decision",
                    help="a human decision or constraint, kept verbatim")
    sp.add_argument("--comment", help="comment id the entry came from")
    sp.set_defaults(func=cmd_summary)

    sp = sub.add_parser("recent", help="record a comment into the bounded window")
    add_key(sp)
    sp.add_argument("--author", required=True)
    sp.add_argument("--text", required=True)
    sp.add_argument("--human", action="store_true", help="a human wrote this")
    sp.add_argument("--comment", help="comment id")
    sp.set_defaults(func=cmd_recent)

    sp = sub.add_parser("brief",
                        help="the condensed view to read instead of the comment history")
    add_key(sp)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_brief)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except CtxError as exc:
        print(f"ctx: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
