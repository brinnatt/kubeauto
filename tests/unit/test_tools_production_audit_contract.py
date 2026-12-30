"""Evidence reuse must reject changed execution, raw bytes and durable failures."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('production_audit', ROOT/'tests/helpers/tools-production-audit.py')
GATE = importlib.util.module_from_spec(spec)
spec.loader.exec_module(GATE)


class ProductionAuditContracts(unittest.TestCase):
    def test_physical_reuse_accepts_only_kafka_builder_selection_not_backup_changes(self):
        spec=importlib.util.spec_from_file_location('physical_kafka_contract',ROOT/'tests/helpers/mysql80-physical-live.py')
        gate=importlib.util.module_from_spec(spec);spec.loader.exec_module(gate)
        name='tests/helpers/build-tools-rocky8.sh'
        before='if [[ "$TOOLS_SELECTED" == MyBackupCli || "$TOOLS_SELECTED" == StarCli ]]; then\n  echo BUILD\nfi\n'
        after=before.replace('== MyBackupCli','== MyBackupCli || "$TOOLS_SELECTED" == KafkaCli')
        with tempfile.TemporaryDirectory() as directory,mock.patch.object(gate,'ROOT',Path(directory)):
            root=Path(directory);path=root/name;path.parent.mkdir(parents=True);path.write_text(after)
            expected=hashlib.sha256(before.encode()).hexdigest();saved=root/'logs/mysql80-execution-inputs'/(expected+'.sh');saved.parent.mkdir(parents=True);saved.write_text(before)
            with mock.patch.object(gate,'inputs',side_effect=lambda:{name:gate.sha(path)}):
                self.assertTrue(gate.compatible_inputs({name:expected}))
                path.write_text(after.replace('echo BUILD','echo WRONG_BACKUP'))
                self.assertFalse(gate.compatible_inputs({name:expected}))

    def test_kafka_supplement_requires_exact_binding_clean_durable_and_current_scope(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root=Path(directory);(root/'tests/evidence').mkdir(parents=True);(root/'logs').mkdir()
            source=root/'source.py';source.write_text('new Kafka input')
            raw=root/'logs/final.log'
            clean='KAFKA_MAINTENANCE_FINAL_PASS\nKAFKA_MAINTENANCE_EXIT rc=0\nTOOLS_CLEAN_VERIFY_PASS scope=kafka-maintenance\n'
            raw.write_text(clean)
            for suffix in ('exit','finalized'):(root/('logs/state.'+suffix)).write_text('0\n')
            (root/'logs/single-stop-final.log').write_text('expected single service final stop\n')
            final=root/'tests/evidence/tools-kafka-maintenance-final-20261213.json'
            def save_final():
                final.write_text(json.dumps(dict(rc=0,inputs={'source.py':GATE.sha(source)},
                    files={str(p.relative_to(root)):GATE.sha(p) for p in (root/'logs').iterdir()})))
            save_final()
            cases=[dict(id='TL-KAF-%02d'%i,status='pass') for i in range(7,11)]
            matrix=root/'tests/tools-test-matrix.yaml'
            def save_matrix():matrix.write_text(json.dumps(dict(test_cases=cases)))
            save_matrix()
            proof=dict(rc=0,scope=[c['id'] for c in cases],inputs={'source.py':GATE.sha(source)},
                files={},reuse_bindings={'source.py':dict(previous_sha256=['old'],current_sha256=GATE.sha(source))})
            (root/'tests/evidence/tools-kafka-maintenance-20261213.json').write_text(json.dumps(proof))
            self.assertTrue(GATE.maintenance_delta_compatible('source.py','old','older-run'))
            self.assertFalse(GATE.maintenance_delta_compatible('source.py','unknown','older-run'))
            self.assertFalse(GATE.maintenance_delta_compatible('source.py','old','tools-kafka-maintenance-20261213'))
            cases[-1]['status']='pending';save_matrix()
            with self.assertRaisesRegex(ValueError,'KAFKA_MAINTENANCE_NOT_ACCEPTED'):
                GATE.maintenance_delta_compatible('source.py','old','older-run')
            cases[-1]['status']='pass';save_matrix()
            raw.write_text('tampered after cache hit')
            with self.assertRaisesRegex(ValueError,'FINAL_STALE'):
                GATE.maintenance_delta_compatible('source.py','old','older-run')
            raw.write_text(clean);(root/'logs/state.exit').write_text('1\n');save_final()
            with self.assertRaisesRegex(ValueError,'DURABLE_REFUSED'):
                GATE.maintenance_delta_compatible('source.py','old','older-run')
            (root/'logs/state.exit').write_text('0\n');raw.write_text(clean+'Traceback: error\n');save_final()
            with self.assertRaisesRegex(ValueError,'FINAL_REFUSED'):
                GATE.maintenance_delta_compatible('source.py','old','older-run')

    def test_status_cannot_accept_kafka_extension_without_its_new_parameter_final(self):
        cases=[dict(id='TL-MBK-%02d'%i,status='pending') for i in range(1,7)]
        cases += [dict(id='TL-X-%02d'%i,status='pending') for i in range(6,11)]
        cases += [dict(id='TL-KAF-%02d'%i,status='pass') for i in range(7,11)]
        cases += [dict(id='TL-PAR-12',status='pass')]
        with tempfile.TemporaryDirectory() as directory,mock.patch.object(GATE,'ROOT',Path(directory)):
            path=Path(directory)/'tests/tools-test-matrix.yaml';path.parent.mkdir()
            data=dict(test_cases=cases,kafka_maintenance=dict(accepted_delta='tests/evidence/tools-kafka-maintenance-20261213.json'))
            path.write_text(json.dumps(data))
            with mock.patch.object(GATE,'parameter_acceptance'),mock.patch.object(GATE,'verify_record',return_value=dict(scope=['TL-PAR-12'])):
                with self.assertRaisesRegex(ValueError,'KAFKA_PARAMETER_FINAL_MISSING'):GATE.status()

    def test_maintenance_delta_requires_current_final_raw_and_all_product_cases(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory)
            (root/'tests/evidence').mkdir(parents=True)
            (root/'logs').mkdir()
            source = root/'source.py'
            source.write_text('current')
            raw = root/'logs/final.log'
            raw.write_text('STARCLI_MAINTENANCE_FINAL_PASS\nSTARCLI_MAINTENANCE_EXIT rc=0\nTOOLS_CLEAN_VERIFY_PASS scope=starcli-maintenance\n')
            final = root/'tests/evidence/tools-starcli-maintenance-final-20261213.json'
            final.write_text(json.dumps(dict(rc=0, inputs={'source.py':GATE.sha(source)}, files={'logs/final.log':GATE.sha(raw)})))
            cases = [dict(id='TL-SR-%02d'%i, status='pass') for i in range(9, 13)]
            matrix = root/'tests/tools-test-matrix.yaml'
            matrix.write_text(json.dumps(dict(test_cases=cases)))
            proof = dict(rc=0, scope=[c['id'] for c in cases], inputs={'source.py':GATE.sha(source)},
                files={str(final.relative_to(root)):GATE.sha(final)},
                reuse_bindings={'source.py':dict(previous_sha256=['old'], current_sha256=GATE.sha(source))})
            (root/'tests/evidence/tools-starcli-maintenance-20261213.json').write_text(json.dumps(proof))
            self.assertTrue(GATE.maintenance_delta_compatible('source.py', 'old', 'parent'))
            with mock.patch.object(GATE.yaml, 'safe_load', side_effect=AssertionError('cached matrix reparsed')):
                self.assertTrue(GATE.maintenance_delta_compatible('source.py', 'old', 'parent'))
            raw.write_text('changed after cache hit')
            with self.assertRaisesRegex(ValueError, 'FINAL_STALE'):
                GATE.maintenance_delta_compatible('source.py', 'old', 'parent')
            raw.write_text('STARCLI_MAINTENANCE_FINAL_PASS\nSTARCLI_MAINTENANCE_EXIT rc=0\nTOOLS_CLEAN_VERIFY_PASS scope=starcli-maintenance\n')
            self.assertFalse(GATE.maintenance_delta_compatible('source.py', 'unknown', 'parent'))
            cases[-1]['status'] = 'pending'
            matrix.write_text(json.dumps(dict(test_cases=cases)))
            with self.assertRaisesRegex(ValueError, 'NOT_ACCEPTED'):
                GATE.maintenance_delta_compatible('source.py', 'old', 'parent')
            cases[-1]['status'] = 'pass'
            matrix.write_text(json.dumps(dict(test_cases=cases)))
            raw.write_text('corrupted')
            with self.assertRaisesRegex(ValueError, 'FINAL_STALE'):
                GATE.maintenance_delta_compatible('source.py', 'old', 'parent')

    def test_tls_reuse_checks_accepted_maintenance_even_after_cache_hit(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory)
            (root/'tests/evidence').mkdir(parents=True)
            (root/'logs').mkdir()
            name = 'tools/mysqltools/MigrationCli.py'
            source = root/name
            source.parent.mkdir(parents=True)
            source.write_text('unchanged TLS product')
            helper_name = 'tests/helpers/tools-production-audit.py'
            helper = root/helper_name
            helper.parent.mkdir(parents=True)
            helper.write_text('accepted maintenance supplement')
            raw = root/'logs/tls.log'
            markers = ['MIGRATION_TLS_MODES_PASS', 'MIGRATION_TLS_REFUSAL_PASS auth_sent=0',
                       'TOOLS_CLEAN_VERIFY_PASS scope=migration stage=full',
                       'TOOLS_MIGRATION_EXIT rc=0', 'TOOLS_HELP_OPTIONS_PASS tools=11 pages=32 options=392']
            raw.write_text('\n'.join(markers))
            (root/'logs/tls.exit').write_text('0\n')
            tls_scope = ['TL-MIG-%02d'%i for i in range(1, 6)]+['TL-PAR-04','TL-PAR-07','TL-X-10']
            maintenance_scope = ['TL-SR-%02d'%i for i in range(9, 13)]
            cases = [dict(id=i, status='pass') for i in tls_scope+maintenance_scope]
            matrix = root/'tests/tools-test-matrix.yaml'
            matrix.write_text(json.dumps(dict(test_cases=cases)))
            tls = dict(rc=0, scope=tls_scope, markers=markers,
                inputs={name:GATE.sha(source), helper_name:'original-helper'},
                files={'logs/tls.log':GATE.sha(raw), 'logs/tls.exit':GATE.sha(root/'logs/tls.exit')},
                reuse_bindings={name:dict(previous_sha256=['original-product'], current_sha256=GATE.sha(source))})
            (root/('tests/evidence/'+GATE.TLS_DELTA+'.json')).write_text(json.dumps(tls))
            final_raw = root/'logs/final.log'
            final_raw.write_text('STARCLI_MAINTENANCE_FINAL_PASS\nSTARCLI_MAINTENANCE_EXIT rc=0\nTOOLS_CLEAN_VERIFY_PASS scope=starcli-maintenance\n')
            final = root/'tests/evidence/tools-starcli-maintenance-final-20261213.json'
            final.write_text(json.dumps(dict(rc=0, inputs={name:GATE.sha(source)}, files={'logs/final.log':GATE.sha(final_raw)})))
            supplement = dict(rc=0, scope=maintenance_scope, inputs={helper_name:GATE.sha(helper)},
                files={str(final.relative_to(root)):GATE.sha(final)},
                reuse_bindings={helper_name:dict(previous_sha256=['original-helper'], current_sha256=GATE.sha(helper))})
            (root/'tests/evidence/tools-starcli-maintenance-20261213.json').write_text(json.dumps(supplement))
            self.assertTrue(GATE.tls_delta_compatible(name, 'original-product', 'other'))
            with mock.patch.object(GATE.yaml, 'safe_load', side_effect=AssertionError('cached matrix reparsed')):
                self.assertTrue(GATE.tls_delta_compatible(name, 'original-product', 'other'))
            cases[-1]['status']='pending'; matrix.write_text(json.dumps(dict(test_cases=cases)))
            with self.assertRaisesRegex(ValueError, 'MAINTENANCE_NOT_ACCEPTED'):
                GATE.tls_delta_compatible(name, 'original-product', 'other')
            cases[-1]['status']='pass'; matrix.write_text(json.dumps(dict(test_cases=cases)))
            self.assertTrue(GATE.tls_delta_compatible(name, 'original-product', 'other'))
            final_raw.write_text('changed after cached TLS success')
            with self.assertRaisesRegex(ValueError, 'MAINTENANCE_FINAL_STALE'):
                GATE.tls_delta_compatible(name, 'original-product', 'other')

    def test_reopened_aggregate_preserves_old_delta_but_not_pending_product_or_changed_raw(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE,'ROOT',Path(directory)):
            root=Path(directory)
            source=root/'tools/starrocks/StarCli.py';source.parent.mkdir(parents=True);source.write_text('current')
            raw=root/'logs/accepted.log';raw.parent.mkdir();raw.write_text('original result')
            durable=root/'logs/accepted.exit';durable.write_text('0\n')
            path=root/('tests/evidence/'+GATE.STARCLI_DELTA+'.json');path.parent.mkdir(parents=True)
            path.write_text(json.dumps(dict(rc=0,scope=['TL-SR-01','TL-PAR-12'],
                inputs={'tools/starrocks/StarCli.py':GATE.sha(source)},
                files={'logs/accepted.log':GATE.sha(raw),'logs/accepted.exit':GATE.sha(durable)},
                reuse_bindings={'tools/starrocks/StarCli.py':dict(previous_sha256=['old'],current_sha256=GATE.sha(source))})))
            matrix=root/'tests/tools-test-matrix.yaml'
            def save(state):matrix.write_text(json.dumps(dict(test_cases=[
                dict(id='TL-SR-01',status=state),dict(id='TL-PAR-12',status='pending')])))
            save('pass')
            self.assertTrue(GATE.starcli_delta_compatible('tools/starrocks/StarCli.py','old','other'))
            save('pending')
            with self.assertRaisesRegex(ValueError,'STARCLI_DELTA_NOT_ACCEPTED'):
                GATE.starcli_delta_compatible('tools/starrocks/StarCli.py','old','other')
            save('pass');raw.write_text('changed')
            with self.assertRaises(ValueError):
                GATE.starcli_delta_compatible('tools/starrocks/StarCli.py','old','other')

    def test_tls_maintenance_cannot_reuse_only_the_old_aggregate_final(self):
        cases = [dict(id='TL-MBK-%02d'%n,status='pending') for n in range(1,7)]
        cases += [dict(id=i,status='pending') for i in ('TL-X-09','TL-X-10')]
        cases.append(dict(id='TL-PAR-12',status='pass'))
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE,'ROOT',Path(directory)):
            matrix = Path(directory)/'tests/tools-test-matrix.yaml'
            matrix.parent.mkdir()
            data = dict(test_cases=cases, parameter_tls_maintenance=dict(review_status='approved'))
            matrix.write_text(json.dumps(data))
            with mock.patch.object(GATE, 'verify_record', return_value=dict(scope=['TL-PAR-12'])):
                with self.assertRaisesRegex(ValueError, 'MAINTENANCE_FINAL_MISSING'):
                    GATE.status()
                data['parameter_tls_maintenance']['final_evidence']='tests/evidence/new-final.json'
                matrix.write_text(json.dumps(data))
                with self.assertRaisesRegex(ValueError, 'MAINTENANCE_FINAL_REFUSED'):
                    GATE.status()

    def test_tls_delta_requires_exact_binding_clean_raw_and_accepted_scope(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory)
            source = 'tools/mysqltools/MigrationCli.py'
            path = root/source
            path.parent.mkdir(parents=True)
            path.write_text('current')
            raw = root/'logs/tls.log'
            raw.parent.mkdir()
            markers = ['MIGRATION_TLS_MODES_PASS', 'MIGRATION_TLS_REFUSAL_PASS auth_sent=0',
                       'TOOLS_CLEAN_VERIFY_PASS scope=migration stage=full',
                       'TOOLS_MIGRATION_EXIT rc=0', 'TOOLS_HELP_OPTIONS_PASS tools=11 pages=32 options=392']
            raw.write_text('\n'.join(markers))
            durable = root/'logs/tls.exit'
            durable.write_text('0\n')
            scope = ['TL-MIG-%02d'%n for n in range(1, 6)]+['TL-PAR-04','TL-PAR-07','TL-X-10']
            matrix = root/'tests/tools-test-matrix.yaml'
            matrix.parent.mkdir()
            cases = [dict(id=i,status='pass') for i in scope]
            def save_matrix(): matrix.write_text(json.dumps(dict(test_cases=cases)))
            save_matrix()
            proof = dict(rc=0, scope=scope, markers=markers,
                         inputs={source:GATE.sha(path)},
                         files={'logs/tls.log':GATE.sha(raw),'logs/tls.exit':GATE.sha(durable)},
                         reuse_bindings={source:dict(previous_sha256=['accepted'],current_sha256=GATE.sha(path))})
            record = root/('tests/evidence/'+GATE.TLS_DELTA+'.json')
            record.parent.mkdir()
            def save(): record.write_text(json.dumps(proof))
            save()
            self.assertTrue(GATE.tls_delta_compatible(source, 'accepted', 'parameter:Other'))
            self.assertFalse(GATE.tls_delta_compatible(source, 'unknown', 'parameter:Other'))
            self.assertFalse(GATE.tls_delta_compatible(source, 'accepted', GATE.TLS_DELTA))
            matrix_name = 'tests/tools-test-matrix.yaml'
            matrix_bytes = matrix.read_bytes()
            proof['inputs'][matrix_name] = GATE.sha(matrix)
            proof['reuse_bindings'][matrix_name] = dict(
                previous_sha256=['accepted-matrix'], current_sha256=GATE.sha(matrix))
            save()
            self.assertTrue(GATE.tls_delta_compatible(matrix_name, 'accepted-matrix', GATE.STARCLI_DELTA))
            self.assertFalse(GATE.tls_delta_compatible(matrix_name, 'unknown-matrix', GATE.STARCLI_DELTA))
            matrix.write_bytes(matrix_bytes+b'\n')
            self.assertFalse(GATE.tls_delta_compatible(matrix_name, 'accepted-matrix', GATE.STARCLI_DELTA))
            matrix.write_bytes(matrix_bytes)
            raw.write_text('tampered')
            with self.assertRaisesRegex(ValueError, 'TLS_DELTA_STALE'):
                GATE.tls_delta_compatible(source, 'accepted', 'parameter:Other')
            raw.write_text('\n'.join(markers))
            cases[0]['status']='pending'; save_matrix()
            with self.assertRaisesRegex(ValueError, 'TLS_DELTA_NOT_ACCEPTED'):
                GATE.tls_delta_compatible(source, 'accepted', 'parameter:Other')
            cases[0]['status']='pass'; save_matrix()
            proof['markers']=markers[:-1]; save()
            with self.assertRaisesRegex(ValueError, 'TLS_DELTA_MARKERS_INCOMPLETE'):
                GATE.tls_delta_compatible(source, 'accepted', 'parameter:Other')
            proof['markers']=markers; save(); durable.write_text('1\n')
            proof['files']['logs/tls.exit']=GATE.sha(durable); save()
            with self.assertRaisesRegex(ValueError, 'DURABLE_REFUSED'):
                GATE.tls_delta_compatible(source, 'accepted', 'parameter:Other')

    def test_final_launcher_calls_the_real_read_only_admission(self):
        launcher = (ROOT/'tests/run_tools_regression.sh').read_text()
        header, branch = GATE.launcher_execution(launcher, '--parameter-final')
        self.assertIn('source "$ROOT/tests/helpers/ga_gate_result.sh"', branch)
        self.assertIn('run-durable-gate.sh', branch)
        self.assertIn('TOOLS_PARAMETERS_FINAL_EXIT', branch)
        self.assertIn('ga_gate_inputs', branch)
        self.assertIn('ga_gate_record', branch)
        self.assertIn('TOOLS_ALL_PARAMETERS_ACCEPTANCE_PASS', branch)
        self.assertIn('TOOLS_CLEAN_VERIFY_PASS scope=all-tools-parameter-acceptance', branch)
        self.assertIn('set -euo pipefail', header)
        # Exercise the actual shell entry point with a pending business item.
        # Copy the real helper so its root resolves to this isolated fixture.
        import os
        import shutil
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/'tests/helpers').mkdir(parents=True)
            (root/'logs').mkdir()
            subprocess.run(['git', 'init', '-q', directory], check=True)
            subprocess.run(['git', '-C', directory, '-c', 'user.name=fixture',
                            '-c', 'user.email=fixture@example.invalid', 'commit', '-qm', 'fixture', '--allow-empty'], check=True)
            for name in ('tests/run_tools_regression.sh', 'tests/helpers/tools-production-audit.py',
                         'tests/helpers/ga_gate_result.sh', 'tests/helpers/ga_gate_result.py',
                         'tests/helpers/ga_receipt.py', 'tests/helpers/run-durable-gate.sh',
                         'tests/helpers/tools-parameter-audit.py', 'tests/tools-parameter-coverage.json'):
                shutil.copy2(ROOT/name, root/name)
            cases = [dict(id='TL-PAR-%02d'%n, parameter_tool='tool'+str(n), status='pass')
                     for n in range(1, 12)]
            cases += [dict(id='TL-CAL-03', status='pending'), dict(id='TL-PAR-12', status='pending')]
            (root/'tests/tools-test-matrix.yaml').write_text(json.dumps(dict(test_cases=cases)))
            result = subprocess.run(['bash', str(root/'tests/run_tools_regression.sh'), '--parameter-final'],
                                    env=dict(os.environ, PYTHON=sys.executable, KUBEAUTO_LOG_DIR=directory),
                                    capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('TOOLS_PARAMETER_FINAL_PREREQUISITES_REFUSED TL-CAL-03', result.stdout + result.stderr)
        self.assertNotIn('TOOLS_CLEAN_VERIFY_PASS', result.stdout)

    def test_parameter_final_refuses_missing_business_or_stale_current_evidence(self):
        parents=[dict(id='TL-PAR-%02d'%n,parameter_tool='tool'+str(n),status='pass') for n in range(1,12)]
        cases=parents+[dict(id='TL-X-10',status='pending'),dict(id='TL-PAR-12',status='pending')]
        with tempfile.TemporaryDirectory() as directory,mock.patch.object(GATE,'ROOT',Path(directory)):
            path=Path(directory)/'tests/tools-test-matrix.yaml';path.parent.mkdir()
            (path.parent/'tools-parameter-coverage.json').write_text(json.dumps(
                dict(tools={p['parameter_tool']: dict(parameters=[{}]) for p in parents})))
            def save():path.write_text(json.dumps(dict(test_cases=cases)))
            save()
            with mock.patch.object(GATE,'status') as status,mock.patch.object(GATE,'audit') as audit:
                with self.assertRaisesRegex(ValueError,'PREREQUISITES_REFUSED'):GATE.parameter_final()
                status.assert_not_called();audit.assert_not_called()
                cases[-2]['status']='pass';save();status.side_effect=ValueError('stale current evidence')
                with self.assertRaisesRegex(ValueError,'stale current evidence'):GATE.parameter_final()
                audit.assert_not_called()
                status.side_effect=None;GATE.parameter_final();audit.assert_called_once()
                cases.pop(0);save()
                with self.assertRaisesRegex(ValueError,'PREREQUISITES_REFUSED'):GATE.parameter_final()

    def test_parameter_parent_requires_current_rows_and_accepted_owning_business(self):
        parent=dict(id='TL-PAR-01',tool='cross-tool',parameter_tool='NetCheckCli',status='pass',evidence='proof')
        business=dict(id='TL-NET-03',tool='NetCheckCli',status='pass')
        module=mock.Mock()
        module.validate.return_value=[]
        row=dict(status='pass',evidence=['proof'])
        with tempfile.TemporaryDirectory() as directory:
            module.INVENTORY=Path(directory)/'inventory.json'
            def save():module.INVENTORY.write_text(json.dumps({'tools':{'NetCheckCli':{'parameters':[row]}}}))
            save()
            with mock.patch.object(GATE.importlib.util,'module_from_spec',return_value=module), \
                    mock.patch.object(GATE.importlib.util,'spec_from_file_location') as spec:
                GATE.parameter_acceptance({'test_cases':[parent,business]})
                business['status']='pending'
                with self.assertRaisesRegex(ValueError,'PARENT_REFUSED'):GATE.parameter_acceptance({'test_cases':[parent,business]})
                business['status']='pass';row['status']='pending';save()
                with self.assertRaisesRegex(ValueError,'PARENT_REFUSED'):GATE.parameter_acceptance({'test_cases':[parent,business]})
                row['status']='pass';save();module.validate.return_value=['stale product SHA']
                with self.assertRaisesRegex(ValueError,'CURRENT_EVIDENCE_REFUSED'):GATE.parameter_acceptance({'test_cases':[parent,business]})
    def test_parameter_live_acceptance_requires_declared_scope_and_raw_verification(self):
        with tempfile.TemporaryDirectory() as directory,mock.patch.object(GATE,'ROOT',Path(directory)):
            path=Path(directory)/'tests/tools-test-matrix.yaml';path.parent.mkdir()
            owner='tools-netcheck-parameters-20261128'
            cases=[dict(id='TL-NET-03',status='pass',evidence='tests/evidence/'+owner+'.json')]
            cases += [dict(id='TL-MBK-%02d'%n,status='pending') for n in range(1,7)]
            cases += [dict(id=key,status='pending') for key in ('TL-X-09','TL-X-10')]
            path.write_text(json.dumps(dict(test_cases=cases)))
            with mock.patch.object(GATE,'verify_record',return_value=dict(scope=GATE.PARAMETER_LIVE_RECORDS[owner])) as verify:
                GATE.status();verify.assert_called_once_with(owner)
                verify.return_value=dict(scope=['TL-NET-03'])
                with self.assertRaisesRegex(ValueError,'SCOPE_REFUSED'):GATE.status()
                verify.side_effect=ValueError('TOOLS_AUDIT_STALE')
                with self.assertRaisesRegex(ValueError,'AUDIT_STALE'):GATE.status()

    def test_mysql_final_metadata_reuse_requires_exact_snapshot_and_execution_binding(self):
        with tempfile.TemporaryDirectory() as directory,mock.patch.object(GATE,'ROOT',Path(directory)):
            root=Path(directory)
            for name in (GATE.AUDIT,'tests/helpers/tools-production-audit.py'):
                path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('current metadata')
                old='accepted metadata';digest=hashlib.sha256(old.encode()).hexdigest()
                with self.assertRaisesRegex(ValueError,'SNAPSHOT_MISSING'):
                    GATE.compatible_file(name,digest,GATE.FINAL)
                saved=root/'logs/tools-execution-inputs'/(digest+Path(name).suffix);saved.parent.mkdir(parents=True,exist_ok=True)
                saved.write_text(old)
                GATE.compatible_file(name,digest,GATE.FINAL)
                saved.write_text('tampered')
                with self.assertRaisesRegex(ValueError,'SNAPSHOT_MISSING'):
                    GATE.compatible_file(name,digest,GATE.FINAL)
            name='tools/mysqltools/MyBackupCli.py'
            path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('changed product')
            digest=hashlib.sha256(b'accepted product').hexdigest()
            (root/'logs/tools-execution-inputs'/(digest+'.py')).write_text('accepted product')
            with self.assertRaisesRegex(ValueError,'AUDIT_STALE'):
                GATE.compatible_file(name,digest,GATE.FINAL)

    def test_physical_reuse_allows_only_build_selection_and_unrelated_dispatch_changes(self):
        physical=GATE.physical_module()
        names=['tests/helpers/build-tools-rocky8.sh','tests/run_tools_regression.sh']
        with tempfile.TemporaryDirectory() as directory,mock.patch.object(physical,'ROOT',Path(directory)),mock.patch.object(physical,'FILES',names):
            root=Path(directory);snapshots=root/'logs/mysql80-execution-inputs';snapshots.mkdir(parents=True)
            recorded={}
            for name in names:
                before=(ROOT/name).read_text()
                for selection in ('OvpnUserCli', 'NetCheckCli', 'CalicoPolicyCli', 'StarCli',
                        'NetCheckCli,CalicoPolicyCli,OvpnUserCli,KubePublishCli,KafkaCli,MigrationCli,StarCli'):
                    before=before.replace(' || "$TOOLS_SELECTED" == '+selection+' ||',' ||')
                if name.endswith('run_tools_regression.sh'):
                    before=before.replace('PARAMETER_TOOL','UNRELATED_PARAMETER_TOOL')
                before=before.encode()
                expected=hashlib.sha256(before).hexdigest();recorded[name]=expected
                (snapshots/(expected+'.sh')).write_bytes(before)
                path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text((ROOT/name).read_text())
            self.assertTrue(physical.compatible_inputs(recorded))
            for name,old,new in ((names[0],'PyInstaller==6.16.0','PyInstaller==6.17.0'),
                                  (names[1],'set -euo pipefail','set +e'),
                                  (names[1],'physical80-*','physical80-bypassed')):
                path=root/name;original=path.read_text()
                if old=='PyInstaller==6.16.0':
                    old='PRIMARY_IMAGE=';new='WRONG_IMAGE='
                self.assertIn(old,original)
                path.write_text(original.replace(old,new,1))
                self.assertFalse(physical.compatible_inputs(recorded),name)
                path.write_text(original)

    def test_supply_chain_runbook_reuse_accepts_only_explicit_host_notes(self):
        name = 'tests/README.md'; owner = 'mysql80-binary-supply-chain-20261125'
        old = 'Rocky Linux 8.10（131）\n仍使用 131 与 .122.216，两端实际\nSHA256 unchanged\n每轮 `logs/mysql-backups-example`\n'
        current = old.replace('Rocky Linux 8.10（131）', 'Rocky Linux 8.10（137；既有已接受证据来自 131）', 1)
        current = current.replace('仍使用 131 与 .122.216，两端实际', '后续使用 137 与 .122.216；既有已接受的 131 独立证据保留原身份。两端实际', 1)
        current = current.replace('每轮 `logs/mysql-backups-', GATE.NATIVE_HOST_NOTE+'每轮 `logs/mysql-backups-', 1)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory); path = root/name; path.parent.mkdir(); path.write_text(current)
            expected = hashlib.sha256(old.encode()).hexdigest()
            snapshot = root/'logs/mysql80-execution-inputs'/(expected+'.md'); snapshot.parent.mkdir(parents=True); snapshot.write_text(old)
            GATE.compatible_file(name, expected, owner)
            path.write_text(current.replace('SHA256 unchanged', 'SHA256 changed'))
            with self.assertRaisesRegex(ValueError, 'AUDIT_STALE'):
                GATE.compatible_file(name, expected, owner)

    def test_native_host_relocation_preserves_old_identity_and_refuses_other_changes(self):
        name = 'tests/helpers/mysql80-binary-live.py'
        current = (ROOT/name).read_text()
        old = current.replace("'root@192.168.47.137'", "'root@192.168.47.131'", 1)
        self.assertNotEqual(old, current)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory); path = root/name; path.parent.mkdir(parents=True); path.write_text(current)
            expected = hashlib.sha256(old.encode()).hexdigest()
            saved = root/'logs/mysql80-execution-inputs'/(expected+'.py'); saved.parent.mkdir(parents=True); saved.write_text(old)
            for owner in ('mysql80-binary-standalone', 'mysql80-binary-primary-replica', 'mysql80-binary-dual-primary'):
                GATE.compatible_file(name, expected, owner)
            for changed in (current.replace("'8.10'", "'8.9'", 1),
                            current.replace("'root@192.168.47.137'", "'root@192.168.122.1'", 1),
                            current.replace('fixture.seed(); fixture.lifecycle()', 'fixture.seed()')):
                path.write_text(changed)
                with self.assertRaisesRegex(ValueError, 'AUDIT_STALE'):
                    GATE.compatible_file(name, expected, 'mysql80-binary-dual-primary')

    def test_physical_host_relocation_reuses_exact_scope_and_rejects_fixture_changes(self):
        physical = GATE.physical_module()
        name = 'tests/helpers/mysql80-physical-live.py'
        test = 'tests/unit/test_mysql80_physical_contract.py'
        current = (ROOT/name).read_text(); contract = (ROOT/test).read_text()
        old = current.replace("'root@192.168.47.137'", "'root@192.168.47.131'", 1)
        old = old.replace("if compatible_inputs(saved['inputs']) and", "if saved['inputs'] == inputs() and")
        old_contract = contract.replace('root@192.168.47.137', 'root@192.168.47.131', 1)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(physical, 'ROOT', Path(directory)), \
                mock.patch.object(physical, 'FILES', [name, test]):
            root = Path(directory); snapshots = root/'logs/mysql80-execution-inputs'; snapshots.mkdir(parents=True)
            recorded = {}
            for n, before, after in ((name, old, current), (test, old_contract, contract)):
                path = root/n; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(after)
                digest = hashlib.sha256(before.encode()).hexdigest(); recorded[n] = digest
                (snapshots/(digest+'.py')).write_text(before)
            self.assertTrue(physical.compatible_inputs(recorded))
            (root/name).write_text(current.replace("for mode in ('host', 'container')", "for mode in ('host',)"))
            self.assertFalse(physical.compatible_inputs(recorded))
            (root/name).write_text(current)
            (root/test).write_text(contract.replace("('8.0.33', '8.0.46')", "('8.0.33',)"))
            self.assertFalse(physical.compatible_inputs(recorded))

    def test_native_port_probe_accepts_time_wait_but_refuses_a_live_listener(self):
        import ast
        import socket
        source = ast.parse((ROOT/'tests/helpers/mysql80-binary-live.py').read_text())
        fixture = next(node for node in source.body if isinstance(node, ast.ClassDef) and node.name == 'Fixture')
        setup = next(node for node in fixture.body if isinstance(node, ast.FunctionDef) and node.name == 'setup')
        # Compile the actual setup preflight, without starting MySQL, chown or
        # systemd. A separate reimplementation would miss this precise defect.
        statement = next(node for node in ast.walk(setup) if isinstance(node, ast.With)
                         and ast.unparse(node.items[0].context_expr) == 'socket.socket()')
        code = compile(ast.fix_missing_locations(ast.Module(body=[statement], type_ignores=[])), '<actual-port-probe>', 'exec')
        def probe(port):
            exec(code, {'socket': socket, 'port': port})
        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(('127.0.0.1', 0)); listener.listen()
            port = listener.getsockname()[1]
            with self.assertRaises(OSError): probe(port)
            with socket.socket() as client:
                client.connect(('127.0.0.1', port))
                connection, _ = listener.accept()
                with connection:
                    connection.shutdown(socket.SHUT_WR)
                    self.assertEqual(client.recv(1), b'')
        with socket.socket() as old_probe:
            with self.assertRaises(OSError): old_probe.bind(('127.0.0.1', port))
        probe(port)

    def test_native_evidence_reuse_allows_only_the_exact_port_and_guard_repair(self):
        name = 'tests/helpers/mysql80-binary-live.py'
        current = (ROOT/name).read_text()
        self.assertIn(GATE.NATIVE_PORT_NEW, current)
        self.assertIn(GATE.NATIVE_GUARD_NEW, current)
        old = current.replace(GATE.NATIVE_PORT_NEW, GATE.NATIVE_PORT_OLD, 1).replace(GATE.NATIVE_GUARD_NEW, GATE.NATIVE_GUARD_OLD, 1)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory); path = root/name; path.parent.mkdir(parents=True); path.write_text(current)
            expected = hashlib.sha256(old.encode()).hexdigest()
            saved = root/'logs/mysql80-execution-inputs'/(expected+'.py'); saved.parent.mkdir(parents=True); saved.write_text(old)
            for owner in ('mysql80-binary-standalone', 'mysql80-binary-primary-replica'):
                GATE.compatible_file(name, expected, owner)
            with self.assertRaisesRegex(ValueError, 'AUDIT_STALE'):
                GATE.compatible_file(name, expected, 'mysql80-binary-dual-primary')
            path.write_text(current.replace('fixture.seed(); fixture.lifecycle()', 'fixture.seed()'))
            with self.assertRaisesRegex(ValueError, 'AUDIT_STALE'):
                GATE.compatible_file(name, expected, 'mysql80-binary-primary-replica')

    def test_verify_final_requires_fresh_business_cleanup_and_terminal_facts(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory)
            logs = root / 'logs'
            logs.mkdir()
            raw = logs / 'mysql-backups-full-contract.log'
            markers = [
                'MYSQL_BACKUP_RELEASE_PASS stage=full',
                'MYBACKUP_NATIVE_BACKUP_PASS',
                'MYBACKUP_NATIVE_PREPARE_PASS',
                'MYBACKUP_RESTORE_READBACK_PASS',
            ]
            for version in ('8.0.46', '8.4.4', '9.2.0'):
                markers.extend('MYLOGI_{}_PASS version={}'.format(kind, version)
                               for kind in ('NATIVE_ARCHIVE_DIAGNOSTICS', 'REAL_TIMER_EXECUTION',
                                            'RESTORE_READBACK'))
            markers.extend('MYSQL_BACKUP_PORTABILITY_PASS runtime={} tools=2'.format(runtime)
                           for runtime in ('rocky8', 'debian12', 'ubuntu24'))
            raw.write_text('\n'.join(markers + [
                'MYSQL_BACKUP_RELEASE_EXIT rc=0',
                'TOOLS_CLEAN_VERIFY_PASS scope=mysql-backup-release',
            ]) + '\n')
            raw.with_suffix('.exit').write_text('0\n')
            raw.with_suffix('.finalized').write_text('0\n')
            raw.with_suffix('.remote-status').write_text('0 0\n')
            raw.with_suffix('.evidence.tar.gz').write_bytes(b'archive')
            with mock.patch.object(GATE, 'audit', side_effect=AssertionError('admission already ran')):
                self.assertEqual(GATE.verify_final(raw), markers)
                complete = raw.read_text()
                for missing in (markers[-1], 'TOOLS_CLEAN_VERIFY_PASS', 'MYSQL_BACKUP_RELEASE_EXIT'):
                    with self.subTest(missing=missing):
                        raw.write_text('\n'.join(line for line in complete.splitlines() if missing not in line))
                        with self.assertRaisesRegex(ValueError, 'TOOLS_FINAL_MARKERS_REFUSED'):
                            GATE.verify_final(raw)
                raw.write_text(complete)
                for suffix, reason in (('.exit', 'DURABLE'), ('.finalized', 'DURABLE'),
                                       ('.remote-status', 'REMOTE')):
                    with self.subTest(suffix=suffix):
                        fence = raw.with_suffix(suffix)
                        original = fence.read_bytes()
                        fence.write_text('1\n')
                        with self.assertRaisesRegex(ValueError, 'TOOLS_FINAL_' + reason + '_REFUSED'):
                            GATE.verify_final(raw)
                        fence.write_bytes(original)
                raw.with_suffix('.evidence.tar.gz').unlink()
                with self.assertRaisesRegex(ValueError, 'TOOLS_FINAL_ARCHIVE_MISSING'):
                    GATE.verify_final(raw)

    def test_status_rejects_stale_accepted_mybackup_contract_before_summary(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE,'ROOT',Path(directory)):
            path=Path(directory)/'tests/tools-test-matrix.yaml';path.parent.mkdir()
            cases=[{'id':'TL-MBK-%02d'%n,'status':'pass'} for n in range(1,7)]
            cases.append({'id':'TL-X-06','status':'pass'})
            cases += [{'id':key,'status':'pending'} for key in ('TL-X-09','TL-X-10')]
            path.write_text(json.dumps({'test_cases':cases}))
            with mock.patch.object(GATE,'verify_record') as verify:
                GATE.status()
                self.assertEqual([call.args[0] for call in verify.call_args_list],
                    ['mysql-backup-portability-20261125',GATE.NATIVE_CONTRACT,'mysql84-physical-requal-20261125',
                     'tools-supply-chain-parameters-20261128'])
                verify.side_effect=ValueError('TOOLS_AUDIT_RAW_STALE')
                with self.assertRaisesRegex(ValueError,'RAW_STALE'):GATE.status()

    def test_requalified_migration_record_can_replace_missing_historical_runtime_logs(self):
        owner = 'tools-migration-native-20261128'
        name = 'logs/tools-migration-native-20261128-103045.log'
        expected = 'e373bef12312af0a63bc7734b8e1f537e19d98b76684ff57470ae8e069a4446e'
        with mock.patch.object(GATE, 'verify_record', return_value={'scope': ['TL-MIG-01']}):
            GATE.compatible_file(name, expected, owner)
        with mock.patch.object(GATE, 'verify_record', side_effect=ValueError('stale replacement')):
            with self.assertRaisesRegex(ValueError, 'TOOLS_AUDIT_SNAPSHOT_MISSING'):
                GATE.compatible_file(name, expected, owner)

    def test_migration_fixture_isolation_preserves_all_original_rejection_assertions(self):
        name='tests/unit/test_tools_evidence_dependency_contract.py'
        current=(ROOT/name).read_text()
        isolated=(
            '            # A deterministic input-binding fixture must not inherit another\n'
            "            # product's current acceptance state from the working checkout.\n"
            "            for case in matrix['test_cases']:\n"
            "                if case['id'].startswith(('TL-MIG-', 'TL-X-')):\n"
            "                    case['status'] = 'pass'\n")
        old=current.replace(isolated,'',1)
        self.assertNotEqual(old,current)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE,'ROOT',Path(directory)):
            root=Path(directory);path=root/name;path.parent.mkdir(parents=True);path.write_text(current)
            expected=hashlib.sha256(old.encode()).hexdigest()
            saved=root/'logs/tools-execution-inputs'/(expected+'.py');saved.parent.mkdir(parents=True);saved.write_text(old)
            GATE.compatible_file(name,expected,'tools-migration-endpoint-full-20261125')
            path.write_text(current.replace('MIGRATION_FINAL_DURABLE_REFUSED','WRONG_REJECTION'))
            with self.assertRaisesRegex(ValueError,'AUDIT_STALE'):
                GATE.compatible_file(name,expected,'tools-migration-endpoint-full-20261125')

    def test_mysql_runbook_and_inventory_count_change_do_not_resign_starmigrt(self):
        before='The tools matrix contains 78 scenarios (77 applicable and one not applicable) plus a 112-item\nSTARMIGRT commands unchanged\n'
        after='每轮 `logs/mysql-backups-example` evidence\n## Failure and root-cause protocol\nold shared governance\n## China image-source contract\nsource unchanged\n'
        old=before+after
        current=before.replace('78 scenarios (77','90 scenarios (89').replace('112-item','117-item')+'MySQL 8.0 的物理生命周期补充\nnew native runbook\n'+after.replace('old shared governance','current shared governance')
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE,'ROOT',Path(directory)):
            root=Path(directory); name='tests/README.md'; path=root/name;path.parent.mkdir();path.write_text(current)
            expected=hashlib.sha256(old.encode()).hexdigest()
            saved=root/'logs/tools-execution-inputs'/(expected+'.md');saved.parent.mkdir(parents=True);saved.write_text(old)
            GATE.compatible_file(name,expected,'starmigrt-full')
            current=current.replace('90 scenarios (89 applicable and one not applicable)',
                                    '102 scenarios (102 applicable and zero not applicable)')
            path.write_text(current)
            GATE.compatible_file(name,expected,'starmigrt-full')
            path.write_text(current.replace('STARMIGRT commands unchanged','STARMIGRT changed command'))
            with self.assertRaisesRegex(ValueError,'AUDIT_STALE'):
                GATE.compatible_file(name,expected,'starmigrt-full')

    def test_all_native_owning_records_are_required_and_stale_final_is_not_ignored(self):
        physical=mock.Mock(); native=mock.Mock()
        with mock.patch.object(GATE,'verify_record'), mock.patch.object(GATE,'logical_evidence'), \
                mock.patch.object(GATE,'physical_module',return_value=physical), \
                mock.patch.object(GATE,'binary_module',return_value=native):
            GATE.verify_dependencies()
            self.assertEqual([call.args[0].name for call in native.verify_record.call_args_list],
                ['mysql80-binary-standalone.json','mysql80-binary-primary-replica.json',
                 'mysql80-binary-dual-primary.json','mysql80-binary-full.json'])
            native.verify_record.side_effect=ValueError('BINARY80_EVIDENCE_STALE')
            with self.assertRaisesRegex(ValueError,'BINARY80_EVIDENCE_STALE'):
                GATE.verify_dependencies()

    def test_unrelated_branch_and_build_allowlist_do_not_change_owning_execution(self):
        text = (ROOT/'tests/run_tools_regression.sh').read_text()
        branch = '--migration-live'
        baseline = GATE.launcher_execution(text, branch)
        self.assertEqual(baseline, GATE.launcher_execution(text.replace('TOOLS_KUBE_BACKUP_EXIT', 'UNRELATED'), branch))
        self.assertEqual(baseline, GATE.launcher_execution(text.replace(' || "$TOOLS_SELECTED" == KafkaCli,StarCli', ''), branch))
        self.assertNotEqual(baseline, GATE.launcher_execution(text.replace('set -euo pipefail', 'set +e'), branch))
        self.assertNotEqual(baseline, GATE.launcher_execution(text.replace('stage="${MIGRATION_STAGE:-full}"', 'stage=wrong'), branch))
        self.assertNotEqual(baseline, GATE.launcher_execution(text.replace('[[ "${1:---preflight}" == --build-only ]]', 'true'), branch))

    def test_tampered_snapshot_cannot_rescue_changed_source(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory)
            path = root/'tools/product.py'; path.parent.mkdir(); path.write_text('new')
            expected = hashlib.sha256(b'old').hexdigest()
            saved = root/'logs/tools-execution-inputs'/(expected+'.py'); saved.parent.mkdir(parents=True)
            saved.write_text('tampered')
            with self.assertRaisesRegex(ValueError, 'SNAPSHOT_MISSING'):
                GATE.compatible_file('tools/product.py', expected, 'owner')
            saved.write_text('old')
            with self.assertRaisesRegex(ValueError, 'AUDIT_STALE'):
                GATE.compatible_file('tools/product.py', expected, 'owner')

    def test_raw_digest_success_marker_and_durable_outcome_are_independent_requirements(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory); (root/'logs').mkdir(); (root/'tests/evidence').mkdir(parents=True)
            log = root/'logs/run.log'; log.write_text('OWNING_PASS\nSCOPED_CLEAN_PASS\n')
            fence = root/'logs/run.exit'; fence.write_text('0\n')
            proof = {'rc': 0, 'markers': ['OWNING_PASS', 'SCOPED_CLEAN_PASS'], 'files': {}}
            def save():
                proof['files'] = {str(p.relative_to(root)): GATE.sha(p) for p in (log, fence)}
                (root/'tests/evidence/owner.json').write_text(json.dumps(proof))
            save(); GATE.verify_record('owner')
            log.write_text('tampered')
            with self.assertRaises(ValueError): GATE.verify_record('owner')
            save()
            with self.assertRaisesRegex(ValueError, 'MARKER_MISSING'): GATE.verify_record('owner')
            log.write_text('OWNING_PASS\nSCOPED_CLEAN_PASS\n'); fence.write_text('1\n'); save()
            with self.assertRaisesRegex(ValueError, 'DURABLE_REFUSED'): GATE.verify_record('owner')

    def test_parameter_audit_input_reuse_accepts_only_reviewed_scope_change(self):
        name = 'tests/helpers/tools-parameter-audit.py'
        expected = 'cca791f5a16efb363ecef5e2be2c2aff3c93dd8e7d4b6364fb9e6b2c6bd33b21'
        old = (ROOT/'logs/tools-execution-inputs'/f'{expected}.py').read_text()
        current = (ROOT/name).read_text()
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory)
            target = root/name
            target.parent.mkdir(parents=True)
            target.write_text(current)
            snapshot = root/'logs/tools-execution-inputs'/f'{expected}.py'
            snapshot.parent.mkdir(parents=True)
            snapshot.write_text(old)
            self.assertTrue(GATE.parameter_audit_delta_compatible(
                name, expected, 'tools-safety-parameters-20261128'))
            target.write_text(current + '\n\ndef unreviewed_change():\n    return True\n')
            self.assertFalse(GATE.parameter_audit_delta_compatible(
                name, expected, 'tools-safety-parameters-20261128'))

    def test_starcli_evidence_accepts_the_reviewed_parameter_audit_chain(self):
        name = 'tests/helpers/tools-parameter-audit.py'
        expected = 'b2c07584ad1ba9e94e712ec66488580d2f900f015c97cbed7423a5351d9df0d9'
        old = (ROOT/'logs/tools-execution-inputs'/f'{expected}.py').read_text()
        current = (ROOT/name).read_text()
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory)
            target = root/name
            target.parent.mkdir(parents=True)
            target.write_text(current)
            snapshot = root/'logs/tools-execution-inputs'/f'{expected}.py'
            snapshot.parent.mkdir(parents=True)
            snapshot.write_text(old)
            GATE.compatible_file(name, expected, 'tools-starcli-logs-20261205')
            target.write_text(current + '\n\ndef unreviewed_change():\n    return True\n')
            with self.assertRaisesRegex(ValueError, 'AUDIT_STALE'):
                GATE.compatible_file(name, expected, 'tools-starcli-logs-20261205')

    def test_physical_evidence_reuse_does_not_ignore_cleanup_or_backup_body_changes(self):
        text = (ROOT/'tests/helpers/mysql-backups-regression.sh').read_text()
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(GATE, 'ROOT', Path(directory)):
            root = Path(directory); name = 'tests/helpers/mysql-backups-regression.sh'
            path = root/name; path.parent.mkdir(parents=True); path.write_text(text)
            old = text.replace('select_digest_image() {', 'unrelated_portability_selector() {')
            expected = hashlib.sha256(old.encode()).hexdigest()
            saved = root/'logs/tools-execution-inputs'/(expected+'.sh'); saved.parent.mkdir(parents=True); saved.write_text(old)
            GATE.compatible_file(name, expected, 'mysql84-physical-requal-20261125')
            for value in (text.replace('MYBACKUP_NATIVE_BACKUP_PASS', 'WRONG'), text.replace('trap cleanup EXIT', 'trap true EXIT')):
                path.write_text(value)
                with self.assertRaisesRegex(ValueError, 'AUDIT_STALE'):
                    GATE.compatible_file(name, expected, 'mysql84-physical-requal-20261125')
