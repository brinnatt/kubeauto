"""Historical tools admission depends on reviewed inputs and accepted source."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests.helpers import tools_history


class ToolsHistoryContracts(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name)
        self.product = 'tools/FakeCli.py'
        self.mechanism = 'tests/run_tools_regression.sh'
        self.baseline = {
            tools_history.MATRIX: b'{}\n',
            tools_history.INVENTORY: b'{}\n',
            self.product: b'print("fixture")\n',
        }
        self.index = {'commit': 'a' * 40}
        self.review = {'baseline': self.index['commit'], 'inputs': {
            self.mechanism: tools_history.ga_history.sha(b'runner\n'),
        }}
        for name, content in self.baseline.items():
            self.write(name, content)
        self.write(self.mechanism, b'runner\n')
        self.write(tools_history.ga_history.INDEX, b'{}\n')
        self.write(tools_history.REVIEW, json.dumps(self.review).encode())
        paths = {*self.baseline, tools_history.ga_history.INDEX, tools_history.SHARED_TEST_GUIDE}
        for owner, name, kwargs in (
            (tools_history, 'LIFECYCLE_REVIEW_PATHS', {'new': frozenset({self.mechanism})}),
            (tools_history, 'baseline_inputs', {'return_value': (self.index, paths)}),
            (tools_history.ga_history, 'git', {'side_effect': self.git_show}),
        ):
            patcher = mock.patch.object(owner, name, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)

    def git_show(self, command, revision):
        self.assertEqual(command, 'show')
        return self.baseline[revision.split(':', 1)[1]]

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def test_removing_diagnostics_preserves_applicability(self):
        log = 'logs/old-diagnostic.log'
        self.write(log, b'old diagnostic\n')
        accepted = tools_history.current_inputs(self.root)
        (self.root / log).unlink()
        (self.root / 'logs').rmdir()
        self.assertIn(tools_history.REVIEW, accepted)
        self.assertNotIn(log, accepted)
        self.assertEqual(tools_history.current_inputs(self.root), accepted)

    def test_shared_guide_edits_preserve_tools_applicability(self):
        name = tools_history.SHARED_TEST_GUIDE
        self.write(name, b'Original guide\n')
        accepted = tools_history.current_inputs(self.root)
        self.write(name, b'Revised Elasticsearch instructions\n')
        self.assertNotIn(name, accepted)
        self.assertEqual(tools_history.current_inputs(self.root), accepted)

    def test_changed_product_matrix_or_plan_requires_scoped_review(self):
        for name, original in self.baseline.items():
            with self.subTest(name=name):
                self.write(name, b'changed\n')
                self.assertIsNone(tools_history.current_inputs(self.root))
                self.write(name, original)

    def test_modified_review_or_runner_is_refused(self):
        self.write(self.mechanism, b'changed\n')
        with self.assertRaisesRegex(ValueError, 'TOOLS_HISTORICAL_REVIEW_INPUT_CHANGED'):
            tools_history.current_inputs(self.root)
        self.review['inputs'][self.product] = '0' * 64
        self.write(tools_history.REVIEW, json.dumps(self.review).encode())
        with self.assertRaisesRegex(ValueError, 'TOOLS_HISTORICAL_REVIEW_REFUSED'):
            tools_history.current_inputs(self.root)

    def test_parameter_receipt_replacement_preserves_only_identical_accepted_plan(self):
        tool = 'FakeCli'
        prior = 'tests/evidence/tools-parameters-FakeCli.json'
        new = 'tests/evidence/gate-runs/' + 'a' * 64 + '.json'
        old_parent = dict(id='TL-PAR-01', parameter_tool=tool, status='pass', evidence=prior)
        old_row = dict(grammar={'option': '--help'}, checks=[{'test': 'fixture.test'}],
                       status='pass', evidence=[prior])
        self.baseline[tools_history.MATRIX] = json.dumps({'test_cases': [old_parent]}).encode()
        self.baseline[tools_history.INVENTORY] = json.dumps({'tools': {tool: {'parameters': [old_row]}}}).encode()
        parent = dict(old_parent, evidence=new)
        row = dict(old_row, evidence=[new])
        self.write(tools_history.MATRIX, json.dumps({'test_cases': [parent]}).encode())
        self.write(tools_history.INVENTORY, json.dumps({'tools': {tool: {'parameters': [row]}}}).encode())

        lifecycle = tools_history.tools_parameter_receipt
        record = dict(inputs={self.product: '0' * 64}, parameter_contract={'plan': lifecycle.plan_for([row])})
        with mock.patch.object(lifecycle, 'verify', return_value=record) as verify:
            inputs = tools_history.current_inputs(self.root)
            self.assertIn(new, inputs)
            verify.assert_called_once_with(self.root, new, tool)
            record['parameter_contract']['plan'] = []
            with self.assertRaisesRegex(ValueError, 'TOOLS_HISTORICAL_PARAMETER_PLAN_CHANGED'):
                tools_history.current_inputs(self.root)
            self.write(tools_history.MATRIX, json.dumps({'test_cases': [dict(parent, status='pending')]}).encode())
            self.assertIsNone(tools_history.current_inputs(self.root))
            self.assertEqual(verify.call_count, 2)
