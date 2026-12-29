#!/usr/bin/env python3
"""Validate Kubernetes upgrade evidence and seal verified live results."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import subprocess

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests/helpers'))
from ga_receipt import read_record, write_record


ROOT = Path(__file__).resolve().parents[1]
METHODS = {'analysis', 'static', 'reuse', 'live'}
# These are new migration/recovery/target-installation claims. A static report
# or historical GA receipt cannot establish that the transition actually ran.
LIVE_CASES = {'UPG-05', 'UPG-06', 'UPG-07', 'UPG-12', 'UPG-13', 'UPG-15'}
SHA256 = re.compile(r'[a-f0-9]{64}')


class Invalid(ValueError):
    """An input cannot support the requested acceptance claim."""


class UniqueLoader(yaml.SafeLoader):
    pass


def unique_mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise Invalid(f'duplicate YAML key: {key}')
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def read_mapping(path: Path) -> dict:
    if path.suffix == '.json':
        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise Invalid(f'duplicate JSON key: {key}')
                result[key] = value
            return result
        value = json.loads(path.read_text(), object_pairs_hook=pairs)
    else:
        value = yaml.load(path.read_text(), Loader=UniqueLoader)
    if not isinstance(value, dict):
        raise Invalid(f'mapping required: {path.name}')
    return value


def owned_path(root: Path, name: str) -> Path:
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise Invalid('upgrade-relative repository path required')
    path = (root / name).resolve()
    if not path.is_relative_to((root / 'upgrade').resolve()):
        raise Invalid(f'evidence must remain under upgrade/: {name}')
    return path


def check_hash(root: Path, name: str, expected: str, *, evidence=False) -> None:
    if not isinstance(expected, str) or not SHA256.fullmatch(expected):
        raise Invalid(f'invalid SHA256: {name}')
    if evidence:
        path = owned_path(root, name)
    else:
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()) or Path(name).is_absolute():
            raise Invalid(f'input outside product checkout: {name}')
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise Invalid(f'missing or stale input: {name}')


def accepted_proof(root, case, *, publishing=False):
    path = owned_path(root, case['evidence'])
    directory = root / 'upgrade/accepted-runs'
    if path.parent == directory:
        if publishing:
            raise Invalid('publication requires original execution records')
        envelope = read_record(path, directory)
        if envelope['schema'] != 1 or envelope['case'] != case['id']:
            raise Invalid('wrong sealed upgrade case')
        return envelope['proof']
    return read_mapping(path)


def seal_case(root, data, identity):
    """Publish only after the owning validator has checked the original execution."""
    case = next((row for row in data['cases'] if row['id'] == identity), None)
    if case is None:
        raise Invalid(f'unknown case: {identity}')
    if case['status'] != 'pass':
        raise Invalid('only validated pass rows can be sealed')
    proof = accepted_proof(root, case, publishing=True)
    if 'raw_records' in proof:
        _, errors = validate_harbor_maintenance(root, dict(data, cases=[dict(item, status='pending') if item['id'] != identity
                                                   else item for item in data['cases']]))
        if errors:
            raise Invalid(str(errors))
        facts = []
        for record in proof['raw_records']:
            if record['kind'] == 'actions':
                facts.append({'kind': 'actions', 'status': 'completed', 'conclusion': 'success',
                              'head_sha': record['head_sha'], 'run_id': record['run_id']})
            else:
                facts.append({'kind': 'durable', 'marker': record['marker'], 'exit_marker': record['exit_marker'],
                              'exit': 0, 'finalized': 0, 'failure_markers': 0})
    else:
        evidence_valid(root, data['meta'], case)
        if proof['method'] != 'live':
            raise Invalid('only live upgrade execution requires sealing')
        log = owned_path(root, proof['log']['path']).read_text().splitlines()
        if not all(any(line == marker or line.startswith(marker+' ') for line in log)
                   for marker in (proof['success_marker'], proof['cleanup_marker'])):
            raise Invalid('original log lacks exact business or cleanup marker')
        terminal = [line for line in log if re.match(r'^[A-Z][A-Z0-9_]*_EXIT rc=', line)]
        if (not terminal or terminal[-1] != log[-1] or len(set(terminal)) != len(terminal) or
                any(not re.fullmatch(r'[A-Z][A-Z0-9_]*_EXIT rc=0', line) for line in terminal) or
                any(re.match(r'^[A-Z][A-Z0-9_]*_(?:FAIL|FAILED|FIRST_FAILURE)(?: |$)', line) for line in log)):
            raise Invalid('missing or conflicting upgrade terminal marker')
        if any(type(proof[key]) is not int for key in ('durable_rc', 'finalized_rc', 'failure_markers')):
            raise Invalid('invalid durable exit types')
        facts = {'success': proof['success_marker'], 'cleanup': proof['cleanup_marker'],
                 'exit': 0, 'finalized': 0, 'failure_markers': 0}
    if proof != accepted_proof(root, case, publishing=True):
        raise Invalid('execution identity changed while sealing')
    return write_record(root / 'upgrade/accepted-runs', {'schema': 1, 'case': identity,
                        'proof': proof, 'terminal': facts})


def evidence_valid(root: Path, meta: dict, case: dict) -> None:
    path = owned_path(root, case['evidence'])
    data = accepted_proof(root, case)
    sealed = path.parent == root / "upgrade/accepted-runs"
    if (data.get('schema_version') != 1 or data.get('accepted') is not True or
            data.get('source') != meta['source'] or data.get('target') != meta['target'] or
            not isinstance(data.get('case_ids'), list) or case['id'] not in data['case_ids']):
        raise Invalid('evidence identity or accepted scope differs from matrix')
    if data.get('method') not in METHODS or not isinstance(data.get('claim'), str) or not data['claim'].strip():
        raise Invalid('evidence method and explicit claim required')
    if case['id'] in LIVE_CASES and data['method'] != 'live':
        raise Invalid('new migration claim requires live evidence')
    if case.get('subcase_expansion_complete') is not True:
        raise Invalid('claim/subcase expansion must be complete before acceptance')
    expected_subcases = case.get('subcases')
    if (not isinstance(expected_subcases, list) or not expected_subcases or
            not all(isinstance(s, str) and s for s in expected_subcases) or
            set(data.get('covered_subcases', [])) != set(expected_subcases)):
        raise Invalid('evidence must cover the exact declared subclaims')
    inputs, refs = data.get('inputs'), data.get('references')
    if not isinstance(inputs, dict) or not inputs or not isinstance(refs, list) or not refs:
        raise Invalid('scoped inputs and local evidence references required')
    for name, digest in inputs.items():
        if name == str(path.relative_to(root)) or name.endswith('/test-matrix.yaml'):
            raise Invalid('evidence cannot depend on itself or mutable acceptance status')
        check_hash(root, name, digest)
    diagnostics = {data[key]['path'] for key in ('log', 'durable_exit', 'durable_finalized')
                   if key in data}
    for ref in refs:
        if not isinstance(ref, dict):
            raise Invalid('evidence reference must be a path/SHA256 mapping')
        if sealed and (ref['path'] in diagnostics or '/raw/' in ref['path']):
            owned_path(root, ref['path'])
            if not SHA256.fullmatch(ref['sha256']):
                raise Invalid('invalid diagnostic digest')
            continue
        check_hash(root, ref['path'], ref['sha256'], evidence=True)
    if data['method'] in ('analysis', 'reuse'):
        applicability = data.get('applicability')
        if not isinstance(applicability, dict) or any(
                not isinstance(applicability.get(k), str) or not applicability[k].strip()
                for k in ('conditions', 'differences', 'reason')):
            raise Invalid('analysis/reuse requires conditions, differences and applicability reason')
    if data['method'] == 'static':
        checks = data.get('checks')
        if not isinstance(checks, list) or not checks or any(
                not isinstance(c, dict) or c.get('rc') != 0 or not c.get('command') for c in checks):
            raise Invalid('static evidence requires actual successful checks')
    if data['method'] == 'live':
        if (not data.get('run_id') or data.get('durable_rc') != 0 or
                data.get('finalized_rc') != 0 or data.get('failure_markers') != 0 or
                not case.get('success_marker') or data.get('success_marker') != case['success_marker'] or
                not data.get('cleanup_marker') or not data.get('business_assertions')):
            raise Invalid('live evidence requires durable success, business and cleanup assertions')
        if case['id'] == 'UPG-15' and data['cleanup_marker'] != 'LAB_CLEAN_VERIFY_PASS':
            raise Invalid('final run requires LAB_CLEAN_VERIFY_PASS')
        if sealed:
            terminal = read_record(path, path.parent)['terminal']
            if terminal != {'success': data['success_marker'], 'cleanup': data['cleanup_marker'],
                            'exit': 0, 'finalized': 0, 'failure_markers': 0}:
                raise Invalid('incomplete upgrade terminal result')
            return
        for key in ('log', 'durable_exit', 'durable_finalized'):
            ref = data.get(key)
            if not isinstance(ref, dict):
                raise Invalid(f'live evidence requires original {key} reference')
            check_hash(root, ref['path'], ref['sha256'], evidence=True)
        for key in ('durable_exit', 'durable_finalized'):
            if owned_path(root, data[key]['path']).read_text().strip() != '0':
                raise Invalid(f'{key} does not record rc=0')
        log = owned_path(root, data['log']['path']).read_text()
        if (data['success_marker'] not in log or data['cleanup_marker'] not in log or
                re.search(r'\[FAIL\]|^ERROR:|Traceback \(most recent call last\)', log, re.MULTILINE)):
            raise Invalid('original log lacks success/cleanup or contains a failure')


def validate_harbor_maintenance(root: Path, data: dict) -> tuple[dict, list[str]]:
    """Additive registry scope; never reinterpret the original UPG evidence."""
    if (data.get('schema_version') != 1 or data.get('component') != 'registry' or
            data.get('target') != {'kubernetes': 'v1.36.6', 'harbor': ['v2.14.6', 'v2.15.5']} or
            [c.get('id') for c in data.get('cases', [])] != [f'HMP-{n:02}' for n in range(1, 11)]):
        raise Invalid('Harbor maintenance target or approved scope differs')
    groups = {group['id'] for group in data['groups']}
    errors = []
    for case in data['cases']:
        try:
            if case.get('status') not in {'pending', 'pass', 'fail'} or case['group'] not in groups:
                raise Invalid('invalid status or capability group')
            if case['status'] != 'pass':
                continue
            proof = accepted_proof(root, case)
            proof_path = owned_path(root, case['evidence'])
            if (proof.get('accepted') is not True or case['id'] not in proof.get('case_ids', []) or
                    proof.get('target') != data['target'] or not proof.get('claim')):
                raise Invalid('accepted evidence identity differs')
            if not proof.get('input_files') or not proof.get('raw_records'):
                raise Invalid('exact inputs and actual execution evidence are required')
            kinds = {record.get('kind') for record in proof['raw_records']}
            if case['id'] == 'HMP-01' and 'actions' not in kinds:
                raise Invalid('artifact publication requires actual successful Actions evidence')
            if case['id'] != 'HMP-01' and 'durable' not in kinds:
                raise Invalid('this scope requires actual durable execution evidence')
            markers = {record.get('marker') for record in proof['raw_records'] if record.get('kind') == 'durable'}
            if case['id'] in ('HMP-03','HMP-04','HMP-05','HMP-06'):
                label = '214' if case['id'] in ('HMP-03','HMP-04') else '215'
                required = {'HARBOR_PRODUCTION_'+group+'_PASS' for group in
                            ('MULTIARCH','KUBERNETES','IDENTITY','GOVERNANCE')}
                required.add('HARBOR_MAINTENANCE_RESTORE_'+label+'_PASS')
                if not required <= markers:
                    raise Invalid('four production groups and same-version recovery are required')
            if case['id'] in ('HMP-07','HMP-08') and 'HARBOR_MAINTENANCE_PATHS_PASS' not in markers:
                raise Invalid('actual migration path execution is required')
            if case['id'] == 'HMP-10':
                cleaned = [r for r in proof['raw_records'] if r.get('marker') == 'HARBOR_MAINTENANCE_CLEANUP_PASS']
                if len({r['prefix'] for r in cleaned}) != 2:
                    raise Invalid('both native server scopes require independent cleanup receipts')
            for name, checksum in proof['input_files'].items():
                check_hash(root, name, checksum)
            if proof_path.parent == root / 'upgrade/accepted-runs':
                facts = read_record(proof_path, proof_path.parent)['terminal']
                if len(facts) != len(proof['raw_records']):
                    raise Invalid('missing Harbor execution facts')
                for fact, record in zip(facts, proof['raw_records']):
                    if record['kind'] == 'actions':
                        expected = {'kind': 'actions', 'status': 'completed', 'conclusion': 'success',
                                    'head_sha': record['head_sha'], 'run_id': record['run_id']}
                    elif record['kind'] == 'durable':
                        expected = {'kind': 'durable', 'marker': record['marker'], 'exit_marker': record['exit_marker'],
                                    'exit': 0, 'finalized': 0, 'failure_markers': 0}
                    else:
                        raise Invalid('unknown terminal evidence')
                    if fact != expected:
                        raise Invalid('Harbor terminal result differs')
                continue
            for record in proof['raw_records']:
                path = Path(record['path'])
                if not path.is_absolute() or path.is_symlink() or path.is_relative_to(root):
                    raise Invalid('raw evidence requires an external canonical path')
                if hashlib.sha256(path.read_bytes()).hexdigest() != record['sha256']:
                    raise Invalid('raw execution evidence is missing or changed')
                if record['kind'] == 'actions':
                    run = read_mapping(path)
                    if (run.get('status') != 'completed' or run.get('conclusion') != 'success' or
                            run.get('head_sha') != record['head_sha'] or run.get('id') != record['run_id']):
                        raise Invalid('Actions run is not the exact successful execution')
                elif record['kind'] == 'durable':
                    log = path.read_text()
                    prefix = Path(record['prefix'])
                    if (prefix.parent != path.parent or
                            not all(Path(str(prefix)+suffix).read_text().strip() == '0'
                                    for suffix in ('.exit', '.finalized')) or
                            log.splitlines().count(record['marker']) != 1 or
                            'Traceback (most recent call last)' in log or
                            [line for line in log.splitlines() if line.startswith(record['exit_marker']+' rc=')]
                            != [record['exit_marker']+' rc=0']):
                        raise Invalid('durable exit, success marker or cleanup is incomplete')
                else:
                    raise Invalid('unsupported execution evidence type')
        except (OSError, ValueError, KeyError, TypeError) as error:
            errors.append(case['id']+': '+str(error))
    return data, errors


def validate(root: Path, path: Path) -> tuple[dict, list[str]]:
    header = read_mapping(path)
    if header.get('meta', {}).get('kind') == 'harbor-maintenance':
        return validate_harbor_maintenance(root, header)
    data = header
    errors = []
    if data.get('schema_version') != 1:
        raise Invalid('unsupported matrix schema_version')
    meta, groups, cases = data.get('meta', {}), data.get('groups', []), data.get('cases', [])
    if (not isinstance(meta, dict) or not isinstance(groups, list) or not isinstance(cases, list) or
            not cases or not groups):
        raise Invalid('matrix requires meta, groups and non-empty cases')
    for key in ('source', 'target'):
        if not re.fullmatch(r'v1\.\d+\.\d+', str(meta.get(key, ''))):
            raise Invalid(f'invalid Kubernetes {key}')
    source = tuple(map(int, meta['source'][1:].split('.')))
    target = tuple(map(int, meta['target'][1:].split('.')))
    if target[1] != source[1] + 1:
        raise Invalid('matrix must describe exactly one minor transition')
    if any(not isinstance(g, dict) or not g.get('id') or not g.get('name') for g in groups):
        raise Invalid('groups require id and name')
    group_ids = {g['id'] for g in groups}
    if len(group_ids) != len(groups):
        raise Invalid('duplicate group id')
    if group_ids != {f'U{i}' for i in range(8)}:
        errors.append('matrix must retain the eight declared capability groups')
    rows = {}
    for case in cases:
        if not isinstance(case, dict):
            raise Invalid('case must be a mapping')
        cid = case.get('id')
        if not isinstance(cid, str) or not re.fullmatch(r'UPG-\d{2}', cid) or cid in rows:
            raise Invalid(f'invalid/duplicate case id: {cid}')
        rows[cid] = case
        if case.get('group') not in group_ids or not case.get('desc'):
            errors.append(f'{cid}: missing description or unknown group')
        if case.get('status') not in ('pending', 'pass', 'fail'):
            errors.append(f'{cid}: invalid status')
        if not isinstance(case.get('depends_on'), list):
            errors.append(f'{cid}: depends_on must be a list')
        if case.get('status') == 'pass':
            try:
                evidence_valid(root, meta, case)
            except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
                errors.append(f'{cid}: {exc}')
        elif case.get('status') == 'fail' and not case.get('evidence'):
            errors.append(f'{cid}: failed case must preserve its failure evidence')
    if set(rows) != {f'UPG-{i:02}' for i in range(1, 16)}:
        errors.append('matrix must retain all fifteen declared acceptance cases')
    def visit(cid, trail=()):
        if cid not in rows:
            raise Invalid(f'unknown dependency: {cid}')
        if cid in trail:
            raise Invalid(f'dependency cycle: {cid}')
        for dep in rows[cid].get('depends_on') or []:
            visit(dep, trail + (cid,))
            if rows[cid]['status'] == 'pass' and rows[dep]['status'] != 'pass':
                raise Invalid(f'{cid}: prerequisite {dep} is not pass')
    try:
        for cid in rows:
            visit(cid)
        if set(rows.get('UPG-15', {}).get('depends_on', [])) != set(rows) - {'UPG-15'}:
            raise Invalid('UPG-15 must depend on all other acceptance cases')
    except Invalid as exc:
        errors.append(str(exc))
    return data, errors


def snapshot(data: dict) -> dict:
    cases = data['cases']
    passed = sum(c['status'] == 'pass' for c in cases)
    return {'pass': passed, 'total': len(cases), 'pending_or_fail': len(cases) - passed,
            'fail': sum(c['status'] == 'fail' for c in cases),
            'completed_groups': sum(all(c['status'] == 'pass' for c in cases if c['group'] == g['id'])
                                    and any(c['group'] == g['id'] for c in cases) for g in data['groups']),
            'total_groups': len(data['groups']), 'groups': data['groups'],
            'cases': [{k: c[k] for k in ('id', 'group', 'desc', 'status')} for c in cases]}


def component_status(root: Path, directory: Path, data: dict, component_id: str) -> dict:
    """Present recorded claims and pointers, without inventing a component run or GA."""
    release = read_mapping(directory / 'release.yaml')
    matches = [c for c in release['component_decisions'] if c['component_id'] == component_id]
    if len(matches) != 1:
        raise Invalid(f'unknown or duplicate component: {component_id}')
    component = matches[0]
    case_ids = {c['id'] for c in data['cases']}
    required = set(component.get('acceptance_refs', [])) | {'UPG-15'}
    for edge in component.get('transition_edges', []):
        required.update(edge.get('depends_on', []))
    if not required <= case_ids:
        raise Invalid(f'{component_id}: acceptance references outside matrix')
    selected = [c for c in data['cases'] if c['id'] in required or
                component_id in c.get('component_ids', [])]
    cases = []
    for case in selected:
        row = {k: case[k] for k in ('id', 'desc', 'status', 'evidence')}
        row['subcases'] = case.get('subcases', [])
        if case.get('evidence'):
            receipt = accepted_proof(root, case)
            row['recorded_evidence'] = {k: receipt[k] for k in (
                'accepted', 'source', 'target', 'method', 'claim', 'applicability', 'run_id') if k in receipt}
            row['reference_count'] = len(receipt.get('references', []))
        cases.append(row)
    official = read_mapping(root / 'upgrade/official-sources.yaml')
    sources = {s['id']: s for s in official['sources']}
    return {
        'component_id': component_id,
        'scope': 'Recorded upgrade claims; shared case evidence is not a new component live run.',
        'release': str((directory / 'release.yaml').relative_to(root)),
        'decision': {k: component[k] for k in (
            'decision', 'source', 'target_pins', 'rationale', 'acceptance_refs')
            if k in component},
        'transition_dependencies': [{'edge_id': edge['edge_id'], 'depends_on': edge['depends_on']}
                                    for edge in component.get('transition_edges', [])],
        'official_sources': [{'id': sid, 'record': 'upgrade/official-sources.yaml',
                              **{k: sources[sid][k] for k in (
                                  'url', 'evidence_type', 'facts', 'limitations') if k in sources[sid]},
                              'snapshots': official_copies(sources[sid])}
                             for sid in component.get('source_ids', [])],
        'cases': cases,
        'unclosed_case_ids': [c['id'] for c in selected if c['status'] != 'pass'],
    }


def immutable_pins(value) -> bool:
    """Version groups and per-image/chart maps use the same immutable leaves."""
    if isinstance(value, dict):
        return bool(value) and all(isinstance(key, str) and key.strip() and immutable_pins(pin)
                                   for key, pin in value.items())
    return (isinstance(value, str) and bool(value.strip()) and
            not re.search(r'(^|[:/])(latest|main|master|stable|nightly|HEAD)([.@-]|$)', value, re.I) and
            not re.search(r'[-._](alpha|beta|rc|dev|snapshot)([.\d-]|$)', value, re.I))


def official_copies(source: dict) -> list[dict]:
    """Require every captured page of a single- or multi-page observation."""
    contents = []
    if 'obtained_content' in source:
        contents.append(source['obtained_content'])
    if 'obtained_contents' in source:
        pages = source['obtained_contents']
        if not isinstance(pages, list) or not pages:
            raise Invalid('obtained_contents must be a nonempty list')
        contents.extend(pages)
    if not contents or any(not isinstance(page, dict) or
                           not isinstance(page.get('local_copy'), dict) for page in contents):
        raise Invalid('official source not obtained')
    return [page['local_copy'] for page in contents]


def combination_errors(root: Path, directory: Path, meta: dict) -> list[str]:
    """Check the declared freeze against its inputs; never infer compatibility."""
    release = read_mapping(directory / 'release.yaml')
    catalog = read_mapping(root / 'upgrade/catalog.yaml')
    official = read_mapping(root / 'upgrade/official-sources.yaml')
    errors = []
    if (release.get('source_kubernetes'), release.get('target_kubernetes')) != (
            meta['source'], meta['target']):
        errors.append('release endpoints differ from matrix')
    if release.get('review', {}).get('release_frozen') is not True:
        errors.append('release combination is not frozen')
    expected = {c['id'] for c in catalog['components']}
    components = release.get('component_decisions', [])
    ids = [c['component_id'] for c in components]
    if len(ids) != len(set(ids)) or set(ids) != expected:
        errors.append('component decisions must cover the exact catalog without duplicates')
    sources = {s['id']: s for s in official['sources']}
    if len(sources) != len(official['sources']):
        errors.append('duplicate official source id')
    edge_ids = set()
    for component in components:
        cid = component['component_id']
        prefix = f'{cid}: '
        decision = component.get('decision')
        if decision not in {'keep', 'update', 'bridge', 'replace', 'not-applicable'}:
            errors.append(prefix + 'unresolved component decision')
        if not component.get('rationale'):
            errors.append(prefix + 'decision rationale required')
        pins = component.get('target_pins')
        if decision != 'not-applicable' and (
                not isinstance(pins, dict) or not immutable_pins(pins)):
            errors.append(prefix + 'explicit immutable target pins required')
        refs = component.get('source_ids')
        if not isinstance(refs, list) or not refs:
            errors.append(prefix + 'official applicability sources required')
            refs = []
        for sid in refs:
            source = sources.get(sid, {})
            if not source.get('facts'):
                errors.append(prefix + f'official source not obtained: {sid}')
                continue
            try:
                for copied in official_copies(source):
                    check_hash(root, copied['path'], copied['sha256'], evidence=True)
                    if owned_path(root, copied['path']).stat().st_size != copied['bytes']:
                        raise Invalid('snapshot size differs')
            except (OSError, ValueError, KeyError, TypeError) as exc:
                errors.append(prefix + f'{sid}: {exc}')
        edges = component.get('transition_edges')
        if decision != 'not-applicable' and (not isinstance(edges, list) or not edges):
            errors.append(prefix + 'platform transition or component migration edge required')
        if decision == 'bridge' and not any(edge.get('bridge') for edge in edges or []):
            errors.append(prefix + 'explicit bridge required')
        for edge in edges or []:
            eid = edge.get('edge_id')
            if not eid or eid in edge_ids:
                errors.append(prefix + 'missing or duplicate migration edge id')
            edge_ids.add(eid)
            for key in ('source', 'target', 'product_entry', 'irreversible_point', 'recovery', 'cleanup'):
                if not isinstance(edge.get(key), str) or not edge[key].strip():
                    errors.append(prefix + f'{eid}: {key} required')
            for key in ('preconditions', 'steps', 'success_conditions', 'official_source_ids'):
                value = edge.get(key)
                if not isinstance(value, list) or not value or any(
                        not isinstance(v, str) or not v.strip() for v in value):
                    errors.append(prefix + f'{eid}: {key} required')
            if not set(edge.get('official_source_ids') or []) <= set(refs):
                errors.append(prefix + f'{eid}: migration sources outside component references')
            deps = edge.get('depends_on')
            if not isinstance(deps, list) or not set(deps) <= {f'UPG-{i:02}' for i in range(1, 16)}:
                errors.append(prefix + f'{eid}: invalid acceptance dependencies')
    return errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('matrix', type=Path)
    parser.add_argument('--ga-history', action='store_true')
    parser.add_argument('--status', action='store_true')
    parser.add_argument('--component', help='component id from the selected release; requires --status')
    parser.add_argument('--evidence-root', type=Path,
                        help='explicit original checkout containing the matrix and its bound inputs')
    parser.add_argument('--require-pass', action='store_true')
    parser.add_argument('--final-prerequisites', action='store_true')
    parser.add_argument('--combination-preflight', action='store_true',
                        help='read-only freeze completeness check, not compatibility certification')
    parser.add_argument('--seal-case', help='publish one checked live proof and print its immutable relative path')
    args = parser.parse_args(argv)
    if args.ga_history:
        if any(value for key, value in vars(args).items() if key not in ('matrix', 'ga_history')):
            parser.error('--ga-history requires only the original matrix')
        matrix = args.matrix.resolve()
        if not matrix.is_relative_to(ROOT / 'upgrade'):
            parser.error('expected an owning upgrade matrix')
        return subprocess.call([sys.executable, '-B', str(ROOT / 'tests/helpers/ga_history.py'),
                                '--matrix', str(matrix.relative_to(ROOT)), '--check-source', '--compare'])
    if args.seal_case and (args.status or args.require_pass or args.final_prerequisites or args.combination_preflight or args.evidence_root):
        parser.error('--seal-case is an independent publication operation')
    if args.component and not args.status:
        parser.error('--component requires --status')
    try:
        root = args.evidence_root.resolve() if args.evidence_root else ROOT
        matrix = args.matrix.resolve()
        if args.evidence_root and not matrix.is_relative_to(root / 'upgrade'):
            raise Invalid('matrix must belong to the explicit evidence root upgrade/')
        if args.seal_case:
            if not matrix.is_relative_to(root / 'upgrade'):
                raise Invalid('publication requires an owning upgrade matrix')
            data, errors = validate(root, matrix)
            if errors:
                raise Invalid(str(errors))
            print(seal_case(root, data, args.seal_case).relative_to(root))
            return 0
        data, errors = validate(root, matrix)
        if args.require_pass or args.final_prerequisites:
            errors += [f"{c['id']}: prerequisite is {c['status']}" for c in data['cases']
                       if c['status'] != 'pass' and not (args.final_prerequisites and c['id'] in ('UPG-15','HMP-10'))]
        harbor = data.get('meta', {}).get('kind') == 'harbor-maintenance'
        if (args.combination_preflight or args.final_prerequisites or args.component) and not harbor:
            errors += combination_errors(root, matrix.parent, data['meta'])
        if args.final_prerequisites:
            meta = data['meta']
            if meta.get('execution_enabled') is not True or not meta.get('runner'):
                errors.append('execution remains disabled or runner missing')
        if errors:
            if args.status:
                print(json.dumps({'validation': 'UPGRADE_MATRIX_VALIDATION_FAIL',
                                  'evidence_root': str(root), 'matrix': str(matrix),
                                  'source': data['meta']['source'], 'target': data['meta']['target'],
                                  'errors': errors, 'recorded_status': snapshot(data),
                                  'note': 'Recorded values only; current verification failed. '
                                          'Check original evidence checkout before any GA or retest decision.'},
                                 ensure_ascii=False, indent=2))
                return 1
            print('UPGRADE_MATRIX_VALIDATION_FAIL\n' + '\n'.join(errors))
            return 1
        if args.status:
            result = snapshot(data) | {'validation': 'UPGRADE_MATRIX_VALIDATION_PASS',
                                      'evidence_root': str(root), 'matrix': str(matrix),
                                      'source': data['meta']['source'], 'target': data['meta']['target']}
            if args.component and not harbor:
                result['component'] = component_status(root, matrix.parent, data, args.component)
            elif args.component:
                if args.component != 'registry':
                    raise Invalid('Harbor maintenance owns only registry')
                result['component'] = {'component_id': 'registry', 'pins': data['target'],
                                       'scope': data['scope'], 'baseline': data['baseline']}
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print('UPGRADE_MATRIX_VALIDATION_PASS')
        return 0
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError) as exc:
        print(f'UPGRADE_MATRIX_VALIDATION_FAIL\n{exc}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
