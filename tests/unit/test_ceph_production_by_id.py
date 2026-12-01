"""Deterministic scope, refusal and handoff contracts for the by-id supplement."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import sys
import subprocess

import yaml
from unittest.mock import patch

from tests.helpers import ceph_production_by_id as gate


class ProductionByIdTests(unittest.TestCase):
    def test_reboot_resumes_postconditions_without_repeating_completed_mutation(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, 'STATE', Path(directory)):
            subject = gate.Gate('by-id-v1366-fixture')
            before = {'fsid': 'same', 'osds': [{'osd': 0, 'uuid': 'same-osd'}],
                      'hosts': {gate.STORAGE[0]: {'boot_id': 'old', 'disks': ['same-disk']}}}
            after = copy.deepcopy(before); after['hosts'][gate.STORAGE[0]]['boot_id'] = 'new'
            subject.data.update(initial=before, attempts=[{'stage': 'reboot', 'status': 'fail'}])
            with patch.object(subject, 'wait_clean'), patch.object(subject, 'snapshot', return_value=after), \
                    patch.object(subject, 'kubectl'), patch.object(subject, 'verify_data'), \
                    patch.object(subject, 'product') as product, patch.object(gate, 'remote') as remote:
                subject.reboot()
                remote.assert_not_called()
                product.assert_called_once_with('post-reboot-ceph', '08')
            self.assertEqual(json.loads((subject.directory/'after-reboot.json').read_text())['hosts'][gate.STORAGE[0]]['boot_id'], 'new')

    def test_wait_clean_waits_for_health_recovery_without_accepting_warning(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, 'STATE', Path(directory)):
            subject = gate.Gate('by-id-v1366-fixture')
            status = {'osdmap': {'num_osds': 18, 'num_up_osds': 18, 'num_in_osds': 18},
                      'pgmap': {'pgs_by_state': [{'state_name': 'active+clean', 'count': 1}]},
                      'health': {'status': 'HEALTH_WARN'}}
            healthy = copy.deepcopy(status); healthy['health']['status'] = 'HEALTH_OK'
            with patch.object(subject, 'ceph', side_effect=[json.dumps(status), json.dumps(healthy)]) as ceph, patch.object(gate.time, 'sleep'):
                self.assertEqual(subject.wait_clean()['health']['status'], 'HEALTH_OK')
                self.assertEqual(ceph.call_count, 2)

    def test_clean_pg_background_scrub_is_healthy_but_degraded_or_inconsistent_is_not(self):
        for state in ('active+clean', 'active+clean+scrubbing', 'active+clean+scrubbing+deep'):
            self.assertTrue(gate.pg_clean(state), state)
        for state in ('active', 'active+undersized+degraded', 'peering', 'unknown',
                      'active+clean+inconsistent', 'active+clean+scrubbing+repair', 'stale+active+clean'):
            self.assertFalse(gate.pg_clean(state), state)

    def test_status_requires_durable_receipts_and_untampered_snapshots(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            data = {'cases': {}, 'attempts': []}
            for index, stage in enumerate(gate.STAGES):
                started = 100 + index
                prefix = directory / (stage + '-' + str(started * 10**9))
                attempt = directory / 'attempts' / (stage + '-fixture')
                attempt.mkdir(parents=True)
                (attempt / 'gate.py.txt').write_text('snapshot')
                data['cases'][stage] = 'pass'
                data['attempts'].append({'stage': stage, 'status': 'pass', 'started': started + 1,
                                        'directory': str(attempt), 'helper_sha256': hashlib.sha256(b'snapshot').hexdigest()})
                prefix.with_suffix('.exit').write_text('0\n')
                prefix.with_suffix('.finalized').write_text('0\n')
                prefix.with_suffix('.log').write_text('CEPH_BY_ID_STAGE_PASS stage=' + stage + '\nCEPH_BY_ID_REMOTE_EXIT rc=0\n'
                    + ('CEPH_BY_ID_SCOPED_CLEAN_VERIFY_PASS\nCEPH_BY_ID_DELIVERY_PASS cases=7\n' if stage == 'final' else ''))
            self.assertEqual(len(gate.accepted_receipts(directory, data)), 7)
            prefix.with_suffix('.exit').write_text('1\n')
            with self.assertRaisesRegex(ValueError, 'durable'): gate.accepted_receipts(directory, data)
            prefix.with_suffix('.exit').write_text('0\n')
            (attempt / 'gate.py.txt').write_text('changed')
            with self.assertRaisesRegex(ValueError, 'snapshot drift'): gate.accepted_receipts(directory, data)

    def test_stderr_noise_does_not_corrupt_structured_stdout(self):
        result = gate.run([sys.executable, '-c', 'import sys; print("{\\\"ok\\\": true}"); print("SSH warning",file=sys.stderr)'])
        self.assertEqual(json.loads(result.stdout), {'ok': True})
        self.assertIn('SSH warning', result.stderr)

    def test_actual_production_script_matches_serial_or_wwn_and_denies_wrong_identity(self):
        root = Path(__file__).resolve().parents[2]
        tasks = yaml.safe_load((root / 'roles/ceph/tasks/prepare.yml').read_text())
        body = next(t['ansible.builtin.command']['argv'][2] for t in tasks
                    if t['name'] == 'Verify every declared disk identity and unused state')
        fixture = '''
test() { if [[ "$1" == -b ]]; then return 0; fi; builtin test "$@"; }
readlink() { echo /dev/fixture; }
findmnt() { echo /dev/root; }
lsblk() {
 case "$*" in
  *SERIAL*) echo serial-A;;
  *WWN*) echo 0x5000000000000001;;
  *FSTYPE*|*MOUNTPOINT*) :;;
  *TYPE*) echo disk;;
  *PATH*) echo /dev/root;;
  *-J*) echo '{"blockdevices":[{"name":"fixture"}]}' ;;
 esac
}
pvs() { echo '{"report":[{"pv":[]}]}'; }
set -- /dev/disk/by-id/fixture "$1" ''
'''
        for identity in ('serial-A', '0x5000000000000001', 'WRONG', ''):
            with self.subTest(identity=identity):
                result = subprocess.run(['bash', '-ceu', fixture + body, 'fixture', identity],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, identity in ('serial-A', '0x5000000000000001'), result.stderr)

    def fixture(self):
        disks = [{'path': '/dev/vda', 'type': 'disk', 'size': 1000, 'ro': False}]
        links = {}
        for index, letter in enumerate('bcd'):
            disk = {'path': '/dev/vd' + letter, 'type': 'disk', 'size': 1000, 'ro': False,
                    'fstype': None, 'mountpoints': [None], 'serial': 'serial-' + str(index), 'wwn': None}
            disks.append(disk)
            links['/dev/disk/by-id/virtio-' + disk['serial']] = disk['path']
        return {'blockdevices': disks}, links, ['/dev/vda']

    def test_accepts_real_by_id_serial_and_wwn_without_test_mode(self):
        data, links, roots = self.fixture()
        rows = gate.disk_rows(data, links, roots, unused=True)
        self.assertEqual([r['identity'] for r in rows], ['serial-0', 'serial-1', 'serial-2'])
        data['blockdevices'][1]['serial'] = None
        data['blockdevices'][1]['wwn'] = '0x5000000000000001'
        self.assertEqual(gate.disk_rows(data, links, roots, unused=True)[0]['identity'], '0x5000000000000001')

    def test_rejects_absent_identity_by_path_dirty_and_duplicate_disks(self):
        for fault in ('identity', 'path', 'mounted', 'filesystem', 'partition', 'readonly', 'duplicate'):
            with self.subTest(fault=fault):
                data, links, roots = self.fixture()
                disk = data['blockdevices'][1]
                if fault == 'identity': disk['serial'] = None
                if fault == 'path': links = {k.replace('by-id', 'by-path'): v for k, v in links.items()}
                if fault == 'mounted': disk['mountpoints'] = ['/data']
                if fault == 'filesystem': disk['fstype'] = 'xfs'
                if fault == 'partition': disk['children'] = [{'path': '/dev/vdb1'}]
                if fault == 'readonly': disk['ro'] = True
                if fault == 'duplicate': data['blockdevices'][2]['serial'] = disk['serial']
                with self.assertRaises(ValueError): gate.disk_rows(data, links, roots, unused=True)

    def test_inventory_preserves_customer_compute_and_uses_observed_hostnames(self):
        original = '[etcd]\n192.168.122.243\n[kube_master]\n192.168.122.246\n'
        original += ''.join('[' + s + ']\n# empty\n' for s in ('ceph', 'ceph_bootstrap', 'ceph_mon', 'ceph_mgr', 'ceph_osd', 'ceph_rgw'))
        original += '[all:vars]\nansible_user=root\n'
        data, links, roots = self.fixture()
        hosts = {h: {'hostname': 'actual-' + h.rsplit('.', 1)[-1],
                     'disks': gate.disk_rows(data, links, roots, unused=True)} for h in gate.STORAGE}
        rendered = gate.inventory(original, hosts)
        self.assertTrue(rendered.startswith('[etcd]\n192.168.122.243\n[kube_master]\n192.168.122.246\n'))
        self.assertIn("ceph_hostname='actual-135'", rendered)
        self.assertNotIn('ceph_allow_test_mappers', rendered)
        self.assertNotIn('/dev/mapper/', rendered)
        self.assertIn('ansible_python_interpreter=/usr/bin/python3.12', rendered)

    def test_real_product_handoff_has_no_test_override_or_download(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, 'STATE', Path(directory)):
            subject = gate.Gate('by-id-v1366-fixture')
            with patch.object(gate, 'run') as run:
                subject.product('fixture')
                argv = run.call_args.args[0]
                self.assertEqual(argv, ['kubecli', 'setup', 'k8s-dev', '08'])
                self.assertNotIn('download', argv)
                self.assertNotIn('ceph_allow_test_mappers=true', argv)

    def test_clients_reuses_ready_kubernetes_and_matches_two_worker_affinity(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, 'STATE', Path(directory)), patch.object(gate, 'CLUSTER', Path(directory)):
            subject = gate.Gate('by-id-v1366-fixture')
            (Path(directory) / 'kubectl.kubeconfig').write_text('fixture')
            nodes = {'items': [{'status': {'nodeInfo': {'kubeletVersion': 'v1.36.6'},
                       'conditions': [{'type': 'Ready', 'status': 'True'}]}} for _ in range(4)]}
            with patch.object(subject, 'config') as config, patch.object(subject, 'kubectl', return_value=json.dumps(nodes)), \
                    patch.object(subject, 'product', side_effect=ValueError('handoff fixture')) as product:
                with self.assertRaisesRegex(ValueError, 'handoff fixture'): subject.clients()
                config.assert_called_once_with({'ceph_csi_install': 'yes', 'ceph_csi_provisioner_replicas': 2})
                product.assert_called_once_with('install-kubernetes-csi', '08')

    def test_incomplete_prerequisite_and_accepted_stage_refuse_before_action(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, 'STATE', Path(directory)):
            subject = gate.Gate('by-id-v1366-fixture')
            with patch.object(subject, 'install') as install:
                with self.assertRaisesRegex(ValueError, 'prerequisites'): subject.execute('install')
                install.assert_not_called()
            subject.data['cases'] = {'prepare': 'pass'}
            with patch.object(subject, 'prepare') as prepare:
                with self.assertRaisesRegex(ValueError, 'must not be repeated'): subject.execute('prepare')
                prepare.assert_not_called()

    def test_failed_product_stage_remains_failed_and_stops_dependents(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, 'STATE', Path(directory)):
            subject = gate.Gate('by-id-v1366-fixture')
            subject.data['cases'] = {'prepare': 'pass', 'reject': 'pass'}
            with patch.object(subject, 'install', side_effect=ValueError('fixture failure')):
                with self.assertRaises(ValueError): subject.execute('install')
            self.assertEqual(json.loads(subject.journal.read_text())['cases']['install'], 'fail')
            with self.assertRaisesRegex(ValueError, 'prerequisites'): subject.execute('idempotence')

    def test_rejection_restores_inventory_even_when_expected_failure_is_not_proven(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, 'STATE', Path(directory)), patch.object(gate, 'CLUSTER', Path(directory)):
            subject = gate.Gate('by-id-v1366-fixture')
            subject.data['hosts'] = {gate.STORAGE[0]: {'disks': [{'identity': 'serial-A'}]}}
            inventory = Path(directory) / 'hosts'
            original = "node ceph_device_ids='serial-A,serial-B'\n"
            inventory.write_text(original)
            with patch.object(subject, 'product', side_effect=ValueError('broken invocation')):
                with self.assertRaises(ValueError): subject.reject()
            self.assertEqual(inventory.read_text(), original)

    def test_final_is_a_prerequisite_guarded_scoped_cleanup(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(gate, 'STATE', Path(directory)):
            subject = gate.Gate('by-id-v1366-fixture')
            with patch.object(subject, 'final') as final:
                with self.assertRaisesRegex(ValueError, 'prerequisites'): subject.execute('final')
                final.assert_not_called()
        self.assertNotEqual(gate.NAMESPACE, 'ceph-csi')
        self.assertEqual(gate.COMPUTE, ('192.168.122.243', '192.168.122.246', '192.168.122.210', '192.168.122.193'))


if __name__ == '__main__':
    unittest.main()
