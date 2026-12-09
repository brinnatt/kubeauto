#!/usr/bin/env python3
"""Fixed gateway gate dispatcher; prerequisite refusal precedes lab access."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('gateway_evidence', ROOT / 'tests/helpers/gateway-evidence.py')
evidence = importlib.util.module_from_spec(spec)
spec.loader.exec_module(evidence)


def helm_render():
    helm = os.environ.get('GATEWAY_HELM') or shutil.which('helm')
    if not helm and (ROOT / 'extra-bin/helm').is_file():
        helm = str(ROOT / 'extra-bin/helm')
    if not helm:
        raise ValueError('set runtime GATEWAY_HELM to the verified Helm v3.19.0 binary')
    version = subprocess.check_output([helm, 'version', '--short'], text=True)
    if not version.startswith('v3.19.0+'):
        raise ValueError('fixed Helm v3.19.0 required')
    spec = importlib.util.spec_from_file_location('gateway_product', ROOT / 'roles/cluster-addon/files/gateway.py')
    product = importlib.util.module_from_spec(spec); spec.loader.exec_module(product)
    raw = yaml.safe_load((ROOT / 'conf/config.yml').read_text())
    for component, version in product.VERSIONS.items():
        prefix = component.replace('-', '_') + '_'
        raw[prefix + 'install'] = 'yes'; raw[prefix + 'ver'] = version
        c = product.configuration(raw, component)
        with tempfile.TemporaryDirectory(prefix='gateway-render-') as temp:
            path = Path(temp) / 'values.yaml'; path.write_text(yaml.safe_dump(product.values(c)))
            out = subprocess.check_output([helm, 'template', component,
                str(ROOT / 'roles/cluster-addon/files/gateway' / product.CHARTS[component]),
                '--namespace', c['namespace'], '--kube-version', '1.36.6', '-f', str(path)], text=True)
            objects = [o for o in yaml.safe_load_all(out) if o]
            if any(o['kind'] in ('CustomResourceDefinition', 'IngressClass', 'Ingress') for o in objects):
                raise ValueError('controller chart unexpectedly changes shared or existing ingress APIs')
            deployment = next(o for o in objects if o['kind'] == 'Deployment')
            pod = deployment['spec']['template']['spec']
            if deployment['spec']['replicas'] != 2 or not pod.get('topologySpreadConstraints'):
                raise ValueError('two-domain controller placement missing')
            if any(':latest' in x['image'] for x in pod['containers']):
                raise ValueError('unfixed runtime image')
            if component == 'traefik' and '--providers.kubernetesgateway.crossprovidernamespaces=' not in pod['containers'][0]['args']:
                raise ValueError('rendered Traefik must explicitly deny cross-provider references')
            print('GATEWAY_CHART_RENDER_PASS component=' + component, flush=True)


def ansible_scope():
    raw = yaml.safe_load((ROOT / 'conf/config.yml').read_text())
    raw.update(base_dir=str(ROOT), cluster_dir='/tmp/gateway-syntax', CLUSTER_NETWORK='calico',
               CONTAINER_RUNTIME='containerd', CHANGE_CA=False)
    with tempfile.TemporaryDirectory(prefix='gateway-ansible-') as temp:
        directory = Path(temp); path = directory / 'vars.json'; path.write_text(json.dumps(raw))
        env = dict(os.environ, ANSIBLE_ROLES_PATH=str(ROOT / 'roles'), ANSIBLE_LOCAL_TEMP=temp,
                   ANSIBLE_LOG_PATH=str(directory / 'ansible.log'))
        for component in ('envoy-gateway', 'traefik'):
            out = subprocess.check_output([str(ROOT / '.venv/bin/ansible-playbook'), '-i', 'localhost,', '-c', 'local',
                str(ROOT / 'playbooks/07.cluster-addon.yml'), '--list-tasks', '--tags', component, '-e', '@' + str(path)],
                env=env, text=True, stderr=subprocess.PIPE)
            tasks = [line.strip() for line in out.splitlines() if 'cluster-addon :' in line]
            if tasks != [f'cluster-addon : Reconcile independent {component} controller\tTAGS: [{component}]']:
                raise ValueError('Ansible tag scope includes unexpected addon tasks: ' + repr(tasks))
            print('GATEWAY_ANSIBLE_SCOPE_PASS component=' + component, flush=True)


def artifact_check():
    path = ROOT / 'tests/evidence/gateway-images.json'
    proof = json.loads(path.read_text())
    expected = {'brinnatt/envoy-gateway:v1.10.0', 'brinnatt/envoy:distroless-v1.40.2',
                'brinnatt/traefik:v3.7.21', 'brinnatt/json-mock:v1.3.1'}
    if set(proof.get('images', {})) != expected:
        raise ValueError('exact runtime and reused fixture inventory required')
    for name, row in proof['images'].items():
        if set(row) < {'dockerhub', 'talkedu'}:
            raise ValueError(name + ': both registry manifests required')
        first, second = row['dockerhub'], row['talkedu']
        if first != second or not set(first.get('platforms', {})) >= {'linux/amd64', 'linux/arm64'}:
            raise ValueError(name + ': dual-registry/architecture identity mismatch')
        if not all(str(d).startswith('sha256:') for d in [first.get('digest'), *first['platforms'].values()]):
            raise ValueError(name + ': manifest digests missing')
    for source in proof.get('raw_evidence', []):
        if evidence.digest(Path(source['path'])) != source['sha256']:
            raise ValueError('artifact raw evidence mismatch')
    if not proof.get('raw_evidence'):
        raise ValueError('artifact raw evidence is required')
    print('GATEWAY_ARTIFACTS_PASS', flush=True)


def local(module):
    if module == 'artifacts':
        artifact_check(); return
    if module == 'documentation':
        review = json.loads((ROOT / 'tests/evidence/gateway-documentation-review.json').read_text())
        if review.get('open_defects') != [] or review.get('reader_paths') != {'novice': 'pass', 'experienced': 'pass'}:
            raise ValueError('documentation review has open defects')
        for path, digest in review['documents'].items():
            if evidence.digest(ROOT / path) != digest:
                raise ValueError('reviewed document changed: ' + path)
        sources = json.loads((ROOT / 'tests/evidence/gateway-sources.json').read_text())
        if not sources.get('directories') or any(x['state'] not in ('digested', 'excluded') for x in sources['directories']):
            raise ValueError('official directory research incomplete')
        print('GATEWAY_DOCUMENTATION_PASS', flush=True); return
    classes = {'static': 'Static', 'disabled': 'Disabled', 'validation': 'Validation'}
    with tempfile.TemporaryDirectory(prefix='kubeauto-gateway-logs-') as temp:
        env = dict(os.environ, KUBEAUTO_LOG_DIR=temp, PYTHONPATH=str(ROOT / 'tests/unit') + ':' + str(ROOT))
        subprocess.run([sys.executable, '-B', '-m', 'unittest', '-v', 'test_gateway_delivery.' + classes[module]],
                       cwd=ROOT, env=env, check=True)
    if module == 'static':
        helm_render()
        ansible_scope()
    print('GATEWAY_' + module.upper() + '_PASS', flush=True)


def launch_live(module, directory):
    # Source sync is isolated from /usr/local/kubeauto and all existing clusters.
    run_id = directory.name
    ssh = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
           '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=3',
           '-o', 'ProxyJump=root@192.168.47.130', 'root@192.168.122.2']
    jumper = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
              'root@192.168.47.130']
    remote = '/var/tmp/kubeauto-gateway/runs/' + run_id
    files = subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=ROOT)
    with tempfile.TemporaryDirectory(prefix='gateway-sync-') as temp:
        names = Path(temp) / 'files'; names.write_bytes(files)
        archive = subprocess.Popen(['tar', '-czf', '-', '--null', '-T', str(names)], cwd=ROOT, stdout=subprocess.PIPE)
        try:
            subprocess.run(ssh + ['umask 077; mkdir -p ' + remote + '; tar -xzf - -C ' + remote], stdin=archive.stdout, check=True)
        finally:
            archive.stdout.close()
            if archive.wait() != 0:
                raise RuntimeError('gateway isolated source archive failed')
    # The jumper owns shared locks and survives loss of the development stream.
    # Its only control connection follows the existing forward VPN route.
    helpers = subprocess.check_output(['tar', '-czf', '-', 'tests/helpers/run-durable-gate.sh',
                                      'tests/helpers/gateway-coordinator.sh'], cwd=ROOT)
    subprocess.run(jumper + ['umask 077; mkdir -p ' + remote + '; tar -xzf - -C ' + remote], input=helpers, check=True)
    command = ('nohup bash ' + remote + '/tests/helpers/run-durable-gate.sh ' + remote +
               '/coordinator-state GATEWAY_COORDINATOR_EXIT bash ' + remote +
               '/tests/helpers/gateway-coordinator.sh ' + run_id + ' ' + module +
               ' >' + remote + '/coordinator.log 2>&1 </dev/null &')
    subprocess.run(jumper + [command], check=True)
    start = time.monotonic()
    while True:
        coordinator = subprocess.run(jumper + ['if test -f ' + remote + '/coordinator-state.finalized; then cat ' +
            remote + '/coordinator-state.finalized; else echo running; fi'], text=True, capture_output=True, check=True).stdout.strip()
        subprocess.run(jumper + ['tail -n 3 ' + remote + '/coordinator.log'], check=True)
        if coordinator not in ('running', '0'):
            data = subprocess.check_output(jumper + ['cat ' + remote + '/coordinator.log'])
            (directory / 'coordinator.log').write_bytes(data)
            raise RuntimeError('gateway coordinator failed rc=' + coordinator + '; retained ' + remote)
        # Durable remote state survives local stream loss; never rerun implicitly.
        result = subprocess.run(ssh + ['if test -f ' + remote + '/state.finalized; then cat ' + remote +
                    '/state.finalized; else echo running; fi'], text=True, capture_output=True, check=True)
        state = result.stdout.strip()
        subprocess.run(ssh + ['tail -n 8 ' + remote + '/console.log'], check=True)
        print(f'GATEWAY_HEARTBEAT module={module} run_id={run_id} elapsed_s={time.monotonic()-start:.0f} durable={state}', flush=True)
        if state != 'running' and coordinator != 'running':
            rc = int(state)
            for suffix in ('exit', 'finalized'):
                data = subprocess.check_output(ssh + ['cat ' + remote + '/state.' + suffix])
                (directory / ('state.' + suffix)).write_bytes(data)
            out = subprocess.check_output(ssh + ['cat ' + remote + '/console.log'])
            (directory / 'remote.log').write_bytes(out)
            if rc:
                raise RuntimeError(f'remote gateway gate failed rc={rc}; retained {remote}')
            text = out.decode()
            if 'LAB_CLEAN_VERIFY_PASS' not in text or 'GATEWAY_' + module.upper() + '_PASS' not in text:
                raise ValueError('missing gateway terminal/cleanup marker')
            print(text, flush=True)
            return
        time.sleep(20)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('module', choices=('status', 'cleanup', *evidence.MODULES))
    parser.add_argument('--execute', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.execute:
        if args.module in ('static', 'disabled', 'validation', 'artifacts', 'documentation'):
            local(args.module)
        else:
            raise ValueError('internal execution is local-only')
        return
    if args.module == 'status':
        subprocess.run([sys.executable, str(ROOT / 'tests/helpers/gateway-evidence.py'), 'status'], check=True)
        return
    matrix = yaml.safe_load(evidence.MATRIX.read_text())
    if args.module not in ('static', 'disabled', 'validation', 'artifacts', 'documentation', 'cleanup'):
        needed = set(evidence.MODULES) - {'full'} if args.module == 'full' else {'static', 'disabled', 'validation', 'artifacts'}
        evidence.require(matrix, needed)
    directory = Path.home() / '.local/share/kubeauto/gateway-runs' / (time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex)
    directory.mkdir(parents=True, mode=0o700)
    log = directory / 'console.log'
    with log.open('w') as stream:
        if args.module in ('static', 'disabled', 'validation', 'artifacts', 'documentation'):
            child = subprocess.Popen(['bash', str(ROOT / 'tests/helpers/run-durable-gate.sh'), str(directory / 'state'),
                'GATEWAY_GATE_EXIT', sys.executable, '-B', __file__, args.module, '--execute'],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in child.stdout:
                print(line, end='', flush=True); stream.write(line); stream.flush()
            rc = child.wait()
        else:
            # Remote supervision is retained in its durable state and remote.log.
            try:
                launch_live(args.module, directory); rc = 0
            except Exception:
                rc = 1
                raise
            finally:
                if (directory / 'remote.log').exists():
                    stream.write((directory / 'remote.log').read_text())
    if rc:
        raise RuntimeError(f'gateway gate failed rc={rc}, log={log}')
    if args.module == 'cleanup':
        print('GATEWAY_CLEANUP_PASS log=' + str(log), flush=True)
        return
    subprocess.run([sys.executable, str(ROOT / 'tests/helpers/gateway-evidence.py'), 'record', '--module', args.module,
                    '--log', str(log), '--rc', '0', '--cleanup-verified'], check=True)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print('GATEWAY_RUNNER_REFUSED: ' + str(exc), file=sys.stderr)
        sys.exit(1)
