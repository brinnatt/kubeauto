"""Prove six-repository workflow routing without publishing tags or images."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest

import yaml

PROJECTS = Path(__file__).resolve().parents[3]
REPOSITORIES = ['kubeauto', 'kubeauto-dockerfile', 'kubeauto-k8s-bin-dockerfile',
                'kubeauto-ext-bin-dockerfile', 'kubeauto-ext-bin-sp1-dockerfile',
                'kubeauto-ext-images-dockerfile']


class TagOnlyDeliveryContracts(unittest.TestCase):
    def test_every_active_workflow_accepts_only_tag_pushes(self):
        for repository in REPOSITORIES:
            for path in (PROJECTS/repository/'.github/workflows').glob('*.y*ml'):
                with self.subTest(path=path):
                    data = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
                    self.assertEqual(set(data['on']), {'push'})
                    self.assertEqual(set(data['on']['push']), {'tags'})
                    self.assertTrue(data['on']['push']['tags'])
                    for job in data['jobs'].values():
                        for step in job.get('steps', []):
                            if 'run' in step:
                                result = subprocess.run(['bash', '-n'], input=step['run'],
                                    capture_output=True, text=True)
                                self.assertEqual(result.returncode, 0, result.stderr)

    def test_supported_layouts_and_complete_independent_self_hosted_templates(self):
        for repository in REPOSITORIES:
            root = PROJECTS/repository/'.github/workflows'
            with self.subTest(repository=repository):
                active = sorted(p.name for p in root.glob('*.yml'))
                self.assertIn(active, (['official-build.yml'], ['self-build.yml']))
                official_path = root/('official-build.yml' if active == ['official-build.yml'] else 'build.yml.official')
                backup_path = root/('build.yml.self' if active == ['official-build.yml'] else 'self-build.yml')
                official = yaml.load(official_path.read_text(), Loader=yaml.BaseLoader)
                backup = yaml.load(backup_path.read_text(), Loader=yaml.BaseLoader)
                self.assertEqual(official['name'], 'official-build')
                self.assertEqual(backup['name'], 'self-build')
                for field in ('on', 'permissions', 'concurrency'):
                    self.assertEqual(official[field], backup[field])
                self.assertEqual(set(official['jobs']), set(backup['jobs']))
                for name, job in backup['jobs'].items():
                    self.assertIn('self-hosted', job['runs-on'])
                    self.assertNotIn('uses', job, 'backup must not call another workflow')
                for config in (official, backup):
                    for job in config['jobs'].values():
                        for step in job.get('steps', []):
                            self.assertNotIn('download-artifact', step.get('uses', ''))
                            if 'upload-artifact' in step.get('uses', ''):
                                self.assertEqual(step['continue-on-error'], 'true')
                            if 'run' in step:
                                result = subprocess.run(['bash', '-n'], input=step['run'],
                                    capture_output=True, text=True)
                                self.assertEqual(result.returncode, 0, result.stderr)
                if repository in REPOSITORIES[1:5]:
                    self.assertEqual(official['jobs']['release']['steps'], backup['jobs']['release']['steps'])
                for path in (official_path, backup_path):
                    lines = path.read_text().splitlines()
                    for n, line in enumerate(lines):
                        if line.startswith(('      - name:', '      - uses:')):
                            self.assertTrue(lines[n-1].lstrip().startswith('#'), f'{path}:{n+1}')

    def test_packaging_source_and_published_version_are_catalog_bound(self):
        import json
        repo = PROJECTS/'kubeauto-dockerfile'
        catalog = json.loads((repo/'upgrade/release.json').read_text())
        self.assertTrue(catalog['ghcr'])
        for artifact in catalog['artifacts']:
            self.assertEqual(artifact['source_tag'], artifact['tag'])
            self.assertEqual(artifact['build_args']['KUBEAUTO_VER'], artifact['tag'])
            self.assertRegex(artifact['source_sha'], r'^[a-f0-9]{40}$')
        self.assertIn('KUBEAUTO_ARCHIVE_SHA256', (repo/'Dockerfile').read_text())

    def test_all_generic_requests_are_admitted_before_login(self):
        sources=[]
        for repository in REPOSITORIES[1:5]:
            root=PROJECTS/repository
            active = sorted((root/'.github/workflows').glob('*.yml'))
            self.assertEqual(len(active), 1)
            data=yaml.load(active[0].read_text(),Loader=yaml.BaseLoader)
            self.assertEqual(data['on'], {'push': {'tags': ['artifacts-*','verify-artifacts-*']}})
            self.assertEqual(data['concurrency']['group'],'artifact-publication')
            steps=data['jobs']['release']['steps']
            checkout=next(s for s in steps if s.get('uses')=='actions/checkout@v4')
            self.assertEqual(checkout['with'], {'ref':'${{ github.sha }}','fetch-depth':'0'})
            admit=next(s for s in steps if 'release.py select' in s.get('run',''))
            login=next(s for s in steps if s.get('uses')=='docker/login-action@v3')
            self.assertLess(steps.index(admit),steps.index(login))
            self.assertTrue(any('release.py plan' in s.get('run','') for s in steps))
            self.assertTrue(any('release.py run' in s.get('run','') for s in steps))
            self.assertIn(active[0].name, ('official-build.yml','self-build.yml'))
            sources.append((root/'upgrade/release.py').read_bytes())
        self.assertTrue(all(s==sources[0] for s in sources))
        self.assertEqual((PROJECTS/'kubeauto-ext-bin-dockerfile/upgrade/pack_release.py').read_bytes(),
                         (PROJECTS/'kubeauto-ext-bin-sp1-dockerfile/upgrade/pack_release.py').read_bytes())
