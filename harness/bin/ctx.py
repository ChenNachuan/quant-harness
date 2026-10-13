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


def write_doc(key: str, doc: dict) -> None:
    doc.setdefault("issue", {})["updated_at"] = now_iso()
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
