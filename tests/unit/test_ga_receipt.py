"""Contracts for log-independent GA acceptance receipts."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest

from tests.helpers.ga_receipt import (
    LEGACY_BASIS, ReceiptError, build_receipt, compare_dependencies,
    read_receipt, write_receipt, receipt_digest, validate_receipt,
)


class GaReceiptContracts(unittest.TestCase):
    def receipt(self, *, basis="executed", diagnostics="unavailable", cleanup="pass"):
        return build_receipt(
            scope={"product_line": "tools", "matrix": "tools-test-matrix.yaml",
                   "case_id": "TL-TEST-01", "scenario": "contract"},
            state="GA_ACCEPTED_DIAGNOSTICS_PRUNED" if diagnostics == "pruned" else "GA_ACCEPTED",
            acceptance_basis=basis,
            source={"repository": "kubeauto", "commit": "a" * 40,
                    "receipt_path": "tests/evidence/ga-receipts/tools/TL-TEST-01.json"},
            accepted_at="2026-12-29T12:00:00+08:00", claim="accepted contract",
            dependencies=[] if basis == LEGACY_BASIS else [{"path": "tools/example.py", "sha256": "b" * 64, "role": "product"}],
            assertions=[{"id": key, "expected": value, "observed": value, "passed": True}
                        for key, value in dict(rc="0", finalized_rc="0", failure_markers="0",
                                               cleanup_verified="pass", product_entry="cli test",
                                               business="readback", success_marker="PASS",
                                               negative_checks="expected refusal").items()],
            cleanup_status=cleanup, diagnostics_state=diagnostics,
            diagnostics=[{"path": "logs/run.log", "sha256": "c" * 64}] if diagnostics == "retained" else [],
            run_id="run-1",
        )

    def test_tools_history_survives_matrix_and_record_replacement(self):
        from tests.helpers import ga_history
        from contextlib import redirect_stdout
        from io import StringIO

        index = ga_history.load_index(ga_history.ROOT)
        matrix = 'tests/tools-test-matrix.yaml'
        audit = 'tests/evidence/tools-production-execution-audit-20261128.json'
        originals = {name: (ga_history.ROOT / name).read_bytes() for name in (matrix, audit)}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in originals:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'changed')
            def original(command, ref):
                self.assertEqual(command, 'show')
                commit, name = ref.split(':', 1)
                self.assertEqual(commit, index['commit'])
                return originals[name]
            selected = dict(index, records={audit: index['records'][audit]})
            with patch.object(ga_history, 'git', side_effect=original), redirect_stdout(StringIO()) as output:
                ga_history.tools_reuse(root, selected)
                self.assertIn('TOOLS_HISTORICAL_ACCEPTANCE', output.getvalue())
                originals[audit] = b'tampered'
                with self.assertRaisesRegex(ReceiptError, 'digest mismatch'):
                    ga_history.tools_reuse(root, selected)

    def test_receipt_reads_without_any_diagnostic_file(self):
        receipt = self.receipt(diagnostics="pruned")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            write_receipt(path, receipt)
            self.assertEqual(read_receipt(path)["state"], "GA_ACCEPTED_DIAGNOSTICS_PRUNED")
            self.assertFalse((Path(directory) / "logs/run.log").exists())

    def test_tamper_is_detected_without_opening_diagnostics(self):
        receipt = self.receipt()
        receipt["claim"] = "tampered"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            original = self.receipt()
            write_receipt(path, original)
            changed = json.loads(path.read_text())
            changed["claim"] = "tampered"
            path.write_text(json.dumps(changed))
            with self.assertRaisesRegex(ReceiptError, "integrity"):
                read_receipt(path)

    def test_write_is_idempotent_and_refuses_different_overwrite(self):
        receipt = self.receipt()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            write_receipt(path, receipt)
            write_receipt(path, receipt)
            changed = self.receipt()
            changed["claim"] = "another"
            changed["integrity"]["sha256"] = receipt_digest(changed)
            with self.assertRaisesRegex(ReceiptError, "overwrite"):
                write_receipt(path, changed)

    def test_legacy_migration_preserves_acceptance_but_cannot_satisfy_fresh_gate(self):
        receipt = self.receipt(basis=LEGACY_BASIS, cleanup="historical_accepted")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            write_receipt(path, receipt)
            self.assertEqual(read_receipt(path)["acceptance_basis"], LEGACY_BASIS)
            with self.assertRaisesRegex(ReceiptError, "legacy"):
                read_receipt(path, require_executed=True)

    def test_cleanup_must_pass_for_new_execution(self):
        with self.assertRaisesRegex(ReceiptError, "cleanup"):
            self.receipt(cleanup="failed")

    def test_dependency_comparison_never_reads_logs(self):
        receipt = self.receipt()
        self.assertEqual(compare_dependencies(receipt, {"tools/example.py": "b" * 64}), "reusable")
        self.assertEqual(compare_dependencies(receipt, {"tools/example.py": "d" * 64}), "changed")
        legacy = self.receipt(basis=LEGACY_BASIS, cleanup="unknown")
        self.assertEqual(compare_dependencies(legacy, {}), "analysis_required")

    def test_diagnostics_are_metadata_only(self):
        receipt = self.receipt(diagnostics="retained")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            write_receipt(path, receipt)
            (Path(directory) / "logs").mkdir()
            self.assertEqual(compare_dependencies(read_receipt(path), {"tools/example.py": "b" * 64}), "reusable")


if __name__ == "__main__":
    unittest.main()
