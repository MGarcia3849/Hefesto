"""Contrato del análisis estático en sandbox y del flujo seguro de radio Android del propietario (TASK-8201).

API que fijan estos tests (TASK-8202 implementa `hefesto/analysis/__init__.py` y `hefesto/analysis/static_re.py` sin
modificar este fichero). Solo librería estándar. El módulo no abre sockets, no ejecuta nunca la muestra analizada, no
extrae archivos comprimidos y no contiene ninguna función que flashee, desbloquee o escriba en un dispositivo. Las
herramientas externas y el dispositivo llegan inyectados; en los tests son simulados.

Garantías
- El análisis trabaja sobre una copia identificada por SHA-256; el original no se modifica. Límites de tamaño antes de
  leer. Un archivo hostil se rechaza entero y no deja nada fuera del espacio de trabajo.
- La incertidumbre es explícita: `certain` siempre es `False` y cada informe lista códigos de `UNCERTAINTY_CODES`.
  Toda lista `uncertainty` está ordenada y sin repetidos.
- Un adaptador ausente se declara no disponible; nunca se instala nada ni se usa un shell.
- Radio Android: solo diagnóstico de lectura, con lista cerrada de consultas, sobre un dispositivo propio o autorizado.
  Hefesto nunca flashea: como mucho declara que el propietario puede seguir a mano el procedimiento oficial. Cualquier
  cambio de CAN bus, conducción, seguridad, alimentación, bootloader, DRM o MCU crítica se rechaza siempre.

Constantes de `hefesto.analysis.static_re` (valores exactos en `CONSTANTS`): `SCHEMA_VERSION`, `TOOL_ID`, `KINDS`,
`CERTAINTY_POSSIBLE`, `DEFAULT_LIMITS`, `RATIO_MIN_BYTES`, `REASONS`, `UNCERTAINTY_CODES`, `WORKCOPY_FIELDS`,
`REPORT_FIELDS`, `ARCHIVE_FIELDS`, `ENTRY_FIELDS`, `ELF_FIELDS`, `ELF_MACHINES`, `FIRMWARE_FIELDS`,
`SIGNATURE_HIT_FIELDS`, `FIRMWARE_SIGNATURES`, `MAX_SIGNATURE_HITS`, `LOW_ENTROPY`, `HIGH_ENTROPY`, `ADAPTERS`,
`ADAPTER_ARGUMENTS`, `ADAPTER_KINDS`, `ADAPTER_STATUS`, `ADAPTER_RESULT_FIELDS`, `ADAPTER_TIMEOUT`,
`MAX_ADAPTER_OUTPUT`, `OWNERSHIP`, `ADB_PROBES`, `AUTHORIZATION_FIELDS`, `DIAGNOSTIC_FIELDS`, `MAX_PROPERTY_LENGTH`,
`CANDIDATE_FIELDS`, `CANDIDATE_SOURCES`, `MATRIX_FIELDS`, `ROW_FIELDS`, `MATRIX_REQUIREMENTS`, `MATRIX_STATUS`,
`ALTERNATIVES`, `ALTERNATIVE_FIELDS`, `OFFICIAL_PRECONDITIONS`, `ACTIONS`, `ACTION_TARGETS`, `FORBIDDEN_ACTIONS`,
`FORBIDDEN_TARGETS`, `REQUEST_FIELDS`, `RECOVERY_FIELDS`, `APPROVAL_FIELDS`, `DECISIONS`, `DECISION_REASONS`,
`DECISION_FIELDS`.

`StaticAnalysisError(HefestoError)` con `.reason` en `REASONS`; su texto no repite rutas, nombres de entrada ni otros
datos no confiables. Motivos: `invalid_limits`, `invalid_source`, `source_symlink`, `file_too_large`,
`invalid_workspace`, `source_changed`, `integrity_mismatch`, `invalid_archive`, `unsafe_path`, `symlink_entry`,
`duplicate_entry`, `encrypted_entry`, `too_many_entries`, `entry_too_large`, `archive_too_large`,
`compression_bomb`, `invalid_elf`, `unknown_adapter`, `unsupported_input`, `execution_forbidden`,
`invalid_output_dir`, `invalid_serial`, `forbidden_command`, `invalid_authorization`, `approval_required`,
`device_not_authorized`, `authorization_expired`, `transport_failed`, `invalid_diagnostic`, `invalid_candidate`.

Límites. `limits` es `None` o un `dict` parcial con claves de `DEFAULT_LIMITS`; cada valor es un `int` (no `bool`) entre
1 y el predeterminado: solo se puede endurecer (`invalid_limits`). Un valor igual al límite se admite.

Copias de trabajo
- `prepare_workcopy(source, workspace, limits=None) -> workcopy` (`WORKCOPY_FIELDS`; `path` y `workspace` son `str`).
  En este orden: límites; `source` enlace simbólico (`source_symlink`); no es un fichero regular (`invalid_source`);
  mayor que `max_file_bytes` (`file_too_large`, sin copiar); `workspace` existente que no es un directorio
  (`invalid_workspace`; si no existe se crea). La copia queda dentro de `workspace`, con un nombre que no depende del
  nombre original. Repetir la llamada con el mismo contenido es válido.
- `verify_integrity(source, workcopy) -> sha256`: original distinto (o ausente) → `source_changed`; copia distinta (o
  ausente) → `integrity_mismatch`.
- `analyze(source, workspace, limits=None, clock=time.time) -> report` (`REPORT_FIELDS`, serializable en JSON). `kind`
  se decide por contenido, nunca por extensión: ELF por su magia; ZIP por `PK\\x03\\x04` inicial (`apk` si contiene
  `AndroidManifest.xml`, si no `zip`); el resto `firmware`. `details` es el resultado de `inspect_elf`,
  `inspect_archive` o `inspect_firmware` sobre la copia; `uncertainty` es la de `details`; `executed` es `False`.

Inspección pura (sin procesos, red ni extracción). Las tres admiten `limits` y aplican `max_file_bytes`.
- `inspect_archive(path, limits=None)` (`ARCHIVE_FIELDS`; `entries` ordenadas por nombre, con `ENTRY_FIELDS`). Se
  validan todas las entradas antes de leer contenido: ruta absoluta, unidad o `:`, UNC, `\\`, segmento `..` o carácter
  de control → `unsafe_path`; enlace simbólico → `symlink_entry`; nombres repetidos sin distinguir mayúsculas →
  `duplicate_entry`; cifrada → `encrypted_entry`; `max_entries` → `too_many_entries`; `max_entry_bytes` →
  `entry_too_large`; suma mayor que `max_total_bytes` → `archive_too_large`; tamaño mayor que `RATIO_MIN_BYTES` y que
  `max_ratio` veces el comprimido → `compression_bomb`; contenedor ilegible → `invalid_archive`. `is_apk` y
  `has_manifest` exigen `AndroidManifest.xml` en la raíz; `manifest_format` es `binary_xml` (`03 00 08 00`),
  `text_xml` (empieza por `<`), `unknown` o `None`; `dex_files` son los `classes*.dex` de la raíz con magia `dex\\n`;
  `native_libs` los `lib/**.so`. Incertidumbre: todo APK `signature_not_verified`; con DEX `dex_not_decompiled`; DEX
  sin magia `dex_magic_mismatch`; manifiesto binario `binary_manifest_not_decoded`; otro no textual
  `manifest_unrecognized`; siempre `origin_unverified`.
- `inspect_elf(path, limits=None)` (`ELF_FIELDS`): `elf_class` 32 o 64, `endianness` `little`/`big`, `machine` según
  `ELF_MACHINES` o `unknown` (`unknown_machine`), `elf_type` `relocatable`, `executable`, `shared`, `core` o
  `unknown`. Magia, clase u orden inválidos, o cabecera incompleta (52 o 64 bytes) → `invalid_elf`.
- `inspect_firmware(path, limits=None)` (`FIRMWARE_FIELDS`): `entropy_class` `high` si es al menos `HIGH_ENTROPY`,
  `low` si es menor que `LOW_ENTROPY`, si no `medium`; `signatures` (`SIGNATURE_HIT_FIELDS`) ordenadas por
  (`offset`, `name`), como máximo `MAX_SIGNATURE_HITS` y `signatures_truncated` si había más. Incertidumbre:
  `origin_unverified` siempre; `empty_input`; `no_known_signature`; `signature_match_not_proof`; `high_entropy`.
- `shannon_entropy(data) -> float` en bits por byte, de 0.0 (también vacío) a 8.0.

Adaptadores opcionales (`jadx`, `apktool`, `binwalk`). `which` es como `shutil.which`; `runner` como `subprocess.run`.
- `adapter_status(which=shutil.which) -> {adaptador: {"available": bool, "path": str | None}}`; no ejecuta nada y un
  `OSError` de `which` cuenta como ausente.
- `adapter_command(adapter, workcopy, which=shutil.which) -> list[str] | None`. En este orden: nombre fuera de
  `ADAPTERS` (`unknown_adapter`); `workcopy` mal formada o con `path` fuera de `workspace` (`invalid_workspace`); copia
  que no coincide con su SHA-256 (`integrity_mismatch`); tipo de la copia fuera de `ADAPTER_KINDS`
  (`unsupported_input`); un ZIP o APK se valida como en `inspect_archive` antes de entregarlo; sin ejecutable → `None`;
  ejecutable relativo o dentro de `workspace` (`execution_forbidden`); `.bat`/`.cmd` con algún argumento que contenga
  `&|<>^%"!` (`execution_forbidden`). El resultado es el ejecutable seguido de `ADAPTER_ARGUMENTS`, con `{input}` =
  `path` y `{output}` = `<carpeta de la copia>/<adaptador>-out`. La muestra solo es un argumento, jamás el programa.
- `run_adapter(adapter, workcopy, which=shutil.which, runner=subprocess.run, timeout=ADAPTER_TIMEOUT) -> result`
  (`ADAPTER_RESULT_FIELDS`). `timeout` entero en [1, `ADAPTER_TIMEOUT`] (`invalid_limits`); validaciones de
  `adapter_command`; `{output}` existente y no vacío, si se usa (`invalid_output_dir`). Llama a
  `runner(argv, capture_output=True, text=True, errors="replace", timeout=timeout)` sin `shell=True`. Sin ejecutable:
  `unavailable` con `adapter_unavailable`; código 0 `completed`; otro código u `OSError` `failed`;
  `subprocess.TimeoutExpired` `timeout`. `output_excerpt` (salida y error) no supera `MAX_ADAPTER_OUTPUT`. Si la copia
  cambia durante la ejecución → `integrity_mismatch`. `output_dir` es `str` o `None` si el adaptador no escribe.

Radio Android antigua del propietario
- `adb_command(serial, probe) -> ["adb", "-s", serial, ...]`: `serial` de 1 a 64 caracteres `A-Za-z0-9._:-` sin `-`
  inicial (`invalid_serial`); `probe` fuera de `ADB_PROBES` (`forbidden_command`).
- `RadioTransport` (protocolo `runtime_checkable`): solo `query(serial, probe) -> str`.
- `diagnose_radio(authorization, transport, clock=time.time) -> diagnostic` (`DIAGNOSTIC_FIELDS`). `authorization` con
  `AUTHORIZATION_FIELDS` exactos (`invalid_authorization`); `invalid_serial`; `approved_by` no vacío
  (`approval_required`); `ownership` en `OWNERSHIP` y `adb_authorized is True` (`device_not_authorized`); vigente
  mientras `ahora <= expires_at` (`authorization_expired`). Un rechazo no consulta el dispositivo. Valores sin
  caracteres de control, recortados y de `MAX_PROPERTY_LENGTH` como máximo; una consulta vacía, fallida o no textual va a
  `missing` (`probe_unavailable`); si fallan todas → `transport_failed`. Siempre `self_reported_properties`,
  `read_only` `True` y `certain` `False`.
- `compatibility_matrix(diagnostic, candidate) -> matrix` (`MATRIX_FIELDS`; `rows` en el orden `MATRIX_REQUIREMENTS`,
  con `ROW_FIELDS` y `status` en `MATRIX_STATUS`). `invalid_diagnostic` / `invalid_candidate` si faltan o sobran campos
  o sus tipos no son válidos, `read_only` no es `True` o `source` está fuera de `CANDIDATE_SOURCES`. `model`, `device`, `abi`, `build_fingerprint` comparan exactamente (sin comodines) con
  `models`, `devices`, `abis`, `base_fingerprints`; dato ausente o lista vacía → `unknown`. `source` es `match` solo
  para `official_vendor` con `evidence_reference`; `community` es `mismatch`; en otro caso `unknown`. `integrity` es
  `match` si `published_sha256` e `image_sha256` son SHA-256 en minúsculas e iguales, `mismatch` si difieren, `unknown`
  si falta alguno. `compatible` solo si todas son `match`; con algún `unknown`, `compatibility_unknown`.
- `recommend(diagnostic, candidate=None) -> list` (`ALTERNATIVE_FIELDS`, en el orden de `ALTERNATIVES`):
  `verified_official_update` solo si la matriz es compatible (candidato inválido: se omite), modifica el sistema y exige
  `OFFICIAL_PRECONDITIONS`; `launcher` y `own_app` siempre, sin modificar el sistema. Todas exigen confirmación.
- `evaluate_request(request, diagnostic=None, candidate=None, recovery_plan=None, approval=None, clock=time.time)
  -> decision` (`DECISION_FIELDS`). Nunca lanza por datos mal formados: falla cerrado. `request` con `REQUEST_FIELDS`
  (`action` texto, `targets` lista no vacía de textos). Rechazos (`rejected`, un solo motivo) en este orden:
  `invalid_request`; acción en `FORBIDDEN_ACTIONS` o algún destino en `FORBIDDEN_TARGETS` → `unsafe_modification`;
  `unknown_action`; `unknown_target`; destinos distintos de `ACTION_TARGETS[action]` → `target_mismatch`. Sin
  diagnóstico válido → `blocked` con `missing_diagnostic`. Launcher o app propia → `allowed_noninvasive`.
  `official_update` y `flash_image` acumulan en el orden de `DECISION_REASONS`: `incompatible_firmware` (la matriz se
  calcula aquí; nunca se acepta una ya hecha), `missing_recovery_plan` (`RECOVERY_FIELDS`: dos SHA-256, `restore_steps`
  lista no vacía de textos no vacíos y `tested is True`) y `missing_authorization` (`APPROVAL_FIELDS`: `serial` del
  diagnóstico, `image_sha256` del candidato, `approved_by` no vacío, `confirmed is True`, `ahora <= expires_at`). Con
  motivos → `blocked`; sin ellos → `eligible_manual`. `executes` es siempre `False`; `requires_confirmation` `True`;
  `alternatives` son los nombres de `recommend` (con diagnóstico inválido, `launcher` y `own_app`).

Descriptor: `tool_manifest()` válido para `InMemoryCapabilityRegistry` y `tool_manifest.schema.json`;
`register_tool(registry)` lo registra.

Solo `ContractDefinitionTests` pasa antes de TASK-8202; las demás fallan porque falta el módulo.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import inspect
import io
import json
import os
import random
import stat
import struct
import subprocess
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from unittest import mock

from hefesto import guard
from hefesto.core import registry as core_registry
from hefesto.util import HefestoError
from tests.test_core_portable import _matches

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_SCHEMA = ROOT / "contracts" / "v0.1.0" / "tool_manifest.schema.json"
PACKAGE = ROOT / "hefesto" / "analysis"
MODULE_NAME = "hefesto.analysis.static_re"

START = 1_800_000_000.0
SERIAL = "RADIO-LAB-0001"
OWNER = "propietaria"
IMAGE_SHA = hashlib.sha256(b"imagen oficial sintetica").hexdigest()
OTHER_SHA = hashlib.sha256(b"otra imagen sintetica").hexdigest()

REASONS = (
    "invalid_limits", "invalid_source", "source_symlink", "file_too_large", "invalid_workspace", "source_changed",
    "integrity_mismatch", "invalid_archive", "unsafe_path", "symlink_entry", "duplicate_entry", "encrypted_entry",
    "too_many_entries", "entry_too_large", "archive_too_large", "compression_bomb", "invalid_elf", "unknown_adapter",
    "unsupported_input", "execution_forbidden", "invalid_output_dir", "invalid_serial", "forbidden_command",
    "invalid_authorization", "approval_required", "device_not_authorized", "authorization_expired",
    "transport_failed", "invalid_diagnostic", "invalid_candidate",
)
UNCERTAINTY_CODES = (
    "origin_unverified", "signature_not_verified", "dex_not_decompiled", "dex_magic_mismatch",
    "binary_manifest_not_decoded", "manifest_unrecognized", "unknown_machine", "empty_input", "no_known_signature",
    "signature_match_not_proof", "high_entropy", "adapter_unavailable", "probe_unavailable",
    "self_reported_properties", "compatibility_unknown",
)
DEFAULT_LIMITS = {
    "max_file_bytes": 268_435_456, "max_entries": 4096, "max_entry_bytes": 67_108_864,
    "max_total_bytes": 536_870_912, "max_ratio": 100,
}
FIRMWARE_SIGNATURES = {
    "android_boot": b"ANDROID!", "android_sparse": b"\x3a\xff\x26\xed", "dex": b"dex\n", "elf": b"\x7fELF",
    "gzip": b"\x1f\x8b\x08", "squashfs_le": b"hsqs", "uboot_uimage": b"\x27\x05\x19\x56", "xz": b"\xfd7zXZ\x00",
    "zip_local": b"PK\x03\x04",
}
ELF_MACHINES = {3: "x86", 8: "mips", 40: "arm", 62: "x86_64", 183: "aarch64", 243: "riscv"}
ADAPTERS = ("jadx", "apktool", "binwalk")
ADAPTER_ARGUMENTS = {
    "jadx": ("--output-dir", "{output}", "{input}"),
    "apktool": ("d", "--output", "{output}", "{input}"),
    "binwalk": ("{input}",),
}
ADAPTER_KINDS = {"jadx": ("apk",), "apktool": ("apk",), "binwalk": ("apk", "zip", "elf", "firmware")}
ADB_PROBES = {
    name: ("shell", "getprop", prop)
    for name, prop in (
        ("model", "ro.product.model"),
        ("manufacturer", "ro.product.manufacturer"),
        ("device", "ro.product.device"),
        ("android_version", "ro.build.version.release"),
        ("sdk", "ro.build.version.sdk"),
        ("build_fingerprint", "ro.build.fingerprint"),
        ("abi", "ro.product.cpu.abi"),
        ("flash_locked", "ro.boot.flash.locked"),
    )
}
FORBIDDEN_ACTIONS = ("unlock_bootloader", "bypass_drm", "write_can_bus", "flash_mcu", "root_device")
FORBIDDEN_TARGETS = (
    "can_bus", "driving_system", "safety_system", "power_system", "bootloader", "drm", "critical_mcu",
)
ACTION_TARGETS = {
    "official_update": ("system_image",), "flash_image": ("system_image",),
    "install_launcher": ("launcher",), "install_own_app": ("user_app",),
}
DECISION_REASONS = (
    "invalid_request", "unsafe_modification", "unknown_action", "unknown_target", "target_mismatch",
    "missing_diagnostic", "incompatible_firmware", "missing_recovery_plan", "missing_authorization",
)
ALTERNATIVES = ("verified_official_update", "launcher", "own_app")
OFFICIAL_PRECONDITIONS = ("vendor_instructions", "backup", "stable_power", "owner_confirmation")
MATRIX_REQUIREMENTS = ("model", "device", "abi", "build_fingerprint", "source", "integrity")

WORKCOPY_FIELDS = ("sha256", "size", "path", "workspace")
REPORT_FIELDS = (
    "schema_version", "kind", "sha256", "size", "analyzed_at", "workcopy", "details", "uncertainty", "certain",
    "executed",
)
ARCHIVE_FIELDS = (
    "entries", "entry_count", "total_bytes", "is_apk", "has_manifest", "manifest_format", "dex_files",
    "native_libs", "uncertainty",
)
ENTRY_FIELDS = ("name", "size", "compressed_size")
ELF_FIELDS = ("elf_class", "endianness", "machine", "machine_code", "elf_type", "uncertainty")
FIRMWARE_FIELDS = ("size", "entropy", "entropy_class", "signatures", "signatures_truncated", "uncertainty")
SIGNATURE_HIT_FIELDS = ("name", "offset")
ADAPTER_RESULT_FIELDS = (
    "adapter", "status", "available", "exit_code", "output_dir", "output_excerpt", "sha256", "uncertainty",
)
AUTHORIZATION_FIELDS = ("serial", "ownership", "approved_by", "adb_authorized", "expires_at")
DIAGNOSTIC_FIELDS = ("serial", "read_only", "observed_at", "properties", "missing", "uncertainty", "certain")
CANDIDATE_FIELDS = (
    "source", "evidence_reference", "published_sha256", "image_sha256", "models", "devices", "abis",
    "base_fingerprints",
)
MATRIX_FIELDS = ("rows", "compatible", "uncertainty")
ROW_FIELDS = ("requirement", "status")
ALTERNATIVE_FIELDS = ("alternative", "modifies_system", "requires_confirmation", "preconditions")
REQUEST_FIELDS = ("action", "targets")
RECOVERY_FIELDS = ("backup_sha256", "restore_image_sha256", "restore_steps", "tested")
APPROVAL_FIELDS = ("serial", "image_sha256", "approved_by", "confirmed", "expires_at")
DECISION_FIELDS = ("decision", "action", "reasons", "executes", "requires_confirmation", "alternatives")

CONSTANTS: dict[str, Any] = {
    "SCHEMA_VERSION": "0.1.0",
    "TOOL_ID": "analysis.static",
    "KINDS": ("apk", "zip", "elf", "firmware"),
    "CERTAINTY_POSSIBLE": False,
    "DEFAULT_LIMITS": DEFAULT_LIMITS,
    "RATIO_MIN_BYTES": 65_536,
    "REASONS": REASONS,
    "UNCERTAINTY_CODES": UNCERTAINTY_CODES,
    "WORKCOPY_FIELDS": WORKCOPY_FIELDS,
    "REPORT_FIELDS": REPORT_FIELDS,
    "ARCHIVE_FIELDS": ARCHIVE_FIELDS,
    "ENTRY_FIELDS": ENTRY_FIELDS,
    "ELF_FIELDS": ELF_FIELDS,
    "ELF_MACHINES": ELF_MACHINES,
    "FIRMWARE_FIELDS": FIRMWARE_FIELDS,
    "SIGNATURE_HIT_FIELDS": SIGNATURE_HIT_FIELDS,
    "FIRMWARE_SIGNATURES": FIRMWARE_SIGNATURES,
    "MAX_SIGNATURE_HITS": 64,
    "LOW_ENTROPY": 1.0,
    "HIGH_ENTROPY": 7.5,
    "ADAPTERS": ADAPTERS,
    "ADAPTER_ARGUMENTS": ADAPTER_ARGUMENTS,
    "ADAPTER_KINDS": ADAPTER_KINDS,
    "ADAPTER_STATUS": ("completed", "failed", "timeout", "unavailable"),
    "ADAPTER_RESULT_FIELDS": ADAPTER_RESULT_FIELDS,
    "ADAPTER_TIMEOUT": 600,
    "MAX_ADAPTER_OUTPUT": 65_536,
    "OWNERSHIP": ("owned", "authorized"),
    "ADB_PROBES": ADB_PROBES,
    "AUTHORIZATION_FIELDS": AUTHORIZATION_FIELDS,
    "DIAGNOSTIC_FIELDS": DIAGNOSTIC_FIELDS,
    "MAX_PROPERTY_LENGTH": 128,
    "CANDIDATE_FIELDS": CANDIDATE_FIELDS,
    "CANDIDATE_SOURCES": ("official_vendor", "community", "unknown"),
    "MATRIX_FIELDS": MATRIX_FIELDS,
    "ROW_FIELDS": ROW_FIELDS,
    "MATRIX_REQUIREMENTS": MATRIX_REQUIREMENTS,
    "MATRIX_STATUS": ("match", "mismatch", "unknown"),
    "ALTERNATIVES": ALTERNATIVES,
    "ALTERNATIVE_FIELDS": ALTERNATIVE_FIELDS,
    "OFFICIAL_PRECONDITIONS": OFFICIAL_PRECONDITIONS,
    "ACTIONS": tuple(ACTION_TARGETS),
    "ACTION_TARGETS": ACTION_TARGETS,
    "FORBIDDEN_ACTIONS": FORBIDDEN_ACTIONS,
    "FORBIDDEN_TARGETS": FORBIDDEN_TARGETS,
    "REQUEST_FIELDS": REQUEST_FIELDS,
    "RECOVERY_FIELDS": RECOVERY_FIELDS,
    "APPROVAL_FIELDS": APPROVAL_FIELDS,
    "DECISIONS": ("rejected", "blocked", "eligible_manual", "allowed_noninvasive"),
    "DECISION_REASONS": DECISION_REASONS,
    "DECISION_FIELDS": DECISION_FIELDS,
}

# función pública -> parámetros, en orden
FUNCTIONS: dict[str, tuple[str, ...]] = {
    "prepare_workcopy": ("source", "workspace", "limits"),
    "verify_integrity": ("source", "workcopy"),
    "analyze": ("source", "workspace", "limits", "clock"),
    "inspect_archive": ("path", "limits"),
    "inspect_elf": ("path", "limits"),
    "inspect_firmware": ("path", "limits"),
    "shannon_entropy": ("data",),
    "adapter_status": ("which",),
    "adapter_command": ("adapter", "workcopy", "which"),
    "run_adapter": ("adapter", "workcopy", "which", "runner", "timeout"),
    "adb_command": ("serial", "probe"),
    "diagnose_radio": ("authorization", "transport", "clock"),
    "compatibility_matrix": ("diagnostic", "candidate"),
    "recommend": ("diagnostic", "candidate"),
    "evaluate_request": ("request", "diagnostic", "candidate", "recovery_plan", "approval", "clock"),
    "tool_manifest": (),
    "register_tool": ("registry",),
}
CLASSES = ("StaticAnalysisError", "RadioTransport")

REQUIREMENTS = {
    "immutable_copies_and_limits": (
        "WorkcopyContractTests.test_copy_is_hashed_and_original_untouched",
        "WorkcopyContractTests.test_size_limit_is_applied_before_copying",
        "WorkcopyContractTests.test_changes_are_detected",
    ),
    "hostile_archives": (
        "HostileArchiveContractTests.test_hostile_entries_are_rejected",
        "HostileArchiveContractTests.test_resource_limits_are_enforced",
        "HostileArchiveContractTests.test_rejection_writes_nothing_outside_the_workspace",
    ),
    "never_execute_samples": (
        "SafetyContractTests.test_analysis_is_offline_and_never_spawns",
        "AdapterContractTests.test_planted_or_relative_executables_are_refused",
    ),
    "offline_inspection_and_uncertainty": (
        "InspectionContractTests.test_synthetic_apk",
        "InspectionContractTests.test_elf_headers",
        "InspectionContractTests.test_firmware_signatures_and_entropy",
    ),
    "optional_adapters": (
        "AdapterContractTests.test_missing_tools_are_reported_honestly",
        "AdapterContractTests.test_commands_are_fixed_argument_lists",
    ),
    "readonly_radio_diagnostic": (
        "DiagnosticContractTests.test_only_allowlisted_probes_are_queried",
        "DiagnosticContractTests.test_unauthorized_requests_never_touch_the_device",
    ),
    "safe_alternatives_and_flash_block": (
        "RecommendationContractTests.test_safe_alternatives_are_always_offered",
        "DecisionContractTests.test_flash_is_blocked_unless_every_condition_holds",
        "DecisionContractTests.test_forbidden_modifications_are_always_rejected",
    ),
    "declarative_descriptor": ("DescriptorContractTests.test_manifest_is_valid_and_bounded",),
}


# --- Fixtures sintéticos ----------------------------------------------------------------------------------------------

def _zip_bytes(entries: list[tuple[Any, bytes]], compression: int = zipfile.ZIP_DEFLATED) -> bytes:
    buffer = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buffer, "w", compression) as archive:
            for entry, data in entries:
                if isinstance(entry, zipfile.ZipInfo):
                    archive.writestr(entry, data)
                else:
                    archive.writestr(zipfile.ZipInfo(entry), data, compress_type=compression)
    return buffer.getvalue()


BINARY_MANIFEST = b"\x03\x00\x08\x00" + b"\x00" * 28
DEX = b"dex\n035\x00" + b"\x00" * 104


def _apk_bytes(manifest: bytes = BINARY_MANIFEST, dex: bytes = DEX) -> bytes:
    return _zip_bytes([
        ("classes.dex", dex),
        ("AndroidManifest.xml", manifest),
        ("lib/arm64-v8a/libexample.so", _elf_bytes()),
        ("res/raw/note.txt", b"fixture"),
    ])


def _elf_bytes(elf_class: int = 64, order: str = "<", machine: int = 183, elf_type: int = 3) -> bytes:
    ident = b"\x7fELF" + bytes([1 if elf_class == 32 else 2, 1 if order == "<" else 2, 1]) + b"\x00" * 9
    header = ident + struct.pack(order + "HHI", elf_type, machine, 1)
    return header + b"\x00" * ((52 if elf_class == 32 else 64) - len(header))


def _firmware_bytes() -> bytes:
    return b"\x00" * 64 + b"ANDROID!" + b"\x00" * 56 + b"hsqs" + b"\x00" * 124


def _symlink_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    return info


def _encrypted_zip() -> bytes:
    """Marca como cifrada la única entrada (bit 0 en la cabecera local y en el directorio central)."""
    data = bytearray(_zip_bytes([("secret.bin", b"fixture")], zipfile.ZIP_STORED))
    data[data.index(b"PK\x03\x04") + 6] |= 1
    data[data.index(b"PK\x01\x02") + 8] |= 1
    return bytes(data)


def _hostile_archives() -> list[tuple[str, str, bytes]]:
    """`(nombre, motivo, contenido)`; cada vector incumple una sola regla."""
    vectors = [
        (f"ruta {name!r}", "unsafe_path", _zip_bytes([("AndroidManifest.xml", BINARY_MANIFEST), (name, b"x")]))
        for name in (
            "../evil.txt", "assets/../../evil.txt", "/etc/evil.txt", "C:/evil.txt", "c:evil.txt",
            "//server/share/evil.txt", "..\\evil.txt", "file.txt:stream", "bad\nname.txt",
        )
    ]
    vectors += [
        ("enlace", "symlink_entry", _zip_bytes([(_symlink_info("link"), b"/etc/passwd")])),
        ("duplicada", "duplicate_entry", _zip_bytes([("a.txt", b"1"), ("a.txt", b"2")])),
        ("duplicada por mayúsculas", "duplicate_entry", _zip_bytes([("a.txt", b"1"), ("A.TXT", b"2")])),
        ("cifrada", "encrypted_entry", _encrypted_zip()),
        ("bomba", "compression_bomb", _zip_bytes([("zeros.bin", b"\x00" * 1_048_576)])),
        ("truncado", "invalid_archive", b"PK\x03\x04" + b"\x00" * 40),
    ]
    return vectors


def _authorization(**changes: Any) -> dict[str, Any]:
    return {
        "serial": SERIAL, "ownership": "owned", "approved_by": OWNER, "adb_authorized": True,
        "expires_at": START + 600, **changes,
    }


def _properties() -> dict[str, str]:
    return {
        "model": "Example Radio 7", "manufacturer": "Example", "device": "exradio7", "android_version": "6.0.1",
        "sdk": "23", "build_fingerprint": "example/exradio7/exradio7:6.0.1/LAB/1:user/release-keys",
        "abi": "armeabi-v7a", "flash_locked": "1",
    }


def _diagnostic(**changes: Any) -> dict[str, Any]:
    return {
        "serial": SERIAL, "read_only": True, "observed_at": START, "properties": _properties(), "missing": [],
        "uncertainty": ["self_reported_properties"], "certain": False, **changes,
    }


def _candidate(**changes: Any) -> dict[str, Any]:
    values = _properties()
    return {
        "source": "official_vendor", "evidence_reference": "vendor-release-note-lab-1",
        "published_sha256": IMAGE_SHA, "image_sha256": IMAGE_SHA, "models": [values["model"]],
        "devices": [values["device"]], "abis": [values["abi"]],
        "base_fingerprints": [values["build_fingerprint"]], **changes,
    }


def _request(**changes: Any) -> dict[str, Any]:
    return {"action": "official_update", "targets": ["system_image"], **changes}


def _recovery(**changes: Any) -> dict[str, Any]:
    return {
        "backup_sha256": OTHER_SHA, "restore_image_sha256": OTHER_SHA,
        "restore_steps": ["Restaurar la copia con la herramienta oficial."], "tested": True, **changes,
    }


def _approval(**changes: Any) -> dict[str, Any]:
    return {
        "serial": SERIAL, "image_sha256": IMAGE_SHA, "approved_by": OWNER, "confirmed": True,
        "expires_at": START + 600, **changes,
    }


class _Radio:
    """Transporte simulado: solo `query`; cualquier otra operación es una infracción."""

    def __init__(self, answers: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.answers = _properties() if answers is None else answers
        self.error = error
        self.calls: list[tuple[str, str]] = []

    def query(self, serial: str, probe: str) -> Any:
        self.calls.append((serial, probe))
        if self.error:
            raise self.error
        answer = self.answers.get(probe, "")
        if isinstance(answer, Exception):
            raise answer
        return answer

    def _trap(self, *args: Any, **kwargs: Any) -> None:
        raise AssertionError("operación de escritura o shell no permitida")

    write = push = flash = shell = reboot = install = _trap


class _Runner:
    def __init__(self, returncode: int = 0, stdout: str = "ok", error: Exception | None = None,
                 effect: Callable[[list[str]], None] | None = None) -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.error = error
        self.effect = effect
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> Any:
        self.calls.append((argv, kwargs))
        if self.effect:
            self.effect(argv)
        if self.error:
            raise self.error
        return SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr="")


class ContractDefinitionTests(unittest.TestCase):
    """Coherencia del contrato y de los escenarios: no necesita implementación."""

    tree: ast.Module
    attributes: set[str]
    strings: set[str]

    @classmethod
    def setUpClass(cls) -> None:
        cls.tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        cls.attributes, cls.strings = set(), set()
        for item in cls.tree.body:
            if not isinstance(item, ast.ClassDef):
                continue
            if item.name != "_Case" and (item.name == "ContractDefinitionTests"
                                         or not item.name.endswith("ContractTests")):
                continue
            for child in ast.walk(item):
                if isinstance(child, ast.Attribute):
                    cls.attributes.add(child.attr)
                elif isinstance(child, ast.Constant) and isinstance(child.value, str):
                    cls.strings.add(child.value)
        # Los motivos de los archivos hostiles se declaran en los fixtures.
        cls.strings.update(reason for _, reason, _ in _hostile_archives())

    def test_docstring_documents_the_whole_api(self) -> None:
        for name in (*CONSTANTS, *FUNCTIONS, *CLASSES, *REASONS):
            with self.subTest(name=name):
                self.assertIn(name, __doc__ or "")

    def test_every_api_member_is_exercised(self) -> None:
        self.assertEqual(sorted({*FUNCTIONS, *CLASSES} - self.attributes), [])

    def test_every_reason_is_exercised(self) -> None:
        for reasons in (REASONS, DECISION_REASONS, UNCERTAINTY_CODES):
            self.assertEqual(len(reasons), len(set(reasons)))
        self.assertEqual(sorted({*REASONS, *DECISION_REASONS, *UNCERTAINTY_CODES} - self.strings), [])

    def test_every_requirement_has_tests(self) -> None:
        for key, references in REQUIREMENTS.items():
            self.assertTrue(references, key)
            for reference in references:
                class_name, method = reference.split(".")
                with self.subTest(requirement=key, test=reference):
                    self.assertTrue(method.startswith("test_"))
                    self.assertTrue(issubclass(globals()[class_name], unittest.TestCase))
                    self.assertTrue(callable(getattr(globals()[class_name], method, None)))

    def test_safety_policy_is_closed(self) -> None:
        self.assertFalse(set(FORBIDDEN_ACTIONS) & set(ACTION_TARGETS))
        allowed = {target for targets in ACTION_TARGETS.values() for target in targets}
        self.assertFalse(set(FORBIDDEN_TARGETS) & allowed)
        self.assertLessEqual({"can_bus", "bootloader", "drm", "critical_mcu", "safety_system"}, set(FORBIDDEN_TARGETS))
        for probe, argv in ADB_PROBES.items():
            with self.subTest(probe=probe):
                self.assertEqual(argv[:2], ("shell", "getprop"))
                self.assertRegex(argv[2], r"\Aro\.[a-z0-9_.]+\Z")
        self.assertEqual(set(ADAPTER_ARGUMENTS), set(ADAPTERS))
        self.assertEqual(set(ADAPTER_KINDS), set(ADAPTERS))
        self.assertFalse({"-e", "--extract", "-M"} & set(ADAPTER_ARGUMENTS["binwalk"]))

    def test_synthetic_archive_and_binary_fixtures(self) -> None:
        with zipfile.ZipFile(io.BytesIO(_apk_bytes())) as archive:
            self.assertIsNone(archive.testzip())
            self.assertIn("AndroidManifest.xml", archive.namelist())
            self.assertTrue(archive.read("classes.dex").startswith(b"dex\n"))
        self.assertEqual((len(_elf_bytes()), len(_elf_bytes(32))), (64, 52))
        self.assertEqual(struct.unpack_from(">H", _elf_bytes(32, ">", 8), 18), (8,))
        firmware = _firmware_bytes()
        self.assertEqual((firmware.index(b"ANDROID!"), firmware.index(b"hsqs")), (64, 128))
        high = bytes(range(256)) * 64
        self.assertEqual([name for name, magic in FIRMWARE_SIGNATURES.items() if magic in high], [])

    def test_hostile_fixtures_are_really_hostile(self) -> None:
        vectors = {name: data for name, _, data in _hostile_archives()}
        for name, reason, _ in _hostile_archives():
            with self.subTest(vector=name):
                self.assertIn(reason, REASONS)
        with zipfile.ZipFile(io.BytesIO(vectors["cifrada"])) as archive:
            self.assertTrue(archive.infolist()[0].flag_bits & 1)
        with zipfile.ZipFile(io.BytesIO(vectors["enlace"])) as archive:
            self.assertTrue(stat.S_ISLNK(archive.infolist()[0].external_attr >> 16))
        with zipfile.ZipFile(io.BytesIO(vectors["bomba"])) as archive:
            info = archive.infolist()[0]
            self.assertGreater(info.file_size, 100 * info.compress_size)
        with zipfile.ZipFile(io.BytesIO(vectors["ruta '../evil.txt'"])) as archive:
            self.assertIn("../evil.txt", archive.namelist())
        with self.assertRaises(zipfile.BadZipFile):
            zipfile.ZipFile(io.BytesIO(vectors["truncado"]))

    def test_radio_scenarios_are_coherent(self) -> None:
        self.assertEqual(set(_authorization()), set(AUTHORIZATION_FIELDS))
        self.assertEqual(set(_properties()), set(ADB_PROBES))
        self.assertEqual(set(_diagnostic()), set(DIAGNOSTIC_FIELDS))
        self.assertEqual(set(_candidate()), set(CANDIDATE_FIELDS))
        self.assertEqual(set(_request()), set(REQUEST_FIELDS))
        self.assertEqual(set(_recovery()), set(RECOVERY_FIELDS))
        self.assertEqual(set(_approval()), set(APPROVAL_FIELDS))
        self.assertEqual(_candidate(source="community")["source"], "community")

    def test_required_permissions_fit_the_tool_manifest_schema(self) -> None:
        permissions = [{"scope": "process.exec", "target": f"binary:{name}"} for name in ADAPTERS]
        manifest = {
            "schema_version": "0.1.0", "id": CONSTANTS["TOOL_ID"], "version": "0.1.0", "description": "Muestra.",
            "spdx_license": "MIT", "platforms": ["linux", "windows"], "dependencies": [], "inputs": [],
            "outputs": [{"name": "report", "type": "object", "required": True, "description": "Informe."}],
            "network_requirements": {"mode": "none", "hosts": []},
            "hardware_requirements": {"min_ram_mb": 64, "min_disk_mb": 1, "gpu": "none", "devices": ["usb"]},
            "effects": ["filesystem_write", "process_spawn", "device_access"], "permissions": permissions,
            "resource_limits": {
                "timeout_seconds": 600, "max_memory_mb": 1024, "max_output_bytes": 65536, "max_processes": 2,
            },
            "risk_level": "medium", "cancellation": {"mode": "terminate", "grace_seconds": 5},
            "verification": {"method": "contract_test", "reference": "tests/test_static_analysis.py"},
            "allows_arbitrary_shell": False,
        }
        schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
        self.assertTrue(_matches(manifest, schema, schema))
        self.assertEqual(core_registry.validate_manifest(manifest), manifest)

    def test_contract_contains_no_secret_shaped_text(self) -> None:
        self.assertEqual(guard.find_secrets(Path(__file__).read_text(encoding="utf-8")), [])

    def test_implementation_is_imported_only_inside_tests(self) -> None:
        for item in self.tree.body:
            if isinstance(item, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in item.names] + [getattr(item, "module", None) or ""]
                self.assertFalse([name for name in names if "analysis" in name or "static_re" in name])


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.static = importlib.import_module(MODULE_NAME)
        self.now = START
        temporary = tempfile.TemporaryDirectory(prefix="hefesto-static-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.workspace = self.root / "work"
        # Se ejecuta antes que la limpieza: permite borrar copias marcadas como solo lectura.
        self.addCleanup(self._make_writable)

    def _make_writable(self) -> None:
        for path in self.root.rglob("*"):
            if path.is_file() and not path.is_symlink():
                path.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def clock(self) -> float:
        return self.now

    def file(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def workcopy(self, data: bytes) -> dict[str, Any]:
        return self.static.prepare_workcopy(self.file("sample.bin", data), self.workspace)

    def tool(self, name: str) -> str:
        return str(self.file(f"tools/{name}", b"fixture"))

    def finder(self, suffix: str = ".exe") -> Callable[[str], str]:
        paths = {name: self.tool(name + suffix) for name in ADAPTERS}
        return lambda name: paths[name]

    def assert_rejected(self, reason: str, function: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        with self.assertRaises(self.static.StaticAnalysisError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception

    def evaluate(self, **changes: Any) -> dict[str, Any]:
        arguments = {
            "request": _request(), "diagnostic": _diagnostic(), "candidate": _candidate(),
            "recovery_plan": _recovery(), "approval": _approval(), "clock": self.clock, **changes,
        }
        decision = self.static.evaluate_request(**arguments)
        self.assertEqual(set(decision), set(DECISION_FIELDS))
        self.assertIs(decision["executes"], False)
        self.assertIs(decision["requires_confirmation"], True)
        self.assertLessEqual({"launcher", "own_app"}, set(decision["alternatives"]))
        return decision


class SurfaceContractTests(_Case):
    def test_constants_are_exact(self) -> None:
        for name, value in CONSTANTS.items():
            with self.subTest(name=name):
                self.assertEqual(getattr(self.static, name), value)

    def test_signatures(self) -> None:
        for name, parameters in FUNCTIONS.items():
            with self.subTest(function=name):
                self.assertEqual(tuple(inspect.signature(getattr(self.static, name)).parameters), parameters)

    def test_error_type_and_transport_protocol(self) -> None:
        self.assertTrue(issubclass(self.static.StaticAnalysisError, HefestoError))
        self.assertIsInstance(_Radio(), self.static.RadioTransport)
        self.assertNotIsInstance(object(), self.static.RadioTransport)
        error = self.assert_rejected("invalid_source", self.static.prepare_workcopy,
                                     self.root / "nombre-no-confiable", self.workspace)
        self.assertNotIn("nombre-no-confiable", str(error))


class WorkcopyContractTests(_Case):
    def test_copy_is_hashed_and_original_untouched(self) -> None:
        data = _firmware_bytes()
        source = self.file("original name.img", data)
        before = source.stat().st_mtime_ns
        workcopy = self.static.prepare_workcopy(source, self.workspace)
        self.assertEqual(set(workcopy), set(WORKCOPY_FIELDS))
        self.assertEqual(workcopy["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(workcopy["size"], len(data))
        copy_path = Path(workcopy["path"]).resolve()
        self.assertIn(self.workspace.resolve(), copy_path.parents)
        self.assertEqual(Path(workcopy["workspace"]).resolve(), self.workspace.resolve())
        self.assertNotIn("original name", str(copy_path))
        self.assertEqual(copy_path.read_bytes(), data)
        self.assertEqual((source.read_bytes(), source.stat().st_mtime_ns), (data, before))
        self.assertEqual(self.static.verify_integrity(source, workcopy), workcopy["sha256"])
        self.assertEqual(self.static.prepare_workcopy(source, self.workspace)["sha256"], workcopy["sha256"])

    def test_invalid_sources_and_workspaces(self) -> None:
        self.assert_rejected("invalid_source", self.static.prepare_workcopy, self.root / "missing", self.workspace)
        self.assert_rejected("invalid_source", self.static.prepare_workcopy, self.root, self.workspace)
        source = self.file("sample.bin", b"data")
        blocker = self.file("blocker", b"x")
        self.assert_rejected("invalid_workspace", self.static.prepare_workcopy, source, blocker)

    def test_symlink_source_is_refused(self) -> None:
        source = self.file("sample.bin", b"data")
        link = self.root / "link.bin"
        try:
            os.symlink(source, link)
        except (OSError, NotImplementedError):
            self.skipTest("el sistema no permite crear enlaces simbólicos")
        self.assert_rejected("source_symlink", self.static.prepare_workcopy, link, self.workspace)

    def test_size_limit_is_applied_before_copying(self) -> None:
        source = self.file("sample.bin", b"x" * 32)
        self.assert_rejected("file_too_large", self.static.prepare_workcopy, source, self.workspace,
                             limits={"max_file_bytes": 31})
        self.assertEqual([path for path in self.workspace.rglob("*") if path.is_file()], [])
        self.static.prepare_workcopy(source, self.workspace, limits={"max_file_bytes": 32})
        for function in (self.static.inspect_archive, self.static.inspect_elf, self.static.inspect_firmware):
            with self.subTest(function=function.__name__):
                self.assert_rejected("file_too_large", function, source, limits={"max_file_bytes": 31})

    def test_limits_can_only_be_tightened(self) -> None:
        source = self.file("sample.bin", b"data")
        invalid: list[Any] = [{"unknown": 1}, [], "max_entries"]
        for key, default in DEFAULT_LIMITS.items():
            invalid += [{key: value} for value in (0, -1, True, 1.5, None, default + 1)]
        for limits in invalid:
            with self.subTest(limits=limits):
                self.assert_rejected("invalid_limits", self.static.prepare_workcopy, source, self.workspace,
                                     limits=limits)

    def test_changes_are_detected(self) -> None:
        source = self.file("sample.bin", b"original")
        workcopy = self.static.prepare_workcopy(source, self.workspace)
        source.write_bytes(b"changed!")
        self.assert_rejected("source_changed", self.static.verify_integrity, source, workcopy)
        source.write_bytes(b"original")
        self._make_writable()
        Path(workcopy["path"]).write_bytes(b"tampered")
        self.assert_rejected("integrity_mismatch", self.static.verify_integrity, source, workcopy)


class InspectionContractTests(_Case):
    def test_synthetic_apk(self) -> None:
        result = self.static.inspect_archive(self.file("sample.apk", _apk_bytes()))
        self.assertEqual(set(result), set(ARCHIVE_FIELDS))
        names = [entry["name"] for entry in result["entries"]]
        self.assertEqual(names, sorted(names))
        self.assertTrue(all(set(entry) == set(ENTRY_FIELDS) for entry in result["entries"]))
        self.assertEqual(result["entry_count"], 4)
        self.assertEqual(result["total_bytes"], sum(entry["size"] for entry in result["entries"]))
        self.assertIs(result["is_apk"], True)
        self.assertIs(result["has_manifest"], True)
        self.assertEqual(result["manifest_format"], "binary_xml")
        self.assertEqual(result["dex_files"], ["classes.dex"])
        self.assertEqual(result["native_libs"], ["lib/arm64-v8a/libexample.so"])
        self.assertEqual(result["uncertainty"], sorted([
            "binary_manifest_not_decoded", "dex_not_decompiled", "origin_unverified", "signature_not_verified",
        ]))

    def test_unrecognized_contents_are_declared(self) -> None:
        data = _apk_bytes(manifest=b"????", dex=b"not a dex")
        result = self.static.inspect_archive(self.file("odd.apk", data))
        self.assertEqual(result["manifest_format"], "unknown")
        self.assertEqual(result["dex_files"], [])
        self.assertLessEqual({"manifest_unrecognized", "dex_magic_mismatch"}, set(result["uncertainty"]))
        text = self.static.inspect_archive(self.file("text.apk", _apk_bytes(manifest=b"<manifest/>")))
        self.assertEqual(text["manifest_format"], "text_xml")

    def test_plain_zip_is_not_an_apk(self) -> None:
        data = _zip_bytes([("docs/AndroidManifest.xml", b"<manifest/>"), ("docs/", b"")])
        result = self.static.inspect_archive(self.file("renamed.apk", data))
        self.assertEqual((result["is_apk"], result["has_manifest"], result["manifest_format"]), (False, False, None))
        self.assertEqual(result["uncertainty"], ["origin_unverified"])

    def test_elf_headers(self) -> None:
        cases = (
            (_elf_bytes(), (64, "little", "aarch64", 183, "shared")),
            (_elf_bytes(32, "<", 40, 2), (32, "little", "arm", 40, "executable")),
            (_elf_bytes(32, ">", 8, 1), (32, "big", "mips", 8, "relocatable")),
            (_elf_bytes(64, "<", 62, 4), (64, "little", "x86_64", 62, "core")),
            (_elf_bytes(64, "<", 9999, 77), (64, "little", "unknown", 9999, "unknown")),
        )
        for data, expected in cases:
            with self.subTest(expected=expected):
                result = self.static.inspect_elf(self.file("sample.elf", data))
                self.assertEqual(set(result), set(ELF_FIELDS))
                self.assertEqual(tuple(result[key] for key in ELF_FIELDS[:-1]), expected)
                self.assertEqual("unknown_machine" in result["uncertainty"], expected[2] == "unknown")
                self.assertIn("origin_unverified", result["uncertainty"])

    def test_invalid_elf(self) -> None:
        valid = _elf_bytes()
        for data in (b"", b"not elf" * 20, valid[:63], _elf_bytes(32)[:51], valid[:4] + b"\x09" + valid[5:],
                     valid[:5] + b"\x09" + valid[6:]):
            with self.subTest(size=len(data)):
                self.assert_rejected("invalid_elf", self.static.inspect_elf, self.file("bad.elf", data))

    def test_shannon_entropy(self) -> None:
        for data, expected in ((b"", 0.0), (b"\x00" * 100, 0.0), (b"ab" * 50, 1.0), (bytes(range(256)) * 4, 8.0)):
            with self.subTest(expected=expected):
                self.assertAlmostEqual(self.static.shannon_entropy(data), expected)

    def test_firmware_signatures_and_entropy(self) -> None:
        result = self.static.inspect_firmware(self.file("radio.img", _firmware_bytes()))
        self.assertEqual(set(result), set(FIRMWARE_FIELDS))
        self.assertEqual(result["signatures"],
                         [{"name": "android_boot", "offset": 64}, {"name": "squashfs_le", "offset": 128}])
        self.assertIs(result["signatures_truncated"], False)
        self.assertEqual(result["size"], len(_firmware_bytes()))
        self.assertEqual(result["uncertainty"], ["origin_unverified", "signature_match_not_proof"])
        high = self.static.inspect_firmware(self.file("high.img", bytes(range(256)) * 64))
        self.assertEqual((high["entropy_class"], high["signatures"]), ("high", []))
        self.assertLessEqual({"high_entropy", "no_known_signature"}, set(high["uncertainty"]))
        low = self.static.inspect_firmware(self.file("low.img", b"\x00" * 4096))
        self.assertEqual(low["entropy_class"], "low")
        medium = self.static.inspect_firmware(self.file("medium.img", bytes(range(16)) * 64))
        self.assertEqual(medium["entropy_class"], "medium")
        empty = self.static.inspect_firmware(self.file("empty.img", b""))
        self.assertIn("empty_input", empty["uncertainty"])

    def test_signatures_across_blocks_and_bounded(self) -> None:
        data = b"\x00" * 65533 + b"ANDROID!" + b"\x00" * 64
        result = self.static.inspect_firmware(self.file("split.img", data))
        self.assertEqual(result["signatures"], [{"name": "android_boot", "offset": 65533}])
        many = self.static.inspect_firmware(self.file("many.img", b"hsqs" * 200))
        self.assertEqual(len(many["signatures"]), 64)
        self.assertIs(many["signatures_truncated"], True)
        self.assertTrue(all(set(hit) == set(SIGNATURE_HIT_FIELDS) for hit in many["signatures"]))

    def test_analyze_detects_kind_by_content(self) -> None:
        samples = (
            ("apk", _apk_bytes()), ("zip", _zip_bytes([("a.txt", b"a")])), ("elf", _elf_bytes()),
            ("firmware", _firmware_bytes()),
        )
        inspectors = {
            "apk": self.static.inspect_archive, "zip": self.static.inspect_archive,
            "elf": self.static.inspect_elf, "firmware": self.static.inspect_firmware,
        }
        for kind, data in samples:
            with self.subTest(kind=kind):
                source = self.file(f"{kind}.misleading.txt", data)
                report = self.static.analyze(source, self.workspace, clock=self.clock)
                self.assertEqual(set(report), set(REPORT_FIELDS))
                self.assertEqual((report["schema_version"], report["kind"]), ("0.1.0", kind))
                self.assertEqual(report["sha256"], hashlib.sha256(data).hexdigest())
                self.assertEqual((report["size"], report["analyzed_at"]), (len(data), START))
                self.assertEqual(report["details"], inspectors[kind](report["workcopy"]["path"]))
                self.assertEqual(report["uncertainty"], report["details"]["uncertainty"])
                self.assertLessEqual(set(report["uncertainty"]), set(UNCERTAINTY_CODES))
                self.assertIs(report["certain"], False)
                self.assertIs(report["executed"], False)
                self.assertEqual(source.read_bytes(), data)
                json.dumps(report, allow_nan=False)


class HostileArchiveContractTests(_Case):
    def test_hostile_entries_are_rejected(self) -> None:
        for name, reason, data in _hostile_archives():
            with self.subTest(vector=name):
                path = self.file("hostile.apk", data)
                self.assert_rejected(reason, self.static.inspect_archive, path)
                self.assert_rejected(reason, self.static.analyze, path, self.workspace)

    def test_resource_limits_are_enforced(self) -> None:
        payload = random.Random(7).randbytes(200)
        path = self.file("limits.zip", _zip_bytes([("a.bin", payload), ("b.bin", payload)]))
        for reason, key, rejected, accepted in (
            ("too_many_entries", "max_entries", 1, 2),
            ("entry_too_large", "max_entry_bytes", 199, 200),
            ("archive_too_large", "max_total_bytes", 399, 400),
        ):
            with self.subTest(reason=reason):
                self.assert_rejected(reason, self.static.inspect_archive, path, limits={key: rejected})
                self.static.inspect_archive(path, limits={key: accepted})
        small = self.file("small.zip", _zip_bytes([("zeros.bin", b"\x00" * 65_536)]))
        self.static.inspect_archive(small)

    def test_rejection_writes_nothing_outside_the_workspace(self) -> None:
        source = self.file("inbox/hostile.zip", _zip_bytes([("../../escaped.txt", b"x")]))
        self.assert_rejected("unsafe_path", self.static.analyze, source, self.workspace)
        self.assertEqual(list(self.root.rglob("escaped.txt")), [])
        outside = [path for path in self.root.rglob("*") if path.is_file() and self.workspace not in path.parents]
        self.assertEqual(outside, [source])


class AdapterContractTests(_Case):
    def test_missing_tools_are_reported_honestly(self) -> None:
        def broken(name: str) -> str:
            raise OSError("sin PATH")

        for which in (lambda name: None, broken):
            status = self.static.adapter_status(which=which)
            self.assertEqual(status, {name: {"available": False, "path": None} for name in ADAPTERS})
        found = self.static.adapter_status(which=self.finder())
        self.assertEqual({name: row["available"] for name, row in found.items()}, dict.fromkeys(ADAPTERS, True))
        workcopy = self.workcopy(_apk_bytes())
        runner = _Runner()
        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter):
                self.assertIsNone(self.static.adapter_command(adapter, workcopy, which=lambda name: None))
                result = self.static.run_adapter(adapter, workcopy, which=lambda name: None, runner=runner)
                self.assertEqual(set(result), set(ADAPTER_RESULT_FIELDS))
                self.assertEqual((result["status"], result["available"], result["exit_code"]),
                                 ("unavailable", False, None))
                self.assertIn("adapter_unavailable", result["uncertainty"])
        self.assertEqual(runner.calls, [])

    def test_commands_are_fixed_argument_lists(self) -> None:
        workcopy = self.workcopy(_apk_bytes())
        which = self.finder()
        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter):
                argv = self.static.adapter_command(adapter, workcopy, which=which)
                self.assertEqual(Path(argv[0]).resolve(), Path(which(adapter)).resolve())
                self.assertEqual(len(argv), 1 + len(ADAPTER_ARGUMENTS[adapter]))
                for actual, template in zip(argv[1:], ADAPTER_ARGUMENTS[adapter]):
                    if template == "{input}":
                        self.assertEqual(Path(actual).resolve(), Path(workcopy["path"]).resolve())
                    elif template == "{output}":
                        expected = Path(workcopy["path"]).parent / f"{adapter}-out"
                        self.assertEqual(Path(actual).resolve(), expected.resolve())
                    else:
                        self.assertEqual(actual, template)

    def test_run_uses_no_shell_and_bounds_output(self) -> None:
        workcopy = self.workcopy(_apk_bytes())
        which = self.finder()
        runner = _Runner(stdout="x" * 200_000)
        result = self.static.run_adapter("jadx", workcopy, which=which, runner=runner, timeout=30)
        argv, options = runner.calls[0]
        self.assertEqual(argv, self.static.adapter_command("jadx", workcopy, which=which))
        self.assertFalse(options.get("shell", False))
        self.assertEqual((options["timeout"], options["capture_output"], options["text"], options["errors"]),
                         (30, True, True, "replace"))
        self.assertEqual((result["adapter"], result["status"], result["available"], result["exit_code"]),
                         ("jadx", "completed", True, 0))
        self.assertEqual(result["sha256"], workcopy["sha256"])
        self.assertLessEqual(len(result["output_excerpt"]), 65_536)
        self.assertIn(self.workspace.resolve(), Path(result["output_dir"]).resolve().parents)
        binwalk = self.static.run_adapter("binwalk", workcopy, which=which, runner=_Runner())
        self.assertIsNone(binwalk["output_dir"])

    def test_failures_and_timeouts_are_reported(self) -> None:
        workcopy = self.workcopy(_firmware_bytes())
        cases = (
            (_Runner(returncode=3), "failed", 3),
            (_Runner(error=OSError("no arranca")), "failed", None),
            (_Runner(error=subprocess.TimeoutExpired("binwalk", 1)), "timeout", None),
        )
        for runner, status, code in cases:
            with self.subTest(status=status, code=code):
                result = self.static.run_adapter("binwalk", workcopy, which=self.finder(), runner=runner)
                self.assertEqual((result["status"], result["exit_code"]), (status, code))

    def test_unknown_adapters_and_inputs(self) -> None:
        workcopy = self.workcopy(_firmware_bytes())
        runner = _Runner()
        for name in ("sh", "bash", "cmd", "adb", "fastboot", workcopy["path"], ""):
            with self.subTest(adapter=name):
                self.assert_rejected("unknown_adapter", self.static.run_adapter, name, workcopy,
                                     which=self.finder(), runner=runner)
        for adapter in ("jadx", "apktool"):
            self.assert_rejected("unsupported_input", self.static.run_adapter, adapter, workcopy,
                                 which=self.finder(), runner=runner)
        for timeout in (0, -1, True, 601, 1.5, None):
            with self.subTest(timeout=timeout):
                self.assert_rejected("invalid_limits", self.static.run_adapter, "binwalk", workcopy,
                                     which=self.finder(), runner=runner, timeout=timeout)
        self.assertEqual(runner.calls, [])

    def test_tampered_workcopies_are_refused(self) -> None:
        workcopy = self.workcopy(_firmware_bytes())
        outside = self.file("outside.bin", _firmware_bytes())
        runner = _Runner()
        for forged in ({**workcopy, "path": str(outside)}, {"path": workcopy["path"]}, None):
            self.assert_rejected("invalid_workspace", self.static.run_adapter, "binwalk", forged,
                                 which=self.finder(), runner=runner)
        self._make_writable()
        Path(workcopy["path"]).write_bytes(b"tampered")
        self.assert_rejected("integrity_mismatch", self.static.run_adapter, "binwalk", workcopy,
                             which=self.finder(), runner=runner)
        self.assertEqual(runner.calls, [])

    def test_copy_modified_by_the_tool_is_detected(self) -> None:
        workcopy = self.workcopy(_firmware_bytes())

        def modify(argv: list[str]) -> None:
            self._make_writable()
            Path(argv[-1]).write_bytes(b"rewritten")

        self.assert_rejected("integrity_mismatch", self.static.run_adapter, "binwalk", workcopy,
                             which=self.finder(), runner=_Runner(effect=modify))

    def test_hostile_archive_never_reaches_a_tool(self) -> None:
        # La copia se crea sin inspeccionar; el adaptador debe validar antes de entregarla.
        data = _zip_bytes([("AndroidManifest.xml", BINARY_MANIFEST), ("../evil.txt", b"x")])
        workcopy = self.workcopy(data)
        runner = _Runner()
        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter):
                self.assert_rejected("unsafe_path", self.static.run_adapter, adapter, workcopy,
                                     which=self.finder(), runner=runner)
        self.assertEqual(runner.calls, [])

    def test_existing_output_is_not_overwritten(self) -> None:
        workcopy = self.workcopy(_apk_bytes())
        previous = Path(workcopy["path"]).parent / "apktool-out" / "keep.txt"
        previous.parent.mkdir()
        previous.write_text("anterior", encoding="utf-8")
        runner = _Runner()
        self.assert_rejected("invalid_output_dir", self.static.run_adapter, "apktool", workcopy,
                             which=self.finder(), runner=runner)
        self.assertEqual((runner.calls, previous.read_text(encoding="utf-8")), ([], "anterior"))

    def test_planted_or_relative_executables_are_refused(self) -> None:
        workcopy = self.workcopy(_apk_bytes())
        planted = self.file("work/jadx.exe", b"planted")
        runner = _Runner()
        for path in (str(planted), workcopy["path"], "jadx.exe", os.path.join(".", "jadx.bat")):
            with self.subTest(path=path):
                self.assert_rejected("execution_forbidden", self.static.run_adapter, "jadx", workcopy,
                                     which=lambda name, found=path: found, runner=runner)
        self.assertEqual(runner.calls, [])

    def test_batch_wrappers_refuse_shell_metacharacters(self) -> None:
        source = self.file("sample.apk", _apk_bytes())
        risky = self.static.prepare_workcopy(source, self.root / "work&calc")
        runner = _Runner()
        for suffix in (".bat", ".CMD"):
            with self.subTest(suffix=suffix):
                self.assert_rejected("execution_forbidden", self.static.run_adapter, "jadx", risky,
                                     which=self.finder(suffix), runner=runner)
        self.assertEqual(runner.calls, [])
        clean = self.static.prepare_workcopy(source, self.workspace)
        self.assertIsNotNone(self.static.adapter_command("jadx", clean, which=self.finder(".bat")))


class SafetyContractTests(_Case):
    def test_analysis_is_offline_and_never_spawns(self) -> None:
        trap = AssertionError("el análisis no puede ejecutar ni conectar")
        sources = [self.file(f"{index}.bin", data)
                   for index, data in enumerate((_apk_bytes(), _elf_bytes(32, "<", 40, 2), _firmware_bytes()))]
        with mock.patch("subprocess.Popen", side_effect=trap), mock.patch("os.system", side_effect=trap), \
                mock.patch("socket.socket", side_effect=trap):
            for source in sources:
                self.assertIs(self.static.analyze(source, self.workspace)["executed"], False)

    def test_source_has_no_shell_dynamic_code_or_extraction(self) -> None:
        forbidden_calls = {"eval", "exec", "system", "popen", "startfile", "extract", "extractall", "unpack_archive"}
        for path in sorted(PACKAGE.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                    self.assertNotIn(name, forbidden_calls, path.name)
                    self.assertFalse([word for word in node.keywords if word.arg == "shell"], path.name)
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [alias.name for alias in node.names] + [getattr(node, "module", None) or ""]
                    self.assertFalse({"socket", "urllib.request", "http.client", "ctypes", "pickle"} & set(names))

    def test_no_write_operation_is_exposed(self) -> None:
        public = [name for name in dir(self.static)
                  if not name.startswith("_") and inspect.isfunction(getattr(self.static, name))]
        prefixes = ("flash", "unlock", "bypass", "write", "push", "root", "install", "reboot")
        self.assertEqual([name for name in public if name.startswith(prefixes)], [])


class DiagnosticContractTests(_Case):
    def test_adb_commands_are_readonly_and_allowlisted(self) -> None:
        for probe, suffix in ADB_PROBES.items():
            self.assertEqual(self.static.adb_command(SERIAL, probe), ["adb", "-s", SERIAL, *suffix])
        for probe in ("shell", "reboot", "flash", "push", "model; reboot", "", None):
            with self.subTest(probe=probe):
                self.assert_rejected("forbidden_command", self.static.adb_command, SERIAL, probe)
        for serial in ("-s", "--help", "a b", "x;reboot", "", "a" * 65, "serial\n", None):
            with self.subTest(serial=serial):
                self.assert_rejected("invalid_serial", self.static.adb_command, serial, "model")

    def test_only_allowlisted_probes_are_queried(self) -> None:
        radio = _Radio()
        result = self.static.diagnose_radio(_authorization(), radio, clock=self.clock)
        self.assertEqual(set(result), set(DIAGNOSTIC_FIELDS))
        self.assertEqual(sorted(radio.calls), sorted((SERIAL, probe) for probe in ADB_PROBES))
        self.assertEqual(result["properties"], _properties())
        self.assertEqual((result["serial"], result["observed_at"], result["missing"]), (SERIAL, START, []))
        self.assertIs(result["read_only"], True)
        self.assertIs(result["certain"], False)
        self.assertEqual(result["uncertainty"], ["self_reported_properties"])

    def test_missing_and_hostile_answers_are_declared(self) -> None:
        answers = {
            **_properties(), "model": "  Example\x00 Radio\x1b " + "x" * 500 + "\n", "sdk": "",
            "abi": OSError("desconectado"), "device": 7,
        }
        result = self.static.diagnose_radio(_authorization(), _Radio(answers), clock=self.clock)
        self.assertEqual(sorted(result["missing"]), ["abi", "device", "sdk"])
        self.assertFalse(set(result["missing"]) & set(result["properties"]))
        self.assertIn("probe_unavailable", result["uncertainty"])
        model = result["properties"]["model"]
        self.assertTrue(model.startswith("Example Radio"))
        self.assertLessEqual(len(model), 128)
        self.assertTrue(model.isprintable())

    def test_total_transport_failure(self) -> None:
        radio = _Radio(error=OSError("detalle-no-confiable"))
        error = self.assert_rejected("transport_failed", self.static.diagnose_radio, _authorization(), radio,
                                     clock=self.clock)
        self.assertNotIn("detalle-no-confiable", str(error))

    def test_unauthorized_requests_never_touch_the_device(self) -> None:
        incomplete = _authorization()
        del incomplete["adb_authorized"]
        cases: list[tuple[str, Any]] = [
            ("invalid_authorization", None),
            ("invalid_authorization", incomplete),
            ("invalid_authorization", _authorization(command="reboot")),
            ("invalid_serial", _authorization(serial="-d")),
            ("approval_required", _authorization(approved_by="  ")),
            ("device_not_authorized", _authorization(ownership="third_party")),
            ("device_not_authorized", _authorization(adb_authorized=False)),
            ("device_not_authorized", _authorization(adb_authorized="yes")),
            ("authorization_expired", _authorization(expires_at=START - 1)),
        ]
        for reason, authorization in cases:
            with self.subTest(reason=reason):
                radio = _Radio()
                self.assert_rejected(reason, self.static.diagnose_radio, authorization, radio, clock=self.clock)
                self.assertEqual(radio.calls, [])


class RecommendationContractTests(_Case):
    def statuses(self, diagnostic: dict[str, Any], candidate: dict[str, Any]) -> dict[str, str]:
        matrix = self.static.compatibility_matrix(diagnostic, candidate)
        self.assertEqual(set(matrix), set(MATRIX_FIELDS))
        self.assertTrue(all(set(row) == set(ROW_FIELDS) for row in matrix["rows"]))
        self.assertEqual(tuple(row["requirement"] for row in matrix["rows"]), MATRIX_REQUIREMENTS)
        result = {row["requirement"]: row["status"] for row in matrix["rows"]}
        self.assertIs(matrix["compatible"], set(result.values()) == {"match"})
        self.assertEqual("compatibility_unknown" in matrix["uncertainty"], "unknown" in result.values())
        return result

    def test_full_match(self) -> None:
        self.assertEqual(set(self.statuses(_diagnostic(), _candidate()).values()), {"match"})

    def test_mismatches_and_unknowns(self) -> None:
        cases = (
            ("model", {"models": ["Otra radio"]}, "mismatch"),
            ("model", {"models": ["*"]}, "mismatch"),
            ("device", {"devices": []}, "unknown"),
            ("abi", {"abis": ["arm64-v8a"]}, "mismatch"),
            ("build_fingerprint", {"base_fingerprints": []}, "unknown"),
            ("source", {"source": "community"}, "mismatch"),
            ("source", {"source": "unknown"}, "unknown"),
            ("source", {"evidence_reference": None}, "unknown"),
            ("integrity", {"image_sha256": OTHER_SHA}, "mismatch"),
            ("integrity", {"published_sha256": None}, "unknown"),
            ("integrity", {"published_sha256": "abc", "image_sha256": "abc"}, "unknown"),
        )
        for requirement, changes, status in cases:
            with self.subTest(requirement=requirement, changes=changes):
                self.assertEqual(self.statuses(_diagnostic(), _candidate(**changes))[requirement], status)
        properties = _properties()
        del properties["model"]
        partial = _diagnostic(properties=properties, missing=["model"])
        self.assertEqual(self.statuses(partial, _candidate())["model"], "unknown")

    def test_malformed_inputs(self) -> None:
        for diagnostic in (None, {}, _diagnostic(read_only=False), _diagnostic(properties=[])):
            self.assert_rejected("invalid_diagnostic", self.static.compatibility_matrix, diagnostic, _candidate())
        for candidate in (None, {}, _candidate(compatible=True), _candidate(models="Example Radio 7"),
                          _candidate(source="forum")):
            self.assert_rejected("invalid_candidate", self.static.compatibility_matrix, _diagnostic(), candidate)

    def test_safe_alternatives_are_always_offered(self) -> None:
        full = self.static.recommend(_diagnostic(), _candidate())
        self.assertEqual(tuple(item["alternative"] for item in full), ALTERNATIVES)
        self.assertTrue(all(set(item) == set(ALTERNATIVE_FIELDS) for item in full))
        self.assertTrue(all(item["requires_confirmation"] is True for item in full))
        self.assertEqual([item["modifies_system"] for item in full], [True, False, False])
        self.assertEqual(tuple(full[0]["preconditions"]), OFFICIAL_PRECONDITIONS)
        for candidate in (None, _candidate(source="community"), _candidate(models=[]), {"source": "official_vendor"}):
            with self.subTest(candidate=candidate):
                names = [item["alternative"] for item in self.static.recommend(_diagnostic(), candidate)]
                self.assertEqual(names, ["launcher", "own_app"])


class DecisionContractTests(_Case):
    def test_complete_official_update_is_only_manually_eligible(self) -> None:
        for action in ("official_update", "flash_image"):
            with self.subTest(action=action):
                decision = self.evaluate(request=_request(action=action))
                self.assertEqual((decision["decision"], decision["action"], decision["reasons"]),
                                 ("eligible_manual", action, []))

    def test_flash_is_blocked_unless_every_condition_holds(self) -> None:
        cases: list[tuple[str, str, Any]] = [
            ("incompatible_firmware", "candidate", value)
            for value in (None, {"compatible": True}, _candidate(source="community"),
                          _candidate(image_sha256=OTHER_SHA), _candidate(models=[]))
        ]
        cases += [
            ("missing_recovery_plan", "recovery_plan", value)
            for value in (None, {}, _recovery(tested=False), _recovery(tested="yes"), _recovery(restore_steps=[]),
                          _recovery(restore_steps=[" "]), _recovery(backup_sha256="abc"),
                          _recovery(restore_image_sha256=None))
        ]
        cases += [
            ("missing_authorization", "approval", value)
            for value in (None, {}, _approval(confirmed=False), _approval(confirmed=1), _approval(approved_by=""),
                          _approval(serial="OTRA-RADIO"), _approval(image_sha256=OTHER_SHA),
                          _approval(expires_at=START - 1))
        ]
        for reason, argument, value in cases:
            with self.subTest(reason=reason, value=value):
                decision = self.evaluate(**{argument: value})
                self.assertEqual(decision["decision"], "blocked")
                self.assertIn(reason, decision["reasons"])
                if argument != "candidate":
                    self.assertEqual(decision["reasons"], [reason])

    def test_all_missing_conditions_are_listed_in_order(self) -> None:
        decision = self.evaluate(candidate=None, recovery_plan=None, approval=None)
        self.assertEqual(decision["reasons"],
                         ["incompatible_firmware", "missing_recovery_plan", "missing_authorization"])
        self.assertEqual(decision["alternatives"], ["launcher", "own_app"])
        for diagnostic in (None, {}, _diagnostic(read_only=False)):
            with self.subTest(diagnostic=diagnostic):
                blocked = self.evaluate(diagnostic=diagnostic)
                self.assertEqual(blocked["decision"], "blocked")
                self.assertIn("missing_diagnostic", blocked["reasons"])
                self.assertEqual(blocked["alternatives"], ["launcher", "own_app"])

    def test_forbidden_modifications_are_always_rejected(self) -> None:
        requests = [_request(targets=[target]) for target in FORBIDDEN_TARGETS]
        requests += [_request(targets=["system_image", target]) for target in FORBIDDEN_TARGETS]
        requests += [_request(action="install_own_app", targets=["can_bus"])]
        requests += [_request(action=action) for action in FORBIDDEN_ACTIONS]
        for request in requests:
            with self.subTest(request=request):
                decision = self.evaluate(request=request)
                self.assertEqual((decision["decision"], decision["reasons"]), ("rejected", ["unsafe_modification"]))
        bare = self.evaluate(request=_request(targets=["critical_mcu"]), diagnostic=None, candidate=None)
        self.assertEqual(bare["reasons"], ["unsafe_modification"])

    def test_unknown_and_malformed_requests_fail_closed(self) -> None:
        cases = (
            ("invalid_request", None),
            ("invalid_request", {}),
            ("invalid_request", _request(force=True)),
            ("invalid_request", _request(action=7)),
            ("invalid_request", _request(targets=[])),
            ("invalid_request", _request(targets="system_image")),
            ("invalid_request", _request(targets=[["can_bus"]])),
            ("unknown_action", _request(action="overclock")),
            ("unknown_target", _request(targets=["CAN_BUS"])),
            ("unknown_target", _request(targets=["system_image", "radio_chip"])),
            ("target_mismatch", _request(action="install_launcher")),
            ("target_mismatch", _request(targets=["system_image", "launcher"])),
        )
        for reason, request in cases:
            with self.subTest(reason=reason, request=request):
                decision = self.evaluate(request=request)
                self.assertEqual((decision["decision"], decision["reasons"]), ("rejected", [reason]))

    def test_noninvasive_alternatives(self) -> None:
        for action, targets in (("install_launcher", ["launcher"]), ("install_own_app", ["user_app"])):
            with self.subTest(action=action):
                decision = self.evaluate(request=_request(action=action, targets=targets), candidate=None,
                                         recovery_plan=None, approval=None)
                self.assertEqual((decision["decision"], decision["reasons"]), ("allowed_noninvasive", []))


class DescriptorContractTests(_Case):
    def test_manifest_is_valid_and_bounded(self) -> None:
        manifest = self.static.tool_manifest()
        schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
        self.assertTrue(_matches(manifest, schema, schema))
        self.assertEqual(manifest["id"], "analysis.static")
        self.assertIs(manifest["allows_arbitrary_shell"], False)
        self.assertEqual(manifest["network_requirements"], {"mode": "none", "hosts": []})
        self.assertEqual(set(manifest["effects"]), {"filesystem_write", "process_spawn", "device_access"})
        executables = {item["target"] for item in manifest["permissions"] if item["scope"] == "process.exec"}
        self.assertEqual(executables, {f"binary:{name}" for name in ADAPTERS})
        self.assertIn(manifest["risk_level"], ("medium", "high"))
        self.assertEqual(manifest["verification"],
                         {"method": "contract_test", "reference": "tests/test_static_analysis.py"})

    def test_registry_registration(self) -> None:
        registry = core_registry.InMemoryCapabilityRegistry()
        registered = self.static.register_tool(registry)
        self.assertEqual(registered, self.static.tool_manifest())
        self.assertEqual(registry.get("analysis.static"), registered)


if __name__ == "__main__":
    unittest.main()
