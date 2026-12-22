"""Deterministic CLI and input-safety contracts for the standalone publisher."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "k8stools" / "KubePublishCli.py"
LIVE_FIXTURE = ROOT / "tests" / "helpers" / "kube-publish-live-regression.sh"


def load_tool_module():
    spec = importlib.util.spec_from_file_location("kube_publish_cli", TOOL)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class KubePublishCliContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tool = load_tool_module()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            text=True,
            capture_output=True,
            check=False,
        )

    def test_image_references_reject_shell_metacharacters(self):
        self.assertTrue(self.tool.InputValidator.validate_image_reference("registry.example/demo:v1"))
        self.assertTrue(self.tool.InputValidator.validate_image_reference("repo/demo@sha256:abcd"))
        for value in ("", "demo;touch /tmp/pwn", "demo image", "../demo"):
            self.assertFalse(self.tool.InputValidator.validate_image_reference(value))

    def test_host_expansion_preserves_valid_ranges(self):
        self.assertEqual(
            self.tool.expand_distribution_hosts(["worker-{01..02}:22"]),
            ["worker-01:22", "worker-02:22"],
        )

    def test_invalid_inputs_fail_before_runtime_execution(self):
        result = self.run_cli("--download", "demo;touch /tmp/pwn")
        self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
        self.assertIn("镜像引用无效", result.stdout)

    def test_invalid_remote_host_and_tar_name_fail_nonzero(self):
        with tempfile.TemporaryDirectory() as directory:
            tar_path = Path(directory) / "bad;name.tar"
            tar_path.touch()
            result = self.run_cli(
                "--distribute", "bad;touch /tmp/pwn", "--tar", str(tar_path),
            )
        self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
        self.assertIn("远程主机或端口无效", result.stdout)
        self.assertIn("tar文件名或路径无效", result.stdout)

    def test_missing_operation_fails_nonzero(self):
        result = self.run_cli()
        self.assertEqual(result.returncode, 2, result.stderr + result.stdout)

    def test_download_requires_all_images_to_succeed(self):
        manager = mock.Mock()
        manager.batch_pull.return_value = 1
        with mock.patch.object(self.tool, "ImageManager", return_value=manager):
            self.assertFalse(
                self.tool.download_images(
                    ["example/first:v1", "example/second:v1"], "docker"
                )
            )

    def test_pack_requires_all_existing_images_and_cleans_partial_archives(self):
        with tempfile.TemporaryDirectory() as directory:
            partial = Path(directory) / "images_batch_partial.tar"
            manager = mock.Mock()
            manager.image_exists.return_value = True

            def create_partial_archive(images, output_dir):
                partial.write_bytes(b"partial")
                return [str(partial)]

            manager.batch_save.side_effect = create_partial_archive
            with mock.patch.object(self.tool, "ImageManager", return_value=manager):
                success, files = self.tool.pack_images(
                    ["example/first:v1", "example/second:v1"],
                    "docker",
                    directory,
                )
            self.assertFalse(success)
            self.assertEqual(files, [])
            self.assertFalse(partial.exists())

    def test_pack_rejects_missing_archive_even_when_count_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            existing = Path(directory) / "images_batch_existing.tar"
            missing = Path(directory) / "images_batch_missing.tar"
            existing.write_bytes(b"fixture")
            manager = mock.Mock()
            manager.image_exists.return_value = True
            manager.batch_save.return_value = [str(existing), str(missing)]
            with mock.patch.object(self.tool, "ImageManager", return_value=manager):
                success, files = self.tool.pack_images(
                    ["example/first:v1", "example/second:v1"],
                    "docker",
                    directory,
                )
            self.assertFalse(success)
            self.assertEqual(files, [])
            self.assertTrue(existing.exists())

    def test_local_delete_requires_all_existing_images_to_succeed(self):
        manager = mock.Mock()
        manager.image_exists.return_value = True
        manager.batch_delete.return_value = 1
        with mock.patch.object(self.tool, "ImageManager", return_value=manager), \
                mock.patch.object(self.tool, "input", return_value="yes"):
            self.assertFalse(
                self.tool._delete_images_local(
                    ["example/first:v1", "example/second:v1"], "docker"
                )
            )

    def test_remote_delete_requires_all_images_per_host_to_succeed(self):
        ssh = mock.Mock()
        ssh.run_command.side_effect = [(True, ""), (False, "fixture failure")]
        with mock.patch.object(self.tool, "SSHManager", return_value=ssh), \
                mock.patch.object(self.tool, "_remote_ssh_runtime_ready", return_value=True), \
                mock.patch.object(self.tool, "input", return_value="yes"):
            self.assertFalse(
                self.tool._delete_images_remote(
                    ["example/first:v1", "example/second:v1"],
                    [("fixture.example", 22)],
                    "docker",
                )
            )
        ssh.close.assert_called_once_with()

    def test_cleanup_reports_unlink_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            old_tar = Path(directory) / "images_batch_old.tar"
            old_tar.write_bytes(b"fixture")
            with mock.patch.object(Path, "unlink", side_effect=OSError("fixture")):
                self.assertFalse(self.tool.cleanup_old_auto_files(directory))

            session_tar = Path(directory) / "session.tar"
            session_tar.write_bytes(b"fixture")
            with mock.patch.object(Path, "unlink", side_effect=OSError("fixture")):
                self.assertFalse(self.tool.cleanup_session_files([str(session_tar)]))

    def test_partial_remote_distribution_is_failure(self):
        source = TOOL.read_text(encoding="utf-8")
        self.assertIn("if success_hosts == len(hosts):", source)

    def test_remote_load_failure_is_not_hidden_by_batch_shell(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            images = root / 'images'; images.mkdir()
            for name in ('first.tar', 'second.tar'):
                (images / name).write_bytes(b'fixture archive')
            binary = root / 'docker'
            binary.write_text('#!/bin/sh\necho load >>"$LOAD_CALLS"\nexit 23\n')
            binary.chmod(0o755)
            calls = root / 'load.calls'

            class RemoteShell:
                remote_dir = None

                def run_command(self, command, timeout=None):
                    if command.startswith('mkdir -p '):
                        self.remote_dir = command.removeprefix('mkdir -p ')
                    command = command.replace(self.remote_dir, str(root / 'remote'))
                    result = subprocess.run(['bash', '-c', command], capture_output=True, text=True,
                        env=dict(os.environ, PATH=str(root) + ':' + os.environ['PATH'], LOAD_CALLS=str(calls)))
                    return result.returncode == 0, result.stdout + result.stderr

                def copy_file(self, source, destination):
                    shutil.copy2(source, root / 'remote' / Path(destination).name)
                    return True

                def close(self):
                    pass

            with mock.patch.object(self.tool, 'SSHManager', return_value=RemoteShell()), \
                    mock.patch.object(self.tool, '_remote_ssh_runtime_ready', return_value=True):
                result = self.tool.distribute_images([('fixture.example', 22)], str(images), 'docker')
            self.assertFalse(result, 'A failed image load must not report distribution success')
            self.assertEqual(calls.read_text().splitlines(), ['load'], 'Stop at the first failed archive')
            self.assertFalse((root / 'remote').exists())

    def test_live_fixture_uses_an_immutable_talkedu_image(self):
        fixture = LIVE_FIXTURE.read_text(encoding="utf-8")
        self.assertIn(
            "hub.talkedu.cn/kubeauto/pause@sha256:"
            "1d048b53f4285cc9d20fbb8d7be785c50e9e4ccf4cf1194d9b176001862d900a",
            fixture,
        )
        self.assertIn("KUBE_PUBLISH_FIXTURE_DIGEST_MISMATCH", fixture)
        self.assertIn(".RepoDigests", fixture)
        self.assertNotIn("brinnatt/json-mock", fixture)

    def test_live_fixture_reads_manifests_with_the_python_standard_library(self):
        fixture = LIVE_FIXTURE.read_text(encoding="utf-8")
        self.assertIn("import tarfile", fixture)
        self.assertNotIn("tar -xOf", fixture)


if __name__ == "__main__":
    unittest.main()
