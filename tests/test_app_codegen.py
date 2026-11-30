"""Contrato de la generación de apps/controladores y de su exportación reproducible (TASK-8301).

API que fijan estos tests (TASK-8302 implementa `hefesto/codegen/__init__.py` y `hefesto/codegen/builder.py` sin
modificar este fichero). Solo librería estándar. El módulo no abre sockets, no lanza procesos (no importa `subprocess`),
no compila, no firma, no instala y su salida no depende del reloj, del azar, del equipo ni del directorio actual.

Garantías
- Solo se genera a partir de un perfil `verified` con evidencia, compatible con un dispositivo propio o autorizado.
- Los datos del perfil son datos: solo aparecen, escapados, en `profile.json`. El código generado no cambia con las
  etiquetas, modelos o firmware del perfil; no hay forma de inyectar plantillas ni código.
- Mismo perfil y mismas opciones → mismos bytes y mismo `manifest_sha256`.
- El artefacto no contiene claves de firma, secretos ni binarios instalables.
- Hefesto nunca instala un APK: como mucho declara que el usuario puede confirmar en el instalador nativo de Android.
- Sin compilador completo, la delegación a un PC autorizado es un plan explícito, nunca silencioso ni ejecutado.

Constantes de `hefesto.codegen.builder` (valores exactos en `CONSTANTS`): `SCHEMA_VERSION`, `GENERATOR_VERSION`,
`TOOL_ID`, `MANIFEST_NAME`, `TEMPLATES`, `TEMPLATE_FILES`, `OPTION_FIELDS`, `MAX_APP_ID_LENGTH`,
`MAX_APP_NAME_LENGTH`, `PROJECT_FIELDS`, `MANIFEST_FIELDS`, `FILE_FIELDS`, `ARTIFACT_POLICY`,
`PROFILE_DOCUMENT_FIELDS`, `REASONS`, `FORBIDDEN_SUFFIXES`, `EXPORT_FIELDS`, `TOOLCHAIN_FIELDS`, `COMPONENTS`,
`COMPONENT_FIELDS`, `SDK_VARIABLES`, `SDK_DIRECTORIES`, `REQUIRED_COMPONENTS`, `PLATFORMS`, `PC_PLATFORMS`,
`PC_OWNERSHIP`, `PC_FIELDS`, `BUILD_MODES`, `BUILD_STEPS`, `BLOCK_REASONS`, `PLAN_FIELDS`, `DELEGATE_FIELDS`,
`INSTALL_POLICY`, `NATIVE_METHOD`, `CONFIRMATION_FIELDS`, `INSTALL_DECISIONS`, `INSTALL_REASONS`, `INSTALL_FIELDS`.

`CodegenError(HefestoError)` con `.reason` en `REASONS`; su texto no repite rutas, identificadores ni otros datos no
confiables. Motivos: `invalid_options`, `unknown_template`, `unsafe_identifier`, `unsafe_text`, `invalid_profile`,
`missing_evidence`, `unsafe_action`, `unknown_profile`, `profile_not_verified`, `invalid_device`,
`device_not_authorized`, `incompatible_device`, `secret_detected`, `invalid_project`, `unsafe_path`,
`forbidden_artifact`, `integrity_mismatch`, `invalid_destination`, `destination_not_empty`, `invalid_toolchain`,
`invalid_platform`, `invalid_pc`.

Generación
- `canonical_json(value) -> bytes`: `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)`
  más `\\n`, en ASCII.
- `generate_project(catalog, device, profile_id, profile_version, options) -> project` (`PROJECT_FIELDS`). `catalog` es
  un `hefesto.devices.panels.ProfileCatalog` (o compatible) y `device` su descriptor. En este orden: `options` con
  `OPTION_FIELDS` exactos (`invalid_options`); `template` en `TEMPLATES` (`unknown_template`); `app_id` de 2 a 6
  segmentos `[a-z][a-z0-9_]*` separados por `.`, de `MAX_APP_ID_LENGTH` como máximo y sin segmentos que sean palabras
  reservadas de Java o Kotlin ni nombres de dispositivo de Windows (`unsafe_identifier`); `app_name` de 1 a
  `MAX_APP_NAME_LENGTH` letras (también acentuadas y ñ), cifras, espacios, `.`, `_` o `-`, que empieza y acaba por
  letra o cifra (`unsafe_text`); `version` semver `X.Y.Z` (`invalid_options`);
  `catalog.require_verified(profile_id, profile_version, device)`, cuyo `DeviceControlError` se traduce al mismo motivo
  (`unknown_profile`, `profile_not_verified`, `invalid_device`, `device_not_authorized`, `incompatible_device`; otro →
  `invalid_profile`). El perfil devuelto se vuelve a validar sin fiarse del catálogo: `invalid_profile`,
  `missing_evidence`, `unsafe_action` y `profile_not_verified` si su estado no es `verified`. Un secreto reconocible
  (`guard.find_secrets`) en cualquier texto de salida → `secret_detected`.
- `project`: `files` es `{ruta POSIX relativa: texto}` con exactamente `TEMPLATE_FILES[template]` (`{package}` es
  `app_id` con `/` en lugar de `.`), en orden de ruta; cada texto usa `\\n` y acaba en `\\n`. `manifest`
  (`MANIFEST_FIELDS`): `schema_version`, `generator_version`, `template`, `app_id`, `app_version`,
  `profile` = `{"profile_id", "version"}`, `files` = lista de `FILE_FIELDS` ordenada por `path` (tamaño y SHA-256 de los
  bytes UTF-8) y `policy` = `ARTIFACT_POLICY`. `manifest_sha256` = SHA-256 de `canonical_json(manifest)`.
- `profile.json` es `canonical_json` de `PROFILE_DOCUMENT_FIELDS`: `schema_version`; `app` = `{"id", "name",
  "version"}`; `profile` = `{"profile_id", "version"}`; `transport`; `compatibility` con sus listas ordenadas;
  `evidence` = `[{"kind", "sha256"}]` ordenada por (`sha256`, `kind`), sin referencias, revisores ni fechas;
  `actions` completas ordenadas por `action`.
- `controller.py`: Python válido que solo importa de `PYTHON_IMPORTS` (ver tests) y define `load_profile` y `plan`.
- Kotlin: `MainActivity.kt` declara `package <app_id>`; `AndroidManifest.xml` es XML válido, sin permisos, con
  `android:label` = `app_name`; Gradle sin configuración de firma ni versiones dinámicas; ningún fichero usa ejecución
  de procesos, carga dinámica, `WebView` ni instalación de paquetes.

Exportación
- `export_project(project, destination) -> receipt` (`EXPORT_FIELDS`: `destination` y `manifest_path` son `str`,
  `manifest_sha256`, `files` = rutas ordenadas sin el manifiesto, `installed` `False`). El proyecto se revalida antes
  de escribir, en este orden: forma y tipos, textos sin `\\r`, `template` conocida y `app_id` seguro, ambos coherentes
  con el manifiesto, `policy` intacta (`invalid_project`); rutas relativas sin `..`, `.`, segmentos vacíos, `\\`, `:`,
  caracteres de control, nombres de dispositivo de Windows, segmentos acabados en punto o espacio, repetidas sin
  distinguir mayúsculas, que usan otra ruta como carpeta o que ocupan `MANIFEST_NAME` (`unsafe_path`); sufijo en
  `FORBIDDEN_SUFFIXES` (sin distinguir mayúsculas) o nombre protegido por `guard.is_protected`
  (`forbidden_artifact`); manifiesto, tamaños, hashes y `manifest_sha256` coherentes (`integrity_mismatch`); conjunto
  de ficheros igual al de la plantilla (`invalid_project`); secretos (`secret_detected`). Después el destino: enlace
  simbólico o no directorio (`invalid_destination`); directorio no vacío (`destination_not_empty`; nunca sobrescribe).
  Un rechazo no escribe nada. Se crean las carpetas que falten y se escriben los bytes UTF-8 exactos y `MANIFEST_NAME` = `canonical_json(manifest)`.
- `verify_export(destination, expected_sha256) -> sha256`: `destination` que no es un directorio real
  (`invalid_destination`); manifiesto ausente, ilegible o con otro SHA-256, ficheros ausentes, modificados o de más
  (`integrity_mismatch`).

Compilación (nunca se ejecuta)
- `detect_toolchain(which=shutil.which, environ=None) -> toolchain` (`TOOLCHAIN_FIELDS`: `components` =
  `{componente: COMPONENT_FIELDS}` para `COMPONENTS`, `complete`, `missing` en orden de `COMPONENTS`). `java`, `javac`
  y `gradle` se buscan con `which`; solo cuenta una ruta absoluta y un `OSError` es ausencia. `android_sdk` es la
  primera variable de `SDK_VARIABLES` (`environ`, o `os.environ`) con ruta absoluta a un directorio en el que cada
  carpeta de `SDK_DIRECTORIES` contiene al menos un subdirectorio; su `path` es el valor de la variable.
- `plan_build(project, toolchain, platform, authorized_pcs=()) -> plan` (`PLAN_FIELDS`). Valida en orden el proyecto
  (como al exportar), `toolchain` coherente (`invalid_toolchain`), `platform` en `PLATFORMS` (`invalid_platform`) y
  `authorized_pcs` lista o tupla de `PC_FIELDS` bien tipados, `node_id` identificador seguro (`invalid_pc`). Si
  `REQUIRED_COMPONENTS[template]` está vacío: `no_build_required`. Si no falta ninguno: `local`. Si faltan y hay un PC
  elegible (`authorized is True`, `ownership` en `PC_OWNERSHIP`, `platform` en `PC_PLATFORMS`, `components` cubre los
  requeridos): `delegate_pc` con `delegate` (`DELEGATE_FIELDS`) del `node_id` menor y `reasons`
  `["toolchain_incomplete"]`; si no, `blocked` con `reasons` = `BLOCK_REASONS`. `missing` son los requeridos ausentes en
  local, `steps` = `BUILD_STEPS[mode]`, `executes` `False`, `requires_confirmation` `True`, `install` =
  `INSTALL_POLICY`.

Instalación
- `evaluate_install(artifact_sha256, confirmation=None) -> decision` (`INSTALL_FIELDS`). Nunca lanza: falla cerrado.
  Hash que no es SHA-256 en minúsculas → solo `invalid_artifact`; confirmación sin `CONFIRMATION_FIELDS` exactos, con
  `confirmed` distinto de `True` o `confirmed_by` vacío → solo `missing_confirmation`; después acumula
  `artifact_mismatch` y `non_native_confirmation` (`method` distinto de `NATIVE_METHOD`). Sin motivos:
  `eligible_native_prompt`; con motivos: `blocked`. `executes` y `automatic` son siempre `False`.

Descriptor: `tool_manifest()` válido para `InMemoryCapabilityRegistry` y `tool_manifest.schema.json`, solo escribe
ficheros (sin red ni procesos); `register_tool(registry)` lo registra.

Solo `ContractDefinitionTests` pasa antes de TASK-8302; las demás fallan porque falta el módulo.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib
import inspect
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from hefesto import guard
from hefesto.core import registry as core_registry
from hefesto.devices import panels
from hefesto.util import HefestoError
from tests.test_core_portable import _matches

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_SCHEMA = ROOT / "contracts" / "v0.1.0" / "tool_manifest.schema.json"
PACKAGE = ROOT / "hefesto" / "codegen"
MODULE_NAME = "hefesto.codegen.builder"

PROFILE_ID = "lab.sensor.ble"
PROFILE_VERSION = "1.2.0"
APP_ID = "org.example.labsensor"
APP_NAME = "Sensor de laboratorio 2"
ARTIFACT_SHA = hashlib.sha256(b"apk sintetico").hexdigest()
OTHER_SHA = hashlib.sha256(b"otro apk sintetico").hexdigest()
# Se compone en ejecución: este fichero no contiene texto con forma de secreto.
FAKE_SECRET = "AKIA" + "Q" * 16

HOSTILE_LABEL = "x\"); import os; os.system('id') #"
HOSTILE_MODEL = "M\"\n__import__('os')\u2028${boom} {{7*7}} <x>"

TEMPLATES = ("python_controller", "kotlin_declarative")
TEMPLATE_FILES = {
    "python_controller": ("README.md", "controller.py", "profile.json"),
    "kotlin_declarative": (
        "README.md", "app/build.gradle.kts", "app/src/main/AndroidManifest.xml",
        "app/src/main/assets/profile.json", "app/src/main/java/{package}/MainActivity.kt", "build.gradle.kts",
        "settings.gradle.kts",
    ),
}
PROFILE_PATHS = {"python_controller": "profile.json", "kotlin_declarative": "app/src/main/assets/profile.json"}
PYTHON_IMPORTS = ("__future__", "argparse", "json", "pathlib", "sys", "typing")
FORBIDDEN_KOTLIN = (
    "Runtime.getRuntime", "ProcessBuilder", "DexClassLoader", "PathClassLoader", "WebView", "PackageInstaller",
    "REQUEST_INSTALL_PACKAGES", "ACTION_INSTALL_PACKAGE", "application/vnd.android.package-archive", "pm install",
)
FORBIDDEN_GRADLE = ("signingConfig", "storeFile", "storePassword", "keyPassword", "keyAlias", "latest.release",
                    "-SNAPSHOT", "mavenLocal", ":+\"")
FORBIDDEN_IMPORTS = (
    "asyncio", "ctypes", "datetime", "ftplib", "http", "multiprocessing", "random", "secrets", "smtplib", "socket",
    "ssl", "subprocess", "time", "urllib", "uuid", "webbrowser",
)
FORBIDDEN_CALLS = ("eval", "exec", "__import__")
FORBIDDEN_ATTRIBUTES = ("system", "popen", "startfile", "execv", "execve", "execl", "spawnl", "spawnv")

OPTION_FIELDS = ("template", "app_id", "app_name", "version")
PROJECT_FIELDS = ("template", "app_id", "files", "manifest", "manifest_sha256")
MANIFEST_FIELDS = (
    "schema_version", "generator_version", "template", "app_id", "app_version", "profile", "files", "policy",
)
FILE_FIELDS = ("path", "size", "sha256")
ARTIFACT_POLICY = {
    "signed": False, "includes_signing_keys": False, "includes_secrets": False, "auto_install": False,
    "requires_native_install_confirmation": True,
}
PROFILE_DOCUMENT_FIELDS = (
    "schema_version", "app", "profile", "transport", "compatibility", "evidence", "actions",
)
REASONS = (
    "invalid_options", "unknown_template", "unsafe_identifier", "unsafe_text", "invalid_profile", "missing_evidence",
    "unsafe_action", "unknown_profile", "profile_not_verified", "invalid_device", "device_not_authorized",
    "incompatible_device", "secret_detected", "invalid_project", "unsafe_path", "forbidden_artifact",
    "integrity_mismatch", "invalid_destination", "destination_not_empty", "invalid_toolchain", "invalid_platform",
    "invalid_pc",
)
FORBIDDEN_SUFFIXES = (".apk", ".aab", ".jks", ".keystore", ".p12", ".pfx", ".pem", ".key")
EXPORT_FIELDS = ("destination", "manifest_path", "manifest_sha256", "files", "installed")
TOOLCHAIN_FIELDS = ("components", "complete", "missing")
COMPONENTS = ("java", "javac", "gradle", "android_sdk")
COMPONENT_FIELDS = ("available", "path")
SDK_VARIABLES = ("ANDROID_HOME", "ANDROID_SDK_ROOT")
SDK_DIRECTORIES = ("platforms", "build-tools")
REQUIRED_COMPONENTS = {"python_controller": (), "kotlin_declarative": COMPONENTS}
PLATFORMS = ("windows", "linux", "android")
PC_PLATFORMS = ("windows", "linux")
PC_OWNERSHIP = ("owned", "authorized")
PC_FIELDS = ("node_id", "platform", "ownership", "authorized", "components")
BUILD_MODES = ("no_build_required", "local", "delegate_pc", "blocked")
BUILD_STEPS = {
    "no_build_required": ("verify_manifest",),
    "local": ("verify_manifest", "confirm_build", "compile_debug", "confirm_native_install"),
    "delegate_pc": (
        "verify_manifest", "confirm_delegation", "transfer_project", "verify_manifest_on_pc", "compile_debug",
        "return_artifact", "verify_artifact_hash", "confirm_native_install",
    ),
    "blocked": (),
}
BLOCK_REASONS = ("toolchain_incomplete", "no_authorized_pc")
PLAN_FIELDS = (
    "mode", "manifest_sha256", "platform", "missing", "reasons", "delegate", "steps", "executes",
    "requires_confirmation", "install",
)
DELEGATE_FIELDS = ("node_id", "platform")
INSTALL_POLICY = {"automatic": False, "requires_native_confirmation": True}
NATIVE_METHOD = "android_package_installer"
CONFIRMATION_FIELDS = ("artifact_sha256", "method", "confirmed_by", "confirmed")
INSTALL_DECISIONS = ("blocked", "eligible_native_prompt")
INSTALL_REASONS = ("invalid_artifact", "missing_confirmation", "artifact_mismatch", "non_native_confirmation")
INSTALL_FIELDS = ("decision", "reasons", "executes", "automatic", "requires_native_confirmation")

CONSTANTS: dict[str, Any] = {
    "SCHEMA_VERSION": "0.1.0",
    "GENERATOR_VERSION": "0.1.0",
    "TOOL_ID": "codegen.app",
    "MANIFEST_NAME": "hefesto-manifest.json",
    "TEMPLATES": TEMPLATES,
    "TEMPLATE_FILES": TEMPLATE_FILES,
    "OPTION_FIELDS": OPTION_FIELDS,
    "MAX_APP_ID_LENGTH": 100,
    "MAX_APP_NAME_LENGTH": 50,
    "PROJECT_FIELDS": PROJECT_FIELDS,
    "MANIFEST_FIELDS": MANIFEST_FIELDS,
    "FILE_FIELDS": FILE_FIELDS,
    "ARTIFACT_POLICY": ARTIFACT_POLICY,
    "PROFILE_DOCUMENT_FIELDS": PROFILE_DOCUMENT_FIELDS,
    "REASONS": REASONS,
    "FORBIDDEN_SUFFIXES": FORBIDDEN_SUFFIXES,
    "EXPORT_FIELDS": EXPORT_FIELDS,
    "TOOLCHAIN_FIELDS": TOOLCHAIN_FIELDS,
    "COMPONENTS": COMPONENTS,
    "COMPONENT_FIELDS": COMPONENT_FIELDS,
    "SDK_VARIABLES": SDK_VARIABLES,
    "SDK_DIRECTORIES": SDK_DIRECTORIES,
    "REQUIRED_COMPONENTS": REQUIRED_COMPONENTS,
    "PLATFORMS": PLATFORMS,
    "PC_PLATFORMS": PC_PLATFORMS,
    "PC_OWNERSHIP": PC_OWNERSHIP,
    "PC_FIELDS": PC_FIELDS,
    "BUILD_MODES": BUILD_MODES,
    "BUILD_STEPS": BUILD_STEPS,
    "BLOCK_REASONS": BLOCK_REASONS,
    "PLAN_FIELDS": PLAN_FIELDS,
    "DELEGATE_FIELDS": DELEGATE_FIELDS,
    "INSTALL_POLICY": INSTALL_POLICY,
    "NATIVE_METHOD": NATIVE_METHOD,
    "CONFIRMATION_FIELDS": CONFIRMATION_FIELDS,
    "INSTALL_DECISIONS": INSTALL_DECISIONS,
    "INSTALL_REASONS": INSTALL_REASONS,
    "INSTALL_FIELDS": INSTALL_FIELDS,
}

# función pública -> parámetros, en orden
FUNCTIONS: dict[str, tuple[str, ...]] = {
    "canonical_json": ("value",),
    "generate_project": ("catalog", "device", "profile_id", "profile_version", "options"),
    "export_project": ("project", "destination"),
    "verify_export": ("destination", "expected_sha256"),
    "detect_toolchain": ("which", "environ"),
    "plan_build": ("project", "toolchain", "platform", "authorized_pcs"),
    "evaluate_install": ("artifact_sha256", "confirmation"),
    "tool_manifest": (),
    "register_tool": ("registry",),
}
CLASSES = ("CodegenError",)

REQUIREMENTS = {
    "verified_profiles_only": (
        "ProfileContractTests.test_unverified_or_incompatible_profiles_are_rejected",
        "ProfileContractTests.test_the_catalog_is_not_trusted_blindly",
    ),
    "no_injection": (
        "InjectionContractTests.test_unsafe_identifiers_and_names_are_rejected",
        "InjectionContractTests.test_profile_text_never_reaches_source_files",
        "ExportContractTests.test_unsafe_paths_write_nothing",
    ),
    "reproducible_export": (
        "DeterminismContractTests.test_same_inputs_give_identical_bytes",
        "DeterminismContractTests.test_order_clock_and_device_do_not_matter",
        "ExportContractTests.test_export_is_byte_exact_and_verifiable",
    ),
    "toolchain_and_delegation": (
        "ToolchainContractTests.test_complete_and_missing_toolchains",
        "BuildPlanContractTests.test_mobile_without_compiler_delegates_to_an_authorized_pc",
        "BuildPlanContractTests.test_blocked_without_an_authorized_pc",
    ),
    "no_keys_no_secrets_no_autoinstall": (
        "ExportContractTests.test_keys_binaries_and_secrets_are_never_exported",
        "InstallContractTests.test_install_is_blocked_without_native_confirmation",
        "SafetyContractTests.test_module_cannot_spawn_or_connect",
    ),
    "declarative_descriptor": ("DescriptorContractTests.test_manifest_is_valid_and_bounded",),
}


# --- Fixtures sintéticos ----------------------------------------------------------------------------------------------

def _canonical(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")


def _evidence(**changes: Any) -> dict[str, Any]:
    return {
        "kind": "lab_test", "reference": "lab-report-1", "sha256": hashlib.sha256(b"informe").hexdigest(),
        "reviewed_by": "revisora", "reviewed_at": 1_800_000_000, **changes,
    }


def _action(**changes: Any) -> dict[str, Any]:
    return {
        "action": "read.level", "label": "Nivel", "access": "read", "kind": "integer", "target": "gatt:2a19",
        "safety": "benign", "minimum": 0, "maximum": 100, "step": 1, **changes,
    }


def _actions() -> list[dict[str, Any]]:
    return [
        _action(),
        _action(action="set.light", label="Luz", access="write", kind="boolean", target="gatt:2a56", minimum=None,
                maximum=None, step=None),
    ]


def _profile(**changes: Any) -> dict[str, Any]:
    return {
        "profile_id": PROFILE_ID, "version": PROFILE_VERSION, "transport": "ble", "status": "verified",
        "compatibility": {"models": ["Sensor A", "Sensor B"], "firmware": ["1.0", "1.1"],
                          "platforms": ["linux", "android"]},
        "evidence": [_evidence(), _evidence(kind="vendor_specification",
                                            sha256=hashlib.sha256(b"ficha").hexdigest())],
        "actions": _actions(), **changes,
    }


def _device(**changes: Any) -> dict[str, Any]:
    return {
        "device_id": "dev-0123456789abcdef", "transport": "ble", "model": "Sensor A", "firmware": "1.0",
        "platform": "linux", "ownership": "owned", **changes,
    }


def _options(**changes: Any) -> dict[str, Any]:
    return {"template": "python_controller", "app_id": APP_ID, "app_name": APP_NAME, "version": "1.0.0", **changes}


def _hostile_profile() -> dict[str, Any]:
    profile = _profile()
    profile["actions"][0]["label"] = HOSTILE_LABEL
    profile["compatibility"] = {"models": [HOSTILE_MODEL], "firmware": ["'; System.exit(0) //"],
                                "platforms": ["linux", "android"]}
    return profile


UNSAFE_APP_IDS: tuple[Any, ...] = (
    None, 7, "", "single", ".org.app", "org.app.", "org..app", "Org.Example", "org.1app", "org._app", "org.ex-ample",
    "org.example app", "org.example;id", "org.example\n", "org/example", "org\\example", "org.../etc", "../org.app",
    "org.example\"}", "org.${x}", "org.example.class", "org.fun.app", "org.example.package", "org.example.con",
    "org.nul", "org." + "a" * 100, "a.b.c.d.e.f.g",
)
UNSAFE_APP_NAMES: tuple[Any, ...] = (
    None, 7, "", " Radio", "Radio ", "Radio\"", "Radio'", "<b>Radio</b>", "{{7*7}}", "${x}", "Radio\nDos",
    "Radio\\", "Radio&amp;", "@string/app", "../Radio", "Radio;id", "a" * 51,
)
UNSAFE_PATHS = (
    "", "../evil.txt", "app/../../evil.txt", "/etc/evil.txt", "C:/evil.txt", "c:evil.txt", "//server/share/evil",
    "..\\evil.txt", "app\\evil.txt", "app//evil.txt", "./evil.txt", "app/./evil.txt", "app/", "file.txt:stream",
    "bad\nname.txt", "con", "app/NUL.txt", "evil.", "evil ", "readme.md", "README.md/evil", "hefesto-manifest.json",
    "HEFESTO-MANIFEST.JSON",
)
FORBIDDEN_FILES = (
    "release.jks", "app/upload.keystore", "RELEASE.JKS", "signing.p12", "signing.pfx", "key.pem", "private.key",
    "out/app.apk", "app.AAB", ".env", ".env.local", "id_rsa", "credentials.json",
)


def _reseal(project: dict[str, Any], files: dict[str, str], **manifest: Any) -> dict[str, Any]:
    """Copia del proyecto con otros ficheros y un manifiesto coherente: aísla una sola infracción."""
    result = copy.deepcopy(project)
    result["files"] = dict(files)
    entries = []
    for path in sorted(files):
        data = files[path].encode("utf-8")
        entries.append({"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    result["manifest"].update({"files": entries, **manifest})
    result["manifest_sha256"] = hashlib.sha256(_canonical(result["manifest"])).hexdigest()
    return result


def _toolchain(*missing: str) -> dict[str, Any]:
    base = Path(tempfile.gettempdir()).resolve()
    components = {
        name: {"available": name not in missing, "path": None if name in missing else str(base / name)}
        for name in COMPONENTS
    }
    return {"components": components, "complete": not missing,
            "missing": [name for name in COMPONENTS if name in missing]}


def _pc(**changes: Any) -> dict[str, Any]:
    return {
        "node_id": "pc-taller", "platform": "windows", "ownership": "owned", "authorized": True,
        "components": list(COMPONENTS), **changes,
    }


def _confirmation(**changes: Any) -> dict[str, Any]:
    return {
        "artifact_sha256": ARTIFACT_SHA, "method": NATIVE_METHOD, "confirmed_by": "propietaria", "confirmed": True,
        **changes,
    }


class _Catalog:
    """Catálogo no fiable: devuelve el perfil sin validarlo."""

    def __init__(self, profile: Any) -> None:
        self.profile = profile

    def require_verified(self, profile_id: str, version: str, device: Any) -> Any:
        return copy.deepcopy(self.profile)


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

    def test_docstring_documents_the_whole_api(self) -> None:
        for name in (*CONSTANTS, *FUNCTIONS, *CLASSES, *REASONS, *INSTALL_REASONS):
            with self.subTest(name=name):
                self.assertIn(name, __doc__ or "")

    def test_every_api_member_is_exercised(self) -> None:
        self.assertEqual(sorted({*FUNCTIONS, *CLASSES} - self.attributes), [])

    def test_every_reason_is_exercised(self) -> None:
        for reasons in (REASONS, INSTALL_REASONS, BLOCK_REASONS):
            self.assertEqual(len(reasons), len(set(reasons)))
        used = self.strings | set(BLOCK_REASONS)
        self.assertEqual(sorted({*REASONS, *INSTALL_REASONS} - used), [])

    def test_every_requirement_has_tests(self) -> None:
        for key, references in REQUIREMENTS.items():
            self.assertTrue(references, key)
            for reference in references:
                class_name, method = reference.split(".")
                with self.subTest(requirement=key, test=reference):
                    self.assertTrue(method.startswith("test_"))
                    self.assertTrue(issubclass(globals()[class_name], unittest.TestCase))
                    self.assertTrue(callable(getattr(globals()[class_name], method, None)))

    def test_profile_scenarios_match_the_existing_catalog(self) -> None:
        catalog = panels.ProfileCatalog()
        catalog.add(_profile())
        self.assertEqual(catalog.require_verified(PROFILE_ID, PROFILE_VERSION, _device()), _profile())
        self.assertEqual(set(_device()), set(panels.DEVICE_FIELDS))
        self.assertEqual(set(_profile()), set(panels.PROFILE_FIELDS))
        self.assertEqual(set(_options()), set(OPTION_FIELDS))

    def test_hostile_profile_is_accepted_by_the_catalog(self) -> None:
        """La amenaza es real: la generación no puede confiar en que el catálogo filtre el texto."""
        catalog = panels.ProfileCatalog()
        catalog.add(_hostile_profile())
        device = _device(model=HOSTILE_MODEL, firmware="'; System.exit(0) //")
        self.assertEqual(catalog.require_verified(PROFILE_ID, PROFILE_VERSION, device), _hostile_profile())
        self.assertEqual(json.loads(_canonical(_hostile_profile())), _hostile_profile())

    def test_build_and_install_scenarios_are_coherent(self) -> None:
        self.assertEqual(set(BUILD_STEPS), set(BUILD_MODES))
        self.assertEqual(set(REQUIRED_COMPONENTS), set(TEMPLATES))
        self.assertEqual(set(TEMPLATE_FILES), set(TEMPLATES))
        for mode in ("local", "delegate_pc"):
            self.assertEqual(BUILD_STEPS[mode][-1], "confirm_native_install")
        self.assertEqual(set(_pc()), set(PC_FIELDS))
        self.assertEqual(set(_confirmation()), set(CONFIRMATION_FIELDS))
        self.assertEqual(set(_toolchain()), set(TOOLCHAIN_FIELDS))
        self.assertEqual(_toolchain("gradle", "java")["missing"], ["java", "gradle"])
        self.assertTrue(all(guard.is_protected(name) or name.lower().endswith(FORBIDDEN_SUFFIXES)
                            for name in FORBIDDEN_FILES))
        for paths in TEMPLATE_FILES.values():
            self.assertEqual(list(paths), sorted(paths))
            self.assertFalse([path for path in paths if guard.is_protected(path)])

    def test_secret_fixture_is_detected(self) -> None:
        self.assertTrue(guard.find_secrets(FAKE_SECRET))
        self.assertEqual(guard.find_secrets(Path(__file__).read_text(encoding="utf-8")), [])

    def test_descriptor_shape_fits_the_tool_manifest_schema(self) -> None:
        manifest = {
            "schema_version": "0.1.0", "id": CONSTANTS["TOOL_ID"], "version": "0.1.0", "description": "Muestra.",
            "spdx_license": "MIT", "platforms": ["android", "linux", "windows"], "dependencies": [], "inputs": [],
            "outputs": [{"name": "project", "type": "artifact", "required": True, "description": "Proyecto."}],
            "network_requirements": {"mode": "none", "hosts": []},
            "hardware_requirements": {"min_ram_mb": 64, "min_disk_mb": 1, "gpu": "none", "devices": []},
            "effects": ["filesystem_write"],
            "permissions": [{"scope": "filesystem.write", "target": "workspace:codegen"}],
            "resource_limits": {
                "timeout_seconds": 60, "max_memory_mb": 256, "max_output_bytes": 1048576, "max_processes": 1,
            },
            "risk_level": "low", "cancellation": {"mode": "cooperative", "grace_seconds": 5},
            "verification": {"method": "contract_test", "reference": "tests/test_app_codegen.py"},
            "allows_arbitrary_shell": False,
        }
        schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
        self.assertTrue(_matches(manifest, schema, schema))
        self.assertEqual(core_registry.validate_manifest(manifest), manifest)

    def test_implementation_is_imported_only_inside_tests(self) -> None:
        for item in self.tree.body:
            if isinstance(item, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in item.names] + [getattr(item, "module", None) or ""]
                self.assertFalse([name for name in names if "codegen" in name or "builder" in name])


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.builder = importlib.import_module(MODULE_NAME)
        temporary = tempfile.TemporaryDirectory(prefix="hefesto-codegen-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def catalog(self, profile: dict[str, Any] | None = None) -> Any:
        catalog = panels.ProfileCatalog()
        catalog.add(_profile() if profile is None else profile)
        return catalog

    def generate(self, profile: dict[str, Any] | None = None, device: dict[str, Any] | None = None,
                 **options: Any) -> dict[str, Any]:
        return self.builder.generate_project(
            self.catalog(profile), _device() if device is None else device, PROFILE_ID, PROFILE_VERSION,
            _options(**options),
        )

    def assert_rejected(self, reason: str, function: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        with self.assertRaises(self.builder.CodegenError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception

    def tree_of(self, directory: Path) -> dict[str, bytes]:
        return {path.relative_to(directory).as_posix(): path.read_bytes()
                for path in sorted(directory.rglob("*")) if path.is_file()}


class SurfaceContractTests(_Case):
    def test_constants_are_exact(self) -> None:
        for name, value in CONSTANTS.items():
            with self.subTest(name=name):
                self.assertEqual(getattr(self.builder, name), value)

    def test_signatures(self) -> None:
        for name, parameters in FUNCTIONS.items():
            with self.subTest(function=name):
                self.assertEqual(tuple(inspect.signature(getattr(self.builder, name)).parameters), parameters)

    def test_error_type_does_not_echo_untrusted_values(self) -> None:
        self.assertTrue(issubclass(self.builder.CodegenError, HefestoError))
        error = self.assert_rejected("unsafe_identifier", self.generate, app_id="valor;no-confiable")
        self.assertNotIn("no-confiable", str(error))

    def test_canonical_json(self) -> None:
        value = {"b": [2, 1], "a": "ñ\u2028"}
        self.assertEqual(self.builder.canonical_json(value), _canonical(value))


class ProjectContractTests(_Case):
    def test_project_and_manifest_shape(self) -> None:
        for template in TEMPLATES:
            with self.subTest(template=template):
                project = self.generate(template=template)
                self.assertEqual(set(project), set(PROJECT_FIELDS))
                self.assertEqual((project["template"], project["app_id"]), (template, APP_ID))
                expected = [path.replace("{package}", APP_ID.replace(".", "/")) for path in TEMPLATE_FILES[template]]
                self.assertEqual(list(project["files"]), sorted(expected))
                for path, text in project["files"].items():
                    self.assertTrue(text.endswith("\n"), path)
                    self.assertNotIn("\r", text, path)
                    self.assertEqual(guard.find_secrets(text), [], path)
                manifest = project["manifest"]
                self.assertEqual(set(manifest), set(MANIFEST_FIELDS))
                self.assertEqual(manifest["profile"], {"profile_id": PROFILE_ID, "version": PROFILE_VERSION})
                self.assertEqual(
                    (manifest["schema_version"], manifest["generator_version"], manifest["template"],
                     manifest["app_id"], manifest["app_version"]),
                    ("0.1.0", "0.1.0", template, APP_ID, "1.0.0"),
                )
                self.assertEqual(manifest["policy"], ARTIFACT_POLICY)
                self.assertTrue(all(set(entry) == set(FILE_FIELDS) for entry in manifest["files"]))
                self.assertEqual(project, _reseal(project, project["files"]))

    def test_profile_document_is_canonical_and_minimal(self) -> None:
        for template in TEMPLATES:
            with self.subTest(template=template):
                text = self.generate(template=template)["files"][PROFILE_PATHS[template]]
                document = json.loads(text)
                self.assertEqual(text.encode("utf-8"), _canonical(document))
                self.assertEqual(set(document), set(PROFILE_DOCUMENT_FIELDS))
                self.assertEqual(document["app"], {"id": APP_ID, "name": APP_NAME, "version": "1.0.0"})
                self.assertEqual(document["profile"], {"profile_id": PROFILE_ID, "version": PROFILE_VERSION})
                self.assertEqual(document["transport"], "ble")
                self.assertEqual(document["compatibility"]["platforms"], ["android", "linux"])
                self.assertEqual(document["actions"], sorted(_actions(), key=lambda item: item["action"]))
                expected = sorted(({"kind": item["kind"], "sha256": item["sha256"]} for item in _profile()["evidence"]),
                                  key=lambda item: (item["sha256"], item["kind"]))
                self.assertEqual(document["evidence"], expected)
                self.assertNotIn("revisora", text)
                self.assertNotIn("lab-report-1", text)

    def test_python_skeleton_is_inert_valid_python(self) -> None:
        source = self.generate()["files"]["controller.py"]
        compile(source, "controller.py", "exec")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, FORBIDDEN_CALLS)
        self.assertEqual(sorted(imported - set(PYTHON_IMPORTS)), [])
        functions = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}
        self.assertLessEqual({"load_profile", "plan"}, functions)

    def test_kotlin_skeleton_is_declarative_and_unsigned(self) -> None:
        files = self.generate(template="kotlin_declarative")["files"]
        activity = files[f"app/src/main/java/{APP_ID.replace('.', '/')}/MainActivity.kt"]
        self.assertRegex(activity, rf"(?m)^package {APP_ID}$")
        self.assertIn("class MainActivity", activity)
        root = ElementTree.fromstring(files["app/src/main/AndroidManifest.xml"])
        namespace = "{http://schemas.android.com/apk/res/android}"
        self.assertEqual(root.tag, "manifest")
        self.assertEqual(root.findall("uses-permission"), [])
        self.assertEqual(root.find("application").get(namespace + "label"), APP_NAME)
        self.assertIn(APP_ID, files["app/build.gradle.kts"])
        for path, text in files.items():
            if path.endswith((".kt", ".xml", ".kts")):
                self.assertEqual([word for word in FORBIDDEN_KOTLIN if word in text], [], path)
            if path.endswith(".kts"):
                self.assertEqual([word for word in FORBIDDEN_GRADLE if word in text], [], path)

    def test_inputs_are_not_mutated_and_results_are_independent(self) -> None:
        catalog, device, options = self.catalog(), _device(), _options()
        first = self.builder.generate_project(catalog, device, PROFILE_ID, PROFILE_VERSION, options)
        self.assertEqual((device, options), (_device(), _options()))
        self.assertEqual(catalog.get(PROFILE_ID, PROFILE_VERSION), _profile())
        expected = copy.deepcopy(first)
        first["files"].clear()
        first["manifest"]["policy"]["auto_install"] = True
        self.assertEqual(self.builder.generate_project(catalog, device, PROFILE_ID, PROFILE_VERSION, options), expected)
        self.assertEqual(self.builder.ARTIFACT_POLICY, ARTIFACT_POLICY)


class ProfileContractTests(_Case):
    def test_unverified_or_incompatible_profiles_are_rejected(self) -> None:
        revoked = self.catalog()
        revoked.revoke(PROFILE_ID, PROFILE_VERSION)
        cases = (
            ("profile_not_verified", self.catalog(_profile(status="draft", evidence=[])), _device(), PROFILE_VERSION),
            ("profile_not_verified", self.catalog(_profile(status="draft")), _device(), PROFILE_VERSION),
            ("profile_not_verified", revoked, _device(), PROFILE_VERSION),
            ("unknown_profile", self.catalog(), _device(), "9.9.9"),
            ("invalid_device", self.catalog(), {}, PROFILE_VERSION),
            ("device_not_authorized", self.catalog(), _device(ownership="third_party"), PROFILE_VERSION),
            ("incompatible_device", self.catalog(), _device(model="Otro"), PROFILE_VERSION),
        )
        for reason, catalog, device, version in cases:
            with self.subTest(reason=reason):
                self.assert_rejected(reason, self.builder.generate_project, catalog, device, PROFILE_ID, version,
                                     _options())

    def test_the_catalog_is_not_trusted_blindly(self) -> None:
        unsafe = _profile(actions=[_action(action="run.shell")])
        broken = _profile(profile_id="../escape")
        cases = (
            ("missing_evidence", _profile(evidence=[])),
            ("profile_not_verified", _profile(status="draft")),
            ("unsafe_action", unsafe),
            ("invalid_profile", broken),
            ("invalid_profile", {"status": "verified"}),
            ("invalid_profile", None),
        )
        for reason, profile in cases:
            with self.subTest(reason=reason):
                self.assert_rejected(reason, self.builder.generate_project, _Catalog(profile), _device(), PROFILE_ID,
                                     PROFILE_VERSION, _options())

    def test_invalid_options(self) -> None:
        cases: list[tuple[str, Any]] = [
            ("invalid_options", None),
            ("invalid_options", {}),
            ("invalid_options", _options(output="../x")),
            ("unknown_template", _options(template="java_native")),
            ("unknown_template", _options(template=["python_controller"])),
        ]
        cases += [("invalid_options", _options(version=value))
                  for value in (None, "", "1", "1.0", "01.0.0", "1.0.0\n", "1.0.0-${x}")]
        for reason, options in cases:
            with self.subTest(reason=reason, options=options):
                self.assert_rejected(reason, self.builder.generate_project, self.catalog(), _device(), PROFILE_ID,
                                     PROFILE_VERSION, options)


class InjectionContractTests(_Case):
    def test_unsafe_identifiers_and_names_are_rejected(self) -> None:
        for template in TEMPLATES:
            for app_id in UNSAFE_APP_IDS:
                with self.subTest(template=template, app_id=app_id):
                    self.assert_rejected("unsafe_identifier", self.generate, template=template, app_id=app_id)
            for app_name in UNSAFE_APP_NAMES:
                with self.subTest(template=template, app_name=app_name):
                    self.assert_rejected("unsafe_text", self.generate, template=template, app_name=app_name)
        for app_name in ("A", "Señal Ñandú_2.0-beta", "a" * 50):
            with self.subTest(app_name=app_name):
                self.generate(template="kotlin_declarative", app_name=app_name)

    def test_profile_text_never_reaches_source_files(self) -> None:
        device = _device(model=HOSTILE_MODEL, firmware="'; System.exit(0) //")
        for template in TEMPLATES:
            with self.subTest(template=template):
                clean = self.generate(template=template)["files"]
                hostile = self.generate(_hostile_profile(), device, template=template)["files"]
                document = PROFILE_PATHS[template]
                self.assertEqual({path: text for path, text in hostile.items() if path != document},
                                 {path: text for path, text in clean.items() if path != document})
                decoded = json.loads(hostile[document])
                self.assertEqual(decoded["compatibility"]["models"], [HOSTILE_MODEL])
                self.assertIn(HOSTILE_LABEL, [item["label"] for item in decoded["actions"]])
                self.assertTrue(hostile[document].isascii())
                self.assertEqual(hostile[document].count("\n"), 1)

    def test_secret_shaped_values_are_not_generated(self) -> None:
        profile = _profile()
        profile["compatibility"]["models"] = [FAKE_SECRET]
        self.assert_rejected("secret_detected", self.generate, profile, _device(model=FAKE_SECRET))
        self.assert_rejected("secret_detected", self.generate, app_name=FAKE_SECRET)


class DeterminismContractTests(_Case):
    def test_same_inputs_give_identical_bytes(self) -> None:
        for template in TEMPLATES:
            with self.subTest(template=template):
                first, second = self.generate(template=template), self.generate(template=template)
                self.assertEqual(first, second)
                self.assertEqual(first["manifest_sha256"],
                                 hashlib.sha256(_canonical(first["manifest"])).hexdigest())

    def test_order_clock_and_device_do_not_matter(self) -> None:
        reordered = _profile()
        reordered["actions"].reverse()
        reordered["evidence"].reverse()
        for values in reordered["compatibility"].values():
            values.reverse()
        for item in reordered["evidence"]:
            item.update(reviewed_at=1_900_000_000, reviewed_by="otra persona")
        device = _device(device_id="dev-fedcba9876543210", model="Sensor B", platform="android")
        for template in TEMPLATES:
            with self.subTest(template=template):
                expected = self.generate(template=template)
                with mock.patch("time.time", return_value=4_000_000_000.0), \
                        mock.patch("time.time_ns", return_value=4_000_000_000_000_000_000):
                    actual = self.generate(reordered, device, template=template)
                self.assertEqual(actual, expected)
                for text in actual["files"].values():
                    self.assertNotIn("dev-fedcba9876543210", text)
                    self.assertNotIn(str(Path.cwd()), text)

    def test_meaningful_changes_change_the_hash(self) -> None:
        relabelled = _profile()
        relabelled["actions"][0]["label"] = "Otro nivel"
        hashes = [
            self.generate()["manifest_sha256"],
            self.generate(relabelled)["manifest_sha256"],
            self.generate(template="kotlin_declarative")["manifest_sha256"],
            self.generate(app_id="org.example.other")["manifest_sha256"],
            self.generate(app_name="Otro nombre")["manifest_sha256"],
            self.generate(version="1.0.1")["manifest_sha256"],
        ]
        self.assertEqual(len(set(hashes)), len(hashes))


class ExportContractTests(_Case):
    def assert_nothing_written(self, reason: str, project: Any) -> None:
        destination = self.root / "out" / "project"
        self.assert_rejected(reason, self.builder.export_project, project, destination)
        self.assertEqual(list(self.root.rglob("*")), [])

    def test_export_is_byte_exact_and_verifiable(self) -> None:
        for template in TEMPLATES:
            with self.subTest(template=template):
                project = self.generate(template=template, app_name="Señal")
                first, second = self.root / template / "a", self.root / template / "b"
                second.mkdir(parents=True)
                receipt = self.builder.export_project(project, first)
                self.builder.export_project(project, second)
                self.assertEqual(set(receipt), set(EXPORT_FIELDS))
                self.assertEqual(Path(receipt["destination"]).resolve(), first)
                self.assertEqual(Path(receipt["manifest_path"]).resolve(), first / "hefesto-manifest.json")
                self.assertEqual(receipt["manifest_sha256"], project["manifest_sha256"])
                self.assertEqual(receipt["files"], sorted(project["files"]))
                self.assertIs(receipt["installed"], False)
                expected = {path: text.encode("utf-8") for path, text in project["files"].items()}
                expected["hefesto-manifest.json"] = _canonical(project["manifest"])
                self.assertEqual(self.tree_of(first), expected)
                self.assertEqual(self.tree_of(second), expected)
                self.assertEqual(self.builder.verify_export(first, project["manifest_sha256"]),
                                 project["manifest_sha256"])

    def test_tampering_is_detected(self) -> None:
        project = self.generate()
        expected = project["manifest_sha256"]
        changes: tuple[tuple[str, Callable[[Path], Any]], ...] = (
            ("modified", lambda base: (base / "controller.py").write_bytes(b"changed\n")),
            ("missing", lambda base: (base / "README.md").unlink()),
            ("extra", lambda base: (base / "release.jks").write_bytes(b"x")),
            ("no manifest", lambda base: (base / "hefesto-manifest.json").unlink()),
            ("bad manifest", lambda base: (base / "hefesto-manifest.json").write_bytes(b"{")),
        )
        for name, change in changes:
            with self.subTest(change=name):
                destination = self.root / name
                self.builder.export_project(project, destination)
                change(destination)
                self.assert_rejected("integrity_mismatch", self.builder.verify_export, destination, expected)
        intact = self.root / "intact"
        self.builder.export_project(project, intact)
        self.assert_rejected("integrity_mismatch", self.builder.verify_export, intact, OTHER_SHA)
        self.assert_rejected("invalid_destination", self.builder.verify_export, self.root / "absent", expected)

    def test_existing_content_is_never_overwritten(self) -> None:
        project = self.generate()
        destination = self.root / "busy"
        destination.mkdir()
        (destination / "mine.txt").write_bytes(b"keep")
        self.assert_rejected("destination_not_empty", self.builder.export_project, project, destination)
        self.assertEqual(self.tree_of(destination), {"mine.txt": b"keep"})
        blocker = self.root / "blocker"
        blocker.write_bytes(b"keep")
        self.assert_rejected("invalid_destination", self.builder.export_project, project, blocker)
        self.assertEqual(blocker.read_bytes(), b"keep")

    def test_symlink_destination_is_refused(self) -> None:
        target = self.root / "target"
        target.mkdir()
        link = self.root / "link"
        try:
            os.symlink(target, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("el sistema no permite crear enlaces simbólicos")
        self.assert_rejected("invalid_destination", self.builder.export_project, self.generate(), link)
        self.assertEqual(list(target.iterdir()), [])

    def test_unsafe_paths_write_nothing(self) -> None:
        project = self.generate()
        for path in UNSAFE_PATHS:
            with self.subTest(path=path):
                self.assert_nothing_written("unsafe_path", _reseal(project, {**project["files"], path: "x\n"}))

    def test_keys_binaries_and_secrets_are_never_exported(self) -> None:
        project = self.generate()
        for path in FORBIDDEN_FILES:
            with self.subTest(path=path):
                self.assert_nothing_written("forbidden_artifact",
                                            _reseal(project, {**project["files"], path: "x\n"}))
        leaked = {**project["files"], "README.md": f"{FAKE_SECRET}\n"}
        self.assert_nothing_written("secret_detected", _reseal(project, leaked))

    def test_malformed_projects_are_rejected(self) -> None:
        project = self.generate()
        files = project["files"]
        without_readme = {path: text for path, text in files.items() if path != "README.md"}
        policy = {**ARTIFACT_POLICY, "auto_install": True}
        cases = (
            None,
            {},
            {**project, "install": True},
            {**project, "files": list(files)},
            {**project, "files": {**files, "README.md": b"bytes\n"}},
            {**project, "app_id": "org.example.other"},
            _reseal(project, {**files, "README.md": "a\r\n"}),
            _reseal(project, files, policy=policy),
            _reseal(project, files, template="java_native"),
            _reseal(project, {**files, "extra.txt": "x\n"}),
            _reseal(project, without_readme),
        )
        for index, case in enumerate(cases):
            with self.subTest(case=index):
                self.assert_nothing_written("invalid_project", case)

    def test_inconsistent_hashes_are_rejected(self) -> None:
        project = self.generate()
        files = project["files"]
        cases = (
            {**project, "files": {**files, "controller.py": "changed\n"}},
            {**project, "files": {**files, "extra.txt": "x\n"}},
            {**project, "manifest_sha256": OTHER_SHA},
        )
        for index, case in enumerate(cases):
            with self.subTest(case=index):
                self.assert_nothing_written("integrity_mismatch", case)


class ToolchainContractTests(_Case):
    def sdk(self, name: str = "sdk") -> Path:
        base = self.root / name
        (base / "platforms" / "android-34").mkdir(parents=True)
        (base / "build-tools" / "34.0.0").mkdir(parents=True)
        return base

    def finder(self, *missing: str) -> Callable[[str], str | None]:
        def which(name: str) -> str | None:
            self.assertIn(name, ("java", "javac", "gradle"))
            return None if name in missing else str(self.root / "bin" / name)
        return which

    def test_complete_and_missing_toolchains(self) -> None:
        environ = {"ANDROID_HOME": str(self.sdk())}
        complete = self.builder.detect_toolchain(which=self.finder(), environ=environ)
        self.assertEqual(set(complete), set(TOOLCHAIN_FIELDS))
        self.assertEqual(set(complete["components"]), set(COMPONENTS))
        self.assertTrue(all(set(item) == set(COMPONENT_FIELDS) and item["available"] is True
                            for item in complete["components"].values()))
        self.assertEqual((complete["complete"], complete["missing"]), (True, []))
        partial = self.builder.detect_toolchain(which=self.finder("gradle", "javac"), environ={})
        self.assertEqual((partial["complete"], partial["missing"]), (False, ["javac", "gradle", "android_sdk"]))
        self.assertEqual(partial["components"]["gradle"], {"available": False, "path": None})

    def test_relative_paths_and_errors_count_as_missing(self) -> None:
        def broken(name: str) -> str:
            raise OSError("fixture")

        for which in (broken, lambda name: f"./{name}"):
            result = self.builder.detect_toolchain(which=which, environ={"ANDROID_HOME": "sdk"})
            self.assertEqual(result["missing"], list(COMPONENTS))

    def test_android_sdk_layout_and_variable_order(self) -> None:
        empty = self.root / "empty"
        (empty / "platforms").mkdir(parents=True)
        good, other = self.sdk(), self.sdk("other")
        cases = (
            ({"ANDROID_HOME": str(empty)}, None),
            ({"ANDROID_HOME": str(self.root / "absent")}, None),
            ({"ANDROID_SDK_ROOT": str(good)}, good),
            ({"ANDROID_HOME": str(empty), "ANDROID_SDK_ROOT": str(good)}, good),
            ({"ANDROID_HOME": str(good), "ANDROID_SDK_ROOT": str(other)}, good),
        )
        for environ, expected in cases:
            with self.subTest(environ=environ):
                sdk = self.builder.detect_toolchain(which=self.finder(), environ=environ)["components"]["android_sdk"]
                self.assertEqual(sdk, {"available": expected is not None,
                                       "path": None if expected is None else str(expected)})
        with mock.patch.dict(os.environ, {"ANDROID_HOME": str(good), "ANDROID_SDK_ROOT": ""}):
            self.assertIs(self.builder.detect_toolchain(which=self.finder())["complete"], True)


class BuildPlanContractTests(_Case):
    def plan(self, toolchain: dict[str, Any], platform: str = "android", pcs: Any = (),
             template: str = "kotlin_declarative") -> dict[str, Any]:
        project = self.generate(template=template)
        plan = self.builder.plan_build(project, toolchain, platform, authorized_pcs=pcs)
        self.assertEqual(set(plan), set(PLAN_FIELDS))
        self.assertEqual((plan["manifest_sha256"], plan["platform"]), (project["manifest_sha256"], platform))
        self.assertEqual(tuple(plan["steps"]), BUILD_STEPS[plan["mode"]])
        self.assertIs(plan["executes"], False)
        self.assertIs(plan["requires_confirmation"], True)
        self.assertEqual(plan["install"], INSTALL_POLICY)
        return plan

    def test_local_build_when_the_toolchain_is_complete(self) -> None:
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                plan = self.plan(_toolchain(), platform, [_pc()])
                self.assertEqual((plan["mode"], plan["missing"], plan["reasons"], plan["delegate"]),
                                 ("local", [], [], None))

    def test_python_controller_needs_no_build(self) -> None:
        plan = self.plan(_toolchain(*COMPONENTS), template="python_controller")
        self.assertEqual((plan["mode"], plan["missing"], plan["reasons"], plan["delegate"]),
                         ("no_build_required", [], [], None))

    def test_mobile_without_compiler_delegates_to_an_authorized_pc(self) -> None:
        pcs = [_pc(node_id="pc-b", platform="linux"), _pc(node_id="pc-a"), _pc(node_id="pc-0", authorized=False)]
        for order in (pcs, list(reversed(pcs))):
            plan = self.plan(_toolchain("gradle", "android_sdk"), "android", order)
            self.assertEqual((plan["mode"], plan["missing"], plan["reasons"]),
                             ("delegate_pc", ["gradle", "android_sdk"], ["toolchain_incomplete"]))
            self.assertEqual(plan["delegate"], {"node_id": "pc-a", "platform": "windows"})
            self.assertEqual(set(plan["delegate"]), set(DELEGATE_FIELDS))

    def test_blocked_without_an_authorized_pc(self) -> None:
        ineligible = (
            [],
            [_pc(authorized=False)],
            [_pc(ownership="third_party")],
            [_pc(platform="android")],
            [_pc(components=["java", "javac"])],
        )
        for pcs in ineligible:
            with self.subTest(pcs=pcs):
                plan = self.plan(_toolchain("gradle"), "android", pcs)
                self.assertEqual((plan["mode"], plan["missing"], plan["delegate"]), ("blocked", ["gradle"], None))
                self.assertEqual(tuple(plan["reasons"]), BLOCK_REASONS)

    def test_invalid_inputs(self) -> None:
        project = self.generate(template="kotlin_declarative")
        lying = {**_toolchain("gradle"), "complete": True}
        pathless = _toolchain()
        pathless["components"]["java"] = {"available": True, "path": None}
        for toolchain in (None, {}, lying, pathless, {**_toolchain("gradle"), "missing": []}):
            with self.subTest(toolchain=toolchain):
                self.assert_rejected("invalid_toolchain", self.builder.plan_build, project, toolchain, "android")
        for platform in ("ios", "", None):
            self.assert_rejected("invalid_platform", self.builder.plan_build, project, _toolchain(), platform)
        for pcs in (None, "pc-a", [None], [{}], [_pc(command="build")], [_pc(authorized="yes")],
                    [_pc(node_id="../pc")], [_pc(node_id="pc;id")], [_pc(components="java")]):
            with self.subTest(pcs=pcs):
                self.assert_rejected("invalid_pc", self.builder.plan_build, project, _toolchain(), "android", pcs)
        tampered = {**project, "manifest_sha256": OTHER_SHA}
        self.assert_rejected("integrity_mismatch", self.builder.plan_build, tampered, _toolchain(), "android")


class InstallContractTests(_Case):
    def decide(self, artifact: Any, confirmation: Any = None) -> dict[str, Any]:
        result = self.builder.evaluate_install(artifact, confirmation)
        self.assertEqual(set(result), set(INSTALL_FIELDS))
        self.assertIn(result["decision"], INSTALL_DECISIONS)
        self.assertIs(result["executes"], False)
        self.assertIs(result["automatic"], False)
        self.assertIs(result["requires_native_confirmation"], True)
        return result

    def test_install_is_blocked_without_native_confirmation(self) -> None:
        for confirmation in (None, {}, True, _confirmation(confirmed=False), _confirmation(confirmed=1),
                             _confirmation(confirmed_by="  "), _confirmation(silent=True)):
            with self.subTest(confirmation=confirmation):
                result = self.decide(ARTIFACT_SHA, confirmation)
                self.assertEqual((result["decision"], result["reasons"]), ("blocked", ["missing_confirmation"]))
        cases: tuple[tuple[dict[str, Any], list[str]], ...] = (
            ({"artifact_sha256": OTHER_SHA}, ["artifact_mismatch"]),
            ({"method": "adb_install"}, ["non_native_confirmation"]),
            ({"method": "telegram", "artifact_sha256": OTHER_SHA},
             ["artifact_mismatch", "non_native_confirmation"]),
        )
        for changes, reasons in cases:
            with self.subTest(changes=changes):
                result = self.decide(ARTIFACT_SHA, _confirmation(**changes))
                self.assertEqual((result["decision"], result["reasons"]), ("blocked", reasons))
        for artifact in (None, "", "abc", ARTIFACT_SHA.upper()):
            with self.subTest(artifact=artifact):
                self.assertEqual(self.decide(artifact, _confirmation())["reasons"], ["invalid_artifact"])

    def test_confirmation_only_enables_the_native_prompt(self) -> None:
        result = self.decide(ARTIFACT_SHA, _confirmation())
        self.assertEqual((result["decision"], result["reasons"]), ("eligible_native_prompt", []))


class SafetyContractTests(_Case):
    def test_module_cannot_spawn_or_connect(self) -> None:
        sources = sorted(PACKAGE.rglob("*.py"))
        self.assertTrue(sources)
        for source in sources:
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
                names: list[str] = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    names = [node.module or ""]
                self.assertEqual([name for name in names if name.split(".")[0] in FORBIDDEN_IMPORTS], [], source.name)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    self.assertNotIn(node.func.id, FORBIDDEN_CALLS, source.name)
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, FORBIDDEN_ATTRIBUTES, source.name)

    def test_whole_flow_is_offline_and_never_spawns(self) -> None:
        trap = AssertionError("operación no permitida")
        with mock.patch("subprocess.Popen", side_effect=trap), mock.patch("os.system", side_effect=trap), \
                mock.patch("socket.socket", side_effect=trap):
            project = self.generate(template="kotlin_declarative")
            self.builder.export_project(project, self.root / "project")
            toolchain = self.builder.detect_toolchain(which=lambda name: None, environ={})
            plan = self.builder.plan_build(project, toolchain, "android", [_pc()])
        self.assertEqual(plan["mode"], "delegate_pc")
        exported = self.tree_of(self.root / "project")
        self.assertFalse([path for path in exported
                          if guard.is_protected(path) or path.lower().endswith(FORBIDDEN_SUFFIXES)])


class DescriptorContractTests(_Case):
    def test_manifest_is_valid_and_bounded(self) -> None:
        manifest = self.builder.tool_manifest()
        schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
        self.assertTrue(_matches(manifest, schema, schema))
        self.assertEqual(manifest["id"], "codegen.app")
        self.assertIs(manifest["allows_arbitrary_shell"], False)
        self.assertEqual(manifest["network_requirements"], {"mode": "none", "hosts": []})
        self.assertEqual(manifest["effects"], ["filesystem_write"])
        self.assertEqual({item["scope"] for item in manifest["permissions"]}, {"filesystem.write"})
        self.assertLessEqual({"android", "linux", "windows"}, set(manifest["platforms"]))
        self.assertIn(manifest["risk_level"], ("low", "medium"))
        self.assertEqual(manifest["verification"],
                         {"method": "contract_test", "reference": "tests/test_app_codegen.py"})

    def test_registry_registration(self) -> None:
        registry = core_registry.InMemoryCapabilityRegistry()
        registered = self.builder.register_tool(registry)
        self.assertEqual(registered, self.builder.tool_manifest())
        self.assertEqual(registry.get("codegen.app"), registered)


if __name__ == "__main__":
    unittest.main()
