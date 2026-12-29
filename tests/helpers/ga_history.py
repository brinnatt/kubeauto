#!/usr/bin/env python3
"""Read committed acceptance facts without opening a run directory or starting a gate."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import yaml

if __package__:
    from .ga_receipt import ReceiptError, read_receipt, reject_symlink_components
else:
    from ga_receipt import ReceiptError, read_receipt, reject_symlink_components

ROOT = Path(__file__).resolve().parents[2]
INDEX_SHA256 = '0234f12cd809d2efe9b52f9757ae01a0776513201d535a12b3a4ad60ee2b622c'
INDEX = 'tests/evidence/ga-history.json'
REFERENCE = re.compile(r'(?:tests/evidence/|upgrade/v[0-9.]+/evidence/)[\w./-]+\.(?:json|yaml)\b')


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=date.isoformat,
                      separators=(',', ':')).encode()


def cases(value):
    if isinstance(value, dict):
        if 'id' in value and 'status' in value:
            yield value
        else:
            for child in value.values():
                yield from cases(child)
    elif isinstance(value, list):
        for child in value:
            yield from cases(child)


def scope(name):
    if name.startswith('upgrade/'):
        return 'upgrade/' + name.split('/')[1]
    component = Path(name).name.removesuffix('-test-matrix.yaml')
    if component in ('enterprise', 'tools'):
        return component
    return 'middleware/' + component


def rows(raw):
    result = {}
    for row in cases(yaml.safe_load(raw)):
        key = row['id']
        if not isinstance(key, str) or not key or key in result:
            raise ReceiptError(f'invalid or duplicate case ID: {key}')
        if row['status'] == 'pass' and not row.get('evidence'):
            raise ReceiptError(f'{key}: missing recorded acceptance basis')
        result[key] = row
    if not result:
        raise ReceiptError('empty matrix')
    return result


def git(*args):
    return subprocess.check_output(['git', '--no-replace-objects', '-C', str(ROOT), *args],
                                   env={**os.environ, 'GIT_NO_LAZY_FETCH': '1'})


def snapshot(commit):
    """Import only the reviewed immutable Git tree. Never import local status edits."""
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise ReceiptError('a full reviewed source commit is required')

    names = set(git('ls-tree', '-r', '--name-only', commit, 'tests', 'upgrade').decode().splitlines())
    matrices = {}
    records = {}
    for name in sorted(names):
        if not re.fullmatch(r'tests/[^/]+-test-matrix.yaml|upgrade/v[0-9.]+/(?:test-matrix|[\w-]+-practice).yaml', name):
            continue
        raw = git('show', commit + ':' + name)
        entries = rows(raw)
        matrices[name] = {'sha256': sha(raw), 'counts': dict(Counter(r['status'] for r in entries.values()))}
        for path in sorted(set(REFERENCE.findall(raw.decode())) & names):
            if path not in records and '/raw/' not in path and '..' not in Path(path).parts:
                records[path] = sha(git('show', commit + ':' + path))
    if not matrices:
        raise ReceiptError('source commit has no acceptance matrices')
    return {'schema_version': 1, 'basis': 'legacy_matrix', 'commit': commit,
            'matrices': matrices, 'records': records}


def load_index(root):
    path = root / INDEX
    reject_symlink_components(path)
    raw = path.read_bytes()
    if sha(raw) != INDEX_SHA256:
        raise ReceiptError('unreviewed history index')
    data = json.loads(raw)
    if data.get('schema_version') != 1 or data.get('basis') != 'legacy_matrix':
        raise ReceiptError('invalid history index')
    return data


def historical_bytes(root, index, name, expected):
    path = root / name
    reject_symlink_components(path)
    if path.is_file():
        raw = path.read_bytes()
        if sha(raw) == expected:
            return raw, False
    # A later delivery may replace a matrix or a record. Keep its old identity.
    raw = git('show', index['commit'] + ':' + name)
    if sha(raw) != expected:
        raise ReceiptError(f'{name}: historical digest mismatch')
    return raw, True


def row_changes(original, current):
    return {
        'removed': sorted(original.keys() - current.keys()),
        'added': sorted(current.keys() - original.keys()),
        'changed': sorted(key for key in original.keys() & current.keys()
                          if canonical(original[key]) != canonical(current[key])),
    }


def audit(root, index, selected=None, case_id=None, *, compare=False):
    """Read only accepted history. Never grant launch or current-input approval."""
    summary = {}
    for name, entry in index['matrices'].items():
        if selected and selected != name:
            continue
        raw, changed = historical_bytes(root, index, name, entry['sha256'])
        items = rows(raw)
        counts = Counter(row['status'] for row in items.values())
        if counts != entry['counts']:
            raise ReceiptError(f'{name}: recorded totals differ')
        refs = set(REFERENCE.findall(raw.decode())) & index['records'].keys()
        changed_records = []
        for ref in sorted(refs):
            _, differs = historical_bytes(root, index, ref, index['records'][ref])
            if differs:
                changed_records.append(ref)
        result = {'scope': scope(name), **counts, 'matrix_changed': changed,
                  'changed_records': changed_records}
        if compare:
            path = root / name
            reject_symlink_components(path)
            current = rows(path.read_bytes()) if path.is_file() else {}
            result['row_changes'] = row_changes(items, current)
            result['applicability'] = 'check_owning_dependencies'
        if case_id:
            if case_id not in items:
                raise ReceiptError(f'{name}: unknown case {case_id}')
            row = items[case_id]
            result['case'] = {'id': case_id, 'status': row['status'], 'row_sha256': sha(canonical(row)),
                              'matrix_sha256': entry['sha256'], 'evidence': row.get('evidence')}
        summary[name] = result
    if not summary:
        raise ReceiptError('unknown matrix')
    return summary


def tools_reuse(root, index):
    """Read the reviewed tools baseline only. Never satisfy a live prerequisite."""
    matrix = 'tests/tools-test-matrix.yaml'
    entry = index['matrices'][matrix]
    raw, _ = historical_bytes(root, index, matrix, entry['sha256'])
    accepted = rows(raw)
    if any(row['status'] != 'pass' for row in accepted.values()):
        raise ReceiptError('tools baseline contains unaccepted cases')
    all_refs = set(REFERENCE.findall(raw.decode()))
    refs = all_refs & index['records'].keys()
    missing = sorted(all_refs - index['records'].keys())
    if 'tests/evidence/tools-production-execution-audit-20261128.json' not in refs:
        raise ReceiptError('production audit is outside the accepted matrix')
    for name in sorted(refs):
        historical_bytes(root, index, name, index['records'][name])
    print('TOOLS_HISTORICAL_UNINDEXED_REFS ' + ','.join(missing) if missing else
          'TOOLS_HISTORICAL_UNINDEXED_REFS none')
    print(f'TOOLS_HISTORICAL_ACCEPTANCE cases={len(accepted)} records={len(refs)} '
          f'inputs=historical-records basis={index["basis"]} commit={index["commit"]}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', help='historical case ID within --matrix')
    parser.add_argument('--matrix', help='exact owning repository-relative path')
    parser.add_argument('--check-source', action='store_true', help='reproduce index from the original local Git tree')
    parser.add_argument('--compare', action='store_true', help='list exact row changes for owning-gate impact analysis')
    parser.add_argument('--receipt', type=Path, help='validate one independent receipt')
    parser.add_argument('--require-executed', action='store_true')
    parser.add_argument('--tools-reuse', action='store_true')
    args = parser.parse_args()
    if args.tools_reuse:
        if any(value for key, value in vars(args).items() if key != 'tools_reuse'):
            parser.error('tools reuse is a separate historical check')
        tools_reuse(ROOT, load_index(ROOT))
        return
    if args.case and not args.matrix:
        parser.error('--case requires --matrix')
    if args.receipt and (args.case or args.matrix or args.check_source or args.compare):
        parser.error('receipt and history are separate checks')
    if args.receipt:
        record = read_receipt(args.receipt, require_executed=args.require_executed)
        print(json.dumps({'scope': record['scope'], 'basis': record['acceptance_basis'],
                          'sha256': record['integrity']['sha256']}))
        return
    if args.require_executed:
        parser.error('--require-executed requires --receipt')
    index = load_index(ROOT)
    if args.check_source and snapshot(index['commit']) != index:
        raise ReceiptError('history index differs from source commit')
    print(json.dumps({'basis': index['basis'], 'commit': index['commit'],
                      'history': audit(ROOT, index, args.matrix, args.case, compare=args.compare)}, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError, subprocess.CalledProcessError) as error:
        sys.exit(f'GA_HISTORY_ERROR {error}')
