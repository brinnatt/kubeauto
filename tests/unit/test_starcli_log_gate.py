"""Scope and cleanup contracts for the existing StarCli runner extensions."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[2]


class StarCliLogGate(unittest.TestCase):
    def test_unknown_client_mode_refuses_before_fixture_mutation(self):
        for name in ('tests/helpers/starcli-live-regression.sh','tests/run_tools_regression.sh'):
            command=['bash',str(ROOT/name)]
            if name.endswith('run_tools_regression.sh'):command.append('--star-live')
            result=subprocess.run(command,env=dict(os.environ,STARCLI_TOOL='/bin/true',STARCLI_ARCHIVE='/absent',
                STARCLI_ARCHIVE_SHA256='0'*64,STARCLI_CLIENT_MODE='untrusted'),capture_output=True,text=True)
            self.assertEqual(result.returncode,2)
            self.assertIn('STARCLI_CLIENT_MODE_REFUSED',result.stderr)

    def test_shell_syntax_and_selected_build_scope(self):
        files=['tests/run_tools_regression.sh','tests/helpers/build-tools-rocky8.sh',
               'tests/helpers/starcli-live-regression.sh','tests/helpers/lab-docker-bootstrap.sh',
               'tests/helpers/prepare-starrocks-fixture.sh']
        for name in files:
            subprocess.run(['bash','-n',str(ROOT/name)],check=True)
        for selected in ('StarCli,Invalid','StarCli,StarCli','Invalid'):
            result=subprocess.run(['bash',str(ROOT/files[0]),'--build-only'],
                env=dict(os.environ,TOOLS_SELECTED=selected),capture_output=True,text=True)
            self.assertEqual(result.returncode,2)
            self.assertIn('TOOLS_SELECTED_SCOPE_REFUSED',result.stderr)
        for name in files[:2]:
            script = (ROOT/name).read_text()
            self.assertIn('IFS=, read -r -a TOOLS', script)
            self.assertIn('|StarCli|', script)
            self.assertIn('case "$tool" in', script)

    def test_lease_refusal_stops_before_remote_mutation(self):
        # Execute the actual launcher with an SSH stub which refuses the host lease.
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            ssh=base/'ssh'; ssh.write_text('#!/bin/sh\necho "$*" >>"$SSH_TRACE"\nexit 73\n');ssh.chmod(0o700)
            trace=base/'trace'
            result=subprocess.run(['bash',str(ROOT/'tests/run_tools_regression.sh'),'--build-only'],
                env=dict(os.environ,PATH=str(base)+':'+os.environ['PATH'],TOOLS_SELECTED='StarCli',SSH_TRACE=str(trace),TMPDIR=str(base)),
                capture_output=True,text=True,timeout=15)
            self.assertNotEqual(result.returncode,0)
            self.assertIn('flock -n',trace.read_text())
            self.assertNotIn('rm -rf',trace.read_text())
            self.assertNotIn('mkdir',trace.read_text())

    def test_official_multipart_checksum_refuses_corruption(self):
        import hashlib
        text=(ROOT/'tests/helpers/prepare-starrocks-fixture.sh').read_text()
        function='verify_official_etag() {\n'+text.split('verify_official_etag() {\n',1)[1].split('\n}',1)[0]+'\n}\n'
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'fixture';path.write_bytes(b'official-fixture')
            digest=hashlib.md5(hashlib.md5(path.read_bytes()).digest()).hexdigest()+'-1'
            for expected,rc in ((digest,0),('0'*32+'-1',1)):
                script='set -euo pipefail\n'+function+'verify_official_etag "$1"'
                result=subprocess.run(['bash','-c',script,'check',str(path)],
                    env=dict(os.environ,ETAG=expected),capture_output=True,text=True)
                self.assertEqual(result.returncode,rc,result.stdout+result.stderr)

    def test_parallel_download_requires_exact_range_length_and_atomic_chunks(self):
        import io
        from unittest import mock
        source=(ROOT/'tests/helpers/prepare-starrocks-fixture.sh').read_text().split("<<'PY_DOWNLOAD'\n",1)[1].split('\nPY_DOWNLOAD',1)[0]
        namespace={'__name__':'fixture_test'};exec(compile(source,'parallel-download','exec'),namespace)
        body=b'official-fixture'
        class Response(io.BytesIO):
            status=206
            headers={'Content-Range':'bytes 0-15/16'}
        with tempfile.TemporaryDirectory() as directory:
            dest=Path(directory)/'archive.partial'
            for status,header,data in ((200,'bytes 0-15/16',body),(206,'bytes 1-16/16',body),(206,'bytes 0-15/16',body[:-1])):
                response=Response(data);response.status=status;response.headers={'Content-Range':header}
                with mock.patch('urllib.request.urlopen',return_value=response),self.assertRaises((ValueError,OSError)):
                    namespace['download']('https://official.invalid/archive',dest,16,16)
                self.assertFalse(dest.exists())
                self.assertFalse(list(dest.with_suffix('.parts').glob('*.partial')))
            response=Response(body)
            with mock.patch('urllib.request.urlopen',return_value=response):
                namespace['download']('https://official.invalid/archive',dest,16,16)
            self.assertEqual(dest.read_bytes(),body)

    def test_live_preclean_precedes_destructive_cleanup_ownership(self):
        text=(ROOT/'tests/run_tools_regression.sh').read_text().split('  --star-live)\n',1)[1].split('\n    ;;',1)[0]
        self.assertLess(text.index('    acquire_tools_host_lease "$STAR_HOST"'),text.index('    verify_star_live_clean\n'))
        self.assertLess(text.index('    verify_star_live_clean\n'),text.index('    trap cleanup_star_live EXIT'))
        live=(ROOT/'tests/helpers/starcli-live-regression.sh').read_text()
        for marker in ('FE_LOG_CHECK_PASS','STARCLI_LOG_ROTATION_PASS','STARCLI_EXTERNAL_AUDIT_PRESERVED_PASS'):
            self.assertIn(marker,live)
        self.assertLess(live.index('status-be.out'),live.index('# No business payload'))
        self.assertLess(live.index('STARCLI_STORAGE_READY_PASS'),live.index('CREATE DATABASE starcli_log_gate'))
        self.assertIn("n.get('Alive')=='true'",live)
        self.assertIn('PRIORITY_NETWORKS="$BIND_IP/32"',live)
        self.assertNotIn('127.0.0.0/8',live)
        self.assertLess(live.index('STARCLI_FIXTURE_DIAGNOSTICS'),live.index('  rm -rf "$ROOT"'))
        self.assertIn('stale.exists()',live)
        self.assertIn('gzip.open(p',live)
        self.assertIn('source=reused', (ROOT/'tests/helpers/prepare-starrocks-fixture.sh').read_text())


class StarCliEvidenceReuse(unittest.TestCase):
    def test_cached_delta_rechecks_changed_raw_and_pending_matrix(self):
        import importlib.util
        import json
        from unittest import mock
        spec=importlib.util.spec_from_file_location('cached_starcli_reuse',ROOT/'tests/helpers/tools-production-audit.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(module,'ROOT',Path(directory)):
            root=Path(directory);(root/'tests/evidence').mkdir(parents=True)
            name='tools/starrocks/StarCli.py';current=root/name
            current.parent.mkdir(parents=True);current.write_text('current')
            matrix=root/'tests/tools-test-matrix.yaml';matrix.write_text('test_cases:\n- {id: TL-SR-08, status: pass}\n')
            raw=root/'raw.log';raw.write_text('PASS\n');exit_file=root/'raw.exit';exit_file.write_text('0\n')
            proof=dict(rc=0,scope=['TL-SR-08'],markers=['PASS'],inputs={name:module.sha(current)},
                files={'raw.log':module.sha(raw),'raw.exit':module.sha(exit_file)},reuse_bindings={name:dict(
                    previous_sha256=['old'],current_sha256=module.sha(current))})
            (root/'tests/evidence/tools-starcli-logs-20261205.json').write_text(json.dumps(proof))
            with mock.patch.object(module,'verify_record',wraps=module.verify_record) as verify:
                self.assertTrue(module.starcli_delta_compatible(name,'old','other'))
                self.assertTrue(module.starcli_delta_compatible(name,'old','other'))
                self.assertEqual(verify.call_count,1)
                matrix.write_text('test_cases:\n- {id: TL-SR-08, status: pending}\n')
                with self.assertRaisesRegex(ValueError,'NOT_ACCEPTED'):
                    module.starcli_delta_compatible(name,'old','other')
                matrix.write_text('test_cases:\n- {id: TL-SR-08, status: pass}\n')
                raw.write_text('FAIL\n')
                with self.assertRaises(ValueError):module.starcli_delta_compatible(name,'old','other')
                self.assertEqual(verify.call_count,2)

    def test_delta_requires_exact_binding_accepted_scope_and_current_raw_record(self):
        import importlib.util
        import json
        from unittest import mock
        spec=importlib.util.spec_from_file_location('starcli_reuse',ROOT/'tests/helpers/tools-production-audit.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(module,'ROOT',Path(directory)):
            root=Path(directory);(root/'tests/evidence').mkdir(parents=True)
            name='tools/starrocks/StarCli.py'
            current=root/name;current.parent.mkdir(parents=True);current.write_text('current')
            matrix=root/'tests/tools-test-matrix.yaml';matrix.write_text('test_cases:\n- {id: TL-SR-08, status: pending}\n')
            delta=root/'tests/evidence/tools-starcli-logs-20261205.json'
            delta.write_text(json.dumps(dict(scope=['TL-SR-08'],inputs={name:module.sha(current)},reuse_bindings={name:dict(
                previous_sha256=['old'],current_sha256=module.sha(current))})))
            with mock.patch.object(module,'verify_record') as verify:
                self.assertFalse(module.starcli_delta_compatible(name,'unknown','other'))
                self.assertFalse(module.starcli_delta_compatible(name,'old',module.STARCLI_DELTA))
                with self.assertRaisesRegex(ValueError,'NOT_ACCEPTED'):
                    module.starcli_delta_compatible(name,'old','other')
                verify.assert_not_called()
                matrix.write_text('test_cases:\n- {id: TL-SR-08, status: pass}\n')
                self.assertTrue(module.starcli_delta_compatible(name,'old','other'))
                verify.assert_called_once_with(module.STARCLI_DELTA)
                verify.side_effect=ValueError('raw tampered')
                with self.assertRaisesRegex(ValueError,'raw tampered'):
                    module.starcli_delta_compatible(name,'old','other')


if __name__=='__main__': unittest.main()
