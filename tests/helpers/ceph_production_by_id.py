#!/usr/bin/env python3
"""Scoped qualification of the published product's normal by-id entry point.

The fixed enterprise runner supervises stages independently. No product sources,
download cache, existing release evidence or foreign cluster are replaced.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import shlex
import subprocess
import sys
import time
import urllib.request

import yaml

CONTROL = '192.168.122.243'
STORAGE = tuple('192.168.122.' + x for x in ('135', '40', '72', '212', '165', '238'))
COMPUTE = tuple('192.168.122.' + x for x in ('243', '246', '210', '193'))
SSH = ['ssh', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no',
       '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=5', '-o', 'ServerAliveCountMax=2']
BASE = Path('/usr/local/kubeauto')
CLUSTER = BASE / 'clusters/k8s-dev'
STATE = Path('/var/lib/kubeauto-ceph-by-id')
STAGES = ('prepare', 'reject', 'install', 'idempotence', 'clients', 'reboot', 'final')
NAMESPACE = 'ceph-by-id-qualification'
# upgrade/v1.36.6/evidence/product-arm-publication.json, released amd64 ELF.
PUBLISHED_KUBECLI_SHA256 = '9d87c207d0942361f1cfe14054ea3ae848aa53158bdace554bc8a83cbb2c9680'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def pg_clean(state):
    # v20.2.4 doc/rados/operations/pg-states.rst: background checks can coexist
    # with complete replicas and normal I/O. Never admit repair/inconsistent.
    flags = set(state.split('+'))
    return {'active', 'clean'} <= flags <= {'active', 'clean', 'scrubbing', 'deep'}


def atomic(path, text):
    temporary = path.with_suffix(path.suffix + '.part')
    temporary.write_text(text)
    temporary.chmod(0o600)
    temporary.replace(path)


def save(path, value):
    atomic(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n')


def run(argv, *, stdin=None, timeout=180, check=True, log=None):
    """Bounded waits with command logs and heartbeat; stdin never prompts."""
    import tempfile
    with tempfile.TemporaryFile(mode='w+') as output, tempfile.TemporaryFile(mode='w+') as errors, tempfile.TemporaryFile(mode='w+') as inp:
        if stdin is not None:
            inp.write(stdin)
        inp.seek(0)
        process = subprocess.Popen(list(map(str, argv)), stdin=inp, stdout=output,
                                   stderr=errors, start_new_session=True)
        started = time.monotonic()
        try:
            while process.poll() is None:
                try:
                    process.wait(timeout=min(20, max(0.1, timeout - (time.monotonic() - started))))
                except subprocess.TimeoutExpired:
                    elapsed = int(time.monotonic() - started)
                    print(f'CEPH_BY_ID_HEARTBEAT command={Path(argv[0]).name} elapsed={elapsed}s log={log}', flush=True)
                    output.flush()
                    if log:
                        atomic(log, (os.pread(output.fileno(), os.fstat(output.fileno()).st_size, 0) +
                                     os.pread(errors.fileno(), os.fstat(errors.fileno()).st_size, 0)).decode(errors='replace'))
                    if elapsed >= timeout:
                        raise TimeoutError(f'command deadline exceeded: {argv[0]}')
            output.seek(0)
            text = output.read()
            errors.seek(0)
            stderr = errors.read()
            if log:
                atomic(log, text + stderr)
            if check and process.returncode:
                raise ValueError(f'command rc={process.returncode}: {shlex.join(list(map(str, argv)))}; {(text + stderr)[-1600:]}')
            return subprocess.CompletedProcess(argv, process.returncode, text, stderr)
        finally:
            if process.poll() is None:
                import signal
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()


def remote(host, command, **kwargs):
    require(host in STORAGE + COMPUTE, 'foreign host')
    return run(SSH + ['root@' + host, command], **kwargs)


@contextmanager
def leases():
    """Hold the established cross-control pool locks, not just a local lock."""
    guardians = []
    try:
        for host in (CONTROL, '192.168.122.2'):
            script = ('set -eu; exec 9>/var/lock/kubeauto-ceph-priority.lock; flock -n 9; '
                      'exec 7>/var/lock/kubeauto-ceph-compute.lock; flock -n 7; '
                      'exec 8>/var/lock/kubeauto-redis-core-pool.lock; flock -n 8; '
                      'echo CEPH_BY_ID_LEASE_READY; cat >/dev/null')
            process = subprocess.Popen(SSH + ['root@' + host, script], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            guardians.append(process)
            ready, _, _ = select.select([process.stdout], [], [], 25)
            require(ready and process.stdout.readline().strip() == 'CEPH_BY_ID_LEASE_READY',
                    'shared pool lease unavailable: ' + host)
        yield guardians
        require(all(p.poll() is None for p in guardians), 'shared lease guardian stopped')
    finally:
        for process in guardians:
            process.stdin.close()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=10)


def disk_rows(data, links, roots, *, unused):
    rows = []
    for disk in data['blockdevices']:
        if disk['type'] != 'disk' or disk['path'] in roots:
            continue
        identity = disk.get('serial') or disk.get('wwn') or ''
        require(re.fullmatch(r'[A-Za-z0-9_.:+-]+', identity), 'missing/unsafe SERIAL or WWN')
        candidates = sorted(p for p, target in links.items() if target == disk['path'] and '-part' not in p)
        require(candidates and all(p.startswith('/dev/disk/by-id/') for p in candidates), 'missing by-id')
        require(not disk['ro'] and int(disk['size']) > 0, 'read-only or empty disk')
        if unused:
            require(not disk.get('children') and not disk.get('fstype') and
                    not any(disk.get('mountpoints') or []), 'disk is not unused')
        rows.append({'path': candidates[0], 'identity': identity, 'kernel': disk['path'],
                     'size': disk['size'], 'serial': disk.get('serial'), 'wwn': disk.get('wwn')})
    require(len(rows) == 3 and len({r['identity'] for r in rows}) == 3, 'expected three unique data disks')
    return sorted(rows, key=lambda r: r['path'])


def inventory(original, hosts):
    for name, row in hosts.items():
        line = (f"{name} ceph_hostname='{row['hostname']}' ceph_devices='" +
                ','.join(d['path'] for d in row['disks']) + "' ceph_device_ids='" +
                ','.join(d['identity'] for d in row['disks']) + "' ansible_python_interpreter=/usr/bin/python3.12")
        row['inventory_line'] = line
    sections = {'ceph': [hosts[h]['inventory_line'] for h in STORAGE], 'ceph_bootstrap': [STORAGE[0]],
                'ceph_mon': list(STORAGE[:3]), 'ceph_mgr': list(STORAGE[:2]),
                'ceph_osd': list(STORAGE), 'ceph_rgw': list(STORAGE[:2])}
    for name, lines in sections.items():
        pattern = r'(?ms)^\[' + name + r'\]\s*\n.*?(?=^\[|\Z)'
        require(len(re.findall(pattern, original)) == 1, 'missing or duplicate inventory group: ' + name)
        original = re.sub(pattern, '[' + name + ']\n' + '\n'.join(lines) + '\n\n', original)
    if not re.search(r'(?m)^ansible_python_interpreter=', original):
        original += '\nansible_python_interpreter=/usr/bin/python3.12\n'
    return original


def accepted_receipts(directory, data):
    """Validate completed stages against durable receipts, never journal alone."""
    receipts = {}
    for stage in STAGES:
        require(data['cases'].get(stage) == 'pass', 'unaccepted stage: ' + stage)
        attempt = next(a for a in reversed(data['attempts']) if a['stage'] == stage)
        require(attempt['status'] == 'pass', 'latest attempt did not pass: ' + stage)
        snapshot = directory / 'attempts' / Path(attempt['directory']).name / 'gate.py.txt'
        require(hashlib.sha256(snapshot.read_bytes()).hexdigest() == attempt['helper_sha256'], 'helper snapshot drift')
        matches = []
        for log in directory.glob(stage + '-*.log'):
            prefix = log.with_suffix('')
            # The durable supervisor starts immediately before the attempt.
            started = int(prefix.name.split('-')[-1]) / 1e9
            if not 0 <= attempt['started'] - started <= 30:
                continue
            text = log.read_text()
            require(prefix.with_suffix('.exit').read_text().strip() == '0' and
                    prefix.with_suffix('.finalized').read_text().strip() == '0', 'nonzero/incomplete durable receipt')
            require('CEPH_BY_ID_STAGE_PASS stage=' + stage in text and
                    'CEPH_BY_ID_REMOTE_EXIT rc=0' in text, 'stage success markers missing')
            if stage == 'final':
                require('CEPH_BY_ID_SCOPED_CLEAN_VERIFY_PASS' in text and
                        'CEPH_BY_ID_DELIVERY_PASS cases=7' in text, 'final acceptance markers missing')
            matches.append(prefix.name)
        require(len(matches) == 1, 'missing/ambiguous durable receipt: ' + stage)
        receipts[stage] = matches[0]
    return receipts


class Gate:
    def __init__(self, run_id):
        require(re.fullmatch(r'by-id-v1366-[A-Za-z0-9-]+', run_id), 'unsafe run ID')
        self.directory = STATE / run_id
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.journal = self.directory / 'journal.json'
        self.data = json.loads(self.journal.read_text()) if self.journal.exists() else {'run_id': run_id, 'cases': {}}
        self.logs = self.directory

    def product(self, label, step='08', extra=(), *, check=True):
        return run(['kubecli', 'setup', 'k8s-dev', step, *extra], timeout=7200, check=check,
                   log=self.logs / (label + '.log'))

    def ceph(self, *args, stdin=None):
        return remote(STORAGE[0], shlex.join(['/usr/local/sbin/cephadm', 'shell', '--', *args]),
                      stdin=stdin, timeout=180).stdout

    def kubectl(self, *args, stdin=None, check=True):
        return run([BASE / 'kube-bin/kubectl', '--kubeconfig', CLUSTER / 'kubectl.kubeconfig',
                    '--request-timeout=40s', *args], stdin=stdin, timeout=1000, check=check).stdout

    def config(self, changes):
        path = CLUSTER / 'config.yml'
        text = path.read_text()
        for key, value in changes.items():
            replacement = key + ': ' + json.dumps(value)
            text, count = re.subn(r'(?m)^' + re.escape(key) + r':[^\n]*', lambda m: replacement, text)
            require(count == 1, 'missing or duplicate config key: ' + key)
        require(not yaml.safe_load(text).get('ceph_allow_test_mappers', False), 'test exception configured')
        atomic(path, text)

    def probe(self, *, unused):
        hosts = {}
        for host in STORAGE:
            script = """import glob,json,os,subprocess,socket
def out(args):return subprocess.check_output(args,text=True).strip()
root=os.path.realpath(out(['findmnt','-n','-o','SOURCE','/']))
print(json.dumps({'hostname':socket.gethostname().split('.')[0],
 'boot_id':open('/proc/sys/kernel/random/boot_id').read().strip(),
 'roots':out(['lsblk','-srnp','-o','PATH',root]).splitlines(),
 'links':{p:os.path.realpath(p) for p in glob.glob('/dev/disk/by-id/*') if os.path.islink(p)},
 'devices':json.loads(out(['lsblk','-J','-b','-o','PATH,TYPE,SIZE,RO,FSTYPE,MOUNTPOINTS,SERIAL,WWN']))}))"""
            raw = remote(host, 'python3 -', stdin=script).stdout
            atomic(self.directory / ('probe-' + host + ('-unused' if unused else '-owned') + '.json'), raw)
            row = json.loads(raw)
            row['disks'] = disk_rows(row['devices'], row['links'], row['roots'], unused=unused)
            require(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]*', row['hostname']), 'unsafe hostname')
            hosts[host] = {k: row[k] for k in ('hostname', 'boot_id', 'disks')}
        require(len({r['hostname'] for r in hosts.values()}) == 6, 'duplicate hostname')
        require(len({d['identity'] for r in hosts.values() for d in r['disks']}) == 18, 'duplicate disk identity')
        return hosts

    def wait_clean(self):
        deadline = time.monotonic() + 1800
        while time.monotonic() < deadline:
            status = json.loads(self.ceph('ceph', 'status', '--format', 'json'))
            save(self.directory / 'ceph-status.json', status)
            osds = status['osdmap']['osdmap'] if 'osdmap' in status['osdmap'] else status['osdmap']
            states = status.get('pgmap', {}).get('pgs_by_state', [])
            if (osds['num_osds'] == 18 and osds['num_up_osds'] == 18 and osds['num_in_osds'] == 18
                    and states and all(pg_clean(x['state_name']) for x in states)
                    and status['health']['status'] == 'HEALTH_OK'):
                return status
            print('CEPH_BY_ID_WAIT_CLEAN ' + json.dumps({'health': status['health'], 'pgmap': status.get('pgmap', {})}), flush=True)
            time.sleep(10)
        raise TimeoutError('Ceph did not converge to 18 up/in OSDs and clean PGs')

    def snapshot(self):
        return {'fsid': self.ceph('ceph', 'fsid').strip(),
                'osds': json.loads(self.ceph('ceph', 'osd', 'dump', '--format', 'json'))['osds'],
                'hosts': self.probe(unused=False)}

    def prepare(self):
        require(CLUSTER.is_dir() and not (CLUSTER / 'kubectl.kubeconfig').exists(), 'expected prepared, uninstalled cluster')
        for name in ('hosts', 'config.yml'):
            backup = self.directory / ('original-' + name)
            if not backup.exists():
                atomic(backup, (CLUSTER / name).read_text())
        versions = run(['kubecli', 'version']).stdout
        require('kubeauto v0.1.10' in versions and 'v1.36.6' in versions, 'published product version mismatch')
        hosts = self.probe(unused=True)
        for host in STORAGE:
            remote(host, "test ! -e /etc/ceph/kubeauto-owned-fsid; test -z \"$(find /var/lib/ceph -mindepth 1 -maxdepth 1 -type d 2>/dev/null)\"")
        for host in COMPUTE:
            remote(host, 'test ! -d /var/lib/etcd/member; ! pgrep -x kubelet; test ! -e /etc/kubernetes/admin.conf')
        self.data['hosts'] = hosts
        images = {}
        for name, tag in [('ceph', 'v20.2.4'), ('ceph-prometheus', 'v3.6.0'),
                          ('ceph-alertmanager', 'v0.28.1'), ('ceph-node-exporter', 'v1.9.1'),
                          ('ceph-grafana', '12.3.1'), ('cephcsi', 'v3.17.2'),
                          ('csi-node-driver-registrar', 'v2.16.0'), ('csi-provisioner', 'v6.2.0'),
                          ('csi-attacher', 'v4.11.0'), ('csi-resizer', 'v2.1.0'),
                          ('csi-snapshotter', 'v8.5.0'), ('busybox', '1.37')]:
            source = 'hub.talkedu.cn/kubeauto/' + name + ':' + tag
            image = json.loads(run(['docker', 'image', 'inspect', source]).stdout)[0]
            request = urllib.request.Request('http://127.0.0.1:5000/v2/brinnatt/' + name + '/manifests/' + tag,
                      headers={'Accept': 'application/vnd.docker.distribution.manifest.v2+json'})
            with urllib.request.urlopen(request, timeout=20) as response:
                manifest = json.load(response)
                digest = response.headers.get('Docker-Content-Digest')
            require(manifest['config']['digest'] == image['Id'], 'cached Registry payload differs: ' + source)
            images[source] = {'image_id': image['Id'], 'registry_manifest': digest,
                              'upstream_repo_digests': image.get('RepoDigests', [])}
        save(self.directory / 'cached-image-identities.json', images)
        for host in dict.fromkeys(STORAGE + COMPUTE):
            remote(host, 'test -x /usr/bin/python3.12 || dnf install -y python3.12', timeout=1200,
                   log=self.directory / ('python-preflight-' + host + '.log'))
        for host in STORAGE:
            remote(host, "install -d -m 0755 /etc/containers/registries.conf.d; "
                   "printf '%s\\n' '[[registry]]' 'location=\"192.168.122.243:5000\"' 'insecure=true' "
                   "> /etc/containers/registries.conf.d/kubeauto-by-id-local-cache.conf")
        atomic(CLUSTER / 'hosts', inventory((CLUSTER / 'hosts').read_text(), hosts))
        self.config({'CLUSTER_NAME': 'k8s-dev', 'ceph_install': 'yes', 'ceph_csi_install': 'no',
                     'ceph_public_network': '192.168.122.0/24', 'ceph_cluster_network': '',
                     'ceph_replication_size': 3, 'ceph_container_runtime': 'podman'})
        settings = yaml.safe_load((CLUSTER / 'config.yml').read_text())
        self.config({key: value.replace('hub.talkedu.cn/kubeauto/', CONTROL + ':5000/brinnatt/')
                     for key, value in settings.items() if key in
                     ('ceph_image', 'ceph_prometheus_image', 'ceph_alertmanager_image',
                      'ceph_node_exporter_image', 'ceph_grafana_image')})
        save(self.directory / 'disk-allowlist.json', hosts)
        # Pin the installed customer payload, not the developer checkout.
        files = [Path('/usr/local/bin/kubecli'), BASE / 'extra-bin/cephadm']
        files += sorted((BASE / 'roles/ceph').rglob('*'))
        self.data['product_sha256'] = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in files if p.is_file()}
        self.data['versions'] = versions

    def reject(self):
        original = (CLUSTER / 'hosts').read_text()
        identity = self.data['hosts'][STORAGE[0]]['disks'][0]['identity']
        try:
            atomic(CLUSTER / 'hosts', original.replace("ceph_device_ids='" + identity,
                                                       "ceph_device_ids='WRONG-IDENTITY", 1))
            result = self.product('expected-identity-rejection', check=False)
            require(result.returncode != 0 and 'WRONG-IDENTITY' in result.stdout
                    and 'Verify every declared disk identity and unused state' in result.stdout
                    and ('fatal:' in result.stdout or '[ERROR]' in result.stdout), 'identity rejection was not proven')
            for host in STORAGE:
                remote(host, 'test ! -e /etc/ceph/kubeauto-owned-fsid')
        finally:
            atomic(CLUSTER / 'hosts', original)
        after = self.probe(unused=True)
        require({h: r['disks'] for h, r in after.items()} ==
                {h: r['disks'] for h, r in self.data['hosts'].items()}, 'negative test changed disk state')

    def install(self):
        self.product('install-ceph', '08')
        self.wait_clean()
        self.data['initial'] = self.snapshot()

    def idempotence(self):
        self.product('idempotence-ceph', '08')
        self.wait_clean()
        after = self.snapshot()
        require(after['fsid'] == self.data['initial']['fsid'], 'FSID changed')
        require([(r['osd'], r['uuid']) for r in after['osds']] ==
                [(r['osd'], r['uuid']) for r in self.data['initial']['osds']], 'OSD identity drift')
        save(self.directory / 'after-idempotence.json', after)

    def clients(self):
        # Official Charts require one provisioner replica per schedulable host.
        # This prepared topology has two workers and cordoned control planes.
        self.config({'ceph_csi_install': 'yes', 'ceph_csi_provisioner_replicas': 2})
        existing = []
        if (CLUSTER / 'kubectl.kubeconfig').exists():
            existing = json.loads(self.kubectl('get', 'nodes', '-o', 'json'))['items']
        ready = lambda nodes: len(nodes) == 4 and all(n['status']['nodeInfo']['kubeletVersion'] == 'v1.36.6'
                and any(c['type'] == 'Ready' and c['status'] == 'True' for c in n['status']['conditions'])
                for n in nodes)
        self.product('install-kubernetes-csi', '08' if ready(existing) else '90')
        nodes = json.loads(self.kubectl('get', 'nodes', '-o', 'json'))['items']
        require(ready(nodes), 'Kubernetes exact version/Ready mismatch')
        self.data['nodes'] = {n['metadata']['name']: n['status']['addresses'] for n in nodes}
        require(not json.loads(self.kubectl('get', 'namespace', '-o', 'json'))['items'] == [], 'API unavailable')
        existing = self.kubectl('get', 'namespace', NAMESPACE, '-o', 'name', check=False)
        require('namespace/' not in existing, 'foreign qualification namespace')
        docs = [{'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': NAMESPACE,
                 'labels': {'kubeauto.io/owner': self.data['run_id']}}}]
        for name, storage_class, mode in [('rbd-data', 'ceph-rbd', 'ReadWriteOnce'), ('cephfs-data', 'cephfs', 'ReadWriteMany')]:
            docs.append({'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': {'name': name, 'namespace': NAMESPACE},
                         'spec': {'accessModes': [mode], 'storageClassName': storage_class,
                                  'resources': {'requests': {'storage': '1Gi'}}}})
        docs.append(self.client_manifest())
        self.kubectl('apply', '-f', '-', stdin=yaml.safe_dump_all(docs))
        self.kubectl('-n', NAMESPACE, 'wait', '--for=condition=Ready', 'pod/storage-client', '--timeout=15m')
        marker = self.data['run_id']
        self.kubectl('-n', NAMESPACE, 'exec', 'storage-client', '--', 'sh', '-ceu',
                     "printf %s '" + marker + "' | tee /rbd/marker /cephfs/marker >/dev/null; sync")
        self.data['data_sha256'] = hashlib.sha256(marker.encode()).hexdigest()
        self.verify_data()
        save(self.directory / 'pvc-identities.json', json.loads(self.kubectl('-n', NAMESPACE, 'get', 'pvc', '-o', 'json')))

    def client_manifest(self):
        return {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': 'storage-client', 'namespace': NAMESPACE},
                'spec': {'nodeSelector': {'kubernetes.io/hostname': 'worker-01'}, 'containers': [{'name': 'client',
                 'image': 'registry.talkschool.cn:5000/brinnatt/busybox:1.37', 'command': ['sh', '-c', 'sleep 86400'],
                 'volumeMounts': [{'name': n, 'mountPath': '/' + n} for n in ('rbd', 'cephfs')]}],
                 'volumes': [{'name': n, 'persistentVolumeClaim': {'claimName': p}}
                             for n, p in [('rbd', 'rbd-data'), ('cephfs', 'cephfs-data')]]}}

    def verify_data(self):
        text = self.kubectl('-n', NAMESPACE, 'exec', 'storage-client', '--', 'sha256sum', '/rbd/marker', '/cephfs/marker')
        rows = text.splitlines()
        require(len(rows) == 2 and all(r.split()[0] == self.data['data_sha256'] for r in rows), 'RBD/CephFS hash mismatch')
        print('CEPH_BY_ID_RBD_CEPHFS_HASH_PASS ' + text.strip(), flush=True)

    def reboot(self):
        self.wait_clean()
        host = STORAGE[0]
        current = self.snapshot()
        baseline = self.directory / 'before-reboot.json'
        if baseline.exists():
            before = json.loads(baseline.read_text())
        else:
            previous_failure = any(a['stage'] == 'reboot' and a.get('status') == 'fail'
                                   for a in self.data.get('attempts', []))
            before = self.data['initial'] if previous_failure else current
            save(baseline, before)
        if current['hosts'][host]['boot_id'] == before['hosts'][host]['boot_id']:
            remote(host, "systemd-run --unit=kubeauto-ceph-by-id-reboot --on-active=3 /usr/bin/systemctl reboot")
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                time.sleep(10)
                result = remote(host, 'cat /proc/sys/kernel/random/boot_id', check=False)
                if result.returncode == 0 and result.stdout.strip() != before['hosts'][host]['boot_id']:
                    break
            else:
                raise TimeoutError('storage node did not reboot and return')
        else:
            print('CEPH_BY_ID_RESUME_COMPLETED_REBOOT host=' + host, flush=True)
        self.wait_clean()
        after = self.snapshot()
        require(after['fsid'] == before['fsid'], 'FSID drift after reboot')
        require([(r['osd'], r['uuid']) for r in after['osds']] ==
                [(r['osd'], r['uuid']) for r in before['osds']], 'OSD drift after reboot')
        require(after['hosts'][host]['disks'] == before['hosts'][host]['disks'], 'by-id/serial drift after reboot')
        self.kubectl('-n', NAMESPACE, 'delete', 'pod', 'storage-client', '--wait=true')
        self.kubectl('apply', '-f', '-', stdin=yaml.safe_dump(self.client_manifest()))
        self.kubectl('-n', NAMESPACE, 'wait', '--for=condition=Ready', 'pod/storage-client', '--timeout=15m')
        self.verify_data()
        self.product('post-reboot-ceph', '08')
        self.wait_clean()
        save(self.directory / 'after-reboot.json', after)

    def final(self):
        self.verify_data()
        namespace = json.loads(self.kubectl('get', 'namespace', NAMESPACE, '-o', 'json'))
        require(namespace['metadata']['labels']['kubeauto.io/owner'] == self.data['run_id'], 'namespace ownership mismatch')
        claims = json.loads((self.directory / 'pvc-identities.json').read_text())['items']
        volumes = [p['spec']['volumeName'] for p in claims]
        require(len(volumes) == 2 and len(set(volumes)) == 2, 'expected two recorded qualification volumes')
        for claim in claims:
            volume = json.loads(self.kubectl('get', 'pv', claim['spec']['volumeName'], '-o', 'json'))
            require(volume['spec']['claimRef']['uid'] == claim['metadata']['uid'] and
                    volume['spec']['persistentVolumeReclaimPolicy'] == 'Delete', 'qualification PV ownership/reclaim mismatch')
        self.kubectl('delete', 'namespace', NAMESPACE, '--wait=true', '--timeout=10m')
        for volume in volumes:
            self.kubectl('wait', '--for=delete', 'pv/' + volume, '--timeout=10m')
        save(self.directory / 'fixture-cleanup.json', {'namespace': NAMESPACE, 'deleted_pvs': volumes})
        self.wait_clean()
        for host in STORAGE:
            remote(host, "test -z \"$(find /dev/mapper -maxdepth 1 -name 'kubeauto-ceph-*')\"")
        remote(STORAGE[0], "test \"$(systemctl show -p LoadState --value kubeauto-ceph-by-id-reboot.service)\" = not-found; "
               "test \"$(systemctl show -p LoadState --value kubeauto-ceph-by-id-reboot.timer)\" = not-found")
        text = (CLUSTER / 'hosts').read_text() + (CLUSTER / 'config.yml').read_text()
        require('ceph_allow_test_mappers' not in text and '/dev/mapper/kubeauto-ceph-' not in text, 'test exception residue')
        for path, digest in self.data['product_sha256'].items():
            require(hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest, 'published product input changed: ' + path)
        require(self.data['product_sha256']['/usr/local/bin/kubecli'] == PUBLISHED_KUBECLI_SHA256,
                'installed CLI is not the accepted v0.1.10 amd64 release')
        self.data['retained'] = {'cluster': str(CLUSTER), 'reason': 'user-prepared deployment retained healthy; only qualification fixtures removed'}
        for name, args in {
            'ceph-osd-tree': ('osd', 'tree'), 'ceph-quorum': ('quorum_status',),
            'ceph-versions': ('versions',), 'ceph-orch-daemons': ('orch', 'ps', '--refresh'),
        }.items():
            observed = json.loads(self.ceph('ceph', *args, '--format', 'json'))
            if name == 'ceph-orch-daemons':
                require(observed and all(d['status_desc'] == 'running' and
                        not d.get('pending_daemon_config', False) for d in observed), 'daemon reconciliation incomplete')
            save(self.directory / (name + '.json'), observed)
        for resource in ('nodes', 'storageclass'):
            save(self.directory / ('kubernetes-' + resource + '.json'), json.loads(self.kubectl('get', resource, '-o', 'json')))
        save(self.directory / 'csi-pods.json', json.loads(self.kubectl('-n', 'ceph-csi', 'get', 'pods', '-o', 'json')))
        atomic(self.directory / 'accepted-hosts', (CLUSTER / 'hosts').read_text())
        atomic(self.directory / 'accepted-config.yml', (CLUSTER / 'config.yml').read_text())
        print('CEPH_BY_ID_SCOPED_CLEAN_VERIFY_PASS', flush=True)

    def execute(self, stage):
        index = STAGES.index(stage)
        require(all(self.data['cases'].get(s) == 'pass' for s in STAGES[:index]), 'stage prerequisites incomplete')
        require(self.data['cases'].get(stage) != 'pass', 'accepted stage must not be repeated')
        print(f'CEPH_BY_ID_STAGE_BEGIN stage={stage} run_id={self.data["run_id"]}', flush=True)
        self.logs = self.directory / 'attempts' / (stage + '-' + str(time.time_ns()))
        self.logs.mkdir(parents=True, mode=0o700)
        atomic(self.logs / 'gate.py.txt', Path(__file__).read_text())
        attempts = self.data.setdefault('attempts', [])
        attempt = {'stage': stage, 'directory': str(self.logs), 'started': time.time(),
                   'helper_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
        attempts.append(attempt)
        try:
            getattr(self, stage)()
            self.data['cases'][stage] = 'pass'
        except Exception:
            self.data['cases'][stage] = 'fail'
            if stage == 'prepare':
                for name in ('hosts', 'config.yml'):
                    backup = self.directory / ('original-' + name)
                    if backup.exists():
                        atomic(CLUSTER / name, backup.read_text())
            raise
        finally:
            attempt['status'] = self.data['cases'][stage]
            attempt['finished'] = time.time()
            save(self.journal, self.data)
        print('CEPH_BY_ID_STAGE_PASS stage=' + stage, flush=True)
        if stage == 'final':
            print('CEPH_BY_ID_DELIVERY_PASS cases=7', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', choices=STAGES + ('status',), required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--remote', action='store_true')
    parser.add_argument('--evidence-dir', type=Path)
    args = parser.parse_args()
    if args.remote:
        if args.stage == 'status':
            directory = STATE / args.run_id
            data = json.loads((directory / 'journal.json').read_text())
            print(json.dumps(data, ensure_ascii=False, indent=2))
            print(json.dumps({'accepted_receipts': accepted_receipts(directory, data)}, indent=2))
            print('CEPH_BY_ID_ACCEPTED_EVIDENCE_PASS')
            return
        with open('/var/lock/kubeauto-ceph-by-id.lock', 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            Gate(args.run_id).execute(args.stage)
        return
    require(args.evidence_dir is not None, 'external evidence directory required')
    args.evidence_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if args.stage == 'status':
        print(remote(CONTROL, shlex.join(['python3', str(STATE / 'gate.py'), '--remote', '--stage', 'status', '--run-id', args.run_id])).stdout)
        return
    with leases() as guardians:
        if args.stage == 'prepare':
            run(['bash', str(Path(__file__).with_name('lab-control-ssh-bootstrap.sh')), 'root@' + CONTROL,
                 *('root@' + h for h in dict.fromkeys(STORAGE + COMPUTE))], timeout=180)
        remote(CONTROL, 'install -d -m 0700 ' + str(STATE))
        run(['scp', '-o', 'BatchMode=yes', str(Path(__file__)), 'root@' + CONTROL + ':' + str(STATE / 'gate.py')])
        run(['scp', '-o', 'BatchMode=yes', str(Path(__file__).with_name('run-durable-gate.sh')),
             'root@' + CONTROL + ':' + str(STATE / 'run-durable-gate.sh')])
        command = shlex.join(['python3', '-u', str(STATE / 'gate.py'), '--remote', '--stage', args.stage, '--run-id', args.run_id])
        prefix = STATE / args.run_id / (args.stage + '-' + str(time.time_ns()))
        remote(CONTROL, 'install -d -m 0700 ' + str(prefix.parent) + '; nohup bash ' + str(STATE / 'run-durable-gate.sh') +
               ' ' + str(prefix) + ' CEPH_BY_ID_REMOTE_EXIT ' + command + ' >' + str(prefix) + '.log 2>&1 </dev/null &')
        deadline = time.monotonic() + 14400
        try:
            while time.monotonic() < deadline:
                require(all(p.poll() is None for p in guardians), 'shared lease guardian stopped')
                probe = remote(CONTROL, 'if test -f ' + str(prefix) + '.finalized; then cat ' + str(prefix) +
                               '.exit ' + str(prefix) + '.finalized; else echo running; fi').stdout.strip()
                if probe != 'running':
                    require(probe == '0\n0', 'remote durable stage failed: ' + str(prefix))
                    break
                print('CEPH_BY_ID_SUPERVISOR stage=' + args.stage + ' log=' + str(prefix) + '.log', flush=True)
                time.sleep(15)
            else:
                raise TimeoutError('remote stage timed out; preserve durable state and inspect before continuation')
        finally:
            run(['scp', '-q', '-r', '-o', 'BatchMode=yes', 'root@' + CONTROL + ':' + str(STATE / args.run_id),
                 str(args.evidence_dir)], timeout=180)
        text = (args.evidence_dir / args.run_id / (prefix.name + '.log')).read_text()
        print(text[-2400:])
        require('CEPH_BY_ID_STAGE_PASS stage=' + args.stage in text, 'remote success marker missing')


if __name__ == '__main__':
    main()
