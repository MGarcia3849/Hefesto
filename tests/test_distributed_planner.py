"""Contrato del planificador distribuido (TASK-7901).

API que fijan estos tests (TASK-7902 implementa `hefesto/distributed.py` sin modificar este fichero). Solo librería
estándar. `hefesto/distributed.py` es lógica y estado duradero: no abre sockets, no lanza procesos y no lee ni
sincroniza memoria. El transporte (Hefesto Connect) entrega leases y resultados como objetos JSON; aquí se simula
llamando a los métodos, con reloj inyectado.

Garantías
- `DELIVERY = "at-least-once"` y `EXACTLY_ONCE_EXTERNAL_EFFECTS = False`: un lease o un resultado puede llegar varias
  veces. Se deduplica por (dueño, proyecto, `idempotency_key`), pero no se promete exactamente una vez en efectos
  externos no transaccionales.
- Reintento automático solo de trabajos seguros (`idempotent` y no `writes`), con `MAX_AUTO_ATTEMPTS` intentos en
  total. Todo lo demás, si el resultado es ambiguo, queda en `needs_reconciliation`.
- El orquestador de origen es el dueño salvo transferencia explícita y aprobada de un trabajo en cola. No hay
  migración en caliente ni sincronización de memoria.

Constantes de módulo (valores exactos en `CONSTANTS`): `LEASE_TTL`, `MAX_AUTO_ATTEMPTS`, `STATES` (los de Core más
`needs_reconciliation`), `DECISIONS`, `DATA_POLICIES`, `NODE_KINDS`, `WORKLOAD_PREFERENCE`, `MIN_BATTERY`,
`MAX_TEMPERATURE_C`, `MAX_LOAD`, `NODE_REJECTIONS`, `REASONS`, `DELIVERY`, `EXACTLY_ONCE_EXTERNAL_EFFECTS`,
`JOB_FIELDS`, `NODE_FIELDS`, `LEASE_FIELDS`, `RESULT_FIELDS`, `OBSERVATION_FIELDS`, `TRANSFER_FIELDS`.

`DistributedError(HefestoError)` con `.reason` en `REASONS`; su texto nunca incluye las entradas del trabajo.

Selección: `select_executor(requirements, nodes, origin_id) -> {"node_id": str | None, "ranking": [...],
"rejected": {node_id: [motivos]}}`
- Cada nodo trae exactamente `NODE_FIELDS`; `kind` en `NODE_KINDS`, `load` en [0, 1], `battery` en [0, 100] o `None`,
  `temperature_c` número o `None`, sin `node_id` repetido; si no, `invalid_node`.
- Requisitos: `data_policy` obligatorio (`origin_only`: solo el origen; `private`: nunca `cloud`; `cloud_allowed`) y,
  opcionales, `capabilities`, `platforms`, `min_ram_mb`, `min_cpu_cores`, `gpu`, `min_storage_mb`, `max_latency_ms`,
  `max_cost`, `workload` (clave de `WORKLOAD_PREFERENCE`). Clave o tipo desconocido → `invalid_requirements`.
- `rejected` lista todos los motivos de cada nodo no apto, en el orden de `NODE_REJECTIONS`. `load > MAX_LOAD` →
  `load`. En `mobile` sin cargar, `battery < MIN_BATTERY` o desconocida → `battery`. `temperature_c` por encima de
  `MAX_TEMPERATURE_C[kind]` → `temperature` (los `kind` sin entrada no se limitan).
- `ranking` (solo aptos, determinista e independiente del orden de entrada): primero el `kind` preferido por
  `workload`; después, a igualdad del resto, menor carga, latencia o coste; empate total → menor `node_id`.

`Coordinator(directory, node_id, clock=time.time, locks=None)`: orquestador dueño de sus trabajos. Todo el estado es
duradero (escritura atómica, se relee en cada operación, seguro entre hilos e instancias); estado corrupto →
`state_invalid` sin sobrescribirlo. `locks` por defecto es un `ProjectLocks` dentro de `directory`.
- `submit(spec) -> record`: `spec` con exactamente `JOB_FIELDS`; `project`, `tool` e `idempotency_key` según
  `connect.IDENT_RE`; `idempotent` y `writes` booleanos estrictos; en `inputs`, a cualquier profundidad, se prohíben
  `connect.SHELL_KEYS` y `memory`, `credential`, `credentials`, `token`, `secret`, `password`; si no, `invalid_job`.
  `requirements` inválidos → `invalid_requirements`. Misma clave y proyecto: mismo contenido → el mismo trabajo;
  distinto → `idempotency_conflict`.
- `record`: `job_id` (único global), `origin_id`, `owner_id`, los campos de `spec`, `state`, `attempts`,
  `fencing_token`, `lease`, `checkpoint`, `output`, `reason`.
- `job(job_id) -> record` (`unknown_job`) y `jobs() -> [record]`.
- `assign(job_id, nodes, ttl=LEASE_TTL) -> lease` (campos `LEASE_FIELDS`): elige con `select_executor`, los
  requisitos del trabajo y su `origin_id`. `fencing_token` entero estrictamente creciente por coordinador, también
  tras reiniciar.
  Rechazos: `unknown_job`, `not_owner`, `needs_reconciliation`, `job_not_assignable` (en curso o terminado),
  `no_eligible_executor`, `project_locked` (el trabajo sigue en cola). `writes` exige el lock del proyecto.
- `heartbeat(lease) -> lease` con `expires_at = ahora + ttl`. Vigente mientras `ahora <= expires_at`. Este método y
  `checkpoint` validan el lease como `report`: `not_owner`, `unknown_job`, `stale_fencing`, `lease_mismatch`,
  `lease_expired`.
- `checkpoint(lease, data) -> record`: objeto JSON sin claves prohibidas (`invalid_checkpoint`); viaja en el
  siguiente lease. Solo con lease vigente.
- `report(result) -> record` (campos `RESULT_FIELDS`; `status`: `succeeded`, `failed`, `ambiguous`). Comprueba:
  `invalid_result`, `not_owner` (otro `owner_id`), `unknown_job`, `not_owner` (transferido), `stale_fencing` (token
  anterior), `lease_mismatch` (token posterior, `lease_id`, ejecutor, proyecto o clave distintos), duplicado de un
  éxito (igual salida → sin cambios; distinta → `result_conflict`), `lease_expired` (y aplica la expiración).
  `ambiguous` → `needs_reconciliation`; `failed` → en cola o, agotados los intentos, `failed`.
- `expire() -> [record cambiados]`: lease vencido → seguro: en cola (o `failed` sin intentos); resto:
  `needs_reconciliation`, conservando el lock. Un lease invalidado se rechaza con `stale_fencing` o `lease_expired`.
- `cancel(job_id) -> record`, idempotente; no altera terminados. En cola o seguro en curso → `cancelled`; no seguro en
  curso → `needs_reconciliation` con `reason="cancel_requested"`; si luego consta `not_started` → `cancelled`.
- `reconcile(job_id, observation) -> record` (campos `OBSERVATION_FIELDS`, de `Executor.inspect`):
  `job_not_reconcilable`; `observation_mismatch` (ejecutor, dueño, proyecto, clave o estado ajenos); `succeeded` →
  `succeeded`; `failed` → en cola o `failed`; `not_started` → en cola, solo con el lease vencido (`lease_active`);
  `started` → `ambiguous_result`, sin cambios. Libera el lock salvo si rechaza.
- `resolve(job_id, decision, approved_by) -> record`: decisión humana desde `needs_reconciliation`
  (`job_not_reconcilable`); `approved_by` no vacío (`approval_required`); `decision` en `DECISIONS`
  (`invalid_decision`): `applied` → `succeeded`, `retry` → en cola y el siguiente lease lleva
  `approval=approved_by`, `abandon` → `failed`. Libera el lock.
- `transfer(job_id, new_owner_id, approved_by) -> bundle` (`TRANSFER_FIELDS`): solo en cola
  (`job_not_transferable`), `approval_required`; repetirla al mismo destino devuelve el mismo bundle y el dueño
  anterior responde `not_owner` a cualquier otra gestión.
- `accept_transfer(bundle) -> record`: campos exactos (`invalid_transfer`), solo el destinatario (`not_owner`),
  idempotente; los tokens nuevos superan `bundle["fencing_token"]` y `origin_id` se conserva.

`Executor(directory, node_id, clock=time.time)`: receptor con registro duradero de efectos.
- `execute(lease, handler) -> result`: `invalid_lease`, `lease_mismatch`, `lease_expired`, `stale_fencing` (token
  anterior a otro ya visto del mismo trabajo), `idempotency_conflict`. Persiste `started` antes de llamar a
  `handler(lease) -> dict`. Éxito ya registrado o mismo lease terminado → devuelve lo guardado con
  `deduplicated=True`. Inicio sin final: idempotente → se repite; no idempotente → `ambiguous` sin llamar (también
  `deduplicated=True`), salvo un lease con `approval` y token mayor. Un `failed` se repite solo con un lease nuevo.
  Excepción (`Exception`): idempotente → `failed`; no idempotente → `ambiguous`.
  Un `BaseException` (apagón) se propaga y queda `started`.
- `inspect(owner_id, project, idempotency_key) -> observation`; `state`: `not_started`, `started`, `succeeded`,
  `failed`; `output` solo en los dos últimos.

`ProjectLocks(directory, clock=time.time)`: autoridad única del lock de escritura de cada proyecto (no usa Git). Dos
orquestadores que editen el mismo proyecto deben compartirla. No caduca sola.
- `acquire(project, holder_id, job_id) -> {"project", "holder_id", "job_id", "token"}`: idempotente para el mismo
  titular y trabajo; otro → `project_locked`; `token` creciente.
- `release(project, job_id, token) -> None`: token o trabajo que no coinciden → `stale_fencing`.
- `holder(project) -> registro | None`.

Solo `ContractDefinitionTests` pasa antes de TASK-7902; las demás fallan porque falta `hefesto.distributed`.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import inspect
import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Callable

from hefesto import connect
from hefesto.core.interfaces import JOB_STATES
from hefesto.util import HefestoError

START = 1_800_000_000.0
TTL = 60
PC, MOBILE, CLOUD, PC2 = "a1" * 16, "b2" * 16, "c3" * 16, "d4" * 16

NODE_REJECTIONS = (
    "offline", "data_policy", "capabilities", "platform", "ram", "cpu", "gpu", "storage", "latency", "cost", "load",
    "battery", "temperature",
)
REASONS = (
    "invalid_requirements", "invalid_node", "invalid_job", "invalid_lease", "invalid_result", "invalid_checkpoint",
    "invalid_decision", "invalid_transfer", "unknown_job", "not_owner", "job_not_assignable", "job_not_transferable",
    "job_not_reconcilable", "needs_reconciliation", "no_eligible_executor", "project_locked", "lease_mismatch",
    "lease_expired", "lease_active", "stale_fencing", "result_conflict", "idempotency_conflict",
    "observation_mismatch", "ambiguous_result", "approval_required", "state_invalid",
)
JOB_FIELDS = ("project", "tool", "idempotency_key", "idempotent", "writes", "inputs", "requirements")
RECORD_FIELDS = JOB_FIELDS + (
    "job_id", "origin_id", "owner_id", "state", "attempts", "fencing_token", "lease", "checkpoint", "output", "reason",
)
NODE_FIELDS = (
    "node_id", "kind", "online", "capabilities", "platform", "ram_mb", "cpu_cores", "gpu", "storage_mb", "latency_ms",
    "load", "battery", "charging", "temperature_c", "cost",
)
LEASE_FIELDS = (
    "job_id", "lease_id", "origin_id", "owner_id", "executor_id", "fencing_token", "issued_at", "expires_at",
    "attempt", "project", "tool", "idempotency_key", "idempotent", "writes", "inputs", "checkpoint", "approval",
)
RESULT_FIELDS = (
    "job_id", "lease_id", "owner_id", "executor_id", "project", "idempotency_key", "fencing_token", "status",
    "output", "deduplicated",
)
OBSERVATION_FIELDS = ("executor_id", "owner_id", "project", "idempotency_key", "state", "output")
TRANSFER_FIELDS = (
    "job_id", "origin_id", "previous_owner_id", "new_owner_id", "approved_by", "fencing_token", "attempts",
    "checkpoint", "approval", "spec",
)
CONSTANTS: dict[str, Any] = {
    "LEASE_TTL": TTL,
    "MAX_AUTO_ATTEMPTS": 3,
    "STATES": JOB_STATES + ("needs_reconciliation",),
    "DECISIONS": ("applied", "retry", "abandon"),
    "DATA_POLICIES": ("origin_only", "private", "cloud_allowed"),
    "NODE_KINDS": ("pc", "mobile", "cloud"),
    "WORKLOAD_PREFERENCE": {
        "proximity": "mobile", "heavy_analysis": "pc", "build": "pc", "inference": "cloud", "generic": None,
    },
    "MIN_BATTERY": 20,
    "MAX_TEMPERATURE_C": {"pc": 85, "mobile": 42},
    "MAX_LOAD": 0.95,
    "NODE_REJECTIONS": NODE_REJECTIONS,
    "REASONS": REASONS,
    "DELIVERY": "at-least-once",
    "EXACTLY_ONCE_EXTERNAL_EFFECTS": False,
    "JOB_FIELDS": JOB_FIELDS,
    "NODE_FIELDS": NODE_FIELDS,
    "LEASE_FIELDS": LEASE_FIELDS,
    "RESULT_FIELDS": RESULT_FIELDS,
    "OBSERVATION_FIELDS": OBSERVATION_FIELDS,
    "TRANSFER_FIELDS": TRANSFER_FIELDS,
}
# clase -> método -> parámetros (sin `self`)
API: dict[str, dict[str, tuple[str, ...]]] = {
    "Coordinator": {
        "__init__": ("directory", "node_id", "clock", "locks"),
        "submit": ("spec",),
        "job": ("job_id",),
        "jobs": (),
        "assign": ("job_id", "nodes", "ttl"),
        "heartbeat": ("lease",),
        "checkpoint": ("lease", "data"),
        "report": ("result",),
        "expire": (),
        "cancel": ("job_id",),
        "reconcile": ("job_id", "observation"),
        "resolve": ("job_id", "decision", "approved_by"),
        "transfer": ("job_id", "new_owner_id", "approved_by"),
        "accept_transfer": ("bundle",),
    },
    "Executor": {
        "__init__": ("directory", "node_id", "clock"),
        "execute": ("lease", "handler"),
        "inspect": ("owner_id", "project", "idempotency_key"),
    },
    "ProjectLocks": {
        "__init__": ("directory", "clock"),
        "acquire": ("project", "holder_id", "job_id"),
        "release": ("project", "job_id", "token"),
        "holder": ("project",),
    },
}
FUNCTIONS: dict[str, tuple[str, ...]] = {"select_executor": ("requirements", "nodes", "origin_id")}

# escenario obligatorio -> pruebas que lo fijan
SCENARIOS: dict[str, tuple[str, ...]] = {
    "pc_solo": ("ScenarioContractTests.test_pc_solo",),
    "mobile_solo": ("ScenarioContractTests.test_mobile_solo",),
    "cooperation": (
        "ScenarioContractTests.test_cooperation_keeps_the_origin_as_owner",
        "ScenarioContractTests.test_lease_travels_over_connect_and_is_deduplicated",
    ),
    "independent_simultaneous": (
        "ScenarioContractTests.test_independent_simultaneous_work_does_not_mix",
        "ScenarioContractTests.test_shared_executor_keeps_owners_apart",
    ),
    "disconnect_before": ("DisconnectionContractTests.test_disconnect_before_delivery",),
    "disconnect_during": (
        "DisconnectionContractTests.test_disconnect_during_work_with_late_result",
        "DisconnectionContractTests.test_power_loss_during_the_effect",
    ),
    "disconnect_after": ("DisconnectionContractTests.test_disconnect_after_the_effect",),
    "restart_both_nodes": ("DisconnectionContractTests.test_restart_of_both_nodes_repeats_no_effect",),
    "lease_expired": (
        "LeaseContractTests.test_expired_lease_of_a_safe_job_is_requeued",
        "LeaseContractTests.test_result_after_expiry_is_rejected_without_a_sweep",
    ),
    "late_result_stale_fencing": ("LeaseContractTests.test_late_result_with_obsolete_fencing_is_rejected",),
}
# requisito del encargo -> pruebas que lo fijan
REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "multicriteria_selection": (
        "SelectionContractTests.test_each_criterion_rejects",
        "SelectionContractTests.test_data_policy_limits_destinations",
        "SelectionContractTests.test_workload_preference",
    ),
    "ids_leases_heartbeat_checkpoint": (
        "JobContractTests.test_ids_are_global",
        "LeaseContractTests.test_fencing_tokens_grow_across_jobs_and_restarts",
        "LeaseContractTests.test_heartbeat_extends_the_lease",
        "LeaseContractTests.test_checkpoint_survives_restart",
    ),
    "at_least_once_deduplication": (
        "JobContractTests.test_idempotency_key_deduplicates_submission",
        "DeliveryContractTests.test_redelivery_runs_the_effect_once",
        "DeliveryContractTests.test_no_exactly_once_promise_for_external_effects",
    ),
    "safe_retry_and_reconciliation": (
        "LeaseContractTests.test_automatic_retries_are_bounded",
        "ReconciliationContractTests.test_non_idempotent_ambiguity_blocks_reassignment",
        "ReconciliationContractTests.test_human_resolution_is_mandatory_and_explicit",
    ),
    "project_lock": (
        "ProjectLockContractTests.test_second_node_cannot_modify_the_same_project",
        "ProjectLockContractTests.test_orchestrators_share_the_lock_authority",
    ),
    "ownership_without_memory_sync": (
        "OwnershipContractTests.test_only_the_owner_manages_a_job",
        "OwnershipContractTests.test_explicit_transfer",
        "OwnershipContractTests.test_memory_and_credentials_never_travel",
    ),
}


def _node(node_id: str, kind: str, **changes: Any) -> dict[str, Any]:
    profiles: dict[str, dict[str, Any]] = {
        "pc": {
            "capabilities": ["files.read", "build.compile", "analysis.heavy"], "platform": "windows", "ram_mb": 32768,
            "cpu_cores": 16, "gpu": True, "storage_mb": 500_000, "latency_ms": 10, "load": 0.2, "battery": None,
            "charging": False, "temperature_c": 55.0, "cost": 0.0,
        },
        "mobile": {
            "capabilities": ["files.read", "camera.capture"], "platform": "android", "ram_mb": 8192, "cpu_cores": 8,
            "gpu": False, "storage_mb": 20_000, "latency_ms": 5, "load": 0.2, "battery": 80, "charging": False,
            "temperature_c": 32.0, "cost": 0.0,
        },
        "cloud": {
            "capabilities": ["files.read", "llm.inference", "build.compile"], "platform": "linux", "ram_mb": 65536,
            "cpu_cores": 32, "gpu": True, "storage_mb": 100_000, "latency_ms": 80, "load": 0.1, "battery": None,
            "charging": False, "temperature_c": None, "cost": 1.0,
        },
    }
    return {"node_id": node_id, "kind": kind, "online": True, **profiles[kind], **changes}


def _requirements(**changes: Any) -> dict[str, Any]:
    return {"data_policy": "private", **changes}


def _spec(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "project": "alpha", "tool": "build.compile", "idempotency_key": "alpha.build.1", "idempotent": True,
        "writes": False, "inputs": {"target": "release"}, "requirements": _requirements(),
    }
    data.update(changes)
    return data


def _files(directory: Path) -> list[Path]:
    return [path for path in directory.rglob("*") if path.is_file()]


class _PowerLoss(BaseException):
    """Apagón simulado: no es una `Exception` que el ejecutor pueda convertir en resultado."""


class ContractDefinitionTests(unittest.TestCase):
    """Coherencia del contrato: no necesita implementación."""

    attributes: set[str]
    strings: set[str]
    tree: ast.Module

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

    def assert_references_exist(self, table: dict[str, tuple[str, ...]]) -> None:
        for key, references in table.items():
            self.assertTrue(references, key)
            for reference in references:
                class_name, method = reference.split(".")
                with self.subTest(key=key, test=reference):
                    self.assertTrue(method.startswith("test_"))
                    self.assertTrue(issubclass(globals()[class_name], unittest.TestCase))
                    self.assertTrue(callable(getattr(globals()[class_name], method, None)))

    def test_docstring_documents_the_whole_api(self) -> None:
        names = [*CONSTANTS, *FUNCTIONS, *API, *REASONS, "DistributedError"]
        names += [method for methods in API.values() for method in methods if method != "__init__"]
        for name in names:
            with self.subTest(name=name):
                self.assertIn(name, __doc__ or "")

    def test_every_api_member_is_exercised(self) -> None:
        names = [*FUNCTIONS, *API]
        names += [method for methods in API.values() for method in methods if method != "__init__"]
        self.assertEqual(sorted(set(names) - self.attributes), [])

    def test_every_rejection_reason_is_exercised(self) -> None:
        self.assertEqual(len(REASONS), len(set(REASONS)))
        self.assertEqual(sorted(set(REASONS) - self.strings), [])
        self.assertEqual(sorted(set(NODE_REJECTIONS) - self.strings), [])

    def test_the_four_scenarios_and_failure_modes_have_tests(self) -> None:
        self.assertEqual(set(SCENARIOS), {
            "pc_solo", "mobile_solo", "cooperation", "independent_simultaneous", "disconnect_before",
            "disconnect_during", "disconnect_after", "restart_both_nodes", "lease_expired",
            "late_result_stale_fencing",
        })
        self.assert_references_exist(SCENARIOS)

    def test_every_requirement_has_tests(self) -> None:
        self.assertEqual(len(REQUIREMENTS), 6)
        self.assert_references_exist(REQUIREMENTS)

    def test_guarantees_are_honest_and_fail_safe(self) -> None:
        self.assertEqual(CONSTANTS["DELIVERY"], "at-least-once")
        self.assertIs(CONSTANTS["EXACTLY_ONCE_EXTERNAL_EFFECTS"], False)
        self.assertEqual(CONSTANTS["STATES"][:len(JOB_STATES)], JOB_STATES)
        self.assertLessEqual(CONSTANTS["MAX_AUTO_ATTEMPTS"], 3)
        self.assertIn("data_policy", _requirements())

    def test_wire_objects_are_compatible_with_connect(self) -> None:
        forbidden = connect.SHELL_KEYS | {"memory", "credential", "credentials", "token", "secret", "password"}
        for fields in (JOB_FIELDS, LEASE_FIELDS, RESULT_FIELDS, OBSERVATION_FIELDS, TRANSFER_FIELDS):
            self.assertEqual(len(fields), len(set(fields)))
            self.assertFalse(forbidden & set(fields))
        for value in (_spec()["project"], _spec()["tool"], _spec()["idempotency_key"]):
            self.assertRegex(value, connect.IDENT_RE)
        for node_id in (PC, MOBILE, CLOUD, PC2):
            self.assertRegex(node_id, connect.NODE_RE)

    def test_fixtures_follow_the_contract(self) -> None:
        self.assertEqual(set(_spec()), set(JOB_FIELDS))
        for kind in CONSTANTS["NODE_KINDS"]:
            self.assertEqual(set(_node(PC, kind)), set(NODE_FIELDS))

    def test_implementation_is_imported_only_inside_tests(self) -> None:
        for item in self.tree.body:
            if isinstance(item, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in item.names] + [getattr(item, "module", None) or ""]
                self.assertFalse([name for name in names if "distributed" in name])


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.module = importlib.import_module("hefesto.distributed")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.now = START
        self.effects: list[str] = []

    def clock(self) -> float:
        return self.now

    def coordinator(self, node_id: str = PC, locks: Any = None) -> Any:
        """Cada llamada es una instancia nueva sobre el mismo directorio (equivale a reiniciar)."""
        return self.module.Coordinator(self.tmp / f"coordinator-{node_id}", node_id, clock=self.clock, locks=locks)

    def executor(self, node_id: str = PC) -> Any:
        return self.module.Executor(self.tmp / f"executor-{node_id}", node_id, clock=self.clock)

    def handler(self, lease: dict[str, Any]) -> dict[str, Any]:
        self.effects.append(lease["idempotency_key"])
        return {"artifact": "ok"}

    def failing(self, lease: dict[str, Any]) -> dict[str, Any]:
        self.effects.append(lease["idempotency_key"])
        raise RuntimeError("fallo del efecto")

    def power_loss(self, lease: dict[str, Any]) -> dict[str, Any]:
        self.effects.append(lease["idempotency_key"])
        raise _PowerLoss

    def leased(self, coordinator: Any, nodes: list[dict[str, Any]] | None = None, **changes: Any) -> dict[str, Any]:
        job = coordinator.submit(_spec(**changes))
        return coordinator.assign(job["job_id"], [_node(PC, "pc")] if nodes is None else nodes)

    def observe(self, executor: Any, lease: dict[str, Any]) -> dict[str, Any]:
        return executor.inspect(lease["owner_id"], lease["project"], lease["idempotency_key"])

    def after_expiry(self, lease: dict[str, Any]) -> None:
        self.now = lease["expires_at"] + 1

    def assert_rejected(self, reasons: str | tuple[str, ...], function: Callable[..., Any], *args: Any) -> Any:
        with self.assertRaises(self.module.DistributedError) as caught:
            function(*args)
        self.assertIn(caught.exception.reason, (reasons,) if isinstance(reasons, str) else reasons)
        return caught.exception


class SurfaceContractTests(_Case):
    def test_constants_and_signatures(self) -> None:
        self.assertTrue(issubclass(self.module.DistributedError, HefestoError))
        for name, value in CONSTANTS.items():
            with self.subTest(constant=name):
                self.assertEqual(getattr(self.module, name), value)
        for name, parameters in FUNCTIONS.items():
            self.assertEqual(tuple(inspect.signature(getattr(self.module, name)).parameters), parameters)
        for class_name, methods in API.items():
            for method, parameters in methods.items():
                with self.subTest(member=f"{class_name}.{method}"):
                    function = getattr(getattr(self.module, class_name), method)
                    self.assertEqual(tuple(inspect.signature(function).parameters)[1:], parameters)

    def test_module_is_pure_logic_without_memory_access(self) -> None:
        tree = ast.parse(Path(self.module.__file__).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for item in ast.walk(tree):
            if isinstance(item, ast.Import):
                imported.update(part for alias in item.names for part in alias.name.split("."))
            elif isinstance(item, ast.ImportFrom):
                imported.update((item.module or "").split("."))
                imported.update(alias.name for alias in item.names)
        forbidden = {"socket", "subprocess", "urllib", "http", "memory", "vault", "learning", "hermes_bridge"}
        self.assertFalse(imported & forbidden)


class SelectionContractTests(_Case):
    def select(self, requirements: dict[str, Any], nodes: list[dict[str, Any]], origin: str = PC) -> dict[str, Any]:
        return self.module.select_executor(requirements, nodes, origin)

    def test_report_shape(self) -> None:
        result = self.select(_requirements(capabilities=["build.compile"]),
                             [_node(MOBILE, "mobile"), _node(PC, "pc")])
        self.assertEqual(result, {"node_id": PC, "ranking": [PC], "rejected": {MOBILE: ["capabilities"]}})

    def test_each_criterion_rejects(self) -> None:
        cases: tuple[tuple[str, str, dict[str, Any], dict[str, Any]], ...] = (
            ("offline", "pc", {}, {"online": False}),
            ("capabilities", "pc", {"capabilities": ["files.read", "gpu.cuda"]}, {}),
            ("platform", "pc", {"platforms": ["linux"]}, {}),
            ("ram", "pc", {"min_ram_mb": 65536}, {}),
            ("cpu", "pc", {"min_cpu_cores": 64}, {}),
            ("gpu", "pc", {"gpu": True}, {"gpu": False}),
            ("storage", "pc", {"min_storage_mb": 10 ** 9}, {}),
            ("latency", "pc", {"max_latency_ms": 5}, {}),
            ("cost", "pc", {"max_cost": 0.5}, {"cost": 1.0}),
            ("load", "pc", {}, {"load": 0.99}),
            ("battery", "mobile", {}, {"battery": 19}),
            ("battery", "mobile", {}, {"battery": None}),
            ("temperature", "mobile", {}, {"temperature_c": 43.0}),
            ("temperature", "pc", {}, {"temperature_c": 90.0}),
        )
        for reason, kind, required, changes in cases:
            with self.subTest(reason=reason, kind=kind, changes=changes):
                result = self.select(_requirements(**required), [_node(PC, kind, **changes)])
                self.assertEqual(result, {"node_id": None, "ranking": [], "rejected": {PC: [reason]}})

    def test_limits_are_inclusive_and_charging_overrides_low_battery(self) -> None:
        for node in (_node(PC, "mobile", battery=5, charging=True), _node(PC, "mobile", battery=20),
                     _node(PC, "mobile", temperature_c=42.0), _node(PC, "pc", load=0.95),
                     _node(PC, "pc", temperature_c=None)):
            with self.subTest(node=node):
                self.assertEqual(self.select(_requirements(), [node])["node_id"], PC)

    def test_all_reasons_are_reported_in_order(self) -> None:
        node = _node(PC, "pc", online=False, load=1.0)
        result = self.select(_requirements(min_ram_mb=10 ** 7), [node])
        self.assertEqual(result["rejected"], {PC: ["offline", "ram", "load"]})

    def test_data_policy_limits_destinations(self) -> None:
        nodes = [_node(PC, "pc"), _node(MOBILE, "mobile"), _node(CLOUD, "cloud")]
        only = self.select(_requirements(data_policy="origin_only"), nodes, MOBILE)
        self.assertEqual(only["ranking"], [MOBILE])
        self.assertEqual(only["rejected"], {PC: ["data_policy"], CLOUD: ["data_policy"]})
        private = self.select(_requirements(data_policy="private"), nodes, MOBILE)
        self.assertEqual(sorted(private["ranking"]), sorted([PC, MOBILE]))
        self.assertEqual(private["rejected"], {CLOUD: ["data_policy"]})
        self.assertEqual(len(self.select(_requirements(data_policy="cloud_allowed"), nodes, MOBILE)["ranking"]), 3)

    def test_workload_preference(self) -> None:
        for workload, kind in (("proximity", "mobile"), ("heavy_analysis", "pc"), ("build", "pc"),
                               ("inference", "cloud")):
            ids = {"pc": PC, "mobile": MOBILE, "cloud": CLOUD}
            nodes = [_node(node_id, name, **({"latency_ms": 300, "load": 0.8} if name == kind else {}))
                     for name, node_id in ids.items()]
            required = _requirements(data_policy="cloud_allowed", capabilities=["files.read"], workload=workload)
            with self.subTest(workload=workload):
                self.assertEqual(self.select(required, nodes)["node_id"], ids[kind])

    def test_preference_never_overrides_eligibility_or_policy(self) -> None:
        hot = [_node(MOBILE, "mobile", temperature_c=50.0), _node(PC, "pc")]
        result = self.select(_requirements(workload="proximity"), hot)
        self.assertEqual((result["node_id"], result["rejected"]), (PC, {MOBILE: ["temperature"]}))
        result = self.select(_requirements(workload="inference"), [_node(CLOUD, "cloud"), _node(PC, "pc")])
        self.assertEqual(result["node_id"], PC)

    def test_ties_are_deterministic(self) -> None:
        for field, better, worse in (("load", 0.1, 0.7), ("latency_ms", 2, 200), ("cost", 0.0, 3.0)):
            nodes = [_node(PC, "pc", **{field: worse}), _node(PC2, "pc", **{field: better})]
            for order in (nodes, nodes[::-1]):
                with self.subTest(field=field, first=order[0]["node_id"]):
                    self.assertEqual(self.select(_requirements(), order)["ranking"], [PC2, PC])
        for order in ([_node(PC, "pc"), _node(PC2, "pc")], [_node(PC2, "pc"), _node(PC, "pc")]):
            self.assertEqual(self.select(_requirements(), order)["ranking"], [PC, PC2])

    def test_invalid_requirements(self) -> None:
        for required in ({}, {"data_policy": "public"}, _requirements(min_ram=1), _requirements(min_ram_mb="1"),
                         _requirements(workload="mining"), _requirements(capabilities="files.read")):
            with self.subTest(requirements=required):
                self.assert_rejected("invalid_requirements", self.module.select_executor, required,
                                     [_node(PC, "pc")], PC)

    def test_invalid_nodes(self) -> None:
        incomplete = _node(PC, "pc")
        del incomplete["ram_mb"]
        vectors = ([incomplete], [_node(PC, "pc", extra=1)], [{**_node(PC, "pc"), "kind": "tv"}],
                   [_node(PC, "pc"), _node(PC, "pc")], [_node(PC, "mobile", battery=150)],
                   [_node(PC, "pc", load="0")], [_node(PC, "pc", online="yes")])
        for nodes in vectors:
            with self.subTest(nodes=nodes):
                self.assert_rejected("invalid_node", self.module.select_executor, _requirements(), nodes, PC)


class JobContractTests(_Case):
    def test_ids_are_global(self) -> None:
        first = self.coordinator(PC).submit(_spec())
        second = self.coordinator(MOBILE).submit(_spec())
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertRegex(first["job_id"], r"^[0-9a-f-]{32,128}\Z")
        self.assertLessEqual(set(RECORD_FIELDS), set(first))
        self.assertEqual((first["origin_id"], first["owner_id"], first["state"], first["attempts"]),
                         (PC, PC, "queued", 0))
        self.assertEqual(self.coordinator(PC).job(first["job_id"]), first)

    def test_idempotency_key_deduplicates_submission(self) -> None:
        first = self.coordinator().submit(_spec())
        self.assertEqual(self.coordinator().submit(_spec())["job_id"], first["job_id"])
        self.assert_rejected("idempotency_conflict", self.coordinator().submit, _spec(inputs={"target": "debug"}))
        other = self.coordinator().submit(_spec(project="beta"))
        self.assertNotEqual(other["job_id"], first["job_id"])
        self.assertEqual(len(self.coordinator().jobs()), 2)

    def test_invalid_specs_leave_no_job(self) -> None:
        marker = "valor-privado-7901"
        vectors: list[dict[str, Any]] = [_spec(extra=1), _spec(idempotent="yes"), _spec(writes=1),
                                         _spec(project="*"), _spec(tool="../x"), _spec(idempotency_key=""),
                                         _spec(inputs="texto")]
        for field in JOB_FIELDS:
            vectors.append({key: value for key, value in _spec().items() if key != field})
        for key in ("memory", "credential", "credentials", "token", "secret", "password", "cmd", "script"):
            vectors.append(_spec(inputs={"nested": [{key: marker}]}))
        coordinator = self.coordinator()
        for spec in vectors:
            with self.subTest(spec=spec):
                error = self.assert_rejected("invalid_job", coordinator.submit, spec)
                self.assertNotIn(marker, str(error))
        self.assert_rejected("invalid_requirements", coordinator.submit, _spec(requirements={}))
        self.assertEqual(coordinator.jobs(), [])

    def test_unknown_job(self) -> None:
        coordinator = self.coordinator()
        self.assert_rejected("unknown_job", coordinator.job, "0" * 32)
        self.assert_rejected("unknown_job", coordinator.assign, "0" * 32, [_node(PC, "pc")])
        self.assert_rejected("unknown_job", coordinator.cancel, "0" * 32)

    def test_corrupt_state_fails_closed(self) -> None:
        lease = self.leased(self.coordinator(), writes=True)
        self.executor().execute(lease, self.handler)
        for root in (self.tmp / f"coordinator-{PC}", self.tmp / f"executor-{PC}"):
            files = _files(root)
            self.assertTrue(files)
            for path in files:
                path.write_bytes(b"{corrupto")
        self.assert_rejected("state_invalid", lambda: self.coordinator().jobs())
        self.assert_rejected("state_invalid", lambda: self.coordinator().submit(_spec()))
        self.assert_rejected("state_invalid", lambda: self.executor().execute(lease, self.handler))
        self.assertEqual(len(self.effects), 1)
        for path in _files(self.tmp):
            self.assertEqual(path.read_bytes(), b"{corrupto")


class LeaseContractTests(_Case):
    def test_lease_shape(self) -> None:
        coordinator = self.coordinator()
        lease = self.leased(coordinator)
        self.assertEqual(set(lease), set(LEASE_FIELDS))
        self.assertEqual((lease["executor_id"], lease["owner_id"], lease["origin_id"], lease["attempt"]),
                         (PC, PC, PC, 1))
        self.assertEqual((lease["issued_at"], lease["expires_at"]), (START, START + TTL))
        self.assertIs(type(lease["fencing_token"]), int)
        self.assertGreater(lease["fencing_token"], 0)
        self.assertIsNone(lease["checkpoint"])
        self.assertIsNone(lease["approval"])
        self.assertEqual(json.loads(json.dumps(lease)), lease)
        record = coordinator.job(lease["job_id"])
        self.assertEqual((record["state"], record["attempts"]), ("running", 1))

    def test_no_eligible_executor_keeps_the_job_queued(self) -> None:
        coordinator = self.coordinator()
        job_id = coordinator.submit(_spec())["job_id"]
        for nodes in ([], [_node(PC, "pc", online=False)], [_node(CLOUD, "cloud")]):
            self.assert_rejected("no_eligible_executor", coordinator.assign, job_id, nodes)
        self.assertEqual((coordinator.job(job_id)["state"], coordinator.job(job_id)["attempts"]), ("queued", 0))

    def test_live_lease_is_exclusive(self) -> None:
        coordinator = self.coordinator()
        lease = self.leased(coordinator)
        self.assert_rejected("job_not_assignable", self.coordinator().assign, lease["job_id"], [_node(PC2, "pc")])

    def test_concurrent_assignment_grants_one_lease(self) -> None:
        job_id = self.coordinator().submit(_spec())["job_id"]
        instances = [self.coordinator() for _ in range(8)]
        leases: list[Any] = []
        errors: list[str] = []

        def assign(instance: Any) -> None:
            try:
                leases.append(instance.assign(job_id, [_node(PC, "pc")]))
            except self.module.DistributedError as exc:
                errors.append(exc.reason)

        threads = [threading.Thread(target=assign, args=(instance,)) for instance in instances]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(leases), 1)
        self.assertEqual(errors, ["job_not_assignable"] * 7)

    def test_fencing_tokens_grow_across_jobs_and_restarts(self) -> None:
        first = self.leased(self.coordinator(), idempotency_key="job.one")
        second = self.leased(self.coordinator(), idempotency_key="job.two")
        self.after_expiry(second)
        self.coordinator().expire()
        third = self.coordinator().assign(first["job_id"], [_node(PC, "pc")])
        tokens = [first["fencing_token"], second["fencing_token"], third["fencing_token"]]
        self.assertEqual(tokens, sorted(set(tokens)))
        self.assertEqual(len({first["lease_id"], second["lease_id"], third["lease_id"]}), 3)

    def test_heartbeat_extends_the_lease(self) -> None:
        coordinator = self.coordinator()
        lease = self.leased(coordinator)
        self.now = START + 50
        renewed = coordinator.heartbeat(lease)
        self.assertEqual(renewed, {**lease, "expires_at": START + 50 + TTL})
        self.now = renewed["expires_at"]
        self.assertEqual(self.coordinator().expire(), [])
        self.assert_rejected("lease_mismatch", coordinator.heartbeat, {**renewed, "lease_id": "0" * 32})
        self.now += 1
        self.assert_rejected("lease_expired", coordinator.heartbeat, renewed)

    def test_expired_lease_of_a_safe_job_is_requeued(self) -> None:
        coordinator = self.coordinator()
        lease = self.leased(coordinator)
        self.after_expiry(lease)
        changed = coordinator.expire()
        self.assertEqual([(item["job_id"], item["state"]) for item in changed], [(lease["job_id"], "queued")])
        self.assertEqual(coordinator.expire(), [])
        self.assert_rejected(("stale_fencing", "lease_expired"), coordinator.heartbeat, lease)
        again = coordinator.assign(lease["job_id"], [_node(PC2, "pc")])
        self.assertEqual((again["attempt"], again["executor_id"]), (2, PC2))
        self.assertGreater(again["fencing_token"], lease["fencing_token"])

    def test_late_result_with_obsolete_fencing_is_rejected(self) -> None:
        coordinator = self.coordinator()
        old = self.leased(coordinator)
        late = self.executor(PC).execute(old, self.handler)
        self.after_expiry(old)
        coordinator.expire()
        self.assert_rejected(("stale_fencing", "lease_expired"), coordinator.report, late)
        new = coordinator.assign(old["job_id"], [_node(PC2, "pc")])
        self.assert_rejected("stale_fencing", coordinator.report, late)
        self.assert_rejected("stale_fencing", coordinator.heartbeat, old)
        self.assert_rejected("stale_fencing", coordinator.checkpoint, old, {"step": 9})
        self.assertEqual(coordinator.job(old["job_id"])["state"], "running")
        good = self.executor(PC2).execute(new, lambda lease: {"artifact": "nuevo"})
        self.assertEqual(coordinator.report(good)["state"], "succeeded")
        self.assert_rejected("stale_fencing", self.coordinator().report, late)
        self.assertEqual(self.coordinator().job(old["job_id"])["output"], {"artifact": "nuevo"})

    def test_result_after_expiry_is_rejected_without_a_sweep(self) -> None:
        coordinator = self.coordinator()
        lease = self.leased(coordinator)
        result = self.executor().execute(lease, self.handler)
        self.after_expiry(lease)
        self.assert_rejected("lease_expired", coordinator.report, result)
        self.assertEqual(coordinator.job(lease["job_id"])["state"], "queued")

    def test_forged_or_malformed_results_are_rejected(self) -> None:
        coordinator = self.coordinator()
        lease = self.leased(coordinator)
        result = self.executor().execute(lease, self.handler)
        self.assertEqual(set(result), set(RESULT_FIELDS))
        for change in ({"fencing_token": result["fencing_token"] + 1}, {"lease_id": "0" * 32},
                       {"executor_id": PC2}, {"project": "beta"}, {"idempotency_key": "otra.clave"}):
            with self.subTest(change=change):
                self.assert_rejected("lease_mismatch", coordinator.report, {**result, **change})
        self.assert_rejected("not_owner", coordinator.report, {**result, "owner_id": MOBILE})
        self.assert_rejected("unknown_job", coordinator.report, {**result, "job_id": "0" * 32})
        for broken in ({**result, "status": "done"}, {**result, "memory": "x"},
                       {key: value for key, value in result.items() if key != "status"}):
            self.assert_rejected("invalid_result", coordinator.report, broken)
        self.assertEqual(coordinator.job(lease["job_id"])["state"], "running")

    def test_duplicate_results_are_deduplicated(self) -> None:
        coordinator = self.coordinator()
        lease = self.leased(coordinator)
        result = self.executor().execute(lease, self.handler)
        done = coordinator.report(result)
        self.assertEqual((done["state"], done["output"]), ("succeeded", {"artifact": "ok"}))
        self.after_expiry(lease)
        self.assertEqual(self.coordinator().report(result), done)
        self.assert_rejected("result_conflict", coordinator.report, {**result, "output": {"artifact": "otro"}})
        self.assert_rejected("job_not_assignable", coordinator.assign, lease["job_id"], [_node(PC, "pc")])
        self.assertEqual(coordinator.expire(), [])
        self.assertEqual(coordinator.cancel(lease["job_id"]), done)

    def test_executor_validates_the_lease_before_any_effect(self) -> None:
        lease = self.leased(self.coordinator())
        executor = self.executor()
        self.assert_rejected("lease_mismatch", self.executor(PC2).execute, lease, self.handler)
        broken = {key: value for key, value in lease.items() if key != "fencing_token"}
        self.assert_rejected("invalid_lease", executor.execute, broken, self.handler)
        self.after_expiry(lease)
        self.assert_rejected("lease_expired", executor.execute, lease, self.handler)
        self.assertEqual(self.effects, [])

    def test_executor_rejects_an_older_fencing_token(self) -> None:
        coordinator = self.coordinator()
        old = self.leased(coordinator)
        coordinator.report(self.executor().execute(old, self.failing))
        new = coordinator.assign(old["job_id"], [_node(PC, "pc")])
        self.executor().execute(new, self.handler)
        self.assert_rejected("stale_fencing", self.executor().execute, old, self.handler)
        self.assertEqual(len(self.effects), 2)

    def test_automatic_retries_are_bounded(self) -> None:
        for mode in ("failed", "expired"):
            coordinator = self.coordinator()
            job_id = coordinator.submit(_spec(idempotency_key=f"retry.{mode}"))["job_id"]
            for attempt in (1, 2, 3):
                lease = coordinator.assign(job_id, [_node(PC, "pc")])
                self.assertEqual(lease["attempt"], attempt)
                if mode == "failed":
                    result = self.executor().execute(lease, self.failing)
                    self.assertEqual(result["status"], "failed")
                    coordinator.report(result)
                else:
                    self.after_expiry(lease)
                    coordinator.expire()
            with self.subTest(mode=mode):
                self.assertEqual(coordinator.job(job_id)["state"], "failed")
                self.assert_rejected("job_not_assignable", coordinator.assign, job_id, [_node(PC, "pc")])

    def test_checkpoint_survives_restart(self) -> None:
        coordinator = self.coordinator()
        lease = self.leased(coordinator)
        for data in (None, [1], {"memory": "x"}, {"nested": {"token": "x"}}):
            self.assert_rejected("invalid_checkpoint", coordinator.checkpoint, lease, data)
        self.assertEqual(coordinator.checkpoint(lease, {"step": 2})["checkpoint"], {"step": 2})
        self.after_expiry(lease)
        self.assert_rejected("lease_expired", self.coordinator().checkpoint, lease, {"step": 3})
        self.coordinator().expire()
        again = self.coordinator().assign(lease["job_id"], [_node(PC2, "pc")])
        self.assertEqual(again["checkpoint"], {"step": 2})


class DeliveryContractTests(_Case):
    def test_redelivery_runs_the_effect_once(self) -> None:
        for idempotent in (True, False):
            self.effects.clear()
            lease = self.leased(self.coordinator(), idempotent=idempotent, idempotency_key=f"once.k{int(idempotent)}")
            results = [self.executor().execute(lease, self.handler) for _ in range(3)]
            with self.subTest(idempotent=idempotent):
                self.assertEqual(len(self.effects), 1)
                self.assertEqual([item["deduplicated"] for item in results], [False, True, True])
                self.assertEqual({item["status"] for item in results}, {"succeeded"})
                self.assertEqual([item["output"] for item in results], [{"artifact": "ok"}] * 3)

    def test_new_lease_for_a_completed_key_does_not_run_again(self) -> None:
        coordinator = self.coordinator()
        old = self.leased(coordinator)
        self.executor().execute(old, self.handler)
        self.after_expiry(old)
        coordinator.expire()
        new = coordinator.assign(old["job_id"], [_node(PC, "pc")])
        result = self.executor().execute(new, self.handler)
        self.assertEqual((result["deduplicated"], result["fencing_token"], result["lease_id"]),
                         (True, new["fencing_token"], new["lease_id"]))
        self.assertEqual(coordinator.report(result)["state"], "succeeded")
        self.assertEqual(len(self.effects), 1)

    def test_same_key_with_other_content_is_a_conflict(self) -> None:
        lease = self.leased(self.coordinator())
        self.executor().execute(lease, self.handler)
        changed = {**lease, "inputs": {"target": "debug"}}
        self.assert_rejected("idempotency_conflict", self.executor().execute, changed, self.handler)
        self.assertEqual(len(self.effects), 1)

    def test_no_exactly_once_promise_for_external_effects(self) -> None:
        self.assertEqual((self.module.DELIVERY, self.module.EXACTLY_ONCE_EXTERNAL_EFFECTS), ("at-least-once", False))
        lease = self.leased(self.coordinator())
        with self.assertRaises(_PowerLoss):
            self.executor().execute(lease, self.power_loss)
        result = self.executor().execute(lease, self.handler)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.effects, [lease["idempotency_key"]] * 2)

    def test_non_idempotent_effect_is_never_repeated_blindly(self) -> None:
        for number, failure in enumerate((self.failing, self.power_loss)):
            self.effects.clear()
            coordinator = self.coordinator()
            lease = self.leased(coordinator, idempotent=False, idempotency_key=f"send.k{number}")
            with self.subTest(failure=failure.__name__):
                if failure == self.power_loss:
                    with self.assertRaises(_PowerLoss):
                        self.executor().execute(lease, failure)
                else:
                    self.assertEqual(self.executor().execute(lease, failure)["status"], "ambiguous")
                result = self.executor().execute(lease, self.handler)
                self.assertEqual((result["status"], result["deduplicated"]), ("ambiguous", True))
                self.assertEqual(len(self.effects), 1)
                self.assertEqual(coordinator.report(result)["state"], "needs_reconciliation")
                self.assert_rejected("needs_reconciliation", coordinator.assign, lease["job_id"], [_node(PC, "pc")])


class ReconciliationContractTests(_Case):
    def ambiguous(self, key: str = "send.k1", **changes: Any) -> tuple[Any, dict[str, Any]]:
        """Apagón a mitad de un efecto no idempotente y lease vencido."""
        coordinator = self.coordinator()
        lease = self.leased(coordinator, idempotent=False, idempotency_key=key, **changes)
        with self.assertRaises(_PowerLoss):
            self.executor().execute(lease, self.power_loss)
        self.after_expiry(lease)
        coordinator.expire()
        return coordinator, lease

    def test_non_idempotent_ambiguity_blocks_reassignment(self) -> None:
        coordinator, lease = self.ambiguous()
        job_id = lease["job_id"]
        self.assertEqual(coordinator.job(job_id)["state"], "needs_reconciliation")
        self.assertEqual(coordinator.expire(), [])
        self.assert_rejected("needs_reconciliation", coordinator.assign, job_id, [_node(PC2, "pc")])
        observation = self.observe(self.executor(), lease)
        self.assertEqual(set(observation), set(OBSERVATION_FIELDS))
        self.assertEqual((observation["state"], observation["output"]), ("started", None))
        self.assert_rejected("ambiguous_result", coordinator.reconcile, job_id, observation)
        self.assertEqual(self.coordinator().job(job_id)["state"], "needs_reconciliation")
        self.assertEqual(len(self.effects), 1)

    def test_writing_job_is_not_retried_automatically(self) -> None:
        coordinator = self.coordinator()
        lease = self.leased(coordinator, writes=True)
        self.after_expiry(lease)
        coordinator.expire()
        self.assertEqual(coordinator.job(lease["job_id"])["state"], "needs_reconciliation")

    def test_foreign_observations_are_rejected(self) -> None:
        coordinator, lease = self.ambiguous()
        observation = self.observe(self.executor(), lease)
        for change in ({"executor_id": PC2}, {"owner_id": MOBILE}, {"project": "beta"},
                       {"idempotency_key": "otra.clave"}, {"state": "done"}):
            with self.subTest(change=change):
                self.assert_rejected("observation_mismatch", coordinator.reconcile, lease["job_id"],
                                     {**observation, "state": "succeeded", "output": {}, **change})
        self.assertEqual(coordinator.job(lease["job_id"])["state"], "needs_reconciliation")

    def test_only_pending_jobs_are_reconciled(self) -> None:
        coordinator = self.coordinator()
        job_id = coordinator.submit(_spec())["job_id"]
        observation = self.executor().inspect(PC, "alpha", "alpha.build.1")
        self.assertEqual(observation["state"], "not_started")
        self.assert_rejected("job_not_reconcilable", coordinator.reconcile, job_id, observation)
        self.assert_rejected("job_not_reconcilable", coordinator.resolve, job_id, "retry", "persona")

    def test_human_resolution_is_mandatory_and_explicit(self) -> None:
        for decision, state in (("applied", "succeeded"), ("abandon", "failed"), ("retry", "queued")):
            coordinator, lease = self.ambiguous(f"send.{decision}")
            job_id = lease["job_id"]
            for approver in (None, "", "   "):
                self.assert_rejected("approval_required", coordinator.resolve, job_id, decision, approver)
            self.assert_rejected("invalid_decision", coordinator.resolve, job_id, "ignore", "persona")
            with self.subTest(decision=decision):
                self.assertEqual(coordinator.resolve(job_id, decision, "persona")["state"], state)

    def test_approved_retry_allows_exactly_one_more_execution(self) -> None:
        coordinator, lease = self.ambiguous()
        coordinator.resolve(lease["job_id"], "retry", "persona")
        retry = self.coordinator().assign(lease["job_id"], [_node(PC, "pc")])
        self.assertEqual(retry["approval"], "persona")
        with self.assertRaises(_PowerLoss):
            self.executor().execute(retry, self.power_loss)
        self.assertEqual(self.executor().execute(retry, self.handler)["status"], "ambiguous")
        self.assertEqual(len(self.effects), 2)

    def test_cancellation_is_idempotent_and_honest(self) -> None:
        coordinator = self.coordinator()
        queued = coordinator.submit(_spec(idempotency_key="job.queued"))["job_id"]
        cancelled = coordinator.cancel(queued)
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(coordinator.cancel(queued), cancelled)

        safe = self.leased(coordinator, idempotency_key="job.safe")
        result = self.executor().execute(safe, self.handler)
        self.assertEqual(coordinator.cancel(safe["job_id"])["state"], "cancelled")
        self.assert_rejected(("stale_fencing", "lease_expired"), coordinator.report, result)
        self.assertEqual(coordinator.job(safe["job_id"])["state"], "cancelled")

        unsafe = self.leased(coordinator, idempotency_key="job.unsafe", idempotent=False)
        pending = coordinator.cancel(unsafe["job_id"])
        self.assertEqual((pending["state"], pending["reason"]), ("needs_reconciliation", "cancel_requested"))
        observation = self.observe(self.executor(), unsafe)
        self.assert_rejected("lease_active", coordinator.reconcile, unsafe["job_id"], observation)
        self.after_expiry(unsafe)
        self.assertEqual(coordinator.reconcile(unsafe["job_id"], observation)["state"], "cancelled")


class ProjectLockContractTests(_Case):
    def pair(self, coordinator: Any) -> tuple[str, str]:
        first = coordinator.submit(_spec(writes=True, idempotency_key="edit.one"))["job_id"]
        second = coordinator.submit(_spec(writes=True, idempotency_key="edit.two"))["job_id"]
        return first, second

    def test_second_node_cannot_modify_the_same_project(self) -> None:
        coordinator = self.coordinator()
        first, second = self.pair(coordinator)
        lease = coordinator.assign(first, [_node(PC, "pc")])
        self.assert_rejected("project_locked", coordinator.assign, second, [_node(MOBILE, "mobile")])
        self.assertEqual((coordinator.job(second)["state"], coordinator.job(second)["attempts"]), ("queued", 0))
        self.leased(coordinator, [_node(MOBILE, "mobile")], writes=True, project="beta")
        self.leased(coordinator, [_node(MOBILE, "mobile")], idempotency_key="read.only")
        coordinator.report(self.executor().execute(lease, self.handler))
        self.assertEqual(coordinator.assign(second, [_node(MOBILE, "mobile")])["executor_id"], MOBILE)

    def test_ambiguous_write_keeps_the_lock_until_reconciled(self) -> None:
        coordinator = self.coordinator()
        first, second = self.pair(coordinator)
        lease = coordinator.assign(first, [_node(PC, "pc")])
        self.executor().execute(lease, self.handler)
        self.after_expiry(lease)
        coordinator.expire()
        self.assert_rejected("project_locked", self.coordinator().assign, second, [_node(MOBILE, "mobile")])
        done = coordinator.reconcile(first, self.observe(self.executor(), lease))
        self.assertEqual(done["state"], "succeeded")
        coordinator.assign(second, [_node(MOBILE, "mobile")])

    def test_finished_failure_releases_the_lock(self) -> None:
        coordinator = self.coordinator()
        first, second = self.pair(coordinator)
        lease = coordinator.assign(first, [_node(PC, "pc")])
        coordinator.report(self.executor().execute(lease, self.failing))
        coordinator.assign(second, [_node(MOBILE, "mobile")])

    def test_orchestrators_share_the_lock_authority(self) -> None:
        directory = self.tmp / "locks"
        pc = self.coordinator(PC, self.module.ProjectLocks(directory, clock=self.clock))
        mobile = self.coordinator(MOBILE, self.module.ProjectLocks(directory, clock=self.clock))
        lease = self.leased(pc, writes=True)
        job_id = mobile.submit(_spec(writes=True))["job_id"]
        self.assert_rejected("project_locked", mobile.assign, job_id, [_node(MOBILE, "mobile")])
        pc.report(self.executor().execute(lease, self.handler))
        mobile.assign(job_id, [_node(MOBILE, "mobile")])

    def test_lock_registry(self) -> None:
        locks = self.module.ProjectLocks(self.tmp / "locks", clock=self.clock)
        record = locks.acquire("alpha", PC, "job.one")
        self.assertEqual(set(record), {"project", "holder_id", "job_id", "token"})
        self.assertEqual(locks.acquire("alpha", PC, "job.one"), record)
        self.now += 10 ** 6
        for holder, job_id in ((MOBILE, "job.two"), (PC, "job.two"), (MOBILE, "job.one")):
            self.assert_rejected("project_locked", locks.acquire, "alpha", holder, job_id)
        restarted = self.module.ProjectLocks(self.tmp / "locks", clock=self.clock)
        self.assertEqual(restarted.holder("alpha"), record)
        self.assert_rejected("stale_fencing", restarted.release, "alpha", "job.one", record["token"] + 1)
        self.assert_rejected("stale_fencing", restarted.release, "alpha", "job.two", record["token"])
        restarted.release("alpha", "job.one", record["token"])
        self.assertIsNone(locks.holder("alpha"))
        newer = locks.acquire("alpha", MOBILE, "job.two")
        self.assertGreater(newer["token"], record["token"])
        self.assert_rejected("stale_fencing", locks.release, "alpha", "job.one", record["token"])

    def test_concurrent_acquisition_has_one_winner(self) -> None:
        instances = [self.module.ProjectLocks(self.tmp / "locks", clock=self.clock) for _ in range(8)]
        winners: list[str] = []

        def acquire(index: int) -> None:
            try:
                winners.append(instances[index].acquire("alpha", PC, f"job.n{index}")["job_id"])
            except self.module.DistributedError as exc:
                self.assertEqual(exc.reason, "project_locked")

        threads = [threading.Thread(target=acquire, args=(index,)) for index in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(winners), 1)
        self.assertEqual(instances[0].holder("alpha")["job_id"], winners[0])


class OwnershipContractTests(_Case):
    def test_only_the_owner_manages_a_job(self) -> None:
        pc, mobile = self.coordinator(PC), self.coordinator(MOBILE)
        lease = self.leased(pc)
        result = self.executor().execute(lease, self.handler)
        self.assert_rejected("not_owner", mobile.report, result)
        self.assert_rejected("not_owner", mobile.heartbeat, lease)
        self.assert_rejected("unknown_job", mobile.cancel, lease["job_id"])
        self.assertEqual(mobile.jobs(), [])
        self.assertEqual(pc.report(result)["owner_id"], PC)

    def test_explicit_transfer(self) -> None:
        pc, mobile = self.coordinator(PC), self.coordinator(MOBILE)
        lease = self.leased(pc)
        job_id = lease["job_id"]
        self.assert_rejected("job_not_transferable", pc.transfer, job_id, MOBILE, "persona")
        self.after_expiry(lease)
        pc.expire()
        self.assert_rejected("approval_required", pc.transfer, job_id, MOBILE, "")
        bundle = pc.transfer(job_id, MOBILE, "persona")
        self.assertEqual(set(bundle), set(TRANSFER_FIELDS))
        self.assertEqual(self.coordinator(PC).transfer(job_id, MOBILE, "persona"), bundle)
        self.assert_rejected("not_owner", pc.transfer, job_id, PC2, "persona")
        self.assert_rejected("not_owner", pc.assign, job_id, [_node(PC, "pc")])
        self.assert_rejected("not_owner", pc.cancel, job_id)
        self.assertEqual(pc.job(job_id)["owner_id"], MOBILE)
        self.assert_rejected("not_owner", self.coordinator(PC2).accept_transfer, bundle)
        for broken in ({**bundle, "memory": "x"}, {key: value for key, value in bundle.items() if key != "spec"}):
            self.assert_rejected("invalid_transfer", mobile.accept_transfer, broken)
        accepted = mobile.accept_transfer(bundle)
        self.assertEqual((accepted["job_id"], accepted["origin_id"], accepted["owner_id"], accepted["state"]),
                         (job_id, PC, MOBILE, "queued"))
        new = mobile.assign(job_id, [_node(PC, "pc")])
        self.assertGreater(new["fencing_token"], bundle["fencing_token"])
        self.assertEqual((new["origin_id"], new["owner_id"], new["attempt"]), (PC, MOBILE, 2))
        self.assertEqual(self.coordinator(MOBILE).accept_transfer(bundle)["state"], "running")
        self.assertEqual(len(mobile.jobs()), 1)

    def test_memory_and_credentials_never_travel(self) -> None:
        pc = self.coordinator(PC)
        lease = self.leased(pc)
        result = self.executor().execute(lease, self.handler)
        pc.report(result)
        queued = pc.submit(_spec(idempotency_key="job.queued"))["job_id"]
        bundle = pc.transfer(queued, MOBILE, "persona")
        self.assertEqual(set(lease), set(LEASE_FIELDS))
        self.assertEqual(set(result), set(RESULT_FIELDS))
        self.assertEqual(set(bundle["spec"]), set(JOB_FIELDS))
        self.assertEqual(_files(self.tmp / f"coordinator-{MOBILE}"), [])


class ScenarioContractTests(_Case):
    def test_pc_solo(self) -> None:
        coordinator = self.coordinator(PC)
        lease = self.leased(coordinator, writes=True, requirements=_requirements(data_policy="origin_only"))
        done = coordinator.report(self.executor(PC).execute(lease, self.handler))
        self.assertEqual((done["state"], done["owner_id"], lease["executor_id"]), ("succeeded", PC, PC))
        self.assertEqual(len(self.effects), 1)

    def test_mobile_solo(self) -> None:
        coordinator = self.coordinator(MOBILE)
        offline = [_node(MOBILE, "mobile"), _node(PC, "pc", online=False)]
        photo = self.leased(coordinator, offline, tool="camera.capture", idempotency_key="photo.one",
                            requirements=_requirements(capabilities=["camera.capture"], workload="proximity"))
        self.assertEqual(photo["executor_id"], MOBILE)
        done = coordinator.report(self.executor(MOBILE).execute(photo, self.handler))
        self.assertEqual(done["state"], "succeeded")
        heavy = coordinator.submit(_spec(requirements=_requirements(capabilities=["build.compile"])))["job_id"]
        self.assert_rejected("no_eligible_executor", coordinator.assign, heavy, offline)
        restarted = self.coordinator(MOBILE)
        self.assertEqual(restarted.job(heavy)["state"], "queued")
        online = [_node(MOBILE, "mobile"), _node(PC, "pc")]
        self.assertEqual(restarted.assign(heavy, online)["executor_id"], PC)

    def test_cooperation_keeps_the_origin_as_owner(self) -> None:
        mobile, pc = self.coordinator(MOBILE), self.coordinator(PC)
        nodes = [_node(MOBILE, "mobile"), _node(PC, "pc"), _node(CLOUD, "cloud")]
        lease = self.leased(mobile, nodes, requirements=_requirements(capabilities=["build.compile"],
                                                                     workload="build"))
        self.assertEqual((lease["owner_id"], lease["executor_id"]), (MOBILE, PC))
        self.now += 30
        lease = mobile.heartbeat(lease)
        mobile.checkpoint(lease, {"step": 1})
        self.now += 45
        done = mobile.report(self.executor(PC).execute(lease, self.handler))
        self.assertEqual((done["state"], done["owner_id"], done["origin_id"]), ("succeeded", MOBILE, MOBILE))
        self.assertEqual(pc.jobs(), [])

    def test_lease_travels_over_connect_and_is_deduplicated(self) -> None:
        certificate = b"\x30\x82hefesto-test-certificate-mobile"
        service = connect.ConnectService(self.tmp / "connect", clock=self.clock)
        pc_id = service.enable("192.168.1.20", 47615, b"\x30\x82hefesto-test-certificate-pc")["node_id"]
        scope = {"project": "alpha", "tool": "build.compile", "operation": "job.submit"}
        offer = service.start_pairing([scope])
        credential = service.complete_pairing(offer["code"], MOBILE, certificate,
                                              hashlib.sha256(certificate).hexdigest())["credential"]
        mobile = self.coordinator(MOBILE)
        lease = self.leased(mobile, [_node(pc_id, "pc")], idempotent=False)
        results = []
        for nonce in ("1" * 32, "2" * 32):
            message = {
                "protocol": connect.PROTOCOL, "node_id": MOBILE, "recipient_id": pc_id, "credential_version": 1,
                "timestamp": int(self.now), "nonce": nonce, **scope, "payload": {"lease": lease},
            }
            raw = json.dumps(connect.sign_message(message, credential)).encode("utf-8")
            received = service.verify_message(raw, certificate)["payload"]["lease"]
            results.append(self.executor(pc_id).execute(received, self.handler))
        self.assertEqual([item["deduplicated"] for item in results], [False, True])
        self.assertEqual(len(self.effects), 1)
        for result in results:
            self.assertEqual(mobile.report(result)["state"], "succeeded")

    def test_independent_simultaneous_work_does_not_mix(self) -> None:
        pc, mobile = self.coordinator(PC), self.coordinator(MOBILE)
        shared = {"idempotency_key": "shared.key.1", "writes": True}
        first = self.leased(pc, project="alpha", inputs={"document": "marca-pc"}, **shared)
        second = self.leased(mobile, [_node(MOBILE, "mobile")], project="beta",
                             inputs={"document": "marca-movil"}, **shared)
        mine = self.executor(PC).execute(first, self.handler)
        theirs = self.executor(MOBILE).execute(second, self.handler)
        self.assert_rejected("not_owner", pc.report, theirs)
        self.assert_rejected("not_owner", mobile.report, mine)
        self.assertEqual(mobile.report(theirs)["state"], "succeeded")
        self.assertEqual(pc.report(mine)["state"], "succeeded")
        self.assertEqual([job["project"] for job in pc.jobs()], ["alpha"])
        self.assertEqual([job["project"] for job in mobile.jobs()], ["beta"])
        for own, foreign in ((PC, b"marca-movil"), (MOBILE, b"marca-pc")):
            for root in (f"coordinator-{own}", f"executor-{own}"):
                for path in _files(self.tmp / root):
                    self.assertNotIn(foreign, path.read_bytes())

    def test_shared_executor_keeps_owners_apart(self) -> None:
        leases = [self.leased(self.coordinator(node_id), idempotent=False) for node_id in (PC, MOBILE)]
        results = [self.executor(PC).execute(lease, self.handler) for lease in leases]
        self.assertEqual([item["deduplicated"] for item in results], [False, False])
        self.assertEqual([item["owner_id"] for item in results], [PC, MOBILE])
        self.assertEqual(len(self.effects), 2)


class DisconnectionContractTests(_Case):
    def test_disconnect_before_delivery(self) -> None:
        coordinator = self.coordinator(MOBILE)
        safe = self.leased(coordinator, idempotency_key="job.safe")
        unsafe = self.leased(coordinator, idempotency_key="job.unsafe", idempotent=False)
        self.after_expiry(unsafe)
        states = {item["job_id"]: item["state"] for item in coordinator.expire()}
        self.assertEqual(states, {safe["job_id"]: "queued", unsafe["job_id"]: "needs_reconciliation"})
        observation = self.observe(self.executor(), unsafe)
        self.assertEqual(coordinator.reconcile(unsafe["job_id"], observation)["state"], "queued")
        for old in (safe, unsafe):
            self.assert_rejected("lease_expired", self.executor().execute, old, self.handler)
            new = coordinator.assign(old["job_id"], [_node(PC, "pc")])
            self.assertEqual(coordinator.report(self.executor().execute(new, self.handler))["state"], "succeeded")
        self.assertEqual(sorted(self.effects), ["job.safe", "job.unsafe"])

    def test_disconnect_during_work_with_late_result(self) -> None:
        coordinator = self.coordinator(MOBILE)
        lease = self.leased(coordinator, idempotent=False)

        def partitioned(received: dict[str, Any]) -> dict[str, Any]:
            self.after_expiry(received)
            self.coordinator(MOBILE).expire()
            return self.handler(received)

        late = self.executor().execute(lease, partitioned)
        self.assert_rejected(("stale_fencing", "lease_expired"), coordinator.report, late)
        self.assertEqual(coordinator.job(lease["job_id"])["state"], "needs_reconciliation")
        done = coordinator.reconcile(lease["job_id"], self.observe(self.executor(), lease))
        self.assertEqual((done["state"], done["output"]), ("succeeded", {"artifact": "ok"}))
        self.assertEqual(len(self.effects), 1)

    def test_power_loss_during_the_effect(self) -> None:
        coordinator = self.coordinator(MOBILE)
        lease = self.leased(coordinator, idempotent=False)
        with self.assertRaises(_PowerLoss):
            self.executor().execute(lease, self.power_loss)
        self.after_expiry(lease)
        self.coordinator(MOBILE).expire()
        self.assert_rejected("ambiguous_result", coordinator.reconcile, lease["job_id"],
                             self.observe(self.executor(), lease))
        self.assert_rejected("needs_reconciliation", coordinator.assign, lease["job_id"], [_node(PC2, "pc")])
        self.assertEqual(len(self.effects), 1)

    def test_disconnect_after_the_effect(self) -> None:
        for idempotent in (True, False):
            self.effects.clear()
            coordinator = self.coordinator(MOBILE)
            lease = self.leased(coordinator, idempotent=idempotent, writes=True, project=f"p{int(idempotent)}")
            self.executor().execute(lease, self.handler)
            self.after_expiry(lease)
            coordinator.expire()
            observation = self.observe(self.executor(), lease)
            with self.subTest(idempotent=idempotent):
                self.assertEqual(observation["state"], "succeeded")
                self.assertEqual(coordinator.reconcile(lease["job_id"], observation)["state"], "succeeded")
                self.assertEqual(len(self.effects), 1)

    def test_restart_of_both_nodes_repeats_no_effect(self) -> None:
        before = self.coordinator(MOBILE)
        lost = self.leased(before, idempotent=False, idempotency_key="job.lost")
        broken = self.leased(before, idempotent=False, idempotency_key="job.broken")
        reported = self.leased(before, idempotent=False, idempotency_key="job.reported")
        self.executor().execute(lost, self.handler)
        with self.assertRaises(_PowerLoss):
            self.executor().execute(broken, self.power_loss)
        before.report(self.executor().execute(reported, self.handler))
        del before

        redelivered = {lease["idempotency_key"]: self.executor().execute(lease, self.handler)
                       for lease in (lost, broken, reported)}
        self.assertEqual({key: value["status"] for key, value in redelivered.items()},
                         {"job.lost": "succeeded", "job.broken": "ambiguous", "job.reported": "succeeded"})
        self.after_expiry(reported)
        after = self.coordinator(MOBILE)
        self.assertEqual({item["job_id"] for item in after.expire()}, {lost["job_id"], broken["job_id"]})
        after.reconcile(lost["job_id"], self.observe(self.executor(), lost))
        self.assert_rejected("ambiguous_result", after.reconcile, broken["job_id"],
                             self.observe(self.executor(), broken))
        states = {job["idempotency_key"]: job["state"] for job in self.coordinator(MOBILE).jobs()}
        self.assertEqual(states, {"job.lost": "succeeded", "job.broken": "needs_reconciliation",
                                  "job.reported": "succeeded"})
        self.assertEqual(sorted(self.effects), ["job.broken", "job.lost", "job.reported"])


if __name__ == "__main__":
    unittest.main()
