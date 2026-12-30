"""Reuse the accepted tools baseline after reviewing its non-diagnostic inputs."""
import json
from pathlib import Path
import re

import yaml

if __package__:
    from . import ga_history, ga_receipt, tools_parameter_receipt
else:
    import ga_history
    import ga_receipt
    import tools_parameter_receipt

MATRIX = 'tests/tools-test-matrix.yaml'
INVENTORY = 'tests/tools-parameter-coverage.json'
REVIEW = 'tests/evidence/ga-tools-lifecycle-inputs.json'
AUDIT = 'tests/evidence/tools-production-execution-audit-20261128.json'
SHARED_TEST_GUIDE = 'tests/README.md'
# This explicit review set prevents a lifecycle overlay from admitting product
# or arbitrary test changes. Update it only with a reviewed mechanism change.
LIFECYCLE_REVIEW_PATHS = frozenset({
    'tests/helpers/run-durable-gate.sh',
    'tests/helpers/tools-parameter-audit.py',
    'tests/helpers/tools-production-audit.py',
    'tests/helpers/tools_history.py',
    'tests/helpers/tools_parameter_receipt.py',
    'tests/run_tools_regression.sh',
    'tests/unit/test_mysql_backup_gate_contract.py',
    'tests/unit/test_starcli_log_gate.py',
    'tests/unit/test_starcli_maintenance.py',
    'tests/unit/test_starmigrt_gate_contract.py',
    'tests/unit/test_tools_matrix_contract.py',
    'tests/unit/test_tools_parameter_audit_contract.py',
    'tests/unit/test_tools_production_audit_contract.py',
    'tests/unit/test_tools_history_contract.py',
})


def baseline_inputs(root):
    """Resolve the original accepted matrix and its transitive source inputs.

    Historical frozen binaries and run output retain their recorded identities.
    Only tracked delivery inputs are checked against the accepted checkout.
    """
    index = ga_history.load_index(root)
    commit = index['commit']
    raw, _ = ga_history.historical_bytes(root, index, MATRIX, index['matrices'][MATRIX]['sha256'])
    names = set(ga_history.git('ls-tree', '-r', '--name-only', commit).decode().splitlines())
    records = set(ga_history.REFERENCE.findall(raw.decode())) & index['records'].keys()
    pending = set(records)
    paths = {MATRIX, INVENTORY, ga_history.INDEX}
    while pending:
        name = pending.pop()
        if name in paths:
            continue
        paths.add(name)
        record_raw = ga_history.git('show', commit + ':' + name)
        if name in index['records'] and ga_history.sha(record_raw) != index['records'][name]:
            raise ValueError('TOOLS_HISTORICAL_RECORD_CHANGED ' + name)
        if name.endswith('.json'):
            proof = json.loads(record_raw)
            if not isinstance(proof, dict):
                continue
            for group in ('inputs', 'files'):
                entries = proof.get(group, {})
                if isinstance(entries, dict):
                    for path in entries.keys() & names:
                        if path.startswith('tests/evidence/') and path.endswith('.json'):
                            pending.add(path)
                        elif not path.startswith(('logs/', 'dist/')):
                            paths.add(path)
            if name == AUDIT:
                pending.update('tests/evidence/' + owner + '.json' for owner in proof['evidence'])
    # Include executable/configuration files even if an old summary omitted one.
    paths.update(p for p in names if p.startswith('tools/') and p.endswith(('.py', '.sh', '.yml', '.yaml', '.conf', '.example')))
    return index, paths


def parameter_replacements(root, originals):
    """Allow a receipt reference update while preserving accepted coverage."""
    old_matrix = yaml.safe_load(originals[MATRIX])
    old_inventory = json.loads(originals[INVENTORY])
    matrix = yaml.safe_load((root / MATRIX).read_bytes())
    inventory = json.loads((root / INVENTORY).read_bytes())
    if not all(isinstance(data, dict) for data in (matrix, inventory)):
        return None
    if not isinstance(matrix.get('test_cases'), list) or not isinstance(inventory.get('tools'), dict):
        return None
    old_parents = {case['id']: case for case in old_matrix['test_cases'] if case.get('parameter_tool')}
    replacements = {}
    for case in matrix['test_cases']:
        original = old_parents.get(case['id'])
        if original is None or case == original:
            continue
        tool, name = original['parameter_tool'], case['evidence']
        if (Path(name).parent.as_posix() != tools_parameter_receipt.RECORDS
                or tool in replacements or tool not in inventory['tools']):
            return None
        previous = original['evidence']
        for row in inventory['tools'][tool]['parameters']:
            if name not in row['evidence'] or previous in row['evidence']:
                return None
            row['evidence'] = [previous if entry == name else entry for entry in row['evidence']]
        case['evidence'] = previous
        replacements[tool] = name
    if matrix != old_matrix or inventory != old_inventory or not replacements:
        return None
    inputs = set()
    for tool, name in replacements.items():
        record = tools_parameter_receipt.verify(root, name, tool)
        plan = tools_parameter_receipt.plan_for(old_inventory['tools'][tool]['parameters'])
        if record['parameter_contract']['plan'] != plan:
            raise ValueError('TOOLS_HISTORICAL_PARAMETER_PLAN_CHANGED ' + tool)
        inputs.update(record['inputs'])
        inputs.add(name)
    return inputs


def current_inputs(root):
    """Return the reviewed historical scope, or None for scoped review.

    Changed products or acceptance plans continue through the owning gate's
    incremental checks. Parameter receipt references may be refreshed in place.
    Lifecycle review metadata and mechanism files fail closed because they
    define this admission itself.
    """
    if not (root / ga_history.INDEX).is_file() or not (root / REVIEW).is_file():
        return None
    index, paths = baseline_inputs(root)
    # The shared guide is maintained by multiple owning gates. Its edits do not
    # alter the tools acceptance plan or tools execution mechanism.
    paths = paths - {SHARED_TEST_GUIDE}
    ga_receipt.reject_symlink_components(root / REVIEW)
    review = json.loads((root / REVIEW).read_bytes())
    inputs = review.get('inputs')
    if (review.get('baseline') != index['commit'] or not isinstance(inputs, dict)
            or set(inputs) != LIFECYCLE_REVIEW_PATHS
            or any(not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)
                   for digest in inputs.values())):
        raise ValueError('TOOLS_HISTORICAL_REVIEW_REFUSED')

    for name, digest in inputs.items():
        path = root / name
        ga_receipt.reject_symlink_components(path)
        if not path.is_file() or ga_history.sha(path.read_bytes()) != digest:
            raise ValueError('TOOLS_HISTORICAL_REVIEW_INPUT_CHANGED ' + name)

    originals = {}
    changed = set()
    for name in paths - inputs.keys() - {ga_history.INDEX}:
        path = root / name
        ga_receipt.reject_symlink_components(path)
        original = ga_history.git('show', index['commit'] + ':' + name)
        if name in (MATRIX, INVENTORY):
            originals[name] = original
        if not path.is_file():
            return None
        if path.read_bytes() != original:
            changed.add(name)
    scripts = {str(p.relative_to(root)) for p in (root / 'tools').rglob('*')
               if p.suffix in ('.py', '.sh')}
    if scripts != {p for p in paths if p.startswith('tools/') and p.endswith(('.py', '.sh'))}:
        return None
    if changed:
        if changed != {MATRIX, INVENTORY}:
            return None
        replacements = parameter_replacements(root, originals)
        if replacements is None:
            return None
        paths = paths | replacements
    return sorted(paths | LIFECYCLE_REVIEW_PATHS | {REVIEW})
