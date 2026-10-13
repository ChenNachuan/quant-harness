#!/usr/bin/env bash
# Harness repo verification. Run locally or from CI.
#
#   bash scripts/verify.sh
#
# Checks the contract the Multica daemon depends on, then exercises the
# assembly script end to end. Exits non-zero if any check fails.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

FAIL=0
note() { printf '  %s\n' "$*"; }
ok()   { printf 'ok   %s\n' "$*"; }
bad()  { printf 'FAIL %s\n' "$*" >&2; FAIL=1; }

# git is optional for the structural checks: a TCC-denied worktree or a plain
# tarball should still get the assembly exercise rather than an early exit.
if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  HAVE_GIT=1
else
  HAVE_GIT=0
  note "git worktree not readable; tracking-based checks skipped"
fi

# ── 1. Contract paths ────────────────────────────────────────────────
# The daemon executes <clone-root>/harness/setup.sh by exact path. A tracked
# path of Harness/setup.sh works on a case-insensitive macOS checkout and
# then fails on a case-sensitive Linux clone, so assert the exact spelling.
echo "structure"
if [ "$HAVE_GIT" = 1 ]; then
  if git ls-files --error-unmatch harness/setup.sh >/dev/null 2>&1; then
    ok "harness/setup.sh tracked at the exact path"
  else
    bad "harness/setup.sh is not tracked at that exact lowercase path"
    git ls-files | grep -i 'setup\.sh' | while read -r p; do note "saw: $p"; done
  fi
else
  [ -f harness/setup.sh ] && ok "harness/setup.sh present" || bad "harness/setup.sh missing"
fi

for f in \
  harness/setup.sh \
  harness/daemon/daemon-harness.sh \
  harness/daemon/CLAUDE.md \
  harness/daemon/_COMPONENTS \
  harness/daemon/settings.json \
  harness/daemon/env
do
  [ -e "$f" ] && ok "$f exists" || bad "$f is missing"
done

# ── 2. Executable bits ───────────────────────────────────────────────
echo "exec bits"
for f in harness/setup.sh harness/daemon/daemon-harness.sh scripts/verify.sh; do
  if [ "$HAVE_GIT" = 1 ]; then
    if git ls-files -s -- "$f" 2>/dev/null | grep -q '^100755'; then
      ok "$f tracked as executable"
    else
      bad "$f not tracked as executable (chmod +x and commit)"
    fi
  else
    [ -x "$f" ] && ok "$f executable on disk" || bad "$f not executable on disk"
  fi
done

# ── 3. Shell syntax ─────────────────────────────────────────────────
echo "shell syntax"
for f in harness/setup.sh harness/daemon/daemon-harness.sh scripts/verify.sh; do
  if bash -n "$f" 2>/dev/null; then
    ok "bash -n $f"
  else
    bad "bash -n $f reported errors"
  fi
done

if command -v shellcheck >/dev/null 2>&1; then
  # SC2155 fires on daemon-harness.sh's `local obj="$(json_escape ...)"`, which
  # comes from the upstream Multica template. json_escape is a pure printf, so
  # the masked return value is harmless; suppress rather than fork the template.
  shellcheck -S warning -e SC2155 harness/setup.sh harness/daemon/daemon-harness.sh \
    && ok "shellcheck clean" || bad "shellcheck reported findings"

  # verify.sh is ours, so hold it to the full warning level.
  shellcheck -S warning scripts/verify.sh \
    && ok "shellcheck clean (verify.sh)" || bad "shellcheck reported findings in verify.sh"
else
  note "shellcheck not installed; skipped"
fi

# ── 4. JSON payloads ────────────────────────────────────────────────
echo "json"
python3 -c "import json; json.load(open('harness/daemon/settings.json'))" 2>/dev/null \
  && ok "settings.json parses" || bad "settings.json is not valid JSON"

# ── 5. _COMPONENTS rows ─────────────────────────────────────────────
# Mirrors the parser in daemon-harness.sh: comments and blanks are skipped,
# fields are pipe-separated with '-' meaning empty, and build-cmd may itself
# contain '|' so it is the remainder after the fourth separator.
echo "component rows"
rows=0
while IFS= read -r row || [ -n "$row" ]; do
  row="${row%%$'\r'}"
  [ -z "${row// /}" ] && continue
  case "$row" in \#*) continue ;; esac

  name="${row%%|*}";  rest="${row#*|}"
  repo="${rest%%|*}"; rest="${rest#*|}"
  ref="${rest%%|*}"

  name="$(printf '%s' "$name" | xargs)"
  repo="$(printf '%s' "$repo" | xargs)"
  ref="$(printf '%s' "$ref" | xargs)"
  [ "$repo" = "-" ] && repo=""
  [ "$ref" = "-" ] && ref=""

  if [ -z "$name" ] || [ -z "$repo" ] || [ -z "$ref" ]; then
    bad "malformed _COMPONENTS row: $row"
  else
    rows=$((rows + 1))
    ok "row '$name' -> $repo@$ref"
  fi
done < harness/daemon/_COMPONENTS
note "component rows parsed: $rows"

# ── 6. No committed secrets ─────────────────────────────────────────
echo "secrets"
if [ "$HAVE_GIT" = 1 ]; then
  if git grep -nEI 'ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|mul_[A-Za-z0-9]{20,}|mcn_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----' -- . \
    | grep -v 'scripts/verify.sh'; then
    bad "a secret-shaped string is tracked"
  else
    ok "no secret-shaped strings tracked"
  fi
else
  note "skipped (no git)"
fi

# ── 7. Assembly smoke ───────────────────────────────────────────────
# Run the entrypoint the way the daemon does and assert what it produces.
echo "assembly smoke"
WS="$(mktemp -d)"
trap 'rm -rf "$WS"' EXIT

MULTICA_WORKSPACE_DIR="$WS" \
MULTICA_HARNESS_REPO="file://$ROOT" \
MULTICA_HARNESS_REF="main" \
MULTICA_HARNESS_DIR="$ROOT" \
  bash harness/setup.sh >/dev/null

[ -f "$WS/plugins.conf" ]                && ok "plugins.conf written"                || bad "plugins.conf missing"
[ -f "$WS/harness-components.json" ]     && ok "harness-components.json written"     || bad "harness-components.json missing"
[ -d "$WS/harness" ]                     && ok "harness/ present"                     || bad "harness/ missing"
[ -f "$WS/claude-config/CLAUDE.md" ]     && ok "claude-config/CLAUDE.md written"     || bad "claude-config/CLAUDE.md missing"
[ -f "$WS/claude-config/settings.json" ] && ok "claude-config/settings.json written" || bad "claude-config/settings.json missing"

if cmp -s harness/daemon/CLAUDE.md "$WS/claude-config/CLAUDE.md"; then
  ok "CLAUDE.md copied byte-identically"
else
  bad "claude-config/CLAUDE.md differs from harness/daemon/CLAUDE.md"
fi

if [ "$(cat "$WS/harness-components.json")" = "[]" ]; then
  ok "harness-components.json is [] with no components"
else
  bad "harness-components.json expected [] got: $(cat "$WS/harness-components.json")"
fi

# plugins.conf must be the header and nothing else while _COMPONENTS is empty.
if [ "$(grep -cvE '^[[:space:]]*(#|$)' "$WS/plugins.conf")" -eq 0 ]; then
  ok "plugins.conf carries no plugin paths (empty _COMPONENTS)"
else
  bad "plugins.conf has plugin paths but _COMPONENTS has no plugin rows"
fi

# Quant platform tooling must land where the hooks resolve it.
for f in \
  "$WS/bin/ctx" "$WS/bin/mention" "$WS/bin/post-comment" \
  "$WS/hooks/guard-mention.sh" "$WS/hooks/require-context.sh" \
  "$WS/schemas/issue-context.schema.json" \
  "$WS/quant-context.env"
do
  [ -e "$f" ] && ok "assembled $(basename "$f")" || bad "assembled output missing: $f"
done

for f in "$WS/bin/ctx" "$WS/bin/mention" "$WS/bin/post-comment" \
         "$WS/hooks/guard-mention.sh" "$WS/hooks/require-context.sh"; do
  [ -x "$f" ] && ok "$(basename "$f") is executable" || bad "$(basename "$f") is not executable"
done

# The template token must be gone and the hooks must point at the assembled
# copy, not at the harness repo — the repo is re-cloned on every harness sync.
if grep -q '@HOOKS_DIR@' "$WS/claude-config/settings.json"; then
  bad "settings.json still contains the @HOOKS_DIR@ token"
else
  ok "settings.json hook paths substituted"
fi

if grep -qF "$WS/hooks/" "$WS/claude-config/settings.json"; then
  ok "settings.json hooks point at the assembled hooks dir"
else
  bad "settings.json hooks do not point at $WS/hooks/"
fi

if grep -qF "QUANT_CONTEXT_DIR=" "$WS/quant-context.env"; then
  ok "quant-context.env carries QUANT_CONTEXT_DIR"
else
  bad "quant-context.env is missing QUANT_CONTEXT_DIR"
fi

# ── 8. Idempotency ──────────────────────────────────────────────────
# Re-running must be a no-op. cksum is POSIX and present on both macOS and
# Linux; md5sum is not on stock macOS.
snapshot() { find "$1" -type f -print0 | sort -z | xargs -0 cksum; }

echo "idempotency"
before="$(snapshot "$WS")"
MULTICA_WORKSPACE_DIR="$WS" \
MULTICA_HARNESS_REPO="file://$ROOT" \
MULTICA_HARNESS_REF="main" \
MULTICA_HARNESS_DIR="$ROOT" \
  bash harness/setup.sh >/dev/null
after="$(snapshot "$WS")"

if [ "$before" = "$after" ]; then
  ok "second run left every assembled file unchanged"
else
  bad "second run changed assembled output"
fi

# ── 9. Tooling contract ──────────────────────────────────────────────
# The issue-context tools are what every agent run is gated on, so their
# shape is part of the contract CI enforces, not a nice-to-have.
echo "tooling contract"
if python3 -c "import json; json.load(open('harness/schemas/issue-context.schema.json'))" 2>/dev/null; then
  ok "issue-context.schema.json parses"
else
  bad "issue-context.schema.json is not valid JSON"
fi

for f in harness/bin/ctx harness/bin/mention harness/bin/post-comment \
         harness/hooks/guard-mention.sh harness/hooks/require-context.sh; do
  if [ "$HAVE_GIT" = 1 ]; then
    if git ls-files -s -- "$f" 2>/dev/null | grep -q '^100755'; then
      ok "$f tracked as executable"
    else
      bad "$f not tracked as executable (chmod +x and commit)"
    fi
  else
    [ -x "$f" ] && ok "$f executable on disk" || bad "$f not executable on disk"
  fi

  if bash -n "$f" 2>/dev/null; then
    ok "bash -n $f"
  else
    bad "bash -n $f reported errors"
  fi
done

if python3 -I -m py_compile harness/bin/ctx.py harness/bin/mention.py 2>/dev/null; then
  ok "ctx.py / mention.py compile"
else
  bad "ctx.py or mention.py does not compile"
fi

# sync-agents.py is repo-side rollout tooling. It is deliberately NOT shipped
# to the workspaces root — an agent that could rewrite its own instructions is
# not a gate — but it still has to parse and import cleanly.
if python3 -I -m py_compile scripts/sync-agents.py 2>/dev/null; then
  ok "scripts/sync-agents.py compiles"
else
  bad "scripts/sync-agents.py does not compile"
fi

# Every agent template must parse, name a sibling instructions file, and every
# squad must reference agents that exist. Checked offline so CI enforces it
# without a multica login; --dry-run is the version that talks to the server.
SYNC_OUT="$(mktemp)"; SYNC_ERR="$(mktemp)"
if python3 -I scripts/sync-agents.py --check-only >"$SYNC_OUT" 2>"$SYNC_ERR"; then
  ok "agent templates parse ($(cat "$SYNC_OUT"))"
else
  bad "agent templates do not parse"
  while read -r line; do note "$line"; done < "$SYNC_ERR"
fi

# ── 10. Mention gate dry-run ─────────────────────────────────────────
# The gate is only worth having if it blocks the thing it claims to block and
# lets everything else through. Feed it real PreToolUse payloads and assert
# both outcomes — a gate that denies everything is as broken as one that
# denies nothing.
echo "mention gate"
GATE=harness/hooks/guard-mention.sh
T="$(mktemp -d)"
trap 'rm -rf "$WS" "$T"' EXIT

gate_run() {
  # $1 = payload JSON, $2 = optional body file content
  local payload="$1" body="${2-}"
  if [ -n "$body" ]; then
    printf '%s\n' "$body" > "$T/body.md"
  fi
  printf '%s' "$payload" | bash "$GATE" 2>/dev/null
}

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"multica issue comment add DEV-1 --content-file ./r.md"}}')"
if printf '%s' "$GATE_OUT" | grep -q '"permissionDecision": *"deny"'; then
  ok "denies direct multica issue comment add"
else
  bad "gate let a direct multica issue comment add through: $GATE_OUT"
fi

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"multica issue comment update DEV-1 --content-file ./r.md"}}')"
if printf '%s' "$GATE_OUT" | grep -q '"permissionDecision": *"deny"'; then
  ok "denies direct multica issue comment update"
else
  bad "gate let a direct multica issue comment update through"
fi

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"bin/post-comment DEV-1 --content-file '"$T"'/body.md"}}' 'Hello @Dev please review this')"
if printf '%s' "$GATE_OUT" | grep -q '"permissionDecision": *"deny"'; then
  ok "denies a bare @Name in a post-comment body"
else
  bad "gate let a bare @Name through: $GATE_OUT"
fi

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"bin/post-comment DEV-1 --content-file '"$T"'/body.md"}}' 'Please see [@Dev](mention://agent/00000000-0000-0000-0000-000000000000) for this')"
if [ -z "$GATE_OUT" ]; then
  ok "allows a well-formed mention in a post-comment body"
else
  bad "gate denied a well-formed mention: $GATE_OUT"
fi

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"ls -la && git status"}}')"
if [ -z "$GATE_OUT" ]; then
  ok "allows an unrelated Bash command"
else
  bad "gate denied an unrelated Bash command: $GATE_OUT"
fi

GATE_OUT="$(gate_run '{"tool_name":"Bash","tool_input":{"command":"multica issue comment list DEV-1"}}')"
if [ -z "$GATE_OUT" ]; then
  ok "allows a read-only comment list"
else
  bad "gate denied a read-only comment list: $GATE_OUT"
fi

GATE_OUT="$(gate_run 'not json at all')"
if [ -z "$GATE_OUT" ]; then
  ok "fails open on unreadable hook input"
else
  bad "gate denied on unreadable input: $GATE_OUT"
fi

# A gate that can hang is worse than no gate: with onFailure:"block" a stuck
# stdin would deny every Bash call in the session. Assert the bounded read.
(
  printf '{"tool_name":"Bash","tool_input":{"command":"ls"}}'
  sleep 20
) | bash "$GATE" >/dev/null 2>&1 &
GATE_PID=$!
sleep 4
if kill -0 "$GATE_PID" 2>/dev/null; then
  bad "guard-mention.sh hangs on an open stdin (would deny every Bash call)"
  kill "$GATE_PID" 2>/dev/null || true
else
  ok "guard-mention.sh returns without waiting for EOF"
fi
wait "$GATE_PID" 2>/dev/null || true

(
  printf '{"hook_event_name":"Stop"}'
  sleep 20
) | bash harness/hooks/require-context.sh >/dev/null 2>&1 &
STOP_PID=$!
sleep 4
if kill -0 "$STOP_PID" 2>/dev/null; then
  bad "require-context.sh hangs on an open stdin"
  kill "$STOP_PID" 2>/dev/null || true
else
  ok "require-context.sh returns without waiting for EOF"
fi
wait "$STOP_PID" 2>/dev/null || true

# Stop gate: no Multica task-context marker means not a Multica issue run.
STOP_OUT="$(printf '{"tool_name":"Stop"}' | bash harness/hooks/require-context.sh 2>/dev/null; echo "exit=$?")"
case "$STOP_OUT" in
  *exit=0) ok "Stop gate allows a run with no task-context marker" ;;
  *)       bad "Stop gate blocked a non-Multica run: $STOP_OUT" ;;
esac

# ── 11. Context memory behaviour ─────────────────────────────────────
# Same guarantees the acceptance list names: schema-enforced writes, per-agent
# isolation, comment pointers, and no torn file under concurrent writers.
echo "context memory"
CTXD="$T/ctx"
mkdir -p "$CTXD"
export QUANT_CONTEXT_DIR="$CTXD"
CTX=harness/bin/ctx

if "$CTX" init DEV-1 --id 00000000-0000-0000-0000-000000000001 \
    --title "Gate smoke" --agent intake >/dev/null 2>&1; then
  ok "ctx init creates the context file"
else
  bad "ctx init failed"
fi

"$CTX" decision DEV-1 --by intake --decision "use the single comment path" \
    --comment 00000000-0000-0000-0000-0000000000aa >/dev/null 2>&1 \
  && ok "ctx decision records a comment pointer" || bad "ctx decision failed"

"$CTX" note DEV-1 --agent dev --text "reproduced on main" \
    --comment 00000000-0000-0000-0000-0000000000bb >/dev/null 2>&1 \
  && ok "ctx note writes into an agent section" || bad "ctx note failed"

"$CTX" note DEV-1 --agent test --text "independent note" >/dev/null 2>&1 \
  && ok "ctx note writes a second agent section" || bad "ctx note (second agent) failed"

if "$CTX" validate DEV-1 >/dev/null 2>&1; then
  ok "ctx validate accepts the file it just wrote"
else
  bad "ctx validate rejected its own output"
fi

# Agents must not be able to scribble on each other's sections.
DEV_SECTIONS="$(python3 -I -c '
import json,sys
d=json.load(open(sys.argv[1]))
print(len(d["agents"]["dev"]["notes"]), len(d["agents"]["test"]["notes"]))
' "$CTXD/DEV-1.json" 2>/dev/null || echo "0 0")"
if [ "$DEV_SECTIONS" = "1 1" ]; then
  ok "agent sections stay independent"
else
  bad "agent sections leaked (expected '1 1', got '$DEV_SECTIONS')"
fi

# Comment pointers must survive the round trip.
if python3 -I -c '
import json,sys
d=json.load(open(sys.argv[1]))
assert d["shared"]["decisions"][0]["comment"].endswith("00aa"), "decision pointer lost"
assert d["agents"]["dev"]["notes"][0]["comment"].endswith("00bb"), "note pointer lost"
' "$CTXD/DEV-1.json" 2>/dev/null; then
  ok "comment pointers survive the round trip"
else
  bad "comment pointers did not survive the round trip"
fi

# Unknown fields are schema violations, not silent extras. Restore the file
# afterwards: a later `ctx validate` with no argument scans the whole
# directory, and a test that leaves corruption behind makes that scan a lie.
cp "$CTXD/DEV-1.json" "$CTXD/DEV-1.json.good"
python3 -I -c '
import json
p="'"$CTXD"'/DEV-1.json"
d=json.load(open(p))
d["rogue_field"] = 1
json.dump(d, open(p,"w"))
' 2>/dev/null
if "$CTX" validate DEV-1 >/dev/null 2>&1; then
  bad "ctx validate accepted an unknown field"
else
  ok "ctx validate rejects unknown fields"
fi
mv "$CTXD/DEV-1.json.good" "$CTXD/DEV-1.json"

# Concurrent writers must not tear the file or drop an entry.
"$CTX" init DEV-2 --id 00000000-0000-0000-0000-000000000002 --agent intake >/dev/null 2>&1
"$CTX" note DEV-2 --agent dev  --text "writer A" >/dev/null 2>&1 &
P1=$!
"$CTX" note DEV-2 --agent test --text "writer B" >/dev/null 2>&1 &
P2=$!
wait "$P1" "$P2" 2>/dev/null || true

CONC="$(python3 -I -c '
import json,sys
d=json.load(open(sys.argv[1]))
print(len(d["log"]) + len(d["agents"]["dev"]["notes"]) + len(d["agents"]["test"]["notes"]))
' "$CTXD/DEV-2.json" 2>/dev/null || echo 0)"
if [ "$CONC" -ge 3 ]; then
  ok "concurrent writers: file intact, no entry lost"
else
  bad "concurrent writers lost data (count=$CONC)"
fi

if "$CTX" validate DEV-2 >/dev/null 2>&1; then
  ok "context still valid after concurrent writes"
else
  bad "context corrupt after concurrent writes"
fi

# The context directory also holds index.json and roster.json. `ctx validate`
# with no argument must scan only issue documents — a false FAIL on the roster
# trains everyone to ignore validate output.
printf '{"fetched_at": 0, "agents": [], "squads": []}\n' > "$CTXD/roster.json"
printf '{"00000000-0000-0000-0000-000000000001": "DEV-1"}\n' > "$CTXD/index.json"
if "$CTX" validate >/dev/null 2>&1; then
  ok "ctx validate ignores roster.json / index.json"
else
  bad "ctx validate treats tool state as an issue document"
  "$CTX" validate 2>&1 | while read -r line; do note "$line"; done
fi

unset QUANT_CONTEXT_DIR

# ── 12. Delegation fan-out, /note, hook trace ─────────────────────────
# Multica's pending-task dedup is thread-scoped, so it will not stop one
# comment carrying two mentions from running two agents in parallel. The gate
# belongs here, and it must work offline — a gate that needs a login is a gate
# that is not there when the network is not.
echo "delegation gate"
MT=harness/bin/mention
PC=harness/bin/post-comment
GT="$T/gate"
mkdir -p "$GT"
export QUANT_CONTEXT_DIR="$GT/ctx"
mkdir -p "$QUANT_CONTEXT_DIR"

targets() { printf '%s\n' "$2" > "$GT/b.md"; "$MT" targets "$GT/b.md" 2>/dev/null; }

T1="$(targets x 'go [@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8) please')"
if [ "$(printf '%s' "$T1" | grep -c .)" -eq 1 ] && printf '%s' "$T1" | grep -q $'^agent\te22daaff'; then
  ok "targets: one agent mention extracted"
else
  bad "targets: expected 1 agent row, got: $T1"
fi

T2="$(targets x '[@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8) and [@Test](mention://agent/2ddfc130-348a-4d96-b05f-83b124779a6d)')"
if [ "$(printf '%s' "$T2" | grep -c .)" -eq 2 ]; then
  ok "targets: two agent mentions extracted"
else
  bad "targets: expected 2 rows, got: $T2"
fi

T3="$(targets x 'see [X](mention://issue/00000000-0000-0000-0000-000000000001) and [Y](mention://project/00000000-0000-0000-0000-000000000002)')"
if [ -z "$T3" ]; then
  ok "targets: inert issue/project links are not delegation targets"
else
  bad "targets: counted an inert link as a target: $T3"
fi

printf '[@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8) and [@Test](mention://agent/2ddfc130-348a-4d96-b05f-83b124779a6d)\n' > "$GT/fan.md"
if "$PC" DEV-X --content-file "$GT/fan.md" --agent probe >/dev/null 2>&1; then
  bad "post-comment accepted a two-agent fan-out"
else
  ok "post-comment refuses a two-agent fan-out"
fi

printf '[@Dev](mention://agent/e22daaff-17f7-4cde-b61c-0cdb5d90cba8)\n' > "$GT/one.md"
if "$PC" DEV-X --content-file "$GT/one.md" --agent probe --delegate Test >/dev/null 2>&1; then
  bad "post-comment accepted --delegate naming a different agent"
else
  ok "post-comment refuses --delegate that does not match the body"
fi

if "$PC" DEV-X --content-file "$GT/one.md" --agent probe --note --delegate Dev >/dev/null 2>&1; then
  bad "post-comment accepted --note with --delegate"
else
  ok "post-comment refuses --note together with --delegate"
fi

# /note is what makes a comment inert. Assert the prefix lands as the body's
# first token — isNoteComment matches on the first whitespace-delimited token,
# so a prefix buried in the text would leave the mentions live.
printf 'body text\n' > "$GT/n.md"
NOTE_OUT="$("$PC" DEV-X --content-file "$GT/n.md" --agent probe --note --dry-run 2>&1 || true)"
FIRST="$(printf '%s\n' "$NOTE_OUT" | awk '/^    \| /{sub(/^    \| /,""); print; exit}' | awk '{print $1}')"
if [ "$FIRST" = "/note" ]; then
  ok "/note lands as the first token of the body"
else
  bad "/note is not the first token (got '$FIRST') in: $NOTE_OUT"
fi
if printf '%s' "$NOTE_OUT" | grep -q 'note: yes'; then
  ok "/note comment is marked as triggering nobody"
else
  bad "/note dry-run lost the note marker"
fi

# A well-formed single delegation must pass the same gates.
if "$PC" DEV-X --content-file "$GT/one.md" --agent probe --delegate Dev --dry-run >/dev/null 2>&1; then
  ok "post-comment accepts a single matching delegation"
else
  bad "post-comment refused a well-formed single delegation"
fi

# Every gate must work with no multica on PATH at all. It used to reach for a
# roster before the gates, which turned a missing CLI into a post-comment
# failure and left the gate untested wherever multica is not installed —
# exactly the CI runner's condition.
NOCLI_DIR="$(mktemp -d)"
if env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$HOME" \
     QUANT_CONTEXT_DIR="$NOCLI_DIR" \
     "$PC" DEV-X --content-file "$GT/one.md" --agent probe --delegate Dev \
       --dry-run >/dev/null 2>&1; then
  ok "post-comment gates run without a multica CLI"
else
  bad "post-comment gates require multica; a gate that needs the network is not a gate"
fi
if env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin HOME="$HOME" \
     QUANT_CONTEXT_DIR="$NOCLI_DIR" \
     "$PC" DEV-X --content-file "$GT/fan.md" --agent probe --dry-run >/dev/null 2>&1; then
  bad "fan-out gate did not fire without a multica CLI"
else
  ok "fan-out gate still fires without a multica CLI"
fi
rm -rf "$NOCLI_DIR"

# The trace is the only way to tell a hook that allowed from a hook that never
# ran. Assert it records both verdicts.
echo "hook trace"
TRACE_LOG="$QUANT_CONTEXT_DIR/.hook-trace.log"
rm -f "$TRACE_LOG"
printf '{"tool_name":"Bash","tool_input":{"command":"ls"}}' | bash harness/hooks/guard-mention.sh >/dev/null 2>&1
printf '{"tool_name":"Bash","tool_input":{"command":"multica issue comment add X --content-file ./r.md"}}' | bash harness/hooks/guard-mention.sh >/dev/null 2>&1
printf '{"hook_event_name":"Stop"}' | MULTICA_TASK_ID=trace-probe bash harness/hooks/require-context.sh >/dev/null 2>&1

if [ -f "$TRACE_LOG" ] && grep -q 'pretool.*verdict=allow' "$TRACE_LOG"; then
  ok "guard-mention traces an allow"
else
  bad "guard-mention left no allow trace"
fi
if [ -f "$TRACE_LOG" ] && grep -q 'pretool.*verdict=deny' "$TRACE_LOG"; then
  ok "guard-mention traces a deny"
else
  bad "guard-mention left no deny trace"
fi
if [ -f "$TRACE_LOG" ] && grep -q 'stop.*verdict=' "$TRACE_LOG"; then
  ok "require-context traces its verdict"
else
  bad "require-context left no trace"
fi

unset QUANT_CONTEXT_DIR

echo
if [ "$FAIL" -eq 0 ]; then
  echo "verify: all checks passed"
else
  echo "verify: FAILED" >&2
  exit 1
fi
