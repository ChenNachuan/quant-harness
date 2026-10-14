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
    bin/mc status       <key> <status> [--start]
    bin/mc assign       <key> --to <name> [--start]
    bin/mc metadata     <key> set <k> <v> | del <k>
    bin/mc activity     <issue-id> <action|no_action|failed> [--reason "..."]
    bin/mc runs         <key>

Anything else prints the closed set and exits 2 — the same refusal style as
`tools/trace_writer.ACTION_SCHEMA`.

`multica` is resolved only when a command is actually run, so every gate and
every fixture here works without a login. `--output json` is accepted on the
read verbs and passed through: a caller that wants raw JSON can have it, and
one that wants to create a record cannot.
"""

from __future__ import annotations

import argparse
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
        "positionals": ["key", "op"],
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
    "--before-id", "--reason",
}
META_OPS = {"set": "set", "del": "delete", "delete": "delete"}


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


def build_argv(verb: str, spec: dict, args: argparse.Namespace, extra: list[str]) -> list[str]:
    """Turn the closed shape into the underlying multica command."""
    out = list(spec["impl"])

    for pos in spec["positionals"]:
        out.append(str(getattr(args, pos.replace("-", "_"))))

    if verb == "metadata":
        op = META_OPS.get(str(args.op))
        if not op:
            refuse(f"metadata op must be one of {sorted(META_OPS)}, got {args.op!r}")
        if op == "set":
            if not args.key or args.value is None:
                refuse("metadata set needs --key and --value")
            out += ["set", "--key", args.key, "--value", str(args.value)]
            if args.type:
                out += ["--type", args.type]
        else:
            if not args.key:
                refuse("metadata del needs --key")
            out += ["delete", "--key", args.key]
        return out + extra

    if verb == "status" and args.status not in STATUS_VALUES:
        refuse(f"status must be one of {sorted(STATUS_VALUES)}, got {args.status!r}")
    if verb == "activity" and args.verdict not in ACTIVITY_VALUES:
        refuse(f"activity verdict must be one of {sorted(ACTIVITY_VALUES)}, got {args.verdict!r}")
    if verb == "assign" and not (args.to or args.to_id or args.unassign):
        refuse("assign needs --to, --to-id or --unassign")

    for name in sorted(spec["flags"]):
        attr = name.lstrip("-").replace("-", "_")
        if not hasattr(args, attr):
            continue
        val = getattr(args, attr)
        if val is None or val is False:
            continue
        out.append(name)
        if val is not True:
            out.append(str(val))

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
    for raw in extra:
        if raw.startswith("-"):
            refuse(f"{verb} does not take {raw!r} (allowed: {sorted(spec['flags'])})")
    for pos in spec["positionals"]:
        if getattr(ns, pos.replace("-", "_"), None) in (None, ""):
            refuse(f"{verb} needs <{pos}>")

    argv_out = build_argv(verb, spec, ns, [t for t in extra if not t.startswith("-")])

    try:
        mc = find_multica()
    except McError as exc:
        print(f"mc: {exc}", file=sys.stderr)
        return 2

    return subprocess.run([mc, *argv_out], check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
