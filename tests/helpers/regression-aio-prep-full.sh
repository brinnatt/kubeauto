#!/bin/bash
# Persistent 138 regression preflight: fill the local registry, then run G2+.
# Started by tests/run_enterprise_regression.sh; output is written by nohup.
set -euo pipefail

BASE=/usr/local/kubeauto
export PYTHONPATH="$BASE"
export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"

# The fixed durable wrapper owns both exit records and the terminal line.

# Every Kubernetes sandbox requires pause.  Preloading all default images before
# setup prevents a node from being permanently NotReady when its CNI DaemonSet
# first creates a sandbox against the local delivery registry.
kubecli download -D </dev/null
# G2 executes ``setup 11`` on the clean 137 host.  Harbor is an optional
# offline artifact and is intentionally not part of -D, so stage it explicitly
# instead of relying on a previous control-host cache.
kubecli download -R </dev/null
kubecli download -X </dev/null
for component in flannel cilium kube-router kube-ovn prometheus ingress-nginx \
  network-check local-path-provisioner; do
  kubecli download -E "$component" </dev/null || true
done

set +e
# The foreground supervisor provides 30s heartbeat and 60s silence diagnostics;
# this outer deadline guarantees that a live-but-deadlocked child cannot occupy
# the delivery lab forever.
timeout --signal=TERM --kill-after=30s 14400s bash /tmp/regression-full.sh
rc=$?
set -e
exit "$rc"
