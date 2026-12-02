#!/usr/bin/env bash
# Durable, explicitly scoped launcher; raw state remains outside the checkout.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
: "${HARBOR_MAINTENANCE_RUN_ID:?set the scoped run ID}"
: "${HARBOR_MAINTENANCE_EVIDENCE_DIR:?set the external private evidence directory}"
: "${HARBOR_MAINTENANCE_ARCH:?set amd64 or arm64}"
: "${HARBOR_MAINTENANCE_STAGE:?set the reviewed stage}"
python="${HARBOR_MAINTENANCE_PYTHON:-$root/.venv/bin/python}"
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$root${PYTHONPATH:+:$PYTHONPATH}"
export HARBOR_PRODUCTION_SOURCE_ROOT="$root"
cd "$root"
"$python" -B - "$HARBOR_MAINTENANCE_RUN_ID" "$HARBOR_MAINTENANCE_ARCH" <<'PY'
import sys
from upgrade.lab.harbor_maintenance import scope_plan
scope_plan(sys.argv[1],sys.argv[2])
PY
directory="$HARBOR_MAINTENANCE_EVIDENCE_DIR/$HARBOR_MAINTENANCE_ARCH"
stage="$HARBOR_MAINTENANCE_STAGE"
if [[ "$stage" =~ ^case-(214|215)-(prepare|seed|multiarch|kubernetes|identity|governance|repair-governance)$ ]]; then
  label="${BASH_REMATCH[1]}"
  stage="${BASH_REMATCH[2]}"
  if [[ "$label" == 214 ]]; then version=v2.14.6; else version=v2.15.5; fi
  directory="$directory/cases/$version"
elif [[ ! "$stage" =~ ^(inventory|prepare|resume-prepare|retry-upgrade-214|upgrade-214|upgrade-215|restore-214|restore-215|resume-restore-214|resume-restore-215|paths|resume-paths|resume-direct-paths|cleanup|resume-cleanup|status)$ ]]; then
  echo 'unreviewed maintenance stage' >&2
  exit 2
fi
if [[ "$stage" == resume-restore-* ]]; then stage="${stage#resume-}"; fi
if [[ "$stage" == resume-paths || "$stage" == resume-direct-paths ]]; then stage=paths; fi
if [[ "$stage" == resume-cleanup ]]; then stage=cleanup; fi
if [[ "$stage" == resume-prepare ]]; then stage=prepare; fi
if [[ "$stage" == retry-upgrade-214 ]]; then stage=upgrade-214; fi
mkdir -p "$directory"
chmod 0700 "$directory"
prefix="$directory/$stage-$(date +%Y%m%d-%H%M%S)-$BASHPID"
export HARBOR_PRODUCTION_RECEIPT_PREFIX="$prefix" KUBEAUTO_LOG_DIR="$prefix.product-logs"
cp "$root/upgrade/lab/harbor_maintenance.py" "$prefix.py"
bash "$root/tests/helpers/run-durable-gate.sh" "$prefix" HARBOR_PRODUCTION_EXIT \
  "$python" -B -u "$prefix.py" --stage "$HARBOR_MAINTENANCE_STAGE" \
  --architecture "$HARBOR_MAINTENANCE_ARCH" --run-id "$HARBOR_MAINTENANCE_RUN_ID" \
  --directory "$HARBOR_MAINTENANCE_EVIDENCE_DIR" 2>&1 | tee "$prefix.log"
