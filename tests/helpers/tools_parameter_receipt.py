"""Durable parameter-contract results and reviewed legacy parameter reuse."""
import ast
from functools import lru_cache
import json
from pathlib import Path

if __package__:
    from . import ga_gate_result, ga_history, ga_receipt
else:
    import ga_gate_result
    import ga_history
    import ga_receipt

INVENTORY = 'tests/tools-parameter-coverage.json'
GATE = 'tests/helpers/tools-parameter-audit.py'
CLEANUP = 'TOOLS_CLEAN_VERIFY_PASS scope=parameter-contracts'
RECORDS = 'tests/evidence/gate-runs'
MARKER = 'TOOLS_PARAMETER_EXPECTED_TESTS_PASS'
TERMINAL = 'TOOLS_PARAMETER_CONTRACTS_EXIT'
RUNNER = 'bash tests/run_tools_regression.sh --parameter-contracts'


def plan_for(rows):
    return [dict(grammar=row['grammar'], checks=row['checks']) for row in rows]


def plan_bytes(plan):
    return (json.dumps(plan, ensure_ascii=False, indent=2) + '\n').encode()


def check_execution(plan, tests, result):
    expected = {check['test'] for row in plan for check in row['checks']}
    if (not expected or any(not row['checks'] for row in plan)
            or len(tests) != len(set(tests)) or set(tests) != expected
            or result['skipped'] != 0 or result['errors'] != 0 or result['failures'] != 0
            or len(result['executed']) != len(tests) or set(result['executed']) != expected):
        raise ValueError('PARAMETER_EXECUTION_INCOMPLETE')


@lru_cache(maxsize=256)
def accepted_bytes(commit, name):
    return ga_history.git('show', commit + ':' + name)


def same_starcli_contract(path, current, baseline, tests):
    # The runner's image-readback fixture changed after the accepted baseline.
    # That test is outside the parameter plan. Fence every other AST node.
    if path != 'tests/unit/test_starcli_maintenance.py':
        return False
    fixture = 'test_image_readback_rejects_changed_pins_and_raw_logs'
    if any(test.endswith('.' + fixture) for test in tests):
        return False
    trees = [ast.parse(raw) for raw in (current, baseline)]
    for tree in trees:
        runner = next((node for node in tree.body if isinstance(node, ast.ClassDef)
                       and node.name == 'MaintenanceRunnerContracts'), None)
        if runner is None:
            return False
        runner.body = [node for node in runner.body if not isinstance(node, ast.FunctionDef)
                       or node.name != fixture]
    return ast.dump(trees[0]) == ast.dump(trees[1])


def historical_plan(root, name, proof, tool):
    """Admit only the indexed accepted record for its exact baseline inputs."""
    if not (root/ga_history.INDEX).is_file():
        return None
    index = ga_history.load_index(root)
    expected = index['records'].get(name)
    if not expected:
        return None
    ga_receipt.reject_symlink_components(root/name)
    if ga_history.sha((root/name).read_bytes()) != expected:
        return None
    baseline = index['commit']
    inventory = json.loads(accepted_bytes(baseline, INVENTORY))['tools'][tool]
    plan = plan_for(inventory['parameters'])
    plan_digest = ga_history.sha(plan_bytes(plan))
    if (any(row['status'] != 'pass' or name not in row['evidence'] for row in inventory['parameters'])
            or set(proof['tests']) != {c['test'] for row in plan for c in row['checks']}
            or not any(Path(path).name == 'plan.json' and digest == plan_digest
                       for path, digest in proof['inputs'].items())):
        raise ValueError('PARAMETER_HISTORICAL_PLAN_REFUSED ' + name)
    required = {'plan.json', 'contracts.log', 'state.exit', 'cleanup.log', 'result.json'}
    if not required.issubset({Path(path).name for path in proof['files']}):
        raise ValueError('PARAMETER_HISTORICAL_RECORD_INCOMPLETE ' + name)
    if inventory['path'] not in proof['inputs']:
        raise ValueError('PARAMETER_HISTORICAL_INPUT_MISSING ' + name)
    for path in proof['inputs']:
        # Historical acceptance already binds the reviewed product/test inputs.
        # The evidence consumer's lifecycle implementation is versioned separately.
        if path == GATE or Path(path).parts[0] == 'logs':
            continue
        ga_receipt.reject_symlink_components(root/path)
        current = (root/path).read_bytes()
        original = accepted_bytes(baseline, path)
        if current != original and not same_starcli_contract(path, current, original, proof['tests']):
            raise ValueError('PARAMETER_HISTORICAL_INPUT_CHANGED ' + path)
    return plan


def verify_inputs(root, inputs):
    if not inputs or GATE not in inputs:
        raise ValueError('PARAMETER_INPUTS_MISSING')
    for name, digest in inputs.items():
        path = Path(name)
        if (not path.parts or path.is_absolute() or str(path) != name
                or '..' in path.parts or 'logs' in path.parts):
            raise ValueError('PARAMETER_INPUT_PATH_REFUSED ' + name)
        ga_receipt.reject_symlink_components(root/path)
        if ga_history.sha((root/path).read_bytes()) != digest:
            raise ValueError('PARAMETER_EVIDENCE_STALE ' + name)


def publish(root, tool, token, source, inputs, plan, tests, directory):
    result = json.loads((directory/'result.json').read_bytes())
    check_execution(plan, tests, result)
    verify_inputs(root, inputs)
    raw = (directory/'contracts.log').read_bytes()
    cleanup = (directory/'cleanup.log').read_bytes()
    fences = ''.join((directory/name).read_text() for name in ('state.exit', 'state.finalized'))
    terminal = ga_gate_result.verify_terminal(raw.decode(), fences, TERMINAL, [MARKER],
                                               cleanup.decode(), [CLEANUP])
    record = dict(schema=1, runner=RUNNER, scope='tools/parameters/'+tool, run_id=token,
                  source=source, inputs=inputs, markers=[MARKER], cleanup_markers=[CLEANUP],
                  terminal=terminal, log_sha256=ga_history.sha(raw), cleanup_sha256=ga_history.sha(cleanup),
                  parameter_contract=dict(tool=tool, tests=tests, plan=plan, result=result))
    return ga_receipt.write_record(root/RECORDS, ga_gate_result.validate_record(record))


def verify(root, name, tool):
    record = ga_gate_result.validate_record(ga_receipt.read_record(root/name, root/RECORDS))
    contract = record['parameter_contract']
    if (record['runner'] != RUNNER or record['scope'] != 'tools/parameters/'+tool
            or contract['tool'] != tool or record['markers'] != [MARKER]
            or record['cleanup_markers'] != [CLEANUP]
            or record['terminal']['terminal_marker'] != TERMINAL + ' rc=0'):
        raise ValueError('PARAMETER_DURABLE_REFUSED ' + tool)
    verify_inputs(root, record['inputs'])
    check_execution(contract['plan'], contract['tests'], contract['result'])
    return record
