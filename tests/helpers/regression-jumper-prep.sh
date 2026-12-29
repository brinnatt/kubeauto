#!/bin/bash
# Persistent 130 regression preflight: restore delivery components, then G7.
set -euo pipefail

export PYTHONPATH=/usr/local/kubeauto
export PATH="/usr/local/bin:/usr/bin:/bin:$PATH"

# The fixed durable wrapper owns both exit records and the terminal line.

# -a installs Ansible only; -D is the documented all-components delivery path
# and is required before the mirror/bootstrap stage needs a Docker daemon.
kubecli download -D </dev/null
BOOTSTRAP_MODE=defaults bash /usr/local/kubeauto/tests/helpers/bootstrap-brinnatt-mirrors.sh
kubecli download -X </dev/null
set +e
bash /tmp/regression-jumper.sh
rc=$?
set -e
exit "$rc"
