#!/usr/bin/env bash
# Runs durably on the jumper. Only forward SSH to the VPN control is required.
set -Eeuo pipefail
run_id="${1:?run ID required}" module="${2:?module required}"
[[ "$run_id" =~ ^[0-9]{8}-[0-9]{6}-[a-f0-9]{32}$ ]] || exit 2
case "$module" in
  install|routing|tls|isolation|protocols|ha|lifecycle|observability|load|coexistence|full|cleanup) ;;
  *) exit 2;;
esac
remote="/var/tmp/kubeauto-gateway/runs/$run_id"
exec 9>/var/lock/kubeauto-large-pool.lock
flock -n 9
exec 8>/var/lock/kubeauto-ceph-priority.lock
flock -n 8
exec 7>/var/lock/kubeauto-ceph-compute.lock
flock -n 7
# An uncertain/disconnected control must never release a live cluster lease.
trap 'echo GATEWAY_COORDINATOR_RETAIN_LEASE' HUP INT TERM
ssh_control() {
  ssh -T -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 \
    -o ServerAliveCountMax=2 root@192.168.122.2 "$@"
}
if ! ssh_control "nohup bash $remote/tests/helpers/run-durable-gate.sh $remote/state GATEWAY_GATE_EXIT env GATEWAY_SHARED_LEASE_RUN=$run_id /usr/local/kubeauto/.venv/bin/python -B $remote/tests/helpers/gateway-live.py $module --root $remote --run-id $run_id >$remote/console.log 2>&1 </dev/null &"; then
  echo 'GATEWAY_COORDINATOR_LAUNCH_UNCERTAIN; retaining lease until terminal state'
fi
while :; do
  state=$(ssh_control "if test -f $remote/state.finalized && test -f $remote/state.exit; then printf '%s:%s\\n' \"\$(cat $remote/state.exit)\" \"\$(cat $remote/state.finalized)\"; else echo running; fi") || state=unreachable
  printf 'GATEWAY_COORDINATOR_HEARTBEAT run_id=%s state=%s\n' "$run_id" "$state"
  if [[ "$state" =~ ^([0-9]{1,3}):([0-9]{1,3})$ ]] && \
     [[ "${BASH_REMATCH[1]}" == "${BASH_REMATCH[2]}" ]] && (( ${BASH_REMATCH[1]} <= 255 )); then
    exit "${BASH_REMATCH[1]}"
  fi
  sleep 5
done
