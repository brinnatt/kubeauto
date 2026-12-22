"""Focused contracts for KubeBackupCli's namespace boundary."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tools.k8stools import KubeBackupCli as backup_cli

from tools.k8stools.KubeBackupCli import (
    BackupConfig,
    KubernetesBackupManager,
    KubernetesRestoreManager,
    ResourceTransformer,
    RestoreConfig,
    TransformationRule,
)


class _ListResponse:
    def __init__(self, items):
        self._items = items

    def to_dict(self):
        return {"items": self._items}


class KubeBackupCliTests(unittest.TestCase):
    def test_execute_backup_propagates_archive_and_validation_failures(self):
        with tempfile.TemporaryDirectory(prefix="kube-backup-failure-") as directory:
            for archive_result, validation_result in ((False, True), (True, False)):
                with self.subTest(archive=archive_result, validation=validation_result):
                    manager = KubernetesBackupManager.__new__(KubernetesBackupManager)
                    manager.config = BackupConfig(
                        namespace="fixture-ns",
                        resources=[],
                        output_dir=directory,
                        create_tarball=True,
                        backup_name="fixture",
                    )
                    manager.k8s_client = Mock()
                    manager.k8s_client.version_api.get_code.return_value = {
                        "gitVersion": "v1.36.6", "major": "1", "minor": "36"
                    }
                    manager.backup_stats = {
                        "total_resources": 0,
                        "successful_backups": 0,
                        "failed_backups": 0,
                        "start_time": 0,
                        "end_time": None,
                    }
                    manager.log_backup_summary = Mock()
                    manager.create_backup_archive = Mock(return_value=archive_result)
                    manager.validate_backup = Mock(return_value=validation_result)

                    self.assertFalse(manager.execute_backup())
                    self.assertEqual(manager.backup_stats["failed_backups"], 1)

    def test_validate_backup_accepts_empty_scope_without_backup_errors(self):
        with tempfile.TemporaryDirectory(prefix="kube-backup-empty-scope-") as directory:
            manager = KubernetesBackupManager.__new__(KubernetesBackupManager)
            manager.backup_stats = {"failed_backups": 0}
            self.assertTrue(manager.validate_backup(directory))

            manager.backup_stats = {"failed_backups": 1}
            self.assertFalse(manager.validate_backup(directory))

    def test_backup_crds_counts_namespaced_enumeration_failure(self):
        manager = KubernetesBackupManager.__new__(KubernetesBackupManager)
        manager.config = BackupConfig(namespace="fixture-ns", include_crds=True)
        manager.backup_stats = {
            "total_resources": 0,
            "successful_backups": 0,
            "failed_backups": 0,
        }
        manager.k8s_client = Mock()
        manager.k8s_client.list_resources.return_value = [{
            "apiVersion": "apiextensions.k8s.io/v1",
            "kind": "CustomResourceDefinition",
            "metadata": {"name": "widgets.example.test"},
            "spec": {
                "group": "example.test",
                "scope": "Namespaced",
                "names": {"plural": "widgets", "kind": "Widget"},
                "versions": [{"name": "v1", "served": True, "storage": True}],
            },
        }]
        resource = Mock()
        resource.get.side_effect = backup_cli.ApiException(status=500, reason="fixture")
        manager.k8s_client.dynamic_client.resources.get.return_value = resource
        manager.backup_resources_parallel = Mock(return_value=(1, 0))

        manager.backup_crds("/fixture-output")

        self.assertEqual(manager.backup_stats["failed_backups"], 1)

    def test_restore_apply_false_is_failed_and_execute_restore_returns_false(self):
        with tempfile.TemporaryDirectory(prefix="kube-restore-failure-") as directory:
            root = Path(directory)
            (root / "backup-metadata.json").write_text("{}", encoding="utf-8")
            manifest_dir = root / "fixture-ns" / "ConfigMap"
            manifest_dir.mkdir(parents=True)
            (manifest_dir / "fixture.yaml").write_text(json.dumps({
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": "fixture", "namespace": "fixture-ns"},
            }), encoding="utf-8")

            manager = KubernetesRestoreManager.__new__(KubernetesRestoreManager)
            manager.config = RestoreConfig(
                backup_dir=str(root),
                create_namespaces=False,
            )
            manager.k8s_client = Mock()
            manager.k8s_client.apply_resource.return_value = False
            manager.transformer = ResourceTransformer(TransformationRule())
            manager.restore_stats = {
                "total_resources": 0,
                "successful_restores": 0,
                "failed_restores": 0,
                "start_time": 0,
                "end_time": None,
            }

            self.assertFalse(manager.execute_restore())
            self.assertEqual(manager.restore_stats["total_resources"], 1)
            self.assertEqual(manager.restore_stats["successful_restores"], 0)
            self.assertEqual(manager.restore_stats["failed_restores"], 1)

    def test_explicit_context_selects_default_kubeconfig_before_incluster_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'kubeconfig'
            path.write_text(json.dumps({
                'apiVersion': 'v1', 'kind': 'Config', 'current-context': 'wrong',
                'clusters': [
                    {'name': 'wrong', 'cluster': {'server': 'https://wrong.invalid'}},
                    {'name': 'intended', 'cluster': {'server': 'https://intended.invalid'}},
                ],
                'contexts': [
                    {'name': name, 'context': {'cluster': name, 'user': 'fixture'}}
                    for name in ('wrong', 'intended')
                ],
                'users': [{'name': 'fixture', 'user': {'token': 'fixture-token'}}],
            }))
            with patch.object(backup_cli.config.kube_config, 'KUBE_CONFIG_DEFAULT_LOCATION', str(path)), \
                    patch.object(backup_cli.config, 'load_incluster_config') as incluster, \
                    patch.object(backup_cli, 'DynamicClient'):
                api = backup_cli.KubernetesClient(context='intended')
                self.assertEqual(api.api_client.configuration.host, 'https://intended.invalid')
                incluster.assert_not_called()
                api.api_client.close()

    def run_restore_cli(self, *mapping_args):
        """Exercise parsing, file restore and transforms; replace only the API boundary."""
        with tempfile.TemporaryDirectory(prefix="kube-backup-contract-") as directory:
            root = Path(directory)
            manifest_dir = root / "old-ns" / "Deployment"
            manifest_dir.mkdir(parents=True)
            (root / "backup-metadata.json").write_text('{}', encoding="utf-8")
            pod_spec = {
                "nodeSelector": {"kubernetes.io/hostname": "old-worker"},
                "containers": [{"name": "app", "image": "example/app:v1", "env": [
                    {"name": "DEPLOY_ENV", "value": "old-ns"},
                    {"name": "DOMAIN_NAME", "value": "app.old-ns"},
                ]}],
                "initContainers": [{"name": "init-env", "image": "example/init:v1", "env": [
                    {"name": "NACOS_NAMESPACE", "value": "different-old-ns"},
                    {"name": "DEPLOY_ENV", "value": "old-ns"},
                    {"name": "KEEP_ME", "value": "unchanged"},
                    {"name": "REMOVE_ME", "value": "old"},
                ], "envFrom": [{"secretRef": {"name": "nacos-auth"}}]}],
            }
            manifest = {
                "apiVersion": "apps/v1", "kind": "Deployment",
                "metadata": {"name": "app", "namespace": "old-ns"},
                "spec": {"template": {"spec": pod_spec}},
            }
            # JSON is a YAML subset, so the normal backup reader handles this file.
            source = manifest_dir / "Deployment-app.yaml"
            original = json.dumps(manifest)
            source.write_text(original, encoding="utf-8")
            argv = ["KubeBackupCli", "restore", "--backup-dir", directory,
                    "--namespace-mapping", "old-ns=new-ns", *mapping_args,
                    "--merge-patch-kind", "Deployment", "--merge-patch",
                    '{"spec":{"template":{"spec":{"nodeSelector":null}}}}']
            with patch.object(sys, "argv", argv), \
                    patch.object(backup_cli, "KubernetesClient") as client_class, \
                    contextlib.redirect_stdout(io.StringIO()):
                client_class.return_value.list_namespaces.return_value = ["new-ns"]
                try:
                    backup_cli.main()
                    rc = 0
                except SystemExit as exc:
                    rc = exc.code
            self.assertEqual(source.read_text(encoding="utf-8"), original)
            return rc, client_class

    def test_repeated_env_mapping_reaches_normal_and_init_containers(self):
        rc, api = self.run_restore_cli(
            "--env-mapping", "NACOS_NAMESPACE=new-ns",
            "--env-mapping", "DEPLOY_ENV=new-ns",
        )
        self.assertEqual(rc, 0)
        api.return_value.apply_resource.assert_called_once()
        restored = api.return_value.apply_resource.call_args.args[0]
        self.assertEqual(restored["metadata"]["namespace"], "new-ns")
        spec = restored["spec"]["template"]["spec"]
        self.assertNotIn("nodeSelector", spec)
        for key in ("containers", "initContainers"):
            env = {entry["name"]: entry.get("value") for entry in spec[key][0]["env"]}
            self.assertEqual(env["NACOS_NAMESPACE"], "new-ns", key)
            self.assertEqual(env["DEPLOY_ENV"], "new-ns", key)
        init = spec["initContainers"][0]
        self.assertIn({"name": "KEEP_ME", "value": "unchanged"}, init["env"])
        self.assertEqual(init["envFrom"], [{"secretRef": {"name": "nacos-auth"}}])
        self.assertIn({"name": "DOMAIN_NAME", "value": "app.new-ns"}, spec["containers"][0]["env"])

    def test_env_mapping_legacy_and_repeated_forms_match(self):
        forms = [
            ["--env-mapping", "NACOS_NAMESPACE=new-ns DEPLOY_ENV=new-ns"],
            ["--env-mapping", "NACOS_NAMESPACE=new-ns, DEPLOY_ENV=new-ns"],
            ["--env-mapping", "NACOS_NAMESPACE=new-ns", "--env-mapping", "DEPLOY_ENV=new-ns"],
        ]
        outputs = []
        for args in forms:
            with self.subTest(args=args):
                rc, api = self.run_restore_cli(*args)
                self.assertEqual(rc, 0)
                outputs.append(api.return_value.apply_resource.call_args.args[0])
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[0], outputs[2])

    def test_namespace_and_image_mapping_legacy_and_repeated_forms_match(self):
        for option, first, second in (
            ("--namespace-mapping", "old-ns=new-ns", "aux-ns=aux-target"),
            ("--image-mapping", "example/=mirror.example/", "example/init=init.example/bootstrap"),
        ):
            outputs = []
            for args in ([option, first + " " + second],
                         [option, first + ", " + second],
                         [option, first, option, second]):
                with self.subTest(args=args):
                    rc, api = self.run_restore_cli(*args)
                    self.assertEqual(rc, 0)
                    restored = api.return_value.apply_resource.call_args.args[0]
                    self.assertEqual(restored["metadata"]["namespace"], "new-ns")
                    if option == "--image-mapping":
                        spec = restored["spec"]["template"]["spec"]
                        self.assertEqual(spec["containers"][0]["image"], "mirror.example/app:v1")
                        self.assertEqual(spec["initContainers"][0]["image"], "init.example/bootstrap:v1")
                    outputs.append(restored)
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(outputs[0], outputs[2])

    def test_all_mapping_types_handle_repeated_keys_and_invalid_earlier_arguments_consistently(self):
        for option, valid, conflicting, invalid in (
            ("--namespace-mapping", "old-ns=new-ns", "old-ns=other-ns", "BAD_NAMESPACE=new-ns"),
            ("--image-mapping", "example/=mirror.example/", "example/=other.example/", "=mirror.example/"),
            ("--env-mapping", "NACOS_NAMESPACE=new-ns", "NACOS_NAMESPACE=other-ns", "BAD-KEY=value"),
        ):
            with self.subTest(option=option, duplicate="same-value"):
                rc, api = self.run_restore_cli(option, valid, option, valid)
                self.assertEqual(rc, 0)
                api.return_value.apply_resource.assert_called_once()
            for first in (conflicting, invalid, "not-a-mapping"):
                with self.subTest(option=option, first=first):
                    rc, api = self.run_restore_cli(option, first, option, valid)
                    self.assertEqual(rc, 1)
                    api.assert_not_called()

    def test_restore_without_env_mapping_keeps_existing_values(self):
        rc, api = self.run_restore_cli()
        self.assertEqual(rc, 0)
        spec = api.return_value.apply_resource.call_args.args[0]["spec"]["template"]["spec"]
        self.assertIn({"name": "NACOS_NAMESPACE", "value": "different-old-ns"}, spec["initContainers"][0]["env"])

    def test_mapping_parser_preserves_other_mapping_types_and_empty_input(self):
        self.assertEqual(backup_cli.parse_mapping(None, "env"), {})
        self.assertEqual(backup_cli.parse_mapping(" ", "env"), {})
        self.assertEqual(backup_cli.parse_mapping("old-ns=new-ns", "namespace"), {"old-ns": "new-ns"})
        self.assertEqual(backup_cli.parse_mapping("old.example/=new.example/", "image"),
                         {"old.example/": "new.example/"})

    def test_repeated_env_mapping_preserves_delete_fieldref_and_complex_values(self):
        rc, api = self.run_restore_cli(
            "--env-mapping", "REMOVE_ME= DEPLOY_ENV=@k8s:metadata.namespace",
            "--env-mapping", "API_URL=https://api.example:443/path?q=a=b LABEL=hello world",
            "--env-mapping", "API_URL=https://api.example:443/path?q=a=b",
        )
        self.assertEqual(rc, 0)
        spec = api.return_value.apply_resource.call_args.args[0]["spec"]["template"]["spec"]
        for key in ("containers", "initContainers"):
            env = {entry["name"]: entry for entry in spec[key][0]["env"]}
            self.assertNotIn("REMOVE_ME", env)
            self.assertNotIn("value", env["DEPLOY_ENV"])
            self.assertEqual(env["DEPLOY_ENV"]["valueFrom"], {"fieldRef": {"fieldPath": "metadata.namespace"}})
            self.assertEqual(env["API_URL"]["value"], "https://api.example:443/path?q=a=b")
            self.assertEqual(env["LABEL"]["value"], "hello world")

    def test_permission_errors_are_not_silently_reported_as_empty_backup(self):
        import inspect
        source = inspect.getsource(__import__('tools.k8stools.KubeBackupCli', fromlist=['KubernetesClient']).KubernetesClient.list_resources)
        self.assertIn("exc.status in (401, 403)", source)

    def test_include_crds_keeps_namespaced_custom_resources_in_requested_namespace(self):
        manager = KubernetesBackupManager.__new__(KubernetesBackupManager)
        manager.config = BackupConfig(
            namespace="fixture-ns",
            include_crds=True,
            label_selector="app=fixture",
            field_selector="metadata.name=fixture-widget",
        )
        manager.backup_stats = {
            "total_resources": 0,
            "successful_backups": 0,
            "failed_backups": 0,
        }
        crd = {
            "apiVersion": "apiextensions.k8s.io/v1",
            "kind": "CustomResourceDefinition",
            "metadata": {"name": "widgets.example.test"},
            "spec": {
                "group": "example.test",
                "scope": "Namespaced",
                "names": {"plural": "widgets", "kind": "Widget"},
                "versions": [{"name": "v1", "served": True, "storage": True}],
            },
        }
        resource = Mock()
        resource.get.return_value = _ListResponse([
            {"apiVersion": "example.test/v1", "kind": "Widget", "metadata": {"name": "fixture-widget", "namespace": "fixture-ns"}}
        ])
        manager.k8s_client = Mock()
        manager.k8s_client.list_resources.return_value = [crd]
        manager.k8s_client.dynamic_client.resources.get.return_value = resource
        manager.backup_resources_parallel = Mock(return_value=(1, 0))

        manager.backup_crds("/fixture-output")

        manager.k8s_client.list_namespaces.assert_not_called()
        resource.get.assert_called_once_with(
            namespace="fixture-ns",
            label_selector="app=fixture",
            field_selector="metadata.name=fixture-widget",
        )


if __name__ == "__main__":
    unittest.main()
