"""Offline contracts for the added gateway surface; no live cluster access."""
import copy
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import shutil
import signal
import time
import select
import urllib.request
import unittest
from unittest.mock import patch

import yaml
from jsonschema import Draft7Validator

ROOT = Path(__file__).resolve().parents[2]
ROLE = ROOT / 'roles/cluster-addon'
spec = importlib.util.spec_from_file_location('gateway_product', ROLE / 'files/gateway.py')
product = importlib.util.module_from_spec(spec)
spec.loader.exec_module(product)
ARTIFACTS = ROLE / 'files/gateway'
live_spec = importlib.util.spec_from_file_location('gateway_live', ROOT / 'tests/helpers/gateway-live.py')
live = importlib.util.module_from_spec(live_spec)
live_spec.loader.exec_module(live)


def raw_config():
    raw = yaml.safe_load((ROOT / 'conf/config.yml').read_text())
    for name, version in product.VERSIONS.items():
        raw[name.replace('-', '_') + '_ver'] = version
    return raw


def config(component):
    raw = raw_config()
    raw[component.replace('-', '_') + '_install'] = 'yes'
    return product.configuration(raw, component)


class Static(unittest.TestCase):
    def test_observability_waits_for_current_successful_structured_access_log(self):
        for valid in (True, False):
            with self.subTest(valid=valid), tempfile.TemporaryDirectory() as temp:
                lab = live.Lab.__new__(live.Lab); lab.output = Path(temp); lab.run_id = 'current-run'
                calls = {}
                def get(kind, name='', ns=''):
                    if kind == 'services':
                        return {'items': [{'metadata': {'name': 'metrics'}, 'spec': {'ports': [{'name': 'metrics', 'port': 9100}]}}]}
                    return {'items': [{'metadata': {'name': 'proxy'}, 'status': {'phase': 'Running'}}]}
                def kubectl(*args):
                    if args[0] == 'get': return subprocess.CompletedProcess([], 0, 'envoy_gateway_up 1\ntraefik_up 1', '')
                    ns = args[2]; calls[ns] = calls.get(ns, 0) + 1
                    path_key, code_key = ('x-envoy-origin-path', 'response_code') if ns == live.NAMESPACES['envoy-gateway'] else ('RequestPath', 'DownstreamStatus')
                    rows = ['not JSON', '[]', json.dumps({path_key: '/observability-old-run', code_key: 200}),
                            json.dumps({path_key: '/observability-current-run', code_key: 503})]
                    if valid and calls[ns] > 1: rows.append(json.dumps({path_key: '/observability-current-run', code_key: 200}))
                    return subprocess.CompletedProcess([], 0, '\n'.join(rows), '')
                lab.get, lab.kubectl = get, kubectl
                with patch.object(lab, 'assert_backend') as request, patch.object(live.time, 'sleep'), \
                        patch.object(live.time, 'monotonic', side_effect=range(0, 1000, 10)):
                    if valid:
                        lab.observability()
                        self.assertEqual(request.call_count, 6)
                        self.assertEqual(set(calls), set(live.NAMESPACES.values()))
                        self.assertTrue(all(count == 2 for count in calls.values()))
                        self.assertTrue((lab.output / 'traefik-access-logs.txt').exists())
                    else:
                        with self.assertRaisesRegex(ValueError, 'missing from access logs: envoy-gateway'):
                            lab.observability()
                        self.assertEqual(set(calls), {live.NAMESPACES['envoy-gateway']})

    def test_protocol_handoff_uses_exclusive_routes_and_restores_http(self):
        for reject in (False, True):
            with self.subTest(reject=reject), tempfile.TemporaryDirectory() as temp:
                lab = live.Lab.__new__(live.Lab); lab.output = Path(temp); lab.product = product
                lab.owner = {'token': 'owned'}
                raw = raw_config()
                for component in live.COMPONENTS: raw[component.replace('-', '_') + '_install'] = 'yes'
                lab.config = lambda: raw
                http, grpc, probes = set(live.NAMESPACES.values()), set(), []
                def delete(kind, name, ns):
                    (http if kind == 'httproute' else grpc).discard(ns)
                def apply(objects):
                    obj = objects[0]; ns = obj['metadata']['namespace']
                    if obj['kind'] == 'GRPCRoute':
                        self.assertNotIn(ns, http); grpc.add(ns)
                    else:
                        self.assertNotIn(ns, grpc); http.add(ns)
                def get(kind, name='', ns=''):
                    if kind == 'pods': return {'items': [{'metadata': {'name': 'backend', 'labels': {'gateway-backend': 'a'}}}]}
                    self.assertEqual(kind, 'grpcroute'); self.assertIn(ns, grpc)
                    return {'metadata': {'generation': 1}, 'status': {'parents': [{'conditions': [
                        {'type': kind, 'status': 'False' if reject else 'True', 'reason': 'HostnameConflict' if reject else kind,
                         'observedGeneration': 1} for kind in ('Accepted', 'ResolvedRefs')]}]}}
                def execute(*args, **kw):
                    ns, mode = args[2], args[7]
                    self.assertIn(ns, http if mode == 'ws' else grpc)
                    self.assertNotIn(ns, grpc if mode == 'ws' else http)
                    probes.append((ns, mode))
                    marker = 'WEBSOCKET' if mode == 'ws' else 'GRPC'
                    return subprocess.CompletedProcess([], 0, 'GATEWAY_' + marker + '_ROUNDTRIP_PASS', '')
                lab.delete, lab.apply, lab.get, lab.kubectl = delete, apply, get, execute
                lab.route = lambda component: {'kind': 'HTTPRoute', 'metadata': {'namespace': live.NAMESPACES[component]}}
                with patch.object(lab, 'wait_route'), patch.object(lab, 'wait_response') as restored:
                    if reject:
                        with self.assertRaisesRegex(ValueError, 'GRPCRoute rejected.*HostnameConflict'): lab.protocols()
                        self.assertEqual(len(probes), 1); self.assertEqual(probes[0][1], 'ws')
                        restored.assert_not_called()
                    else:
                        lab.protocols()
                        self.assertEqual([mode for _, mode in probes], ['ws', 'grpc', 'ws', 'grpc'])
                        self.assertEqual(http, set(live.NAMESPACES.values())); self.assertFalse(grpc)
                        self.assertEqual(restored.call_count, 2)

    def test_cross_provider_denial_requires_current_permission_reason_and_dropped_route(self):
        for reason, generation, accepted in [('RefNotPermitted', 4, True), ('BackendNotFound', 4, False),
                                               ('RefNotPermitted', 3, False)]:
            with self.subTest(reason=reason, generation=generation):
                lab = live.Lab.__new__(live.Lab); lab.owner = {'token': 'owned'}
                route = {'metadata': {'generation': 4}, 'status': {'parents': [{
                    'controllerName': 'traefik.io/gateway-controller', 'conditions': [{
                        'type': 'ResolvedRefs', 'status': 'False', 'reason': reason,
                        'observedGeneration': generation, 'message': 'not in crossProviderNamespaces'}]}]}}
                with patch.object(lab, 'route', return_value={}), patch.object(lab, 'apply'), \
                        patch.object(lab, 'delete'), patch.object(lab, 'wait_route'), \
                        patch.object(lab, 'assert_backend'), patch.object(lab, 'get', return_value=route), \
                        patch.object(lab, 'wait_response') as wait:
                    if accepted:
                        lab.isolation()
                        self.assertIn(unittest.mock.call('traefik', codes=(404,)), wait.call_args_list)
                        self.assertEqual(wait.call_args_list[-1], unittest.mock.call('traefik'))
                    else:
                        with self.assertRaisesRegex(ValueError, 'permission-denial reason'):
                            lab.isolation()
                        self.assertNotIn(unittest.mock.call('traefik', codes=(404,)), wait.call_args_list)

    def test_declaration_handoff_waits_for_payload_after_status_acceptance(self):
        lab = live.Lab.__new__(live.Lab)
        good = (200, json.dumps({'backend': 'a', 'path': '/new/item', 'header': 'rewritten'}))
        responses = [(404, '404 page not found'), (200, 'not json'),
                     (200, json.dumps({'backend': 'b'})), good, (404, 'old replica'), good, good, good]
        with patch.object(lab, 'request', side_effect=responses) as request, patch.object(live.time, 'sleep'):
            lab.wait_response('traefik', '/prefix/item', returned='/new/item', header='rewritten', tls_enabled=True)
        self.assertEqual(request.call_count, len(responses))
        request.assert_called_with('traefik', '/prefix/item', True)

    def test_declaration_handoff_is_bounded_and_does_not_accept_arbitrary_failure(self):
        lab = live.Lab.__new__(live.Lab)
        for response in [(200, '{"backend":"a"}'), (404, 'not found')]:
            with self.subTest(response=response), patch.object(lab, 'request', return_value=response), \
                    patch.object(live.time, 'monotonic', side_effect=[0, 0, 61]), patch.object(live.time, 'sleep'):
                with self.assertRaisesRegex(ValueError, 'response did not converge'):
                    lab.wait_response('traefik', codes=(500, 503))

    def test_declaration_handoff_checks_negative_response_and_connection_recovery(self):
        lab = live.Lab.__new__(live.Lab)
        with patch.object(lab, 'request', side_effect=[RuntimeError('curl rc=7'),
                (200, '{"backend":"a"}'), (503, 'unavailable'), (503, 'unavailable'), (503, 'unavailable')]) as request, \
                patch.object(live.time, 'sleep'):
            lab.wait_response('envoy-gateway', codes=(500, 503))
        self.assertEqual(request.call_count, 5)

    def test_fault_probe_stays_immediate_and_never_uses_handoff_retry(self):
        lab = live.Lab.__new__(live.Lab)
        with patch.object(lab, 'request', return_value=(503, 'unavailable')) as request, \
                patch.object(lab, 'wait_response') as wait:
            with self.assertRaisesRegex(ValueError, 'wrong status/backend'):
                lab.assert_backend('traefik', tls_enabled=True)
        request.assert_called_once()
        wait.assert_not_called()

    def test_control_requires_forward_coordinator_before_taking_any_lease(self):
        lab = live.Lab.__new__(live.Lab)
        lab.run_id = 'owned-run'
        with patch.dict(os.environ, {}, clear=True), patch.object(live.fcntl, 'flock') as lock, \
                patch.object(live.subprocess, 'Popen') as ssh:
            with self.assertRaisesRegex(ValueError, 'fixed jumper coordinator'):
                lab.acquire()
            lock.assert_not_called()
            ssh.assert_not_called()

    def test_forward_coordinator_retains_real_locks_until_matching_terminal_state(self):
        source = (ROOT / 'tests/helpers/gateway-coordinator.sh').read_text()
        for terminal in ('0:0', '1:1'):
            with self.subTest(terminal=terminal), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                script = root / 'coordinator.sh'
                script.write_text(source.replace('/var/lock/', temp + '/').replace('sleep 5', 'sleep 0.05'))
                ssh = root / 'ssh'
                ssh.write_text('#!' + sys.executable + '\nimport os,sys\nfrom pathlib import Path\n'
                    'p=Path(os.environ["COORDINATOR_FIXTURE"])\n'
                    'with (p/"calls").open("a") as f:f.write(" ".join(sys.argv[1:])+"\\n")\n'
                    'if sys.argv[-1].startswith("nohup "):sys.exit(0)\n'
                    'state=(p/"state").read_text()\n'
                    'if state=="unreachable":sys.exit(255)\n'
                    'print(state)\n')
                ssh.chmod(0o700)
                env = dict(os.environ, PATH=temp + ':' + os.environ['PATH'], COORDINATOR_FIXTURE=temp)
                state = root / 'state'; state.write_text('running')
                with (root / 'output').open('w') as output:
                    child = subprocess.Popen(['bash', str(script), '20261209-000000-' + 'a'*32, 'install'],
                                             env=env, stdout=output, stderr=subprocess.STDOUT)
                    try:
                        deadline = time.monotonic() + 5
                        while not (root / 'calls').exists() and time.monotonic() < deadline:
                            time.sleep(0.02)
                        self.assertTrue((root / 'calls').exists())
                        with (root / 'kubeauto-large-pool.lock').open('a') as handle:
                            with self.assertRaises(BlockingIOError):
                                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            state.write_text('unreachable')
                            child.send_signal(signal.SIGHUP)
                            time.sleep(0.2)
                            self.assertIsNone(child.poll())
                            with self.assertRaises(BlockingIOError):
                                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            state.write_text('0:1')
                            time.sleep(0.15)
                            self.assertIsNone(child.poll(), 'mismatched terminal fence released a live lease')
                            state.write_text(terminal)
                            self.assertEqual(child.wait(timeout=5), int(terminal[0]))
                            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            self.assertIn('root@192.168.122.2', (root / 'calls').read_text())
                            self.assertNotIn('root@192.168.47.130', (root / 'calls').read_text())
                            (root / 'calls').unlink()
                            refused = subprocess.run(['bash', str(script), '20261209-000000-' + 'b'*32, 'install'],
                                                     env=env, capture_output=True, timeout=5)
                            self.assertNotEqual(refused.returncode, 0)
                            self.assertFalse((root / 'calls').exists(), 'busy lease launched control mutation')
                        calls = (root / 'output').read_text()
                        self.assertIn('state=unreachable', calls)
                    finally:
                        if child.poll() is None:
                            child.kill(); child.wait()

    def test_protocol_fixture_exercises_http_websocket_and_grpc_locally(self):
        node = os.environ.get('GATEWAY_NODE') or shutil.which('node')
        self.assertTrue(node, 'set runtime GATEWAY_NODE to a verified Node 20 binary')
        fixture = ROOT / 'tests/fixtures/gateway/server.js'
        subprocess.run([node, '--check', str(fixture)], check=True, capture_output=True)
        env = dict(os.environ, GATEWAY_FIXTURE_BIND='127.0.0.1', GATEWAY_FIXTURE_HTTP_PORT='0',
                   GATEWAY_FIXTURE_GRPC_PORT='0')
        server = subprocess.Popen([node, str(fixture)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            self.assertTrue(select.select([server.stdout], [], [], 10)[0], 'fixture did not start')
            ready = server.stdout.readline(); self.assertTrue(ready.startswith('GATEWAY_FIXTURE_READY '), ready)
            ports = json.loads(ready.split(' ', 1)[1])
            with urllib.request.urlopen('http://127.0.0.1:' + str(ports['http']) + '/contract', timeout=5) as response:
                self.assertEqual(json.load(response)['path'], '/contract')
            for mode, endpoint, marker in [('ws', ['127.0.0.1', str(ports['http'])], 'WEBSOCKET'),
                ('grpc', ['http://127.0.0.1:' + str(ports['grpc']), '/dev/null'], 'GRPC')]:
                result = subprocess.run([node, str(fixture), mode, *endpoint], capture_output=True, text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('GATEWAY_' + marker + '_ROUNDTRIP_PASS', result.stdout)
        finally:
            server.terminate()
            try: server.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill(); server.communicate()

    def test_image_preparation_uses_only_two_real_component_downloads_and_fixture(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); (root / 'tests/evidence').mkdir(parents=True)
            (root / 'tests/evidence/gateway-images.json').write_text('{"verified":true}')
            lab = live.Lab.__new__(live.Lab)
            lab.root, lab.python, lab.output, lab.owner = root, Path('/fixed/python'), root, {}
            lab.save = lambda: None
            with patch.object(live, 'run', return_value=subprocess.CompletedProcess([], 0, 'ok', '')) as execute:
                lab.prepare_images(); lab.prepare_images()
            self.assertEqual(execute.call_count, 3)
            self.assertEqual([list(x.args[0][3:]) for x in execute.call_args_list[:2]],
                             [['download', '-E', 'envoy-gateway'], ['download', '-E', 'traefik']])
            self.assertIn('upload_to_registry(["brinnatt/json-mock:v1.3.1"])', execute.call_args_list[2].args[0][3])

    def test_cleanup_refuses_replaced_shared_uid_before_deleting_any_api(self):
        lab = live.Lab.__new__(live.Lab)
        lab.owner = {'namespaces': {}, 'node_labels': {}, 'created_shared': {
            'ValidatingAdmissionPolicy/policy': 'original'}, 'initial_shared': {}}
        lab.get = lambda kind, name, **kw: None if kind == 'namespace' else {'metadata': {'uid': 'replacement'}}
        lab.kubectl = lambda *a, **kw: self.fail('must refuse before deleting a shared API')
        with self.assertRaisesRegex(ValueError, 'shared API UID changed'):
            lab.cleanup()

    def test_cleanup_attach_verifies_cluster_without_preparing_images_or_fixtures(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'source'; root.mkdir()
            state = Path(temp) / 'state'; cluster = state / 'clusters/gateway-gate'; cluster.mkdir(parents=True)
            (root / 'clusters').symlink_to(state / 'clusters')
            journal = state / 'owner.json'
            journal.write_text(json.dumps({'cluster_uid': live.CLUSTER_UID, 'namespaces': {}}))
            lab = live.Lab.__new__(live.Lab)
            lab.root, lab.cluster, lab.journal_path = root, root / 'clusters/gateway-gate', journal
            def get(kind, name=''):
                if kind == 'namespace': return {'metadata': {'uid': live.CLUSTER_UID}}
                self.assertEqual(kind, 'nodes')
                return {'items': [{'status': {'nodeInfo': {'kubeletVersion': 'v1.36.6'}}}]}
            lab.get = get
            lab.prepare_images = lambda: self.fail('cleanup cannot require images')
            lab.certificates = lambda: self.fail('cleanup cannot create certificates')
            lab.kubectl = lambda *a: self.fail('attach cannot mutate the cluster')
            with patch.object(live, 'STATE', state):
                self.assertTrue(lab.prepare(cleanup_only=True))

    def test_cleanup_binds_crd_and_admission_deletion_to_original_uids(self):
        with tempfile.TemporaryDirectory() as temp:
            lab = live.Lab.__new__(live.Lab); lab.output = Path(temp)
            lab.journal_path = lab.output / 'owner.json'; lab.journal_path.write_text('{}')
            lab.owner = {'namespaces': {}, 'node_labels': {}, 'created_shared': {
                'CustomResourceDefinition/example.io': 'crd-uid',
                'ValidatingAdmissionPolicy/policy': 'policy-uid',
                'ValidatingAdmissionPolicyBinding/policy': 'binding-uid'}, 'initial_shared': {}}
            remaining = dict(lab.owner['created_shared']); deleted = []
            def get(kind, name, **kw):
                uid = remaining.get(kind + '/' + name)
                return {'metadata': {'uid': uid}} if uid else None
            def kubectl(*args, **kw):
                if args[0] == 'get': return subprocess.CompletedProcess([], 0, '{"items":[]}', '')
                self.assertEqual(args[0], 'delete')
                body = json.loads(Path(args[3]).read_text())
                uid = body['preconditions']['uid']; deleted.append(uid)
                identity = next(k for k, v in remaining.items() if v == uid); del remaining[identity]
                return subprocess.CompletedProcess([], 0, '', '')
            lab.get, lab.kubectl = get, kubectl
            lab.cleanup()
            self.assertEqual(deleted, ['binding-uid', 'policy-uid', 'crd-uid'])
            self.assertFalse(lab.journal_path.exists())

    def test_acceptance_requires_both_durable_terminal_files(self):
        spec = importlib.util.spec_from_file_location('gateway_evidence_test', ROOT / 'tests/helpers/gateway-evidence.py')
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp); log = directory / 'console.log'; log.write_text('GATEWAY_STATIC_PASS')
            with self.assertRaises(OSError): module.durable(log)
            (directory / 'state.exit').write_text('0'); (directory / 'state.finalized').write_text('1')
            with self.assertRaises(ValueError): module.durable(log)
            (directory / 'state.finalized').write_text('0')
            self.assertEqual(len(module.durable(log)), 2)

    def test_final_launcher_refuses_pending_gates_before_any_ssh(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            subprocess.run(['git', 'init', '-q', str(directory)], check=True)
            for relative in ('tests/run_gateway_regression.sh', 'tests/helpers/gateway-runner.py', 'tests/helpers/gateway-evidence.py'):
                target = directory / relative; target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / relative, target)
            matrix = yaml.safe_load((ROOT / 'tests/gateway-test-matrix.yaml').read_text())
            for case in matrix['cases']:
                case.update(status='pending', evidence='')
            (directory / 'tests/gateway-test-matrix.yaml').write_text(yaml.safe_dump(matrix))
            python = directory / '.venv/bin/python'; python.parent.mkdir(parents=True)
            python.write_text('#!/bin/sh\nexec ' + __import__('shlex').quote(sys.executable) + ' "$@"\n')
            python.chmod(0o700)
            ssh = directory / 'ssh'
            ssh.write_text('#!/bin/sh\nprintf forbidden > "' + str(directory / 'ssh-called') + '"\nexit 99\n')
            ssh.chmod(0o700)
            env = dict(os.environ, PATH=str(directory) + ':' + os.environ['PATH'])
            result = subprocess.run(['bash', str(directory / 'tests/run_gateway_regression.sh'), 'full'],
                                    env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('launch refused before mutation', result.stderr)
            self.assertFalse((directory / 'ssh-called').exists())
            # Recovery must remain reachable with the very same pending matrix.
            # The fake SSH fails locally at the sync boundary, never contacts a host.
            result = subprocess.run(['bash', str(directory / 'tests/run_gateway_regression.sh'), 'cleanup'],
                                    env=env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('required current PASS', result.stderr)
            self.assertTrue((directory / 'ssh-called').exists())

    def test_every_delivered_manifest_matches_the_fixed_official_schema(self):
        schemas = {}
        for path in ARTIFACTS.glob('*.yaml'):
            for obj in yaml.safe_load_all(path.read_text()):
                if obj and obj['kind'] == 'CustomResourceDefinition':
                    for version in obj['spec']['versions']:
                        schemas[obj['spec']['group'] + '/' + version['name'], obj['spec']['names']['kind']] = version['schema']['openAPIV3Schema']
        for component in product.VERSIONS:
            product.verify_artifacts(ARTIFACTS, component)
            c = config(component)
            for tls in ('', 'gateway-tls'):
                c['tls_secret'] = tls
                for obj in product.resources(c):
                    Draft7Validator(schemas[obj['apiVersion'], obj['kind']]).validate(obj)
        standard = list(yaml.safe_load_all((ARTIFACTS / product.STANDARD).read_text()))
        for obj in standard:
            if obj and obj['kind'] == 'CustomResourceDefinition':
                self.assertEqual(obj['metadata']['annotations']['gateway.networking.k8s.io/channel'], 'standard')

    def test_separate_config_names_classes_and_helm_values(self):
        first, second = (config(c) for c in product.VERSIONS)
        self.assertNotEqual(first['namespace'], second['namespace'])
        self.assertNotEqual(product.CLASSES[first['component']], product.CLASSES[second['component']])
        self.assertTrue(set((first['http_node_port'], first['https_node_port'])).isdisjoint((second['http_node_port'], second['https_node_port'])))
        self.assertFalse(product.values(first)['crds']['enabled'])
        self.assertFalse(product.values(second)['providers']['kubernetesIngress']['enabled'])
        self.assertFalse(product.values(second)['providers']['kubernetesCRD']['enabled'])
        main = yaml.safe_load((ROLE / 'tasks/main.yml').read_text())
        for name in product.VERSIONS:
            task = next(x for x in main if x.get('import_tasks') == name + '.yml')
            self.assertEqual(task['tags'], [name])
        self.assertEqual(raw_config()['ingress_nginx_install'], 'no')


class Disabled(unittest.TestCase):
    def test_real_cli_exits_before_external_commands_or_output_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            path = directory / 'config.yml'
            path.write_text(yaml.safe_dump(raw_config()))
            for component in product.VERSIONS:
                result = subprocess.run([sys.executable, '-B', str(ROLE / 'files/gateway.py'), component,
                    '--config', str(path), '--base', str(directory / 'nonexistent'), '--cluster', str(directory / 'absent')],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn('GATEWAY_DISABLED_PASS', result.stdout)
            self.assertEqual(list(directory.iterdir()), [path])


class Validation(unittest.TestCase):
    def test_invalid_table_is_refused_for_each_component(self):
        invalid = {'ver': 'latest', 'namespace': 'kube-system', 'replicas': 1,
                   'service_type': 'LoadBalancer', 'http_node_port': 80,
                   'external_traffic_policy': 'unsafe', 'image_prefix': 'https://untrusted',
                   'node_selector': [], 'tls_secret': '../../key', 'uninstall': 'yes'}
        for component in product.VERSIONS:
            prefix = component.replace('-', '_') + '_'
            for field, value in invalid.items():
                with self.subTest(component=component, field=field):
                    raw = raw_config(); raw[prefix + 'install'] = 'yes'; raw[prefix + field] = value
                    with self.assertRaises(ValueError):
                        product.configuration(raw, component)

    def test_crd_comparison_allows_api_defaults_but_never_schema_changes(self):
        spec = {'group': 'example', 'versions': [{'name': 'v1', 'served': True, 'schema': {'x': 1}}]}
        defaulted = copy.deepcopy(spec); defaulted['conversion'] = {'strategy': 'None'}
        self.assertTrue(product.matches_spec(defaulted, spec))
        defaulted['versions'][0]['schema']['x'] = 2
        self.assertFalse(product.matches_spec(defaulted, spec))

    def test_mismatched_crd_stops_before_first_mutation(self):
        obj = {'kind': 'CustomResourceDefinition', 'metadata': {'name': 'test.example'}, 'spec': {'group': 'expected'}}
        class API:
            def get(self, *args): return {'spec': {'group': 'foreign'}}
            def apply(self, *args): raise AssertionError('must not mutate')
        with self.assertRaisesRegex(ValueError, 'CRD differs'):
            product.ensure_crds(API(), [obj], Path('/unused'))

    def test_foreign_namespace_stops_before_node_or_secret_reads(self):
        class API:
            def get(self, kind, *args):
                if kind == 'namespace': return {'metadata': {'labels': {}}}
                raise AssertionError('foreign ownership must stop first')
        for component in product.VERSIONS:
            with self.assertRaisesRegex(ValueError, 'foreign namespace'):
                product.preflight(API(), config(component))

    def test_old_status_cannot_sign_a_new_declaration(self):
        class API:
            def get(self, *args): return {'metadata': {'generation': 2}, 'status': {'conditions': [{'type': 'Programmed', 'status': 'True', 'observedGeneration': 1}]}}
        with patch.object(product.time, 'monotonic', side_effect=[0, 0, 2]), patch.object(product.time, 'sleep'):
            with self.assertRaisesRegex(RuntimeError, 'current Programmed'):
                product.wait_current(API(), 'Gateway', 'test', 'Programmed', timeout=1)

    def test_uninstall_preserves_route_references(self):
        c = config('traefik'); c['uninstall'] = True
        class API:
            kubectl = ['kubectl']
            def get(self, *args): return {'spec': {}}
            def run(self, args):
                self.assert_read(args)
                return json.dumps({'items': [{'metadata': {'namespace': c['namespace']}, 'spec': {'parentRefs': [{'name': 'kubeauto'}]}}]})
            @staticmethod
            def assert_read(args):
                if 'get' not in args: raise AssertionError('must not mutate routes')
        with self.assertRaisesRegex(ValueError, 'route still references'):
            product.uninstall(API(), c, Path('/unused'), {'metadata': {}})


if __name__ == '__main__':
    unittest.main()
