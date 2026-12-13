#!/usr/bin/env bash
# Build all independent tools in the oldest supported glibc environment.
set -euo pipefail

SOURCE="${1:-/tmp/kubeauto-rocky8-build-source}"
OUTPUT="${2:-/tmp/kubeauto-rocky8-tools-output}"
PRIMARY_IMAGE="docker.sparkcr.cn/rockylinux/rockylinux:8.10"
HUAWEI_IMAGE="swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/rockylinux/rockylinux:8.10"
FALLBACK_IMAGE="rockylinux/rockylinux:8.10"
CONTAINER=kubeauto-rocky8-tools-build
TOOLS=(CalicoPolicyCli NetCheckCli KafkaCli MyBackupCli MyLogiBackupCli MigrationCli StarCli KubeBackupCli KubePublishCli OvpnUserCli)

if [[ -n "${TOOLS_SELECTED:-}" ]]; then
  [[ "$TOOLS_SELECTED" == MyBackupCli,MyLogiBackupCli || "$TOOLS_SELECTED" == MyBackupCli || "$TOOLS_SELECTED" == MyLogiBackupCli || "$TOOLS_SELECTED" == MigrationCli || "$TOOLS_SELECTED" == MyBackupCli,MyLogiBackupCli,MigrationCli || "$TOOLS_SELECTED" == KubeBackupCli || "$TOOLS_SELECTED" == KubePublishCli || "$TOOLS_SELECTED" == MyBackupCli,KubeBackupCli,KubePublishCli || "$TOOLS_SELECTED" == KafkaCli || "$TOOLS_SELECTED" == StarCli || "$TOOLS_SELECTED" == KafkaCli,StarCli || "$TOOLS_SELECTED" == MyBackupCli,KafkaCli,MigrationCli,StarCli || "$TOOLS_SELECTED" == MyBackupCli,CalicoPolicyCli,OvpnUserCli || "$TOOLS_SELECTED" == OvpnUserCli || "$TOOLS_SELECTED" == NetCheckCli || "$TOOLS_SELECTED" == CalicoPolicyCli || "$TOOLS_SELECTED" == CalicoPolicyCli,OvpnUserCli || "$TOOLS_SELECTED" == NetCheckCli,CalicoPolicyCli,OvpnUserCli,KubePublishCli,KafkaCli,MigrationCli,StarCli || "$TOOLS_SELECTED" == CalicoPolicyCli,NetCheckCli,KafkaCli,MyBackupCli,MyLogiBackupCli,MigrationCli,StarCli,KubeBackupCli,KubePublishCli,OvpnUserCli ]] || { echo TOOLS_BUILD_SCOPE_REFUSED >&2; exit 2; }
  IFS=, read -r -a TOOLS <<<"$TOOLS_SELECTED"
fi

[[ "$SOURCE" == /tmp/kubeauto-rocky8-build-source ]]
[[ "$OUTPUT" == /tmp/kubeauto-rocky8-tools-output ]]
test -f "$SOURCE/tools-onefile.spec"
test -f "$SOURCE/build.py"

primary_before="$(docker image inspect --format '{{.Id}}' "$PRIMARY_IMAGE" 2>/dev/null || true)"
huawei_before="$(docker image inspect --format '{{.Id}}' "$HUAWEI_IMAGE" 2>/dev/null || true)"
fallback_before="$(docker image inspect --format '{{.Id}}' "$FALLBACK_IMAGE" 2>/dev/null || true)"
cleanup() {
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  [[ -n "$primary_before" ]] || docker image rm "$PRIMARY_IMAGE" >/dev/null 2>&1 || true
  [[ -n "$huawei_before" ]] || docker image rm "$HUAWEI_IMAGE" >/dev/null 2>&1 || true
  [[ -n "$fallback_before" ]] || docker image rm "$FALLBACK_IMAGE" >/dev/null 2>&1 || true
}
trap cleanup EXIT

rm -rf "$OUTPUT"
install -d -m 0755 "$OUTPUT"
if docker pull "$PRIMARY_IMAGE"; then
  IMAGE="$PRIMARY_IMAGE"
  echo "ROCKY8_TOOLS_IMAGE source=sparkcr image=$IMAGE"
elif docker pull "$HUAWEI_IMAGE"; then
  IMAGE="$HUAWEI_IMAGE"
  echo "ROCKY8_TOOLS_IMAGE source=huawei image=$IMAGE"
else
  docker pull "$FALLBACK_IMAGE"
  IMAGE="$FALLBACK_IMAGE"
  echo "ROCKY8_TOOLS_IMAGE source=dockerhub image=$IMAGE"
fi

tool_list="${TOOLS[*]}"
docker run --rm --name "$CONTAINER" \
  -e PIP_INDEX_URL=https://repo.huaweicloud.com/repository/pypi/simple \
  -e PIP_TRUSTED_HOST=repo.huaweicloud.com \
  -e TOOL_LIST="$tool_list" -e TOOLS_SELECTED="${TOOLS_SELECTED:-}" \
  -v "$SOURCE:/src:ro" -v "$OUTPUT:/output" \
  "$IMAGE" bash -lc '
    set -euo pipefail
    cp -a /src /work
    cd /work
    bash roles/prepare/files/huawei-mirror-rhel.sh
    dnf install -y epel-release
    bash roles/prepare/files/huawei-mirror-rhel.sh
    # Rocky 8.10 base expat is too old for the Python 3.12 pyexpat module.
    # Upgrade it before any pip invocation so the build cannot hit an ABI mismatch.
    dnf install -y expat expat-devel python3.12 python3.12-pip python3.12-devel gcc openssl-devel libffi-devel
    dnf upgrade -y expat expat-devel
    alternatives --install /usr/bin/python3 python3 /usr/bin/python3.12 1
    python3.12 -c "import pyexpat"
    if [[ -n "$TOOLS_SELECTED" ]]; then
      python3.12 -m pip install pyinstaller==6.16.0
      if [[ ",$TOOLS_SELECTED," == *,MigrationCli,* ]]; then
        python3.12 -m pip install PyMySQL==1.1.2 cryptography==45.0.5
      fi
      if [[ ",$TOOLS_SELECTED," == *,KubeBackupCli,* ]]; then
        python3.12 -m pip install kubernetes==35.0.0 PyYAML==6.0.3 tenacity==9.1.2
      fi
      if [[ ",$TOOLS_SELECTED," == *,StarCli,* ]]; then
        python3.12 -m pip install distro==1.9.0
      fi
      python3.12 -m PyInstaller --clean tools-onefile.spec
    else
      python3 build.py --tools-only
    fi
    test "$(getconf GNU_LIBC_VERSION)" = "glibc 2.28"
    for tool in $TOOL_LIST; do
      test -x "dist/$tool"
      "dist/$tool" --help >/dev/null
      install -m 0755 "dist/$tool" "/output/$tool"
    done
  '

for tool in "${TOOLS[@]}"; do
  test -x "$OUTPUT/$tool"
done
test "$(find "$OUTPUT" -maxdepth 1 -type f | wc -l)" -eq "${#TOOLS[@]}"
echo "ROCKY8_TOOLS_BUILD_PASS count=${#TOOLS[@]}"
