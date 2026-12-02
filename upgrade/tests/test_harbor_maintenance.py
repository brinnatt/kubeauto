"""Bounded stopping-release admission, durable handoffs and native fixtures."""
import ast
from contextlib import nullcontext
import json
import os
from pathlib import Path
import tempfile
import unittest
import types
from unittest.mock import patch

import yaml

from upgrade.lab import harbor_maintenance as maintenance
from upgrade import validate
from upgrade.product import launcher


class MaintenanceContracts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.session = maintenance.Session('hmp-contract', 'arm64', self.root/'run')

    def test_scope_refuses_foreign_identity_and_architecture(self):
        for run, arch in [('hmp-../outside','arm64'),('hmp-valid','s390x'),('hpp-old','amd64')]:
            with self.assertRaises(ValueError):maintenance.scope_plan(run,arch)
        self.assertEqual(self.session.server,maintenance.base.ARM)
        case=self.session.case('v2.14.6')
        self.assertEqual(case.server,maintenance.base.ARM)
        self.assertEqual(case.data_prefix,self.session.prefix)
        self.session.local_port=1234
        self.assertEqual(self.session.case('v2.15.5').local_port,1234)

    def test_governance_repair_refuses_without_a_failed_owned_receipt(self):
        case=self.session.case('v2.14.6')
        with patch.object(case,'accepted'),patch.object(case,'api') as api,patch.object(case,'python') as remote:
            with self.assertRaisesRegex(ValueError,'failed governance receipt'):case.repair_governance()
            api.assert_not_called();remote.assert_not_called()
            case.data['completed']={'governance':'already-accepted'}
            with self.assertRaisesRegex(ValueError,'immutable'):case.repair_governance()
            api.assert_not_called();remote.assert_not_called()

    def test_control_stages_all_accepted_evidence_not_only_initial_prerequisites(self):
        from unittest.mock import MagicMock
        matrix=self.root/'admission.yaml'
        cases=[{'status':'pass','evidence':'proof-'+str(i)+'.json'} for i in range(3)]
        matrix.write_text(yaml.safe_dump({'cases':cases}))
        for case in cases:(self.root/case['evidence']).write_text(json.dumps({'input_files':{},'raw_records':[]}))
        archive=MagicMock()
        with patch.object(maintenance,'ROOT',self.root),patch.object(maintenance,'MATRIX',matrix), \
                patch.object(maintenance.subprocess,'check_output',return_value=''), \
                patch.object(maintenance.tarfile,'open',return_value=archive), \
                patch.object(self.session,'remote'),patch.object(self.session,'python',side_effect=RuntimeError('before mutation')):
            with self.assertRaisesRegex(RuntimeError,'before mutation'):self.session.stage_control()
        added={call.args[0] for call in archive.__enter__.return_value.add.call_args_list}
        self.assertTrue({self.root/c['evidence'] for c in cases}<=added)

    def test_cold_daemon_composition_keeps_containerd_sockets_within_kernel_limit(self):
        import shlex
        case=self.session.case('v2.14.6')
        self.assertGreater(len(case.prefix+'/cold-exec/containerd/containerd-debug.sock'),104)
        with patch.object(case,'python') as python,patch.object(case,'remote') as remote, \
                patch.object(case,'poll',side_effect=ValueError('stop-before-client')):
            with self.assertRaisesRegex(ValueError,'stop-before-client'):case.cold_keeper('sha256:keeper')
            arguments=shlex.split(remote.call_args_list[0].args[1])
            runtime=next(a.split('=',1)[1] for a in arguments if a.startswith('--exec-root='))
            self.assertLessEqual(len(runtime+'/containerd/containerd-debug.sock'),104)
            self.assertIn('--data-root='+case.prefix+'/cold-data',arguments)
            self.assertEqual(python.call_args.kwargs,{})
            self.assertEqual(python.call_args.args[2]['runtime'],runtime)
            self.assertEqual(remote.call_args_list[-1].args[1],'systemctl stop kubeauto-harbor-cold')

    def test_cold_runtime_cleanup_refuses_foreign_owner(self):
        from unittest.mock import Mock
        tree=ast.parse(Path(maintenance.base.__file__).read_text())
        code=next(ast.literal_eval(c.args[1]) for c in ast.walk(tree)
                  if isinstance(c,ast.Call) and isinstance(c.func,ast.Attribute) and c.func.attr=='python'
                  and len(c.args)>1 and isinstance(c.args[1],ast.Constant)
                  and "r=Path(payload['runtime']);assert not r.is_symlink()" in str(c.args[1].value))
        runtime=self.root/'runtime';runtime.mkdir();(runtime/'owner').write_text('foreign')
        payload={'prefix':'owned','runtime':str(runtime)}
        with patch.dict('sys.modules',subprocess=types.SimpleNamespace(run=Mock(return_value=types.SimpleNamespace(returncode=1)))):
            with self.assertRaises(AssertionError):exec(code,{'payload':payload})
            self.assertTrue(runtime.is_dir())
            (runtime/'owner').write_text('owned');exec(code,{'payload':payload});self.assertFalse(runtime.exists())

    def test_native_loopback_start_failure_reaps_own_created_container(self):
        case=self.session.case('v2.14.6');calls=[]
        def docker(host,args,**kwargs):
            calls.append(args)
            if args[0]=='image':return {'out':json.dumps([{'Architecture':'amd64','Id':'digest','RepoDigests':[]}])}
            if args[0]=='start':raise RuntimeError('start failed')
            return {'out':''}
        with patch.object(case,'remove_cached'),patch.object(case,'docker',side_effect=docker):
            with self.assertRaisesRegex(RuntimeError,'start failed'):
                case.native_run(maintenance.base.SERVER,'owned:v1','v1',identity=('reader','fixture'))
        self.assertIn(['create','--network=none','--name',case.ns+'-http','owned:v1'],calls)
        self.assertEqual(calls[-1],['rm','-f',case.ns+'-http'])

    def test_restore_saves_original_snapshot_before_backup_and_refuses_blind_replay(self):
        case=self.session.case('v2.14.6');saved=self.session.directory/'stopping-214-snapshot.json'
        snapshot={'original':'pre-backup'}
        def backup(*args):
            self.assertEqual(json.loads(saved.read_text()),snapshot)
            raise RuntimeError('stop before backup')
        with patch.object(self.session,'case',return_value=case),patch.object(case,'accepted'), \
                patch.object(self.session,'case_snapshot',return_value=snapshot), \
                patch.object(self.session,'maintenance',side_effect=backup):
            with self.assertRaisesRegex(RuntimeError,'stop before backup'):self.session.restore_target('214')
            with self.assertRaisesRegex(ValueError,'saved restore boundary'):self.session.restore_target('214')
            with self.assertRaisesRegex(ValueError,'failed restore-verification'):self.session.restore_target('214',resume=True)

    def test_resumed_restore_anchors_refuse_changed_accepted_content(self):
        case=self.session.case('v2.14.6')
        robot={'id':1,'name':'ci','level':'project','permissions':[{'kind':'project','namespace':case.project,
                'access':[{'resource':'repository','action':'pull'}]}],'duration':1,'expires_at':10}
        case.data.update(project_id=3,robots={'ci':robot},images={'v1-amd64':'one','v2-amd64':'two'},
                         indexes={'v1':{'index_digest':'index-one'},'v2':{'index_digest':'index-two'}})
        snapshot={'project':{'project_id':3,'name':case.project},'visibility':'false','robots':[robot],
                  'indexes':{'v1':'index-one','v2':'index-two'},'rotated':'one','keeper':'two',
                  'quota':[{'hard':{'storage':100}}],
                  'immutable':[{'disabled':False,'tag_selectors':[{'kind':'doublestar','decoration':'matches','pattern':'v1'}]}],
                  'retention':{'scope':{'level':'project','ref':3},'rules':[{'tag_selectors':[{'pattern':'keep'}]}]}}
        with patch.object(case,'accepted',return_value={'quota':{'hard':100}}):
            self.session.restored_case_anchors(case,snapshot)
            snapshot['keeper']='changed'
            with self.assertRaisesRegex(ValueError,'accepted content'):self.session.restored_case_anchors(case,snapshot)

    def test_snapshot_normalizes_permission_order_but_preserves_authorization_changes(self):
        import copy
        snapshot={'robots':[{'id':7,'expires_at':100,'permissions':[
            {'kind':'project','namespace':'one','access':[{'resource':'repository','action':'pull'},
                                                       {'resource':'repository','action':'push'}]},
            {'kind':'project','namespace':'two','access':[{'resource':'repository','action':'pull'}]}]}],
            'keeper':'sha256:accepted'}
        reordered=copy.deepcopy(snapshot)
        reordered['robots'][0]['permissions'][0]['access'].reverse()
        reordered['robots'][0]['permissions'].reverse()
        canonical=self.session.canonical_snapshot
        self.assertEqual(canonical(snapshot),canonical(reordered))
        self.assertEqual(snapshot['robots'][0]['permissions'][0]['access'][0]['action'],'pull')
        for field in ('revoke','grant','scope','expiry','digest','duplicate'):
            changed=copy.deepcopy(snapshot);robot=changed['robots'][0];permission=robot['permissions'][0]
            if field=='revoke':permission['access'].pop()
            elif field=='grant':permission['access'].append({'resource':'repository','action':'delete'})
            elif field=='scope':permission['namespace']='foreign'
            elif field=='expiry':robot['expires_at']=101
            elif field=='digest':changed['keeper']='sha256:changed'
            else:permission['access'].append(permission['access'][0])
            self.assertNotEqual(canonical(snapshot),canonical(changed),field)

    def test_paths_resume_requires_actual_failure_and_preserves_completed_migration(self):
        with patch.object(self.session,'python') as remote,patch.object(self.session,'maintenance') as product:
            with self.assertRaisesRegex(ValueError,'failed paths receipt'):self.session.resume_main_path()
            remote.assert_not_called();product.assert_not_called()
            (self.session.directory/'paths-failed.exit').write_text('1\n')
            remote.return_value=types.SimpleNamespace(stdout='{"phase":"v2.16.0-ready"}')
            self.session.resume_main_path()
            product.assert_called_once_with('upgrade','main-216','v2.16.0')
            self.session.data['completed']={'paths':'accepted'}
            with self.assertRaisesRegex(ValueError,'immutable'):self.session.resume_main_path()

    def test_paths_resume_remote_boundary_refuses_changed_owner_phase_or_new_fork(self):
        tree=ast.parse(Path(maintenance.__file__).read_text())
        code=next(ast.literal_eval(c.args[1]) for c in ast.walk(tree)
                  if isinstance(c,ast.Call) and isinstance(c.func,ast.Attribute) and c.func.attr=='python'
                  and len(c.args)>1 and isinstance(c.args[1],ast.Constant)
                  and "f=p/'backups/main-216/receipt.json'" in str(c.args[1].value))
        p=self.root/'owned';(p/'backups/main-216').mkdir(parents=True);(p/'owner').write_text('hmp-contract')
        receipt={'phase':'v2.16.0-ready','source':'v2.15.5','target':'v2.16.0',
                 'data_directory':str(p/'data'),'architecture':'arm64'}
        f=p/'backups/main-216/receipt.json';f.write_text(json.dumps(receipt))
        namespace={'json':json,'payload':{'prefix':str(p),'run_id':'hmp-contract','architecture':'arm64'}}
        exec(code,namespace)
        for field,value in [('phase','restore-intent'),('source','v2.14.6'),('target','v2.15.5'),
                            ('data_directory','/foreign'),('architecture','amd64')]:
            f.write_text(json.dumps(dict(receipt,**{field:value})))
            with self.assertRaises(AssertionError):exec(code,namespace)
        f.write_text(json.dumps(receipt));(p/'backups/214-direct-216').mkdir()
        with self.assertRaises(AssertionError):exec(code,namespace)

    def test_direct_database_retry_refuses_unproven_failure_and_other_cpu(self):
        with patch.object(self.session,'python') as remote,patch.object(self.session,'maintenance') as product:
            with self.assertRaisesRegex(ValueError,'failed paths receipt'):self.session.resume_direct_paths()
            failed=self.session.directory/'paths-original.exit';failed.write_text('1\n')
            failed.with_suffix('.log').write_text('a different failure')
            with self.assertRaisesRegex(ValueError,'recorded direct migration failure'):self.session.resume_direct_paths()
            self.session.data['completed']={'paths':'accepted'}
            with self.assertRaisesRegex(ValueError,'immutable'):self.session.resume_direct_paths()
            other=maintenance.Session('hmp-contract','amd64',self.root/'other')
            with self.assertRaisesRegex(ValueError,'ARM-only'):other.resume_direct_paths()
            remote.assert_not_called();product.assert_not_called()

    def test_direct_retry_requires_restored_original_checkpoints_and_unused_new_backup(self):
        tree=ast.parse(Path(maintenance.__file__).read_text())
        code=next(ast.literal_eval(c.args[1]) for c in ast.walk(tree)
                  if isinstance(c,ast.Call) and isinstance(c.func,ast.Attribute) and c.func.attr=='python'
                  and len(c.args)>1 and isinstance(c.args[1],ast.Constant)
                  and "for name,source,target in [('main-216'" in str(c.args[1].value))
        p=self.root/'owned-direct';p.mkdir();(p/'owner').write_text('hmp-contract')
        rows=[('main-216','v2.15.5','v2.16.0'),('to-215','v2.14.6','v2.15.5'),
              ('214-direct-216','v2.14.6','v2.16.0')]
        for name,source,target in rows:
            b=p/'backups'/name;b.mkdir(parents=True);(b/'preserved-quarantine').mkdir()
            (b/'receipt.json').write_text(json.dumps({'phase':'restored','source':source,'target':target,
                'architecture':'arm64','data_directory':str(p/'data')}))
        namespace={'json':json,'payload':{'prefix':str(p),'run_id':'hmp-contract'}}
        exec(code,namespace)
        f=p/'backups/214-direct-216/receipt.json';original=json.loads(f.read_text())
        for field,value in [('phase','upgrade-intent'),('architecture','amd64'),('data_directory','/foreign')]:
            f.write_text(json.dumps(dict(original,**{field:value})))
            with self.assertRaises(AssertionError):exec(code,namespace)
        f.write_text(json.dumps(original));(p/'backups/214-direct-216-pg187').mkdir()
        with self.assertRaises(AssertionError):exec(code,namespace)

    def test_pending_or_missing_handoff_refuses_before_any_lease(self):
        stages=['prepare','upgrade-214','upgrade-215','restore-214','restore-215','paths',
                'case-214-seed','case-215-prepare']
        with patch.object(self.session,'leases') as leases:
            for stage in stages:
                with self.subTest(stage=stage), patch.object(launcher,'admit_static') as admit:
                    with self.assertRaisesRegex(ValueError,'prerequisite'):
                        self.session.run(stage)
                    admit.assert_called_once()
            leases.assert_not_called()
            with self.assertRaisesRegex(ValueError,'unreviewed'):
                self.session.run('wipe-everything')

    def test_image_cleanup_handles_digest_only_rows_without_deleting_foreign_tags(self):
        from unittest.mock import Mock
        with patch.object(self.session,'python') as remote:self.session.cleanup_images()
        code=remote.call_args.args[1];authority=maintenance.base.AUTHORITY
        rows=[{'Repository':authority+'/owned/web','Tag':'v1','Digest':'sha256:one'},
              {'Repository':authority+'/owned/web','Tag':'<none>','Digest':'sha256:two'},
              {'Repository':'shared/cache','Tag':'keep','Digest':'sha256:two'}]
        process=types.SimpleNamespace(check_output=Mock(side_effect=[
            '\n'.join(json.dumps(r) for r in rows),'shared/cache\n']),run=Mock())
        with patch.dict('sys.modules',subprocess=process):exec(code,{'json':json,'payload':authority})
        arguments=process.run.call_args.args[0]
        self.assertEqual(set(arguments[3:]),{authority+'/owned/web:v1',authority+'/owned/web@sha256:two'})
        self.assertNotIn('-f',arguments)

    def test_cleanup_network_preserves_baseline_and_refuses_foreign_or_attached_networks(self):
        import copy
        from unittest.mock import Mock
        self.session.data['runtime_before']={self.session.server:{'networks':['baseline-id']}}
        with patch.object(self.session,'python',return_value=types.SimpleNamespace(stdout='{}')) as remote:
            self.session.cleanup_network()
        code,payload=remote.call_args.args[1:3]
        p=self.root/'network-owner';p.mkdir();(p/'owner').write_text('hmp-contract');payload['prefix']=str(p)
        own={'Id':'abcdef0123456789','Name':'harbor_harbor','Labels':{
            'com.docker.compose.project':'harbor','com.docker.compose.network':'harbor'},'Containers':{}}
        baseline={'Id':'baseline-id','Name':'preserved','Labels':{},'Containers':{}}
        for mode in ('own','foreign','attached','no-baseline'):
            row=copy.deepcopy(own);data=dict(payload)
            if mode=='foreign':row['Labels']['com.docker.compose.project']='other'
            if mode=='attached':row['Containers']={'active':'endpoint'}
            if mode=='no-baseline':data['baseline']=None
            process=types.SimpleNamespace(check_output=Mock(side_effect=[json.dumps({}),
                'abcdef0123456789 baseline-id',json.dumps([row,baseline])]),run=Mock())
            with patch.dict('sys.modules',subprocess=process):
                if mode=='own':
                    exec(code,{'json':json,'payload':data})
                    self.assertEqual(process.run.call_args.args[0],['docker','network','rm',own['Id']])
                else:
                    with self.assertRaises(AssertionError):exec(code,{'json':json,'payload':data})
                    process.run.assert_not_called()

    def test_cleanup_resume_requires_failure_and_validates_archived_bytes_before_mutation(self):
        import hashlib
        from unittest.mock import Mock
        with self.assertRaisesRegex(ValueError,'failed cleanup receipt'):self.session.resume_cleanup_archive()
        (self.session.directory/'cleanup-failed.exit').write_text('1\n')
        archive=self.root/'archive';archive.mkdir();(archive/'owner').write_text('hmp-contract')
        f=archive/'original.tar';f.write_bytes(b'original')
        retained={'host':self.session.server,'directory':'/var/tmp/kubeauto-harbor-maintenance-evidence/hmp-contract/arm64',
                  'files':{'original.tar':{'size':8,'sha256':hashlib.sha256(b'original').hexdigest()}}}
        (self.session.directory/'recovery-archive.json').write_text(json.dumps(retained))
        with patch.object(self.session,'python') as remote:self.session.resume_cleanup_archive()
        code,payload=remote.call_args.args[1:3]
        owner=self.root/'active';(owner/'backups').mkdir(parents=True);(owner/'owner').write_text('hmp-contract')
        payload['prefix']=str(owner);payload['archive']['directory']=str(archive)
        process=types.SimpleNamespace(check_output=Mock(return_value=''))
        with patch.dict('sys.modules',subprocess=process):
            exec(code,{'json':json,'payload':payload})
            f.write_bytes(b'tampered')
            with self.assertRaisesRegex(AssertionError,'bytes changed'):exec(code,{'json':json,'payload':payload})
            f.write_bytes(b'original');process.check_output.return_value='foreign-container'
            with self.assertRaisesRegex(AssertionError,'containers remain'):exec(code,{'json':json,'payload':payload})

    def test_receipt_needs_original_hash_and_both_durable_zeroes(self):
        prefix=self.session.directory/'inventory-contract'
        with patch.dict(os.environ,HARBOR_PRODUCTION_RECEIPT_PREFIX=str(prefix)):
            self.session.complete('inventory',{'actual':'read-only fixture'})
        for suffix in ('.exit','.finalized'):Path(str(prefix)+suffix).write_text('0\n')
        Path(str(prefix)+'.log').write_text('HARBOR_MAINTENANCE_INVENTORY_PASS\nHARBOR_PRODUCTION_EXIT rc=0\n')
        self.session.accepted('inventory')
        Path(str(prefix)+'.finalized').write_text('1\n')
        with self.assertRaisesRegex(ValueError,'durable'):self.session.accepted('inventory')

    def test_every_remote_program_and_shell_compile_before_transport(self):
        tree=ast.parse(Path(maintenance.__file__).read_text())
        checked=0
        for call in ast.walk(tree):
            if isinstance(call,ast.Call) and isinstance(call.func,ast.Attribute) and call.func.attr=='python' and len(call.args)>1:
                source='import json\npayload=None\n'+ast.literal_eval(call.args[1])
                ast.parse(source,feature_version=(3,9))
                self.assertNotIn('hashlib.file_digest',source)
                compile(source,'<remote-contract>','exec')
                checked+=1
        self.assertGreaterEqual(checked,15)
        import subprocess
        subprocess.run(['bash','-n',str(maintenance.ROOT/'upgrade/lab/harbor-maintenance.sh')],check=True)

    def test_cleanup_remote_program_rejects_foreign_container_before_removal(self):
        from unittest.mock import Mock
        tree=ast.parse(Path(maintenance.__file__).read_text())
        code=next(ast.literal_eval(c.args[1]) for c in ast.walk(tree)
                  if isinstance(c,ast.Call) and isinstance(c.func,ast.Attribute) and c.func.attr=='python'
                  and len(c.args)>1 and isinstance(c.args[1],ast.Constant)
                  and 'foreign container\'' in str(c.args[1].value))
        directory=self.root/'owned';directory.mkdir();(directory/'owner').write_text('hmp-contract')
        for foreign in (False,True):
            row={'Config':{'Labels':{'com.docker.compose.project.working_dir':
                 '/foreign/harbor' if foreign else str(directory)+'/data/harbor'}}}
            process=types.SimpleNamespace(check_output=Mock(side_effect=['owned-id',json.dumps([row])]),run=Mock())
            with patch.dict('sys.modules',subprocess=process):
                if foreign:
                    with self.assertRaisesRegex(AssertionError,'foreign'):
                        exec(code,{'payload':str(directory),'json':json})
                    process.run.assert_not_called()
                else:
                    exec(code,{'payload':str(directory),'json':json})
                    self.assertEqual(process.run.call_args.args[0],['docker','rm','-f','owned-id'])

    def test_backup_and_target_are_real_product_commands(self):
        with patch.object(self.session,'cli') as cli:
            self.session.maintenance('upgrade','to-215','v2.15.5')
            args=cli.call_args.args
            self.assertEqual(args[:3],('upgrade',self.session.ns,'--harbor'))
            self.assertEqual(args[args.index('--harbor-target-version')+1],'v2.15.5')
            self.assertNotIn('--harbor-bridge-package',args)
            self.session.maintenance('restore','stopping-214')
            self.assertNotIn('--harbor-target-version',cli.call_args.args)

    def test_product_mutation_uses_qualified_control_without_local_pip_ansible(self):
        with patch.object(self.session,'remote') as remote,patch.object(self.session,'command') as local, \
                patch.object(self.session,'control_transport',side_effect=nullcontext):
            with self.assertRaisesRegex(ValueError,'qualified control'):
                self.session.cli('setup','cluster','11',log='fixture.log')
            remote.assert_not_called();local.assert_not_called()
            self.session.data['control_staged']=True
            for command in ('setup','upgrade'):
                self.session.cli(command,'cluster',log='fixture.log')
                args=remote.call_args.args
                self.assertEqual(args[0],maintenance.base.SUPPLY)
                self.assertIn('PATH=/usr/local/bin:/usr/bin:/bin',args[1])
                self.assertIn('/usr/local/kubeauto/.venv/bin/python',args[1])
                self.assertIn(self.session.prefix+'/product/kubecli.py',args[1])
            local.assert_not_called()

    def test_control_bridge_pins_arm_host_key_and_reaps_tunnel_on_product_failure(self):
        from unittest.mock import Mock
        cluster=self.session.directory/'product/clusters'/self.session.ns;cluster.mkdir(parents=True)
        (cluster/'hosts').write_text('[harbor]\n'+maintenance.base.ARM+' NEW_INSTALL=true\n[all:vars]\nansible_ssh_common_args="-o BatchMode=yes"\n')
        process=Mock();process.poll.return_value=None
        with patch.object(self.session,'remote',side_effect=[
                types.SimpleNamespace(stdout=b'ssh-ed25519 CONTROL fixture'),
                types.SimpleNamespace(stdout=b'ssh-ed25519 ARM fixture')]), \
                patch.object(self.session,'python') as programs,patch.object(self.session,'poll'), \
                patch.object(maintenance.subprocess,'Popen',return_value=process) as popen:
            with self.assertRaisesRegex(RuntimeError,'product stopped'):
                with self.session.control_transport():raise RuntimeError('product stopped')
            argv=popen.call_args.args[0]
            self.assertIn('127.0.0.1:22922:'+maintenance.base.ARM+':22',argv)
            self.assertEqual(argv[-1],'root@'+maintenance.base.SUPPLY)
            desired=programs.call_args_list[1].args[2]['desired']
            self.assertIn(maintenance.base.DOMAIN+' ansible_host=127.0.0.1 ansible_port=22922',desired)
            self.assertIn('ansible_python_interpreter=/usr/bin/python3',desired)
            self.assertIn('StrictHostKeyChecking=yes',desired)
            self.assertIn('UserKnownHostsFile='+self.session.prefix+'/control-known-hosts',desired)
            self.assertEqual(programs.call_count,3)
            process.terminate.assert_called_once();process.wait.assert_called_once();process.stderr.close.assert_called_once()

    def test_control_bridge_refuses_prior_key_without_removing_it_and_amd64_needs_no_bridge(self):
        with patch.object(self.session,'remote',return_value=types.SimpleNamespace(stdout=b'ssh-ed25519 KEY fixture')), \
                patch.object(self.session,'python',side_effect=ValueError('prior control key')) as programs, \
                patch.object(maintenance.subprocess,'Popen') as popen:
            with self.assertRaisesRegex(ValueError,'prior control key'):
                with self.session.control_transport():self.fail('product must not run')
            self.assertEqual(programs.call_count,1);popen.assert_not_called()
            self.session.arch='amd64'
            with self.session.control_transport():pass
            self.assertEqual(programs.call_count,1);popen.assert_not_called()

    def test_control_key_cleanup_preserves_other_authorizations_and_rejects_foreign_marker(self):
        with patch.object(self.session,'python') as programs:self.session.remove_control_key()
        code,payload=programs.call_args.args[1:3]
        p=self.root/'key-owner';p.mkdir();(p/'owner').write_text('hmp-contract');payload['prefix']=str(p)
        authorized=self.root/'authorized';original=b'ssh-ed25519 SHARED baseline\n'
        added=b'\nssh-ed25519 CONTROL kubeauto-hmp-control-hmp-contract\n'
        marker=p/'control-key.appended';marker.write_bytes(added);authorized.write_bytes(original+added)
        real_path=Path
        def path(value):return authorized if str(value)=='/root/.ssh/authorized_keys' else real_path(value)
        with patch('pathlib.Path',side_effect=path):
            exec(code,{'json':json,'payload':payload})
            self.assertEqual(authorized.read_bytes(),original);self.assertFalse(marker.exists())
            marker.write_bytes(added.replace(b'hmp-contract',b'hmp-foreign'));authorized.write_bytes(original+marker.read_bytes())
            with self.assertRaises(AssertionError):exec(code,{'json':json,'payload':payload})
            self.assertTrue(marker.exists())

    def test_control_configuration_replaces_only_the_exact_owned_archive_input(self):
        prefix=self.root/'control';prefix.mkdir();(prefix/'owner').write_text('hmp-contract')
        cluster=self.root/'local';cluster.mkdir()
        original=yaml.safe_dump({'base_dir':'local','cluster_dir':'local-cluster','HARBOR_VER':'v2.13.0'})
        (cluster/'config.yml').write_text(original)
        target=prefix/'product'/'clusters'/self.session.ns/'config.yml'
        target.parent.mkdir(parents=True);target.write_text(original)
        self.session.prefix=str(prefix)
        def execute(host,code,payload):
            self.assertEqual(host,maintenance.base.SUPPLY)
            exec(code,{'payload':payload})
        with patch.object(self.session,'python',side_effect=execute):
            self.session.configure_control(cluster,str(prefix/'product'))
            actual=yaml.safe_load(target.read_text())
            self.assertEqual(actual['base_dir'],str(prefix/'product'))
            self.assertEqual(actual['HARBOR_VER'],'v2.13.0')
            self.assertEqual(target.stat().st_mode&0o777,0o600)
            target.write_text('foreign: configuration\n')
            with self.assertRaises(AssertionError):self.session.configure_control(cluster,str(prefix/'product'))
            self.assertEqual(target.read_text(),'foreign: configuration\n')
            target.write_text(original);(prefix/'owner').write_text('foreign-run')
            with self.assertRaises(AssertionError):self.session.configure_control(cluster,str(prefix/'product'))
            self.assertEqual(target.read_text(),original)

    def test_control_resume_retains_verified_package_and_requires_ownership(self):
        tree=ast.parse(Path(maintenance.__file__).read_text())
        code=next(ast.literal_eval(c.args[1]) for c in ast.walk(tree)
                  if isinstance(c,ast.Call) and isinstance(c.func,ast.Attribute) and c.func.attr=='python'
                  and len(c.args)>1 and isinstance(c.args[1],ast.Constant)
                  and "payload['resume']" in str(c.args[1].value))
        prefix=self.root/'retained';prefix.mkdir();(prefix/'owner').write_text('hmp-contract')
        package=prefix/'product/down/installer.tgz';package.parent.mkdir(parents=True);package.write_bytes(b'retained')
        payload={'prefix':str(prefix),'run_id':'hmp-contract','resume':True}
        exec(code,{'payload':payload});self.assertEqual(package.read_bytes(),b'retained')
        (prefix/'owner').write_text('foreign')
        with self.assertRaises(AssertionError):exec(code,{'payload':payload})

    def test_partial_preparation_cannot_blindly_reinstall_or_recreate_supply(self):
        with patch.object(self.session,'stage_control') as stage,patch.object(self.session,'cli') as cli:
            with self.assertRaisesRegex(ValueError,'owned preparation'):
                self.session.finish_prepare()
            self.session.data.update(fixture_hosts=[maintenance.base.SERVER,maintenance.base.ARM,maintenance.base.NODE],
                                     runtime_started=True)
            with self.assertRaises(FileNotFoundError):self.session.finish_prepare()
            stage.assert_not_called();cli.assert_not_called()

    def test_source_install_continuation_refuses_an_existing_data_tree(self):
        tree=ast.parse(Path(maintenance.__file__).read_text())
        code=next(ast.literal_eval(c.args[1]) for c in ast.walk(tree)
                  if isinstance(c,ast.Call) and isinstance(c.func,ast.Attribute) and c.func.attr=='python'
                  and len(c.args)>1 and isinstance(c.args[1],ast.Constant)
                  and 'inspect partially installed source before retry' in str(c.args[1].value))
        owned=self.root/'source';owned.mkdir()
        exec(code,{'payload':str(owned)})
        (owned/'data').mkdir()
        with self.assertRaisesRegex(AssertionError,'partially installed'):
            exec(code,{'payload':str(owned)})

    def test_source_readiness_resume_refuses_blind_or_accepted_replay(self):
        with patch.object(self.session,'python') as remote:
            with self.assertRaisesRegex(ValueError,'unaccepted ARM'):self.session.source_readiness_resume()
            self.session.data['control_staged']=True
            with self.assertRaisesRegex(ValueError,'actual failed'):self.session.source_readiness_resume()
            (self.session.directory/'prepare-failed.exit').write_text('1\n')
            log=self.session.directory/'product-setup-213.log';log.write_text('unrelated failure')
            with self.assertRaisesRegex(ValueError,'final inventory-alias'):self.session.source_readiness_resume()
            log.write_text('TASK [harbor : install harbor]\nTimeout when waiting for harbor-arm:28443\nfailed=1 unreachable=0')
            (self.session.directory/'ca.pem').write_text('retained-ca')
            self.session.source_readiness_resume()
            remote.assert_called_once()
            original=self.session.directory/'product-setup-213-before-readiness-resume.log'
            self.assertEqual(original.read_bytes(),log.read_bytes())
            self.assertIn("not (p/'source-ledger').exists()",remote.call_args.args[1])
            self.assertIn("image['Architecture']=='arm64'",remote.call_args.args[1])
            self.session.data['prepared']=True
            with self.assertRaisesRegex(ValueError,'unaccepted ARM'):self.session.source_readiness_resume()

    def test_source_readiness_continuation_uses_product_readiness_and_retains_credentials(self):
        cluster=self.session.directory/'product/clusters'/self.session.ns;cluster.mkdir(parents=True)
        (cluster/'config.yml').write_text(yaml.safe_dump({'HARBOR_PATH':self.session.prefix+'/data','HARBOR_VER':'v2.13.0'}))
        self.session.data.update(fixture_hosts=[maintenance.base.SERVER,maintenance.base.ARM,maintenance.base.NODE],runtime_started=True)
        calls=[]
        def remote(host,command):
            if command.endswith('/owner'):return types.SimpleNamespace(stdout=b'hmp-contract')
            return types.SimpleNamespace(stdout=json.dumps({'DockerRootDir':self.session.prefix+'/docker'}).encode())
        with patch.object(maintenance.base,'digest',return_value=maintenance.SOURCE_SHA['arm64']), \
                patch.object(self.session,'remote',side_effect=remote), \
                patch.object(self.session,'source_readiness_resume',side_effect=lambda:calls.append('admit')), \
                patch.object(self.session,'cli',side_effect=lambda *a,**k:(_ for _ in ()).throw(RuntimeError('owning readiness')) ) as cli, \
                patch.object(self.session,'stage_control') as stage,patch.object(self.session,'python') as mutation:
            with self.assertRaisesRegex(RuntimeError,'owning readiness'):self.session.finish_prepare(resume=True)
            self.assertEqual(calls,['admit'])
            self.assertEqual(cli.call_args.args,('setup',self.session.ns,'11','--start-at-task',"'check harbor status ready or not'"))
            stage.assert_not_called();mutation.assert_not_called()
            self.assertNotIn('admin',self.session.data)

    def test_source_readiness_uses_the_pinned_legacy_arm_image_tags_and_actual_architecture(self):
        from unittest.mock import Mock
        tree=ast.parse(Path(maintenance.__file__).read_text())
        function=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name=='source_readiness_resume')
        code=next(ast.literal_eval(c.args[1]) for c in ast.walk(function) if isinstance(c,ast.Call)
                  and isinstance(c.func,ast.Attribute) and c.func.attr=='python')
        runtime=code[code.index("ids=subprocess.check_output"):]
        names=['harbor-log','registry','registryctl','redis','harbor-db','harbor-core','harbor-portal','harbor-jobservice','nginx']
        rows=[{'Name':'/'+n,'Image':'id-'+n,'Config':{'Image':'goharbor/'+n+':v2.13.0-aarch64'},
               'State':{'Running':True,'Health':{'Status':'healthy'}}} for n in names]
        actual={'Architecture':'arm64'}
        def output(args,**kwargs):
            if args[1]=='ps':return ' '.join(n['Image'] for n in rows)
            if args[1]=='inspect':return json.dumps(rows).encode()
            return json.dumps([actual]).encode()
        with patch.dict('sys.modules',subprocess=types.SimpleNamespace(check_output=Mock(side_effect=output))):
            import subprocess
            exec(runtime,{'subprocess':subprocess,'json':json})
            actual['Architecture']='amd64'
            with self.assertRaises(AssertionError):exec(runtime,{'subprocess':subprocess,'json':json})
            actual['Architecture']='arm64';rows[0]['Config']['Image']='goharbor/log:v2.14.6'
            with self.assertRaises(AssertionError):exec(runtime,{'subprocess':subprocess,'json':json})

    def test_metadata_retry_requires_failed_upgrade_and_verified_original_recovery(self):
        with patch.object(self.session,'accepted'),patch.object(self.session,'python') as remote, \
                patch.object(self.session,'maintenance') as product,patch.object(self.session,'stage_control') as control:
            with self.assertRaisesRegex(ValueError,'actual failed source'):self.session.retry_source_upgrade()
            (self.session.directory/'upgrade-214-failed.exit').write_text('1\n')
            with self.assertRaisesRegex(ValueError,'original source recovery'):self.session.retry_source_upgrade()
            remote.assert_not_called();product.assert_not_called();control.assert_not_called()
            self.session.data['completed']={'upgrade-214':'accepted'}
            with self.assertRaisesRegex(ValueError,'unaccepted source'):self.session.retry_source_upgrade()

    def test_metadata_retry_refreshes_control_then_uses_distinct_source_checkpoint(self):
        (self.session.directory/'upgrade-214-failed.exit').write_text('1\n')
        (self.session.directory/'metadata-repair-source-recovery.json').write_text(json.dumps({'native':{'version':'v2.13.0'}}))
        events=[]
        with patch.object(self.session,'accepted'), \
                patch.object(self.session,'python',side_effect=lambda *a,**k:events.append('boundary')), \
                patch.object(self.session,'version_health',side_effect=lambda v:events.append('health-'+v)), \
                patch.object(self.session,'ledger',side_effect=lambda a:events.append('ledger-'+a)), \
                patch.object(self.session,'stage_control',side_effect=lambda:events.append('control')), \
                patch.object(self.session,'maintenance',side_effect=lambda *a:events.append(a)), \
                patch.object(self.session,'complete',side_effect=lambda *a:events.append('complete')):
            self.session.retry_source_upgrade()
        self.assertEqual(events,['boundary','health-v2.13.0','ledger-verify','control',
            ('backup','to-214-metadata2'),('upgrade','to-214-metadata2','v2.14.6'),
            'health-v2.14.6','ledger-verify','complete'])
        self.assertEqual(self.session.source_checkpoint(),'to-214-metadata2')
        self.session.arch='amd64'
        with self.assertRaisesRegex(ValueError,'foreign source checkpoint'):self.session.source_checkpoint()
        del self.session.data['source_checkpoint']
        self.assertEqual(self.session.source_checkpoint(),'to-214')

    def test_tag_retry_requires_recorded_refusal_and_verified_unconsumed_tag_cleanup(self):
        self.session.data['source_checkpoint']='to-214-metadata2'
        (self.session.directory/'upgrade-214-failed.exit').write_text('1\n')
        recovery=self.session.directory/'queue-tag-repair-source-recovery.json'
        recovery.write_text(json.dumps({'native':{'version':'v2.13.0'}}))
        with patch.object(self.session,'accepted'),patch.object(self.session,'python') as remote, \
                patch.object(self.session,'version_health'),patch.object(self.session,'ledger'), \
                patch.object(self.session,'stage_control'),patch.object(self.session,'upgrade') as upgrade:
            with self.assertRaisesRegex(ValueError,'owned queue tag repair'):self.session.retry_source_upgrade()
            recovery.write_text(json.dumps({'native':{'version':'v2.13.0'},'owned_tag_repair':{
                'removed_reference':'goharbor/redis-photon:v2.14.6','no_consumers_verified':True}}))
            with self.assertRaisesRegex(ValueError,'recorded target-tag refusal'):self.session.retry_source_upgrade()
            remote.assert_not_called();upgrade.assert_not_called()
            (self.session.directory/'product-upgrade-to-214-metadata2.log').write_text(
                'an existing target tag has different bytes; the migration will not overwrite it')
            self.session.retry_source_upgrade()
            self.assertEqual(remote.call_args.args[2]['original'],'to-214-metadata2')
            self.assertEqual(remote.call_args.args[2]['checkpoint'],'to-214-metadata3')
            self.assertEqual(self.session.source_checkpoint(),'to-214-metadata3')
            upgrade.assert_called_once_with('214')
            with self.assertRaisesRegex(ValueError,'unaccepted source'):self.session.retry_source_upgrade()

    def test_path_forks_unwind_actual_checkpoint_ownership_without_replaying_restore(self):
        current=['v2.15.5']
        backups={'to-214':['v2.13.0','v2.14.6'], 'to-215':['v2.14.6','v2.15.5']}
        restored=[]
        def operation(action,name,target=None):
            if action=='backup':
                self.assertNotIn(name,backups);backups[name]=[current[0],None]
            elif action=='upgrade':
                self.assertEqual(backups[name][0],current[0]);backups[name][1]=target;current[0]=target
            elif action=='restore':
                self.assertNotIn(name,restored)
                self.assertEqual(backups[name][1],current[0],'a stale checkpoint cannot own later containers')
                current[0]=backups[name][0];restored.append(name)
        def health(expected):
            self.assertEqual(current[0],expected);return {'version':expected}
        for label in ('214','215'):
            (self.session.directory/('restore-'+label+'.json')).write_text('{"snapshot":{}}')
        with patch.object(self.session,'accepted'),patch.object(self.session,'maintenance',side_effect=operation), \
                patch.object(self.session,'version_health',side_effect=health),patch.object(self.session,'ledger'), \
                patch.object(self.session,'verify_case'),patch.object(self.session,'retain_quarantine'), \
                patch.object(self.session,'complete') as complete:
            self.session.paths()
            self.assertEqual(restored,['main-216','to-215','214-direct-216','to-214'])
            self.assertEqual(current[0],'v2.15.5')
            self.assertEqual(complete.call_args.args[0],'paths')


class MaintenanceEvidenceContracts(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.raw=tempfile.TemporaryDirectory();self.addCleanup(self.raw.cleanup)
        self.root=Path(self.temp.name)
        (self.root/'upgrade').mkdir()
        self.matrix=yaml.safe_load(maintenance.MATRIX.read_text())
        for case in self.matrix['cases']:case.update(status='pending',evidence=None)
        self.input=self.root/'input';self.input.write_text('qualified product input')
        self.log=Path(self.raw.name)/'contract.log'
        self.log.write_text('CONTRACT_PASS\nCONTRACT_EXIT rc=0\n')
        self.prefix=self.log.with_suffix('')
        for suffix in ('.exit','.finalized'):Path(str(self.prefix)+suffix).write_text('0\n')
        self.durable={'kind':'durable','path':str(self.log),'sha256':maintenance.base.digest(self.log),
                      'prefix':str(self.prefix),'marker':'CONTRACT_PASS','exit_marker':'CONTRACT_EXIT'}
        self.proof={'accepted':True,'case_ids':['HMP-02'],'target':self.matrix['target'],
                    'claim':'Only isolated contract fixtures; never a product acceptance',
                    'input_files':{'input':maintenance.base.digest(self.input)},'raw_records':[self.durable]}

    def check(self,index=1):
        case=self.matrix['cases'][index]
        case.update(status='pass',evidence='upgrade/proof.json')
        (self.root/'upgrade/proof.json').write_text(json.dumps(self.proof))
        return validate.validate_harbor_maintenance(self.root,self.matrix)[1]

    def test_pending_scope_remains_separate_from_original_ga(self):
        self.assertEqual(validate.validate_harbor_maintenance(self.root,self.matrix)[1],[])
        self.assertEqual(validate.snapshot(self.matrix)['pass'],0)
        self.assertEqual(self.check(),[])
        self.input.write_text('changed')
        self.assertTrue(self.check())

    def test_durable_text_cannot_sign_an_artifact_publication(self):
        self.proof['case_ids']=['HMP-01']
        self.assertTrue(any('Actions' in e for e in self.check(0)))

    def test_one_group_cannot_sign_all_four_or_same_version_recovery(self):
        self.proof['case_ids']=['HMP-03']
        self.assertTrue(any('four production' in e for e in self.check(2)))

    def test_nonzero_finalization_and_changed_raw_are_rejected(self):
        self.assertEqual(self.check(),[])
        Path(str(self.prefix)+'.finalized').write_text('1\n')
        self.assertTrue(self.check())
        Path(str(self.prefix)+'.finalized').write_text('0\n')
        self.log.write_text('replacement success')
        self.assertTrue(self.check())

    def test_one_cleanup_cannot_sign_both_native_scopes(self):
        self.proof['case_ids']=['HMP-10']
        self.durable['marker']='HARBOR_MAINTENANCE_CLEANUP_PASS'
        self.assertTrue(any('both native' in e for e in self.check(9)))


if __name__=='__main__':unittest.main()
