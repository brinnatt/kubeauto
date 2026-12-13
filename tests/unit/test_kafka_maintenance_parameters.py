"""Check configure/reload/rollback public argument handoff at the real main."""
import json
import unittest
from unittest import mock

from tests.unit import test_kafka_maintenance as maintenance


class KafkaMaintenanceParameters(unittest.TestCase):
    setUp = maintenance.KafkaMaintenanceContracts.setUp
    cli = maintenance.KafkaMaintenanceContracts.cli

    def test_change_and_transaction_files_reach_actual_dispatch(self):
        inventory=self.base/'inventory.json'
        inventory.write_text(json.dumps(self.inventory))
        changes=self.base/'change.json'
        changes.write_text('{"standalone":{"queued.max.requests":600}}')
        transaction=self.base/'transaction.json'
        transaction.write_text('{}')
        with mock.patch.object(self.m.KafkaMaintenance,'execute') as execute:
            for action in ('configure','reload','rollback'):
                options=['--maintenance',action,'--maintenance-inventory',str(inventory),
                         '--maintenance-timeout','17','--maintenance-dry-run','--maintenance-outage']
                if action=='rollback':options+=['--maintenance-transaction',str(transaction)]
                else:options+=['--maintenance-change-file',str(changes)]
                rc,out=self.cli(options)
                self.assertEqual(rc,0,out)
                self.assertEqual(execute.call_args.args,(action,))
                self.assertEqual(execute.call_args.kwargs['change_file'],None if action=='rollback' else str(changes))
                self.assertEqual(execute.call_args.kwargs['transaction'],str(transaction) if action=='rollback' else None)
                self.assertEqual(execute.call_args.kwargs['dry_run'],True)
                self.assertEqual(execute.call_args.kwargs['outage'],True)
