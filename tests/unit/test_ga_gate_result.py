from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import os
import shutil
import subprocess
from unittest.mock import patch

from tests.helpers import ga_gate_result
from tests.helpers.ga_receipt import read_record


class GaGateResultContracts(unittest.TestCase):
    def _args(self, root, log, cleanup):
        source = 'a' * 40
        product = root / 'tests/helpers/runner.sh'
        product.parent.mkdir(parents=True)
        product.write_text('runner\n')
        return Namespace(
            runner='fixed-runner', scope='component/full', source=source,
            run_id='run-1', terminal='RUNNER_EXIT', log=log,
            fences=root / 'fences', cleanup_log=cleanup,
            marker=['BUSINESS_PASS'], cleanup=['CLEAN_VERIFY_PASS'],
            input=[['tests/helpers/runner.sh', ga_gate_result.fingerprint(product)]],
        )

    def test_publish_can_be_read_after_diagnostics_are_removed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'run.log'
            cleanup = root / 'cleanup.log'
            fences = root / 'fences'
            log.write_text('BUSINESS_PASS\nRUNNER_EXIT rc=0\n')
            cleanup.write_text('CLEAN_VERIFY_PASS scope=test\n')
            fences.write_text('0\n0\n')
            args = self._args(root, log, cleanup)
            with patch.object(ga_gate_result, 'ROOT', root), patch.object(
                    ga_gate_result, 'DIRECTORY', root / 'tests/evidence/gate-runs'):
                path = ga_gate_result.publish(args)
                log.unlink()
                cleanup.unlink()
                result = read_record(path, root / 'tests/evidence/gate-runs')
                self.assertEqual(result['terminal']['failure_markers'], 0)
                ga_gate_result.validate_record(result)

    def test_cleanup_output_is_part_of_the_acceptance_boundary(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            log = root / 'run.log'
            cleanup = root / 'cleanup.log'
            fences = root / 'fences'
            log.write_text('BUSINESS_PASS\nRUNNER_EXIT rc=0\n')
            cleanup.write_text('CLEAN_VERIFY_FAILED\n')
            fences.write_text('0\n0\n')
            args = self._args(root, log, cleanup)
            with self.assertRaisesRegex(ValueError, 'cleanup'):
                ga_gate_result.verify_terminal(
                    log.read_text(), fences.read_text(), args.terminal,
                    args.marker, cleanup.read_text(), args.cleanup)

    def test_failure_delimiters_and_diagnostic_aliases(self):
        for marker in ('BUSINESS_FAILED: reason', 'STEP_FAIL\treason', 'RUN_FIRST_FAILURE:'):
            with self.subTest(marker=marker), self.assertRaisesRegex(ValueError, 'failure marker'):
                ga_gate_result.verify_terminal(
                    marker + '\nBUSINESS_PASS\nRUNNER_EXIT rc=0\n', '0\n0\n',
                    'RUNNER_EXIT', ['BUSINESS_PASS'], 'CLEAN_PASS', ['CLEAN_PASS'])
        ga_gate_result.verify_terminal('EXPECTED_FAILURE_RECOVERY_PASS\nRUNNER_EXIT rc=0',
                                       '0\n0\n', 'RUNNER_EXIT', ['EXPECTED_FAILURE_RECOVERY_PASS'],
                                       'CLEAN_PASS', ['CLEAN_PASS'])
        with TemporaryDirectory() as directory, patch.object(ga_gate_result, 'ROOT', Path(directory)):
            (Path(directory) / 'alias').symlink_to('logs')
            for name in ('alias/input', 'tests/logs/data'):
                with self.assertRaises(ValueError):
                    ga_gate_result.relative_input(name)

    def test_terminal_marker_must_be_unique_and_last(self):
        with self.assertRaisesRegex(ValueError, 'terminal'):
            ga_gate_result.verify_terminal(
                'BUSINESS_PASS\nRUNNER_EXIT rc=0\nsummary\n', '0\n0\n',
                'RUNNER_EXIT', ['BUSINESS_PASS'], 'CLEAN_VERIFY_PASS\n',
                ['CLEAN_VERIFY_PASS'])

    def test_diagnostics_cannot_be_frozen_as_inputs(self):
        with self.assertRaisesRegex(ValueError, 'diagnostic'):
            ga_gate_result.relative_input('logs/run.log')

    def test_frozen_build_artifacts_are_valid_owning_inputs(self):
        self.assertEqual(ga_gate_result.relative_input('dist/MyBackupCli-rocky8'),
                         'dist/MyBackupCli-rocky8')


class ShellGateContracts(unittest.TestCase):
    def test_real_shell_handoff_and_cleanup(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            helpers = root/'tests/helpers'
            helpers.mkdir(parents=True)
            for name in ('ga_gate_result.sh', 'ga_gate_result.py', 'ga_receipt.py', 'run-durable-gate.sh'):
                shutil.copy2(Path(ga_gate_result.__file__).with_name(name), helpers/name)

            def run(*args, check=True):
                return subprocess.run(args, check=check, cwd=root, capture_output=True, text=True,
                                      env=dict(os.environ, ROOT=directory, TMPDIR=directory), timeout=10)

            run('git', 'init', '-q')
            run('git', '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid',
                'commit', '--allow-empty', '-qm', 'fixture')
            (root/'matrix.yaml').write_text('original\n')
            start = 'source tests/helpers/ga_gate_result.sh\nga_gate_enable_cleanup\nga_gate_inputs matrix.yaml\n'
            for command, rc in [('kill -TERM "$BASHPID"', 143), ('ga_gate_record r s EXIT l f', 1),
                                ('ga_gate_record_remote false s l runner scope EXIT', 1),
                                ('ga_gate_inputs matrix.yaml', 1)]:
                result = run('bash', '-euc', start + command, check=False)
                self.assertEqual(result.returncode, rc, result.stderr)
                self.assertFalse(list(root.glob('*ga-gate.*')))
                self.assertFalse((root/'tests/evidence/gate-runs').exists())
            result = run('bash', '-euc', start + r"""
state="$GA_GATE_WORK/run"
bash tests/helpers/run-durable-gate.sh "$state" FIXTURE_EXIT printf '%s\n' BUSINESS_PASS CLEAN_VERIFY_PASS > fixture.log
cat "$state.exit" "$state.finalized" > "$GA_GATE_WORK/fences"
grep -Fx CLEAN_VERIFY_PASS fixture.log > "$GA_GATE_WORK/cleanup.log"
ga_gate_record runner fixture/full FIXTURE_EXIT fixture.log "$GA_GATE_WORK/fences" --marker BUSINESS_PASS --cleanup CLEAN_VERIFY_PASS
""")
            record = result.stdout.strip().removeprefix('GA_GATE_RECORD path=')
            (root/'fixture.log').unlink()
            verify = ('python3', '-B', 'tests/helpers/ga_gate_result.py', 'verify', record)
            self.assertIn('GA_GATE_VERIFY_PASS', run(*verify, '--current').stdout)
            # Commit only the durable record and frozen inputs. A separate
            # checkout must have no diagnostic dependencies.
            run('git', 'add', 'tests/helpers', 'matrix.yaml', record)
            run('git', '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid',
                'commit', '-qm', 'accepted fixture')
            with TemporaryDirectory() as checkout_directory:
                checkout = Path(checkout_directory)/'checkout'
                run('git', 'clone', '-q', '--no-local', str(root), str(checkout))
                def verify_checkout(*args, check=True):
                    return subprocess.run([*verify, *args], check=check, cwd=checkout,
                                          capture_output=True, text=True, timeout=10)
                self.assertFalse((checkout/'fixture.log').exists())
                self.assertIn('GA_GATE_VERIFY_PASS', verify_checkout('--current').stdout)
                record_path = checkout/record
                original = record_path.read_bytes()
                record_path.write_bytes(original.replace(b'BUSINESS_PASS', b'BUSINESS_FAKE'))
                self.assertIn('digest mismatch', verify_checkout(check=False).stderr)
                record_path.write_bytes(original)
                (checkout/'matrix.yaml').write_text('changed\n')
                self.assertIn('GA_GATE_VERIFY_PASS', verify_checkout().stdout)
                self.assertNotEqual(verify_checkout('--current', check=False).returncode, 0)


if __name__ == '__main__':
    unittest.main()
