"""FE log policy, real service-user preflight and read-only CLI contracts."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / 'tools/starrocks/StarCli.py'


class StarCliLogs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='starcli-logs-')
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / 'starrocks'
        (self.home / 'fe/conf').mkdir(parents=True)
        self.conf = self.home / 'fe/conf/fe.conf'
        self.user = pwd.getpwuid(os.geteuid()).pw_name
        self.env = dict(os.environ, STARROCKS_LOG_DIR=str(self.base), KUBEAUTO_LOG_DIR=str(self.base))
        with mock.patch.dict(os.environ, self.env):
            spec = importlib.util.spec_from_file_location('starcli_logs', TOOL)
            self.star = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.star)
        self.owner = self.star.StarRocksDeployer(str(self.home), user=self.user, group=self.user)

    def test_new_defaults_overrides_and_single_assignment(self):
        generate = self.star.ConfigGenerator.generate_fe_config
        values = self.star.read_fe_config
        self.conf.write_text(generate('/meta'))
        self.assertEqual(values(self.conf)['audit_log_delete_age'], '7d')
        self.assertEqual(values(self.conf)['audit_log_enable_compress'], 'true')
        text = generate('/meta', extra_config={'audit_log_delete_age': '30d',
            'audit_log_enable_compress': False, 'http_port': 18030})
        self.conf.write_text(text)
        self.assertEqual(values(self.conf)['audit_log_enable_compress'], 'false')
        self.assertEqual(values(self.conf)['audit_log_delete_age'], '30d')
        self.assertEqual(sum(line.startswith('http_port = ') for line in text.splitlines()), 1)
        for extra in ({'bad\nkey': 1}, {'audit_log_dir': '/tmp/x\nJAVA_OPTS = bad'}):
            with self.assertRaises(ValueError): generate('/meta', extra_config=extra)

    def test_prepare_actual_external_directory_and_failure_cleanup(self):
        audit = self.base / 'external' / 'audit'
        self.assertTrue(self.owner._prepare_fe_log_directories(str(self.base/'meta'),
            {'audit_log_dir': str(audit)}, 0, None))
        self.assertTrue(audit.is_dir())
        self.assertFalse(list(audit.iterdir()))
        self.assertFalse(self.owner._prepare_fe_log_directories(str(audit), {'audit_log_dir': str(audit)}, 0, None))
        for path in ('relative', '/etc', '/', str(self.home), str(self.base/'meta'/'audit')):
            self.assertFalse(self.owner._prepare_fe_log_directories(str(self.base/'meta'), {'audit_log_dir':path}, 0,None))
        missing = self.base / 'not-mounted' / 'audit'
        self.assertFalse(self.owner._prepare_fe_log_directories(str(self.base/'meta'),
            {'audit_log_dir':str(missing)}, 0, str(self.base/'not-mounted')))
        self.assertFalse(missing.exists())
        with mock.patch.object(self.star, 'filesystem_info', return_value={'mount':'/', 'free_bytes':1,'free_inodes':100}):
            self.assertFalse(self.owner._prepare_fe_log_directories('/meta', {}, 1, None))
        with mock.patch.object(self.star, 'run_command', return_value=subprocess.CompletedProcess([],1)):
            self.assertFalse(self.owner._prepare_fe_log_directories('/meta', {'audit_log_dir':str(self.base/'refused'/'audit')},0,None))
        self.assertFalse((self.base/'refused').exists())

    def test_service_identity_probe_and_existing_directory_not_chowned(self):
        audit = self.base/'audit'; audit.mkdir()
        account = mock.Mock(pw_uid=os.geteuid()+1)
        with mock.patch.object(self.star.pwd, 'getpwnam', return_value=account), \
             mock.patch.object(self.star, 'run_command', return_value=subprocess.CompletedProcess([],0)) as run, \
             mock.patch.object(self.owner, '_ensure_directory_permissions', return_value=True) as own:
            self.assertTrue(self.owner._prepare_fe_log_directories('/meta', {'audit_log_dir':str(audit)},0,None))
        self.assertTrue(all(call.args[0][:6]==['runuser','-u',self.user,'-g',self.user,'--'] for call in run.call_args_list))
        self.assertFalse(any(call.args[0]==audit for call in own.call_args_list))

    def test_service_group_is_used_even_for_the_current_uid(self):
        group=mock.Mock(gr_gid=os.getegid()+1)
        with mock.patch.object(self.star.grp,'getgrnam',return_value=group), \
             mock.patch.object(self.star,'run_command',return_value=subprocess.CompletedProcess([],0)) as run, \
             mock.patch.object(self.owner,'_ensure_directory_permissions',return_value=True):
            self.assertTrue(self.owner._prepare_fe_log_directories('/meta',{},0,None))
        self.assertTrue(all(call.args[0][:6]==['runuser','-u',self.user,'-g',self.user,'--'] for call in run.call_args_list))

    def test_atomic_writer_all_roles_and_failed_replace_preserves_original(self):
        for role in ('FE','BE','CN'):
            with self.subTest(role=role):
                path=self.base/(role+'.conf'); path.write_text('old'); path.chmod(0o640)
                with mock.patch.object(self.star.os,'replace',side_effect=OSError('injected ENOSPC')):
                    self.assertFalse(self.owner._write_config_file(path,'new',role))
                self.assertEqual(path.read_text(),'old')
                self.assertTrue(self.owner._write_config_file(path,'new',role))
                self.assertEqual(path.read_text(),'new')
                self.assertEqual(path.stat().st_mode & 0o777,0o640)
                self.assertEqual(len(list(self.base.glob(role+'.conf.*.backup'))),2)
                self.assertFalse(list(self.base.glob('.'+role+'.conf.*')))
        link=self.base/'link.conf'; link.symlink_to(self.base/'FE.conf')
        self.assertFalse(self.owner._write_config_file(link,'bad','FE'))
        self.assertEqual((self.base/'FE.conf').read_text(),'new')

    def deploy_fixture(self, exists, running, extra=None):
        self.conf.write_text('audit_log_delete_age = 60d\naudit_log_enable_compress = false\n')
        with contextlib.ExitStack() as stack:
            for name, result in {'check_existing_deployment':(exists,[]),'_is_service_active':running,
                '_validate_ports':True,'_check_and_handle_bdb_je_metadata':True,
                '_prepare_fe_meta_directory':True,'_validate_priority_networks':True,
                '_validate_java_home_complete':(True,'/jdk'),'_prepare_fe_log_directories':False}.items():
                stack.enter_context(mock.patch.object(self.owner,name,return_value=result))
            prepare=self.owner._prepare_fe_log_directories
            result=self.owner.deploy_fe('/meta',extra_config=extra)
            return result,prepare

    def test_existing_running_is_unchanged_and_stopped_policy_preserved(self):
        result,prepare=self.deploy_fixture(True,True,{'audit_log_delete_age':'7d'})
        self.assertTrue(result); prepare.assert_not_called()
        self.assertIn('60d',self.conf.read_text())
        result,prepare=self.deploy_fixture(True,False)
        self.assertFalse(result)
        self.assertEqual(prepare.call_args.args[1]['audit_log_delete_age'],'60d')
        self.assertIn('60d',self.conf.read_text())
        result,prepare=self.deploy_fixture(True,False,{'audit_log_delete_age':'14d'})
        self.assertEqual(prepare.call_args.args[1]['audit_log_delete_age'],'14d')

    def cli(self, *flags):
        return subprocess.run([sys.executable,'-B',str(TOOL),*flags],env=self.env,cwd=self.base,
            text=True,capture_output=True,timeout=15)

    def test_readonly_cli_runtime_drift_and_no_payload_reads(self):
        audit=self.base/'audit'; audit.mkdir()
        (self.home/'fe/log').mkdir()
        (self.home/'fe/log/fe.log.20261201-1').write_bytes(b'ordinary-log')
        secret='SQL-PAYLOAD-MUST-NOT-BE-READ'
        (audit/'fe.audit.log.20261201-1.gz').write_text(secret)
        self.conf.write_text('audit_log_dir = '+str(audit)+'\naudit_log_enable_compress = true\naudit_log_delete_age = 7d\n')
        mysql=self.base/'mysql'
        mysql.write_text('#!'+sys.executable+'\nimport sys\nsql=sys.argv[-1]\n'
            'if sql.startswith("SELECT"): print("current_version()\\n3.5.14-fixture")\n'
            'else:\n print("Key\\tValue\\tType")\n'
            ' for k,v in '+repr(dict(audit_log_dir=str(audit),audit_log_enable_compress='true',audit_log_delete_age='7d',
                audit_log_roll_num='90',audit_log_roll_interval='DAY',log_roll_size_mb='1024'))+'.items(): print(k+"\\t"+v+"\\tstring")\n')
        mysql.chmod(0o700)
        self.env['PATH']=str(self.base)+os.pathsep+self.env.get('PATH','')
        before=self.conf.read_bytes()
        result=self.cli('--check-fe-logs','--starrocks-home',str(self.home))
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('FE_LOG_CHECK_PASS',result.stdout)
        self.assertNotIn(secret,result.stdout+result.stderr)
        self.assertEqual(self.conf.read_bytes(),before)
        report=json.loads(next(line.split(' ',1)[1] for line in result.stdout.splitlines() if line.startswith('FE_LOG_CHECK ')))
        self.assertFalse(report['rotation_verified'])
        ordinary = next(row for row in report['directories'] if row['path'] == str(self.home/'fe/log'))
        self.assertEqual(ordinary['groups']['fe.log:20261201']['bytes'], len(b'ordinary-log'))
        self.assertEqual(report['directories'][0]['filesystem']['device'],audit.stat().st_dev)
        self.conf.write_text(self.conf.read_text().replace('7d','30d'))
        result=self.cli('--check-fe-logs','--starrocks-home',str(self.home))
        self.assertEqual(result.returncode,1)
        self.assertIn('"drift": true',result.stdout)
        for flags in (['--deploy','fe'],['--clean'],['--force'],['--setup'],['--status']):
            self.assertNotEqual(self.cli('--check-fe-logs','--starrocks-home',str(self.home),*flags).returncode,0)
        self.assertNotEqual(self.cli('--check-fe-logs','--starrocks-home',str(self.home),'--fe-host','remote.invalid').returncode,0)


if __name__=='__main__': unittest.main()
