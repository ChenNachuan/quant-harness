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

if [[ -f "$COMPONENTS_FILE" ]]; then
  while IFS= read -r row || [[ -n "$row" ]]; do
    row="${row%%$'\r'}"
    [[ -z "${row// /}" || "$row" == \#* ]] && continue

    IFS='|' read -r name repo ref plugin_subpath build_cmd <<<"$row"
    name="$(echo "$name" | xargs)"
    repo="$(echo "$repo" | xargs)"
    ref="$(echo "$ref" | xargs)"
    plugin_subpath="$(echo "$plugin_subpath" | xargs)"
    [[ "$repo" == "-" ]] && repo=""
    [[ "$ref" == "-" ]] && ref=""
    [[ "$plugin_subpath" == "-" ]] && plugin_subpath=""
    [[ "$build_cmd" == "-" ]] && build_cmd=""

    if [[ -z "$name" || -z "$repo" || -z "$ref" ]]; then
      warn "skipping malformed row: $row"
      continue
    fi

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
  done < "$COMPONENTS_FILE"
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
  chmod +x "$BIN_DST/ctx" "$BIN_DST/mention" "$BIN_DST/post-comment" \
           "$BIN_DST/orch-reconcile" "$BIN_DST/plan-intake" \
           "$BIN_DST/gate-bypass" \
           "$BIN_DST/prod-approve" \
           "$BIN_DST/third-party-review" \
           "$BIN_DST/mc" 2>/dev/null || true
fi

if [[ -d "$HOOKS_SRC" ]]; then
  mkdir -p "$HOOKS_DST"
  cp -R "$HOOKS_SRC/." "$HOOKS_DST/"
  chmod +x "$HOOKS_DST"/*.sh 2>/dev/null || true
fi

if [[ -d "$SCHEMAS_SRC" ]]; then
  mkdir -p "$SCHEMAS_DST"
  cp -R "$SCHEMAS_SRC/." "$SCHEMAS_DST/"
fi

# Harness v2: prompt tiers, the trace writer, the executable gates and their
# spec. Same copy-not-symlink rule as bin/ — a harness update must not pull the
# rug out from under a run that is mid-flight. __pycache__ is dropped rather
# than shipped: a stale .pyc beside a newer .py is a debugging tax, and the
# gates are small enough to re-import cold.
copy_tree() {
  local src="$1" dst="$2"
  [[ -d "$src" ]] || return 0
  mkdir -p "$dst"
  cp -R "$src/." "$dst/"
  find "$dst" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true
}
copy_tree "$PROMPTS_SRC" "$PROMPTS_DST"
copy_tree "$TOOLS_SRC" "$TOOLS_DST"
copy_tree "$GATES_SRC" "$GATES_DST"
copy_tree "$RULES_SRC" "$RULES_DST"
copy_tree "$TEMPLATES_SRC" "$TEMPLATES_DST"

# `gates/contract.py` resolves agents/<name>/contract.yaml relative to the
# gate's parent, so the contracts have to travel with the gates. Only the
# contracts: agent.yaml and instructions.md are templates for sync-agents.py
# to push, not runtime state, and copying them would leave a second copy of
# the prompt in the assembled root.
if [ -d "${AGENTS_SRC}" ]; then
  mkdir -p "${WORKSPACES_DIR}/agents"
  for _c in "${AGENTS_SRC}"/*/contract.yaml; do
    [ -e "$_c" ] || continue
    _role="$(basename "$(dirname "$_c")")"
    mkdir -p "${WORKSPACES_DIR}/agents/${_role}"
    cp "$_c" "${WORKSPACES_DIR}/agents/${_role}/contract.yaml"
  done
fi
chmod +x "$TOOLS_DST"/trace_writer.py "$GATES_DST"/*.py 2>/dev/null || true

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
  if command -v multica >/dev/null 2>&1; then
    echo "MULTICA_BIN='$(command -v multica)'"
  fi
} | atomic_write "$QUANT_ENV_DST"

# settings.json lands beside CLAUDE.md because the daemon points
# CLAUDE_CONFIG_DIR at this directory, so Claude reads both from here.
# The hook paths are substituted here rather than left as ${CLAUDE_CONFIG_DIR}
# expansions: a hook command runs under sh -c and would expand that, but an
# absolute path is one less thing to get wrong when the daemon's environment
# differs from ours. @HOOKS_DIR@ is the only token in the template.
if [[ -f "$SETTINGS_SRC" ]]; then
  sed "s|@HOOKS_DIR@|${HOOKS_DST}|g" "$SETTINGS_SRC" | atomic_write "$SETTINGS_DST"
fi

if [[ -f "$ENV_SRC" ]]; then
  atomic_write "$ENV_DST" < "$ENV_SRC"
fi

log "assembly complete: ${#PLUGIN_DIRS[@]} plugin dir(s) -> ${PLUGINS_CONF}"
