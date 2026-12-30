#!/usr/bin/env bash
# 独立 tools 测试分路。评审阶段只允许静态 preflight；live 入口须在矩阵批准后解锁。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MATRIX="$ROOT/tests/tools-test-matrix.yaml"
BUILD_HOST="${TOOLS_BUILD_HOST:-root@192.168.47.131}"
BUILD_SOURCE="/tmp/kubeauto-rocky8-build-source"
BUILD_OUTPUT="/tmp/kubeauto-rocky8-tools-output"
BUILD_GATE="/tmp/kubeauto-tools-build-gate"
BUILD_LOG="/tmp/kubeauto-tools-build-live.log"
TOOLS=(CalicoPolicyCli NetCheckCli KafkaCli MyBackupCli MyLogiBackupCli MigrationCli StarCli KubeBackupCli KubePublishCli OvpnUserCli StarMigrtCli)
if [[ -n "${TOOLS_SELECTED:-}" ]]; then
  [[ "${1:---preflight}" == --build-only ]] || { echo TOOLS_SELECTED_SCOPE_REFUSED >&2; exit 2; }
  [[ "$TOOLS_SELECTED" != ,* && "$TOOLS_SELECTED" != *, && "$TOOLS_SELECTED" != *,,* ]] || { echo TOOLS_SELECTED_SCOPE_REFUSED >&2; exit 2; }
  IFS=, read -r -a TOOLS <<<"$TOOLS_SELECTED"
  (( ${#TOOLS[@]} > 0 )) || { echo TOOLS_SELECTED_SCOPE_REFUSED >&2; exit 2; }
  declare -A seen_tools=()
  for tool in "${TOOLS[@]}"; do
    [[ -n "$tool" ]] || { echo TOOLS_SELECTED_SCOPE_REFUSED >&2; exit 2; }
    [[ -z "${seen_tools[$tool]:-}" ]] || { echo TOOLS_SELECTED_SCOPE_REFUSED >&2; exit 2; }
    seen_tools[$tool]=1
    case "$tool" in
      CalicoPolicyCli|NetCheckCli|KafkaCli|MyBackupCli|MyLogiBackupCli|MigrationCli|StarCli|KubeBackupCli|KubePublishCli|OvpnUserCli|StarMigrtCli) ;;
      *) echo TOOLS_SELECTED_SCOPE_REFUSED >&2; exit 2 ;;
    esac
  done
fi
BUILD_SUDO="sudo"
[[ "$BUILD_HOST" == root@* ]] && BUILD_SUDO=""
BUILD_USER="${BUILD_HOST%%@*}"
if [[ -n "${PYTHON:-}" ]]; then
  PY="$PYTHON"
elif [[ -x "$ROOT/.venv/bin/python" ]]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="$(command -v python3.12 || command -v python3)"
fi

usage() {
  cat <<'EOF'
用法: tests/run_tools_regression.sh [--preflight|--status|--build-only|--star-artifact-prepare|--cross-live|--calico-live|--kafka-live|--kube-backup-live|--kube-publish-live|--migration-live|--mybackup-live|--mybackup-physical-live|--mylogi-backup-live|--mysql-backup-live|--star-live|--starmigrt-full|--full|--calico-delete-live|--execution-audit-preflight|--netcheck-live|--ovpn-config-live|--remote-bootstrap-live|--supply-chain-audit|--star-compose-preflight|--star-compose-status|--star-compose-be|--star-compose-cn|--star-compose-full]

  --preflight  校验 tools 矩阵、脚本语法和独立导入边界（无远程变更）
  --starmigrt-preflight  仅新 StarRocks 逻辑迁移工具的本地静态/CLI合同，无远程变更
  --starmigrt-status     只读校验迁移工具当前证据并输出矩阵
  --starmigrt-qualify    仅迁移工具的冻结、真实双实例往返、安全和恢复资格
  --starmigrt-full       前置1–6通过后，迁移工具最终干净完整回归
  --status     输出当前 tools 矩阵状态
  --ga-history  回读历史 tools 验收及矩阵差异
  --production-audit --historical  只读核对原验收矩阵与已收录记录，当前执行仍须通过所属门禁
  --production-audit  只读核验11个CLI及3个shell的配置消费、执行边界和原始证据
  --parameter-status  只读核验实际参数树及逐参数行为证据，列出缺口
  --parameter-final  最终核验全部参数、所属业务、当前源码和限定清理证据
  --parameter-contracts  运行 TOOLS_PARAMETER_TOOL 指定工具的隔离参数合同
  --publish-load-live  仅KubePublish源码/冻结程序的Docker及nerdctl真实SSH加载故障与重试
  --build-only 在固定 Rocky 8.10/glibc 2.28 环境构建并校验 11 个冻结工具
  --star-artifact-prepare 从官方固定 URL 原子准备并校验 StarRocks 3.5.12/3.5.14 归档
  --cross-live 在 131 的 Rocky 8.10 宿主及固定 Debian/Ubuntu 容器验证兼容性与隔离性
  --calico-live 在授权 Calico 集群运行 CalicoPolicyCli 完整 host/pod/both 回归
  --kafka-live 在授权 122.2 控制机运行 KafkaCli 独立 Kafka 发行版全功能回归
  --kube-backup-live 在授权 Kubernetes 集群运行 KubeBackupCli 完整备份/恢复回归
  --kube-publish-live 在授权 Docker/nerdctl 主机运行 KubePublishCli 完整镜像回归
  --migration-live 在授权 122.2 控制机运行 MigrationCli MySQL 逻辑迁移回归
  --mybackup-live 在授权 122.2 控制机运行 MyBackupCli XtraBackup 全功能回归
  --mybackup-physical-live 在授权 122.2 控制机运行无 binlog 归档的 physical-only 全备/增量恢复回归
  --mylogi-backup-live 在 131-134 并行运行 MySQL 8.0.46/8.4.4/9.2.0 逻辑备份回归
  --kafka-maintenance-preflight  Kafka维护合同及独立边界
  --kafka-maintenance-inventory  固定主机只读资源盘点
  --kafka-maintenance-live qualification|final  独占租约4.3.1真实systemd维护闭环
  --star-maintenance-preflight  StarCli 新维护入口的静态、CLI、恢复与门禁合同
  --star-maintenance-live cluster|cn|final  固定3.5.14真实维护场景；final需当前资格证据
  --star-preflight  运行 StarCli 日志防护与原参数的隔离合同
  --star-live    在授权 122.2/47.137 主机使用已登记固定归档运行 StarCli 受影响范围回归
  --mysql-backup-live  备份聚焦/最终回归；binary80-preflight 为新增本地合同，binary80-plan/prepare 为国内制品准入；新增现场分支待资格通过
  --full       显式批准后依次执行构建、cross-tool 和全部工具 live 门禁
EOF
}

case "${1:---preflight}" in
  --ga-history)
    [[ $# == 1 ]] || exit 2
    "$PY" -B "$ROOT/tests/helpers/ga_history.py" --matrix tests/tools-test-matrix.yaml --check-source --compare
    ;;
  --parameter-status)
    "$PY" -B "$ROOT/tests/helpers/tools-parameter-audit.py" status
    ;;
  --parameter-final)
    source "$ROOT/tests/helpers/ga_gate_result.sh"
    ga_gate_enable_cleanup
    historical_inputs=$("$PY" -B "$ROOT/tests/helpers/tools-production-audit.py" historical-inputs)
    parameter_inputs=()
    if [[ -n "$historical_inputs" ]]; then
      mapfile -t parameter_inputs <<< "$historical_inputs"
    fi
    ga_gate_inputs tests/run_tools_regression.sh tests/tools-test-matrix.yaml \
      tests/helpers/tools-production-audit.py tests/helpers/tools-parameter-audit.py \
      tests/tools-parameter-coverage.json "${parameter_inputs[@]}"
    mkdir -p "$ROOT/logs"
    state="$GA_GATE_WORK/run"
    gate_log="$ROOT/logs/tools-parameters-final-${GA_GATE_WORK##*/}.log"
    bash "$ROOT/tests/helpers/run-durable-gate.sh" "$state" TOOLS_PARAMETERS_FINAL_EXIT \
      "$PY" -B "$ROOT/tests/helpers/tools-production-audit.py" parameter-final \
      2>&1 | tee "$gate_log"
    test "$(cat "${state}.exit")" = 0
    test "$(cat "${state}.finalized")" = 0
    grep -Fx 'TOOLS_CLEAN_VERIFY_PASS scope=all-tools-parameter-acceptance' "$gate_log" > "$GA_GATE_WORK/cleanup.log"
    cat "${state}.exit" "${state}.finalized" > "$GA_GATE_WORK/fences"
    parameter_marker=$("$PY" -B - "$ROOT/tests/tools-parameter-coverage.json" <<'PY_MARKER'
import json
import sys
from pathlib import Path

inventory = json.loads(Path(sys.argv[1]).read_text())['tools']
contexts = sum(len(tool['parameters']) for tool in inventory.values())
print(f'TOOLS_ALL_PARAMETERS_ACCEPTANCE_PASS tools={len(inventory)} contexts={contexts}')
PY_MARKER
    )
    ga_gate_record "$0 --parameter-final" tools/parameters TOOLS_PARAMETERS_FINAL_EXIT \
      "$gate_log" "$GA_GATE_WORK/fences" \
      --marker "$parameter_marker" \
      --cleanup 'TOOLS_CLEAN_VERIFY_PASS scope=all-tools-parameter-acceptance'
    ;;
  --parameter-contracts)
    "$PY" -B "$ROOT/tests/helpers/tools-parameter-audit.py" run --tool "${TOOLS_PARAMETER_TOOL:?指定独立工具名}"
    ;;
  --starmigrt-preflight)
    "$PY" -B "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    STARMIGRT_TEST_TMP="$(mktemp -d /tmp/kubeauto-starmigrt-contract.XXXXXX)"
    trap 'rm -rf "$STARMIGRT_TEST_TMP"' EXIT
    (
      cd "$ROOT"
      KUBEAUTO_LOG_DIR="$STARMIGRT_TEST_TMP" PYTHONDONTWRITEBYTECODE=1 "$PY" -B -m unittest \
        tests.unit.test_starmigrt_contract \
        tests.unit.test_starmigrt_gate_contract \
        tests.unit.test_tools_matrix_contract.ToolsMatrixContractTests.test_tools_matrix_summary_matches_cases \
        tests.unit.test_tools_matrix_contract.ToolsMatrixContractTests.test_public_function_inventory_is_fully_mapped_to_cases \
        -v
    )
    echo STARMIGRT_PREFLIGHT_PASS
    ;;
  --starmigrt-status|--starmigrt-qualify|--starmigrt-full)
    stage="${1#--starmigrt-}"
    "$PY" -B "$ROOT/tests/helpers/starmigrt-live.py" "$stage"
    ;;
  --star-compose-preflight|--star-compose-status|--star-compose-be|--star-compose-cn|--star-compose-full)
    stage="${1#--star-compose-}"
    "$PY" "$ROOT/tests/helpers/starrocks-compose-live.py" "$stage"
    ;;
  --preflight)
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    tools_test_tmp="$(mktemp -d /tmp/kubeauto-tools-preflight.XXXXXX)"
    trap 'rm -rf "$tools_test_tmp"' EXIT
    KUBEAUTO_LOG_DIR="$tools_test_tmp" KAFKA_LOG_DIR="$tools_test_tmp" STARROCKS_LOG_DIR="$tools_test_tmp" MYSQL_MIGRATION_LOG_DIR="$tools_test_tmp" PYTHONDONTWRITEBYTECODE=1 \
      "$PY" -B -m unittest tests.unit.test_tools_execution_boundary_contract tests.unit.test_tools_config_failure_contract tests.unit.test_tools_matrix_contract \
      tests.unit.test_subprocess_environment_contract tests.unit.test_mysql_backup_gate_contract \
      tests.unit.test_mybackup_cli_contract.CommandObservabilityTests tests.unit.test_mybackup_cli_contract.XtraBackupStreamingTests \
      tests.unit.test_mybackup_replication_contract tests.unit.test_mysql80_binary_artifact_contract \
      tests.unit.test_mybackup_offline_contract tests.unit.test_mysql80_binary_live_contract tests.unit.test_mybackup_native_build_contract \
      tests.unit.test_tools_execution_inventory_contract tests.unit.test_tools_help_contract tests.unit.test_tools_evidence_dependency_contract \
      tests.unit.test_mysql80_evidence_dependency_contract tests.unit.test_mybackup_legacy_handoff_contract \
      tests.unit.test_tools_api_fixture_contract \
      tests.unit.test_publish_load_fixture_contract tests.unit.test_mysql80_recovery_contract \
      tests.unit.test_lab_cleanup_process_contract tests.unit.test_mysql_portability_contract \
      tests.unit.test_tools_production_audit_contract tests.unit.test_tools_supply_chain_contract \
      tests.unit.test_tools_parameter_audit_contract tests.unit.test_tools_remote_parameters \
      tests.unit.test_netcheck_parameters tests.unit.test_ovpn_parameters tests.unit.test_calico_parameters \
      tests.unit.test_kubebackup_parameters tests.unit.test_kubepublish_parameters tests.unit.test_kafka_parameters \
      tests.unit.test_migration_parameters tests.unit.test_mylogi_parameters tests.unit.test_mysql_parameter_routing \
      tests.unit.test_starcli_parameters tests.unit.test_kafka_fixture_contract tests.unit.test_tools_calico_lab_contract \
      tests.unit.test_calico_stage_failure_contract \
      tests.unit.test_kube_backup_cli tests.unit.test_kube_publish_cli_contract tests.unit.test_migration_cli_contract -q
    echo TOOLS_PREFLIGHT_PASS
    ;;
  --remote-bootstrap-live|--ovpn-config-live|--calico-delete-live|--execution-audit-preflight|--publish-load-live|--netcheck-live)
    "$PY" -B "$ROOT/tests/helpers/tools-execution-boundary-live.py" "${1#--}"
    ;;
  --supply-chain-audit)
    "$PY" -B "$ROOT/tests/helpers/tools-supply-chain-audit.py"
    ;;
  --production-audit)
    if [[ $# == 2 && "$2" == --historical ]]; then
      "$PY" -B "$ROOT/tests/helpers/ga_history.py" --tools-reuse
      exit 0
    fi
    [[ $# == 1 ]] || exit 2
    "$PY" -B "$ROOT/tests/helpers/tools-production-audit.py" audit
    ;;
  --status)
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    "$PY" -B "$ROOT/tests/helpers/tools-production-audit.py" status
    "$PY" - <<'PY_STATUS' "$MATRIX"
import collections, sys, yaml
data = yaml.safe_load(open(sys.argv[1], encoding="utf-8"))
groups = collections.defaultdict(list)
for case in data["test_cases"]:
    groups[case["tool"]].append(case)
applicable = [c for c in data["test_cases"] if c["status"] != "na"]
counts = collections.Counter(c["status"] for c in applicable)
complete = sum(all(c["status"] in ("pass", "na") for c in cases) for cases in groups.values())
print("矩阵验收 {}/{} PASS，待验收 {} 项（失败 {} 项）；能力阶段 {}/{}".format(counts["pass"], len(applicable), counts["pending"]+counts["fail"], counts["fail"], complete, len(groups)))
for tool, cases in groups.items():
    print(tool + ": " + ", ".join(c["id"] + "=" + c["status"] for c in cases))
PY_STATUS
    ;;
  --build-only)
    command -v rsync >/dev/null 2>&1 || { echo "TOOLS_BUILD_PREFLIGHT_FAIL: rsync missing" >&2; exit 127; }
    LOCK="${TMPDIR:-/tmp}/kubeauto-tools-run.lock"
    exec 9>"$LOCK"
    flock -n 9 || { echo "TOOLS_BUILD_BLOCKED: another tools run owns $LOCK" >&2; exit 2; }
    # Hold the same host/shared-resource leases as the fixed middleware runners.
    acquire_tools_host_lease() {
      coproc TOOLS_HOST_LEASE { ssh -o BatchMode=yes -o ConnectTimeout=8 "$1" \
        "flock -n /run/lock/kubeauto-core-pool.lock flock -n /var/lock/kubeauto-redis-core-pool.lock flock -n /var/lock/kubeauto-ceph-compute.lock sh -c 'echo TOOLS_HOST_LEASE_READY; cat >/dev/null'"; }
      local lease_marker
      read -r lease_marker <&"${TOOLS_HOST_LEASE[0]}"
      [[ "$lease_marker" == TOOLS_HOST_LEASE_READY ]] || { echo TOOLS_HOST_LEASE_REFUSED >&2; exit 2; }
    }
    acquire_tools_host_lease "$BUILD_HOST"
    stage="$(mktemp -d /tmp/kubeauto-tools-artifacts.XXXXXX)"
    mkdir "$stage/provenance"
    "$PY" -B - "$ROOT" "$stage/provenance/inputs.json" "${TOOLS[@]}" <<'PY_BUILD_INPUTS'
import hashlib, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
files = ['tools-onefile.spec', 'tests/helpers/build-tools-rocky8.sh', 'tests/run_tools_regression.sh']
for tool in sys.argv[3:]:
    matches = list((root/'tools').rglob(tool+'.py'))
    if len(matches) != 1:
        raise SystemExit('TOOLS_BUILD_SOURCE_REFUSED '+tool)
    files.append(str(matches[0].relative_to(root)))
pathlib.Path(sys.argv[2]).write_text(json.dumps({name: hashlib.sha256((root/name).read_bytes()).hexdigest() for name in files}))
PY_BUILD_INPUTS
    evidence_log="$ROOT/logs/tools-build-failure-$(date +%Y%m%d-%H%M%S).log"
    cleanup() (
      set +e
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$BUILD_HOST" \
        "$BUILD_SUDO docker rm -f kubeauto-rocky8-tools-build >/dev/null 2>&1 || true; $BUILD_SUDO rm -rf '$BUILD_SOURCE' '$BUILD_OUTPUT' '$BUILD_LOG' '${BUILD_GATE}.pid' '${BUILD_GATE}.exit' '${BUILD_GATE}.finalized' /tmp/build-tools-rocky8.sh /tmp/lab-docker-bootstrap.sh /tmp/run-durable-gate.sh" >/dev/null 2>&1
      rm -rf "$stage"
    )
    trap cleanup EXIT INT TERM
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$BUILD_HOST" \
      "$BUILD_SUDO rm -rf '$BUILD_SOURCE' '$BUILD_OUTPUT'; $BUILD_SUDO mkdir -p '$BUILD_SOURCE'; $BUILD_SUDO chown -R '$BUILD_USER':'$BUILD_USER' '$BUILD_SOURCE'"
    rsync -a --delete --exclude .git --exclude .venv --exclude build --exclude dist \
      --exclude logs --exclude .cache --exclude __pycache__ --exclude '*.pyc' -e "ssh -o BatchMode=yes -o StrictHostKeyChecking=no" \
      "$ROOT/" "$BUILD_HOST:$BUILD_SOURCE/"
    scp -o BatchMode=yes -o StrictHostKeyChecking=no "$ROOT/tests/helpers/build-tools-rocky8.sh" \
      "$ROOT/tests/helpers/run-durable-gate.sh" "$ROOT/tests/helpers/lab-docker-bootstrap.sh" "$BUILD_HOST:/tmp/"
    if [[ "${TOOLS_BOOTSTRAP_DOCKER:-no}" == yes ]]; then
      [[ "$BUILD_HOST" == root@192.168.47.137 ]] || { echo TOOLS_BOOTSTRAP_SCOPE_REFUSED >&2; exit 2; }
      ssh -o BatchMode=yes -o ConnectTimeout=8 "$BUILD_HOST" "bash /tmp/lab-docker-bootstrap.sh '$BUILD_SOURCE'"
    fi
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$BUILD_HOST" \
      "$BUILD_SUDO chmod 0755 /tmp/build-tools-rocky8.sh /tmp/run-durable-gate.sh; $BUILD_SUDO rm -f '$BUILD_LOG' '${BUILD_GATE}.pid' '${BUILD_GATE}.exit' '${BUILD_GATE}.finalized'; $BUILD_SUDO nohup bash /tmp/run-durable-gate.sh '$BUILD_GATE' TOOLS_BUILD_EXIT env TOOLS_SELECTED='${TOOLS_SELECTED:-}' bash /tmp/build-tools-rocky8.sh '$BUILD_SOURCE' '$BUILD_OUTPUT' >'$BUILD_LOG' 2>&1 </dev/null &"
    build_deadline=$((SECONDS + 1800))
    while ! ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$BUILD_HOST" "$BUILD_SUDO test -s '${BUILD_GATE}.exit'" >/dev/null 2>&1; do
      if [[ "$SECONDS" -ge "$build_deadline" ]]; then
        {
          echo "TOOLS_BUILD_TIMEOUT seconds=1800 host=$BUILD_HOST"
          ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$BUILD_HOST" \
            "$BUILD_SUDO tail -n 240 '$BUILD_LOG'" || true
        } | tee "$evidence_log"
        echo "TOOLS_BUILD_FAILURE_LOG=$evidence_log" >&2
        exit 124
      fi
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$BUILD_HOST" "$BUILD_SUDO tail -n 20 '$BUILD_LOG'" || true
      sleep 10
    done
    build_rc="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$BUILD_HOST" "$BUILD_SUDO cat '${BUILD_GATE}.exit'")"
    if [[ "$build_rc" != 0 ]]; then
      {
        echo "TOOLS_BUILD_FAILURE_EVIDENCE rc=$build_rc host=$BUILD_HOST"
        ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$BUILD_HOST" "$BUILD_SUDO tail -n 240 '$BUILD_LOG'" || true
      } | tee "$evidence_log"
      echo "TOOLS_BUILD_FAILURE_LOG=$evidence_log" >&2
      exit "$build_rc"
    fi
    for tool in "${TOOLS[@]}"; do
      scp -q -o BatchMode=yes -o StrictHostKeyChecking=no "$BUILD_HOST:$BUILD_OUTPUT/$tool" "$stage/$tool"
      test -x "$stage/$tool"
    done
    test "$(find "$stage" -maxdepth 1 -type f | wc -l)" -eq "${#TOOLS[@]}"
    mkdir -p "$ROOT/dist"
    # Keep the target-built binary as the only live input; a developer-host
    # dist/ binary can require a newer glibc than the Rocky 8.10 contract.
    for tool in "${TOOLS[@]}"; do
      install -m 0755 "$stage/$tool" "$ROOT/dist/${tool}-rocky8"
    done
    for tool in "${TOOLS[@]}"; do sha256sum "$stage/$tool"; done
    "$PY" - "$ROOT" "${TOOLS_SELECTED:-MyBackupCli,MyLogiBackupCli}" "$stage/provenance/inputs.json" <<'PY_BUILD_PROOF'
import hashlib, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
selected = set(sys.argv[2].split(','))
for name, expected in json.loads(pathlib.Path(sys.argv[3]).read_text()).items():
    if hashlib.sha256((root/name).read_bytes()).hexdigest() != expected:
        raise SystemExit('TOOLS_BUILD_INPUT_CHANGED '+name)
for tool, proof_name in (('NetCheckCli', 'netcheck-build.json'), ('KubeBackupCli', 'kube-backup-build.json'), ('KubePublishCli', 'kube-publish-build.json'), ('KafkaCli', 'kafka-build.json'), ('StarCli', 'starcli-build.json'), ('CalicoPolicyCli', 'calico-build.json'), ('OvpnUserCli', 'ovpn-build.json')):
    if tool in selected:
        directory = {'KafkaCli': 'kafka', 'StarCli': 'starrocks'}.get(tool, 'k8stools')
        files = [('tools/'+tool+'.py' if tool in ('OvpnUserCli','NetCheckCli') else 'tools/' + directory + '/' + tool + '.py'), 'tools-onefile.spec', 'tests/helpers/build-tools-rocky8.sh']
        proof = {'inputs': {name: hashlib.sha256((root/name).read_bytes()).hexdigest() for name in files},
                 'artifacts': {tool: hashlib.sha256((root/'dist'/(tool+'-rocky8')).read_bytes()).hexdigest()},
                 'runtime': 'Rocky 8.10; glibc 2.28; Python 3.12; PyInstaller 6.16.0',
                 'dependencies': ['kubernetes==35.0.0', 'PyYAML==6.0.3', 'tenacity==9.1.2'] if tool == 'KubeBackupCli' else ['distro==1.9.0'] if tool == 'StarCli' else []}
        target = root/'dist'/proof_name
        if target.is_symlink(): target.unlink()
        target.write_text(json.dumps(proof, indent=2)+'\n')
if 'MigrationCli' in selected:
    files = ['tools/mysqltools/MigrationCli.py', 'tools-onefile.spec', 'tests/helpers/build-tools-rocky8.sh']
    proof = {'inputs': {name: hashlib.sha256((root/name).read_bytes()).hexdigest() for name in files},
             'artifacts': {'MigrationCli': hashlib.sha256((root/'dist/MigrationCli-rocky8').read_bytes()).hexdigest()},
             'runtime': 'Rocky 8.10; glibc 2.28; Python 3.12; PyInstaller 6.16.0; PyMySQL 1.1.2; cryptography 45.0.5'}
    (root/'dist/mysql-migration-build.json').write_text(json.dumps(proof, indent=2)+'\n')
    if selected == {'MigrationCli'}:
        raise SystemExit(0)
if not selected & {'MyBackupCli', 'MyLogiBackupCli'}:
    raise SystemExit(0)
previous_path = root/'dist/mysql-backup-build.json'
previous = json.loads(previous_path.read_text()) if previous_path.exists() else {}
for name in {'MyBackupCli', 'MyLogiBackupCli'} - selected:
    source = 'tools/mysqltools/'+name+'.py'
    if previous.get('inputs', {}).get(source) != hashlib.sha256((root/source).read_bytes()).hexdigest() or previous.get('artifacts', {}).get(name) != hashlib.sha256((root/'dist'/(name+'-rocky8')).read_bytes()).hexdigest():
        raise SystemExit('TOOLS_BUILD_REUSE_REFUSED '+name)
files = ['tools/mysqltools/MyBackupCli.py', 'tools/mysqltools/MyLogiBackupCli.py', 'tools-onefile.spec', 'tests/helpers/build-tools-rocky8.sh']
proof = {'inputs': {name: hashlib.sha256((root/name).read_bytes()).hexdigest() for name in files},
         'artifacts': {name: hashlib.sha256((root/'dist'/(name+'-rocky8')).read_bytes()).hexdigest() for name in ('MyBackupCli', 'MyLogiBackupCli')},
         'runtime': 'Rocky 8.10; glibc 2.28; Python 3.12; PyInstaller 6.16.0'}
(root/'dist/mysql-backup-build.json').write_text(json.dumps(proof, indent=2)+'\n')
PY_BUILD_PROOF
    echo "TOOLS_BUILD_PASS count=${#TOOLS[@]} glibc=2.28 starcli=$ROOT/dist/StarCli-rocky8 mylogi=$ROOT/dist/MyLogiBackupCli-rocky8"
    ;;
  --mysql-backup-live)
    if [[ "${MYSQL_BACKUP_STAGE:-}" == binary80-* ]]; then
      "$PY" -B "$ROOT/tests/helpers/mysql80-binary-artifacts.py" "${MYSQL_BACKUP_STAGE#binary80-}"
      exit "$?"
    fi
    if [[ "${MYSQL_BACKUP_STAGE:-}" == physical80-* ]]; then
      "$PY" -B "$ROOT/tests/helpers/mysql80-physical-live.py" "${MYSQL_BACKUP_STAGE#physical80-}"
      exit "$?"
    fi
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    stage="${MYSQL_BACKUP_STAGE:-full}"
    [[ "$stage" == physical || "$stage" == logical || "$stage" == portability || "$stage" == full ]] || exit 2
    bash -n "$ROOT/tests/helpers/mysql-backups-regression.sh"
    source "$ROOT/tests/helpers/ga_gate_result.sh"
    ga_gate_enable_cleanup
    backup_test_tmp="$(mktemp -d /tmp/kubeauto-mysql-backup-contract.XXXXXX)"
    trap 'rm -rf "$backup_test_tmp"; ga_gate_cleanup_workspace' EXIT
    trap 'rm -rf "$backup_test_tmp"; ga_gate_cleanup_workspace; exit 130' INT
    trap 'rm -rf "$backup_test_tmp"; ga_gate_cleanup_workspace; exit 143' TERM
    KUBEAUTO_LOG_DIR="$backup_test_tmp" PYTHONDONTWRITEBYTECODE=1 "$PY" -m unittest tests.unit.test_mybackup_cli_contract tests.unit.test_mylogi_backup_cli_contract tests.unit.test_mysql_backup_gate_contract tests.unit.test_tools_matrix_contract -q
    if [[ "$stage" == full ]]; then
      "$PY" - "$MATRIX" <<'PYGATE'
import sys, yaml
matrix = yaml.safe_load(open(sys.argv[1]))
required = [c for c in matrix['test_cases'] if c['tool'] in ('MyBackupCli', 'MyLogiBackupCli') or (c['id'].startswith('TL-X-') and c['id'] != 'TL-X-09')]
refused = [c['id'] for c in required if c['status'] != 'pass']
if refused:
    raise SystemExit('MYSQL_BACKUP_FINAL_PREREQUISITES_REFUSED ' + ','.join(refused))
import hashlib, json, pathlib, subprocess
root = pathlib.Path(sys.argv[1]).resolve().parents[1]
audit = [sys.executable, '-B', str(root/'tests/helpers/tools-production-audit.py')]
if ((root/'tests/evidence/ga-tools-lifecycle-inputs.json').is_file()
        and subprocess.check_output([*audit, 'historical-inputs'], text=True).strip()):
    subprocess.run([*audit, 'audit'], check=True)
    raise SystemExit(0)
evidence = root/matrix['mysql_backup_requalification']['evidence']
if not evidence.is_file():
    raise SystemExit('MYSQL_BACKUP_FINAL_QUALIFICATION_MISSING')
proof = json.loads(evidence.read_text())
required_inputs = {
    'tools/mysqltools/MyBackupCli.py', 'tools/mysqltools/MyLogiBackupCli.py',
    'tools-onefile.spec', 'tests/run_tools_regression.sh',
    'tests/helpers/build-tools-rocky8.sh', 'tests/helpers/mybackup-cli-live-regression.sh',
    'tests/helpers/mylogi-backup-live-regression.sh', 'tests/helpers/mysql-backups-regression.sh',
    'tests/helpers/supervise-mysql-backups.py',
}
if not required_inputs <= proof.get('inputs', {}).keys() or not {'physical','logical','portability'} <= proof.get('stages', {}).keys():
    raise SystemExit('MYSQL_BACKUP_FINAL_QUALIFICATION_INCOMPLETE')
for name, expected in proof['inputs'].items():
    if not (root/name).is_file() or hashlib.sha256((root/name).read_bytes()).hexdigest() != expected:
        raise SystemExit('MYSQL_BACKUP_FINAL_INPUT_STALE '+name)
for stage in ('physical', 'logical', 'portability'):
    record = proof['stages'][stage]
    raw = root/record['log']
    if hashlib.sha256(raw.read_bytes()).hexdigest() != record['sha256']:
        raise SystemExit('MYSQL_BACKUP_FINAL_LOG_STALE '+stage)
    if (root/record['remote_status']).read_text().split() != ['0', '0'] or raw.with_suffix('.exit').read_text().strip() != '0' or raw.with_suffix('.finalized').read_text().strip() != '0':
        raise SystemExit('MYSQL_BACKUP_FINAL_DURABLE_REFUSED '+stage)
    archive = root/record['archive']
    if hashlib.sha256(archive.read_bytes()).hexdigest() != record['archive_sha256']:
        raise SystemExit('MYSQL_BACKUP_FINAL_ARCHIVE_STALE '+stage)
    text = raw.read_text()
    markers = ['MYSQL_BACKUP_RELEASE_PASS stage='+stage, 'TOOLS_CLEAN_VERIFY_PASS scope=mysql-backup-release']
    if stage == 'physical':
        markers += ['MYBACKUP_NATIVE_BACKUP_PASS','MYBACKUP_NATIVE_PREPARE_PASS','MYBACKUP_RESTORE_READBACK_PASS']
    elif stage == 'logical':
        for version in ('8.0.46','8.4.4','9.2.0'):
            markers += ['MYLOGI_RESTORE_READBACK_PASS version='+version, 'MYLOGI_REAL_TIMER_EXECUTION_PASS version='+version, 'MYLOGI_NATIVE_ARCHIVE_DIAGNOSTICS_PASS version='+version]
    else:
        markers += ['MYSQL_BACKUP_PORTABILITY_PASS runtime='+runtime+' tools=2' for runtime in ('rocky8','debian12','ubuntu24')]
    for marker in markers:
        if marker not in text:
            raise SystemExit('MYSQL_BACKUP_FINAL_MARKER_MISSING '+marker)
    import re
    if re.search(r'FATAL ERROR|Traceback|_FAILED|_FAIL\b|MYSQL_BACKUP_RELEASE_EXIT rc=[^0]', text):
        raise SystemExit('MYSQL_BACKUP_FINAL_FAILURE_MARKER '+stage)

# The qualification is assembled from separately accepted current stages.
# Recheck their original owning inputs, not only the assembly's file hashes.
subprocess.run([*audit, 'audit'], check=True)

PYGATE
    fi
    "$PY" - "$ROOT" <<'PY_ARTIFACT_PROOF'
import hashlib, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
proof = json.loads((root/'dist/mysql-backup-build.json').read_text())
for name, expected in proof['inputs'].items():
    if hashlib.sha256((root/name).read_bytes()).hexdigest() != expected:
        raise SystemExit('MYSQL_BACKUP_BUILD_INPUT_STALE '+name)
for name, expected in proof['artifacts'].items():
    if hashlib.sha256((root/'dist'/(name+'-rocky8')).read_bytes()).hexdigest() != expected:
        raise SystemExit('MYSQL_BACKUP_BUILD_ARTIFACT_STALE '+name)
PY_ARTIFACT_PROOF
    for tool in MyBackupCli MyLogiBackupCli; do
      test -x "$ROOT/dist/$tool-rocky8"
    done
    if [[ "$stage" == full ]]; then
      ga_gate_inputs tests/run_tools_regression.sh tests/tools-test-matrix.yaml \
        tests/helpers/tools-production-audit.py tests/helpers/mysql-backups-regression.sh \
        tests/helpers/mybackup-cli-live-regression.sh tests/helpers/mylogi-backup-live-regression.sh \
        tests/helpers/supervise-mysql-backups.py tools/mysqltools/MyBackupCli.py \
        tools/mysqltools/MyLogiBackupCli.py tools-onefile.spec \
        dist/MyBackupCli-rocky8 dist/MyLogiBackupCli-rocky8 dist/mysql-backup-build.json
    fi
    host=ubuntu@192.168.47.138
    remote=/tmp/kubeauto-mysql-backup-release
    state="$ROOT/logs/mysql-backups-$stage-$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$ROOT/logs"
    # The remote helper acquires the host lease before touching any fixture.
    # Never delete a pre-existing staging directory owned by another run.
    ssh -o BatchMode=yes -o ConnectTimeout=8 "$host" "mkdir '$remote'"
    scp -q -o BatchMode=yes "$ROOT/dist/MyBackupCli-rocky8" "$ROOT/dist/MyLogiBackupCli-rocky8" \
      "$ROOT/tests/helpers/mybackup-cli-live-regression.sh" "$ROOT/tests/helpers/mylogi-backup-live-regression.sh" \
      "$ROOT/tests/helpers/mysql-backups-regression.sh" "$ROOT/tests/helpers/run-durable-gate.sh" "$host:$remote/"
    ssh -o BatchMode=yes "$host" \
      "sudo -n nohup bash '$remote/run-durable-gate.sh' '$remote/state' MYSQL_BACKUP_RELEASE_EXIT bash '$remote/mysql-backups-regression.sh' '$stage' >'$remote/console.log' 2>&1 </dev/null &"
    set +e
    bash "$ROOT/tests/helpers/run-durable-gate.sh" "$state" MYSQL_BACKUP_LOCAL_EXIT \
      "$PY" "$ROOT/tests/helpers/supervise-mysql-backups.py" "$host" "$remote" "$state.log"
    rc=$?
    set -e
    test "$rc" -eq 0
    grep -q "^MYSQL_BACKUP_RELEASE_PASS stage=$stage$" "$state.log"
    grep -q '^TOOLS_CLEAN_VERIFY_PASS scope=mysql-backup-release' "$state.log"
    if [[ "$stage" == full ]]; then
      final_markers=$("$PY" -B "$ROOT/tests/helpers/tools-production-audit.py" verify-final "$state.log")
      final_proofs=()
      while IFS= read -r marker; do final_proofs+=(--marker "$marker"); done <<< "$final_markers"
      grep -E '^TOOLS_CLEAN_VERIFY_PASS scope=mysql-backup-release( |$)' "$state.log" > "$GA_GATE_WORK/cleanup.log"
      test "$(cat "${state}.exit")" = 0
      test "$(cat "${state}.finalized")" = 0
      ga_gate_record "$0 --mysql-backup-live" tools/mysql-backup/full MYSQL_BACKUP_RELEASE_EXIT \
        "$state.log" "$state.remote-status" \
        "${final_proofs[@]}" \
        --cleanup 'TOOLS_CLEAN_VERIFY_PASS scope=mysql-backup-release'
    fi
    ;;
  --star-artifact-prepare)
    star_host="${STARCLI_TEST_HOST:-root@192.168.122.2}"
    [[ "$star_host" == root@192.168.122.2 || "$star_host" == root@192.168.47.137 ]] || exit 2
    version="${STARCLI_FIXTURE_VERSION:-3.5.12}"
    [[ "$version" == 3.5.12 || "$version" == 3.5.14 ]] || exit 2
    # Hold the same host/shared-resource leases as the fixed middleware runners.
    acquire_tools_host_lease() {
      coproc TOOLS_HOST_LEASE { ssh -o BatchMode=yes -o ConnectTimeout=8 "$1" \
        "flock -n /run/lock/kubeauto-core-pool.lock flock -n /var/lock/kubeauto-redis-core-pool.lock flock -n /var/lock/kubeauto-ceph-compute.lock sh -c 'echo TOOLS_HOST_LEASE_READY; cat >/dev/null'"; }
      local lease_marker
      read -r lease_marker <&"${TOOLS_HOST_LEASE[0]}"
      [[ "$lease_marker" == TOOLS_HOST_LEASE_READY ]] || { echo TOOLS_HOST_LEASE_REFUSED >&2; exit 2; }
    }
    acquire_tools_host_lease "$star_host"
    state=/tmp/kubeauto-tools-star-artifact
    remote_log=/tmp/kubeauto-tools-star-artifact.log
    gate_log="$ROOT/logs/tools-star-artifact-$(date +%Y%m%d-%H%M%S).log"
    mkdir -p "$ROOT/logs"
    bash -n "$ROOT/tests/helpers/prepare-starrocks-fixture.sh"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$star_host" \
      "command -v curl >/dev/null; command -v sha256sum >/dev/null; df --output=avail -B1 /root | tail -n 1 | awk '{exit !(\$1 >= 5000000000)}'"
    scp -q -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 \
      "$ROOT/tests/helpers/prepare-starrocks-fixture.sh" "$ROOT/tests/helpers/run-durable-gate.sh" "$star_host:/tmp/"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$star_host" \
      "chmod 0755 /tmp/prepare-starrocks-fixture.sh /tmp/run-durable-gate.sh; rm -f '$remote_log' '$state'.pid '$state'.exit '$state'.finalized; nohup bash /tmp/run-durable-gate.sh '$state' TOOLS_STAR_ARTIFACT_EXIT env STARCLI_FIXTURE_VERSION='$version' STARCLI_PARALLEL_DOWNLOADS='${STARCLI_PARALLEL_DOWNLOADS:-1}' bash /tmp/prepare-starrocks-fixture.sh >'$remote_log' 2>&1 </dev/null &"
    while ! ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$star_host" "test -s '$state'.exit" >/dev/null 2>&1; do
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$star_host" "tail -n 3 '$remote_log'" || true
      sleep 15
    done
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$star_host" "cat '$remote_log'" | tee "$gate_log"
    test "$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$star_host" "cat '$state'.exit")" = 0
    test "$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$star_host" "cat '$state'.finalized")" = 0
    grep -q '^STARROCKS_FIXTURE_PASS ' "$gate_log"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$star_host" \
      "sha256sum -c '/root/StarRocks-${version}-centos-amd64.tar.gz.sha256' >/dev/null; rm -f /tmp/prepare-starrocks-fixture.sh /tmp/run-durable-gate.sh '$remote_log' '$state'.pid '$state'.exit '$state'.finalized"
    echo "TOOLS_STAR_ARTIFACT_PASS host=$star_host version=$version"
    ;;
  --cross-live)
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    bash -n "$ROOT/tests/helpers/tools-cross-host-regression.sh"
    cross_host=ubuntu@192.168.47.138
    cross_labels=(ubuntu-24.04 rocky-8.10 debian-12)
    cross_images=(
      rockylinux/rockylinux@sha256:e8a49c5403b687db05d4d67333fa45808fbe74f36e683cec7abb1f7d0f2338c6
      swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/library/debian@sha256:9df39a1d5bfac0249f0eef61a3ff74fcf7576c5947f23127c57e92267ad98ced
    )
    cross_root=/tmp/kubeauto-tools-cross-live
    gate_log="$ROOT/logs/tools-cross-live-$(date +%Y%m%d-%H%M%S).log"
    mkdir -p "$ROOT/logs"
    cleanup_cross_live() (
      set +e
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" \
        "docker rm -f kubeauto-tools-cross-debian-12 kubeauto-tools-cross-rocky-8-10 >/dev/null 2>&1 || true; rm -rf '$cross_root'; rm -f /tmp/tools-cross-host-regression.sh /tmp/run-durable-gate.sh /tmp/tools-cross-debian-pull.log /tmp/tools-cross-ubuntu-pull.log /tmp/kubeauto-tools-cross-*.pid /tmp/kubeauto-tools-cross-*.exit /tmp/kubeauto-tools-cross-*.finalized /tmp/kubeauto-tools-cross-*.log" >/dev/null 2>&1 || true
    )
    verify_cross_clean() {
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" \
        "test ! -e '$cross_root'; test ! -e /tmp/tools-cross-host-regression.sh; test ! -e /tmp/run-durable-gate.sh; ! docker ps -a --format '{{.Names}}' | grep -Eq '^kubeauto-tools-cross-(debian-12|rocky-8-10)$'; ! compgen -G '/tmp/kubeauto-tools-cross-*.*' >/dev/null"
    }
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" \
      "docker info >/dev/null; test \"\$(docker info --format '{{.DockerRootDir}}')\" = /data/docker; test \"\$(df -Pk /data/docker | awk 'NR==2{print \$4}')\" -ge 4194304"
    trap cleanup_cross_live EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    cleanup_cross_live
    verify_cross_clean
    for tool in "${TOOLS[@]}"; do
      binary="$ROOT/dist/${tool}-rocky8"
      [[ -x "$binary" ]] || { echo "TOOLS_CROSS_BLOCKED_BINARY tool=$tool" >&2; exit 2; }
    done
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" \
      "mkdir -p '$cross_root/bin' '$cross_root/work-rocky-8.10' '$cross_root/work-debian-12' '$cross_root/work-ubuntu-24.04'"
    for tool in "${TOOLS[@]}"; do
      scp -q -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 \
        "$ROOT/dist/${tool}-rocky8" "$cross_host:$cross_root/bin/$tool"
    done
    scp -q -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 \
      "$ROOT/tests/helpers/tools-cross-host-regression.sh" "$ROOT/tests/helpers/run-durable-gate.sh" "$cross_host:/tmp/"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" \
      "chmod 0755 '$cross_root'/bin/* /tmp/tools-cross-host-regression.sh /tmp/run-durable-gate.sh"
    for image in "${cross_images[@]}"; do
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" \
        "if ! docker image inspect '$image' >/dev/null 2>&1; then timeout 20m docker pull '$image' >/dev/null; fi; docker image inspect '$image' --format '{{json .RepoDigests}}' | grep -Fq '${image##*@}'"
    done
    state=/tmp/kubeauto-tools-cross-ubuntu-24.04
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" \
      "nohup env TOOLS_CROSS_ROOT='$cross_root/bin' TOOLS_CROSS_WORK='$cross_root/work-ubuntu-24.04' TOOLS_CROSS_HOST_LABEL=ubuntu-24.04 bash /tmp/run-durable-gate.sh '$state' TOOLS_CROSS_EXIT bash /tmp/tools-cross-host-regression.sh >'$state'.log 2>&1 </dev/null &"
    for i in "${!cross_images[@]}"; do
      label="${cross_labels[$((i + 1))]}"; image="${cross_images[$i]}"; state="/tmp/kubeauto-tools-cross-$label"; container="kubeauto-tools-cross-${label//./-}"
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" \
        "nohup bash /tmp/run-durable-gate.sh '$state' TOOLS_CROSS_EXIT docker run --rm --name '$container' -v '$cross_root/bin:/tools:ro' -v '$cross_root/work-$label:/work' -v /tmp/tools-cross-host-regression.sh:/tmp/tools-cross-host-regression.sh:ro -e TOOLS_CROSS_ROOT=/tools -e TOOLS_CROSS_WORK=/work -e TOOLS_CROSS_HOST_LABEL='$label' '$image' bash /tmp/tools-cross-host-regression.sh >'$state'.log 2>&1 </dev/null &"
    done
    for label in "${cross_labels[@]}"; do
      state="/tmp/kubeauto-tools-cross-$label"
      started=0
      for _ in $(seq 1 10); do
        if ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" "test -s '$state'.pid"; then started=1; break; fi
        sleep 1
      done
      [[ "$started" -eq 1 ]] || { echo "TOOLS_CROSS_START_FAILED runtime=$label" >&2; exit 1; }
    done
    complete=0
    deadline=$((SECONDS + 180))
    while [[ "$complete" -lt "${#cross_labels[@]}" ]]; do
      [[ "$SECONDS" -lt "$deadline" ]] || { echo "TOOLS_CROSS_TIMEOUT completed=$complete" >&2; exit 124; }
      complete=0
      for label in "${cross_labels[@]}"; do
        state="/tmp/kubeauto-tools-cross-$label"
        ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" "test -s '$state'.exit" >/dev/null 2>&1 && complete=$((complete + 1))
      done
      [[ "$complete" -eq "${#cross_labels[@]}" ]] || sleep 5
    done
    : >"$gate_log"
    for label in "${cross_labels[@]}"; do
      state="/tmp/kubeauto-tools-cross-$label"
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" "cat '$state'.log" | tee -a "$gate_log"
      test "$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" "cat '$state'.exit")" = 0
      test "$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$cross_host" "cat '$state'.finalized")" = 0
      grep -q "^TOOLS_CROSS_HOST_PASS host=$label tools=${#TOOLS[@]}$" "$gate_log"
    done
    test "$(grep -c '^TOOLS_CROSS_CLI_PASS ' "$gate_log")" -eq $((${#TOOLS[@]} * ${#cross_labels[@]}))
    ! grep -Eq 'TOOLS_CROSS_EXIT rc=[^0]' "$gate_log"
    cleanup_cross_live
    verify_cross_clean
    echo "TOOLS_CROSS_LIVE_REGRESSION_PASS host=138 runtimes=rocky-8.10,debian-12,ubuntu-24.04 tools=${#TOOLS[@]}" | tee -a "$gate_log"
    echo "TOOLS_CLEAN_VERIFY_PASS scope=cross-tools host=138" | tee -a "$gate_log"
    ;;
  --calico-stage|--calico-live)
    "$PY" -B "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    bash -n "$ROOT/tests/helpers/calico-live-regression.sh"
    "$PY" -B "$ROOT/tests/helpers/tools-calico-delivery.py" "${1#--calico-}"
    ;;
  --kube-backup-live)
    KUBE_BACKUP_HOST="${KUBE_BACKUP_TEST_HOST:-root@192.168.122.243}"
    [[ "$KUBE_BACKUP_HOST" == root@192.168.122.243 ]] || { echo "KUBE_BACKUP_LIVE_BLOCKED_UNAUTHORIZED_HOST" >&2; exit 2; }
    if [[ -n "${KUBE_BACKUP_TEST_CONTEXT:-}" ]]; then
      KUBE_BACKUP_CONTEXT="$KUBE_BACKUP_TEST_CONTEXT"
    else
      KUBE_BACKUP_CONTEXT="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$KUBE_BACKUP_HOST" kubectl config current-context)"
      [[ -n "$KUBE_BACKUP_CONTEXT" ]] || { echo "KUBE_BACKUP_LIVE_CONTEXT_DISCOVERY_FAILED" >&2; exit 2; }
    fi
    echo "KUBE_BACKUP_LIVE_CONTEXT context=$KUBE_BACKUP_CONTEXT"
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    lock="${TMPDIR:-/tmp}/kubeauto-tools-kube-backup-run.lock"
    exec 9>"$lock"
    flock -n 9 || { echo "KUBE_BACKUP_LIVE_BLOCKED: another KubeBackup run owns $lock" >&2; exit 2; }
    state="${TMPDIR:-/tmp}/kubeauto-tools-kube-backup-live"
    gate_log="$ROOT/logs/tools-kube-backup-live-$(date +%Y%m%d-%H%M%S).log"
    set +e
    bash "$ROOT/tests/helpers/run-durable-gate.sh" "$state" TOOLS_KUBE_BACKUP_EXIT \
      env PYTHON="$PY" bash "$ROOT/tests/helpers/kube-backup-live-regression.sh" \
      "$ROOT/tools/k8stools/KubeBackupCli.py" "$KUBE_BACKUP_HOST" "$KUBE_BACKUP_CONTEXT" \
      2>&1 | tee "$gate_log"
    gate_rc=${PIPESTATUS[0]}
    set -e
    test "$gate_rc" -eq 0
    test "$(cat "${state}.exit")" = 0
    test "$(cat "${state}.finalized")" = 0
    grep -q '^KUBE_BACKUP_LIVE_REGRESSION_PASS ' "$gate_log"
    grep -q '^KUBE_BACKUP_CLEAN_VERIFY_PASS ' "$gate_log"
    cp "${state}.exit" "$ROOT/logs/tools-kube-backup-live-$(basename "$gate_log" .log).exit"
    cp "${state}.finalized" "$ROOT/logs/tools-kube-backup-live-$(basename "$gate_log" .log).finalized"
    echo "TOOLS_CLEAN_VERIFY_PASS scope=kube-backup host=$KUBE_BACKUP_HOST" | tee -a "$gate_log"
    rm -f "${state}.pid" "${state}.exit" "${state}.finalized"
    ;;
  --kafka-live)
    KAFKA_HOST="${KAFKA_TEST_HOST:-root@192.168.122.2}"
    KAFKA_MULTI_NODES=(192.168.122.243 192.168.122.246 192.168.122.193 192.168.122.210 192.168.122.216)
    KAFKA_MULTI_ROOT=/tmp/kafka-cli-multi
    [[ "$KAFKA_HOST" == root@192.168.122.2 ]] || { echo "KAFKA_LIVE_BLOCKED_UNAUTHORIZED_HOST" >&2; exit 2; }
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    lock="${TMPDIR:-/tmp}/kubeauto-tools-kafka-run.lock"; exec 9>"$lock"
    flock -n 9 || { echo "KAFKA_LIVE_BLOCKED: another Kafka run owns $lock" >&2; exit 2; }
    state="${TMPDIR:-/tmp}/kubeauto-tools-kafka-live"; remote_log=/tmp/kafka-cli-live.log
    gate_log="$ROOT/logs/tools-kafka-live-$(date +%Y%m%d-%H%M%S).log"
    kafka_lease_token="kafka-tools-$$-$(date +%s)"
    kafka_leases_ready=no
    cleanup_kafka_live() (
      set +e
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$KAFKA_HOST" \
        "pkill -f '[k]afka.Kafka.*kafka-cli-' || true; rm -f /tmp/KafkaCli.py /tmp/kafka-fixture-prepare.py /tmp/kafka-cli-live-regression.sh /tmp/kafka-cli-multinode-regression.sh /tmp/run-durable-gate.sh '$remote_log' '${state}.pid' '${state}.exit' '${state}.finalized' /tmp/kafka-cli-multi-broker-down.out; rm -rf /tmp/kafka-cli-live '$KAFKA_MULTI_ROOT'"
      if [[ "$kafka_leases_ready" == yes ]]; then
        for node in "${KAFKA_MULTI_NODES[@]}"; do
          ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 "root@$node" \
            "if test -f '$KAFKA_MULTI_ROOT/.lease' && test \"\$(cat '$KAFKA_MULTI_ROOT/.lease')\" = '$kafka_lease_token'; then pkill -f '[k]afka.Kafka.*kafka-cli-multi' || true; rm -rf '$KAFKA_MULTI_ROOT'; fi" || true
        done
      fi
    )
    trap cleanup_kafka_live EXIT INT TERM
    echo "KAFKA_LIVE_STAGE control-ssh-bootstrap"
    bash "$ROOT/tests/helpers/lab-control-ssh-bootstrap.sh" "$KAFKA_HOST" \
      root@192.168.122.243 root@192.168.122.246 root@192.168.122.193 \
      root@192.168.122.210 root@192.168.122.216
    echo "KAFKA_LIVE_STAGE pre-clean"
    cleanup_kafka_live
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$KAFKA_HOST" \
      "! pgrep -af '[k]afka.Kafka.*kafka-cli-'; ! test -e /tmp/KafkaCli.py; ! test -e /tmp/kafka-fixture-prepare.py; ! test -e /tmp/kafka-cli-live-regression.sh; ! test -e /tmp/kafka-cli-multinode-regression.sh; ! test -e /tmp/run-durable-gate.sh; ! test -e '$remote_log'; ! test -e '${state}.pid'; ! test -e '${state}.exit'; ! test -e '${state}.finalized'; ! test -e /tmp/kafka-cli-multi-broker-down.out; ! test -d /tmp/kafka-cli-live; ! test -d '$KAFKA_MULTI_ROOT'; ! find /tmp -maxdepth 1 -type f -name 'kafkacli-*.client.properties' -print -quit | grep -q ."
    for node in "${KAFKA_MULTI_NODES[@]}"; do
      ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 "root@$node" \
        "! pgrep -af '[k]afka.Kafka.*kafka-cli-multi'; ! test -d '$KAFKA_MULTI_ROOT'; ! find /tmp -maxdepth 1 -type f -name 'kafkacli-*.client.properties' -print -quit | grep -q ."
    done
    echo "KAFKA_LIVE_STAGE pre-clean-verified"
    echo "KAFKA_LIVE_STAGE lease-acquire nodes=${#KAFKA_MULTI_NODES[@]}"
    for node in "${KAFKA_MULTI_NODES[@]}"; do
      ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 "root@$node" \
        "mkdir '$KAFKA_MULTI_ROOT' && printf '%s' '$kafka_lease_token' >'$KAFKA_MULTI_ROOT/.lease'" \
        || { echo "KAFKA_LIVE_BLOCKED_LEASE host=$node" >&2; exit 2; }
    done
    kafka_leases_ready=yes
    echo "KAFKA_LIVE_STAGE control-fixture-extract"
    scp -q -o BatchMode=yes -o StrictHostKeyChecking=no "$ROOT/tools/kafka/KafkaCli.py" "$ROOT/tests/helpers/kafka-fixture-prepare.py" "$ROOT/tests/helpers/kafka-cli-live-regression.sh" "$ROOT/tests/helpers/kafka-cli-multinode-regression.sh" "$ROOT/tests/helpers/run-durable-gate.sh" "$KAFKA_HOST:/tmp/"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KAFKA_HOST" "set -euo pipefail; command -v python3 >/dev/null; if ! command -v java >/dev/null 2>&1; then dnf install -y java-17-openjdk-headless || exit 42; fi; java -version; rm -rf /tmp/kafka-cli-live '$KAFKA_MULTI_ROOT'; mkdir -p '$KAFKA_MULTI_ROOT'; python3 /tmp/kafka-fixture-prepare.py '$KAFKA_MULTI_ROOT'; cd '$KAFKA_MULTI_ROOT'; python3 -m tarfile -c kafka.tgz kafka; test -x '$KAFKA_MULTI_ROOT/kafka/bin/kafka-storage.sh'; set +e; runtime_output=\$('$KAFKA_MULTI_ROOT/kafka/bin/kafka-storage.sh' random-uuid 2>&1); runtime_rc=\$?; set -e; printf 'KAFKA_FIXTURE_RUNTIME_RC rc=%s\\n%s\\n' \"\$runtime_rc\" \"\$runtime_output\"; test \"\$runtime_rc\" -eq 0; grep -Eq '^[A-Za-z0-9_-]{20,30}$' <<<\"\$runtime_output\"; echo KAFKA_FIXTURE_RUNTIME_PASS"
    echo "KAFKA_LIVE_STAGE node-fixture-distribute"
    for node in "${KAFKA_MULTI_NODES[@]}"; do
      echo "KAFKA_LIVE_STAGE node-fixture-copy host=$node"
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KAFKA_HOST" \
        "scp -o BatchMode=yes -o StrictHostKeyChecking=yes '$KAFKA_MULTI_ROOT/kafka.tgz' 'root@$node:$KAFKA_MULTI_ROOT/kafka.tgz'"
      ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 "root@$node" \
        "if ! command -v tar >/dev/null 2>&1; then dnf install -y tar || exit 40; fi; if ! command -v java >/dev/null 2>&1; then dnf install -y java-17-openjdk-headless || exit 41; fi; tar -C '$KAFKA_MULTI_ROOT' -xzf '$KAFKA_MULTI_ROOT/kafka.tgz'; rm -f '$KAFKA_MULTI_ROOT/kafka.tgz'; test -x '$KAFKA_MULTI_ROOT/kafka/bin/kafka-storage.sh'"
    done
    echo "KAFKA_LIVE_STAGE durable-launch"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KAFKA_HOST" "chmod 0755 /tmp/kafka-cli-live-regression.sh /tmp/kafka-cli-multinode-regression.sh /tmp/run-durable-gate.sh; rm -f '${state}.pid' '${state}.exit' '${state}.finalized'; nohup env KAFKA_TOOL=/tmp/KafkaCli.py KAFKA_HOME='$KAFKA_MULTI_ROOT/kafka' KAFKA_MULTI_ROOT='$KAFKA_MULTI_ROOT' KAFKA_SSH_KEY=/root/.ssh/id_ed25519 bash /tmp/run-durable-gate.sh '$state' TOOLS_KAFKA_EXIT bash -c 'bash /tmp/kafka-cli-live-regression.sh && bash /tmp/kafka-cli-multinode-regression.sh' >'$remote_log' 2>&1 </dev/null &"
    echo "KAFKA_LIVE_STAGE durable-follow"
    while ! ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KAFKA_HOST" "test -s '${state}.exit'" >/dev/null 2>&1; do ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KAFKA_HOST" "tail -n 20 '$remote_log'" || true; sleep 10; done
    {
      echo "KAFKA_FIXTURE_ARCHIVE version=4.3.1 checksum=Apache-SHA512"
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KAFKA_HOST" "cat '$remote_log'"
    } | tee "$gate_log"
    gate_rc="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KAFKA_HOST" "cat '${state}.exit'")"; test "$gate_rc" -eq 0
    finalized_rc="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KAFKA_HOST" "cat '${state}.finalized'")"; test "$finalized_rc" -eq 0
    echo "KAFKA_DURABLE_STATUS rc=$gate_rc finalized=$finalized_rc" | tee -a "$gate_log"
    grep -q '^KAFKA_CLI_LIVE_REGRESSION_PASS ' "$gate_log"
    grep -q '^KAFKA_CLI_MULTINODE_REGRESSION_PASS ' "$gate_log"
    cleanup_kafka_live
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KAFKA_HOST" "! pgrep -af '[k]afka.Kafka.*kafka-cli-'; ! test -e /tmp/KafkaCli.py; ! test -e /tmp/kafka-fixture-prepare.py; ! test -e /tmp/kafka-cli-live-regression.sh; ! test -e /tmp/kafka-cli-multinode-regression.sh; ! test -e /tmp/run-durable-gate.sh; ! test -e '$remote_log'; ! test -e '${state}.pid'; ! test -e '${state}.exit'; ! test -e '${state}.finalized'; ! test -e /tmp/kafka-cli-multi-broker-down.out; ! test -d /tmp/kafka-cli-live; ! test -d '$KAFKA_MULTI_ROOT'; ! find /tmp -maxdepth 1 -type f -name 'kafkacli-*.client.properties' -print -quit | grep -q ."
    for node in "${KAFKA_MULTI_NODES[@]}"; do
      ssh -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=8 "root@$node" \
        "! pgrep -af '[k]afka.Kafka.*kafka-cli-multi'; ! test -d '$KAFKA_MULTI_ROOT'; ! find /tmp -maxdepth 1 -type f -name 'kafkacli-*.client.properties' -print -quit | grep -q ."
    done
    echo "TOOLS_CLEAN_VERIFY_PASS scope=kafka host=$KAFKA_HOST nodes=${#KAFKA_MULTI_NODES[@]}" | tee -a "$gate_log"
    ;;
  --kube-publish-live)
    KUBE_PUBLISH_HOST="${KUBE_PUBLISH_TEST_HOST:-root@192.168.122.2}"
    KUBE_PUBLISH_TARGETS="${KUBE_PUBLISH_TEST_TARGETS:-192.168.122.193:22 192.168.122.210-210:22 192.168.122.246:22}"
    [[ "$KUBE_PUBLISH_HOST" == root@192.168.122.2 ]] || { echo "KUBE_PUBLISH_LIVE_BLOCKED_UNAUTHORIZED_HOST" >&2; exit 2; }
    [[ "$KUBE_PUBLISH_TARGETS" == "192.168.122.193:22 192.168.122.210-210:22 192.168.122.246:22" ]] || { echo "KUBE_PUBLISH_LIVE_BLOCKED_UNAUTHORIZED_TARGETS" >&2; exit 2; }
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    lock="${TMPDIR:-/tmp}/kubeauto-tools-kube-publish-run.lock"
    exec 9>"$lock"
    flock -n 9 || { echo "KUBE_PUBLISH_LIVE_BLOCKED: another KubePublish run owns $lock" >&2; exit 2; }
    state="/tmp/kubeauto-tools-kube-publish-live"
    remote_log="/tmp/kubeauto-tools-kube-publish-live.log"
    gate_log="$ROOT/logs/tools-kube-publish-live-$(date +%Y%m%d-%H%M%S).log"
    cleanup_publish_live() (
      set +e
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$KUBE_PUBLISH_HOST" \
        "rm -f /tmp/KubePublishCli.py /tmp/kube-publish-live-regression.sh /tmp/run-durable-gate.sh '$remote_log' '${state}.pid' '${state}.exit' '${state}.finalized'" >/dev/null 2>&1
    )
    trap cleanup_publish_live EXIT INT TERM
    scp -q -o BatchMode=yes -o StrictHostKeyChecking=no "$ROOT/tools/k8stools/KubePublishCli.py" \
      "$ROOT/tests/helpers/kube-publish-live-regression.sh" "$ROOT/tests/helpers/run-durable-gate.sh" "$KUBE_PUBLISH_HOST:/tmp/"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$KUBE_PUBLISH_HOST" \
      "chmod 0755 /tmp/kube-publish-live-regression.sh /tmp/run-durable-gate.sh; rm -f '$remote_log' '${state}.pid' '${state}.exit' '${state}.finalized'; nohup env KUBE_PUBLISH_TOOL=/tmp/KubePublishCli.py KUBE_PUBLISH_TARGETS='$KUBE_PUBLISH_TARGETS' bash /tmp/run-durable-gate.sh '$state' TOOLS_KUBE_PUBLISH_EXIT bash /tmp/kube-publish-live-regression.sh >'$remote_log' 2>&1 </dev/null &"
    while ! ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$KUBE_PUBLISH_HOST" "test -s '${state}.exit'" >/dev/null 2>&1; do
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$KUBE_PUBLISH_HOST" "tail -n 30 '$remote_log'" || true
      sleep 10
    done
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KUBE_PUBLISH_HOST" "cat '$remote_log'" | tee "$gate_log"
    gate_rc="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KUBE_PUBLISH_HOST" "cat '${state}.exit'")"
    test "$gate_rc" -eq 0
    finalized_rc="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$KUBE_PUBLISH_HOST" "cat '${state}.finalized'")"
    test "$finalized_rc" -eq 0
    echo "KUBE_PUBLISH_DURABLE_STATUS rc=$gate_rc finalized=$finalized_rc" | tee -a "$gate_log"
    grep -q '^KUBE_PUBLISH_LIVE_REGRESSION_PASS ' "$gate_log"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$KUBE_PUBLISH_HOST" \
      "! test -e /tmp/kubeauto-kp-live; ! docker image inspect 127.0.0.1:5000/kubeauto-kp-live:v1 >/dev/null 2>&1"
    for target in 192.168.122.193 192.168.122.210 192.168.122.246; do
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "root@$target" \
        "! nerdctl -n kubeauto-kp-live image inspect 127.0.0.1:5000/kubeauto-kp-live:v1 >/dev/null 2>&1"
    done
    echo "TOOLS_CLEAN_VERIFY_PASS scope=kube-publish host=$KUBE_PUBLISH_HOST targets=3"
    ;;
  --migration-live)
    MIGRATION_HOST="${MIGRATION_TEST_HOST:-root@192.168.122.2}"
    [[ "$MIGRATION_HOST" == root@192.168.122.2 || "$MIGRATION_HOST" == ubuntu@192.168.47.138 ]] || { echo MIGRATION_LIVE_BLOCKED_UNAUTHORIZED_HOST >&2; exit 2; }
    stage="${MIGRATION_STAGE:-full}"
    [[ "$stage" == native || "$stage" == full ]] || exit 2
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    if [[ "$stage" == full ]]; then
      "$PY" - "$ROOT" <<'PYMIGFINAL'
import hashlib, json, pathlib, sys, yaml
root = pathlib.Path(sys.argv[1])
matrix = yaml.safe_load((root/'tests/tools-test-matrix.yaml').read_text())
required = {'TL-MIG-01', 'TL-MIG-02', 'TL-MIG-04', 'TL-MIG-05'} | {'TL-X-0'+str(i) for i in range(1,9)}
refused = [c['id'] for c in matrix['test_cases'] if c['id'] in required and c['status'] != 'pass']
if refused:
    raise SystemExit('MIGRATION_FINAL_PREREQUISITES_REFUSED '+','.join(refused))
native_case = next(c for c in matrix['test_cases'] if c['id'] == 'TL-MIG-01')
proof = json.loads((root/native_case['evidence'].split('；')[-1]).read_text())
for name, digest in proof['inputs'].items():
    if hashlib.sha256((root/name).read_bytes()).hexdigest() != digest:
        raise SystemExit('MIGRATION_FINAL_STALE_INPUT '+name)
required_inputs = {'tools/mysqltools/MigrationCli.py', 'tools-onefile.spec',
    'tests/helpers/migration-live-regression.sh', 'tests/helpers/migration-tls-refusal.py', 'tests/helpers/supervise-migration.py',
    'tests/helpers/run-durable-gate.sh', 'dist/mysql-migration-build.json',
    'dist/MigrationCli-rocky8', 'dist/MyBackupCli-rocky8', 'dist/MyLogiBackupCli-rocky8'}
if not required_inputs <= proof['inputs'].keys():
    raise SystemExit('MIGRATION_FINAL_INPUT_BINDING_INCOMPLETE')
# Keep exact historical launcher bytes. Only this branch's execution body and
# global environment can affect the native fixture; unrelated branches cannot.
launcher = root/proof['launcher']['snapshot']
if hashlib.sha256(launcher.read_bytes()).hexdigest() != proof['launcher']['sha256']:
    raise SystemExit('MIGRATION_FINAL_LAUNCHER_SNAPSHOT_STALE')
def migration_execution(text):
    header = text.split('\nusage() {', 1)[0]
    branch = text.split('  --migration-live)\n', 1)[1].split('\n  --mybackup-live)', 1)[0]
    before, after = branch.split('    if [[ "$stage" == full ]]; then\n', 1)
    after = after.split('\n    fi\n', 1)[1]
    return header, before + after
if migration_execution(launcher.read_text()) != migration_execution((root/'tests/run_tools_regression.sh').read_text()):
    raise SystemExit('MIGRATION_FINAL_EXECUTION_CHANGED')
record = proof['runs']['native']
for field, digest_field in (('log','sha256'), ('archive','archive_sha256')):
    if hashlib.sha256((root/record[field]).read_bytes()).hexdigest() != record[digest_field]:
        raise SystemExit('MIGRATION_FINAL_STALE_EVIDENCE '+field)
raw = (root/record['log']).read_text()
for marker in ('MIGRATION_NATIVE_ARGV_READBACK_PASS','MIGRATION_NATIVE_FAILURE_RECOVERY_PASS',
               'MIGRATION_NATIVE_IMPORT_ROLLBACK_RETRY_PASS','MIGRATION_NATIVE_CONCURRENT_ISOLATION_PASS',
               'MIGRATION_TLS_MODES_PASS', 'MIGRATION_TLS_REFUSAL_PASS auth_sent=0',
               'TOOLS_CLEAN_VERIFY_PASS scope=migration','TOOLS_MIGRATION_EXIT rc=0'):
    if marker not in raw:
        raise SystemExit('MIGRATION_FINAL_MARKER_MISSING '+marker)
if (root/record['remote_status']).read_text().split() != ['0','0']:
    raise SystemExit('MIGRATION_FINAL_DURABLE_REFUSED')
assert record['status'] == [0, 0]
PYMIGFINAL
    fi
    bash -n "$ROOT/tests/helpers/migration-live-regression.sh"
    "$PY" -m unittest tests.unit.test_migration_cli_contract -q
    "$PY" - "$ROOT" <<'PYMIGBUILD'
import hashlib, json, pathlib, sys
root = pathlib.Path(sys.argv[1])
proof = json.loads((root/'dist/mysql-migration-build.json').read_text())
for name, digest in proof['inputs'].items():
    path = root/name
    if name == 'tests/helpers/build-tools-rocky8.sh' and hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        path = root/'logs/tools-build-inputs'/(digest+'.sh')
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, name
assert hashlib.sha256((root/'dist/MigrationCli-rocky8').read_bytes()).hexdigest() == proof['artifacts']['MigrationCli']
PYMIGBUILD
    lock="${TMPDIR:-/tmp}/kubeauto-tools-migration-run.lock"; exec 9>"$lock"
    flock -n 9 || { echo MIGRATION_LIVE_BLOCKED_BUSY >&2; exit 2; }
    remote=/tmp/kubeauto-migration-release
    gate_log="$ROOT/logs/tools-migration-$stage-$(date +%Y%m%d-%H%M%S).log"
    mig_sudo=""; [[ "$MIGRATION_HOST" == root@* ]] || mig_sudo="sudo -n"
    ssh -o BatchMode=yes -o ConnectTimeout=8 "$MIGRATION_HOST" "mkdir '$remote'"
    scp -q -o BatchMode=yes "$ROOT/dist/MigrationCli-rocky8" "$ROOT/dist/MyBackupCli-rocky8" "$ROOT/dist/MyLogiBackupCli-rocky8" "$ROOT/tests/helpers/migration-live-regression.sh" "$ROOT/tests/helpers/migration-tls-refusal.py" "$ROOT/tests/helpers/run-durable-gate.sh" "$MIGRATION_HOST:$remote/"
    # Frozen artifact contains pinned PyMySQL; no live pip installation needed.
    # Previous source fixture used PyMySQL==1.1.2 cryptography==44.0.2.
    ssh -o BatchMode=yes -o ConnectTimeout=8 "$MIGRATION_HOST" \
      "$mig_sudo sh -c 'cd $remote && nohup bash ./run-durable-gate.sh $remote/state TOOLS_MIGRATION_EXIT env MIGRATION_STAGE=$stage MIGRATION_TOOL=$remote/MigrationCli-rocky8 bash ./migration-live-regression.sh >console.log 2>&1 </dev/null &'"
    "$PY" "$ROOT/tests/helpers/supervise-migration.py" "$MIGRATION_HOST" "$remote" "$gate_log"
    grep -q '^MIGRATION_NATIVE_ARGV_READBACK_PASS$' "$gate_log"
    grep -q '^MIGRATION_TLS_MODES_PASS$' "$gate_log"
    grep -q '^MIGRATION_TLS_REFUSAL_PASS auth_sent=0$' "$gate_log"
    grep -q '^MIGRATION_CLI_LIVE_REGRESSION_PASS ' "$gate_log"
    grep -q '^TOOLS_CLEAN_VERIFY_PASS scope=migration ' "$gate_log"
    ;;
  --mybackup-live|--mybackup-physical-live)
    MYBACKUP_HOST="${MYBACKUP_TEST_HOST:-root@192.168.122.2}"
    [[ "$MYBACKUP_HOST" == root@192.168.122.2 ]] || { echo "MYBACKUP_LIVE_BLOCKED_UNAUTHORIZED_HOST" >&2; exit 2; }
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    bash -n "$ROOT/tests/helpers/mybackup-cli-live-regression.sh"
    bash -n "$ROOT/tests/helpers/mybackup-physical-only-live.sh"
    lock="${TMPDIR:-/tmp}/kubeauto-tools-mybackup-run.lock"; exec 9>"$lock"
    flock -n 9 || { echo "MYBACKUP_LIVE_BLOCKED: another MyBackup run owns $lock" >&2; exit 2; }
    state="${TMPDIR:-/tmp}/kubeauto-tools-mybackup-live"
    run_id="$(date +%Y%m%d-%H%M%S)"
    physical_only=0
    if [[ "$1" == --mybackup-physical-live ]]; then
      physical_only=1
      gate_log="$ROOT/logs/tools-mybackup-physical-only-$run_id.log"
    else
      gate_log="$ROOT/logs/tools-mybackup-live-$run_id.log"
    fi
    remote_log=/tmp/tools-mybackup-live.log
    remote_evidence=/tmp/tools-mbk-live-evidence
    local_evidence="$ROOT/logs/tools-mybackup-physical-only-$run_id"
    cleanup_mybackup_live() (
      set +e
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$MYBACKUP_HOST" \
        "docker rm -f tools-mbk-mysql >/dev/null 2>&1 || true; rm -rf /tmp/tools-mbk-live /tmp/tools-mbk-live-evidence /tmp/MyBackupCli-tools-live.py /tmp/mybackup-cli-live-regression.sh /tmp/mybackup-lifecycle.sh /tmp/mybackup-physical-only-live.sh /tmp/run-durable-gate.sh '$remote_log' /tmp/mybackup-9x.out /tmp/tools-mybackup-file.log" >/dev/null 2>&1 || true
    )
    trap cleanup_mybackup_live EXIT INT TERM
    scp -q -o BatchMode=yes -o StrictHostKeyChecking=no "$ROOT/tools/mysqltools/MyBackupCli.py" "$ROOT/tests/helpers/mybackup-cli-live-regression.sh" "$ROOT/tests/helpers/mybackup-lifecycle.sh" "$ROOT/tests/helpers/mybackup-physical-only-live.sh" "$ROOT/tests/helpers/run-durable-gate.sh" "$MYBACKUP_HOST:/tmp/"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "mv /tmp/MyBackupCli.py /tmp/MyBackupCli-tools-live.py"
    scenario="${MYBACKUP_SCENARIO:-}"
    lifecycle="${MYBACKUP_LIFECYCLE:-0}"
    marker='MYBACKUP_CLI_LIVE_REGRESSION_PASS '
    evidence_env=''
    if [[ "$lifecycle" == 1 ]]; then
      marker='MYBACKUP_LIFECYCLE_PASS '
    fi
    if [[ "$physical_only" == 1 ]]; then
      scenario=physical-only
      lifecycle=1
      marker='MYBACKUP_PHYSICAL_ONLY_LIVE_PASS '
      evidence_env="MYBACKUP_EVIDENCE_DIR=$remote_evidence"
    fi
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "chmod 0755 /tmp/mybackup-cli-live-regression.sh /tmp/mybackup-physical-only-live.sh /tmp/run-durable-gate.sh; rm -rf '$remote_evidence'; mkdir -p '$remote_evidence'; rm -f '$remote_log' '${state}.pid' '${state}.exit' '${state}.finalized'; nohup env MYBACKUP_TOOL=/tmp/MyBackupCli-tools-live.py MYBACKUP_PYTHON=python3 MYBACKUP_SCENARIO='$scenario' MYBACKUP_LIFECYCLE='$lifecycle' $evidence_env bash /tmp/run-durable-gate.sh '$state' TOOLS_MYBACKUP_EXIT bash /tmp/mybackup-cli-live-regression.sh >'$remote_log' 2>&1 </dev/null &"
    while ! ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "test -s '${state}.exit'" >/dev/null 2>&1; do
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "tail -n 30 '$remote_log'" || true
      sleep 10
    done
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "cat '$remote_log' 2>/dev/null; cat /tmp/tools-mybackup-file.log 2>/dev/null" | tee "$gate_log"
    gate_rc="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "cat '${state}.exit'")"; test "$gate_rc" -eq 0
    finalized_rc="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "cat '${state}.finalized'")"; test "$finalized_rc" -eq 0
    grep -q "^$marker" "$gate_log"
    if [[ "$physical_only" == 1 ]]; then
      rm -rf "$local_evidence"
      mkdir -p "$local_evidence/raw"
      scp -q -o BatchMode=yes -o StrictHostKeyChecking=no -r "$MYBACKUP_HOST:$remote_evidence/." "$local_evidence/raw/"
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "cat '$remote_log'" >"$local_evidence/raw/remote.log"
      printf '%s\n' "$gate_rc" >"$local_evidence/raw/durable.exit"
      printf '%s\n' "$finalized_rc" >"$local_evidence/raw/durable.finalized"
    fi
    cleanup_mybackup_live
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "rm -f '${state}.pid' '${state}.exit' '${state}.finalized'"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$MYBACKUP_HOST" "! docker ps -a --format '{{.Names}}' | grep -qx tools-mbk-mysql; ! test -e /tmp/MyBackupCli-tools-live.py; ! test -e /tmp/mybackup-cli-live-regression.sh; ! test -e /tmp/mybackup-lifecycle.sh; ! test -e /tmp/mybackup-physical-only-live.sh; ! test -e /tmp/tools-mbk-live; ! test -e /tmp/tools-mbk-live-evidence; ! test -e '$remote_log'; ! test -e '${state}.pid'; ! test -e '${state}.exit'; ! test -e '${state}.finalized'"
    clean_marker="TOOLS_CLEAN_VERIFY_PASS scope=mybackup host=$MYBACKUP_HOST"
    echo "$clean_marker" | tee -a "$gate_log"
    if [[ "$physical_only" == 1 ]]; then
      printf '%s\n' "$clean_marker" >"$local_evidence/raw/cleanup-status"
      archive="$local_evidence.evidence.tar.gz"
      tar -C "$local_evidence" -czf "$archive" raw
      evidence_json="$ROOT/tests/evidence/mybackup-physical-only-$(date +%Y%m%d).json"
      "$PY" - "$ROOT" "$gate_log" "$archive" "$local_evidence/raw" "$evidence_json" "$MYBACKUP_HOST" "$gate_rc" "$finalized_rc" <<'PY_MYBACKUP_EVIDENCE'
import hashlib
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
gate_log = Path(sys.argv[2])
archive = Path(sys.argv[3])
raw_dir = Path(sys.argv[4])
output = Path(sys.argv[5])
host = sys.argv[6]
gate_rc = int(sys.argv[7])
finalized_rc = int(sys.argv[8])

def sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()

inputs = {}
for name in (
    'tools/mysqltools/MyBackupCli.py',
    'tools/mysqltools/mybackup.conf.example',
    'tests/run_tools_regression.sh',
    'tests/helpers/mybackup-cli-live-regression.sh',
    'tests/helpers/mybackup-physical-only-live.sh',
    'tests/helpers/run-durable-gate.sh',
):
    path = root / name
    inputs[name] = sha(path)

raw = Path(raw_dir)
files = {}
for path in sorted(raw.rglob('*')):
    if path.is_file():
        files['logs/' + raw.parent.name + '/raw/' + str(path.relative_to(raw))] = sha(path)
files[str(Path(gate_log).relative_to(root))] = sha(Path(gate_log))
files[str(Path(archive).relative_to(root))] = sha(Path(archive))
markers = [line.strip() for line in Path(gate_log).read_text().splitlines() if 'MYBACKUP_PHYSICAL_ONLY_' in line or line.startswith('TOOLS_CLEAN_VERIFY_PASS ')]
record = {
    'tool': 'MyBackupCli',
    'date': output.stem.rsplit('-', 1)[-1],
    'result': 'pass',
    'scope': ['TL-MBK-14', 'TL-MBK-15', 'TL-MBK-16'],
    'command': 'bash tests/run_tools_regression.sh --mybackup-physical-live',
    'host': host,
    'markers': markers,
    'durable': {'exit': gate_rc, 'finalized': finalized_rc},
    'inputs': inputs,
    'files': files,
    'archive': str(Path(archive).relative_to(root)),
    'archive_sha256': sha(Path(archive)),
    'boundaries': ['MySQL 8.4.4/PXB 8.4.0-5.1 fixed digest fixture', 'full-only and full-plus-incremental physical-only restore', 'no binlog archive', 'SQL readiness delay and failure propagation', 'isolated host root@192.168.122.2'],
}
output.write_text(json.dumps(record, ensure_ascii=False, indent=2) + '\n')
PY_MYBACKUP_EVIDENCE
      grep -q '"result": "pass"' "$evidence_json"
      echo "MYBACKUP_PHYSICAL_ONLY_EVIDENCE_PASS path=${evidence_json#$ROOT/} archive=${archive#$ROOT/}" | tee -a "$gate_log"
    fi
    ;;
  --mylogi-backup-live)
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    bash -n "$ROOT/tests/helpers/mylogi-backup-live-regression.sh"
    tool_binary="$ROOT/dist/MyLogiBackupCli-rocky8"
    [[ -x "$tool_binary" ]] || { echo "MYLOGI_LIVE_BLOCKED_BINARY: run --build-only first" >&2; exit 2; }
    lock="${TMPDIR:-/tmp}/kubeauto-tools-mylogi-backup-run.lock"
    exec 9>"$lock"
    flock -n 9 || { echo "MYLOGI_LIVE_BLOCKED: another run owns $lock" >&2; exit 2; }
    hosts=(root@192.168.47.131 root@192.168.47.132 root@192.168.47.133 root@192.168.47.134)
    versions=(8.0.46 8.4.4 9.2.0 8.4.4)
    images=(
      hub.talkedu.cn/kubeauto/mysql@sha256:2f27838ce14a31d6e434efb442658c4ce19a7cd0ec834e329ca213569faa7d3c
      hub.talkedu.cn/kubeauto/mysql-8.4@sha256:c26ba5d7363cdae3f0a31665b2ab9106397324dde56ed536364776901b924b83
      hub.talkedu.cn/kubeauto/mysql-9.2@sha256:308515a860be3b21aa44ced3d39f7f91d800efe7ff3719c249f19a89a8480740
      hub.talkedu.cn/kubeauto/mysql-8.4@sha256:c26ba5d7363cdae3f0a31665b2ab9106397324dde56ed536364776901b924b83
    )
    compressions=(gz bz2 xz gz)
    gate_log="$ROOT/logs/tools-mylogi-backup-live-$(date +%Y%m%d-%H%M%S).log"
    mkdir -p "$ROOT/logs"
    cleanup_mylogi_live() (
      set +e
      for i in "${!hosts[@]}"; do
        host="${hosts[$i]}"; version="${versions[$i]}"; state="/tmp/kubeauto-tools-mylogi-${version}"
        ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$host" \
          "docker rm -f mylogi-${version//./-}-signal mylogi-${version//./-}-restore mylogi-${version//./-}-tool mylogi-${version//./-}-db >/dev/null 2>&1 || true; rm -rf /data/kubeauto-tools/mylogi-backup-${version} /tmp/MyLogiBackupCli /tmp/mylogi-backup-live-regression.sh /tmp/run-durable-gate.sh /tmp/mylogi-${version}-pull.out /tmp/mylogi-${version}-negative.out '$state'.pid '$state'.exit '$state'.finalized '$state'.log" >/dev/null 2>&1 || true
      done
    )
    verify_mylogi_clean() {
      for i in "${!hosts[@]}"; do
        host="${hosts[$i]}"; version="${versions[$i]}"; state="/tmp/kubeauto-tools-mylogi-${version}"
        ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$host" \
          "command -v docker >/dev/null; docker info >/dev/null; test \"\$(docker info --format '{{.DockerRootDir}}')\" = /data/docker; test \"\$(findmnt -T /data -rn -o TARGET)\" = /data; ! docker ps -a --format '{{.Names}}' | grep -Eq '^mylogi-${version//./-}-(db|tool|restore|signal)$'; ! test -e /data/kubeauto-tools/mylogi-backup-${version}; ! test -e /tmp/MyLogiBackupCli; ! test -e /tmp/mylogi-backup-live-regression.sh; ! test -e /tmp/run-durable-gate.sh; ! test -e '$state'.pid; ! test -e '$state'.exit; ! test -e '$state'.finalized; ! test -e '$state'.log"
      done
    }
    trap cleanup_mylogi_live EXIT INT TERM
    echo "MYLOGI_LIVE_STAGE pre-clean"
    cleanup_mylogi_live
    verify_mylogi_clean
    echo "MYLOGI_LIVE_STAGE pre-clean-verified"
    for i in "${!hosts[@]}"; do
      host="${hosts[$i]}"; version="${versions[$i]}"; state="/tmp/kubeauto-tools-mylogi-${version}"
      scp -q -o BatchMode=yes -o StrictHostKeyChecking=no "$tool_binary" \
        "$host:/tmp/MyLogiBackupCli"
      scp -q -o BatchMode=yes -o StrictHostKeyChecking=no \
        "$ROOT/tests/helpers/mylogi-backup-live-regression.sh" \
        "$ROOT/tests/helpers/run-durable-gate.sh" "$host:/tmp/"
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$host" \
        "chmod 0755 /tmp/MyLogiBackupCli /tmp/mylogi-backup-live-regression.sh /tmp/run-durable-gate.sh; nohup env MYLOGI_TOOL=/tmp/MyLogiBackupCli MYLOGI_IMAGE_REF='${images[$i]}' MYLOGI_VERSION='$version' MYLOGI_COMPRESSION='${compressions[$i]}' MYLOGI_BACKUP_HOST_DIR='/data/kubeauto-tools/mylogi-backup-$version' bash /tmp/run-durable-gate.sh '$state' TOOLS_MYLOGI_BACKUP_EXIT bash /tmp/mylogi-backup-live-regression.sh >'$state'.log 2>&1 </dev/null &"
    done
    complete=0
    deadline=$((SECONDS + 3600))
    while [[ "$complete" -lt "${#hosts[@]}" ]]; do
      [[ "$SECONDS" -lt "$deadline" ]] || { echo "MYLOGI_LIVE_TIMEOUT completed=$complete" >&2; exit 124; }
      complete=0
      : >"$gate_log"
      for i in "${!hosts[@]}"; do
        host="${hosts[$i]}"; version="${versions[$i]}"; state="/tmp/kubeauto-tools-mylogi-${version}"
        ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$host" "test -s '$state'.exit" >/dev/null 2>&1 && complete=$((complete + 1))
        ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$host" "tail -n 8 '$state'.log 2>/dev/null || true" >>"$gate_log" 2>/dev/null || true
      done
      [[ "$complete" -eq "${#hosts[@]}" ]] || sleep 10
    done
    gate_failed=0
    for i in "${!hosts[@]}"; do
      host="${hosts[$i]}"; version="${versions[$i]}"; state="/tmp/kubeauto-tools-mylogi-${version}"
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$host" "cat '$state'.log" | tee -a "$gate_log"
      rc="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$host" "cat '$state'.exit")"
      finalized="$(ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$host" "cat '$state'.finalized")"
      if [[ "$rc" != 0 || "$finalized" != 0 ]] || ! ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$host" \
          "grep -q '^TOOLS_MYLOGI_BACKUP_EXIT rc=0' '$state'.log && grep -q '^MYLOGI_LIVE_REGRESSION_PASS ' '$state'.log"; then
        echo "MYLOGI_HOST_GATE_FAILED host=$host version=$version rc=$rc finalized=$finalized" | tee -a "$gate_log" >&2
        gate_failed=1
      else
        echo "MYLOGI_HOST_GATE_PASS host=$host version=$version rc=$rc finalized=$finalized" | tee -a "$gate_log"
      fi
    done
    if grep -Eq 'FAIL|TOOLS_MYLOGI_BACKUP_EXIT rc=[^0]' "$gate_log"; then
      gate_failed=1
    fi
    if [[ "$gate_failed" -ne 0 ]]; then
      cleanup_mylogi_live
      verify_mylogi_clean
      echo "TOOLS_CLEAN_VERIFY_PASS scope=mylogi-backup hosts=131,132,133,134 after=failure" | tee -a "$gate_log"
      echo "MYLOGI_BACKUP_LIVE_REGRESSION_FAILED" | tee -a "$gate_log" >&2
      exit 1
    fi
    cleanup_mylogi_live
    verify_mylogi_clean
    echo "MYLOGI_BACKUP_LIVE_REGRESSION_PASS hosts=131,132,133,134 versions=8.0.46,8.4.4,9.2.0 replay=8.4.4@134" | tee -a "$gate_log"
    echo "TOOLS_CLEAN_VERIFY_PASS scope=mylogi-backup hosts=131,132,133,134" | tee -a "$gate_log"
    ;;
  --kafka-maintenance-inventory)
    "$PY" -B "$ROOT/tests/helpers/kafka-maintenance-live.py" inventory
    ;;
  --kafka-maintenance-preflight)
    "$PY" -B "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    work="$(mktemp -d /tmp/kafka-maintenance-preflight.XXXXXXXX)"
    trap 'rm -rf -- "$work"' EXIT
    KUBEAUTO_LOG_DIR="$work" KAFKA_LOG_DIR="$work" PYTHONDONTWRITEBYTECODE=1 "$PY" -B -m unittest tests.unit.test_kafka_maintenance tests.unit.test_kafka_parameters tests.unit.test_kafka_cli_contract tests.unit.test_kafka_fixture_contract -v
    rm -rf -- "$work"
    test ! -e "$work"
    trap - EXIT
    echo "TOOLS_CLEAN_VERIFY_PASS scope=kafka-maintenance-preflight"
    echo KAFKA_MAINTENANCE_PREFLIGHT_PASS
    ;;
  --kafka-maintenance-live)
    stage="${2:-final}"
    [[ "$stage" == qualification || "$stage" == final ]] || { echo KAFKA_MAINTENANCE_STAGE_REFUSED >&2; exit 2; }
    bash "$ROOT/tests/run_tools_regression.sh" --kafka-maintenance-preflight
    state="${TMPDIR:-/tmp}/kubeauto-kafka-maintenance-$stage"
    log_root="${KAFKA_MAINTENANCE_EVIDENCE_DIR:-$ROOT/logs/kafka-maintenance-$(date +%Y%m%d-%H%M%S)-$stage}"
    mkdir -p "$log_root"
    KAFKA_MAINTENANCE_EVIDENCE_DIR="$log_root" bash "$ROOT/tests/helpers/run-durable-gate.sh" "$state" KAFKA_MAINTENANCE_EXIT \
      "$PY" -B "$ROOT/tests/helpers/kafka-maintenance-live.py" "$stage" 2>&1 | tee "$log_root/$stage.log"
    test "$(cat "$state.exit")" = 0
    test "$(cat "$state.finalized")" = 0
    cp "$state.exit" "$state.finalized" "$log_root/"
    "$PY" -B "$ROOT/tests/helpers/kafka-maintenance-live.py" record "$stage" "$log_root"
    ;;
  --star-maintenance-preflight)
    "$PY" -B "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    work="$(mktemp -d /tmp/starcli-maintenance-preflight.XXXXXXXX)"
    trap 'rm -rf -- "$work"' EXIT
    KUBEAUTO_LOG_DIR="$work" STARROCKS_LOG_DIR="$work" PYTHONDONTWRITEBYTECODE=1 "$PY" -B -m unittest tests.unit.test_starcli_maintenance tests.unit.test_starcli_parameters tests.unit.test_starcli_logs tests.unit.test_starcli_log_gate -v
    "$PY" -B - "$work" <<'PY_CLEAN_MAINTENANCE_PREFLIGHT'
import pathlib,shutil,sys
path=pathlib.Path(sys.argv[1])
if path.parent!=pathlib.Path('/tmp') or not path.name.startswith('starcli-maintenance-preflight.'):
    raise SystemExit('preflight cleanup scope refused')
shutil.rmtree(path)
if path.exists():raise SystemExit('preflight cleanup incomplete')
print('TOOLS_CLEAN_VERIFY_PASS scope=starcli-maintenance-preflight')
PY_CLEAN_MAINTENANCE_PREFLIGHT
    trap - EXIT
    echo STARCLI_MAINTENANCE_PREFLIGHT_PASS
    ;;
  --star-maintenance-live)
    stage="${2:-final}"
    [[ "$stage" == cluster || "$stage" == cn || "$stage" == final ]] || { echo STARCLI_MAINTENANCE_STAGE_REFUSED >&2; exit 2; }
    bash "$ROOT/tests/run_tools_regression.sh" --star-maintenance-preflight
    state="${TMPDIR:-/tmp}/kubeauto-starcli-maintenance-$stage"
    log_root="${STARCLI_MAINTENANCE_EVIDENCE_DIR:-$ROOT/logs/starcli-maintenance-$(date +%Y%m%d-%H%M%S)}"
    mkdir -p "$log_root"
    STARCLI_MAINTENANCE_EVIDENCE_DIR="$log_root" bash "$ROOT/tests/helpers/run-durable-gate.sh" "$state" STARCLI_MAINTENANCE_EXIT \
      "$PY" -B "$ROOT/tests/helpers/starcli-maintenance-live.py" "$stage" 2>&1 | tee "$log_root/$stage.log"
    test "$(cat "$state.exit")" = 0
    test "$(cat "$state.finalized")" = 0
    cp "$state.exit" "$state.finalized" "$log_root/"
    "$PY" -B "$ROOT/tests/helpers/starcli-maintenance-live.py" record "$stage" "$log_root"
    ;;
  --star-preflight)
    "$PY" -B "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    star_test_tmp="$(mktemp -d /tmp/starcli-preflight.XXXXXX)"
    trap 'rm -rf "$star_test_tmp"' EXIT
    KUBEAUTO_LOG_DIR="$star_test_tmp" STARROCKS_LOG_DIR="$star_test_tmp" PYTHONDONTWRITEBYTECODE=1 \
      "$PY" -B -m unittest tests.unit.test_starcli_logs tests.unit.test_starcli_parameters tests.unit.test_starcli_log_gate -v
    KUBEAUTO_LOG_DIR="$star_test_tmp" STARROCKS_LOG_DIR="$star_test_tmp" PYTHONDONTWRITEBYTECODE=1 \
      "$PY" -B "$ROOT/tests/helpers/starcli-contract-test.py"
    echo STARCLI_LOG_PREFLIGHT_PASS
    ;;
  --star-live)
    STAR_HOST="${STARCLI_TEST_HOST:-root@192.168.122.2}"
    STAR_ARCHIVE="${STARCLI_ARCHIVE:-}"
    STAR_ARCHIVE_REMOTE="${STARCLI_ARCHIVE_REMOTE-/root/StarRocks-3.5.12-centos-amd64.tar.gz}"
    STAR_ARCHIVE_SHA256="${STARCLI_ARCHIVE_SHA256-ec385951242bb3943141633bd73395a6668d23d6c64373bd546d9a2950fd76f9}"
    STARCLI_BINARY="${STARCLI_BINARY:-$ROOT/dist/StarCli-rocky8}"
    [[ "$STAR_HOST" == root@192.168.122.2 || "$STAR_HOST" == root@192.168.47.137 ]] || { echo "STARCLI_LIVE_BLOCKED_UNAUTHORIZED_HOST" >&2; exit 2; }
    [[ "${STARCLI_CLIENT_MODE:-docker}" == docker || "${STARCLI_CLIENT_MODE:-docker}" == native ]] || { echo STARCLI_CLIENT_MODE_REFUSED >&2; exit 2; }
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX"
    bash -n "$ROOT/tests/helpers/starcli-live-regression.sh"
    bash "$ROOT/tests/run_tools_regression.sh" --star-preflight
    [[ -n "$STAR_ARCHIVE_SHA256" ]] || {
      echo "STARCLI_LIVE_BLOCKED_ARTIFACT: provide the fixed, dual-pushed StarRocks archive SHA256" >&2
      exit 2
    }
    forbidden_prefix="192.168.122."
    forbidden_host="${forbidden_prefix}1"
    [[ "$STAR_ARCHIVE" != *"$forbidden_host"* ]] || { echo "STARCLI_LIVE_BLOCKED_FORBIDDEN_ADDRESS" >&2; exit 2; }
    if [[ -n "$STAR_ARCHIVE_REMOTE" ]]; then
      [[ "$STAR_ARCHIVE_REMOTE" == /root/StarRocks-3.5.12-centos-amd64.tar.gz || "$STAR_ARCHIVE_REMOTE" == /root/StarRocks-3.5.14-centos-amd64.tar.gz ]] || { echo "STARCLI_LIVE_BLOCKED_ARTIFACT_PATH" >&2; exit 2; }
      remote_archive="$STAR_ARCHIVE_REMOTE"
    else
      [[ -n "$STAR_ARCHIVE" && -f "$STAR_ARCHIVE" ]] || { echo "STARCLI_LIVE_BLOCKED_ARTIFACT_MISSING: $STAR_ARCHIVE" >&2; exit 2; }
      remote_archive=/tmp/starrocks-fixed.tar.gz
    fi
    [[ -x "$STARCLI_BINARY" ]] || { echo "STARCLI_LIVE_BLOCKED_BINARY: build dist/StarCli first" >&2; exit 2; }
    lock="${TMPDIR:-/tmp}/kubeauto-tools-starcli-run.lock"; exec 9>"$lock"
    flock -n 9 || { echo "STARCLI_LIVE_BLOCKED: another StarCli run owns $lock" >&2; exit 2; }
    state="${TMPDIR:-/tmp}/kubeauto-tools-starcli-live"
    gate_log="$ROOT/logs/tools-starcli-live-$(date +%Y%m%d-%H%M%S).log"
    remote_log=/tmp/starcli-live.log
    verify_star_live_clean() {
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$STAR_HOST" \
        "for unit in starrocks-cn starrocks-be starrocks-fe; do test ! -e /etc/systemd/system/\$unit.service || exit 1; ! systemctl is-active --quiet \$unit || exit 1; done; test ! -e /tmp/starcli-live; ! docker ps -a --format '{{.Names}}' | grep -q '^starcli-mysql-client-'; ps -eo comm=,args= | awk '\$1 == \"java\" || \$1 == \"starrocks_be\" { if (index(\$0, \"/tmp/starcli-live/\")) found=1 } END { exit found }'"
    }
    cleanup_star_live() (
      set +e
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$STAR_HOST" \
        "for unit in starrocks-cn starrocks-be starrocks-fe; do systemctl disable --now \$unit >/dev/null 2>&1 || true; systemctl kill --kill-who=all \$unit >/dev/null 2>&1 || true; rm -f /etc/systemd/system/\$unit.service; done; docker ps -aq --filter 'name=^/starcli-mysql-client-' | xargs -r docker rm -f >/dev/null 2>&1 || true; systemctl daemon-reload >/dev/null 2>&1 || true; rm -rf /tmp/starcli-live /tmp/StarCli.py /tmp/StarCli-tools-live.py /tmp/starcli-live-regression.sh /tmp/run-durable-gate.sh '$remote_log' '${state}.pid' '${state}.exit' '${state}.finalized'" >/dev/null 2>&1 || true
    )
    # Hold the same host/shared-resource leases as the fixed middleware runners.
    acquire_tools_host_lease() {
      coproc TOOLS_HOST_LEASE { ssh -o BatchMode=yes -o ConnectTimeout=8 "$1" \
        "flock -n /run/lock/kubeauto-core-pool.lock flock -n /var/lock/kubeauto-redis-core-pool.lock flock -n /var/lock/kubeauto-ceph-compute.lock sh -c 'echo TOOLS_HOST_LEASE_READY; cat >/dev/null'"; }
      local lease_marker
      read -r lease_marker <&"${TOOLS_HOST_LEASE[0]}"
      [[ "$lease_marker" == TOOLS_HOST_LEASE_READY ]] || { echo TOOLS_HOST_LEASE_REFUSED >&2; exit 2; }
    }
    acquire_tools_host_lease "$STAR_HOST"
    echo "STARCLI_LIVE_STAGE pre-clean"
    verify_star_live_clean
    echo "STARCLI_LIVE_STAGE pre-clean-verified"
    trap cleanup_star_live EXIT INT TERM
    scp -q -o BatchMode=yes -o StrictHostKeyChecking=no "$STARCLI_BINARY" "$STAR_HOST:/tmp/StarCli"
    scp -q -o BatchMode=yes -o StrictHostKeyChecking=no "$ROOT/tests/helpers/starcli-live-regression.sh" "$ROOT/tests/helpers/run-durable-gate.sh" "$STAR_HOST:/tmp/"
    ssh -o BatchMode=yes -o StrictHostKeyChecking=no "$STAR_HOST" "mv /tmp/StarCli /tmp/StarCli.py; rm -f '$remote_log' '${state}.pid' '${state}.exit' '${state}.finalized'; chmod 0755 /tmp/StarCli.py /tmp/starcli-live-regression.sh /tmp/run-durable-gate.sh"
    if [[ -z "$STAR_ARCHIVE_REMOTE" ]]; then
      scp -q -o BatchMode=yes -o StrictHostKeyChecking=no "$STAR_ARCHIVE" "$STAR_HOST:/tmp/starrocks-fixed.tar.gz"
    fi
    set +e
    bash "$ROOT/tests/helpers/run-durable-gate.sh" "$state" TOOLS_STARCLI_EXIT \
      ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "$STAR_HOST" \
      "STARCLI_TOOL=/tmp/StarCli.py STARCLI_ARCHIVE='$remote_archive' STARCLI_ARCHIVE_SHA256='$STAR_ARCHIVE_SHA256' STARCLI_CLIENT_MODE='${STARCLI_CLIENT_MODE:-docker}' STARCLI_BIND_IP='${STAR_HOST#*@}' bash /tmp/starcli-live-regression.sh" \
      2>&1 | tee "$gate_log"
    gate_rc=${PIPESTATUS[0]}
    set -e
    test "$gate_rc" -eq 0
    test "$(cat "${state}.exit")" = 0
    test "$(cat "${state}.finalized")" = 0
    grep -q '^STARCLI_LIVE_REGRESSION_PASS ' "$gate_log"
    cleanup_star_live
    for _ in $(seq 1 30); do
      verify_star_live_clean && break
      sleep 1
    done
    verify_star_live_clean
    rm -f "${state}.pid" "${state}.exit" "${state}.finalized"
    echo "TOOLS_CLEAN_VERIFY_PASS scope=starcli host=$STAR_HOST" | tee -a "$gate_log"
    ;;
  --full)
    if [[ "${TOOLS_MATRIX_APPROVED:-no}" != yes ]]; then
      echo "TOOLS_LIVE_BLOCKED_REVIEW: set TOOLS_MATRIX_APPROVED=yes only after review approval" >&2
      exit 2
    fi
    "$PY" "$ROOT/tests/helpers/validate_tools_test_matrix.py" "$MATRIX" --require-pass
    bash -n "$ROOT/tests/helpers/tools-full-regression.sh"
    mkdir -p "$ROOT/logs"
    exec 9>"${TMPDIR:-/tmp}/kubeauto-tools-full.lock"
    flock -n 9 || { echo TOOLS_FULL_BLOCKED_BUSY >&2; exit 2; }
    source "$ROOT/tests/helpers/ga_gate_result.sh"
    ga_gate_enable_cleanup
    mapfile -t tool_sources < <(git -C "$ROOT" ls-files "tools/*.py")
    ((${#tool_sources[@]} > 0)) || exit 1
    ga_gate_inputs tests/run_tools_regression.sh tests/tools-test-matrix.yaml tests/helpers/tools-full-regression.sh \
      tools-onefile.spec "${tool_sources[@]}"
    state="$GA_GATE_WORK/run"
    gate_log="$ROOT/logs/tools-full-${GA_GATE_WORK##*/}.log"
    set +e
    TOOLS_ROOT="$ROOT" PYTHON="$PY" bash "$ROOT/tests/helpers/run-durable-gate.sh" \
      "$state" TOOLS_FULL_EXIT bash "$ROOT/tests/helpers/tools-full-regression.sh" \
      2>&1 | tee "$gate_log"
    gate_rc=${PIPESTATUS[0]}
    set -e
    test "$gate_rc" -eq 0
    test "$(cat "${state}.exit")" = 0
    test "$(cat "${state}.finalized")" = 0
    proof_markers=()
    for marker in TOOLS_STAR_ARTIFACT_PASS TOOLS_BUILD_PASS TOOLS_CROSS_LIVE_REGRESSION_PASS CALICO_LIVE_REGRESSION_PASS KUBE_BACKUP_LIVE_REGRESSION_PASS KAFKA_CLI_LIVE_REGRESSION_PASS KUBE_PUBLISH_LIVE_REGRESSION_PASS MIGRATION_CLI_LIVE_REGRESSION_PASS MYBACKUP_CLI_LIVE_REGRESSION_PASS MYLOGI_BACKUP_LIVE_REGRESSION_PASS STARCLI_LIVE_REGRESSION_PASS "STARMIGRT_GATE_PASS stage=full" TOOLS_FULL_INNER_PASS; do
      proof_markers+=(--marker "$marker")
    done
    ! grep -Eq '(_REGRESSION_FAILED|_GATE_FAILED|TOOLS_[A-Z_]+_EXIT rc=[^0])' "$gate_log" || exit 1
    cleanup_proofs=(
      "TOOLS_CLEAN_VERIFY_PASS scope=cross-tools"
      "TOOLS_CLEAN_VERIFY_PASS scope=calico"
      "TOOLS_CLEAN_VERIFY_PASS scope=kube-backup"
      "TOOLS_CLEAN_VERIFY_PASS scope=kafka"
      "TOOLS_CLEAN_VERIFY_PASS scope=kube-publish"
      "TOOLS_CLEAN_VERIFY_PASS scope=migration"
      "TOOLS_CLEAN_VERIFY_PASS scope=mybackup"
      "TOOLS_CLEAN_VERIFY_PASS scope=mylogi-backup"
      "TOOLS_CLEAN_VERIFY_PASS scope=starcli"
      "TOOLS_CLEAN_VERIFY_PASS scope=starmigrt"
    )
    for proof in "${cleanup_proofs[@]}"; do
      proof_markers+=(--cleanup "$proof")
    done
    grep -E '^TOOLS_CLEAN_VERIFY_PASS ' "$gate_log" > "$GA_GATE_WORK/cleanup.log"
    cat "${state}.exit" "${state}.finalized" > "$GA_GATE_WORK/fences"
    ga_gate_record "$0 --full" tools/full TOOLS_FULL_EXIT "$gate_log" "$GA_GATE_WORK/fences" \
      "${proof_markers[@]}"
    echo "TOOLS_FULL_REGRESSION_PASS log=$gate_log"
    echo "TOOLS_CLEAN_VERIFY_PASS scope=all-tools"
    ;;
  -h|--help)
    usage
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
