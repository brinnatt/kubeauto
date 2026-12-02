"""Release admission must remain closed without complete, current acceptance."""
import json
import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from upgrade.product import entrypoint, release_policy
from upgrade.product.launcher import UpgradeAdmissionRefused
from upgrade.tests import test_launcher as launcher_fixture
from upgrade import validate

class ReleasePolicyContracts(unittest.TestCase):
    def maintenance_fixture(self):
        fixture, _, _ = self.complete_release_fixture()
        original = fixture.root / release_policy.VERSION_DIRECTORY / 'test-matrix.yaml'
        shutil.copyfile(fixture.matrix, original)
        shutil.copyfile(fixture.matrix.parent/'release.yaml', original.parent/'release.yaml')
        root = fixture.root.parent / (fixture.root.name+'-maintenance')
        shutil.copytree(fixture.root, root)
        self.addCleanup(shutil.rmtree, root)
        changed = root/'upgrade/product/entrypoint.py'
        changed.write_text('accepted maintenance fixture = True\n')
        matrix = validate.read_mapping(Path(__file__).parents[1]/'v1.36.6/harbor-maintenance-practice.yaml')
        raw = root.parent/(root.name+'-raw'); raw.mkdir(); self.addCleanup(shutil.rmtree,raw)
        records = []
        markers = ['HARBOR_MAINTENANCE_CONTRACTS_PASS', 'HARBOR_MAINTENANCE_PATHS_PASS']
        markers += ['HARBOR_PRODUCTION_'+g+'_PASS' for g in ('MULTIARCH','KUBERNETES','IDENTITY','GOVERNANCE')]
        markers += ['HARBOR_MAINTENANCE_RESTORE_'+g+'_PASS' for g in ('214','215')]
        markers += ['HARBOR_MAINTENANCE_CLEANUP_PASS']*2
        for i, marker in enumerate(markers):
            prefix = raw/str(i)
            log = Path(str(prefix)+'.log'); log.write_text(marker+'\nFIXTURE_EXIT rc=0\n')
            for suffix in ('.exit','.finalized'):Path(str(prefix)+suffix).write_text('0\n')
            records.append({'kind':'durable','path':str(log),'sha256':hashlib.sha256(log.read_bytes()).hexdigest(),
                            'prefix':str(prefix),'marker':marker,'exit_marker':'FIXTURE_EXIT'})
        action = raw/'action.json'
        action.write_text(json.dumps({'status':'completed','conclusion':'success','head_sha':'a'*40,'id':1}))
        records.append({'kind':'actions','path':str(action),'sha256':hashlib.sha256(action.read_bytes()).hexdigest(),
                        'head_sha':'a'*40,'run_id':1})
        proof = root/release_policy.VERSION_DIRECTORY/'fixture-maintenance.json'
        proof.write_text(json.dumps({'accepted':True,'case_ids':[c['id'] for c in matrix['cases']],
            'target':matrix['target'],'claim':'isolated fixture; no project acceptance',
            'input_files':{'upgrade/product/entrypoint.py':hashlib.sha256(changed.read_bytes()).hexdigest()},
            'raw_records':records}))
        for case in matrix['cases']:case.update(status='pass',evidence=str(proof.relative_to(root)))
        supplement = root/release_policy.VERSION_DIRECTORY/'harbor-maintenance-practice.yaml'
        import yaml
        supplement.write_text(yaml.safe_dump(matrix))
        return fixture.root,root,root/release_policy.VERSION_DIRECTORY/'test-matrix.yaml',supplement,proof

    def test_maintenance_export_reuses_original_acceptance_and_binds_only_covered_changes(self):
        baseline,root,matrix,supplement,proof = self.maintenance_fixture()
        output = root/'policy.json'
        policy = release_policy.export(root,matrix,output,baseline_root=baseline,supplement=supplement)
        self.assertEqual(set(policy['maintenance_acceptance']['changed_inputs']),{'upgrade/product/entrypoint.py'})
        self.assertEqual(len(policy['maintenance_acceptance']['supplement_accepted_ids']),10)
        release_policy.admit_build(root,matrix,output)
        (root/'requirements').write_text('unqualified dependency\n')
        with self.assertRaisesRegex(UpgradeAdmissionRefused,'requirements'):
            release_policy.export(root,matrix,root/'refused.json',baseline_root=baseline,supplement=supplement)
        self.assertFalse((root/'refused.json').exists())

    def test_maintenance_export_refuses_pending_stale_original_and_changed_upgrade_matrix(self):
        import yaml
        baseline,root,matrix,supplement,proof = self.maintenance_fixture()
        output = root/'refused.json'
        original = supplement.read_text(); data=yaml.safe_load(original)
        data['cases'][-1]['status']='pending';supplement.write_text(yaml.safe_dump(data))
        with self.assertRaisesRegex(UpgradeAdmissionRefused,'incomplete'):
            release_policy.export(root,matrix,output,baseline_root=baseline,supplement=supplement)
        supplement.write_text(original)
        (baseline/'upgrade/official.txt').write_text('stale original input\n')
        with self.assertRaisesRegex(UpgradeAdmissionRefused,'original acceptance'):
            release_policy.export(root,matrix,output,baseline_root=baseline,supplement=supplement)
        matrix.write_text(matrix.read_text()+'\n# rewritten\n')
        with self.assertRaisesRegex(UpgradeAdmissionRefused,'rewrite'):
            release_policy.export(root,matrix,output,baseline_root=baseline,supplement=supplement)
        self.assertFalse(output.exists())

    def test_maintenance_export_checks_carried_inputs_and_original_durable_receipts(self):
        baseline,root,matrix,supplement,_ = self.maintenance_fixture()
        names=('roles/longhorn/files/block-check.py','roles/longhorn/files/longhorn.py')
        hashes={}
        for name in names:
            path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('accepted equivalent fixture\n')
            hashes[name]=hashlib.sha256(path.read_bytes()).hexdigest()
        with self.assertRaisesRegex(UpgradeAdmissionRefused,'lack accepted coverage'):
            release_policy.export(root,matrix,root/'refused.json',baseline_root=baseline,supplement=supplement)
        durable=root.parent/(root.name+'-raw')/'carried.exit';durable.write_text('0\n')
        receipt={'rc':0,'durable':{'.exit':{'path':str(durable),'sha256':hashlib.sha256(durable.read_bytes()).hexdigest()}}}
        stages={'install','rwo','rwx','snapshot','fault','maintenance','backup','final'}
        accepted={key:{stage:receipt for stage in values} for key,values in {
            'shared':{'artifacts','inventory','v1install'},'v1':stages,'v2':stages|{'linked','prepare'}}.items()}
        carry=release_policy.VERSION_DIRECTORY+'/carried-fixture.json'
        proof={'status':'pass','scope':{'kubernetes':release_policy.TARGET,'longhorn':'1.12.2'},
               'source':{'qualified_product_inputs':{'v1':hashes,'v2':hashes}},'accepted':accepted,
               'artifact_inventory':receipt['durable']['.exit'],
               'baseline':{key:receipt['durable']['.exit'] for key in ('full_ga','patch_carry','target_release')},
               'documentation':{'path':'unrelated-changed-documentation-checker','sha256':'0'*64}}
        (root/carry).write_text(json.dumps(proof))
        policy=release_policy.export(root,matrix,root/'policy.json',baseline_root=baseline,supplement=supplement,carry=carry)
        self.assertEqual(len(policy['maintenance_acceptance']['changed_inputs']),3)
        durable.write_text('1\n')
        with self.assertRaisesRegex(UpgradeAdmissionRefused,'reference changed'):
            release_policy.export(root,matrix,root/'refused.json',baseline_root=baseline,supplement=supplement,carry=carry)
        durable.write_text('0\n');proof['accepted']['v2'].pop('final');(root/carry).write_text(json.dumps(proof))
        with self.assertRaisesRegex(UpgradeAdmissionRefused,'complete native scope'):
            release_policy.export(root,matrix,root/'refused.json',baseline_root=baseline,supplement=supplement,carry=carry)

    def complete_release_fixture(self):
        fixture = launcher_fixture.LauncherContracts(methodName='runTest')
        fixture.setUp(); self.addCleanup(fixture.doCleanups)
        fixture.data['meta'].update(source=release_policy.SOURCE, target=release_policy.TARGET)
        release = fixture.matrix.parent/'release.yaml'
        import yaml
        combination = yaml.safe_load(release.read_text())
        combination.update(source_kubernetes=release_policy.SOURCE, target_kubernetes=release_policy.TARGET)
        release.write_text(yaml.safe_dump(combination))
        evidence = fixture.root/'upgrade/private-fixture'; evidence.mkdir()
        (evidence/'run.log').write_text('FIXTURE_PASS\nLAB_CLEAN_VERIFY_PASS\n')
        for name in ['exit', 'finalized']:(evidence/name).write_text('0\n')
        def reference(path):
            return {'path':str(path.relative_to(fixture.root)),
                    'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
        official = fixture.root/'upgrade/official.txt'
        for case in fixture.data['cases']:
            case.update(status='pass', subcase_expansion_complete=True, subcases=['isolated-boundary'],
                        evidence='upgrade/private-fixture/'+case['id']+'.json', success_marker='FIXTURE_PASS')
            value = {'schema_version':1, 'accepted':True, 'source':release_policy.SOURCE,
                     'target':release_policy.TARGET, 'case_ids':[case['id']],
                     'method':'live' if case['id'] in validate.LIVE_CASES else 'static',
                     'claim':'Isolated release packaging fixture; no project acceptance',
                     'covered_subcases':['isolated-boundary'],
                     'inputs':{'upgrade/official.txt':reference(official)['sha256']},
                     'references':[reference(official)], 'checks':[{'command':'fixture','rc':0}],
                     'run_id':'isolated-fixture', 'durable_rc':0, 'finalized_rc':0, 'failure_markers':0,
                     'success_marker':'FIXTURE_PASS', 'cleanup_marker':'LAB_CLEAN_VERIFY_PASS',
                     'business_assertions':['isolated-fixture'], 'log':reference(evidence/'run.log'),
                     'durable_exit':reference(evidence/'exit'), 'durable_finalized':reference(evidence/'finalized')}
            (fixture.root/case['evidence']).write_text(json.dumps(value))
        fixture.save()
        product = fixture.root/'upgrade/product'; product.mkdir()
        (product/'entrypoint.py').write_text('accepted = True\n')
        (product/'node.yml').write_text('[]\n')
        (product/'containerd-config-v3.toml').write_text('version=3\n')
        target = fixture.root/('upgrade/'+release_policy.TARGET); target.mkdir()
        (target/'artifact-pins.json').write_text('{}\n')
        for name in ['kubecli.py','runtime_hook.py','build.py','kubecli-onefile.spec','requirements']:
            (fixture.root/name).write_text('accepted fixture\n')
        return fixture, evidence, target/'release-policy.json'

    def test_clean_checkout_build_uses_exported_policy_without_private_evidence(self):
        fixture, evidence, policy = self.complete_release_fixture()
        release_policy.export(fixture.root, fixture.matrix, policy)
        shutil.rmtree(evidence)
        # Reproduces the former spec failure through actual matrix admission.
        with self.assertRaises(UpgradeAdmissionRefused):
            release_policy.export(fixture.root, fixture.matrix, fixture.root/'must-not-exist.json')
        self.assertEqual(release_policy.admit_build(fixture.root, fixture.matrix, policy)['accepted_ids'],
                         release_policy.ACCEPTANCE_IDS)
        (fixture.root/'upgrade/product/entrypoint.py').write_text('unaccepted = True\n')
        with self.assertRaisesRegex(UpgradeAdmissionRefused, 'build inputs'):
            release_policy.admit_build(fixture.root, fixture.matrix, policy)

    def test_build_policy_refuses_changed_matrix_or_missing_policy(self):
        fixture, evidence, policy = self.complete_release_fixture()
        release_policy.export(fixture.root, fixture.matrix, policy)
        fixture.matrix.write_text(fixture.matrix.read_text()+'\n# changed after acceptance\n')
        with self.assertRaisesRegex(UpgradeAdmissionRefused, 'matrix'):
            release_policy.admit_build(fixture.root, fixture.matrix, policy)
        policy.unlink()
        with self.assertRaises(UpgradeAdmissionRefused):
            release_policy.admit_build(fixture.root, fixture.matrix, policy)

    def test_incomplete_fixture_cannot_create_customer_policy(self):
        # The project matrix can legitimately reach GA. Refusal must use an
        # isolated pending matrix, never depend on the delivery still pending.
        fixture = launcher_fixture.LauncherContracts(methodName='runTest')
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        output = fixture.root/'policy.json'
        with self.assertRaisesRegex(UpgradeAdmissionRefused, 'UPG-03'):
            release_policy.export(fixture.root, fixture.matrix, output)
        self.assertFalse(output.exists())

    def test_packaged_admission_requires_actual_data_closure_and_exact_transition(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            product = root/'upgrade/product'; product.mkdir(parents=True)
            (product/'node.yml').write_text('fixture tasks\n')
            (product/'containerd-config-v3.toml').write_text('version = 3\n')
            version = root/'upgrade/v1.36.6'; version.mkdir()
            (version/'artifact-pins.json').write_text('{"fixture":true}\n')
            policy = {'schema_version':1,'source':'v1.35.10','target':'v1.36.6',
                'accepted_ids':release_policy.ACCEPTANCE_IDS,
                'runtime_data':release_policy.runtime_data(root)}
            path = root/'policy.json'; path.write_text(json.dumps(policy))
            self.assertEqual(release_policy.admit_packaged(root,path),policy)
            (product/'node.yml').write_text('changed fixture\n')
            with self.assertRaisesRegex(UpgradeAdmissionRefused,'differs'):
                release_policy.admit_packaged(root,path)
            (product/'node.yml').unlink()
            with self.assertRaises(UpgradeAdmissionRefused):release_policy.admit_packaged(root,path)
            path.unlink()
            with self.assertRaisesRegex(UpgradeAdmissionRefused,'missing'):
                release_policy.admit_packaged(root,path)

    def test_frozen_customer_entry_refuses_missing_policy_before_runner(self):
        with patch.object(entrypoint.sys,'frozen',True,create=True), \
             patch.object(entrypoint,'admit_packaged',side_effect=UpgradeAdmissionRefused('missing policy')), \
             patch.object(entrypoint,'run_next_hop') as runner:
            with self.assertRaisesRegex(UpgradeAdmissionRefused,'missing policy'):
                entrypoint.run_minor_upgrade(object(),'customer')
            runner.assert_not_called()

    def test_source_entry_never_falls_back_when_matrix_is_missing(self):
        with patch.object(entrypoint,'DEFAULT_MATRIX',Path('/nonexistent-upgrade-matrix')), \
             patch.object(entrypoint,'run_next_hop') as runner:
            with self.assertRaisesRegex(RuntimeError,'admission matrix'):
                entrypoint.run_minor_upgrade(object(),'customer')
            runner.assert_not_called()

    def test_actual_manager_does_not_route_missing_admission_to_legacy_playbook(self):
        from service.cluster.manager import ClusterManager
        manager=ClusterManager.__new__(ClusterManager)
        with patch.object(manager,'_validate_for_setup'),patch.object(manager,'_show_component_versions'), \
             patch('service.cluster.manager.confirm_action',return_value=True), \
             patch.object(entrypoint,'DEFAULT_MATRIX',Path('/nonexistent-upgrade-matrix')), \
             patch.object(manager,'_run_playbook') as legacy:
            with self.assertRaisesRegex(RuntimeError,'admission matrix'):
                manager.cluster_command('customer','upgrade')
            legacy.assert_not_called()
