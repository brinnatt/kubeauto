#!/usr/bin/env bash
# Execute one regression gate with durable PID/exit state for the supervisor.
# Usage: run-durable-gate.sh <state-prefix> <exit-label> <command> [args...]
set -euo pipefail

STATE_PREFIX="${1:?state prefix required}"
EXIT_LABEL="${2:?exit label required}"
shift 2
[[ "$#" -gt 0 ]] || {
  echo "ERROR: gate command required" >&2
  exit 2
}

publish_state() {
  local path="$1" value="$2"
  local temporary="${path}.part.$$"
  printf '%s\n' "$value" > "$temporary"
  mv -f -- "$temporary" "$path"
}
rm -f "${STATE_PREFIX}.pid" "${STATE_PREFIX}.exit" "${STATE_PREFIX}.finalized"

publish_state "${STATE_PREFIX}.pid" "$$"
set +e
"$@"
rc=$?
set -e
publish_state "${STATE_PREFIX}.exit" "$rc"
# The terminal marker is part of the durable result and must precede the final fence.
printf '%s rc=%s\n' "$EXIT_LABEL" "$rc"
publish_state "${STATE_PREFIX}.finalized" "$rc"
exit "$rc"
