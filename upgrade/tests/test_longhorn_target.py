"""Finite target-practice launch and stable-disk admission contracts."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from upgrade.lab import longhorn_target as target


class Contracts(unittest.TestCase):
    def test_multipath_readback_allows_frontends_but_never_service_mutation(self):
        import copy, json
        from types import SimpleNamespace
        row = {'machine_id': 'original', 'boot_id': 'current', 'configs': {}, 'dm': {},
               'units': {'service': {'ActiveState': 'inactive'}}}
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.logs = Path(directory)
            gate.data['multipath'] = {ip: {'phase': 'stopped', 'current': copy.deepcopy(row)} for ip in target.V2}
            current = copy.deepcopy(row); current['dm'] = {'dm-1': ''}
            with patch.object(target, 'remote', return_value=SimpleNamespace(stdout=json.dumps(current))) as remote:
                gate.verify_multipath_leases()
                self.assertTrue(all(json.loads(c.kwargs['stdin']) == {'action': 'probe'} for c in remote.call_args_list))
            current['units']['service']['ActiveState'] = 'active'
            with patch.object(target, 'remote', return_value=SimpleNamespace(stdout=json.dumps(current))):
                with self.assertRaisesRegex(ValueError, 'multipath readback changed'):
                    gate.verify_multipath_leases()

    def test_reboot_lease_is_reacquired_only_for_verified_original_host(self):
        import io
        from types import SimpleNamespace
        processes = []
        class Process:
            def __init__(self, *args, **kwargs):
                self.stdin = io.StringIO()
                self.stdout = io.StringIO('LONGHORN_TARGET_LEASE_READY\n')
                self.stderr = io.StringIO()
                self.rc = None
                processes.append(self)
            def poll(self): return self.rc
            def wait(self, **kwargs): self.rc = 0
        proof = {'host': target.V2[2], 'machine_id': 'original', 'old_boot_id': 'old', 'new_boot_id': 'new'}
        with patch.object(target.subprocess, 'Popen', Process), \
             patch.object(target.select, 'select', side_effect=lambda f, *a: (f, [], [])), \
             patch.object(target, 'remote', return_value=SimpleNamespace(stdout='original\nnew\n')):
            with target.leases('v2') as renew:
                processes[2].rc = 255
                with self.assertRaisesRegex(ValueError, 'foreign reboot lease'):
                    renew(target.V2[1], proof)
                renew(target.V2[2], proof)
                self.assertEqual(len(processes), 4)
            self.assertTrue(all(p.rc is not None for p in processes))

    def test_maintenance_continuation_refuses_incomplete_work_before_transport(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.engine = 'v2'; gate.logs = Path(directory) / 'new-attempt'
            gate.data['attempts'] = [{'stage': 'maintenance', 'directory': str(Path(directory) / 'old'),
                                      'status': 'fail', 'error': 'lease guardian stopped'}]
            gate.data['active_maintenance'] = {'drained': True}
            with patch.object(target, 'remote') as remote:
                with self.assertRaisesRegex(ValueError, 'not complete'):
                    gate.resume_completed_maintenance()
                remote.assert_not_called()

    def test_multipath_reuses_guarded_fixture_and_requires_verified_reboot(self):
        import copy, json
        from types import SimpleNamespace
        host = target.V2[2]
        before = {'machine_id': 'machine', 'boot_id': 'old', 'configs': {}, 'dm': {},
                  'units': {'multipathd.service': {'ActiveState': 'active', 'LoadState': 'loaded',
                                                  'UnitFileState': 'enabled'}}}
        state = copy.deepcopy(before)
        actions = []
        def transport(ip, command, **kwargs):
            self.assertEqual(ip, host)
            request = json.loads(kwargs['stdin']); actions.append(request['action'])
            if request['action'] == 'stop':
                self.assertEqual(request['expected'], state)
                state['units']['multipathd.service']['ActiveState'] = 'inactive'
            return SimpleNamespace(stdout=json.dumps(state))
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.logs = Path(directory)
            (gate.directory / 'inventory.json').write_text(json.dumps({host: {'machine_id': 'machine'}}))
            with patch.object(target, 'remote', side_effect=transport):
                gate.quiesce_multipath(host)
                self.assertEqual(actions, ['probe', 'stop'])
                self.assertEqual(gate.data['multipath'][host]['original'], before)
                state['boot_id'] = 'new'
                state['units']['multipathd.service']['ActiveState'] = 'active'
                with self.assertRaisesRegex(ValueError, 'unverified multipath reboot'):
                    gate.quiesce_multipath(host, {'old_boot_id': 'wrong', 'new_boot_id': 'new'})
                gate.quiesce_multipath(host, {'old_boot_id': 'old', 'new_boot_id': 'new'})
                self.assertEqual(state['units']['multipathd.service']['UnitFileState'], 'enabled')
                self.assertEqual(gate.data['multipath'][host]['current']['boot_id'], 'new')

    def test_batched_backup_read_requires_every_object_and_valid_digest(self):
        from types import SimpleNamespace
        keys = ['backupstore/volumes/aa/one.cfg', 'backupstore/volumes/bb/two.blk']
        digest = 'a' * 64
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.logs = Path(directory)
            gate.data['backup_store'] = {'directory': '/owned/backup', 'bucket': 'owned-bucket'}
            for rows, valid in [(f'{keys[0]} 10 {digest}\n{keys[1]} 20 {digest}\n', True),
                                (f'{keys[0]} 10 {digest}\n', False),
                                (f'{keys[0]} 0 {digest}\n{keys[1]} 20 {digest}\n', False)]:
                with patch.object(gate, 'store_identity', return_value={'Id': 'owned-container'}), \
                     patch.object(target, 'remote', return_value=SimpleNamespace(stdout=rows)) as remote:
                    if valid:
                        result = gate.object_digests(keys, 'full')
                        self.assertEqual(result[keys[1]], {'size': 20, 'sha256': digest})
                        self.assertEqual(remote.call_count, 1)
                        self.assertIn('mc cp --quiet', remote.call_args.kwargs['stdin'])
                        self.assertIn('sha256sum', remote.call_args.kwargs['stdin'])
                        self.assertIn("trap '", remote.call_args.kwargs['stdin'])
                    else:
                        with self.assertRaises(ValueError):
                            gate.object_digests(keys, 'full')

    def test_backup_runtime_recovery_refuses_foreign_and_unrelated_failures(self):
        import json
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            row = {'name': 'owned-store', 'image_id': 'sha256:owned', 'run_id': gate.data['run_id']}
            obj = {'Image': row['image_id'], 'Config': {'Labels': {}},
                   'State': {'Running': False, 'Status': 'created', 'Pid': 0, 'Error': 'permission denied'}}
            for label in (None, row['run_id']):
                obj['Config']['Labels'] = {'kubeauto.io/longhorn-backup-run': label}
                with patch.object(target, 'remote', return_value=SimpleNamespace(stdout=json.dumps([obj]))) as remote:
                    with self.assertRaises(ValueError):
                        gate.recover_backup_runtime(row)
                    self.assertEqual(remote.call_count, 1)

    def test_endpoint_fault_uses_postrouting_and_only_original_tcp_endpoint(self):
        import io, json, subprocess
        from contextlib import redirect_stdout
        from types import SimpleNamespace
        program=target.endpoint_rule_program()
        proof={'operation':'add','host_network':False,'source':'172.20.1.2',
               'destination':'172.20.2.3','port':10011,'comment':'kubeauto-longhorn-v1-'+'a'*24,
               'expected':{'machine_id':Path('/etc/machine-id').read_text().strip(),
                           'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip()}}
        installed=set(); commands=[]
        def iptables(argv,**kwargs):
            commands.append(argv)
            self.assertEqual(argv[:6],['iptables','-w','5','-t','mangle',argv[5]])
            self.assertEqual(argv[6],'POSTROUTING')
            self.assertIn('10011',argv)
            tail=tuple(argv[6:] if argv[5]=='-C' else [argv[6],*argv[8:]])
            if argv[5]=='-I':installed.add(tail)
            return SimpleNamespace(returncode=0 if argv[5]!='-C' or tail in installed else 1)
        with patch('sys.stdin',io.StringIO(json.dumps(proof))), \
             patch.object(subprocess,'run',side_effect=iptables), redirect_stdout(io.StringIO()) as out:
            exec(compile(program,'<endpoint-rules>','exec'),{})
        self.assertEqual(json.loads(out.getvalue())['present'],[True,True])
        self.assertEqual(len(installed),2)

    def test_core_resume_is_limited_to_proven_ubuntu_mirror_failure(self):
        self.assertEqual(target.core_resume_args(['fatal: [192.168.47.147] Hash Sum mismatch']),
                         ['--limit', '192.168.47.147,localhost', '--start-at-task', '"update apt cache"'])
        self.assertEqual(target.core_resume_args(['fatal: [192.168.47.147] Hash Sum mismatch',
                         'fatal: [192.168.47.147] Failed to connect to system scope bus']),
                         ['--limit', '192.168.47.147,localhost', '--start-at-task', '"enable master service on startup"'])
        for error in ('fatal: [192.168.47.146] Hash Sum mismatch',
                      'fatal: [192.168.47.147] permission denied', ''):
            self.assertEqual(target.core_resume_args([error]), [])

    def test_reboot_refuses_active_purge_rebuild_restore_and_snapshot_deletion(self):
        self.assertTrue(target.maintenance_idle([{'status': {}}], [{'metadata': {}}]))
        for field, flag in [('purgeStatus', 'isPurging'), ('rebuildStatus', 'isRebuilding'),
                            ('restoreStatus', 'isRestoring')]:
            self.assertFalse(target.maintenance_idle([{'status': {field: {'one': {flag: True}}}}], []))
            self.assertFalse(target.maintenance_idle([{'status': {field: {'one': {'error': 'failed'}}}}], []))
        self.assertFalse(target.maintenance_idle([], [{'metadata': {'deletionTimestamp': 'now'}}]))

    def test_failed_maintenance_retains_cordon_and_recovery_identity(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.data.update(claims={}, consumers={'v1': 'consumer'})
            node = {'metadata': {'uid': 'original-node'}, 'spec': {'unschedulable': False}}
            with patch.object(gate, 'wait'), patch.object(gate, 'pools', return_value=[('v1', target.V1)]), \
                 patch.object(gate, 'get', return_value=node), \
                 patch.object(gate, 'ledger', side_effect=ValueError('ledger unavailable')), \
                 patch.object(target, 'remote', return_value=SimpleNamespace(stdout='machine-id\nboot-id\n')), \
                 patch.object(gate, 'kubectl') as kubectl:
                with self.assertRaisesRegex(ValueError, 'ledger unavailable'):
                    gate.maintenance()
                kubectl.assert_called_once_with('cordon', target.STORAGE_NAMES[target.V1[2]])
                self.assertEqual(gate.data['active_maintenance']['node_uid'], 'original-node')

    def test_source_qualification_keeps_released_cli_and_real_cluster_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.logs = Path(directory)
            gate.cluster_name = 'longhorn-v2-practice'
            gate.data['source_runtime'] = '/usr/local/kubeauto/longhorn-practice-source'
            with patch.object(target, 'remote') as remote:
                gate.product('contract', 'setup', 'k8s-dev', '09')
                command = remote.call_args.args[1]
                self.assertIn('python3.12 /usr/local/kubeauto/longhorn-practice-source/kubecli.py setup longhorn-v2-practice 09', command)
                self.assertNotIn('/usr/local/bin/kubecli', command)

    def test_missing_source_runtime_cache_refuses_before_remote_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.logs = Path(directory)
            with patch.object(target, 'remote') as remote:
                with self.assertRaisesRegex(ValueError, 'wheel cache'):
                    gate.source_runtime()
                remote.assert_not_called()

    def test_v2_is_managed_inside_its_own_pool(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            parent=target.Gate(directory,'longhorn-v1366-contract')
            parent.data['disks']={}
            parent.persist()
            for name in ('inventory.json','artifact-identities.json','original-config.yml','original-hosts'):
                (Path(directory)/name).write_text('{}')
            gate=target.Gate(directory,'longhorn-v1366-contract','v2')
            self.assertEqual(gate.control, '192.168.47.146')
            self.assertEqual(gate.cluster_name, 'longhorn-v2-practice')
            self.assertEqual(gate.pools(), [('v2',target.V2)])
            self.assertNotEqual(gate.cluster,target.CLUSTER)

    def probe(self):
        return {'disks': {'blockdevices': [
            {'name': 'vda', 'type': 'disk', 'serial': 'system', 'ro': False, 'size': 100*1024**3},
            {'name': 'vdb', 'type': 'disk', 'serial': 'data-1', 'ro': False, 'size': 100*1024**3}]},
            'by_id': {'/dev/disk/by-id/virtio-data-1': '/dev/vdb'}}

    def test_hardware_identity_and_by_id_required(self):
        self.assertEqual(target.admit_disk(self.probe())['identity'], 'data-1')
        for field, value in [('serial', ''), ('ro', True), ('size', 0)]:
            probe = self.probe()
            probe['disks']['blockdevices'][1][field] = value
            with self.assertRaises(ValueError):
                target.admit_disk(probe)
        probe = self.probe()
        probe['by_id'] = {'/dev/disk/by-id/virtio-data-1-part1': '/dev/vdb'}
        with self.assertRaises(ValueError):
            target.admit_disk(probe)

    def test_lvm_alias_is_never_used_as_hardware_identity(self):
        probe = self.probe()
        probe['by_id']['/dev/disk/by-id/lvm-pv-uuid-123'] = '/dev/vdb'
        self.assertEqual(target.admit_disk(probe)['path'], '/dev/disk/by-id/virtio-data-1')
        del probe['by_id']['/dev/disk/by-id/virtio-data-1']
        with self.assertRaises(ValueError):
            target.admit_disk(probe)

    def test_foreign_hosts_refused_before_transport(self):
        with patch.object(target, 'run') as run:
            for ip in ('192.168.122.1', '192.168.47.149', '127.0.0.1'):
                with self.assertRaises(ValueError):
                    target.remote(ip, 'true')
            run.assert_not_called()

    def test_unaccepted_boundary_refuses_before_remote_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            with patch.object(target, 'remote') as remote:
                with self.assertRaises(ValueError):
                    gate.execute('prepare')
                remote.assert_not_called()

    def test_existing_accepted_stage_is_not_repeated(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.data['cases']['inventory'] = 'pass'
            with patch.object(target, 'remote') as remote:
                with self.assertRaises(ValueError):
                    gate.execute('inventory')
                remote.assert_not_called()

    def test_daily_checkout_cannot_hold_raw_state(self):
        with self.assertRaises(ValueError):
            target.Gate(target.ROOT / 'logs/forbidden', 'longhorn-v1366-contract')

    def test_fixed_runner_is_separate_from_original_full_path(self):
        runner = (target.ROOT / 'tests/run_enterprise_regression.sh').read_text()
        self.assertLess(runner.index('if [[ "$MODE" == --longhorn-target-practice ]]'),
                        runner.index('if [[ "$MODE" == --longhorn-* ]]'))
        self.assertIn('LONGHORN_TARGET_EXIT', runner)

    def test_only_current_sixteen_published_artifacts_are_selected(self):
        rows = target.artifact_records()
        self.assertEqual(len(rows), 16)
        self.assertIn('brinnatt/longhorn-manager:v1.12.2-kubeauto.1', rows)
        self.assertIn('brinnatt/longhorn-instance-manager:v1.12.2-kubeauto.1', rows)
        self.assertFalse(any('v1.12.1' in key for key in rows))
        self.assertTrue(all(set(row['platforms']) == {'linux/amd64', 'linux/arm64'} for row in rows.values()))

    def test_ceph_retirement_refuses_foreign_daemons_before_any_removal(self):
        import json
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.logs = Path(directory)
            (Path(directory) / 'inventory.json').write_text('{}')
            with patch.object(gate, 'get', return_value={'items': []}), \
                 patch.object(gate, 'ceph', return_value=json.dumps({'fsid': target.FSID, 'health': {'status': 'HEALTH_OK'}})) as ceph, \
                 patch.object(target, 'remote', return_value=SimpleNamespace(stdout='[{"fsid":"foreign"}]')) as remote:
                with self.assertRaisesRegex(ValueError, 'foreign Ceph daemon'):
                    gate.retire_ceph()
                self.assertEqual(remote.call_count, 1)
                self.assertEqual(ceph.call_count, 1)
                self.assertNotIn('rm-cluster', str(remote.call_args))

    def test_journal_alone_cannot_claim_accepted_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.data['cases']['inventory'] = 'pass'
            with self.assertRaises(ValueError):
                gate.accepted('inventory')

    def test_embedded_host_programs_compile_before_mutation(self):
        import ast
        tree = ast.parse(Path(target.__file__).read_text())
        count = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                value = node.value.lstrip()
                if value.startswith('from pathlib import') or (value.startswith('import ') and '\n' in value):
                    compile(node.value, '<host-program>', 'exec')
                    count += 1
        self.assertGreaterEqual(count, 4)

    def test_generated_payload_programs_compile(self):
        import hashlib
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            expected = hashlib.sha256(b'longhorn-v1366-contract:canary' * 65536).hexdigest()
            with patch.object(gate, 'kubectl', return_value=SimpleNamespace(stdout=expected)) as command:
                for write in (True, False):
                    self.assertEqual(gate.payload('writer', 'canary', write=write), expected)
                    compile(command.call_args.args[-1], '<payload>', 'exec')

    def test_product_request_failure_restores_only_its_input(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            original = 'longhorn_requests: []\nlonghorn_backup_target: s3://fixture@us-east-1/\n'
            with patch.object(gate, 'read', return_value=original), patch.object(gate, 'write') as write, \
                 patch.object(gate, 'product', side_effect=ValueError('native failure')):
                with self.assertRaisesRegex(ValueError, 'native failure'):
                    gate.requests([{'kind': 'snapshot', 'name': 'one', 'volume': 'volume-1'}], 'contract')
                self.assertEqual(write.call_args.args, (target.CLUSTER + '/config.yml', original))
                self.assertNotIn('active_requests', gate.data)

    def test_final_refuses_unverified_document_before_cleanup(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            with patch.object(target, 'ROOT', Path(directory)), patch.object(gate, 'get') as get, \
                 patch.object(target, 'remote') as remote:
                with self.assertRaisesRegex(ValueError, 'document verification'):
                    gate.final()
                get.assert_not_called()
                remote.assert_not_called()

    def test_final_document_must_cover_the_selected_engine_inputs(self):
        import hashlib, json
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.engine = 'v1'
            doc = root / 'docs/storage/longhorn/longhorn-example.md'
            doc.parent.mkdir(parents=True)
            doc.write_text('# Example\n')
            for name in ('accepted-config.yml', 'accepted-hosts'):
                (root / name).write_text('accepted\n')
            (root / 'longhorn-example-check.json').write_text(json.dumps({
                'rc': 0, 'sha256': hashlib.sha256(doc.read_bytes()).hexdigest(), 'accepted_inputs': {'v2': {}}}))
            with patch.object(target, 'ROOT', root), patch.object(gate, 'get') as get, \
                 patch.object(target, 'remote') as remote:
                with self.assertRaisesRegex(ValueError, 'engine accepted configuration'):
                    gate.final()
                get.assert_not_called()
                remote.assert_not_called()

    def test_fault_refuses_foreign_volume_before_injection(self):
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            gate.data['claims'] = {'rwo-v1': {'volume': 'one', 'volume_uid': 'uid-one'}}
            with patch.object(gate, 'healthy_volume', return_value={'metadata': {'name': 'one'}}), \
                 patch.object(gate, 'get', return_value={'items': [{'metadata': {'name': 'foreign', 'uid': 'uid-two'}}]}), \
                 patch.object(gate, 'kubectl') as kubectl, patch.object(target, 'remote') as remote:
                with self.assertRaisesRegex(ValueError, 'foreign volume'):
                    gate.network_boundary('v1')
                remote.assert_not_called()
                kubectl.assert_not_called()

    def test_generated_guards_preserve_uid_and_resource_version(self):
        import json
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as directory:
            gate = target.Gate(directory, 'longhorn-v1366-contract')
            obj = {'kind': 'PersistentVolumeClaim', 'metadata': {
                'name': 'one', 'namespace': 'lh-target', 'uid': 'uid-one', 'resourceVersion': '123'}}
            with patch.object(gate, 'kubectl', return_value=SimpleNamespace(stdout='{}')) as kubectl:
                gate.patch(obj, {'/spec/resources/requests/storage': '4Gi'})
                ops = json.loads(kubectl.call_args.kwargs['stdin'])
                self.assertEqual(ops[:2], [{'op': 'test', 'path': '/metadata/uid', 'value': 'uid-one'},
                                         {'op': 'test', 'path': '/metadata/resourceVersion', 'value': '123'}])


if __name__ == '__main__':
    unittest.main()
