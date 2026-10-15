#!/usr/bin/env python3
"""What a Bash command is allowed to say.

`hooks/guard-mention.sh` asks this before every Bash call. Two rules, both
about **command position** rather than about the text appearing anywhere:

  raw-multica   `multica <verb>` at the head of a command. An agent that can
                call the CLI directly can invent any action it offers — create
                a record, flip a status that enqueues work. `bin/mc` is the
                allow-list; this is the wall behind it.
  pr-to-main    `gh pr create` whose base is `main`/`master`, or that has no
                `--base` at all. G10 catches it at close-out; catching it at
                the call site is the difference between a refused command and
                a PR that has to be retargeted.

Both must separate a real call from the string appearing as data:

    deny   multica issue status QUANT-1 done
    deny   multica issue create --title x --parent K --stage 2
    deny   FOO=bar multica issue get X
    deny   x && multica squad activity …
    deny   $(multica issue list)
    deny   gh pr create --title "x" --base main
    allow  grep multica README.md
    allow  echo multica
    allow  bin/mc status QUANT-1 done
    allow  bin/mc issue-create --title x --parent QUANT-3 --stage 2
    allow  bin/mc children QUANT-3
    allow  gh pr create --base develop --title "x"
    allow  git push origin --delete agent/dev/x
    allow  python3 -c "import multica"

So the matcher tokenises the command, drops quoted strings and comments, then
tests each command position. It is deliberately its own file with its own
fixtures: this is the single point the whole lockdown rests on, and a regex
that almost works is worse than one that is tested.

    python3 hooks/guard-command.py --check '<command>'    # 0 clean · 1 denied
    python3 hooks/guard-command.py --self-test
"""

from __future__ import annotations

import argparse
import re
import shlex
import sys

FORBIDDEN_BASES = {"main", "master"}

# Words that sit before a real command without being one. `env A=1 multica x`
# is still a multica call; `nohup multica x` likewise.
PREFIX_WORDS = {"env", "exec", "command", "builtin", "nohup", "time", "sudo",
                "nice", "timeout", "stdbuf", "xargs", "-"}

ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
PR_CREATE_RE = re.compile(r"^gh(\s+\S+)*\s+pr\s+create\b")


def strip_noise(cmd: str) -> str:
    """Remove quoted strings, comments and ANSI-ish noise.

    A string is data. `echo "multica issue get"` must not trip the matcher,
    and `grep multica README.md` has `multica` as an argument, not a command.
    """
    out = []
    i, n = 0, len(cmd)
    quote = None
    while i < n:
        ch = cmd[i]
        if quote:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            continue
        if ch == "#":
            while i < n and cmd[i] != "\n":
                i += 1
            continue
        # a command substitution opens a fresh command context
        if cmd.startswith("$(", i):
            out.append(" ")
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def split_commands(cmd: str) -> list[str]:
    """Split on shell separators so each segment gets its own command check."""
    return re.split(r"(?:&&|\|\||[;|&\n]|\$\(|\()`?", strip_noise(cmd))


def command_word(segment: str) -> str:
    """The word in command position, after assignments and prefix words."""
    try:
        toks = shlex.split(segment, comments=False, posix=True)
    except ValueError:
        toks = segment.split()
    i = 0
    while i < len(toks):
        t = toks[i]
        if ASSIGN_RE.match(t) and "=" in t:
            i += 1
            continue
        if t in PREFIX_WORDS:
            i += 1
            # `env -i A=1` / `command -v` consume a following token sometimes;
            # harmless to over-consume here because we only look at what is
            # left, and the real command is always after them.
            continue
        return t
    return ""


def _basename(word: str) -> str:
    return word.rsplit("/", 1)[-1]


def check(cmd: str) -> tuple[str, str]:
    """Return (rule, why) when the command is denied, else ("", "")."""
    for seg in split_commands(cmd):
        word = command_word(seg)
        if not word:
            continue
        base = _basename(word)

        if base == "multica":
            return ("raw-multica",
                    "A raw `multica` call is refused. The verb set an agent may "
                    "use is `bin/mc`, out of set is exit 2:\n\n"
                    "  bin/mc issue-get|comment-list|status|assign|metadata|activity|runs\n\n"
                    "Reason: `multica` can create records, flip a status that enqueues "
                    "work, and assign someone who is already busy. `bin/mc` cannot.")

        if base == "gh" and PR_CREATE_RE.search(" ".join(seg.split())):
            toks = seg.split()
            base_val = None
            for i, t in enumerate(toks):
                if t == "--base" and i + 1 < len(toks):
                    base_val = toks[i + 1]
                elif t.startswith("--base="):
                    base_val = t.split("=", 1)[1]
            if base_val is None:
                return ("pr-to-main",
                        "`gh pr create` needs an explicit --base. Base your PR on "
                        "the integration branch:\n\n"
                        "  gh pr create --base develop --head <branch> …")
            if base_val.lower() in FORBIDDEN_BASES:
                return ("pr-to-main",
                        f"`gh pr create --base {base_val}` is refused. main is not "
                        "a delivery route — base your PR on the integration branch:\n\n"
                        "  gh pr create --base develop --head <branch> …")
    return ("", "")


def self_test() -> int:
    cases = [
        ("multica issue status QUANT-1 done", "raw-multica"),
        ("FOO=bar multica issue get X", "raw-multica"),
        ("x && multica squad activity 123 no_action", "raw-multica"),
        ("$(multica issue list)", "raw-multica"),
        ("env MULTICA_BIN=x multica issue runs K", "raw-multica"),
        ("nohup multica issue get K &", "raw-multica"),
        ("/usr/local/bin/multica issue get K", "raw-multica"),
        ("multica issue comment add K --content-file ./r.md", "raw-multica"),
        ("multica issue create --title x --parent K --stage 2", "raw-multica"),
        ("grep multica README.md", ""),
        ("echo multica", ""),
        ("bin/mc status QUANT-1 done", ""),
        ("bin/mc issue-create --title x --parent QUANT-3 --stage 2", ""),
        ("bin/mc children QUANT-3", ""),
        ("python3 -c \"import multica\"", ""),
        ("cat multica.txt", ""),
        ("command -v multica", ""),
        ("ls multica/", ""),
        ("gh pr create --title x --base main", "pr-to-main"),
        ("gh pr create --base master --title x", "pr-to-main"),
        ("gh pr create --title x --base=main", "pr-to-main"),
        ("gh pr create --title x", "pr-to-main"),
        ("grep 'gh pr create' README.md", ""),
        ("gh pr create --base develop --title x", ""),
        ("gh pr view 12 --json state", ""),
        ("git push origin HEAD:refs/heads/develop", ""),
        ("git push origin --delete agent/dev/QUANT-18-x", ""),
    ]
    failed = 0
    for cmd, want in cases:
        rule, _ = check(cmd)
        ok = (rule or "") == want
        print(f"{'ok  ' if ok else 'FAIL'} [{want or 'allow':11s}] {cmd[:64]}")
        if not ok:
            failed += 1
    print(f"\n{'ok' if failed == 0 else 'FAIL'}: {failed} failing fixture(s)")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="guard-command")
    p.add_argument("--check", help="the Bash command to judge")
    p.add_argument("--self-test", action="store_true")
    a = p.parse_args(argv)

    if a.self_test:
        return self_test()
    if a.check is None:
        print("guard-command: need --check or --self-test", file=sys.stderr)
        return 2
    rule, why = check(a.check)
    if rule:
        print(f"guard-command: denied ({rule})\n\n{why}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
