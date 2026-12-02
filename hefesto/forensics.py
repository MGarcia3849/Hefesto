"""Forensic evidence preservation with technical integrity checks.

This module records SHA-256 integrity and provenance; it does not establish a formal
chain of custody or legal validity. Use ``import_evidence``, ``record_transformation``,
``verify_item``, ``build_manifest`` and ``verify_manifest``. Errors expose ``reason``
from invalid_origin, source_missing, source_symlink, unknown_item, invalid_operation,
tampered_item, tampered_manifest and invalid_store.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from hefesto.util import HefestoError

SCHEMA_VERSION = 1
TOOL_ID = "hefesto.forensics"
HASH_ALGORITHM = "sha256"
ITEM_FIELDS = ("id", "origin", "sha256", "size", "imported_at", "original", "working_copy", "transformations", "limitations")
TRANSFORM_FIELDS = ("operation", "input_sha256", "output_sha256", "output", "at")
MANIFEST_FIELDS = ("schema_version", "tool_id", "hash_algorithm", "created_at", "items", "limitations", "manifest_sha256")
VERIFY_FIELDS = ("id", "original_intact", "working_copy_matches_chain", "ok")
LIMITATIONS = (
    "La integridad técnica verificada con SHA-256 no equivale a una cadena de custodia formal.",
    "Este registro no constituye una certificación ni una prueba pericial: la validez legal la decide quien corresponda.",
    "Solo prueba que el contenido no ha cambiado desde la importación, no que sea auténtico ni completo.",
)
REASONS = ("invalid_origin", "source_missing", "source_symlink", "unknown_item", "invalid_operation", "tampered_item", "tampered_manifest", "invalid_store")


class ForensicsError(HefestoError):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _utc(clock: Callable[[], float]) -> str:
    return datetime.fromtimestamp(clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_hash(value: Any) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return _hash(raw)


def _store_path(store: str | os.PathLike[str]) -> Path:
    try:
        path = Path(store)
        if not path.is_dir() or path.is_symlink():
            raise OSError("store must be an existing directory")
        return path.resolve()
    except (TypeError, ValueError, OSError, RuntimeError) as exc:
        raise ForensicsError("invalid_store", "El almacén debe ser un directorio existente y válido.") from exc


def _inside(store: Path, relative: Any) -> Path:
    if not isinstance(relative, str) or not relative:
        raise ValueError("invalid relative path")
    path = (store / relative).resolve()
    if not path.is_relative_to(store) or path == store:
        raise ValueError("path escapes store")
    return path


def _read_item(store: Path, item: Any) -> tuple[bytes, bytes, bytes]:
    if not isinstance(item, dict) or any(k not in item for k in ITEM_FIELDS):
        raise ForensicsError("unknown_item", "Elemento de evidencia desconocido.")
    try:
        original = _inside(store, item["original"]).read_bytes()
        work = _inside(store, item["working_copy"]).read_bytes()
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        raise ForensicsError("unknown_item", "No se encuentran los ficheros del elemento en el almacén.") from exc
    return original, work, original


def import_evidence(source: str | os.PathLike[str], origin: str, store: str | os.PathLike[str], clock: Callable[[], float] = time.time) -> dict[str, Any]:
    if not isinstance(origin, str) or not origin.strip() or any(ord(char) < 32 or ord(char) == 127 for char in origin):
        raise ForensicsError("invalid_origin", "El origen debe ser texto no vacío y sin controles.")
    target_store = _store_path(store)
    try:
        source_path = Path(source)
        if source_path.is_symlink():
            raise ForensicsError("source_symlink", "No se importan enlaces simbólicos.")
        if not source_path.exists() or not source_path.is_file():
            raise ForensicsError("source_missing", "El origen debe ser un fichero regular existente.")
        before = source_path.stat()
        data = source_path.read_bytes()
        after = source_path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ForensicsError("source_missing", "El fichero de origen cambió durante la lectura.")
    except ForensicsError:
        raise
    except (OSError, TypeError, ValueError) as exc:
        raise ForensicsError("source_missing", "No se pudo leer el fichero de origen.") from exc
    digest = _hash(data)
    identifier = "ev-" + _hash((digest + "\0" + origin).encode("utf-8"))[:16]
    original_rel, working_rel = f"originals/{identifier}.bin", f"working/{identifier}.bin"
    original, working = _inside(target_store, original_rel), _inside(target_store, working_rel)
    try:
        original.parent.mkdir(parents=True, exist_ok=True)
        working.parent.mkdir(parents=True, exist_ok=True)
        if original.exists() and _hash(original.read_bytes()) != digest:
            raise ForensicsError("invalid_store", "Colisión con contenido previo en el almacén.")
        if not original.exists():
            original.write_bytes(data)
            try:
                original.chmod(stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            except OSError:
                pass
        if not working.exists():
            working.write_bytes(data)
    except ForensicsError:
        raise
    except (OSError, ValueError) as exc:
        raise ForensicsError("invalid_store", "No se pudo escribir en el almacén.") from exc
    return dict(zip(ITEM_FIELDS, (identifier, origin, digest, len(data), _utc(clock), original_rel, working_rel, [], list(LIMITATIONS))))


def record_transformation(store: str | os.PathLike[str], item: dict[str, Any], operation: str, output: str | os.PathLike[str], clock: Callable[[], float] = time.time) -> dict[str, Any]:
    if not isinstance(operation, str) or not operation.strip() or any(ord(c) < 32 or ord(c) == 127 for c in operation):
        raise ForensicsError("invalid_operation", "La operación debe ser texto no vacío.")
    root = _store_path(store)
    original, work, _ = _read_item(root, item)
    if _hash(original) != item.get("sha256"):
        raise ForensicsError("tampered_item", "El original almacenado fue alterado.")
    prior = item.get("transformations")
    if not isinstance(prior, list):
        raise ForensicsError("unknown_item", "Historial de transformaciones inválido.")
    expected = prior[-1]["output_sha256"] if prior else item["sha256"]
    if _hash(work) != expected:
        raise ForensicsError("tampered_item", "La copia de trabajo no coincide con el historial.")
    try:
        output_path = Path(output)
        if output_path.is_symlink() or not output_path.is_file():
            raise OSError("output is not a regular file")
        data = output_path.read_bytes()
    except (OSError, TypeError, ValueError) as exc:
        raise ForensicsError("unknown_item", "No se pudo leer la salida de la transformación.") from exc
    updated = copy.deepcopy(item)
    step = dict(zip(TRANSFORM_FIELDS, (operation, expected, _hash(data), str(item["working_copy"]), _utc(clock))))
    try:
        work_path = _inside(root, item["working_copy"])
        work_path.write_bytes(data)
    except (OSError, ValueError, RuntimeError) as exc:
        raise ForensicsError("invalid_store", "No se pudo actualizar la copia de trabajo.") from exc
    updated["transformations"].append(step)
    return updated


def verify_item(store: str | os.PathLike[str], item: dict[str, Any]) -> dict[str, Any]:
    identifier = item.get("id") if isinstance(item, dict) else None
    try:
        root = _store_path(store)
        original, work, _ = _read_item(root, item)
        intact = _hash(original) == item.get("sha256") and len(original) == item.get("size")
        transformations = item.get("transformations")
        chain = item.get("sha256")
        valid = isinstance(transformations, list)
        if valid:
            for step in transformations:
                if not isinstance(step, dict) or any(key not in step for key in TRANSFORM_FIELDS) or step.get("input_sha256") != chain:
                    valid = False
                    break
                chain = step.get("output_sha256")
        matches = valid and _hash(work) == chain
    except (ForensicsError, OSError, TypeError, ValueError, RuntimeError):
        intact = matches = False
    return dict(zip(VERIFY_FIELDS, (identifier, bool(intact), bool(matches), bool(intact and matches))))


def build_manifest(store: str | os.PathLike[str], items: list[dict[str, Any]], clock: Callable[[], float] = time.time) -> dict[str, Any]:
    root = _store_path(store)
    entries = []
    for item in items:
        try:
            original = _inside(root, item["original"])
            work = _inside(root, item["working_copy"])
            if not original.is_file() or not work.is_file():
                raise ValueError("missing")
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
            raise ForensicsError("unknown_item", "Elemento no válido para el manifiesto.") from exc
        entries.append(copy.deepcopy(item))
    entries.sort(key=lambda entry: entry.get("id", ""))
    body = dict(zip(MANIFEST_FIELDS[:-1], (SCHEMA_VERSION, TOOL_ID, HASH_ALGORITHM, _utc(clock), entries, list(LIMITATIONS))))
    return {**body, "manifest_sha256": _json_hash(body)}


def verify_manifest(store: str | os.PathLike[str], manifest: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(manifest, dict) or tuple(manifest) != MANIFEST_FIELDS:
        raise ForensicsError("tampered_manifest", "Estructura del manifiesto inválida.")
    body = {key: manifest[key] for key in MANIFEST_FIELDS[:-1]}
    if manifest.get("manifest_sha256") != _json_hash(body) or body.get("limitations") != list(LIMITATIONS) or body.get("schema_version") != SCHEMA_VERSION or body.get("tool_id") != TOOL_ID or body.get("hash_algorithm") != HASH_ALGORITHM:
        raise ForensicsError("tampered_manifest", "La huella o los campos obligatorios del manifiesto no coinciden.")
    failures = []
    for item in body.get("items", []):
        report = verify_item(store, item)
        if not report["ok"] or item.get("limitations") != list(LIMITATIONS):
            failures.append(item.get("id"))
    return {"ok": not failures, "failures": failures}
