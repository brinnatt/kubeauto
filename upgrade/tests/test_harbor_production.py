"""Launch refusal and real generated workload contracts for the four-group gate."""
import json
import ast
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from upgrade.lab.harbor_production import (Practice, plan, SERVER, ARM, AUTHORITY, save, digest,
                                          retention_tasks_valid, immutable_rule_matches, project_is_cached)


class HarborProductionContract(unittest.TestCase):
    def test_cold_kubernetes_boundary_is_scoped_to_exact_project(self):
        images=[{'repoTags':[AUTHORITY+'/old/web:v1'], 'repoDigests':[]}]
        self.assertFalse(project_is_cached(images,'new'))
        self.assertTrue(project_is_cached(images,'old'))
        self.assertFalse(project_is_cached(images,'ol'))
        images=[{'repoTags':[], 'repoDigests':[AUTHORITY+'/new/web@sha256:abc']}]
        self.assertTrue(project_is_cached(images,'new'))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.p = Practice('hpp-contract', self.temp.name)

    def test_finite_scope_and_identity(self):
        p = plan('hpp-contract')
        self.assertIn(SERVER, p['hosts'])
        self.assertIn(ARM, p['hosts'])
        self.assertEqual(p['external_publication'], [])
        for value in ('../outside', 'arbitrary', 'hpp-x;hostname'):
            with self.assertRaises(ValueError): plan(value)

    def test_real_launcher_refuses_missing_boundary_before_ssh(self):
        for stage in ('prepare', 'seed', 'multiarch', 'kubernetes', 'identity', 'governance'):
            with self.subTest(stage=stage), patch.object(self.p, 'leases') as lease:
                with self.assertRaisesRegex(ValueError, 'prerequisite'):
                    self.p.run(stage)
                lease.assert_not_called()

    def test_boundary_hash_not_status_text_controls_handoff(self):
        p = self.p.directory / 'multiarch.json'
        prefix = self.p.directory / 'multiarch-contract'
        for suffix in ('.exit', '.finalized'): Path(str(prefix) + suffix).write_text('0\n')
        Path(str(prefix) + '.log').write_text('HARBOR_PRODUCTION_MULTIARCH_PASS\nHARBOR_PRODUCTION_EXIT rc=0\n')
        save(p, {'run_id': 'hpp-contract', 'status': 'pass', 'receipt_prefix': str(prefix)})
        self.p.data['completed'] = {'multiarch': digest(p)}
        self.p.prerequisites('kubernetes')
        Path(str(prefix) + '.finalized').write_text('1\n')
        with self.assertRaisesRegex(ValueError, 'durable'): self.p.prerequisites('kubernetes')
        save(p, {'run_id': 'hpp-other', 'status': 'pass'})
        with self.assertRaisesRegex(ValueError, 'changed'): self.p.prerequisites('kubernetes')

    def test_foreign_host_refused_before_subprocess(self):
        with patch.object(self.p, 'command') as command:
            with self.assertRaisesRegex(ValueError, 'foreign host'):
                self.p.remote('192.168.122.1', 'hostname')
            command.assert_not_called()

    def test_deployment_requires_ca_authenticated_pull_and_digest(self):
        self.p.data['node'] = 'worker-01'
        d = self.p.deployment('sha256:' + 'f' * 64)
        spec = d['spec']['template']['spec']
        self.assertEqual(spec['imagePullSecrets'], [{'name': 'pull'}])
        self.assertEqual(spec['nodeSelector'], {'kubernetes.io/hostname': 'worker-01'})
        c = spec['containers'][0]
        self.assertEqual(c['imagePullPolicy'], 'Always')
        self.assertTrue(c['image'].startswith(AUTHORITY + '/'))
        self.assertIn('@sha256:', c['image'])
        self.assertEqual(c['readinessProbe']['httpGet']['port'], 8080)
        self.assertEqual(d['spec']['strategy']['rollingUpdate']['maxUnavailable'], 0)

    def test_docker_manifest_handoff_shares_one_temporary_config(self):
        class Result:
            stdout = b'{"rc":0,"out":"manifest-created-and-pushed","err":""}'
        with patch.object(self.p, 'python', return_value=Result()) as remote:
            commands = [['manifest', 'create', 'test:tag', 'test:amd', 'test:arm'],
                        ['manifest', 'push', '--purge', 'test:tag']]
            self.p.docker(SERVER, commands, identity=('robot', 'not-a-real-secret'))
            code, payload = remote.call_args.args[1:]
            self.assertIn('for args in steps', code)
            self.assertEqual(payload['arguments'], commands)
            self.assertEqual(payload['identity'][0], 'robot')

    def test_negative_docker_requires_authorization_not_network_failure(self):
        class Result:
            stdout = b'{"rc":1,"out":"","err":"TLS certificate unknown authority"}'
        with patch.object(self.p, 'python', return_value=Result()):
            with self.assertRaisesRegex(ValueError, 'did not prove'):
                self.p.docker(SERVER, ['push', 'test'], expected='denied|unauthorized')

    def test_gc_fixture_is_explicitly_temporary_and_restores_default(self):
        class Result:
            stdout = b'[]'
        with patch.object(self.p, 'transfer') as transfer, patch.object(self.p, 'remote', return_value=Result()) as remote, \
                patch.object(self.p, 'poll'):
            self.p.core_gc_fixture(False)
            transfer.assert_not_called()
            command = remote.call_args_list[0].args[1]
            self.assertNotIn('gc-test-only.yml', command)
            self.assertIn('--no-deps core', command)

    def test_every_literal_remote_program_compiles_before_ssh(self):
        import upgrade.lab.harbor_production as module
        tree = ast.parse(Path(module.__file__).read_text())
        checked = 0
        for n in ast.walk(tree):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'python' and len(n.args) > 1:
                code = ast.literal_eval(n.args[1])
                compile('import json\npayload=None\n' + code, '<remote-contract>', 'exec')
                checked += 1
        self.assertGreaterEqual(checked, 10)

    def test_real_retention_response_uses_project_relative_repository(self):
        task = {'repository': 'lifecycle', 'retained': 1, 'total': 2, 'status': 'Success'}
        self.assertTrue(retention_tasks_valid([task]))
        self.assertFalse(retention_tasks_valid([dict(task, retained=2)]))
        self.assertFalse(retention_tasks_valid([dict(task, status='Error')]))
        self.assertFalse(retention_tasks_valid([task, dict(task, repository='web')]))

    def test_immutable_optional_false_is_not_foreign_state(self):
        expected = {'disabled': False, 'action': 'immutable', 'template': 'immutable_template'}
        response = {'id': 1, 'action': 'immutable', 'template': 'immutable_template'}
        self.assertTrue(immutable_rule_matches(response, expected))
        self.assertFalse(immutable_rule_matches(dict(response, disabled=True), expected))

    def test_retention_optional_false_and_explicit_dry_run(self):
        task = {'repository': 'lifecycle', 'retained': 1, 'total': 2, 'status': 'Success'}
        for dry in (False, True):
            execution = {'id': 1, 'status': 'Success'}
            if dry:
                execution['dry_run'] = True
            with self.subTest(dry=dry), patch.object(self.p, 'api', side_effect=[[], None, [task]]), \
                    patch.object(self.p, 'poll', side_effect=[[execution], execution]):
                self.assertEqual(self.p.retention_execution(1, dry)['tasks'], [task])
        with patch.object(self.p, 'api', side_effect=[[], None]), \
                patch.object(self.p, 'poll', side_effect=[[execution], execution]):
            with self.assertRaisesRegex(ValueError, 'identity mismatch'):
                self.p.retention_execution(1, False)

    def test_status_verifies_cleanup_receipt_instead_of_state_flag(self):
        self.p.data['completed'] = {'cleanup': 'unverified'}
        with self.assertRaisesRegex(ValueError, 'accepted prerequisite missing'):
            self.p.status()


if __name__ == '__main__':
    unittest.main()
