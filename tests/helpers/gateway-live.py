#!/usr/bin/env python3
"""Leased Gateway API qualification through config.yml and the real kubecli."""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import time

import yaml

COMPONENTS = ('envoy-gateway', 'traefik')
NAMESPACES = {'envoy-gateway': 'gateway-envoy-gate', 'traefik': 'gateway-traefik-gate'}
CLUSTER_UID = 'a0aba64f-6724-4a64-8126-9056d49c93cf'
WORKERS = {'worker-01': '192.168.122.210', 'worker-02': '192.168.122.193'}
LABEL = 'kubeauto.io/gateway-test'
LIVE_MODULES = ('install', 'routing', 'tls', 'isolation', 'protocols', 'ha', 'lifecycle',
                'observability', 'load', 'coexistence')
STATE = Path('/var/tmp/kubeauto-gateway/state')


def run(args, *, check=True, timeout=900, env=None):
    result = subprocess.run([str(a) for a in args], capture_output=True, text=True, timeout=timeout, env=env)
    if check and result.returncode:
        raise RuntimeError(f'{Path(str(args[0])).name} rc={result.returncode}: {result.stderr[-1500:]}')
    return result


class NodeHTTPS(http.client.HTTPSConnection):
    def __init__(self, address, port, context):
        super().__init__('gateway.test', port, timeout=10, context=context)
        self.address = address

    def connect(self):
        self.sock = self._context.wrap_socket(socket.create_connection((self.address, self.port), 10), server_hostname='gateway.test')


class Lab:
    def __init__(self, root, run_id):
        self.root, self.run_id = root, run_id
        self.python = Path('/usr/local/kubeauto/.venv/bin/python')
        self.cluster = root / 'clusters/gateway-gate'
        self.output = root / 'gateway-results'
        self.output.mkdir(mode=0o700)
        self.journal_path = STATE / 'owner.json'
        self.leases = []
        spec = importlib.util.spec_from_file_location('gateway_product', root / 'roles/cluster-addon/files/gateway.py')
        self.product = importlib.util.module_from_spec(spec); spec.loader.exec_module(self.product)

    def acquire(self):
        if os.environ.get('GATEWAY_SHARED_LEASE_RUN') != self.run_id:
            raise ValueError('shared cluster lease requires the fixed jumper coordinator')
        STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
        for name in ('kubeauto-large-pool.lock', 'kubeauto-v1366-lab.lock', 'kubeauto-control-source.lock'):
            handle = open('/var/lock/' + name, 'a')
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB); self.leases.append(handle)
        print('GATEWAY_LEASE_PASS scope=existing-v1.36.6-gateway-only', flush=True)

    def release(self):
        for handle in self.leases:
            handle.close()

    def kubectl(self, *args, check=True, timeout=300):
        return run([self.root / 'kube-bin/kubectl', '--kubeconfig=' + str(self.cluster / 'kubectl.kubeconfig'),
                    '--request-timeout=30s', *args], check=check, timeout=timeout)

    def get(self, kind, name='', ns='', missing=False):
        args = ['get', kind, *([name] if name else []), *(['-n', ns] if ns else []), '-o', 'json']
        if missing:
            args += ['--ignore-not-found']
        out = self.kubectl(*args).stdout
        return json.loads(out) if out.strip() else None

    def apply(self, objects, name='fixture'):
        path = self.output / (name + '.yaml')
        path.write_text(yaml.safe_dump_all(objects, sort_keys=False)); path.chmod(0o600)
        self.kubectl('apply', '--server-side', '--field-manager=kubeauto-gateway-fixture', '-f', path)

    def delete(self, kind, name, ns=''):
        obj = self.get(kind, name, ns, missing=True)
        if obj is None:
            return
        if obj['metadata'].get('labels', {}).get(LABEL) != self.owner['token']:
            raise ValueError('fixture deletion refused: unowned ' + kind + '/' + name)
        self.kubectl('delete', kind, name, *(['-n', ns] if ns else []), '--wait=true', '--timeout=180s')

    def save(self):
        self.journal_path.write_text(json.dumps(self.owner, indent=2)); self.journal_path.chmod(0o600)

    def config(self):
        return yaml.safe_load((self.cluster / 'config.yml').read_text())

    def update(self, component, **changes):
        raw = self.config()
        raw.update({component.replace('-', '_') + '_' + k: v for k, v in changes.items()})
        (self.cluster / 'config.yml').write_text(yaml.safe_dump(raw, sort_keys=False))

    def product_cli(self, component, *, refusal=False):
        env = dict(os.environ, KUBEAUTO_BASE_PATH=str(self.root), KUBEAUTO_LOG_DIR=str(self.output / 'product-logs'),
                   PYTHONPATH=str(self.root), PATH=str(self.root / 'kube-bin') + ':' + str(self.root / 'extra-bin') + ':' + os.environ['PATH'])
        try:
            result = run([self.python, '-B', self.root / 'kubecli.py', 'setup', 'gateway-gate', '07', '--tags', component],
                         env=env, check=not refusal)
        finally:
            # Even a failed install may have introduced some cluster-scoped API objects.
            self.capture_shared_resources()
        (self.output / (component + ('-expected-refusal.log' if refusal else '-product.log'))).write_text(result.stdout + result.stderr)
        if refusal:
            if result.returncode == 0:
                raise ValueError('product unexpectedly accepted guarded uninstall')
            print('GATEWAY_EXPECTED_REFUSAL_PASS component=' + component + ' rc=' + str(result.returncode), flush=True)
        else:
            # Keep the real product command and result visible in durable gate evidence.
            print(result.stdout, flush=True)

    def shared_resources(self):
        objects = []
        for path in (self.root / 'roles/cluster-addon/files/gateway').glob('*.yaml'):
            objects.extend(o for o in yaml.safe_load_all(path.read_text()) if o)
        return objects

    def capture_shared_resources(self):
        for desired in self.shared_resources():
            kind, name = desired['kind'], desired['metadata']['name']
            identity = kind + '/' + name
            if identity in self.owner['initial_shared'] or identity in self.owner['created_shared']:
                continue
            current = self.get(kind, name, missing=True)
            if current is not None:
                if not self.product.matches_spec(current.get('spec'), desired.get('spec')):
                    raise ValueError('unexpected shared API declaration; cleanup must not adopt it: ' + identity)
                self.owner['created_shared'][identity] = current['metadata']['uid']
                self.save()

    def prepare_images(self):
        proof = self.root / 'tests/evidence/gateway-images.json'
        identity = hashlib.sha256(proof.read_bytes()).hexdigest()
        if self.owner.get('images') == identity:
            return
        env = dict(os.environ, KUBEAUTO_BASE_PATH=str(self.root), KUBEAUTO_LOG_DIR=str(self.output / 'product-logs'),
                   PYTHONPATH=str(self.root))
        for component in COMPONENTS:
            result = run([self.python, '-B', self.root / 'kubecli.py', 'download', '-E', component], env=env, timeout=1800)
            print(result.stdout, flush=True)
        # Reuse one accepted fixture image, without downloading another component's image set.
        result = run([self.python, '-B', '-c',
            'from service.cluster.registry import RegistryManager; '
            'RegistryManager().upload_to_registry(["brinnatt/json-mock:v1.3.1"])'], env=env, timeout=900)
        print(result.stdout, flush=True)
        self.owner['images'] = identity; self.save()
        print('GATEWAY_IMAGE_PREPARATION_PASS scope=three-runtime-images-and-one-reused-fixture', flush=True)

    def prepare(self, cleanup_only=False):
        for name in ('kube-bin', 'extra-bin'):
            target = self.root / name
            if not target.exists():
                target.symlink_to(Path('/usr/local/kubeauto') / name)
        cluster_root = STATE / 'clusters'; cluster_root.mkdir(exist_ok=True)
        link = self.root / 'clusters'
        if link.exists():
            if not link.is_symlink() or link.resolve() != cluster_root.resolve():
                raise ValueError('isolated source unexpectedly contains foreign runtime clusters')
        else:
            link.symlink_to(cluster_root)
        if cleanup_only and not self.journal_path.exists():
            print('LAB_CLEAN_VERIFY_PASS scope=no-owned-journal', flush=True)
            return False
        if not self.cluster.exists():
            if cleanup_only:
                raise ValueError('cleanup cannot recover a missing isolated kubeconfig automatically')
            env = dict(os.environ, KUBEAUTO_BASE_PATH=str(self.root), KUBEAUTO_LOG_DIR=str(self.output / 'product-logs'), PYTHONPATH=str(self.root))
            run([self.python, '-B', self.root / 'kubecli.py', 'new', 'gateway-gate'], env=env)
            result = run(['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'root@192.168.122.243',
                          'cat /usr/local/kubeauto/clusters/k8s-dev/kubectl.kubeconfig'])
            path = self.cluster / 'kubectl.kubeconfig'; path.write_text(result.stdout); path.chmod(0o600)
        # This inventory has no remote hosts: addon commands run on localhost only.
        (self.cluster / 'hosts').write_text('[etcd]\n[kube_master]\n[kube_node]\n[harbor]\n[ex_lb]\n[chrony]\n'
            '[all:vars]\nbase_dir="' + str(self.root) + '"\ncluster_dir="{{ base_dir }}/clusters/gateway-gate"\n'
            'bin_dir="/usr/local/bin"\nCLUSTER_NETWORK="calico"\nCONTAINER_RUNTIME="containerd"\n'
            'CLUSTER_DNS_DOMAIN="cluster.local"\n')
        uid = self.get('namespace', 'kube-system')['metadata']['uid']
        if uid != CLUSTER_UID:
            raise ValueError('foreign cluster UID; no mutation permitted')
        nodes = self.get('nodes')['items']
        if not all(n['status']['nodeInfo']['kubeletVersion'] == 'v1.36.6' for n in nodes):
            raise ValueError('existing cluster differs from GA baseline')
        if self.journal_path.exists():
            self.owner = json.loads(self.journal_path.read_text())
            if self.owner['cluster_uid'] != uid:
                raise ValueError('retained fixture belongs to a different cluster')
            for ns, saved_uid in self.owner['namespaces'].items():
                current = self.get('namespace', ns, missing=True)
                if current is None and cleanup_only:
                    continue
                if current is None or current['metadata']['uid'] != saved_uid or current['metadata'].get('labels', {}).get(LABEL) != self.owner['token']:
                    raise ValueError('retained namespace identity changed; do not adopt it')
        else:
            token = self.run_id
            for ns in NAMESPACES.values():
                if self.get('namespace', ns, missing=True):
                    raise ValueError('foreign fixture namespace exists')
            self.owner = {'token': token, 'cluster_uid': uid, 'namespaces': {}, 'node_labels': {},
                          'initial_shared': {}, 'created_shared': {}}
            for obj in self.shared_resources():
                current = self.get(obj['kind'], obj['metadata']['name'], missing=True)
                if current:
                    self.owner['initial_shared'][obj['kind'] + '/' + obj['metadata']['name']] = current['metadata']['uid']
            self.save()
        if cleanup_only:
            return True
        self.prepare_images()
        for name in WORKERS:
            node = next(n for n in nodes if n['metadata']['name'] == name)
            if name not in self.owner['node_labels']:
                self.owner['node_labels'][name] = node['metadata'].get('labels', {}).get(LABEL)
                self.save()
            self.kubectl('label', 'node', name, LABEL + '=' + self.owner['token'], '--overwrite')
        for component in COMPONENTS:
            self.update(component, install='yes', uninstall='no', ver=self.product.VERSIONS[component],
                        namespace=NAMESPACES[component], node_selector={LABEL: self.owner['token']}, tls_secret='gateway-tls')
            ns = NAMESPACES[component]
            if ns not in self.owner['namespaces']:
                self.apply([{'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': ns,
                    'labels': {LABEL: self.owner['token'], self.product.OWNER: component,
                               'pod-security.kubernetes.io/enforce': 'restricted',
                               'pod-security.kubernetes.io/enforce-version': 'v1.36'}}}], 'namespace-' + component)
                self.owner['namespaces'][ns] = self.get('namespace', ns)['metadata']['uid']; self.save()
        self.certificates()
        return True

    def certificates(self, rotate=False):
        certs = STATE / 'certificates'; certs.mkdir(mode=0o700, exist_ok=True)
        self.ca = certs / 'ca.crt'
        if not self.ca.exists():
            run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=Gateway gate CA',
                 '-keyout', certs / 'ca.key', '-out', self.ca])
        for component in COMPONENTS:
            cert, key = certs / (component + '.crt'), certs / (component + '.key')
            if rotate or not cert.exists():
                csr = certs / (component + '.csr'); ext = certs / 'extensions'
                ext.write_text('subjectAltName=DNS:gateway.test\nextendedKeyUsage=serverAuth\n')
                run(['openssl', 'req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=gateway.test', '-keyout', key, '-out', csr])
                run(['openssl', 'x509', '-req', '-in', csr, '-CA', self.ca, '-CAkey', certs / 'ca.key',
                     '-set_serial', str(time.time_ns()), '-days', '2', '-extfile', ext, '-out', cert])
                key.chmod(0o600)
            ns = NAMESPACES[component]
            self.apply([{'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'gateway-tls', 'namespace': ns,
                'labels': {LABEL: self.owner['token']}}, 'type': 'kubernetes.io/tls',
                'data': {'tls.crt': base64.b64encode(cert.read_bytes()).decode(),
                         'tls.key': base64.b64encode(key.read_bytes()).decode()}}], 'tls-' + component)
        (certs / 'ca.key').chmod(0o600)

    def route(self, component, name='gate-main', rules=None, ns=None, parent_ns=None, section=None):
        target = ns or NAMESPACES[component]
        parent = {'name': 'kubeauto'}
        if parent_ns: parent['namespace'] = parent_ns
        if section: parent['sectionName'] = section
        return {'apiVersion': 'gateway.networking.k8s.io/v1', 'kind': 'HTTPRoute',
                'metadata': {'name': name, 'namespace': target, 'labels': {LABEL: self.owner['token']}},
                'spec': {'parentRefs': [parent], 'hostnames': ['gateway.test'],
                         'rules': rules or [{'backendRefs': [{'name': 'gate-a', 'port': 8080}]}]}}

    def fixture(self, component):
        ns = NAMESPACES[component]; token = self.owner['token']
        objects = [{'apiVersion': 'v1', 'kind': 'ConfigMap', 'metadata': {'name': 'gate-server', 'namespace': ns,
            'labels': {LABEL: token}}, 'data': {'server.js': (self.root / 'tests/fixtures/gateway/server.js').read_text(),
                                               'ca.crt': self.ca.read_text()}}]
        for backend in ('a', 'b'):
            labels = {LABEL: token, 'gateway-backend': backend}
            objects += [{'apiVersion': 'v1', 'kind': 'Service', 'metadata': {'name': 'gate-' + backend, 'namespace': ns, 'labels': {LABEL: token}},
                'spec': {'selector': labels, 'ports': [{'name': 'http', 'port': 8080, 'targetPort': 8080},
                         {'name': 'grpc', 'port': 8081, 'targetPort': 8081, 'appProtocol': 'kubernetes.io/h2c'}]}},
                {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': {'name': 'gate-' + backend, 'namespace': ns, 'labels': {LABEL: token}},
                 'spec': {'replicas': 2, 'selector': {'matchLabels': labels}, 'template': {'metadata': {'labels': labels}, 'spec': {
                    'nodeSelector': {LABEL: token}, 'automountServiceAccountToken': False,
                    'securityContext': {'runAsNonRoot': True, 'runAsUser': 1000, 'seccompProfile': {'type': 'RuntimeDefault'}},
                    'volumes': [{'name': 'fixture', 'configMap': {'name': 'gate-server'}}],
                    'containers': [{'name': 'server', 'image': 'registry.talkschool.cn:5000/brinnatt/json-mock:v1.3.1',
                        'command': ['node', '/fixture/server.js'], 'env': [{'name': 'BACKEND', 'value': backend}],
                        'volumeMounts': [{'name': 'fixture', 'mountPath': '/fixture', 'readOnly': True}],
                        'securityContext': {'allowPrivilegeEscalation': False, 'readOnlyRootFilesystem': True, 'capabilities': {'drop': ['ALL']}},
                        'resources': {'requests': {'cpu': '50m', 'memory': '64Mi'}, 'limits': {'memory': '128Mi'}},
                        'readinessProbe': {'httpGet': {'port': 8080, 'path': '/'}, 'periodSeconds': 2}}]}}}}]
        objects.append(self.route(component)); self.apply(objects, 'backend-' + component)
        for backend in ('a', 'b'):
            self.kubectl('rollout', 'status', '-n', ns, 'deployment/gate-' + backend, '--timeout=180s')
        self.wait_route(component)
        self.wait_response(component, tls_enabled=True)

    def wait_route(self, component, name='gate-main', condition='Accepted', status='True', ns=None):
        deadline = time.monotonic() + 120
        ns = ns or NAMESPACES[component]
        while time.monotonic() < deadline:
            obj = self.get('httproute', name, ns)
            if any(c['type'] == condition and c['status'] == status and c.get('observedGeneration') == obj['metadata']['generation']
                   for p in obj.get('status', {}).get('parents', []) for c in p.get('conditions', [])):
                return
            time.sleep(2)
        raise ValueError('route status did not converge: ' + name + '/' + condition + '=' + status)

    def request(self, component, path='/', tls_enabled=False, *, host='gateway.test', headers=None):
        c = self.product.configuration(self.config(), component)
        args = ['curl', '--noproxy', '*', '--silent', '--show-error', '--connect-timeout', '5', '--max-time', '10', '-w', '\n%{http_code}']
        if tls_enabled:
            port = c['https_node_port']
            args += ['--cacert', str(self.ca), '--resolve', f'{host}:{port}:{WORKERS["worker-01"]}', f'https://{host}:{port}' + path]
        else:
            args += ['-H', 'Host: ' + host, f'http://{WORKERS["worker-01"]}:{c["http_node_port"]}' + path]
        for key, value in (headers or {}).items(): args += ['-H', key + ': ' + value]
        out = run(args).stdout; body, code = out.rsplit('\n', 1)
        return int(code), body

    def assert_backend(self, component, path='/', expected='a', tls_enabled=False):
        code, body = self.request(component, path, tls_enabled)
        if code != 200 or json.loads(body)['backend'] != expected:
            raise ValueError('gateway returned wrong status/backend: ' + str(code) + '/' + body[:200])

    def wait_response(self, component, path='/', *, codes=(200,), expected='a', returned=None,
                      header=None, tls_enabled=False):
        # Route status is published before every proxy has applied the configuration.
        # Use only at declaration handoffs, never inside fault or stability probes.
        start = time.monotonic(); deadline = start + 60; attempts = 0; consecutive = 0
        last = 'no response'
        while time.monotonic() < deadline:
            attempts += 1
            try:
                code, body = self.request(component, path, tls_enabled)
                last = str(code) + '/' + body[:200]
                matches = code in codes
                if matches and code == 200:
                    try:
                        data = json.loads(body)
                    except json.JSONDecodeError:
                        matches = False
                    else:
                        matches = (isinstance(data, dict) and data.get('backend') == expected and
                                   (returned is None or data.get('path') == returned) and
                                   (header is None or data.get('header') == header))
            except RuntimeError as exc:
                matches = False; last = str(exc)
            consecutive = consecutive + 1 if matches else 0
            if consecutive == 3:
                print(f'GATEWAY_RESPONSE_CONVERGED component={component} path={path} attempts={attempts} '
                      f'elapsed_s={time.monotonic()-start:.2f}', flush=True)
                return
            time.sleep(.5)
        raise ValueError('gateway response did not converge: ' + component + ' ' + path + ' last=' + last)

    def baseline(self):
        for component in COMPONENTS:
            self.product_cli(component); self.fixture(component); self.assert_backend(component, tls_enabled=True)

    def install(self):
        for component in COMPONENTS:
            self.product_cli(component); self.fixture(component)
            ns = NAMESPACES[component]
            pods = self.get('pods', ns=ns)['items']
            groups = {}
            for pod in pods:
                if pod['metadata'].get('labels', {}).get('gateway-backend'): continue
                if pod.get('status', {}).get('phase') == 'Succeeded': continue
                kind = pod['metadata']['labels'].get('app.kubernetes.io/name', 'envoy')
                groups.setdefault(kind, []).append(pod)
            if not groups or any(len(rows) < 2 or len({p['spec']['nodeName'] for p in rows}) < 2 or
                not all(any(c['type'] == 'Ready' and c['status'] == 'True' for c in p['status'].get('conditions', [])) for p in rows)
                for rows in groups.values()):
                raise ValueError('controller/data plane did not achieve two Ready failure domains')
            self.assert_backend(component); self.assert_backend(component, tls_enabled=True)

    def routing(self):
        for component in COMPONENTS:
            ns = NAMESPACES[component]
            tests = [
                ('/exact', [{'matches': [{'path': {'type': 'Exact', 'value': '/exact'}}], 'backendRefs': [{'name': 'gate-b', 'port': 8080}]}], 'b', '/exact'),
                ('/prefix/item', [{'matches': [{'path': {'type': 'PathPrefix', 'value': '/prefix'}}],
                    'filters': [{'type': 'URLRewrite', 'urlRewrite': {'path': {'type': 'ReplacePrefixMatch', 'replacePrefixMatch': '/new'}}},
                                {'type': 'RequestHeaderModifier', 'requestHeaderModifier': {'set': [{'name': 'X-Gateway-Test', 'value': 'rewritten'}]}}],
                    'backendRefs': [{'name': 'gate-a', 'port': 8080}]}], 'a', '/new/item')]
            for path, rules, backend, returned in tests:
                self.apply([self.route(component, rules=rules)]); self.wait_route(component)
                self.wait_response(component, path, expected=backend, returned=returned,
                                   header='rewritten' if '/prefix/' in path else None)
                excluded = '/exact-child' if path == '/exact' else '/prefix-other'
                if self.request(component, excluded)[0] == 200: raise ValueError('path boundary incorrectly matched')
            self.apply([self.route(component, rules=[{'backendRefs': [{'name': 'gate-a', 'port': 8080, 'weight': 70}, {'name': 'gate-b', 'port': 8080, 'weight': 30}]}])])
            self.wait_route(component); self.wait_response(component)
            observed = [json.loads(self.request(component)[1])['backend'] for _ in range(100)]
            if set(observed) != {'a', 'b'}: raise ValueError('weighted backends did not both receive traffic')
            self.apply([self.route(component, rules=[{'filters': [{'type': 'RequestRedirect', 'requestRedirect': {'scheme': 'https', 'statusCode': 301}}]}])])
            self.wait_route(component)
            self.wait_response(component, codes=(301,))
            self.apply([self.route(component, rules=[{'backendRefs': [{'name': 'absent-service', 'port': 8080}]}])])
            self.wait_route(component, condition='ResolvedRefs', status='False')
            self.wait_response(component, codes=(500, 503))
            self.apply([self.route(component)]); self.wait_route(component); self.wait_response(component)
            if self.request(component, host='unmatched.test')[0] == 200: raise ValueError('unmatched Host received business response')

    def tls(self):
        for component in COMPONENTS:
            c = self.product.configuration(self.config(), component); self.assert_backend(component, tls_enabled=True)
            for context, host in ((ssl.create_default_context(), 'gateway.test'), (ssl.create_default_context(cafile=str(self.ca)), 'wrong.test')):
                try:
                    with context.wrap_socket(socket.create_connection((WORKERS['worker-01'], c['https_node_port']), 10), server_hostname=host): pass
                except ssl.SSLCertVerificationError: pass
                else: raise ValueError('invalid TLS trust/hostname unexpectedly accepted')
            old = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            old.load_verify_locations(cafile=str(self.ca)); old.set_ciphers('ALL:@SECLEVEL=0')
            old.minimum_version = ssl.TLSVersion.TLSv1_1; old.maximum_version = ssl.TLSVersion.TLSv1_1
            try:
                with old.wrap_socket(socket.create_connection((WORKERS['worker-01'], c['https_node_port']), 10), server_hostname='gateway.test'): pass
            except ssl.SSLError as exc:
                if exc.reason not in ('TLSV1_ALERT_PROTOCOL_VERSION', 'SSLV3_ALERT_HANDSHAKE_FAILURE'):
                    raise ValueError('old-TLS probe failed before a server rejection: ' + str(exc)) from exc
            else: raise ValueError('obsolete TLS 1.1 unexpectedly accepted')
        self.certificates(rotate=True)
        deadline = time.monotonic() + 120
        for component in COMPONENTS:
            c = self.product.configuration(self.config(), component)
            expected = ssl.PEM_cert_to_DER_cert((STATE / 'certificates' / (component + '.crt')).read_text())
            context = ssl.create_default_context(cafile=str(self.ca))
            while time.monotonic() < deadline:
                with context.wrap_socket(socket.create_connection((WORKERS['worker-01'], c['https_node_port']), 10), server_hostname='gateway.test') as conn:
                    if conn.getpeercert(binary_form=True) == expected: break
                time.sleep(2)
            else: raise ValueError('new certificate not observed after Secret rotation')
            self.assert_backend(component, tls_enabled=True)

    def protocols(self):
        for component in COMPONENTS:
            ns = NAMESPACES[component]; c = self.product.configuration(self.config(), component)
            self.delete('grpcroute', 'gate-grpc', ns)
            pod = self.get('pods', ns=ns)['items']
            pod = next(p['metadata']['name'] for p in pod if p['metadata'].get('labels', {}).get('gateway-backend') == 'a')
            for mode, args, marker in [('ws', [WORKERS['worker-01'], str(c['http_node_port'])], 'WEBSOCKET'),
                                      ('grpc', [f'https://{WORKERS["worker-01"]}:{c["https_node_port"]}', '/fixture/ca.crt'], 'GRPC')]:
                if mode == 'grpc':
                    # HTTPRoute/GRPCRoute hostnames must not intersect on one listener.
                    self.delete('httproute', 'gate-main', ns)
                    self.apply([{'apiVersion': 'gateway.networking.k8s.io/v1', 'kind': 'GRPCRoute',
                        'metadata': {'name': 'gate-grpc', 'namespace': ns, 'labels': {LABEL: self.owner['token']}},
                        'spec': {'parentRefs': [{'name': 'kubeauto', 'sectionName': 'https'}], 'hostnames': ['gateway.test'],
                                 'rules': [{'matches': [{'method': {'service': 'echo.Echo', 'method': 'Ping'}}],
                                            'backendRefs': [{'name': 'gate-a', 'port': 8081}]}]}}])
                    deadline = time.monotonic() + 90
                    while time.monotonic() < deadline:
                        route = self.get('grpcroute', 'gate-grpc', ns)
                        conditions = [condition for parent in route.get('status', {}).get('parents', [])
                                      for condition in parent.get('conditions', [])
                                      if condition.get('observedGeneration') == route['metadata']['generation']]
                        denied = next((c for c in conditions if c['status'] == 'False'), None)
                        if denied:
                            raise ValueError('GRPCRoute rejected: ' + json.dumps(denied))
                        if all(any(c['type'] == kind and c['status'] == 'True' for c in conditions)
                               for kind in ('Accepted', 'ResolvedRefs')): break
                        time.sleep(2)
                    else: raise ValueError('GRPCRoute current conditions did not converge')
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline:
                    result = self.kubectl('exec', '-n', ns, pod, '--', 'node', '/fixture/server.js', mode, *args, check=False)
                    (self.output / (component + '-' + mode + '-probe.log')).write_text(
                        'rc=' + str(result.returncode) + '\n' + result.stdout + result.stderr)
                    if result.returncode == 0 and 'GATEWAY_' + marker + '_ROUNDTRIP_PASS' in result.stdout:
                        print(f'GATEWAY_{marker}_ROUNDTRIP_PASS component={component}', flush=True)
                        break
                    time.sleep(2)
                else: raise ValueError('protocol round trip failed: ' + mode)
            self.delete('grpcroute', 'gate-grpc', ns)
            self.apply([self.route(component)]); self.wait_route(component); self.wait_response(component, tls_enabled=True)

    def ha(self):
        for component in COMPONENTS:
            ns = NAMESPACES[component]
            deployments = [d for d in self.get('deployments', ns=ns)['items'] if not d['metadata']['name'].startswith('gate-')]
            for deployment in deployments:
                selector = ','.join(k + '=' + v for k, v in deployment['spec']['selector']['matchLabels'].items())
                pods = json.loads(self.kubectl('get', 'pods', '-n', ns, '-l', selector, '-o', 'json').stdout)['items']
                self.kubectl('delete', 'pod', pods[0]['metadata']['name'], '-n', ns, '--wait=false')
                errors = 0; start = time.monotonic()
                for _ in range(20):
                    try: self.assert_backend(component, tls_enabled=True)
                    except (RuntimeError, ValueError): errors += 1
                    time.sleep(.25)
                self.kubectl('rollout', 'status', 'deployment/' + deployment['metadata']['name'], '-n', ns, '--timeout=180s')
                self.assert_backend(component, tls_enabled=True)
                print(json.dumps({'fault': 'delete-one-owned-pod', 'component': component,
                    'deployment': deployment['metadata']['name'], 'probe_errors': errors, 'recovery_s': time.monotonic()-start}), flush=True)
                if errors > 1:
                    raise ValueError('single-Pod fault exceeded one failed request in twenty probes')
                self.kubectl('rollout', 'restart', 'deployment/' + deployment['metadata']['name'], '-n', ns)
                self.kubectl('rollout', 'status', 'deployment/' + deployment['metadata']['name'], '-n', ns, '--timeout=180s')
                self.assert_backend(component, tls_enabled=True)

    def lifecycle(self):
        for component in COMPONENTS:
            ns = NAMESPACES[component]
            before = {p['metadata']['uid'] for p in self.get('pods', ns=ns)['items'] if p['status']['phase'] == 'Running'}
            self.product_cli(component)
            after = {p['metadata']['uid'] for p in self.get('pods', ns=ns)['items'] if p['status']['phase'] == 'Running'}
            if before != after: raise ValueError('idempotent product execution restarted healthy Pods')
            for replicas in (3, 2):
                self.update(component, replicas=replicas); self.product_cli(component); self.assert_backend(component, tls_enabled=True)
            for policy in ('Local', 'Cluster'):
                self.update(component, external_traffic_policy=policy); self.product_cli(component)
                self.assert_backend(component, tls_enabled=True)
            backup = self.get('httproute', 'gate-main', ns)
            clean = {k: backup[k] for k in ('apiVersion', 'kind', 'spec')}
            clean['metadata'] = {k: backup['metadata'][k] for k in ('name', 'namespace', 'labels')}
            path = self.output / (component + '-declaration-backup.yaml'); path.write_text(yaml.safe_dump(clean))
            self.delete('httproute', 'gate-main', ns); self.apply([clean]); self.wait_route(component); self.wait_response(component)
            self.update(component, install='no', uninstall='yes'); self.product_cli(component, refusal=True)
            self.update(component, install='yes', uninstall='no')

    def observability(self):
        for component in COMPONENTS:
            ns = NAMESPACES[component]
            path = '/observability-' + self.run_id
            for _ in range(3): self.assert_backend(component, path, tls_enabled=True)
            services = self.get('services', ns=ns)['items']
            service = next(s for s in services if 'metrics' in s['metadata']['name'] or s['metadata']['name'] == 'envoy-gateway')
            port = next(p['port'] for p in service['spec']['ports'] if p['name'] == 'metrics')
            metrics = self.kubectl('get', '--raw', f'/api/v1/namespaces/{ns}/services/http:{service["metadata"]["name"]}:{port}/proxy/metrics').stdout
            (self.output / (component + '-metrics.txt')).write_text(metrics)
            if not any(x in metrics for x in ('envoy_gateway_', 'traefik_', 'controller_runtime_')):
                raise ValueError('controller metrics not readable')
            # Envoy file access logs are flushed asynchronously; HTTP completion
            # does not promise immediate visibility through the kubelet log API.
            deadline = time.monotonic() + 30
            while True:
                logs = []
                for pod in self.get('pods', ns=ns)['items']:
                    if pod['status']['phase'] == 'Running' and not pod['metadata'].get('labels', {}).get('gateway-backend'):
                        logs.append(self.kubectl('logs', '-n', ns, pod['metadata']['name'], '--all-containers', '--tail=200').stdout)
                text = '\n'.join(logs)
                (self.output / (component + '-access-logs.txt')).write_text(text)
                matched = False
                for line in text.splitlines():
                    try:
                        entry = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(entry, dict): continue
                    path_key, code_key = ('x-envoy-origin-path', 'response_code') if component == 'envoy-gateway' else ('RequestPath', 'DownstreamStatus')
                    if entry.get(path_key) == path and entry.get(code_key) == 200:
                        matched = True
                        break
                if matched:
                    print(f'GATEWAY_OBSERVABILITY_COMPONENT_PASS component={component} path={path}', flush=True)
                    break
                if time.monotonic() >= deadline:
                    raise ValueError('actual successful request missing from access logs: ' + component + ' ' + path)
                time.sleep(1)

    def load(self):
        def exercise(component):
            c = self.product.configuration(self.config(), component); durations = []; errors = []
            def running():
                return {p['metadata']['uid']: [s.get('restartCount', 0) for s in p['status'].get('containerStatuses', [])]
                        for p in self.get('pods', ns=NAMESPACES[component])['items'] if p['status']['phase'] == 'Running'}
            before = running()
            deadline = time.monotonic() + 600; start = time.monotonic()
            context = ssl.create_default_context(cafile=str(self.ca))
            def worker():
                connection = NodeHTTPS(WORKERS['worker-01'], c['https_node_port'], context)
                while time.monotonic() < deadline:
                    tick = time.monotonic()
                    try:
                        connection.request('GET', '/load', headers={'Host': 'gateway.test'})
                        response = connection.getresponse(); body = response.read()
                        if response.status != 200 or json.loads(body)['backend'] != 'a': raise ValueError('wrong business response')
                        durations.append((time.monotonic()-tick)*1000)
                    except Exception as exc:
                        errors.append(type(exc).__name__); connection.close()
                        connection = NodeHTTPS(WORKERS['worker-01'], c['https_node_port'], context)
                    time.sleep(max(0, .16-(time.monotonic()-tick)))
                connection.close()
            with ThreadPoolExecutor(max_workers=4) as pool: list(pool.map(lambda _: worker(), range(4)))
            durations.sort()
            report = {'component': component, 'seconds': time.monotonic()-start, 'concurrency': 4, 'max_rps': 25,
                      'success': len(durations), 'errors': errors, 'p50_ms': durations[len(durations)//2] if durations else None,
                      'p95_ms': durations[int(len(durations)*.95)] if durations else None,
                      'p99_ms': durations[int(len(durations)*.99)] if durations else None,
                      'transport': 'HTTPS with CA and hostname validation, persistent connections'}
            (self.output / (component + '-load.json')).write_text(json.dumps(report, indent=2)); print(json.dumps(report), flush=True)
            if errors or len(durations) < 1000 or running() != before: raise ValueError('bounded HTTPS stability/restart gate failed')
        with ThreadPoolExecutor(max_workers=2) as pool: list(pool.map(exercise, COMPONENTS))

    def isolation(self):
        # A route in the other owned namespace must not attach to a Same-only listener.
        for component in COMPONENTS:
            other = 'traefik' if component == 'envoy-gateway' else 'envoy-gateway'
            ns = NAMESPACES[other]
            route = self.route(component, name='gate-denied', ns=ns, parent_ns=NAMESPACES[component])
            self.apply([route]); self.wait_route(component, 'gate-denied', status='False', ns=ns)
            self.delete('httproute', 'gate-denied', ns)
            self.assert_backend(other, tls_enabled=True)
            reference = self.route(component, rules=[{'backendRefs': [{'name': 'gate-b', 'namespace': ns, 'port': 8080}]}])
            self.apply([reference]); self.wait_route(component, condition='ResolvedRefs', status='False')
            self.wait_response(component, codes=(500, 503))
            grant = {'apiVersion': 'gateway.networking.k8s.io/v1beta1', 'kind': 'ReferenceGrant',
                     'metadata': {'name': 'gate-grant', 'namespace': ns, 'labels': {LABEL: self.owner['token']}},
                     'spec': {'from': [{'group': 'gateway.networking.k8s.io', 'kind': 'HTTPRoute', 'namespace': NAMESPACES[component]}],
                              'to': [{'group': '', 'kind': 'Service', 'name': 'gate-b'}]}}
            self.apply([grant]); self.wait_route(component, condition='ResolvedRefs'); self.wait_response(component, expected='b')
            self.apply([self.route(component)]); self.wait_route(component); self.wait_response(component)
            self.delete('referencegrant', 'gate-grant', ns)
            if component == 'traefik':
                denied = self.route(component, rules=[{'backendRefs': [
                    {'name': 'api@internal', 'group': 'traefik.io', 'kind': 'TraefikService'}]}])
                self.apply([denied]); self.wait_route(component, condition='ResolvedRefs', status='False')
                rejected = self.get('httproute', 'gate-main', NAMESPACES[component])
                if not any(c['type'] == 'ResolvedRefs' and c['status'] == 'False' and
                           c.get('observedGeneration') == rejected['metadata']['generation'] and
                           c.get('reason') == 'RefNotPermitted' and 'crossProviderNamespaces' in c.get('message', '')
                           for p in rejected.get('status', {}).get('parents', [])
                           if p.get('controllerName') == 'traefik.io/gateway-controller'
                           for c in p.get('conditions', [])):
                    raise ValueError('cross-provider rejection lacks the current permission-denial reason')
                # Fixed Traefik drops this router, rather than creating a 500 backend.
                self.wait_response(component, codes=(404,))
                self.apply([self.route(component)]); self.wait_route(component); self.wait_response(component)

    def coexistence(self):
        initial = {x['metadata']['name']: x['metadata']['uid'] for x in self.get('crds')['items'] if x['spec']['group'] == 'gateway.networking.k8s.io'}
        for component in COMPONENTS:
            other = 'traefik' if component == 'envoy-gateway' else 'envoy-gateway'
            self.delete('httproute', 'gate-main', NAMESPACES[component])
            self.update(component, install='no', uninstall='yes'); self.product_cli(component)
            self.assert_backend(other, tls_enabled=True)
            current = {x['metadata']['name']: x['metadata']['uid'] for x in self.get('crds')['items'] if x['spec']['group'] == 'gateway.networking.k8s.io'}
            if current != initial: raise ValueError('controller uninstall changed shared CRD identities')
            self.update(component, install='yes', uninstall='no'); self.product_cli(component); self.fixture(component)

    def clean_verify(self):
        # A focused gate retains the owned healthy baseline; faults and temporary rules must be gone.
        for component in COMPONENTS:
            self.update(component, install='yes', uninstall='no', replicas=2)
            self.product_cli(component); self.apply([self.route(component)]); self.wait_route(component)
            self.wait_response(component, tls_enabled=True)
            ns = NAMESPACES[component]
            for kind, name in [('httproute', 'gate-denied'), ('grpcroute', 'gate-grpc'), ('referencegrant', 'gate-grant')]:
                self.delete(kind, name, ns)
        print('LAB_CLEAN_VERIFY_PASS scope=gateway-owned-healthy-baseline', flush=True)

    def cleanup(self):
        for component in COMPONENTS:
            ns = NAMESPACES[component]
            current = self.get('namespace', ns, missing=True)
            if current is None:
                continue
            if self.owner['namespaces'].get(ns) != current['metadata']['uid']:
                raise ValueError('namespace UID changed; cleanup refused: ' + ns)
            for kind in ('httproutes', 'grpcroutes', 'referencegrants'):
                if not self.get('crd', kind + '.gateway.networking.k8s.io', missing=True):
                    continue
                for obj in self.get(kind, ns=ns)['items']:
                    if obj['metadata'].get('labels', {}).get(LABEL) == self.owner['token']:
                        self.delete(kind, obj['metadata']['name'], ns)
            self.update(component, install='no', uninstall='yes'); self.product_cli(component)
            self.delete('namespace', ns)
            if self.get('namespace', ns, missing=True): raise ValueError('owned namespace remains after cleanup')
        for name, previous in self.owner['node_labels'].items():
            node = self.get('node', name)
            if node['metadata'].get('labels', {}).get(LABEL) == previous:
                continue
            if node['metadata'].get('labels', {}).get(LABEL) != self.owner['token']:
                raise ValueError('node fixture label ownership changed; refusing overwrite')
            self.kubectl('label', 'node', name, LABEL + ('-' if previous is None else '=' + previous), '--overwrite')
        # Preflight every deletion before removing any shared API, including admission policies.
        pending = []
        for identity, uid in self.owner['created_shared'].items():
            kind, name = identity.split('/', 1)
            current = self.get(kind, name, missing=True)
            if current is None:
                continue
            if current['metadata']['uid'] != uid:
                raise ValueError('shared API UID changed; cleanup refused: ' + identity)
            if kind == 'CustomResourceDefinition':
                objects = json.loads(self.kubectl('get', name, '-A', '-o', 'json').stdout)['items']
                if objects: raise ValueError('foreign custom resources prevent lab CRD cleanup: ' + name)
            pending.append((kind, name, uid))
        for kind, name, uid in reversed(pending):
            # kubectl v1.36.6 RawDelete accepts a DeleteOptions body with UID preconditions.
            groups = {'CustomResourceDefinition': ('apiextensions.k8s.io', 'customresourcedefinitions'),
                      'ValidatingAdmissionPolicy': ('admissionregistration.k8s.io', 'validatingadmissionpolicies'),
                      'ValidatingAdmissionPolicyBinding': ('admissionregistration.k8s.io', 'validatingadmissionpolicybindings')}
            group, plural = groups[kind]
            options = self.output / 'delete-options.json'
            options.write_text(json.dumps({'apiVersion': 'v1', 'kind': 'DeleteOptions', 'preconditions': {'uid': uid}}))
            self.kubectl('delete', '--raw=/apis/' + group + '/v1/' + plural + '/' + name, '-f', options)
            if self.get(kind, name, missing=True):
                self.kubectl('wait', '--for=delete', kind + '/' + name, '--timeout=180s')
        for identity, uid in self.owner['initial_shared'].items():
            kind, name = identity.split('/', 1)
            current = self.get(kind, name, missing=True)
            if current is None or current['metadata']['uid'] != uid:
                raise ValueError('preexisting shared API identity changed: ' + identity)
        self.journal_path.unlink()
        print('LAB_CLEAN_VERIFY_PASS scope=gateway-restored-initial-boundary', flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('module', choices=(*LIVE_MODULES, 'full', 'cleanup'))
    p.add_argument('--root', type=Path, required=True)
    p.add_argument('--run-id', required=True)
    args = p.parse_args()
    if not args.root.is_relative_to('/var/tmp/kubeauto-gateway/runs') or not args.run_id.replace('-', '').isalnum():
        raise ValueError('foreign runner root/run identity')
    lab = Lab(args.root, args.run_id)
    try:
        lab.acquire()
        if args.module == 'cleanup':
            if lab.prepare(cleanup_only=True):
                lab.cleanup()
        elif args.module == 'full':
            # Final clean setup is limited to these addon objects, on the existing accepted K8s baseline.
            if lab.prepare(cleanup_only=True):
                lab.cleanup()
            lab.prepare()
            for index, module in enumerate(LIVE_MODULES, 1):
                print(f'GATEWAY_FINAL_PROGRESS {index}/{len(LIVE_MODULES)} module={module}', flush=True)
                getattr(lab, module)(); lab.clean_verify()
            lab.cleanup()
        else:
            lab.prepare()
            if args.module != 'install': lab.baseline()
            getattr(lab, args.module)(); lab.clean_verify()
        print('GATEWAY_' + args.module.upper() + '_PASS', flush=True)
    except Exception:
        # Preserve failed-module state for scoped diagnosis/recovery; no blanket cluster wipe.
        if hasattr(lab, 'owner'):
            try:
                (lab.output / 'failure-objects.json').write_text(lab.kubectl('get', 'pods', '-A', '-o', 'json').stdout)
                (lab.output / 'failure-events.txt').write_text(lab.kubectl('get', 'events', '-A', '--sort-by=.lastTimestamp').stdout)
            except Exception: pass
        raise
    finally:
        lab.release()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('GATEWAY_FAILED: ' + str(exc), file=sys.stderr)
        sys.exit(1)
