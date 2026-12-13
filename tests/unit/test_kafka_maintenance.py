"""Production refusal/recovery contracts for the isolated maintenance CLI."""
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT=Path(__file__).resolve().parents[2]
TOOL=ROOT/'tools/kafka/KafkaCli.py'
CID='MkU3OEVBNTcwNTJENDM2Qk'


class KafkaMaintenanceContracts(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='kafka-maintenance-contract-');self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)
        self.env=dict(os.environ,KUBEAUTO_LOG_DIR=str(self.base),KAFKA_LOG_DIR=str(self.base),PYTHONDONTWRITEBYTECODE='1')
        with mock.patch.dict(os.environ,self.env):
            spec=importlib.util.spec_from_file_location('kafka_maintenance_contract',TOOL)
            self.m=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.m)
        self.inventory=dict(schema=1,cluster_id=CID,client_home='/srv/kafka',bootstrap_server='127.0.0.1:9092',state_dir=str(self.base/'state'),
            nodes=[dict(name='single',host='127.0.0.1',role='standalone',node_id=1,kafka_home='/srv/kafka',config='/srv/kafka/config/server-standalone.properties',service='kafka-standalone')])
        self.o=self.m.KafkaMaintenance(copy.deepcopy(self.inventory),10)
        content='node.id=1\nprocess.roles=broker,controller\nqueued.max.requests=500\n'
        self.snapshot=dict(sha256=self.o.hash(content),content=content,properties={'node.id':'1','process.roles':'broker,controller','queued.max.requests':'500'},active=True,pid=123)

    def cli(self,flags,config=None):
        input_path=self.base/'input.json';input_path.write_text(json.dumps(config or {}))
        with mock.patch.object(sys,'argv',[str(TOOL),'--config',str(input_path),*flags]),contextlib.redirect_stdout(io.StringIO()) as out,contextlib.redirect_stderr(io.StringIO()) as err:
            try:self.m.main();rc=0
            except SystemExit as e:rc=e.code or 0
        return rc,out.getvalue()+err.getvalue()

    def test_public_flags_reach_main_and_cannot_mix_old_actions(self):
        p=self.base/'inventory.json';p.write_text(json.dumps(self.inventory))
        with mock.patch.object(self.m.KafkaMaintenance,'execute') as execute:
            rc,_=self.cli(['--maintenance','restart','--maintenance-inventory',str(p),'--maintenance-node','single','--maintenance-timeout','10','--maintenance-dry-run','--maintenance-outage'])
            self.assertEqual(rc,0);self.assertEqual(execute.call_args.args,('restart',));self.assertEqual(execute.call_args.kwargs,dict(node='single',change_file=None,transaction=None,dry_run=True,outage=True))
            for key in ('deploy','clean','status','force','target_host','batch','kafka_home','nodes'):
                rc,out=self.cli(['--maintenance','restart','--maintenance-inventory',str(p)],{key:'broker' if key=='deploy' else True})
                self.assertNotEqual(rc,0,key);self.assertIn('互斥',out)
        for flag in ('--maintenance-inventory','--maintenance-node','--maintenance-change-file','--maintenance-transaction','--maintenance-timeout'):
            rc,_=self.cli([flag,'10' if flag.endswith('timeout') else '/missing']);self.assertNotEqual(rc,0)
        rc,out=self.cli(['--help']);self.assertEqual(rc,0);self.assertIn('--maintenance-outage',out)

    def test_inventory_identity_completeness_paths_and_timeout(self):
        for change in ({'schema':2},{'cluster_id':'bad'},{'state_dir':'relative'},{'unknown':1}):
            with self.assertRaises(ValueError):self.m.KafkaMaintenance(dict(self.inventory,**change))
        for value in (0,9,3601,True):
            with self.assertRaises(ValueError):self.m.KafkaMaintenance(self.inventory,value)
        bad=copy.deepcopy(self.inventory);bad['nodes']*=2
        with self.assertRaises(ValueError):self.m.KafkaMaintenance(bad)
        bad=copy.deepcopy(self.inventory);bad['nodes'][0]['config']='/srv/kafka/other/file'
        with self.assertRaises(ValueError):self.m.KafkaMaintenance(bad)
        bad=copy.deepcopy(self.inventory);bad['nodes'][0]['role']='broker'
        with self.assertRaises(ValueError):self.m.KafkaMaintenance(bad)

    def test_whole_cluster_consistency_allows_only_identity_and_local_paths(self):
        self.o.nodes=[dict(self.inventory['nodes'][0],name='b1',role='broker',node_id=1),dict(self.inventory['nodes'][0],name='b2',role='broker',node_id=2)]
        a=copy.deepcopy(self.snapshot);b=copy.deepcopy(a);b['properties']['node.id']='2';b['properties']['log.dirs']='/data/other'
        with mock.patch.object(self.o,'remote',side_effect=[a,b]):self.o.inspect()
        b['properties']['queued.max.requests']='600'
        with mock.patch.object(self.o,'remote',side_effect=[a,b]),self.assertRaisesRegex(ValueError,'共同项不一致'):self.o.inspect()
        with mock.patch.object(self.o,'remote',side_effect=[a,b]):self.o.inspect(consistency=False)

    def test_changes_have_explicit_layer_and_values_and_preserve_unrelated_lines(self):
        path=self.base/'change.json'
        for value,dynamic in (({'broker':{'node.id':9}},False),({'set':{'queued.max.requests':10}},True),({'set':{'num.io.threads':True}},True),({'set':{'min.insync.replicas':0}},True),({'delete':['num.io.threads','num.io.threads']},True),({'set':{'num.io.threads':4},'delete':['num.io.threads']},True)):
            path.write_text(json.dumps(value))
            with self.assertRaises(ValueError):self.o.changes(path,dynamic)
        path.write_text('{"broker":{"queued.max.requests":600,"auto.create.topics.enable":false,"log.retention.hours":null}}')
        updates=self.o.changes(path);self.assertEqual(updates['broker']['auto.create.topics.enable'],'false')
        text='# keep\nqueued.max.requests=500\nlog.retention.hours=168\nnode.id=1\n'
        after=self.o.patch(text,updates['broker']);self.assertIn('# keep\n',after);self.assertIn('node.id=1',after);self.assertNotIn('log.retention.hours',after);self.assertIn('queued.max.requests=600',after)

    def test_dry_run_does_not_lock_write_or_start(self):
        with mock.patch.object(self.o,'inspect',return_value={'single':self.snapshot}),mock.patch.object(self.o,'check_dynamic_consistency'),mock.patch.object(self.o,'health'),mock.patch.object(self.o,'remote') as remote:
            self.o.execute('restart',node='single',outage=True,dry_run=True)
            remote.assert_not_called();self.assertFalse((self.base/'state').exists())
            with self.assertRaises(ValueError):self.o.execute('stop')
            with self.assertRaises(ValueError):self.o.execute('configure',node='single')

    def test_health_checks_actual_voters_broker_members_and_isr_and_minisr(self):
        q='ClusterId: '+CID+'\nLeaderId: 1\nMaxFollowerLag: 0\nCurrentVoters: [{"id":1}]\n'
        topics='Topic: orders TopicId: x PartitionCount: 1 ReplicationFactor: 1 Configs: min.insync.replicas=1\n\tTopic: orders Partition: 0 Leader: 1 Replicas: 1 Isr: 1\n'
        with mock.patch.object(self.o,'remote',return_value=self.snapshot),mock.patch.object(self.o,'native',side_effect=[q,'127.0.0.1:9092 (id: 1 rack: null)',topics]),mock.patch.object(self.o,'dynamic',return_value={'min.insync.replicas':'1'}):self.assertEqual(self.o.health()['partitions'],1)
        for bad in (q.replace(CID,'OTHER'),q.replace('LeaderId: 1','LeaderId: -1'),q.replace('MaxFollowerLag: 0','MaxFollowerLag: 9'),q.replace('"id":1','"id":2')):
            with mock.patch.object(self.o,'remote',return_value=self.snapshot),mock.patch.object(self.o,'native',return_value=bad),self.assertRaises(ValueError):self.o.health()
        with mock.patch.object(self.o,'remote',return_value=self.snapshot),mock.patch.object(self.o,'native',side_effect=[q,'(id: 1 rack: null)',topics.replace('Isr: 1','Isr: 2')]),mock.patch.object(self.o,'dynamic',return_value={'min.insync.replicas':'1'}),self.assertRaises(ValueError):self.o.health()
        with mock.patch.object(self.o,'remote',return_value=self.snapshot),mock.patch.object(self.o,'native',side_effect=[q,'(id: 1 rack: null)',topics]),mock.patch.object(self.o,'dynamic',return_value={'min.insync.replicas':'1'}),self.assertRaisesRegex(ValueError,'min.insync'):self.o.health(rolling=True)

    def test_dynamic_precedence_refuses_shadow_and_reads_every_broker(self):
        self.o.nodes=[dict(self.inventory['nodes'][0],name='b1',role='broker',node_id=1),dict(self.inventory['nodes'][0],name='b2',role='broker',node_id=2)]
        with mock.patch.object(self.o,'dynamic',side_effect=[{}, {'num.io.threads':'4'}]),self.assertRaisesRegex(ValueError,'动态覆盖不一致'):self.o.check_dynamic_consistency()
        with mock.patch.object(self.o,'dynamic',side_effect=[{'log.retention.ms':'123'},{},{}]),self.assertRaisesRegex(ValueError,'被动态配置覆盖'):self.o.check_file_shadow({'broker':{'log.retention.hours':'24'}})
        with mock.patch.object(self.o,'dynamic',side_effect=[{'num.io.threads':'4'},{},{'num.io.threads':'4'},{},{'num.io.threads':'4'}]):self.o.verify_dynamic({'num.io.threads':'4'})
        values=self.o.config_values('  num.io.threads=4 sensitive=false synonyms={DYNAMIC_DEFAULT_BROKER_CONFIG:num.io.threads=4}\n  secret=null sensitive=true synonyms={}\n')
        self.assertEqual(values,{'num.io.threads':'4','secret':None})

    def test_dynamic_delete_waits_for_every_broker_to_inherit_its_file_value(self):
        default='Default configs for brokers in the cluster are:\n'
        explicit='Dynamic configs for broker 1 are:\n'
        stale='All configs for broker 1 are:\n  num.io.threads=4 sensitive=false synonyms={DYNAMIC_DEFAULT_BROKER_CONFIG:num.io.threads=4, STATIC_BROKER_CONFIG:num.io.threads=7, DEFAULT_CONFIG:num.io.threads=8}\n'
        inherited='All configs for broker 1 are:\n  num.io.threads=7 sensitive=false synonyms={STATIC_BROKER_CONFIG:num.io.threads=7, DEFAULT_CONFIG:num.io.threads=8}\n'
        with mock.patch.object(self.o,'native',side_effect=[default,explicit,stale,default,explicit,inherited]),mock.patch.object(self.m.time,'sleep') as sleep:
            self.o.verify_dynamic({'num.io.threads':None})
            sleep.assert_called_once_with(3)
        for bad in (stale,stale.replace('num.io.threads=4','num.io.threads=7'),inherited.replace('STATIC_BROKER_CONFIG:','UNKNOWN:')):
            with mock.patch.object(self.o,'native',side_effect=[default,explicit,bad]),mock.patch.object(self.m.time,'monotonic',side_effect=[0,11]),self.assertRaisesRegex(ValueError,'读回超时'):
                self.o.verify_dynamic({'num.io.threads':None})
        alias='  log.retention.ms=604800000 sensitive=false synonyms={STATIC_BROKER_CONFIG:log.retention.hours=168, DEFAULT_CONFIG:log.retention.hours=168}'
        self.assertEqual(self.o.config_values(alias,{'log.retention.ms'}),{'log.retention.ms':'604800000'})
        self.assertEqual(self.o.config_values(alias.replace('STATIC_BROKER_CONFIG:','DYNAMIC_DEFAULT_BROKER_CONFIG:'),{'log.retention.ms'}),{'log.retention.ms':None})
        nulls='  log.retention.ms=null sensitive=false synonyms={}\n  log.retention.minutes=null sensitive=false synonyms={}\n  log.retention.hours=169 sensitive=false synonyms={STATIC_BROKER_CONFIG:log.retention.hours=169, DEFAULT_CONFIG:log.retention.hours=168}\n'
        self.assertEqual(self.o.config_values(nulls,{'log.retention.ms'})['log.retention.ms'],str(169*3600000))
        minutes=nulls.replace('log.retention.minutes=null sensitive=false synonyms={}','log.retention.minutes=5 sensitive=false synonyms={STATIC_BROKER_CONFIG:log.retention.minutes=5}')
        self.assertEqual(self.o.config_values(minutes,{'log.retention.ms'})['log.retention.ms'],'300000')
        self.assertIsNone(self.o.config_values(nulls.replace('STATIC_BROKER_CONFIG:log.retention.hours','DYNAMIC_DEFAULT_BROKER_CONFIG:log.retention.hours'),{'log.retention.ms'})['log.retention.ms'])
        self.assertIsNone(self.o.config_values(nulls.replace('log.retention.ms=null sensitive=false synonyms={}','log.retention.ms=4 sensitive=false synonyms={DYNAMIC_DEFAULT_BROKER_CONFIG:log.retention.ms=4}'),{'log.retention.ms'})['log.retention.ms'])


    def test_runner_exercises_all_supported_config_keys_and_cleans_brokers_first(self):
        spec=importlib.util.spec_from_file_location('kafka_scope_contract',ROOT/'tests/helpers/kafka-maintenance-live.py')
        helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
        self.assertEqual(set(helper.STATIC_CHANGE),set(self.m.KafkaMaintenance.STATIC))
        self.assertEqual(set(helper.DYNAMIC_CHANGE),set(self.m.KafkaMaintenance.DYNAMIC))
        helper.OWNED=set(helper.HOSTS)
        helper.UNITS={host:['kafkacli-maintenance-c'+str(i)+'.service','kafkacli-maintenance-b'+str(i)+'.service'] for i,host in enumerate(helper.HOSTS,1)}
        with mock.patch.object(helper,'remote') as remote:
            helper.cleanup()
        stops=[c.args[1] for c in remote.call_args_list if c.args[1].startswith('systemctl stop ')]
        self.assertEqual(len(stops),6)
        self.assertTrue(all('-b' in s for s in stops[:3]));self.assertTrue(all('-c' in s for s in stops[3:]))
        self.assertTrue(all('systemctl reset-failed >' not in c.args[1] for c in remote.call_args_list))
        def failed(host,command,**kw):
            if host==helper.HOSTS[0] and command.startswith('test ') and 'MainPID' in command:raise ValueError('owned process alive')
        with mock.patch.object(helper,'remote',side_effect=failed) as remote,self.assertRaisesRegex(ValueError,'retaining root'):
            helper.cleanup()
        self.assertFalse(any(c.args[0]==helper.HOSTS[0] and 'rm -rf' in c.args[1] for c in remote.call_args_list))

    def test_elr_min_isr_delete_refused_before_mutation_and_disabled_mode_allowed(self):
        text='Feature: eligible.leader.replicas.version  SupportedMinVersion: 0  SupportedMaxVersion: 1  FinalizedVersionLevel: 1  Epoch: 3\n'
        with mock.patch.object(self.o,'native',return_value=text) as native,self.assertRaisesRegex(ValueError,'ELR已启用'):
            self.o.alter({},['min.insync.replicas'])
        self.assertEqual(native.call_count,1)
        with mock.patch.object(self.o,'native',side_effect=[text.replace('FinalizedVersionLevel: 1','FinalizedVersionLevel: 0'),'']) as native:
            self.o.alter({},['min.insync.replicas'])
        self.assertEqual(native.call_count,2)
        with mock.patch.object(self.o,'native',return_value='unknown'),self.assertRaisesRegex(ValueError,'不能确认ELR'):
            self.o.alter({},['min.insync.replicas'])

    def test_partial_lease_failure_releases_only_owned_locks(self):
        self.o.nodes=[dict(self.inventory['nodes'][0],name='n1',host='192.0.2.1'),dict(self.inventory['nodes'][0],name='n2',host='192.0.2.2')]
        snapshots={n['name']:self.snapshot for n in self.o.nodes}
        events=[]
        def remote(n,op,**kw):
            events.append((n['name'],op))
            if n['name']=='n2' and op=='lock':raise ValueError('lock occupied')
            return self.snapshot
        with mock.patch.object(self.o,'inspect',return_value=snapshots),mock.patch.object(self.o,'remote',side_effect=remote),self.assertRaisesRegex(ValueError,'lock occupied'):self.o.execute('start')
        self.assertEqual(events,[('n1','lock'),('n2','lock'),('n1','unlock')])

    def test_service_timeout_never_kills_or_continues_to_next_node(self):
        with mock.patch.object(self.o,'remote',return_value=self.snapshot) as remote,mock.patch.object(self.m.time,'monotonic',side_effect=[0,11]),self.assertRaisesRegex(ValueError,'未强杀'):self.o.service(self.o.nodes[0],'stop',self.snapshot)
        self.assertEqual([c.args[1] for c in remote.call_args_list],['stop','inspect'])
        with mock.patch.object(self.o,'inspect',return_value={'single':self.snapshot}),mock.patch.object(self.o,'health',return_value={'leader_id':1}),mock.patch.object(self.o,'service',side_effect=ValueError('stop timeout')) as service,self.assertRaises(ValueError):self.o.rolling(self.o.nodes*2,{'single':self.snapshot})
        self.assertEqual(service.call_count,1)

    def test_configuration_failure_keeps_private_recoverable_journal(self):
        path=self.base/'change.json';path.write_text('{"standalone":{"queued.max.requests":600}}')
        with mock.patch.object(self.o,'inspect',return_value={'single':self.snapshot}),mock.patch.object(self.o,'check_dynamic_consistency'),mock.patch.object(self.o,'check_file_shadow'),mock.patch.object(self.o,'health'),mock.patch.object(self.o,'lock'),mock.patch.object(self.o,'unlock'),mock.patch.object(self.o,'remote',side_effect=ValueError('CAS refused')),self.assertRaisesRegex(ValueError,'CAS refused'):
            self.o.execute('configure',change_file=path,outage=True)
        files=list((self.base/'state').glob('*.json'));self.assertEqual(len(files),1)
        self.assertEqual(files[0].stat().st_mode&0o777,0o600)
        proof=json.loads(files[0].read_text());self.assertEqual(proof['state'],'needs-recovery');self.assertEqual(proof['before']['single']['content'],self.snapshot['content'])

    def test_rollback_refuses_to_overwrite_external_configuration(self):
        path=self.base/'state';path.mkdir(mode=0o700);tx=path/'tx.json'
        tx.write_text(json.dumps(dict(action='configure',state='applied',inventory_sha256=self.o.hash(json.dumps(self.o.inventory,sort_keys=True)),before={'single':self.snapshot},after={'single':dict(sha256=self.o.hash('other'),content='other')})))
        current=dict(self.snapshot,sha256='external')
        with mock.patch.object(self.o,'inspect',return_value={'single':current}),mock.patch.object(self.o,'lock'),mock.patch.object(self.o,'unlock'),mock.patch.object(self.o,'remote') as remote,self.assertRaisesRegex(ValueError,'外部变更'):
            self.o.execute('rollback',transaction=tx,outage=True)
        remote.assert_not_called()

    def test_remote_program_rejects_unowned_storage_before_systemctl(self):
        home=self.base/'kafka';(home/'config').mkdir(parents=True);data=self.base/'data';data.mkdir()
        (home/'libs').mkdir();(home/'libs/kafka-server-common-4.3.1.jar').touch()
        cfg=home/'config/server-standalone.properties';cfg.write_text('node.id=1\nprocess.roles=broker,controller\nlog.dirs='+str(data)+'\n')
        (data/'meta.properties').write_text('cluster.id=FOREIGN\nnode.id=1\n')
        n=dict(self.o.nodes[0],kafka_home=str(home),config=str(cfg))
        r=subprocess.run([sys.executable,'-B','-c',self.m._KAFKA_MAINTENANCE_REMOTE],input=json.dumps(dict(op='inspect',node=n,cluster_id=CID,token='test')),text=True,capture_output=True,env=self.env)
        self.assertNotEqual(r.returncode,0);self.assertIn('STORAGE_IDENTITY_MISMATCH',r.stdout)
        cfg.write_text(cfg.read_text()+'remote.log.storage.system.enable=true\n')
        r=subprocess.run([sys.executable,'-B','-c',self.m._KAFKA_MAINTENANCE_REMOTE],input=json.dumps(dict(op='inspect',node=n,cluster_id=CID,token='test')),text=True,capture_output=True,env=self.env)
        self.assertNotEqual(r.returncode,0);self.assertIn('TIERED_STORAGE_NOT_QUALIFIED_KAFKA_20732',r.stdout)

    def test_stale_quorum_snapshot_cannot_hide_an_offline_controller(self):
        with mock.patch.object(self.o,'remote',return_value=dict(self.snapshot,active=False,pid=0)),mock.patch.object(self.o,'native') as native,self.assertRaisesRegex(ValueError,'Controller进程未在线'):
            self.o.health()
        native.assert_not_called()

    def test_remote_command_uses_python36_compatible_subprocess_keywords(self):
        import ast
        tree=ast.parse(self.m._KAFKA_MAINTENANCE_REMOTE)
        command=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='command')
        calls=[]
        def run(args,stdout,stderr,universal_newlines,timeout):
            calls.append((args,stdout,stderr,universal_newlines,timeout))
            return subprocess.CompletedProcess(args,0,'loaded\n','')
        namespace={'subprocess':mock.Mock(run=run,PIPE=subprocess.PIPE)}
        exec(compile(ast.Module(body=[command],type_ignores=[]),'<remote-command>','exec'),namespace)
        self.assertEqual(namespace['command'](['systemctl','show']),'loaded')
        self.assertEqual(calls,[(['systemctl','show'],subprocess.PIPE,subprocess.PIPE,True,30)])

    def test_systemd239_unprintable_policy_checks_ordered_units_and_reload_fence(self):
        home=self.base/'kafka';(home/'config').mkdir(parents=True);(home/'libs').mkdir();(home/'libs/kafka-server-common-4.3.1.jar').touch()
        data=self.base/'data';data.mkdir();(data/'meta.properties').write_text('cluster.id='+CID+'\nnode.id=1\n')
        cfg=home/'config/server-standalone.properties';cfg.write_text('node.id=1\nprocess.roles=broker,controller\nlog.dirs='+str(data)+'\n')
        n=dict(self.o.nodes[0],kafka_home=str(home),config=str(cfg));bindir=self.base/'bin';bindir.mkdir()
        state='Restart=on-failure\nSuccessExitStatus=[unprintable]\nMainPID=0\nLoadState=loaded\nActiveState=inactive\nNeedDaemonReload=no\nExecStart={ path='+str(home/'bin/kafka-server-start.sh')+' ; argv[]='+str(home/'bin/kafka-server-start.sh')+' '+str(cfg)+' ; ignore_errors=no }\n'
        script=bindir/'systemctl'
        for policy,reload_needed,expected in (('0 143','no',0),('0 143\nSuccessExitStatus=\nSuccessExitStatus=0','no',1),('0 143','yes',1)):
            program='#!'+sys.executable+'\nimport sys\nstate='+repr(state.replace('NeedDaemonReload=no','NeedDaemonReload='+reload_needed))+'\nunit='+repr('[Service]\nSuccessExitStatus='+policy+'\n')+'\nprint(unit if sys.argv[1]=="cat" else '+repr(reload_needed)+' if "--value" in sys.argv else state)\n'
            script.write_text(program);script.chmod(0o700)
            r=subprocess.run([sys.executable,'-B','-c',self.m._KAFKA_MAINTENANCE_REMOTE],input=json.dumps(dict(op='inspect',node=n,cluster_id=CID,token='test')),text=True,capture_output=True,env=dict(self.env,PATH=str(bindir)+os.pathsep+os.environ['PATH']))
            self.assertEqual(r.returncode,expected,r.stdout+r.stderr)

    def test_original_deployment_functions_unchanged(self):
        import ast
        old=subprocess.run(['git','show','2bb2659:tools/kafka/KafkaCli.py'],cwd=ROOT,text=True,capture_output=True,check=True).stdout
        before=ast.parse(old);after=ast.parse(TOOL.read_text())
        existing={n.name:ast.dump(n,include_attributes=False) for n in before.body if isinstance(n,(ast.FunctionDef,ast.ClassDef)) and n.name!='main'}
        actual={n.name:ast.dump(n,include_attributes=False) for n in after.body if isinstance(n,(ast.FunctionDef,ast.ClassDef)) and n.name in existing}
        self.assertEqual(existing,actual)

    def test_actual_runner_deploy_arguments_satisfy_each_product_role(self):
        spec=importlib.util.spec_from_file_location('kafka_fixture_contract',ROOT/'tests/helpers/kafka-maintenance-live.py')
        helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
        quorum=','.join(h+':19093' for h in helper.HOSTS)
        for standalone in (True,False):
            inv=helper.cluster_inventory(CID,standalone)
            for n in inv['nodes']:
                flags=helper.deployment_flags(n,CID,quorum,['MkU3OEVBNTcwNTJENDM2Q'+str(i) for i in (1,2,3)],standalone)
                with mock.patch.object(self.m,'KafkaDeployer') as factory:
                    getattr(factory.return_value,'deploy_'+n['role']).return_value=True
                    rc,out=self.cli(flags)
                    self.assertEqual(rc,0,out)
                    call=getattr(factory.return_value,'deploy_'+n['role'])
                    call.assert_called_once()
                    self.assertEqual(call.call_args.kwargs['node_id'],n['node_id'])
                    if n['role']=='controller':
                        self.assertEqual(call.call_args.kwargs['controller_quorum_bootstrap_servers'],quorum)
                        self.assertTrue(call.call_args.kwargs['metadata_log_dir'].endswith('-metadata'))

    def test_actual_final_launcher_refuses_invalid_qualification_before_leasing(self):
        import hashlib
        spec=importlib.util.spec_from_file_location('kafka_final_contract',ROOT/'tests/helpers/kafka-maintenance-live.py')
        helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
        evidence=self.base/'tests/evidence';evidence.mkdir(parents=True)
        path=evidence/'tools-kafka-maintenance-qualification-20261213.json'
        raw=self.base/'logs/qualification.log';raw.parent.mkdir();raw.write_text('missing markers')
        state=self.base/'logs/state.exit';state.write_text('1\n')
        final=self.base/'logs/state.finalized';final.write_text('0\n')
        def save(rc=0):
            path.write_text(json.dumps(dict(rc=rc,inputs={'source':'current'},files={str(p.relative_to(self.base)):hashlib.sha256(p.read_bytes()).hexdigest() for p in (raw,state,final)})))
        with mock.patch.object(helper,'ROOT',self.base),mock.patch.object(helper,'EVIDENCE',self.base/'launch'),mock.patch.object(helper,'inputs',return_value={'source':'current'}),mock.patch.object(helper,'prepare') as prepare,mock.patch.object(sys,'argv',['fixture','final']):
            with self.assertRaises(FileNotFoundError):helper.main()
            save(1)
            with self.assertRaisesRegex(ValueError,'not current/accepted'):helper.main()
            save()
            with self.assertRaisesRegex(ValueError,'success/cleanup missing'):helper.main()
            raw.write_text('KAFKA_MAINTENANCE_QUALIFICATION_PASS\nKAFKA_MAINTENANCE_EXIT rc=0\nTOOLS_CLEAN_VERIFY_PASS scope=kafka-maintenance\n');save()
            with self.assertRaisesRegex(ValueError,'durable refused'):helper.main()
            state.write_text('0\n');save();raw.write_text('tampered')
            with self.assertRaisesRegex(ValueError,'raw changed'):helper.main()
            prepare.assert_not_called()

    def test_runner_scope_and_final_prerequisites(self):
        helper=ROOT/'tests/helpers/kafka-maintenance-live.py'
        if not helper.exists():self.fail('fixed runner missing')
        text=helper.read_text();self.assertIn('acquire_leases',text);self.assertIn('TOOLS_CLEAN_VERIFY_PASS scope=kafka-maintenance',text)
        self.assertIn("'KAFKA_MAINTENANCE_'+stage.upper()+'_PASS'",text);self.assertIn('verify_prerequisites',text)
        self.assertNotIn('192.168.122.1\'',text)


if __name__=='__main__':unittest.main()
