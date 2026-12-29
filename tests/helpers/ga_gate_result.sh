# Used by owning runners after their existing product and cleanup checks.
unset GA_GATE_WORK
ga_gate_cleanup_workspace() {
  if [[ -n "${GA_GATE_WORK:-}" ]]; then
    rm -rf -- "$GA_GATE_WORK"
    unset GA_GATE_WORK
  fi
}

# A runner with its own EXIT handler calls ga_gate_cleanup_workspace there.
ga_gate_enable_cleanup() {
  trap ga_gate_cleanup_workspace EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
}

ga_gate_inputs() {
  local python="$ROOT/.venv/bin/python" name
  [[ -x "$python" ]] || python=python3
  [[ -z "${GA_GATE_WORK:-}" ]] || {
    echo '[FAIL] owning-gate handoff is already active' >&2
    return 1
  }
  for name in "$@"; do
    [[ "$name" != *[[:space:]]* ]] || {
      echo "[FAIL] invalid owning-gate input path: $name" >&2
      return 2
    }
  done
  GA_GATE_WORK=$(mktemp -d "${TMPDIR:-/tmp}/kubeauto-ga-gate.XXXXXXXX") || return
  if ! "$python" -B "$ROOT/tests/helpers/ga_gate_result.py" inputs \
    tests/helpers/ga_gate_result.py tests/helpers/ga_gate_result.sh tests/helpers/ga_receipt.py tests/helpers/run-durable-gate.sh "$@" > "$GA_GATE_WORK/inputs"; then
    ga_gate_cleanup_workspace
    return 1
  fi
}

ga_gate_record() {
  local runner="$1" scope="$2" terminal="$3" log="$4" fences="$5"
  shift 5
  local name digest source python="$ROOT/.venv/bin/python" rc
  local -a inputs=()
  [[ -x "$python" ]] || python=python3
  [[ -n "${GA_GATE_WORK:-}" && -s "$GA_GATE_WORK/inputs" ]] || {
    echo '[FAIL] owning-gate inputs are missing' >&2
    return 1
  }
  [[ -s "$GA_GATE_WORK/cleanup.log" ]] || {
    echo '[FAIL] owning-gate cleanup output is missing' >&2
    ga_gate_cleanup_workspace
    return 1
  }
  while read -r name digest; do
    if [[ "$name" == source ]]; then source="$digest"; else inputs+=(--input "$name" "$digest"); fi
  done < "$GA_GATE_WORK/inputs"
  if "$python" -B "$ROOT/tests/helpers/ga_gate_result.py" record --runner "$runner" \
      --scope "$scope" --source "$source" --run-id "${GA_GATE_WORK##*/}" --terminal "$terminal" \
      --log "$log" --fences "$fences" --cleanup-log "$GA_GATE_WORK/cleanup.log" \
      "${inputs[@]}" "$@"; then
    ga_gate_cleanup_workspace
  else
    rc=$?
    ga_gate_cleanup_workspace
    return "$rc"
  fi
}

ga_gate_record_remote() {
  local transport="$1" state="$2" remote_log="$3"
  shift 3
  local attempt remote_fences
  for attempt in {1..20}; do
    if remote_fences=$("$transport" "cat '$state.exit' '$state.finalized'" 2>/dev/null); then
      remote_fences=$(printf '%s' "$remote_fences" | tr -d '\r')
      if [[ "$remote_fences" == $'0\n0' ]]; then
        printf '%s\n' 0 0 > "$GA_GATE_WORK/fences"
        break
      fi
    fi
    if (( attempt == 20 )); then
      ga_gate_cleanup_workspace
      return 1
    fi
    sleep 0.1
  done
  "$transport" "cat '$remote_log'" > "$GA_GATE_WORK/console.log" || {
    ga_gate_cleanup_workspace
    return 1
  }
  local runner="$1" scope="$2" terminal="$3"
  shift 3
  ga_gate_record "$runner" "$scope" "$terminal" "$GA_GATE_WORK/console.log" "$GA_GATE_WORK/fences" "$@"
}
