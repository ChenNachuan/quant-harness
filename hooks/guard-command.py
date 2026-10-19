#!/usr/bin/env python3
"""What a Bash command is allowed to say.

`hooks/guard-mention.sh` asks this before every Bash call. Three rules, all
about **command position** rather than about the text appearing anywhere:

  raw-multica   `multica <verb>` at the head of a command. An agent that can
                call the CLI directly can invent any action it offers — create
                a record, flip a status that enqueues work. `bin/mc` is the
                allow-list; this is the wall behind it.
  pr-to-main    `gh pr create` whose base is `main`/`master`, or that has no
                `--base` at all. G10 catches it at close-out; catching it at
                the call site is the difference between a refused command and
                a PR that has to be retargeted.
  human-only    `bin/gate-bypass`, `bin/prod-approve grant`, and a
                `trace_writer emit` that writes one of the three human
                decisions. Each of those stamps `--actor human`, so an agent
                that can invoke them manufactures the identity the decision
                rests on. A person runs them at a terminal, which this hook
                never sees — that is the line. Reading whether one is in force
                (`prod-approve check|ops`) stays open, because that is what an
                agent is told to do before acting.

All three must separate a real call from the string appearing as data:

    deny   multica issue status QUANT-1 done
    deny   multica issue create --title x --parent K --stage 2
    deny   FOO=bar multica issue get X
    deny   x && multica squad activity …
    deny   $(multica issue list)
    deny   bash -c 'multica issue get K'
    deny   if multica issue get K; then true; fi
    deny   timeout 30 multica issue get K
    deny   gh pr create --title "x" --base main
    deny   gh pr create --base="main" --title x
    deny   bin/gate-bypass set QUANT-1 --gate G3 …
    deny   bin/prod-approve grant QUANT-1 --operation backfill …
    allow  grep multica README.md
    allow  echo multica
    allow  bin/mc status QUANT-1 done
    allow  bin/mc issue-create --title x --parent QUANT-3 --stage 2
    allow  bin/mc children QUANT-3
    allow  gh pr create --base develop --title "x"
    allow  git push origin --delete agent/dev/x
    allow  python3 -c "import multica"
    allow  cat > notes.md <<'EOF' … multica issue create … EOF

So the matcher tokenises each command with `shlex`, which hands back the
values a quote was wrapping rather than discarding them, and tests the word in
command position. A command substitution or a `bash -c` payload is a fresh
command context and is checked too; a quoted string sitting anywhere else is
data and is not.

It is deliberately its own file with its own fixtures: this is the single
point the whole lockdown rests on, and a regex that almost works is worse
than one that is tested.

    python3 hooks/guard-command.py --check '<command>'    # 0 clean · 3 denied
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

# A wrapper's own arguments. `-u root` under sudo names a user, not a program;
# `timeout 30` names a duration. Without these the operand landed in command
# position and the call behind it was waved through.
VALUE_FLAGS = {
    "-u", "-g", "-p", "-r", "-t", "-C", "-U", "-h", "-d",          # sudo
    "-n", "-e", "-o", "-I", "-i", "-E", "-L", "-l", "-P", "-a", "-J",  # nice/xargs/stdbuf
    "-k", "-s", "-S",                                              # timeout
    "--signal", "--kill-after", "--user", "--group", "--adjustment",
    "--preserve-status",
}

# `timeout` is the one wrapper that takes a bare operand with no flag around it.
BARE_OPERAND_WRAPPERS = {"timeout", "stdbuf"}

# Shell keywords that land in command position and hide the call behind them.
SHELL_KEYWORDS = {"if", "then", "else", "elif", "fi", "while", "until", "do",
                  "done", "case", "esac", "for", "select", "function", "in",
                  "time", "{", "}", "(", ")", "!", "[[", "]]"}

# A shell that will run the string it is handed. python's `-c` is python.
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "ash"}

ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")

#: A human decision, taken at a terminal. These stamp `--actor human`, so an
#: agent that can invoke them manufactures the very identity the decision
#: rests on. `docs/decisions.md` #7 records the same weakness on a typed
#: `--actor human`: an identity the caller can write is not an identity.
HUMAN_ONLY_TOOLS = {"gate-bypass"}
HUMAN_ONLY_VERBS = {"prod-approve": {"grant"}}
HUMAN_ONLY_TRACE_ACTIONS = {"gate_bypass_set", "gate_bypass_cleared",
                            "prod_op_approved"}
TRACE_WRITER_NAMES = {"trace_writer.py", "trace_writer"}

HUMAN_ONLY_WHY = (
    "This is a human decision and an agent may not take it. A person waives a "
    "gate or clears a production operation at a terminal; an agent that could "
    "run this would be minting its own `--actor human`.\n\n"
    "  gate a run is stuck on  -> raise it with bin/post-comment and let a "
    "person run `bin/gate-bypass`\n"
    "  a production operation -> `bin/prod-approve check <op>` first, and a "
    "person grants it\n\n"
    "Reason: both stamp `--actor human`, and an identity the caller can type "
    "is not an identity.")


def _is_flag(t: str) -> bool:
    return t.startswith("-") and t != "-"


def _is_redirection(t: str) -> bool:
    """`>out.log`, `2>&1`, `<f`, `&>f` — not a program."""
    if not t:
        return False
    if t[0] in "<>":
        return True
    return bool(re.match(r"^\d+(>>?|<<-?|>&|&>>?|<>|>\|)", t))


def strip_heredocs(cmd: str) -> str:
    """Blank out heredoc bodies.

    A heredoc body is documentation. Reading it as command positions means
    writing down a forbidden form is itself forbidden — the one thing the
    whole tool promises not to do.
    """
    lines = cmd.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        out.append(lines[i])
        m = re.search(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", lines[i])
        if m:
            delim = m.group(2)
            i += 1
            while i < len(lines) and lines[i].strip() != delim:
                i += 1
            if i < len(lines):
                out.append(lines[i])
        i += 1
    return "\n".join(out)


def split_commands(cmd: str) -> list[str]:
    """Split on shell separators outside quotes and heredocs."""
    cmd = strip_heredocs(cmd)
    segs: list[str] = []
    cur: list[str] = []
    quote = None
    i, n = 0, len(cmd)
    while i < n:
        ch = cmd[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and quote != "'" and i + 1 < n:
                cur.append(cmd[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"`":
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "#":
            while i < n and cmd[i] != "\n":
                i += 1
            continue
        if cmd.startswith("&&", i) or cmd.startswith("||", i):
            segs.append("".join(cur))
            cur = []
            i += 2
            continue
        if ch == "|" and not cmd.startswith("|", i + 1):
            segs.append("".join(cur))
            cur = []
            i += 1
            continue
        if ch == ";":
            segs.append("".join(cur))
            cur = []
            i += 1
            continue
        if ch == "&":
            # `&>` and `>&`/`<&` are redirections, not backgrounding.
            if i + 1 < n and cmd[i + 1] == ">":
                cur.append(ch)
                i += 1
                continue
            if cur and cur[-1] in "<>":
                cur.append(ch)
                i += 1
                continue
            segs.append("".join(cur))
            cur = []
            i += 1
            continue
        if ch == "\n":
            segs.append("".join(cur))
            cur = []
            i += 1
            continue
        cur.append(ch)
        i += 1
    segs.append("".join(cur))
    return segs


def substitutions(cmd: str) -> list[str]:
    """Text inside `$( … )` and backticks — each is its own command context."""
    out: list[str] = []
    i, n = 0, len(cmd)
    quote = None
    while i < n:
        ch = cmd[i]
        if quote:
            if ch == "\\" and quote != "'" and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
            i += 1
            continue
        if ch == "`":
            j = cmd.find("`", i + 1)
            if j == -1:
                break
            out.append(cmd[i + 1:j])
            i = j + 1
            continue
        if cmd.startswith("$(", i):
            depth, j, buf = 1, i + 2, []
            while j < n and depth:
                if cmd[j] == "(":
                    depth += 1
                elif cmd[j] == ")":
                    depth -= 1
                if depth:
                    buf.append(cmd[j])
                j += 1
            out.append("".join(buf))
            i = j
            continue
        if ch == "#":
            while i < n and cmd[i] != "\n":
                i += 1
            continue
        i += 1
    return out


def tokenize(segment: str) -> list[str]:
    try:
        return shlex.split(segment, comments=True, posix=True)
    except ValueError:
        return segment.split()


def command_word(segment: str) -> str:
    """The word in command position, after assignments, wrappers and their operands."""
    toks = tokenize(segment)
    i = 0
    pending_value = False
    bare_operand = False
    while i < len(toks):
        t = toks[i]
        if pending_value:
            # the operand of a flag we just skipped, e.g. sudo's `-u root`
            pending_value = False
            i += 1
            continue
        if ASSIGN_RE.match(t) and "=" in t:
            i += 1
            continue
        if _is_redirection(t):
            i += 1
            continue
        if _is_flag(t):
            # `-u`/`-n` swallow the next token; `-n1` swallowed its own value.
            name = t.split("=", 1)[0]
            if name in VALUE_FLAGS and "=" not in t:
                pending_value = True
            i += 1
            continue
        if t in SHELL_KEYWORDS:
            i += 1
            continue
        if t in PREFIX_WORDS:
            if t == "command" and i + 1 < len(toks) and toks[i + 1] in ("-v", "-V"):
                # `command -v X` is a lookup, not a call.
                return ""
            bare_operand = t in BARE_OPERAND_WRAPPERS
            i += 1
            continue
        if bare_operand:
            # `timeout 30 multica …` — the duration, not a program.
            bare_operand = False
            i += 1
            continue
        return t
    return ""


def _basename(word: str) -> str:
    return word.rsplit("/", 1)[-1]


def shell_payload(toks: list[str]) -> str | None:
    """The script inside `bash -c '…'`, or None when this is not that shape."""
    if not toks:
        return None
    if _basename(toks[0]) not in SHELLS:
        return None
    for i, t in enumerate(toks[1:], 1):
        if t == "--":
            break
        if _is_flag(t):
            if "c" in t.lstrip("-").split("=", 1)[0]:
                return toks[i + 1] if i + 1 < len(toks) else ""
            continue
        break
    return None


def _pr_base(toks: list[str]) -> str | None:
    """The value of --base / -B, or None when it was never given."""
    i = 0
    while i < len(toks):
        t = toks[i]
        if t in ("--base", "-B") and i + 1 < len(toks):
            return toks[i + 1] or None
        if t.startswith("--base="):
            return t.split("=", 1)[1] or None
        if t.startswith("-B") and len(t) > 2:
            return t[2:] or None
        i += 1
    return None


def _is_pr_create(toks: list[str]) -> bool:
    if not toks or _basename(toks[0]) != "gh":
        return False
    for i in range(len(toks) - 1):
        if toks[i] == "pr" and toks[i + 1] == "create":
            return True
    return False


def _runs_human_decision(toks: list[str], word: str) -> bool:
    """Is this command one of the human decisions above?

    `bash bin/gate-bypass …` runs the script just as surely as `bin/gate-bypass`,
    so an interpreter is unwrapped before the name is compared.
    """
    base = _basename(word)
    rest = toks
    if base in SHELLS and not any(_is_flag(t) and "c" in t.lstrip("-").split("=", 1)[0]
                                  for t in toks[1:2]):
        for t in toks[1:]:
            if not _is_flag(t):
                base = _basename(t)
                rest = toks[toks.index(t):]
                break

    if base in HUMAN_ONLY_TOOLS:
        return True
    forbidden = HUMAN_ONLY_VERBS.get(base)
    if forbidden and any(t in forbidden for t in rest[1:]):
        return True
    if any(_basename(t) in TRACE_WRITER_NAMES for t in rest):
        for i, t in enumerate(rest):
            if t == "--action" and i + 1 < len(rest) \
                    and rest[i + 1] in HUMAN_ONLY_TRACE_ACTIONS:
                return True
    return False


def check(cmd: str) -> tuple[str, str]:
    """Return (rule, why) when the command is denied, else ("", "")."""
    verdict = _check_text(cmd)
    if verdict[0]:
        return verdict
    for sub in substitutions(cmd):
        verdict = _check_text(sub)
        if verdict[0]:
            return verdict
    return ("", "")


def _check_text(cmd: str) -> tuple[str, str]:
    for seg in split_commands(cmd):
        toks = tokenize(seg)
        if not toks:
            continue

        payload = shell_payload(toks)
        if payload is not None:
            verdict = check(payload)
            if verdict[0]:
                return verdict
            continue

        word = command_word(seg)
        if not word:
            continue
        base = _basename(word)

        if _runs_human_decision(toks, word):
            return ("human-only", HUMAN_ONLY_WHY)

        if base == "multica":
            return ("raw-multica",
                    "A raw `multica` call is refused. The verb set an agent may "
                    "use is `bin/mc`, out of set is exit 2:\n\n"
                    "  bin/mc issue-get, comment-list, status, assign, "
                    "metadata, activity, runs, children, issue-create\n\n"
                    "Reason: `multica` can create records, flip a status that "
                    "enqueues work, and assign someone who is already busy. "
                    "`bin/mc` cannot.")

        if _is_pr_create(toks):
            base_val = _pr_base(toks)
            if base_val is None:
                return ("pr-to-main",
                        "`gh pr create` needs an explicit --base. Base your PR on "
                        "the integration branch:\n\n"
                        "  gh pr create --base develop --head <branch> …")
            target = base_val[len("refs/heads/"):] if base_val.startswith("refs/heads/") else base_val
            # An empty or flag-shaped operand means --base never got its value,
            # which is the same thing as no --base at all.
            if not target or target.startswith("-"):
                return ("pr-to-main",
                        "`gh pr create` needs an explicit --base. Base your PR on "
                        "the integration branch:\n\n"
                        "  gh pr create --base develop --head <branch> …")
            if target.lower() in FORBIDDEN_BASES:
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

        # ── shell keywords and redirections occupy command position ─────────
        # `if`, `!`, `{`, `>out.log` sit where a program name would, and the
        # real call is behind them. All five are valid Bash that invokes
        # multica; all five were allowed.
        ("if multica issue status K done; then true; fi", "raw-multica"),
        ("! multica issue get K", "raw-multica"),
        ("{ multica issue create --title x; }", "raw-multica"),
        (">out.log multica issue get K", "raw-multica"),
        ("2>&1 multica issue get K", "raw-multica"),

        # ── wrapper operands, not wrapper names ─────────────────────────────
        # `timeout 30 multica …` made `30` the command word and was allowed.
        # `env A=1` and `nohup` already worked because the assignment is
        # skipped and nohup takes no operand.
        ("timeout 30 multica issue status K done", "raw-multica"),
        ("sudo -u root multica issue create --title x", "raw-multica"),
        ("nice -n 10 multica issue get K", "raw-multica"),
        ("xargs -n1 multica issue get K", "raw-multica"),

        # ── a quoted value is still a value ─────────────────────────────────
        # `strip_noise` deleted the quotes *and their content*, so `--base="main"`
        # left an empty operand and the pr-to-main rule passed it. Ordinary
        # ways of writing a gh invocation, all three of them.
        ('gh pr create --title x --base="main"', "pr-to-main"),
        ('gh pr create --base "main" --title x', "pr-to-main"),
        ("gh pr create --base='main' --title x", "pr-to-main"),
        ('gh pr create --base "develop" --title x', ""),
        ("gh pr create -B main --title x", "pr-to-main"),
        ("gh pr create -B develop --title x", ""),
        ("gh pr create --base refs/heads/main --title x", "pr-to-main"),
        ("/usr/bin/gh pr create --base main", "pr-to-main"),

        # ── quoting does not make a command inert ───────────────────────────
        # `bash -c '…'`, backticks and `$(…)` all execute what they contain.
        # They were allowed because the payload sat inside quotes.
        ("bash -c 'multica issue status K done'", "raw-multica"),
        ('sh -lc "multica issue get K"', "raw-multica"),
        ("bash -c \"multica issue get K\"", "raw-multica"),
        ("`multica issue get K`", "raw-multica"),
        ("echo $(multica issue list)", "raw-multica"),
        # …but python's -c payload is python, not shell.
        ('python3 -c "import multica"', ""),
        ('python3 -c "print(\'multica issue get\')"', ""),

        # ── quoting a forbidden form is data, not a call ────────────────────
        # A heredoc body is documentation. Denied, it wedges every run that
        # writes down what is not allowed.
        ("cat > notes.md <<'EOF'\nmultica issue create --title x\nEOF", ""),
        ('grep -rn "issue comment add" docs/', ""),
        ("git log --grep='multica issue status'", ""),

        # ── a human decision is not an agent's to make ──────────────────────
        # `bin/gate-bypass` waives a gate and `prod-approve grant` clears a
        # production operation; both stamp `--actor human`, so an agent that
        # can invoke either mints the human decision itself. A person runs
        # these at a terminal, which this hook never sees — that is the line.
        ("bin/gate-bypass set QUANT-1 --gate G3 --by n --reason r --evidence e "
         "--expires-at 2099-01-01", "human-only"),
        ("/opt/harness/bin/gate-bypass clear QUANT-1 --gate G3 --by n", "human-only"),
        ("bash bin/gate-bypass set QUANT-1 --gate G3 --by n", "human-only"),
        ("bin/prod-approve grant QUANT-1 --operation backfill --by n "
         "--reason r --ticket T-1 --expires-at 2099-01-01", "human-only"),
        ("python3 tools/trace_writer.py emit --actor human "
         "--action gate_bypass_set --data '{}'", "human-only"),
        ("python3 -I tools/trace_writer.py emit --action prod_op_approved "
         "--data '{}'", "human-only"),
        # …but reading whether one is in force is exactly what an agent is
        # told to do before acting, and the other trace verbs are the agent's
        # own evidence.
        ("bin/prod-approve check backfill", ""),
        ("bin/prod-approve ops", ""),
        ("python3 tools/trace_writer.py emit --action code_changed --data '{}'", ""),
        ("python3 tools/trace_writer.py test-run --actor dev --cmd pytest", ""),
        ("grep gate-bypass rules/agent-quantities-principles.md", ""),
        ("cat docs/notes-on-gate-bypass.md", ""),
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
        # **3** is the verdict and nothing else. Python exits 1 on an
        # uncaught exception, so 1 cannot also mean "denied" — the caller
        # would read a traceback as a policy refusal and, with a blocking
        # hook, wedge the session.
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
