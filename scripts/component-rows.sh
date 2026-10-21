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

# Leading and trailing whitespace gone, everything else byte-for-byte intact.
trim() {
  local s="$1"
  s="${s#"${s%%[![:space:]]*}"}"
  s="${s%"${s##*[![:space:]]}"}"
  printf '%s' "$s"
}

while IFS= read -r row || [ -n "$row" ]; do
  row="${row%%$'\r'}"
  [ -z "${row// /}" ] && continue
  case "$row" in \#*) continue ;; esac

  # Split on every pipe. The last field takes the remainder, so a build-cmd
  # containing `|` survives.
  IFS='|' read -r name repo ref plugin_subpath build_cmd <<EOFROW
$row
EOFROW

  # Trim whitespace with parameter expansion, not `xargs`. `xargs` is a
  # command-line builder: it strips quotes (`make CFLAGS="-O2 -g"` became
  # `make CFLAGS=-O2 -g`, a different command), collapses runs of whitespace
  # (a literal tab in an awk program is gone), and dies outright on an
  # unmatched quote (`xargs: unterminated quote`, exit 1) -- a tool crash
  # where a row was meant to be read. The daemon's own split never ran
  # build_cmd through xargs at all; this was a regression in the extraction.
  name="$(trim "$name")"
  repo="$(trim "$repo")"
  ref="$(trim "$ref")"
  plugin_subpath="$(trim "$plugin_subpath")"
  build_cmd="$(trim "$build_cmd")"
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
