#!/usr/bin/env python3
"""The only write path for execution_trace.jsonl.

Every gate in gates/ decides from this file rather than from what an
agent says about its own work. That only holds if the write side is strict, so
four rules are enforced here and nowhere else:

  1. The trace is append-only. A mistake is a new fact (`retry_attempt`), never
     an edited one. Nothing in this module rewrites a line.
  2. `action` is a closed enum. An action the schema does not know is refused
     with exit 2 — the agent cannot invent a fact type.
  3. `data` is validated against ACTION_SCHEMA. An event missing its evidence
     fields is refused with exit 2 — no verdict without evidence.
  4. `seq` and `ts` are assigned here. A caller-supplied `--seq` is ignored, so
     the ordering of events is a property of the file, not of the agent.

The path is pinned to <workspace>/.multica/task/execution_trace.jsonl. There is no
--path flag: a trace that could be written elsewhere is not a trace.

Usage:
  trace_writer.py emit --workspace . --phase P2 --actor dev \\
      --action code_changed --data '{"files":["a.py"],"diff_stat":{"additions":1,"deletions":0}}'
  trace_writer.py test-run --workspace . --phase P3 --actor dev \\
      --cmd "pytest tests/ -q" --exit-code 0 --log-path .multica/task/pytest.log \\
      --test-count 41 --failed-count 0
  trace_writer.py code-compile --workspace . --phase P3 --actor dev \\
      --tool ruff --status ok --exit-code 0
  trace_writer.py classify --cmd "ruff check ."    # → code_compiled
  trace_writer.py read  --workspace . [--json]
  trace_writer.py check --workspace . [--json]
  trace_writer.py actions

exit 0 ok · exit 1 check found problems · exit 2 refused or bad input
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

# Shared predicate with G14: one copy of the integer-count rule, not two.
# `gates/_lib.py` imports `trace_writer` lazily (in `load_writer`), so there
# is no circular import at module level.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from gates._lib import _ctx_alias_map, is_int_count  # noqa: E402

# ── closed enums ─────────────────────────────────────────────────────────────
# Adding an action means adding it here AND to ACTION_SCHEMA. A gate that
# references an action the writer will not emit is an orphan (G11).

ALLOWED_PHASES = ("P0", "P1", "P2", "P3", "P4", "P5", "P6", "P7", "M-1", "K1")

ALLOWED_ACTORS = ("orchestrator", "plan", "dev", "dev-debug", "test", "review",
                  "finalize", "ocr", "human")

#: The one actor that is a person. Three actions are a human decision and
#: nothing else: an agent that can mint a waiver or a production go-ahead can
#: turn any failing gate green, and then the gates are decoration. This is not
#: a convention — `live_bypass` and G18 both decide from this, and
#: `hooks/guard-command.py` is the wall behind it.
HUMAN_ACTOR = "human"

#: Actions only a person may put on the trace.
HUMAN_ONLY_ACTIONS = ("gate_bypass_set", "gate_bypass_cleared", "prod_op_approved")

#: `expires_at` shape. A waiver with no real end date is a permanent hole,
#: which is exactly what the field is there to prevent, so the shape is
#: checked here and not only in `bin/gate-bypass`.
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# action -> required data keys. This table is the evidence contract: an action
# that cannot carry its proof is not worth recording.
ACTION_SCHEMA = {
    # task / context
    "task_started": ["issue_key", "agent", "role"],
    "context_read": ["issue_key"],
    # plan
    "plan_drafted": ["path", "sections", "ac_count"],
    "plan_finalized": ["delivery_mode", "recommended_mode", "total_estimate_min", "iteration_count"],
    "plan_reviewed": ["verdict", "reviewer", "findings_count"],
    # code / test
    "code_changed": ["files", "diff_stat"],
    "code_compiled": ["status", "tool", "exit_code"],
    "test_run": ["cmd", "exit_code", "log_path", "test_count", "failed_count"],
    # delivery
    "pr_created": ["url", "target_branch", "source_branch", "sha"],
    "pr_merged": ["url", "merge_commit_sha"],
    # The ref a PR came from is removed once the PR is in. Deleting is an
    # action with evidence, like merging: without this event a repo fills with
    # the husks of delivered work and nobody can tell a live branch from a
    # corpse. G27 is what refuses the gap.
    "branch_deleted": ["branch", "url"],
    "handoff_enqueued": ["next_agent", "reason"],
    "writeback": ["field", "value", "target", "issue_id"],
    # review
    "review_verdict": ["verdict", "findings_count", "must_fix_count"],
    # exception / progress
    "phase_completed": ["phase", "duration_sec"],
    "escalate_request": ["reason_code", "evidence_path"],
    "retry_attempt": ["operation", "attempt", "max", "error_signature"],
    "iteration_completed": ["round", "verdict"],
    "blocked_set": ["reason_code", "evidence"],
    "blocked_cleared": ["reason_code"],
    # human escape hatch. A bypass without an expiry is a permanent hole, so
    # `expires_at` is required: a person has to say when it stops being true.
    "gate_bypass_set": ["gate", "reason", "by", "evidence", "expires_at"],
    "gate_bypass_cleared": ["gate", "by"],
    # high-risk production operations. An approval is a precondition, not an
    # override: it has to exist *before* the operation runs, so the two events
    # are separate and G18 checks their order.
    "prod_op_approved": ["operation", "by", "reason", "ticket", "expires_at"],
    "prod_op_executed": ["operation", "target", "exit_code"],
    # close-out
    "hard_gates_run": ["all_passed", "verification_level"],
}

ALLOWED_ACTIONS = tuple(sorted(ACTION_SCHEMA))

# Trace events carry exactly these six fields. Anything more is a schema drift.
EVENT_FIELDS = ("ts", "seq", "phase", "actor", "action", "data")

MAX_DATA_BYTES = 16 * 1024

# ── command-shape classification ──────────────────────────────────────────────
# The action label must match the shape of the command that produced it.
# `pytest` / `unittest` collect test cases → `test_run`. `ruff` / `mypy` /
# `pyright` lint or type-check → `code_compiled`. The writer refuses wrong
# pairings at the door; it does not rewrite the action for the caller.

#: Tokens that identify a test-runner command. Matched as a path-component so
#: `pytest-cov` does not false-positive as `pytest`.
TEST_RUNNERS = frozenset({
    "pytest", "py.test", "unittest",
    "jest", "mocha", "vitest",
})

#: Tokens that identify a lint / static-analysis command.
STATIC_CHECKERS = frozenset({
    "ruff", "mypy", "pyright", "pylint", "flake8",
    "black", "isort", "autopep8",
    "eslint", "tsc", "prettier",
    "golangci-lint", "staticcheck", "gofmt",
})

#: Wrapper tokens stripped before looking at the tool. Includes env-var
#: assignments (`FOO=1`) so `FOO=1 ruff check .` classifies as `ruff`.
_WRAPPER_TOKENS = frozenset({
    "uv", "run", "python", "python3", "python2", "env", "-m",
    "timeout", "time", "nice",
})

#: Env-var assignment pattern: `KEY=value` at the start of a token.
_ENV_PREFIX_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _extract_tool_token(cmd: str) -> str:
    """Return the first meaningful tool token from a shell command string.

    Skips wrappers (`uv run`, `python -m`, `env X=1`, `timeout N`, `time`,
    `nice`), env-var prefixes (`FOO=1`), numeric arguments, and flag tokens.
    Matches by path component so `uv run pytest-cov` is not `pytest`.
    """
    tokens = cmd.strip().split()
    for i, tok in enumerate(tokens):
        if tok in _WRAPPER_TOKENS or tok.startswith("-"):
            continue
        if _ENV_PREFIX_RE.match(tok):
            continue
        # Numeric arguments (timeout durations, etc.) are not tool names.
        if tok.replace(".", "", 1).isdigit():
            continue
        # `go test` / `cargo test` — the subcommand is the real signal
        if tok in ("go", "cargo") and i + 1 < len(tokens):
            return f"{tok} {tokens[i + 1]}"
        return tok
    return ""


def classify_command(cmd: str) -> str | None:
    """Return the action a command's evidence belongs to, or None if ambiguous.

    Returns `"test_run"` for test runners that collect cases, `"code_compiled"`
    for lint / type-check / format tools. Returns `None` for ambiguous command
    shapes (`make check`, `tox`, `./scripts/ci.sh`) — those are left to G14.
    """
    tool_token = _extract_tool_token(cmd).lower()
    # `go test` is a test run; bare `go build` / `go vet` is not.
    if tool_token.startswith("go "):
        return "test_run" if tool_token == "go test" else "code_compiled"
    if tool_token.startswith("cargo "):
        return "test_run" if tool_token == "cargo test" else "code_compiled"
    # Path-component match: `pytest` matches, `pytest-cov` does not.
    bare = tool_token.split("/")[-1]
    if bare in TEST_RUNNERS:
        return "test_run"
    if bare in STATIC_CHECKERS:
        return "code_compiled"
    return None


class TraceError(Exception):
    """A refusal. Always exit 2 — a gate must not silently accept bad input."""


# ── path ─────────────────────────────────────────────────────────────────────


def _safe_key(issue_key: str) -> str:
    """Sanitise an issue key for use as a filename component."""
    return issue_key.replace("/", "_").replace("\\", "_").replace(":", "_")


def trace_path(workspace: str | Path, issue_key: str | None = None) -> Path:
    """Pinned layout. There is no override on purpose.

    When *issue_key* is given the trace is per-issue:
    ``<workspace>/.multica/task/execution_traces/<issue_key>.jsonl``.  Without it the
    shared file is used (legacy, kept as read fallback).
    """
    ws = Path(workspace).expanduser().resolve()
    if not ws.is_dir():
        raise TraceError(f"workspace is not a directory: {ws}")
    if issue_key is not None:
        return ws / ".multica" / "task" / "execution_traces" / f"{_safe_key(issue_key)}.jsonl"
    return ws / ".multica" / "task" / "execution_trace.jsonl"


# ── read ─────────────────────────────────────────────────────────────────────


def _lines(path: Path):
    """Yield (lineno, text, had_bad_bytes) without letting one bad byte bite.

    `read_text(encoding="utf-8")` decodes the whole file strictly, so a single
    invalid byte raised UnicodeDecodeError before any per-line handling could
    run. The docstring below promises that one bad line must not blind every
    gate; a torn write or a hand-edited line is exactly that bad line. Decode
    per line, replacing what cannot be decoded, and let the JSON parse — which
    will reject the replacement characters — be the thing that skips it.
    """
    if not path.is_file():
        return
    data = path.read_bytes()
    for lineno, raw in enumerate(data.splitlines(), 1):
        text = raw.decode("utf-8", errors="replace")
        yield lineno, text, ("\ufffd" in text)


def read_trace(path: Path) -> list[dict]:
    """Read events in seq order.

    A corrupt line is skipped rather than fatal: the writer cannot guarantee
    the disk never lies, and one bad line must not blind every gate. Callers
    that care about integrity run `check`, which reports the damage.
    """
    events: list[dict] = []
    for _lineno, line, _bad in _lines(path):
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict):
            events.append(ev)
    events.sort(key=lambda e: e.get("seq", 0) if isinstance(e.get("seq"), int) else 0)
    return events


# ── validate ─────────────────────────────────────────────────────────────────


def _check_expiry(raw, strict: bool = True) -> None:
    """`expires_at` is the only thing standing between a waiver and forever.

    `bin/gate-bypass` and `bin/prod-approve` already validate it, but a direct
    `emit` walks past both of them — so the shape is enforced here, at the one
    door every event comes through. A bare presence check is what let
    `"zzz"` and `"9999-99-99"` live past their welcome.

    The *shape* is checked on both paths. The "not already past" half is
    `strict` only: that rule is about a waiver written today, and a trace is
    append-only, so a waiver that was live when written and has since expired
    is exactly the history `check_trace` must keep reading. Judging it by
    today's date would make the integrity checker's verdict change with the
    calendar.
    """
    if isinstance(raw, bool) or not isinstance(raw, str) or not DATE_RE.match(raw):
        raise TraceError(
            f"expires_at must be a YYYY-MM-DD date, got {raw!r}\n"
            f"  A waiver with no real end date is a permanent hole, which is "
            f"exactly what this field exists to prevent."
        )
    try:
        day = datetime.date.fromisoformat(raw)
    except ValueError as exc:
        raise TraceError(f"expires_at {raw!r} is not a real date: {exc}") from exc
    if strict and day < datetime.date.today():
        raise TraceError(
            f"expires_at {raw!r} is already in the past — a waiver that expired "
            f"before it was written is not a waiver"
        )


def _require_issue_identity(action: str, data: dict) -> None:
    """The key is decided at write time, never guessed at read time.

    A workspace holds one trace for every issue that ran in it, so an event
    with no issue identity cannot be told apart from a hundred other issues'
    events when a gate grades one of them. Reading time used to paper over
    that: a segment boundary was inferred from whichever `task_started` was
    last, and a run on ZZZ-2 got graded against AAA-1's evidence.

    So the writer refuses rather than guess. `data.issue_key` (the identifier
    spelling) or `data.issue_id` (the UUID) says it; `QUANT_ISSUE_KEY` says it
    for a whole run. Nothing else is accepted -- a filename, a timestamp and a
    working directory are not statements about which issue this is.

    Authority events are the other half. `gate_bypass_set` and
    `prod_op_approved` are decisions about the workspace, not about one
    issue's work, so they carry no issue and never have: a waiver routed into
    one issue's slice is invisible to the thing that has to honour it.
    """
    if action in HUMAN_ONLY_ACTIONS:
        for fld in ("issue_key", "issue_id"):
            if data.get(fld):
                raise TraceError(
                    f"action {action!r} must not carry {fld}.\n"
                    f"  A waiver or a production go-ahead is a decision about the "
                    f"workspace, not one issue's evidence. Tagging it with an issue "
                    f"hides it from the reader that has to honour it."
                )
        return
    if data.get("issue_key") or data.get("issue_id"):
        return
    if os.environ.get("QUANT_ISSUE_KEY"):
        return
    raise TraceError(
        f"action {action!r} names no issue.\n"
        f"  Put `issue_key` (or `issue_id`) in the data, or set QUANT_ISSUE_KEY "
        f"for the run. One trace holds every issue that ran here, and an event "
        f"that does not say which one it belongs to is evidence nobody can "
        f"use -- read time would have to guess, and guessing graded ZZZ-2 "
        f"against AAA-1's answer sheet."
    )


def _validate_event(phase: str, actor: str, action: str, data: dict,
                    strict: bool = True) -> None:
    if phase not in ALLOWED_PHASES:
        raise TraceError(
            f"phase {phase!r} is not in the closed set {list(ALLOWED_PHASES)}"
        )
    if actor not in ALLOWED_ACTORS:
        raise TraceError(
            f"actor {actor!r} is not in the closed set {list(ALLOWED_ACTORS)}"
        )
    if action in HUMAN_ONLY_ACTIONS and actor != HUMAN_ACTOR:
        raise TraceError(
            f"action {action!r} is a human decision — {actor!r} may not emit it.\n"
            f"  A waiver of a gate and the go-ahead on a production operation are "
            f"the two things a run cannot grant itself. An agent that could write "
            f"either would make every gate downstream decoration.\n"
            f"  A person does it with `bin/gate-bypass` / `bin/prod-approve`."
        )
    if action not in ACTION_SCHEMA:
        raise TraceError(
            f"action {action!r} is not in the closed set.\n"
            f"An action must be declared in ACTION_SCHEMA with its required "
            f"data keys before anything can emit it.\n"
            f"Known actions: {', '.join(ALLOWED_ACTIONS)}"
        )
    if not isinstance(data, dict):
        raise TraceError("data must be a JSON object")
    missing = [k for k in ACTION_SCHEMA[action] if k not in data or data[k] in (None, "")]
    if missing:
        raise TraceError(
            f"action {action!r} is missing required evidence fields {missing}\n"
            f"  required: {ACTION_SCHEMA[action]}"
        )
    if action in ("gate_bypass_set", "prod_op_approved"):
        _check_expiry(data.get("expires_at"), strict=strict)
    # Pairing validation: the action label must match the command shape.
    # A lint command recorded as `test_run` is a mislabel; a test runner
    # recorded as `code_compiled` is the reverse. Both are refused at the door.
    #
    # Ambiguous command shapes (`make check`, `tox`, `./scripts/ci.sh`) are
    # not judged — leave them to G14. Only commands that explicitly name a
    # tool of a known class are checked.
    #
    # `strict` is the emit path only. `check_trace` re-validates every line of
    # an existing trace, and a trace is append-only: an event that was legal
    # when written must not make the integrity checker fail forever. The
    # schema-shape checks above still apply to both paths.
    if strict and action == "test_run":
        cmd_str = data.get("cmd")
        if isinstance(cmd_str, str) and cmd_str.strip():
            shape = classify_command(cmd_str)
            if shape == "code_compiled":
                raise TraceError(
                    f"command {cmd_str!r} is a lint/static check, not a test run.\n"
                    f"  Record it as `code_compiled` (tool, status, exit_code) — "
                    f"not test_run."
                )
        raw = data.get("test_count")
        # Shared predicate with G14 (`gates/_lib.py:is_int_count`): one copy
        # of the integer-count rule. A bool or a float is malformed evidence.
        # An honest 0 is a fact: a pytest run that collected no tests really
        # happened. G14 judges whether it counts; the writer records it.
        if not is_int_count(raw):
            raise TraceError(
                f"test_run.test_count must be an integer, got {raw!r}"
            )
    if strict and action == "code_compiled":
        tool_str = data.get("tool")
        if isinstance(tool_str, str) and tool_str.strip():
            # Check if the tool is a test runner (reverse pairing).
            bare = tool_str.strip().split("/")[-1].lower()
            if bare in TEST_RUNNERS:
                raise TraceError(
                    f"tool {tool_str!r} is a test runner, not a static checker.\n"
                    f"  Record it as `test_run` (cmd, exit_code, log_path, "
                    f"test_count, failed_count) — not code_compiled."
                )
    # Bytes, not characters. `len()` on `ensure_ascii=False` counts code
    # points, and this module deliberately carries non-ASCII evidence (Chinese
    # reasons, paths). 16K CJK characters is 48KB on disk and sailed through a
    # 16KB limit measured in characters.
    if len(json.dumps(data, ensure_ascii=False).encode("utf-8")) > MAX_DATA_BYTES:
        raise TraceError(f"data exceeds {MAX_DATA_BYTES} bytes; write evidence to a file and pass the path")
    # Last. A mislabelled action or a malformed count is the more specific
    # complaint and must not be masked by "names no issue".
    if strict:
        _require_issue_identity(action, data)


def _next_seq(workspace) -> int:
    """max(seq) + 1 across every trace the workspace holds.

    `seq` is the ordering key -- ts is second-precision and the writer says so
    ("monotonicity of `seq` is what orders events"). Counting it per file kept
    that true inside one file and made it meaningless across them: with one
    file per issue plus a shared one for the workspace's authority decisions,
    a waiver and the operation it authorises carried seqs from two unrelated
    counters, and "did the approval come first" became unanswerable.

    Computed fresh on every write so a hand-appended line cannot fix an order.
    The agent has no say in it — a supplied --seq is discarded by the CLI.
    """
    max_seq = 0
    for path in all_trace_paths(workspace):
        max_seq = max(max_seq, _max_seq_in(path))
    return max_seq + 1


def _max_seq_in(path: Path) -> int:
    max_seq = 0
    for _lineno, line, _bad in _lines(path):
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        s = ev.get("seq") if isinstance(ev, dict) else None
        if isinstance(s, int) and not isinstance(s, bool) and s > max_seq:
            max_seq = s
    return max_seq


def _now_iso() -> str:
    # UTC, second precision. Monotonicity of `seq` is what orders events; ts
    # is for humans and for `check`'s regression look-back. Emitting local
    # time with a %z offset made that look-back a lexicographic compare of
    # strings that only agreed when every writer shared one timezone -- a
    # trace produced across hosts read as a regression when it was not.
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


# ── write ────────────────────────────────────────────────────────────────────


def _canonical_key(raw: str | None, workspace=None) -> str | None:
    """Canonicalize an issue identity spelling via the alias map.

    One issue speaks two spellings (identifier in ``task_started.issue_key``,
    UUID in ``writeback.issue_id``).  The alias map bridges them through the
    context doc.  A spelling with no doc is returned as-is.
    """
    if raw is None:
        return None
    from gates._lib import _ctx_alias_map
    return _ctx_alias_map(workspace).get(raw, raw)


def _derive_issue_key(data: dict, workspace=None) -> str | None:
    """Best-effort issue_key for an event being emitted.

    Priority: explicit data.issue_key / data.issue_id, then QUANT_ISSUE_KEY
    env.  Canonicalised through the alias map so UUID emit writes to the
    identifier-named file (not orphaned as ``<uuid>.jsonl``).
    """
    raw = data.get("issue_key") or data.get("issue_id") or os.environ.get("QUANT_ISSUE_KEY")
    return _canonical_key(raw, workspace) if raw else None


def emit_event(workspace: str | Path, phase: str, actor: str, action: str,
               data: dict, issue_key: str | None = None) -> dict:
    # Routing: an event lands in the file of the issue it names. `--issue` says
    # it, or `data.issue_key` / `data.issue_id` / `QUANT_ISSUE_KEY` does. A file
    # per issue is the stronger isolation -- a reader never has to filter
    # anyone else's events out, because they were never in the file.
    #
    # There is deliberately no fallback to "whichever issue was touched most
    # recently". That guess is what graded ZZZ-2 against AAA-1's evidence when
    # it was made at read time; guessing at write time is the same mistake one
    # step earlier, and worse -- the event is not merely misread, it is filed
    # under the wrong issue and a reader has no way to notice. An event nobody
    # named is refused instead.
    if action in HUMAN_ONLY_ACTIONS:
        if issue_key:
            raise TraceError(
                f"action {action!r} must not be routed to {issue_key!r}.\n"
                f"  A waiver or a production go-ahead is a decision about the "
                f"workspace, not one issue's evidence, and it stays in the "
                f"shared trace where the reader that has to honour it will "
                f"find it."
            )
        issue_key = None
    elif issue_key is None:
        # `_derive_issue_key` already canonicalises.
        issue_key = _derive_issue_key(data, workspace)
    else:
        # Canonicalize: UUID emit must write to the identifier-named file, not
        # orphan itself as <uuid>.jsonl.
        issue_key = _canonical_key(issue_key, workspace)
    # The resolved key is recorded on the event. A key that lives only in the
    # environment or in a caller's argument is one the next reader cannot see.
    if action not in HUMAN_ONLY_ACTIONS and issue_key \
            and not (data.get("issue_key") or data.get("issue_id")):
        data = dict(data)
        data["issue_key"] = issue_key
    path = trace_path(workspace, issue_key)
    _validate_event(phase, actor, action, data)

    path.parent.mkdir(parents=True, exist_ok=True)
    seq = _next_seq(workspace)
    event = {
        "ts": _now_iso(),
        "seq": seq,
        "phase": phase,
        "actor": actor,
        "action": action,
        "data": data,
    }
    line = json.dumps(event, ensure_ascii=False, sort_keys=True)

    # 'a' only. There is deliberately no code path that truncates or rewrites.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        payload = (line + "\n").encode("utf-8")
        # write(2) may return short on a signal or ENOSPC/NFS. A short write
        # leaves a truncated line that `read_trace` silently skips -- evidence
        # that vanished without anyone noticing.
        written = 0
        while written < len(payload):
            n = os.write(fd, payload[written:])
            if n <= 0:
                raise TraceError(
                    f"trace write transferred {written} of {len(payload)} bytes"
                )
            written += n
        os.fsync(fd)
    finally:
        os.close(fd)
    return event


# ── check ────────────────────────────────────────────────────────────────────


#: `ts_regression` is a clue, not a verdict. It used to land in the same
#: `problems` list as schema damage, and `cmd_check` exited 1 on any problem --
#: so a trace written across two timezones failed the checker even though the
#: comment at the check says "Not fatal: clocks drift across machines". A field
#: that is deliberately not the ordering authority (`seq` is) must not be able
#: to flip an exit code.
NON_FATAL_KINDS = {"ts_regression"}


def _ts_key(raw: str):
    """Aware datetime, or None when unparseable.

    Aware, always: comparing a naive timestamp to an offset one raises
    TypeError and took the whole check down instead of reporting the damaged
    line. `Z` and the bare `+0800` are both rewritten to what every Python
    understands -- `fromisoformat` only learned `Z` in 3.11, and the system
    interpreter this repo still targets is older.

    A naive timestamp is read as UTC: `seq` is the ordering authority and `ts`
    is for humans, so a missing offset is the writer's shorthand, not a reason
    to refuse the file.
    """
    s = str(raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    m = re.match(r"^(.*?)([+-])(\d{2})(\d{2})$", s)
    if m:
        s = f"{m.group(1)}{m.group(2)}{m.group(3)}:{m.group(4)}"
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def check_trace(path: Path, *, check_seq_contiguous: bool = True) -> list[dict]:
    """Integrity problems. Empty list means the file is sound."""
    problems: list[dict] = []
    if not path.is_file():
        return [{"kind": "missing", "detail": f"no trace at {path}"}]

    seen: dict[int, int] = {}
    last_ts: str | None = None
    for lineno, raw, had_bad in _lines(path):
        raw = raw.strip()
        if not raw:
            continue
        if had_bad:
            problems.append({
                "kind": "bad_bytes",
                "line": lineno,
                "detail": "line contains bytes that are not valid UTF-8",
            })
        try:
            ev = json.loads(raw)
        except json.JSONDecodeError as exc:
            problems.append({"kind": "corrupt_line", "line": lineno, "detail": str(exc)})
            continue
        if not isinstance(ev, dict):
            problems.append({"kind": "not_object", "line": lineno})
            continue

        extra = [k for k in ev if k not in EVENT_FIELDS]
        if extra:
            problems.append({"kind": "unknown_fields", "line": lineno, "detail": extra})
        absent = [k for k in EVENT_FIELDS if k not in ev]
        if absent:
            problems.append({"kind": "missing_fields", "line": lineno, "detail": absent})

        seq = ev.get("seq")
        if not isinstance(seq, int):
            problems.append({"kind": "bad_seq", "line": lineno, "detail": repr(seq)})
        elif seq in seen:
            problems.append({
                "kind": "duplicate_seq",
                "line": lineno,
                "detail": f"seq {seq} first appeared on line {seen[seq]}",
            })
        else:
            seen[seq] = lineno

        action = ev.get("action")
        if not isinstance(action, str):
            # The schema lookup is a dict membership test, which raises
            # TypeError on an unhashable action and killed the whole check
            # instead of reporting the damaged line.
            problems.append({
                "kind": "bad_action",
                "line": lineno,
                "detail": f"action is {type(action).__name__}, not a string",
            })
            continue

        try:
            # Not strict: a trace is append-only, so this re-validates what was
            # legal when it was written. Turning today's emit rule into an
            # integrity rule would make `check` fail forever on history.
            _validate_event(ev.get("phase"), ev.get("actor"), action,
                            ev.get("data") or {}, strict=False)
        except TraceError as exc:
            problems.append({"kind": "schema", "line": lineno, "detail": str(exc)})

        ts = ev.get("ts")
        # Compare as times, not as strings. `_now_iso` writes local time with a
        # %z offset, and lexicographic order is only valid when every event
        # shares one -- a trace produced across machines in different zones
        # reads as a regression when it is not.
        if isinstance(ts, str) and last_ts is not None:
            # Compare as times. Both sides have to parse and both have to be
            # aware; otherwise skip the comparison rather than guess.
            cur, prev = _ts_key(ts), _ts_key(last_ts)
            if cur is not None and prev is not None and cur < prev:
                # Not fatal: clocks drift across machines. Reported so a
                # reader can spot an inserted line, which `seq` would not
                # reveal on its own. See NON_FATAL_KINDS for what that means
                # for the exit code.
                problems.append({
                    "kind": "ts_regression",
                    "line": lineno,
                    "detail": f"{ts} is earlier than the previous {last_ts}",
                })
        if isinstance(ts, str):
            last_ts = ts

    if seen and check_seq_contiguous:
        # Do not materialise `range(1, max(seen) + 1)`. One hand-appended
        # record with seq 999999999 made that list 8GB wide and took the
        # process down before the gap could be reported. The seqs are 1..N
        # exactly when the largest is N and there are N of them.
        got = sorted(seen)
        top = got[-1]
        if top != len(got) or got[0] != 1:
            problems.append({
                "kind": "seq_gap",
                "detail": f"seqs present {got[:20]}… are not 1..{top}",
            })
    return problems


# ── CLI ─────────────────────────────────────────────────────────────────────_


def _parse_data(raw: str | None, data_file: str | None) -> dict:
    if data_file:
        raw = Path(data_file).read_text(encoding="utf-8")
    if not raw:
        raise TraceError("--data or --data-file is required")
    try:
        d = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise TraceError(f"--data is not valid JSON: {exc}") from exc
    if not isinstance(d, dict):
        raise TraceError("--data must be a JSON object")
    return d


def cmd_emit(a: argparse.Namespace) -> int:
    data = _parse_data(a.data, a.data_file)
    ev = emit_event(a.workspace, a.phase, a.actor, a.action, data,
                    issue_key=a.issue)
    print(json.dumps(ev, ensure_ascii=False, sort_keys=True))
    return 0


def cmd_test_run(a: argparse.Namespace) -> int:
    data = {
        "cmd": a.cmd,
        "exit_code": a.exit_code,
        "log_path": a.log_path,
        "test_count": a.test_count,
        "failed_count": a.failed_count,
    }
    ev = emit_event(a.workspace, a.phase, a.actor, "test_run", data,
                    issue_key=a.issue)
    print(json.dumps(ev, ensure_ascii=False, sort_keys=True))
    return 0


def cmd_code_compile(a: argparse.Namespace) -> int:
    data = {
        "status": a.status,
        "tool": a.tool,
        "exit_code": a.exit_code,
    }
    ev = emit_event(a.workspace, a.phase, a.actor, "code_compiled", data,
                    issue_key=a.issue)
    print(json.dumps(ev, ensure_ascii=False, sort_keys=True))
    return 0


def cmd_writeback(a: argparse.Namespace) -> int:
    data = {"field": a.field, "value": a.value, "target": a.target, "issue_id": a.issue_id}
    ev = emit_event(a.workspace, a.phase, a.actor, "writeback", data,
                    issue_key=a.issue)
    print(json.dumps(ev, ensure_ascii=False, sort_keys=True))
    return 0


def cmd_read(a: argparse.Namespace) -> int:
    if a.issue:
        events = read_trace(trace_path(a.workspace, a.issue))
    else:
        from gates import _lib as gates_lib
        events = gates_lib.read_events(a.workspace)
    if a.json:
        print(json.dumps(events, ensure_ascii=False, indent=2))
    else:
        for ev in events:
            print(f"{ev.get('seq')}\t{ev.get('phase')}\t{ev.get('actor')}\t{ev.get('action')}")
    return 0


def all_trace_paths(workspace) -> list[Path]:
    """Every trace the workspace holds: the shared file, and one per issue.

    `check --workspace .` is a question about the workspace, not about one
    file. It used to ask only about `.multica/task/execution_trace.jsonl`, so once the
    writer began putting events in `.multica/task/execution_traces/<issue>.jsonl` the
    check read an empty path and reported the workspace sound -- or reported
    a missing trace when there were three of them, one directory over.
    """
    ws = Path(workspace).expanduser().resolve()
    shared = ws / ".multica" / "task" / "execution_trace.jsonl"
    out = [shared] if shared.is_file() else []
    per = ws / ".multica" / "task" / "execution_traces"
    if per.is_dir():
        out += sorted(per.glob("*.jsonl"))
    return out


def cmd_check(a: argparse.Namespace) -> int:
    paths = ([trace_path(a.workspace, a.issue)] if a.issue
             else all_trace_paths(a.workspace)) or [trace_path(a.workspace, None)]
    is_split = len(paths) > 1 or any(_p.parent.name == "execution_traces" for _p in paths)
    problems = []
    for _p in paths:
        for q in check_trace(_p, check_seq_contiguous=not is_split):
            q = dict(q)
            q.setdefault("file", str(_p))
            problems.append(q)
    if is_split and not a.issue:
        all_seqs: set[int] = set()
        for _p in paths:
            for ev in read_trace(_p):
                s = ev.get("seq")
                if isinstance(s, int) and not isinstance(s, bool):
                    all_seqs.add(s)
        if all_seqs:
            top = max(all_seqs)
            low = min(all_seqs)
            if top != len(all_seqs) or low != 1:
                problems.append({
                    "kind": "seq_gap",
                    "detail": f"workspace seqs {sorted(all_seqs)[:20]}… are not 1..{top}",
                })
    if a.json:
        print(json.dumps({"ok": not problems, "problems": problems}, ensure_ascii=False, indent=2))
    elif problems:
        for p in problems:
            print(f"FAIL {p.get('kind')} line={p.get('line', '-')} {p.get('detail', '')}")
    else:
        print("ok   trace is sound")
    # Only the problems that are actually fatal move the exit code. A
    # `ts_regression` is printed and listed, and `check` still says the file is
    # sound -- which is what the comment at the check promised.
    fatal = [q for q in problems if q.get("kind") not in NON_FATAL_KINDS]
    return 1 if fatal else 0


def cmd_actions(_a: argparse.Namespace) -> int:
    for act in ALLOWED_ACTIONS:
        print(f"{act}\t{','.join(ACTION_SCHEMA[act])}")
    return 0


def cmd_classify(a: argparse.Namespace) -> int:
    shape = classify_command(a.cmd)
    print(shape if shape is not None else "ambiguous")
    return 0


def _issue_key_of_event(ev: dict) -> str | None:
    """Extract issue identity from a single event's data."""
    d = ev.get("data") or {}
    return d.get("issue_key") or d.get("issue_id")


def cmd_migrate(a: argparse.Namespace) -> int:
    """Split the shared execution_trace.jsonl into per-issue files.

    Events are partitioned by window boundaries (task_started.issue_key) and
    identity (data.issue_key / data.issue_id).  Events with no identity and no
    window are written to a ``_unscoped`` file rather than lost.

    Identity is bridged through the issue's context doc first: one issue
    speaks both spellings (identifier in ``task_started``, UUID in
    writebacks) and grouping on the raw string would split it across files.
    The file is named by the canonical key (``issue.key``); an alias-named
    file for the same issue is a split artifact of an unbridged run and is
    consolidated here.  The shared file is preserved as fallback.
    """
    shared = trace_path(a.workspace)
    if not shared.is_file():
        print("migrate: no shared trace to migrate", file=sys.stderr)
        return 0

    events = read_trace(shared)
    if not events:
        print("migrate: shared trace is empty", file=sys.stderr)
        return 0

    aliases = _ctx_alias_map(a.workspace)

    def canon(raw: str) -> str:
        return aliases.get(raw, raw)

    # Partition: window-based with identity check.
    buckets: dict[str, list[dict]] = {}
    in_window: str | None = None

    for ev in events:
        d = ev.get("data") or {}
        key = _issue_key_of_event(ev)

        # task_started opens a window for its issue.
        if ev.get("action") == "task_started" and d.get("issue_key"):
            in_window = canon(str(d["issue_key"]))
            buckets.setdefault(in_window, []).append(ev)
            continue

        # Identity-bearing events go to their own issue AND set the window
        # so subsequent identity-less events (test_run, code_changed, ...)
        # land in the right bucket instead of _unscoped.
        if key is not None:
            ck = canon(str(key))
            in_window = ck
            buckets.setdefault(ck, []).append(ev)
            continue

        # Identity-less events go to the current window's issue.
        if in_window is not None:
            buckets.setdefault(in_window, []).append(ev)
        else:
            buckets.setdefault("_unscoped", []).append(ev)

    migrated = 0
    for key, evts in sorted(buckets.items()):
        out_path = trace_path(a.workspace, key)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # Merge with existing per-issue events: re-migration must never
        # destroy evidence emitted directly into per-issue files since the
        # last run (review verdicts, test results, ...).  Dedup by content
        # fingerprint (everything except seq, which is renumbered).
        existing: list[dict] = []
        if out_path.is_file():
            existing = read_trace(out_path)
        seen: set[str] = set()
        merged: list[dict] = []
        for ev in existing + evts:
            fp = json.dumps(
                {k: v for k, v in ev.items() if k != "seq"},
                sort_keys=True, ensure_ascii=False,
            )
            if fp not in seen:
                seen.add(fp)
                merged.append(ev)
        # Stable-sort by ts so seq reflects chronological order (the
        # contract G2/G18 rely on).  Python's sort is stable, so events
        # with identical ts keep their insertion order.
        merged.sort(key=lambda e: str(e.get("ts") or ""))
        # Write with per-issue seq (1..N within the bucket).
        with open(out_path, "w", encoding="utf-8") as f:
            for i, ev in enumerate(merged, 1):
                ev2 = dict(ev)
                ev2["seq"] = i
                f.write(json.dumps(ev2, ensure_ascii=False, sort_keys=True) + "\n")
        migrated += len(merged)
        print(f"migrate: {key} -> {out_path.name} ({len(merged)} events)")
        # Same issue, one file: a file named by another spelling of this
        # issue is superseded by the canonical one.  Read its events and
        # merge them in before unlinking — never lose evidence.
        for alias in sorted({al for al, c in aliases.items() if c == key} - {key}):
            stale = trace_path(a.workspace, alias)
            if stale != out_path and stale.is_file():
                alias_events = read_trace(stale)
                if alias_events:
                    seen2: set[str] = set()
                    for ev in merged:
                        fp = json.dumps(
                            {k: v for k, v in ev.items() if k != "seq"},
                            sort_keys=True, ensure_ascii=False,
                        )
                        seen2.add(fp)
                    for ev in alias_events:
                        fp = json.dumps(
                            {k: v for k, v in ev.items() if k != "seq"},
                            sort_keys=True, ensure_ascii=False,
                        )
                        if fp not in seen2:
                            seen2.add(fp)
                            merged.append(ev)
                    # Re-sort and renumber after merge
                    merged.sort(key=lambda e: str(e.get("ts") or ""))
                    with open(out_path, "w", encoding="utf-8") as f:
                        for i, ev in enumerate(merged, 1):
                            ev2 = dict(ev)
                            ev2["seq"] = i
                            f.write(json.dumps(ev2, ensure_ascii=False, sort_keys=True) + "\n")
                stale.unlink()
                print(f"migrate: consolidated split artifact {stale.name} into {out_path.name}")

    print(f"migrate: {migrated} events across {len(buckets)} issue(s)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="trace_writer", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    def ws(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--workspace", required=True,
                        help="task working directory; the trace is pinned to <workspace>/.multica/task/")

    def issue(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--issue", default=None,
                        help="issue key for per-issue trace (omit for shared legacy file)")

    e = sub.add_parser("emit", help="append one event")
    ws(e)
    issue(e)
    e.add_argument("--phase", required=True, help="|".join(ALLOWED_PHASES))
    e.add_argument("--actor", required=True, help="|".join(ALLOWED_ACTORS))
    e.add_argument("--action", required=True, help="closed enum, see `actions`")
    e.add_argument("--data", help="JSON object")
    e.add_argument("--data-file", help="read --data from a file")
    e.add_argument("--seq", help="ignored: seq is assigned by this writer")
    e.set_defaults(func=cmd_emit)

    t = sub.add_parser("test-run", help="emit test_run with its evidence")
    ws(t)
    issue(t)
    t.add_argument("--phase", default="P3")
    t.add_argument("--actor", required=True)
    t.add_argument("--cmd", required=True)
    t.add_argument("--exit-code", type=int, required=True, dest="exit_code")
    t.add_argument("--log-path", required=True, dest="log_path")
    t.add_argument("--test-count", type=int, required=True, dest="test_count")
    t.add_argument("--failed-count", type=int, required=True, dest="failed_count")
    t.set_defaults(func=cmd_test_run)

    cc = sub.add_parser("code-compile", help="emit code_compiled with its evidence")
    ws(cc)
    issue(cc)
    cc.add_argument("--phase", default="P3")
    cc.add_argument("--actor", required=True)
    cc.add_argument("--tool", required=True, help="checker name (ruff, mypy, …)")
    cc.add_argument("--status", required=True, help="ok | failed")
    cc.add_argument("--exit-code", type=int, required=True, dest="exit_code")
    cc.set_defaults(func=cmd_code_compile)

    w = sub.add_parser("writeback", help="emit writeback for an issue metadata write")
    ws(w)
    issue(w)
    w.add_argument("--phase", default="P7")
    w.add_argument("--actor", required=True)
    w.add_argument("--field", required=True)
    w.add_argument("--value", required=True)
    w.add_argument("--target", default="multica")
    w.add_argument("--issue-id", required=True, dest="issue_id")
    w.set_defaults(func=cmd_writeback)

    r = sub.add_parser("read", help="print the trace in seq order")
    ws(r)
    issue(r)
    r.add_argument("--json", action="store_true")
    r.set_defaults(func=cmd_read)

    c = sub.add_parser("check", help="report integrity problems")
    ws(c)
    issue(c)
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_check)

    sub.add_parser("actions", help="print the closed action enum").set_defaults(func=cmd_actions)

    cl = sub.add_parser("classify", help="classify a command as test_run or code_compiled")
    cl.add_argument("--cmd", required=True, help="command string to classify")
    cl.set_defaults(func=cmd_classify)

    m = sub.add_parser("migrate", help="split shared trace into per-issue files")
    ws(m)
    m.set_defaults(func=cmd_migrate)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except TraceError as exc:
        print(f"trace_writer: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"trace_writer: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
