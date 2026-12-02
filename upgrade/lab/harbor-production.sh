#!/usr/bin/env bash
# Fixed developer-side owner; retains durable status and scoped module evidence.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
: "${HARBOR_PRODUCTION_RUN_ID:?set the scoped run ID}"
: "${HARBOR_PRODUCTION_EVIDENCE_DIR:?set an external private evidence directory}"
: "${HARBOR_PRODUCTION_STAGE:?set a scoped stage}"
python="$root/.venv/bin/python"
if [[ "$HARBOR_PRODUCTION_STAGE" == status ]]; then
  exec "$python" -B "$root/upgrade/lab/harbor_production.py" --stage status \
    --run-id "$HARBOR_PRODUCTION_RUN_ID" --evidence-dir "$HARBOR_PRODUCTION_EVIDENCE_DIR"
fi
qualification_tmp="$(mktemp -d)"
trap 'rm -rf -- "$qualification_tmp"' EXIT
export KUBEAUTO_LOG_DIR="$qualification_tmp/logs" PYTHONDONTWRITEBYTECODE=1
cd "$root"
"$python" -B -m unittest upgrade.tests.test_harbor_production -v
mkdir -p "$HARBOR_PRODUCTION_EVIDENCE_DIR"
chmod 0700 "$HARBOR_PRODUCTION_EVIDENCE_DIR"
prefix="$HARBOR_PRODUCTION_EVIDENCE_DIR/$HARBOR_PRODUCTION_STAGE-$(date +%Y%m%d-%H%M%S)-$BASHPID"
export HARBOR_PRODUCTION_RECEIPT_PREFIX="$prefix"
export HARBOR_PRODUCTION_SOURCE_ROOT="$root"
cp "$root/upgrade/lab/harbor_production.py" "$prefix.py"
bash "$root/tests/helpers/run-durable-gate.sh" "$prefix" HARBOR_PRODUCTION_EXIT \
  "$python" -B -u "$prefix.py" --stage "$HARBOR_PRODUCTION_STAGE" \
  --run-id "$HARBOR_PRODUCTION_RUN_ID" --evidence-dir "$HARBOR_PRODUCTION_EVIDENCE_DIR" 2>&1 | tee "$prefix.log"
