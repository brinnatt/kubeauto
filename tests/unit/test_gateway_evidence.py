"""Offline evidence contracts, including refusal through the real gateway CLI."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('gateway_evidence_contract', ROOT / 'tests/helpers/gateway-evidence.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class DocumentationEvidence(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='gateway-evidence-contract-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for relative in ('tests/helpers/gateway-evidence.py', 'tests/helpers/gateway-runner.py',
                         'tests/helpers/ga_receipt.py', 'tests/run_gateway_regression.sh'):
            target = self.root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, target)
        (self.root / 'roles/cluster-addon/files/gateway').mkdir(parents=True)
        (self.root / 'docs/networking/gateway').mkdir(parents=True)
        (self.root / 'tests/evidence').mkdir(parents=True)
        for name in ('README.md', 'docs/technology-stack-index.md',
                     'docs/networking/gateway/operations-manual.md'):
            (self.root / name).write_text('# Accepted document\n')
        self.review = {
            'status': 'author_review_pass', 'open_defects': [],
            'reader_paths': {'novice': 'pass', 'experienced': 'pass'},
            'documents': {name: gate.digest(self.root / name) for name in
                          ('README.md', 'docs/technology-stack-index.md',
                           'docs/networking/gateway/operations-manual.md')},
        }
        self.write_review()
        self.write_sources()
        self.matrix = yaml.safe_load((ROOT / 'tests/gateway-test-matrix.yaml').read_text())
        self.patch_root = patch.object(gate, 'ROOT', self.root)
        self.patch_root.start()
        self.addCleanup(self.patch_root.stop)
        self.record_fixture()
        python = self.root / '.venv/bin/python'
        python.parent.mkdir(parents=True)
        python.write_text('#!/bin/sh\nexec ' + shlex.quote(sys.executable) + ' "$@"\n')
        python.chmod(0o700)
        ssh = self.root / 'ssh'
        ssh.write_text('#!/bin/sh\ntouch "' + str(self.root / 'ssh-called') + '"\nexit 99\n')
        ssh.chmod(0o700)

    def write_review(self):
        (self.root / 'tests/evidence/gateway-documentation-review.json').write_text(json.dumps(self.review))

    def write_sources(self, **changes):
        sources = {'directories': [{'state': 'digested'}], 'open_gaps': []}
        sources.update(changes)
        (self.root / 'tests/evidence/gateway-sources.json').write_text(json.dumps(sources))

    def record_fixture(self):
        for case in self.matrix['cases']:
            directory = self.root / 'runs' / case['module']
            directory.mkdir(parents=True, exist_ok=True)
            log = directory / 'console.log'
            log.write_text(case['success_marker'] + '\nLAB_CLEAN_VERIFY_PASS\nGATEWAY_GATE_EXIT rc=0\n')
            for suffix in ('exit', 'finalized'):
                (directory / ('state.' + suffix)).write_text('0\n')
            proof = {'module': case['module'], 'rc': 0, 'cleanup_verified': True,
                     'inputs': gate.inputs(case['module']), 'log': str(log),
                     'log_sha256': gate.digest(log), 'durable': gate.durable(log)}
            case.update(status='pass', evidence='tests/evidence/gateway-' + case['module'] + '.json')
            (self.root / case['evidence']).write_text(json.dumps(proof))
        (self.root / 'tests/gateway-test-matrix.yaml').write_text(yaml.safe_dump(self.matrix))

    def cli(self, mode):
        return subprocess.run(['bash', str(self.root / 'tests/run_gateway_regression.sh'), mode],
                              cwd=self.root, capture_output=True, text=True,
                              env=dict(os.environ, PATH=str(self.root) + ':' + os.environ['PATH']), timeout=15)

    def test_fresh_record_survives_pruning_and_rejects_tamper(self):
        case = self.matrix['cases'][0]
        original = self.root / case['evidence']
        proof = json.loads(original.read_bytes())
        with patch.object(gate, 'MATRIX', self.root / 'tests/gateway-test-matrix.yaml'), patch.object(gate, '_source_commit', return_value='a'*40):
            gate.publish(self.matrix, case, proof)
        shutil.rmtree(Path(proof['log']).parent)
        result = self.cli('status')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(original.exists())
        path = self.root / case['evidence']
        path.write_text(path.read_text() + ' ')
        self.assertNotEqual(self.cli('status').returncode, 0)

    def test_fresh_record_refuses_bad_terminal_and_failed_log_before_publication(self):
        case = self.matrix['cases'][0]
        proof = json.loads((self.root / case['evidence']).read_bytes())
        log = Path(proof['log'])
        terminal = log.parent / 'state.finalized'
        terminal.write_text('1')
        with self.assertRaises(ValueError):
            gate.publish(self.matrix, case, proof)
        terminal.write_text('0\n')
        log.write_text(log.read_text() + 'GATEWAY_FAILED\n')
        proof['log_sha256'] = gate.digest(log)
        with self.assertRaisesRegex(ValueError, 'failure'):
            gate.publish(self.matrix, case, proof)
        self.assertFalse((self.root / 'tests/evidence/gateway-runs').exists())

    def test_status_accepts_current_documents(self):
        result = self.cli('status')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('GATEWAY_MATRIX_VALIDATION_PASS', result.stdout)
        self.assertFalse((self.root / 'ssh-called').exists())

    def test_status_and_final_launcher_refuse_changed_or_missing_reviewed_document(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                path = self.root / 'README.md'
                path.write_text('unreviewed change\n')
                if missing:
                    path.unlink()
                for mode in ('status', 'full'):
                    result = self.cli(mode)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIn('GW-15', result.stderr)
                    self.assertIn('README.md', result.stderr)
                    self.assertNotIn('GATEWAY_MATRIX_VALIDATION_PASS', result.stdout)
                    self.assertFalse((self.root / 'ssh-called').exists())

    def test_missing_review_entry_is_not_an_accepted_document(self):
        del self.review['documents']['README.md']
        self.write_review()
        self.record_fixture()
        with self.assertRaisesRegex(ValueError, 'GW-15.*missing reviewed documents'):
            gate.validate(self.matrix)

    def test_open_review_defects_and_incomplete_sources_are_refused(self):
        for changes in ({'open_defects': ['unclosed']}, {'reader_paths': {'novice': 'pass'}},
                        {'status': 'pending'}):
            with self.subTest(changes=changes):
                original = copy.deepcopy(self.review)
                self.review.update(changes)
                self.write_review()
                self.record_fixture()
                with self.assertRaisesRegex(ValueError, 'GW-15'):
                    gate.validate(self.matrix)
                self.review = original
        self.write_review()
        for changes in ({'directories': []}, {'directories': [{'state': 'pending'}]},
                        {'open_gaps': ['unread source']}):
            with self.subTest(changes=changes):
                self.write_sources(**changes)
                self.record_fixture()
                with self.assertRaisesRegex(ValueError, 'GW-15'):
                    gate.validate(self.matrix)

    def test_checker_maintenance_reuses_only_exact_qualified_helpers(self):
        helpers = ('tests/helpers/gateway-evidence.py', 'tests/helpers/gateway-runner.py')
        baseline = self.root / 'before'
        for name in helpers:
            path = baseline / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('original checker\n')
        log = self.root / 'contracts.log'
        log.write_text('GATEWAY_EVIDENCE_CONTRACTS_PASS\n')
        test = self.root / 'tests/unit/test_gateway_evidence.py'
        test.parent.mkdir(parents=True)
        test.write_text('qualified contracts\n')
        current = gate.inputs('full')
        before = {name: gate.digest(baseline / name) for name in helpers}
        recorded = {**current, **before}
        maintenance = {'baseline_root': str(baseline), 'before': before,
                       'after': {name: current[name] for name in helpers},
                       'contracts': {'path': str(log), 'sha256': gate.digest(log), 'rc': 0,
                                     'test': str(test.relative_to(self.root)), 'test_sha256': gate.digest(test)}}
        proof = {'gate_maintenance': maintenance}
        path = self.root / 'tests/evidence/gateway-release-applicability.json'
        path.write_text(json.dumps(proof))
        self.assertTrue(gate.compatible_inputs(recorded, current))
        for name in (*helpers, 'roles/cluster-addon/files/gateway.py'):
            with self.subTest(changed=name):
                self.assertFalse(gate.compatible_inputs(recorded, {**current, name: 'f' * 64}))
        for field in ('before', 'after'):
            broken = copy.deepcopy(proof)
            broken['gate_maintenance'][field]['common/constants.py'] = 'f' * 64
            path.write_text(json.dumps(broken))
            self.assertFalse(gate.compatible_inputs(recorded, current))
        path.write_text(json.dumps(proof))
        for target in (log, test, baseline / helpers[0]):
            with self.subTest(tampered=str(target)):
                saved = target.read_bytes()
                target.write_text('tampered\n')
                self.assertFalse(gate.compatible_inputs(recorded, current))
                target.write_bytes(saved)
        maintenance['contracts']['rc'] = 1
        path.write_text(json.dumps(proof))
        self.assertFalse(gate.compatible_inputs(recorded, current))


if __name__ == '__main__':
    unittest.main()
