"""Bounded Harbor stopping-release practice, reusing the accepted four-group gate.

The runner owns the instance and network fixtures. Product changes always enter
through config.yml + kubecli setup/upgrade. It never installs Kubernetes or
rebuilds a dependency. Private state and actual logs stay outside the checkout.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
import time

import yaml

from upgrade.lab import harbor_production as base
from upgrade.product.library.harbor_migration import PACKAGES
from upgrade import validate

ROOT = base.ROOT
MATRIX = ROOT / 'upgrade/v1.36.6/harbor-maintenance-practice.yaml'
INPUTS = ROOT / 'upgrade/v1.36.6/harbor-maintenance-inputs.json'
SOURCE_SHA = {'amd64': '4be66658984a97190529280f462d5acbdc967583e358af5369f619d60ac9bd76',
              'arm64': '4c2c6b2055e79c364166529349187d5edc78055941ffec3d5b4e70269f778320'}
VERSIONS = {'214': 'v2.14.6', '215': 'v2.15.5'}
GROUPS = ('prepare', 'seed', 'multiarch', 'kubernetes', 'identity', 'governance')


def scope_plan(run_id, architecture, *, version=None):
    base.require(re.fullmatch(r'hmp-[a-z0-9-]{1,32}', run_id), 'fixed maintenance run ID required')
    base.require(architecture in ('amd64', 'arm64'), 'fixed native server CPU required')
    token = hashlib.sha256((run_id + architecture + (version or '')).encode()).hexdigest()[:10]
    return {'run_id': run_id, 'architecture': architecture, 'version': version,
            'namespace': 'hmp-' + token, 'project': 'hmp-' + token,
            'hosts': list(base.HOSTS), 'target': ['v2.14.6', 'v2.15.5'],
            'product_entry': ['kubecli new', 'kubecli setup 11', 'kubecli upgrade --harbor'],
            'external_publication': [], 'preserved': ['Kubernetes', 'Longhorn', 'historical evidence', 'shared ARM cache']}


class Case(base.Practice):
    def __init__(self, session, version):
        super().__init__(session.plan['run_id'], session.directory / 'cases' / version,
                         scope_plan=scope_plan(session.plan['run_id'], session.arch, version=version),
                         registry_server=session.server)
        self.prefix = session.prefix + '/clients/' + version
        self.data_prefix = session.prefix
        for key in ('admin', 'node', 'source_auth', 'base_index_digest'):
            if key in session.data: self.data[key] = session.data[key]

    def complete(self, stage, result):
        result.update(version=self.plan['version'], server=self.server,
                      server_architecture=self.plan['architecture'])
        super().complete(stage, result)

    def repair_governance(self):
        """Recreate only discarded data after the proven cold-runtime failure."""
        self.accepted('identity')
        base.require('governance' not in self.data.get('completed',{}),'accepted governance is immutable')
        attempts=sorted(self.directory.glob('governance-*.exit'))
        base.require(attempts and attempts[-1].read_text().strip() not in ('','0'),
                     'an actual failed governance receipt is required')
        self.api('GET','projects/'+self.project+'/repositories/lifecycle/artifacts/discard',expected=(404,))
        base.require(self.artifact('lifecycle','keep')['digest']==self.data['images']['v2-amd64'],
                     'keeper changed during failed governance')
        self.python(base.SERVER, '''
from pathlib import Path
import subprocess,shutil
p=Path(payload['prefix']);assert not p.is_symlink() and (p/'owner').read_text()==payload['run_id']
assert subprocess.run(['systemctl','is-active','--quiet','kubeauto-harbor-cold']).returncode!=0
env=json.loads(subprocess.check_output(['docker','inspect','harbor-core','--format','{{json .Config.Env}}']))
assert 'GC_TIME_WINDOW_HOURS=0' not in env,'restore production GC configuration first'
for name in ['cold-data','cold-exec']:
 d=p/name;assert not d.is_symlink()
 if d.exists():shutil.rmtree(d)
for name in ['discard.bin','cold.sock','cold.pid','gc-test-only.yml']:
 f=p/name;assert not f.is_symlink()
 if f.exists():f.unlink()
''',{'prefix':self.prefix,'run_id':self.plan['run_id']})
        self.unique_layer(self.project,'lifecycle','discard')
        print('HARBOR_MAINTENANCE_GOVERNANCE_REPAIR_PASS',flush=True)


class Session(base.Practice):
    def __init__(self, run_id, architecture, directory):
        self.arch = architecture
        server = base.SERVER if architecture == 'amd64' else base.ARM
        super().__init__(run_id, Path(directory) / architecture,
                         scope_plan=scope_plan(run_id, architecture), registry_server=server)
        self.prefix = base.REMOTE + '/' + run_id + '-' + architecture
        self.data_prefix = self.prefix
        base.require(self.data['plan'] == self.plan, 'run configuration changed')

    def cli(self, *arguments, log):
        if arguments[0] in ('setup','upgrade'):
            base.require(self.data.get('control_staged'), 'qualified control must be staged before product mutation')
            product=self.prefix+'/product'
            env={'KUBEAUTO_BASE_PATH':product,'KUBEAUTO_LOG_DIR':self.prefix+'/product-logs',
                 'KUBEAUTO_ASSUME_YES':'1','PYTHONDONTWRITEBYTECODE':'1','PATH':'/usr/local/bin:/usr/bin:/bin'}
            with self.control_transport():
                return self.remote(base.SUPPLY,shlex.join(['env',*(k+'='+v for k,v in env.items()),
                    '/usr/local/kubeauto/.venv/bin/python','-B',product+'/kubecli.py',*arguments]),log=log,timeout=3600)
        env = dict(os.environ, KUBEAUTO_BASE_PATH=str(self.directory / 'product'),
                   KUBEAUTO_LOG_DIR=str(self.directory / 'product-logs'), KUBEAUTO_ASSUME_YES='1',
                   PYTHONDONTWRITEBYTECODE='1', PATH=str(Path(sys.executable).parent)+':'+os.environ['PATH'])
        return self.command([sys.executable, '-B', str(ROOT / 'kubecli.py'), *arguments], env=env, log=log,
                            timeout=3600)

    @contextmanager
    def control_transport(self):
        """Bridge the two VPNs only for this product command; pin the real key."""
        if self.arch!='arm64':
            yield
            return
        tunnel=None;installed=False
        public=self.remote(base.SUPPLY,'cat /root/.ssh/id_ed25519.pub').stdout.decode().strip().split()
        base.require(len(public)>=2 and public[0]=='ssh-ed25519','qualified control public key required')
        hostkey=self.remote(base.ARM,'cat /etc/ssh/ssh_host_ed25519_key.pub').stdout.decode().strip().split()
        base.require(len(hostkey)>=2 and hostkey[0]=='ssh-ed25519','real ARM host key required')
        key=' '.join(public[:2])+' kubeauto-hmp-control-'+self.plan['run_id']
        try:
            self.python(base.ARM, r'''
from pathlib import Path
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
f=Path('/root/.ssh/authorized_keys');assert f.is_file() and not f.is_symlink()
added=b'\n'+payload['key'].encode()+b'\n';marker=p/'control-key.appended'
assert not marker.exists(),'prior control key must be recovered first'
assert payload['key'].encode() not in f.read_bytes()
marker.write_bytes(added);marker.chmod(0o600)
with f.open('ab') as stream:stream.write(added)
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'key':key})
            installed=True
            known=self.prefix+'/control-known-hosts'
            cluster=self.directory/'product/clusters'/self.ns
            original=(cluster/'hosts').read_text()
            mapping=base.DOMAIN+' ansible_host=127.0.0.1 ansible_port=22922 ansible_python_interpreter=/usr/bin/python3 NEW_INSTALL=true'
            desired=original.replace(base.ARM+' NEW_INSTALL=true',mapping).replace(
                'harbor-arm ansible_host=127.0.0.1 ansible_port=22922 ansible_python_interpreter=/usr/bin/python3 NEW_INSTALL=true',mapping)
            desired=desired.replace('ansible_ssh_common_args="-o BatchMode=yes"',
                'ansible_ssh_common_args="-o BatchMode=yes -o HostKeyAlias='+base.ARM+
                ' -o UserKnownHostsFile='+known+' -o StrictHostKeyChecking=yes"')
            base.require(mapping in desired,
                         'owned ARM inventory mapping changed')
            self.python(base.SUPPLY, '''
from pathlib import Path
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
known=p/'control-known-hosts';assert not known.is_symlink()
if known.exists():assert known.read_text()==payload['known']
else:known.write_text(payload['known']);known.chmod(0o600)
f=p/'product/clusters'/payload['cluster']/'hosts';assert not f.is_symlink()
assert f.read_text() in [payload['original'],payload['desired']]
f.write_text(payload['desired']);f.chmod(0o600)
import socket
with socket.socket() as s:s.bind(('127.0.0.1',22922))
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'cluster':self.ns,'original':original,
     'desired':desired,'known':base.ARM+' '+' '.join(hostkey[:2])+'\n'})
            (cluster/'hosts').write_text(desired)
            tunnel=subprocess.Popen(base.ssh(base.SUPPLY)+['-N','-o','ExitOnForwardFailure=yes',
                '-R','127.0.0.1:22922:'+base.ARM+':22','root@'+base.SUPPLY],
                stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            self.poll('control-reverse-ssh',lambda:self.remote(base.SUPPLY,
                'ssh -T -o BatchMode=yes -o ConnectTimeout=3 -o HostKeyAlias='+base.ARM+
                ' -o UserKnownHostsFile='+known+' -o StrictHostKeyChecking=yes -p 22922 root@127.0.0.1 '
                +shlex.quote('test "$(uname -m)" = aarch64 && /usr/bin/python3 -c '+shlex.quote('import sys; assert (3,8) <= sys.version_info[:2] <= (3,11); print(sys.version)')),check=False).returncode,
                lambda rc:rc==0,timeout=30)
            base.require(tunnel.poll() is None,'control reverse tunnel stopped')
            yield
            base.require(tunnel.poll() is None,'control reverse tunnel lost')
        finally:
            if tunnel is not None:
                tunnel.terminate();tunnel.wait(timeout=10);tunnel.stderr.close()
            if installed:self.remove_control_key(key)

    def remove_control_key(self, key=None):
        self.python(base.ARM, r'''
from pathlib import Path
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
marker=p/'control-key.appended'
if marker.exists():
 added=marker.read_bytes();assert added.startswith(b'\nssh-ed25519 ') and added.endswith(b' kubeauto-hmp-control-'+payload['run_id'].encode()+b'\n')
 if payload['key'] is not None:assert added==b'\n'+payload['key'].encode()+b'\n'
 f=Path('/root/.ssh/authorized_keys');current=f.read_bytes();assert current.count(added)==1
 f.write_bytes(current.replace(added,b'',1));marker.unlink()
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'key':key})

    def stage_control(self):
        """Use the accepted RPM Ansible control; copy admission bytes unchanged."""
        product=self.directory/'product';cluster=product/'clusters'/self.ns
        remote_product=self.prefix+'/product'
        self.remote(base.SUPPLY,'set -eu\ntest -x /usr/bin/ansible\nrpm -qf /usr/bin/ansible\n'
                    '/usr/bin/ansible --version',log='qualified-control.log')
        files=set()
        for name in subprocess.check_output(['git','ls-files'],cwd=ROOT,text=True).splitlines():
            if name=='kubecli.py' or name.startswith(('common/','controller/','model/','service/',
                 'conf/','roles/','playbooks/','upgrade/product/')):files.add(name)
        files.update(['upgrade/validate.py','upgrade/v1.36.6/harbor-maintenance-practice.yaml',
                      'upgrade/v1.36.6/harbor-maintenance-inputs.json'])
        matrix=yaml.safe_load(MATRIX.read_text());records={}
        for case in (c for c in matrix['cases'] if c['status']=='pass'):
            files.add(case['evidence']);proof=json.loads((ROOT/case['evidence']).read_text())
            files.update(proof['input_files'])
            for record in proof['raw_records']:
                path=Path(record['path']);records[str(path)]=record['sha256']
                if record['kind']=='durable':
                    for suffix in ('.exit','.finalized'):
                        p=Path(record['prefix']+suffix);records[str(p)]=base.digest(p)
        buffer=io.BytesIO()
        with tarfile.open(fileobj=buffer,mode='w:gz') as archive:
            for name in sorted(files):archive.add(ROOT/name,arcname=name,recursive=False)
            archive.add(cluster,arcname='clusters/'+self.ns)
        self.python(base.SUPPLY, '''
from pathlib import Path
p=Path(payload['prefix'])
if payload['resume']:
 assert not p.is_symlink() and (p/'owner').read_text()==payload['run_id']
 assert not (p/'data').exists()
else:
 assert not p.exists();p.mkdir(parents=True,mode=0o700)
 (p/'owner').write_text(payload['run_id']);(p/'product').mkdir(mode=0o700)
''', {'prefix':self.prefix,'run_id':self.plan['run_id'],'resume':bool(self.data.get('control_created'))})
        self.data['control_created']=True;self.record()
        self.remote(base.SUPPLY,'tar -xzf - -C '+remote_product,data=buffer.getvalue())
        # Original absolute raw references retain their bytes and identities.
        # Record only newly created files for the eventual scoped cleanup.
        self.data.setdefault('control_evidence_owned',[]);self.record()
        for name,checksum in records.items():
            boundary=json.loads(self.python(base.SUPPLY, '''
from pathlib import Path
import hashlib
p=Path(payload['path']);exists=p.exists()
assert not p.is_symlink()
if exists:assert hashlib.sha256(p.read_bytes()).hexdigest()==payload['sha256']
parents=[];parent=p.parent
while not parent.exists():parents.append(str(parent));parent=parent.parent
print(json.dumps({'owned':not exists,'parents':parents}))
''', {'path':name,'sha256':checksum}).stdout)
            if boundary['owned']:
                self.data['control_evidence_owned'].append({'path':name,'sha256':checksum,'parents':boundary['parents']});self.record()
                self.transfer(base.SUPPLY,name,Path(name).read_bytes())
        for relative in ('extra-bin/cfssl','extra-bin/cfssljson','extra-bin/etcdctl',
                         'kube-bin/kubelet','kube-bin/kube-apiserver','extra-bin/etcd'):
            self.python(base.SUPPLY, '''
from pathlib import Path
import os,hashlib
source=Path('/var/tmp/kubeauto-v1366-lab/target-product')/payload['relative']
target=Path(payload['base'])/payload['relative'];target.parent.mkdir(exist_ok=True)
assert source.is_file() and not target.is_symlink()
if not target.exists():os.link(source,target)
assert hashlib.sha256(source.read_bytes()).digest()==hashlib.sha256(target.read_bytes()).digest()
''', {'base':remote_product,'relative':relative})
        compose=product/'extra-bin/docker-compose'
        existing=self.remote(base.SUPPLY,'test -f '+remote_product+'/extra-bin/docker-compose',check=False).returncode==0
        if existing:
            self.python(base.SUPPLY,'''\nfrom pathlib import Path\nimport hashlib\np=Path(payload['path']);assert not p.is_symlink()\nassert hashlib.sha256(p.read_bytes()).hexdigest()==payload['sha256']\n''',{'path':remote_product+'/extra-bin/docker-compose','sha256':base.digest(compose)})
        else:self.transfer(base.SUPPLY,remote_product+'/extra-bin/docker-compose',compose.read_bytes(),mode=0o755)
        package='harbor-offline-installer-v2.13.0.tgz'
        self.python(base.SUPPLY,'''\nfrom pathlib import Path\n(Path(payload)/'down').mkdir(exist_ok=True)\n''',remote_product)
        retained=self.remote(base.SUPPLY,'test -f '+remote_product+'/down/'+package,check=False).returncode==0
        if not retained and self.arch=='amd64':
            command=['scp','-q','-o','BatchMode=yes','-o','ConnectTimeout=25',
                     'root@'+self.server+':'+self.prefix+'/packages/v2.13.0.tgz',remote_product+'/down/'+package]
            self.remote(base.SUPPLY,shlex.join(command),timeout=600,log='control-package-transfer.log')
        elif not retained:
            # The two VPNs do not provide a reverse route. Reuse the already
            # verified controller copy rather than downloading the package.
            with (product/'down'/package).open('rb') as stream:
                result=subprocess.run(base.ssh(base.SUPPLY)+['root@'+base.SUPPLY,
                    'umask 077; cat > '+remote_product+'/down/'+package],stdin=stream,
                    stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=600)
            base.require(result.returncode==0,'qualified package transfer to control failed')
        self.configure_control(cluster,remote_product)
        self.python(base.SUPPLY, '''
from pathlib import Path
import hashlib
p=Path(payload['path']);h=hashlib.sha256()
with p.open('rb') as stream:
 for block in iter(lambda:stream.read(1024*1024),b''):h.update(block)
assert h.hexdigest()==payload['sha256']
''', {'path':remote_product+'/down/'+package,'sha256':SOURCE_SHA[self.arch]})
        self.data['control_staged']=True;self.record()

    def configure_control(self,cluster,remote_product):
        configuration=yaml.safe_load((cluster/'config.yml').read_text())
        configuration.update(base_dir=remote_product,cluster_dir=remote_product+'/clusters/'+self.ns)
        self.python(base.SUPPLY, '''
from pathlib import Path
import hashlib
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
f=Path(payload['path']);assert f.is_file() and not f.is_symlink()
assert hashlib.sha256(f.read_bytes()).hexdigest()==payload['original_sha256']
f.write_text(payload['configuration']);f.chmod(0o600)
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],
      'path':remote_product+'/clusters/'+self.ns+'/config.yml',
      'original_sha256':base.digest(cluster/'config.yml'),
      'configuration':yaml.safe_dump(configuration,sort_keys=False)})

    def prepare(self):
        self.accepted('inventory')
        base.require(not self.data.get('prepared'),'completed preparation is reused, not repeated')
        if self.data.get('fixture_hosts'):
            return self.finish_prepare()
        inputs=json.loads(INPUTS.read_text())
        base.require(inputs['schema']==1 and set(inputs['images'])==
                     {'v2.13.0','v2.14.6','v2.15.5','v2.16.0','busybox'},'incomplete frozen supply set')
        for row in inputs['images'].values():
            base.require(row['talkedu']==row['dockerhub'] and
                         set(row['talkedu']['platforms'])=={'linux/amd64','linux/arm64'},'dual registry/CPU mismatch')
        self.artifact_preflight()
        self.data['runtime_before']={}
        for host in (base.SERVER,base.ARM):
            value=json.loads(self.python(host,'''\nfrom pathlib import Path\nimport subprocess,socket,shutil\nactive=subprocess.run(['systemctl','is-active','--quiet','docker']).returncode==0\ncontainers=subprocess.check_output(['docker','ps','-aq'],text=True).split() if active else []\nassert not containers,'foreign containers'\nif payload:assert not Path('/var/run/docker.sock').exists()\nassert not Path('/var/log/harbor').exists(),'foreign Harbor log state'\nassert shutil.disk_usage('/var/tmp').free>25*1024**3,'insufficient lab space'\nfor port in [22822,28080,28443]:\n s=socket.socket();s.bind(('0.0.0.0',port));s.close()\nnetworks=subprocess.check_output(['docker','network','ls','-q','--no-trunc'],text=True).split() if active else []\nprint(json.dumps({'docker_active':active,'networks':networks}))\n''',host==base.SERVER).stdout)
            self.data['runtime_before'][host]=value
        for host in (base.SERVER,base.ARM,base.NODE):
            self.host_fixture(host)
            self.data.setdefault('fixture_hosts',[]).append(host);self.record()
        self.remote(base.SERVER,'systemd-run --unit=kubeauto-harbor-production --collect '
                    '/usr/local/bin/dockerd --data-root='+self.prefix+'/docker '
                    '--exec-root='+self.prefix+'/docker-exec --pidfile='+self.prefix+'/docker.pid',log='docker-start.log')
        self.data['runtime_started']=True;self.record()
        if not self.data['runtime_before'][base.ARM]['docker_active']:
            self.remote(base.ARM,'systemctl start docker')
        self.poll('isolated-amd-docker',lambda:self.remote(base.SERVER,'docker info >/dev/null',check=False).returncode,
                  lambda rc:rc==0,timeout=60)
        self.python(base.ARM, '''
from pathlib import Path
p=Path(payload);assert (p/'owner').is_file()
docker=Path('/usr/local/bin/docker');compose=Path('/usr/local/bin/docker-compose')
assert not docker.exists() and not docker.is_symlink() and not compose.exists() and not compose.is_symlink()
assert Path('/usr/bin/docker').is_file() and Path('/usr/libexec/docker/cli-plugins/docker-compose').is_file()
docker.symlink_to('/usr/bin/docker')
(p/'docker-alias-owned').write_text('/usr/bin/docker')
''', self.prefix)
        for host in (self.server,):
            self.python(host,'''\nfrom pathlib import Path\nfor name in ['packages','backups']:(Path(payload)/name).mkdir(mode=0o700)\n''',self.prefix)
            for version in ('v2.13.0','v2.14.6','v2.15.5','v2.16.0'):
                row=inputs['images'][version]
                ref=row['talkedu_image']+'@'+row['talkedu']['digest']
                self.docker(host,['pull',ref],source=True)
                name=self.ns+'-extract-'+version[1:]
                self.docker(host,['create','--name',name,ref])
                try:
                    filename='harbor-offline-installer-'+version+'.tgz'
                    if version=='v2.13.0' and host==base.ARM:filename='harbor-offline-installer-aarch64-v2.13.0.tgz'
                    self.docker(host,['cp',name+':/harbor/'+filename,self.prefix+'/packages/'+version+'.tgz'])
                finally:self.docker(host,['rm',name])
                architecture='amd64' if host==base.SERVER else 'arm64'
                expected=SOURCE_SHA[architecture] if version=='v2.13.0' else PACKAGES[version][architecture]
                self.python(host,'''\nimport hashlib\nfrom pathlib import Path\np=Path(payload['path'])\nassert not p.is_symlink()\nh=hashlib.sha256()\nwith p.open('rb') as f:\n for b in iter(lambda:f.read(1024*1024),b''):h.update(b)\nassert h.hexdigest()==payload['sha256']\n''',{'path':self.prefix+'/packages/'+version+'.tgz','sha256':expected})
        product=self.directory/'product';product.mkdir(mode=0o700)
        for name in ('down','extra-bin','kube-bin','clusters'):(product/name).mkdir()
        for name in ('conf','roles','playbooks'):shutil.copytree(ROOT/name,product/name)
        # Reuse already qualified support tools; the controller needs AMD64 cfssl.
        source='/var/tmp/kubeauto-v1366-lab/target-product/'
        files=['extra-bin/cfssl','extra-bin/cfssljson','extra-bin/docker-compose','extra-bin/etcdctl','kube-bin/kubelet']
        for relative in files:
            supply = base.ARM if self.arch=='arm64' and relative=='extra-bin/docker-compose' else base.SUPPLY
            origin = '/usr/libexec/docker/cli-plugins/docker-compose' if supply==base.ARM else source+relative
            expected=self.remote(supply,'sha256sum '+origin).stdout.decode().split()[0]
            with (product/relative).open('xb') as out:
                p=subprocess.run(base.ssh(supply)+['root@'+supply,'cat '+origin],
                                 stdout=out,stderr=subprocess.PIPE,timeout=300)
            base.require(p.returncode==0 and base.digest(product/relative)==expected,
                         'qualified support binary unavailable or transfer changed: '+relative)
            (product/relative).chmod(0o755)
        with (product/'down/harbor-offline-installer-v2.13.0.tgz').open('xb') as out:
            p=subprocess.run(base.ssh(self.server)+['root@'+self.server,'cat '+self.prefix+'/packages/v2.13.0.tgz'],
                             stdout=out,stderr=subprocess.PIPE,timeout=600)
        base.require(p.returncode==0 and base.digest(product/'down/harbor-offline-installer-v2.13.0.tgz')==SOURCE_SHA[self.arch],
                     'the historical source fixture installer changed')
        self.cli('new',self.ns,log='product-new.log')
        cluster=product/'clusters'/self.ns
        jump=' -J root@'+base.SUPPLY if self.server==base.SERVER else ''
        hosts='[etcd]\n[kube_master]\n[kube_node]\n[harbor]\n'+self.server+' NEW_INSTALL=true\n[ex_lb]\n[chrony]\n[all:vars]\nansible_user=root\nansible_ssh_common_args="-o BatchMode=yes'+jump+'"\n'
        (cluster/'hosts').write_text(hosts)
        config=yaml.safe_load((cluster/'config.yml').read_text())
        config.update(HARBOR_VER='v2.13.0',HARBOR_DOMAIN=base.DOMAIN,HARBOR_PATH=self.prefix+'/data',
                      HARBOR_TLS_PORT=base.PORT,HARBOR_HTTP_PORT=28080,HARBOR_WITH_TRIVY=False,
                      HARBOR_SELF_SIGNED_CERT=True,ca_dir=self.prefix+'/certs',base_dir=str(product),
                      cluster_dir=str(cluster),bin_dir='/usr/local/bin')
        (cluster/'config.yml').write_text(yaml.safe_dump(config,sort_keys=False));(cluster/'config.yml').chmod(0o600)
        certs=cluster/'ssl';certs.mkdir(exist_ok=True)
        self.command(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','7',
                      '-subj','/CN=Harbor maintenance-practice CA','-keyout',str(certs/'ca-key.pem'),'-out',str(certs/'ca.pem')])
        (certs/'ca-config.json').write_text(json.dumps({'signing':{'default':{'expiry':'168h'},'profiles':{
            'kubernetes':{'expiry':'168h','usages':['signing','key encipherment','server auth','client auth']}}}}))
        shutil.copyfile(certs/'ca.pem',self.directory/'ca.pem')
        return self.finish_prepare()

    def source_readiness_resume(self):
        """Admit only the installed source whose final alias readiness failed."""
        base.require(self.arch=='arm64' and self.data.get('control_staged') and
                     not self.data.get('prepared') and 'prepare' not in self.data.get('completed',{}),
                     'no unaccepted ARM source readiness boundary')
        attempts=sorted(self.directory.glob('prepare-*.exit'))
        base.require(attempts and attempts[-1].read_text().strip() not in ('','0'),
                     'an actual failed source preparation receipt is required')
        log=self.directory/'product-setup-213.log'
        original=self.directory/'product-setup-213-before-readiness-resume.log'
        text=(original if original.exists() else log).read_text()
        base.require('TASK [harbor : install harbor]' in text and
                     'Timeout when waiting for harbor-arm:28443' in text and
                     'failed=1' in text and 'unreachable=0' in text,
                     'source failure is not the final inventory-alias readiness')
        if not original.exists():shutil.copyfile(log,original)
        self.python(self.server, '''
from pathlib import Path
import hashlib,json,subprocess
p=Path(payload['prefix']);assert not p.is_symlink() and (p/'owner').read_text()==payload['run_id']
assert not (p/'source-ledger').exists(),'source ledger already initialized'
package=p/'data/harbor-offline-installer-v2.13.0.tgz'
assert package.is_file() and not package.is_symlink()
assert hashlib.sha256(package.read_bytes()).hexdigest()==payload['sha256']
assert hashlib.sha256((p/'certs/ca.pem').read_bytes()).hexdigest()==payload['ca_sha256']
ids=subprocess.check_output(['docker','ps','-q'],text=True).split();assert ids
rows=json.loads(subprocess.check_output(['docker','inspect',*ids]))
assert {r['Name'] for r in rows}=={'/harbor-log','/registry','/registryctl','/redis','/harbor-db','/harbor-core','/harbor-portal','/harbor-jobservice','/nginx'}
assert all(r['State']['Running'] and r['State'].get('Health',{}).get('Status')=='healthy' for r in rows)
for row in rows:
 image=json.loads(subprocess.check_output(['docker','image','inspect',row['Image']]))[0]
 assert image['Architecture']=='arm64' and row['Config']['Image'].startswith('goharbor/') and row['Config']['Image'].endswith(':v2.13.0-aarch64')
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'sha256':SOURCE_SHA[self.arch],
     'ca_sha256':base.digest(self.directory/'ca.pem')})

    def finish_prepare(self, *, resume=False):
        """Continue only the verified source-install boundary, retaining supply."""
        product=self.directory/'product';cluster=product/'clusters'/self.ns
        base.require(self.data.get('fixture_hosts')==[base.SERVER,base.ARM,base.NODE] and
                     self.data.get('runtime_started') and not self.data.get('prepared'),
                     'no complete owned preparation boundary to continue')
        base.require(base.digest(product/'down/harbor-offline-installer-v2.13.0.tgz')==SOURCE_SHA[self.arch],
                     'the retained source package changed')
        configuration=yaml.safe_load((cluster/'config.yml').read_text())
        base.require(configuration['HARBOR_PATH']==self.prefix+'/data' and configuration['HARBOR_VER']=='v2.13.0',
                     'source preparation configuration changed')
        for host in self.data['fixture_hosts']:
            base.require(self.remote(host,'cat '+self.prefix+'/owner').stdout.decode()==self.plan['run_id'],
                         'source preparation ownership changed')
        info=json.loads(self.remote(base.SERVER,'docker info --format "{{json .}}"').stdout)
        base.require(info['DockerRootDir']==self.prefix+'/docker','source runtime ownership changed')
        if resume:self.source_readiness_resume()
        else:
            self.python(self.server,'''\nfrom pathlib import Path\nassert not (Path(payload)/'data').exists(),'inspect partially installed source before retry'\n''',self.prefix)
            if not self.data.get('control_staged'):self.stage_control()
        self.cli('setup',self.ns,'11','--start-at-task',
                 shlex.quote('check harbor status ready or not' if resume else
                             'Validate the path consumed by the official Harbor prepare script'),log='product-setup-213.log')
        configuration=yaml.safe_load(self.remote(self.server,'cat '+self.prefix+'/data/harbor/harbor.yml').stdout)
        self.data['admin']=configuration['harbor_admin_password'];self.data['version']='v2.13.0';self.record()
        for host in (base.SERVER,base.ARM):
            self.transfer(host,'/etc/docker/certs.d/'+base.AUTHORITY+'/ca.crt',(self.directory/'ca.pem').read_bytes())
        trust='/etc/containerd/certs.d/'+base.AUTHORITY
        self.transfer(base.NODE,trust+'/ca.crt',(self.directory/'ca.pem').read_bytes())
        self.transfer(base.NODE,trust+'/hosts.toml',('server = "https://'+base.AUTHORITY+'"\n[host."https://'+base.AUTHORITY+'"]\n'
                      '  capabilities = ["pull", "resolve"]\n  ca = "'+trust+'/ca.crt"\n').encode())
        self.transfer(self.server,self.prefix+'/harbor_fixture.py',(ROOT/'upgrade/lab/harbor_fixture.py').read_bytes())
        self.python(self.server,'''\nfrom pathlib import Path\np=Path(payload);p.mkdir(mode=0o700)\n''',self.prefix+'/source-ledger')
        settings={'hostname':base.DOMAIN,'port':base.PORT,'password':self.data['admin'],
                  'ca':self.prefix+'/certs/ca.pem','docker':'/usr/local/bin/docker'}
        self.transfer(self.server,self.prefix+'/source-ledger/settings.json',json.dumps(settings).encode())
        self.data['prepared']=True;self.record()
        with self.transport():
            self.complete('prepare',{'native':self.version_health('v2.13.0'),'source_ledger':self.ledger('create'),
                                    'source_package_sha256':SOURCE_SHA[self.arch],'config_sha256':base.digest(cluster/'config.yml')})

    def accepted(self, stage):
        path = self.directory / (stage + '.json')
        base.require(path.exists() and base.digest(path) == self.data.get('completed', {}).get(stage),
                     'maintenance prerequisite missing or changed: ' + stage)
        row = json.loads(path.read_text()); prefix = Path(row['receipt_prefix'])
        base.require(prefix.parent == self.directory and prefix.name.startswith(stage+'-'), 'foreign durable receipt')
        base.require(all(Path(str(prefix)+suffix).read_text().strip() == '0' for suffix in ('.exit', '.finalized')),
                     'maintenance prerequisite lacks durable zero')
        log = Path(str(prefix)+'.log').read_text()
        base.require(log.splitlines().count(row['marker']) == 1 and 'HARBOR_PRODUCTION_EXIT rc=0' in log
                     and 'Traceback (most recent call last)' not in log, 'maintenance marker/exit mismatch')
        return row

    def complete(self, stage, result):
        marker = 'HARBOR_MAINTENANCE_' + stage.upper().replace('-', '_') + '_PASS'
        result.update(run_id=self.plan['run_id'], stage=stage, marker=marker, server=self.server,
                      architecture=self.arch, ended=time.time(), runner_sha256=base.digest(__file__),
                      receipt_prefix=os.environ['HARBOR_PRODUCTION_RECEIPT_PREFIX'])
        base.save(self.directory / (stage+'.json'), result)
        self.data.setdefault('completed', {})[stage] = base.digest(self.directory / (stage+'.json'))
        self.record(); print(marker, flush=True)

    @contextmanager
    def transport(self):
        """Recycle private forwarding daemons; never change the host sshd policy."""
        tunnels, units = [], []
        try:
            # Both native clients and K8s use the same TLS SAN and authentication.
            # The AMD host supplies the reachable LAN endpoint for ARM Harbor.
            for host in (base.NODE, base.SERVER):
                if host == base.SERVER and self.server == base.SERVER: continue
                self.python(host, r'''
from pathlib import Path
p=Path(payload);h=Path('/etc/hosts');old=(p/'hosts.appended').read_bytes()
new=old.replace(b'127.0.0.1 ',b'192.168.122.217 ',1)
assert h.read_bytes().count(old)==1
h.write_bytes(h.read_bytes().replace(old,new,1));(p/'hosts.appended').write_bytes(new)
''', self.prefix)
            for host in (base.ARM, base.SERVER):
                unit = 'kubeauto-hmp-forward-' + ('arm' if host == base.ARM else 'amd')
                config = ('ListenAddress 127.0.0.1\nPort 22822\nHostKey /etc/ssh/ssh_host_ed25519_key\n'
                          'AuthorizedKeysFile /root/.ssh/authorized_keys\nPermitRootLogin prohibit-password\n'
                          'PasswordAuthentication no\nKbdInteractiveAuthentication no\nUsePAM no\nAllowUsers root\n'
                          'AllowTcpForwarding yes\nPermitOpen 127.0.0.1:28443\n'
                          'PermitListen 127.0.0.1:28443 192.168.122.217:28443\nGatewayPorts clientspecified\n'
                          'PidFile '+self.prefix+'/forwarding.pid\nLogLevel ERROR\n')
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
                self.python(host, '''
from pathlib import Path
import subprocess
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
assert subprocess.run(['systemctl','is-active','--quiet',payload['unit']]).returncode!=0
for name,value in payload['files'].items():
 f=p/name
 if f.exists():assert f.read_text()==value
 else:f.write_text(value);f.chmod(0o600)
''', {'prefix': self.prefix, 'run_id': self.plan['run_id'], 'unit': unit,
      'files': {'forwarding.conf': config, 'forwarding-relay.py': relay}})
                self.remote(host, 'sshd -t -f '+self.prefix+'/forwarding.conf')
                self.remote(host, 'systemd-run --unit='+unit+' --collect /usr/sbin/sshd -D -f '+self.prefix+'/forwarding.conf')
                units.append((host,unit))
            def options(host):
                relay = shlex.join(base.ssh(host)+['root@'+host,'python3 -u '+self.prefix+'/forwarding-relay.py'])
                return base.SSH+['-p','22822','-o','HostKeyAlias='+host,'-o','ProxyCommand='+relay]
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0)); self.local_port=sock.getsockname()[1]
            requests=[(self.server,'-L',f'127.0.0.1:{self.local_port}:127.0.0.1:{base.PORT}')]
            if self.server == base.SERVER:
                requests.append((base.ARM,'-R',f'127.0.0.1:{base.PORT}:127.0.0.1:{self.local_port}'))
            else:
                requests.append((base.SERVER,'-R',f'192.168.122.217:{base.PORT}:127.0.0.1:{self.local_port}'))
            for host,flag,forward in requests:
                p=subprocess.Popen(options(host)+['-N','-o','ExitOnForwardFailure=yes',flag,forward,'root@'+host],
                                   stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
                tunnels.append(p)
            deadline = time.monotonic()+30
            while True:
                base.require(all(p.poll() is None for p in tunnels),'owned forwarding stopped during startup')
                try:
                    with socket.create_connection(('127.0.0.1',self.local_port),timeout=1):
                        break
                except OSError:
                    base.require(time.monotonic()<deadline,'owned forwarding did not open')
                    time.sleep(.2)
            base.require(all(p.poll() is None for p in tunnels),'owned forwarding stopped')
            yield
            base.require(all(p.poll() is None for p in tunnels),'owned forwarding lost')
        finally:
            for p in reversed(tunnels):
                p.terminate();p.wait(timeout=10)
                (self.directory/('tunnel-'+str(p.pid)+'.stderr')).write_bytes(p.stderr.read());p.stderr.close()
            for host,unit in reversed(units):self.remote(host,'systemctl stop '+unit)

    def maintenance(self, operation, backup, target=None):
        args=['upgrade',self.ns,'--harbor',operation,'--harbor-backup-dir',self.prefix+'/backups/'+backup]
        if operation=='backup':args+=['--harbor-ca-file',self.prefix+'/certs/ca.pem']
        if operation=='upgrade':
            args+=['--harbor-target-version',target,'--harbor-target-package',self.prefix+'/packages/'+target+'.tgz']
            if target=='v2.16.0':args+=['--harbor-bridge-package',self.prefix+'/packages/v2.14.6.tgz']
        return self.cli(*args,log='product-'+operation+'-'+backup+'.log')

    def version_health(self, expected):
        version=self.api('GET','systeminfo')['harbor_version'].split('-')[0]
        base.require(version==expected,'wrong running Harbor target: '+version)
        base.require(self.api('GET','health')['status']=='healthy','Harbor not fully healthy')
        images=json.loads(self.python(self.server, '''
import subprocess
ids=subprocess.check_output(['docker','ps','-q'],text=True).split()
rows=json.loads(subprocess.check_output(['docker','inspect',*ids]))
result=[]
for row in rows:
 image=json.loads(subprocess.check_output(['docker','image','inspect',row['Image']]))[0]
 result.append({'image':row['Config']['Image'],'id':row['Image'],'architecture':image['Architecture'],
                'running':row['State']['Running'],'health':row['State'].get('Health',{}).get('Status')})
print(json.dumps(result))
''').stdout)
        base.require(images and all(r['architecture']==self.arch and r['running'] and
                     r['image'].startswith('goharbor/') and r['image'].split(':')[-1].split('-')[0]==expected
                     for r in images),'native Harbor runtime identity mismatch')
        return {'version':version,'images':images}

    def ledger(self, action):
        result=self.prefix+'/source-ledger/result-'+str(time.time_ns())+'.json'
        self.remote(self.server,shlex.join(['python3','-B',self.prefix+'/harbor_fixture.py',action,
                    '--settings',self.prefix+'/source-ledger/settings.json','--state',self.prefix+'/source-ledger',
                    '--result',result]),log='source-ledger-'+action+'-'+str(time.time_ns())+'.log')
        return json.loads(self.remote(self.server,'cat '+result).stdout)

    def case(self, version):
        case = Case(self,version)
        if hasattr(self, 'local_port'):
            case.local_port = self.local_port
        return case

    def run_case(self, version, stage):
        self.accepted('upgrade-'+('214' if version=='v2.14.6' else '215'))
        case=self.case(version)
        self.version_health(version)
        if stage=='prepare':
            for host in (base.SERVER,base.ARM):
                self.python(host,'''\nfrom pathlib import Path\np=Path(payload['path']);assert not p.exists();p.mkdir(parents=True,mode=0o700)\n(p/'owner').write_text(payload['run_id'])\n''',{'path':case.prefix,'run_id':self.plan['run_id']})
            shutil.copyfile(self.directory/'ca.pem',case.directory/'ca.pem')
            case.data['prepared']=True;case.record()
            return case.complete('prepare',{'native_target':self.version_health(version),'source_ledger':self.ledger('verify')})
        case.prerequisites(stage)
        if stage=='kubernetes':self.ledger('verify')
        getattr(case,{'identity':'identities'}.get(stage,stage))()

    def upgrade(self, label):
        version=VERSIONS[label]
        prior='prepare' if label=='214' else 'restore-214'
        self.accepted(prior)
        backup=self.source_checkpoint() if label=='214' else 'to-'+label
        self.maintenance('backup',backup)
        self.maintenance('upgrade',backup,version)
        self.data['version']=version;self.record()
        self.complete('upgrade-'+label,{'native':self.version_health(version),'source_ledger':self.ledger('verify')})

    def source_checkpoint(self):
        name=self.data.get('source_checkpoint','to-214')
        base.require(name=='to-214' or (self.arch=='arm64' and name in ('to-214-metadata2','to-214-metadata3')),
                     'foreign source checkpoint')
        return name

    def retry_source_upgrade(self):
        """Use a new checkpoint after a verified package/fixture recovery."""
        prior=self.data.get('source_checkpoint')
        base.require(self.arch=='arm64' and 'upgrade-214' not in self.data.get('completed',{}) and
                     prior in (None,'to-214-metadata2'),'no unaccepted source upgrade to repair')
        self.accepted('prepare')
        attempts=sorted(self.directory.glob('upgrade-214-*.exit'))
        base.require(attempts and attempts[-1].read_text().strip()=='1','actual failed source upgrade required')
        checkpoint='to-214-metadata3' if prior else 'to-214-metadata2'
        original=prior or 'to-214'
        recovery=self.directory/('queue-tag-repair-source-recovery.json' if prior else
                                 'metadata-repair-source-recovery.json')
        base.require(recovery.is_file() and json.loads(recovery.read_text())['native']['version']=='v2.13.0',
                     'verified original source recovery required')
        if prior:
            result=json.loads(recovery.read_text())
            base.require(result.get('owned_tag_repair',{}).get('removed_reference')==
                         'goharbor/redis-photon:v2.14.6' and
                         result['owned_tag_repair'].get('no_consumers_verified') is True,
                         'verified owned queue tag repair required')
            failure=self.directory/'product-upgrade-to-214-metadata2.log'
            base.require(failure.is_file() and 'an existing target tag has different bytes; '
                         'the migration will not overwrite it' in failure.read_text(),
                         'only the recorded target-tag refusal may use this retry')
        self.python(self.server, '''
from pathlib import Path
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
backup=p/'backups'/payload['original'];r=json.loads((backup/'receipt.json').read_text())
assert r['phase']=='restored' and r['source']=='v2.13.0' and r['architecture']=='arm64'
assert r['data_directory']==str(p/'data')
assert (backup/'preserved-quarantine').is_dir()
assert not (p/'backups'/payload['checkpoint']).exists() and not (p/'clients').exists()
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'original':original,'checkpoint':checkpoint})
        self.version_health('v2.13.0');self.ledger('verify')
        self.stage_control()
        self.data['source_checkpoint']=checkpoint;self.record()
        return self.upgrade('214')

    def case_snapshot(self, case):
        def select(value, keys):return {key:value[key] for key in keys if key in value}
        project=case.api('GET','projects/'+case.project)
        return {'project':select(project,['project_id','name']),
                'visibility':project['metadata']['public'],
                'robots':[select(case.api('GET','robots/'+str(r['id'])),
                                 ['id','name','level','disable','permissions','duration','expires_at'])
                          for r in case.data['robots'].values()],
                'immutable':[dict(rule,disabled=rule.get('disabled',False))
                             for rule in case.api('GET','projects/'+case.project+'/immutabletagrules')],
                'quota':[select(q,['id','hard','ref']) for q in case.api('GET',
                         'quotas?reference=project&reference_id='+str(case.data['other_project_id']))],
                'retention':select(case.api('GET','retentions/'+str(project['metadata']['retention_id'])),
                                   ['id','algorithm','scope','rules','trigger']),
                'indexes':{v:case.artifact('web',v)['digest'] for v in ('v1','v2')},
                'rotated':case.artifact('web','rotated')['digest'],
                'keeper':case.artifact('lifecycle','keep')['digest']}

    def verify_case(self, case, snapshot):
        base.require(self.canonical_snapshot(self.case_snapshot(case))==self.canonical_snapshot(snapshot),
                     'target project/identity/policy/data changed')
        for host,arch in ((base.SERVER,'amd64'),(base.ARM,'arm64')):
            result=case.native_run(host,base.AUTHORITY+'/'+case.project+'/web:v1','v1')
            base.require(result['architecture']==arch,'restored native content selected wrong CPU')
        source=base.AUTHORITY+'/'+case.project+'/web:v1-amd64'
        case.docker(base.SERVER,['push',source],identity=case.identity('reader'),expected=r'denied|unauthorized|insufficient.scope')
        case.business('v1')
        return {'snapshot_sha256':hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).hexdigest(),
                'native_clients':['amd64','arm64'],'kubernetes_http':'v1','pull_only_push':'denied'}

    @staticmethod
    def canonical_snapshot(snapshot):
        # Harbor reconstructs robot permissions from RBAC rows and a Go map;
        # access order is not an authorization property. Preserve every field,
        # including duplicates, and normalize only these unordered collections.
        result=json.loads(json.dumps(snapshot))
        key=lambda value:json.dumps(value,sort_keys=True)
        for robot in result.get('robots',[]):
            for permission in robot['permissions']:
                permission['access']=sorted(permission['access'],key=key)
            robot['permissions']=sorted(robot['permissions'],key=key)
        return result

    def restore_target(self, label, *, resume=False):
        version=VERSIONS[label];case=self.case(version)
        for group in GROUPS:case.accepted(group)
        saved=self.directory/('stopping-'+label+'-snapshot.json')
        resumed=None
        if resume:
            attempts=sorted(self.directory.glob('restore-'+label+'-*.exit'))
            base.require(attempts and attempts[-1].read_text().strip() not in ('','0'),
                         'an actual failed restore-verification receipt is required')
            resumed=json.loads(self.python(self.server, '''
from pathlib import Path
import hashlib
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
f=p/'backups'/('stopping-'+payload['label'])/'receipt.json';r=json.loads(f.read_text())
assert r['phase']=='restored' and r['source']==payload['version'] and r['data_directory']==str(p/'data')
assert Path(r['quarantine']).is_dir() and not Path(r['quarantine']).is_symlink()
print(json.dumps({'receipt':str(f),'sha256':hashlib.sha256(f.read_bytes()).hexdigest(),'phase':r['phase']}))
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'label':label,'version':version}).stdout)
            # Old failed attempts did not persist their pre-backup API snapshot.
            # Keep that boundary explicit; the product revalidates the original
            # archive checkpoint, while accepted case receipts anchor content,
            # identity and policy assertions. Never claim a recovered snapshot.
            snapshot=json.loads(saved.read_text()) if saved.exists() else self.case_snapshot(case)
            resumed['snapshot_origin']='pre-backup-file' if saved.exists() else 'post-restore-resumed-verification'
            self.restored_case_anchors(case,snapshot)
            for host in (base.SERVER,base.ARM):
                self.python(host, '''
import subprocess
name=payload['name'];subprocess.run(['docker','info'],check=True,capture_output=True)
p=subprocess.run(['docker','inspect',name],capture_output=True)
if p.returncode==0:
 r=json.loads(p.stdout)[0]
 assert r['State']['Status']=='created' and r['Config']['Image']==payload['image']
 subprocess.run(['docker','rm',name],check=True,capture_output=True)
else:assert b'No such' in p.stderr
''',{'name':case.ns+'-http','image':base.AUTHORITY+'/'+case.project+'/web:v1'})
        else:
            base.require(not saved.exists(),'saved restore boundary exists; inspect it before repeating backup')
            snapshot=self.case_snapshot(case);base.save(saved,snapshot)
            self.maintenance('backup','stopping-'+label)
        self.maintenance('restore','stopping-'+label)
        self.complete('restore-'+label,{'native':self.version_health(version),'source_ledger':self.ledger('verify'),
                     'target_data':self.verify_case(case,snapshot),'snapshot':snapshot,
                     'resumed_verification':resumed,
                     'retained_quarantine':self.retain_quarantine('stopping-'+label)})

    def restored_case_anchors(self,case,snapshot):
        base.require(snapshot['project']=={'project_id':case.data['project_id'],'name':case.project} and
                     snapshot['visibility']=='false','restored project identity changed')
        for robot in snapshot['robots']:
            match=next(((name,r) for name,r in case.data['robots'].items() if r['id']==robot['id']),None)
            base.require(match is not None,'restored robot identity changed')
            role,original=match
            permissions=robot['permissions']
            access={(a['resource'],a['action']) for p in permissions for a in p['access']}
            expected={('repository','pull')}|({('repository','push')} if role=='publisher' else set())
            base.require(all(robot[k]==original[k] for k in ('id','name','expires_at')) and
                         robot['level']=='project' and robot.get('duration',1)==1 and
                         len(permissions)==1 and permissions[0]['kind']=='project' and
                         permissions[0]['namespace']==case.project and access==expected and
                         not robot.get('disable',False),'restored robot identity or privileges changed')
        base.require(len(snapshot['robots'])==len(case.data['robots']) and
                     snapshot['indexes']=={v:case.data['indexes'][v]['index_digest'] for v in ('v1','v2')} and
                     snapshot['rotated']==case.data['images']['v1-amd64'] and
                     snapshot['keeper']==case.data['images']['v2-amd64'],'restored accepted content changed')
        governance=case.accepted('governance')
        base.require(len(snapshot['quota'])==1 and snapshot['quota'][0]['hard']['storage']==governance['quota']['hard'],
                     'restored quota changed')
        base.require(len(snapshot['immutable'])==1 and not snapshot['immutable'][0]['disabled'] and
                     snapshot['immutable'][0]['tag_selectors']==[{'kind':'doublestar','decoration':'matches','pattern':'v1'}],
                     'restored immutable release policy changed')
        retention=snapshot['retention']
        base.require(retention['scope']=={'level':'project','ref':case.data['project_id']} and
                     len(retention['rules'])==1 and retention['rules'][0]['tag_selectors'][0]['pattern']=='keep',
                     'restored retention policy changed')

    def retain_quarantine(self, backup):
        # Preserve the restored-away tree in its original recovery directory,
        # freeing the fixed quarantine name for a distinct, newer checkpoint.
        return json.loads(self.python(self.server, '''
from pathlib import Path
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
backup=p/'backups'/payload['backup'];receipt=json.loads((backup/'receipt.json').read_text())
assert receipt['phase']=='restored' and receipt['data_directory']==str(p/'data')
q=p/('data.before-restore-'+receipt['source_config_sha256'][:12])
assert receipt['quarantine']==str(q) and q.is_dir() and not q.is_symlink()
destination=backup/'preserved-quarantine';assert not destination.exists()
q.rename(destination)
print(json.dumps({'backup':str(backup),'quarantine':str(destination),'original_receipt_unchanged':True}))
''', {'prefix':self.prefix,'run_id':self.plan['run_id'],'backup':backup}).stdout)

    def restore_boundary(self, backup, version):
        self.maintenance('restore',backup)
        result={'native':self.version_health(version),'source':self.ledger('verify')}
        result['retained_quarantine']=self.retain_quarantine(backup)
        return result

    def resume_main_path(self):
        """Admit only the failed post-migration verification boundary."""
        attempts=sorted(self.directory.glob('paths-*.exit'))
        base.require(attempts and attempts[-1].read_text().strip() not in ('','0'),
                     'an actual failed paths receipt is required')
        base.require('paths' not in self.data.get('completed',{}),'accepted paths are immutable')
        boundary=json.loads(self.python(self.server, '''
from pathlib import Path
import hashlib
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
f=p/'backups/main-216/receipt.json';r=json.loads(f.read_text())
assert r['phase']=='v2.16.0-ready' and r['source']=='v2.15.5' and r['target']=='v2.16.0'
assert r['data_directory']==str(p/'data') and r['architecture']==payload['architecture']
for name in ['214-direct-216','213-direct-215']:assert not (p/'backups'/name).exists()
print(json.dumps({'receipt':str(f),'sha256':hashlib.sha256(f.read_bytes()).hexdigest(),'phase':r['phase']}))
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'architecture':self.arch}).stdout)
        # The product's idempotent entry validates the original archive and
        # current health; it does not repeat the already completed migration.
        self.maintenance('upgrade','main-216','v2.16.0')
        return boundary

    def paths(self, *, resume=False):
        self.accepted('restore-215')
        results={}
        # Main chain carries newly written stopping-release content and identities.
        if resume:results['resumed_main_boundary']=self.resume_main_path()
        else:
            self.maintenance('backup','main-216')
            self.maintenance('upgrade','main-216','v2.16.0')
        results['main']={'native':self.version_health('v2.16.0'),'source':self.ledger('verify'),'targets':{}}
        for label,version in VERSIONS.items():
            snapshot=json.loads((self.directory/('restore-'+label+'.json')).read_text())['snapshot']
            results['main']['targets'][version]=self.verify_case(self.case(version),snapshot)
        # Unwind the actual checkpoint chain. An older checkpoint cannot own
        # containers installed by a later, independently checkpointed upgrade.
        results['return-to-215']=self.restore_boundary('main-216','v2.15.5')
        results['return-to-214']=self.restore_boundary('to-215','v2.14.6')
        self.maintenance('backup','214-direct-216')
        self.maintenance('upgrade','214-direct-216','v2.16.0')
        snapshot=json.loads((self.directory/'restore-214.json').read_text())['snapshot']
        results['214-to-216']={'native':self.version_health('v2.16.0'),'source':self.ledger('verify'),
                              'target':self.verify_case(self.case('v2.14.6'),snapshot)}
        results['return-from-direct-216']=self.restore_boundary('214-direct-216','v2.14.6')
        results['return-to-213']=self.restore_boundary(self.source_checkpoint(),'v2.13.0')
        self.maintenance('backup','213-direct-215')
        self.maintenance('upgrade','213-direct-215','v2.15.5')
        results['213-to-215']={'native':self.version_health('v2.15.5'),'source':self.ledger('verify')}
        self.data['version']='v2.15.5';self.record()
        self.complete('paths',results)

    def resume_direct_paths(self):
        """Continue only the recovered ARM PG15.20/old-PG18.6 failure.

        The earlier main-chain API/native-client verification completed before
        the failing call in the immutable producer. Preserve that failed parent;
        do not repeat accepted stopping cases or the already restored chain.
        """
        base.require(self.arch=='arm64','database compatibility retry is ARM-only')
        base.require('paths' not in self.data.get('completed',{}),'accepted paths are immutable')
        attempts=sorted(self.directory.glob('paths-*.exit'))
        base.require(attempts and attempts[-1].read_text().strip()=='1','an actual failed paths receipt is required')
        prefix=Path(str(attempts[-1])[:-5]);log=Path(str(prefix)+'.log');producer=Path(str(prefix)+'.py')
        base.require("self.maintenance('upgrade','214-direct-216','v2.16.0')" in log.read_text()
                     and 'log=product-upgrade-214-direct-216.log' in log.read_text(),
                     'only the recorded direct migration failure may continue')
        recovery=self.directory/'direct-pg-source-recovery.json'
        result=json.loads(recovery.read_text())
        base.require(result['target']['native_clients']==['amd64','arm64']
                     and result['target']['pull_only_push']=='denied','verified source recovery required')
        admission=json.loads((self.directory/'pg187-package-admission.json').read_text())
        base.require(admission['package_sha256']==PACKAGES['v2.16.0']['arm64']
                     and admission['old_tag_removed_without_consumers'] is True,
                     'fixed package and exact unconsumed old tag cleanup required')
        boundary=json.loads(self.python(self.server, '''
from pathlib import Path
import hashlib
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
for name,source,target in [('main-216','v2.15.5','v2.16.0'),('to-215','v2.14.6','v2.15.5'),
                           ('214-direct-216','v2.14.6','v2.16.0')]:
 b=p/'backups'/name;r=json.loads((b/'receipt.json').read_text())
 assert r['phase']=='restored' and r['source']==source and r['target']==target
 assert r['architecture']=='arm64' and r['data_directory']==str(p/'data')
 assert (b/'preserved-quarantine').is_dir()
for name in ['214-direct-216-pg187','213-direct-215']:assert not (p/'backups'/name).exists()
print(json.dumps({'restored_checkpoints':['main-216','to-215','214-direct-216']}))
''',{'prefix':self.prefix,'run_id':self.plan['run_id']}).stdout)
        self.version_health('v2.14.6');self.ledger('verify')
        self.stage_control()
        results={'resumed_direct_boundary':boundary,
                 'prior_main_execution':{'failed_parent_prefix':str(prefix),
                    'failed_parent_log_sha256':hashlib.sha256(log.read_bytes()).hexdigest(),
                    'producer_sha256':hashlib.sha256(producer.read_bytes()).hexdigest(),
                    'reuse':'Main app/schema and clients unchanged; new DB uses the accepted 2.15 PG18.7 base. The direct path below exercises the changed PG15-to-18 migration and 2.16 schema/content/authorization.'}}
        checkpoint='214-direct-216-pg187'
        self.maintenance('backup',checkpoint)
        self.maintenance('upgrade',checkpoint,'v2.16.0')
        snapshot=json.loads((self.directory/'restore-214.json').read_text())['snapshot']
        results['214-to-216']={'native':self.version_health('v2.16.0'),'source':self.ledger('verify'),
                              'target':self.verify_case(self.case('v2.14.6'),snapshot)}
        results['return-from-direct-216']=self.restore_boundary(checkpoint,'v2.14.6')
        results['return-to-213']=self.restore_boundary(self.source_checkpoint(),'v2.13.0')
        self.maintenance('backup','213-direct-215')
        self.maintenance('upgrade','213-direct-215','v2.15.5')
        results['213-to-215']={'native':self.version_health('v2.15.5'),'source':self.ledger('verify')}
        self.data['version']='v2.15.5';self.record()
        self.complete('paths',results)

    def cleanup_images(self):
        for host in (base.SERVER,base.ARM):
            self.python(host, '''
import subprocess
rows=[json.loads(line) for line in subprocess.check_output(
 ['docker','image','ls','--digests','--format','{{json .}}'],text=True).splitlines()]
refs=set()
for row in rows:
 repository=row['Repository']
 if not repository.startswith(payload+'/'):continue
 if row['Tag']!='<none>':refs.add(repository+':'+row['Tag'])
 else:
  assert row['Digest']!='<none>','owned repository has no deletable reference'
  refs.add(repository+'@'+row['Digest'])
if refs:subprocess.run(['docker','image','rm',*sorted(refs)],check=True,capture_output=True)
remaining=subprocess.check_output(['docker','image','ls','--format','{{.Repository}}'],text=True).splitlines()
assert not any(r.startswith(payload+'/') for r in remaining),'owned repository reference remains'
''',base.AUTHORITY)

    def cleanup_network(self):
        return json.loads(self.python(self.server, '''
from pathlib import Path
import subprocess
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
info=json.loads(subprocess.check_output(['docker','info','--format','{{json .}}']))
if payload['isolated']:assert info['DockerRootDir']==str(p/'docker')
else:assert payload['baseline'] is not None,'shared runtime network inventory required'
ids=subprocess.check_output(['docker','network','ls','-q','--no-trunc'],text=True).split()
rows=json.loads(subprocess.check_output(['docker','network','inspect',*ids])) if ids else []
owned=[]
for row in rows:
 if row['Name'] in ['bridge','host','none'] or row['Id'] in (payload['baseline'] or []):continue
 labels=row.get('Labels') or {}
 assert row['Name']=='harbor_harbor' and labels.get('com.docker.compose.project')=='harbor'
 assert labels.get('com.docker.compose.network')=='harbor' and not row.get('Containers'),'foreign or attached network'
 owned.append({'id':row['Id'],'bridge':'br-'+row['Id'][:12]})
for row in owned:
 subprocess.run(['docker','network','rm',row['id']],check=True,capture_output=True)
 assert not Path('/sys/class/net',row['bridge']).exists(),'owned bridge remains'
print(json.dumps({'removed':owned,'preserved_baseline':payload['baseline']}))
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'isolated':self.server==base.SERVER,
     'baseline':self.data['runtime_before'][self.server].get('networks')}).stdout)

    def resume_cleanup_archive(self):
        attempts=sorted(self.directory.glob('cleanup-*.exit'))
        base.require(attempts and attempts[-1].read_text().strip() not in ('','0'),
                     'an actual failed cleanup receipt is required')
        base.require('cleanup' not in self.data.get('completed',{}),'accepted cleanup is immutable')
        retained=json.loads((self.directory/'recovery-archive.json').read_text())
        expected='/var/tmp/kubeauto-harbor-maintenance-evidence/'+self.plan['run_id']+'/'+self.arch
        base.require(retained['host']==self.server and retained['directory']==expected,'foreign cleanup archive')
        self.python(self.server, '''
from pathlib import Path
import hashlib,subprocess
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
assert not subprocess.check_output(['docker','ps','-aq'],text=True).split(),'containers remain after failed cleanup'
a=Path(payload['archive']['directory']);assert not a.is_symlink() and (a/'owner').read_text()==payload['run_id']
actual={str(f.relative_to(a)) for f in a.rglob('*') if f.is_file() and f!=a/'owner'}
assert actual==set(payload['archive']['files']),'archive inventory changed'
for name,row in payload['archive']['files'].items():
 f=a/name;assert not f.is_symlink() and f.stat().st_size==row['size']
 h=hashlib.sha256()
 with f.open('rb') as stream:
  for b in iter(lambda:stream.read(1024*1024),b''):h.update(b)
 assert h.hexdigest()==row['sha256'],'archive bytes changed'
assert not any((p/'backups'/name).exists() for name in ['to-214','to-214-metadata2','to-214-metadata3','stopping-214','to-215',
 'stopping-215','main-216','214-direct-216','214-direct-216-pg187','213-direct-215'])
''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'archive':retained},timeout=1200)
        return retained

    def cleanup(self, *, resume=False):
        if self.arch=='arm64':self.remove_control_key()
        retained=self.resume_cleanup_archive() if resume else None
        # Clean only this runner's exclusive instance. Keep original recovery
        # archives outside the active tree, without a multi-GB VPN recopy.
        for version in VERSIONS.values():
            case=self.case(version)
            case.kubectl('delete','namespace',case.ns,'--ignore-not-found=true','--wait=true','--timeout=120s')
        if self.data.get('prepared') and not resume:
            with self.transport():
                known={'library','upgrade-private'}
                for version in VERSIONS.values():
                    case=self.case(version);known.update((case.project,case.project+'-b'))
                projects=self.api('GET','projects?page_size=100')
                base.require({row['name'] for row in projects}<=known,'foreign project in owned instance; preserve it')
        self.python(self.server,'''\nfrom pathlib import Path\nimport subprocess\np=Path(payload);assert (p/'owner').is_file()\nids=subprocess.check_output(['docker','ps','-aq'],text=True).split()\nrows=json.loads(subprocess.check_output(['docker','inspect',*ids])) if ids else []\nfor row in rows:\n assert row['Config'].get('Labels',{}).get('com.docker.compose.project.working_dir')==str(p)+'/data/harbor','foreign container'\nif ids:subprocess.run(['docker','rm','-f',*ids],check=True,capture_output=True)\n''',self.prefix)
        network=self.cleanup_network()
        if not resume:
            archive='/var/tmp/kubeauto-harbor-maintenance-evidence/'+self.plan['run_id']+'/'+self.arch
            retained=json.loads(self.python(self.server,'''\nfrom pathlib import Path\nimport os,hashlib,shutil\np=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']\ndestination=Path(payload['archive']);assert not destination.exists();destination.mkdir(parents=True,mode=0o700)\nfiles={}\nfor name in ['to-214','to-214-metadata2','to-214-metadata3','stopping-214','to-215','stopping-215','main-216','214-direct-216','214-direct-216-pg187','213-direct-215']:\n src=p/'backups'/name\n if not src.exists():continue\n assert not src.is_symlink()\n src.rename(destination/name)\n for f in sorted((destination/name).rglob('*')):\n  if f.is_file():\n   h=hashlib.sha256()\n   with f.open('rb') as stream:\n    for b in iter(lambda:stream.read(1024*1024),b''):h.update(b)\n   checksum=h.hexdigest()\n   files[str(f.relative_to(destination))]={'sha256':checksum,'size':f.stat().st_size}\n(destination/'owner').write_text(payload['run_id'])\nprint(json.dumps({'host':payload['host'],'directory':str(destination),'files':files,'reclaim':'retain original recovery evidence; delivery owner decides retirement'}))\n''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'archive':archive,'host':self.server},timeout=1200).stdout)
        base.save(self.directory/'recovery-archive.json',retained)
        self.python(self.server, '''
from pathlib import Path
import shutil
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
logs=Path('/var/log/harbor')
assert not logs.is_symlink()
if logs.exists():shutil.rmtree(logs)
''', {'prefix':self.prefix,'run_id':self.plan['run_id']})
        self.cleanup_images()
        self.remote(base.SERVER,'systemctl stop kubeauto-harbor-production')
        if not self.data['runtime_before'][base.ARM]['docker_active']:self.remote(base.ARM,'systemctl stop docker')
        self.python(base.NODE,'''\nimport subprocess\nrows=json.loads(subprocess.check_output(['crictl','images','-o','json']))['images']\nfor r in rows:\n refs=[x for x in r.get('repoDigests',[])+r.get('repoTags',[]) if x.startswith(payload+'/')]\n if refs:subprocess.run(['crictl','rmi',refs[0]],check=True,capture_output=True)\n''',base.AUTHORITY)
        for host in self.data.get('fixture_hosts',[]):
            trust=('/etc/containerd/certs.d/' if host==base.NODE else '/etc/docker/certs.d/')+base.AUTHORITY
            self.python(host,'''\nfrom pathlib import Path\nimport shutil,hashlib\np=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']\nh=Path('/etc/hosts');added=(p/'hosts.appended').read_bytes();current=h.read_bytes();assert current.count(added)==1\nh.write_bytes(current.replace(added,b'',1));assert payload['domain'].encode() not in h.read_bytes()\ntrust=Path(payload['trust'])\nif trust.exists():\n assert hashlib.sha256((trust/'ca.crt').read_bytes()).hexdigest()==payload['ca_sha256']\n assert {f.name for f in trust.iterdir()}<=set(['ca.crt','hosts.toml']);shutil.rmtree(trust)\nif (p/'docker-alias-owned').exists():\n docker=Path('/usr/local/bin/docker');compose=Path('/usr/local/bin/docker-compose')\n assert docker.is_symlink() and str(docker.readlink())=='/usr/bin/docker'\n if compose.exists():\n  assert compose.read_bytes()==Path('/usr/libexec/docker/cli-plugins/docker-compose').read_bytes();compose.unlink()\n docker.unlink()\nshutil.rmtree(p)\n''',{'prefix':self.prefix,'run_id':self.plan['run_id'],'domain':base.DOMAIN,'trust':trust,
      'ca_sha256':base.digest(self.directory/'ca.pem') if (self.directory/'ca.pem').exists() else None})
        self.python(base.SERVER,'''\nfrom pathlib import Path\nimport shutil\nassert not Path('/var/run/docker.sock').exists()\np=Path('/var/log/harbor')\nif p.exists():shutil.rmtree(p)\n''')
        nodes=json.loads(self.remote(base.CONTROL,'kubectl get nodes -o json').stdout)
        base.require(all(any(c['type']=='Ready' and c['status']=='True' for c in n['status']['conditions'])
                         for n in nodes['items']),'shared Kubernetes lost Ready')
        for host in (base.SERVER,base.ARM):
            self.python(host,'''\nimport subprocess,socket\nfor unit in ['kubeauto-hmp-forward-arm','kubeauto-hmp-forward-amd']:\n assert subprocess.run(['systemctl','is-active','--quiet',unit]).returncode!=0\ns=socket.socket();s.bind(('127.0.0.1',22822));s.close()\n''')
        if self.data.get('control_created'):
            self.python(base.SUPPLY, '''
from pathlib import Path
import hashlib,shutil
p=Path(payload['prefix']);assert (p/'owner').read_text()==payload['run_id']
for row in payload['records']:
 f=Path(row['path']);assert not f.is_symlink()
 if f.exists():assert hashlib.sha256(f.read_bytes()).hexdigest()==row['sha256']
for row in payload['records']:
 f=Path(row['path'])
 if f.exists():f.unlink()
parents={name for row in payload['records'] for name in row['parents']}
for name in sorted(parents,key=lambda s:len(Path(s).parts),reverse=True):
 parent=Path(name)
 if parent.exists() and not any(parent.iterdir()):parent.rmdir()
shutil.rmtree(p)
''', {'prefix':self.prefix,'run_id':self.plan['run_id'],
      'records':self.data.get('control_evidence_owned',[])})
        self.complete('cleanup',{'marker_detail':'LAB_CLEAN_VERIFY_PASS','shared_nodes_ready':len(nodes['items']),
                                'recovery_archive':retained,'network_cleanup':network,'preserved':self.plan['preserved']})
        print('LAB_CLEAN_VERIFY_PASS',flush=True)

    def status(self):
        return validate.main([str(MATRIX),'--status','--component','registry'])

    def run(self, stage):
        if stage=='status':return self.status()
        allowed={'inventory','prepare','resume-prepare','retry-upgrade-214','upgrade-214','upgrade-215','restore-214','restore-215',
                 'resume-restore-214','resume-restore-215','paths','resume-paths','resume-direct-paths','cleanup','resume-cleanup'}
        allowed.update('case-'+label+'-'+group for label in VERSIONS for group in (*GROUPS,'repair-governance'))
        base.require(stage in allowed,'unreviewed maintenance stage')
        if stage not in ('inventory','cleanup','resume-cleanup'):
            from upgrade.product.launcher import admit_static
            admit_static(MATRIX,required=['HMP-01','HMP-02'])
            if stage in ('prepare','resume-prepare'):self.accepted('inventory')
            elif stage.startswith('upgrade-'):
                self.accepted('prepare' if stage.endswith('214') else 'restore-214')
            elif stage=='retry-upgrade-214':self.accepted('prepare')
            elif stage.startswith('case-'):
                _,label,group=stage.split('-',2)
                self.accepted('upgrade-'+label)
                case=self.case(VERSIONS[label])
                if group=='prepare':
                    base.require('prepare' not in case.data.get('completed',{}),'completed stage is reused, not repeated')
                elif group=='repair-governance':case.accepted('identity')
                else:case.prerequisites(group)
            elif stage.startswith(('restore-','resume-restore-')):
                for group in GROUPS:self.case(VERSIONS[stage.split('-')[-1]]).accepted(group)
            elif stage in ('paths','resume-paths','resume-direct-paths'):self.accepted('restore-215')
        with self.leases():
            if stage=='inventory':return super().inventory()
            if stage=='prepare':return self.prepare()
            if stage=='resume-prepare':return self.finish_prepare(resume=True)
            if stage=='cleanup':return self.cleanup()
            if stage=='resume-cleanup':return self.cleanup(resume=True)
            with self.transport():
                if stage.startswith('case-'):
                    _,label,group=stage.split('-',2)
                    if group=='repair-governance':
                        self.version_health(VERSIONS[label])
                        return self.case(VERSIONS[label]).repair_governance()
                    return self.run_case(VERSIONS[label],group)
                if stage.startswith('upgrade-'):return self.upgrade(stage.split('-')[1])
                if stage=='retry-upgrade-214':return self.retry_source_upgrade()
                if stage.startswith('restore-'):return self.restore_target(stage.split('-')[1])
                if stage.startswith('resume-restore-'):return self.restore_target(stage.split('-')[-1],resume=True)
                if stage=='paths':return self.paths()
                if stage=='resume-paths':return self.paths(resume=True)
                if stage=='resume-direct-paths':return self.resume_direct_paths()
                raise ValueError('unknown maintenance stage')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--run-id',required=True)
    parser.add_argument('--architecture',choices=['amd64','arm64'],required=True)
    parser.add_argument('--directory',required=True)
    parser.add_argument('--stage',required=True)
    args=parser.parse_args()
    return Session(args.run_id,args.architecture,args.directory).run(args.stage)


if __name__=='__main__':raise SystemExit(main())
