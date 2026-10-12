#!/usr/bin/env bash
# Fixed harness entrypoint. The Multica daemon executes this file by exact
# path after cloning the harness repo; do not rename or relocate it.
#
# Contract (provided by the daemon, do not invent more):
#   MULTICA_WORKSPACE_DIR  profile workspaces root; assembled output goes here
#   MULTICA_HARNESS_REPO   the harness repo URL
#   MULTICA_HARNESS_REF    the harness ref being prepared
#   MULTICA_HARNESS_DIR    this checkout's root (the versioned clone)
#   MULTICA_HARNESS_RUNNER optional interpreter override (daemon-side only)
set -euo pipefail

: "${MULTICA_WORKSPACE_DIR:?MULTICA_WORKSPACE_DIR is required}"

_HARNESS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "${_HARNESS_ROOT}/harness/daemon/daemon-harness.sh" \
  "${MULTICA_WORKSPACE_DIR}" \
  "${_HARNESS_ROOT}"
