"""Four bounded production-use supplements; original Harbor GA stays immutable.

Run on the developer controller. SSH is transport, never a test result. All
credentials and raw evidence stay in the external, owner-private run directory.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import tarfile
import time
import urllib.parse

import yaml

ROOT = Path(os.environ.get('HARBOR_PRODUCTION_SOURCE_ROOT', Path(__file__).resolve().parents[2])).resolve()
MATRIX = ROOT / 'upgrade/v1.36.6/harbor-production-practice.yaml'
SERVER, CONTROL, NODE, ARM = '192.168.122.217', '192.168.122.243', '192.168.122.210', '192.168.37.101'
SUPPLY = '192.168.122.2'
HOSTS = (SERVER, CONTROL, NODE, ARM, SUPPLY)
DOMAIN = 'harbor-practice.kubeauto.invalid'
PORT = 28443
AUTHORITY = DOMAIN + ':' + str(PORT)
REMOTE = '/var/tmp/kubeauto-harbor-production'
BASE_IMAGE = 'hub.talkedu.cn/kubeauto/busybox:1.37'
PACKAGE = 'harbor-offline-installer-v2.16.0.tgz'
PACKAGE_SHA = '643c137d8e829c857ef0ba45c46b5d6d8553077340bbd4929ded7e92808e77ff'
SSH = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=25', '-o', 'ServerAliveInterval=15',
       '-o', 'ServerAliveCountMax=3']
MARKERS = {'kubernetes': 'HARBOR_PRODUCTION_KUBERNETES_PASS',
           'multiarch': 'HARBOR_PRODUCTION_MULTIARCH_PASS', 'identity': 'HARBOR_PRODUCTION_IDENTITY_PASS',
           'governance': 'HARBOR_PRODUCTION_GOVERNANCE_PASS', 'cleanup': 'LAB_CLEAN_VERIFY_PASS'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda: f.read(1024 * 1024), b''):
            h.update(b)
    return h.hexdigest()


def ssh(host):
    require(host in HOSTS, 'foreign SSH host')
    # The VPN peer is 172.18.0.2, overlapping Docker's default bridge pool.
    # Use the verified same-LAN control as transport, preserving the instance.
    return SSH + (['-J', 'root@' + SUPPLY] if host == SERVER else [])


def save(path, value):
    path = Path(path)
    data = json.dumps(value, ensure_ascii=False, indent=2).encode() + b'\n'
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        name = f.name
    os.replace(name, path)


def plan(run_id):
    require(re.fullmatch(r'hpp-[a-z0-9-]{1,32}', run_id), 'fixed run identity required')
    matrix = yaml.safe_load(MATRIX.read_text())
    require([r['id'] for r in matrix['cases']] == ['HPP-01', 'HPP-02', 'HPP-03', 'HPP-04'], 'scope drift')
    require(matrix['resources']['harbor'] == SERVER and matrix['resources']['arm_client'] == ARM,
            'host boundary drift')
    token = hashlib.sha256(run_id.encode()).hexdigest()[:10]
    return {'run_id': run_id, 'namespace': 'harbor-' + token, 'project': 'hpp-' + token,
            'hosts': list(HOSTS), 'matrix_sha256': digest(MATRIX),
            'product_entry': ['new', 'setup 11 --start-at-task Validate the path consumed by the official Harbor prepare script'],
            'external_publication': [], 'preserved': ['Kubernetes', 'Longhorn', 'original evidence', 'ARM runtime cache']}


def retention_tasks_valid(tasks):
    # v2.16 returns a repository name relative to the policy's project scope.
    return (len(tasks) == 1 and tasks[0]['repository'] == 'lifecycle' and
            tasks[0]['retained'] == 1 and tasks[0]['total'] == 2 and tasks[0]['status'] == 'Success')


def project_is_cached(images, project):
    prefix = AUTHORITY+'/'+project+'/'
    return any(ref.startswith(prefix) for image in images
               for ref in image.get('repoTags',[])+image.get('repoDigests',[]))


def immutable_rule_matches(actual, expected):
    # Optional false is omitted by Harbor's JSON serializer.
    return all(actual.get(key, False if key == 'disabled' else None) == value
               for key, value in expected.items())


class Practice:
    def __init__(self, run_id, directory, *, scope_plan=None, registry_server=SERVER):
        require(registry_server in (SERVER, ARM), 'unapproved registry host')
        self.server = registry_server
        self.plan = plan(run_id) if scope_plan is None else scope_plan
        require(self.plan['run_id'] == run_id, 'foreign scope plan')
        self.directory = Path(directory).resolve()
        require(not self.directory.is_relative_to(ROOT), 'raw evidence must remain outside checkout')
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(not self.directory.is_symlink() and self.directory.stat().st_uid == os.getuid()
                and self.directory.stat().st_mode & 0o777 == 0o700, 'private evidence directory required')
        self.state = self.directory / 'state.json'
        self.data = json.loads(self.state.read_text()) if self.state.exists() else {'plan': self.plan}
        require(self.data['plan']['run_id'] == run_id, 'foreign run state')
        self.project, self.ns = self.plan['project'], self.plan['namespace']
        self.prefix = REMOTE + '/' + run_id
        self.data_prefix = self.prefix

    def record(self):
        save(self.state, self.data)

    def command(self, argv, *, data=None, timeout=900, log=None, check=True, env=None):
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            with subprocess.Popen(argv, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
                                  stdout=output, stderr=errors, env=env) as p:
                if data is not None:
                    p.stdin.write(data.encode() if isinstance(data, str) else data)
                    p.stdin.close()
                start = time.monotonic()
                while p.poll() is None:
                    try:
                        p.wait(timeout=20)
                    except subprocess.TimeoutExpired:
                        print('HARBOR_PRODUCTION_HEARTBEAT command=' + Path(argv[0]).name +
                              ' elapsed=' + str(int(time.monotonic() - start)), flush=True)
                        if time.monotonic() - start > timeout:
                            p.kill(); p.wait()
                            raise TimeoutError('bounded command exceeded timeout')
                output.seek(0); errors.seek(0)
                out, err = output.read(), errors.read()
            if log:
                (self.directory / log).write_bytes(out + err)
            if check and p.returncode:
                failure = 'command-failure-' + str(time.time_ns())
                (self.directory / (failure + '.stdout')).write_bytes(out)
                (self.directory / (failure + '.stderr')).write_bytes(err)
                # Do not include argv/stdin or API response bodies: secret-bearing.
                raise RuntimeError('command failed executable=' + Path(argv[0]).name +
                                   ' rc=' + str(p.returncode) + (' log=' + log if log else ' diagnostic=' + failure))
            return subprocess.CompletedProcess(argv, p.returncode, out, err)

    def remote(self, host, command, **kw):
        require(host in HOSTS, 'foreign host')
        return self.command(ssh(host) + ['root@' + host, command], **kw)

    def python(self, host, code, payload=None, **kw):
        script = 'import json\npayload=json.loads(' + repr(json.dumps(payload)) + ')\n' + code
        compile(script, '<harbor-remote>', 'exec')
        return self.remote(host, 'python3 -B -', data=script, **kw)

    def transfer(self, host, path, content, mode=0o600):
        self.python(host, '''
import os,base64
from pathlib import Path
p=Path(payload['path']);p.parent.mkdir(parents=True,exist_ok=True)
assert not p.exists() and not p.is_symlink(), 'foreign destination'
fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,payload['mode'])
with os.fdopen(fd,'wb') as f:f.write(base64.b64decode(payload['data']))
''', {'path': path, 'data': base64.b64encode(content).decode(), 'mode': mode})

    @contextmanager
    def leases(self):
        guardians = []
        try:
            locks = {SERVER: ['harbor-production'], ARM: ['harbor-arm-192.168.37.101'],
                     CONTROL: ['ceph-priority', 'ceph-compute', 'redis-core-pool'],
                     SUPPLY: ['ceph-priority', 'ceph-compute', 'redis-core-pool', 'v1366-lab']}
            for host, names in locks.items():
                command = 'set -eu\n' + ''.join(
                    f'exec {9-i}>/var/lock/kubeauto-{name}.lock\nflock -n {9-i}\n'
                    for i, name in enumerate(names)) + 'echo HARBOR_LEASE_READY\ncat >/dev/null\n'
                p = subprocess.Popen(ssh(host) + ['root@' + host, command], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                guardians.append(p)
                ready, _, _ = select.select([p.stdout], [], [], 25)
                require(ready and p.stdout.readline().strip() == 'HARBOR_LEASE_READY', 'lease unavailable: ' + host)
            yield
            require(all(p.poll() is None for p in guardians), 'lease lost')
        finally:
            for p in guardians:
                p.stdin.close()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.terminate(); p.wait(timeout=5)
                p.stdout.close(); p.stderr.close()

    @contextmanager
    def transport(self):
        """Transparent loopback forwarding; TLS still checks the registry SAN."""
        tunnels = []
        arm_fixture = False
        try:
            local = socket.socket(); local.bind(('127.0.0.1', 0)); local_port = local.getsockname()[1]; local.close()
            arguments = [('-L', f'127.0.0.1:{local_port}:127.0.0.1:{PORT}', SERVER)]
            # Keep Kubernetes on the real same-LAN registry path. Only ARM needs
            # the VPN bridge. Its original sshd forbids forwarding: never edit it.
            self.python(NODE, r'''
from pathlib import Path
p=Path(payload['prefix']);h=Path('/etc/hosts');old=(p/'hosts.appended').read_bytes()
new=old.replace(b'127.0.0.1 ',b'192.168.122.217 ',1)
assert h.read_bytes().count(old)==1
h.write_bytes(h.read_bytes().replace(old,new,1));(p/'hosts.appended').write_bytes(new)
''', {'prefix': self.prefix})
            config = ('ListenAddress 127.0.0.1\nPort 22822\nHostKey /etc/ssh/ssh_host_ed25519_key\n'
                      'AuthorizedKeysFile /root/.ssh/authorized_keys\nPermitRootLogin prohibit-password\n'
                      'PasswordAuthentication no\nKbdInteractiveAuthentication no\nUsePAM no\n'
                      'AllowUsers root\nAllowTcpForwarding remote\nPermitListen 127.0.0.1:' + str(PORT) + '\n'
                      'GatewayPorts no\nPidFile ' + self.prefix + '/forwarding.pid\nLogLevel ERROR\n')
            relay = '''import os,select,socket
s=socket.create_connection(('127.0.0.1',22822))
while True:
 ready,_,_=select.select([s,0],[],[])
 if s in ready:
  data=s.recv(65536)
  if not data:break
  os.write(1,data)
 if 0 in ready:
  data=os.read(0,65536)
  if not data:break
  s.sendall(data)
'''
            self.python(ARM, '''
from pathlib import Path
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
for name,value in payload['files'].items():
 f=p/name
 if f.exists():assert f.read_text()==value
 else:f.write_text(value);f.chmod(0o600)
''', {'prefix': self.prefix, 'run_id': self.plan['run_id'],
      'files': {'forwarding.conf': config, 'forwarding-relay.py': relay}})
            self.remote(ARM, 'sshd -t -f ' + self.prefix + '/forwarding.conf')
            self.remote(ARM, 'systemd-run --unit=kubeauto-harbor-forwarding --collect /usr/sbin/sshd -D -f ' +
                        self.prefix + '/forwarding.conf')
            arm_fixture = True
            arguments.append(('-R', f'127.0.0.1:{PORT}:127.0.0.1:{local_port}', ARM))
            for flag, forwarding, host in arguments:
                options = ssh(host)
                if host == ARM:
                    proxy = shlex.join(SSH + ['root@' + ARM, 'python3 -u ' + self.prefix + '/forwarding-relay.py'])
                    options += ['-p', '22822', '-o', 'HostKeyAlias=' + ARM, '-o', 'ProxyCommand=' + proxy]
                p = subprocess.Popen(options + ['-N', '-o', 'ExitOnForwardFailure=yes', flag, forwarding, 'root@' + host],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                tunnels.append(p)
                deadline = time.monotonic() + 15
                # Confirm the local endpoint; remote endpoint is checked by its TLS client.
                if flag == '-L':
                    while True:
                        require(p.poll() is None, 'SSH forwarding stopped')
                        try:
                            with socket.create_connection(('127.0.0.1', local_port), timeout=1): break
                        except OSError:
                            require(time.monotonic() < deadline, 'SSH forwarding did not open')
                            time.sleep(.2)
            self.local_port = local_port
            self.poll('ARM-forwarding-ready', lambda: self.remote(ARM,
                'python3 -c ' + shlex.quote('import socket; socket.create_connection(("127.0.0.1",28443),2).close()'),
                check=False).returncode, lambda value: value == 0, timeout=30)
            require(all(p.poll() is None for p in tunnels), 'SSH forwarding did not establish')
            yield
            require(all(p.poll() is None for p in tunnels), 'SSH forwarding lost')
        finally:
            for p in reversed(tunnels):
                p.terminate(); p.wait(timeout=10)
                (self.directory / ('tunnel-' + str(p.pid) + '.stderr')).write_bytes(p.stderr.read())
                p.stderr.close()
            if arm_fixture:
                self.remote(ARM, 'systemctl stop kubeauto-harbor-forwarding')

    def api(self, method, path, data=None, expected=(200,), identity=None, raw=False):
        context = ssl.create_default_context(cafile=str(self.directory / 'ca.pem'))
        conn = http.client.HTTPSConnection(DOMAIN, PORT, context=context, timeout=30)
        conn.sock = context.wrap_socket(socket.create_connection(('127.0.0.1', self.local_port), 20), server_hostname=DOMAIN)
        identity = identity or ('admin', self.data['admin'])
        headers = {'Authorization': 'Basic ' + base64.b64encode(':'.join(identity).encode()).decode(),
                   'Content-Type': 'application/json', 'X-Is-Resource-Name': 'true'}
        try:
            conn.request(method, '/api/v2.0/' + path, json.dumps(data) if data is not None else None, headers)
            r = conn.getresponse(); content = r.read()
            require(r.status in expected, f'API {method} {path.split("?")[0]} status={r.status}')
            return content.decode() if raw else (json.loads(content) if content else None)
        finally:
            conn.close()

    def docker(self, host, arguments, *, identity=None, expected=None, source=False, cold=False):
        payload = {'arguments': arguments, 'identity': identity, 'authority': AUTHORITY,
                   'source_auth': self.data.get('source_auth') if source else None,
                   'directory': self.prefix, 'global_args': ['--host', 'unix://' + self.prefix + '/cold.sock'] if cold else []}
        result = self.python(host, '''
import os,subprocess,tempfile,base64
with tempfile.TemporaryDirectory(prefix='client-',dir=payload['directory']) as d:
 auth={}
 if payload['identity']:auth[payload['authority']]={'auth':base64.b64encode(':'.join(payload['identity']).encode()).decode()}
 if payload['source_auth']:auth['hub.talkedu.cn']={'auth':payload['source_auth']}
 with open(d+'/config.json','w') as f:json.dump({'auths':auth},f)
 os.chmod(d+'/config.json',0o600)
 steps=payload['arguments'] if isinstance(payload['arguments'][0],list) else [payload['arguments']]
 out=b'';err=b''
 for args in steps:
  p=subprocess.run(['docker',*payload['global_args'],*args],capture_output=True,env=dict(os.environ,DOCKER_CONFIG=d),timeout=480)
  out+=p.stdout;err+=p.stderr
  if p.returncode:break
 print(json.dumps({'rc':p.returncode,'out':out.decode(errors='replace'),'err':err.decode(errors='replace')}))
''', payload, timeout=550)
        value = json.loads(result.stdout)
        # Docker progress does not contain secrets; login is never used here.
        if expected is None:
            if value['rc']:
                name = 'docker-failure-' + str(time.time_ns()) + '.json'
                save(self.directory / name, value)
                raise RuntimeError('Docker ' + str(arguments[0]) + ' failed; ' + name)
        else:
            require(value['rc'] != 0 and re.search(expected, value['out'] + value['err'], re.I),
                    'negative Docker operation did not prove ' + expected)
        return value

    def kubectl(self, *args, data=None, check=True):
        command = shlex.join(['kubectl', '--request-timeout=30s', '-n', self.ns, *args])
        return self.remote(CONTROL, command, data=data, check=check)

    def complete(self, stage, result):
        result.update(run_id=self.plan['run_id'], stage=stage, marker=MARKERS.get(stage, stage),
                      runner_sha256=digest(__file__), ended=time.time(),
                      receipt_prefix=os.environ.get('HARBOR_PRODUCTION_RECEIPT_PREFIX'))
        save(self.directory / (stage + '.json'), result)
        self.data.setdefault('completed', {})[stage] = digest(self.directory / (stage + '.json'))
        self.record()
        print(MARKERS.get(stage, stage.upper() + '_PASS'), flush=True)

    def inventory(self):
        records = {}
        for host in (SERVER, ARM, CONTROL, NODE):
            r = self.remote(host, 'hostname; uname -m; cat /etc/machine-id; '
                            'systemctl is-active docker containerd kubelet || true; df -B1 /; '
                            'ss -ltn; docker ps --format "{{.ID}} {{.Names}} {{.Image}}" 2>/dev/null || true')
            records[host] = r.stdout.decode()
        nodes = json.loads(self.remote(CONTROL, 'kubectl get nodes -o json').stdout)
        target = next(n for n in nodes['items'] if n['status']['addresses'][0]['address'] == NODE or
                      any(a['address'] == NODE for a in n['status']['addresses']))
        require(target['status']['nodeInfo']['kubeletVersion'] == 'v1.36.6', 'unexpected Kubernetes')
        require(any(c['type'] == 'Ready' and c['status'] == 'True' for c in target['status']['conditions']), 'node not Ready')
        require('aarch64' in records[ARM] and 'x86_64' in records[SERVER], 'native CPU boundary')
        self.data['node'] = target['metadata']['name']
        self.complete('inventory', {'hosts': records, 'kubernetes_node': target})

    def host_fixture(self, host):
        """Create one owned path and append a uniquely tagged hosts entry."""
        self.python(host, r'''
from pathlib import Path
import os
p=Path(payload['prefix']);assert not p.exists() and not p.is_symlink()
p.mkdir(parents=True,mode=0o700)
(p/'certs').mkdir(mode=0o700)
(p/'owner').write_text(payload['run_id'])
h=Path('/etc/hosts');old=h.read_bytes();assert payload['domain'].encode() not in old
(p/'hosts.original').write_bytes(old)
line=('\n127.0.0.1 '+payload['domain']+' # '+payload['run_id']+'\n').encode()
(p/'hosts.appended').write_bytes(line);h.write_bytes(old+line)
''', {'prefix': self.prefix, 'run_id': self.plan['run_id'], 'domain': DOMAIN})

    def cli(self, *arguments, log):
        if arguments[0] == 'setup':
            base = self.prefix + '/product'
            environment = {'KUBEAUTO_BASE_PATH': base, 'KUBEAUTO_LOG_DIR': self.prefix + '/product-logs',
                           'PYTHONDONTWRITEBYTECODE': '1', 'PATH': '/usr/local/bin:/usr/bin:/bin'}
            command = ['env', *(k + '=' + v for k, v in environment.items()),
                       '/usr/local/kubeauto/.venv/bin/python', '-B', base + '/kubecli.py', *arguments]
            return self.remote(SUPPLY, shlex.join(command), log=log)
        environment = dict(os.environ, KUBEAUTO_BASE_PATH=str(self.directory / 'product'),
                           KUBEAUTO_LOG_DIR=str(self.directory / 'product-logs'),
                           KUBEAUTO_ASSUME_YES='1', PYTHONDONTWRITEBYTECODE='1',
                           PATH=str(ROOT / '.venv/bin') + ':' + os.environ['PATH'])
        return self.command([sys.executable, '-B', str(ROOT / 'kubecli.py'), *arguments], env=environment, log=log)

    def prepare(self):
        require('inventory' in self.data.get('completed', {}), 'inventory prerequisite')
        require(not self.data.get('prepared'), 'already prepared')
        if self.data.get('fixture_hosts'):
            return self.finish_prepare()
        self.artifact_preflight()
        # Dedicated Harbor must have no pre-existing data, daemon or containers.
        self.python(SERVER, '''
from pathlib import Path
import socket,subprocess
for p in ['/var/run/docker.sock','/var/data','/var/log/harbor']:
 assert not Path(p).exists() and not Path(p).is_symlink(), p
s=socket.socket();s.bind(('127.0.0.1',payload));s.close()
''', PORT)
        require(not self.remote(ARM, 'docker ps -aq').stdout.strip(), 'ARM has foreign containers')
        for host in (SERVER, ARM, NODE): self.host_fixture(host)
        self.data['fixture_hosts'] = [SERVER, ARM, NODE]; self.record()
        base = self.directory / 'product'
        base.mkdir(mode=0o700)
        for name in ('down', 'extra-bin', 'kube-bin', 'clusters'): (base / name).mkdir()
        for name in ('conf', 'roles', 'playbooks'): shutil.copytree(ROOT / name, base / name)
        # Copy the already verified package, never download/build it again.
        source = '/var/tmp/kubeauto-v1366-lab/target-product/'
        for name in ('down/' + PACKAGE, 'extra-bin/cfssl', 'extra-bin/cfssljson', 'extra-bin/docker-compose',
                     'kube-bin/kubelet', 'extra-bin/etcdctl'):
            destination = base / name
            with destination.open('xb') as f:
                p = subprocess.run(SSH + ['root@' + SUPPLY, 'cat ' + shlex.quote(source + name)], stdout=f,
                                   stderr=subprocess.PIPE, timeout=600)
            require(p.returncode == 0, 'cached artifact transfer failed')
            if name.startswith('extra-bin'): destination.chmod(0o755)
        require(digest(base / 'down' / PACKAGE) == PACKAGE_SHA, 'official package digest mismatch')
        self.remote(SERVER, 'systemd-run --unit=kubeauto-harbor-production --collect '
                    '/usr/local/bin/dockerd --data-root=' + self.prefix + '/docker '
                    '--exec-root=' + self.prefix + '/docker-exec --pidfile=' + self.prefix + '/docker.pid',
                    log='docker-start.log')
        deadline = time.monotonic() + 60
        while self.remote(SERVER, 'docker info >/dev/null', check=False).returncode:
            require(time.monotonic() < deadline, 'isolated Docker did not start'); time.sleep(2)
        self.cli('new', self.ns, log='product-new.log')
        cluster = base / 'clusters' / self.ns
        hosts = '[etcd]\n[kube_master]\n[kube_node]\n[harbor]\n' + SERVER + ' NEW_INSTALL=true\n[ex_lb]\n[chrony]\n[all:vars]\nansible_user=root\nansible_ssh_common_args="-o BatchMode=yes"\n'
        (cluster / 'hosts').write_text(hosts)
        config = yaml.safe_load((cluster / 'config.yml').read_text())
        config.update(HARBOR_DOMAIN=DOMAIN, HARBOR_PATH=self.prefix + '/data', HARBOR_TLS_PORT=PORT,
                      HARBOR_HTTP_PORT=28080, HARBOR_WITH_TRIVY=False, HARBOR_SELF_SIGNED_CERT=True,
                      ca_dir=self.prefix + '/certs', base_dir=str(base), cluster_dir=str(cluster),
                      bin_dir='/usr/local/bin')
        (cluster / 'config.yml').write_text(yaml.safe_dump(config, sort_keys=False))
        (cluster / 'config.yml').chmod(0o600)
        certs = cluster / 'ssl'; certs.mkdir(exist_ok=True)
        self.command(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '7',
                      '-subj', '/CN=Harbor production-practice CA', '-keyout', str(certs / 'ca-key.pem'),
                      '-out', str(certs / 'ca.pem')])
        (certs / 'ca-config.json').write_text(json.dumps({'signing': {'default': {'expiry': '168h'}, 'profiles': {
            'kubernetes': {'expiry': '168h', 'usages': ['signing', 'key encipherment', 'server auth', 'client auth']}}}}))
        shutil.copyfile(certs / 'ca.pem', self.directory / 'ca.pem')
        self.finish_prepare()

    def finish_prepare(self):
        base = self.directory / 'product'
        cluster = base / 'clusters' / self.ns
        require(digest(base / 'down' / PACKAGE) == PACKAGE_SHA, 'prepared package changed')
        for host in (SERVER, ARM, NODE):
            require(self.remote(host, 'cat ' + self.prefix + '/owner').stdout.decode() == self.plan['run_id'], 'fixture ownership changed')
        info = json.loads(self.remote(SERVER, 'docker info --format "{{json .}}"').stdout)
        require(info['DockerRootDir'] == self.prefix + '/docker', 'isolated runtime ownership changed')
        remote_base = self.prefix + '/product'
        if not self.data.get('control_staged'):
            buffer = io.BytesIO()
            with tarfile.open(fileobj=buffer, mode='w:gz') as archive:
                for name in subprocess.check_output(['git', 'ls-files'], cwd=ROOT, text=True).splitlines():
                    if name == 'kubecli.py' or name.startswith(('common/', 'controller/', 'model/', 'service/', 'conf/', 'roles/', 'playbooks/')):
                        archive.add(ROOT / name, arcname=name, recursive=False)
                archive.add(cluster, arcname='clusters/' + self.ns)
            self.python(SUPPLY, '''
from pathlib import Path
import os
p=Path(payload['prefix']);assert not p.exists();p.mkdir(parents=True,mode=0o700)
(p/'owner').write_text(payload['run_id']);(p/'product').mkdir(mode=0o700)
''', {'prefix': self.prefix, 'run_id': self.plan['run_id']})
            self.remote(SUPPLY, 'tar -xzf - -C ' + remote_base, data=buffer.getvalue())
            self.python(SUPPLY, '''
from pathlib import Path
import os,shutil,hashlib
root=Path(payload['base']);source=Path('/var/tmp/kubeauto-v1366-lab/target-product')
for relative,checksum in payload['files'].items():
 src=source/relative;dst=root/relative;dst.parent.mkdir(exist_ok=True)
 assert hashlib.sha256(src.read_bytes()).hexdigest()==checksum
 os.link(src,dst)
 assert hashlib.sha256(dst.read_bytes()).hexdigest()==checksum
''', {'base': remote_base, 'files': {name: digest(base / name) for name in (
                'down/' + PACKAGE, 'extra-bin/cfssl', 'extra-bin/cfssljson', 'extra-bin/docker-compose',
                'extra-bin/etcdctl', 'kube-bin/kubelet')}})
            # The copied config is the same customer input with controller paths relocated.
            remote_config = yaml.safe_load((cluster / 'config.yml').read_text())
            remote_config.update(base_dir=remote_base, cluster_dir=remote_base + '/clusters/' + self.ns)
            self.python(SUPPLY, '''
from pathlib import Path
p=Path(payload['path']);p.write_text(payload['config']);p.chmod(0o600)
''', {'path': remote_base + '/clusters/' + self.ns + '/config.yml',
      'config': yaml.safe_dump(remote_config, sort_keys=False)})
            self.data['control_staged'] = True; self.record()
        self.python(SUPPLY, '''
from pathlib import Path
import os,hashlib
base=Path(payload);source=Path('/var/tmp/kubeauto-v1366-lab/target-product')
for name in ['kube-bin/kube-apiserver','extra-bin/etcd']:
 src=source/name;dst=base/name
 if not dst.exists():os.link(src,dst)
 assert hashlib.sha256(src.read_bytes()).digest()==hashlib.sha256(dst.read_bytes()).digest()
''', remote_base)
        self.cli('setup', self.ns, '11', '--start-at-task',
                 shlex.quote('Validate the path consumed by the official Harbor prepare script'), log='product-setup-native.log')
        configuration = yaml.safe_load(self.remote(SERVER, 'cat ' + shlex.quote(self.prefix + '/data/harbor/harbor.yml')).stdout)
        self.data['admin'] = configuration['harbor_admin_password']
        self.data['prepared'] = True; self.record()
        for host in (SERVER, ARM):
            self.transfer(host, '/etc/docker/certs.d/' + AUTHORITY + '/ca.crt', (self.directory / 'ca.pem').read_bytes())
        trust = '/etc/containerd/certs.d/' + AUTHORITY
        self.transfer(NODE, trust + '/ca.crt', (self.directory / 'ca.pem').read_bytes())
        toml = 'server = "https://' + AUTHORITY + '"\n[host."https://' + AUTHORITY + '"]\n  capabilities = ["pull", "resolve"]\n  ca = "' + trust + '/ca.crt"\n'
        self.transfer(NODE, trust + '/hosts.toml', toml.encode())
        self.complete('prepare', {'package_sha256': PACKAGE_SHA, 'config_sha256': digest(cluster / 'config.yml'),
                                 'entry': self.plan['product_entry'], 'ca_sha256': digest(self.directory / 'ca.pem')})

    def artifact_preflight(self):
        self.data['source_auth'] = json.loads(self.remote(CONTROL,
            "python3 -c 'import json;print(json.dumps(json.load(open(\"/root/.docker/config.json\"))[\"auths\"][\"hub.talkedu.cn\"][\"auth\"]))'").stdout)
        readback_path = self.directory.parent / 'image-plan.json'
        readback = json.loads(readback_path.read_text())
        require(readback['mode'] == 'readback' and readback.get('mutation') == 'none', 'read-only delivery result required')
        rows = readback['observed']
        require(len(rows) == 1 and rows[0]['row']['image'] == 'brinnatt/busybox' and
                rows[0]['row']['tag'] == '1.37' and rows[0]['talkedu'] == rows[0]['dockerhub'], 'finite dual readback mismatch')
        record = json.loads(self.python(CONTROL, r'''
import urllib.request,urllib.error,urllib.parse,re,hashlib
result={}
for host,repository in [('hub.talkedu.cn','kubeauto/busybox')]:
 url='https://'+host+'/v2/'+repository+'/manifests/1.37'
 headers={'Accept':'application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json'}
 try:r=urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=35)
 except urllib.error.HTTPError as error:
  assert error.code==401
  challenge=dict(re.findall(r'([a-z]+)="([^"]+)"',error.headers['WWW-Authenticate']))
  assert challenge['realm'] in ['https://hub.talkedu.cn/service/token','https://auth.docker.io/token']
  token_url=challenge['realm']+'?'+urllib.parse.urlencode({'service':challenge['service'],'scope':challenge['scope']})
  th={'Authorization':'Basic '+payload} if host=='hub.talkedu.cn' else {}
  with urllib.request.urlopen(urllib.request.Request(token_url,headers=th),timeout=35) as f:token=json.load(f)['token']
  headers['Authorization']='Bearer '+token
  r=urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=35)
 with r:
  raw=r.read(); manifest=json.loads(raw)
  result[host]={'digest':'sha256:'+hashlib.sha256(raw).hexdigest(),'manifest':manifest}
print(json.dumps(result))
''', self.data['source_auth']).stdout)
        a = record['hub.talkedu.cn']
        require(a['digest'] == rows[0]['talkedu']['digest'], 'live TalkEdu changed after dual readback')
        arches = {r['platform']['architecture'] for r in a['manifest']['manifests']}
        require({'amd64', 'arm64'} <= arches, 'native fixture architectures missing')
        save(self.directory / 'artifacts.json', {'live_talkedu': record, 'dual_readback_sha256': digest(readback_path),
                                               'readback': rows})
        self.data['base_index_digest'] = a['digest']; self.record()

    def project_create(self, name):
        self.api('POST', 'projects', {'project_name': name, 'metadata': {'public': 'false'}}, expected=(201,))
        return self.api('GET', 'projects/' + name)['project_id']

    def robot(self, name, project, actions):
        return self.api('POST', 'robots', {'name': name, 'description': self.plan['run_id'], 'level': 'project',
            'duration': 1, 'permissions': [{'kind': 'project', 'namespace': project,
                                          'access': [{'resource': 'repository', 'action': a} for a in actions]}]}, expected=(201,))

    def identity(self, name):
        r = self.data['robots'][name]
        return (r['name'], r['secret'])

    def artifact(self, repo, reference):
        return self.api('GET', 'projects/' + self.project + '/repositories/' + repo + '/artifacts/' + reference)

    def commit_fixture(self, host, version, tag):
        image = AUTHORITY + '/' + self.project + '/web:' + tag
        container = self.ns + '-build-' + tag
        self.docker(host, ['create', '--name', container, BASE_IMAGE, 'httpd', '-f', '-p', '8080', '-h', '/www'])
        try:
            path = self.prefix + '/' + tag + '.html'
            self.transfer(host, path, (self.plan['run_id'] + ' version=' + version + '\n').encode(), mode=0o644)
            # Create the document root without executing foreign-architecture code.
            self.docker(host, ['cp', path, container + ':/index.html'])
            self.docker(host, ['commit', '--change', 'CMD ["httpd","-f","-p","8080","-h","/"]', container, image])
        finally:
            self.docker(host, ['rm', container])
        self.docker(host, ['push', image], identity=self.identity('publisher'))
        return self.artifact('web', tag)['digest']

    def seed(self):
        if self.data.get('robots'):
            self.reset_failed_seed()
        self.data['project_id'] = self.project_create(self.project)
        self.data['other_project_id'] = self.project_create(self.project + '-b')
        self.data['robots'] = {'publisher': self.robot('ci', self.project, ['pull', 'push']),
                               'reader': self.robot('deploy', self.project, ['pull'])}
        self.record()
        for host in (SERVER, ARM):
            self.docker(host, ['pull', BASE_IMAGE], source=True)
            inspected = json.loads(self.docker(host, ['image', 'inspect', BASE_IMAGE])['out'])[0]
            require(any(r.endswith('@' + self.data['base_index_digest']) for r in inspected['RepoDigests']),
                    'base image differs from current dual readback')
        self.data['images'] = {}
        for host, arch in ((SERVER, 'amd64'), (ARM, 'arm64')):
            for version in ('v1', 'v2'):
                tag = version + '-' + arch
                self.data['images'][tag] = self.commit_fixture(host, version, tag)
                self.record()
        # A separate mutable repository is owned exclusively by retention/GC.
        for tag, origin in (('keep', 'v2-amd64'),):
            target = AUTHORITY + '/' + self.project + '/lifecycle:' + tag
            self.docker(SERVER, ['tag', AUTHORITY + '/' + self.project + '/web:' + origin, target])
            self.docker(SERVER, ['push', target], identity=self.identity('publisher'))
        self.unique_layer(self.project, 'lifecycle', 'discard')
        self.data['uploaded_at'] = time.time(); self.record()
        self.complete('seed', {'digests': self.data['images'], 'uploaded_at': self.data['uploaded_at'],
                              'private_projects': [self.project, self.project + '-b']})

    def reset_failed_seed(self):
        require('seed' not in self.data.get('completed', {}), 'accepted seed must not be reset')
        for project, ident in ((self.project, self.data['project_id']),
                               (self.project + '-b', self.data['other_project_id'])):
            require(self.api('GET', 'projects/' + project)['project_id'] == ident, 'foreign seed project')
            for repo in self.api('GET', 'projects/' + project + '/repositories'):
                name = repo['name'].split('/', 1)[1]
                self.api('DELETE', 'projects/' + project + '/repositories/' + urllib.parse.quote(name, safe=''))
            self.api('DELETE', 'projects/' + project)
        for host in (SERVER, ARM):
            self.python(host, '''
from pathlib import Path
import subprocess
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
rows=subprocess.check_output(['docker','images','--format','{{.Repository}}:{{.Tag}}'],text=True).splitlines()
refs=[r for r in rows if r.startswith(payload['authority']+'/'+payload['project']+'/')]
if refs:subprocess.run(['docker','image','rm',*refs],capture_output=True,check=True)
for name in ['v1-amd64.html','v2-amd64.html','v1-arm64.html','v2-arm64.html','discard.bin']:
 f=p/name
 if f.exists():f.unlink()
''', {'prefix': self.prefix, 'run_id': self.plan['run_id'], 'authority': AUTHORITY, 'project': self.project})
        self.data.pop('robots'); self.data.pop('images', None); self.record()

    def remove_cached(self, host, image):
        # Query first: a missing image is the desired clean-cache boundary.
        r = self.python(host, '''
import subprocess
p=subprocess.run(['docker','image','inspect',payload],capture_output=True)
print(p.returncode)
''', image)
        if int(r.stdout) == 0: self.docker(host, ['image', 'rm', image])

    def native_run(self, host, image, version, identity=None):
        self.remove_cached(host, image)
        self.docker(host, ['pull', image], identity=identity or self.identity('reader'))
        inspect = json.loads(self.docker(host, ['image', 'inspect', image])['out'])[0]
        name = self.ns + '-http'
        # HTTP is exercised through exec on loopback. No host bridge is needed;
        # separate create/start ensures a failed start is still reaped.
        self.docker(host, ['create', '--network=none', '--name', name, image])
        try:
            self.docker(host, ['start', name])
            response = self.docker(host, ['exec', name, 'wget', '-qO-', 'http://127.0.0.1:8080/'])['out']
            require(response == self.plan['run_id'] + ' version=' + version + '\n', 'native HTTP payload mismatch')
            return {'architecture': inspect['Architecture'], 'id': inspect['Id'],
                    'repo_digests': inspect['RepoDigests'], 'http': response}
        finally:
            self.docker(host, ['rm', '-f', name])

    def multiarch(self):
        result = {}
        for version in ('v1', 'v2'):
            ref = AUTHORITY + '/' + self.project + '/web:' + version
            children = [ref + '-' + a for a in ('amd64', 'arm64')]
            self.docker(SERVER, [['manifest', 'create', ref, *children],
                                 ['manifest', 'push', '--purge', ref]], identity=self.identity('publisher'))
            index = json.loads(self.docker(SERVER, ['manifest', 'inspect', ref], identity=self.identity('reader'))['out'])
            actual = {m['platform']['architecture']: m['digest'] for m in index['manifests']}
            require(actual == {a: self.data['images'][version + '-' + a] for a in ('amd64', 'arm64')}, 'index children mismatch')
            observed = {}
            for host, arch in ((SERVER, 'amd64'), (ARM, 'arm64')):
                observed[arch] = self.native_run(host, ref, version)
                require(observed[arch]['architecture'] == arch, 'wrong native architecture')
                # Inspect the selected config, not just the uname of the host.
                selected = json.loads(self.docker(SERVER, ['manifest', 'inspect',
                    AUTHORITY + '/' + self.project + '/web@' + actual[arch]], identity=self.identity('reader'))['out'])
                require(observed[arch]['id'] == selected['config']['digest'], 'selected child config mismatch')
            result[version] = {'index_digest': self.artifact('web', version)['digest'], 'children': actual, 'native': observed}
        self.data['indexes'] = result; self.record()
        self.complete('multiarch', result)

    def deployment(self, reference):
        image = AUTHORITY + '/' + self.project + '/web@' + reference
        return {'apiVersion': 'apps/v1', 'kind': 'Deployment', 'metadata': {'name': 'web', 'namespace': self.ns},
                'spec': {'replicas': 2, 'selector': {'matchLabels': {'app': self.ns}},
                         'strategy': {'type': 'RollingUpdate', 'rollingUpdate': {'maxUnavailable': 0, 'maxSurge': 1}},
                         'template': {'metadata': {'labels': {'app': self.ns}}, 'spec': {
                             'nodeSelector': {'kubernetes.io/hostname': self.data['node']},
                             'imagePullSecrets': [{'name': 'pull'}], 'containers': [{'name': 'web', 'image': image,
                                 'imagePullPolicy': 'Always', 'ports': [{'containerPort': 8080}],
                                 'resources': {'requests': {'cpu': '10m', 'memory': '8Mi'},
                                               'limits': {'cpu': '200m', 'memory': '64Mi'}},
                                 'readinessProbe': {'httpGet': {'path': '/', 'port': 8080}, 'periodSeconds': 2}}]}}}}

    def business(self, version):
        self.kubectl('rollout', 'status', 'deployment/web', '--timeout=180s')
        pods = json.loads(self.kubectl('get', 'pods', '-l', 'app=' + self.ns, '-o', 'json').stdout)['items']
        pods = [p for p in pods if not p['metadata'].get('deletionTimestamp')]
        require(len(pods) == 2, 'expected two replicas')
        expected = self.plan['run_id'] + ' version=' + version + '\n'
        observations = []
        for p in pods:
            response = self.kubectl('exec', p['metadata']['name'], '--', 'wget', '-qO-', 'http://127.0.0.1:8080/').stdout.decode()
            require(response == expected, 'Kubernetes HTTP result mismatch')
            identity = p['status']['containerStatuses'][0]['imageID']
            require(self.data['images'][version + '-amd64'] in identity or
                    self.data['indexes'][version]['index_digest'] in identity, 'Kubernetes imageID mismatch')
            observations.append({'pod': p['metadata']['name'], 'uid': p['metadata']['uid'], 'imageID': identity,
                                 'http': response, 'node': p['spec']['nodeName']})
        return observations

    def kubernetes(self):
        self.kubectl('create', 'namespace', self.ns)
        user, password = self.identity('reader')
        auth = {'auths': {AUTHORITY: {'auth': base64.b64encode((user + ':' + password).encode()).decode()}}}
        secret = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'pull', 'namespace': self.ns},
                  'type': 'kubernetes.io/dockerconfigjson', 'data': {
                      '.dockerconfigjson': base64.b64encode(json.dumps(auth).encode()).decode()}}
        self.kubectl('apply', '-f', '-', data=json.dumps(secret))
        cached = json.loads(self.remote(NODE, 'crictl images -o json').stdout)
        require(not project_is_cached(cached['images'],self.project),
                'this project is already cached on the Kubernetes node')
        observations = {}
        for label, version in (('initial', 'v1'), ('upgrade', 'v2'), ('rollback', 'v1')):
            self.kubectl('apply', '-f', '-', data=json.dumps(self.deployment(self.data['indexes'][version]['index_digest'])))
            observations[label] = self.business(version)
        require({p['uid'] for p in observations['initial']}.isdisjoint(p['uid'] for p in observations['upgrade']),
                'rollout did not replace pods')
        self.complete('kubernetes', {'cache_before': cached, 'observations': observations,
                                     'ca_validation': True, 'image_pull_policy': 'Always', 'authentication': 'pull-only robot'})

    def identities(self):
        source = AUTHORITY + '/' + self.project + '/web:v1-amd64'
        forbidden = AUTHORITY + '/' + self.project + '/web:reader-must-not-push'
        self.docker(SERVER, ['tag', source, forbidden])
        self.docker(SERVER, ['push', forbidden], identity=self.identity('reader'), expected=r'denied|unauthorized|insufficient.scope')
        target = AUTHORITY + '/' + self.project + '-b/web:private'
        self.docker(SERVER, ['tag', source, target])
        self.docker(SERVER, ['push', target], identity=('admin', self.data['admin']))
        self.remove_cached(SERVER, target)
        self.docker(SERVER, ['pull', target], identity=self.identity('reader'), expected=r'denied|unauthorized|insufficient.scope')
        old = self.identity('publisher')
        row = self.data['robots']['publisher']
        fresh = self.api('PATCH', 'robots/' + str(row['id']), {})
        row['secret'] = fresh['secret']; self.record()
        rotated = AUTHORITY + '/' + self.project + '/web:rotated'
        self.docker(SERVER, ['tag', source, rotated])
        self.docker(SERVER, ['push', rotated], identity=old, expected=r'denied|unauthorized|insufficient.scope')
        self.docker(SERVER, ['push', rotated], identity=self.identity('publisher'))
        require(self.artifact('web', 'rotated')['digest'] == self.data['images']['v1-amd64'], 'rotation changed content')
        self.complete('identity', {'pull_only_push': 'denied', 'cross_project_pull': 'denied',
            'old_secret_fresh_push': 'denied', 'new_secret_push': 'success', 'business': self.business('v1')})

    def unique_layer(self, project, repository, tag, *, push=True):
        """An incompressible owned layer makes quota/actual GC observable."""
        ref = AUTHORITY + '/' + project + '/' + repository + ':' + tag
        name = self.ns + '-unique-' + tag
        self.docker(SERVER, ['create', '--name', name, BASE_IMAGE, 'true'])
        try:
            path = self.prefix + '/' + tag + '.bin'
            self.python(SERVER, '''
from pathlib import Path
import os
p=Path(payload)
with p.open('xb') as f:f.write(os.urandom(2*1024*1024))
''', path)
            self.docker(SERVER, ['cp', path, name + ':/unique.bin'])
            self.docker(SERVER, ['commit', name, ref])
        finally:
            self.docker(SERVER, ['rm', name])
        if push: self.docker(SERVER, ['push', ref], identity=('admin', self.data['admin']))
        return ref

    def poll(self, label, function, predicate, *, timeout=180):
        start = time.monotonic()
        while True:
            value = function()
            if predicate(value): return value
            require(time.monotonic() - start < timeout, label + ' did not converge')
            print('HARBOR_PRODUCTION_WAIT ' + label + ' elapsed=' + str(int(time.monotonic() - start)), flush=True)
            time.sleep(5)

    def core_gc_fixture(self, enable):
        """Official test-only hook; never changes a customer/default config."""
        compose = self.data_prefix + '/data/harbor/docker-compose.yml'
        override = self.prefix + '/gc-test-only.yml'
        if enable:
            self.transfer(self.server, override, b'services:\n  core:\n    environment:\n      GC_TIME_WINDOW_HOURS: "0"\n')
        args = ['docker-compose', '-f', compose]
        if enable: args += ['-f', override]
        args += ['up', '-d', '--no-deps', 'core']
        self.remote(self.server, shlex.join(args), log='gc-core-' + ('fixture' if enable else 'restore') + '.log')
        self.poll('core-container-health', lambda: self.remote(self.server,
            "docker inspect harbor-core --format '{{.State.Health.Status}}'").stdout.decode().strip(),
            lambda value: value == 'healthy')
        self.poll('core-health', lambda: self.api('GET', 'health'), lambda v: v['status'] == 'healthy')
        environment = json.loads(self.remote(self.server, "docker inspect harbor-core --format '{{json .Config.Env}}'").stdout)
        require(('GC_TIME_WINDOW_HOURS=0' in environment) == enable, 'GC fixture environment not restored')

    def retention_execution(self, policy_id, dry):
        path = 'retentions/' + str(policy_id) + '/executions'
        before = {r['id'] for r in self.api('GET', path)}
        self.api('POST', path, {'dry_run': dry}, expected=(200, 201))
        rows = self.poll('retention-dispatch', lambda: self.api('GET', path),
                         lambda v: any(r['id'] not in before for r in v))
        execution = next(r for r in rows if r['id'] not in before)
        def current(): return next(r for r in self.api('GET', path) if r['id'] == execution['id'])
        final = self.poll('retention-complete', current, lambda r: r['status'].lower() in ('success', 'succeed', 'error', 'failed'))
        require(final['status'].lower() in ('success', 'succeed'), 'retention job failed')
        require(final.get('dry_run', False) == dry, 'retention dry-run identity mismatch')
        tasks = self.api('GET', path + '/' + str(execution['id']) + '/tasks')
        save(self.directory / ('retention-' + str(execution['id']) + '.json'), {'execution': final, 'tasks': tasks})
        require(retention_tasks_valid(tasks),
                'retention did not evaluate exactly keep/discard')
        return {'execution': final, 'tasks': tasks}

    def gc_execution(self, dry):
        # Harbor permits one manual GC per minute. Preserve that product guard.
        remaining = self.data.get('last_gc', 0) + 65 - time.time()
        while remaining > 0:
            print('HARBOR_PRODUCTION_WAIT gc-minute-guard remaining=' + str(int(remaining)), flush=True)
            time.sleep(min(10, remaining)); remaining = self.data['last_gc'] + 65 - time.time()
        before = {r['id'] for r in self.api('GET', 'system/gc')}
        self.api('POST', 'system/gc/schedule', {'schedule': {'type': 'Manual'},
            'parameters': {'dry_run': dry, 'delete_untagged': False, 'workers': 1}}, expected=(201,))
        self.data['last_gc'] = time.time(); self.record()
        rows = self.poll('gc-dispatch', lambda: self.api('GET', 'system/gc'),
                         lambda v: any(r['id'] not in before for r in v))
        execution = next(r for r in rows if r['id'] not in before)
        path = 'system/gc/' + str(execution['id'])
        final = self.poll('gc-complete', lambda: self.api('GET', path),
            lambda r: r['job_status'].lower() in ('success', 'succeed', 'error', 'failed'))
        require(final['job_status'].lower() in ('success', 'succeed'), 'GC job failed')
        log = self.api('GET', path + '/log', raw=True)
        (self.directory / ('gc-dry.log' if dry else 'gc-actual.log')).write_text(log)
        return final, log

    def governance(self):
        # Quota is project-local; original published bytes remain usable.
        other = self.project + '-b'
        quota = self.api('GET', 'quotas?reference=project&reference_id=' + str(self.data['other_project_id']))[0]
        hard = quota['used']['storage'] + 1024
        self.api('PUT', 'quotas/' + str(quota['id']), {'hard': {'storage': hard}})
        self.python(SERVER, '''
from pathlib import Path
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
(p/'over-quota.bin').unlink(missing_ok=True)
''', {'prefix': self.prefix, 'run_id': self.plan['run_id']})
        overflow = self.unique_layer(other, 'web', 'over-quota', push=False)
        negative = self.docker(SERVER, ['push', overflow], identity=('admin', self.data['admin']), expected=r'quota|exceed')
        prior = self.native_run(SERVER, AUTHORITY + '/' + other + '/web:private', 'v1', identity=('admin', self.data['admin']))
        # Immutable covers the real production release tag, not a dummy tag.
        rule = {'disabled': False, 'action': 'immutable', 'template': 'immutable_template',
                'tag_selectors': [{'kind': 'doublestar', 'decoration': 'matches', 'pattern': 'v1'}],
                'scope_selectors': {'repository': [{'kind': 'doublestar', 'decoration': 'repoMatches', 'pattern': 'web'}]}}
        rules = self.api('GET', 'projects/' + self.project + '/immutabletagrules')
        if rules:
            require(len(rules) == 1 and immutable_rule_matches(rules[0], rule), 'foreign immutable rule')
        else:
            self.api('POST', 'projects/' + self.project + '/immutabletagrules', rule, expected=(201,))
        ref = AUTHORITY + '/' + self.project + '/web:v1'
        self.docker(SERVER, ['tag', AUTHORITY + '/' + self.project + '/web:v2-amd64', ref])
        refused = self.docker(SERVER, ['push', ref], identity=self.identity('publisher'), expected=r'immutab')
        require(self.artifact('web', 'v1')['digest'] == self.data['indexes']['v1']['index_digest'], 'immutable digest changed')
        # Keep and discard have distinct digests, so retention cannot pass by aliasing.
        kept = self.artifact('lifecycle', 'keep')['digest']
        removed = self.artifact('lifecycle', 'discard')['digest']
        require(kept != removed, 'retention fixture aliases content')
        discard_manifest = json.loads(self.docker(SERVER, ['manifest', 'inspect',
            AUTHORITY + '/' + self.project + '/lifecycle@' + removed], identity=self.identity('reader'))['out'])
        layer_digest = discard_manifest['layers'][-1]['digest'].split(':', 1)[1]
        discard_blob = 'sha256/' + layer_digest[:2] + '/' + layer_digest + '/data'
        policy = {'algorithm': 'or', 'scope': {'level': 'project', 'ref': self.data['project_id']},
            'trigger': {'kind': 'Schedule', 'settings': {'cron': ''}},
            'rules': [{'action': 'retain', 'template': 'always', 'params': {},
                'tag_selectors': [{'kind': 'doublestar', 'decoration': 'matches', 'pattern': 'keep',
                                   'extras': '{"untagged":false}'}],
                'scope_selectors': {'repository': [{'kind': 'doublestar', 'decoration': 'repoMatches', 'pattern': 'lifecycle'}]}}]}
        existing = self.api('GET', 'projects/' + self.project)['metadata'].get('retention_id')
        if existing:
            current = self.api('GET', 'retentions/' + str(existing))
            require(current['scope'] == policy['scope'] and len(current['rules']) == 1 and
                    all(current['rules'][0][k] == policy['rules'][0][k] for k in
                        ('action', 'template', 'tag_selectors', 'scope_selectors')), 'foreign retention policy')
        else:
            self.api('POST', 'retentions', policy, expected=(201,))
        pid = int(self.api('GET', 'projects/' + self.project)['metadata']['retention_id'])
        dry = self.retention_execution(pid, True)
        require(self.artifact('lifecycle', 'discard')['digest'] == removed and self.artifact('lifecycle', 'keep')['digest'] == kept,
                'retention dry run changed artifacts')
        actual = self.retention_execution(pid, False)
        self.api('GET', 'projects/' + self.project + '/repositories/lifecycle/artifacts/' + removed, expected=(404,))
        require(self.artifact('lifecycle', 'keep')['digest'] == kept, 'retention removed keeper')
        blob_dir = self.data_prefix + '/data/registry/docker/registry/v2/blobs'
        before = json.loads(self.python(self.server, '''
from pathlib import Path
print(json.dumps({str(p.relative_to(payload)):p.stat().st_size for p in Path(payload).rglob('data')}))
''', blob_dir).stdout)
        require(before.get(discard_blob, 0) >= 2 * 1024 * 1024, 'unique discard layer is not in registry storage')
        # Official source explicitly supports a zero window for testing only.
        # Run in an exclusive instance with uploads finished, restore immediately.
        self.core_gc_fixture(True)
        try:
            dry_gc, _ = self.gc_execution(True)
            after_dry = json.loads(self.python(self.server, '''
from pathlib import Path
print(json.dumps({str(p.relative_to(payload)):p.stat().st_size for p in Path(payload).rglob('data')}))
''', blob_dir).stdout)
            require(before == after_dry, 'GC dry-run deleted blob bytes')
            real_gc, gc_log = self.gc_execution(False)
            after = json.loads(self.python(self.server, '''
from pathlib import Path
print(json.dumps({str(p.relative_to(payload)):p.stat().st_size for p in Path(payload).rglob('data')}))
''', blob_dir).stdout)
            reclaimed = sum(v for k, v in before.items() if k not in after)
            require(discard_blob not in after and reclaimed >= 2 * 1024 * 1024,
                    'GC did not reclaim the exact unique discard layer')
        finally:
            self.core_gc_fixture(False)
        kept_runtime = self.cold_keeper(kept)
        self.complete('governance', {'quota': {'hard': hard, 'refusal': negative, 'prior_runtime': prior},
            'immutable_refusal': refused, 'retention': {'dry': dry, 'actual': actual, 'kept': kept, 'removed': removed},
            'gc': {'dry': dry_gc, 'actual': real_gc, 'reclaimed_bytes': reclaimed,
                   'discard_layer_digest': 'sha256:' + layer_digest, 'discard_blob_removed': True,
                   'test_only_time_window_hours': 0, 'production_default_hours': 2, 'default_restored': True},
            'keeper_runtime': kept_runtime, 'business': self.business('v1')})

    def cold_keeper(self, kept):
        """A second isolated daemon has zero images/blobs, defeating cache false PASS."""
        # containerd appends its socket names; composed case paths exceed the
        # Unix socket limit even when Docker's public socket still fits.
        runtime = '/run/kubeauto-harbor-cold-' + hashlib.sha256(self.prefix.encode()).hexdigest()[:12]
        self.python(SERVER, '''
from pathlib import Path
import subprocess
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
assert subprocess.run(['systemctl','is-active','--quiet','kubeauto-harbor-cold']).returncode!=0
r=Path(payload['runtime']);assert not r.exists() and not r.is_symlink()
r.mkdir(mode=0o700);(r/'owner').write_text(payload['prefix'])
''', {'prefix':self.prefix,'run_id':self.plan['run_id'],'runtime':runtime})
        args = ['systemd-run', '--unit=kubeauto-harbor-cold', '--collect', '/usr/local/bin/dockerd',
                '--host=unix://' + self.prefix + '/cold.sock', '--data-root=' + self.prefix + '/cold-data',
                '--exec-root=' + runtime, '--pidfile=' + self.prefix + '/cold.pid',
                '--bridge=none', '--iptables=false', '--ip6tables=false', '--ip-forward=false', '--ip-masq=false']
        try:
            self.remote(SERVER, shlex.join(args), log='cold-daemon.log')
            self.poll('cold-daemon', lambda: self.remote(SERVER,
                'docker --host unix://' + self.prefix + '/cold.sock info >/dev/null', check=False).returncode,
                lambda value: value == 0)
            before = self.docker(SERVER, ['images', '-q'], cold=True)['out']
            require(not before.strip(), 'cold daemon has cached images')
            ref = AUTHORITY + '/' + self.project + '/lifecycle@' + kept
            pulled = self.docker(SERVER, ['pull', ref], identity=self.identity('reader'), cold=True)
            name = self.ns + '-cold-http'
            self.docker(SERVER, ['run', '-d', '--network=none', '--name', name, ref], cold=True)
            try:
                response = self.docker(SERVER, ['exec', name, 'wget', '-qO-', 'http://127.0.0.1:8080/'], cold=True)['out']
                require(response == self.plan['run_id'] + ' version=v2\n', 'cold-cache keeper HTTP mismatch')
                inspected = json.loads(self.docker(SERVER, ['inspect', '--type=image', ref], cold=True)['out'])[0]
                return {'empty_daemon_before': True, 'pull': pulled, 'http': response,
                        'image_id': inspected['Id'], 'repo_digests': inspected['RepoDigests']}
            finally:
                self.docker(SERVER, ['rm', '-f', name], cold=True)
        finally:
            self.remote(SERVER, 'systemctl stop kubeauto-harbor-cold',check=False)
            self.python(SERVER, '''
from pathlib import Path
import subprocess,shutil
assert subprocess.run(['systemctl','is-active','--quiet','kubeauto-harbor-cold']).returncode!=0
r=Path(payload['runtime']);assert not r.is_symlink() and (r/'owner').read_text()==payload['prefix']
shutil.rmtree(r)
''', {'prefix':self.prefix,'runtime':runtime})

    def cleanup(self):
        self.kubectl('delete', 'namespace', self.ns, '--ignore-not-found=true', '--wait=true', '--timeout=120s')
        require(not json.loads(self.kubectl('get', 'pods', '-A', '-o', 'json').stdout)['items'] == [], 'shared Kubernetes disappeared')
        # Retain API/job evidence before removing only this run's projects.
        for project in (self.project, self.project + '-b'):
            rules = self.api('GET', 'projects/' + project + '/immutabletagrules')
            for rule in rules: self.api('DELETE', 'projects/' + project + '/immutabletagrules/' + str(rule['id']))
            for repo in self.api('GET', 'projects/' + project + '/repositories'):
                local = repo['name'].split('/', 1)[1]
                self.api('DELETE', 'projects/' + project + '/repositories/' + urllib.parse.quote(local, safe=''))
            self.api('DELETE', 'projects/' + project)
        require(not any(r['name'].startswith('robot$' + self.project) for r in self.api('GET', 'robots')),
                'owned robot identity residue')
        compose = self.prefix + '/data/harbor/docker-compose.yml'
        self.remote(SERVER, shlex.join(['docker-compose', '-f', compose, 'down', '--volumes']), log='harbor-down.log')
        for host in (SERVER, ARM):
            self.python(host, '''
import subprocess
rows=subprocess.check_output(['docker','images','--format','{{.Repository}}:{{.Tag}}'],text=True).splitlines()
refs=[r for r in rows if r.startswith(payload['authority']+'/'+payload['project'])]
if refs:subprocess.run(['docker','image','rm',*refs],check=True,capture_output=True)
''', {'authority': AUTHORITY, 'project': self.project})
        self.remote(SERVER, 'systemctl stop kubeauto-harbor-production')
        self.python(NODE, '''
import subprocess
rows=json.loads(subprocess.check_output(['crictl','images','-o','json']))['images']
for r in rows:
 refs=[x for x in r.get('repoDigests',[])+r.get('repoTags',[]) if x.startswith(payload+'/')]
 if refs:subprocess.run(['crictl','rmi',refs[0]],check=True,capture_output=True)
''', AUTHORITY)
        for host in (SERVER, ARM, NODE):
            self.python(host, '''
from pathlib import Path
import shutil,hashlib
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
h=Path('/etc/hosts');old=(p/'hosts.original').read_bytes();added=(p/'hosts.appended').read_bytes();current=h.read_bytes()
assert current.count(added)==1
h.write_bytes(current.replace(added,b'',1))
assert payload['domain'].encode() not in h.read_bytes()
trust=Path(payload['trust']);ca=trust/'ca.crt'
assert hashlib.sha256(ca.read_bytes()).hexdigest()==payload['ca_sha256']
assert set(x.name for x in trust.iterdir())<=set(['ca.crt','hosts.toml'])
shutil.rmtree(trust)
shutil.rmtree(p)
''', {'prefix': self.prefix, 'run_id': self.plan['run_id'], 'domain': DOMAIN,
      'trust': ('/etc/containerd/certs.d/' if host == NODE else '/etc/docker/certs.d/') + AUTHORITY,
      'ca_sha256': digest(self.directory / 'ca.pem')})
        self.python(SERVER, '''
from pathlib import Path
import shutil
assert not Path('/var/run/docker.sock').exists()
p=Path('/var/log/harbor')
if p.exists():shutil.rmtree(p)
''')
        nodes = json.loads(self.remote(CONTROL, 'kubectl get nodes -o json').stdout)
        require(all(any(c['type'] == 'Ready' and c['status'] == 'True' for c in n['status']['conditions']) for n in nodes['items']),
                'shared Kubernetes not healthy after cleanup')
        require(not self.remote(ARM, 'docker ps -aq').stdout.strip(), 'ARM fixture container residue')
        self.python(SUPPLY, '''
from pathlib import Path
import shutil
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
shutil.rmtree(p)
''', {'prefix': self.prefix, 'run_id': self.plan['run_id']})
        self.complete('cleanup', {'shared_nodes_ready': len(nodes['items']), 'preserved': self.plan['preserved'],
                                  'owned_projects_namespaces_trust_hosts_runtime': 'removed'})

    def run(self, stage):
        if stage == 'status':
            return self.status()
        self.prerequisites(stage)
        with self.leases():
            if stage in ('inventory', 'prepare'):
                return getattr(self, stage)()
            require(self.data.get('prepared'), 'Harbor preparation missing')
            with self.transport():
                require(self.api('GET', 'health')['status'] == 'healthy', 'Harbor unhealthy')
                method = {'identity': 'identities'}.get(stage, stage)
                getattr(self, method)()

    def prerequisites(self, stage):
        dependencies = {'prepare': ['inventory'], 'seed': ['prepare'], 'multiarch': ['seed'],
                        'kubernetes': ['multiarch'], 'identity': ['kubernetes'], 'governance': ['identity']}
        completed = self.data.get('completed', {})
        for dependency in dependencies.get(stage, []):
            self.accepted(dependency)
        if stage != 'cleanup':
            require(stage not in completed, 'completed stage is reused, not repeated')

    def accepted(self, stage):
        path = self.directory / (stage + '.json')
        require(path.exists() and digest(path) == self.data.get('completed', {}).get(stage),
                'accepted prerequisite missing or changed: ' + stage)
        row = json.loads(path.read_text())
        require(row['run_id'] == self.plan['run_id'], 'foreign evidence run')
        prefix = Path(row['receipt_prefix'])
        require(prefix.parent == self.directory and prefix.name.startswith(stage + '-'), 'foreign durable receipt')
        require(all(Path(str(prefix) + suffix).read_text().strip() == '0' for suffix in ('.exit', '.finalized')),
                'accepted prerequisite lacks durable zero: ' + stage)
        log = Path(str(prefix) + '.log').read_text()
        marker = MARKERS.get(stage, stage.upper() + '_PASS')
        require(log.count(marker) == 1 and 'Traceback (most recent call last)' not in log and
                'HARBOR_PRODUCTION_EXIT rc=0' in log, 'stage success/failure marker mismatch')
        return row

    def status(self):
        ids = dict(zip(('kubernetes', 'multiarch', 'identity', 'governance'), ('HPP-01', 'HPP-02', 'HPP-03', 'HPP-04')))
        cases = []
        for stage, ident in ids.items():
            accepted = self.data.get('completed', {}).get(stage)
            if accepted:
                row = self.accepted(stage)
                require(row['run_id'] == self.plan['run_id'] and row['marker'] == MARKERS[stage], 'evidence identity mismatch')
            cases.append({'id': ident, 'stage': stage, 'status': 'pass' if accepted else 'pending'})
        if 'cleanup' in self.data.get('completed', {}):
            self.accepted('cleanup')
        print(json.dumps({'run_id': self.plan['run_id'], 'pass': sum(c['status'] == 'pass' for c in cases),
                          'total': 4, 'cases': cases, 'cleanup': 'cleanup' in self.data.get('completed', {})}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--evidence-dir', required=True)
    parser.add_argument('--stage', choices=('status', 'inventory', 'prepare', 'seed', 'multiarch', 'kubernetes',
                                           'identity', 'governance', 'cleanup'), required=True)
    args = parser.parse_args()
    Practice(args.run_id, args.evidence_dir).run(args.stage)


if __name__ == '__main__':
    main()
