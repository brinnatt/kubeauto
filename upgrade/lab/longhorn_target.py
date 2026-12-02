"""Bounded Longhorn practice on the existing 1.36.6 lab; never the old full gate.

Reuse the delivery runner's bounded subprocesses and durable shell supervisor.
Historical GA records are inputs, never rewritten as this run's observations.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import hashlib
import inspect
import importlib.util
import json
import os
from pathlib import Path
import re
import select
import signal
import secrets
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import yaml

ROOT = Path(__file__).resolve().parents[2]


def helper(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'), ROOT / 'tests/helpers' / name)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def product_module():
    spec = importlib.util.spec_from_file_location('target_longhorn_product', ROOT / 'roles/longhorn/files/longhorn.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


base = helper('ceph_production_by_id.py')
run, save, atomic, require = base.run, base.save, base.atomic, base.require
CONTROL = '192.168.122.243'
V1 = ('192.168.122.135', '192.168.122.40', '192.168.122.72')
V2 = ('192.168.47.146', '192.168.47.147', '192.168.47.148')
CEPH = base.STORAGE
COMPUTE = base.COMPUTE
HOSTS = tuple(dict.fromkeys(COMPUTE + CEPH + V2))
CLUSTER = '/usr/local/kubeauto/clusters/k8s-dev'
FSID = 'dd3cc2c2-836f-40d3-9802-aa3a8bde75bc'
NS = 'longhorn-system'
DATA = '/data/longhorn'
STAGES = ('inventory', 'artifacts', 'v1install', 'prepare', 'install', 'rwo', 'rwx', 'snapshot',
          'linked', 'fault', 'maintenance', 'backup', 'final')
STORAGE_NAMES = {ip: 'lh-v1-' + str(i + 1) for i, ip in enumerate(V1)} | {
    ip: 'lh-v2-' + str(i + 1) for i, ip in enumerate(V2)}
CLIENT = 'brinnatt/redis-documentation-client:3.11.17-redis6.4.0-cli8.10.2'
MINIO = 'brinnatt/minio:RELEASE.2025-04-08T15-41-24Z'


def artifact_records():
    release = yaml.safe_load((ROOT / 'upgrade/v1.36.6/release.yaml').read_text())
    component = next(row for row in release['component_decisions'] if row['component_id'] == 'longhorn')
    needed = {'brinnatt/' + name + ':' + tag for name, tag in component['target_pins']['images'].items()}
    needed |= {'brinnatt/snapshot-controller:v8.6.0', CLIENT, MINIO}
    records = []
    for filename in ('longhorn-publication-first-attempt', 'longhorn-remaining-nine-publication',
                     'longhorn-instance-manager-publication'):
        data = json.loads((ROOT / 'upgrade/v1.34.13/evidence' / (filename + '.json')).read_text())
        records.extend(data.get('release_records', data.get('accepted_records', [])))
    for filename in ('longhorn-images-20261021', 'mongodb-support-images-20261015',
                     'redis-documentation-client-images-20261014'):
        records.extend(json.loads((ROOT / 'tests/evidence' / (filename + '.json')).read_text())['images'])
    selected = {r['key']: r for r in records if r['key'] in needed}
    require(set(selected) == needed and len(needed) == 16, 'incomplete finite artifact set')
    # The target's accepted dual-registry readback is newer than the original
    # middleware publication. A historical digest is not a rebuild trigger.
    readback_path = ROOT / 'upgrade/v1.36.6/evidence/consumer-readback-plan.json'
    readback = json.loads(readback_path.read_text())
    require(readback['mode'] == 'readback' and readback['mutation'] == 'none', 'readback changed mode')
    for row in readback['observed']:
        key = row['row']['image'] + ':' + row['row']['tag']
        if key in selected:
            require(row['talkedu'] == row['dockerhub'], 'target registries differ: ' + key)
            selected[key] = selected[key] | row['talkedu'] | {
                'target_readback': 'upgrade/v1.36.6/evidence/consumer-readback-plan.json',
                'target_readback_sha256': hashlib.sha256(readback_path.read_bytes()).hexdigest()}
    return selected


def manifest(repository, tag):
    """Use the control's existing pull credential; no secret leaves that host."""
    require(re.fullmatch(r'[a-z0-9-]+', repository) and
            re.fullmatch(r'[A-Za-z0-9_.:-]+', tag), 'unsafe image reference')
    script = r'''
import hashlib,json,re,sys,urllib.request,urllib.parse,urllib.error
from pathlib import Path
repository,tag=sys.argv[1:]
url='https://hub.talkedu.cn/v2/kubeauto/'+repository+'/manifests/'+tag
accept='application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json'
request=urllib.request.Request(url,headers={'Accept':accept})
try:
 response=urllib.request.urlopen(request,timeout=30)
except urllib.error.HTTPError as error:
 if error.code!=401:raise
 challenge=dict(re.findall(r'([a-z]+)="([^"]+)"',error.headers['WWW-Authenticate']))
 assert challenge['realm']=='https://hub.talkedu.cn/service/token'
 auth=json.loads(Path('/root/.docker/config.json').read_text())['auths']['hub.talkedu.cn']['auth']
 token_url=challenge['realm']+'?'+urllib.parse.urlencode({'service':challenge['service'],'scope':challenge['scope']})
 token_request=urllib.request.Request(token_url,headers={'Authorization':'Basic '+auth})
 with urllib.request.urlopen(token_request,timeout=30) as result:token=json.load(result)['token']
 request.add_header('Authorization','Bearer '+token)
 response=urllib.request.urlopen(request,timeout=30)
with response:
 raw=response.read(); digest='sha256:'+hashlib.sha256(raw).hexdigest()
 assert digest==response.headers.get('Docker-Content-Digest',digest)
 print(json.dumps({'manifest':json.loads(raw),'digest':digest}))
'''
    data = json.loads(remote(CONTROL, shlex.join(['python3.12', '-', repository, tag]), stdin=script).stdout)
    return data['manifest'], data['digest']


def remote(host, command, **kwargs):
    require(host in HOSTS + ('192.168.122.2',), 'foreign host')
    return run(base.SSH + ['root@' + host, command], **kwargs)


@contextmanager
def leases(engine=None):
    # Same cross-control locks as the original Longhorn/Ceph runners, plus
    # per-host locks on the V2 pool shared with Ceph OS qualification.
    guardians = {}
    try:
        hosts = V2 if engine == 'v2' else ((CONTROL, '192.168.122.2') if engine == 'v1' else (CONTROL, '192.168.122.2', *V2))
        def acquire(host):
            names = ('ceph-priority', 'ceph-compute', 'redis-core-pool') if host not in V2 else ('storage-lab',)
            command = 'set -eu; ' + ''.join(
                f'exec {9-i}>/var/lock/kubeauto-{name}.lock; flock -n {9-i}; '
                for i, name in enumerate(names)) + 'echo LONGHORN_TARGET_LEASE_READY; cat >/dev/null'
            process = subprocess.Popen(base.SSH + ['root@' + host, command], stdin=subprocess.PIPE,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            guardians[host] = process
            ready, _, _ = select.select([process.stdout], [], [], 25)
            require(ready and process.stdout.readline().strip() == 'LONGHORN_TARGET_LEASE_READY',
                    'lease unavailable: ' + host)
        def renew(host, proof):
            require(engine == 'v2' and host in guardians and host == proof['host'], 'foreign reboot lease')
            require(proof['old_boot_id'] != proof['new_boot_id'], 'lease renewal requires reboot')
            current = remote(host, 'cat /etc/machine-id /proc/sys/kernel/random/boot_id').stdout.splitlines()
            require(current == [proof['machine_id'], proof['new_boot_id']], 'reboot lease identity changed')
            old = guardians[host]
            require(old.poll() is not None, 'previous reboot lease still active')
            old.stdin.close()
            old.stdout.close()
            old.stderr.close()
            acquire(host)
        for host in hosts:
            acquire(host)
        yield renew
        require(all(p.poll() is None for p in guardians.values()), 'lease guardian stopped')
    finally:
        for process in guardians.values():
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=10)


def admit_disk(probe, *, serial=None):
    """Only a whole, writable, non-root disk with an actual stable identity."""
    candidates = []
    for d in probe['disks']['blockdevices']:
        if d['type'] != 'disk' or not d.get('serial') or d['name'] in ('sda', 'vda'):
            continue
        if serial and d['serial'] != serial:
            continue
        links = sorted(p for p, target in probe['by_id'].items()
                       if target == '/dev/' + d['name'] and '-part' not in p and
                       Path(p).name.startswith(('virtio-', 'wwn-', 'scsi-', 'ata-', 'nvme-')))
        require(links and not d['ro'] and int(d['size']) == 100 * 1024**3,
                'unexpected data disk identity/size')
        candidates.append({'path': links[0], 'kernel': '/dev/' + d['name'],
                           'identity': d['serial'], 'wwn': d.get('wwn'), 'size': d['size']})
    require(len(candidates) == 1, 'expected exactly one selected data disk')
    return candidates[0]


def maintenance_idle(engines, snapshots):
    # Reuse the accepted integrity gate's native status flags. In 1.12.2,
    # V2 purge must finish before a node/Instance Manager is restarted.
    return (not any(s['metadata'].get('deletionTimestamp') for s in snapshots) and
            not any(e.get('status', {}).get('isExpanding') or any(
                row.get(flag) or row.get('error')
                for field, flag in (('rebuildStatus', 'isRebuilding'),
                                    ('purgeStatus', 'isPurging'), ('restoreStatus', 'isRestoring'))
                for row in (e.get('status', {}).get(field) or {}).values()) for e in engines))


def core_resume_args(logs):
    for log in reversed(logs):
        if 'fatal: [192.168.47.147]' not in log:
            continue
        if 'Failed to connect to system scope bus' in log:
            return ['--limit', '192.168.47.147,localhost', '--start-at-task', '"enable master service on startup"']
        if 'Hash Sum mismatch' in log:
            return ['--limit', '192.168.47.147,localhost', '--start-at-task', '"update apt cache"']
    return []


def endpoint_rule_program():
    # Calico owns the leading filter jump and can move it before a foreign
    # DROP. The mangle POSTROUTING hook still sees this exact Pod endpoint
    # after filter accepts it; its native chain returns without accepting it.
    program = helper('longhorn-v1-storage-faults.py').rule_program()
    return program.replace("chains=('OUTPUT','INPUT') if r['host_network'] else ('FORWARD','FORWARD')",
                           "assert not r['host_network']; chains=('POSTROUTING','POSTROUTING')").replace(
                               "'-t','filter'", "'-t','mangle'")



class Gate:
    def __init__(self, directory, run_id, engine=None):
        require(re.fullmatch(r'longhorn-v1366-[a-z0-9-]+', run_id), 'unsafe run ID')
        self.engine = engine
        self.parent_directory = Path(directory).resolve()
        self.directory = self.parent_directory / 'engines' / engine if engine else self.parent_directory
        self.control = V2[0] if engine == 'v2' else CONTROL
        self.cluster_name = 'longhorn-v2-practice' if engine == 'v2' else 'k8s-dev'
        self.cluster = '/usr/local/kubeauto/clusters/' + self.cluster_name
        self.stages = (('prepare', 'install', 'rwo', 'rwx', 'snapshot', 'linked', 'fault', 'maintenance', 'backup', 'final')
                       if engine == 'v2' else ('install', 'rwo', 'rwx', 'snapshot', 'fault', 'maintenance', 'backup', 'final')) if engine else STAGES
        require(not self.directory.is_relative_to(ROOT), 'raw evidence must be outside daily checkout')
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.directory / 'journal.json'
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
        elif engine:
            parent = json.loads((self.parent_directory / 'journal.json').read_text())
            self.data = dict(parent) if engine == 'v1' else {'run_id': run_id, 'disks': parent['disks']}
            self.data.update(cases={}, attempts=[], engine=engine, parent_evidence_root=str(self.parent_directory))
            for filename in ('inventory.json', 'artifact-identities.json', 'original-config.yml', 'original-hosts'):
                shutil.copy2(self.parent_directory / filename, self.directory / filename)
        else:
            self.data = {'run_id': run_id, 'cases': {}, 'attempts': []}
        require(self.data['run_id'] == run_id, 'run ID differs')

    def pools(self):
        return [(self.engine, V1 if self.engine == 'v1' else V2)] if self.engine else [('v1', V1), ('v2', V2)]

    def persist(self):
        save(self.path, self.data)

    def kubectl(self, *args, stdin=None, check=True, timeout=300):
        return remote(self.control, shlex.join(['kubectl', '--kubeconfig=' + self.cluster + '/kubectl.kubeconfig',
                      '--request-timeout=40s', *args]), stdin=stdin, check=check, timeout=timeout)

    def get(self, kind, name='', namespace=''):
        args = ['get', kind]
        if name:
            args += [name, '--ignore-not-found']
        if namespace:
            args += ['-n', namespace]
        result = self.kubectl(*args, '-o', 'json').stdout
        return json.loads(result) if result.strip() else None

    def read(self, path):
        return remote(self.control, 'cat -- ' + shlex.quote(path)).stdout

    def write(self, path, content):
        script = ('set -eu; umask 077; cat > ' + shlex.quote(path + '.longhorn-part') +
                  '; mv -- ' + shlex.quote(path + '.longhorn-part') + ' ' + shlex.quote(path))
        remote(self.control, script, stdin=content)

    def config(self, changes):
        content = yaml.safe_load(self.read(self.cluster + '/config.yml'))
        content.update(changes)
        self.write(self.cluster + '/config.yml', yaml.safe_dump(content, sort_keys=False))

    def product(self, label, *args):
        args = [self.cluster_name if a == 'k8s-dev' else a for a in args]
        prefix = ['kubecli']
        if self.data.get('source_runtime'):
            source = self.data['source_runtime']
            prefix = ['env', 'PYTHONPATH=' + source + '/runtime:' + source,
                      'PYTHONDONTWRITEBYTECODE=1', 'KUBEAUTO_LOG_DIR=' + source + '/logs',
                      'python3.12', source + '/kubecli.py']
        return remote(self.control, shlex.join([*prefix, *args]), timeout=10800,
                      log=self.logs / (label + '.log'))

    def source_runtime(self):
        """Qualify the proven Python compatibility fix through the real source CLI.

        Preserve the released ELF; this does not publish a replacement binary.
        """
        import tarfile
        source = '/usr/local/kubeauto/longhorn-practice-source'
        names = ['kubecli.py', 'common', 'controller', 'model', 'service', 'conf', 'roles',
                 'playbooks', 'upgrade/product', 'upgrade/v1.36.6/artifact-pins.json']
        paths = sorted({p for name in names for p in
                        ([ROOT / name] if (ROOT / name).is_file() else (ROOT / name).rglob('*'))
                        if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc'})
        identities = {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
        expected = {'run_id': self.data['run_id'], 'files': identities}
        wheels = self.parent_directory / 'source-runtime/wheels'
        require(list(wheels.glob('pip-25.3-*.whl')), 'pinned source runtime wheel cache is required')
        package = self.logs / 'source-runtime.tgz'
        with tarfile.open(package, 'w:gz') as archive:
            for path in paths:
                archive.add(path, arcname=str(path.relative_to(ROOT)), recursive=False)
            archive.add(ROOT / 'requirements', arcname='requirements', recursive=False)
            for wheel in sorted(wheels.glob('*.whl')):
                archive.add(wheel, arcname='wheels/' + wheel.name, recursive=False)
        owner = {'run_id': self.data['run_id']}
        script = ("import pathlib,json; p=pathlib.Path(" + repr(source) + "); "
                  "o=p/'owner.json'; assert not p.is_symlink(); "
                  "assert not p.exists() or (o.is_file() and json.loads(o.read_text())==" + repr(owner) + "); "
                  "p.mkdir(exist_ok=True,mode=0o700); o.write_text(json.dumps(" + repr(owner) + "))")
        remote(self.control, 'python3 -c ' + shlex.quote(script))
        run(['bash', '-o', 'pipefail', '-c', shlex.join(['cat', str(package)]) + ' | ' +
             shlex.join(base.SSH + ['root@' + self.control, 'tar -xzf - -C ' + source])],
            timeout=600, log=self.logs / 'source-transfer.log')
        transferred = identities | {'wheels/' + p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                    for p in wheels.glob('*.whl')}
        actual = remote(self.control, shlex.join(['sha256sum', *[source + '/' + n for n in transferred]])).stdout
        require({n.removeprefix(source + '/'): d for d, n in
                 (line.split(maxsplit=1) for line in actual.splitlines())} == transferred, 'source CLI transfer differs')
        command = ('PYTHONPATH=' + source + '/wheels/pip-25.3-py3-none-any.whl python3.12 -m pip install '
                   '--no-index --find-links=' + source + '/wheels --target=' + source + '/runtime -r ' +
                   source + '/requirements')
        if not self.data.get('source_runtime'):
            remote(self.control, command, timeout=600, log=self.logs / 'source-dependencies.log')
        for name in ('longhorn.py', 'block-check.py'):
            target = '/usr/local/kubeauto/roles/longhorn/files/' + name
            current = hashlib.sha256(self.read(target).encode()).hexdigest()
            old = run(['git', 'show', 'HEAD:roles/longhorn/files/' + name]).stdout
            require(current in (hashlib.sha256(old.encode()).hexdigest(), identities['roles/longhorn/files/' + name]),
                    'foreign deployed Longhorn source')
            self.write(target, (ROOT / 'roles/longhorn/files' / name).read_text())
        save(self.directory / 'source-runtime.json', expected)
        self.data['source_runtime'] = source
        self.persist()

    def identity(self):
        uid = self.get('namespace', 'kube-system')['metadata']['uid']
        if self.data.get('cluster_uid'):
            require(uid == self.data['cluster_uid'], 'Kubernetes cluster replaced')
        require(remote(self.control, 'sha256sum /usr/local/bin/kubecli').stdout.split()[0] ==
                base.PUBLISHED_KUBECLI_SHA256, 'published kubecli differs')
        nodes = self.get('nodes')['items']
        require(all(n['status']['nodeInfo']['kubeletVersion'] == 'v1.36.6' for n in nodes),
                'unexpected Kubernetes version')
        return uid

    def inventory(self):
        self.data['cluster_uid'] = self.identity()
        require(not self.get('pv')['items'], 'existing PV consumer prevents Ceph retirement')
        require(not self.get('namespace', NS), 'foreign Longhorn namespace')
        probe_module = helper('longhorn-v2-pool.py')
        probes = {}
        for ip in CEPH + V2:
            # Rocky's default python3 is 3.9; the current Ansible host
            # interpreter was already installed by the accepted Ceph run.
            interpreter = 'python3' if ip in V2 else 'python3.12'
            probes[ip] = json.loads(remote(ip, interpreter + ' -', stdin=probe_module.PROBE).stdout)
            print('LONGHORN_TARGET_INVENTORY host=' + ip, flush=True)
        for ip in V2:
            result = probe_module.assess(probes[ip])
            require(not result['blockers'], 'V2 host qualification: ' + ip + ' ' + str(result['blockers']))
        disks = {ip: admit_disk(probes[ip], serial='serial-ceph-0' + str(i+1) + '-d1')
                 for i, ip in enumerate(V1)}
        disks.update({ip: admit_disk(probes[ip]) for ip in V2})
        save(self.directory / 'inventory.json', probes)
        save(self.directory / 'disk-allowlist.json', disks)
        self.data['disks'] = disks
        self.data['original_config_sha256'] = hashlib.sha256(self.read(self.cluster + '/config.yml').encode()).hexdigest()
        atomic(self.directory / 'original-config.yml', self.read(self.cluster + '/config.yml'))
        atomic(self.directory / 'original-hosts', self.read(self.cluster + '/hosts'))
        self.persist()

    def artifacts(self):
        records = artifact_records()
        path = self.directory / 'artifact-identities.json'
        admitted = json.loads(path.read_text()) if path.exists() else {}
        for key, record in sorted(records.items()):
            name, tag = key.removeprefix('brinnatt/').split(':', 1)
            if key in admitted and admitted[key]['platforms'] == record['platforms']:
                actual = remote(self.control, shlex.join(['docker', 'image', 'inspect', '--format', '{{.Id}}',
                                                    '127.0.0.1:5000/' + key])).stdout.strip()
                require(actual == admitted[key]['config'], 'completed cache image changed: ' + key)
                print('LONGHORN_TARGET_ARTIFACT_RECEIPT_REUSED image=' + key, flush=True)
                continue
            index, digest = manifest(name, tag)
            platforms = {m['platform']['os'] + '/' + m['platform']['architecture']: m['digest']
                         for m in index.get('manifests', []) if m.get('platform', {}).get('architecture') in ('amd64', 'arm64')}
            if key in (CLIENT, MINIO) and platforms != record['platforms']:
                # A fixture is admitted by its accepted immutable publication,
                # not by whatever a later tag currently resolves to.
                index, digest = manifest(name, record['digest'])
                platforms = {m['platform']['os'] + '/' + m['platform']['architecture']: m['digest']
                             for m in index.get('manifests', []) if m.get('platform', {}).get('architecture') in ('amd64', 'arm64')}
            require(platforms == record['platforms'], 'published platform identity differs: ' + key)
            save(self.logs / (name + '-manifest.json'), index)
            image, image_digest = manifest(name, platforms['linux/amd64'])
            require(image_digest == platforms['linux/amd64'], 'platform manifest digest differs')
            source = 'hub.talkedu.cn/kubeauto/' + name + '@' + digest
            target = '127.0.0.1:5000/' + key
            # Cache only; no build, tag mutation or external publication.
            script = r'''set -eu
source_ref=$1; target_ref=$2; expected=$3
if docker image inspect "$target_ref" >/dev/null 2>&1; then
  actual=$(docker image inspect --format '{{.Id}}' "$target_ref")
  test "$actual" = "$expected"
else
  docker pull "$source_ref"
  test "$(docker image inspect --format '{{.Id}}' "$source_ref")" = "$expected"
  docker tag "$source_ref" "$target_ref"
fi
docker push "$target_ref"
'''
            remote(self.control, shlex.join(['bash', '-c', script, 'cache', source, target, image['config']['digest']]),
                   timeout=1800, log=self.logs / (name + '-cache.log'))
            admitted[key] = {'index_digest': digest, 'platforms': platforms, 'config': image['config']['digest'],
                             'paired_publication': record, 'current_readback': 'TalkEdu immutable platform digests'}
            save(self.directory / 'artifact-identities.json', admitted)
            print('LONGHORN_TARGET_ARTIFACT_REUSED image=' + key, flush=True)
        self.data['artifact_keys'] = sorted(admitted)
        self.persist()

    def ceph(self, *args):
        return remote(CEPH[0], shlex.join(['/usr/local/sbin/cephadm', 'shell', '--fsid', FSID,
                                         '--', 'ceph', *args]), timeout=300).stdout

    def retire_ceph(self):
        if not self.data.get('ceph_retirement_started'):
            require(not self.get('pv')['items'], 'new PV blocks Ceph retirement')
            status = json.loads(self.ceph('status', '--format', 'json'))
            require(status['fsid'] == FSID and status['health']['status'] == 'HEALTH_OK',
                    'accepted Ceph boundary is not healthy')
            save(self.directory / 'ceph-before-retirement.json', status)
            # Freeze all eighteen identities before native FSID-scoped removal.
            probes = json.loads((self.directory / 'inventory.json').read_text())
            for ip in CEPH:
                daemons = json.loads(remote(ip, '/usr/local/sbin/cephadm ls').stdout)
                require(daemons and all(d.get('fsid') == FSID for d in daemons), 'foreign Ceph daemon on ' + ip)
                current = json.loads(remote(ip, 'lsblk -J -b -o NAME,TYPE,SIZE,SERIAL').stdout)
                expected = {(d['name'], d.get('serial'), int(d['size']))
                            for d in probes[ip]['disks']['blockdevices'] if d['name'] in ('vdb', 'vdc', 'vdd')}
                actual = {(d['name'], d.get('serial'), int(d['size']))
                          for d in current['blockdevices'] if d['name'] in ('vdb', 'vdc', 'vdd')}
                require(len(expected) == 3 and actual == expected, 'Ceph disk identity changed: ' + ip)
                save(self.directory / ('ceph-daemons-' + ip + '.json'), daemons)
            self.ceph('orch', 'pause')
            self.data['ceph_retirement_started'] = True
            self.persist()
        for ip in CEPH:
            if ip in self.data.get('ceph_retired', []):
                continue
            remote(ip, shlex.join(['/usr/local/sbin/cephadm', 'rm-cluster', '--force', '--zap-osds',
                                   '--fsid', FSID]), timeout=1800, log=self.logs / ('retire-ceph-' + ip + '.log'))
            daemons = json.loads(remote(ip, '/usr/local/sbin/cephadm ls').stdout)
            require(not daemons, 'Ceph daemons remain on ' + ip)
            self.data.setdefault('ceph_retired', []).append(ip)
            self.persist()
            print('LONGHORN_TARGET_CEPH_RETIRED host=' + ip, flush=True)

    def prepare_v1_disk(self, ip):
        row = self.data['disks'][ip]
        if not row.get('filesystem_uuid'):
            row['filesystem_uuid'] = str(uuid.uuid4())
            self.persist()
        script = r'''
import json,os,pathlib,subprocess,sys
disk,identity,fsuuid,mount=sys.argv[1:]
def out(args):return subprocess.check_output(args,text=True).strip()
real=os.path.realpath(disk)
data=json.loads(out(['lsblk','-J','-b','-o','PATH,TYPE,SIZE,RO,SERIAL,FSTYPE,MOUNTPOINTS',real]))['blockdevices']
assert len(data)==1
d=data[0]
assert d['serial']==identity and d['type']=='disk' and not d['ro'] and not d.get('children')
assert d['size']==100*1024**3 and not os.listdir('/sys/class/block/'+pathlib.Path(real).name+'/holders')
root=os.path.realpath(out(['findmnt','-n','-o','SOURCE','/']))
assert real not in out(['lsblk','-srnp','-o','PATH',root]).splitlines()
existing=subprocess.run(['blkid','-s','UUID','-o','value',disk],text=True,capture_output=True).stdout.strip()
if existing:
 assert existing==fsuuid and d['fstype']=='ext4', 'foreign filesystem'
else:
 assert not d.get('fstype') and not any(d.get('mountpoints') or [])
 assert not json.loads(out(['wipefs','--no-act','--json',disk])).get('signatures')
 subprocess.run(['mkfs.ext4','-U',fsuuid,'-L','longhorn-v1',disk],check=True)
p=pathlib.Path(mount)
p.mkdir(parents=True,exist_ok=True)
assert not p.is_symlink()
entry='UUID='+fsuuid+' '+mount+' ext4 defaults 0 2'
fstab=pathlib.Path('/etc/fstab'); lines=fstab.read_text().splitlines()
matches=[l for l in lines if l.strip() and not l.lstrip().startswith('#') and len(l.split())>1 and l.split()[1]==mount]
assert not matches or matches==[entry], 'foreign fstab entry'
if not matches:
 assert not list(p.iterdir())
 with fstab.open('a') as stream:stream.write('\n'+entry+'\n'); stream.flush(); os.fsync(stream.fileno())
if not os.path.ismount(mount):subprocess.run(['mount',mount],check=True)
assert out(['findmnt','-n','-o','UUID','--mountpoint',mount])==fsuuid
print('LONGHORN_TARGET_V1_MOUNT_READY uuid='+fsuuid)
'''
        remote(ip, shlex.join(['python3.12', '-', row['path'], row['identity'], row['filesystem_uuid'], DATA]),
               stdin=script, timeout=300, log=self.logs / ('disk-' + ip + '.log'))

    def prepare(self):
        # A Ceph LVM PV also has a by-id alias, but that alias disappears on
        # retirement. Admit only the hardware alias while preserving the raw
        # initial inventory and its original receipt.
        original = json.loads((self.directory / 'inventory.json').read_text())
        for ip in V1 + V2:
            planned = admit_disk(original[ip], serial=self.data['disks'][ip]['identity'])
            self.data['disks'][ip]['path'] = planned['path']
        save(self.directory / 'disk-allowlist-hardware.json', self.data['disks'])
        self.persist()
        self.retire_ceph()
        self.config({'ceph_install': 'no', 'longhorn_install': 'no'})
        for ip in V1:
            self.prepare_v1_disk(ip)
        for ip in V2:
            # Reserve before kubelet registration so allocatable hugepages is
            # correct; persist through the approved maintenance reboot.
            script = r'''
import os,pathlib,subprocess,sys
p=pathlib.Path('/etc/sysctl.d/90-kubeauto-longhorn-v1366.conf')
desired='vm.nr_hugepages = 1024\n'
assert not p.exists() or p.read_text()==desired, 'foreign hugepage config'
p.write_text(desired)
subprocess.run(['sysctl','-p',str(p)],check=True)
assert pathlib.Path('/sys/kernel/mm/hugepages/hugepages-2048kB/nr_hugepages').read_text().strip()=='1024'
'''
            require(original[ip]['hugepages_2mi'] == '0', 'unexpected original hugepages')
            remote(ip, 'python3 -', stdin=script)
        # Permit current distro interpreters per host without changing the
        # customer product payload or installing another Python on Ubuntu.
        hosts = self.read(self.cluster + '/hosts')
        interpreter = "ansible_python_interpreter=\"{{ '/usr/bin/python3' if inventory_hostname in " + repr(list(V2)) + " else '/usr/bin/python3.12' }}\""
        hosts, count = re.subn(r'(?m)^ansible_python_interpreter=.*$', lambda m: interpreter, hosts)
        require(count == 1, 'unexpected host interpreter declaration')
        self.write(self.cluster + '/hosts', hosts)
        public = self.read('/root/.ssh/id_ed25519.pub').strip()
        require(public.startswith('ssh-ed25519 ') and '\n' not in public, 'unexpected control public key')
        for ip in V1:
            # Reuse existing BatchMode access, append only the control's public
            # key if needed; no password or private key is transferred.
            remote(ip, "python3 -c " + shlex.quote(
                "from pathlib import Path; import sys; p=Path('/root/.ssh/authorized_keys'); "
                "p.parent.mkdir(mode=0o700,exist_ok=True); key=sys.stdin.read().strip(); "
                "old=p.read_text() if p.exists() else ''; "
                "p.write_text(old+('' if key in old.splitlines() else chr(10)+key+chr(10))); p.chmod(0o600)"), stdin=public)
            nodes = self.get('nodes')['items']
            found = [n for n in nodes if n['metadata']['name'] == STORAGE_NAMES[ip]]
            if found:
                require(ip in [a['address'] for a in found[0]['status']['addresses']], 'node name belongs to another host')
            else:
                self.product('add-' + STORAGE_NAMES[ip], 'add-node', 'k8s-dev', ip, STORAGE_NAMES[ip])
            print('LONGHORN_TARGET_NODE_JOINED host=' + ip, flush=True)
        self.identity()
        require(len(self.get('nodes')['items']) == 7, 'expected preserved four plus three V1 storage nodes')
        save(self.directory / 'prepared-nodes.json', self.get('nodes'))

    def prepare_v2(self):
        """Use a local V2 controller; VPN return connectivity is unnecessary."""
        original = json.loads((self.directory / 'inventory.json').read_text())
        for ip in V2:
            require(remote(ip, 'cat /etc/machine-id').stdout.strip() == original[ip]['machine_id'],
                    'V2 machine identity changed')
        owner = '/usr/local/kubeauto/.longhorn-practice-owner.json'
        bootstrap = r'''
import json,pathlib,sys
p=pathlib.Path('/usr/local/kubeauto'); owner=p/'.longhorn-practice-owner.json'
expected=json.load(sys.stdin)
assert not p.is_symlink()
if p.exists():
 assert owner.is_file() and json.loads(owner.read_text())==expected, 'foreign control directory'
else:
 p.mkdir(mode=0o700);owner.write_text(json.dumps(expected));owner.chmod(0o600)
'''
        remote(self.control, 'python3 -c ' + shlex.quote(bootstrap),
               stdin=json.dumps({'run_id': self.data['run_id'], 'machine_id': original[self.control]['machine_id']}))
        paths = ['conf', 'roles', 'playbooks', 'kube-bin', 'extra-bin', 'docker-bin',
                 'down/docker-28.5.2.tgz', 'dist/kubecli']
        manifest_program = r'''
import hashlib,json,pathlib,sys
root=pathlib.Path('/usr/local/kubeauto'); result={}
for name in json.loads(sys.argv[1]):
 p=root/name
 for f in ([p] if p.is_file() else sorted(p.rglob('*'))):
  if f.is_file():result[str(f.relative_to(root))]=hashlib.file_digest(f.open('rb'),'sha256').hexdigest()
print(json.dumps(result,sort_keys=True))
'''
        if not self.data.get('v2_control_cache_ready'):
            expected = json.loads(remote(CONTROL, shlex.join(['python3.12', '-c', manifest_program, json.dumps(paths)])).stdout)
            source = shlex.join(base.SSH + ['root@' + CONTROL,
                shlex.join(['tar', '-czf', '-', '-C', '/usr/local/kubeauto', *paths])])
            target = shlex.join(base.SSH + ['root@' + self.control, 'tar -xzf - -C /usr/local/kubeauto'])
            previous = self.directory / 'control-cache-sha256.json'
            if not previous.exists() or json.loads(previous.read_text()) != expected:
                run(['bash', '-o', 'pipefail', '-c', source + ' | ' + target], timeout=2400,
                    log=self.logs / 'control-cache-transfer.log')
            actual = json.loads(remote(self.control, shlex.join(['python3', '-c', manifest_program, json.dumps(paths)])).stdout)
            require(actual == expected, 'copied control cache differs')
            save(self.directory / 'control-cache-sha256.json', expected)
            source = shlex.join(base.SSH + ['root@' + CONTROL, 'cat /usr/local/bin/kubecli'])
            destination = '/usr/local/kubeauto/published-kubecli'
            target = shlex.join(base.SSH + ['root@' + self.control, 'cat > ' + destination + '.part'])
            run(['bash', '-o', 'pipefail', '-c', source + ' | ' + target], timeout=300,
                log=self.logs / 'published-cli-transfer.log')
            require(remote(self.control, 'sha256sum ' + destination + '.part').stdout.split()[0] ==
                    base.PUBLISHED_KUBECLI_SHA256, 'transferred published kubecli differs')
            remote(self.control, 'chmod 0755 ' + destination + '.part; mv ' + destination + '.part ' + destination +
                   '; ln -sfn ' + destination + ' /usr/local/bin/kubecli')
            require(remote(self.control, 'sha256sum /usr/local/bin/kubecli').stdout.split()[0] ==
                    base.PUBLISHED_KUBECLI_SHA256, 'V2 published kubecli differs')
            self.data['v2_control_cache_ready'] = True
            self.persist()
        if not self.data.get('v2_controller_prerequisites'):
            docker = remote(self.control, "docker version --format '{{.Server.Version}}'", check=False)
            if docker.returncode == 0:
                require(docker.stdout.strip() == '28.5.2', 'foreign Docker version on V2 control')
                self.product('control-prerequisites', 'download', '-a')
            else:
                self.product('control-prerequisites', 'download', '-a', '-d')
            source = shlex.join(base.SSH + ['root@' + CONTROL,
                'docker save brinnatt/ansible:2.18.6 brinnatt/ansible:2.20.9 127.0.0.1:5000/' + MINIO])
            target = shlex.join(base.SSH + ['root@' + self.control, 'docker load'])
            run(['bash', '-o', 'pipefail', '-c', source + ' | ' + target], timeout=1800,
                log=self.logs / 'existing-ee-image-transfer.log')
            for tag in ('2.18.6', '2.20.9'):
                command = 'docker image inspect --format ' + shlex.quote('{{.Id}}') + ' brinnatt/ansible:' + tag
                require(remote(CONTROL, command).stdout.strip() == remote(self.control, command).stdout.strip(),
                        'copied Ansible EE image differs')
            actual = remote(self.control, 'docker image inspect --format ' + shlex.quote('{{.Id}}') +
                            ' 127.0.0.1:5000/' + MINIO).stdout.strip()
            require(actual == json.loads((self.directory / 'artifact-identities.json').read_text())[MINIO]['config'],
                    'copied MinIO image differs')
            self.data['v2_controller_prerequisites'] = True
            self.persist()
        remote(self.control, 'test -s /root/.ssh/id_ed25519.pub || ssh-keygen -t ed25519 -N "" -f /root/.ssh/id_ed25519')
        public = self.read('/root/.ssh/id_ed25519.pub').strip()
        require(public.startswith('ssh-ed25519 ') and '\n' not in public, 'unexpected V2 public key')
        for ip in V2:
            remote(ip, 'python3 -c ' + shlex.quote(
                "from pathlib import Path; import sys; p=Path('/root/.ssh/authorized_keys'); "
                "p.parent.mkdir(mode=0o700,exist_ok=True); key=sys.stdin.read().strip(); "
                "old=p.read_text() if p.exists() else ''; "
                "p.write_text(old+('' if key in old.splitlines() else chr(10)+key+chr(10))); p.chmod(0o600)"), stdin=public)
        if not self.data.get('v2_cluster_inputs_ready'):
            self.product('new-v2', 'new', self.cluster_name)
            config = yaml.safe_load(self.read(self.cluster + '/config.yml'))
            config.update(K8S_VER='1.36.6', CLUSTER_NAME=self.cluster_name,
                          KUBE_RESERVED_ENABLED='no', SYS_RESERVED_ENABLED='no',
                          REGISTRY_HOST_IP=CONTROL, ceph_install='no', longhorn_install='no')
            self.write(self.cluster + '/config.yml', yaml.safe_dump(config, sort_keys=False))
            lines = []
            for group in ('etcd', 'kube_master', 'kube_node'):
                lines.append('[' + group + ']')
                lines.extend(ip + " k8s_nodename='" + STORAGE_NAMES[ip] + "'" for ip in V2)
            lines.extend(('[all:vars]', 'SECURE_PORT="6443"', 'CONTAINER_RUNTIME="containerd"',
                'CLUSTER_NETWORK="calico"', 'PROXY_MODE="ipvs"', 'SERVICE_CIDR="10.87.0.0/16"',
                'CLUSTER_CIDR="172.31.0.0/16"', 'NODE_PORT_RANGE="30000-32767"',
                'CLUSTER_DNS_DOMAIN="cluster.local"', 'bin_dir="/usr/local/bin"',
                'base_dir="/usr/local/kubeauto"',
                'cluster_dir="{{ base_dir }}/clusters/' + self.cluster_name + '"',
                'ca_dir="/etc/kubernetes/ssl"', "k8s_nodename=''", 'ansible_user=root'))
            self.write(self.cluster + '/hosts', '\n'.join(lines) + '\n')
            atomic(self.directory / 'original-config.yml', self.read(self.cluster + '/config.yml'))
            atomic(self.directory / 'original-hosts', self.read(self.cluster + '/hosts'))
            self.data['v2_cluster_inputs_ready'] = True
            self.persist()
        # Only this three-node prerequisite is new; no historical Kubernetes
        # topology, performance or unrelated middleware gate is rerun.
        previous = [p.read_text(errors='replace') for p in sorted(self.directory.glob('attempts/prepare-*/prepare-v2-core.log'))]
        if any('failed to create TTRPC connection' in log for log in previous):
            require(not remote(self.control, 'docker ps -aq').stdout.strip(),
                    'Docker runtime refresh refuses existing containers')
            before = remote(self.control, 'systemctl show containerd -p MainPID').stdout
            remote(self.control, 'systemctl restart docker', timeout=90, log=self.logs / 'docker-runtime-refresh.log')
            require(remote(self.control, 'systemctl show containerd -p MainPID').stdout == before,
                    'Kubernetes runtime changed during Docker-only refresh')
        resume = core_resume_args(previous)
        original_sources = None
        replace_sources = "from pathlib import Path; import sys; p=Path('/etc/apt/sources.list'); assert p.read_text()==sys.argv[1]; p.write_text(sys.stdin.read())"
        recoveries = sorted(self.directory.glob('attempts/prepare-*/apt-mirror-recovery.json'))
        if recoveries:
            previous_sources = json.loads(recoveries[-1].read_text())['before']
            temporary_sources = previous_sources.replace('https://repo.huaweicloud.com/ubuntu/', 'https://archive.ubuntu.com/ubuntu/')
            current_sources = remote(V2[1], 'cat /etc/apt/sources.list').stdout
            require(current_sources in (previous_sources, temporary_sources), 'foreign apt edit prevents restoration')
            if current_sources == temporary_sources:
                remote(V2[1], shlex.join(['python3', '-c', replace_sources, temporary_sources]), stdin=previous_sources)
                save(self.logs / 'apt-source-restored.json', {'host': V2[1], 'source_receipt': str(recoveries[-1]),
                                                            'restored_original': True})
        if resume and resume[-1] == '"update apt cache"':
            original_sources = remote(V2[1], 'cat /etc/apt/sources.list').stdout
            require(original_sources == ''.join('deb https://repo.huaweicloud.com/ubuntu/ resolute' + suffix +
                    ' main restricted universe multiverse\n' for suffix in ('', '-updates', '-backports', '-security')),
                    'foreign apt sources prevent scoped mirror recovery')
            save(self.logs / 'apt-mirror-recovery.json', {'host': V2[1], 'before': original_sources,
                 'reason': 'signed metadata and mutable Huawei indexes differ',
                 'temporary_origin': 'https://archive.ubuntu.com/ubuntu/', 'core_args': resume})
            official = original_sources.replace('https://repo.huaweicloud.com/ubuntu/', 'https://archive.ubuntu.com/ubuntu/')
            remote(V2[1], shlex.join(['python3', '-c', replace_sources, original_sources]), stdin=official)
        try:
            self.product('prepare-v2-core', 'setup', self.cluster_name, '90', *resume)
        finally:
            if original_sources is not None:
                remote(V2[1], shlex.join(['python3', '-c', replace_sources, official]), stdin=original_sources)
        self.data['cluster_uid'] = self.identity()
        nodes = self.get('nodes')['items']
        require({n['metadata']['name'] for n in nodes} == {STORAGE_NAMES[ip] for ip in V2}, 'V2 node set differs')
        profile = {'longhorn_v2_cpu_mask': '0x1', 'longhorn_v2_cpu_cores': 0,
                   'longhorn_v2_cpu_reservation_percentage': 25, 'longhorn_v2_memory_mib': 2048,
                   'longhorn_v2_hugepages': True}
        for node in nodes:
            product_module().check_v2_resources(profile, node)
        self.persist()
        save(self.directory / 'prepared-nodes.json', self.get('nodes'))

    def wait(self, label, timeout, check):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = check()
            if value:
                return value
            print('LONGHORN_TARGET_WAIT label=' + label, flush=True)
            time.sleep(5)
        raise TimeoutError('Longhorn target wait: ' + label)

    def create(self, obj):
        obj.setdefault('metadata', {}).setdefault('labels', {})['kubeauto.io/longhorn-practice'] = self.data['run_id']
        meta = obj['metadata']
        key = '/'.join((meta.get('namespace', ''), obj['kind'], meta['name']))
        current = self.get(obj['kind'], meta['name'], meta.get('namespace', ''))
        recorded = self.data.setdefault('objects', {}).get(key)
        if current:
            require(recorded == current['metadata']['uid'], 'foreign/unconfirmed fixture object: ' + key)
            return current
        require(not recorded, 'recorded object disappeared: ' + key)
        created = json.loads(self.kubectl('create', '-f', '-', '-o', 'json', stdin=json.dumps(obj)).stdout)
        self.data['objects'][key] = created['metadata']['uid']
        self.persist()
        return created

    def volume(self, claim):
        pvc = self.get('pvc', claim, 'lh-target')
        if not pvc or pvc.get('status', {}).get('phase') != 'Bound':
            return None
        pv = self.get('pv', pvc['spec']['volumeName'])
        require(pv and pv['spec'].get('claimRef', {}).get('uid') == pvc['metadata']['uid'] and
                pv['spec'].get('csi', {}).get('driver') == 'driver.longhorn.io', 'claim binding changed')
        volume = self.get('volumes.longhorn.io', pv['spec']['csi']['volumeHandle'], NS)
        if volume:
            identity = {'pvc_uid': pvc['metadata']['uid'], 'pv': pv['metadata']['name'], 'pv_uid': pv['metadata']['uid'],
                        'volume': volume['metadata']['name'], 'volume_uid': volume['metadata']['uid']}
            previous = self.data.setdefault('claims', {}).get(claim)
            require(not previous or previous == identity, 'derived volume identity changed')
            self.data['claims'][claim] = identity
            self.persist()
        return volume

    def healthy_volume(self, claim):
        volume = self.volume(claim)
        if not volume or volume.get('status', {}).get('robustness') != 'healthy':
            return None
        replicas = [r for r in self.get('replicas.longhorn.io', namespace=NS)['items']
                    if r['spec'].get('volumeName') == volume['metadata']['name'] and not r['metadata'].get('deletionTimestamp')]
        engine = volume['spec']['dataEngine']
        expected = {STORAGE_NAMES[ip] for ip in (V1 if engine == 'v1' else V2)}
        if (len(replicas) != 3 or {r['spec'].get('nodeID') for r in replicas} != expected or
                any(r.get('status', {}).get('currentState') != 'running' for r in replicas)):
            return None
        engines = [e for e in self.get('engines.longhorn.io', namespace=NS)['items']
                   if e['spec'].get('volumeName') == volume['metadata']['name'] and not e['metadata'].get('deletionTimestamp')]
        if len(engines) != 1 or len(engines[0].get('status', {}).get('replicaModeMap') or {}) != 3 or any(
                m != 'RW' for m in engines[0]['status']['replicaModeMap'].values()):
            return None
        return volume

    def claim(self, name, engine, *, access='ReadWriteOnce', source=None):
        spec = {'accessModes': [access], 'storageClassName': 'longhorn-' + engine,
                'resources': {'requests': {'storage': '2Gi'}}}
        if source:
            spec['dataSource'] = source
        return self.create({'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim',
                            'metadata': {'name': name, 'namespace': 'lh-target'}, 'spec': spec})

    def pod(self, name, claim, node):
        obj = helper('longhorn-lab.py').client_pod('lh-target', name, claim, node)
        obj['spec']['containers'][0]['image'] = 'registry.talkschool.cn:5000/' + CLIENT
        obj['spec']['containers'][0]['command'] = ['python3', '-c', 'import time; time.sleep(86400)']
        created = self.create(obj)
        def ready():
            current = self.get('pod', name, 'lh-target')
            require(current and current['metadata']['uid'] == created['metadata']['uid'], 'consumer Pod replaced')
            return any(c['type'] == 'Ready' and c['status'] == 'True' for c in current.get('status', {}).get('conditions', []))
        self.wait('consumer-' + name, 900, ready)
        return created

    def payload(self, pod, marker, *, write=False, filename='confirmed.bin'):
        data = (self.data['run_id'] + ':' + marker).encode() * 65536
        expected = hashlib.sha256(data).hexdigest()
        code = 'import os,hashlib; p=' + repr('/data/' + filename) + '; '
        if write:
            code += ('data=' + repr(self.data['run_id'] + ':' + marker) + '.encode()*65536; '
                     'f=open(p,"wb",buffering=0); assert f.write(data)==len(data); os.fsync(f.fileno()); f.close(); '
                     'd=os.open("/data",os.O_RDONLY); os.fsync(d); os.close(d); ')
        code += 'print(hashlib.sha256(open(p,"rb").read()).hexdigest())'
        actual = self.kubectl('-n', 'lh-target', 'exec', pod, '--', 'python3', '-c', code).stdout.strip()
        require(actual == expected, 'confirmed data digest differs: ' + pod + '/' + filename)
        self.data.setdefault('data_digests', {})[pod + '/' + filename] = expected
        self.persist()
        return expected

    def installation_identity(self):
        objects = [self.get('namespace', NS), self.get('secret', 'longhorn-grpc-tls', NS)]
        objects += self.get('crds')['items']
        objects += self.get('nodes.longhorn.io', namespace=NS)['items']
        objects += self.get('storageclasses')['items']
        objects += self.get('volumes.longhorn.io', namespace=NS)['items']
        result = {o['kind'] + '/' + o['metadata']['name']: o['metadata']['uid'] for o in objects}
        result['helm_revision'] = json.loads(remote(self.control, shlex.join([
            '/usr/local/kubeauto/extra-bin/helm', '--kubeconfig', self.cluster + '/kubectl.kubeconfig',
            'list', '-n', NS, '-o', 'json'])).stdout)[0]['revision']
        return result

    def v1install(self):
        # Install the already prepared V1 pool while the independent V2
        # network prerequisite is being restored. The same objects and data
        # are reused by the combined installation; no extra scenario is added.
        nodes = {n['metadata']['name']: n for n in self.get('nodes')['items']}
        for ip in V1:
            node = nodes[STORAGE_NAMES[ip]]
            require(ip in [a['address'] for a in node['status']['addresses']], 'V1 address changed')
            require(any(c['type'] == 'Ready' and c['status'] == 'True'
                        for c in node['status']['conditions']), 'V1 node not ready')
            self.prepare_v1_disk(ip)
        self.config({'longhorn_install': 'yes', 'longhorn_version': '1.12.2', 'longhorn_action': 'present',
                     'longhorn_storage_nodes': list(V1), 'longhorn_data_engines': ['v1'],
                     'longhorn_allow_engine_coexistence': False, 'longhorn_v2_nodes': [],
                     'longhorn_block_disks': {}, 'longhorn_data_path': DATA,
                     'longhorn_storage_classes': [{'name': 'longhorn-v1', 'data_engine': 'v1',
                         'replicas': 3, 'fs_type': 'ext4', 'reclaim_policy': 'Retain', 'default': False,
                         'encrypted': False, 'encryption_secret': '', 'recurring_jobs': []}],
                     'longhorn_requests': [], 'longhorn_snapshot_controller': 'managed',
                     'longhorn_grpc_tls_required': True})
        self.create({'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': NS, 'labels': {
            'app.kubernetes.io/managed-by': 'kubeauto', 'kubeauto.io/component': 'longhorn'}}})
        self.create({'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'longhorn-grpc-tls', 'namespace': NS},
                     'type': 'kubernetes.io/tls', 'stringData': helper('longhorn-lab.py').tls_fixture()})
        self.product('install-v1', 'setup', 'k8s-dev', '09')
        self.create({'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': 'lh-target'}})
        self.claim('rwo-v1', 'v1')
        self.pod('rwo-v1', 'rwo-v1', STORAGE_NAMES[V1[0]])
        self.wait('v1-three-replicas', 600, lambda: self.healthy_volume('rwo-v1'))
        self.payload('rwo-v1', 'baseline-v1', write=True)
        save(self.logs / 'v1-installed.json', self.volume('rwo-v1'))

    def quiesce_multipath(self, host=None, reboot=None):
        """Reuse the accepted no-consumer host fixture, including after reboot."""
        program = helper('longhorn-v2-install.py').multipath_script()
        rows = self.data.setdefault('multipath', {})
        for ip in ([host] if host else V2):
            require(ip in V2, 'multipath preparation outside V2 pool')
            def invoke(action, **request):
                return json.loads(remote(ip, 'python3 -c ' + shlex.quote(program),
                                         stdin=json.dumps(dict(request, action=action))).stdout)
            current = invoke('probe')  # Rejects any multipath map or consumer.
            require(current['machine_id'] ==
                    json.loads((self.directory / 'inventory.json').read_text())[ip]['machine_id'],
                    'multipath machine changed')
            if ip not in rows:
                require(reboot is None, 'reboot cannot create a new multipath lease')
                rows[ip] = {'original': current, 'current': current, 'phase': 'planned'}
                self.persist()
            row = rows[ip]
            require(row['phase'] in ('planned', 'stopped'), 'ambiguous multipath mutation')
            if reboot:
                require(row['phase'] == 'stopped' and
                        current['boot_id'] == reboot['new_boot_id'] and
                        row['current']['boot_id'] == reboot['old_boot_id'], 'unverified multipath reboot')
                for key in ('machine_id', 'configs'):
                    require(current[key] == row['current'][key], 'multipath ownership changed')
                require({n: {k: v for k, v in u.items() if k != 'ActiveState'} for n, u in current['units'].items()} ==
                        {n: {k: v for k, v in u.items() if k != 'ActiveState'} for n, u in row['current']['units'].items()},
                        'multipath service configuration changed')
            else:
                require(current == row['current'], 'multipath lease changed')
            row['phase'] = 'stop-intent'
            self.persist()
            row['current'] = invoke('stop', expected=current)
            row['phase'] = 'stopped'
            self.persist()
            save(self.logs / ('multipath-' + ip + '.json'), row)

    def install(self):
        if self.engine == 'v2':
            self.quiesce_multipath()
        self.source_runtime()
        inputs = ['roles/longhorn/files/' + name for name in
                  ('longhorn.py', 'images.json', 'block-check.py', 'host-check.py', 'block-retire.py')]
        expected = {path: hashlib.sha256((ROOT / path).read_bytes()).hexdigest() for path in inputs}
        actual = remote(self.control, shlex.join(['sha256sum', *['/usr/local/kubeauto/' + p for p in inputs]])).stdout
        require({name.removeprefix('/usr/local/kubeauto/'): digest for digest, name in
                 (line.split(maxsplit=1) for line in actual.splitlines())} == expected, 'installed Longhorn source differs')
        save(self.directory / 'product-inputs.json', expected)
        self.data['product_inputs'] = expected
        self.persist()
        classes = []
        for name, engine, clone in [('longhorn-v1', 'v1', 'full-copy'), ('longhorn-v2', 'v2', 'full-copy'),
                                    ('longhorn-v2-linked', 'v2', 'linked-clone')]:
            classes.append({'name': name, 'data_engine': engine, 'clone_mode': clone, 'replicas': 3,
                            'fs_type': 'ext4', 'reclaim_policy': 'Retain', 'default': False,
                            'encrypted': False, 'encryption_secret': '', 'recurring_jobs': []})
        classes = [row for row in classes if row['data_engine'] == self.engine]
        self.config({'longhorn_install': 'yes', 'longhorn_version': '1.12.2', 'longhorn_action': 'present',
                     'longhorn_storage_nodes': list(V1) if self.engine == 'v1' else [],
                     'longhorn_data_engines': [self.engine],
                     'longhorn_allow_engine_coexistence': False,
                     'longhorn_v2_nodes': list(V2) if self.engine == 'v2' else [],
                     'longhorn_block_disks': {ip: [{'name': 'data-1', 'path': self.data['disks'][ip]['path'],
                       'identity': self.data['disks'][ip]['identity'], 'disk_driver': 'aio', 'storage_reserved': 0}]
                       for ip in V2} if self.engine == 'v2' else {}, 'longhorn_v2_cpu_mask': '0x1', 'longhorn_v2_cpu_cores': 0,
                     'longhorn_v2_cpu_reservation_percentage': 25,
                     'longhorn_v2_memory_mib': 2048, 'longhorn_v2_hugepages': True,
                     'longhorn_data_path': DATA, 'longhorn_storage_classes': classes,
                     'longhorn_default_replica_count': 3, 'longhorn_requests': [],
                     'longhorn_snapshot_controller': 'managed', 'longhorn_grpc_tls_required': True})
        self.create({'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': NS, 'labels': {
            'app.kubernetes.io/managed-by': 'kubeauto', 'kubeauto.io/component': 'longhorn'}}})
        if not self.get('secret', 'longhorn-grpc-tls', NS):
            self.create({'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'longhorn-grpc-tls', 'namespace': NS},
                         'type': 'kubernetes.io/tls', 'stringData': helper('longhorn-lab.py').tls_fixture()})
        else:
            require(self.data['objects'].get(NS + '/Secret/longhorn-grpc-tls') ==
                    self.get('secret', 'longhorn-grpc-tls', NS)['metadata']['uid'], 'foreign gRPC credential')
        if self.engine != 'v1':
            self.product('install', 'setup', 'k8s-dev', '09')
        self.create({'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {'name': 'lh-target'}})
        for engine, pool in self.pools():
            name = 'rwo-' + engine
            self.claim(name, engine)
            self.pod(name, name, STORAGE_NAMES[pool[0]])
            self.wait('three-replicas-' + engine, 600, lambda: self.healthy_volume(name))
            self.payload(name, 'baseline-' + engine, write=True)
        before = self.installation_identity()
        save(self.directory / 'idempotence-before.json', before)
        self.product('idempotence', 'setup', 'k8s-dev', '09')
        after = self.installation_identity()
        require(before == after, 'second product setup changed installation identity or Helm revision')
        for engine, _ in self.pools():
            self.payload('rwo-' + engine, 'baseline-' + engine)
            require(self.healthy_volume('rwo-' + engine), 'idempotence changed volume health')
        save(self.directory / 'idempotence-after.json', after)
        atomic(self.directory / 'accepted-config.yml', self.read(self.cluster + '/config.yml'))
        atomic(self.directory / 'accepted-hosts', self.read(self.cluster + '/hosts'))
        save(self.directory / 'installed-pods.json', self.get('pods', namespace=NS))

    def delete(self, obj, *, fixture=True, wait=True):
        meta = obj['metadata']
        key = '/'.join((meta.get('namespace', ''), obj['kind'], meta['name']))
        if fixture:
            require(self.data.get('objects', {}).get(key) == meta['uid'], 'foreign delete: ' + key)
        product = product_module()
        product.run = lambda argv, **kw: self.kubectl(*argv, **kw).stdout
        api = product.API('unused')
        api.prefix = []
        api.delete(obj)
        if wait:
            self.wait('removed-' + meta['name'], 600,
                      lambda: not self.get(obj['kind'], meta['name'], meta.get('namespace', '')))
        if fixture and wait:
            del self.data['objects'][key]
            self.persist()

    def patch(self, obj, changes):
        meta = obj['metadata']
        args = ['-n', meta['namespace']] if meta.get('namespace') else []
        operations = [{'op': 'test', 'path': '/metadata/uid', 'value': meta['uid']},
                      {'op': 'test', 'path': '/metadata/resourceVersion', 'value': meta['resourceVersion']}]
        operations += [{'op': 'add', 'path': path, 'value': value} for path, value in changes.items()]
        return json.loads(self.kubectl(*args, 'patch', obj['kind'], meta['name'], '--type=json',
                                      '--patch-file=/dev/stdin', '-o', 'json', stdin=json.dumps(operations)).stdout)

    def rwo(self):
        for engine, pool in self.pools():
            name = 'rwo-' + engine
            before = self.volume(name)
            pvc = self.get('pvc', name, 'lh-target')
            self.payload(name, 'baseline-' + engine)
            self.delete(self.get('pod', name, 'lh-target'))
            reader = 'remount-' + engine
            self.pod(reader, name, STORAGE_NAMES[pool[1]])
            self.payload(reader, 'baseline-' + engine)
            self.wait('remount-three-replicas-' + engine, 600, lambda: self.healthy_volume(name))
            require(self.volume(name)['metadata']['uid'] == before['metadata']['uid'] and
                    self.get('pvc', name, 'lh-target')['metadata']['uid'] == pvc['metadata']['uid'],
                    'remount replaced PVC or volume identity')
            self.data.setdefault('consumers', {})[engine] = reader
            self.persist()
            save(self.logs / ('rwo-' + engine + '.json'), {'before': before, 'after': self.volume(name),
                                                          'pod': self.get('pod', reader, 'lh-target')})
            print('LONGHORN_TARGET_RWO_PASS engine=' + engine, flush=True)

    def rwx(self):
        for engine, pool in self.pools():
            claim = 'rwx-' + engine
            self.claim(claim, engine, access='ReadWriteMany')
            first, second = 'rwx-a-' + engine, 'rwx-b-' + engine
            self.pod(first, claim, STORAGE_NAMES[pool[0]])
            self.pod(second, claim, STORAGE_NAMES[pool[1]])
            self.payload(first, 'rwx-a-' + engine, write=True, filename='a.bin')
            self.payload(second, 'rwx-a-' + engine, filename='a.bin')
            self.payload(second, 'rwx-b-' + engine, write=True, filename='b.bin')
            self.payload(first, 'rwx-b-' + engine, filename='b.bin')
            volume = self.wait('rwx-three-replicas-' + engine, 600, lambda: self.healthy_volume(claim))
            manager = self.get('sharemanagers.longhorn.io', volume['metadata']['name'], NS)
            require(manager and manager.get('status', {}).get('state') == 'running' and
                    manager['status'].get('endpoint', '').startswith('nfs://'), 'RWX share-manager is not running NFS')
            save(self.logs / ('rwx-' + engine + '.json'), {'volume': volume, 'share_manager': manager,
                'consumers': [self.get('pod', first, 'lh-target'), self.get('pod', second, 'lh-target')]})
            print('LONGHORN_TARGET_RWX_PASS engine=' + engine, flush=True)

    def snapshot(self):
        for engine, pool in self.pools():
            name = 'rwo-' + engine
            consumer = self.data['consumers'][engine]
            self.patch(self.get('pvc', name, 'lh-target'), {'/spec/resources/requests/storage': '4Gi'})
            def expanded():
                pvc = self.get('pvc', name, 'lh-target')
                return helper('longhorn-lab.py').capacity_bytes(pvc.get('status', {}).get('capacity', {}).get('storage', '0')) >= 4*1024**3
            self.wait('online-expansion-' + engine, 600, expanded)
            capacity = int(self.kubectl('-n', 'lh-target', 'exec', consumer, '--', 'python3', '-c',
                'import os; s=os.statvfs("/data"); print(s.f_blocks*s.f_frsize)').stdout.strip())
            require(capacity > 3*1024**3, 'filesystem did not expand online')
            self.payload(consumer, 'baseline-' + engine)
            self.payload(consumer, 'before-snapshot-' + engine, write=True, filename='point.bin')
            snap = 'point-' + engine
            created = self.create({'apiVersion': 'snapshot.storage.k8s.io/v1', 'kind': 'VolumeSnapshot',
                'metadata': {'name': snap, 'namespace': 'lh-target'}, 'spec': {
                    'volumeSnapshotClassName': 'longhorn-snapshot', 'source': {'persistentVolumeClaimName': name}}})
            def ready():
                current = self.get('volumesnapshot', snap, 'lh-target')
                require(current['metadata']['uid'] == created['metadata']['uid'], 'CSI snapshot replaced')
                require(not current.get('status', {}).get('error'), 'CSI snapshot error')
                return current if current.get('status', {}).get('readyToUse') else None
            snapshot = self.wait('csi-snapshot-' + engine, 600, ready)
            self.payload(consumer, 'after-snapshot-' + engine, write=True, filename='point.bin')
            restored = 'snapshot-restore-' + engine
            obj = {'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': {
                'name': restored, 'namespace': 'lh-target'}, 'spec': {'accessModes': ['ReadWriteOnce'],
                'storageClassName': 'longhorn-' + engine, 'resources': {'requests': {'storage': '4Gi'}},
                'dataSource': {'apiGroup': 'snapshot.storage.k8s.io', 'kind': 'VolumeSnapshot', 'name': snap}}}
            self.create(obj)
            self.pod(restored, restored, STORAGE_NAMES[pool[0]])
            self.payload(restored, 'baseline-' + engine)
            self.payload(restored, 'before-snapshot-' + engine, filename='point.bin')
            self.payload(consumer, 'after-snapshot-' + engine, filename='point.bin')
            self.wait('snapshot-restore-three-replicas-' + engine, 600, lambda: self.healthy_volume(restored))
            require(self.volume(restored)['metadata']['uid'] != self.volume(name)['metadata']['uid'], 'restore did not create a new volume')
            save(self.logs / ('snapshot-' + engine + '.json'), {'snapshot': snapshot, 'filesystem_bytes': capacity,
                'source': self.volume(name), 'restore': self.volume(restored)})
            print('LONGHORN_TARGET_SNAPSHOT_PASS engine=' + engine, flush=True)

    def retire_claim(self, name):
        row = self.data.get('claims', {}).get(name)
        require(row, 'claim ownership not bound')
        pvc = self.get('pvc', name, 'lh-target')
        if pvc:
            require(pvc['metadata']['uid'] == row['pvc_uid'], 'claim replaced before cleanup')
            self.delete(pvc)
        pv = self.get('pv', row['pv'])
        if pv:
            require(pv['metadata']['uid'] == row['pv_uid'] and
                    pv['spec']['csi']['volumeHandle'] == row['volume'], 'PV replaced before cleanup')
            self.delete(pv, fixture=False)
        def detached():
            volume = self.get('volumes.longhorn.io', row['volume'], NS)
            if not volume:
                return True
            require(volume['metadata']['uid'] == row['volume_uid'], 'volume replaced before cleanup')
            return volume if volume.get('status', {}).get('state') == 'detached' else None
        volume = self.wait('cleanup-detach-' + name, 600, detached)
        if isinstance(volume, dict):
            require(not any(v['spec'].get('csi', {}).get('volumeHandle') == row['volume']
                            for v in self.get('pv')['items']), 'PV still consumes cleanup volume')
            self.delete(volume, fixture=False)
        self.data.setdefault('retired_claims', []).append(name)
        self.persist()

    def linked(self):
        source = self.wait('linked-source-ready', 600, lambda: self.healthy_volume('rwo-v2'))
        clone = 'linked-v2'
        self.create({'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': {'name': clone, 'namespace': 'lh-target'},
                     'spec': {'accessModes': ['ReadWriteOnce'], 'storageClassName': 'longhorn-v2-linked',
                              'resources': {'requests': {'storage': '4Gi'}},
                              'dataSource': {'kind': 'PersistentVolumeClaim', 'name': 'rwo-v2'}}})
        self.pod(clone, clone, STORAGE_NAMES[V2[0]])
        child = self.wait('linked-child-ready', 600, lambda: self.healthy_volume(clone))
        replicas = self.get('replicas.longhorn.io', namespace=NS)['items']
        topology = helper('longhorn-v2-linked-clones.py').linked_topology(source, child,
            [r for r in replicas if r['spec'].get('volumeName') == source['metadata']['name']],
            [r for r in replicas if r['spec'].get('volumeName') == child['metadata']['name']])
        self.payload(clone, 'baseline-v2')
        self.payload(clone, 'linked-child', write=True)
        self.payload(self.data['consumers']['v2'], 'baseline-v2')
        snapshot = self.get('snapshots.longhorn.io', child['status']['cloneStatus']['snapshot'], NS)
        refusals = []
        for kind, obj, expected in [
            ('volumes.longhorn.io', source, 'it is the source of linked-clone volume(s)'),
            ('snapshots.longhorn.io', snapshot, 'it is the entrypoint for linked-clone volume(s)')]:
            result = self.kubectl('-n', NS, 'delete', kind, obj['metadata']['name'],
                                  '--dry-run=server', '--wait=false', check=False)
            require(result.returncode != 0 and expected in result.stdout + result.stderr,
                    'linked dependency deletion guard did not refuse: ' + kind)
            current = self.get(kind, obj['metadata']['name'], NS)
            require(current and current['metadata']['uid'] == obj['metadata']['uid'] and
                    not current['metadata'].get('deletionTimestamp'), 'dry-run changed linked dependency')
            refusals.append({'kind': kind, 'uid': current['metadata']['uid'], 'reason': expected})
        save(self.logs / 'linked.json', {'source': source, 'child': child, 'replica_topology': topology, 'refusals': refusals})
        self.delete(self.get('pod', clone, 'lh-target'))
        self.retire_claim(clone)
        self.payload(self.data['consumers']['v2'], 'baseline-v2')
        print('LONGHORN_TARGET_LINKED_PASS ancestry=three-pairs isolation=verified guards=refused', flush=True)

    @contextmanager
    def ledger(self, engine, consumer):
        faults = helper('longhorn-faults.py')
        token = self.data['run_id'] + ':' + engine + ':' + self.logs.name
        filename = '/data/fault-ledger-' + self.logs.name
        program = faults.ledger_program(token).replace('/data/fault-ledger', filename)
        path = self.logs / ('ledger-' + engine + '.log')
        argv = ['kubectl', '--kubeconfig=' + self.cluster + '/kubectl.kubeconfig', '-n', 'lh-target',
                'exec', '-i', consumer, '--', 'python3', '-u', '-c', program]
        with path.open('x') as stream:
            process = subprocess.Popen(base.SSH + ['root@' + self.control, shlex.join(argv)], stdin=subprocess.PIPE,
                                       stdout=stream, stderr=subprocess.STDOUT, text=True, start_new_session=True)
            def records():
                require(process.poll() is None, 'ledger writer stopped before recovery')
                return [json.loads(line) for line in path.read_text().splitlines()
                        if line.startswith('{') and '"type": "ack"' in line]
            try:
                self.wait('ledger-ready-' + engine, 90, lambda: len(records()) >= 8)
                yield records
            finally:
                if process.poll() is None:
                    try:
                        process.stdin.write('stop\n')
                        process.stdin.flush()
                        process.stdin.close()
                        process.wait(timeout=90)
                    except (BrokenPipeError, subprocess.TimeoutExpired):
                        os.killpg(process.pid, signal.SIGTERM)
                        process.wait(timeout=15)
                require(process.returncode == 0, 'ledger writer did not exit cleanly; raw log: ' + str(path))
        self.verify_ledger(engine, consumer, self.logs)

    def verify_ledger(self, engine, consumer, directory):
        faults = helper('longhorn-faults.py')
        token = self.data['run_id'] + ':' + engine + ':' + directory.name
        filename = '/data/fault-ledger-' + directory.name
        rows = [json.loads(line) for line in (directory / ('ledger-' + engine + '.log')).read_text().splitlines()
                if line.startswith('{')]
        acknowledgements = [r for r in rows if r.get('type') == 'ack']
        complete = [r for r in rows if r.get('type') == 'complete']
        require(len(complete) == 1 and complete[0]['confirmed'] == len(acknowledgements), 'ledger completion differs')
        verify = ('import hashlib,json,os,stat,sys\nBLOCK=65536\n' + inspect.getsource(faults.ledger_block) + '\n' +
                  inspect.getsource(faults.verify_ledger) + '\nr=json.load(sys.stdin)\nprint(json.dumps(verify_ledger(' +
                  repr(filename) + ',r["token"],r["records"]),sort_keys=True))')
        actual = json.loads(self.kubectl('-n', 'lh-target', 'exec', '-i', consumer, '--', 'python3', '-c', verify,
                                       stdin=json.dumps({'token': token, 'records': acknowledgements})).stdout)
        require(all(complete[0][key] == value for key, value in actual.items()), 'confirmed ledger readback differs')
        result = actual | {'workload': complete[0]}
        save(self.logs / ('ledger-' + engine + '-verified.json'), result)
        return result

    def network_boundary(self, engine):
        volume = self.healthy_volume('rwo-' + engine)
        require(volume, 'replica fault requires a healthy source volume')
        allowed = {row['volume']: row['volume_uid'] for name, row in self.data['claims'].items()
                   if name not in self.data.get('retired_claims', [])}
        require({v['metadata']['name']: v['metadata']['uid'] for v in self.get('volumes.longhorn.io', namespace=NS)['items']} == allowed,
                'endpoint fault refuses foreign volume consumers')
        engines = [e for e in self.get('engines.longhorn.io', namespace=NS)['items']
                   if e['spec'].get('volumeName') == volume['metadata']['name'] and not e['metadata'].get('deletionTimestamp')]
        require(len(engines) == 1, 'ambiguous fault engine')
        active = engines[0]
        replicas = [r for r in self.get('replicas.longhorn.io', namespace=NS)['items']
                    if r['spec'].get('volumeName') == volume['metadata']['name'] and
                    r['spec'].get('nodeID') != active['spec']['nodeID'] and not r['metadata'].get('deletionTimestamp')]
        require(len(replicas) == 2, 'fault requires two remote replicas')
        replica = sorted(replicas, key=lambda r: r['metadata']['name'])[0]
        pods = [self.get('pod', obj['status']['instanceManagerName'], NS) for obj in (active, replica)]
        for obj, pod in zip((active, replica), pods):
            manager = self.get('instancemanagers.longhorn.io', obj['status']['instanceManagerName'], NS)
            require(pod and manager and manager['spec']['dataEngine'] == engine and
                    manager['spec']['nodeID'] == obj['spec']['nodeID'] and
                    any(ref.get('uid') == manager['metadata']['uid'] and ref.get('kind') == 'InstanceManager'
                        for ref in pod['metadata'].get('ownerReferences', [])), 'fault IM ownership differs')
            require((obj['status'].get('storageIP') or obj['status'].get('ip')) == pod['status']['podIP'],
                    'native endpoint is outside the original IM network namespace')
        source, destination = (p['status']['podIP'] for p in pods)
        faults = helper('longhorn-v1-storage-faults.py')
        if engine == 'v1':
            port = faults.data_endpoint(active, replica, destination)
        else:
            parsed = urllib.parse.urlsplit(active['status']['currentReplicaAddressMap'][replica['metadata']['name']])
            if not parsed.scheme:
                parsed = urllib.parse.urlsplit('tcp://' + active['status']['currentReplicaAddressMap'][replica['metadata']['name']])
            require(parsed.hostname == destination and parsed.port == replica['status']['port'], 'V2 native data endpoint differs')
            port = parsed.port
        sockets = self.kubectl('-n', NS, 'exec', pods[0]['metadata']['name'], '-c', 'instance-manager',
                               '--', 'cat', '/proc/net/tcp').stdout
        require(faults.established_socket(sockets, source, destination, port), 'no established replica data connection')
        host = next(ip for ip, node in STORAGE_NAMES.items() if node == active['spec']['nodeID'])
        host_identity = json.loads(remote(host, 'python3 -c ' + shlex.quote(
            "import json; from pathlib import Path; print(json.dumps({k:Path(p).read_text().strip() for k,p in "
            "{'machine_id':'/etc/machine-id','boot_id':'/proc/sys/kernel/random/boot_id'}.items()}))")).stdout)
        return {'engine': engine, 'volume_uid': volume['metadata']['uid'], 'replica': replica['metadata']['name'],
                'replica_uid': replica['metadata']['uid'], 'engine_name': active['metadata']['name'],
                'address': host, 'expected': host_identity, 'source': source, 'destination': destination,
                'port': port, 'host_network': bool(pods[0]['spec'].get('hostNetwork')),
                'comment': 'kubeauto-longhorn-v1-' + hashlib.sha256((self.data['run_id'] + engine).encode()).hexdigest()[:24]}

    def fault_rules(self, proof, operation):
        require(not proof['host_network'], 'bounded endpoint fault requires the original Pod network')
        program = endpoint_rule_program()
        interpreter = 'python3' if proof['address'] in V2 else 'python3.12'
        request = proof | {'operation': operation}
        result = json.loads(remote(proof['address'], interpreter + ' -c ' + shlex.quote(program),
                                   stdin=json.dumps(request)).stdout)
        require(result['present'] == ([True, True] if operation == 'add' else [False, False]), 'fault rule state differs')
        return result

    def fault(self):
        for engine, _ in self.pools():
            consumer = self.data['consumers'][engine]
            proof = self.network_boundary(engine)
            with self.ledger(engine, consumer) as records:
                before = len(records())
                self.data['active_fault'] = proof
                self.persist()
                try:
                    self.fault_rules(proof, 'probe')
                    self.fault_rules(proof, 'add')
                    def degraded():
                        current = self.get('engines.longhorn.io', proof['engine_name'], NS)
                        mode = (current.get('status', {}).get('replicaModeMap') or {}).get(proof['replica'])
                        replica = self.get('replicas.longhorn.io', proof['replica'], NS)
                        return (self.volume('rwo-' + engine)['status']['robustness'] == 'degraded' and
                                (mode == 'ERR' or not replica or replica.get('spec', {}).get('failedAt')))
                    self.wait('single-remote-replica-degraded-' + engine, 300, degraded)
                    self.wait('confirmed-writes-during-fault-' + engine, 90, lambda: len(records()) >= before + 8)
                    proof['confirmed_before'] = before
                    proof['confirmed_during_fault'] = len(records()) - before
                finally:
                    self.fault_rules(proof, 'remove')
                    self.data.pop('active_fault', None)
                    self.persist()
                recovered = self.wait('three-replicas-recovered-' + engine, 1200, lambda: self.healthy_volume('rwo-' + engine))
                require(recovered['metadata']['uid'] == proof['volume_uid'], 'fault recovery replaced volume')
                self.wait('post-recovery-writes-' + engine, 90, lambda: len(records()) >= before + 16)
            self.payload(consumer, 'baseline-' + engine)
            save(self.logs / ('replica-fault-' + engine + '.json'), proof | {'recovered': recovered})
            print('LONGHORN_TARGET_REPLICA_FAULT_PASS engine=' + engine, flush=True)

    def resume_completed_maintenance(self):
        previous = [a for a in self.data['attempts'] if a['stage'] == 'maintenance' and a['directory'] != str(self.logs)]
        completed = [a for a in previous if a.get('error') == 'lease guardian stopped']
        if not completed:
            return False
        old = completed[-1]
        require(self.engine == 'v2' and old['status'] == 'fail' and not self.data.get('active_maintenance'),
                'maintenance continuation is not complete')
        source = Path(old['directory'])
        require(source.is_relative_to(self.directory / 'attempts') and
                hashlib.sha256((source / 'gate.py.txt').read_bytes()).hexdigest() == old['helper_sha256'],
                'maintenance source evidence changed')
        prefix = Path(old['durable_prefix'])
        require(prefix.is_relative_to(self.directory) and all(Path(str(prefix) + s).read_text().strip() == '1'
                for s in ('.exit', '.finalized')), 'maintenance failure receipt differs')
        require('LONGHORN_TARGET_MAINTENANCE_PASS engine=v2' in Path(str(prefix) + '.log').read_text(),
                'maintenance did not complete before lease failure')
        proof = json.loads((source / 'maintenance-v2.json').read_text())
        require(proof['host'] == V2[2] and proof['node'] == STORAGE_NAMES[V2[2]] and proof['drained'] and
                proof['new_boot_id'] != proof['old_boot_id'], 'maintenance proof boundary differs')
        require(remote(proof['host'], 'cat /etc/machine-id /proc/sys/kernel/random/boot_id').stdout.splitlines() ==
                [proof['machine_id'], proof['new_boot_id']], 'maintenance host changed after completion')
        node = self.get('node', proof['node'])
        require(node['metadata']['uid'] == proof['node_uid'] and not node['spec'].get('unschedulable') and
                any(c['type'] == 'Ready' and c['status'] == 'True' for c in node['status']['conditions']),
                'maintenance node readback changed')
        require(maintenance_idle(self.get('engines.longhorn.io', namespace=NS)['items'],
                                 self.get('snapshots.longhorn.io', namespace=NS)['items']), 'maintenance not idle')
        for name in self.data['claims']:
            if name not in self.data.get('retired_claims', []):
                require(self.healthy_volume(name), 'maintenance volume readback is not healthy')
        self.verify_multipath_leases()
        require(remote(proof['host'], 'cat /sys/kernel/mm/hugepages/hugepages-2048kB/nr_hugepages').stdout.strip() == '1024',
                'maintenance hugepages changed')
        disk = self.data['disks'][proof['host']]
        current = json.loads(remote(proof['host'], shlex.join(['lsblk', '-J', '-b', '-o', 'PATH,SERIAL,SIZE', disk['path']])).stdout)['blockdevices'][0]
        require(current['serial'] == disk['identity'] and current['size'] == disk['size'], 'maintenance disk changed')
        consumer = self.data['consumers']['v2']
        self.payload(consumer, 'baseline-v2')
        require(self.verify_ledger('v2', consumer, source) == json.loads((source / 'ledger-v2-verified.json').read_text()),
                'maintenance ledger changed after completion')
        names = ('gate.py.txt', 'drain-v2.log', 'maintenance-v2.json', 'ledger-v2.log', 'ledger-v2-verified.json')
        save(self.logs / 'maintenance-continuation.json', {'method': 'read-only continuation; original reboot reused',
             'original_attempt': str(source), 'original_rc': 1,
             'original_files': {n: hashlib.sha256((source / n).read_bytes()).hexdigest() for n in names}})
        save(self.logs / 'maintenance-v2.json', proof)
        print('LONGHORN_TARGET_MAINTENANCE_PASS engine=v2 continuation=verified original_reboot=reused', flush=True)
        return True

    def verify_multipath_leases(self):
        # Longhorn adds non-multipath dm frontends after installation. Probe
        # still rejects every mpath map; a readback must not stop services or
        # require the pre-install list of unrelated dm devices to be frozen.
        program = helper('longhorn-v2-install.py').multipath_script()
        for ip in V2:
            row = self.data['multipath'][ip]
            current = json.loads(remote(ip, 'python3 -c ' + shlex.quote(program),
                                       stdin=json.dumps({'action': 'probe'})).stdout)
            require(row['phase'] == 'stopped' and all(current[k] == row['current'][k]
                    for k in ('machine_id', 'boot_id', 'configs', 'units')) and
                    all(u['ActiveState'] == 'inactive' for u in current['units'].values()),
                    'multipath readback changed')
            save(self.logs / ('multipath-readback-' + ip + '.json'), current)

    def maintenance(self):
        if self.resume_completed_maintenance():
            return
        self.wait('no-overlapping-storage-maintenance', 600, lambda: maintenance_idle(
            self.get('engines.longhorn.io', namespace=NS)['items'],
            self.get('snapshots.longhorn.io', namespace=NS)['items']))
        for name in self.data['claims']:
            if name not in self.data.get('retired_claims', []):
                self.wait('healthy-before-maintenance-' + name, 600, lambda: self.healthy_volume(name))
        for engine, pool in self.pools():
            host, name = pool[2], STORAGE_NAMES[pool[2]]
            node = self.get('node', name)
            require(not node['spec'].get('unschedulable'), 'maintenance target was already cordoned')
            host_state = remote(host, 'cat /etc/machine-id /proc/sys/kernel/random/boot_id').stdout.splitlines()
            proof = {'engine': engine, 'host': host, 'node': name, 'node_uid': node['metadata']['uid'],
                     'machine_id': host_state[0], 'old_boot_id': host_state[1]}
            self.data['active_maintenance'] = proof
            self.persist()
            consumer = self.data['consumers'][engine]
            completed = False
            try:
                with self.ledger(engine, consumer) as records:
                    before = len(records())
                    result = self.kubectl('drain', name, '--ignore-daemonsets', '--delete-emptydir-data',
                                           '--timeout=1800s', timeout=1900)
                    atomic(self.logs / ('drain-' + engine + '.log'), result.stdout + result.stderr)
                    require(not any(v.get('status', {}).get('currentNodeID') == name
                                    for v in self.get('volumes.longhorn.io', namespace=NS)['items']),
                            'a volume remains attached on the maintenance target')
                    proof['drained'] = True
                    self.persist()
                    reboot = remote(host, 'systemctl reboot', check=False, timeout=45)
                    require(reboot.returncode in (0, 255), 'reboot request failed')
                    def returned():
                        result = remote(host, 'cat /etc/machine-id /proc/sys/kernel/random/boot_id', check=False)
                        if result.returncode:
                            return None
                        current = result.stdout.splitlines()
                        require(current[0] == proof['machine_id'], 'maintenance machine replaced')
                        return current[1] if current[1] != proof['old_boot_id'] else None
                    proof['new_boot_id'] = self.wait('reboot-returned-' + engine, 600, returned)
                    if engine == 'v2':
                        self.renew_lease(host, proof)
                        self.quiesce_multipath(host, proof)
                    def ready():
                        current = self.get('node', name)
                        require(current and current['metadata']['uid'] == proof['node_uid'], 'maintenance Node replaced')
                        return any(c['type'] == 'Ready' and c['status'] == 'True' for c in current['status'].get('conditions', []))
                    self.wait('maintenance-node-ready-' + engine, 600, ready)
                    self.kubectl('uncordon', name)
                    self.wait('maintenance-three-replicas-' + engine, 1200, lambda: self.healthy_volume('rwo-' + engine))
                    self.wait('maintenance-confirmed-writes-' + engine, 120, lambda: len(records()) >= before + 16)
                self.payload(consumer, 'baseline-' + engine)
                row = self.data['disks'][host]
                actual = json.loads(remote(host, shlex.join(['lsblk', '-J', '-b', '-o', 'PATH,SERIAL,SIZE', row['path']])).stdout)['blockdevices'][0]
                require(actual['serial'] == row['identity'] and actual['size'] == row['size'], 'disk identity changed across reboot')
                if engine == 'v1':
                    require(remote(host, 'findmnt -n -o UUID --mountpoint ' + DATA).stdout.strip() == row['filesystem_uuid'],
                            'V1 filesystem did not remount by UUID')
                else:
                    require(remote(host, 'cat /sys/kernel/mm/hugepages/hugepages-2048kB/nr_hugepages').stdout.strip() == '1024',
                            'V2 hugepage reservation did not persist')
                save(self.logs / ('maintenance-' + engine + '.json'), proof)
                completed = True
            finally:
                current = self.get('node', name)
                if not completed and current and current['metadata']['uid'] == proof['node_uid'] and not current['spec'].get('unschedulable'):
                    self.kubectl('cordon', name)
                if completed:
                    self.data.pop('active_maintenance', None)
                self.persist()
            print('LONGHORN_TARGET_MAINTENANCE_PASS engine=' + engine, flush=True)

    def recover_backup_runtime(self, row):
        """Refresh Docker only after its owned fixture proves the stale shim error."""
        obj = json.loads(remote(self.control, shlex.join(['docker', 'inspect', row['name']])).stdout)[0]
        state = obj['State']
        require(obj['Image'] == row['image_id'] and
                obj['Config']['Labels'].get('kubeauto.io/longhorn-backup-run') == row['run_id'],
                'foreign backup container prevents recovery')
        if state['Running']:
            return
        require(state['Status'] == 'created' and not state['Pid'] and
                'failed to create TTRPC connection' in state.get('Error', ''),
                'backup container has an unrelated failure')
        ids = remote(self.control, 'docker ps -aq').stdout.split()
        others = []
        for container_id in ids:
            current = json.loads(remote(self.control, shlex.join(['docker', 'inspect', container_id])).stdout)[0]
            if current['Id'] == obj['Id']:
                continue
            require(self.control == CONTROL and current['Name'] == '/local_registry' and
                    current['Config']['Image'] == 'brinnatt/registry:2' and current['State']['Running'],
                    'foreign Docker consumer prevents runtime recovery')
            others.append({'id': current['Id'], 'image': current['Image']})
        before = remote(self.control, 'systemctl show containerd -p MainPID').stdout
        remote(self.control, 'systemctl restart docker', timeout=90, log=self.logs / 'backup-docker-refresh.log')
        require(remote(self.control, 'systemctl show containerd -p MainPID').stdout == before,
                'Kubernetes runtime changed during Docker-only refresh')
        for old in others:
            current = json.loads(remote(self.control, shlex.join(['docker', 'inspect', old['id']])).stdout)[0]
            require(current['Image'] == old['image'] and current['State']['Running'],
                    'preserved registry did not return')
        remote(self.control, shlex.join(['docker', 'start', obj['Id']]), log=self.logs / 'backup-store-recovered.log')
        save(self.logs / 'backup-runtime-recovery.json', {'container': obj['Id'], 'error': state['Error'],
             'preserved_registry': others, 'kubernetes_runtime_pid_unchanged': before})

    def prepare_store(self):
        backup = helper('longhorn-backups.py')
        backup.HOST = self.control
        directory = '/var/lib/kubeauto-longhorn-target/' + self.data['run_id'] + '/backup'
        name = 'lh-target-backup-' + self.data['run_id'].removeprefix('longhorn-v1366-')
        config = json.loads((self.directory / 'artifact-identities.json').read_text())[MINIO]['config']
        row = {'name': name, 'bucket': name, 'directory': directory, 'image_id': config,
               'run_id': self.data['run_id'], 'cluster_uid': self.data['cluster_uid']}
        if 'backup_target_before' not in self.data:
            target = self.get('backuptargets.longhorn.io', 'default', NS)
            require(target and not target['spec'].get('backupTargetURL') and not target['spec'].get('credentialSecret'),
                    'backup fixture requires an unused target')
            require(not self.get('backups.longhorn.io', namespace=NS)['items'] and
                    not self.get('backupvolumes.longhorn.io', namespace=NS)['items'], 'foreign backup resources')
            self.data['backup_target_before'] = {'uid': target['metadata']['uid'], 'spec': target['spec']}
            self.persist()
        if 'backup_store' in self.data:
            require(self.data['backup_store'] == row, 'backup fixture identity changed')
        else:
            require(not remote(self.control, shlex.join(['docker', 'ps', '-a', '--filter', 'name=^/' + name + '$',
                                                   '--format', '{{.ID}}'])).stdout.strip(), 'foreign backup container')
            self.data['backup_store'] = row
            self.persist()
        private = self.directory / 'backup-credentials.json'
        if not private.exists():
            certs = backup.tls_fixture(backup.V1_ENDPOINTS._replace(node=self.control))
            save(private, {'user': secrets.token_hex(16), 'password': secrets.token_hex(32), 'certs': certs})
        credentials = json.loads(private.read_text())
        bootstrap = r'''
import json,pathlib,sys
p=pathlib.Path(sys.argv[1]); expected=json.loads(sys.argv[2])
assert not p.is_symlink()
p.mkdir(parents=True,exist_ok=True,mode=0o700)
owner=p/'owner.json'
if owner.exists():assert json.loads(owner.read_text())==expected
else:
 assert not list(p.iterdir()), 'foreign backup directory'
 owner.write_text(json.dumps(expected)); owner.chmod(0o600)
for name in ('data','certs','cas'):(p/name).mkdir(exist_ok=True,mode=0o700)
'''
        remote(self.control, shlex.join(['python3.12', '-', directory, json.dumps(row)]), stdin=bootstrap)
        files = {'certs/public.crt': credentials['certs']['tls.crt'], 'certs/private.key': credentials['certs']['tls.key'],
                 'cas/ca.crt': credentials['certs']['ca.crt'],
                 'server.env': 'MINIO_ROOT_USER=' + credentials['user'] + '\nMINIO_ROOT_PASSWORD=' + credentials['password'] + '\n',
                 'mc.env': 'MC_CONFIG_DIR=/tmp/longhorn-mc\nMC_HOST_lh=https://' + credentials['user'] + ':' +
                           credentials['password'] + '@127.0.0.1:9000\n'}
        for filename, content in files.items():
            self.write(directory + '/' + filename, content)
        existing = remote(self.control, shlex.join(['docker', 'ps', '-a', '--filter', 'name=^/' + name + '$',
                                              '--format', '{{.ID}}'])).stdout.strip()
        if existing:
            self.recover_backup_runtime(row)
        else:
            argv = ['docker', 'run', '--detach', '--pull=never', '--name', name,
                    '--label', 'kubeauto.io/longhorn-backup-run=' + row['run_id'], '--restart=no',
                    '--memory=1g', '--cpus=1', '--env-file', directory + '/server.env']
            for source, target, mode in [('data', '/data', 'Z'), ('certs', '/certs', 'ro,Z'),
                                         ('cas', '/tmp/longhorn-mc/certs/CAs', 'ro,Z')]:
                argv += ['--volume', directory + '/' + source + ':' + target + ':' + mode]
            argv += ['--publish', self.control + ':23521:9000', '--publish', '127.0.0.1:23522:9001',
                     '127.0.0.1:5000/' + MINIO, 'server', '/data', '--address', ':9000',
                     '--console-address', ':9001', '--certs-dir', '/certs']
            remote(self.control, shlex.join(argv), log=self.logs / 'backup-store-start.log')
        self.store_identity()
        health = ('import ssl,urllib.request; c=ssl.create_default_context(cafile=' + repr(directory + '/cas/ca.crt') +
                  '); r=urllib.request.urlopen(' + repr('https://' + self.control + ':23521/minio/health/live') +
                  ',context=c,timeout=5); assert r.status==200')
        self.wait('external-backup-tls-ready', 90, lambda: remote(self.control, 'python3.12 -c ' + shlex.quote(health), check=False).returncode == 0)
        self.mc('mb', '--ignore-existing', 'lh/' + name)
        values = {'AWS_ACCESS_KEY_ID': credentials['user'], 'AWS_SECRET_ACCESS_KEY': credentials['password'],
                  'AWS_ENDPOINTS': 'https://' + self.control + ':23521',
                  'AWS_CERT': credentials['certs']['ca.crt'].strip(), 'VIRTUAL_HOSTED_STYLE': 'false'}
        current = self.get('secret', 'lh-target-backup', NS)
        if current:
            require(self.data['objects'].get(NS + '/Secret/lh-target-backup') == current['metadata']['uid'],
                    'foreign backup Secret prevents fixture recovery')
            encoded = {k: base64.b64encode(v.encode()).decode() for k, v in values.items()}
            legacy = encoded | {'AWS_CERT': base64.b64encode(credentials['certs']['ca.crt'].encode()).decode()}
            require(current['data'] in (encoded, legacy), 'backup fixture credentials changed')
            if current['data'] != encoded:
                # Match Store.secret() in the accepted backup fixture: the
                # Longhorn webhook rejects a trailing newline in AWS_CERT.
                self.patch(current, {'/data/AWS_CERT': encoded['AWS_CERT']})
        self.create({'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'lh-target-backup', 'namespace': NS},
                     'type': 'Opaque', 'stringData': values})
        self.config({'longhorn_backup_target': 's3://' + name + '@us-east-1/', 'longhorn_backup_secret': 'lh-target-backup'})

    def store_identity(self):
        row = self.data['backup_store']
        obj = json.loads(remote(self.control, shlex.join(['docker', 'inspect', row['name']])).stdout)[0]
        require(obj['Image'] == row['image_id'] and
                obj['Config']['Labels'].get('kubeauto.io/longhorn-backup-run') == row['run_id'] and
                obj['State']['Running'], 'external backup store ownership/state differs')
        expected = {(row['directory'] + '/' + name, target) for name, target in
                    [('data', '/data'), ('certs', '/certs'), ('cas', '/tmp/longhorn-mc/certs/CAs')]}
        require({(m['Source'], m['Destination']) for m in obj['Mounts']} == expected,
                'backup store mounts changed or depend on Longhorn')
        return obj

    def mc(self, *args):
        obj = self.store_identity()
        argv = ['docker', 'exec', '--env-file', self.data['backup_store']['directory'] + '/mc.env', obj['Id'], 'mc', *args]
        result = remote(self.control, shlex.join(argv), check=False, timeout=180,
                        log=self.logs / ('mc-private-' + str(time.time_ns()) + '.log'))
        require(result.returncode == 0, 'backup object operation failed; private diagnostics preserved')
        return result.stdout

    def object_digests(self, keys, label):
        require(keys and len(keys) == len(set(keys)) and all(
            key.startswith('backupstore/volumes/') and
            all(p not in ('', '.', '..') for p in key.split('/')) and
            re.fullmatch(r'[a-zA-Z0-9_./-]+', key) for key in keys), 'foreign backup object')
        obj = self.store_identity()
        script = '''set -eu
work=$(mktemp -d /tmp/lh-target-objects.XXXXXXXX)
trap 'rm -f -- "$work/object"; rmdir -- "$work"' EXIT
for key in KEYS; do
  mc cp --quiet "lh/$1/$key" "$work/object" >/dev/null
  size=$(stat --format=%s "$work/object")
  digest=$(sha256sum "$work/object")
  printf '%s %s %s\\n' "$key" "$size" "${digest%% *}"
  rm -- "$work/object"
done
'''.replace('KEYS', shlex.join(keys))
        argv = ['docker', 'exec', '--interactive', '--env-file', self.data['backup_store']['directory'] + '/mc.env',
                obj['Id'], 'sh', '-s', '--', self.data['backup_store']['bucket']]
        output = remote(self.control, shlex.join(argv), stdin=script, timeout=600,
                        log=self.logs / ('backup-objects-' + label + '.log')).stdout
        result = {}
        for line in output.splitlines():
            key, size, digest = line.split()
            require(key in keys and key not in result and int(size) > 0 and re.fullmatch('[a-f0-9]{64}', digest),
                    'backup object is empty/unreadable or duplicated')
            result[key] = {'size': int(size), 'sha256': digest}
        require(set(result) == set(keys), 'backup object verification is incomplete')
        return result

    def backup_receipt(self, volume, backup, size):
        module = helper('longhorn-backups.py')
        key = module.volume_prefix(volume) + 'backups/backup_' + backup + '.cfg'
        metadata = json.loads(self.mc('cat', 'lh/' + self.data['backup_store']['bucket'] + '/' + key))
        keys = [key, *module.referenced_blocks(metadata, volume, backup, size)]
        objects = self.object_digests(keys, backup)
        from types import SimpleNamespace
        adapter = SimpleNamespace(receipt=lambda: self.data['backup_store'], mc=self.mc,
                                  object_digest=lambda key: objects[key])
        # Preserve every original GA identity/capacity/reference/metadata and
        # transfer-mode assertion; only transport the object reads in one SSH.
        return module.Store.backup_receipt(adapter, volume, backup, size)

    def requests(self, requests, label):
        path = self.cluster + '/config.yml'
        original = self.read(path)
        config = yaml.safe_load(original)
        require(not config['longhorn_requests'], 'foreign product operation declarations')
        self.data['active_requests'] = requests
        self.persist()
        try:
            self.config({'longhorn_requests': requests})
            self.product(label, 'setup', 'k8s-dev', '09')
            for request in requests:
                kind = 'snapshots.longhorn.io' if request['kind'] == 'snapshot' else 'backups.longhorn.io'
                obj = self.get(kind, request['name'], NS)
                require(obj and obj['metadata'].get('labels', {}).get('kubeauto.io/component') == 'longhorn', 'request ownership differs')
                key = '/'.join((NS, obj['kind'], obj['metadata']['name']))
                self.data.setdefault('objects', {})[key] = obj['metadata']['uid']
            self.persist()
        finally:
            self.write(path, original)
            self.data.pop('active_requests', None)
            self.persist()

    def backup(self):
        self.prepare_store()
        for engine, pool in self.pools():
            source = self.wait('backup-source-healthy-' + engine, 600, lambda: self.healthy_volume('rwo-' + engine))
            consumer = self.data['consumers'][engine]
            for mode in ('full', 'incremental'):
                marker = 'backup-' + engine + '-' + mode
                snapshot, backup = 'lhp-snap-' + engine + '-' + mode, 'lhp-backup-' + engine + '-' + mode
                requests = [{'kind': 'snapshot', 'name': snapshot, 'volume': source['metadata']['name']},
                            {'kind': 'backup', 'name': backup, 'snapshot': snapshot, 'mode': mode}]
                native = self.get('backups.longhorn.io', backup, NS)
                if native:
                    require(self.data['objects'].get(NS + '/Backup/' + backup) == native['metadata']['uid'],
                            'unconfirmed backup cannot be resumed')
                    product = product_module()
                    product.check_request(native, product.request_object(requests[1]))
                    snap = self.get('snapshots.longhorn.io', snapshot, NS)
                    require(snap and self.data['objects'].get(NS + '/Snapshot/' + snapshot) == snap['metadata']['uid'],
                            'unconfirmed backup snapshot cannot be resumed')
                    product.check_request(snap, product.request_object(requests[0]))
                    self.payload(consumer, marker, filename='backup-point.bin')
                    print('LONGHORN_TARGET_BACKUP_REUSE_COMPLETED_REQUEST name=' + backup, flush=True)
                else:
                    self.payload(consumer, marker, write=True, filename='backup-point.bin')
                    self.requests(requests, 'backup-' + engine + '-' + mode)
                    native = self.get('backups.longhorn.io', backup, NS)
                require(native['status']['state'] == 'Completed' and native['status']['progress'] == 100 and
                        not native['status'].get('error'), 'backup not completed')
                receipt = self.backup_receipt(source['metadata']['name'], backup, 4*1024**3)
                require(receipt['incremental'] is (mode == 'incremental'), 'object metadata does not prove backup mode')
                self.payload(consumer, marker + '-after', write=True, filename='backup-point.bin')
                point, content = 'backup-point-' + engine + '-' + mode, 'lhp-backup-content-' + engine + '-' + mode
                snap = self.create({'apiVersion': 'snapshot.storage.k8s.io/v1', 'kind': 'VolumeSnapshot',
                    'metadata': {'name': point, 'namespace': 'lh-target'}, 'spec': {
                        'volumeSnapshotClassName': 'longhorn-snapshot', 'source': {'volumeSnapshotContentName': content}}})
                self.create({'apiVersion': 'snapshot.storage.k8s.io/v1', 'kind': 'VolumeSnapshotContent',
                    'metadata': {'name': content}, 'spec': {'driver': 'driver.longhorn.io', 'deletionPolicy': 'Retain',
                        'volumeSnapshotClassName': 'longhorn-snapshot', 'volumeSnapshotRef': {'name': point,
                            'namespace': 'lh-target', 'uid': snap['metadata']['uid']},
                        'source': {'snapshotHandle': 'bak://' + source['metadata']['name'] + '/' + backup}}})
                self.wait('backup-csi-snapshot-' + engine + '-' + mode, 600,
                          lambda: self.get('volumesnapshot', point, 'lh-target').get('status', {}).get('readyToUse'))
                restored = 'backup-restore-' + engine + '-' + mode
                self.create({'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': {'name': restored, 'namespace': 'lh-target'},
                    'spec': {'accessModes': ['ReadWriteOnce'], 'storageClassName': 'longhorn-' + engine,
                        'resources': {'requests': {'storage': '4Gi'}}, 'dataSource': {
                            'apiGroup': 'snapshot.storage.k8s.io', 'kind': 'VolumeSnapshot', 'name': point}}})
                self.pod(restored, restored, STORAGE_NAMES[pool[0]])
                self.payload(restored, marker, filename='backup-point.bin')
                self.payload(restored, 'baseline-' + engine)
                self.payload(consumer, marker + '-after', filename='backup-point.bin')
                self.wait('backup-restored-three-replicas-' + engine + '-' + mode, 600, lambda: self.healthy_volume(restored))
                save(self.logs / ('backup-' + engine + '-' + mode + '.json'), {
                    'native': native, 'objects': receipt, 'source_uid': source['metadata']['uid'],
                    'restore': self.volume(restored), 'restore_point_verified': marker})
                print('LONGHORN_TARGET_BACKUP_PASS engine=' + engine + ' mode=' + mode, flush=True)

    def final(self):
        doc = ROOT / 'docs/storage/longhorn/longhorn-example.md'
        receipt = self.parent_directory / 'longhorn-example-check.json'
        require(doc.is_file() and receipt.is_file(), 'example document verification is required before final acceptance')
        checked = json.loads(receipt.read_text())
        require(checked.get('rc') == 0 and checked.get('sha256') == hashlib.sha256(doc.read_bytes()).hexdigest(),
                'example verification does not cover current document')
        expected = {name: hashlib.sha256((self.directory / name).read_bytes()).hexdigest()
                    for name in ('accepted-config.yml', 'accepted-hosts')}
        require(checked.get('accepted_inputs', {}).get(self.engine) == expected,
                'example verification does not cover this engine accepted configuration')
        save(self.logs / 'document-verification.json', checked)
        require(not any(k in self.data for k in ('active_fault', 'active_maintenance', 'active_requests')), 'active test operation remains')
        for stage in self.stages[:-1]:
            self.accepted(stage)
        self.identity()
        # Bind dynamic CSI contents before deleting any consumer or snapshot.
        contents = []
        for obj in self.get('volumesnapshotcontents')['items']:
            ref = obj['spec']['volumeSnapshotRef']
            if ref.get('namespace') == 'lh-target':
                require(self.data['objects'].get('lh-target/VolumeSnapshot/' + ref['name']) == ref['uid'], 'foreign CSI snapshot reference')
                contents.append(obj)
        save(self.logs / 'csi-contents-before-cleanup.json', contents)
        for obj in self.get('pods', namespace='lh-target')['items']:
            self.delete(obj)
        for obj in self.get('volumesnapshots', namespace='lh-target')['items']:
            self.delete(obj)
        for old in contents:
            current = self.get('volumesnapshotcontent', old['metadata']['name'])
            if current:
                require(current['metadata']['uid'] == old['metadata']['uid'], 'CSI content replaced before cleanup')
                self.delete(current, fixture=False)
        own_volumes = {r['volume']: r['volume_uid'] for r in self.data['claims'].values()}
        for obj in self.get('backups.longhorn.io', namespace=NS)['items']:
            self.delete(obj)
        for obj in self.get('backupvolumes.longhorn.io', namespace=NS)['items']:
            require(obj['spec'].get('volumeName') in own_volumes and obj['spec'].get('backupTargetName') == 'default',
                    'foreign backup volume prevents cleanup')
            # Controllers update status frequently: retry only the native RV
            # conflict, retaining fresh UID/RV preconditions on every DELETE.
            uid = obj['metadata']['uid']
            def retire_backup_volume():
                current = self.get('backupvolumes.longhorn.io', obj['metadata']['name'], NS)
                if not current:
                    return True
                require(current['metadata']['uid'] == uid, 'backup volume replaced')
                try:
                    self.delete(current, fixture=False)
                except ValueError as error:
                    if 'ResourceVersion in the precondition' not in str(error):
                        raise
                    return False
                return True
            self.wait('backup-volume-retired', 90, retire_backup_volume)
        for obj in self.get('snapshots.longhorn.io', namespace=NS)['items']:
            volume = obj['spec'].get('volume')
            if volume in own_volumes:
                current = self.get('volumes.longhorn.io', volume, NS)
                require(current and current['metadata']['uid'] == own_volumes[volume], 'snapshot source replaced')
                # The native snapshot directly parenting volume-head can
                # remain marked removed until volume deletion (original GA
                # cleanup contract). Never wait here or force its finalizer.
                self.delete(obj, fixture=False, wait=False)
        for name in list(self.data['claims']):
            if name not in self.data.get('retired_claims', []):
                self.retire_claim(name)
        require(not self.get('volumes.longhorn.io', namespace=NS)['items'] and not self.get('pv')['items'],
                'test volumes or PVs remain')
        self.wait('native-snapshots-retired', 600, lambda: not self.get('snapshots.longhorn.io', namespace=NS)['items'])
        self.config({'longhorn_backup_target': '', 'longhorn_backup_secret': '', 'longhorn_requests': []})
        original = self.data['backup_target_before']
        target = self.get('backuptargets.longhorn.io', 'default', NS)
        require(target['metadata']['uid'] == original['uid'] and
                target['spec']['credentialSecret'] == 'lh-target-backup', 'backup target replaced or edited')
        spec = dict(original['spec'])
        if 'syncRequestedAt' in target['spec']:
            spec['syncRequestedAt'] = target['spec']['syncRequestedAt']
        self.patch(target, {'/spec': spec})
        self.wait('backup-target-disconnected', 180,
                  lambda: not self.get('backuptargets.longhorn.io', 'default', NS).get('status', {}).get('available'))
        self.delete(self.get('secret', 'lh-target-backup', NS))
        obj = self.store_identity()
        remote(self.control, shlex.join(['docker', 'stop', obj['Id']]))
        remote(self.control, shlex.join(['docker', 'rm', obj['Id']]))
        script = r'''
import json,pathlib,shutil,sys
p=pathlib.Path(sys.argv[1]); expected=json.loads(sys.argv[2])
assert p.parent.name==expected['run_id'] and p.name=='backup' and not p.is_symlink()
assert json.loads((p/'owner.json').read_text())==expected
shutil.rmtree(p)
assert not p.exists()
'''
        remote(self.control, shlex.join(['python3.12', '-', self.data['backup_store']['directory'], json.dumps(self.data['backup_store'])]), stdin=script)
        self.delete(self.get('namespace', 'lh-target'))
        self.product('final-health', 'setup', 'k8s-dev', '09')
        product = product_module()
        config = json.loads(self.read(self.cluster + '/yml/longhorn/input.json'))
        require(product.healthy(config, self, product.node_map(config, self)), 'final independent product health failed')
        for ip in (V1 if self.engine == 'v1' else V2):
            name = STORAGE_NAMES[ip]
            node = self.get('node', name)
            require(not node['spec'].get('unschedulable'), 'test cordon remains: ' + name)
            rules = remote(ip, 'iptables-save').stdout
            require('kubeauto-longhorn-v1-' not in rules, 'test fault rules remain')
        save(self.directory / 'final-nodes.json', self.get('nodes'))
        save(self.directory / 'final-longhorn-nodes.json', self.get('nodes.longhorn.io', namespace=NS))
        save(self.directory / 'final-pods.json', self.get('pods', namespace=NS))
        atomic(self.directory / 'final-config.yml', self.read(self.cluster + '/config.yml'))
        print('LAB_CLEAN_VERIFY_PASS scope=longhorn-target-practice preserved=kubernetes,longhorn,image-cache', flush=True)

    def accepted(self, stage):
        require(self.data['cases'].get(stage) == 'pass', 'unaccepted stage: ' + stage)
        attempts = [a for a in self.data['attempts'] if a['stage'] == stage]
        require(attempts and attempts[-1]['status'] == 'pass', 'latest stage attempt not accepted')
        attempt = attempts[-1]
        directory = Path(attempt['directory'])
        require(directory.is_relative_to(self.directory), 'foreign attempt directory')
        require(hashlib.sha256((directory / 'gate.py.txt').read_bytes()).hexdigest() == attempt['helper_sha256'],
                'accepted helper snapshot changed')
        receipt = json.loads((directory / 'receipt.json').read_text())
        require(receipt['rc'] == 0 and receipt['run_id'] == self.data['run_id'] and
                receipt['helper_sha256'] == attempt['helper_sha256'], 'receipt differs')
        prefix = Path(attempt.get('durable_prefix') or self.directory / stage)
        require(prefix.is_relative_to(self.directory), 'foreign durable receipt')
        require(all(Path(str(prefix) + suffix).read_text().strip() == '0'
                    for suffix in ('.exit', '.finalized')), 'durable stage exit not zero')
        return receipt

    def status(self):
        require(not self.engine, 'query aggregate status without --engine')
        matrix = yaml.safe_load((ROOT / 'upgrade/v1.36.6/longhorn-practice.yaml').read_text())
        children = {engine: Gate(self.directory, self.data['run_id'], engine)
                    for engine in ('v1', 'v2')
                    if (self.directory / 'engines' / engine / 'journal.json').exists()}
        stages = {'LHP-01': ['install'], 'LHP-02': ['rwo'], 'LHP-03': ['rwx'],
                  'LHP-04': ['snapshot'], 'LHP-05': ['linked'], 'LHP-06': ['fault'],
                  'LHP-07': ['maintenance'], 'LHP-08': ['backup', 'final']}
        rows = []
        for case in matrix['cases']:
            branches = {}
            for engine in (('v2',) if case['id'] == 'LHP-05' else ('v1', 'v2')):
                child = children.get(engine)
                needed = stages[case['id']]
                complete = bool(child and all(child.data['cases'].get(stage) == 'pass' for stage in needed))
                if complete:
                    self.accepted('inventory')
                    self.accepted('artifacts')
                    for stage in needed:
                        child.accepted(stage)
                attempts = [a for a in child.data['attempts'] if a['stage'] in needed] if child else []
                latest = attempts[-1] if attempts else None
                branches[engine] = {'status': 'pass' if complete else 'pending',
                                    'stage': latest['stage'] if latest else needed[0],
                                    'execution': latest['status'] if latest else 'not-started'}
            rows.append({'id': case['id'], 'name': case['name'],
                         'status': 'pass' if all(v['status'] == 'pass' for v in branches.values()) else 'pending',
                         'engines': branches})
        return {'run_id': self.data['run_id'], 'pass': sum(r['status'] == 'pass' for r in rows),
                'total': len(rows), 'cases': rows, 'preparation': self.data['cases'],
                'completed_stages': {k: v.data['cases'] for k, v in children.items()}}

    def execute(self, stage):
        require(stage in self.stages, 'unapproved stage')
        index = self.stages.index(stage)
        if index:
            self.accepted(self.stages[index-1])
        elif self.engine:
            parent = Gate(self.parent_directory, self.data['run_id'])
            parent.accepted('inventory')
            parent.accepted('artifacts')
            if self.engine == 'v1':
                parent.accepted('v1install')
        require(self.data['cases'].get(stage) != 'pass', 'accepted stage must be reused')
        self.logs = self.directory / 'attempts' / (stage + '-' + str(time.time_ns()))
        self.logs.mkdir(parents=True, mode=0o700)
        atomic(self.logs / 'gate.py.txt', Path(__file__).read_text())
        attempt = {'stage': stage, 'directory': str(self.logs), 'status': 'running',
                   'durable_prefix': os.environ.get('LONGHORN_TARGET_RECEIPT_PREFIX'),
                   'helper_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                   'started': time.time()}
        self.data['attempts'].append(attempt)
        self.persist()
        try:
            with leases(self.engine) as renew:
                self.renew_lease = renew
                if not (self.engine == 'v2' and stage == 'prepare'):
                    self.identity()
                (self.prepare_v2 if self.engine == 'v2' and stage == 'prepare' else getattr(self, stage))()
            attempt.update(status='pass', finished=time.time())
            self.data['cases'][stage] = 'pass'
            save(self.logs / 'receipt.json', attempt | {'rc': 0, 'run_id': self.data['run_id']})
            self.persist()
            print('LONGHORN_TARGET_STAGE_PASS stage=' + stage, flush=True)
        except BaseException as error:
            attempt.update(status='fail', error=str(error), finished=time.time())
            self.persist()
            raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--stage', choices=(*STAGES, 'status'), required=True)
    parser.add_argument('--engine', choices=('v1', 'v2'))
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--evidence-dir', required=True)
    args = parser.parse_args()
    gate = Gate(args.evidence_dir, args.run_id, args.engine)
    if args.stage == 'status':
        print(json.dumps(gate.status(), ensure_ascii=False, indent=2))
    else:
        gate.execute(args.stage)


if __name__ == '__main__':
    main()
