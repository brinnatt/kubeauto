#!/usr/bin/env python3
"""Gateway matrix admission and evidence; never changes existing GA evidence."""
import argparse
from collections import Counter
import hashlib
import json
import os
import re
import fcntl
import subprocess
from datetime import datetime, timezone
from pathlib import Path
import sys

import yaml

def receipts():
    try:
        from tests.helpers import ga_receipt
    except ModuleNotFoundError:
        import ga_receipt
    return ga_receipt


ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / 'tests/gateway-test-matrix.yaml'
MODULES = ('static', 'disabled', 'validation', 'artifacts', 'install', 'routing', 'tls',
           'isolation', 'protocols', 'ha', 'lifecycle', 'observability', 'load',
           'coexistence', 'documentation', 'full')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def durable(log):
    """Acceptance requires the supervisor's terminal fence as well as its log."""
    result = {}
    for suffix in ('exit', 'finalized'):
        path = log.parent / ('state.' + suffix)
        if path.read_text().strip() != '0':
            raise ValueError('durable gate did not finish successfully: ' + str(path))
        result[str(path.resolve())] = digest(path)
    return result


def inputs(module):
    if module == 'documentation':
        paths = list((ROOT / 'docs/networking/gateway').glob('*.md'))
        paths += [ROOT / 'tests/evidence/gateway-sources.json', ROOT / 'tests/evidence/gateway-documentation-review.json']
    elif module == 'artifacts':
        paths = [ROOT / 'roles/cluster-addon/files/gateway/sources.json', ROOT / 'tests/evidence/gateway-images.json']
    else:
        paths = [ROOT / p for p in ('roles/cluster-addon/files/gateway.py', 'conf/config.yml',
                 'roles/cluster-addon/tasks/envoy-gateway.yml', 'roles/cluster-addon/tasks/traefik.yml',
                 'roles/cluster-addon/tasks/main.yml', 'common/constants.py', 'service/cluster/manager.py')]
        paths += [ROOT / 'controller/cluster/cli.py', ROOT / 'service/cluster/registry.py']
        paths += list((ROOT / 'roles/cluster-addon/files/gateway').iterdir())
        if module not in ('static', 'disabled', 'validation'):
            paths += [ROOT / 'tests/helpers/gateway-live.py', ROOT / 'tests/fixtures/gateway/server.js']
        else:
            paths += [ROOT / 'tests/unit/test_gateway_delivery.py', ROOT / 'tests/helpers/gateway-live.py',
                      ROOT / 'tests/fixtures/gateway/server.js']
    paths += [ROOT / 'tests/helpers/gateway-runner.py', ROOT / 'tests/helpers/gateway-evidence.py',
              ROOT / 'tests/helpers/gateway-coordinator.sh', ROOT / 'tests/run_gateway_regression.sh']
    return {str(p.relative_to(ROOT)): digest(p) for p in sorted(paths) if p.is_file()}


def compatible_inputs(recorded, current):
    """Reuse exact accepted inputs after qualified release/checker-only changes."""
    if recorded == current:
        return True
    path = ROOT / 'tests/evidence/gateway-release-applicability.json'
    try:
        proof = json.loads(path.read_text())
        maintenance = proof.get('gate_maintenance')
        if maintenance:
            helpers = {'tests/helpers/gateway-evidence.py', 'tests/helpers/gateway-runner.py'}
            if set(maintenance['before']) != helpers or set(maintenance['after']) != helpers:
                return False
            baseline = Path(maintenance['baseline_root'])
            for name in helpers:
                if (current.get(name) != maintenance['after'][name] or
                        digest(baseline / name) != maintenance['before'][name]):
                    return False
            check = maintenance['contracts']
            if (check['rc'] != 0 or digest(Path(check['path'])) != check['sha256'] or
                    'GATEWAY_EVIDENCE_CONTRACTS_PASS' not in Path(check['path']).read_text() or
                    digest(ROOT / check['test']) != check['test_sha256']):
                return False
            current = {**current, **maintenance['before']}
            if recorded == current:
                return True
        changes = {name for name in recorded.keys() | current.keys()
                   if recorded.get(name) != current.get(name)}
        allowed = {'common/constants.py', 'tests/helpers/gateway-evidence.py'}
        if not changes <= allowed or proof['kind'] != 'product-version-only':
            return False
        for name in changes:
            if (recorded.get(name) != proof['before'][name] or
                    current.get(name) != proof['after'][name]):
                return False
        baseline = Path(proof['baseline_constants'])
        if digest(baseline) != proof['before']['common/constants.py']:
            return False
        before = baseline.read_bytes()
        old = ('default="' + proof['from_version'] + '"').encode()
        new = ('default="' + proof['to_version'] + '"').encode()
        if before.count(old) != 1 or before.replace(old, new) != (ROOT / 'common/constants.py').read_bytes():
            return False
        check = proof['contracts']
        log = Path(check['path'])
        return (digest(log) == check['sha256'] and check['rc'] == 0 and
                'RELEASE_APPLICABILITY_CONTRACTS_PASS' in log.read_text())
    except (KeyError, OSError, ValueError):
        return False


def documentation_check():
    """Resolve the review's document references for both status and execution."""
    try:
        review = json.loads((ROOT / 'tests/evidence/gateway-documentation-review.json').read_text())
        if (review.get('status') != 'author_review_pass' or review.get('open_defects') != [] or
                review.get('reader_paths') != {'novice': 'pass', 'experienced': 'pass'}):
            raise ValueError('documentation review incomplete or has open defects')
        required = {'README.md', 'docs/technology-stack-index.md'}
        required.update(str(p.relative_to(ROOT)) for p in (ROOT / 'docs/networking/gateway').glob('*.md'))
        missing = required - review['documents'].keys()
        if missing:
            raise ValueError('missing reviewed documents: ' + ', '.join(sorted(missing)))
        for path, sha in review['documents'].items():
            if digest(ROOT / path) != sha:
                raise ValueError('reviewed document changed: ' + path)
        sources = json.loads((ROOT / 'tests/evidence/gateway-sources.json').read_text())
        if (not sources.get('directories') or sources.get('open_gaps') != [] or
                any(x['state'] not in ('digested', 'excluded') for x in sources['directories'])):
            raise ValueError('official directory research incomplete')
    except (KeyError, OSError, ValueError) as exc:
        raise ValueError('GW-15: ' + str(exc)) from exc


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
    return hashlib.sha256(raw).hexdigest()


def scenario(case):
    return {key: value for key, value in case.items() if key not in ('status', 'evidence')}


HISTORY_SHA256 = '9a961743ea9ac6efbef74837a454ebdaf7caf3c7c91352edc6f05058f5a8f370'
HISTORY_SOURCE_COMMIT = 'e634f2128249ba09ebf9a7abb64f8facf70b3910'
QUALIFIED_CHECKER_SHA256 = 'f048875bac82b59ccae821ddb17b24d8f1f82f6804437b63da728623e9a21a4c'


def accepted_history(case, raw, current):
    # Exact rows qualified once with the previous checker, including its release
    # applicability checks. The runner, fixtures and all product inputs stay pinned.
    path = ROOT / 'tests/evidence/ga-history-gateway.json'
    if not path.is_file():
        return False
    if digest(path) != HISTORY_SHA256:
        raise ValueError('changed gateway migration record')
    history = json.loads(path.read_bytes())
    if history.get('source_commit') != HISTORY_SOURCE_COMMIT or history.get('source_checker_sha256') != QUALIFIED_CHECKER_SHA256:
        raise ValueError('invalid gateway history anchor')
    projection = current.copy()
    projection.pop('tests/helpers/gateway-evidence.py', None)
    return history['cases'].get(case['id']) == {
        'row_sha256': fingerprint(case), 'record_sha256': hashlib.sha256(raw).hexdigest(),
        'inputs_sha256': fingerprint(projection)}


def verify_run(case, proof):
    log = Path(proof['log'])
    data = log.read_bytes()
    if hashlib.sha256(data).hexdigest() != proof['log_sha256']:
        raise ValueError(case['id'] + ': raw log changed')
    if proof.get('durable') != durable(log):
        raise ValueError(case['id'] + ': durable terminal identity missing or changed')
    lines = data.decode().splitlines()
    text = '\n'.join(lines)
    terminal = [line for line in lines if line.startswith('GATEWAY_GATE_EXIT')]
    if any(x in text for x in ('GATEWAY_FAILED', 'Traceback (most recent call', 'GATEWAY_RUNNER_REFUSED')):
        raise ValueError(case['id'] + ': failure in accepted raw log')
    if (proof['rc'] != 0 or case['success_marker'] not in lines or terminal != ['GATEWAY_GATE_EXIT rc=0']
            or lines[-1] != terminal[0] or proof['cleanup_verified'] is not True):
        raise ValueError(case['id'] + ': incomplete pass/cleanup/terminal')
    if case['module'] not in ('static', 'disabled', 'validation', 'artifacts', 'documentation'):
        if not any(re.fullmatch(r'LAB_CLEAN_VERIFY_PASS(?: scope=gateway-[a-z-]+)?', line) for line in lines):
            raise ValueError(case['id'] + ': missing live cleanup marker')


def _source_commit():
    return subprocess.check_output(
        ['git', '--no-replace-objects', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()


def _receipt(case, proof, receipt_path):
    dependencies = [dict(path=name, sha256=value,
                          role='product' if not name.startswith('tests/') else 'gate')
                    for name, value in sorted(proof['inputs'].items())]
    facts_ = facts(case)
    assertions = [
        {'id': 'product_entry', 'expected': case['product_entry'], 'observed': case['product_entry'], 'passed': True},
        {'id': 'business', 'expected': case['success_marker'], 'observed': facts_['success_marker'], 'passed': True},
        {'id': 'success_marker', 'expected': case['success_marker'], 'observed': facts_['success_marker'], 'passed': True},
        {'id': 'negative_checks', 'expected': '0', 'observed': str(facts_['failure_markers']), 'passed': True},
        {'id': 'rc', 'expected': '0', 'observed': str(facts_['exit']), 'passed': True},
        {'id': 'finalized_rc', 'expected': '0', 'observed': str(facts_['finalized']), 'passed': True},
        {'id': 'failure_markers', 'expected': '0', 'observed': str(facts_['failure_markers']), 'passed': True},
        {'id': 'cleanup_verified', 'expected': 'pass', 'observed': 'pass', 'passed': True},
    ]
    return receipts().build_receipt(
        scope={'product_line': 'gateway', 'matrix': 'tests/gateway-test-matrix.yaml',
               'case_id': case['id'], 'scenario': case['module']},
        state='GA_ACCEPTED', acceptance_basis='executed',
        source={'repository': 'kubeauto', 'commit': _source_commit(), 'receipt_path': receipt_path},
        accepted_at=datetime.now(timezone.utc).isoformat(), claim='gateway owning gate accepted',
        dependencies=dependencies, assertions=assertions, cleanup_status='pass',
        diagnostics_state='retained',
        diagnostics=[{'path': proof['log'], 'sha256': proof['log_sha256']}],
        run_id=Path(proof['log']).parent.name)


def validate_receipt_for_case(case, proof, current, raw):
    name = proof.get('receipt')
    if not isinstance(name, str):
        return False
    path = ROOT / name
    if path.is_symlink() or not path.resolve().is_relative_to((ROOT / 'tests/evidence').resolve()):
        raise ValueError(case['id'] + ': unsafe GA receipt path')
    record = receipts().read_receipt(path, require_executed=True)
    observed = {item['id']: item['observed'] for item in record['assertions']}
    if (observed['product_entry'] != case['product_entry'] or observed['business'] != case['success_marker']
            or observed['success_marker'] != case['success_marker'] or observed['negative_checks'] != '0'
            or record['scope']['product_line'] != 'gateway' or record['diagnostics']['attachments'] != [
                {'path': proof['log'], 'sha256': proof['log_sha256']} ]):
        raise ValueError(case['id'] + ': assertion mismatch')
    if (record['scope']['case_id'] != case['id'] or record['scope']['scenario'] != case['module'] or
            record['scope']['matrix'] != 'tests/gateway-test-matrix.yaml'):
        raise ValueError(case['id'] + ': GA receipt scope mismatch')
    expected = {item['path']: item['sha256'] for item in record['dependencies']}
    if expected != current:
        raise ValueError(case['id'] + ': GA receipt dependencies changed')
    if (case['evidence'] != 'tests/evidence/gateway-runs/' + hashlib.sha256(raw).hexdigest() + '.json'
            or proof['acceptance'] != facts(case) or proof['inputs'] != current
            or proof['rc'] != 0 or proof['cleanup_verified'] is not True
            or record['source']['receipt_path'] != name or fingerprint(record) != proof['receipt_digest']
            or record['run_id'] != Path(proof['log']).parent.name):
        raise ValueError(case['id'] + ': GA receipt record binding changed')
    return True


def validate(matrix):
    cases = matrix['cases']
    if tuple(c['module'] for c in cases) != MODULES:
        raise ValueError('gateway coverage/order differs from the declared complete component scope')
    for i, c in enumerate(cases, 1):
        if c['id'] != f'GW-{i:02}' or c['status'] not in ('pending', 'pass', 'fail'):
            raise ValueError('invalid matrix identity/status')
        for k in ('product_entry', 'success_marker', 'official', 'fixture', 'cleanup', 'disproof'):
            if not c.get(k):
                raise ValueError(c['id'] + ': missing ' + k)
        if c['status'] == 'pending':
            if c['evidence']:
                raise ValueError(c['id'] + ': pending cannot carry accepted evidence')
            continue
        path = ROOT / c['evidence']
        if path.is_symlink() or not path.resolve().is_relative_to((ROOT / 'tests/evidence').resolve()):
            raise ValueError(c['id'] + ': unsafe evidence path')
        raw = path.read_bytes()
        proof = json.loads(raw)
        current = inputs(c['module'])
        if proof['module'] != c['module']:
            raise ValueError(c['id'] + ': wrong module')
        if c['status'] == 'pass' and c['module'] == 'documentation':
            documentation_check()
        if c['status'] == 'pass' and validate_receipt_for_case(c, proof, current, raw):
            continue
        if c['status'] == 'pass' and accepted_history(c, raw, current):
            continue
        if not compatible_inputs(proof['inputs'], current):
            raise ValueError(c['id'] + ': inputs changed; analyze the affected dependency before requalification')
        if 'acceptance' in proof or c['evidence'].startswith('tests/evidence/gateway-runs/'):
            raise ValueError(c['id'] + ': missing executed receipt')
        if c['status'] == 'pass':
            verify_run(c, proof)
        elif digest(Path(proof['log'])) != proof['log_sha256']:
            raise ValueError(c['id'] + ': raw log changed')
    return cases


def facts(case):
    return {'schema_version': 1, 'case_id': case['id'], 'scenario_sha256': fingerprint(scenario(case)),
            'success_marker': case['success_marker'], 'failure_markers': 0, 'exit': 0, 'finalized': 0}


def publish(matrix, case, proof):
    # Read and check all fresh material before publishing a new immutable record.
    verify_run(case, proof)
    proof['acceptance'] = facts(case)
    provisional = hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()
    receipt_name = 'tests/evidence/ga-receipts/gateway/' + provisional + '.json'
    proof['receipt'] = receipt_name
    receipt = _receipt(case, proof, receipt_name)
    proof['receipt_digest'] = fingerprint(receipt)
    raw = (json.dumps(proof, indent=2, sort_keys=True) + '\n').encode()
    path = ROOT / 'tests/evidence/gateway-runs' / (hashlib.sha256(raw).hexdigest() + '.json')
    receipts().write_receipt(ROOT / receipt_name, receipt)
    receipts().write_once(path, raw)
    case.update(status='pass', evidence=str(path.relative_to(ROOT)))
    validate(matrix)
    matrix['meta']['result'] = 'PASS' if all(c['status'] == 'pass' for c in matrix['cases']) else 'pending'
    receipts().replace_bytes(MATRIX, yaml.safe_dump(matrix, sort_keys=False, allow_unicode=True).encode())


def require(matrix, modules):
    validate(matrix)
    missing = [c['id'] + ':' + c['module'] for c in matrix['cases'] if c['module'] in modules and c['status'] != 'pass']
    if missing:
        raise ValueError('launch refused before mutation; required current PASS: ' + ', '.join(missing))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('action', choices=('status', 'require', 'record'))
    p.add_argument('--module', choices=MODULES)
    p.add_argument('--log', type=Path)
    p.add_argument('--rc', type=int)
    p.add_argument('--cleanup-verified', action='store_true')
    a = p.parse_args()
    # Serialize recorders on the stable directory inode across matrix replacements.
    if a.action == 'record':
        lock = os.open(MATRIX.parent, os.O_DIRECTORY)
        fcntl.flock(lock, fcntl.LOCK_EX)
    matrix = yaml.safe_load(MATRIX.read_text())
    if a.action == 'require':
        if a.module == 'full':
            require(matrix, set(MODULES) - {'full'})
        else:
            require(matrix, {'static', 'disabled', 'validation', 'artifacts'})
        print('GATEWAY_PREREQUISITES_PASS module=' + str(a.module))
        return
    if a.action == 'record':
        if a.module is None or a.log is None or a.rc is None:
            p.error('record requires module, log and rc')
        case = next(c for c in matrix['cases'] if c['module'] == a.module)
        if a.rc != 0 or not a.cleanup_verified or case['success_marker'] not in a.log.read_text():
            raise ValueError('refusing incomplete or failed evidence')
        proof = {'module': a.module, 'rc': a.rc, 'cleanup_verified': True, 'inputs': inputs(a.module),
                 'log': str(a.log.resolve()), 'log_sha256': digest(a.log), 'durable': durable(a.log)}
        publish(matrix, case, proof)
    cases = validate(matrix)
    counts = Counter(c['status'] for c in cases)
    groups = {c['group'] for c in cases}
    complete = sum(all(c['status'] == 'pass' for c in cases if c['group'] == g) for g in groups)
    print(f"矩阵验收 {counts['pass']}/{len(cases)} PASS，待验收 {counts['pending']+counts['fail']} 项（失败 {counts['fail']} 项）；能力阶段 {complete}/{len(groups)}")
    for c in cases:
        print(f"{c['id']} {c['group']} {c['module']} {c['status']} {c['desc']}")
    print('GATEWAY_MATRIX_VALIDATION_PASS')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError) as exc:
        print('GATEWAY_MATRIX_REFUSED: ' + str(exc), file=sys.stderr)
        sys.exit(1)
