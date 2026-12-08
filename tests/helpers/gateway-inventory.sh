#!/usr/bin/env bash
# Read-only inventory of the existing 1.36.6 lab; never acquires a lease.
set -euo pipefail
case "${1:-}" in
  '') (( $# == 0 )) || exit 2;;
  --publisher-only)
    (( $# == 1 )) || exit 2
    ssh -T -o BatchMode=yes -o ConnectTimeout=10 root@192.168.47.130 /usr/libexec/platform-python -B - <<'PYPROBE'
import json
from pathlib import Path
import shutil
path = Path('/root/.docker/config.json')
print(json.dumps({'publisher_probe': '192.168.47.130', 'mutation': 'none',
    'docker': shutil.which('docker'),
    'registry_auth_hosts': sorted(json.loads(path.read_text()).get('auths', {})) if path.exists() else [],
    'credential_helper_configured': bool(json.loads(path.read_text()).get('credsStore')) if path.exists() else False,
}, indent=2))
PYPROBE
    exit;;
  *) exit 2;;
esac
ssh -T -o BatchMode=yes -o ConnectTimeout=10 -o ProxyJump=root@192.168.47.130 \
  root@192.168.122.243 python3 -B - <<'PY'
import hashlib
import json
from pathlib import Path
import subprocess
import shutil

base = Path('/usr/local/kubeauto')
cluster = base/'clusters/k8s-dev'
kubectl = shutil.which('kubectl') or '/usr/local/bin/kubectl'
def read(*args):
    result = subprocess.run([kubectl, '--kubeconfig='+str(cluster/'kubectl.kubeconfig'),
                             '--request-timeout=15s', *args], capture_output=True, text=True, timeout=25)
    if result.returncode:
        raise RuntimeError('read-only Kubernetes inventory failed: '+result.stderr[:200])
    return json.loads(result.stdout)
nodes = read('get', 'nodes', '-o', 'json')
pods = read('get', 'pods', '-A', '-o', 'json')
crds = read('get', 'crd', '-o', 'json')
config = {}
if (cluster/'config.yml').exists():
    for line in (cluster/'config.yml').read_text().splitlines():
        if ':' in line:
            key, value = line.split(':', 1)
            if key in ('k8s_ver', 'ingress_nginx_install', 'prom_install',
                       'REGISTRY_HOST_IP', 'KUBE_RESERVED_ENABLED', 'SYS_RESERVED_ENABLED'):
                config[key] = value.strip()
print(json.dumps({
    'mutation': 'none', 'lease': 'none', 'cluster_dir': str(cluster),
    'cluster_uid': read('get', 'namespace', 'kube-system', '-o', 'json')['metadata']['uid'],
    'nodes': [{'name': n['metadata']['name'], 'version': n['status']['nodeInfo']['kubeletVersion'],
               'addresses': n['status']['addresses'], 'conditions': n['status']['conditions'][-1:],
               'unschedulable': n.get('spec', {}).get('unschedulable', False)} for n in nodes['items']],
    'pods_by_namespace': {ns: sum(p['metadata']['namespace'] == ns for p in pods['items'])
                          for ns in sorted({p['metadata']['namespace'] for p in pods['items']})},
    'gateway_crds': [{'name': c['metadata']['name'], 'annotations': c['metadata'].get('annotations', {}),
                      'versions': [v['name'] for v in c['spec']['versions']]} for c in crds['items']
                     if c['spec']['group'] in ('gateway.networking.k8s.io', 'gateway.envoyproxy.io', 'traefik.io')],
    'config': {k: config.get(k) for k in ('k8s_ver', 'ingress_nginx_install', 'prom_install',
                'REGISTRY_HOST_IP', 'KUBE_RESERVED_ENABLED', 'SYS_RESERVED_ENABLED')},
    'tools': {str(f.relative_to(base)): f.exists() for f in (base/'extra-bin/helm', base/'kubecli.py')},
}, ensure_ascii=False, indent=2))
PY
ssh -T -o BatchMode=yes -o ConnectTimeout=10 root@192.168.47.130 /usr/libexec/platform-python -B - <<'PY'
import json
from pathlib import Path
import shutil
path = Path('/root/.docker/config.json')
print(json.dumps({'publisher_probe': '192.168.47.130', 'mutation': 'none',
    'docker': shutil.which('docker'),
    'registry_auth_hosts': sorted(json.loads(path.read_text()).get('auths', {})) if path.exists() else [],
    'credential_helper_configured': bool(json.loads(path.read_text()).get('credsStore')) if path.exists() else False,
}, indent=2))
PY
ssh -T -o BatchMode=yes -o ConnectTimeout=10 -o ProxyJump=root@192.168.47.130 \
  root@192.168.122.2 python3 -B - <<'PY'
import json
from pathlib import Path
import shutil
root = Path('/usr/local/kubeauto')
paths = ('kubecli.py', '.venv/bin/python', 'dist/kubecli', 'bin/kubecli',
         'kube-bin/kubectl', 'extra-bin/helm', 'clusters/aio/config.yml',
         'clusters/k8s-dev/config.yml')
print(json.dumps({'control': '192.168.122.2', 'mutation': 'none',
    'executables': {name: shutil.which(name) for name in ('python3', 'python3.12', 'kubecli', 'docker', 'skopeo')},
    'files': {str(root/name): (root/name).exists() for name in paths},
    'leases': [str(p) for p in Path('/var/lock').glob('kubeauto*')],
    'registry_auth_hosts': sorted(__import__('json').loads(Path('/root/.docker/config.json').read_text()).get('auths', {})) if Path('/root/.docker/config.json').exists() else [],
}, indent=2))
PY
