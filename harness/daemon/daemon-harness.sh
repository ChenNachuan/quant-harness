#!/usr/bin/env bash
# Assembles team components into the profile workspaces directory.
#
# Usage: daemon-harness.sh <workspaces-dir> <harness-root>
#
# Reads <harness-root>/harness/daemon/_COMPONENTS (optional; the .example file
# is a template you copy). Each row is:
#
#   name|repo|ref|plugin-subpath|build-cmd
#
# A "-" field means empty. build-cmd may itself contain "|".
#
# Component layout under <workspaces-dir>/harness/ (distinct from the
# harness-repo tree at <workspaces-dir>/harness-src/):
#
#   .versions/<name>/<sha>/                 one shallow clone per resolved commit
#   <name> -> .versions/<name>/<sha>/       the live symlink, replaced atomically
#
# Guarantees this script must keep:
#   - idempotent: re-running against an already-assembled root is a no-op
#   - additive: one failing component is a warning, not a fatal error
#   - atomic writes: readers never observe a half-written plugins.conf
#   - bounded: older version directories are dropped, but the live one never is
set -euo pipefail

WORKSPACES_DIR="${1:?workspaces-dir}"
HARNESS_ROOT="${2:?harness-root}"

COMPONENTS_FILE="${HARNESS_ROOT}/harness/daemon/_COMPONENTS"
COMPONENTS_ROOT="${WORKSPACES_DIR}/harness"
PLUGINS_CONF="${WORKSPACES_DIR}/plugins.conf"
COMPONENTS_STATUS="${WORKSPACES_DIR}/harness-components.json"
CLAUDE_MD_SRC="${HARNESS_ROOT}/harness/daemon/CLAUDE.md"
CLAUDE_MD_DST="${WORKSPACES_DIR}/claude-config/CLAUDE.md"
SETTINGS_SRC="${HARNESS_ROOT}/harness/daemon/settings.json"
SETTINGS_DST="${WORKSPACES_DIR}/claude-config/settings.json"
ENV_SRC="${HARNESS_ROOT}/harness/daemon/env"
ENV_DST="${WORKSPACES_DIR}/harness-env.sh"

# Quant platform additions: the issue-context memory, the mention gate and the
# workflow-completeness gate. bin/ and hooks/ land at the workspaces root so a
# hook can resolve its sibling tools by path, independent of $HOME or cwd.
BIN_SRC="${HARNESS_ROOT}/bin"
BIN_DST="${WORKSPACES_DIR}/bin"
HOOKS_SRC="${HARNESS_ROOT}/hooks"
HOOKS_DST="${WORKSPACES_DIR}/hooks"
SCHEMAS_SRC="${HARNESS_ROOT}/schemas"
SCHEMAS_DST="${WORKSPACES_DIR}/schemas"
# Harness v2: the prompt tiers, the trace writer, the executable gates and
# their normative spec. Prompts are repo-side review artefacts that sync-agents
# pushes; tools/gates/rules land here so a run can execute the gates from its
# own workspaces root without reaching back into the harness clone.
PROMPTS_SRC="${HARNESS_ROOT}/prompts"
PROMPTS_DST="${WORKSPACES_DIR}/prompts"
TOOLS_SRC="${HARNESS_ROOT}/tools"
TOOLS_DST="${WORKSPACES_DIR}/tools"
GATES_SRC="${HARNESS_ROOT}/gates"
GATES_DST="${WORKSPACES_DIR}/gates"
RULES_SRC="${HARNESS_ROOT}/rules"
AGENTS_SRC="${HARNESS_ROOT}/agents"
RULES_DST="${WORKSPACES_DIR}/rules"
# templates/ is a runtime contract, not a repo document: prompts point at
# $HARNESS_ROOT/templates/issue-description.md and Plan reads the section names
# from it. A pointer that resolves to nothing is the QUANT-18 shape — the agent
# does not stop, it invents.
TEMPLATES_SRC="${HARNESS_ROOT}/templates"
TEMPLATES_DST="${WORKSPACES_DIR}/templates"
DQC_SRC="${HARNESS_ROOT}/dqc"
DQC_DST="${WORKSPACES_DIR}/dqc"
QUANT_ENV_DST="${WORKSPACES_DIR}/quant-context.env"

# How many older version directories to keep per component, in addition to the
# live one. Retention is by directory mtime, newest first. Not an environment
# variable: the daemon's setup contract is fixed, and each team owns this script
# copy and can edit the number directly.
keep_versions=3

log() { printf '[harness] %s\n' "$*" >&2; }
warn() { printf '[harness] warn: %s\n' "$*" >&2; }

mkdir -p "$COMPONENTS_ROOT"

# resolve_sha prints the commit SHA for ref. It mirrors the daemon's
# harness.ResolveSHA: first field of the first ls-remote data line, with the
# same "no --refs" invocation so branch and tag behavior match. For an
# annotated tag that is the tag-object SHA; it is only a directory name and is
# self-consistent across runs.
resolve_sha() {
  local repo="$1" ref="$2"
  git ls-remote "$repo" "$ref" 2>/dev/null \
    | awk 'NF >= 2 && $1 !~ /^#/ { print $1; exit }'
}

# clone_version does a shallow clone into .versions/<name>/<sha>/. The clone
# runs into a temporary sibling first so a partial clone is never visible at
# the final path. Callers check for an existing checkout before calling.
clone_version() {
  local name="$1" repo="$2" ref="$3" sha="$4"
  local dest="${COMPONENTS_ROOT}/.versions/${name}/${sha}"
  local tmp="${dest}.tmp"
  rm -rf "$tmp"
  mkdir -p "$(dirname "$dest")"
  if ! git clone --depth 1 --branch "$ref" "$repo" "$tmp" >/dev/null 2>&1; then
    rm -rf "$tmp"
    return 1
  fi
  rm -rf "$dest"
  mv "$tmp" "$dest"
}

# switch_link points link at a relative target with a rename so readers never
# see a missing or half-written symlink. A trailing slash on the target keeps
# `ls -la` printing `<name> -> .versions/<name>/<sha>/`.
switch_link() {
  local link="$1" target="$2"
  local tmp="${link}.tmp"
  rm -f "$tmp"
  ln -s "$target" "$tmp"
  # GNU mv replaces a destination symlink with -T; BSD mv (macOS) has no -T
  # and a bare -f would move the tmp link *into* the directory the old symlink
  # points at. -h says "do not follow the destination symlink", which replaces
  # the link itself on both.
  if mv -Tf "$tmp" "$link" 2>/dev/null; then
    return 0
  fi
  mv -fh "$tmp" "$link"
}

# atomic_write reads stdin and replaces path in one rename.
atomic_write() {
  local path="$1"
  mkdir -p "$(dirname "$path")"
  local tmp="${path}.tmp"
  cat > "$tmp"
  mv -f "$tmp" "$path"
}

# json_escape escapes a string for embedding inside a JSON string literal.
json_escape() {
  local s="$1"
  s="${s//\\/\\\\}"
  s="${s//\"/\\\"}"
  s="${s//$'\n'/\\n}"
  s="${s//$'\r'/\\r}"
  s="${s//$'\t'/\\t}"
  printf '%s' "$s"
}

# record_component appends one ComponentStatus object to COMPONENT_STATUSES.
# Field names match the daemon's harness.ComponentStatus so it can unmarshal the
# file directly. sync_status "ok" means the component assembled (its live link
# points at a real checkout); "degraded" means it did not. error is a human
# reason for degraded. Empty sha/plugin/error are omitted rather than sent as
# empty strings.
COMPONENT_STATUSES=()
record_component() {
  local name="$1" sha="$2" sync_status="$3" err="$4" plugin="$5"
  local obj="{\"name\":\"$(json_escape "$name")\",\"sync_status\":\"$(json_escape "$sync_status")\""
  if [[ -n "$sha" ]]; then
    obj+=",\"sha\":\"$(json_escape "$sha")\""
  fi
  if [[ -n "$err" ]]; then
    obj+=",\"error\":\"$(json_escape "$err")\""
  fi
  if [[ -n "$plugin" ]]; then
    obj+=",\"plugin\":\"$(json_escape "$plugin")\""
  fi
  obj+="}"
  COMPONENT_STATUSES+=("$obj")
}

# write_component_statuses dumps COMPONENT_STATUSES as a JSON array.
write_component_statuses() {
  local out='['
  local sep='' entry
  for entry in "${COMPONENT_STATUSES[@]+"${COMPONENT_STATUSES[@]}"}"; do
    out+="${sep}${entry}"
    sep=','
  done
  out+=']'
  printf '%s\n' "$out" | atomic_write "$COMPONENTS_STATUS"
}

# prune_old_versions drops stale checkouts under .versions/<name>/ so a
# long-lived profile does not accumulate one shallow clone per historical SHA.
# The directory the live symlink points at is never removed, and neither are
# *.tmp siblings, which are in-progress clones. Call it only after every live
# link has been re-asserted, so "prune candidate" cannot be the live one.
prune_old_versions() {
  local vroot="${COMPONENTS_ROOT}/.versions"
  if [[ ! -d "$vroot" ]]; then
    return 0
  fi

  local name_dir name live entry sha kept
  for name_dir in "$vroot"/*/; do
    if [[ ! -d "$name_dir" ]]; then
      continue
    fi
    name="$(basename "$name_dir")"
    live=""
    if [[ -L "${COMPONENTS_ROOT}/${name}" ]]; then
      live="$(basename "$(readlink "${COMPONENTS_ROOT}/${name}")")"
    fi

    kept=0
    # Newest first. ls -t orders by the full mtime timespec, so two clones in
    # the same second still order correctly. The live target and *.tmp are
    # skipped rather than counted against the budget.
    while IFS= read -r entry; do
      if [[ -z "$entry" ]]; then
        continue
      fi
      entry="${entry%/}"
      sha="$(basename "$entry")"
      if [[ "$sha" == "$live" || "$sha" == *.tmp ]]; then
        continue
      fi
      if (( kept < keep_versions )); then
        kept=$((kept + 1))
        continue
      fi
      rm -rf "$entry"
      log "pruned component ${name} at ${sha}"
    done < <(ls -1dt "${name_dir}"*/ 2>/dev/null)
  done
}

PLUGIN_DIRS=()

# The row format has one parser: scripts/component-rows.sh. It used to be
# split here, in scripts/verify.sh §5 and in .github/workflows/ci.yml -- three
# copies that agreed until they did not, and the disagreement drops a component
# silently. `-` means empty and build-cmd may itself contain `|`; that shape is
# the parser's business now, not three callers'.
ROW_PARSER="${HARNESS_ROOT}/scripts/component-rows.sh"
if [[ ! -f "$ROW_PARSER" ]]; then
  echo "daemon-harness: required file missing: $ROW_PARSER" >&2
  exit 1
fi

if [[ -f "$COMPONENTS_FILE" ]]; then
  # Read the parse first and honour its exit status. `while … done < <(parser)`
  # swallows a non-zero exit: the loop just sees EOF and finishes cleanly, so a
  # malformed row used to truncate the component list at that point and the run
  # still reported success -- strictly worse than the old warn-and-skip. A row
  # the parser refuses is a row the daemon must not silently lose.
  ROW_TMP="$(mktemp)"
  if ! "$ROW_PARSER" "$COMPONENTS_FILE" > "$ROW_TMP"; then
    rm -f "$ROW_TMP"
    echo "daemon-harness: _COMPONENTS has a malformed row; refusing to assemble a partial component set" >&2
    exit 1
  fi
  while IFS=$'\t' read -r name repo ref plugin_subpath build_cmd || [[ -n "$name" ]]; do
    [[ -z "${name// /}" ]] && continue
    if ! sha="$(resolve_sha "$repo" "$ref")" || [[ -z "$sha" ]]; then
      warn "component ${name}: cannot resolve ${repo}@${ref}; skipping"
      record_component "$name" "" "degraded" "cannot resolve ${repo}@${ref}" ""
      continue
    fi

    dest="${COMPONENTS_ROOT}/.versions/${name}/${sha}"
    if [[ -d "${dest}/.git" ]]; then
      # Already assembled at this commit: skip clone and build entirely.
      # This is the idempotent no-op path.
      :
    else
      if ! clone_version "$name" "$repo" "$ref" "$sha"; then
        warn "component ${name}: clone failed; skipping"
        record_component "$name" "$sha" "degraded" "clone failed" ""
        continue
      fi
      # Build only on a fresh checkout. No hard `timeout` wrapper here: it is
      # absent from stock macOS, and the daemon already bounds the whole setup
      # run (defaultSetupTimeout). A failed build removes the version dir so
      # "directory exists" always means "fully assembled", and the next tick
      # retries.
      if [[ -n "$build_cmd" ]]; then
        if ! (cd "$dest" && bash -c "$build_cmd"); then
          warn "component ${name}: build failed; removing ${sha}; skipping"
          record_component "$name" "$sha" "degraded" "build failed" ""
          rm -rf "$dest"
          continue
        fi
      fi
    fi

    # Re-assert the live link even on the skip path so a crash between clone
    # and link is healed on the next run.
    switch_link "${COMPONENTS_ROOT}/${name}" ".versions/${name}/${sha}/"

    if [[ -n "$plugin_subpath" ]]; then
      plugin_path="${COMPONENTS_ROOT}/${name}/${plugin_subpath}"
      if [[ -d "$plugin_path" ]]; then
        PLUGIN_DIRS+=("$plugin_path")
      else
        warn "component ${name}: plugin subpath ${plugin_subpath} missing; skipping"
        # The component itself assembled, so it is still "ok"; it just
        # contributes no plugin. Clear the field so the status file does not
        # claim a directory that is absent from plugins.conf.
        plugin_subpath=""
      fi
    fi

    record_component "$name" "$sha" "ok" "" "$plugin_subpath"
    log "component ${name} ready at ${sha}"
  done < "$ROW_TMP"
  rm -f "$ROW_TMP"
else
  log "no _COMPONENTS file; assembling nothing"
fi

# Every live link is re-asserted by now, so retention can run unconditionally —
# including when _COMPONENTS is absent and the trees are left over from a
# previous harness revision.
prune_old_versions

# Per-component results, for the daemon to fold into harness-status.json. This
# is the machine-readable counterpart of the warn/log lines above, so a reader
# can see which components assembled and at which SHA without scraping setup
# output. Write it atomically like plugins.conf.
write_component_statuses

# plugins.conf is consumed by the daemon and forwarded to claude as
# --plugin-dir entries. Entries point through the component symlink so a SHA
# switch is picked up without rewriting this file. Write it atomically so a
# concurrent read never sees a partial list.
{
  echo "# Generated by harness setup. One plugin directory per line."
  for dir in "${PLUGIN_DIRS[@]+"${PLUGIN_DIRS[@]}"}"; do
    echo "$dir"
  done
} | atomic_write "$PLUGINS_CONF"

if [[ -f "$CLAUDE_MD_SRC" ]]; then
  atomic_write "$CLAUDE_MD_DST" < "$CLAUDE_MD_SRC"
fi

# Quant platform tooling: copy the issue-context memory, the mention gate and
# the workflow gate to stable absolute paths under the workspaces root. Copy
# rather than symlink so a harness update cannot pull the rug out from under a
# run that is mid-flight, and so the paths a hook resolves stay valid across
# a component SHA switch.
if [[ -d "$BIN_SRC" ]]; then
  mkdir -p "$BIN_DST"
  # -R keeps the trampolines' exec bits. Files are replaced in place; a file
  # being read while we write it is the reader's problem for the one copy that
  # changes, which is why the trampolines are thin and the logic lives beside
  # them rather than inside a file that grows.
  cp -R "$BIN_SRC/." "$BIN_DST/"
  # Each trampoline is named and required. `chmod … || die "trampoline chmod failed — a renamed or missing bin/ entry must not report success"` used
  # to swallow a rename or an omission: assembly still reported success while
  # `hooks/guard-mention.sh` could no longer spawn `../bin/mention`, and only
  # the post-copy check in verify.sh (which runs in CI, not in production)
  # would have noticed.
  for _t in ctx mention post-comment orch-reconcile plan-intake \
            gate-bypass prod-approve third-party-review mc \
            dqc-dispatch dqc-refetch; do
    if [[ ! -f "${BIN_DST}/${_t}" ]]; then
      echo "daemon-harness: bin trampoline missing: ${_t}" >&2
      exit 1
    fi
    chmod +x "${BIN_DST}/${_t}"
  done
fi

# The two hooks are a hard prerequisite for writing settings.json, not a
# best-effort extra. They used to be copied inside `if [[ -d "$HOOKS_SRC" ]]`
# with the chmod error swallowed, while settings.json a few lines below was
# written unconditionally pointing at $HOOKS_DST/guard-mention.sh and
# $HOOKS_DST/require-context.sh. A run could then start with both enforcement
# hooks dark — the mention gate and the workflow-completeness gate — while
# assembly reported "assembly complete".
if [[ ! -d "$HOOKS_SRC" ]]; then
  echo "daemon-harness: required tree missing: $HOOKS_SRC" >&2
  exit 1
fi
mkdir -p "$HOOKS_DST"
cp -R "$HOOKS_SRC/." "$HOOKS_DST/"
for _h in guard-mention.sh require-context.sh guard-command.py; do
  if [[ ! -f "${HOOKS_DST}/${_h}" ]]; then
    echo "daemon-harness: required hook missing: ${_h}" >&2
    exit 1
  fi
  chmod +x "${HOOKS_DST}/${_h}"
done

if [[ -d "$SCHEMAS_SRC" ]]; then
  mkdir -p "$SCHEMAS_DST"
  cp -R "$SCHEMAS_SRC/." "$SCHEMAS_DST/"
fi

# Harness v2: prompt tiers, the trace writer, the executable gates and their
# spec. Same copy-not-symlink rule as bin/ — a harness update must not pull the
# rug out from under a run that is mid-flight. __pycache__ is dropped rather
# than shipped: a stale .pyc beside a newer .py is a debugging tax, and the
# gates are small enough to re-import cold.
#
# `required` is not decoration. A missing `gates/`, `tools/`, `prompts/`,
# `rules/` or `templates/` tree used to return success and leave a workspace
# with no gates at all — the QUANT-18 shape the comment below names, where the
# agent does not stop, it invents. These trees are runtime contracts; their
# absence is a failed assembly.
copy_tree() {
  local src="$1" dst="$2" required="${3:-1}"
  if [[ ! -d "$src" ]]; then
    if [[ "$required" == "1" ]]; then
      echo "daemon-harness: required tree missing: $src" >&2
      return 1
    fi
    return 0
  fi
  local stage="${dst}.new.$$"
  rm -rf "$stage"
  mkdir -p "$stage"
  cp -R "$src/." "$stage/"
  find "$stage" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
  # Swap rather than overwrite in place. `cp -R` truncates each destination
  # file before writing it, so a run importing mid-copy can read half a gate —
  # the opposite of the "cannot pull the rug out from under a run" guarantee.
  # It also never prunes: a gate renamed upstream stayed in the assembled tree
  # and was still imported by G11/G12, which then reported owners the current
  # prompt no longer cites. Staging and swapping fixes both.
  local old="${dst}.old.$$"
  rm -rf "$old"
  [[ -e "$dst" ]] && mv "$dst" "$old"
  mv "$stage" "$dst"
  rm -rf "$old"
}
copy_tree "$PROMPTS_SRC" "$PROMPTS_DST"
copy_tree "$TOOLS_SRC" "$TOOLS_DST"
copy_tree "$GATES_SRC" "$GATES_DST"
copy_tree "$RULES_SRC" "$RULES_DST"
copy_tree "$TEMPLATES_SRC" "$TEMPLATES_DST"
copy_tree "$DQC_SRC" "$DQC_DST"

# The template reader. `gates/contract.py` and the four prompt-wiring gates
# (G11, G12, G21, G22) load `scripts/sync-agents.py` at runtime by path, and
# `_prefix.core.md` tells every role to run `contract.py --phase pre` before it
# starts. Without this file that call dies with `template reader failed` and no
# run can begin. Only this one script: copying all of `scripts/` would drag
# `verify.sh` into the runtime root.
mkdir -p "${WORKSPACES_DIR}/scripts"
if [[ ! -f "${HARNESS_ROOT}/scripts/sync-agents.py" ]]; then
  echo "daemon-harness: required file missing: ${HARNESS_ROOT}/scripts/sync-agents.py" >&2
  exit 1
fi
cp "${HARNESS_ROOT}/scripts/sync-agents.py" "${WORKSPACES_DIR}/scripts/sync-agents.py"

# `gates/contract.py` resolves agents/<name>/contract.yaml relative to the
# gate's parent, so the contracts have to travel with the gates — and so do
# `agent.yaml` and `instructions.md`.
#
# The earlier note here called those two "templates for sync-agents.py to push,
# not runtime state". That was the bug, not the rule. `gates/_lib.iter_agent_dirs()`
# only returns a directory holding an `agent.yaml`, and `assemble_prompt()` reads
# `instructions.md` on top of it. With only contract.yaml shipped, those gates
# saw zero roles: G21 reported success while measuring 0B of prompt, G22
# reported "0 role(s), every contract present and called", and G11 reported
# every owner as having no prompt. Four gates were measuring the wrong tree and
# calling it a pass. They are runtime state, so they ship.
if [ -d "${AGENTS_SRC}" ]; then
  mkdir -p "${WORKSPACES_DIR}/agents"
  for _c in "${AGENTS_SRC}"/*/contract.yaml; do
    [ -e "$_c" ] || continue
    _role="$(basename "$(dirname "$_c")")"
    mkdir -p "${WORKSPACES_DIR}/agents/${_role}"
    cp "$_c" "${WORKSPACES_DIR}/agents/${_role}/contract.yaml"
    for _t in agent.yaml instructions.md; do
      if [ -f "${AGENTS_SRC}/${_role}/${_t}" ]; then
        cp "${AGENTS_SRC}/${_role}/${_t}" "${WORKSPACES_DIR}/agents/${_role}/${_t}"
      fi
    done
  done
fi
chmod +x "$TOOLS_DST"/trace_writer.py "$GATES_DST"/*.py || true
if [[ ! -x "$TOOLS_DST/trace_writer.py" ]]; then
  echo "daemon-harness: tools/trace_writer.py is not executable in the assembled root" >&2
  exit 1
fi

# quant-context.env is the single place a tool learns where the issue contexts
# live and which multica binary to call. Written at assembly time so a tool
# never has to guess $HOME or depend on PATH being set for a hook.
{
  echo "# Generated by harness setup. Do not edit; re-run setup.sh instead."
  echo "QUANT_CONTEXT_DIR='${WORKSPACES_DIR}/issue-context'"
  echo "QUANT_BIN='${BIN_DST}'"
  echo "QUANT_HOOKS='${HOOKS_DST}'"
  echo "QUANT_SCHEMA='${SCHEMAS_DST}/issue-context.schema.json'"
  echo "QUANT_TOOLS='${TOOLS_DST}'"
  echo "QUANT_GATE='${GATES_DST}'"
  echo "QUANT_PROMPTS='${PROMPTS_DST}'"
  echo "QUANT_RULES='${RULES_DST}'"
  echo "QUANT_TEMPLATES='${TEMPLATES_DST}'"
  # Which multica binary answers "who am I". This line used to be written only
  # when `multica` happened to be on the PATH of whatever ran setup — the very
  # assumption the comment above says this file exists to avoid. A minimal-PATH
  # daemon assembled successfully and silently disabled the human-proxy verbs:
  # `bin/mc.py:identity_binary()` treats a missing entry as a refusal and has
  # no fallback. Look harder, and say so loudly when the lookup misses rather
  # than omitting the line and leaving the next tool to fail mysteriously.
  _mc_bin="${MULTICA_BIN:-}"
  if [[ -z "$_mc_bin" ]]; then
    _mc_bin="$(command -v multica 2>/dev/null || true)"
  fi
  if [[ -n "$_mc_bin" && -x "$_mc_bin" ]]; then
    echo "MULTICA_BIN='${_mc_bin}'"
  else
    echo "MULTICA_BIN=''"
    echo "daemon-harness: no multica binary found (looked at \$MULTICA_BIN and PATH) —" >&2
    echo "  the human-proxy verbs (issue-create without --parent, gate-bypass's" >&2
    echo "  identity check) will refuse until this file names one." >&2
  fi
} | atomic_write "$QUANT_ENV_DST"

# settings.json lands beside CLAUDE.md because the daemon points
# CLAUDE_CONFIG_DIR at this directory, so Claude reads both from here.
# The hook paths are substituted here rather than left as ${CLAUDE_CONFIG_DIR}
# expansions: a hook command runs under sh -c and would expand that, but an
# absolute path is one less thing to get wrong when the daemon's environment
# differs from ours. @HOOKS_DIR@ is the only token in the template.
if [[ -f "$SETTINGS_SRC" ]]; then
  # Render through python, not `sed`. The path is spliced into a JSON string
  # literal, and `sed` interprets `&`, `|` and `\` in its replacement while
  # doing nothing about `"` — a workspaces root containing any of those gave a
  # wrong hook path or outright invalid JSON, and Claude drops a settings file
  # it cannot parse, silently unwiring both hooks. `json.loads` on the result
  # is the check: refuse to write a settings file that is not valid JSON.
  python3 -I - "$SETTINGS_SRC" "$HOOKS_DST" <<'PY' | atomic_write "$SETTINGS_DST"
import json, sys
src, hooks = sys.argv[1], sys.argv[2]
text = open(src, encoding="utf-8").read().replace("@HOOKS_DIR@", hooks)
json.loads(text)  # raises rather than writing a settings file Claude will drop
sys.stdout.write(text)
PY
fi

if [[ -f "$ENV_SRC" ]]; then
  atomic_write "$ENV_DST" < "$ENV_SRC"
fi

log "assembly complete: ${#PLUGIN_DIRS[@]} plugin dir(s) -> ${PLUGINS_CONF}"
