"""Isolated professional storage and fail-closed export policy.

``configure``, ``authorize_export``, ``provider_allowed``, ``retention_expired`` and
``read_audit`` implement the professional mode. It is an isolation policy, not a
certification of legal compliance. Blocked reasons include blocked_destination,
unknown_destination and invalid_config; configuration errors expose invalid_root,
not_isolated, invalid_retention and invalid_config.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from hefesto import memory
from hefesto.util import HefestoError

SCHEMA_VERSION = 1
MODE_ID = "professional"
ALLOWED_DESTINATIONS = ("professional_store", "professional_export")
BLOCKED_DESTINATIONS = ("consumer_cloud", "personal_pc", "shared_memory", "consumer_provider")
DEFAULT_RETENTION_DAYS = 365
MIN_RETENTION_DAYS = 1
MAX_RETENTION_DAYS = 3650
CONFIG_FIELDS = ("schema_version", "mode", "root", "evidence", "credentials", "audit", "retention_days", "notices")
DECISION_FIELDS = ("allowed", "destination", "reason", "audited")
AUDIT_FIELDS = ("at", "action", "destination", "allowed", "reason")
NOTICES = (
    "LO 7/2021: el tratamiento de datos personales con fines penales exige base legal y supervisión propias.",
    "RGPD: minimice, limite la finalidad y fije la retención de los datos personales de las evidencias.",
    "ENS: el almacenamiento debe cumplir las medidas de seguridad que corresponda a su categoría.",
    "Estos avisos no son una certificación ni garantizan cumplimiento legal.",
)
REASONS = ("invalid_root", "not_isolated", "invalid_retention", "invalid_config")
_DECISION_REASONS = ("blocked_destination", "unknown_destination", "invalid_config")


class ProModeError(HefestoError):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _utc(clock: Callable[[], float]) -> str:
    return datetime.fromtimestamp(clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _resolved(path: Any) -> Path:
    if not isinstance(path, str) or not path.strip():
        raise ValueError("invalid path")
    value = Path(path)
    if not value.is_absolute():
        raise ValueError("path must be absolute")
    return value.resolve()


def configure(root: str | os.PathLike[str], retention_days: int = DEFAULT_RETENTION_DAYS, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    if isinstance(retention_days, bool) or not isinstance(retention_days, int) or not MIN_RETENTION_DAYS <= retention_days <= MAX_RETENTION_DAYS:
        raise ProModeError("invalid_retention", "El periodo de retención está fuera de rango.")
    try:
        if not isinstance(root, (str, os.PathLike)) or not str(root).strip():
            raise ValueError("empty root")
        root_path = Path(root).expanduser().resolve()
        if root_path == root_path.parent:
            raise ValueError("filesystem root")
    except (TypeError, ValueError, OSError, RuntimeError) as exc:
        raise ProModeError("invalid_root", "La raíz profesional no es válida.") from exc
    try:
        shared = Path(memory.memory_dir()).expanduser().resolve()
        if root_path == shared or root_path.is_relative_to(shared):
            raise ProModeError("not_isolated", "La raíz profesional debe quedar fuera de la memoria compartida.")
    except ProModeError:
        raise
    except (OSError, ValueError, RuntimeError):
        pass
    try:
        root_path.mkdir(parents=True, exist_ok=True)
        paths = {name: root_path / name for name in ("evidence", "credentials", "audit")}
        for path in paths.values():
            path.mkdir(exist_ok=True)
        if len(set(p.resolve() for p in paths.values())) != 3:
            raise OSError("directories collide")
    except (OSError, ValueError, RuntimeError) as exc:
        raise ProModeError("invalid_root", "No se pudieron crear directorios profesionales separados.") from exc
    return dict(zip(CONFIG_FIELDS, (SCHEMA_VERSION, MODE_ID, str(root_path), *(str(paths[k].resolve()) for k in ("evidence", "credentials", "audit")), retention_days, list(NOTICES))))


def _validate(config: Any) -> tuple[Path, Path, Path, Path] | None:
    try:
        if not isinstance(config, dict) or tuple(config) != CONFIG_FIELDS:
            return None
        if config["schema_version"] != SCHEMA_VERSION or config["mode"] != MODE_ID:
            return None
        days = config["retention_days"]
        if isinstance(days, bool) or not isinstance(days, int) or not MIN_RETENTION_DAYS <= days <= MAX_RETENTION_DAYS or config["notices"] != list(NOTICES):
            return None
        root = _resolved(config["root"])
        dirs = tuple(_resolved(config[k]) for k in ("evidence", "credentials", "audit"))
        shared = Path(memory.memory_dir()).expanduser().resolve()
        if root == shared or root.is_relative_to(shared) or any(p == shared or p.is_relative_to(shared) for p in (root, *dirs)):
            return None
        if any(not p.is_relative_to(root) or p == root for p in dirs):
            return None
        for i, first in enumerate(dirs):
            for other in dirs[i + 1:]:
                if first == other or first.is_relative_to(other) or other.is_relative_to(first):
                    return None
        if not root.is_dir() or any(not p.is_dir() for p in dirs):
            return None
        return root, *dirs
    except (TypeError, ValueError, OSError, RuntimeError, KeyError):
        return None


def _audit_path(validated: tuple[Path, Path, Path, Path]) -> Path:
    return validated[3] / "decisions.jsonl"


def authorize_export(config: dict[str, Any], destination: str, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    validated = _validate(config)
    if validated is None:
        return dict(zip(DECISION_FIELDS, (False, destination, "invalid_config", False)))
    allowed = destination in ALLOWED_DESTINATIONS
    reason = None if allowed else "blocked_destination" if destination in BLOCKED_DESTINATIONS else "unknown_destination"
    decision = dict(zip(DECISION_FIELDS, (allowed, destination, reason, True)))
    record = dict(zip(AUDIT_FIELDS, (_utc(clock), "authorize_export", destination, allowed, reason)))
    try:
        path = _audit_path(validated)
        line = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"
        with path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
    except (OSError, TypeError, ValueError, RuntimeError):
        return dict(zip(DECISION_FIELDS, (False, destination, reason or "unknown_destination", False)))
    return decision


def provider_allowed(config: dict[str, Any], provider: str) -> bool:
    return _validate(config) is not None and provider == "local"


def retention_expired(config: dict[str, Any], imported_at: str, clock: Callable[[], float] = time.time) -> bool:
    if _validate(config) is None:
        raise ProModeError("invalid_config", "Configuración profesional inválida.")
    try:
        imported = datetime.strptime(imported_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        return clock() >= imported + config["retention_days"] * 86400
    except (TypeError, ValueError, OverflowError) as exc:
        raise ProModeError("invalid_config", "La fecha de importación no es válida.") from exc


def read_audit(config: dict[str, Any]) -> list[dict[str, Any]]:
    validated = _validate(config)
    if validated is None:
        return []
    path = _audit_path(validated)
    try:
        if not path.exists():
            return []
        records = []
        for line in path.read_text(encoding="utf-8").splitlines():
            value = json.loads(line)
            if isinstance(value, dict) and set(value) == set(AUDIT_FIELDS):
                # JSON key ordering is not part of the record format (the writer
                # uses sort_keys=True); expose records in the contractual order.
                records.append({field: value[field] for field in AUDIT_FIELDS})
        return records
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
