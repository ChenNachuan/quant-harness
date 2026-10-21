#!/usr/bin/env bash
# Stop — the workflow-completeness gate.
#
# A run that worked leaves a trace. Without a gate, "done" is whatever the model
# asserts, and an agent can end a turn having posted nothing, written nothing,
# and left the next agent with no idea what happened. This hook refuses to end
# a Multica issue run unless bin/ctx has a log entry for that run's task id.
#
# Scope: only runs Multica started on an issue. A chat session has no issue_id
# in the task-context marker, so Mika's conversations are untouched.
#
# Why there is no `onFailure: "block"` on this hook: that key is real
# (Claude Code v2.1.295+, `command`/`http` hooks), and it is what makes a
# *PreToolUse* timeout fail closed — `hooks/guard-mention.sh` relies on it.
# It has **no effect on `Stop`**, so a timeout here is fail-open whatever the
# settings say. That is deliberate: a Stop hook that blocks forever with no way
# out is worse than a run that ends without a log entry, which is what the
# circuit breaker below is for. Do not add the key expecting it to gate this.
set -euo pipefail

# A Stop hook that crashes must not wedge the turn: allow and say so. The
# PreToolUse gate is the opposite trade-off (onFailure:"block" — fail closed on
# writes); here the cost of a false block is an agent that cannot finish.
_on_error() {
  echo "require-context: internal error — allowing the turn to end" >&2
  exit 0
}
trap _on_error ERR

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Proof of life. A Stop gate that cannot be observed is indistinguishable from
# a Stop gate that never runs: nothing about a successful run shows whether the
# hook fired, so an agent that skips its trace looks exactly like one that
# logged and passed. One append-only line per invocation settles it. A failure
# here must never block the hook's own decision.
trace() {
  local verdict="$1" detail="${2-}"
  local dir="${QUANT_CONTEXT_DIR:-}"
  if [ -z "$dir" ] && [ -x "$HERE/../bin/ctx" ]; then
    dir="$("$HERE/../bin/ctx" dir 2>/dev/null || true)"
  fi
  dir="${dir:-$HOME/multica-issue-context}"
  mkdir -p "$dir" 2>/dev/null || return 0
  printf '%s\tstop\ttask=%s\tverdict=%s\t%s\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${MULTICA_TASK_ID:-?}" "$verdict" "$detail" \
    >> "$dir/.hook-trace.log" 2>/dev/null || return 0
  return 0
}
CTX="$(cd "$HERE/../bin" 2>/dev/null && pwd)/ctx"
[ -x "$CTX" ] || CTX="$HERE/../bin/ctx"

# Safety valve. Blocking forever with no way out is worse than a run that ends
# without a log entry, so after MAX_BLOCKS rejections for the same task we let
# the turn end and say so loudly. This is a circuit breaker, not a bypass: the
# model is told exactly what to write and simply failed to.
MAX_BLOCKS=5

# Bounded read: a plain `cat` waits for EOF and would hang the Stop hook on an
# open stdin. See the same block in guard-mention.sh.
#
# Drained to /dev/null, not captured. The value is discarded on purpose -- the
# drain is the point -- and capturing it ran a subshell plus a shell-string copy
# of up to 1MB on every single Stop to build a variable nobody reads. This
# still spawns python: it is the only reliable bounded read that survives a
# non-EOF-ing stdin, and the alternatives (`head`, `dd`) have no timeout.
python3 -I -c '
import os, select, time
end = time.time() + 2.5
while time.time() < end:
    r, _, _ = select.select([0], [], [], 0.2)
    if not r:
        continue
    try:
        chunk = os.read(0, 65536)
    except OSError:
        break
    if not chunk:
        break
    if time.time() > end:
        break
' >/dev/null 2>&1 || true

# ── find the issue this run belongs to ──────────────────────────────────────
# Multica plants .multica/daemon_task_context.json in the task workdir and
# again at the workspaces root. The CLI finds it by walking up from cwd; we do
# the same, and take the first marker owned by the daemon.
find_marker() {
  local dir="$PWD" root
  while :; do
    if [ -f "$dir/.multica/daemon_task_context.json" ]; then
      printf '%s\n' "$dir/.multica/daemon_task_context.json"
      return 0
    fi
    [ "$dir" = "/" ] && break
    dir="$(dirname "$dir")"
  done
  root="${MULTICA_WORKSPACES_ROOT:-}"
  if [ -n "$root" ] && [ -f "$root/.multica/daemon_task_context.json" ]; then
    printf '%s\n' "$root/.multica/daemon_task_context.json"
    return 0
  fi
  return 1
}

MARKER="$(find_marker || true)"

ISSUE_ID=""
AGENT_ID=""
if [ -n "$MARKER" ]; then
  eval "$(python3 -I -c '
import json, shlex, sys
try:
    d = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    raise SystemExit(0)
if d.get("managed_by") != "multica-daemon-task":
    raise SystemExit(0)
print("ISSUE_ID=" + shlex.quote(str(d.get("issue_id") or "")))
print("AGENT_ID=" + shlex.quote(str(d.get("agent_id") or "")))
' "$MARKER" 2>/dev/null || true)"
fi

# Not a Multica issue run (chat, local shell, no marker). Nothing to gate.
if [ -z "$ISSUE_ID" ]; then
  trace allow "no-issue"
  exit 0
fi

TASK_ID="${MULTICA_TASK_ID:-}"
if [ -z "$TASK_ID" ]; then
  # No task id means we cannot tell one run from another; don't wedge the turn.
  trace allow "no-task-id"
  exit 0
fi

# ── circuit breaker state ───────────────────────────────────────────────────
CTX_DIR="${QUANT_CONTEXT_DIR:-}"
if [ -z "$CTX_DIR" ] && [ -x "$CTX" ]; then
  CTX_DIR="$("$CTX" dir 2>/dev/null || true)"
fi
CTX_DIR="${CTX_DIR:-$HOME/multica-issue-context}"
BLOCKS_DIR="$CTX_DIR/.stop-blocks"
BLOCK_FILE="$BLOCKS_DIR/$TASK_ID"
mkdir -p "$BLOCKS_DIR" 2>/dev/null || true

already_blocked() {
  [ -f "$BLOCK_FILE" ] && [ "$(cat "$BLOCK_FILE" 2>/dev/null || echo 0)" -ge "$MAX_BLOCKS" ]
}

# Returns 0 when the count advanced, 1 when it could not be recorded.
#
# The old form ended `printf ... > "$BLOCK_FILE" || true`, which swallowed the
# one failure that matters: if the counter cannot be written (read-only dir,
# full disk), `already_blocked` never trips and EVERY subsequent Stop is
# blocked forever, with no way out -- the exact wedge the breaker exists to
# prevent. A Stop hook's trade-off is fail-open; when we cannot count, we
# cannot promise a way out, so the caller must allow.
record_block() {
  local n
  n="$(cat "$BLOCK_FILE" 2>/dev/null || echo 0)"
  case "$n" in (''|*[!0-9]*) n=0 ;; esac
  n=$((n + 1))
  printf '%s\n' "$n" > "$BLOCK_FILE" 2>/dev/null || return 1
  return 0
}

# ── is there a log entry for this run? ──────────────────────────────────────
if [ -x "$CTX" ] && "$CTX" has-log "$ISSUE_ID" --task "$TASK_ID" >/dev/null 2>&1; then
  rm -f "$BLOCK_FILE" 2>/dev/null || true
  trace allow "has-log"
  exit 0
fi

if already_blocked; then
  rm -f "$BLOCK_FILE" 2>/dev/null || true
  echo "require-context: giving up after $MAX_BLOCKS attempts — run $TASK_ID ended without a ctx log entry." >&2
  echo "The next agent will not see what this run did. Record work with:" >&2
  echo "  bin/ctx log <issue-key> --agent ${MULTICA_AGENT_NAME:-you} --action updated --summary \"...\"" >&2
  trace allow "circuit-breaker"
  exit 0
fi

if ! record_block; then
  # The counter could not advance. Blocking again would have no ceiling.
  trace allow "counter-unwritable"
  echo "require-context: cannot record the block count -- allowing rather than wedging." >&2
  exit 0
fi
trace block "no-ctx-log"

AGENT="${MULTICA_AGENT_NAME:-${AGENT_ID:-unknown}}"
cat >&2 <<EOF
This run has not left a trace. Multica started you on issue $ISSUE_ID
(task $TASK_ID) and the issue context has no log entry from this run.

Write one before stopping — it is what the next agent reads:

  # If the context for this issue does not exist yet, `ctx log` has nowhere
  # to write -- so the remedy has to include the step that creates it. A
  # command the model cannot copy and run is not a remedy.
  bin/ctx init <issue-key> --id <issue-id> --title "<title>" --agent $AGENT
  bin/ctx log <issue-key> --agent $AGENT --action <one of> \\
      created|routed|delegated|started|updated|completed|blocked|escalated \\
      --summary "<what you actually did>"

If you posted a comment through bin/post-comment, that already logged for you
and you can finish by saying so here. Otherwise, log now.
EOF
exit 2
