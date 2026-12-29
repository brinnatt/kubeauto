"""Deterministic refusal contracts; no SSH, registries or lab mutation."""
from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('upgrade_validate', ROOT / 'upgrade/validate.py')
gate = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gate)


class UpgradeEvidenceContracts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.release = self.root / 'upgrade/v1.34.13'
        self.release.mkdir(parents=True)
        self.matrix_path = self.release / 'test-matrix.yaml'
        (self.release / 'release.yaml').write_text('review:\n  release_frozen: false\n')
        self.data = gate.read_mapping(ROOT / 'upgrade/v1.34.13/test-matrix.yaml')
        for c in self.data['cases']:
            c.update(status='pending', evidence='', subcases=[], subcase_expansion_complete=False)
        self.input = self.root / 'product.conf'
        self.input.write_text('unchanged production input\n')
        self.reference = self.root / 'upgrade/old-record.json'
        self.reference.write_text('{"historical_claim": "original scope"}\n')
        self.receipt = self.release / 'baseline.json'

    def digest(self, path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def accepted_baseline(self):
        case = self.data['cases'][0]
        case.update(status='pass', evidence='upgrade/v1.34.13/baseline.json',
                    subcases=['exact-source-identity'], subcase_expansion_complete=True)
        receipt = {'schema_version': 1, 'accepted': True, 'source': 'v1.33.6',
                   'target': 'v1.34.13', 'case_ids': ['UPG-01'], 'method': 'analysis',
                   'claim': 'Exact source identity for the scoped lab migration',
                   'covered_subcases': ['exact-source-identity'],
                   'inputs': {'product.conf': self.digest(self.input)},
                   'references': [{'path': 'upgrade/old-record.json',
                                   'sha256': self.digest(self.reference)}],
                   'applicability': {'conditions': 'source identities match',
                                     'differences': 'target remains untested',
                                     'reason': 'source-only assertion; no target acceptance'}}
        self.receipt.write_text(json.dumps(receipt))
        return receipt

    def check(self):
        self.matrix_path.write_text(yaml.safe_dump(self.data))
        return gate.validate(self.root, self.matrix_path)[1]

    def test_live_seal_survives_diagnostic_removal_and_refuses_bad_results(self):
        proof = self.accepted_baseline()
        case = self.data['cases'][0]
        case['success_marker'] = 'UPGRADE_PASS'
        proof.update(method='live', run_id='fixture', durable_rc=0, finalized_rc=0,
                     failure_markers=0, business_assertions=['version checked'],
                     success_marker='UPGRADE_PASS', cleanup_marker='CLEAN_PASS')
        console = 'UPGRADE_PASS\nCLEAN_PASS\nUPGRADE_EXIT rc=0\n'
        paths = {key: self.release / key for key in ('log', 'durable_exit', 'durable_finalized')}

        def prepare(text, rc='0'):
            for key, path in paths.items():
                path.write_text(text if key == 'log' else rc)
                proof[key] = dict(path=str(path.relative_to(self.root)), sha256=self.digest(path))
            self.receipt.write_text(json.dumps(proof))

        for text in (console.replace('CLEAN_PASS', 'UNCLEAN_PASS'), '[FAIL] error\n' + console,
                     console + 'UPGRADE_EXIT rc=1\n', console.split('UPGRADE_EXIT')[0],
                     console + 'UPGRADE_EXIT rc=0\n'):
            prepare(text)
            with self.assertRaises(gate.Invalid):
                gate.seal_case(self.root, self.data, case['id'])
        prepare(console, '1')
        with self.assertRaises(gate.Invalid):
            gate.seal_case(self.root, self.data, case['id'])
        prepare(console)
        sealed = gate.seal_case(self.root, self.data, case['id'])
        case['evidence'] = str(sealed.relative_to(self.root))
        for path in paths.values():
            path.unlink()
        self.assertEqual(self.check(), [])
        sealed.write_bytes(sealed.read_bytes() + b' ')
        self.assertTrue(self.check())

    def test_pending_design_can_be_counted_without_live_execution(self):
        self.assertEqual(self.check(), [])
        counts = gate.snapshot(self.data)
        self.assertEqual((counts['pass'], counts['total'], counts['completed_groups']), (0, 15, 0))

    def test_accepted_source_claim_does_not_sign_target_integration(self):
        self.accepted_baseline()
        self.assertEqual(self.check(), [])
        self.assertEqual(gate.snapshot(self.data)['pass'], 1)
        self.assertEqual(self.data['cases'][1]['status'], 'pending')

    def test_changed_input_only_rejects_dependent_acceptance(self):
        self.accepted_baseline()
        self.input.write_text('changed runtime input\n')
        errors = self.check()
        self.assertTrue(any('UPG-01: missing or stale input' in e for e in errors), errors)
        self.assertEqual(self.data['cases'][0]['status'], 'pass')  # read-only, never reset evidence

    def test_copied_record_cannot_be_silently_changed(self):
        self.accepted_baseline()
        self.reference.write_text('{}')
        self.assertTrue(any('missing or stale' in e for e in self.check()))

    def test_other_target_and_missing_claim_are_rejected(self):
        receipt = self.accepted_baseline()
        for patch in ({'target': 'v1.35.10'}, {'case_ids': ['UPG-02']}, {'claim': ''},
                      {'covered_subcases': []}, {'accepted': False}, {'applicability': {}}):
            with self.subTest(patch=patch):
                self.receipt.write_text(json.dumps(receipt | patch))
                self.assertTrue(self.check())

    def test_final_coverage_cannot_drop_an_item(self):
        self.data['cases'].pop(2)
        self.data['cases'][-1]['depends_on'].remove('UPG-03')
        self.assertTrue(any('fifteen' in e for e in self.check()))

    def test_analysis_or_reuse_cannot_sign_new_migration_claims(self):
        receipt = self.accepted_baseline()
        for cid in sorted(gate.LIVE_CASES):
            case = next(c for c in self.data['cases'] if c['id'] == cid)
            case.update(subcases=['exact-source-identity'], subcase_expansion_complete=True)
            for method in ('analysis', 'reuse', 'static'):
                with self.subTest(cid=cid, method=method):
                    self.receipt.write_text(json.dumps(receipt | {'case_ids': [cid], 'method': method}))
                    case['evidence'] = 'upgrade/v1.34.13/baseline.json'
                    with self.assertRaisesRegex(gate.Invalid, 'requires live'):
                        gate.evidence_valid(self.root, self.data['meta'], case)

    def test_duplicate_ids_and_dependency_cycles_are_rejected(self):
        original = deepcopy(self.data)
        self.data['cases'][1]['id'] = 'UPG-01'
        with self.assertRaises(gate.Invalid):
            self.check()
        self.data = original
        self.data['cases'][0]['depends_on'] = ['UPG-02']
        self.assertTrue(any('cycle' in e for e in self.check()))

    def test_yaml_duplicate_keys_and_external_paths_are_rejected(self):
        self.matrix_path.write_text('meta: {}\nmeta: {}\n')
        with self.assertRaises(gate.Invalid):
            gate.read_mapping(self.matrix_path)
        for path in ('../outside.json', '/tmp/evidence.json', 'upgrade/../product.conf'):
            with self.subTest(path=path), self.assertRaises(gate.Invalid):
                gate.owned_path(self.root, path)

    def test_minor_skip_is_rejected(self):
        self.data['meta']['target'] = 'v1.35.10'
        with self.assertRaises(gate.Invalid):
            self.check()

    def test_live_marker_alone_cannot_sign_an_execution(self):
        receipt = self.accepted_baseline()
        receipt.update(method='live', run_id='fake-marker-only', durable_rc=0,
                       finalized_rc=0, failure_markers=0, success_marker='PASS',
                       cleanup_marker='CLEAN', business_assertions=['write/read'])
        self.data['cases'][0]['success_marker'] = 'PASS'
        self.receipt.write_text(json.dumps(receipt))
        self.assertTrue(any('original log' in e for e in self.check()))

    def test_final_prerequisite_cli_refuses_before_any_network_or_lab_action(self):
        self.check()
        result = subprocess.run([__import__('sys').executable, str(ROOT / 'upgrade/validate.py'),
                                 str(self.matrix_path), '--final-prerequisites'],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('UPG-01: prerequisite is pending', result.stdout)
        self.assertIn('release combination is not frozen', result.stdout)
        self.assertNotIn('UPGRADE_MATRIX_VALIDATION_PASS', result.stdout)

    def component_fixture(self):
        receipt = self.accepted_baseline()
        storage = self.data['cases'][8]
        storage.update(status='pass', evidence='upgrade/v1.34.13/baseline.json', depends_on=[],
                       subcases=['exact-source-identity'], subcase_expansion_complete=True)
        self.data['cases'][0].update(status='pending', evidence='')
        receipt.update(case_ids=['UPG-09'], method='reuse',
                       claim='Original CSI 3.17.1 GA plus accepted 3.17.2 patch qualification',
                       applicability={'conditions': 'same engine, chart and data format',
                                      'differences': 'CSI 3.17.2 patch; scoped assertions qualified',
                                      'reason': 'unchanged deep scenarios retain original GA'})
        self.receipt.write_text(json.dumps(receipt))
        official = self.root / 'upgrade/official.txt'
        official.write_text('Fixed official target support and patch delta')
        self.reference.write_text(json.dumps({'version': '3.17.1', 'status': 'pass'}))
        receipt['references'][0]['sha256'] = self.digest(self.reference)
        self.receipt.write_text(json.dumps(receipt))
        edge = {'edge_id': 'ceph-platform', 'depends_on': ['UPG-09'],
                'official_source_ids': ['CEPH'],
                **{k: 'recorded boundary' for k in ('source', 'target', 'product_entry',
                                                    'irreversible_point', 'recovery', 'cleanup')},
                **{k: ['recorded assertion'] for k in ('preconditions', 'steps', 'success_conditions')}}
        records = {
            'upgrade/catalog.yaml': {'components': [{'id': 'ceph'}]},
            'upgrade/official-sources.yaml': {'sources': [{
                'id': 'CEPH', 'facts': ['Target supported'], 'obtained_content': {'local_copy': {
                    'path': 'upgrade/official.txt', 'bytes': official.stat().st_size,
                    'sha256': self.digest(official)}}}]},
            'upgrade/v1.34.13/release.yaml': {
                'source_kubernetes': 'v1.33.6', 'target_kubernetes': 'v1.34.13',
                'review': {'release_frozen': True}, 'component_decisions': [{
                    'component_id': 'ceph', 'decision': 'update', 'target_pins': {'csi': '3.17.2'},
                    'rationale': 'Only patch differences qualified; retain original GA',
                    'source_ids': ['CEPH'], 'acceptance_refs': ['UPG-09'],
                    'transition_edges': [edge]}]},
        }
        for name, value in records.items():
            (self.root / name).write_text(yaml.safe_dump(value))
        self.assertEqual(self.check(), [])

    def status_cli(self, *extra):
        return subprocess.run([__import__('sys').executable, '-B', str(ROOT / 'upgrade/validate.py'),
                               str(self.matrix_path), '--evidence-root', str(self.root),
                               '--status', '--component', 'ceph', *extra], capture_output=True, text=True)

    def test_component_cli_routes_old_ga_to_accepted_patch_without_resetting_it(self):
        self.component_fixture()
        before = {str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        result = self.status_cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        view = json.loads(result.stdout)
        self.assertEqual(view['component']['decision']['target_pins']['csi'], '3.17.2')
        case = next(c for c in view['component']['cases'] if c['id'] == 'UPG-09')
        self.assertEqual(case['status'], 'pass')
        self.assertEqual(case['recorded_evidence']['method'], 'reuse')
        self.assertIn('3.17.2 patch', case['recorded_evidence']['applicability']['differences'])
        self.assertIn('UPG-15', view['component']['unclosed_case_ids'])
        self.assertEqual({str(p): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}, before)

    def test_status_cli_missing_evidence_refuses_normal_pass_but_preserves_recorded_status(self):
        self.component_fixture()
        self.reference.unlink()
        result = self.status_cli()
        self.assertEqual(result.returncode, 1, result.stdout)
        view = json.loads(result.stdout)
        self.assertNotIn('pass', view)
        self.assertEqual(view['recorded_status']['pass'], 1)
        self.assertTrue(any('UPG-09' in e and 'missing or stale' in e for e in view['errors']))
        self.assertEqual(gate.read_mapping(self.matrix_path)['cases'][8]['status'], 'pass')

    def test_component_cli_refuses_unknown_component_wrong_target_and_wrong_checkout(self):
        self.component_fixture()
        result = self.status_cli('--component', 'missing')
        self.assertEqual(result.returncode, 1)
        self.assertIn('unknown or duplicate component', result.stdout)
        result = self.status_cli('--evidence-root', str(self.root / 'other'))
        self.assertEqual(result.returncode, 1)
        self.assertIn('matrix must belong', result.stdout)
        receipt = gate.read_mapping(self.receipt)
        receipt['target'] = 'v1.35.10'
        self.receipt.write_text(json.dumps(receipt))
        result = self.status_cli()
        self.assertEqual(result.returncode, 1)
        self.assertIn('evidence identity', result.stdout)

    def test_component_cli_refuses_missing_official_delta_even_when_case_receipt_is_accepted(self):
        self.component_fixture()
        (self.root / 'upgrade/official.txt').unlink()
        result = self.status_cli()
        self.assertEqual(result.returncode, 1)
        self.assertIn('official.txt', result.stdout)
        self.assertNotIn('UPGRADE_MATRIX_VALIDATION_PASS', result.stdout)


if __name__ == '__main__':
    unittest.main()
