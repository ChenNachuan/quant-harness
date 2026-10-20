#!/usr/bin/env bash
# The one parser for harness/daemon/_COMPONENTS.
#
# Row format (owned by daemon-harness.sh's header comment):
#
#     name|repo|ref|plugin-subpath|build-cmd
#
# `-` means empty. `build-cmd` may itself contain `|`, so it is the remainder
# after the fourth separator. Comments and blank lines are skipped.
#
# Output: one line per well-formed row, tab-separated --
#
#     name<TAB>repo<TAB>ref<TAB>plugin-subpath<TAB>build-cmd
#
# with `-` already normalised to empty. A malformed row exits 2 and names
# itself, because the failure mode of a parser that silently drops a row is
# that CI resolves four components and the assembly ships three.
#
# Three callers used to implement this split themselves: daemon-harness.sh,
# scripts/verify.sh §5 and .github/workflows/ci.yml. They agreed, until they
# did not, and the disagreement is silent.
set -euo pipefail

file="${1:?component-rows.sh <_COMPONENTS file>}"
[ -f "$file" ] || { echo "component-rows: no such file: $file" >&2; exit 2; }

while IFS= read -r row || [ -n "$row" ]; do
  row="${row%%$'\r'}"
  [ -z "${row// /}" ] && continue
  case "$row" in \#*) continue ;; esac

  # Split on every pipe. The last field takes the remainder, so a build-cmd
  # containing `|` survives.
  IFS='|' read -r name repo ref plugin_subpath build_cmd <<EOFROW
$row
EOFROW

  name="$(printf '%s' "$name" | xargs)"
  repo="$(printf '%s' "$repo" | xargs)"
  ref="$(printf '%s' "$ref" | xargs)"
  plugin_subpath="$(printf '%s' "$plugin_subpath" | xargs)"
  build_cmd="$(printf '%s' "$build_cmd" | xargs)"
  [ "$repo" = "-" ] && repo=""
  [ "$ref" = "-" ] && ref=""
  [ "$plugin_subpath" = "-" ] && plugin_subpath=""
  [ "$build_cmd" = "-" ] && build_cmd=""

  if [ -z "$name" ] || [ -z "$repo" ] || [ -z "$ref" ]; then
    echo "component-rows: malformed row: $row" >&2
    exit 2
  fi

  printf '%s\t%s\t%s\t%s\t%s\n' "$name" "$repo" "$ref" "$plugin_subpath" "$build_cmd"
done < "$file"
