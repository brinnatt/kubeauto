#!/usr/bin/env python3
"""Durable GA acceptance receipts independent of runtime diagnostics.

A receipt records the acceptance fact and the exact inputs used to establish it.
Logs, remote state files and archives are diagnostic attachments only.  Receipt
validation never opens those attachments.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping

SCHEMA_VERSION = 1
ACCEPTED_STATES = {"GA_ACCEPTED", "GA_ACCEPTED_DIAGNOSTICS_PRUNED"}
FINAL_EXECUTION_BASIS = {"executed", "static", "reused"}
LEGACY_BASIS = "legacy_matrix"
SHA256_LENGTH = 64
_HEX = frozenset("0123456789abcdef")


class ReceiptError(ValueError):
    """Receipt is malformed, tampered with, or violates its lifecycle."""


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    ).encode("utf-8")


def _without_digest(receipt: Mapping[str, Any]) -> dict[str, Any]:
    body = dict(receipt)
    integrity = body.pop("integrity", None)
    if not isinstance(integrity, Mapping) or set(integrity) != {"algorithm", "sha256"}:
        raise ReceiptError("integrity must contain algorithm and sha256")
    if integrity.get("algorithm") != "sha256":
        raise ReceiptError("integrity.algorithm must be sha256")
    return body


def receipt_digest(receipt: Mapping[str, Any]) -> str:
    return hashlib.sha256(_json_bytes(_without_digest(receipt))).hexdigest()


def _sha256(value: Any, field: str) -> None:
    if not isinstance(value, str) or len(value) != SHA256_LENGTH or any(c not in _HEX for c in value):
        raise ReceiptError(f"{field} must be a SHA256 hex digest")


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReceiptError(f"{field} must be a non-empty string")
    return value


def _relative_path(value: Any, field: str) -> str:
    text = _required_text(value, field)
    path = Path(text)
    if not path.parts or path.is_absolute() or ".." in path.parts or str(path) != text:
        raise ReceiptError(f"{field} must be a repository-relative path")
    return text


def _validate_dependencies(value: Any, *, complete: bool) -> None:
    if not isinstance(value, list):
        raise ReceiptError("dependencies must be a list")
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, Mapping):
            raise ReceiptError("each dependency must be an object")
        path = _relative_path(item.get("path"), "dependency.path")
        if path in seen:
            raise ReceiptError(f"duplicate dependency: {path}")
        seen.add(path)
        _sha256(item.get("sha256"), f"dependency.sha256 for {path}")
        role = item.get("role")
        if role is not None:
            _required_text(role, f"dependency.role for {path}")
        if role == "diagnostic" or Path(path).parts[0] in {"logs", "dist", ".cache", "tmp", ".venv", "build", "__pycache__"} or path.endswith((".log", ".exit", ".finalized", ".pid")):
            raise ReceiptError(f"diagnostic cannot be a GA dependency: {path}")
    if complete and not value:
        raise ReceiptError("an executed receipt needs at least one dependency")


def _validate_assertions(value: Any) -> None:
    if not isinstance(value, list) or not value:
        raise ReceiptError("assertions are required")
    seen: set[str] = set()
    for assertion in value:
        if not isinstance(assertion, Mapping):
            raise ReceiptError("each assertion must be an object")
        assertion_id = _required_text(assertion.get("id"), "assertion.id")
        if assertion_id in seen:
            raise ReceiptError(f"duplicate assertion: {assertion_id}")
        seen.add(assertion_id)
        for field in ("expected", "observed"):
            _required_text(assertion.get(field), f"assertion.{field}")
        if assertion["observed"] != assertion["expected"] or assertion.get("passed") is not True:
            raise ReceiptError("accepted receipt contains a failed assertion")


def validate_receipt(receipt: Mapping[str, Any], *, require_executed: bool = False) -> dict[str, Any]:
    """Validate a receipt without reading any referenced diagnostic file."""
    if not isinstance(receipt, Mapping):
        raise ReceiptError("receipt must be an object")
    if type(receipt.get("schema_version")) is not int or receipt["schema_version"] != SCHEMA_VERSION:
        raise ReceiptError("unsupported receipt schema_version")
    scope = receipt.get("scope")
    if not isinstance(scope, Mapping):
        raise ReceiptError("scope is required")
    for field in ("product_line", "matrix", "case_id", "scenario"):
        _required_text(scope.get(field), f"scope.{field}")
    _relative_path(scope["matrix"], "scope.matrix")
    state = receipt.get("state")
    if state not in ACCEPTED_STATES:
        raise ReceiptError("receipt state is not accepted")
    basis = receipt.get("acceptance_basis")
    if basis not in FINAL_EXECUTION_BASIS | {LEGACY_BASIS}:
        raise ReceiptError("invalid acceptance_basis")
    if require_executed and basis != "executed":
        raise ReceiptError(f"{basis} receipt cannot satisfy a fresh execution requirement")

    source = receipt.get("source")
    if not isinstance(source, Mapping):
        raise ReceiptError("source is required")
    _required_text(source.get("repository"), "source.repository")
    commit = _required_text(source.get("commit"), "source.commit").lower()
    if len(commit) not in (40, 64) or any(c not in _HEX for c in commit):
        raise ReceiptError("source.commit must be a 40 or 64 character SHA")
    _relative_path(source.get("receipt_path"), "source.receipt_path")

    integrity = receipt.get("integrity")
    if not isinstance(integrity, Mapping):
        raise ReceiptError("integrity is required")
    _sha256(integrity.get("sha256"), "integrity.sha256")
    if receipt_digest(receipt) != integrity["sha256"]:
        raise ReceiptError("receipt integrity digest mismatch")

    accepted_at = _required_text(receipt.get("accepted_at"), "accepted_at")
    try:
        timestamp = datetime.fromisoformat(accepted_at.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ReceiptError("invalid accepted_at") from exc
    if timestamp.tzinfo is None or "T" not in accepted_at:
        raise ReceiptError("accepted_at must be an ISO timestamp")
    _required_text(receipt.get("claim"), "claim")
    _validate_dependencies(receipt.get("dependencies"), complete=basis != LEGACY_BASIS)
    _validate_assertions(receipt.get("assertions"))

    cleanup = receipt.get("cleanup")
    if not isinstance(cleanup, Mapping):
        raise ReceiptError("cleanup is required")
    cleanup_status = cleanup.get("status")
    if basis == LEGACY_BASIS:
        if cleanup_status not in {"pass", "historical_accepted", "unknown"}:
            raise ReceiptError("invalid legacy cleanup status")
    elif cleanup_status != "pass":
        raise ReceiptError("fresh accepted receipt requires cleanup.status=pass")

    diagnostics = receipt.get("diagnostics", {})
    if not isinstance(diagnostics, Mapping):
        raise ReceiptError("diagnostics must be an object")
    diagnostic_state = diagnostics.get("state", "unavailable")
    if diagnostic_state not in {"retained", "pruned", "unavailable"}:
        raise ReceiptError("invalid diagnostics.state")
    if state == "GA_ACCEPTED_DIAGNOSTICS_PRUNED" and diagnostic_state != "pruned":
        raise ReceiptError("pruned state requires diagnostics.state=pruned")
    if state == "GA_ACCEPTED" and diagnostic_state == "pruned":
        raise ReceiptError("GA_ACCEPTED cannot claim pruned diagnostics")
    attachments = diagnostics.get("attachments", [])
    if not isinstance(attachments, list):
        raise ReceiptError("diagnostics.attachments must be a list")
    for attachment in attachments:
        if not isinstance(attachment, Mapping):
            raise ReceiptError("each diagnostic attachment must be an object")
        _required_text(attachment.get("path"), "diagnostic.path")
        _sha256(attachment.get("sha256"), "diagnostic.sha256")

    run_id = receipt.get("run_id")
    if basis != LEGACY_BASIS:
        _required_text(run_id, "run_id")
    elif run_id is not None:
        _required_text(run_id, "run_id")
    if basis == "executed":
        facts = {item["id"]: item for item in receipt["assertions"]}
        for key, expected in {"rc": "0", "finalized_rc": "0", "failure_markers": "0",
                              "cleanup_verified": "pass"}.items():
            if key not in facts or facts[key]["observed"] != expected or facts[key]["expected"] != expected:
                raise ReceiptError(f"missing or invalid execution assertion: {key}")
        for key in ("product_entry", "business", "success_marker", "negative_checks"):
            if key not in facts or facts[key]["expected"] != facts[key]["observed"]:
                raise ReceiptError(f"missing or inconsistent execution assertion: {key}")
    return dict(receipt)


def build_receipt(*, scope: Mapping[str, str], state: str, acceptance_basis: str,
                  source: Mapping[str, str], accepted_at: str, claim: str,
                  dependencies: list[Mapping[str, str]], assertions: list[Mapping[str, Any]],
                  cleanup_status: str, diagnostics_state: str = "unavailable",
                  diagnostics: list[Mapping[str, str]] | None = None,
                  run_id: str | None = None, supersedes: list[str] | None = None) -> dict[str, Any]:
    """Build and validate a receipt after all acceptance facts are fixed."""
    if state not in ACCEPTED_STATES:
        raise ReceiptError("invalid state")
    receipt: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "scope": dict(scope),
        "state": state,
        "acceptance_basis": acceptance_basis,
        "source": dict(source),
        "accepted_at": accepted_at,
        "claim": claim,
        "dependencies": [dict(item) for item in dependencies],
        "assertions": [dict(item) for item in assertions],
        "cleanup": {"status": cleanup_status},
        "diagnostics": {"state": diagnostics_state, "attachments": list(diagnostics or [])},
    }
    if run_id is not None:
        receipt["run_id"] = run_id
    if supersedes:
        receipt["supersedes"] = list(supersedes)
    receipt["integrity"] = {"algorithm": "sha256", "sha256": "0" * SHA256_LENGTH}
    receipt["integrity"]["sha256"] = receipt_digest(receipt)
    return validate_receipt(receipt)


def reject_symlink_components(path: Path) -> None:
    if ".." in path.parts or any(part.is_symlink() for part in (path, *path.parents)):
        raise ReceiptError(f"unsafe receipt path or symlink: {path}")


def _same_bytes(path: Path, data: bytes) -> bool:
    try:
        return path.read_bytes() == data
    except OSError:
        return False


def _sync_directory(directory: Path) -> None:
    directory_fd = os.open(directory, os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def write_once(path: Path, data: bytes) -> Path:
    """Publish a synced file once. Concurrent identical writes are idempotent."""
    reject_symlink_components(path)
    missing = [parent for parent in path.parents if not parent.exists()]
    path.parent.mkdir(parents=True, exist_ok=True)
    for parent in reversed(missing):
        _sync_directory(parent.parent)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temporary_path, path)
        except FileExistsError:
            reject_symlink_components(path)
            if not _same_bytes(path, data):
                raise ReceiptError(f"refusing to overwrite existing receipt: {path}")
        _sync_directory(path.parent)
    finally:
        temporary_path.unlink(missing_ok=True)
    return path


def write_receipt(path: Path, receipt: Mapping[str, Any]) -> Path:
    return write_once(Path(path), _json_bytes(validate_receipt(receipt)))


def read_receipt(path: Path, *, require_executed: bool = False) -> dict[str, Any]:
    path = Path(path)
    reject_symlink_components(path)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReceiptError(f"cannot read receipt {path}: {exc}") from exc
    return validate_receipt(value, require_executed=require_executed)


def compare_dependencies(receipt: Mapping[str, Any], current: Mapping[str, str]) -> str:
    """Return reusable, changed, or analysis_required without touching diagnostics."""
    validate_receipt(receipt)
    if receipt["acceptance_basis"] == LEGACY_BASIS:
        return "analysis_required"
    expected = {item["path"]: item["sha256"] for item in receipt["dependencies"]}
    if set(expected) != set(current):
        return "changed"
    return "reusable" if all(expected[key] == current[key] for key in expected) else "changed"


def record_path(directory: Path, record: Mapping[str, Any]) -> Path:
    """Name an owning record by the digest of its canonical bytes."""
    return directory / (hashlib.sha256(_json_bytes(record)).hexdigest() + '.json')


def write_record(directory: Path, record: Mapping[str, Any]) -> Path:
    return write_once(record_path(directory, record), _json_bytes(record))


def read_record(path: Path, directory: Path) -> dict[str, Any]:
    reject_symlink_components(path)
    if path.parent != directory:
        raise ReceiptError('record is outside its owning evidence directory')
    raw = path.read_bytes()
    if path.name != hashlib.sha256(raw).hexdigest() + '.json':
        raise ReceiptError('owning record digest mismatch')
    record = json.loads(raw)
    if not isinstance(record, dict) or raw != _json_bytes(record):
        raise ReceiptError('invalid owning record')
    return record


def replace_bytes(path: Path, data: bytes) -> None:
    """Commit a matrix reference after the referenced records have been synced."""
    reject_symlink_components(path)
    fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), path.stat().st_mode & 0o777)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        _sync_directory(path.parent)
    finally:
        temporary_path.unlink(missing_ok=True)
