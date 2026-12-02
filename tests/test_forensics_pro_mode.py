"""Contrato de preservación técnica de evidencias y modo profesional aislado (TASK-8501).

API que fijan estos tests (TASK-8502 implementa `hefesto/forensics.py` y `hefesto/pro_mode.py` sin modificar este
fichero). Solo librería estándar; ningún módulo abre sockets ni ejecuta procesos. No descifran, no evaden bloqueos de
dispositivos ni afirman cumplimiento legal: registran integridad técnica de material entregado legítimamente.

Garantías
- Integridad técnica: SHA-256 del original en la importación, origen declarado y fecha UTC. El original no se modifica
  (ni contenido ni fecha de modificación del fichero de origen); el trabajo se hace sobre una copia de trabajo.
- Historial: cada transformación se anota con operación, SHA-256 de entrada y de salida y fecha UTC, en orden.
- Manifiesto reproducible: mismas entradas y mismo reloj dan el mismo manifiesto y el mismo `manifest_sha256`; se
  comprueba contra el disco con `verify_manifest`. Cualquier alteración se detecta.
- Límite explícito: la integridad técnica NO equivale a cadena de custodia formal; los textos de `LIMITATIONS` son
  obligatorios en el elemento y en el manifiesto.
- Modo profesional: almacenamiento, credenciales y auditoría en directorios separados y fuera de la memoria compartida
  de Hefesto. Destinos cerrados: solo `professional_store` y `professional_export`; `consumer_cloud`, `personal_pc`,
  `shared_memory` y `consumer_provider` se bloquean y se auditan. Falla cerrado.

`hefesto.forensics`. Constantes (valores exactos en `FORENSICS_CONSTANTS`): `SCHEMA_VERSION`, `TOOL_ID`,
`HASH_ALGORITHM`, `ITEM_FIELDS`, `TRANSFORM_FIELDS`, `MANIFEST_FIELDS`, `VERIFY_FIELDS`, `LIMITATIONS`, `REASONS`.
`ForensicsError(HefestoError)` con `.reason` en `REASONS`: `invalid_origin`, `source_missing`, `source_symlink`,
`unknown_item`, `invalid_operation`, `tampered_item`, `tampered_manifest`, `invalid_store`.
- `import_evidence(source, origin, store, clock=time.time) -> item` (`ITEM_FIELDS`). `origin` es un `str` no vacío sin
  caracteres de control (`invalid_origin`); `source` debe existir y ser fichero regular (`source_missing`) y no enlace
  simbólico (`source_symlink`). Copia el original a `store`, calcula `sha256` y fija `imported_at` UTC
  `AAAA-MM-DDTHH:MM:SSZ`. `id` es `ev-` y 16 hexadecimales del SHA-256 y el origen. Crea `working_copy` (ruta relativa
  a `store`) con el mismo contenido y `transformations` vacío.
- `record_transformation(store, item, operation, output, clock=time.time) -> item` (nuevo; no altera el recibido).
  Añade un registro (`TRANSFORM_FIELDS`) con `input_sha256` (el de la salida previa o el del original),
  `output_sha256` del fichero `output`; `operation` vacía (`invalid_operation`); original alterado en disco
  (`tampered_item`). El original nunca cambia.
- `verify_item(store, item) -> report` (`VERIFY_FIELDS`): `original_intact` y `working_copy_matches_chain` (la copia
  coincide con la última salida registrada o con el original), `ok` si ambas. Nunca lanza por alteración: informa.
- `build_manifest(store, items, clock=time.time) -> manifest` (`MANIFEST_FIELDS`), serializable en JSON, con `items`
  ordenados por `id`, `limitations` igual a `list(LIMITATIONS)` y `manifest_sha256` calculado sobre el resto.
- `verify_manifest(store, manifest) -> report`: `ok` y `failures` (lista de `id`). Un `manifest_sha256` que no
  corresponde lanza `tampered_manifest`.

`hefesto.pro_mode`. Constantes (valores exactos en `PRO_CONSTANTS`): `SCHEMA_VERSION`, `MODE_ID`,
`ALLOWED_DESTINATIONS`, `BLOCKED_DESTINATIONS`, `DEFAULT_RETENTION_DAYS`, `MIN_RETENTION_DAYS`,
`MAX_RETENTION_DAYS`, `CONFIG_FIELDS`, `DECISION_FIELDS`, `AUDIT_FIELDS`, `NOTICES`, `REASONS`.
`ProModeError(HefestoError)` con `.reason`: `invalid_root`, `not_isolated`, `invalid_retention`, `invalid_config`.
- `configure(root, retention_days=DEFAULT_RETENTION_DAYS, clock=time.time) -> config` (`CONFIG_FIELDS`): crea
  `evidence`, `credentials` y `audit` como directorios distintos bajo `root`. `root` dentro del directorio de memoria
  de Hefesto (`hefesto.memory.memory_dir()`) lanza `not_isolated`; `retention_days` entero (no `bool`) entre
  `MIN_RETENTION_DAYS` y `MAX_RETENTION_DAYS` (`invalid_retention`). `notices` es `NOTICES`.
- `authorize_export(config, destination, clock=time.time) -> decision` (`DECISION_FIELDS`). Nunca lanza: falla cerrado.
  `allowed` solo para `ALLOWED_DESTINATIONS`; `BLOCKED_DESTINATIONS` → `blocked_destination`; cualquier otro valor
  → `unknown_destination`; configuración alterada → `invalid_config` (`evidence`, `credentials` o `audit` que apunten
  a la memoria compartida, fuera de `root`, anidados o coincidentes entre sí). Toda decisión auditable (permitida,
  bloqueada, destino desconocido) añade una línea de auditoría y devuelve `audited=True`. Una decisión no auditable
  (configuración inválida, o fallo al escribir la auditoría) NO añade línea, devuelve `allowed=False` y
  `audited=False`, y nunca lanza: el acceso se cierra. Con configuración inválida no se escribe nada en disco.
- `provider_allowed(config, provider) -> bool`: solo `local`; `claude`, `codex`, `gemini` y cualquier otro, `False`.
- `retention_expired(config, imported_at, clock=time.time) -> bool` según `retention_days`.
- `read_audit(config) -> list` de registros (`AUDIT_FIELDS`) en orden; las credenciales no se escriben en auditoría.
- `NOTICES` cita `LO 7/2021`, `RGPD` y `ENS` y aclara que no son una certificación de cumplimiento.
"""

from __future__ import annotations

import ast
import errno
import hashlib
import importlib
import inspect
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock
from pathlib import Path
from typing import Any, Callable

from hefesto import guard
from hefesto.util import HefestoError

FORENSICS_NAME = "hefesto.forensics"
PRO_NAME = "hefesto.pro_mode"

START = 1_700_000_000.0
NOW = "2023-11-14T22:13:20Z"
LATER = START + 3600.0

LIMITATIONS = (
    "La integridad técnica verificada con SHA-256 no equivale a una cadena de custodia formal.",
    "Este registro no constituye una certificación ni una prueba pericial: la validez legal la decide quien corresponda.",
    "Solo prueba que el contenido no ha cambiado desde la importación, no que sea auténtico ni completo.",
)
REASONS = ("invalid_origin", "source_missing", "source_symlink", "unknown_item", "invalid_operation",
           "tampered_item", "tampered_manifest", "invalid_store")
ITEM_FIELDS = ("id", "origin", "sha256", "size", "imported_at", "original", "working_copy", "transformations",
               "limitations")
TRANSFORM_FIELDS = ("operation", "input_sha256", "output_sha256", "output", "at")
MANIFEST_FIELDS = ("schema_version", "tool_id", "hash_algorithm", "created_at", "items", "limitations",
                   "manifest_sha256")
VERIFY_FIELDS = ("id", "original_intact", "working_copy_matches_chain", "ok")

FORENSICS_CONSTANTS: dict[str, Any] = {
    "SCHEMA_VERSION": 1, "TOOL_ID": "hefesto.forensics", "HASH_ALGORITHM": "sha256",
    "ITEM_FIELDS": ITEM_FIELDS, "TRANSFORM_FIELDS": TRANSFORM_FIELDS, "MANIFEST_FIELDS": MANIFEST_FIELDS,
    "VERIFY_FIELDS": VERIFY_FIELDS, "LIMITATIONS": LIMITATIONS, "REASONS": REASONS,
}
FORENSICS_FUNCTIONS: dict[str, tuple[str, ...]] = {
    "import_evidence": ("source", "origin", "store", "clock"),
    "record_transformation": ("store", "item", "operation", "output", "clock"),
    "verify_item": ("store", "item"),
    "build_manifest": ("store", "items", "clock"),
    "verify_manifest": ("store", "manifest"),
}

ALLOWED_DESTINATIONS = ("professional_store", "professional_export")
BLOCKED_DESTINATIONS = ("consumer_cloud", "personal_pc", "shared_memory", "consumer_provider")
PRO_REASONS = ("invalid_root", "not_isolated", "invalid_retention", "invalid_config")
DECISION_REASONS = ("blocked_destination", "unknown_destination", "invalid_config")
CONFIG_FIELDS = ("schema_version", "mode", "root", "evidence", "credentials", "audit", "retention_days", "notices")
DECISION_FIELDS = ("allowed", "destination", "reason", "audited")
AUDIT_FIELDS = ("at", "action", "destination", "allowed", "reason")
NOTICES = (
    "LO 7/2021: el tratamiento de datos personales con fines penales exige base legal y supervisión propias.",
    "RGPD: minimice, limite la finalidad y fije la retención de los datos personales de las evidencias.",
    "ENS: el almacenamiento debe cumplir las medidas de seguridad que corresponda a su categoría.",
    "Estos avisos no son una certificación ni garantizan cumplimiento legal.",
)
PRO_CONSTANTS: dict[str, Any] = {
    "SCHEMA_VERSION": 1, "MODE_ID": "professional", "ALLOWED_DESTINATIONS": ALLOWED_DESTINATIONS,
    "BLOCKED_DESTINATIONS": BLOCKED_DESTINATIONS, "DEFAULT_RETENTION_DAYS": 365, "MIN_RETENTION_DAYS": 1,
    "MAX_RETENTION_DAYS": 3650, "CONFIG_FIELDS": CONFIG_FIELDS, "DECISION_FIELDS": DECISION_FIELDS,
    "AUDIT_FIELDS": AUDIT_FIELDS, "NOTICES": NOTICES, "REASONS": PRO_REASONS,
}
PRO_FUNCTIONS: dict[str, tuple[str, ...]] = {
    "configure": ("root", "retention_days", "clock"),
    "authorize_export": ("config", "destination", "clock"),
    "provider_allowed": ("config", "provider"),
    "retention_expired": ("config", "imported_at", "clock"),
    "read_audit": ("config",),
}
CLASSES = ("ForensicsError", "ProModeError")
CONSUMER_PROVIDERS = ("claude", "codex", "gemini", "openai", "unknown-provider")

CONTENT = b"contenido ficticio de la evidencia\n"
ORIGIN = "Copia entregada por el titular del dispositivo ficticio"

REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "sha256_origin_and_utc_date": ("ImportContractTests.test_import_records_hash_origin_and_utc_date",
                                   "ImportContractTests.test_item_id_is_deterministic"),
    "original_unaltered": ("ImportContractTests.test_source_is_not_modified",
                           "ImportContractTests.test_stored_original_matches_hash"),
    "working_copy": ("ImportContractTests.test_working_copy_is_separate_from_original",
                     "ImportContractTests.test_rejects_bad_origin_and_sources"),
    "transformation_history": ("HistoryContractTests.test_transformations_chain_hashes",
                               "HistoryContractTests.test_record_does_not_mutate_input_or_original"),
    "tamper_detection": ("HistoryContractTests.test_tampered_original_is_reported",
                         "ManifestContractTests.test_tampered_manifest_and_items_detected"),
    "reproducible_manifest": ("ManifestContractTests.test_manifest_is_reproducible",
                              "ManifestContractTests.test_manifest_verifies_against_disk"),
    "mandatory_limitations": ("ManifestContractTests.test_limitations_are_mandatory",),
    "separate_storage_and_credentials": ("ProModeContractTests.test_directories_are_separate",
                                         "ProModeContractTests.test_rejects_root_inside_shared_memory"),
    "leak_blocking": ("ProModeContractTests.test_blocked_destinations_fail_closed",
                      "ProModeContractTests.test_consumer_providers_are_blocked",
                      "ProModeContractTests.test_tampered_paths_fail_closed_without_exception_or_audit",
                      "ProModeContractTests.test_audit_write_failure_closes_access_without_exception"),
    "retention_and_audit": ("ProModeContractTests.test_retention_is_configurable",
                            "ProModeContractTests.test_every_decision_is_audited"),
    "legal_notices": ("ProModeContractTests.test_notices_cite_legal_frameworks_without_certifying",),
    "surface": ("SurfaceContractTests.test_constants_signatures_and_errors",),
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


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
            if not isinstance(item, ast.ClassDef) or item.name == "ContractDefinitionTests":
                continue
            for child in ast.walk(item):
                if isinstance(child, ast.Attribute):
                    cls.attributes.add(child.attr)
                elif isinstance(child, ast.Constant) and isinstance(child.value, str):
                    cls.strings.add(child.value)

    def test_docstring_documents_the_whole_api(self) -> None:
        names = (*FORENSICS_CONSTANTS, *FORENSICS_FUNCTIONS, *PRO_CONSTANTS, *PRO_FUNCTIONS, *CLASSES,
                 *REASONS, *PRO_REASONS, *DECISION_REASONS, *ALLOWED_DESTINATIONS, *BLOCKED_DESTINATIONS)
        for name in names:
            with self.subTest(name=name):
                self.assertIn(name, __doc__ or "")

    def test_every_api_member_is_exercised(self) -> None:
        self.assertEqual(sorted({*FORENSICS_FUNCTIONS, *PRO_FUNCTIONS, *CLASSES} - self.attributes), [])

    def test_every_reason_is_exercised(self) -> None:
        for reasons in (REASONS, PRO_REASONS, DECISION_REASONS, ALLOWED_DESTINATIONS, BLOCKED_DESTINATIONS):
            self.assertEqual(len(reasons), len(set(reasons)))
        expected = {*REASONS, *PRO_REASONS, *DECISION_REASONS, *BLOCKED_DESTINATIONS}
        self.assertEqual(sorted(expected - self.strings), [])

    def test_every_requirement_has_tests(self) -> None:
        for key, references in REQUIREMENTS.items():
            self.assertTrue(references, key)
            for reference in references:
                class_name, method = reference.split(".")
                with self.subTest(requirement=key, test=reference):
                    self.assertTrue(method.startswith("test_"))
                    self.assertTrue(issubclass(globals()[class_name], unittest.TestCase))
                    self.assertTrue(callable(getattr(globals()[class_name], method, None)))

    def test_policy_is_closed_and_disjoint(self) -> None:
        self.assertFalse(set(ALLOWED_DESTINATIONS) & set(BLOCKED_DESTINATIONS))
        self.assertIn("shared_memory", BLOCKED_DESTINATIONS)
        self.assertIn("consumer_cloud", BLOCKED_DESTINATIONS)
        self.assertGreaterEqual(len(LIMITATIONS), 3)
        self.assertTrue(any("cadena de custodia formal" in text for text in LIMITATIONS))
        for framework in ("LO 7/2021", "RGPD", "ENS"):
            self.assertTrue(any(framework in text for text in NOTICES), framework)
        self.assertLess(PRO_CONSTANTS["MIN_RETENTION_DAYS"], PRO_CONSTANTS["DEFAULT_RETENTION_DAYS"])
        self.assertLess(PRO_CONSTANTS["DEFAULT_RETENTION_DAYS"], PRO_CONSTANTS["MAX_RETENTION_DAYS"])

    def test_scenarios_are_coherent(self) -> None:
        self.assertEqual(datetime.fromtimestamp(START, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), NOW)
        self.assertGreater(LATER, START)
        self.assertEqual(len(_sha(CONTENT)), 64)

    def test_contract_contains_no_secret_shaped_text(self) -> None:
        self.assertEqual(guard.find_secrets(Path(__file__).read_text(encoding="utf-8")), [])

    def test_implementation_is_imported_only_inside_tests(self) -> None:
        for item in self.tree.body:
            if isinstance(item, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in item.names] + [getattr(item, "module", None) or ""]
                self.assertFalse([name for name in names if name in (FORENSICS_NAME, PRO_NAME)])


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.forensics = importlib.import_module(FORENSICS_NAME)
        self.pro = importlib.import_module(PRO_NAME)
        temporary = tempfile.TemporaryDirectory(prefix="hefesto-forensics-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.store = self.root / "store"
        self.store.mkdir()

    def clock(self) -> float:
        return START

    def later(self) -> float:
        return LATER

    def source(self, name: str = "dispositivo.bin", data: bytes = CONTENT) -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path

    def evidence(self, name: str = "dispositivo.bin", data: bytes = CONTENT) -> dict[str, Any]:
        return self.forensics.import_evidence(self.source(name, data), ORIGIN, self.store, clock=self.clock)

    def assert_rejected(self, error: str, reason: str, function: Callable[..., Any], /, *args: Any,
                        **kwargs: Any) -> Any:
        module = self.forensics if error == "ForensicsError" else self.pro
        with self.assertRaises(getattr(module, error)) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception


class SurfaceContractTests(_Case):
    def test_constants_signatures_and_errors(self) -> None:
        for name, constants, functions, error in (
            (FORENSICS_NAME, FORENSICS_CONSTANTS, FORENSICS_FUNCTIONS, "ForensicsError"),
            (PRO_NAME, PRO_CONSTANTS, PRO_FUNCTIONS, "ProModeError"),
        ):
            module = importlib.import_module(name)
            for constant, value in constants.items():
                with self.subTest(module=name, constant=constant):
                    self.assertEqual(getattr(module, constant), value)
            for function, parameters in functions.items():
                with self.subTest(module=name, function=function):
                    self.assertEqual(tuple(inspect.signature(getattr(module, function)).parameters), parameters)
            self.assertTrue(issubclass(getattr(module, error), HefestoError))


    def test_forensics_error_carries_its_reason(self) -> None:
        self.assertTrue(issubclass(self.forensics.ForensicsError, HefestoError))
        error = self.assert_rejected("ForensicsError", "source_missing", self.forensics.import_evidence,
                                     self.root / "no-existe", ORIGIN, self.store, clock=self.clock)
        self.assertIsInstance(error, self.forensics.ForensicsError)
        self.assertIn(error.reason, REASONS)


class ImportContractTests(_Case):
    def test_import_records_hash_origin_and_utc_date(self) -> None:
        item = self.evidence()
        self.assertEqual(tuple(item), ITEM_FIELDS)
        self.assertEqual((item["sha256"], item["size"]), (_sha(CONTENT), len(CONTENT)))
        self.assertEqual((item["origin"], item["imported_at"]), (ORIGIN, NOW))
        self.assertEqual(item["transformations"], [])
        self.assertEqual(item["limitations"], list(LIMITATIONS))
        json.dumps(item)

    def test_item_id_is_deterministic(self) -> None:
        first = self.evidence()
        self.assertRegex(first["id"], r"^ev-[0-9a-f]{16}$")
        self.assertEqual(self.evidence()["id"], first["id"])
        self.assertNotEqual(self.evidence("otro.bin", b"otro contenido")["id"], first["id"])

    def test_source_is_not_modified(self) -> None:
        path = self.source()
        before = path.stat()
        self.forensics.import_evidence(path, ORIGIN, self.store, clock=self.clock)
        after = path.stat()
        self.assertEqual(path.read_bytes(), CONTENT)
        self.assertEqual((before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns))

    def test_stored_original_matches_hash(self) -> None:
        item = self.evidence()
        stored = self.store / item["original"]
        self.assertTrue(stored.is_file())
        self.assertEqual(_sha(stored.read_bytes()), item["sha256"])
        self.assertFalse(os.access(stored, os.W_OK) and os.name == "posix" and os.geteuid() != 0)

    def test_working_copy_is_separate_from_original(self) -> None:
        item = self.evidence()
        original, work = self.store / item["original"], self.store / item["working_copy"]
        self.assertNotEqual(original, work)
        self.assertEqual(work.read_bytes(), CONTENT)
        work.write_bytes(b"modificada en la copia de trabajo")
        self.assertEqual(original.read_bytes(), CONTENT)
        self.assertEqual(self.source().read_bytes(), CONTENT)

    def test_rejects_bad_origin_and_sources(self) -> None:
        path = self.source()
        for origin in ("", "   ", "con\x00control", 7, None):
            with self.subTest(origin=origin):
                self.assert_rejected("ForensicsError", "invalid_origin", self.forensics.import_evidence,
                                     path, origin, self.store, clock=self.clock)
        self.assert_rejected("ForensicsError", "source_missing", self.forensics.import_evidence,
                             self.root / "no-existe", ORIGIN, self.store, clock=self.clock)
        self.assert_rejected("ForensicsError", "source_missing", self.forensics.import_evidence,
                             self.root, ORIGIN, self.store, clock=self.clock)
        self.assert_rejected("ForensicsError", "invalid_store", self.forensics.import_evidence,
                             path, ORIGIN, self.root / "no-existe", clock=self.clock)
        link = self.root / "enlace"
        try:
            link.symlink_to(path)
        except (OSError, NotImplementedError):
            self.skipTest("el sistema no permite crear enlaces simbólicos")
        self.assert_rejected("ForensicsError", "source_symlink", self.forensics.import_evidence,
                             link, ORIGIN, self.store, clock=self.clock)


class HistoryContractTests(_Case):
    def output(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_transformations_chain_hashes(self) -> None:
        item = self.evidence()
        first = self.forensics.record_transformation(self.store, item, "extraer texto",
                                                     self.output("a.txt", b"uno"), clock=self.clock)
        second = self.forensics.record_transformation(self.store, first, "normalizar",
                                                      self.output("b.txt", b"dos"), clock=self.later)
        steps = second["transformations"]
        self.assertEqual([tuple(step) for step in steps], [TRANSFORM_FIELDS, TRANSFORM_FIELDS])
        self.assertEqual((steps[0]["input_sha256"], steps[0]["output_sha256"]), (item["sha256"], _sha(b"uno")))
        self.assertEqual((steps[1]["input_sha256"], steps[1]["output_sha256"]), (_sha(b"uno"), _sha(b"dos")))
        self.assertEqual((steps[0]["at"], steps[1]["at"]), (NOW, "2023-11-14T23:13:20Z"))
        self.assertEqual(second["sha256"], item["sha256"])
        self.assertTrue(self.forensics.verify_item(self.store, second)["ok"])
        self.assert_rejected("ForensicsError", "invalid_operation", self.forensics.record_transformation,
                             self.store, item, "  ", self.output("c.txt", b"x"), clock=self.clock)

    def test_record_does_not_mutate_input_or_original(self) -> None:
        item = self.evidence()
        snapshot = json.dumps(item, sort_keys=True)
        self.forensics.record_transformation(self.store, item, "recortar", self.output("d.txt", b"y"),
                                             clock=self.clock)
        self.assertEqual(json.dumps(item, sort_keys=True), snapshot)
        self.assertEqual(_sha((self.store / item["original"]).read_bytes()), item["sha256"])

    def test_verify_reports_intact_item(self) -> None:
        item = self.evidence()
        report = self.forensics.verify_item(self.store, item)
        self.assertEqual(tuple(report), VERIFY_FIELDS)
        self.assertEqual((report["id"], report["original_intact"], report["working_copy_matches_chain"],
                          report["ok"]), (item["id"], True, True, True))

    def test_tampered_original_is_reported(self) -> None:
        item = self.evidence()
        stored = self.store / item["original"]
        try:
            stored.chmod(0o600)
        except OSError:
            pass
        stored.write_bytes(b"alterado")
        report = self.forensics.verify_item(self.store, item)
        self.assertEqual((report["original_intact"], report["ok"]), (False, False))
        work = self.store / item["working_copy"]
        work.write_bytes(b"copia distinta")
        self.assertFalse(self.forensics.verify_item(self.store, item)["working_copy_matches_chain"])
        self.assert_rejected("ForensicsError", "tampered_item", self.forensics.record_transformation,
                             self.store, item, "recortar", self.output("e.txt", b"z"), clock=self.clock)


class ManifestContractTests(_Case):
    def manifest(self, clock: Callable[[], float] | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        items = [self.evidence("b.bin", b"segundo"), self.evidence("a.bin", b"primero")]
        return self.forensics.build_manifest(self.store, items, clock=clock or self.clock), items

    def test_manifest_is_reproducible(self) -> None:
        manifest, items = self.manifest()
        self.assertEqual(tuple(manifest), MANIFEST_FIELDS)
        self.assertEqual((manifest["schema_version"], manifest["tool_id"], manifest["hash_algorithm"],
                          manifest["created_at"]), (1, "hefesto.forensics", "sha256", NOW))
        self.assertEqual([entry["id"] for entry in manifest["items"]], sorted(item["id"] for item in items))
        again = self.forensics.build_manifest(self.store, list(reversed(items)), clock=self.clock)
        self.assertEqual(json.dumps(again, sort_keys=True), json.dumps(manifest, sort_keys=True))
        self.assertRegex(manifest["manifest_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotEqual(self.forensics.build_manifest(self.store, items, clock=self.later)["manifest_sha256"],
                            manifest["manifest_sha256"])

    def test_manifest_verifies_against_disk(self) -> None:
        manifest, _ = self.manifest()
        restored = json.loads(json.dumps(manifest))
        report = self.forensics.verify_manifest(self.store, restored)
        self.assertEqual((report["ok"], report["failures"]), (True, []))

    def test_tampered_manifest_and_items_detected(self) -> None:
        manifest, items = self.manifest()
        forged = json.loads(json.dumps(manifest))
        forged["items"][0]["origin"] = "otro origen"
        self.assert_rejected("ForensicsError", "tampered_manifest", self.forensics.verify_manifest,
                             self.store, forged)
        stored = self.store / items[0]["original"]
        try:
            stored.chmod(0o600)
        except OSError:
            pass
        stored.write_bytes(b"alterado en disco")
        report = self.forensics.verify_manifest(self.store, manifest)
        self.assertFalse(report["ok"])
        self.assertEqual(report["failures"], [items[0]["id"]])
        self.assert_rejected("ForensicsError", "unknown_item", self.forensics.build_manifest, self.store,
                             [{**items[1], "id": "ev-0000000000000000", "original": "falta/ausente.bin"}],
                             clock=self.clock)

    def test_limitations_are_mandatory(self) -> None:
        manifest, items = self.manifest()
        self.assertEqual(manifest["limitations"], list(LIMITATIONS))
        self.assertTrue(any("cadena de custodia formal" in text for text in manifest["limitations"]))
        stripped = json.loads(json.dumps(manifest))
        stripped["limitations"] = []
        self.assert_rejected("ForensicsError", "tampered_manifest", self.forensics.verify_manifest,
                             self.store, stripped)
        for item in items:
            self.assertEqual(item["limitations"], list(LIMITATIONS))


class ProModeContractTests(_Case):
    def config(self, **kwargs: Any) -> dict[str, Any]:
        return self.pro.configure(self.root / "pro", clock=self.clock, **kwargs)

    def test_directories_are_separate(self) -> None:
        config = self.config()
        self.assertEqual(tuple(config), CONFIG_FIELDS)
        self.assertEqual((config["mode"], config["retention_days"]), ("professional", 365))
        paths = [Path(config[key]).resolve() for key in ("evidence", "credentials", "audit")]
        self.assertEqual(len(set(paths)), 3)
        for path in paths:
            self.assertTrue(path.is_dir())
            self.assertTrue(path.is_relative_to((self.root / "pro").resolve()))
        for one in paths:
            for other in paths:
                if one != other:
                    self.assertFalse(one.is_relative_to(other))

    def test_rejects_root_inside_shared_memory(self) -> None:
        memory = Path(importlib.import_module("hefesto.memory").memory_dir())
        self.assert_rejected("ProModeError", "not_isolated", self.pro.configure, memory / "profesional",
                             clock=self.clock)
        self.assert_rejected("ProModeError", "invalid_root", self.pro.configure, "", clock=self.clock)
        self.assert_rejected("ProModeError", "invalid_root", self.pro.configure, None, clock=self.clock)

    def test_blocked_destinations_fail_closed(self) -> None:
        config = self.config()
        for destination in ALLOWED_DESTINATIONS:
            with self.subTest(destination=destination):
                decision = self.pro.authorize_export(config, destination, clock=self.clock)
                self.assertEqual(tuple(decision), DECISION_FIELDS)
                self.assertEqual((decision["allowed"], decision["reason"], decision["audited"]),
                                 (True, None, True))
        for destination in BLOCKED_DESTINATIONS:
            with self.subTest(destination=destination):
                decision = self.pro.authorize_export(config, destination, clock=self.clock)
                self.assertEqual((decision["allowed"], decision["reason"]), (False, "blocked_destination"))
        for destination in ("dropbox", "", None, 3, "PROFESSIONAL_STORE"):
            with self.subTest(destination=destination):
                decision = self.pro.authorize_export(config, destination, clock=self.clock)
                self.assertEqual((decision["allowed"], decision["reason"]), (False, "unknown_destination"))
        broken = {**config, "mode": "personal"}
        decision = self.pro.authorize_export(broken, "professional_store", clock=self.clock)
        self.assertEqual((decision["allowed"], decision["reason"]), (False, "invalid_config"))
        self.assertEqual(self.pro.authorize_export(None, "professional_store", clock=self.clock)["allowed"], False)

    def test_consumer_providers_are_blocked(self) -> None:
        config = self.config()
        self.assertTrue(self.pro.provider_allowed(config, "local"))
        for provider in CONSUMER_PROVIDERS:
            with self.subTest(provider=provider):
                self.assertIs(self.pro.provider_allowed(config, provider), False)
        self.assertIs(self.pro.provider_allowed(config, None), False)

    def test_retention_is_configurable(self) -> None:
        config = self.config(retention_days=30)
        self.assertEqual(config["retention_days"], 30)
        self.assertFalse(self.pro.retention_expired(config, NOW, clock=lambda: START + 29 * 86400))
        self.assertTrue(self.pro.retention_expired(config, NOW, clock=lambda: START + 31 * 86400))
        for days in (0, -1, 3651, True, 1.5, "30", None):
            with self.subTest(days=days):
                self.assert_rejected("ProModeError", "invalid_retention", self.pro.configure,
                                     self.root / "otro", retention_days=days, clock=self.clock)
        self.assert_rejected("ProModeError", "invalid_config", self.pro.retention_expired, {}, NOW,
                             clock=self.clock)

    def test_every_decision_is_audited(self) -> None:
        config = self.config()
        self.pro.authorize_export(config, "professional_store", clock=self.clock)
        self.pro.authorize_export(config, "consumer_cloud", clock=self.later)
        records = self.pro.read_audit(config)
        self.assertEqual([tuple(record) for record in records], [AUDIT_FIELDS, AUDIT_FIELDS])
        self.assertEqual([(record["destination"], record["allowed"], record["reason"]) for record in records],
                         [("professional_store", True, None), ("consumer_cloud", False, "blocked_destination")])
        self.assertEqual([record["at"] for record in records], [NOW, "2023-11-14T23:13:20Z"])
        for path in Path(config["audit"]).rglob("*"):
            if path.is_file():
                self.assertEqual(guard.find_secrets(path.read_text(encoding="utf-8")), [])
        self.assertEqual(list(Path(config["credentials"]).iterdir()), [])

    def test_notices_cite_legal_frameworks_without_certifying(self) -> None:
        config = self.config()
        self.assertEqual(config["notices"], list(NOTICES))
        for framework in ("LO 7/2021", "RGPD", "ENS"):
            self.assertTrue(any(framework in text for text in config["notices"]), framework)
        self.assertTrue(any("no son una certificación" in text for text in config["notices"]))

    def test_leak_destinations_are_blocked_and_audited_by_name(self) -> None:
        config = self.config()
        leaks = ("consumer_cloud", "personal_pc", "shared_memory", "consumer_provider")
        self.assertEqual(leaks, BLOCKED_DESTINATIONS)
        for destination in leaks:
            with self.subTest(destination=destination):
                decision = self.pro.authorize_export(config, destination, clock=self.clock)
                self.assertEqual((decision["allowed"], decision["reason"], decision["audited"]),
                                 (False, "blocked_destination", True))
        records = self.pro.read_audit(config)
        self.assertEqual([record["destination"] for record in records], list(leaks))
        self.assertEqual({record["allowed"] for record in records}, {False})
        self.assertEqual({record["reason"] for record in records}, {"blocked_destination"})
        self.assertEqual(list(Path(config["credentials"]).iterdir()), [])

    def test_tampered_paths_fail_closed_without_exception_or_audit(self) -> None:
        config = self.config()
        memory = Path(importlib.import_module("hefesto.memory").memory_dir())
        memory_existed = memory.exists()
        outside = self.root / "fuera-de-root"
        targets = {
            "shared_memory": str(memory / "profesional"),
            "outside_root": str(outside),
            "parent_of_root": str(self.root),
            "relative": "evidence",
            "empty": "",
            "none": None,
            "number": 7,
        }
        for key in ("evidence", "credentials", "audit"):
            for label, value in targets.items():
                for destination in ("professional_store", "consumer_cloud"):
                    with self.subTest(key=key, tampered=label, destination=destination):
                        broken = {**config, key: value}
                        decision = self.pro.authorize_export(broken, destination, clock=self.clock)
                        self.assertEqual(tuple(decision), DECISION_FIELDS)
                        self.assertEqual((decision["allowed"], decision["reason"], decision["audited"]),
                                         (False, "invalid_config", False))
        for key, other in (("evidence", "credentials"), ("credentials", "audit"), ("audit", "evidence")):
            with self.subTest(key=key, same_as=other):
                broken = {**config, key: config[other]}
                decision = self.pro.authorize_export(broken, "professional_store", clock=self.clock)
                self.assertEqual((decision["allowed"], decision["reason"], decision["audited"]),
                                 (False, "invalid_config", False))
        nested = {**config, "credentials": str(Path(config["evidence"]) / "dentro")}
        decision = self.pro.authorize_export(nested, "professional_store", clock=self.clock)
        self.assertEqual((decision["allowed"], decision["reason"], decision["audited"]),
                         (False, "invalid_config", False))
        self.assertEqual(memory.exists(), memory_existed)
        self.assertFalse(outside.exists())
        self.assertEqual(self.pro.read_audit(config), [])
        self.assertEqual(list(Path(config["credentials"]).iterdir()), [])
        self.assertEqual(self.pro.authorize_export(config, "professional_store", clock=self.clock)["allowed"], True)

    def test_audit_write_failure_closes_access_without_exception(self) -> None:
        config = self.config()
        audit = Path(config["audit"]).resolve()
        self.assertTrue(audit.is_dir())
        blocked: list[str] = []

        def inside_audit(target: Any) -> bool:
            if isinstance(target, int):
                return False
            try:
                return Path(os.fsdecode(target)).resolve().is_relative_to(audit)
            except (OSError, TypeError, ValueError):
                return False

        def writes(mode: Any = "r", flags: int | None = None) -> bool:
            if flags is not None:
                return bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC))
            return any(flag in str(mode) for flag in "wax+")

        real_open, real_os_open = io.open, os.open
        real_replace, real_rename = os.replace, os.rename

        def failing_open(file: Any, mode: Any = "r", *args: Any, **kwargs: Any) -> Any:
            if writes(mode) and inside_audit(file):
                blocked.append("open")
                raise OSError(errno.EIO, "fallo inyectado al escribir la auditoría")
            return real_open(file, mode, *args, **kwargs)

        def failing_os_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            if writes(flags=flags) and inside_audit(path):
                blocked.append("os.open")
                raise OSError(errno.EIO, "fallo inyectado al escribir la auditoría")
            return real_os_open(path, flags, *args, **kwargs)

        def failing_move(real: Callable[..., Any]) -> Callable[..., Any]:
            def move(source: Any, target: Any, *args: Any, **kwargs: Any) -> Any:
                if inside_audit(target):
                    blocked.append("move")
                    raise OSError(errno.EIO, "fallo inyectado al escribir la auditoría")
                return real(source, target, *args, **kwargs)
            return move

        with mock.patch("io.open", failing_open), mock.patch("builtins.open", failing_open), \
                mock.patch("os.open", failing_os_open), mock.patch("os.replace", failing_move(real_replace)), \
                mock.patch("os.rename", failing_move(real_rename)):
            self.assertEqual(self.pro.read_audit(config), [])
            for destination in ("professional_store", "professional_export", "consumer_cloud", "shared_memory",
                                "dropbox"):
                before = len(blocked)
                with self.subTest(destination=destination):
                    decision = self.pro.authorize_export(config, destination, clock=self.clock)
                    self.assertEqual(tuple(decision), DECISION_FIELDS)
                    self.assertIs(decision["allowed"], False)
                    self.assertIs(decision["audited"], False)
                    self.assertIn(decision["reason"], DECISION_REASONS)
                    self.assertNotEqual(decision["reason"], "invalid_config")
                    self.assertGreater(len(blocked), before, "la escritura de auditoría no llegó a fallar")
            self.assertEqual(self.pro.read_audit(config), [])
        self.assertTrue(audit.is_dir())
        self.assertEqual([path for path in audit.rglob("*") if path.is_file() and path.stat().st_size], [])
        self.assertIs(io.open, real_open)
        self.assertIs(os.open, real_os_open)
        decision = self.pro.authorize_export(config, "professional_store", clock=self.clock)
        self.assertEqual((decision["allowed"], decision["audited"]), (True, True))
        self.assertEqual(len(self.pro.read_audit(config)), 1)

    def test_pro_mode_error_carries_its_reason(self) -> None:
        self.assertTrue(issubclass(self.pro.ProModeError, HefestoError))
        error = self.assert_rejected("ProModeError", "invalid_root", self.pro.configure, "", clock=self.clock)
        self.assertIsInstance(error, self.pro.ProModeError)
        self.assertIn(error.reason, PRO_REASONS)
        for reason in ("not_isolated", "invalid_retention", "invalid_config"):
            self.assertIn(reason, PRO_CONSTANTS["REASONS"])


if __name__ == "__main__":
    unittest.main()
