#!/usr/bin/env bash
# PreToolUse / Bash — the mention gate.
#
# A Multica mention is a side effect: [@Name](mention://agent/<uuid>) enqueues
# work and costs money, while a bare @Name is inert text that looks like a
# delegation and wakes nobody. CLAUDE.md cannot stop a model from writing one
# — instructions are context, not enforcement — so this hook is the enforcement.
#
# Three rules:
#
#   0. A raw `multica <verb>` in command position is denied — `bin/mc` is the
#      allow-list — and so is `gh pr create` aimed at main or with no --base.
#      The matcher is `guard-command.py`, which has its own fixtures.
#   1. Direct `multica issue comment add|update` is denied. There is exactly one
#      path to a comment, bin/post-comment, so there is exactly one place the
#      mention check has to be right.
#   2. bin/post-comment is allowed, but its body is re-checked here first
#      (defense in depth; post-comment checks again before posting).
#
# Anything else passes through untouched — a hook that fails closed on unrelated
# Bash would wedge every agent run.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MENTION="$(cd "$HERE/../bin" 2>/dev/null && pwd)/mention"
[ -x "$MENTION" ] || MENTION="$HERE/../bin/mention"

# ── allow: emit nothing and exit 0 ───────────────────────────────────────────
# The trace is proof of life: with nothing but a successful run to look at, a
# PreToolUse hook that never ran is indistinguishable from one that allowed.
# One append-only line settles it. A trace failure must never change the verdict.
trace() {
  local verdict="$1" detail="${2-}"
  local dir="${QUANT_CONTEXT_DIR:-}"
  if [ -z "$dir" ] && [ -x "$HERE/../bin/ctx" ]; then
    dir="$("$HERE/../bin/ctx" dir 2>/dev/null || true)"
  fi
  dir="${dir:-$HOME/multica-issue-context}"
  mkdir -p "$dir" 2>/dev/null || return 0
  printf '%s\tpretool\tverdict=%s\t%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$verdict" "$detail" \
    >> "$dir/.hook-trace.log" 2>/dev/null || return 0
  return 0
}

allow() { exit 0; }

# ── deny: the PreToolUse JSON form, so the reason reaches the model ──────────
deny() {
  local reason="$1"
  trace deny "$(printf '%s' "$reason" | head -1 | cut -c1-60)"
  python3 -I -c '
import json, sys
print(json.dumps({
    "hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": sys.argv[1],
    }
}))
' "$reason"
  exit 0
}

# Unreadable or unexpected input is not a policy violation. Fail open here and
# rely on rule 2 inside post-comment.
#
# The read is bounded on purpose. Claude Code writes the payload and closes the
# pipe; a plain `cat` waits for EOF, so an open or wedged stdin would hang the
# hook until its timeout — and with onFailure:"block" that would deny every Bash
# tool call in the session. Two and a half seconds is far more than a payload
# needs and far less than that.
INPUT="$(python3 -I -c '
import os, select, sys, time
buf = b""
end = time.time() + 2.5
while time.time() < end:
    r, _, _ = select.select([0], [], [], 0.2)
    if not r:
        if buf:
            break
        continue
    try:
        chunk = os.read(0, 65536)
    except OSError:
        break
    if not chunk:
        break
    buf += chunk
    if len(buf) > 1048576:
        break
sys.stdout.buffer.write(buf)
' 2>/dev/null || true)"
if [ -z "$INPUT" ]; then
  trace allow "empty-input"
  allow
fi

COMMAND="$(printf '%s' "$INPUT" | python3 -I -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    raise SystemExit(0)
ti = d.get("tool_input") or {}
if isinstance(ti, dict):
    cmd = ti.get("command")
    if isinstance(cmd, str):
        sys.stdout.write(cmd)
' 2>/dev/null || true)"
if [ -z "$COMMAND" ]; then
  trace allow "no-command"
  allow
fi

# ── rule 0: command position — raw `multica`, and PRs aimed at main ─────────
# `bin/mc` is the only verb set an agent gets, and `gh pr create` has to name
# the integration branch. Both are about what the command *is*, not about the
# text appearing anywhere: `grep multica README.md` is not a multica call.
#
# The matcher lives in its own file with its own fixtures because the whole
# lockdown rests on it. Fail open on a matcher error: a broken hook that
# blocks every Bash call is worse than one that is briefly wrong.
#
# Exit codes have to be unambiguous for that to work. Python exits 1 on an
# uncaught exception, so 1 cannot also mean "denied" — a traceback would be
# read as a policy refusal and, with a blocking hook, would wedge the session.
# The matcher reserves **3** for its verdict and leaves 1/2 to the interpreter.
if [ -x "$HERE/guard-command.py" ] || [ -f "$HERE/guard-command.py" ]; then
  set +e
  DENY_REASON="$(python3 -I "$HERE/guard-command.py" --check "$COMMAND" 2>&1)"
  GC_RC=$?
  set -e
  if [ "$GC_RC" -eq 3 ]; then
    deny "${DENY_REASON:-command refused}"
  elif [ "$GC_RC" -ne 0 ]; then
    trace allow "guard-command-error rc=$GC_RC"
  fi
fi

# ── rule 1: no direct comment writes ────────────────────────────────────────
# Matches `multica … comment … add|update`, `$M … comment … add|update`, and a
# bare `issue comment add`. post-comment's own command line never contains that
# text — it shells out to multica from inside the script — so this cannot
# false-positive on the sanctioned path.
#
# Matched against a copy with quotes removed, not the verbatim line. With the
# quotes intact, *documenting* the forbidden form was itself forbidden:
# `grep -rn "issue comment add" docs/` and `git log --grep='multica issue comment add'`
# both tripped this rule. A quoted span is data. (The raw-multica rule above is
# about command position, so an actual `multica issue comment add` is refused
# there whether or not its arguments are quoted.)
CMD_BARE="$(printf '%s' "$COMMAND" | sed -e "s/'[^']*'//g" -e 's/"[^"]*"//g')"
if printf '%s' "$CMD_BARE" | grep -Eq 'issue[[:space:]]+comment[[:space:]]+(add|update)\b' \
   || printf '%s' "$CMD_BARE" | grep -Eq 'multica[^&|;]*comment[^&|;]*\b(add|update)\b'; then
  deny "Direct comment writes are gated. Post through the one sanctioned path instead:

  bin/post-comment <issue-key> --content-file ./reply.md --agent <you> --action <updated|...>

Reason: a comment may carry @-mentions, and a mention is an action. Bare @Name
text posts fine and silently wakes nobody. bin/post-comment refuses a body with
one and writes the ctx log entry the Stop hook checks."
fi

# ── rule 2: re-check the body of a post-comment call ────────────────────────
case "$COMMAND" in
  *post-comment*)
    BODY=""
    if printf '%s' "$COMMAND" | grep -q -- '--content-file'; then
      BODY="$(printf '%s' "$COMMAND" | python3 -I -c '
import re, shlex, sys
cmd = sys.stdin.read()
toks = shlex.split(cmd, comments=False, posix=True)
for i, t in enumerate(toks):
    if t == "--content-file" and i + 1 < len(toks):
        print(toks[i + 1]); break
' 2>/dev/null || true)"
    fi

    if [ -n "$BODY" ] && [ -f "$BODY" ]; then
      # --cached: the gate must never stall on a roster fetch. A missing
      # roster still catches @all and any name already on disk.
      if ! MENTION_CACHED=1 "$MENTION" check --cached "$BODY" >/dev/null 2>&1; then
        REASON="$(MENTION_CACHED=1 "$MENTION" check --cached "$BODY" 2>&1 || true)"
        deny "${REASON:-body carries a bare @Name}"
      fi
    fi
    ;;
esac

trace allow "clean"
allow
