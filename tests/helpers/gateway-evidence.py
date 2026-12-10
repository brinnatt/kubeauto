#!/usr/bin/env python3
"""Gateway matrix admission and evidence; never changes existing GA evidence."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

import yaml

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
        proof = json.loads((ROOT / c['evidence']).read_text())
        if not compatible_inputs(proof['inputs'], inputs(c['module'])):
            raise ValueError(c['id'] + ': inputs changed; analyze the affected dependency before requalification')
        log = Path(proof['log'])
        if digest(log) != proof['log_sha256']:
            raise ValueError(c['id'] + ': raw log changed')
        if c['status'] == 'pass':
            if c['module'] == 'documentation':
                documentation_check()
            if proof.get('durable') != durable(log):
                raise ValueError(c['id'] + ': durable terminal identity missing or changed')
            text = log.read_text()
            if proof['rc'] != 0 or c['success_marker'] not in text or not proof['cleanup_verified']:
                raise ValueError(c['id'] + ': incomplete pass/cleanup')
            if any(x in text for x in ('GATEWAY_FAILED', 'Traceback (most recent call last)', 'GATEWAY_GATE_EXIT rc=1')):
                raise ValueError(c['id'] + ': failure in accepted raw log')
    return cases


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
        path = ROOT / f'tests/evidence/gateway-{a.module}.json'
        path.write_text(json.dumps(proof, indent=2) + '\n')
        case.update(status='pass', evidence=str(path.relative_to(ROOT)))
        validate(matrix)
        matrix['meta']['result'] = 'PASS' if all(c['status'] == 'pass' for c in matrix['cases']) else 'pending'
        MATRIX.write_text(yaml.safe_dump(matrix, sort_keys=False, allow_unicode=True))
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
