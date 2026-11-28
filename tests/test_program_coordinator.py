"""Contratos de la Fase 74: coordinador maestro multirrepositorio, `hefesto program` (TASK-7401).

Un manifiesto `program.toml` describe un programa que cruza varios repositorios (aquí `Hefesto` y `Prometeo`): cada
repositorio fija su base y la versión del contrato que consume, y las tareas forman un único grafo sin ciclos con
dependencias dentro de un repositorio y entre repositorios. El coordinador valida el grafo, elige el siguiente lote,
registra intentos y evidencia y escribe un informe. No ejecuta tareas, no usa la red, no toca git y no modifica los
repositorios: solo escribe bajo `<project>/.hefesto/program/`. El manifiesto y el estado son dato, no instrucción.

Límites honestos: la validación de referencias es sintáctica y offline (no comprueba que el commit o el tag existan);
la detección de secretos es la de `guard.find_secrets` más una lista de nombres de fichero sensibles, no una garantía;
las funciones de estado no coordinan escritores simultáneos (un solo coordinador por programa). Esta fase no define un
canal para conceder aprobaciones: `approved` lo aporta quien llama a la API, la CLI no tiene ninguna opción para
aprobar y el estado en disco nunca concede una aprobación, así que una tarea con `requires_approval` queda bloqueada.

API que fijan estos tests (todo en `hefesto/program.py`, TASK-7402)

Constantes
- `SCHEMA_VERSION == 1`; otra versión (o su ausencia) en manifiesto o estado → HefestoError `EXIT_INPUT`.
- `MANIFEST_PATH == "docs/program/program.toml"` (ruta relativa al proyecto).
- `MANIFEST_KEYS == ("schema_version", "id", "title", "repos", "tasks")`.
- `REPO_KEYS == ("remote", "base_ref", "pinned_core_version")`.
- `TASK_KEYS == ("id", "repo", "title", "depends_on", "scope", "out_of_scope", "budget", "requires_approval",
  "requires_hardware")`.
- `BUDGET_KEYS == ("max_attempts", "max_minutes", "max_cost_eur")`.
- `TASK_STATUSES == ("pending", "running", "done", "failed")`.
- `BLOCK_REASONS == ("failed", "dependency", "approval", "hardware")`, en orden de precedencia.
- `BATCH_KEYS == ("ready", "running", "blocked")`.
- `STATE_KEYS == ("schema_version", "program", "tasks")`.
- `TASK_STATE_KEYS == ("repo", "status", "attempts", "run_id", "evidence", "failures")`.
- `FAILURE_KEYS == ("run_id", "error", "transient")`.
- `EVIDENCE_KEYS == ("run_id", "repo", "base_ref", "pinned_core_version", "summary", "artifacts", "recorded_at")`.

Manifiesto
- `validate_manifest(data) -> dict`: valida el TOML ya analizado y devuelve una copia normalizada (claves en el orden
  de las constantes, `depends_on` y `requires_hardware` con `[]` por defecto, tareas en el orden declarado). No
  modifica `data`. Cualquier clave desconocida o ausente (salvo esas dos) → `EXIT_INPUT`.
  - `repos`: al menos uno; `remote` con forma `propietario/nombre`.
  - `base_ref`: solo un commit completo (40 hexadecimales en minúscula) o un tag SemVer con prefijo `v`. Se rechazan
    `main`, `HEAD`, ramas, refs remotas, SHA abreviados, versiones parciales y rangos. Un repositorio sin commits usa
    el SHA del árbol vacío de git.
  - `pinned_core_version`: SemVer 2.0.0 estricto, sin prefijo `v`, sin rangos ni comodines.
  - Tareas: al menos una; `id` único en todo el programa (`[A-Za-z0-9][A-Za-z0-9_-]*`); `repo` declarado en `repos`;
    `title`, `scope` y `out_of_scope` texto no vacío; `requires_approval` booleano; `requires_hardware` lista de
    nombres; `depends_on` lista de ids sin repetir, del mismo o de otro repositorio.
  - `budget`: `max_attempts` y `max_minutes` enteros >= 1; `max_cost_eur` número finito >= 0; un coste mayor que 0
    exige `requires_approval = true` (ADR-04).
  - Dependencia inexistente → `EXIT_INPUT` que la nombra; ciclo (también de una tarea consigo misma o entre
    repositorios) → `EXIT_INPUT` cuyo mensaje contiene «ciclo» y los ids implicados.
  - Un secreto en cualquier texto → `EXIT_BLOCKED` sin repetirlo en el mensaje.
- `load_manifest(path) -> dict`: lee el TOML con `tomllib` y aplica `validate_manifest`; fichero ausente o TOML mal
  formado → `EXIT_INPUT`.

Estado y selección
- `state_path(project) -> Path`: `<project>/.hefesto/program/state.json`. El fichero guarda el estado completo
  (`STATE_KEYS`, con un registro por tarea del manifiesto, también las no iniciadas).
- `load_state(project, manifest) -> dict`: un registro por tarea del manifiesto (las nuevas, `pending` con 0
  intentos, `run_id` y `evidence` en `None` y `failures == []`). Leer no escribe nada. JSON corrupto, claves o
  estados desconocidos (incluida cualquier marca de aprobación) → `EXIT_INPUT`; otro programa, o una tarea que cambió
  de repositorio → `EXIT_CONFLICT` (nunca se mezclan estados entre repositorios); secretos o rutas no permitidas en el
  estado → `EXIT_BLOCKED`. En ningún caso se sobrescribe el fichero rechazado.
- `next_batch(manifest, state, *, hardware=(), approved=()) -> dict`: función pura. `ready` son todas las tareas
  `pending` con dependencias `done`, aprobación (si la exigen) y todo su hardware disponible, en el orden del
  manifiesto; `running` las que están en curso; `blocked` es `{id: motivo}` para el resto no terminadas, con el primer
  motivo de `BLOCK_REASONS` que aplique. Una tarea bloqueada no detiene las independientes.

Transiciones: atómicas (`util.atomic_write_json`, estado y evidencia en la misma escritura) e idempotentes
- Todas devuelven el registro de la tarea. Tarea desconocida o `run_id` vacío → `EXIT_INPUT`.
- `start_task(project, manifest, task_id, run_id, *, hardware=(), approved=())`: solo una tarea lista pasa a
  `running` y suma un intento; bloqueada o ya `failed` → `EXIT_BLOCKED`. Repetir la llamada con el `run_id` en curso
  (o con el que la completó) no cambia nada. Otro `run_id` sobre una tarea `running` o `done`, o un `run_id` que ya
  falló → `EXIT_CONFLICT`.
- `complete_task(project, manifest, task_id, run_id, evidence)`: `evidence` es exactamente `{"summary": str,
  "artifacts": [rutas]}`; exige `running` con ese `run_id` (si no, `EXIT_CONFLICT`) y la deja `done` con
  `EVIDENCE_KEYS`. Repetirla con la misma evidencia no escribe nada; con otra → `EXIT_CONFLICT`.
- `fail_task(project, manifest, task_id, run_id, error, *, transient)`: exige `running` con ese `run_id`; añade el
  fallo y la tarea vuelve a `pending` si es transitorio y quedan intentos, o queda `failed`. Repetir el mismo fallo no
  cambia nada; el mismo `run_id` con otros datos → `EXIT_CONFLICT`.
- Si la escritura falla, la excepción se propaga, el estado anterior queda intacto, no quedan temporales y repetir la
  llamada aplica el efecto una sola vez.

Rutas y secretos
- Los `artifacts` son rutas relativas dentro del repositorio de la tarea: absolutas, con unidad, con `..`, con `~` o
  vacías → `EXIT_INPUT`. Ficheros sensibles (`.env*`, `*.pem`, `*.key`, `id_*`) o secretos en `run_id`, `summary`,
  `artifacts` o `error` → `EXIT_BLOCKED` sin escribir nada y sin repetir el secreto.

Informe
- `report_path(project) -> Path`: `<project>/.hefesto/program/report.md`.
- `render_report(manifest, state, *, hardware=(), approved=()) -> str`: Markdown determinista (sin hora actual ni
  rutas absolutas) con programa, repositorios, `base_ref`, versión fijada, estado de cada tarea y motivo de bloqueo.
- `sync_report(project, manifest, *, hardware=(), approved=()) -> Path`: valida el estado con `load_state` y escribe
  el informe de forma atómica; si el estado se rechaza, no escribe nada.

CLI (`hefesto/cli.py`)
- `hefesto program validate [--manifest RUTA]`.
- `hefesto program status [--manifest RUTA] [--json]`: solo lectura; JSON con `program`, `repos`, `tasks`, `ready`,
  `running` y `blocked`.
- `hefesto program next [--manifest RUTA] [--hardware NOMBRE ...] [--json]`: solo lectura; JSON con `BATCH_KEYS`.
  `--hardware` es repetible.
- `hefesto program sync-report [--manifest RUTA]`: escribe el informe e imprime su ruta.
- `--manifest` es relativo al proyecto (por defecto `MANIFEST_PATH`) y no puede salir de él → `EXIT_INPUT`.
- No existen `hefesto program approve`, `--approved` ni `--yes`.
"""

from __future__ import annotations

import ast
import copy
import json
import os
import re
import sys
import tomllib
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from hefesto import guard
from hefesto.util import EXIT_BLOCKED, EXIT_CONFLICT, EXIT_INPUT, HefestoError
from tests.helpers import ROOT, HefestoTestCase

SCHEMA_VERSION = 1
MANIFEST_PATH = "docs/program/program.toml"
MANIFEST_KEYS = ("schema_version", "id", "title", "repos", "tasks")
REPO_KEYS = ("remote", "base_ref", "pinned_core_version")
TASK_KEYS = ("id", "repo", "title", "depends_on", "scope", "out_of_scope", "budget", "requires_approval",
             "requires_hardware")
BUDGET_KEYS = ("max_attempts", "max_minutes", "max_cost_eur")
TASK_STATUSES = ("pending", "running", "done", "failed")
BLOCK_REASONS = ("failed", "dependency", "approval", "hardware")
BATCH_KEYS = ("ready", "running", "blocked")
STATE_KEYS = ("schema_version", "program", "tasks")
TASK_STATE_KEYS = ("repo", "status", "attempts", "run_id", "evidence", "failures")
FAILURE_KEYS = ("run_id", "error", "transient")
EVIDENCE_KEYS = ("run_id", "repo", "base_ref", "pinned_core_version", "summary", "artifacts", "recorded_at")

HEFESTO_SHA = "150a3376865b2696a63babf2d4602fc327d643e3"
EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
HARDWARE = "android-device"

MANIFEST_TOML = f'''schema_version = 1
id = "programa-prueba"
title = "Programa de prueba"

[repos.Hefesto]
remote = "propietario/Hefesto"
base_ref = "{HEFESTO_SHA}"
pinned_core_version = "0.1.0"

[repos.Prometeo]
remote = "propietario/Prometeo"
base_ref = "v0.1.0"
pinned_core_version = "0.1.0"

[[tasks]]
id = "H-CONTRACT"
repo = "Hefesto"
title = "Publicar contratos"
scope = "Esquemas del contrato"
out_of_scope = "Aplicación Android"
requires_approval = false
budget = {{ max_attempts = 2, max_minutes = 60, max_cost_eur = 0 }}

[[tasks]]
id = "H-CORE"
repo = "Hefesto"
title = "Extraer núcleo"
depends_on = ["H-CONTRACT"]
scope = "Interfaces puras"
out_of_scope = "Cambios de CLI"
requires_approval = false
budget = {{ max_attempts = 3, max_minutes = 90, max_cost_eur = 0 }}

[[tasks]]
id = "P-APP"
repo = "Prometeo"
title = "Esqueleto de la aplicación"
depends_on = ["H-CONTRACT"]
scope = "Proyecto Kotlin"
out_of_scope = "Publicación"
requires_approval = false
budget = {{ max_attempts = 3, max_minutes = 90, max_cost_eur = 0 }}

[[tasks]]
id = "P-DEVICE"
repo = "Prometeo"
title = "Prueba en dispositivo"
depends_on = ["H-CONTRACT"]
scope = "Pruebas instrumentadas"
out_of_scope = "Dispositivos ajenos"
requires_approval = false
requires_hardware = ["{HARDWARE}"]
budget = {{ max_attempts = 3, max_minutes = 30, max_cost_eur = 0 }}

[[tasks]]
id = "P-CLOUD"
repo = "Prometeo"
title = "Proveedor en la nube"
scope = "Viabilidad del proveedor"
out_of_scope = "Cobros sin autorización"
requires_approval = true
budget = {{ max_attempts = 1, max_minutes = 30, max_cost_eur = 5.0 }}

[[tasks]]
id = "H-DOCS"
repo = "Hefesto"
title = "Documentación"
scope = "Documentos del programa"
out_of_scope = "Código"
requires_approval = false
budget = {{ max_attempts = 3, max_minutes = 30, max_cost_eur = 0 }}

[[tasks]]
id = "P-E2E"
repo = "Prometeo"
title = "Conformidad extremo a extremo"
depends_on = ["P-DEVICE", "H-CORE"]
scope = "Vectores compartidos"
out_of_scope = "Entrega"
requires_approval = false
budget = {{ max_attempts = 3, max_minutes = 60, max_cost_eur = 0 }}
'''

TASK_IDS = ("H-CONTRACT", "H-CORE", "P-APP", "P-DEVICE", "P-CLOUD", "H-DOCS", "P-E2E")

FLOATING_BASE_REFS = ("main", "master", "HEAD", "develop", "refs/heads/main", "origin/main", "latest", "v1", "v1.2",
                      "1.2.3", "150a337", HEFESTO_SHA.upper(), "v1.x", "main~1", "HEAD^", "")
BAD_CORE_VERSIONS = ("main", "HEAD", "latest", "v0.1.0", "0.1", "1", "01.0.0", "0.1.x", "^0.1.0", "~0.1.0",
                     ">=0.1.0", "*", "0.1.0 || 0.2.0", " 0.1.0", "")
GOOD_CORE_VERSIONS = ("0.1.0", "1.0.0-rc.1", "2.3.4+build.5")
OUTSIDE_PATHS = ("../fuera.txt", "a/../../fuera.txt", "..\\fuera.txt", "/etc/hosts", "C:/Windows/win.ini",
                 "C:\\temporal\\x", "~/notas.txt", "")
SENSITIVE_PATHS = (".env", "config/.env.local", "certs/server.pem", "release.key", "claves/id_rsa")
# Valores sintéticos construidos por partes: ningún literal del fichero es un secreto.
GH_TOKEN = "ghp_" + "A1b2" * 9
AWS_KEY = "AKIA" + "ABCDEFGH" * 2
SECRETS = (GH_TOKEN, AWS_KEY)
ARTIFACT = "contracts/v0.1.0/schema.json"
EVIDENCE = {"summary": "Contratos verificados", "artifacts": [ARTIFACT]}


def _program() -> Any:
    from hefesto import program

    return program


def raw_manifest() -> dict[str, Any]:
    return tomllib.loads(MANIFEST_TOML)


def raw_task(data: dict[str, Any], task_id: str) -> dict[str, Any]:
    return next(task for task in data["tasks"] if task["id"] == task_id)


# --- Integridad del propio contrato ------------------------------------------------------------------------------


class ContractDefinitionTests(unittest.TestCase):
    REQUIRED_CLASSES = {"ManifestTests": 9, "GraphTests": 4, "SelectionTests": 6, "StateTests": 11,
                        "PathAndSecretTests": 6, "ReportTests": 3, "CliTests": 7, "RealManifestTests": 1}
    API_NAMES = {"SCHEMA_VERSION", "MANIFEST_PATH", "MANIFEST_KEYS", "REPO_KEYS", "TASK_KEYS", "BUDGET_KEYS",
                 "TASK_STATUSES", "BLOCK_REASONS", "BATCH_KEYS", "STATE_KEYS", "TASK_STATE_KEYS", "FAILURE_KEYS",
                 "EVIDENCE_KEYS", "validate_manifest", "load_manifest", "state_path", "load_state", "next_batch",
                 "start_task", "complete_task", "fail_task", "report_path", "render_report", "sync_report"}

    def source(self) -> str:
        return Path(__file__).read_text(encoding="utf-8")

    def tree(self) -> ast.Module:
        return ast.parse(self.source())

    def doc(self) -> str:
        return ast.get_docstring(self.tree()) or ""

    def test_docstring_names_the_whole_api_and_cli(self) -> None:
        doc = self.doc()
        self.assertIn("hefesto/program.py", doc)
        for name in self.API_NAMES:
            with self.subTest(name=name):
                self.assertIn("`" + name, doc)
        for command in ("validate", "status", "next", "sync-report"):
            with self.subTest(command=command):
                self.assertIn("hefesto program " + command, doc)

    def test_docstring_is_honest_about_its_limits(self) -> None:
        doc = " ".join(self.doc().split())
        for phrase in ("Límites honestos", "sintáctica y offline", "no una garantía", "un solo coordinador",
                       "nunca concede una aprobación"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, doc)

    def test_every_behaviour_has_its_tests(self) -> None:
        classes = {n.name: n for n in self.tree().body if isinstance(n, ast.ClassDef)}
        for name, minimum in self.REQUIRED_CLASSES.items():
            with self.subTest(cls=name):
                self.assertIn(name, classes)
                tests = [f for f in classes[name].body if isinstance(f, ast.FunctionDef)
                         and f.name.startswith("test_")]
                self.assertGreaterEqual(len(tests), minimum)

    def test_tests_use_nothing_outside_the_documented_api(self) -> None:
        used = {node.attr for node in ast.walk(self.tree())
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "program" and not node.attr.startswith("__")}
        self.assertTrue(used, "los tests de comportamiento deben usar la API")
        self.assertEqual(used - self.API_NAMES, set())

    def test_implementation_is_imported_lazily(self) -> None:
        for node in self.tree().body:
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "hefesto.program")
                if node.module == "hefesto":
                    self.assertNotIn("program", [a.name for a in node.names])
            if isinstance(node, ast.Import):
                self.assertNotIn("hefesto.program", [a.name for a in node.names])

    def test_contract_is_offline_and_standard_library_only(self) -> None:
        source = self.source()
        self.assertNotIn("shell=" + "True", source)
        self.assertNotRegex(source, r"https?:" + r"//")
        allowed = set(sys.stdlib_module_names) | {"hefesto", "tests", "__future__"}
        for node in ast.walk(self.tree()):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            for name in names:
                with self.subTest(module=name):
                    self.assertIn(name.split(".")[0], allowed)
                    self.assertNotIn(name.split(".")[0], ("socket", "urllib", "http", "subprocess"))

    def test_manifest_fixture_is_a_coherent_multirepo_dag(self) -> None:
        data = raw_manifest()
        self.assertEqual(set(data["repos"]), {"Hefesto", "Prometeo"})
        self.assertEqual(tuple(task["id"] for task in data["tasks"]), TASK_IDS)
        repo_of = {task["id"]: task["repo"] for task in data["tasks"]}
        seen: set[str] = set()
        crossings: set[bool] = set()
        for task in data["tasks"]:  # el orden declarado ya es topológico: no hay ciclos
            self.assertLessEqual(set(task), set(TASK_KEYS))
            self.assertEqual(set(task["budget"]), set(BUDGET_KEYS))
            for dependency in task.get("depends_on", []):
                self.assertIn(dependency, seen)
                crossings.add(repo_of[dependency] != task["repo"])
            seen.add(task["id"])
        self.assertEqual(crossings, {True, False})  # dependencias intra e inter-repositorio
        self.assertTrue(raw_task(data, "P-CLOUD")["requires_approval"])
        self.assertEqual(raw_task(data, "P-DEVICE")["requires_hardware"], [HARDWARE])

    def test_hostile_fixtures_really_are_hostile(self) -> None:
        for secret in SECRETS:
            with self.subTest(secret=secret[:4]):
                self.assertTrue(guard.find_secrets(secret))
        self.assertEqual(guard.find_secrets(self.source()), [])
        self.assertEqual(guard.find_secrets(MANIFEST_TOML), [])
        semver = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?")
        for version in BAD_CORE_VERSIONS:
            with self.subTest(version=version):
                self.assertIsNone(semver.fullmatch(version))
        for version in GOOD_CORE_VERSIONS:
            with self.subTest(version=version):
                self.assertIsNotNone(semver.fullmatch(version))
        self.assertTrue(set(OUTSIDE_PATHS).isdisjoint(SENSITIVE_PATHS))

    def test_behaviour_tests_fail_for_the_right_reason(self) -> None:
        # Sin implementación, el fallo es un ImportError que nombra `program` (y no un error del contrato).
        try:
            _program()
        except ImportError as exc:
            self.assertIn("program", str(exc))


# --- Base común de los tests de comportamiento (TASK-7402) ------------------------------------------------------


class _ProgramCase(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.project.mkdir(parents=True, exist_ok=True)

    def manifest(self, data: dict[str, Any] | None = None) -> dict[str, Any]:
        return _program().validate_manifest(data or raw_manifest())

    def assertRejected(self, code: int, function: Any, *args: Any, **kwargs: Any) -> str:
        with self.assertRaises(HefestoError) as ctx:
            function(*args, **kwargs)
        self.assertEqual(ctx.exception.code, code, str(ctx.exception))
        return str(ctx.exception)

    def state(self, manifest: dict[str, Any]) -> dict[str, Any]:
        return _program().load_state(self.project, manifest)

    def stored(self) -> bytes | None:
        path = Path(_program().state_path(self.project))
        return path.read_bytes() if path.is_file() else None

    def finish(self, manifest: dict[str, Any], task_id: str, run_id: str, **kw: Any) -> dict[str, Any]:
        program = _program()
        program.start_task(self.project, manifest, task_id, run_id, **kw)
        return program.complete_task(self.project, manifest, task_id, run_id, copy.deepcopy(EVIDENCE))

    def files(self) -> list[str]:
        return sorted(p.relative_to(self.project).as_posix() for p in self.project.rglob("*") if p.is_file())


# --- Manifiesto ---------------------------------------------------------------------------------------------------


class ManifestTests(_ProgramCase):
    def test_constants_are_fixed(self) -> None:
        program = _program()
        self.assertEqual(program.SCHEMA_VERSION, SCHEMA_VERSION)
        self.assertEqual(program.MANIFEST_PATH, MANIFEST_PATH)
        self.assertEqual(tuple(program.MANIFEST_KEYS), MANIFEST_KEYS)
        self.assertEqual(tuple(program.REPO_KEYS), REPO_KEYS)
        self.assertEqual(tuple(program.TASK_KEYS), TASK_KEYS)
        self.assertEqual(tuple(program.BUDGET_KEYS), BUDGET_KEYS)
        self.assertEqual(tuple(program.TASK_STATUSES), TASK_STATUSES)
        self.assertEqual(tuple(program.BLOCK_REASONS), BLOCK_REASONS)
        self.assertEqual(tuple(program.BATCH_KEYS), BATCH_KEYS)
        self.assertEqual(tuple(program.STATE_KEYS), STATE_KEYS)
        self.assertEqual(tuple(program.TASK_STATE_KEYS), TASK_STATE_KEYS)
        self.assertEqual(tuple(program.FAILURE_KEYS), FAILURE_KEYS)
        self.assertEqual(tuple(program.EVIDENCE_KEYS), EVIDENCE_KEYS)

    def test_load_reads_a_multirepo_manifest_and_normalizes_it(self) -> None:
        path = self.project / "program.toml"
        path.write_text(MANIFEST_TOML, encoding="utf-8")
        manifest = _program().load_manifest(path)
        self.assertEqual(tuple(manifest), MANIFEST_KEYS)
        self.assertEqual(set(manifest["repos"]), {"Hefesto", "Prometeo"})
        for repo in manifest["repos"].values():
            self.assertEqual(tuple(repo), REPO_KEYS)
        self.assertEqual(tuple(task["id"] for task in manifest["tasks"]), TASK_IDS)
        for task in manifest["tasks"]:
            self.assertEqual(tuple(task), TASK_KEYS)
            self.assertEqual(tuple(task["budget"]), BUDGET_KEYS)
        first = manifest["tasks"][0]
        self.assertEqual((first["depends_on"], first["requires_hardware"]), ([], []))
        self.assertEqual(manifest, self.manifest())

    def test_validation_does_not_mutate_the_input(self) -> None:
        data = raw_manifest()
        original = copy.deepcopy(data)
        self.manifest(data)
        self.assertEqual(data, original)

    def test_missing_or_malformed_files_are_input_errors(self) -> None:
        program = _program()
        self.assertRejected(EXIT_INPUT, program.load_manifest, self.project / "falta.toml")
        path = self.project / "roto.toml"
        path.write_text("schema_version = [", encoding="utf-8")
        self.assertRejected(EXIT_INPUT, program.load_manifest, path)

    def test_floating_base_refs_are_rejected(self) -> None:
        program = _program()
        for ref in FLOATING_BASE_REFS:
            data = raw_manifest()
            data["repos"]["Prometeo"]["base_ref"] = ref
            with self.subTest(ref=ref):
                self.assertIn("base_ref", self.assertRejected(EXIT_INPUT, program.validate_manifest, data))
        for ref in (HEFESTO_SHA, EMPTY_TREE_SHA, "v1.2.3", "v1.2.3-rc.1"):
            data = raw_manifest()
            data["repos"]["Prometeo"]["base_ref"] = ref
            with self.subTest(ref=ref):
                self.assertEqual(self.manifest(data)["repos"]["Prometeo"]["base_ref"], ref)

    def test_core_version_must_be_strict_semver(self) -> None:
        program = _program()
        for version in (*BAD_CORE_VERSIONS, 1, None):
            data = raw_manifest()
            data["repos"]["Hefesto"]["pinned_core_version"] = version
            with self.subTest(version=version):
                message = self.assertRejected(EXIT_INPUT, program.validate_manifest, data)
                self.assertIn("pinned_core_version", message)
        for version in GOOD_CORE_VERSIONS:
            data = raw_manifest()
            data["repos"]["Hefesto"]["pinned_core_version"] = version
            with self.subTest(version=version):
                self.assertEqual(self.manifest(data)["repos"]["Hefesto"]["pinned_core_version"], version)

    def test_schema_repos_and_unknown_keys_are_strict(self) -> None:
        program = _program()
        mutations = {
            "versión": lambda d: d.update(schema_version=2),
            "sin versión": lambda d: d.pop("schema_version"),
            "clave raíz": lambda d: d.update(approved=True),
            "sin repos": lambda d: d.update(repos={}),
            "sin tareas": lambda d: d.update(tasks=[]),
            "clave de repo": lambda d: d["repos"]["Hefesto"].update(branch="main"),
            "repo sin base": lambda d: d["repos"]["Hefesto"].pop("base_ref"),
            "repo sin versión": lambda d: d["repos"]["Hefesto"].pop("pinned_core_version"),
            "remote": lambda d: d["repos"]["Hefesto"].update(remote="../Hefesto/x"),
            "errata": lambda d: raw_task(d, "H-DOCS").update(requires_aproval=True),
        }
        for label, mutate in mutations.items():
            data = raw_manifest()
            mutate(data)
            with self.subTest(case=label):
                self.assertRejected(EXIT_INPUT, program.validate_manifest, data)

    def test_task_fields_are_mandatory_and_typed(self) -> None:
        program = _program()
        for key in ("id", "repo", "title", "scope", "out_of_scope", "budget", "requires_approval"):
            data = raw_manifest()
            del raw_task(data, "H-DOCS")[key]
            with self.subTest(missing=key):
                self.assertRejected(EXIT_INPUT, program.validate_manifest, data)
        wrong = (("id", "con espacios"), ("id", "H-CORE"), ("repo", "Centuria"), ("title", " "), ("scope", ""),
                 ("out_of_scope", []), ("requires_approval", "false"), ("requires_hardware", HARDWARE),
                 ("depends_on", "H-CORE"), ("depends_on", ["H-CORE", "H-CORE"]), ("budget", 3))
        for key, value in wrong:
            data = raw_manifest()
            raw_task(data, "H-DOCS")[key] = value
            with self.subTest(key=key, value=value):
                self.assertRejected(EXIT_INPUT, program.validate_manifest, data)

    def test_budget_is_bounded_and_paid_work_needs_approval(self) -> None:
        program = _program()
        wrong = (("max_attempts", 0), ("max_attempts", True), ("max_attempts", 1.5), ("max_minutes", 0),
                 ("max_cost_eur", -1), ("max_cost_eur", float("inf")), ("max_cost_eur", float("nan")),
                 ("max_cost_eur", "0"), ("sin_limite", 1))
        for key, value in wrong:
            data = raw_manifest()
            raw_task(data, "H-DOCS")["budget"][key] = value
            with self.subTest(key=key, value=value):
                self.assertRejected(EXIT_INPUT, program.validate_manifest, data)
        data = raw_manifest()
        del raw_task(data, "H-DOCS")["budget"]["max_attempts"]
        self.assertRejected(EXIT_INPUT, program.validate_manifest, data)
        data = raw_manifest()
        raw_task(data, "P-CLOUD")["requires_approval"] = False  # coste sin aprobación
        self.assertRejected(EXIT_INPUT, program.validate_manifest, data)


# --- Grafo de dependencias ---------------------------------------------------------------------------------------


class GraphTests(_ProgramCase):
    def cycle(self, task_id: str, depends_on: list[str]) -> str:
        data = raw_manifest()
        raw_task(data, task_id)["depends_on"] = depends_on
        return self.assertRejected(EXIT_INPUT, _program().validate_manifest, data)

    def test_missing_dependencies_are_named(self) -> None:
        self.assertIn("H-FANTASMA", self.cycle("P-APP", ["H-FANTASMA"]))

    def test_self_dependency_is_a_cycle(self) -> None:
        message = self.cycle("H-DOCS", ["H-DOCS"])
        self.assertIn("ciclo", message.lower())
        self.assertIn("H-DOCS", message)

    def test_intra_repo_cycles_are_rejected(self) -> None:
        message = self.cycle("H-CONTRACT", ["H-CORE"])
        self.assertIn("ciclo", message.lower())
        for task_id in ("H-CONTRACT", "H-CORE"):
            self.assertIn(task_id, message)

    def test_inter_repo_cycles_are_rejected(self) -> None:
        message = self.cycle("H-CONTRACT", ["P-E2E"])
        self.assertIn("ciclo", message.lower())
        for task_id in ("H-CONTRACT", "P-E2E"):
            self.assertIn(task_id, message)

    def test_forward_references_without_cycles_are_valid(self) -> None:
        data = raw_manifest()
        data["tasks"].reverse()
        self.assertEqual([t["id"] for t in self.manifest(data)["tasks"]], list(reversed(TASK_IDS)))


# --- Selección determinista del siguiente lote -----------------------------------------------------------------


class SelectionTests(_ProgramCase):
    def batch(self, manifest: dict[str, Any], **kw: Any) -> dict[str, Any]:
        return _program().next_batch(manifest, self.state(manifest), **kw)

    def test_first_batch_lists_ready_and_blocked_with_reasons(self) -> None:
        batch = self.batch(self.manifest())
        self.assertEqual(tuple(batch), BATCH_KEYS)
        self.assertEqual(batch["ready"], ["H-CONTRACT", "H-DOCS"])
        self.assertEqual(batch["running"], [])
        self.assertEqual(batch["blocked"], {"H-CORE": "dependency", "P-APP": "dependency",
                                            "P-DEVICE": "dependency", "P-CLOUD": "approval",
                                            "P-E2E": "dependency"})

    def test_selection_is_pure_deterministic_and_ignores_state_order(self) -> None:
        program = _program()
        manifest = self.manifest()
        state = self.state(manifest)
        original = copy.deepcopy(state)
        shuffled = copy.deepcopy(state)
        shuffled["tasks"] = {key: shuffled["tasks"][key] for key in reversed(list(shuffled["tasks"]))}
        first = program.next_batch(manifest, state)
        self.assertEqual(program.next_batch(manifest, shuffled), first)
        self.assertEqual(program.next_batch(manifest, state), first)
        self.assertEqual(state, original)
        self.assertIsNone(self.stored())

    def test_hardware_and_approval_blocks_do_not_stop_independent_tasks(self) -> None:
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        batch = self.batch(manifest)
        self.assertEqual(batch["ready"], ["H-CORE", "P-APP", "H-DOCS"])
        self.assertEqual(batch["blocked"], {"P-DEVICE": "hardware", "P-CLOUD": "approval", "P-E2E": "dependency"})

    def test_available_hardware_and_explicit_approval_unblock_only_their_tasks(self) -> None:
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        with_hardware = self.batch(manifest, hardware=[HARDWARE])
        self.assertEqual(with_hardware["ready"], ["H-CORE", "P-APP", "P-DEVICE", "H-DOCS"])
        self.assertEqual(with_hardware["blocked"]["P-CLOUD"], "approval")
        approved = self.batch(manifest, approved=["P-CLOUD"])
        self.assertEqual(approved["ready"], ["H-CORE", "P-APP", "P-CLOUD", "H-DOCS"])
        self.assertEqual(approved["blocked"]["P-DEVICE"], "hardware")

    def test_running_and_done_tasks_are_never_offered_again(self) -> None:
        program = _program()
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        program.start_task(self.project, manifest, "H-DOCS", "run-2")
        batch = self.batch(manifest)
        self.assertEqual(batch["ready"], ["H-CORE", "P-APP"])
        self.assertEqual(batch["running"], ["H-DOCS"])
        for task_id in ("H-CONTRACT", "H-DOCS"):
            self.assertNotIn(task_id, batch["blocked"])
        self.assertNotIn("H-CONTRACT", batch["running"])

    def test_inter_repo_dependants_wait_for_every_dependency(self) -> None:
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        self.finish(manifest, "H-CORE", "run-2")
        self.assertEqual(self.batch(manifest)["blocked"]["P-E2E"], "dependency")
        self.finish(manifest, "P-DEVICE", "run-3", hardware=[HARDWARE])
        self.assertIn("P-E2E", self.batch(manifest)["ready"])

    def test_a_failed_task_blocks_only_its_dependants(self) -> None:
        program = _program()
        manifest = self.manifest()
        program.start_task(self.project, manifest, "H-CONTRACT", "run-1")
        program.fail_task(self.project, manifest, "H-CONTRACT", "run-1", "contrato roto", transient=False)
        batch = self.batch(manifest)
        self.assertEqual(batch["ready"], ["H-DOCS"])
        self.assertEqual(batch["blocked"]["H-CONTRACT"], "failed")
        self.assertEqual(batch["blocked"]["P-APP"], "dependency")


# --- Estado atómico, evidencia y recuperación -------------------------------------------------------------------


class StateTests(_ProgramCase):
    def test_initial_state_is_complete_and_reading_writes_nothing(self) -> None:
        manifest = self.manifest()
        state = self.state(manifest)
        self.assertEqual(tuple(state), STATE_KEYS)
        self.assertEqual((state["schema_version"], state["program"]), (SCHEMA_VERSION, "programa-prueba"))
        self.assertEqual(set(state["tasks"]), set(TASK_IDS))
        for task in manifest["tasks"]:
            record = state["tasks"][task["id"]]
            self.assertEqual(tuple(record), TASK_STATE_KEYS)
            self.assertEqual(record, {"repo": task["repo"], "status": "pending", "attempts": 0, "run_id": None,
                                      "evidence": None, "failures": []})
        self.assertEqual(self.files(), [])
        self.assertEqual(Path(_program().state_path(self.project)),
                         self.project / ".hefesto" / "program" / "state.json")

    def test_start_is_idempotent_for_the_same_run(self) -> None:
        program = _program()
        manifest = self.manifest()
        record = program.start_task(self.project, manifest, "H-CONTRACT", "run-1")
        self.assertEqual((record["status"], record["attempts"], record["run_id"]), ("running", 1, "run-1"))
        before = self.stored()
        self.assertEqual(program.start_task(self.project, manifest, "H-CONTRACT", "run-1"), record)
        self.assertEqual(self.stored(), before)
        self.assertRejected(EXIT_CONFLICT, program.start_task, self.project, manifest, "H-CONTRACT", "run-2")
        self.assertEqual(self.stored(), before)

    def test_blocked_unknown_or_unnamed_starts_write_nothing(self) -> None:
        program = _program()
        manifest = self.manifest()
        for task_id in ("H-CORE", "P-CLOUD"):
            with self.subTest(task=task_id):
                self.assertRejected(EXIT_BLOCKED, program.start_task, self.project, manifest, task_id, "run-1")
        self.assertRejected(EXIT_INPUT, program.start_task, self.project, manifest, "NO-EXISTE", "run-1")
        self.assertRejected(EXIT_INPUT, program.start_task, self.project, manifest, "H-DOCS", "")
        self.assertIsNone(self.stored())

    def test_completion_stores_evidence_bound_to_its_repository(self) -> None:
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        record = self.finish(manifest, "P-APP", "run-2")
        self.assertEqual((record["status"], record["attempts"], record["run_id"]), ("done", 1, "run-2"))
        evidence = record["evidence"]
        self.assertEqual(tuple(evidence), EVIDENCE_KEYS)
        self.assertEqual((evidence["run_id"], evidence["repo"], evidence["base_ref"],
                          evidence["pinned_core_version"]), ("run-2", "Prometeo", "v0.1.0", "0.1.0"))
        self.assertEqual({k: evidence[k] for k in EVIDENCE}, EVIDENCE)
        self.assertTrue(evidence["recorded_at"])
        tasks = self.state(manifest)["tasks"]
        self.assertEqual(tasks["P-APP"], record)
        self.assertEqual(tasks["H-CONTRACT"]["evidence"]["base_ref"], HEFESTO_SHA)
        self.assertEqual(tasks["H-CORE"]["status"], "pending")

    def test_replaying_a_completion_changes_nothing(self) -> None:
        program = _program()
        manifest = self.manifest()
        record = self.finish(manifest, "H-CONTRACT", "run-1")
        before = self.stored()
        args = (self.project, manifest, "H-CONTRACT")
        self.assertEqual(program.complete_task(*args, "run-1", copy.deepcopy(EVIDENCE)), record)
        self.assertEqual(program.start_task(*args, "run-1"), record)
        self.assertEqual(self.stored(), before)
        other = {"summary": "Otro resultado", "artifacts": [ARTIFACT]}
        self.assertRejected(EXIT_CONFLICT, program.complete_task, *args, "run-1", other)
        self.assertRejected(EXIT_CONFLICT, program.complete_task, *args, "run-2", copy.deepcopy(EVIDENCE))
        self.assertRejected(EXIT_CONFLICT, program.start_task, *args, "run-2")
        self.assertEqual(self.stored(), before)

    def test_completion_requires_the_running_run_and_exact_evidence(self) -> None:
        program = _program()
        manifest = self.manifest()
        args = (self.project, manifest, "H-CONTRACT")
        self.assertRejected(EXIT_CONFLICT, program.complete_task, *args, "run-1", copy.deepcopy(EVIDENCE))
        program.start_task(*args, "run-1")
        before = self.stored()
        self.assertRejected(EXIT_CONFLICT, program.complete_task, *args, "run-2", copy.deepcopy(EVIDENCE))
        for evidence in ({}, {"summary": "x"}, {"summary": "", "artifacts": []},
                         {"summary": "x", "artifacts": ARTIFACT}, {**EVIDENCE, "repo": "Prometeo"}):
            with self.subTest(evidence=evidence):
                self.assertRejected(EXIT_INPUT, program.complete_task, *args, "run-1", evidence)
        self.assertEqual(self.stored(), before)

    def test_transient_failures_are_retried_once_each_until_the_budget(self) -> None:
        program = _program()
        manifest = self.manifest()
        args = (self.project, manifest, "H-CONTRACT")
        program.start_task(*args, "run-1")
        record = program.fail_task(*args, "run-1", "sin red", transient=True)
        self.assertEqual((record["status"], record["attempts"], record["run_id"]), ("pending", 1, None))
        self.assertEqual(record["failures"], [{"run_id": "run-1", "error": "sin red", "transient": True}])
        self.assertEqual(tuple(record["failures"][0]), FAILURE_KEYS)
        before = self.stored()
        self.assertEqual(program.fail_task(*args, "run-1", "sin red", transient=True), record)
        self.assertRejected(EXIT_CONFLICT, program.fail_task, *args, "run-1", "otro", transient=True)
        self.assertRejected(EXIT_CONFLICT, program.start_task, *args, "run-1")
        self.assertRejected(EXIT_CONFLICT, program.complete_task, *args, "run-1", copy.deepcopy(EVIDENCE))
        self.assertEqual(self.stored(), before)
        program.start_task(*args, "run-2")
        record = program.fail_task(*args, "run-2", "sin red", transient=True)
        self.assertEqual((record["status"], record["attempts"], len(record["failures"])), ("failed", 2, 2))
        self.assertRejected(EXIT_BLOCKED, program.start_task, *args, "run-3")

    def test_recovery_after_a_transient_failure_applies_the_effect_once(self) -> None:
        program = _program()
        manifest = self.manifest()
        args = (self.project, manifest, "H-CONTRACT")
        program.start_task(*args, "run-1")
        program.fail_task(*args, "run-1", "sin red", transient=True)
        record = self.finish(manifest, "H-CONTRACT", "run-2")
        self.assertEqual((record["status"], record["attempts"]), ("done", 2))
        self.assertEqual(record["evidence"]["run_id"], "run-2")
        self.assertEqual(len(record["failures"]), 1)
        self.assertEqual(self.state(manifest)["tasks"]["H-CONTRACT"], record)

    def test_interrupted_writes_keep_the_previous_state_and_can_be_retried(self) -> None:
        program = _program()
        manifest = self.manifest()
        args = (self.project, manifest, "H-CONTRACT")
        program.start_task(*args, "run-1")
        before, files = self.stored(), self.files()
        with mock.patch("os.replace", side_effect=OSError("disco lleno")), self.assertRaises(OSError):
            program.complete_task(*args, "run-1", copy.deepcopy(EVIDENCE))
        self.assertEqual(self.stored(), before)
        self.assertEqual(self.files(), files)  # sin temporales ni evidencia suelta
        record = program.complete_task(*args, "run-1", copy.deepcopy(EVIDENCE))
        self.assertEqual((record["status"], record["attempts"]), ("done", 1))
        self.assertEqual(self.files(), [".hefesto/program/state.json"])

    def test_state_never_mixes_programs_or_repositories(self) -> None:
        program = _program()
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        before = self.stored()
        moved = raw_manifest()
        raw_task(moved, "H-CONTRACT")["repo"] = "Prometeo"
        other = raw_manifest()
        other["id"] = "otro-programa"
        for data in (moved, other):
            changed = self.manifest(data)
            self.assertRejected(EXIT_CONFLICT, program.load_state, self.project, changed)
            self.assertRejected(EXIT_CONFLICT, program.start_task, self.project, changed, "H-DOCS", "run-2")
        self.assertEqual(self.stored(), before)

    def test_new_tasks_start_pending_without_losing_progress(self) -> None:
        manifest = self.manifest()
        done = self.finish(manifest, "H-CONTRACT", "run-1")
        data = raw_manifest()
        data["tasks"].append({**copy.deepcopy(raw_task(data, "H-DOCS")), "id": "H-NUEVA"})
        tasks = self.state(self.manifest(data))["tasks"]
        self.assertEqual(tasks["H-CONTRACT"], done)
        self.assertEqual((tasks["H-NUEVA"]["status"], tasks["H-NUEVA"]["attempts"]), ("pending", 0))

    def test_corrupt_or_forged_state_is_rejected_and_preserved(self) -> None:
        program = _program()
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        path = Path(program.state_path(self.project))
        good = json.loads(path.read_text(encoding="utf-8"))
        forged = []
        for mutate in (lambda d: d.update(schema_version=9),
                       lambda d: d["tasks"]["P-CLOUD"].update(approved=True),
                       lambda d: d.update(approved=["P-CLOUD"]),
                       lambda d: d["tasks"]["H-DOCS"].update(status="listo")):
            data = copy.deepcopy(good)
            mutate(data)
            forged.append(json.dumps(data))
        for text in ("{ roto", "[]", *forged):
            path.write_text(text, encoding="utf-8")
            with self.subTest(text=text[:40]):
                self.assertRejected(EXIT_INPUT, program.load_state, self.project, manifest)
                self.assertRejected(EXIT_INPUT, program.start_task, self.project, manifest, "H-DOCS", "run-2")
                self.assertEqual(path.read_text(encoding="utf-8"), text)


# --- Rutas fuera del proyecto y secretos ------------------------------------------------------------------------


class PathAndSecretTests(_ProgramCase):
    def running(self) -> tuple[dict[str, Any], tuple[Any, ...]]:
        manifest = self.manifest()
        args = (self.project, manifest, "H-CONTRACT")
        _program().start_task(*args, "run-1")
        return manifest, args

    def test_artifacts_outside_the_repository_are_rejected(self) -> None:
        program = _program()
        _manifest, args = self.running()
        before = self.stored()
        for path in OUTSIDE_PATHS:
            evidence = {"summary": "ok", "artifacts": [ARTIFACT, path]}
            with self.subTest(path=path):
                self.assertRejected(EXIT_INPUT, program.complete_task, *args, "run-1", evidence)
        self.assertEqual(self.stored(), before)

    def test_sensitive_files_are_never_recorded(self) -> None:
        program = _program()
        _manifest, args = self.running()
        before = self.stored()
        for path in SENSITIVE_PATHS:
            evidence = {"summary": "ok", "artifacts": [path]}
            with self.subTest(path=path):
                self.assertRejected(EXIT_BLOCKED, program.complete_task, *args, "run-1", evidence)
        self.assertEqual(self.stored(), before)

    def test_secrets_in_evidence_are_blocked_without_echo(self) -> None:
        program = _program()
        _manifest, args = self.running()
        before = self.stored()
        for secret in SECRETS:
            for evidence in ({"summary": f"clave {secret}", "artifacts": []},
                             {"summary": "ok", "artifacts": [f"salida/{secret}.txt"]}):
                with self.subTest(secret=secret[:4], evidence=tuple(evidence["artifacts"])):
                    message = self.assertRejected(EXIT_BLOCKED, program.complete_task, *args, "run-1", evidence)
                    self.assertNotIn(secret, message)
        self.assertEqual(self.stored(), before)

    def test_secrets_in_errors_and_run_ids_are_blocked_without_echo(self) -> None:
        program = _program()
        manifest, args = self.running()
        before = self.stored()
        for secret in SECRETS:
            with self.subTest(secret=secret[:4]):
                message = self.assertRejected(EXIT_BLOCKED, program.fail_task, *args, "run-1",
                                              f"fallo con {secret}", transient=True)
                self.assertNotIn(secret, message)
                message = self.assertRejected(EXIT_BLOCKED, program.start_task, self.project, manifest, "H-DOCS",
                                              secret)
                self.assertNotIn(secret, message)
        self.assertEqual(self.stored(), before)

    def test_secrets_in_the_manifest_are_blocked_without_echo(self) -> None:
        program = _program()
        for key in ("title", "scope", "out_of_scope"):
            data = raw_manifest()
            raw_task(data, "H-DOCS")[key] = f"usa {GH_TOKEN}"
            with self.subTest(key=key):
                message = self.assertRejected(EXIT_BLOCKED, program.validate_manifest, data)
                self.assertNotIn(GH_TOKEN, message)

    def test_tampered_state_with_secrets_or_escapes_never_reaches_a_report(self) -> None:
        program = _program()
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        path = Path(program.state_path(self.project))
        good = json.loads(path.read_text(encoding="utf-8"))
        for field, value in (("summary", GH_TOKEN), ("artifacts", ["../fuera.txt"]), ("artifacts", [".env"])):
            data = copy.deepcopy(good)
            data["tasks"]["H-CONTRACT"]["evidence"][field] = value
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.subTest(field=field, value=str(value)[:12]):
                message = self.assertRejected(EXIT_BLOCKED, program.sync_report, self.project, manifest)
                self.assertNotIn(GH_TOKEN, message)
                self.assertFalse(Path(program.report_path(self.project)).exists())

    def test_the_coordinator_only_writes_inside_its_folder(self) -> None:
        program = _program()
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        program.sync_report(self.project, manifest)
        self.assertEqual(self.files(), [".hefesto/program/report.md", ".hefesto/program/state.json"])


# --- Informe ------------------------------------------------------------------------------------------------------


class ReportTests(_ProgramCase):
    def test_report_describes_repositories_tasks_and_blocks(self) -> None:
        program = _program()
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        text = program.render_report(manifest, self.state(manifest))
        for marker in ("programa-prueba", "Hefesto", "Prometeo", HEFESTO_SHA, "v0.1.0", "0.1.0", *TASK_IDS,
                       "done", "pending", "hardware", "approval", "dependency"):
            with self.subTest(marker=marker):
                self.assertIn(marker, text)

    def test_report_is_deterministic_and_has_no_local_paths(self) -> None:
        program = _program()
        manifest = self.manifest()
        self.finish(manifest, "H-CONTRACT", "run-1")
        state = self.state(manifest)
        first = program.render_report(manifest, state)
        self.assertEqual(program.render_report(manifest, copy.deepcopy(state)), first)
        self.assertTrue(first.endswith("\n"))
        for local in (str(self.tmp), self.tmp.as_posix()):
            self.assertNotIn(local, first)

    def test_sync_writes_the_rendered_report_atomically(self) -> None:
        program = _program()
        manifest = self.manifest()
        path = Path(program.sync_report(self.project, manifest))
        self.assertEqual(path, Path(program.report_path(self.project)))
        self.assertEqual(path, self.project / ".hefesto" / "program" / "report.md")
        self.assertEqual(path.read_text(encoding="utf-8"),
                         program.render_report(manifest, self.state(manifest)))
        before = path.read_bytes()
        self.finish(manifest, "H-CONTRACT", "run-1")
        with mock.patch("os.replace", side_effect=OSError("disco lleno")), self.assertRaises(OSError):
            program.sync_report(self.project, manifest)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(sorted(os.listdir(path.parent)), ["report.md", "state.json"])


# --- CLI ----------------------------------------------------------------------------------------------------------


class CliTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_project()
        self.write(MANIFEST_TOML)

    def write(self, text: str, rel: str = MANIFEST_PATH) -> Path:
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def program_cli(self, *args: str, **kw: Any) -> tuple[int, str, str]:
        try:
            code, out, err = self.cli("program", *args, **kw)
        except SystemExit as exc:  # argparse rechaza subcomandos u opciones desconocidas
            return int(exc.code or 0) or 2, "", ""
        self.assertNotIn("Traceback", out + err)
        return code, out, err

    def ok_json(self, *args: str) -> dict[str, Any]:
        code, out, err = self.program_cli(*args, "--json")
        self.assertEqual(code, 0, out + err)
        return json.loads(out)

    def state_file(self) -> Path:
        return self.project / ".hefesto" / "program" / "state.json"

    def test_validate_accepts_the_default_and_an_explicit_manifest(self) -> None:
        code, out, err = self.program_cli("validate")
        self.assertEqual(code, 0, out + err)
        self.assertIn("programa-prueba", out)
        self.write(MANIFEST_TOML, "docs/otro.toml")
        code, out, err = self.program_cli("validate", "--manifest", "docs/otro.toml")
        self.assertEqual(code, 0, out + err)
        self.assertFalse(self.state_file().exists())

    def test_validate_reports_invalid_manifests(self) -> None:
        cases = (('base_ref = "v0.1.0"', 'base_ref = "main"', "base_ref"),
                 ('pinned_core_version = "0.1.0"', 'pinned_core_version = "HEAD"', "pinned_core_version"),
                 ('depends_on = ["P-DEVICE", "H-CORE"]', 'depends_on = ["H-FANTASMA"]', "H-FANTASMA"),
                 ('title = "Publicar contratos"', 'title = "Publicar contratos"\ndepends_on = ["P-E2E"]', "ciclo"))
        for old, new, expected in cases:
            self.assertIn(old, MANIFEST_TOML)
            self.write(MANIFEST_TOML.replace(old, new, 1))
            with self.subTest(case=expected):
                code, out, err = self.program_cli("validate")
                self.assertEqual(code, EXIT_INPUT, out + err)
                self.assertIn(expected, err)

    def test_missing_or_external_manifests_are_rejected(self) -> None:
        outside = self.tmp / "fuera.toml"
        outside.write_text(MANIFEST_TOML, encoding="utf-8")
        for manifest in ("docs/falta.toml", "../fuera.toml", str(outside)):
            for command in ("validate", "status", "next", "sync-report"):
                with self.subTest(command=command, manifest=manifest):
                    code, out, err = self.program_cli(command, "--manifest", manifest)
                    self.assertEqual(code, EXIT_INPUT, out + err)
                    self.assertTrue(err.strip())
        self.assertFalse(self.state_file().exists())

    def test_status_is_read_only_and_names_repositories_and_tasks(self) -> None:
        code, out, err = self.program_cli("status")
        self.assertEqual(code, 0, out + err)
        for marker in ("programa-prueba", "Hefesto", "Prometeo", *TASK_IDS):
            with self.subTest(marker=marker):
                self.assertIn(marker, out)
        self.assertFalse(self.state_file().exists())
        data = self.ok_json("status")
        self.assertEqual(set(data), {"program", "repos", "tasks", *BATCH_KEYS})
        self.assertEqual(data["program"], "programa-prueba")
        self.assertEqual(set(data["repos"]), {"Hefesto", "Prometeo"})
        self.assertEqual(set(data["tasks"]), set(TASK_IDS))
        self.assertEqual(data["ready"], ["H-CONTRACT", "H-DOCS"])

    def test_status_reflects_the_stored_state(self) -> None:
        program = _program()
        manifest = program.load_manifest(self.project / MANIFEST_PATH)
        program.start_task(self.project, manifest, "H-CONTRACT", "run-1")
        before = self.state_file().read_bytes()
        data = self.ok_json("status")
        self.assertEqual(data["tasks"]["H-CONTRACT"]["status"], "running")
        self.assertEqual(data["running"], ["H-CONTRACT"])
        self.assertEqual(self.state_file().read_bytes(), before)

    def test_next_uses_the_declared_hardware(self) -> None:
        program = _program()
        manifest = program.load_manifest(self.project / MANIFEST_PATH)
        program.start_task(self.project, manifest, "H-CONTRACT", "run-1")
        program.complete_task(self.project, manifest, "H-CONTRACT", "run-1", copy.deepcopy(EVIDENCE))
        without = self.ok_json("next")
        self.assertEqual(set(without), set(BATCH_KEYS))
        self.assertEqual(without["blocked"]["P-DEVICE"], "hardware")
        with_hardware = self.ok_json("next", "--hardware", HARDWARE, "--hardware", "otro")
        self.assertIn("P-DEVICE", with_hardware["ready"])
        self.assertEqual(with_hardware["blocked"]["P-CLOUD"], "approval")

    def test_sync_report_writes_and_prints_the_report(self) -> None:
        code, out, err = self.program_cli("sync-report")
        self.assertEqual(code, 0, out + err)
        self.assertIn("report.md", out)
        report = self.project / ".hefesto" / "program" / "report.md"
        self.assertIn("Prometeo", report.read_text(encoding="utf-8"))

    def test_the_cli_cannot_grant_approvals(self) -> None:
        code, out, err = self.program_cli("validate")
        self.assertEqual(code, 0, out + err)
        for args in (("approve", "P-CLOUD"), ("next", "--approved", "P-CLOUD"), ("next", "--yes")):
            with self.subTest(args=args):
                code, out, err = self.program_cli(*args, tty_value=True, answers=["s"])
                self.assertNotEqual(code, 0, out + err)
        self.assertEqual(self.ok_json("next")["blocked"]["P-CLOUD"], "approval")


# --- Manifiesto real del programa (lo crea TASK-7402) -----------------------------------------------------------


class RealManifestTests(unittest.TestCase):
    def test_program_manifest_declares_hefesto_and_prometeo(self) -> None:
        manifest = _program().load_manifest(ROOT / MANIFEST_PATH)
        self.assertEqual({"Hefesto", "Prometeo"} - set(manifest["repos"]), set())
        repo_of = {task["id"]: task["repo"] for task in manifest["tasks"]}
        self.assertEqual({"Hefesto", "Prometeo"} - set(repo_of.values()), set())
        crossings = [(task["id"], dependency) for task in manifest["tasks"] for dependency in task["depends_on"]
                     if repo_of[dependency] != task["repo"]]
        self.assertTrue(crossings, "el grafo real debe tener dependencias entre repositorios")


if __name__ == "__main__":
    unittest.main()
