"""Export completed acceptance into the small policy carried by a release.

Development admission uses the authoritative matrix and its full evidence.
Frozen customer binaries carry only the accepted identity and required runtime
data, rather than the lab's logs, source snapshots or historical test fixtures.
"""
import hashlib
import json
import os
from pathlib import Path
import tempfile

from upgrade.product.launcher import UpgradeAdmissionRefused, admit_static
from upgrade.product.hop import SOURCE, TARGET, DIRECTORY

VERSION_DIRECTORY = 'upgrade/' + TARGET
POLICY_PATH = DIRECTORY / 'release-policy.json'
ACCEPTANCE_IDS = [f'UPG-{number:02d}' for number in range(1, 16)]


def build_inputs(root):
    """Inventory distributable files; private evidence and tools are excluded."""
    root = Path(root)
    paths = {root/name for name in ['kubecli.py', 'runtime_hook.py', 'build.py',
                                   'kubecli-onefile.spec', 'requirements']}
    for name in ['common', 'controller', 'model', 'service', 'hooks', 'playbooks',
                 'roles', 'conf', 'upgrade/product']:
        paths.update(path for path in (root/name).rglob('*')
                     if path.is_file() and '__pycache__' not in path.parts and path.suffix != '.pyc')
    paths.add(root/VERSION_DIRECTORY/'artifact-pins.json')
    result = {}
    for path in sorted(paths):
        if path.is_symlink() or not path.is_file():
            raise UpgradeAdmissionRefused('release build input is missing or unsafe: '+str(path.relative_to(root)))
        with path.open('rb') as stream:
            checksum = hashlib.sha256()
            for block in iter(lambda: stream.read(1024*1024), b''): checksum.update(block)
        result[str(path.relative_to(root))] = checksum.hexdigest()
    return result


def build_inputs_digest(root):
    """Keep the original byte-level release identity for existing policies."""
    result = hashlib.sha256()
    for name, checksum in build_inputs(root).items():
        result.update(name.encode()+b'\0')
        result.update(bytes.fromhex(checksum))
    return result.hexdigest()


def admit_build(root, matrix_path, policy_path):
    """Verify an exported release in a clean checkout without reopening lab data."""
    policy = admit_packaged(root, policy_path)
    try:
        if policy.get('matrix_sha256') != hashlib.sha256(Path(matrix_path).read_bytes()).hexdigest():
            raise UpgradeAdmissionRefused('release matrix differs from the accepted export')
        if policy.get('build_inputs_sha256') != build_inputs_digest(root):
            raise UpgradeAdmissionRefused('release build inputs differ from the accepted export')
    except OSError as error:
        raise UpgradeAdmissionRefused('accepted release build inputs are missing') from error
    return policy


def runtime_data(root):
    paths = [*sorted((root/'upgrade/product').glob('*.yml')),
             *sorted((root/'upgrade/product/library').glob('*.py')),
             root/'upgrade/product/containerd-config-v3.toml',
             root/VERSION_DIRECTORY/'artifact-pins.json']
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths}


def _maintenance_acceptance(root, matrix_path, baseline_root, supplement, carry):
    """Reuse original acceptance, requiring exact supplemental coverage of changes."""
    from upgrade import validate

    root, baseline_root = Path(root), Path(baseline_root)
    original = baseline_root / VERSION_DIRECTORY / 'test-matrix.yaml'
    if Path(matrix_path).read_bytes() != original.read_bytes():
        raise UpgradeAdmissionRefused('maintenance cannot rewrite the original upgrade matrix')
    matrix, errors = validate.validate(baseline_root, original)
    errors += validate.combination_errors(baseline_root, original.parent, matrix['meta'])
    if errors or any(c['status'] != 'pass' for c in matrix['cases']) or \
            {c['id'] for c in matrix['cases']} != set(ACCEPTANCE_IDS):
        raise UpgradeAdmissionRefused('original acceptance is not valid: '+'; '.join(errors))
    current, errors = validate.validate(root, Path(supplement))
    if (errors or current['meta'].get('kind') != 'harbor-maintenance' or
            any(c['status'] != 'pass' for c in current['cases'])):
        raise UpgradeAdmissionRefused('maintenance acceptance is incomplete: '+'; '.join(errors))
    covered = {}
    proofs = {}
    for case in current['cases']:
        path = validate.owned_path(root, case['evidence'])
        proof = validate.read_mapping(path)
        covered.update(proof['input_files'])
        proofs[case['evidence']] = hashlib.sha256(path.read_bytes()).hexdigest()
    if carry is not None:
        # The preceding accepted Longhorn maintenance changed two distributable
        # files. Preserve its original native V1/V2 receipts, without rerunning it.
        path = validate.owned_path(root, str(carry))
        proof = validate.read_mapping(path)
        if (proof.get('status') != 'pass' or proof.get('scope', {}).get('kubernetes') != TARGET or
                proof.get('scope', {}).get('longhorn') != '1.12.2'):
            raise UpgradeAdmissionRefused('carried Longhorn acceptance identity differs')
        def check_references(value):
            if isinstance(value, dict):
                if 'path' in value and 'sha256' in value:
                    ref = Path(value['path'])
                    if not ref.is_absolute(): ref = root / ref
                    if ref.is_symlink() or hashlib.sha256(ref.read_bytes()).hexdigest() != value['sha256']:
                        raise UpgradeAdmissionRefused('carried acceptance reference changed: '+str(ref))
                for child in value.values(): check_references(child)
            elif isinstance(value, list):
                for child in value: check_references(child)
        # Carry only product/runtime claims. Later edits to a documentation
        # checker do not invalidate unchanged, accepted native storage behavior.
        check_references(proof['accepted'])
        check_references(proof['artifact_inventory'])
        check_references({key: proof['baseline'][key] for key in ('full_ga','patch_carry','target_release')})
        qualified = proof['source']['qualified_product_inputs']
        for name in ('roles/longhorn/files/block-check.py', 'roles/longhorn/files/longhorn.py'):
            if qualified['v1'][name] != qualified['v2'][name]:
                raise UpgradeAdmissionRefused('carried native qualifications disagree')
            covered[name] = qualified['v1'][name]
        stages = {'install','rwo','rwx','snapshot','fault','maintenance','backup','final'}
        required = {'shared': {'artifacts','inventory','v1install'}, 'v1': stages, 'v2': stages | {'linked','prepare'}}
        if any(not names <= set(proof['accepted'].get(branch, {})) for branch,names in required.items()):
            raise UpgradeAdmissionRefused('carried acceptance lacks its complete native scope')
        for branch in proof['accepted'].values():
            for receipt in branch.values():
                if isinstance(receipt, dict) and 'durable' in receipt:
                    if receipt.get('rc') != 0 or any(Path(r['path']).read_text().strip() != '0'
                                                  for r in receipt['durable'].values()):
                        raise UpgradeAdmissionRefused('carried acceptance durable exit differs')
        proofs[str(carry)] = hashlib.sha256(path.read_bytes()).hexdigest()
    before, after = build_inputs(baseline_root), build_inputs(root)
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    missing = sorted(name for name in changed if name not in after or covered.get(name) != after[name])
    if missing:
        raise UpgradeAdmissionRefused('changed release inputs lack accepted coverage: '+', '.join(missing))
    return {'baseline_matrix_sha256': hashlib.sha256(original.read_bytes()).hexdigest(),
            'baseline_build_inputs_sha256': build_inputs_digest(baseline_root),
            'supplement_matrix_sha256': hashlib.sha256(Path(supplement).read_bytes()).hexdigest(),
            'supplement_accepted_ids': [c['id'] for c in current['cases']],
            'evidence': proofs, 'changed_inputs': {name: after[name] for name in sorted(changed)}}


def export(root, matrix_path, output, *, baseline_root=None, supplement=None, carry=None):
    """Refuse a partial release before creating any distributable policy."""
    reuse = None
    if baseline_root is not None:
        if supplement is None:
            raise UpgradeAdmissionRefused('maintenance export requires its complete supplemental matrix')
        reuse = _maintenance_acceptance(root, matrix_path, baseline_root, supplement, carry)
    else:
        if supplement is not None or carry is not None:
            raise UpgradeAdmissionRefused('supplemental export requires the original acceptance root')
        state = admit_static(matrix_path, required=ACCEPTANCE_IDS)
        if state['pass'] != 15 or state['total'] != 15:
            raise UpgradeAdmissionRefused('release export requires every upgrade acceptance item')
    policy = {'schema_version': 1, 'source': SOURCE, 'target': TARGET,
              'accepted_ids': ACCEPTANCE_IDS, 'runtime_data': runtime_data(root),
              'build_inputs_sha256': build_inputs_digest(root),
              'matrix_sha256': hashlib.sha256(Path(matrix_path).read_bytes()).hexdigest()}
    if reuse is not None: policy['maintenance_acceptance'] = reuse
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode='w', dir=output.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(policy, stream, sort_keys=True, indent=2)
            stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, output)
        finally:
            temporary.unlink(missing_ok=True)
    return policy


def admit_packaged(root, path=POLICY_PATH):
    """Admit a released binary without requiring the development evidence tree."""
    try:
        policy = json.loads(Path(path).read_text())
        if (not isinstance(policy, dict) or policy.get('schema_version') != 1 or
                policy.get('source') != SOURCE or policy.get('target') != TARGET or
                policy.get('accepted_ids') != ACCEPTANCE_IDS or
                not isinstance(policy.get('runtime_data'), dict) or
                policy['runtime_data'] != runtime_data(root)):
            raise UpgradeAdmissionRefused('packaged upgrade policy or runtime data differs from the accepted release')
    except (OSError, ValueError) as error:
        if isinstance(error, UpgradeAdmissionRefused):
            raise
        raise UpgradeAdmissionRefused('accepted upgrade release policy is missing or unreadable') from None
    return policy
