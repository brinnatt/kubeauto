#!/usr/bin/env python3
"""Independent, opt-in Gateway API controllers; standard CRDs are retained."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

import yaml


VERSIONS = {'envoy-gateway': 'v1.10.0', 'traefik': 'v3.7.21'}
CLASSES = {'envoy-gateway': 'kubeauto-envoy', 'traefik': 'kubeauto-traefik'}
CONTROLLERS = {'envoy-gateway': 'gateway.envoyproxy.io/kubeauto',
               'traefik': 'traefik.io/gateway-controller'}
CHARTS = {'envoy-gateway': 'envoy-gateway-v1.10.0.tgz', 'traefik': 'traefik-43.1.0.tgz'}
OWNER = 'kubeauto.io/gateway-component'
STANDARD = 'gateway-api-v1.6.3-standard.yaml'


def flag(value):
    if value is True or isinstance(value, str) and value.lower() in ('yes', 'true'):
        return True
    if value is False or isinstance(value, str) and value.lower() in ('no', 'false'):
        return False
    raise ValueError('switch must be yes/no or a boolean')


def configuration(raw, component):
    prefix = component.replace('-', '_') + '_'
    c = {k.removeprefix(prefix): v for k, v in raw.items() if k.startswith(prefix)}
    c['component'] = component
    c['install'] = flag(c.get('install', 'no'))
    c['uninstall'] = flag(c.get('uninstall', 'no'))
    if c['install'] and c['uninstall']:
        raise ValueError('install and uninstall cannot both be enabled')
    if not c['install'] and not c['uninstall']:
        return c
    if c.get('ver') != VERSIONS[component]:
        raise ValueError('unsupported controller version; use the accepted pinned version')
    ns = c.get('namespace', '')
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,38}[a-z0-9]', ns):
        raise ValueError('namespace must be a DNS label of 2 to 40 characters')
    if ns in ('default', 'ingress-nginx', 'kube-system', 'kube-public', 'kube-node-lease'):
        raise ValueError('a dedicated controller namespace is required')
    if not isinstance(c.get('replicas'), int) or isinstance(c['replicas'], bool) or not 2 <= c['replicas'] <= 10:
        raise ValueError('replicas must be an integer from 2 to 10')
    if c.get('service_type') != 'NodePort':
        raise ValueError('this delivery requires service_type NodePort')
    ports = [c.get('http_node_port'), c.get('https_node_port')]
    if any(type(p) is not int or not 30000 <= p <= 32767 for p in ports) or ports[0] == ports[1]:
        raise ValueError('distinct NodePorts in 30000..32767 are required')
    if c.get('external_traffic_policy') not in ('Cluster', 'Local'):
        raise ValueError('external_traffic_policy must be Cluster or Local')
    image_prefix = c.get('image_prefix', '')
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.:-]*(/[a-z0-9][a-z0-9._-]*)+', image_prefix):
        raise ValueError('image_prefix must be a registry/repository prefix without a scheme')
    selector = c.get('node_selector')
    if not isinstance(selector, dict) or not selector or any(not isinstance(k, str) or not isinstance(v, str) for k, v in selector.items()):
        raise ValueError('node_selector must be a nonempty map of string labels')
    secret = c.get('tls_secret', '')
    if not isinstance(secret, str) or (secret and not re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]', secret)):
        raise ValueError('tls_secret must be an empty string or a Secret name')
    return c


def spread(labels):
    return [{'maxSkew': 1, 'topologyKey': 'kubernetes.io/hostname',
             'whenUnsatisfiable': 'DoNotSchedule', 'labelSelector': {'matchLabels': labels}}]


def values(c):
    """Only this controller's values; no dependency on another addon."""
    component, ns = c['component'], c['namespace']
    image = c['image_prefix']
    if component == 'envoy-gateway':
        return {
            'crds': {'enabled': False}, 'topologyInjector': {'enabled': False},
            'global': {'images': {'envoyGateway': {'image': f'{image}/envoy-gateway:v1.10.0'},
                                  'envoyProxy': {'image': f'{image}/envoy:distroless-v1.40.2'}}},
            'deployment': {'replicas': c['replicas'], 'pod': {
                'nodeSelector': c['node_selector'],
                'topologySpreadConstraints': spread({'app.kubernetes.io/name': 'gateway-helm',
                                                     'app.kubernetes.io/instance': component})}},
            'podDisruptionBudget': {'minAvailable': 1},
            'certgen': {'job': {'nodeSelector': c['node_selector']}},
            'config': {'envoyGateway': {'gateway': {'controllerName': CONTROLLERS[component]},
                                       'gatewayAPI': {'enabled': []}}},
        }
    return {
        'image': {'registry': image.split('/')[0], 'repository': '/'.join(image.split('/')[1:]) + '/traefik',
                  'tag': VERSIONS[component]},
        'deployment': {'replicas': c['replicas']},
        'nodeSelector': c['node_selector'],
        'topologySpreadConstraints': spread({'app.kubernetes.io/name': 'traefik',
                                             'app.kubernetes.io/instance': 'traefik-' + ns}),
        'podDisruptionBudget': {'enabled': True, 'minAvailable': 1},
        'ingressClass': {'enabled': False},
        'gateway': {'enabled': False}, 'gatewayClass': {'enabled': False},
        'providers': {'kubernetesCRD': {'enabled': False}, 'kubernetesIngress': {'enabled': False},
                      'kubernetesIngressNGINX': {'enabled': False},
                      'kubernetesGateway': {'enabled': True, 'experimentalChannel': False,
                                             'labelSelector': f'{OWNER}=traefik',
                                             'crossProviderNamespaces': []}},
        'core': {'strictTLSOptions': True},
        # Chart 43.1.0 omits an empty values list; the explicit empty CLI value
        # is required to deny references, rather than inherit the permissive nil default.
        'additionalArguments': ['--providers.kubernetesgateway.crossprovidernamespaces='],
        'api': {'dashboard': False, 'insecure': False, 'debug': False},
        'log': {'level': 'INFO'}, 'accessLog': {'enabled': True, 'format': 'json'},
        'metrics': {'prometheus': {'service': {'enabled': True}}},
        'global': {'checkNewVersion': False, 'sendAnonymousUsage': False},
        'service': {'spec': {'type': c['service_type'], 'externalTrafficPolicy': c['external_traffic_policy']}},
        'ports': {'web': {'nodePort': c['http_node_port']},
                  'websecure': {'nodePort': c['https_node_port']}},
        'resources': {'requests': {'cpu': '100m', 'memory': '128Mi'},
                      'limits': {'memory': '512Mi'}},
    }


def resources(c):
    component, ns = c['component'], c['namespace']
    labels = {OWNER: component, 'kubeauto.io/gateway-namespace': ns}
    def obj(api, kind, name, spec, namespaced=False):
        meta = {'name': name, 'labels': labels.copy()}
        if namespaced:
            meta['namespace'] = ns
        return {'apiVersion': api, 'kind': kind, 'metadata': meta, 'spec': spec}
    listeners = [{'name': 'http', 'protocol': 'HTTP', 'port': 80 if component == 'envoy-gateway' else 8000,
                  'allowedRoutes': {'namespaces': {'from': 'Same'}}}]
    if c['tls_secret']:
        listeners.append({'name': 'https', 'protocol': 'HTTPS',
                          'port': 443 if component == 'envoy-gateway' else 8443,
                          'tls': {'mode': 'Terminate', 'certificateRefs': [{'name': c['tls_secret']}]},
                          'allowedRoutes': {'namespaces': {'from': 'Same'}}})
    class_spec = {'controllerName': CONTROLLERS[component]}
    result = []
    if component == 'envoy-gateway':
        class_spec['parametersRef'] = {'group': 'gateway.envoyproxy.io', 'kind': 'EnvoyProxy',
                                      'name': 'kubeauto', 'namespace': ns}
        result.append(obj('gateway.envoyproxy.io/v1alpha1', 'EnvoyProxy', 'kubeauto', {
            'provider': {'type': 'Kubernetes', 'kubernetes': {
                'envoyDeployment': {'replicas': c['replicas'], 'pod': {
                    'nodeSelector': c['node_selector'],
                    'topologySpreadConstraints': spread({'gateway.envoyproxy.io/owning-gateway-name': 'kubeauto'})},
                    'container': {'image': f'{c["image_prefix"]}/envoy:distroless-v1.40.2',
                                  'resources': {'requests': {'cpu': '100m', 'memory': '128Mi'},
                                                'limits': {'memory': '512Mi'}}}},
                'envoyService': {'type': c['service_type'],
                                 'externalTrafficPolicy': c['external_traffic_policy'],
                                 'patch': {'type': 'StrategicMerge', 'value': {'spec': {'ports': [
                                     {'name': 'http-80', 'port': 80, 'nodePort': c['http_node_port']},
                                     *([{'name': 'https-443', 'port': 443, 'nodePort': c['https_node_port']}]
                                       if c['tls_secret'] else [])]}}}},
                'envoyPDB': {'minAvailable': 1}}}}, True))
    result.append(obj('gateway.networking.k8s.io/v1', 'GatewayClass', CLASSES[component], class_spec))
    result.append(obj('gateway.networking.k8s.io/v1', 'Gateway', 'kubeauto', {
        'gatewayClassName': CLASSES[component], 'listeners': listeners}, True))
    return result


class Commands:
    def __init__(self, base, cluster):
        self.base, self.cluster = Path(base), Path(cluster)
        self.kubectl = [str(self.base / 'kube-bin/kubectl'),
                        '--kubeconfig=' + str(self.cluster / 'kubectl.kubeconfig'), '--request-timeout=30s']
        self.helm = [str(self.base / 'extra-bin/helm'), '--kubeconfig', str(self.cluster / 'kubectl.kubeconfig')]

    def run(self, argv, timeout=600):
        result = subprocess.run(argv, text=True, capture_output=True, timeout=timeout)
        if result.returncode:
            # Command diagnostics never include Secret payloads or kubeconfig contents.
            raise RuntimeError(f'{Path(argv[0]).name} failed rc={result.returncode}: {result.stderr[-2000:]}')
        return result.stdout

    def get(self, kind, name='', ns=''):
        args = ['get', kind, *([name] if name else []), *(['-n', ns] if ns else []), '-o', 'json']
        if name:
            args.append('--ignore-not-found')
        out = self.run(self.kubectl + args)
        return json.loads(out) if out.strip() else None

    def apply(self, objects, directory, name, create=False):
        path = directory / name
        path.write_text(yaml.safe_dump_all(objects, sort_keys=False))
        return self.run(self.kubectl + (['create'] if create else ['apply', '--server-side', '--field-manager=kubeauto-gateway']) + ['-f', str(path)])


def verify_artifacts(directory, component):
    manifest = json.loads((directory / 'sources.json').read_text())
    names = [STANDARD, CHARTS[component]]
    if component == 'envoy-gateway':
        names.append('envoy-crds-v1.10.0.yaml')
    for name in names:
        if hashlib.sha256((directory / name).read_bytes()).hexdigest() != manifest['files'][name]['sha256']:
            raise ValueError('artifact checksum mismatch: ' + name)


def matches_spec(current, desired):
    """Compare declared fields while allowing Kubernetes admission defaults."""
    if isinstance(desired, dict):
        return isinstance(current, dict) and all(k in current and matches_spec(current[k], v) for k, v in desired.items())
    if isinstance(desired, list):
        return isinstance(current, list) and len(current) == len(desired) and all(matches_spec(a, b) for a, b in zip(current, desired))
    return current == desired


def ensure_crds(api, objects, directory):
    """Create missing CRDs only; never upgrade, downgrade or force another owner."""
    missing = []
    for obj in objects:
        if obj['kind'] != 'CustomResourceDefinition':
            # The official Standard bundle also contains its safe-upgrade admission policy.
            current = api.get(obj['kind'], obj['metadata']['name'])
            if current is None:
                missing.append(obj)
            elif not matches_spec(current.get('spec'), obj.get('spec')):
                raise ValueError('existing Gateway API admission policy differs; reconcile explicitly')
            continue
        current = api.get('crd', obj['metadata']['name'])
        if current is None:
            missing.append(obj)
        elif not matches_spec(current['spec'], obj['spec']):
            raise ValueError('existing CRD differs from the pinned schema: ' + obj['metadata']['name'])
    if missing:
        # SSA avoids the 256 KiB client annotation limit; no force-conflicts or prune.
        api.apply(missing, directory, 'missing-crds.yaml')
    for obj in objects:
        if obj['kind'] == 'CustomResourceDefinition':
            api.run(api.kubectl + ['wait', '--for=condition=Established', '--timeout=120s', 'crd/' + obj['metadata']['name']])


def preflight(api, c):
    ns, component = c['namespace'], c['component']
    namespace = api.get('namespace', ns)
    if namespace and namespace['metadata'].get('labels', {}).get(OWNER) != component:
        raise ValueError('refusing to adopt a foreign namespace')
    cls = api.get('gatewayclass', CLASSES[component]) if api.get('crd', 'gatewayclasses.gateway.networking.k8s.io') else None
    if cls and (cls['metadata'].get('labels', {}).get(OWNER) != component or
                cls['metadata'].get('labels', {}).get('kubeauto.io/gateway-namespace') != ns or
                cls['spec']['controllerName'] != CONTROLLERS[component]):
        raise ValueError('refusing to adopt a foreign GatewayClass')
    for kind, group, name in [('Gateway', 'gateways.gateway.networking.k8s.io', 'kubeauto'),
                              *([('EnvoyProxy', 'envoyproxies.gateway.envoyproxy.io', 'kubeauto')]
                                if component == 'envoy-gateway' else [])]:
        current = api.get(kind, name, ns) if api.get('crd', group) else None
        if current and current['metadata'].get('labels', {}).get(OWNER) != component:
            raise ValueError('refusing to adopt foreign ' + kind)
    if c['uninstall']:
        return namespace
    nodes = api.get('nodes')['items']
    eligible = [n for n in nodes if not n.get('spec', {}).get('unschedulable') and
                not any(t['effect'] in ('NoSchedule', 'NoExecute') for t in n.get('spec', {}).get('taints', [])) and
                all(n['metadata'].get('labels', {}).get(k) == v for k, v in c['node_selector'].items()) and
                any(x['type'] == 'Ready' and x['status'] == 'True' for x in n['status']['conditions'])]
    if len(eligible) < 2:
        raise ValueError('two Ready, schedulable failure domains matching node_selector are required')
    if c['tls_secret']:
        secret = api.get('secret', c['tls_secret'], ns)
        if not secret or secret.get('type') != 'kubernetes.io/tls' or not {'tls.crt', 'tls.key'} <= secret.get('data', {}).keys():
            raise ValueError('TLS Secret must already exist in the dedicated namespace')
    # Detect NodePort collisions before installing CRDs or creating a namespace.
    services = json.loads(api.run(api.kubectl + ['get', 'services', '-A', '-o', 'json']))
    for service in services['items']:
        meta = service['metadata']
        labels = meta.get('labels', {})
        own = meta['namespace'] == ns and namespace is not None and (
            meta.get('annotations', {}).get('meta.helm.sh/release-name') == component or
            component == 'envoy-gateway' and labels.get('gateway.envoyproxy.io/owning-gateway-name') == 'kubeauto')
        if not own and any(p.get('nodePort') in (c['http_node_port'], c['https_node_port']) for p in service['spec'].get('ports', [])):
            raise ValueError('requested NodePort is already owned by another Service')
    return namespace


def wait_current(api, kind, name, condition, ns='', timeout=300):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        obj = api.get(kind, name, ns)
        if obj and any(x['type'] == condition and x['status'] == 'True' and
                       x.get('observedGeneration') == obj['metadata']['generation']
                       for x in obj.get('status', {}).get('conditions', [])):
            return
        time.sleep(2)
    raise RuntimeError(f'{kind}/{name} did not report current {condition}=True')


def uninstall(api, c, directory, namespace):
    if namespace is None:
        print('GATEWAY_UNINSTALL_PASS component=' + c['component'] + ' already_absent=true')
        return
    component, ns = c['component'], c['namespace']
    # No implicit deletion of business declarations, even inside our namespace.
    for kind in ('httproutes', 'grpcroutes', 'tcproutes', 'udproutes', 'tlsroutes', 'listenersets'):
        crd = api.get('crd', kind + '.gateway.networking.k8s.io')
        if not crd:
            continue
        routes = json.loads(api.run(api.kubectl + ['get', kind, '-A', '-o', 'json']))['items']
        for route in routes:
            spec = route.get('spec', {})
            parents = spec.get('parentRefs', [spec['parentRef']] if 'parentRef' in spec else [])
            for parent in parents:
                if parent.get('group', 'gateway.networking.k8s.io') == 'gateway.networking.k8s.io' and parent.get('kind', 'Gateway') == 'Gateway' and parent.get('namespace', route['metadata']['namespace']) == ns:
                    raise ValueError('route still references this controller namespace; detach it explicitly before uninstall')
    gateways = (json.loads(api.run(api.kubectl + ['get', 'gateways', '-A', '-o', 'json']))['items']
                if api.get('crd', 'gateways.gateway.networking.k8s.io') else [])
    for gateway in gateways:
        if gateway['spec']['gatewayClassName'] == CLASSES[component] and not (
                gateway['metadata']['name'] == 'kubeauto' and gateway['metadata']['namespace'] == ns and
                gateway['metadata'].get('labels', {}).get(OWNER) == component):
            raise ValueError('external Gateway still uses this class; remove it explicitly before uninstall')
    owned = resources(c)
    crd_names = {'Gateway': 'gateways.gateway.networking.k8s.io', 'GatewayClass': 'gatewayclasses.gateway.networking.k8s.io',
                 'EnvoyProxy': 'envoyproxies.gateway.envoyproxy.io'}
    for obj in reversed(owned):
        if not api.get('crd', crd_names[obj['kind']]):
            continue
        name = obj['metadata']['name']
        current = api.get(obj['kind'], name, ns if obj['kind'] != 'GatewayClass' else '')
        if current and current['metadata'].get('labels', {}).get(OWNER) != component:
            raise ValueError('refusing to delete foreign object: ' + name)
        api.run(api.kubectl + ['delete', obj['kind'], name, *(['-n', ns] if obj['kind'] != 'GatewayClass' else []),
                              '--ignore-not-found', '--wait=true', '--timeout=180s'])
    releases = json.loads(api.run(api.helm + ['list', '-n', ns, '-a', '-o', 'json']))
    if any(x['name'] == component for x in releases):
        api.run(api.helm + ['uninstall', component, '-n', ns, '--wait', '--timeout', '5m'])
    # Namespace, TLS Secrets, standard and extension CRDs are deliberately retained.
    print('GATEWAY_UNINSTALL_PASS component=' + component)


def reconcile(api, c, artifacts, directory):
    component, ns = c['component'], c['namespace']
    if c['install']:
        verify_artifacts(artifacts, component)
    namespace = preflight(api, c)
    if c['uninstall']:
        uninstall(api, c, directory, namespace)
        return
    crds = list(yaml.safe_load_all((artifacts / STANDARD).read_text()))
    if component == 'envoy-gateway':
        crds.extend(yaml.safe_load_all((artifacts / 'envoy-crds-v1.10.0.yaml').read_text()))
    ensure_crds(api, [o for o in crds if o], directory)
    if namespace is None:
        api.apply([{'apiVersion': 'v1', 'kind': 'Namespace', 'metadata': {
            'name': ns, 'labels': {OWNER: component, 'pod-security.kubernetes.io/enforce': 'restricted',
                                  'pod-security.kubernetes.io/enforce-version': 'v1.36'}}}], directory, 'namespace.yaml', create=True)
    path = directory / 'values.yaml'
    path.write_text(yaml.safe_dump(values(c), sort_keys=False))
    api.run(api.helm + ['upgrade', '--install', component, str(artifacts / CHARTS[component]), '-n', ns,
                        '--skip-crds', '--wait', '--wait-for-jobs', '--timeout', '10m', '-f', str(path)], timeout=660)
    objects = resources(c)
    for obj in objects:
        current = api.get(obj['kind'], obj['metadata']['name'], obj['metadata'].get('namespace', ''))
        if current and current['metadata'].get('labels', {}).get(OWNER) != component:
            raise ValueError('refusing to adopt foreign ' + obj['kind'])
    api.apply(objects, directory, 'gateway.yaml')
    wait_current(api, 'gatewayclass', CLASSES[component], 'Accepted', timeout=180)
    wait_current(api, 'gateway', 'kubeauto', 'Programmed', ns)
    deployments = api.get('deployments', ns=ns)['items']
    for deployment in deployments:
        api.run(api.kubectl + ['rollout', 'status', '-n', ns, 'deployment/' + deployment['metadata']['name'], '--timeout=300s'])
    print('GATEWAY_INSTALL_PASS component=' + component)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('component', choices=VERSIONS)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--cluster', type=Path, required=True)
    parser.add_argument('--validate', action='store_true')
    args = parser.parse_args()
    c = configuration(yaml.safe_load(args.config.read_text()), args.component)
    if not c['install'] and not c['uninstall']:
        print('GATEWAY_DISABLED_PASS component=' + args.component)
        return
    artifacts = args.base / 'roles/cluster-addon/files/gateway'
    if c['install']:
        verify_artifacts(artifacts, args.component)
    if args.validate:
        print('GATEWAY_VALIDATION_PASS component=' + args.component)
        return
    directory = args.cluster / 'yml' / args.component
    directory.mkdir(parents=True, exist_ok=True)
    reconcile(Commands(args.base, args.cluster), c, artifacts, directory)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print('GATEWAY_FAILED: ' + str(exc), file=sys.stderr)
        sys.exit(1)
