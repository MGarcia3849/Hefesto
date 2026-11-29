"""Contratos de la Fase 77: Core portable y registro declarativo de herramientas (TASK-7701).

API que fijan estos tests (TASK-7702 la implementa sin modificar este fichero). Solo librería estándar.

`hefesto/core/interfaces.py`: protocolos puros (`typing.Protocol`, `@runtime_checkable`), con los métodos, nombres de
parámetros y valores por defecto de `INTERFACES`, todo anotado. Los datos cruzan las interfaces como mapas
compatibles con JSON, para que otro lenguaje pueda reproducirlos.
- `Provider`: `describe`, `availability(model=None) -> (bool, motivo)`, `invoke(request)`.
- `Tool`: `manifest`, `run(inputs, context)`, `cancel(job_id)`.
- `CapabilityRegistry`: `register(manifest)`, `get(tool_id, version=None)`, `list_tools(platform=None)`.
- `Executor`: `submit(tool_id, version, inputs, approval_id=None) -> job_id`, `status`, `cancel`.
- `JobStore`: `create`, `get`, `update(job_id, changes)`, `list_jobs(state=None)`; estados en `JOB_STATES`.
- `ApprovalPolicy`: `evaluate(manifest, request)` (decisión en `APPROVAL_DECISIONS`), `consume`. Nunca aprueba por sí
  misma: la autoridad sigue siendo humana.
- `EvidenceStore`: `append(record) -> cabeza`, `latest(task_id)`, `verify(head=None) -> errores`.
- `NodeTransport`: `node_id`, `send(peer_id, message)`, `close`. La autenticación es de la Fase 78.

`hefesto/core/registry.py`
- `ManifestError(ValueError)` con `.reason` en `invalid_schema | forbidden_license | unrestricted_shell |
  duplicate_tool`.
- `validate_manifest(data) -> dict`: copia profunda, sin mutar la entrada; mismas reglas que
  `contracts/v0.1.0/tool_manifest.schema.json` y, además, nombres de entrada y de salida únicos. Si concurren varios
  motivos: `unrestricted_shell` (`allows_arbitrary_shell` presente y distinto de `False`, entrada de comando libre o
  permiso de ejecutar un intérprete), después `forbidden_license` (licencia de texto fuera de la lista, también en
  dependencias) y por último `invalid_schema`. Una entrada de cualquier forma produce `ManifestError`, no otra
  excepción.
- `InMemoryCapabilityRegistry()`: `register` devuelve una copia y rechaza repetir `(id, version)`; `get` sin versión
  devuelve la mayor (orden numérico); `list_tools` ordena por `(id, versión)`. Nadie puede mutar lo almacenado.

`hefesto/core/__init__.py` reexporta los protocolos, las constantes y los tres nombres del registro. Ni él, ni
`interfaces.py`, ni `registry.py` importan nada fuera de `PORTABLE_IMPORTS` y de ambos módulos (nada de sistema
operativo, rutas, procesos, Git ni CLI), ni importan `desktop_adapters`.

`hefesto/core/desktop_adapters.py` envuelve los módulos de escritorio sin cambiar sus firmas
- `DesktopProvider(cfg, provider_id, adapter=None)`: `availability` delega en `hefesto.providers.available` (a través
  del módulo); `invoke` construye un `adapters.base.Call` con las claves de `REQUEST_KEYS` (otra clave →
  `ValueError`: una petición portable no fija entorno ni privilegios) y devuelve `AdapterResult.to_dict()`.
- `DesktopEvidenceStore(project)`: usa `hefesto.evidence` (`write`, `latest_evidence`, `verify_chain`).
El resto de interfaces no tiene adaptador en esta fase.

Solo `ContractDefinitionTests` pasa antes de TASK-7702; las demás fallan porque falta `hefesto.core`.
"""

from __future__ import annotations

import ast
import copy
import importlib
import inspect
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from hefesto import evidence, guard, providers
from hefesto.adapters.base import AdapterResult

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_FILE = ROOT / "contracts" / "v0.1.0" / "tool_manifest.schema.json"
CORE_DIR = ROOT / "hefesto" / "core"

REQUIRED_FIELDS = {
    "schema_version", "id", "version", "description", "spdx_license", "platforms", "dependencies", "inputs",
    "outputs", "network_requirements", "hardware_requirements", "effects", "permissions", "resource_limits",
    "risk_level", "cancellation", "verification", "allows_arbitrary_shell",
}
SUPPORTED_KEYWORDS = {
    "$schema", "$id", "$defs", "$ref", "title", "description", "type", "const", "enum", "pattern", "minLength",
    "maxLength", "minimum", "maximum", "minItems", "maxItems", "uniqueItems", "items", "contains", "properties",
    "required", "additionalProperties", "not", "allOf", "if", "then", "else",
}
# interfaz -> método -> ((parámetro, es opcional con valor None), ...)
INTERFACES: dict[str, dict[str, tuple[tuple[str, bool], ...]]] = {
    "Provider": {"describe": (), "availability": (("model", True),), "invoke": (("request", False),)},
    "Tool": {"manifest": (), "run": (("inputs", False), ("context", False)), "cancel": (("job_id", False),)},
    "CapabilityRegistry": {
        "register": (("manifest", False),),
        "get": (("tool_id", False), ("version", True)),
        "list_tools": (("platform", True),),
    },
    "Executor": {
        "submit": (("tool_id", False), ("version", False), ("inputs", False), ("approval_id", True)),
        "status": (("job_id", False),),
        "cancel": (("job_id", False),),
    },
    "JobStore": {
        "create": (("job", False),),
        "get": (("job_id", False),),
        "update": (("job_id", False), ("changes", False)),
        "list_jobs": (("state", True),),
    },
    "ApprovalPolicy": {
        "evaluate": (("manifest", False), ("request", False)),
        "consume": (("approval_id", False), ("fingerprint", False)),
    },
    "EvidenceStore": {"append": (("record", False),), "latest": (("task_id", False),), "verify": (("head", True),)},
    "NodeTransport": {"node_id": (), "send": (("peer_id", False), ("message", False)), "close": ()},
}
PORTABLE_IMPORTS = {
    "__future__", "abc", "collections", "copy", "dataclasses", "enum", "json", "math", "re", "types", "typing",
}
PORTABLE_MODULES = {"interfaces", "registry"}
REQUEST_KEYS = ("role", "prompt", "task_id", "run_id", "model", "workdir", "project", "timeout")


def _manifest(tool_id: str = "text.stats", version: str = "1.0.0") -> dict[str, Any]:
    """Manifiesto mínimo válido: solo lectura, sin red ni procesos."""
    return {
        "schema_version": "0.1.0",
        "id": tool_id,
        "version": version,
        "description": "Cuenta líneas y palabras de un artefacto.",
        "spdx_license": "MIT",
        "platforms": ["windows", "linux", "android"],
        "dependencies": [],
        "inputs": [{"name": "document", "type": "artifact", "required": True, "description": "Texto de entrada."}],
        "outputs": [{"name": "stats", "type": "object", "required": True, "description": "Recuentos."}],
        "network_requirements": {"mode": "none", "hosts": []},
        "hardware_requirements": {"min_ram_mb": 64, "min_disk_mb": 0, "gpu": "none", "devices": []},
        "effects": ["read_only"],
        "permissions": [{"scope": "filesystem.read", "target": "workspace"}],
        "resource_limits": {
            "timeout_seconds": 30, "max_memory_mb": 128, "max_output_bytes": 65536, "max_processes": 1,
        },
        "risk_level": "low",
        "cancellation": {"mode": "cooperative", "grace_seconds": 5},
        "verification": {"method": "output_schema", "reference": "outputs"},
        "allows_arbitrary_shell": False,
    }


def _process_manifest() -> dict[str, Any]:
    """Herramienta válida que ejecuta un binario concreto."""
    data = _manifest("media.probe")
    data["platforms"] = ["windows", "linux"]
    data["dependencies"] = [
        {"name": "ffprobe", "kind": "binary", "version": "6.1.1", "spdx_license": "LGPL-2.1-or-later"},
    ]
    data["effects"] = ["process_spawn"]
    data["permissions"].append({"scope": "process.exec", "target": "binary:ffprobe"})
    data["risk_level"] = "medium"
    return data


def _network_manifest() -> dict[str, Any]:
    """Herramienta válida con red limitada a una lista de hosts."""
    data = _manifest("web.fetch")
    data["network_requirements"] = {"mode": "allowlist", "hosts": ["example.com"]}
    data["effects"] = ["network_egress"]
    data["permissions"] = [{"scope": "network.connect", "target": "example.com"}]
    data["risk_level"] = "medium"
    return data


def _changed(base: Callable[[], dict[str, Any]], path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    data = base()
    target: Any = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return data


def _invalid_vectors() -> list[tuple[str, str, Any]]:
    """`(nombre, motivo esperado, manifiesto)`: el esquema y el registro deben rechazar todos."""
    vectors: list[tuple[str, str, Any]] = []

    def add(name: str, reason: str, path: tuple[Any, ...], value: Any,
            base: Callable[[], dict[str, Any]] = _manifest) -> None:
        vectors.append((name, reason, _changed(base, path, value)))

    shell, bad_license, schema = "unrestricted_shell", "forbidden_license", "invalid_schema"
    for value in (True, "false", 0, None):
        add(f"arbitrary_shell={value!r}", shell, ("allows_arbitrary_shell",), value)
    for name in ("args", "argv", "cmd", "code", "command", "command_line", "exec", "script", "shell",
                 "shell_command"):
        add(f"input {name}", shell, ("inputs", 0, "name"), name)
    for binary in ("sh", "bash", "zsh", "cmd", "cmd.exe", "powershell.exe", "pwsh", "busybox", "env", "sudo", "wsl",
                   "python", "python3.12", "node", "ruby", "perl"):
        add(f"exec {binary}", shell, ("permissions", 1, "target"), f"binary:{binary}", _process_manifest)

    for license_id in ("NONE", "NOASSERTION", "AGPL-3.0", "AGPL-3.0-only", "AGPL-3.0-or-later", "agpl-3.0",
                       "MIT OR AGPL-3.0-only", "GPL-3.0-only", "Proprietary", "mit", ""):
        add(f"licencia {license_id!r}", bad_license, ("spdx_license",), license_id)
    for license_id in ("NONE", "AGPL-3.0-only"):
        add(f"dependencia {license_id}", bad_license, ("dependencies", 0, "spdx_license"), license_id,
            _process_manifest)

    for field in sorted(REQUIRED_FIELDS):
        data = _manifest()
        del data[field]
        vectors.append((f"falta {field}", schema, data))
    for value in (None, [], "manifiesto", 7):
        vectors.append((f"no es objeto: {value!r}", schema, value))

    add("campo desconocido", schema, ("shell_template",), "{command}")
    add("schema_version", schema, ("schema_version",), "0.2.0")
    for tool_id in ("Text.Stats", "../x", "a b", "", "a" * 65, "text.stats\n"):
        add(f"id {tool_id!r}", schema, ("id",), tool_id)
    for version in ("1", "1.0", "v1.0.0", "01.0.0", "1.0.0-beta", "latest", "1.0.0\n", 1):
        add(f"version {version!r}", schema, ("version",), version)
    add("descripción vacía", schema, ("description",), "")
    add("licencia no textual", schema, ("spdx_license",), None)
    for platforms in ([], ["ios"], ["linux", "linux"], "linux"):
        add(f"platforms {platforms!r}", schema, ("platforms",), platforms)
    for version in ("latest", "^6.1", ">=6", "6.*"):
        add(f"dependencia sin fijar {version}", schema, ("dependencies", 0, "version"), version, _process_manifest)
    add("dependencias no lista", schema, ("dependencies",), {})
    add("tipo de entrada", schema, ("inputs", 0, "type"), "any")
    add("required no booleano", schema, ("inputs", 0, "required"), 1)
    add("entrada no objeto", schema, ("inputs",), [1])
    add("sin salidas", schema, ("outputs",), [])
    add("red abierta", schema, ("network_requirements", "mode"), "any")
    add("red nula", schema, ("network_requirements",), None)
    add("allowlist vacía", schema, ("network_requirements", "hosts"), [], _network_manifest)
    for host in ("*", "*.example.com", "https://example.com", "example.com/path", "localhost:80"):
        add(f"host {host}", schema, ("network_requirements", "hosts"), [host], _network_manifest)
    add("hosts sin red", schema, ("network_requirements", "hosts"), ["example.com"])
    add("red sin efecto", schema, ("effects",), ["read_only"], _network_manifest)
    add("efecto sin red", schema, ("effects",), ["network_egress"])
    add("gpu", schema, ("hardware_requirements", "gpu"), "maybe")
    add("ram negativa", schema, ("hardware_requirements", "min_ram_mb"), -1)
    add("dispositivo", schema, ("hardware_requirements", "devices"), ["all"])
    for effects in ([], ["anything"], ["read_only", "filesystem_write"], "read_only"):
        add(f"effects {effects!r}", schema, ("effects",), effects)
    for effect in ("filesystem_delete", "external_publish", "paid_call"):
        add(f"{effect} con riesgo bajo", schema, ("effects",), [effect])
    add("spawn sin permiso", schema, ("effects",), ["process_spawn"])
    add("permiso exec sin efecto", schema, ("effects",), ["read_only"], _process_manifest)
    add("scope", schema, ("permissions", 0, "scope"), "root")
    add("permiso nulo", schema, ("permissions",), [None])
    for target in ("*", "workspace/*", "/", "C:/Windows", "workspace/../secrets"):
        add(f"target {target}", schema, ("permissions", 0, "target"), target)
    for target in ("ffprobe", "binary:/bin/ffprobe", "binary:../ffprobe", "binary:FFPROBE"):
        add(f"exec {target}", schema, ("permissions", 1, "target"), target, _process_manifest)
    for limit in ("timeout_seconds", "max_memory_mb", "max_output_bytes", "max_processes"):
        for value in (0, None, True, 10 ** 12):
            add(f"{limit}={value!r}", schema, ("resource_limits", limit), value)
    add("sin límites", schema, ("resource_limits",), {})
    add("riesgo", schema, ("risk_level",), "none")
    add("cancelación", schema, ("cancellation", "mode"), "never")
    add("gracia ilimitada", schema, ("cancellation", "grace_seconds"), 3600)
    add("verificación", schema, ("verification", "method"), "none")
    add("verificación como comando", schema, ("verification", "reference"), "rm -rf / && true")
    return vectors


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def _matches(value: Any, schema: dict[str, Any], root: dict[str, Any]) -> bool:
    """Subconjunto de JSON Schema 2020-12 que usa el contrato (`SUPPORTED_KEYWORDS`)."""
    if "$ref" in schema and not _matches(value, root["$defs"][schema["$ref"].removeprefix("#/$defs/")], root):
        return False
    types = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool}
    if "type" in schema:
        expected = types[schema["type"]]
        if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
            return False
    if "const" in schema and _canonical(value) != _canonical(schema["const"]):
        return False
    if "enum" in schema and _canonical(value) not in [_canonical(item) for item in schema["enum"]]:
        return False
    if isinstance(value, str):
        pattern = schema.get("pattern")
        if pattern is not None:
            # En ECMA-262 `$` no admite un salto de línea final; en Python eso es `\Z`.
            if pattern.endswith("$"):
                pattern = pattern[:-1] + r"\Z"
            if re.search(pattern, value) is None:
                return False
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", len(value)):
            return False
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not schema.get("minimum", value) <= value <= schema.get("maximum", value):
            return False
    if isinstance(value, list):
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            return False
        if schema.get("uniqueItems") and len({_canonical(item) for item in value}) != len(value):
            return False
        if "items" in schema and not all(_matches(item, schema["items"], root) for item in value):
            return False
        if "contains" in schema and not any(_matches(item, schema["contains"], root) for item in value):
            return False
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if not set(schema.get("required", [])) <= value.keys():
            return False
        if schema.get("additionalProperties") is False and not value.keys() <= properties.keys():
            return False
        if not all(_matches(value[key], sub, root) for key, sub in properties.items() if key in value):
            return False
    if "not" in schema and _matches(value, schema["not"], root):
        return False
    if not all(_matches(value, sub, root) for sub in schema.get("allOf", [])):
        return False
    if "if" in schema:
        branch = "then" if _matches(value, schema["if"], root) else "else"
        if branch in schema and not _matches(value, schema[branch], root):
            return False
    return True


def _subschemas(schema: dict[str, Any]) -> list[dict[str, Any]]:
    found = [schema]
    children = [*schema.get("properties", {}).values(), *schema.get("$defs", {}).values(), *schema.get("allOf", [])]
    children += [schema[key] for key in ("items", "contains", "not", "if", "then", "else") if key in schema]
    for child in children:
        found.extend(_subschemas(child))
    return found


class ContractDefinitionTests(unittest.TestCase):
    """Esquema y vectores: no necesitan implementación."""

    schema: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))

    def accepts(self, data: Any) -> bool:
        return _matches(data, self.schema, self.schema)

    def test_identity_and_required_fields(self) -> None:
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(self.schema["$id"], "urn:hefesto:contracts:0.1.0:tool_manifest")
        self.assertEqual(self.schema["properties"]["schema_version"], {"const": "0.1.0"})
        self.assertEqual(set(self.schema["required"]), REQUIRED_FIELDS)
        self.assertEqual(set(self.schema["properties"]), REQUIRED_FIELDS)
        self.assertEqual(self.schema["properties"]["allows_arbitrary_shell"], {"const": False})

    def test_objects_are_closed_and_fully_required(self) -> None:
        objects = [item for item in _subschemas(self.schema) if item.get("type") == "object"]
        self.assertGreaterEqual(len(objects), 8)
        for item in objects:
            with self.subTest(properties=sorted(item.get("properties", {}))):
                self.assertIs(item.get("additionalProperties"), False)
                self.assertEqual(set(item["required"]), set(item["properties"]))

    def test_only_supported_keywords_are_used(self) -> None:
        for item in _subschemas(self.schema):
            self.assertLessEqual(set(item), SUPPORTED_KEYWORDS)
            if "pattern" in item:
                re.compile(item["pattern"])

    def test_license_allowlist_excludes_forbidden_licenses(self) -> None:
        licenses = self.schema["$defs"]["spdx_license"]["enum"]
        self.assertLessEqual({"MIT", "Apache-2.0", "BSD-3-Clause"}, set(licenses))
        for license_id in licenses:
            self.assertNotRegex(license_id, r"(?i)^(none|noassertion|agpl|gpl)")

    def test_valid_manifests_are_accepted(self) -> None:
        for factory in (_manifest, _process_manifest, _network_manifest):
            with self.subTest(tool=factory()["id"]):
                self.assertTrue(self.accepts(factory()))
        for effect in ("filesystem_delete", "external_publish", "paid_call"):
            data = _changed(_manifest, ("effects",), [effect])
            data["risk_level"] = "high"
            with self.subTest(effect=effect):
                self.assertTrue(self.accepts(data))

    def test_invalid_manifests_are_rejected(self) -> None:
        for name, _, data in _invalid_vectors():
            with self.subTest(vector=name):
                self.assertFalse(self.accepts(data))

    def test_schema_contains_no_secret_shaped_text(self) -> None:
        self.assertEqual(guard.find_secrets(SCHEMA_FILE.read_text(encoding="utf-8")), [])


class InterfaceContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.interfaces = importlib.import_module("hefesto.core.interfaces")

    def test_methods_and_signatures(self) -> None:
        for name, methods in INTERFACES.items():
            protocol = getattr(self.interfaces, name)
            with self.subTest(interface=name):
                self.assertTrue(getattr(protocol, "_is_protocol", False))
                public = {key for key, item in vars(protocol).items()
                          if not key.startswith("_") and inspect.isfunction(item)}
                self.assertEqual(public, set(methods))
            for method, expected in methods.items():
                with self.subTest(interface=name, method=method):
                    signature = inspect.signature(getattr(protocol, method))
                    parameters = list(signature.parameters.values())[1:]
                    actual = tuple((p.name, p.default is None) for p in parameters)
                    self.assertEqual(actual, expected)
                    for parameter in parameters:
                        self.assertIsNot(parameter.annotation, inspect.Parameter.empty)
                        if parameter.default is not None:
                            self.assertIs(parameter.default, inspect.Parameter.empty)
                    self.assertIsNot(signature.return_annotation, inspect.Signature.empty)

    def test_protocols_are_runtime_checkable_and_structural(self) -> None:
        for name, methods in INTERFACES.items():
            protocol = getattr(self.interfaces, name)
            stubs = {method: lambda self, *args: None for method in methods}
            with self.subTest(interface=name):
                self.assertIsInstance(type("Complete", (), stubs)(), protocol)
                stubs.pop(next(iter(stubs)))
                self.assertNotIsInstance(type("Partial", (), stubs)(), protocol)

    def test_shared_vocabularies(self) -> None:
        self.assertEqual(self.interfaces.APPROVAL_DECISIONS, ("allow", "require_approval", "deny"))
        self.assertEqual(self.interfaces.JOB_STATES, ("queued", "running", "succeeded", "failed", "cancelled"))

    def test_package_reexports_the_public_api(self) -> None:
        core = importlib.import_module("hefesto.core")
        registry = importlib.import_module("hefesto.core.registry")
        for name in (*INTERFACES, "APPROVAL_DECISIONS", "JOB_STATES"):
            with self.subTest(name=name):
                self.assertIs(getattr(core, name), getattr(self.interfaces, name))
        for name in ("InMemoryCapabilityRegistry", "ManifestError", "validate_manifest"):
            with self.subTest(name=name):
                self.assertIs(getattr(core, name), getattr(registry, name))


class PortabilityContractTests(unittest.TestCase):
    def test_portable_modules_have_no_desktop_dependencies(self) -> None:
        for filename in ("__init__.py", "interfaces.py", "registry.py"):
            path = CORE_DIR / filename
            with self.subTest(module=filename):
                self.assertTrue(path.is_file(), f"falta hefesto/core/{filename}")
                for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            self.assertIn(alias.name.split(".")[0], PORTABLE_IMPORTS)
                    elif isinstance(node, ast.ImportFrom) and node.level == 0:
                        self.assertIn((node.module or "").split(".")[0], PORTABLE_IMPORTS)
                    elif isinstance(node, ast.ImportFrom):
                        self.assertEqual(node.level, 1)
                        targets = {node.module} if node.module else {alias.name for alias in node.names}
                        self.assertLessEqual(targets, PORTABLE_MODULES)
                    elif isinstance(node, ast.Name):
                        self.assertNotIn(node.id, {"__import__", "eval", "exec", "open"})


class RegistryContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = importlib.import_module("hefesto.core.registry")
        self.registry = self.module.InMemoryCapabilityRegistry()

    def assert_rejected(self, data: Any, reason: str) -> None:
        for call in (self.module.validate_manifest, self.registry.register):
            with self.assertRaises(self.module.ManifestError) as caught:
                call(data)
            self.assertEqual(caught.exception.reason, reason)

    def test_implements_the_protocol(self) -> None:
        interfaces = importlib.import_module("hefesto.core.interfaces")
        self.assertIsInstance(self.registry, interfaces.CapabilityRegistry)
        self.assertTrue(issubclass(self.module.ManifestError, ValueError))

    def test_valid_manifests_register_as_independent_copies(self) -> None:
        for factory in (_manifest, _process_manifest, _network_manifest):
            data = factory()
            with self.subTest(tool=data["id"]):
                validated = self.module.validate_manifest(data)
                stored = self.registry.register(data)
                self.assertEqual(data, factory())
                self.assertEqual(validated, factory())
                self.assertEqual(stored, factory())
                data["effects"].append("paid_call")
                stored["permissions"].clear()
                self.registry.get(factory()["id"])["effects"].clear()
                self.registry.list_tools()[0]["inputs"].clear()
                self.assertEqual(self.registry.get(factory()["id"]), factory())
                self.assertEqual(validated, factory())

    def test_every_schema_license_is_accepted(self) -> None:
        schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
        for license_id in schema["$defs"]["spdx_license"]["enum"]:
            with self.subTest(license=license_id):
                self.module.validate_manifest(_changed(_manifest, ("spdx_license",), license_id))

    def test_invalid_manifests_are_rejected_with_their_reason(self) -> None:
        for name, reason, data in _invalid_vectors():
            original = copy.deepcopy(data)
            with self.subTest(vector=name):
                self.assert_rejected(data, reason)
                self.assertEqual(data, original)
        self.assertEqual(self.registry.list_tools(), [])

    def test_reason_precedence(self) -> None:
        data = _changed(_manifest, ("spdx_license",), "NONE")
        data["version"] = "latest"
        self.assert_rejected(data, "forbidden_license")
        data["allows_arbitrary_shell"] = True
        self.assert_rejected(data, "unrestricted_shell")

    def test_parameter_names_must_be_unique(self) -> None:
        for field in ("inputs", "outputs"):
            data = _manifest()
            data[field].append({**data[field][0], "description": "Repetido."})
            with self.subTest(field=field):
                self.assert_rejected(data, "invalid_schema")

    def test_duplicates_are_rejected_without_replacing(self) -> None:
        self.registry.register(_manifest())
        with self.assertRaises(self.module.ManifestError) as caught:
            self.registry.register(_changed(_manifest, ("description",), "Sustituto."))
        self.assertEqual(caught.exception.reason, "duplicate_tool")
        self.assertEqual(self.registry.list_tools(), [_manifest()])

    def test_versions_are_ordered_numerically(self) -> None:
        for version in ("1.9.0", "1.10.0", "1.2.0"):
            self.registry.register(_manifest(version=version))
        self.assertEqual(self.registry.get("text.stats")["version"], "1.10.0")
        self.assertEqual(self.registry.get("text.stats", "1.9.0")["version"], "1.9.0")
        self.assertIsNone(self.registry.get("text.stats", "2.0.0"))
        self.assertIsNone(self.registry.get("missing.tool"))
        self.assertEqual([item["version"] for item in self.registry.list_tools()], ["1.2.0", "1.9.0", "1.10.0"])

    def test_list_is_sorted_and_filtered_by_platform(self) -> None:
        for factory in (_network_manifest, _process_manifest, _manifest):
            self.registry.register(factory())
        self.assertEqual([item["id"] for item in self.registry.list_tools()],
                         ["media.probe", "text.stats", "web.fetch"])
        self.assertEqual([item["id"] for item in self.registry.list_tools("android")], ["text.stats", "web.fetch"])
        self.assertEqual(self.registry.list_tools("macos"), [])


class DesktopAdapterContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.adapters = importlib.import_module("hefesto.core.desktop_adapters")
        self.interfaces = importlib.import_module("hefesto.core.interfaces")

    def test_wrapped_signatures_are_unchanged(self) -> None:
        expected = {
            providers.available: ["cfg", "provider", "model"],
            evidence.write: ["project", "record"],
            evidence.latest_evidence: ["project", "task_id"],
            evidence.verify_chain: ["project", "head"],
        }
        for function, names in expected.items():
            with self.subTest(function=function.__name__):
                self.assertEqual(list(inspect.signature(function).parameters), names)

    def test_provider_delegates_availability(self) -> None:
        cfg = object()
        provider = self.adapters.DesktopProvider(cfg, "codex")
        self.assertIsInstance(provider, self.interfaces.Provider)
        self.assertEqual(provider.describe()["id"], "codex")
        with mock.patch("hefesto.providers.available", return_value=(False, "no instalado")) as available:
            self.assertEqual(provider.availability(), (False, "no instalado"))
            available.assert_called_once_with(cfg, "codex", None)
            available.reset_mock()
            provider.availability("modelo")
            available.assert_called_once_with(cfg, "codex", "modelo")

    def test_provider_invoke_wraps_the_cli_adapter(self) -> None:
        result = AdapterResult(True, "codex", "default", "hecho", None, "unknown", "runs/x.log")
        adapter = mock.Mock()
        adapter.run.return_value = result
        provider = self.adapters.DesktopProvider(object(), "codex", adapter=adapter)
        request = dict(zip(REQUEST_KEYS, ("runner", "haz esto", "TASK-001", "run1", "default", "trabajo",
                                          "proyecto", 30)))
        original = dict(request)
        self.assertEqual(provider.invoke(request), result.to_dict())
        self.assertEqual(request, original)
        call = adapter.run.call_args.args[0]
        for key in ("role", "prompt", "task_id", "run_id", "model", "timeout"):
            self.assertEqual(getattr(call, key), request[key])
        self.assertEqual((call.workdir, call.project), (Path("trabajo"), Path("proyecto")))
        self.assertIs(call.orchestrator, False)
        self.assertEqual(call.env, {})
        adapter.run.reset_mock()
        for key, value in (("orchestrator", True), ("env", {"A": "b"}), ("extra", {})):
            with self.subTest(key=key), self.assertRaises(ValueError):
                provider.invoke({**request, key: value})
        adapter.run.assert_not_called()

    def test_evidence_store_shares_the_existing_chain(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary)
            store = self.adapters.DesktopEvidenceStore(project)
            self.assertIsInstance(store, self.interfaces.EvidenceStore)
            self.assertIsNone(store.latest("TASK-001"))
            record = {"task_id": "TASK-001", "result": "pass"}
            first = store.append(record)
            self.assertEqual(record, {"task_id": "TASK-001", "result": "pass"})
            self.assertEqual((first["seq"], first["task_id"]), (1, "TASK-001"))
            self.assertEqual(store.latest("TASK-001"), evidence.latest_evidence(project, "TASK-001")[1])
            path, head = evidence.write(project, {"task_id": "TASK-002"})
            self.assertEqual(store.latest("TASK-002")["seq"], 2)
            self.assertEqual(store.verify(), [])
            self.assertEqual(store.verify(head), [])
            path.unlink()
            self.assertNotEqual(store.verify(head), [])


if __name__ == "__main__":
    unittest.main()
