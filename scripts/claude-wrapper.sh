#!/usr/bin/env bash
# Portable reference wrapper for launching Claude with a team harness outside
# Multica (a CI job, a laptop, a cron entry).
#
# Multica does NOT use this script. The daemon injects the same flags itself
# (see pkg/agent/claude.go buildClaudeArgs) so there is exactly one mechanism
# on the Multica path. Keep this file only as a template for the non-Multica
# case; do not teach Multica to call it.
#
# Usage: claude-wrapper.sh <plugins.conf> -- <claude args...>
set -euo pipefail

PLUGINS_CONF="${1:?plugins.conf path}"
shift
if [[ "${1:-}" == "--" ]]; then
  shift
fi

PLUGIN_ARGS=()
if [[ -f "$PLUGINS_CONF" ]]; then
  while IFS= read -r line || [[ -n "$line" ]]; do
    line="${line%%#*}"
    line="$(echo "$line" | xargs)"
    [[ -z "$line" ]] && continue
    PLUGIN_ARGS+=(--plugin-dir "$line")
  done < "$PLUGINS_CONF"
fi

exec claude "${PLUGIN_ARGS[@]+"${PLUGIN_ARGS[@]}"}" "$@"
