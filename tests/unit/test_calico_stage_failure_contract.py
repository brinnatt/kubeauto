"""Each staged CLI apply must stop on its executor's first failure."""
import os
import unittest
from unittest import mock

import yaml

from tests.unit import test_calico_parameters as fixture


class CalicoStageFailureContracts(unittest.TestCase):
    def test_backup_read_failure_stops_apply_and_preserves_no_success_path(self):
        case=fixture.CalicoParameters()
        case.setUp()
        self.addCleanup(case.doCleanups)
        text=case.executor.read_text()
        text=text.replace(
            "if 'api-resources' in args:",
            "if os.environ.get('CALICO_BACKUP_FAIL') and 'get' in args and 'globalnetworkpolicy' in args:\n"
            "    print('injected-backup-read-failure',file=sys.stderr);raise SystemExit(43)\n"
            "if 'api-resources' in args:",
            1,
        )
        case.executor.write_text(text)
        before=len(case.calls())
        backup=case.base/'backup-read-failure'
        with mock.patch.dict(os.environ, CALICO_BACKUP_FAIL='1'):
            result=case.cli(
                'apply', *case.flags(), '--confirm', '--backup', '--backup-dir', str(backup),
                '--apply-staged', expected=1,
            )
        self.assertIn('injected-backup-read-failure', result.stdout+result.stderr)
        self.assertNotIn('apply 已提交', result.stdout+result.stderr)
        self.assertFalse(any('apply' in call['argv'] for call in case.calls()[before:]))

    def test_explicitly_missing_object_is_skipped_and_apply_continues(self):
        case=fixture.CalicoParameters()
        case.setUp()
        self.addCleanup(case.doCleanups)
        text=case.executor.read_text()
        text=text.replace(
            "if 'api-resources' in args:",
            "if os.environ.get('CALICO_BACKUP_NOT_FOUND') and 'get' in args and any('globalnetworkpolicies' in arg for arg in args):\n"
            "    print('Error from server (NotFound): globalnetworkpolicies.projectcalico.org \"custom-gnp\" not found',file=sys.stderr);raise SystemExit(1)\n"
            "if 'api-resources' in args:",
            1,
        )
        case.executor.write_text(text)
        backup=case.base/'backup-not-found'
        with mock.patch.dict(os.environ, CALICO_BACKUP_NOT_FOUND='1'):
            result=case.cli(
                'apply', '--traffic-layer', 'host', '--interface', '*', '-a', '10.0.0.0/8',
                '--confirm', '--backup', '--backup-dir', str(backup), executor='kubectl',
            )
        self.assertIn('apply 已提交', result.stdout+result.stderr)
        self.assertTrue(any('apply' in call['argv'] for call in case.calls()))

    def test_missing_api_resource_stops_apply_without_success_marker(self):
        case=fixture.CalicoParameters()
        case.setUp()
        self.addCleanup(case.doCleanups)
        text=case.executor.read_text()
        text=text.replace(
            "if 'api-resources' in args:",
            "if os.environ.get('CALICO_BACKUP_API_MISSING') and 'get' in args and any('globalnetworkpolicies' in arg for arg in args):\n"
            "    print('the server could not find the requested resource',file=sys.stderr);raise SystemExit(1)\n"
            "if 'api-resources' in args:",
            1,
        )
        case.executor.write_text(text)
        before=len(case.calls())
        backup=case.base/'backup-api-missing'
        with mock.patch.dict(os.environ, CALICO_BACKUP_API_MISSING='1'):
            result=case.cli(
                'apply', '--traffic-layer', 'host', '--interface', '*', '-a', '10.0.0.0/8',
                '--confirm', '--backup', '--backup-dir', str(backup), executor='kubectl',
                expected=1,
            )
        output=result.stdout+result.stderr
        self.assertNotIn('apply 已提交', output)
        self.assertFalse(any('apply' in call['argv'] for call in case.calls()[before:]))

    def test_calicoctl_empty_backup_response_stops_apply(self):
        case=fixture.CalicoParameters()
        case.setUp()
        self.addCleanup(case.doCleanups)
        text=case.executor.read_text()
        text=text.replace(
            "if 'api-resources' in args:",
            "if os.environ.get('CALICO_BACKUP_EMPTY') and 'get' in args and 'globalnetworkpolicy' in args:\n"
            "    raise SystemExit(0)\n"
            "if 'api-resources' in args:",
            1,
        )
        case.executor.write_text(text)
        before=len(case.calls())
        with mock.patch.dict(os.environ, CALICO_BACKUP_EMPTY='1'):
            result=case.cli(
                'apply', *case.flags(), '--confirm', '--backup',
                '--backup-dir', str(case.base/'backup-empty'), '--apply-staged',
                expected=1,
            )
        self.assertIn('GlobalNetworkPolicy 备份读取为空', result.stdout+result.stderr)
        self.assertFalse(any('apply' in call['argv'] for call in case.calls()[before:]))

    def test_each_resource_failure_stops_later_writes_and_retains_backup(self):
        case=fixture.CalicoParameters()
        case.setUp()
        self.addCleanup(case.doCleanups)
        text=case.executor.read_text()
        text=text.replace("if 'api-resources' in args:",
            "if body and 'kind: '+os.environ.get('CALICO_FAIL_KIND','UNUSED_KIND') in body:\n"
            "    print('injected-stage-failure',file=sys.stderr);raise SystemExit(42)\n"
            "if 'api-resources' in args:",1)
        case.executor.write_text(text)
        kinds=['GlobalNetworkPolicy','HostEndpoint','NetworkPolicy']
        for index,kind in enumerate(kinds):
            with self.subTest(kind=kind):
                before=len(case.calls());backup=case.base/('backups-'+kind)
                with mock.patch.dict(os.environ,CALICO_FAIL_KIND=kind):
                    result=case.cli('apply',*case.flags(),'--confirm','--backup','--backup-dir',str(backup),
                                    '--apply-staged','--post-verify',expected=1)
                self.assertIn('injected-stage-failure',result.stdout+result.stderr)
                self.assertNotIn('apply 已提交',result.stdout+result.stderr)
                writes=[call for call in case.calls()[before:] if 'apply' in call['argv']]
                self.assertEqual([next(yaml.safe_load_all(call['body']))['kind'] for call in writes],kinds[:index+1])
                self.assertTrue(list(backup.iterdir()))
