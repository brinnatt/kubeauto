"""Maintenance invariants, real CLI rejection and journal boundaries; live evidence is separate."""
import contextlib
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

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / 'tools/starrocks/StarCli.py'


class MaintenanceContracts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='starcli-maintenance-contract-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.env = dict(os.environ, STARROCKS_LOG_DIR=str(self.base), KUBEAUTO_LOG_DIR=str(self.base), PYTHONDONTWRITEBYTECODE='1')
        with mock.patch.dict(os.environ, self.env):
            spec = importlib.util.spec_from_file_location('starcli_maintenance_contract', TOOL)
            self.module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.module)
        self.nodes = [dict(id='fe'+str(i), role='fe', host='192.0.2.'+str(i), starrocks_home='/srv/starrocks') for i in (1,2,3)]

    def owner(self, **values):
        config = dict(service='check', nodes=self.nodes, state_dir=str(self.base/'state'))
        config.update(values)
        return self.module.StarRocksMaintenance(config)

    def cli(self, config=None, *flags):
        path = self.base/'input.json'; path.write_text(json.dumps(config or {}))
        return subprocess.run([sys.executable, '-B', str(TOOL), '--config', str(path), *flags],
                              cwd=self.base, env=self.env, capture_output=True, text=True, timeout=15)

    def test_public_parameters_real_cli_refusal_and_explicit_help(self):
        result = self.cli({}, '--help')
        self.assertEqual(result.returncode, 0)
        help_output = result.stdout
        for flag in ('--service', '--role', '--node', '--cluster-config', '--change-file', '--reload-file', '--wait-timeout', '--stop-mode', '--dry-run'):
            self.assertIn(flag, help_output)
            result = self.cli({}, flag, *([] if flag == '--dry-run' else ['x']))
            self.assertNotEqual(result.returncode, 0, flag)
        self.assertNotIn('--maintenance-node', result.stdout)

    def test_cn_verify_reads_own_heartbeat_log_and_cannot_accept_be_log(self):
        log = self.base/'be/log';log.mkdir(parents=True)
        owner = self.module.StarRocksDeployer.__new__(self.module.StarRocksDeployer)
        owner.starrocks_home = self.base
        (log/'cn.INFO').write_text('CN heartbeat service started\n')
        self.assertTrue(owner.verify_be_started(node_type='CN'))
        self.assertFalse(owner.verify_be_started())
        (log/'cn.INFO').unlink();(log/'be.INFO').write_text('BE heartbeat started\n')
        self.assertFalse(owner.verify_be_started(node_type='CN'))
        self.assertTrue(owner.verify_be_started())

    def test_cli_and_json_mutating_actions_cannot_mix(self):
        for key in ('deploy', 'clean', 'force', 'setup', 'status', 'check_fe_logs', 'no_systemd', 'verify'):
            result = self.cli({key: 'fe' if key == 'deploy' else True}, '--service', 'status')
            self.assertNotEqual(result.returncode, 0, key)
            self.assertIn('互斥', result.stdout)
        result = self.cli(dict(service='unknown'))
        self.assertNotEqual(result.returncode, 0)

    def test_timeout_and_stop_mode_default_override_and_rejection(self):
        self.assertEqual(self.owner().timeout, 300)
        self.assertEqual(self.owner(wait_timeout=7, stop_mode='offline').timeout, 7)
        self.assertEqual(self.owner().mode, 'graceful')
        for val in (0, -1, 86401, True, '300'):
            with self.assertRaises(ValueError): self.owner(wait_timeout=val)
        with self.assertRaises(ValueError): self.owner(stop_mode='kill')

    def test_node_role_selection_still_preserves_complete_inventory(self):
        owner = self.owner(role='fe', node='fe2')
        self.assertEqual([n['id'] for n in owner.selected], ['fe2'])
        self.assertEqual(len(owner.nodes), 3)
        for kwargs in (dict(role='be'), dict(node='unknown'), dict(role='anything')):
            with self.assertRaises(ValueError): self.owner(**kwargs)

    def test_inventory_rejects_duplicate_identity_unsafe_paths_and_ssh(self):
        cases = [self.nodes+[self.nodes[0]], [dict(self.nodes[0], role='bad')],
                 [dict(self.nodes[0], starrocks_home='/srv/../other')], [dict(self.nodes[0], ssh_user='-oProxyCommand=x')],
                 [dict(self.nodes[0], host='x;touch /tmp/pwned')], [dict(self.nodes[0], ssh_port=0)]]
        for nodes in cases:
            with self.assertRaises(ValueError): self.owner(nodes=nodes)

    def change(self, value):
        p = self.base/'change.json'; p.write_text(json.dumps(value)); return str(p)

    def test_change_and_reload_files_are_consumed_and_scoped(self):
        p = self.change({'common': {'fe': {'audit_log_delete_age': '3d'}}, 'nodes': {'fe2': {'JAVA_OPTS': '-Xmx2g'}}})
        owner = self.owner(service='configure', change_file=p)
        self.assertEqual(owner.changes_for(self.nodes[1])['JAVA_OPTS'], '-Xmx2g')
        self.assertEqual(owner.changes_for(self.nodes[0]), {'audit_log_delete_age': '3d'})
        self.assertEqual(self.owner(service='reload', reload_file=p).changes_for(self.nodes[0]), {'audit_log_delete_age': '3d'})
        with self.assertRaises(ValueError): self.owner(service='configure')
        with self.assertRaises(ValueError): self.owner(service='reload', reload_file=p, change_file=p)
        with self.assertRaises(ValueError): self.owner(service='start', change_file=p)

    def test_identity_changes_node_local_common_and_undeclared_nodes_rejected(self):
        for change in ({'common': {'fe': {'meta_dir': '/new'}}}, {'nodes': {'fe1': {'query_port': 9000}}},
                       {'nodes': {'missing': {'x': 1}}}, {'common': []},
                       {'common': {'fe': {'x': 1}}, 'nodes': {'fe1': {'x': 2}}}):
            with self.assertRaises(ValueError): self.owner(service='configure', change_file=self.change(change))
        with self.assertRaises(ValueError): self.owner(consistent_keys={'fe': ['meta_dir']})

    def test_render_preserves_unrelated_configuration_and_rejects_duplicate_keys(self):
        content = '# customer comment\nJAVA_OPTS = "-Xmx2g -Xms2g"\naudit_log_delete_age = 7d\n'
        new = self.module.maintenance_render(content, {'audit_log_delete_age': '3d', 'audit_log_enable_compress': True})
        self.assertIn('# customer comment\nJAVA_OPTS = "-Xmx2g -Xms2g"\n', new)
        self.assertEqual(self.module.maintenance_config(new)['audit_log_delete_age'], '3d')
        with self.assertRaises(ValueError): self.module.maintenance_render('a=1\na=2\n', {'a':'3'})
        for bad in (None, [], {}, 'x\ny', float('nan')):
            with self.assertRaises(ValueError): self.module.maintenance_value(bad)

    def test_atomic_failure_keeps_file_mode_and_owner_no_partial_left(self):
        path = self.base/'fe.conf'; path.write_bytes(b'old'); path.chmod(0o640)
        with mock.patch.object(self.module.os, 'replace', side_effect=OSError('ENOSPC')):
            with self.assertRaises(OSError): self.module.maintenance_atomic(path, b'new', 0o640)
        self.assertEqual(path.read_bytes(), b'old')
        self.assertEqual(list(self.base.glob('.fe.conf.*')), [])
        self.module.maintenance_atomic(path, b'new', 0o640, (os.geteuid(), os.getegid()))
        self.assertEqual(path.stat().st_mode & 0o777, 0o640)
        link = self.base/'link'; link.symlink_to(path)
        with self.assertRaises(ValueError): self.module.maintenance_atomic(link, b'bad')

    def snapshots(self, owner, values=None):
        owner.snapshots = {n['id']: {'config': {'run_mode':'shared_nothing', 'audit_log_delete_age':str((values or {}).get(n['id'], '7d'))},
                          'unit': {'MainPID':100, 'ActiveState':'active'}, 'prepared':True} for n in self.nodes}

    def test_file_and_runtime_drift_both_detected_node_specific_differences_allowed(self):
        owner = self.owner(consistent_keys={'fe':['audit_log_delete_age']})
        self.snapshots(owner, {'fe2':'3d'})
        self.assertEqual(owner.consistency()[0]['layer'], 'file')
        self.snapshots(owner)
        owner.snapshots['fe2']['config']['meta_dir']='/different-and-correct'
        self.assertEqual(owner.consistency(), [])
        with mock.patch.object(owner, 'runtime', return_value={'run_mode':{'value':'shared_nothing'}, 'audit_log_delete_age':{'value':'30d'}}):
            differences = owner.consistency(runtime=True)
        self.assertTrue(any(x['layer']=='runtime-vs-file' for x in differences))

    def test_complete_membership_required_before_action(self):
        owner = self.owner(); self.snapshots(owner)
        row = lambda i: dict(IP='192.0.2.'+str(i), EditLogPort='9010', Role='FOLLOWER', Alive='true', ClusterId='123')
        with mock.patch.object(owner, 'sql', side_effect=[[row(1)], [], []]):
            with self.assertRaisesRegex(ValueError, '不完整'): owner.membership()
        with mock.patch.object(owner, 'sql', side_effect=[[row(i) for i in (1,2,3)], [], []]):
            self.assertEqual(len(owner.membership()['fe']), 3)

    def test_graceful_stop_quorum_and_whole_batch_refusal(self):
        owner = self.owner(service='stop'); self.snapshots(owner)
        fronts = [dict(IP=n['host'], Role='LEADER' if i == 0 else 'FOLLOWER', Alive='true') for i,n in enumerate(self.nodes)]
        with mock.patch.object(owner, 'membership', return_value={'fe':fronts, 'be':[], 'cn':[]}), mock.patch.object(owner,'rpc') as rpc:
            owner.safe_stop(self.nodes[0])
            with self.assertRaisesRegex(ValueError, '整批stop'): owner.lifecycle('stop')
            rpc.assert_not_called()
        fronts[1]['Alive']='false'
        with mock.patch.object(owner,'membership',return_value={'fe':fronts}):
            with self.assertRaisesRegex(ValueError,'多数派'): owner.safe_stop(self.nodes[0])
        self.owner(stop_mode='offline').safe_stop(self.nodes[0])

    def test_static_reload_rejected_before_mutation(self):
        owner=self.owner(service='reload', reload_file=self.change({'scope':'fe-cluster','common':{'fe':{'audit_log_delete_age':'3d'}}}))
        with mock.patch.object(owner,'runtime',return_value={'audit_log_delete_age':{'value':'7d','mutable':False}}), mock.patch.object(owner,'rpc') as rpc:
            with self.assertRaisesRegex(ValueError,'不可在线'): owner.reload()
            rpc.assert_not_called()

    def test_reload_new_common_key_checks_existing_equality_not_future_file_value(self):
        owner = self.owner(service='reload', dry_run=True, reload_file=self.change(
            {'scope':'fe-cluster','common':{'fe':{'qe_slow_log_ms':'7000'}}}))
        self.snapshots(owner)
        catalog = {'qe_slow_log_ms':{'value':'5000','mutable':True}}
        with mock.patch.object(owner,'snapshot_all'), mock.patch.object(owner,'membership'), mock.patch.object(owner,'runtime',return_value=catalog):
            self.assertEqual(owner.run(), 0)
        self.assertFalse((self.base/'state').exists())

    def test_runtime_only_common_policy_survives_controller_restart_and_detects_fe_restart(self):
        owner = self.owner(service='reload', reload_file=self.change(
            {'scope':'fe-cluster','common':{'fe':{'qe_slow_log_ms':'7000'}}}))
        owner.state = self.base/'state'; owner.state.mkdir(mode=0o700)
        owner.journal = {'completed':[]}
        before = {'qe_slow_log_ms':{'value':'5000','mutable':True}}
        after = {'qe_slow_log_ms':{'value':'7000','mutable':True}}
        with mock.patch.object(owner,'runtime',side_effect=[before]*3+[after]*3), mock.patch.object(owner,'rpc'):
            owner.reload()
        check = self.owner(); check.state = owner.state; check.load_policy(); self.snapshots(check)
        def runtime(node):
            return {'run_mode':{'value':'shared_nothing'}, 'audit_log_delete_age':{'value':'7d'},
                    'qe_slow_log_ms':{'value':'5000' if node['id']=='fe2' else '7000'}}
        with mock.patch.object(check,'runtime',side_effect=runtime):
            self.assertTrue(any(d['key']=='qe_slow_log_ms' and d['layer']=='runtime' for d in check.consistency(runtime=True)))

    def test_be_guard_checks_real_summary_column_and_skips_system_databases_and_views(self):
        owner = self.owner()
        total = dict(DbId='Total', DbName='1', UnhealthyTabletNum='0', InconsistentTabletNum='0', CloningTabletNum='0', ErrorStateTabletNum='0')
        members = {'be':[dict(Alive='true'), dict(Alive='true')]}
        tables = [{'Tables_in_lifecycle':'probe', 'Table_type':'BASE TABLE'}, {'Tables_in_lifecycle':'probe_view', 'Table_type':'VIEW'}]
        replies = [[total], [{'Database':n} for n in ('information_schema','sys','_statistics_','lifecycle')], tables, [{'ReplicationNum':'3'}]]
        with mock.patch.object(owner, 'membership', return_value=members), mock.patch.object(owner, 'sql', side_effect=replies) as sql:
            owner.safe_stop(dict(role='be'))
        self.assertEqual([c.args[0] for c in sql.call_args_list], ["SHOW PROC '/statistic';", 'SHOW DATABASES;',
            'SHOW FULL TABLES FROM `lifecycle`;', 'SHOW PARTITIONS FROM `lifecycle`.`probe`;'])
        for summary in ([], [dict(total, UnhealthyTabletNum='1')], [dict(total, ErrorStateTabletNum='1')], [total,total]):
            with mock.patch.object(owner, 'membership', return_value=members), mock.patch.object(owner, 'sql', return_value=summary), mock.patch.object(owner, 'rpc') as rpc:
                with self.assertRaisesRegex(ValueError, '副本健康'):
                    owner.safe_stop(dict(role='be'))
                rpc.assert_not_called()

    def test_be_guard_inspects_quoted_customer_identifiers_instead_of_ignoring_them(self):
        owner = self.owner()
        total = dict(DbId='Total', UnhealthyTabletNum='0', InconsistentTabletNum='0', CloningTabletNum='0', ErrorStateTabletNum='0')
        replies = [[total],[{'Database':'customer-db'}],[{'Tables_in_customer-db':'订单`明细','Table_type':'BASE TABLE'}],[{'ReplicationNum':'1'}]]
        with mock.patch.object(owner, 'membership', return_value={'be':[dict(Alive='true')]*2}), mock.patch.object(owner, 'sql', side_effect=replies) as sql:
            with self.assertRaisesRegex(ValueError, '不足双副本'):
                owner.safe_stop(dict(role='be'))
        self.assertEqual(sql.call_args.args[0], 'SHOW PARTITIONS FROM `customer-db`.`订单``明细`;')
        for name in ('', 'bad\x00name', 'bad\nname'):
            with self.assertRaises(ValueError):self.module.maintenance_identifier(name)

    def test_be_readiness_waits_for_replica_recovery_after_alive(self):
        node = dict(id='be1', role='be', host='192.0.2.10', starrocks_home='/srv/starrocks')
        owner = self.owner(nodes=[node])
        owner.snapshots = {'be1':{'config':{}}}
        rows = [dict(IP=node['host'], HeartbeatPort='9050', Alive='true')]
        with mock.patch.object(owner, 'sql', return_value=rows) as sql, mock.patch.object(owner,'runtime',return_value={'x':{'value':'1'}}), mock.patch.object(owner, 'replica_health', side_effect=[{'UnhealthyTabletNum':1},{'UnhealthyTabletNum':0}]) as health, mock.patch.object(self.module.time, 'sleep') as sleep:
            owner.ready(node)
        self.assertEqual(health.call_count, 2)
        self.assertEqual(sql.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_cn_readiness_waits_for_queryable_config_after_stale_alive_heartbeat(self):
        node=dict(id='cn1',role='cn',host='192.0.2.10',starrocks_home='/srv/starrocks')
        owner=self.owner(nodes=[node]);owner.snapshots={'cn1':{'config':{}}}
        rows=[dict(IP=node['host'],HeartbeatPort='9050',Alive='true')]
        with mock.patch.object(owner,'sql',return_value=rows), mock.patch.object(owner,'runtime',side_effect=[ValueError('BE/CN运行配置不可读'),{'x':{'value':'1'}}]) as runtime, mock.patch.object(self.module.time,'sleep') as sleep:
            owner.ready(node)
        self.assertEqual(runtime.call_count,2)
        sleep.assert_called_once_with(2)

    def test_reload_scope_dry_run_and_values_are_read_back(self):
        path=self.change({'scope':'fe-cluster','common':{'fe':{'qe_slow_log_ms':'7000'}}})
        owner=self.owner(service='reload', reload_file=path, dry_run=True)
        with mock.patch.object(owner,'runtime',return_value={'qe_slow_log_ms':{'value':'5000','mutable':True}}), mock.patch.object(owner,'rpc') as rpc:
            owner.reload(); rpc.assert_not_called()
        owner.dry=False;owner.journal={'completed':[]};owner.save=mock.Mock()
        owner.state=self.base/'state';owner.state.mkdir(mode=0o700)
        sequence=[{'qe_slow_log_ms':{'value':'5000','mutable':True}}]*3+[{'qe_slow_log_ms':{'value':'7000','mutable':True}}]*3
        with mock.patch.object(owner,'runtime',side_effect=sequence), mock.patch.object(owner,'rpc') as rpc:
            owner.reload()
            self.assertEqual(rpc.call_count,1) # FE API already propagates across the group.
        bad=self.owner(service='reload',reload_file=self.change({'scope':'node','common':{'fe':{'qe_slow_log_ms':7000}}}))
        with self.assertRaisesRegex(ValueError,'传播'): bad.reload()

    def test_wait_timeout_does_not_send_any_kill_or_start(self):
        owner=self.owner(wait_timeout=1)
        with mock.patch.object(owner,'rpc',return_value={'unit':{'MainPID':100,'ActiveState':'deactivating','SubState':'stop'}}) as rpc, \
             mock.patch.object(self.module.time,'monotonic',side_effect=[0,0,2]), mock.patch.object(self.module.time,'sleep'):
            with self.assertRaises(TimeoutError): owner.wait(self.nodes[0],False)
        self.assertEqual([c.args[1] for c in rpc.call_args_list],['snapshot'])

    def test_start_shell_is_observable_but_never_authorizes_service_mutation(self):
        native = self.module.MaintenanceNode.__new__(self.module.MaintenanceNode)
        native.role, native.unit = 'fe', 'starrocks-fe.service'
        native.home = self.base/'starrocks'
        native.native = native.home/'fe'
        start = str(native.native/'bin/start_fe.sh')
        proc = self.base/'proc/123'
        proc.mkdir(parents=True)
        (proc/'status').write_text('State:\tS (sleeping)\nUid:\t'+str(os.geteuid())+'\n')
        (proc/'cmdline').write_bytes(('bash\0'+start+'\0').encode())
        (proc/'cgroup').write_text('0::/system.slice/starrocks-fe.service\n')
        (proc/'cwd').symlink_to(native.home)
        (proc/'exe').symlink_to('/usr/bin/bash')
        raw = '\n'.join(['LoadState=loaded', 'MainPID=123', 'User='+self.module.pwd.getpwuid(os.geteuid()).pw_name,
            'WorkingDirectory='+str(native.home), 'FragmentPath=/etc/systemd/system/'+native.unit,
            'ExecStart={ path='+start+' ; }', 'ActiveState=active'])
        real_path = Path
        def paths(value):
            return self.base/'proc' if str(value) == '/proc' else real_path(value)
        with mock.patch.object(self.module, 'Path', side_effect=paths), mock.patch.object(self.module, 'maintenance_command', return_value=raw) as command:
            self.assertEqual(native.unit_info(allow_transition=True)['process_state'], 'starting')
            with self.assertRaisesRegex(ValueError, '进程角色'):
                native.service({'action':'stop'})
            self.assertTrue(all(call.args[0][1] == 'show' for call in command.call_args_list))
            (proc/'cmdline').write_bytes(b'bash\0/foreign/start_fe.sh\0')
            with self.assertRaisesRegex(ValueError, '进程角色'):
                native.unit_info(allow_transition=True)
            (proc/'cmdline').write_bytes(('bash\0'+start+'\0').encode())
            (proc/'cgroup').write_text('0::/system.slice/foreign.service\n')
            with self.assertRaisesRegex(ValueError, 'cgroup'):
                native.unit_info(allow_transition=True)
            (proc/'cgroup').write_text('0::/system.slice/foreign-starrocks-fe.service\n')
            with self.assertRaisesRegex(ValueError, 'cgroup'):
                native.unit_info(allow_transition=True)
            native.role, native.unit = 'be', 'starrocks-be.service'
            native.native = native.home/'be'
            raw = raw.replace('starrocks-fe.service', native.unit).replace(start, str(native.native/'bin/start_be.sh'))
            command.return_value = raw
            (proc/'cgroup').write_text('0::/system.slice/starrocks-be.service\n')
            (proc/'cmdline').write_bytes(('bash\0'+str(native.native/'bin/start_backend.sh')+'\0--be\0').encode())
            self.assertEqual(native.unit_info(allow_transition=True)['process_state'], 'starting')
            (proc/'cmdline').write_bytes(('bash\0'+str(native.native/'bin/start_backend.sh')+'\0--cn\0').encode())
            with self.assertRaisesRegex(ValueError, '进程角色'):
                native.unit_info(allow_transition=True)

    def test_wait_requires_native_process_after_shell_transition(self):
        owner = self.owner(wait_timeout=5)
        units = [dict(MainPID=123, ActiveState='active', SubState='running', process_state='starting'),
                 dict(MainPID=123, ActiveState='active', SubState='running')]
        with mock.patch.object(owner, 'rpc', side_effect=[{'unit':u} for u in units]) as rpc, mock.patch.object(self.module.time, 'sleep') as sleep:
            owner.wait(self.nodes[0], True)
        self.assertEqual(rpc.call_count, 2)
        sleep.assert_called_once_with(1)

    def test_cluster_file_consumption_and_cli_precedence(self):
        inv=self.base/'cluster.json';inv.write_text(json.dumps(dict(nodes=self.nodes,wait_timeout=99)))
        with mock.patch.object(self.module,'StarRocksMaintenance') as factory:
            factory.return_value.run.return_value=0
            self.assertEqual(self.module.maintenance_main(None,dict(service='status',cluster_config=str(inv),wait_timeout=7)),0)
            self.assertEqual(factory.call_args.args[0]['wait_timeout'],7)
            self.assertEqual(factory.call_args.args[0]['nodes'],self.nodes)

    def test_check_and_status_have_no_write_side_effects(self):
        owner=self.owner();self.snapshots(owner)
        with mock.patch.object(owner,'snapshot_all'),mock.patch.object(owner,'membership'),mock.patch.object(owner,'consistency',return_value=[]),mock.patch.object(owner,'lock_nodes') as lock:
            self.assertEqual(owner.run(),0);lock.assert_not_called()
        self.assertFalse((self.base/'state').exists())

    def test_runner_contains_durable_marker_and_lease_before_fixture(self):
        text=(ROOT/'tests/helpers/starcli-maintenance-live.py').read_text()
        self.assertLess(text.index('def acquire_leases('),text.index('def fixture('))
        self.assertIn('TOOLS_CLEAN_VERIFY_PASS scope=starcli-maintenance',text)
        subprocess.run(['bash','-n',str(ROOT/'tests/run_tools_regression.sh')],check=True)

    def test_source_remote_requires_supported_interpreter_before_dispatch(self):
        owner = self.owner()
        ssh = mock.Mock()
        ssh.run_command.side_effect = [(True, '/tmp/starcli-maintenance.abcdefgh'),
            (True, self.module.maintenance_digest(TOOL.read_bytes())+'  remote'), (True, ''), (False, '')]
        with mock.patch.object(self.module, 'SSHManager', return_value=ssh), mock.patch.object(self.module.subprocess, 'run') as execute:
            with self.assertRaisesRegex(ValueError, 'Python 3.9'):
                owner.rpc(self.nodes[0], 'snapshot')
            execute.assert_not_called()

    def test_remote_protocol_logs_stay_in_owned_directory(self):
        owner = self.owner()
        ssh = mock.Mock(username='root', host=self.nodes[0]['host'])
        ssh._build_ssh_options.return_value = []
        ssh.run_command.side_effect = [(True, '/tmp/starcli-maintenance.abcdefgh'),
            (True, self.module.maintenance_digest(TOOL.read_bytes())+'  remote'),
            (True, ''), (True, '/usr/bin/python3.12')]
        result = subprocess.CompletedProcess([], 0, 'STARCLI_NODE_V1={"ok":true,"result":{}}\n', '')
        with mock.patch.object(self.module, 'SSHManager', return_value=ssh), mock.patch.object(self.module.subprocess, 'run', return_value=result) as execute:
            self.assertEqual(owner.rpc(self.nodes[0], 'snapshot'), {})
        command = execute.call_args.args[0][-1]
        self.assertTrue(command.startswith('STARROCKS_LOG_DIR=/tmp/starcli-maintenance.abcdefgh '), command)
        self.assertIn('/usr/bin/python3.12 /tmp/starcli-maintenance.abcdefgh/StarCli.py', command)

    def test_reload_selector_cannot_silently_expand_mutation_scope(self):
        owner = self.owner(service='reload', node='fe2', dry_run=True,
            reload_file=self.change({'scope':'fe-cluster','common':{'fe':{'qe_slow_log_ms':7000}}}))
        with mock.patch.object(owner, 'runtime') as runtime, mock.patch.object(owner, 'rpc') as rpc:
            with self.assertRaisesRegex(ValueError, '超出已选择'):
                owner.reload()
            runtime.assert_not_called()
            rpc.assert_not_called()

    def test_node_specific_native_values_must_match_their_own_runtime(self):
        owner = self.owner(node_specific_keys={'fe':['qe_slow_log_ms']})
        self.snapshots(owner)
        owner.snapshots['fe2']['config']['qe_slow_log_ms'] = '7000'
        catalog = {'run_mode':{'value':'shared_nothing'}, 'audit_log_delete_age':{'value':'7d'},
            'qe_slow_log_ms':{'value':'5000'}}
        with mock.patch.object(owner, 'runtime', return_value=catalog):
            rows = owner.consistency(runtime=True)
        self.assertEqual(rows, [dict(role='fe', key='qe_slow_log_ms', layer='node-runtime-vs-file', nodes={'fe2':'different'})])

    def test_restart_plan_handles_followers_before_current_leader(self):
        owner = self.owner(service='restart')
        self.snapshots(owner)
        fronts = [dict(IP=n['host'], Role='LEADER' if i == 0 else 'FOLLOWER', Alive='true')
                  for i, n in enumerate(self.nodes)]
        with mock.patch.object(owner, 'membership', return_value={'fe':fronts, 'be':[], 'cn':[]}):
            self.assertEqual([n['id'] for n in owner.lifecycle_plan('restart')], ['fe2','fe3','fe1'])

    def test_wrong_maintenance_version_is_not_silently_admitted(self):
        owner = self.owner()
        self.snapshots(owner)
        fronts = [dict(IP=n['host'], EditLogPort='9010', Version='3.5.12') for n in self.nodes]
        with mock.patch.object(owner, 'sql', side_effect=[fronts, [], []]):
            with self.assertRaisesRegex(ValueError, '3.5.14'):
                owner.membership()

    def test_mysql_batch_protocol_preserves_escaped_tabs_newlines_and_backslashes(self):
        payload = 'Key\tValue\tType\tIsMutable\tComment\nkey\tvalue\\twith\\nnewline\\\\tail\tString\ttrue\tline1\\nline2\n'
        process = subprocess.CompletedProcess([], 0, payload, '')
        with mock.patch.object(self.module.subprocess, 'run', return_value=process) as run:
            rows = self.module.maintenance_sql(dict(host='127.0.0.1', port=9030, sql='ADMIN SHOW FRONTEND CONFIG;'))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['Value'], 'value\twith\nnewline\\tail')
        self.assertEqual(rows[0]['Comment'], 'line1\nline2')
        self.assertNotIn('--raw', run.call_args.args[0])
        process.stdout = 'Key\tValue\tType\nkey\t"literal quotes"\tString\n'
        with mock.patch.object(self.module.subprocess, 'run', return_value=process):
            self.assertEqual(self.module.maintenance_sql(dict(host='127.0.0.1', port=9030, sql='SELECT 1;'))[0]['Value'], '"literal quotes"')
        process.stdout = 'Key\tValue\tType\nkey\tonly-two\n'
        with mock.patch.object(self.module.subprocess, 'run', return_value=process):
            with self.assertRaisesRegex(ValueError, '表格行列'):
                self.module.maintenance_sql(dict(host='127.0.0.1', port=9030, sql='SELECT 1;'))

    def test_sql_failure_exposes_numeric_code_without_credentials_or_statement(self):
        result = subprocess.CompletedProcess([], 1, '', 'ERROR 1064 (HY000): secret statement and password')
        with mock.patch.object(self.module.subprocess, 'run', return_value=result):
            with self.assertRaisesRegex(RuntimeError, '错误码=1064') as error:
                self.module.maintenance_sql(dict(host='127.0.0.1', port=9030, sql='secret', password='password'))
        self.assertNotIn('secret', str(error.exception))
        self.assertNotIn('password', str(error.exception))

    def test_batch_refusal_has_no_failed_journal_or_service_mutation(self):
        owner = self.owner(service='stop')
        self.snapshots(owner)
        fronts = [dict(IP=n['host'], Role='LEADER' if i == 0 else 'FOLLOWER', Alive='true') for i,n in enumerate(self.nodes)]
        with mock.patch.object(owner, 'snapshot_all'), mock.patch.object(owner, 'membership', return_value={'fe':fronts,'be':[],'cn':[]}), mock.patch.object(owner, 'consistency', return_value=[]), mock.patch.object(owner, 'rpc') as rpc:
            self.assertEqual(owner.run(), 1)
            rpc.assert_not_called()
        self.assertFalse((self.base/'state').exists())

    def test_prepare_dry_run_and_actual_both_reject_foreign_dropin_before_changes(self):
        for dry in (True, False):
            owner = self.owner(service='prepare', dry_run=dry)
            self.snapshots(owner)
            owner.snapshots['fe2']['dropin'] = '# managed by another operator'
            with mock.patch.object(owner, 'snapshot_all'), mock.patch.object(owner, 'membership'), mock.patch.object(owner, 'consistency', return_value=[]), mock.patch.object(owner, 'rpc') as rpc:
                self.assertEqual(owner.run(), 1)
                rpc.assert_not_called()
        self.assertFalse((self.base/'state').exists())

    def test_inventory_typos_are_rejected_before_factory_or_remote_connection(self):
        path = self.base/'inventory.json'
        for payload in (dict(nodes=self.nodes, wait_timeot=5), dict(nodes=[dict(self.nodes[0], ssh_prt=22)])):
            path.write_text(json.dumps(payload))
            with mock.patch.object(self.module, 'StarRocksMaintenance') as factory:
                self.assertEqual(self.module.maintenance_main(None, dict(service='status',cluster_config=str(path))), 1)
                factory.assert_not_called()

    def test_prepare_checks_effective_signal_and_rollback_works_with_fe_offline(self):
        native = self.module.MaintenanceNode.__new__(self.module.MaintenanceNode)
        native.role = 'fe'
        native.dropin = self.base/'80-starcli-maintenance.conf'
        native.dropin.write_text(self.module.MAINTENANCE_PROTOCOL)
        info = dict(ExecStop='stop_fe.sh --graceful', SendSIGKILL='no', TimeoutStopUSec='infinity', KillMode='mixed', KillSignal='9')
        self.assertFalse(native.prepared(info))
        info['KillSignal'] = '10'
        self.assertFalse(native.prepared(info)) # Old policy lacks Java's explicit TERM exit code.
        native.dropin.write_text(self.module.maintenance_dropin(dict(role='fe',starrocks_home='/srv/starrocks')))
        self.assertTrue(native.prepared(info))
        owner = self.owner(service='rollback', stop_mode='offline')
        self.snapshots(owner)
        owner.state = self.base/'state'
        owner.state.mkdir(mode=0o700)
        identity = self.module.maintenance_digest(json.dumps(owner.nodes, sort_keys=True).encode())
        (owner.state/'journal.json').write_text(json.dumps(dict(identity=identity, phase='failed', backups={}, dropins={'fe1':None})))
        with mock.patch.object(owner, 'snapshot_all'), mock.patch.object(owner, 'membership', side_effect=RuntimeError('FE offline')) as member, mock.patch.object(owner, 'lock_nodes'), mock.patch.object(owner, 'consistency', return_value=[]), mock.patch.object(owner, 'rpc') as rpc:
            self.assertEqual(owner.run(), 0)
            member.assert_not_called()
            rpc.assert_called_once_with(owner.nodes[0], 'restore-prepare', content=None)


class MaintenanceRunnerContracts(unittest.TestCase):
    def setUp(self):
        spec=importlib.util.spec_from_file_location('starcli_maintenance_runner_contract',ROOT/'tests/helpers/starcli-maintenance-live.py')
        self.runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.runner)
        self.tmp=tempfile.TemporaryDirectory(prefix='starcli-runner-contract-');self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name)

    def test_image_readback_rejects_changed_pins_and_raw_logs(self):
        pins={key:json.loads((ROOT/'tests/evidence'/('starrocks-compose-image-'+key+'.json')).read_text())['image'] for key in ('rustfs','aws-cli')}
        import datetime
        import hashlib
        import zipfile
        self.runner.ROOT = self.base
        evidence = self.base / 'tests/evidence'
        evidence.mkdir(parents=True)
        raw = self.base / 'logs/starcli-maintenance-20261213-images-readback'
        raw.mkdir(parents=True)
        run = dict(id=42, head_sha='a'*40, head_branch='fixture', conclusion='success',
                   updated_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
        (raw/'run.json').write_text(json.dumps(run))
        jobs = [dict(name=name, conclusion=status) for name,status in
                [('plan','success'),('complete','success'),('prepare','skipped'),('release','skipped')]]
        (raw/'jobs.json').write_text(json.dumps(dict(jobs=jobs)))
        plan = ''.join(f"Z DUAL_REGISTRY_VERIFY_PASS image={pin['fallback']} digest={pin['digest']}\n"
                       for pin in pins.values())
        archive = raw/'actions-logs.zip'
        with zipfile.ZipFile(archive,'w') as output:
            output.writestr('plan/11_Finalize release plan.txt',plan+'Z IMAGE_PLAN_PASS mode=readback items=0 shards=0')
            output.writestr('complete/2_Confirm requested scope.txt','Z IMAGE_RELEASE_PASS mode=readback count=2')
        files = {str(path.relative_to(self.base)):hashlib.sha256(path.read_bytes()).hexdigest() for path in raw.iterdir()}
        proof = dict(rc=0,result='pass',mode='readback',mutation='none',images=pins,inputs={},files=files,
                     run_id=42,head=run['head_sha'],tag=run['head_branch'])
        (evidence/'tools-starcli-maintenance-images-20261213.json').write_text(json.dumps(proof))
        self.runner.verify_image_readback(pins)
        with self.assertRaisesRegex(ValueError,'pins invalid'):
            self.runner.verify_image_readback(dict(pins,rustfs=dict(pins['rustfs'],digest='sha256:changed')))
        archive.write_bytes(b'changed raw evidence')
        with self.assertRaisesRegex(ValueError,'raw changed'):
            self.runner.verify_image_readback(pins)

    def test_fixture_config_readback_accepts_mysql_newline_and_checks_value_and_cardinality(self):
        self.runner.verify_fixture_config('NAME\tVALUE\nscanner_thread_pool_thread_num\t6\n','scanner_thread_pool_thread_num',6)
        self.runner.verify_fixture_config('Key\tValue\tIsMutable\nqe_slow_log_ms\t7000\ttrue\n','qe_slow_log_ms',7000,fields=('Key','Value'))
        for output in ('NAME\tVALUE\n','NAME\tVALUE\nscanner_thread_pool_thread_num\t16\n',
                       'NAME\tVALUE\nother_key\t6\n','NAME\tVALUE\nscanner_thread_pool_thread_num\t6\nscanner_thread_pool_thread_num\t6\n'):
            with self.assertRaisesRegex(ValueError,'readback mismatch'):
                self.runner.verify_fixture_config(output,'scanner_thread_pool_thread_num',6)

    def test_fixture_sql_uses_installed_python312_on_rocky8_and_keeps_password_off_command(self):
        with mock.patch.object(self.runner,'remote',return_value=subprocess.CompletedProcess([],0,'VALUE\n7000\n','')) as remote:
            self.assertEqual(self.runner.sql('SELECT 7000;',host=self.runner.HOSTS[1]),'VALUE\n7000\n')
        self.assertTrue(remote.call_args.args[1].startswith('python3.12 -c '))
        self.assertNotIn(self.runner.PASSWORD,remote.call_args.args[1])
        self.assertEqual(json.loads(remote.call_args.kwargs['data'])['sql'],'SELECT 7000;\n')

    def test_business_readback_cannot_accept_substring_or_extra_rows(self):
        self.runner.verify_business('sum(value)\n303\n')
        for output in ('sum(value)\n1303\n','sum(value)\n303\n303\n','sum(value)\n','sum(value)\nNULL\n'):
            with self.assertRaisesRegex(ValueError,'exactly 303'):self.runner.verify_business(output)

    def test_negative_case_rejects_unrelated_failure_and_traceback(self):
        with mock.patch.object(self.runner,'run',return_value=subprocess.CompletedProcess([],1,'unrelated failure','')):
            with self.assertRaisesRegex(RuntimeError,'expected refusal'):
                self.runner.tool(self.base,{},'stop',expected=1,reason='majority')
        with mock.patch.object(self.runner,'run',return_value=subprocess.CompletedProcess([],1,'majority','Traceback (most recent call last)')):
            with self.assertRaisesRegex(RuntimeError,'expected refusal'):
                self.runner.tool(self.base,{},'stop',expected=1,reason='majority')

    def test_remote_host_allowlist_refuses_before_execution(self):
        with mock.patch.object(self.runner,'run') as call:
            with self.assertRaisesRegex(ValueError,'unauthorized'):self.runner.remote('192.168.122.1','true')
            call.assert_not_called()

    def test_lease_refusal_never_creates_fixture_or_accepts_success(self):
        process=mock.Mock();process.stdout.readline.return_value=b'wrong-marker\n'
        with mock.patch.object(self.runner.subprocess,'Popen',return_value=process),mock.patch.object(self.runner.select,'select',return_value=([process.stdout],[],[])):
            with self.assertRaisesRegex(RuntimeError,'lease refused'):self.runner.acquire_leases((self.runner.HOSTS[0],))
        self.assertEqual(self.runner.OWNED,set())
        self.assertEqual(self.runner.LEASES,[process])

    def test_timeout_terminates_only_owned_process_group(self):
        process=mock.Mock(pid=9876);process.communicate.side_effect=[subprocess.TimeoutExpired('fixture',1),('','')]
        with mock.patch.object(self.runner.subprocess,'Popen',return_value=process),mock.patch.object(self.runner.time,'monotonic',side_effect=[0,0,0,2]),mock.patch.object(self.runner.os,'killpg') as kill:
            with self.assertRaises(subprocess.TimeoutExpired):self.runner.run(['owned-fixture'],timeout=1)
        kill.assert_called_once_with(9876,self.runner.signal.SIGTERM)
        self.assertEqual(process.communicate.call_count,2)

    def test_cancelled_worker_stops_and_reaps_its_child(self):
        self.runner.CANCELLED.set();process=mock.Mock(pid=9877);process.communicate.return_value=('','')
        with mock.patch.object(self.runner.subprocess,'Popen',return_value=process),mock.patch.object(self.runner.os,'killpg') as kill:
            with self.assertRaises(KeyboardInterrupt):self.runner.run(['owned-fixture'])
        kill.assert_called_once_with(9877,self.runner.signal.SIGTERM)

    def test_cleanup_fences_and_verification_failures_cannot_report_pass(self):
        self.runner.OWNED.add(self.runner.HOSTS[0])
        with mock.patch.object(self.runner,'remote',side_effect=RuntimeError('ownership mismatch')),mock.patch.object(self.runner,'emit') as emit:
            with self.assertRaisesRegex(RuntimeError,'scoped cleanup failed'):self.runner.cleanup()
            self.assertFalse(any('TOOLS_CLEAN_VERIFY_PASS' in str(c) for c in emit.call_args_list))

    def test_evidence_requires_real_marker_and_durable_success(self):
        (self.base/'cluster.log').write_text('STARCLI_MAINTENANCE_CLUSTER_PASS\nTOOLS_CLEAN_VERIFY_PASS scope=starcli-maintenance\n')
        for name,value in [('exit','1'),('finalized','0')]:
            (self.base/('kubeauto-starcli-maintenance-cluster.'+name)).write_text(value)
        with self.assertRaisesRegex(ValueError,'durable rc'):self.runner.record_evidence('cluster',self.base)
        (self.base/'cluster.log').write_text('help was displayed')
        with self.assertRaisesRegex(ValueError,'markers missing'):self.runner.record_evidence('cluster',self.base)

    def test_final_prerequisite_refuses_stale_artifact_before_lease(self):
        (self.base/'dist').mkdir();binary=self.base/'dist/StarCli-rocky8';binary.write_bytes(b'new')
        (self.base/'dist/starcli-build.json').write_text(json.dumps(dict(inputs={},artifacts={'StarCli':'old'})))
        with mock.patch.object(self.runner,'ROOT',self.base),mock.patch.object(self.runner,'BINARY',binary):
            with self.assertRaisesRegex(ValueError,'artifact changed'):self.runner.verify_prerequisites('final')

    def test_fixture_waits_for_real_replica_health_and_rejects_missing_metadata(self):
        header='DbId\tUnhealthyTabletNum\tInconsistentTabletNum\tCloningTabletNum\tErrorStateTabletNum\n'
        with mock.patch.object(self.runner,'sql',side_effect=[header+'Total\t1\t0\t0\t0\n',header+'Total\t0\t0\t0\t0\n']),mock.patch.object(self.runner.time,'sleep') as sleep:
            self.runner.wait_fixture_replicas(minimum_observation=0)
        sleep.assert_called_once_with(10)
        with mock.patch.object(self.runner,'sql',return_value=header):
            with self.assertRaisesRegex(RuntimeError,'metadata invalid'):self.runner.wait_fixture_replicas()



if __name__ == '__main__': unittest.main()
