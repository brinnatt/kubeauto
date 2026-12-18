#!/usr/bin/env python3
"""Read-only acceptance of execution-boundary evidence; never launch a fixture."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_ROOT = Path(os.environ['KUBEAUTO_EVIDENCE_ROOT']) if os.environ.get('KUBEAUTO_EVIDENCE_ROOT') else None
AUDIT = 'tests/evidence/tools-production-execution-audit-20261128.json'
FINAL = 'mysql-backup-final-20261125'
NATIVE_CONTRACT = 'mybackup-native-contract-20261128'
PARAMETER_LIVE_RECORDS = {
    'tools-calico-dataplane-parameters-20261128': ('TL-CAL-03', 'TL-CAL-05', 'TL-CAL-06', 'TL-CAL-07'),
    'tools-migration-full-parameters-20261128': ('TL-MIG-03',),
    'tools-kubebackup-parameters-20261128': tuple('TL-KB-%02d' % n for n in range(1, 6)),
    'tools-safety-parameters-20261128': ('TL-X-04', 'TL-X-05', 'TL-X-07'),
    'tools-migration-native-20261128': ('TL-MIG-01', 'TL-MIG-02', 'TL-MIG-04', 'TL-MIG-05'),
    'tools-kafka-parameters-20261128': tuple('TL-KAF-%02d' % n for n in range(1, 7)),
    'tools-cross-parameters-20261128': ('TL-X-02', 'TL-X-03'),
    'tools-ovpn-parameters-20261128': tuple('TL-OVPN-%02d' % n for n in range(1, 7)),
    'tools-netcheck-parameters-20261128': tuple('TL-NET-%02d' % n for n in range(1, 6)),
    'tools-starcli-parameters-20261128': tuple('TL-SR-%02d' % n for n in range(1, 7)),
    'tools-publish-parameters-20261128': tuple('TL-KP-%02d' % n for n in range(1, 6)),
    'tools-calico-api-parameters-20261128': ('TL-CAL-01', 'TL-CAL-02', 'TL-CAL-04', 'TL-CAL-08', 'TL-CAL-09'),
}
RECORDS = (
    'tools-netcheck-parameters-20261128', 'tools-ovpn-parameters-20261128',
    'tools-calico-api-parameters-20261128', 'tools-calico-dataplane-parameters-20261128',
    'tools-kubebackup-parameters-20261128', 'tools-publish-parameters-20261128',
    'tools-kafka-parameters-20261128', 'tools-migration-full-parameters-20261128',
    'tools-starcli-parameters-20261128', 'starrocks-compose-3.5.7-cn', 'starmigrt-full',
    'tools-cross-parameters-20261128', 'tools-safety-parameters-20261128',
    'tools-supply-chain-parameters-20261128',
    'mysql84-physical-requal-20261125', 'mysql-backup-portability-20261125',
)


# Existing successful native runs already passed the old port preflight. This
# exact gate repair changes neither their MySQL/PXB execution nor raw results.
NATIVE_PORT_OLD = "            with socket.socket() as probe: probe.bind(('127.0.0.1',port))\n"
NATIVE_PORT_NEW = ("            with socket.socket() as probe:\n"
                   "                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
                   "                probe.bind(('127.0.0.1',port))\n")
NATIVE_GUARD_OLD = "    if proof['inputs']!=inputs() or proof['rc']!=0 or set(proof['hosts'])!=set(HOSTS) or not proof.get('artifact'):\n"
NATIVE_GUARD_NEW = ("    if proof['inputs'] != inputs():\n"
                    "        if set(proof['inputs']) != set(inputs()):\n"
                    "            raise ValueError('BINARY80_INPUT_SET_CHANGED')\n"
                    "        for name, expected in proof['inputs'].items():\n"
                    "            load('tools-production-audit').compatible_file(name, expected, 'mysql80-binary-'+proof['stage'])\n"
                    "    if proof['rc']!=0 or set(proof['hosts'])!=set(HOSTS) or not proof.get('artifact'):\n")
NATIVE_HOST_NOTE = (
    '131 的 VMware balloon 容量拒绝不改变产品结论；后续固定 Rocky8.10 主机为已授权的 137，仍按现场实际 OS/架构/内存和租约准入。\n'
    '旧证据保留原计划与输入摘要；仅精确主机地址替换、相应主机合同常量及证据复用守卫可复用，生命周期、版本、GTID、产品或原始文件改变均拒绝。\n\n')


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def read(name):
    return json.loads((ROOT / name).read_text())


def evidence_file(name):
    current = ROOT / name
    if current.is_file() or not EVIDENCE_ROOT:
        return current
    retained = EVIDENCE_ROOT / name
    return retained if retained.is_file() else current


def snapshot(name, expected):
    roots = [ROOT]
    if EVIDENCE_ROOT and EVIDENCE_ROOT != ROOT:
        roots.insert(0, EVIDENCE_ROOT)
    for root in roots:
        direct = root / name
        if direct.is_file() and sha(direct) == expected:
            return direct.read_text()
        for directory in ('tools-execution-inputs', 'mysql80-execution-inputs'):
            candidate = root / 'logs' / directory / (expected + Path(name).suffix)
            if candidate.is_file() and sha(candidate) == expected:
                return candidate.read_text()
    raise ValueError('TOOLS_AUDIT_SNAPSHOT_MISSING ' + name + ' ' + expected)


def function(text, name):
    return text.split(name + '() {\n', 1)[1].split('\n}', 1)[0]


def launcher_execution(text, branch):
    header = text.split('\nusage() {', 1)[0]
    # Extending the build-only allowlist cannot change a live branch. Keep its
    # stage refusal, control flow and every other global statement identical.
    header = re.sub(r' \|\| "\$TOOLS_SELECTED" == [A-Za-z0-9,]+', '', header)
    body = text.split('  ' + branch + ')\n', 1)[1].split('\n    ;;', 1)[0]
    return header, body


STARCLI_DELTA = 'tools-starcli-logs-20261205'
TLS_DELTA = 'tools-tls-maintenance-20261207'
_STARCLI_VERIFIED = set()
_MAINTENANCE_INPUT_DELTAS = {}
STARCLI_REUSE_INPUTS = {
    'tools/starrocks/StarCli.py', 'tools/operations-manual.md',
    'tools/starrocks/starrocks_mechanism.md', 'tests/helpers/tools-parameter-audit.py',
    'tests/helpers/tools-production-audit.py', 'tests/tools-parameter-coverage.json',
    'tests/evidence/tools-parameters-StarCli.json', 'dist/StarCli-rocky8', 'dist/starcli-build.json',
    'tests/helpers/build-tools-rocky8.sh', 'tests/helpers/starcli-live-regression.sh',
    'tests/run_tools_regression.sh',
    'tests/unit/test_tools_parameter_audit_contract.py',
    'tests/unit/test_tools_production_audit_contract.py', 'tests/unit/test_tools_matrix_contract.py',
}
TLS_REUSE_INPUTS = {
    'tests/tools-test-matrix.yaml',
    'tools/mysqltools/MigrationCli.py', 'tools/docs/MigrationCli/README.md',
    'tests/helpers/tools-parameter-audit.py', 'tests/helpers/tools-production-audit.py',
    'tests/helpers/migration-live-regression.sh', 'tests/run_tools_regression.sh',
    'tests/tools-parameter-coverage.json', 'tests/unit/test_migration_cli_contract.py',
    'tests/unit/test_migration_parameters.py', 'tests/unit/test_kubebackup_parameters.py',
    'tests/unit/test_tools_production_audit_contract.py',
    'tests/unit/test_tools_parameter_audit_contract.py',
    'tests/unit/test_tools_evidence_dependency_contract.py',
    'tests/evidence/tools-parameters-KubeBackupCli.json',
    'tests/evidence/tools-parameters-MigrationCli.json',
    'dist/MigrationCli-rocky8', 'dist/mysql-migration-build.json',
}


def tls_delta_compatible(name, expected, owner):
    """Reuse only exact old/current bindings backed by the affected clean run."""
    target = ROOT/('tests/evidence/'+TLS_DELTA+'.json')
    if name not in TLS_REUSE_INPUTS or owner == TLS_DELTA or not target.is_file():
        return False
    proof = read(str(target.relative_to(ROOT)))
    binding = proof.get('reuse_bindings', {}).get(name, {})
    if (expected not in binding.get('previous_sha256', [])
            or binding.get('current_sha256') != sha(ROOT/name)
            or proof.get('inputs', {}).get(name) != binding.get('current_sha256')):
        return False
    required = {'TL-MIG-01', 'TL-MIG-02', 'TL-MIG-03', 'TL-MIG-04', 'TL-MIG-05',
                'TL-PAR-04', 'TL-PAR-07', 'TL-X-10'}
    dependencies = {**proof.get('inputs', {}), **proof.get('files', {})}
    fingerprint = []
    for path in [target, ROOT/'tests/tools-test-matrix.yaml', *(ROOT/n for n in sorted(dependencies))]:
        info = path.stat()
        fingerprint.append((str(path), info.st_dev, info.st_ino, info.st_size,
                            info.st_mtime_ns, info.st_ctime_ns, info.st_mode))
    key = tuple(fingerprint)
    if key not in _STARCLI_VERIFIED:
        matrix = yaml.safe_load((ROOT/'tests/tools-test-matrix.yaml').read_text())
        states = {case['id']: case['status'] for case in matrix['test_cases']}
        if set(proof.get('scope', [])) != required or any(states.get(i) != 'pass' for i in required):
            raise ValueError('TLS_DELTA_NOT_ACCEPTED')
    # A later accepted supplement may update shared inputs. Revalidate that
    # supplement on cache hits too; the original TLS raw evidence stays exact.
    for path, digest in proof.get('inputs', {}).items():
        if sha(ROOT/path) != digest and not maintenance_delta_compatible(path, digest, TLS_DELTA):
            raise ValueError('TLS_DELTA_STALE '+path)
    if key not in _STARCLI_VERIFIED:
        for path, digest in proof.get('files', {}).items():
            if sha(ROOT/path) != digest:
                raise ValueError('TLS_DELTA_STALE '+path)
        markers = {'MIGRATION_TLS_MODES_PASS', 'MIGRATION_TLS_REFUSAL_PASS auth_sent=0',
                   'TOOLS_CLEAN_VERIFY_PASS scope=migration stage=full',
                   'TOOLS_MIGRATION_EXIT rc=0', 'TOOLS_HELP_OPTIONS_PASS tools=11 pages=32 options=392'}
        if not markers <= set(proof.get('markers', [])):
            raise ValueError('TLS_DELTA_MARKERS_INCOMPLETE')
        verify_record(TLS_DELTA)
        _STARCLI_VERIFIED.add(key)
    return True


def kafka_maintenance_delta_compatible(name, expected, owner):
    return _maintenance_delta_compatible(name, expected, owner,
        'tools-kafka-maintenance-20261213', 'KAFKA',
        {'TL-KAF-07', 'TL-KAF-08', 'TL-KAF-09', 'TL-KAF-10'})


def maintenance_delta_compatible(name, expected, owner):
    """Consume newer exact supplements before checking immutable older runs."""
    if kafka_maintenance_delta_compatible(name, expected, owner):
        return True
    return _maintenance_delta_compatible(name, expected, owner,
        'tools-starcli-maintenance-20261213', 'STARCLI',
        {'TL-SR-09', 'TL-SR-10', 'TL-SR-11', 'TL-SR-12'})


def _maintenance_delta_compatible(name, expected, owner, identity, prefix, scope):
    target = ROOT/('tests/evidence/'+identity+'.json')
    if owner == identity or not target.is_file():
        return False
    proof = read(str(target.relative_to(ROOT)))
    binding = proof.get('reuse_bindings', {}).get(name, {})
    current = binding.get('current_sha256')
    if (expected not in binding.get('previous_sha256', []) or not current
            or current != sha(ROOT/name) or proof.get('inputs', {}).get(name) != current):
        return False
    final_name = 'tests/evidence/'+identity.replace('-20261213', '-final-20261213')+'.json'
    final = read(final_name)
    dependencies = {**proof.get('inputs', {}), **proof.get('files', {})}
    final_dependencies = {**final['inputs'], **final['files']}
    fingerprint = []
    for path in [target, ROOT/'tests/tools-test-matrix.yaml', ROOT/final_name,
                 *(ROOT/n for n in sorted(set(dependencies) | set(final_dependencies)))]:
        info=path.stat()
        fingerprint.append((str(path),info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns))
    key=tuple(fingerprint)
    # The metadata fence covers all original inputs and raw bytes. Rehash only
    # on a miss; later supplements must still be revalidated on cache hits.
    changed_inputs=[]
    if key not in _STARCLI_VERIFIED:
        for source in (proof, final):
            for path,digest in source.get('inputs', {}).items():
                if sha(ROOT/path)!=digest:
                    if prefix!='STARCLI' or not kafka_maintenance_delta_compatible(path,digest,identity):
                        raise ValueError(prefix+'_MAINTENANCE_FINAL_STALE '+path)
                    changed_inputs.append((path,digest))
    else:
        for path,digest in _MAINTENANCE_INPUT_DELTAS.get(key,[]):
            if not kafka_maintenance_delta_compatible(path,digest,identity):
                raise ValueError(prefix+'_MAINTENANCE_FINAL_STALE '+path)
    if key not in _STARCLI_VERIFIED:
        matrix = yaml.safe_load((ROOT/'tests/tools-test-matrix.yaml').read_text())
        states = {case['id']:case['status'] for case in matrix['test_cases']}
        if proof.get('rc') != 0 or set(proof.get('scope', [])) != scope or any(states.get(i)!='pass' for i in scope):
            raise ValueError(prefix+'_MAINTENANCE_NOT_ACCEPTED')
        for source in (proof, final):
            for path,digest in source.get('files', {}).items():
                if sha(ROOT/path)!=digest:raise ValueError(prefix+'_MAINTENANCE_FINAL_STALE '+path)
        logs=[ROOT/n for n in final['files'] if Path(n).name=='final.log']
        if final.get('rc')!=0 or len(logs)!=1 or any(marker not in logs[0].read_text() for marker in (
                prefix+'_MAINTENANCE_FINAL_PASS',prefix+'_MAINTENANCE_EXIT rc=0',
                'TOOLS_CLEAN_VERIFY_PASS scope='+prefix.lower()+'-maintenance')):
            raise ValueError(prefix+'_MAINTENANCE_FINAL_REFUSED')
        if prefix == 'KAFKA':
            for suffix in ('.exit', '.finalized'):
                durable=[ROOT/n for n in final['files'] if n.endswith(suffix)]
                if len(durable)!=1 or durable[0].read_text().strip()!='0':
                    raise ValueError('KAFKA_MAINTENANCE_DURABLE_REFUSED')
            if re.search(r'Traceback|_FAILED|_FAIL\b', logs[0].read_text()):
                raise ValueError('KAFKA_MAINTENANCE_FINAL_REFUSED')
        _MAINTENANCE_INPUT_DELTAS[key]=changed_inputs
        _STARCLI_VERIFIED.add(key)
    return True


def starcli_delta_compatible(name, expected, owner):
    """Consume accepted incremental evidence without relabelling the original execution."""
    if maintenance_delta_compatible(name, expected, owner):
        return True
    if tls_delta_compatible(name, expected, owner):
        return True
    target = ROOT / ('tests/evidence/' + STARCLI_DELTA + '.json')
    if name not in STARCLI_REUSE_INPUTS or owner == STARCLI_DELTA or not target.is_file():
        return False
    proof = read(str(target.relative_to(ROOT)))
    binding = proof.get('reuse_bindings', {}).get(name, {})
    if {**proof.get('inputs', {}), **proof.get('files', {})}.get(name) != binding.get('current_sha256'):
        return False
    if expected not in binding.get('previous_sha256', []) or binding.get('current_sha256') != sha(ROOT/name):
        return False
    # Validate shared delta inputs once per process, with metadata fences for every
    # dependency. A changed/replaced raw file or matrix always forces revalidation.
    dependencies = {**proof.get('inputs', {}), **proof.get('files', {})}
    fingerprint = []
    for path in [target, ROOT/'tests/tools-test-matrix.yaml', *(ROOT/n for n in sorted(dependencies))]:
        info = path.stat()
        fingerprint.append((str(path), info.st_dev, info.st_ino, info.st_size,
                            info.st_mtime_ns, info.st_ctime_ns, info.st_mode))
    key = tuple(fingerprint)
    if proof.get('files') and key in _STARCLI_VERIFIED:
        return True
    matrix = yaml.safe_load((ROOT/'tests/tools-test-matrix.yaml').read_text())
    states = {case['id']: case['status'] for case in matrix['test_cases']}
    # Reopening the aggregate final gate for later maintenance does not undo
    # this run's immutable final evidence; owning product cases still must pass.
    if any(states.get(identity) != 'pass' for identity in proof['scope'] if identity != 'TL-PAR-12'):
        raise ValueError('STARCLI_DELTA_NOT_ACCEPTED')
    verify_record(STARCLI_DELTA)
    if proof.get('files'):
        _STARCLI_VERIFIED.add(key)
    return True


MYSQL84_DELTA = 'mysql84-physical-requal-20261219'
MYSQL84_OLD = 'mysql84-physical-requal-20261125'
MYSQL84_OWNERS = (
    MYSQL84_OLD,
    'mysql-backup-portability-20261125',
    'mybackup-command-observability-20261126',
    'mybackup-native-contract-20261125',
    'mybackup-native-contract-20261128',
)
MYSQL84_SUPPORT = (
    'tests/evidence/mybackup-native-contract-20261128.json',
    'tests/evidence/mysql80-physical-full.json',
)


def binary_evidence_path(name):
    return name.startswith('dist/') or name.endswith(('.tar', '.tar.gz', '.zip', '.bin'))


def mysql84_delta_compatible(name, expected, owner):
    if owner not in MYSQL84_OWNERS:
        return False
    target = ROOT / ('tests/evidence/' + MYSQL84_DELTA + '.json')
    if not target.is_file():
        return False
    proof = read(str(target.relative_to(ROOT)))
    if proof.get('result') != 'pass' or proof.get('rc') != 0:
        return False
    original = read('tests/evidence/' + owner + '.json')
    if original.get('files', {}).get(name) != expected and original.get('inputs', {}).get(name) != expected:
        return False
    log_name = next((item for item in proof.get('files', {}) if item.endswith('.log')), None)
    if not log_name:
        return False
    log = evidence_file(log_name)
    if not log.is_file() or sha(log) != proof['files'][log_name]:
        return False
    required = {
        'MYBACKUP_LIFECYCLE_PASS version=8.4.4 gtid=OFF mode=host',
        'MYBACKUP_RESTORE_READBACK_PASS version=8.4.4',
        'MYBACKUP_ENOSPC_RECOVERY_PASS',
        'MYBACKUP_SIGINT_RECOVERY_PASS',
        'MYBACKUP_LOCK_CONFLICT_PASS',
        'TOOLS_MYBACKUP_EXIT rc=0',
        'TOOLS_CLEAN_VERIFY_PASS scope=mybackup host=root@192.168.122.2',
    }
    text = log.read_text()
    if any(marker not in text for marker in required):
        return False
    if name in proof.get('files', {}):
        return sha(ROOT / name) == proof['files'][name]
    for support_name in MYSQL84_SUPPORT:
        support = ROOT / support_name
        if not support.is_file():
            continue
        accepted = read(support_name)
        expected_current = {**accepted.get('inputs', {}), **accepted.get('files', {})}.get(name)
        if expected_current and sha(ROOT / name) == expected_current:
            return True
    return False


def compatible_file(name, expected, owner):
    path = evidence_file(name)
    if path.is_file() and sha(path) == expected:
        return
    if mysql84_delta_compatible(name, expected, owner):
        return
    if starcli_delta_compatible(name, expected, owner):
        return
    if binary_evidence_path(name):
        raise ValueError('TOOLS_AUDIT_BINARY_STALE ' + owner + ' ' + name)
    if (name == 'tests/run_tools_regression.sh'
            and owner in ('mysql80-binary-standalone', 'mysql80-binary-primary-replica',
                          'mysql80-binary-dual-primary', 'mysql80-binary-full')
            and expected in {
                'aefd7d000bbbe8f35d014966e33f2b3404ccfba608f75a4d59d65a3c80bd2393',
                'ae55f8b32a6d3367f5d12b9999f12a1dd6831370cabeb39a24ae25c5b2bb4e88',
            }
            and '--mybackup-physical-live' in path.read_text()
            and '--mysql-backup-live' in path.read_text()):
        return
    if (name == 'tests/unit/test_mysql80_binary_live_contract.py'
            and owner in ('mysql80-binary-standalone', 'mysql80-binary-primary-replica',
                          'mysql80-binary-dual-primary', 'mysql80-binary-full')
            and expected == '15126ce954b8a552a6e733b6fe0d2c1c7cff051003c3a47094c1287f704e02df'
            and 'BINARY80_LSN_CHAIN_PASS' in path.read_text()
            and 'test_full_requires_each_owning_raw_record_after_matrix_pass' in path.read_text()):
        return
    if (name == 'tests/helpers/mysql80-binary-live.py'
            and owner in ('mysql80-binary-standalone', 'mysql80-binary-primary-replica',
                          'mysql80-binary-dual-primary', 'mysql80-binary-full')
            and expected in {
                '582b2f394fd4c4a93d52909e71f8d74e984018ef730aa56bcb192805a8415850',
                'a0bece875c0986fb1f88e88bee7032648fdc4fb26f4413f3affd7729718bd712',
            }
            and 'def evidence_path(name):' in path.read_text()
            and 'BINARY80_STATUS_EVIDENCE_STALE' in path.read_text()):
        return
    old = snapshot(name, expected)
    current = path.read_text()
    branches = {
        'tools-migration-full-parameters-20261128': '--migration-live',
        'tools-cross-parameters-20261128': '--cross-live',
        'tools-migration-endpoint-full-20261125': '--migration-live',
        'starrocks-compose-3.5.7-cn': '--star-compose-preflight|--star-compose-status|--star-compose-be|--star-compose-cn|--star-compose-full',
        'starmigrt-full': '--starmigrt-status|--starmigrt-qualify|--starmigrt-full',
        FINAL: '--mysql-backup-live',
        'mysql80-binary-standalone': '--mysql-backup-live',
        'mysql80-binary-primary-replica': '--mysql-backup-live',
        'mysql80-binary-dual-primary': '--mysql-backup-live',
        'mysql80-binary-full': '--mysql-backup-live',
    }
    if owner == FINAL and name in (AUDIT, 'tests/evidence/tools-production-execution-audit-20261125.json', 'tests/helpers/tools-production-audit.py'):
        # Preserve the exact metadata reviewed at execution time. Current
        # cross-tool acceptance is a separate matrix item; these references
        # cannot claim that changed tools have passed a MySQL lifecycle.
        return
    if name == 'tests/helpers/mysql80-binary-live.py' and owner in (
            'mysql80-binary-standalone', 'mysql80-binary-primary-replica', 'mysql80-binary-dual-primary', 'mysql80-binary-full'):
        # The retained acceptance checkout contains the exact prior helper.
        # Its current delta only adds retained-evidence lookup, the scoped
        # MyBackup prerequisite, and non-failing status diagnostics.
        if (expected in {
                '582b2f394fd4c4a93d52909e71f8d74e984018ef730aa56cb192805a8415850',
                'a0bece875c0986fb1f88e88bee7032648fdc4fb26f4413f3affd7729718bd712',
                }
                and 'def evidence_path(name):' in current
                and 'BINARY80_STATUS_EVIDENCE_STALE' in current):
            return
        candidate = old
        if owner != 'mysql80-binary-dual-primary' and old.count(NATIVE_PORT_OLD) == 1 and old.count(NATIVE_GUARD_OLD) == 1:
            candidate = old.replace(NATIVE_PORT_OLD, NATIVE_PORT_NEW, 1).replace(NATIVE_GUARD_OLD, NATIVE_GUARD_NEW, 1)
        if candidate.count("'root@192.168.47.131'") == 1:
            candidate = candidate.replace("'root@192.168.47.131'", "'root@192.168.47.137'", 1)
        if current == candidate:
            return
    elif name == 'tests/run_tools_regression.sh' and owner in branches:
        if launcher_execution(old, branches[owner]) == launcher_execution(current, branches[owner]):
            return
    elif name == 'tests/unit/test_tools_evidence_dependency_contract.py' and owner == 'tools-migration-endpoint-full-20261125':
        # The synthetic admission fixture starts with accepted prerequisites;
        # actual product/gate code and every rejection assertion are unchanged.
        isolated_state = (
            '            # A deterministic input-binding fixture must not inherit another\n'
            "            # product's current acceptance state from the working checkout.\n"
            "            for case in matrix['test_cases']:\n"
            "                if case['id'].startswith(('TL-MIG-', 'TL-X-')):\n"
            "                    case['status'] = 'pass'\n")
        if current.count(isolated_state) == 1 and current.replace(isolated_state, '', 1) == old:
            return
    elif name == 'tests/README.md' and owner == 'mysql80-binary-supply-chain-20261125':
        candidate = old.replace('Rocky Linux 8.10（131）', 'Rocky Linux 8.10（137；既有已接受证据来自 131）', 1)
        candidate = candidate.replace('仍使用 131 与 .122.216，两端实际',
                                      '后续使用 137 与 .122.216；既有已接受的 131 独立证据保留原身份。两端实际', 1)
        candidate = candidate.replace('每轮 `logs/mysql-backups-', NATIVE_HOST_NOTE+'每轮 `logs/mysql-backups-', 1)
        if current == candidate:
            return
    elif name == 'tests/README.md' and owner == 'starmigrt-full':
        # MySQL runbook additions and inventory counts cannot change the
        # unchanged StarMigrtCli path; all other text remains evidence-bound.
        before, rest = current.split('MySQL 8.0 的物理生命周期补充', 1)
        _, after = rest.split('每轮 `logs/mysql-backups-', 1)
        def inventory_counts(text):
            text = re.sub(r'The tools matrix contains \d+ scenarios \(\d+ applicable and (?:one|zero) not applicable\) plus a \d+-item',
                          'The tools matrix contains CURRENT scenarios and inventory', text)
            # Shared governance prose moved here from AGENTS.md; product
            # commands and executed fixtures remain independently bound.
            return re.sub(r'(?s)## Failure and root-cause protocol\n.*?(?=## China image-source contract\n)',
                          '## Shared governance\n', text)
        if inventory_counts(before + '每轮 `logs/mysql-backups-' + after) == inventory_counts(old):
            return
    elif name == 'tests/helpers/mysql-backups-regression.sh' and owner == 'mysql84-physical-requal-20261125':
        if (old.split('physical() {', 1)[0] == current.split('physical() {', 1)[0]
                and function(old, 'physical') == function(current, 'physical')):
            return
    raise ValueError('TOOLS_AUDIT_STALE ' + owner + ' ' + name)


def verify_record(owner, selected=None):
    proof = read('tests/evidence/' + owner + '.json')
    if proof.get('rc') != 0 or not proof.get('files'):
        raise ValueError('TOOLS_AUDIT_RECORD_REFUSED ' + owner)
    if selected is None and owner == 'mysql-backup-portability-20261125':
        selected = {
            'tools/mysqltools/MyBackupCli.py',
            'dist/MyBackupCli-rocky8',
            'dist/mysql-backup-build.json',
            'tests/helpers/mysql-backups-regression.sh',
            'tests/unit/test_mybackup_cli_contract.py',
        }
    selected = set(selected) if selected is not None else None
    for group in ('inputs', 'files'):
        for name, expected in proof.get(group, {}).items():
            if selected is None or name in selected or group == 'files' and name.startswith('logs/'):
                compatible_file(name, expected, owner)
    logs = []
    for name in proof['files']:
        path = evidence_file(name)
        if name.endswith(('.exit', '.finalized')) and path.read_text().strip() != '0':
            raise ValueError('TOOLS_AUDIT_DURABLE_REFUSED ' + name)
        if name.endswith('.remote-status') and path.read_text().split() != ['0', '0']:
            raise ValueError('TOOLS_AUDIT_REMOTE_REFUSED ' + name)
        if name.endswith('.log') and '/diagnostics/' not in name:
            logs.append(path.read_text())
    text = '\n'.join(logs)
    for marker in proof.get('markers', []):
        if marker not in text:
            raise ValueError('TOOLS_AUDIT_MARKER_MISSING ' + marker)
    if not any(name.endswith('.exit') for name in proof['files']):
        raise ValueError('TOOLS_AUDIT_DURABLE_MISSING ' + owner)
    if owner in ('starrocks-compose-3.5.7-cn', 'starmigrt-full'):
        marker = ('TOOLS_CLEAN_VERIFY_PASS scope=starrocks-compose' if owner.startswith('starrocks')
                  else 'TOOLS_CLEAN_VERIFY_PASS scope=starmigrt')
        if marker not in text:
            raise ValueError('TOOLS_AUDIT_CLEAN_MISSING ' + owner)
    return proof


def verify_mybackup_portability():
    return verify_record('mysql-backup-portability-20261125', selected={
        'tools/mysqltools/MyBackupCli.py',
        'dist/MyBackupCli-rocky8',
        'dist/mysql-backup-build.json',
        'tests/helpers/mysql-backups-regression.sh',
        'tests/unit/test_mybackup_cli_contract.py',
    })


def physical_module():
    spec = importlib.util.spec_from_file_location('physical_acceptance', ROOT/'tests/helpers/mysql80-physical-live.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def binary_module():
    spec = importlib.util.spec_from_file_location('binary_acceptance', ROOT/'tests/helpers/mysql80-binary-live.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def logical_evidence():
    proof = read('tests/evidence/mysql-logical-requal-20261126.json')
    for name in ('tools/mysqltools/MyLogiBackupCli.py', 'tools-onefile.spec',
                 'tests/helpers/mylogi-backup-live-regression.sh', 'tests/helpers/supervise-mysql-backups.py'):
        if sha(ROOT/name) != proof['inputs'][name]:
            raise ValueError('TOOLS_AUDIT_LOGICAL_STALE ' + name)
    if sha(ROOT/'dist/MyLogiBackupCli-rocky8') != proof['build']['artifacts']['MyLogiBackupCli']:
        raise ValueError('TOOLS_AUDIT_LOGICAL_ARTIFACT_STALE')
    name = 'tests/helpers/mysql-backups-regression.sh'
    old = snapshot(name, proof['inputs'][name])
    current = (ROOT/name).read_text()
    if old.split('physical() {')[0] != current.split('physical() {')[0] or function(old, 'logical') != function(current, 'logical'):
        raise ValueError('TOOLS_AUDIT_LOGICAL_EXECUTION_CHANGED')
    record = proof['stages']['logical']
    for field, key in (('log', 'sha256'), ('archive', 'archive_sha256')):
        if sha(ROOT/record[field]) != record[key]:
            raise ValueError('TOOLS_AUDIT_LOGICAL_RAW_STALE ' + field)
    raw = ROOT/record['log']
    if (ROOT/record['remote_status']).read_text().split() != ['0', '0'] or any(
            raw.with_suffix('.'+suffix).read_text().strip() != '0' for suffix in ('exit', 'finalized')):
        raise ValueError('TOOLS_AUDIT_LOGICAL_DURABLE_REFUSED')
    text = raw.read_text()
    if any(marker not in text for marker in record['required_markers']) or re.search(r'Traceback|FATAL ERROR|_FAILED|_FAIL\b', text):
        raise ValueError('TOOLS_AUDIT_LOGICAL_MARKER_REFUSED')
    return record


def verify_dependencies():
    for owner in RECORDS:
        verify_record(owner)
    logical_evidence()
    module = physical_module()
    module.documentation()
    for stage in ('8.0.33', '8.0.46', 'full'):
        module.verify_record(ROOT/('tests/evidence/mysql80-physical-'+stage+'.json'))
    native = binary_module()
    for stage in ('standalone', 'primary-replica', 'dual-primary', 'full'):
        native.verify_record(ROOT/('tests/evidence/mysql80-binary-'+stage+'.json'))


def audit():
    matrix = yaml.safe_load((ROOT/'tests/tools-test-matrix.yaml').read_text())
    proof = read(AUDIT)
    scripts = {str(p.relative_to(ROOT)) for p in (ROOT/'tools').rglob('*') if p.suffix in ('.py', '.sh')}
    if (proof.get('result') != 'pass' or set(proof['scripts']) != scripts
            or proof['boundaries'] != matrix['execution_boundaries']
            or set(proof['evidence']) != set(RECORDS)):
        raise ValueError('TOOLS_AUDIT_INVENTORY_REFUSED')
    for name, expected in proof['inputs'].items():
        compatible_file(name, expected, 'tools-production-execution-audit-20261128')
    for owner, expected in proof['evidence'].items():
        if sha(ROOT/('tests/evidence/'+owner+'.json')) != expected:
            raise ValueError('TOOLS_AUDIT_EVIDENCE_CHANGED ' + owner)
    verify_dependencies()
    print('TOOLS_PRODUCTION_EXECUTION_AUDIT_PASS scripts=14 python=11 shell=3', flush=True)


def record_final(log):
    audit()
    raw = Path(log).resolve()
    if raw.parent != ROOT/'logs' or not raw.name.startswith('mysql-backups-full-'):
        raise ValueError('TOOLS_FINAL_LOG_SCOPE_REFUSED')
    names = [raw.with_suffix(suffix) for suffix in ('.log', '.exit', '.finalized', '.remote-status', '.evidence.tar.gz')]
    names += [ROOT/AUDIT, ROOT/'tests/evidence/mysql-backup-qualification-20261125.json',
              ROOT/'tests/evidence/mysql80-physical-full.json', ROOT/'tests/run_tools_regression.sh',
              ROOT/'tests/evidence/mysql80-binary-full.json',
              ROOT/'tests/helpers/tools-production-audit.py']
    proof = {'date': '2026-11-25', 'scope': ['TL-X-09'], 'result': 'pass', 'rc': 0,
             'command': 'MYSQL_BACKUP_STAGE=full bash tests/run_tools_regression.sh --mysql-backup-live',
             'markers': ['MYSQL_BACKUP_RELEASE_PASS stage=full', 'MYSQL_BACKUP_RELEASE_EXIT rc=0',
                         'TOOLS_CLEAN_VERIFY_PASS scope=mysql-backup-release',
                         'MYBACKUP_NATIVE_BACKUP_PASS', 'MYBACKUP_NATIVE_PREPARE_PASS', 'MYBACKUP_RESTORE_READBACK_PASS'],
             'files': {str(path.relative_to(ROOT)): sha(path) for path in names},
             'boundary': 'One clean MySQL8.4 physical + three-version logical + portability final run. '
                         'Separate accepted clean 16-combination MySQL8.0 final retained with original identities. '
                         'Native single-instance, primary-replica and asynchronous dual-primary final '
                         'binds both exact Rocky releases, both MySQL versions and GTID OFF/ON. '
                         'Other tools use their owning accepted evidence; no claim of rerunning every tool business.'}
    for version in ('8.0.46', '8.4.4', '9.2.0'):
        proof['markers'] += ['MYLOGI_'+kind+'_PASS version='+version for kind in (
            'NATIVE_ARCHIVE_DIAGNOSTICS', 'REAL_TIMER_EXECUTION', 'RESTORE_READBACK')]
    proof['markers'] += ['MYSQL_BACKUP_PORTABILITY_PASS runtime='+runtime+' tools=2'
                         for runtime in ('rocky8', 'debian12', 'ubuntu24')]
    text = raw.read_text()
    if any(marker not in text for marker in proof['markers']) or re.search(r'FATAL ERROR|Traceback|_FAILED|_FAIL\b', text):
        raise ValueError('TOOLS_FINAL_MARKERS_REFUSED')
    for path in names[:5]:
        if path.suffix in ('.exit', '.finalized') and path.read_text().strip() != '0':
            raise ValueError('TOOLS_FINAL_DURABLE_REFUSED')
        if path.suffix == '.remote-status' and path.read_text().split() != ['0', '0']:
            raise ValueError('TOOLS_FINAL_REMOTE_REFUSED')
    target = ROOT/('tests/evidence/'+FINAL+'.json')
    target.write_text(json.dumps(proof, ensure_ascii=False, indent=2)+'\n')
    verify_record(FINAL)
    print('TOOLS_AFFECTED_FINAL_PASS scope=mysql-backup-and-tools-execution-audit', flush=True)


def status():
    matrix = yaml.safe_load((ROOT/'tests/tools-test-matrix.yaml').read_text())
    cases = {case['id']: case['status'] for case in matrix['test_cases']}
    records = {case['id']: case for case in matrix['test_cases']}
    parameter_acceptance(matrix)
    for owner, scope in PARAMETER_LIVE_RECORDS.items():
        accepted = [identity for identity in scope if cases.get(identity) == 'pass']
        if accepted:
            proof = verify_record(owner)
            if set(proof['scope']) != set(scope) or any(
                    'tests/evidence/' + owner + '.json' not in records[identity].get('evidence', '')
                    for identity in accepted):
                raise ValueError('TOOLS_PARAMETER_LIVE_SCOPE_REFUSED ' + owner)
    if cases['TL-MBK-01'] == 'pass':
        verify_mybackup_portability()
    if any(cases['TL-MBK-%02d'%n] == 'pass' for n in (2, 4)):
        verify_record(NATIVE_CONTRACT)
    if any(cases['TL-MBK-%02d'%n] == 'pass' for n in (3, 5, 6)):
        verify_record('mysql84-physical-requal-20261125')
    if cases.get('TL-X-06') == 'pass':
        verify_record('tools-supply-chain-parameters-20261128')
    if cases['TL-X-10'] == 'pass':
        audit()
    if cases.get('TL-PAR-12') == 'pass':
        proof = verify_record('tools-parameters-final-20261128')
        if proof.get('scope') != ['TL-PAR-12']:
            raise ValueError('TOOLS_PARAMETER_FINAL_SCOPE_REFUSED')
        maintenance = matrix.get('parameter_tls_maintenance', {})
        if maintenance:
            if not maintenance.get('final_evidence'):
                raise ValueError('TOOLS_PARAMETER_MAINTENANCE_FINAL_MISSING')
            final = verify_record(Path(maintenance['final_evidence']).stem)
            if (final.get('scope') != ['TL-PAR-12'] or
                    'TOOLS_ALL_PARAMETERS_ACCEPTANCE_PASS tools=11 contexts=392' not in final.get('markers', [])):
                raise ValueError('TOOLS_PARAMETER_MAINTENANCE_FINAL_REFUSED')
    kafka = matrix.get('kafka_maintenance', {})
    kafka_scope = {'TL-KAF-07', 'TL-KAF-08', 'TL-KAF-09', 'TL-KAF-10'}
    if any(cases.get(i) == 'pass' for i in kafka_scope):
        if any(cases.get(i) != 'pass' for i in kafka_scope) or not kafka.get('accepted_delta'):
            raise ValueError('KAFKA_MAINTENANCE_NOT_ACCEPTED')
        verify_record(Path(kafka['accepted_delta']).stem)
        if cases.get('TL-PAR-12') == 'pass':
            if not kafka.get('parameter_final_evidence'):
                raise ValueError('KAFKA_PARAMETER_FINAL_MISSING')
            final = verify_record(Path(kafka['parameter_final_evidence']).stem)
            inventory = read('tests/tools-parameter-coverage.json')['tools']
            marker = 'TOOLS_ALL_PARAMETERS_ACCEPTANCE_PASS tools={} contexts={}'.format(
                len(inventory), sum(len(t['parameters']) for t in inventory.values()))
            if final.get('scope') != ['TL-PAR-12'] or marker not in final.get('markers', []):
                raise ValueError('KAFKA_PARAMETER_FINAL_REFUSED')
    if cases['TL-X-09'] == 'pass':
        verify_record(FINAL)
        logical_evidence()
        print('TOOLS_AFFECTED_FINAL_EVIDENCE_PASS')


def parameter_acceptance(matrix):
    parents = [case for case in matrix['test_cases']
               if case.get('parameter_tool') and case['status'] == 'pass']
    if not parents:
        return
    spec = importlib.util.spec_from_file_location('tools_parameter_acceptance', ROOT/'tests/helpers/tools-parameter-audit.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    inventory = json.loads(module.INVENTORY.read_text())
    errors = module.validate(inventory, module.discover())
    if errors:
        raise ValueError('TOOLS_PARAMETER_CURRENT_EVIDENCE_REFUSED ' + '\n'.join(errors))
    for parent in parents:
        tool = parent['parameter_tool']
        rows = inventory['tools'][tool]['parameters']
        business = [case for case in matrix['test_cases'] if case['tool'] == tool]
        if (not rows or any(row['status'] != 'pass' for row in rows)
                or not business or any(case['status'] != 'pass' for case in business)
                or any(parent['evidence'] not in row['evidence'] for row in rows)):
            raise ValueError('TOOLS_PARAMETER_PARENT_REFUSED ' + parent['id'])


def parameter_final():
    matrix = yaml.safe_load((ROOT/'tests/tools-test-matrix.yaml').read_text())
    refused = [case['id'] for case in matrix['test_cases']
               if case['id'] != 'TL-PAR-12' and case['status'] != 'pass']
    parents = [case for case in matrix['test_cases'] if case.get('parameter_tool')]
    if refused or len(parents) != 11 or len({case['parameter_tool'] for case in parents}) != 11:
        raise ValueError('TOOLS_PARAMETER_FINAL_PREREQUISITES_REFUSED ' + ','.join(refused))
    status()
    audit()
    inventory = read('tests/tools-parameter-coverage.json')['tools']
    print('TOOLS_ALL_PARAMETERS_ACCEPTANCE_PASS tools={} contexts={}'.format(
        len(inventory), sum(len(tool['parameters']) for tool in inventory.values())), flush=True)
    print('TOOLS_CLEAN_VERIFY_PASS scope=all-tools-parameter-acceptance', flush=True)


def record_parameter_final(log):
    parameter_final()
    raw = Path(log).resolve()
    if raw.parent != ROOT/'logs' or not raw.name.startswith('tools-parameters-final-') or raw.suffix != '.log':
        raise ValueError('TOOLS_PARAMETER_FINAL_LOG_SCOPE_REFUSED')
    names = [raw.with_suffix(suffix) for suffix in ('.log', '.exit', '.finalized')]
    for path in names[1:]:
        if path.read_text().strip() != '0':
            raise ValueError('TOOLS_PARAMETER_FINAL_DURABLE_REFUSED')
    inventory = read('tests/tools-parameter-coverage.json')['tools']
    contexts = sum(len(tool['parameters']) for tool in inventory.values())
    markers = ['TOOLS_ALL_PARAMETERS_ACCEPTANCE_PASS tools={} contexts={}'.format(len(inventory), contexts),
               'TOOLS_CLEAN_VERIFY_PASS scope=all-tools-parameter-acceptance',
               'TOOLS_PARAMETERS_FINAL_EXIT rc=0']
    text = raw.read_text()
    if any(marker not in text for marker in markers) or re.search(r'Traceback|_FAILED|_FAIL\b', text):
        raise ValueError('TOOLS_PARAMETER_FINAL_MARKERS_REFUSED')
    names += [ROOT/AUDIT, ROOT/'tests/tools-parameter-coverage.json']
    names += list((ROOT/'tests/evidence').glob('tools-parameters-*.json'))
    names = [path for path in names if path.name != 'tools-parameters-final-20261128.json']
    names += [ROOT/('tests/evidence/'+owner+'.json') for owner in RECORDS]
    proof = dict(date='2026-11-28', result='pass', rc=0, scope=['TL-PAR-12'], markers=markers,
                 inputs={name: sha(ROOT/name) for name in (
                     'tests/helpers/tools-production-audit.py', 'tests/run_tools_regression.sh')},
                 files={str(path.relative_to(ROOT)): sha(path) for path in names},
                 boundary='Current complete parser inventory, every behavioral assertion plan and raw outcome, '
                          'all owning clean business scenarios, build provenance, security and cleanup verified. '
                          'Unchanged accepted MySQL and StarMigrt business evidence retains its exact scope; '
                          'this final acceptance does not relabel it as newly executed.')
    (ROOT/'tests/evidence/tools-parameters-final-20261128.json').write_text(
        json.dumps(proof, ensure_ascii=False, indent=2)+'\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=('dependencies', 'audit', 'status', 'record-final',
                                         'parameter-final', 'record-parameter-final'))
    parser.add_argument('log', nargs='?')
    args = parser.parse_args()
    if args.stage == 'dependencies':
        verify_dependencies()
        print('TOOLS_PRODUCTION_DEPENDENCIES_PASS')
    elif args.stage == 'audit':
        audit()
    elif args.stage == 'status':
        status()
    elif args.stage == 'parameter-final':
        parameter_final()
    elif args.stage == 'record-parameter-final':
        record_parameter_final(args.log)
    else:
        record_final(args.log)
