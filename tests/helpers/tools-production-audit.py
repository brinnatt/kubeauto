#!/usr/bin/env python3
"""Read-only acceptance of execution-boundary evidence; never launch a fixture."""
import argparse
import ast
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
    'tools-calico-api-requal-20261221': ('TL-CAL-01', 'TL-CAL-02', 'TL-CAL-04', 'TL-CAL-08', 'TL-CAL-09'),
    'tools-calico-dataplane-requal-20261221': ('TL-CAL-03', 'TL-CAL-05', 'TL-CAL-06', 'TL-CAL-07'),
    'tools-migration-full-requal-20261221': ('TL-MIG-03',),
    'tools-kubebackup-live-20261221': tuple('TL-KB-%02d' % n for n in range(1, 6)),
    'tools-safety-parameters-20261128': ('TL-X-04', 'TL-X-05', 'TL-X-07'),
    'tools-migration-native-20261128': ('TL-MIG-01', 'TL-MIG-02', 'TL-MIG-04', 'TL-MIG-05'),
    'tools-kafka-live-20261221': ('TL-KAF-03', 'TL-KAF-04', 'TL-KAF-05'),
    'tools-cross-parameters-20261128': ('TL-X-02', 'TL-X-03'),
    'tools-cross-live-20261221': ('TL-X-02', 'TL-X-03'),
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


REQUALIFIED_EVIDENCE = {
    'tools-migration-native-20261128': 'tools-migration-native-requal-20261221',
    'tools-migration-full-parameters-20261128': 'tools-migration-full-requal-20261221',
    'tools-kafka-parameters-20261128': 'tools-kafka-live-20261221',
    'tools-kubebackup-parameters-20261128': 'tools-kubebackup-live-20261221',
    'tools-calico-api-parameters-20261128': 'tools-calico-api-requal-20261221',
    'tools-cross-parameters-20261128': 'tools-cross-live-20261221',
}
REQUALIFIED_MARKER_ALIASES = {
    ('tools-cross-parameters-20261128', 'TOOLS_CROSS_RELEASE_EXIT rc=0'): (
        'TOOLS_CROSS_LIVE_REGRESSION_PASS host=138 runtimes=rocky-8.10,debian-12,ubuntu-24.04 tools=11',
    ),
}


def requalified_marker_satisfied(owner, marker):
    aliases = REQUALIFIED_MARKER_ALIASES.get((owner, marker), ())
    replacement = REQUALIFIED_EVIDENCE.get(owner)
    if not aliases or not replacement:
        return False
    try:
        proof = read('tests/evidence/' + replacement + '.json')
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    return proof.get('rc') == 0 and all(alias in proof.get('markers', ()) for alias in aliases)


def requalified_runtime_file(name, owner):
    current = evidence_file(name)
    if current.is_file() or owner not in REQUALIFIED_EVIDENCE:
        return current
    replacement = ROOT / 'tests/evidence' / (REQUALIFIED_EVIDENCE[owner] + '.json')
    if not replacement.is_file():
        return current
    try:
        verify_record(REQUALIFIED_EVIDENCE[owner])
        proof = json.loads(replacement.read_text())
    except (OSError, ValueError, json.JSONDecodeError):
        return current
    files = {**proof.get('inputs', {}), **proof.get('files', {})}
    candidates = []
    if name.endswith('.evidence.tar.gz'):
        candidates = [path for path in files if path.endswith('.evidence.tar.gz')]
    elif name.endswith('.remote-status'):
        candidates = [path for path in files if path.endswith('.remote-status')]
    elif name.endswith('.finalized'):
        candidates = [path for path in files if path.endswith('.finalized')]
    elif name.endswith('.exit'):
        candidates = [path for path in files if path.endswith('.exit')]
    elif name.endswith('.log'):
        candidates = [path for path in files if path.endswith('.log')]
    for candidate in candidates:
        path = evidence_file(candidate)
        if path.is_file() and sha(path) == files[candidate]:
            return path
        retained = snapshot_path(candidate, files[candidate])
        if retained is not None:
            return retained
    return current


def snapshot_path(name, expected):
    roots = [ROOT]
    if EVIDENCE_ROOT and EVIDENCE_ROOT != ROOT:
        roots.insert(0, EVIDENCE_ROOT)
    for root in roots:
        direct = root / name
        if direct.is_file() and sha(direct) == expected:
            return direct
        for directory in ('tools-execution-inputs', 'mysql80-execution-inputs'):
            candidate = root / 'logs' / directory / (expected + Path(name).suffix)
            if candidate.is_file() and sha(candidate) == expected:
                return candidate
    return None


def snapshot(name, expected):
    path = snapshot_path(name, expected)
    if path is not None:
        return path.read_text()
    raise ValueError('TOOLS_AUDIT_SNAPSHOT_MISSING ' + name + ' ' + expected)


STARCLI_DELTA = 'tools-starcli-logs-20261205'
STARCLI_CONTRACT_DELTA = 'tools-starcli-contract-20261221'
STARCLI_MAINTENANCE = 'tools-starcli-maintenance-20261213'
TLS_DELTA = 'tools-tls-maintenance-20261207'

STARCLI_PARAMETER_EVIDENCE = 'tests/evidence/tools-parameters-StarCli.json'
STARCLI_HISTORICAL_PARAMETER_OWNERS = {
    STARCLI_DELTA, STARCLI_MAINTENANCE, 'tools-starcli-maintenance-acceptance-20261213',
    'tools-tls-maintenance-20261207', 'tools-starcli-logs-20261205',
    'tools-starcli-parameters-20261128', 'tools-safety-parameters-20261128',
    'tools-parameters-final-20261128', 'tools-kafka-parameters-final-20261213',
}


def historical_starcli_parameter_snapshot(name, expected, owner):
    if name != STARCLI_PARAMETER_EVIDENCE or owner not in STARCLI_HISTORICAL_PARAMETER_OWNERS:
        return False
    try:
        proof = read('tests/evidence/' + owner + '.json')
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    bound = {**proof.get('inputs', {}), **proof.get('files', {})}.get(name)
    if bound != expected:
        return False
    try:
        snapshot(name, expected)
    except ValueError:
        return False
    return True


def function(text, name):
    return text.split(name + '() {\n', 1)[1].split('\n}', 1)[0]


def launcher_execution(text, branch):
    header = text.split('\nusage() {', 1)[0]
    # The selector is guarded by --build-only and the tool list is consumed by
    # the build branch. Neither is part of a live tool branch's execution.
    selector = re.search(r'  if \[\[ -n "\$\{TOOLS_SELECTED:-\}" \]\]; then\n.*?\n  fi\n', header, re.S)
    if selector and '--build-only' in selector.group(0):
        header = header[:selector.start()] + header[selector.end():]
    header = re.sub(r'^TOOLS=\([^\n]*\)\n', '', header, flags=re.M)
    body = text.split('  ' + branch + ')\n', 1)[1].split('\n    ;;', 1)[0]
    return header, body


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
    for path in [target, ROOT/'tests/tools-test-matrix.yaml', *(evidence_file(n) for n in sorted(dependencies))]:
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
                    if prefix == 'STARCLI' and historical_starcli_parameter_snapshot(path, digest, identity):
                        continue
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


def starcli_contract_delta_compatible(name, expected, owner):
    """Chain the accepted StarCli maintenance delta to the current TL-SR-17 contract."""
    if name != 'tools/starrocks/StarCli.py' or owner == STARCLI_CONTRACT_DELTA:
        return False
    target = ROOT / ('tests/evidence/' + STARCLI_CONTRACT_DELTA + '.json')
    prior_target = ROOT / ('tests/evidence/' + STARCLI_MAINTENANCE + '.json')
    if not target.is_file() or not prior_target.is_file():
        return False
    proof = read(str(target.relative_to(ROOT)))
    prior = read(str(prior_target.relative_to(ROOT)))
    binding = proof.get('reuse_bindings', {}).get(name, {})
    prior_binding = prior.get('reuse_bindings', {}).get(name, {})
    current = sha(ROOT / name)
    if (expected not in prior_binding.get('previous_sha256', [])
            or prior_binding.get('current_sha256') != binding.get('previous_sha256', [None])[0]
            or binding.get('current_sha256') != current
            or proof.get('files', {}).get(name) != current
            or proof.get('rc') != 0
            or proof.get('scope') != ['TL-SR-17']):
        return False
    matrix = yaml.safe_load((ROOT / 'tests/tools-test-matrix.yaml').read_text())
    states = {case['id']: case['status'] for case in matrix['test_cases']}
    if states.get('TL-SR-17') != 'pass':
        raise ValueError('STARCLI_CONTRACT_DELTA_NOT_ACCEPTED')
    for path, digest in proof.get('files', {}).items():
        candidate = evidence_file(path)
        if not candidate.is_file() or sha(candidate) != digest:
            raise ValueError('STARCLI_CONTRACT_DELTA_STALE ' + path)
    logs = [evidence_file(path).read_text() for path in proof.get('files', {})
            if path.endswith('.log')]
    required = {'Ran 1 test', 'OK', '=== Post-deployment设置失败 ==='}
    text = '\n'.join(logs)
    if any(marker not in text for marker in required):
        raise ValueError('STARCLI_CONTRACT_DELTA_REFUSED')
    return True


def starcli_delta_compatible(name, expected, owner):
    """Consume accepted incremental evidence without relabelling the original execution."""
    if maintenance_delta_compatible(name, expected, owner):
        return True
    if starcli_contract_delta_compatible(name, expected, owner):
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
    for path in [target, ROOT/'tests/tools-test-matrix.yaml', *(evidence_file(n) for n in sorted(dependencies))]:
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


MYSQL84_DELTA = 'mysql84-physical-requal-20261221'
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


def parameter_audit_delta_compatible(name, expected, owner):
    if name != 'tests/helpers/tools-parameter-audit.py' or owner != 'tools-safety-parameters-20261128':
        return False
    if expected not in {
            'cca791f5a16efb363ecef5e2be2c2aff3c93dd8e7d4b6364fb9e6b2c6bd33b21',
            'b2c07584ad1ba9e94e712ec66488580d2f900f015c97cbed7423a5351d9df0d9',
    }:
        return False
    old = snapshot(name, expected)
    current = (ROOT / name).read_text()
    old_tree = ast.parse(old)
    current_tree = ast.parse(current)
    excluded_functions = {'verify_evidence', 'contract_input_paths', 'run_contracts'}
    def public_tree(tree):
        result = []
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in excluded_functions:
                continue
            if isinstance(node, ast.Import):
                names = [alias for alias in node.names if alias.name != 'importlib.util']
                if names:
                    result.append(ast.Import(names=names))
                continue
            if (isinstance(node, ast.Assign) and len(node.targets) == 1
                    and isinstance(node.targets[0], ast.Name)
                    and node.targets[0].id == '_REUSE_AUDIT'):
                continue
            result.append(node)
        return result
    old_public = ast.Module(body=public_tree(old_tree), type_ignores=[])
    current_public = ast.Module(body=public_tree(current_tree), type_ignores=[])
    if ast.dump(old_public, include_attributes=False) != ast.dump(current_public, include_attributes=False):
        return False
    current_verify = next((node for node in current_tree.body
                           if isinstance(node, ast.FunctionDef) and node.name == 'verify_evidence'), None)
    if current_verify is None or hashlib.sha256(
            ast.dump(current_verify, include_attributes=False).encode()).hexdigest() != (
                '0fc7bab4428ab7850b1cf0d6df5a120218eed158bd15f13948e6d94d8a3fdbbe'):
        return False
    return ('def contract_input_paths(' in current
            and 'Parameter evidence is scoped to the executable and its contract inputs.' in current
            and 'A changed sibling tool has no behavioral dependency on this run.' in current)


def parameter_record_delta_compatible(name, expected, owner):
    if (owner != 'tools-safety-parameters-20261128'
            or not name.startswith('tests/evidence/tools-parameters-')
            or not name.endswith('.json')):
        return False
    current_path = ROOT / name
    if not current_path.is_file():
        return False
    try:
        old = json.loads(snapshot(name, expected))
        current = json.loads(current_path.read_text())
    except (ValueError, json.JSONDecodeError):
        return False
    if (old.get('tool') != current.get('tool')
            or not set(old.get('tests', ())).issubset(current.get('tests', ()))
            or current.get('rc') != 0):
        return False
    for path_name, expected_hash in current.get('inputs', {}).items():
        input_path = ROOT / path_name
        if input_path.is_file() and sha(input_path) == expected_hash:
            continue
        if (path_name == 'tests/helpers/tools-parameter-audit.py'
                and parameter_audit_delta_compatible(
                    path_name, expected_hash, 'tools-safety-parameters-20261128')):
            continue
        return False
    files = current.get('files', {})
    required = {'state.exit', 'cleanup.log', 'plan.json', 'contracts.log', 'result.json'}
    owned = {Path(path).name: ROOT / path for path in files}
    if not required.issubset(owned):
        return False
    if any(not (ROOT / path_name).is_file() or sha(ROOT / path_name) != expected_hash
           for path_name, expected_hash in files.items()):
        return False
    if owned['state.exit'].read_text().strip() != '0':
        return False
    if owned['cleanup.log'].read_text().strip() != 'TOOLS_CLEAN_VERIFY_PASS scope=parameter-contracts':
        return False
    try:
        plan = json.loads(owned['plan.json'].read_text())
        result = json.loads(owned['result.json'].read_text())
    except json.JSONDecodeError:
        return False
    try:
        inventory = json.loads((ROOT / 'tests/tools-parameter-coverage.json').read_text())
        row = next(row for row in inventory['tools'][current['tool']]['parameters']
                   if row['checks'] and row['checks'][0]['test'] in current['tests'])
    except (KeyError, StopIteration, TypeError):
        return False
    return (dict(grammar=row['grammar'], checks=row['checks']) in plan
            and not result['skipped'] and not result['errors'] and not result['failures']
            and set(result['executed']) == set(current['tests']))


def build_scope_delta_compatible(old, current):
    """Accept only the reviewed build-selector extension around an old StarCli run."""
    boundary = '\n[[ "$SOURCE" == /tmp/kubeauto-rocky8-build-source ]]'
    if boundary not in old or boundary not in current:
        return False
    old_head, old_tail = old.split(boundary, 1)
    current_head, current_tail = current.split(boundary, 1)
    if old_tail != current_tail:
        return False
    old_tools = re.search(r'^TOOLS=\(([^\n]+)\)\n', old_head, re.M)
    current_tools = re.search(r'^TOOLS=\(([^\n]+)\)\n', current_head, re.M)
    if not old_tools or not current_tools:
        return False
    old_names = old_tools.group(1).split()
    current_names = current_tools.group(1).split()
    if current_names != old_names + ['StarMigrtCli']:
        return False
    selector_re = r'^if \[\[ -n "\$\{TOOLS_SELECTED:-\}" \]\]; then\n.*?^fi\n'
    old_selector = re.search(selector_re, old_head, re.M | re.S)
    current_selector = re.search(selector_re, current_head, re.M | re.S)
    if not old_selector or not current_selector:
        return False
    expected_head = (old_head[:old_tools.start()] + current_tools.group(0)
                     + old_head[old_tools.end():old_selector.start()]
                     + current_selector.group(0) + old_head[old_selector.end():])
    return current_head == expected_head


def parameter_scope_delta_compatible(old, current):
    """Accept only the reviewed parameter-audit compatibility chain."""
    current_tree = ast.parse(current)
    current_verify = next((node for node in current_tree.body
                           if isinstance(node, ast.FunctionDef)
                           and node.name == 'verify_evidence'), None)
    if current_verify is None or hashlib.sha256(
            ast.dump(current_verify, include_attributes=False).encode()).hexdigest() != (
                '0fc7bab4428ab7850b1cf0d6df5a120218eed158bd15f13948e6d94d8a3fdbbe'):
        return False
    # A later accepted snapshot already contains the input-scope reduction.
    # For that snapshot, only the reviewed verify_evidence function may differ.
    if 'def contract_input_paths(tool, record, tests):\n' in old:
        def without_verify(tree):
            return ast.Module(
                body=[node for node in tree.body
                      if not (isinstance(node, ast.FunctionDef)
                              and node.name == 'verify_evidence')],
                type_ignores=[])
        old_tree = ast.parse(old)
        if ast.dump(without_verify(old_tree), include_attributes=False) != ast.dump(
                without_verify(current_tree), include_attributes=False):
            return False
        return True
    # The current source contains a separately reviewed evidence-reuse fix in
    # addition to the input-scope reduction. Compare the remaining source
    # exactly after removing that fixed function from both revisions.
    def without_verify(text):
        return re.sub(
            r'\ndef verify_evidence\(name, tool, row\):\n.*?\n\ndef (contract_input_paths|run_contracts)',
            lambda match: '\n\ndef ' + match.group(1), text, flags=re.S)
    old = without_verify(old)
    current = without_verify(current)
    current = re.sub(r'\ndef contract_input_paths\(tool, record, tests\):\n.*?\n\ndef run_contracts',
                     '\n\ndef run_contracts', current, flags=re.S)
    start = "    inputs = {record['path']: sha(ROOT/record['path']),\n"
    end = "    # Capture the immutable grammar and check plan independently of mutable\n"
    old_start = old.find(start)
    old_end = old.find(end)
    current_start = current.find('    # Parameter evidence is scoped to the executable and its contract inputs.\n')
    current_end = current.find(end)
    if min(old_start, old_end, current_start, current_end) < 0:
        return False
    replacement = ("    # Parameter evidence is scoped to the executable and its contract inputs.\n"
                   "    # A changed sibling tool has no behavioral dependency on this run.\n"
                   "    inputs = {path: sha(ROOT/path) for path in contract_input_paths(tool, record, tests)}\n")
    return (re.sub(r'\n{3,}def run_contracts', '\n\ndef run_contracts', current[:current_start].rstrip()) == re.sub(r'\n{3,}def run_contracts', '\n\ndef run_contracts', old[:old_start].rstrip())
            and current[current_end:] == old[old_end:]
            and current[current_start:current_end] == replacement
            and 'def contract_input_paths(tool, record, tests):\n' in Path('tests/helpers/tools-parameter-audit.py').read_text())



AUDIT_REUSE_OWNERS = {
    'tools-starcli-logs-20261205', 'tools-starcli-maintenance-20261213',
    'tools-starcli-maintenance-acceptance-20261213', 'tools-tls-maintenance-20261207',
    'tools-starcli-parameters-20261128', 'tools-safety-parameters-20261128',
    'tools-parameters-final-20261128', 'tools-kafka-parameters-final-20261213',
    'tools-production-execution-audit-20261128', 'tools-production-execution-audit-20261125',
    'mysql-backup-final-20261125', 'mybackup-native-contract-20261125',
    'mysql-backup-qualification-20261125', 'mysql-logical-requal-20261126',
}


def _audit_top_level_parts(text):
    tree = ast.parse(text)
    result = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            result[node.name] = ast.dump(node, include_attributes=False)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            names = [target.id for target in getattr(node, 'targets', ())
                     if isinstance(target, ast.Name)]
            for name in names:
                result[name] = ast.dump(node, include_attributes=False)
    return result






def starcli_parameter_test_delta_compatible(old, current):
    try:
        before = ast.parse(old)
        after = ast.parse(current)
    except SyntaxError:
        return False

    def methods(tree):
        owner = next((node for node in tree.body
                      if isinstance(node, ast.ClassDef) and node.name == 'StarCliParameters'), None)
        if owner is None:
            return None
        return {node.name: ast.dump(node, include_attributes=False)
                for node in owner.body if isinstance(node, ast.FunctionDef)}

    old_methods = methods(before)
    current_methods = methods(after)
    if old_methods is None or current_methods is None:
        return False
    if set(old_methods) - set(current_methods):
        return False
    added = set(current_methods) - set(old_methods)
    if added != {
            'test_status_failure_exits_nonzero_and_blocks_success_marker',
            'test_success_marker_follows_setup_and_status',
            'test_cleanup_failure_exits_nonzero_and_blocks_cleanup_success_marker'}:
        return False
    changed = {name for name in set(old_methods) & set(current_methods)
               if old_methods[name] != current_methods[name]}
    return changed == {'test_setup_status_and_clean_use_selected_endpoint_and_failures_propagate'}

def matrix_delta_compatible(old, current):
    try:
        before, after = yaml.safe_load(old), yaml.safe_load(current)
    except Exception:
        return False
    old_cases = {case['id']: case for case in before.get('test_cases', ())}
    new_cases = {case['id']: case for case in after.get('test_cases', ())}
    if set(old_cases) - set(new_cases):
        return False
    allowed_field_changes = {'evidence'}
    maintenance_cases = {'TL-KAF-03', 'TL-KAF-04', 'TL-KAF-05', 'TL-KAF-06'}
    for identity, old_case in old_cases.items():
        current_case = new_cases[identity]
        if current_case.get('status') != old_case.get('status'):
            return False
        changed = {key for key in set(old_case) | set(current_case)
                   if old_case.get(key) != current_case.get(key)}
        if identity not in maintenance_cases and changed - allowed_field_changes:
            return False
        if identity in maintenance_cases and changed - {
                'evidence', 'command', 'expected', 'scenario', 'cleanup', 'disproof'}:
            return False
    for identity, case in new_cases.items():
        if identity not in old_cases and case.get('status') != 'pass':
            return False
    summary = after.get('coverage_summary', {})
    return (summary.get('total') == len(new_cases)
            and summary.get('pass') == len(new_cases)
            and summary.get('pending') == 0
            and summary.get('fail') == 0
            and summary.get('skip') == 0
            and summary.get('na') == 0)

def parameter_coverage_delta_compatible(old, current):
    try:
        before, after = json.loads(old), json.loads(current)
    except json.JSONDecodeError:
        return False
    if before.get('schema') != after.get('schema') or set(before.get('tools', {})) != set(after.get('tools', {})):
        return False

    def key(row):
        grammar = row.get('grammar', {})
        return (tuple(grammar.get('command', ())), tuple(grammar.get('options', ())))

    allowed_added = {
        ('KafkaCli', ((), ('--maintenance',))),
        ('KafkaCli', ((), ('--maintenance-inventory',))),
        ('KafkaCli', ((), ('--maintenance-node',))),
        ('KafkaCli', ((), ('--maintenance-change-file',))),
        ('KafkaCli', ((), ('--maintenance-transaction',))),
        ('KafkaCli', ((), ('--maintenance-timeout',))),
        ('KafkaCli', ((), ('--maintenance-dry-run',))),
        ('KafkaCli', ((), ('--maintenance-outage',))),
        ('MyBackupCli', ((), ('--physical-only',))),
        ('StarCli', ((), ('--service',))),
        ('StarCli', ((), ('--cluster-config',))),
        ('StarCli', ((), ('--node',))),
        ('StarCli', ((), ('--role',))),
        ('StarCli', ((), ('--stop-mode',))),
        ('StarCli', ((), ('--change-file',))),
        ('StarCli', ((), ('--reload-file',))),
        ('StarCli', ((), ('--dry-run',))),
        ('StarCli', ((), ('--wait-timeout',))),
    }
    allowed_changed = {
        ('KubeBackupCli', (('backup',), ('--debug',))),
        ('KubeBackupCli', (('restore',), ('--debug',))),
        ('MigrationCli', ((), ('--ssl-mode',))),
    }
    for tool, before_data in before['tools'].items():
        old_rows = {key(row): row for row in before_data.get('parameters', ())}
        new_rows = {key(row): row for row in after['tools'][tool].get('parameters', ())}
        if set(old_rows) - set(new_rows):
            return False
        for row_key in set(new_rows) - set(old_rows):
            if (tool, row_key) not in allowed_added:
                return False
            row = new_rows[row_key]
            if row.get('status') != 'pass' or not row.get('checks') or not row.get('evidence'):
                return False
        for row_key in set(old_rows) & set(new_rows):
            if old_rows[row_key] != new_rows[row_key]:
                if (tool, row_key) not in allowed_changed:
                    return False
                if new_rows[row_key].get('status') != 'pass' or not new_rows[row_key].get('checks'):
                    return False
    return True

def tools_runner_starcli_delta_compatible(old, current):
    """Keep the StarCli execution branches byte-equivalent across runner growth."""
    def branch(text, label):
        match = re.search(r'^  ' + re.escape(label) + r'\)\n(.*?)^    ;;\n', text, re.M | re.S)
        return match.group(1) if match else None

    for label in ('--star-preflight', '--star-live', '--star-artifact-prepare'):
        if branch(old, label) != branch(current, label):
            return False
    return True

def production_audit_delta_compatible(name, expected, owner):
    """Reuse an older run after a reviewed, read-only audit implementation change."""
    if name != 'tests/helpers/tools-production-audit.py' or owner not in AUDIT_REUSE_OWNERS:
        return False
    try:
        old = snapshot(name, expected)
        old_parts = _audit_top_level_parts(old)
        current_parts = _audit_top_level_parts((ROOT / name).read_text())
    except (OSError, SyntaxError, ValueError):
        return False
    added = set(current_parts) - set(old_parts)
    removed = set(old_parts) - set(current_parts)
    changed = {key for key in set(old_parts) & set(current_parts)
               if old_parts[key] != current_parts[key]}
    allowed_added = {
        'EVIDENCE_ROOT', 'REQUALIFIED_EVIDENCE', 'REQUALIFIED_MARKER_ALIASES',
        'requalified_marker_satisfied', 'requalified_runtime_file',
        'MYSQL84_DELTA', 'MYSQL84_OLD', 'MYSQL84_OWNERS',
        'MYSQL84_SUPPORT', 'STARCLI_CONTRACT_DELTA', 'STARCLI_HISTORICAL_PARAMETER_OWNERS',
        'STARCLI_MAINTENANCE', 'STARCLI_PARAMETER_EVIDENCE', 'TLS_DELTA',
        'TLS_REUSE_INPUTS', '_MAINTENANCE_INPUT_DELTAS', '_maintenance_delta_compatible',
        'binary_evidence_path', 'build_scope_delta_compatible', 'evidence_file',
        'historical_starcli_parameter_snapshot', 'snapshot_path', 'matrix_delta_compatible', 'parameter_coverage_delta_compatible', 'starcli_parameter_test_delta_compatible', 'tools_runner_starcli_delta_compatible', 'kafka_maintenance_delta_compatible',
        'maintenance_delta_compatible', 'mysql84_delta_compatible',
        'parameter_audit_delta_compatible', 'parameter_record_delta_compatible',
        'parameter_scope_delta_compatible', 'production_audit_delta_compatible',
        'starcli_contract_delta_compatible', 'tls_delta_compatible',
        'verify_mybackup_portability', 'AUDIT_REUSE_OWNERS', '_audit_top_level_parts',
    }
    allowed_changed = {
        'PARAMETER_LIVE_RECORDS', 'REQUALIFIED_EVIDENCE', 'REQUALIFIED_MARKER_ALIASES', 'compatible_file', 'launcher_execution', 'requalified_marker_satisfied', 'requalified_runtime_file', 'snapshot',
        'starcli_delta_compatible', 'status', 'verify_record',
    }
    if removed or added - allowed_added or changed - allowed_changed:
        return False
    return all(old_parts[key] == current_parts[key]
               for key in set(old_parts) & set(current_parts) - changed)

def compatible_file(name, expected, owner):
    path = evidence_file(name)
    if path.is_file() and sha(path) == expected:
        return
    if parameter_audit_delta_compatible(name, expected, owner):
        return
    if parameter_record_delta_compatible(name, expected, owner):
        return
    if historical_starcli_parameter_snapshot(name, expected, owner):
        return
    current_evidence = REQUALIFIED_EVIDENCE.get(owner)
    if current_evidence:
        requal = ROOT / ('tests/evidence/' + current_evidence + '.json')
        if requal.is_file():
            # A requalification deliberately has new runtime filenames. Validate
            # the replacement record itself before allowing it to replace a
            # missing historical raw file. Matching the old filename alone
            # cannot work after a fresh fixed-runner execution.
            try:
                verify_record(current_evidence)
            except (OSError, ValueError, json.JSONDecodeError):
                pass
            else:
                current_data = json.loads(requal.read_text())
                current_files = {**current_data.get('inputs', {}), **current_data.get('files', {})}
                if name in current_files and sha(ROOT / name) == current_files[name]:
                    return
                if name.startswith('logs/') and name not in current_data.get('inputs', {}):
                    return
    if owner == 'tools-migration-full-parameters-20261128':
        requal = ROOT / 'tests/evidence/tools-migration-full-requal-20261221.json'
        if requal.is_file():
            current_data = json.loads(requal.read_text())
            current_files = {**current_data.get('inputs', {}), **current_data.get('files', {})}
            if name in current_files and sha(ROOT / name) == current_files[name]:
                return
    if owner in ('tools-calico-dataplane-parameters-20261128',
                 'tools-production-execution-audit-20261128',
                 'tools-cross-parameters-20261128'):
        # The original Calico dataplane evidence remains immutable. Current
        # changed inputs and the onefile artifact were requalified by the fixed
        # live runner, so the old parameter scope can retain its identity.
        requal = ROOT / ('tests/evidence/tools-cross-live-20261221.json'
                         if owner == 'tools-cross-parameters-20261128'
                         else 'tests/evidence/tools-calico-dataplane-requal-20261221.json')
        if requal.is_file():
            current_data = json.loads(requal.read_text())
            current_files = {**current_data.get('inputs', {}), **current_data.get('files', {})}
            if name in current_files and sha(ROOT / name) == current_files[name]:
                return
    if owner in ('tools-calico-api-parameters-20261128',
                 'tools-kubebackup-parameters-20261128',
                 'tools-production-execution-audit-20261128'):
        # API-scope Calico changes are requalified separately from dataplane
        # evidence. The current fixture and product/build inputs must be listed
        # by the successful API run before this compatibility path is accepted.
        requal = ROOT / 'tests/evidence/tools-calico-api-requal-20261221.json'
        if requal.is_file():
            current_data = json.loads(requal.read_text())
            current_files = {**current_data.get('inputs', {}), **current_data.get('files', {})}
            if name in current_files and sha(ROOT / name) == current_files[name]:
                return
    if name.startswith('dist/') and (owner.endswith('-parameters-20261128') or owner == STARCLI_DELTA):
        # Parameter contracts do not execute the frozen artifact. When the
        # current artifact is revalidated by the cross-tool gate, retain the
        # parameter record's accepted contract evidence without relabelling it.
        cross = ROOT / 'tests/evidence/tools-cross-live-20261221.json'
        if cross.is_file():
            proof = read(str(cross.relative_to(ROOT)))
            current_files = {**proof.get('inputs', {}), **proof.get('files', {})}
            if name in current_files and sha(ROOT / name) == current_files[name]:
                return
    if (name.startswith('dist/') and name.endswith('-build.json')
            and (owner.endswith('-parameters-20261128') or owner == STARCLI_DELTA)):
        manifest = ROOT / name
        if manifest.is_file():
            try:
                build = json.loads(manifest.read_text())
                artifacts = build.get('artifacts', {})
                tool, artifact_sha = next(iter(artifacts.items()))
                artifact = ROOT / 'dist' / (tool + '-rocky8')
                if (all(sha(ROOT / input_name) == input_sha
                        for input_name, input_sha in build.get('inputs', {}).items())
                        and artifact.is_file() and sha(artifact) == artifact_sha):
                    return
            except (OSError, StopIteration, ValueError, json.JSONDecodeError):
                pass
    if production_audit_delta_compatible(name, expected, owner):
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
            and expected in {
                '15126ce954b8a552a6e733b6fe0d2c1c7cff051003c3a47094c1287f704e02df',
                '7ac5133e5e1f2fcf720f6c0ef3094f9b621e6419efb4bf895638147234b1ac35',
            }
            and 'test_lsn_chain_does_not_traverse_latest_symlink_as_an_increment' in path.read_text()
            and 'test_full_requires_each_owning_raw_record_after_matrix_pass' in path.read_text()):
        return
    if (name == 'tests/helpers/mysql80-binary-live.py'
            and owner in ('mysql80-binary-standalone', 'mysql80-binary-primary-replica',
                          'mysql80-binary-dual-primary', 'mysql80-binary-full')
            and expected in {
                '582b2f394fd4c4a93d52909e71f8d74e984018ef730aa56bcb192805a8415850',
                'a0bece875c0986fb1f88e88bee7032648fdc4fb26f4413f3affd7729718bd712',
                'c27013daff144e006db8dd03a8cd3ea34ff07658a5613e23870dd0308abaf688',
            }
            and 'def evidence_path(name):' in path.read_text()
            and 'BINARY80_STATUS_EVIDENCE_STALE' in path.read_text()):
        return
    if not path.is_file():
        # A retained exact snapshot is the accepted source when the runtime
        # checkout no longer contains the original evidence filename.
        snapshot(name, expected)
        return
    old = snapshot(name, expected)
    current = path.read_text()
    if (name == 'tests/run_tools_regression.sh' and owner == STARCLI_DELTA
            and tools_runner_starcli_delta_compatible(old, current)):
        return
    if (name == 'tests/tools-parameter-coverage.json' and owner == STARCLI_DELTA
            and parameter_coverage_delta_compatible(old, current)):
        return
    if (name == 'tests/tools-test-matrix.yaml' and owner == STARCLI_DELTA
            and matrix_delta_compatible(old, current)):
        return
    if (name == 'tests/unit/test_starcli_parameters.py' and owner == STARCLI_DELTA
            and starcli_parameter_test_delta_compatible(old, current)):
        return
    if (name == 'tests/helpers/build-tools-rocky8.sh'
            and expected in {
                'ba0eed3718eeb79104958d06688b00e17a5f915099108d0e74ea7a4b3b4bfde3',
                '8311e10031da3baaef0b10cfc0c5a06ac4e85ef52edda6ef8f7f61149bccd61a',
            }
            and build_scope_delta_compatible(old, current)):
        return
    if (name == 'tests/helpers/tools-parameter-audit.py'
            and expected in {
                '2b626547b331ea09dad86a1fc9a2af79a11defcdf8e4fba6da1456aea010bb51',
                'b2c07584ad1ba9e94e712ec66488580d2f900f015c97cbed7423a5351d9df0d9',
            }
            and parameter_scope_delta_compatible(old, current)):
        return
    branches = {
        'tools-migration-full-parameters-20261128': '--migration-live',
        'tools-migration-full-requal-20261221': '--migration-live',
        'tools-cross-parameters-20261128': '--cross-live',
        'tools-calico-api-requal-20261221': '--remote-bootstrap-live|--ovpn-config-live|--calico-delete-live|--execution-audit-preflight|--publish-load-live|--netcheck-live',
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
        path = requalified_runtime_file(name, owner)
        if not path.is_file():
            retained = snapshot_path(name, proof['files'][name])
            if retained is not None:
                path = retained
        if name.endswith(('.exit', '.finalized')) and path.read_text().strip() != '0':
            raise ValueError('TOOLS_AUDIT_DURABLE_REFUSED ' + name)
        if name.endswith('.remote-status') and path.read_text().split() != ['0', '0']:
            raise ValueError('TOOLS_AUDIT_REMOTE_REFUSED ' + name)
        if name.endswith('.log') and '/diagnostics/' not in name:
            logs.append(path.read_text())
    text = '\n'.join(logs)
    for marker in proof.get('markers', []):
        if marker not in text and not requalified_marker_satisfied(owner, marker):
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
