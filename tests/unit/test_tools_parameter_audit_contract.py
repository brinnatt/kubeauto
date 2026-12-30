"""Parameter acceptance must follow actual command grammar and assertions."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest
import tempfile
import subprocess
import os
import hashlib
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('parameter_audit', ROOT/'tests/helpers/tools-parameter-audit.py')
AUDIT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AUDIT)


class ParameterAuditContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.actual = AUDIT.discover()
        cls.inventory = json.loads(AUDIT.INVENTORY.read_text())

    @mock.patch.object(AUDIT, 'verify_evidence')
    def test_inventory_matches_actual_parser_including_subcommands_and_aliases(self, _evidence):
        # Parser/schema qualification precedes current execution acceptance.
        # Evidence admission is tested separately below and by parameter-final.
        self.assertEqual(AUDIT.validate(self.inventory, self.actual), [])
        changed = copy.deepcopy(self.inventory)
        changed['tools']['CalicoPolicyCli']['parameters'].pop()
        self.assertTrue(AUDIT.validate(changed, self.actual))
        changed = copy.deepcopy(self.inventory)
        changed['tools']['NetCheckCli']['parameters'][2]['grammar']['default'] = -1
        self.assertTrue(AUDIT.validate(changed, self.actual))

    @mock.patch.object(AUDIT, 'verify_evidence')
    def test_help_or_parsing_cannot_sign_a_functional_parameter(self, _evidence):
        changed = copy.deepcopy(self.inventory)
        row = changed['tools']['NetCheckCli']['parameters'][2]
        row.update(status='pass', checks=[dict(test='help-test', assertion='option visible', kind='offline-help')],
                   evidence=['tests/evidence/help.json'])
        self.assertTrue(any('help cannot accept' in e for e in AUDIT.validate(changed, self.actual)))
        row['checks'] = []
        self.assertTrue(any('assertion missing' in e for e in AUDIT.validate(changed, self.actual)))

    def test_same_named_parameter_in_different_commands_has_distinct_identity(self):
        rows = self.actual['MyLogiBackupCli']['parameters']
        keys = [AUDIT.key(row) for row in rows]
        self.assertEqual(len(keys), len(set(keys)))
        for name in ('preflight/compression', 'backup/compression', 'timer/install/compression'):
            self.assertIn(name, keys)

    def test_contract_inputs_are_scoped_to_current_tool_and_tests(self):
        record = self.inventory['tools']['NetCheckCli']
        tests = sorted({c['test'] for row in record['parameters'] for c in row['checks']})
        paths = AUDIT.contract_input_paths('NetCheckCli', record, tests)
        self.assertIn(record['path'], paths)
        self.assertIn('tests/helpers/tools-parameter-audit.py', paths)
        self.assertIn('tests/unit/test_netcheck_parameters.py', paths)
        self.assertIn('tests/unit/test_tools_help_contract.py', paths)
        self.assertNotIn('tools/mysqltools/MyBackupCli.py', paths)
        self.assertNotIn('tools/kafka/KafkaCli.py', paths)

    def test_evidence_requires_exact_plan_executed_tests_durable_exit_and_cleanup(self):
        row=copy.deepcopy(self.inventory['tools']['NetCheckCli']['parameters'][2])
        test=row['checks'][0]['test']
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);run=root/'raw';run.mkdir()
            def write_proof(plan=None, outcome=None, omit=None):
                payload={'plan.json':json.dumps(plan if plan is not None else [dict(grammar=row['grammar'],checks=row['checks'])]),
                    'contracts.log':'OK\n','state.exit':'0\n',
                    'cleanup.log':'TOOLS_CLEAN_VERIFY_PASS scope=parameter-contracts\n',
                    'result.json':json.dumps(outcome or dict(executed=[c['test'] for c in row['checks']],skipped=0,errors=0,failures=0))}
                paths={}
                for name,body in payload.items():
                    p=run/name;p.write_text(body)
                    if name!=omit: paths[str(p.relative_to(root))]=AUDIT.sha(p)
                proof=dict(tool='NetCheckCli',rc=0,inputs={},files=paths,tests=[c['test'] for c in row['checks']])
                (root/'proof.json').write_text(json.dumps(proof))
            with mock.patch.object(AUDIT,'ROOT',root):
                write_proof();AUDIT.verify_evidence('proof.json','NetCheckCli',row)
                for options,marker in ((dict(plan=[]),'PLAN_CHANGED'),
                        (dict(outcome=dict(executed=[test],skipped=1,errors=0,failures=0)),'EXECUTION_INCOMPLETE'),
                        (dict(omit='state.exit'),'DURABLE_MISSING'),(dict(omit='cleanup.log'),'DURABLE_MISSING')):
                    write_proof(**options)
                    with self.assertRaisesRegex(ValueError,marker):
                        AUDIT.verify_evidence('proof.json','NetCheckCli',row)
                write_proof();(run/'contracts.log').write_text('tampered')
                with self.assertRaisesRegex(ValueError,'EVIDENCE_STALE'):
                    AUDIT.verify_evidence('proof.json','NetCheckCli',row)

    def test_timeout_persists_nonzero_exit_and_cannot_publish_acceptance(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'tests/unit').mkdir(parents=True)
            (root/'tests/unit/fake.py').write_text('')
            (root/'tool.py').write_text('')
            (root/'tests/helpers').mkdir(parents=True)
            (root/'tests/helpers/tools-parameter-audit.py').write_text('')
            for name in ('tools_parameter_receipt.py', 'ga_receipt.py', 'ga_history.py', 'ga_gate_result.py'):
                (root/'tests/helpers'/name).write_text('')
            (root/'tests/run_tools_regression.sh').touch()
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            subprocess.run(['git', '-C', str(root), '-c', 'user.name=fixture',
                            '-c', 'user.email=fixture@example.invalid', 'commit',
                            '--allow-empty', '-qm', 'isolated fixture'], check=True)
            inventory=root/'inventory.json'
            inventory.write_text(json.dumps(dict(tools=dict(Fake=dict(path='tool.py',parameters=[dict(
                grammar={},checks=[dict(test='tests.unit.fake.Example.test_x')])])))))
            with mock.patch.object(AUDIT,'ROOT',root), mock.patch.object(AUDIT,'INVENTORY',inventory), \
                    mock.patch.object(AUDIT.subprocess,'check_output',return_value='a'*40), \
                    mock.patch.object(AUDIT.subprocess,'run',side_effect=subprocess.TimeoutExpired('fixture',600)):
                with self.assertRaisesRegex(ValueError,'CONTRACTS_REFUSED'): AUDIT.run_contracts('Fake')
            run=next((root/'logs').iterdir())
            self.assertEqual((run/'state.exit').read_text(),'124\n')
            self.assertIn('TIMEOUT', (run/'contracts.log').read_text())
            self.assertFalse((run/'cleanup.log').exists())
            self.assertFalse((root/'tests/evidence/gate-runs').exists())

    def test_parameter_runner_publishes_only_complete_results(self):
        from tests.helpers import tools_parameter_receipt as lifecycle
        from shutil import copy2, rmtree
        import sys

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = root/'tests/helpers'
            helper.mkdir(parents=True)
            for name in ('tools-parameter-audit.py', 'tools_parameter_receipt.py',
                         'ga_receipt.py', 'ga_history.py', 'ga_gate_result.py'):
                copy2(ROOT/'tests/helpers'/name, helper/name)
            copy2(ROOT/'tests/run_tools_regression.sh', root/'tests/run_tools_regression.sh')
            (root/'tests/unit').mkdir()
            for name in ('tests/__init__.py', 'tests/unit/__init__.py'):
                (root/name).touch()
            (root/'tool.py').write_text('ANSWER = 42\n')
            test = 'tests.unit.fixture.Contract.test_behavior'
            row = dict(grammar={'dest': 'answer'}, checks=[dict(test=test)])
            (root/lifecycle.INVENTORY).write_text(json.dumps(dict(tools={
                'Fake': dict(path='tool.py', parameters=[row]),
            })))
            fixture = root/'tests/unit/fixture.py'
            fixture.write_text('import unittest, tool\nclass Contract(unittest.TestCase):\n'
                               '    def test_behavior(self): self.assertEqual(tool.ANSWER, 42)\n')
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            subprocess.run(['git', '-C', str(root), '-c', 'user.name=fixture',
                            '-c', 'user.email=fixture@example.invalid', 'commit',
                            '--allow-empty', '-qm', 'isolated fixture'], check=True)

            def execute():
                return subprocess.run(['bash', 'tests/run_tools_regression.sh', '--parameter-contracts'],
                                      cwd=root, env=dict(os.environ, PYTHON=sys.executable,
                                                         TOOLS_PARAMETER_TOOL='Fake'),
                                      capture_output=True, text=True, timeout=20)

            result = execute()
            self.assertEqual(result.returncode, 0, result.stderr)
            name = next(line.split('=', 1)[1] for line in result.stdout.splitlines()
                        if line.startswith('TOOLS_PARAMETER_RECORD path='))
            records = list((root/lifecycle.RECORDS).iterdir())
            diagnostics = next((root/'logs').iterdir())
            with mock.patch.object(AUDIT, 'ROOT', root):
                self.assertEqual(AUDIT.verify_evidence(name, 'Fake', row)['parameter_contract']['tests'], [test])
                for field in ('state.exit', 'state.finalized', 'cleanup.log'):
                    file = diagnostics/field
                    original = file.read_bytes()
                    file.write_text('1\n')
                    proof = lifecycle.verify(root, name, 'Fake')
                    contract = proof['parameter_contract']
                    with self.assertRaisesRegex(ValueError, 'terminal fence|cleanup marker'):
                        lifecycle.publish(root, 'Fake', proof['run_id'], proof['source'],
                                          proof['inputs'], contract['plan'], contract['tests'], diagnostics)
                    file.write_bytes(original)
                rmtree(root/'logs')
                AUDIT.verify_evidence(name, 'Fake', row)
                record = root/name
                original = record.read_bytes()
                record.write_bytes(original.replace(b'"exit":0', b'"exit":1'))
                with self.assertRaisesRegex(ValueError, 'digest mismatch'):
                    AUDIT.verify_evidence(name, 'Fake', row)
                record.write_bytes(original)
                (root/'tool.py').write_text('ANSWER = 0\n')
                with self.assertRaisesRegex(ValueError, 'EVIDENCE_STALE'):
                    AUDIT.verify_evidence(name, 'Fake', row)
            failure = execute()
            self.assertNotEqual(failure.returncode, 0)
            self.assertIn('PARAMETER_CONTRACTS_REFUSED', failure.stderr)
            self.assertEqual(list((root/lifecycle.RECORDS).iterdir()), records)

    def test_selected_build_uses_exact_changed_tools_and_rejects_other_sets(self):
        selected='NetCheckCli,CalicoPolicyCli,OvpnUserCli,KubePublishCli,KafkaCli,MigrationCli,StarCli'
        sources=((ROOT/'tests/run_tools_regression.sh','BUILD_SUDO='),
                 (ROOT/'tests/helpers/build-tools-rocky8.sh','[[ "$SOURCE"'))
        for path,boundary in sources:
            prefix=path.read_text().split(boundary,1)[0]
            for value,rc in ((selected,0),(selected+',MyBackupCli',0),
                             (selected+',NetCheckCli',2),('StarCli',0)):
                result=subprocess.run(['bash','-c',prefix+'\nprintf "%s\\n" "${TOOLS[@]}"',
                    str(path),'--build-only'],env=dict(os.environ,TOOLS_SELECTED=value),
                    capture_output=True,text=True,timeout=5)
                self.assertEqual(result.returncode,rc,result.stderr)
                if rc==0:self.assertEqual(result.stdout.splitlines(),value.split(','))
            result=subprocess.run(['bash','-c',prefix+'\nprintf "%s\\n" "${TOOLS[@]}"',str(path),'--build-only'],
                env=dict(os.environ,TOOLS_SELECTED='CalicoPolicyCli'),capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stdout.splitlines(),['CalicoPolicyCli'])
            result=subprocess.run(['bash','-c',prefix+'\nprintf "%s\\n" "${TOOLS[@]}"',str(path),'--build-only'],
                env=dict(os.environ,TOOLS_SELECTED='NetCheckCli'),capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stdout.splitlines(),['NetCheckCli'])
            result=subprocess.run(['bash','-c',prefix+'\nprintf "%s\\n" "${TOOLS[@]}"',str(path),'--build-only'],
                env=dict(os.environ,TOOLS_SELECTED='OvpnUserCli'),capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stdout.splitlines(),['OvpnUserCli'])
        runner=sources[0][0].read_text()
        self.assertIn("('NetCheckCli', 'netcheck-build.json')",runner)
        code='for tool, proof_name'+runner.split('for tool, proof_name',1)[1].split("if 'MigrationCli' in selected:",1)[0]
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for name in ('tools/NetCheckCli.py','tools-onefile.spec','tests/helpers/build-tools-rocky8.sh',
                         'dist/NetCheckCli-rocky8'):
                path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(name)
            exec(compile(code,'real-build-provenance','exec'),
                dict(root=root,selected={'NetCheckCli'},hashlib=hashlib,json=json))
            proof=json.loads((root/'dist/netcheck-build.json').read_text())
            self.assertIn('tools/NetCheckCli.py',proof['inputs'])
            self.assertEqual(set(proof['artifacts']),{'NetCheckCli'})


if __name__ == '__main__':
    unittest.main()
