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

echo
if [ "$FAIL" -eq 0 ]; then
  echo "verify: all checks passed"
else
  echo "verify: FAILED" >&2
  exit 1
fi
