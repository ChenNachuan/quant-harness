#!/usr/bin/env python3
"""The only Multica surface an agent may touch.

An agent that can call `multica` directly can invent any action the CLI
offers: create a record, flip a status that enqueues work, assign someone who
is already busy. The guard hook denies the dangerous ones it knows about, and
the set of dangerous ones grows every time the CLI gains a verb. So the rule
is not "deny the bad calls" — it is **allow the calls we chose**, out of set
is `exit 2`.

    bin/mc issue-get    <key>
    bin/mc comment-list <key> [read flags]
    bin/mc children     <key>
    bin/mc issue-create --title ... --parent <key> --stage <n> [...]
    bin/mc status       <key> <status> [--start]
    bin/mc assign       <key> --to <name> [--start]
    bin/mc metadata     <key> set <k> <v> | del <k>
    bin/mc activity     <issue-id> <action|no_action|failed> [--reason "..."]
    bin/mc runs         <key>

Anything else prints the closed set and exits 2 — the same refusal style as
`tools/trace_writer.ACTION_SCHEMA`.

`issue-create` is the one write that makes a new record, and it is narrow on
purpose. It only ever opens a **child** of an existing issue, it always takes
a `--stage`, and its parent may not itself be a child. Three refusals, three
reasons:

- no `--parent` — top-level issues are opened by a person, not by an agent.
- no `--stage` — an unstaged child never wakes anybody. QUANT-3's eleven
  children all sat in `unstaged` and the roadmap simply stopped; the platform
  rule is "the parent assignee is woken only when every sub-issue in a stage
  finishes", so a child with no stage has no wake point at all.
- a parent that has a parent — that is the PAS-37 -> 40 -> 42 nesting accident.

`--assignee` is deliberately absent: create, then `mc assign`, two steps.
`--allow-duplicate` stays unreachable.

`multica` is resolved only when a command is actually run, so every gate and
every fixture here works without a login. `--output json` is accepted on the
read verbs and passed through: a caller that wants raw JSON can have it, and
one that wants to create a record cannot.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from shutil import which

# Closed on purpose. A verb that is not here is a verb an agent does not get,
# and the answer to "how do I do X" is "you don't" rather than "try harder".
VERBS = {
    "issue-get": {
        "help": "read one issue",
        "positionals": ["key"],
        "flags": {"--output", "--json"},
        "impl": ["issue", "get"],
    },
    "comment-list": {
        "help": "read comments on an issue",
        "positionals": ["key"],
        "flags": {"--output", "--json", "--roots-only", "--summary", "--compact",
                  "--thread", "--tail", "--recent", "--since", "--full",
                  "--before", "--before-id"},
        "impl": ["issue", "comment", "list"],
    },
    "children": {
        "help": "list an issue's sub-issues grouped by stage",
        "positionals": ["key"],
        "flags": {"--output", "--json"},
        "impl": ["issue", "children"],
    },
    "issue-create": {
        "help": "open a CHILD issue (needs --parent and --stage; never a top-level issue)",
        "positionals": [],
        "flags": {"--title", "--description-file", "--parent", "--stage",
                  "--status", "--priority", "--output", "--json"},
        "impl": ["issue", "create"],
    },
    "status": {
        "help": "set the issue status (does not start a run unless --start)",
        "positionals": ["key", "status"],
        "flags": {"--start", "--output", "--json"},
        "impl": ["issue", "status"],
        "default_args": ["--no-start"],
    },
    "assign": {
        "help": "assign the issue (does not start a run unless --start)",
        "positionals": ["key"],
        "flags": {"--to", "--to-id", "--unassign", "--start", "--output", "--json"},
        "impl": ["issue", "assign"],
        "default_args": ["--no-start"],
    },
    "metadata": {
        "help": "read or write one metadata key",
        # `issue` is the issue key. It is deliberately NOT called `key`: the
        # flag `--key` names the metadata key, and argparse would otherwise
        # put both on the same dest and let one overwrite the other.
        "positionals": ["issue", "op"],
        "flags": {"--key", "--value", "--type", "--output", "--json"},
        "impl": ["issue", "metadata"],
    },
    "activity": {
        "help": "the mandatory squad activity call at the end of a leader turn",
        "positionals": ["issue-id", "verdict"],
        "flags": {"--reason", "--output", "--json"},
        "impl": ["squad", "activity"],
    },
    "runs": {
        "help": "list the runs on an issue",
        "positionals": ["key"],
        "flags": {"--output", "--json"},
        "impl": ["issue", "runs"],
    },
}

STATUS_VALUES = {"backlog", "todo", "in_progress", "in_review", "done",
                 "blocked", "cancelled"}
ACTIVITY_VALUES = {"action", "no_action", "failed"}

VALUE_FLAGS = {
    "--output", "--key", "--value", "--type", "--to", "--to-id",
    "--thread", "--tail", "--recent", "--since", "--before",
    "--before-id", "--reason", "--status",
    "--title", "--description-file", "--parent", "--stage", "--priority",
}
META_OPS = {"set": "set", "del": "delete", "delete": "delete"}


def create_shape_error(title, parent, stage, human_proxy=False) -> str | None:
    """Pure pre-flight for `issue-create`. Returns a reason, or None when ok.

    Kept pure so the refusals are testable without a login and without a
    server: the three mistakes this verb exists to stop are all visible in the
    arguments themselves.

    `human_proxy` relaxes only the first rule. A top-level issue is opened by a
    person; Mika is that person's typing hand, so it may open one. The other
    two rules do not move — a child with no stage never wakes its parent,
    whoever is typing.
    """
    if not title or not str(title).strip():
        return "issue-create needs --title"
    if not parent or not str(parent).strip():
        if not human_proxy:
            return ("issue-create needs --parent — top-level issues are opened "
                    "by a person, not by an agent")
        return None
    if stage is None or str(stage).strip() == "":
        return ("issue-create needs --stage — a child with no stage never "
                "wakes its parent")
    try:
        n = int(str(stage).strip())
    except (TypeError, ValueError):
        return f"--stage must be an integer >= 1, got {stage!r}"
    if n < 1:
        return f"--stage must be an integer >= 1, got {stage!r}"
    return None


#: system_keys that may act for a human. `mika` is Multica's built-in Chief of
#: Staff: its identity is anchored server-side by `service.MikaSystemKey`, and
#: the public CreateAgent API accepts neither `kind` nor `system_key`, so
#: nothing outside the product can mint one. Adding a name here is a decision,
#: not a configuration tweak.
HUMAN_PROXY_SYSTEM_KEYS = {"mika"}


def system_key_from_whoami(payload) -> str | None:
    """`multica agent whoami --output json` -> system_key, or None.

    None is the answer for anything that does not name one. An absent key is
    never a pass: failing open here would hand every agent the human-level
    verbs.
    """
    if not isinstance(payload, dict):
        return None
    key = payload.get("system_key")
    return str(key) if key else None


def human_proxy_from_whoami(payload) -> bool:
    """True only when the server resolved the caller onto the proxy list."""
    return system_key_from_whoami(payload) in HUMAN_PROXY_SYSTEM_KEYS


def identity_binary() -> str | None:
    """The one binary allowed to answer "who am I".

    Deliberately **not** `MULTICA_BIN` and **not** `PATH`. Both belong to the
    calling process, and a binary the caller chose is the caller speaking, not
    the server: export `MULTICA_BIN` at a program that prints
    `{"system_key": "mika"}` and the human-level verbs are granted with no
    server in the loop. That is the same forge `MULTICA_AGENT_ID` performs,
    through a wider door.

    The path comes from the assembly's own `quant-context.env`, which the
    harness writes, and there is **no fallback**. A missing entry is a refusal:
    these verbs exist only where the harness is assembled.

    Residual, recorded in `docs/decisions.md` #7 and #11: an agent that can
    edit that file is outside this boundary. The bar is "write a file the next
    assembly overwrites", not "export a variable" — friction, not cryptography.
    """
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(root, "quant-context.env"),
                  encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("MULTICA_BIN="):
            raw = line.split("=", 1)[1].strip().strip("'\"")
            return raw if raw and os.path.isfile(raw) else None
    return None


def resolve_human_proxy(runner=None) -> bool:
    """Is this process acting for a human?

    Answered by the SERVER from the `mat_` task token — never from
    `MULTICA_AGENT_ID` / `MULTICA_AGENT_NAME`, which the daemon writes but the
    agent's own shell can rewrite, and never from a binary the caller picked
    (see `identity_binary`). `docs/decisions.md` #7 records the same weakness
    on `trace_writer emit --actor human`: an identity the caller can type is
    not an identity.

    A failed lookup is a refusal, not a grant.
    """
    run = subprocess.run if runner is None else runner
    # The runner is a test seam: it stands in for the spawn entirely, so there
    # is no binary to resolve and nothing to trust. Live callers get the
    # assembly's binary or nothing at all.
    mc = "multica" if runner is not None else identity_binary()
    if not mc:
        print("mc: no trusted multica binary to ask for identity — refusing "
              "the human-level verb", file=sys.stderr)
        return False
    try:
        proc = run([mc, "agent", "whoami", "--output", "json"],
                   check=False, capture_output=True, text=True)
    except OSError as exc:
        print(f"mc: agent whoami could not be run: {exc}", file=sys.stderr)
        return False
    if proc.returncode != 0:
        print(f"mc: agent whoami failed (exit {proc.returncode}): "
              f"{(getattr(proc, 'stderr', '') or '').strip()}",
              file=sys.stderr)
        return False
    try:
        payload = json.loads(proc.stdout or "")
    except ValueError:
        print("mc: agent whoami did not return JSON — refusing", file=sys.stderr)
        return False
    return human_proxy_from_whoami(payload)


def parent_is_nested(parent_record) -> bool:
    """True when the parent is itself a child — the nesting accident.

    `parent_record` is the decoded `issue get` payload. A missing or unreadable
    record returns False: a lookup failure must not be mistaken for "safe to
    nest", so the caller reports it separately.
    """
    if not isinstance(parent_record, dict):
        return False
    return bool(parent_record.get("parent_issue_id"))


def fetch_issue_json(mc: str, key: str) -> dict | None:
    """`multica issue get <key> --output json`, decoded. None on any failure."""
    try:
        proc = subprocess.run(
            [mc, "issue", "get", key, "--output", "json"],
            check=False, capture_output=True, text=True,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout)
    except (TypeError, ValueError):
        return None
    if isinstance(data, list):
        data = data[0] if data else None
    return data if isinstance(data, dict) else None


class McError(Exception):
    pass


def find_multica() -> str:
    env = os.environ.get("MULTICA_BIN")
    if env and os.path.isfile(env):
        return env
    hit = which("multica")
    if not hit:
        raise McError("multica CLI not found (set MULTICA_BIN)")
    return hit


def refuse(msg: str) -> "None":
    print(f"mc: {msg}", file=sys.stderr)
    print(file=sys.stderr)
    print("Allowed verbs:", file=sys.stderr)
    for name, spec in VERBS.items():
        pos = " ".join(f"<{p}>" for p in spec["positionals"])
        print(f"  mc {name:<13} {pos:<18} {spec['help']}", file=sys.stderr)
    raise SystemExit(2)


def forwarded_flags(spec: dict, args: argparse.Namespace,
                    exclude: frozenset[str] = frozenset()) -> list[str]:
    """The declared flags the caller actually passed.

    `metadata` used to return before this loop, so `--output` and `--json` --
    which its own VERBS entry declares -- were parsed and then dropped. A
    caller asking for JSON got the default rendering. `exclude` keeps the
    flags the verb has already placed itself: metadata writes `--key`/
    `--value`/`--type` inline and must not emit them twice.
    """
    out: list[str] = []
    for name in sorted(spec["flags"]):
        if name in exclude:
            continue
        attr = name.lstrip("-").replace("-", "_")
        if not hasattr(args, attr):
            continue
        val = getattr(args, attr)
        if val is None or val is False:
            continue
        out.append(name)
        if val is not True:
            out.append(str(val))
    return out


def build_argv(verb: str, spec: dict, args: argparse.Namespace, extra: list[str],
                human_proxy: bool = False) -> list[str]:
    """Turn the closed shape into the underlying multica command."""
    # `issue metadata` puts the subcommand before the issue id
    # (`issue metadata set <id> --key --value`), so it builds its own argv
    # instead of falling through the generic positional append below.
    if verb == "metadata":
        op = META_OPS.get(str(args.op or ""))
        if not op:
            refuse(f"metadata op must be one of {sorted(META_OPS)}, got {args.op!r}")
        issue = str(getattr(args, "issue", "") or "")
        if not issue:
            refuse("metadata needs the issue key")
        out = list(spec["impl"]) + [op, issue]
        if op == "set":
            if not args.key or args.value is None:
                refuse("metadata set needs --key and --value")
            out += ["--key", args.key, "--value", str(args.value)]
            if args.type:
                out += ["--type", args.type]
        else:
            if not args.key:
                refuse("metadata delete needs --key")
            out += ["--key", args.key]
        return out + forwarded_flags(
            spec, args, frozenset({"--key", "--value", "--type"})) + extra

    out = list(spec["impl"])

    for pos in spec["positionals"]:
        out.append(str(getattr(args, pos.replace("-", "_"))))

    if verb == "issue-create":
        err = create_shape_error(getattr(args, "title", None),
                                 getattr(args, "parent", None),
                                 getattr(args, "stage", None),
                                 human_proxy=human_proxy)
        if err:
            refuse(err)
        if getattr(args, "status", None) and args.status not in STATUS_VALUES:
            refuse(f"status must be one of {sorted(STATUS_VALUES)}, got {args.status!r}")

    if verb == "status" and args.status not in STATUS_VALUES:
        refuse(f"status must be one of {sorted(STATUS_VALUES)}, got {args.status!r}")
    if verb == "activity" and args.verdict not in ACTIVITY_VALUES:
        refuse(f"activity verdict must be one of {sorted(ACTIVITY_VALUES)}, got {args.verdict!r}")
    if verb == "assign" and not (args.to or args.to_id or args.unassign):
        refuse("assign needs --to, --to-id or --unassign")

    out += forwarded_flags(spec, args)

    # --start opts back into enqueuing a run. The default is --no-start,
    # because recording what is already happening must not spawn work.
    if verb in ("status", "assign") and not getattr(args, "start", False):
        out += spec.get("default_args", [])

    return out + extra


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        refuse("a verb is required")

    verb, rest = argv[0], argv[1:]
    spec = VERBS.get(verb)
    if spec is None:
        refuse(f"unknown verb {verb!r}")

    p = argparse.ArgumentParser(prog=f"mc {verb}", add_help=False)
    for pos in spec["positionals"]:
        p.add_argument(pos.replace("-", "_"), nargs="?")
    for name in sorted(spec["flags"]):
        attr = name.lstrip("-").replace("-", "_")
        if name in VALUE_FLAGS:
            p.add_argument(name, dest=attr, default=None)
        else:
            p.add_argument(name, dest=attr, action="store_true", default=False)

    ns, extra = p.parse_known_args(rest)

    # parse_known_args hands back everything it did not recognize. The point of
    # this file is that such a thing is a refusal, not a passthrough — that is
    # how `--allow-duplicate` or a `create` verb stays unreachable.
    #
    # Unconditional. The old form only refused `-`-prefixed leftovers, so a
    # non-flag token — `bin/mc assign <key> --to Dev Team` with the name
    # unquoted — was forwarded to the real CLI as `Team` and quietly landed on
    # whatever it happened to name. Positionals come from
    # `spec["positionals"]`; anything else here is neither a flag nor a
    # positional, and there is nowhere else for it to go.
    if extra:
        refuse(f"{verb} does not take extra arguments {extra!r} "
               f"(allowed flags: {sorted(spec['flags'])}; "
               f"positionals: {spec['positionals']})")
    for pos in spec["positionals"]:
        if getattr(ns, pos.replace("-", "_"), None) in (None, ""):
            refuse(f"{verb} needs <{pos}>")

    # The binary path is a lookup, not a call: resolving it first lets the
    # identity check below ask the server who this process is.
    try:
        mc = find_multica()
    except McError as exc:
        print(f"mc: {exc}", file=sys.stderr)
        return 2

    # Only `issue-create` without a parent needs the human-proxy answer, and
    # only ask when the answer can change the outcome — every other call would
    # pay a round trip to be told "no".
    human_proxy = False
    if verb == "issue-create" and not (str(getattr(ns, "parent", "") or "").strip()):
        human_proxy = resolve_human_proxy()

    argv_out = build_argv(verb, spec, ns, [t for t in extra if not t.startswith("-")],
                          human_proxy=human_proxy)

    # Depth guard, live: a parent that is itself a child would nest. A lookup
    # failure is not a pass — it is a refusal, because "could not check" is
    # exactly the state in which PAS-37 -> 40 -> 42 happened.
    #
    # Only when there IS a parent. A top-level create has none — that is the
    # human-proxy path — and running this guard anyway looked up the literal
    # key "None" and refused the very case the grant exists for. The guard is
    # about nesting depth; with no parent there is no depth to check.
    if verb == "issue-create" and str(getattr(ns, "parent", "") or "").strip():
        parent_key = str(ns.parent)
        record = fetch_issue_json(mc, parent_key)
        if record is None:
            print(f"mc: cannot read parent {parent_key!r} — refusing to create "
                  f"a child under an unverified parent", file=sys.stderr)
            return 2
        if parent_is_nested(record):
            grand = record.get("parent_issue_id")
            print(f"mc: parent {parent_key!r} is itself a child of {grand!r} — "
                  f"issue-create allows exactly one level of nesting",
                  file=sys.stderr)
            return 2

    rc = subprocess.run([mc, *argv_out], check=False).returncode

    # ── dual-write: a metadata write is a writeback ─────────────────────────
    # Same rule as bin/post-comment's, and for the same reason: the two layers
    # have to agree, and emitting the trace event from the path that does the
    # write means one action rather than two steps someone can forget in
    # between. Plan's six keys went into `bin/mc metadata` and never reached
    # the trace, so `gates/contract.py --agent plan --phase post` -- which
    # reads writebacks -- reported all six missing and bounced a compliant
    # run back to Plan. The design calls for both layers; this is the half
    # that was missing.
    #
    # Non-fatal: a writeback that fails must never undo a metadata write that
    # landed.
    if rc == 0 and verb == "metadata" and str(getattr(ns, "op", "")) == "set":
        _emit_metadata_writeback(str(ns.key), str(ns.value), str(ns.issue))
    return rc


def _emit_metadata_writeback(key: str, value: str, issue: str) -> None:
    """Record the metadata write on the trace, the layer the gates read."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    tools = os.path.join(root, "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    try:
        import trace_writer  # noqa: PLC0415 - lazy so mc works without the tree
        allowed = set(trace_writer.ALLOWED_ACTORS)
    except Exception:  # noqa: BLE001 - the writeback is best-effort
        allowed = {"human"}
    actor = (os.environ.get("QUANT_AGENT")
             or os.environ.get("MULTICA_AGENT_NAME") or "").strip().lower()
    if actor not in allowed:
        actor = "human"
    ws = (os.environ.get("QUANT_WORKSPACE")
          or os.environ.get("MULTICA_WORKSPACE") or ".")
    tw = os.path.join(root, "tools", "trace_writer.py")
    if not os.path.isfile(tw):
        return
    try:
        subprocess.run(
            [sys.executable, "-I", tw, "writeback",
             "--workspace", ws, "--actor", actor,
             "--field", key, "--value", value,
             "--issue-id", issue, "--target", "multica"],
            check=False, capture_output=True,
        )
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main())
