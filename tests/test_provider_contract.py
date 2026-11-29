"""Contratos de la Fase 75: proveedores de IA en nube compartidos por Hefesto PC y Prometeo Android (TASK-7501).

El contrato son datos: `contracts/v0.1.0/provider_contract.json` (reglas) y
`contracts/v0.1.0/provider_vectors.json` (vectores golden que Python y Kotlin deben reproducir igual). Nada de esto
hace llamadas de red ni maneja credenciales reales.

API que fijan estos tests, toda en `hefesto/core_contracts.py` (solo librería estándar, sin red ni subprocesos)

Carga y validación
- `CONTRACT_VERSION == "0.1.0"`; `CONTRACT_DIR` es `<raíz del framework>/contracts/v0.1.0`.
- `load_contract(path=None) -> dict`: lee (UTF-8) y valida; sin `path`, `CONTRACT_DIR / "provider_contract.json"`.
- `validate_contract(data) -> dict`: devuelve `data` sin modificarlo.
- `load_vectors(path=None, contract=None) -> dict`: lee y valida contra `contract` (o el contrato por defecto).
- `validate_vectors(contract, vectors) -> dict`: exige la misma `contract` y `schema_version`, exactamente las
  suites de `SUITES`, ninguna vacía, `id` únicos y que cada `expected` coincida con el resultado calculado.
- Fichero ausente, JSON mal formado, claves duplicadas o cualquier incumplimiento → `HefestoError` (EXIT_INPUT).
  El mensaje nunca repite valores del documento que parezcan secretos.
- `validate_contract` rechaza, como mínimo: claves de primer nivel desconocidas o ausentes; `schema_version`
  distinta de "0.1.0"; que cambie el conjunto de modos, métodos de autenticación o prácticas prohibidas; un modo
  que oculte su dependencia del PC; `pc_authorized_cli` como vía autónoma; credenciales Android fuera de Keystore;
  llamadas de pago activadas por defecto o sin autorización o límite; sincronización de tokens entre nodos;
  cooldown no cooperativo; un reinicio de sesión que borre presupuesto o cooldown; redacción sin patrones, con
  patrones que no compilan o sin las claves sensibles de `REQUIRED_SENSITIVE_KEYS`.

Decisiones (puras, dirigidas por el contrato, sin mutar la entrada; lo ausente o de tipo erróneo cierra el paso)
- `decide_runtime_mode(contract, inputs) -> {"mode", "label", "requires_pc", "reason"}`: `Potenciado` si
  `pc_node_connected` y `pc_provider_ready`; si no, `Autónomo nube` si `internet_online`,
  `android_provider_ready` y `android_auth_method` es una vía autónoma; si no, `Sin IA por falta de conexión`
  con `reason` según haya internet o no. Solo `True` cuenta como cierto.
- `check_auth(contract, inputs) -> {"allowed", "reason"}`: orden de `auth_policy.evaluation_order`. El almacén
  debe estar permitido a la vez por el método y por la plataforma.
- `check_paid_call(contract, inputs) -> {"allowed", "reason"}`: orden de `budget_policy.evaluation_order`.
  Importes en céntimos enteros (`bool` no es entero): límite > 0, gastado >= 0, coste estimado > 0; se permite
  llegar exactamente al límite.
- `cooperative_backoff(contract, inputs) -> {"retry", "wait_seconds"}`: fórmula de `rate_limit_policy`.
  `attempt` entero >= 1; las esperas son enteros >= 0 o `None`; otra cosa → `HefestoError`.
- `session_reset(contract, inputs) -> dict`: acciones del evento más las invariantes; evento desconocido →
  `HefestoError`.
- `redact(contract, value)`: cadenas → patrones de `text_patterns` en orden; diccionarios → el valor de una clave
  sensible (sin distinguir mayúsculas) se sustituye entero y el resto se recorre; listas → se recorren; otros
  escalares intactos. Devuelve una copia.
- `check_compatibility(contract, inputs) -> {"compatible", "reason"}`: `unknown_component`,
  `not_exact_version` (solo `X.Y.Z`), `unsupported_version` u `ok`.
- `SUITES` es un mapa suite → función. En `redaction` la entrada es `{"text_parts": [...]}` (se concatenan; así
  el repositorio no contiene cadenas con forma de secreto) o `{"object": ...}`, y lo esperado `{"text": ...}` u
  `{"object": ...}`; las claves de `SUITES` son las de los vectores.

Solo `ContractDefinitionTests` pasa antes de TASK-7502; el resto falla porque falta `hefesto.core_contracts`.
"""

from __future__ import annotations

import ast
import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable

from hefesto import guard
from hefesto.util import EXIT_INPUT, HefestoError

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "contracts" / "v0.1.0"
CONTRACT_FILE = BUNDLE / "provider_contract.json"
VECTORS_FILE = BUNDLE / "provider_vectors.json"

VERSION = "0.1.0"
PLACEHOLDER = "[REDACTED]"
MODES = {
    "cloud_autonomous": ("Autónomo nube", False),
    "pc_boosted": ("Potenciado", True),
    "offline_no_ai": ("Sin IA por falta de conexión", False),
}
AUTH_METHODS = {"pc_authorized_cli", "official_api_key_keystore", "official_oauth"}
FORBIDDEN = {
    "cookie_scraping", "third_party_token_copy", "client_impersonation", "billing_bypass", "unbudgeted_paid_api",
}
REQUIRED_SENSITIVE_KEYS = {
    "authorization", "api_key", "access_token", "refresh_token", "id_token", "client_secret", "password",
    "cookie", "set-cookie",
}
SESSION_EVENTS = {"user_reset", "auth_expired", "auth_revoked", "user_logout"}
SUITE_NAMES = {"runtime_mode", "auth", "budget", "backoff", "session_reset", "redaction", "compatibility"}


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise AssertionError(f"claves duplicadas en el JSON: {sorted(keys)}")
    return dict(pairs)


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)


def _core() -> Any:
    from hefesto import core_contracts  # import diferido: el contrato compila sin la implementación

    return core_contracts


def _fake_key() -> str:
    return "sk-" + "ant-" + "api03-" + "ZYXWVUTSRQPONMLKJIHGFEDCBA9876543210"


class ContractDefinitionTests(unittest.TestCase):
    """Esquema y vectores golden: no necesitan implementación."""

    contract: dict[str, Any]
    vectors: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        cls.contract = _read(CONTRACT_FILE)
        cls.vectors = _read(VECTORS_FILE)

    def suite_vectors(self, name: str) -> list[dict[str, Any]]:
        return self.vectors["vectors"][name]

    def test_version_and_identity(self) -> None:
        self.assertRegex(self.contract["schema_version"], r"^\d+\.\d+\.\d+$")
        for document in (self.contract, self.vectors):
            self.assertEqual(document["contract"], "hefesto.cloud_provider")
            self.assertEqual(document["schema_version"], VERSION)
        self.assertEqual(BUNDLE.name, f"v{VERSION}")
        self.assertEqual(set(self.contract["consumers"]), {"hefesto-pc", "prometeo-android"})

    def test_top_level_schema(self) -> None:
        self.assertEqual(set(self.contract), {
            "contract", "schema_version", "consumers", "platforms", "runtime_modes", "runtime_mode_policy",
            "allowed_auth_methods", "auth_policy", "forbidden_practices", "budget_policy",
            "token_sync_across_nodes", "rate_limit_policy", "session_reset", "secret_redaction", "compatibility",
        })
        self.assertEqual(set(self.vectors), {"contract", "schema_version", "vectors"})

    def test_bundle_contains_no_secret_shaped_text(self) -> None:
        for path in (CONTRACT_FILE, VECTORS_FILE):
            with self.subTest(path=path.name):
                self.assertEqual(guard.find_secrets(path.read_text(encoding="utf-8")), [])

    def test_runtime_modes_declare_pc_dependency(self) -> None:
        modes = {m["id"]: (m["label"], m["requires_pc"]) for m in self.contract["runtime_modes"]}
        self.assertEqual(modes, MODES)
        policy = self.contract["runtime_mode_policy"]
        self.assertEqual(set(policy["evaluation_order"]), set(MODES))
        self.assertEqual(set(policy["cloud_autonomous_auth_methods"]), AUTH_METHODS - {"pc_authorized_cli"})

    def test_auth_methods_and_forbidden_practices(self) -> None:
        methods = {m["id"]: m for m in self.contract["allowed_auth_methods"]}
        forbidden = {p["id"] for p in self.contract["forbidden_practices"]}
        self.assertEqual(set(methods), AUTH_METHODS)
        self.assertEqual(forbidden, FORBIDDEN)
        self.assertFalse(forbidden & set(methods))
        self.assertTrue(methods["pc_authorized_cli"]["requires_pc"])
        self.assertEqual(methods["pc_authorized_cli"]["platforms"], ["pc"])
        self.assertEqual(methods["official_api_key_keystore"]["platforms"], ["android"])
        self.assertEqual(methods["official_api_key_keystore"]["credential_storage"], ["android_keystore"])
        self.assertTrue(methods["official_oauth"]["requires_official_support"])
        storage = self.contract["auth_policy"]["credential_storage_by_platform"]
        self.assertEqual(storage["android"], ["android_keystore"])

    def test_paid_calls_are_off_and_budgeted(self) -> None:
        budget = self.contract["budget_policy"]
        self.assertIs(budget["default_paid_calls_enabled"], False)
        self.assertIs(budget["requires_explicit_authorization"], True)
        self.assertIs(budget["requires_monthly_limit"], True)
        self.assertEqual(budget["period"], "calendar_month")
        self.assertEqual(budget["amount_unit"], "integer_cents")

    def test_nodes_share_cooldown_but_never_tokens(self) -> None:
        self.assertIs(self.contract["token_sync_across_nodes"], False)
        limits = self.contract["rate_limit_policy"]
        self.assertIs(limits["cooperative"], True)
        self.assertIs(limits["honor_retry_after"], True)
        self.assertEqual(limits["cooldown_scope"], "account")
        self.assertEqual(limits["shared_between_nodes"], ["cooldown_remaining_seconds"])
        for key in ("base_seconds", "factor", "max_backoff_seconds", "max_attempts"):
            self.assertIs(type(limits[key]), int)
            self.assertGreater(limits[key], 0)

    def test_session_reset_never_clears_limits(self) -> None:
        reset = self.contract["session_reset"]
        self.assertEqual(reset["invariants"], {"preserve_budget_ledger": True, "preserve_cooldown": True})
        self.assertEqual(set(reset["events"]), SESSION_EVENTS)
        for name, actions in reset["events"].items():
            with self.subTest(event=name):
                self.assertEqual(set(actions), {
                    "clear_session_context", "delete_local_credential", "require_reauthentication",
                })
                self.assertIs(actions["clear_session_context"], True)

    def test_redaction_schema_is_portable(self) -> None:
        redaction = self.contract["secret_redaction"]
        self.assertEqual(redaction["placeholder"], PLACEHOLDER)
        self.assertLessEqual(REQUIRED_SENSITIVE_KEYS, set(redaction["sensitive_keys"]))
        self.assertLessEqual({"responses", "logs", "errors"}, set(redaction["applies_to"]))
        ids = [p["id"] for p in redaction["text_patterns"]]
        self.assertEqual(len(ids), len(set(ids)))
        for pattern in redaction["text_patterns"]:
            with self.subTest(pattern=pattern["id"]):
                re.compile(pattern["regex"])
                self.assertNotIn("(?P", pattern["regex"], "sintaxis no portable a Java/Kotlin")

    def test_vector_suites_and_ids(self) -> None:
        self.assertEqual(set(self.vectors["vectors"]), SUITE_NAMES)
        ids: list[str] = []
        for name, items in self.vectors["vectors"].items():
            self.assertTrue(items, name)
            for item in items:
                self.assertEqual(set(item), {"id", "input", "expected"})
                self.assertIsInstance(item["input"], dict)
                self.assertIsInstance(item["expected"], dict)
                ids.append(item["id"])
        self.assertEqual(len(ids), len(set(ids)))

    def test_runtime_vectors_cover_modes_without_hiding_pc(self) -> None:
        seen = set()
        for item in self.suite_vectors("runtime_mode"):
            with self.subTest(vector=item["id"]):
                expected = item["expected"]
                self.assertEqual((expected["label"], expected["requires_pc"]), MODES[expected["mode"]])
                self.assertIn(expected["reason"], self.contract["runtime_mode_policy"]["reasons"].values())
                if expected["mode"] == "cloud_autonomous":
                    self.assertNotEqual(item["input"]["android_auth_method"], "pc_authorized_cli")
                    self.assertTrue(item["input"]["internet_online"])
                if expected["mode"] == "pc_boosted":
                    self.assertTrue(item["input"]["pc_node_connected"])
                seen.add(expected["mode"])
        self.assertEqual(seen, set(MODES))

    def test_auth_vectors_cover_every_reason_and_practice(self) -> None:
        items = self.suite_vectors("auth")
        order = self.contract["auth_policy"]["evaluation_order"]
        self.assertEqual({i["expected"]["reason"] for i in items}, set(order))
        for item in items:
            self.assertIs(item["expected"]["allowed"], item["expected"]["reason"] == "ok", item["id"])
        rejected = {i["input"]["method"] for i in items if i["expected"]["reason"] == "forbidden_practice"}
        self.assertEqual(rejected, FORBIDDEN)
        allowed = {i["input"]["method"] for i in items if i["expected"]["allowed"]}
        self.assertEqual(allowed, AUTH_METHODS)

    def test_budget_vectors_cover_every_reason(self) -> None:
        items = self.suite_vectors("budget")
        order = self.contract["budget_policy"]["evaluation_order"]
        self.assertEqual({i["expected"]["reason"] for i in items}, set(order))
        for item in items:
            with self.subTest(vector=item["id"]):
                data, expected = item["input"], item["expected"]
                self.assertIs(expected["allowed"], expected["reason"] in ("ok", "not_paid"))
                if expected["allowed"] and data["billing"] == "paid_api":
                    self.assertIs(data["paid_calls_enabled"], True)
                    self.assertIs(data["human_authorized"], True)
                    self.assertLessEqual(data["spent_cents"] + data["estimated_cost_cents"],
                                         data["monthly_limit_cents"])

    def test_backoff_vectors_follow_the_formula(self) -> None:
        limits = self.contract["rate_limit_policy"]
        for item in self.suite_vectors("backoff"):
            with self.subTest(vector=item["id"]):
                data = item["input"]
                own = min(limits["max_backoff_seconds"],
                          limits["base_seconds"] * limits["factor"] ** (data["attempt"] - 1))
                wait = max(own, data["retry_after_seconds"] or 0, data["shared_cooldown_remaining_seconds"] or 0)
                self.assertEqual(item["expected"],
                                 {"retry": data["attempt"] < limits["max_attempts"], "wait_seconds": wait})

    def test_session_vectors_match_the_events(self) -> None:
        reset = self.contract["session_reset"]
        seen = set()
        for item in self.suite_vectors("session_reset"):
            event = item["input"]["event"]
            self.assertEqual(item["expected"], {**reset["events"][event], **reset["invariants"]}, item["id"])
            seen.add(event)
        self.assertEqual(seen, SESSION_EVENTS)

    def test_text_redaction_vectors_follow_the_patterns(self) -> None:
        patterns = self.contract["secret_redaction"]["text_patterns"]
        used = set()
        for item in self.suite_vectors("redaction"):
            if "text_parts" not in item["input"]:
                continue
            with self.subTest(vector=item["id"]):
                text = "".join(item["input"]["text_parts"])
                for pattern in patterns:
                    text, count = re.subn(pattern["regex"], PLACEHOLDER, text)
                    if count:
                        used.add(pattern["id"])
                self.assertEqual({"text": text}, item["expected"])
        self.assertEqual(used, {p["id"] for p in patterns}, "cada patrón necesita un vector")

    def test_structured_redaction_vectors_hide_sensitive_keys(self) -> None:
        sensitive = set(self.contract["secret_redaction"]["sensitive_keys"])
        hidden: list[str] = []

        def compare(source: Any, result: Any) -> None:
            if isinstance(source, dict):
                self.assertEqual(set(source), set(result))
                for key, value in source.items():
                    if key.lower() in sensitive:
                        self.assertEqual(result[key], PLACEHOLDER)
                        hidden.append(key)
                    else:
                        compare(value, result[key])
            elif isinstance(source, list):
                self.assertEqual(len(source), len(result))
                for before, after in zip(source, result):
                    compare(before, after)
            else:
                self.assertEqual(source, result)

        for item in self.suite_vectors("redaction"):
            if "object" in item["input"]:
                compare(item["input"]["object"], item["expected"]["object"])
        self.assertTrue(hidden)

    def test_compatibility_requires_exact_pins(self) -> None:
        compatibility = self.contract["compatibility"]
        self.assertEqual(compatibility["policy"], "exact_pin")
        self.assertEqual(compatibility["components"], {name: [VERSION] for name in ("core", "connect", "app")})
        for item in self.suite_vectors("compatibility"):
            data, expected = item["input"], item["expected"]
            supported = data["contract_version"] in compatibility["components"].get(data["component"], [])
            self.assertIs(expected["compatible"], supported, item["id"])


class CoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self.core = _core()
        self.contract = _read(CONTRACT_FILE)
        self.vectors = _read(VECTORS_FILE)

    def assertInputError(self, call: Callable[[], Any]) -> HefestoError:
        with self.assertRaises(HefestoError) as caught:
            call()
        self.assertEqual(caught.exception.code, EXIT_INPUT)
        return caught.exception


class LoadTests(CoreCase):
    def test_defaults_load_the_bundle(self) -> None:
        self.assertEqual(self.core.CONTRACT_VERSION, VERSION)
        self.assertEqual(Path(self.core.CONTRACT_DIR).resolve(), BUNDLE.resolve())
        self.assertEqual(self.core.load_contract(), self.contract)
        self.assertEqual(self.core.load_vectors(), self.vectors)

    def test_validate_returns_data_untouched(self) -> None:
        data = copy.deepcopy(self.contract)
        self.assertEqual(self.core.validate_contract(data), self.contract)
        self.assertEqual(data, self.contract)

    def test_bad_files_are_input_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "contract.json"
            self.assertInputError(lambda: self.core.load_contract(path))
            for text in ("{", "[]", '{"contract": "a", "contract": "b"}'):
                with self.subTest(text=text):
                    path.write_text(text, encoding="utf-8")
                    self.assertInputError(lambda: self.core.load_contract(path))
                    self.assertInputError(lambda: self.core.load_vectors(path))

    def test_unsafe_contracts_are_rejected(self) -> None:
        def method(data: dict[str, Any], name: str) -> dict[str, Any]:
            return next(m for m in data["allowed_auth_methods"] if m["id"] == name)

        mutations: dict[str, Callable[[dict[str, Any]], Any]] = {
            "clave desconocida": lambda d: d.update(extra=True),
            "clave ausente": lambda d: d.pop("budget_policy"),
            "versión": lambda d: d.update(schema_version="0.2.0"),
            "versión flotante": lambda d: d.update(schema_version="main"),
            "modo ausente": lambda d: d["runtime_modes"].pop(),
            "PC oculto": lambda d: next(m for m in d["runtime_modes"] if m["id"] == "pc_boosted").update(
                requires_pc=False),
            "CLI como vía autónoma": lambda d: d["runtime_mode_policy"]["cloud_autonomous_auth_methods"].append(
                "pc_authorized_cli"),
            "método extra": lambda d: d["allowed_auth_methods"].append(
                {**method(d, "official_oauth"), "id": "cookie_scraping"}),
            "práctica permitida": lambda d: d["forbidden_practices"].pop(0),
            "clave fuera de Keystore": lambda d: method(d, "official_api_key_keystore")[
                "credential_storage"].append("shared_preferences"),
            "Android sin Keystore": lambda d: d["auth_policy"]["credential_storage_by_platform"]["android"].append(
                "plaintext"),
            "pago por defecto": lambda d: d["budget_policy"].update(default_paid_calls_enabled=True),
            "pago sin autorización": lambda d: d["budget_policy"].update(requires_explicit_authorization=False),
            "pago sin límite": lambda d: d["budget_policy"].update(requires_monthly_limit=False),
            "tokens sincronizados": lambda d: d.update(token_sync_across_nodes=True),
            "cooldown individual": lambda d: d["rate_limit_policy"].update(cooperative=False),
            "ignora retry-after": lambda d: d["rate_limit_policy"].update(honor_retry_after=False),
            "reinicio borra gasto": lambda d: d["session_reset"]["invariants"].update(preserve_budget_ledger=False),
            "reinicio borra espera": lambda d: d["session_reset"]["invariants"].update(preserve_cooldown=False),
            "sin patrones": lambda d: d["secret_redaction"].update(text_patterns=[]),
            "patrón roto": lambda d: d["secret_redaction"]["text_patterns"][0].update(regex="("),
            "clave sensible ausente": lambda d: d["secret_redaction"]["sensitive_keys"].remove("refresh_token"),
        }
        for label, mutate in mutations.items():
            with self.subTest(mutation=label):
                data = copy.deepcopy(self.contract)
                mutate(data)
                self.assertInputError(lambda: self.core.validate_contract(data))

    def test_errors_do_not_leak_secrets(self) -> None:
        data = copy.deepcopy(self.contract)
        data["schema_version"] = _fake_key()
        error = self.assertInputError(lambda: self.core.validate_contract(data))
        self.assertNotIn(_fake_key(), str(error))
        data = copy.deepcopy(self.contract)
        data[_fake_key()] = True
        error = self.assertInputError(lambda: self.core.validate_contract(data))
        self.assertNotIn(_fake_key(), str(error))

    def test_module_has_no_network_or_process_access(self) -> None:
        tree = ast.parse(Path(self.core.__file__).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertFalse(imported & {"socket", "ssl", "http", "urllib", "subprocess", "ftplib", "smtplib"})


class GoldenVectorTests(CoreCase):
    def test_every_vector_matches_the_engine(self) -> None:
        self.assertEqual(set(self.core.SUITES), SUITE_NAMES)
        for name, items in self.vectors["vectors"].items():
            for item in items:
                with self.subTest(vector=item["id"]):
                    data = copy.deepcopy(item["input"])
                    if name != "redaction":
                        result = self.core.SUITES[name](self.contract, data)
                        self.assertEqual(result, item["expected"])
                    elif "text_parts" in data:
                        result = self.core.redact(self.contract, "".join(data["text_parts"]))
                        self.assertEqual(result, item["expected"]["text"])
                    else:
                        result = self.core.redact(self.contract, data["object"])
                        self.assertEqual(result, item["expected"]["object"])
                    self.assertEqual(data, item["input"], "la entrada no se modifica")

    def test_tampered_vectors_are_rejected(self) -> None:
        def first(data: dict[str, Any], suite: str) -> dict[str, Any]:
            return data["vectors"][suite][0]

        mutations: dict[str, Callable[[dict[str, Any]], Any]] = {
            "versión": lambda d: d.update(schema_version="0.2.0"),
            "contrato": lambda d: d.update(contract="otro"),
            "suite ausente": lambda d: d["vectors"].pop("budget"),
            "suite extra": lambda d: d["vectors"].update(extra=[]),
            "suite vacía": lambda d: d["vectors"].update(auth=[]),
            "id repetido": lambda d: d["vectors"]["auth"].append(copy.deepcopy(first(d, "auth"))),
            "modo falso": lambda d: first(d, "runtime_mode")["expected"].update(requires_pc=True),
            "permiso falso": lambda d: d["vectors"]["budget"][2]["expected"].update(allowed=True),
            "redacción falsa": lambda d: first(d, "redaction")["expected"].update(text="otra cosa"),
        }
        for label, mutate in mutations.items():
            with self.subTest(mutation=label):
                data = copy.deepcopy(self.vectors)
                mutate(data)
                self.assertInputError(lambda: self.core.validate_vectors(self.contract, data))


class FailClosedTests(CoreCase):
    def test_empty_inputs_grant_nothing(self) -> None:
        mode = self.core.decide_runtime_mode(self.contract, {})
        self.assertEqual((mode["mode"], mode["reason"]), ("offline_no_ai", "no_connection"))
        self.assertEqual(self.core.check_auth(self.contract, {}),
                         {"allowed": False, "reason": "unknown_method"})
        self.assertEqual(self.core.check_paid_call(self.contract, {}),
                         {"allowed": False, "reason": "unknown_billing"})
        self.assertFalse(self.core.check_compatibility(self.contract, {})["compatible"])

    def test_truthy_values_are_not_true(self) -> None:
        mode = self.core.decide_runtime_mode(self.contract, {
            "internet_online": "true", "android_auth_method": "official_oauth", "android_provider_ready": 1,
            "pc_node_connected": "yes", "pc_provider_ready": 1,
        })
        self.assertEqual(mode["mode"], "offline_no_ai")
        paid = {"billing": "paid_api", "paid_calls_enabled": "yes", "human_authorized": True,
                "monthly_limit_cents": 100, "spent_cents": 0, "estimated_cost_cents": 1}
        self.assertEqual(self.core.check_paid_call(self.contract, paid)["reason"], "paid_calls_disabled")
        paid.update(paid_calls_enabled=True, human_authorized=1)
        self.assertEqual(self.core.check_paid_call(self.contract, paid)["reason"], "missing_authorization")

    def test_negative_or_fractional_amounts_are_denied(self) -> None:
        base = {"billing": "paid_api", "paid_calls_enabled": True, "human_authorized": True,
                "monthly_limit_cents": 100, "spent_cents": 0, "estimated_cost_cents": 1}
        cases = (("monthly_limit_cents", 100.5, "missing_budget_limit"), ("spent_cents", -50, "unknown_spend"),
                 ("estimated_cost_cents", -1, "invalid_cost"), ("estimated_cost_cents", "1", "invalid_cost"))
        for key, value, reason in cases:
            with self.subTest(key=key, value=value):
                self.assertEqual(self.core.check_paid_call(self.contract, {**base, key: value}),
                                 {"allowed": False, "reason": reason})

    def test_invalid_backoff_and_unknown_event_are_errors(self) -> None:
        for data in ({}, {"attempt": 0}, {"attempt": True}, {"attempt": "1"},
                     {"attempt": 1, "retry_after_seconds": -1},
                     {"attempt": 1, "shared_cooldown_remaining_seconds": "5"}):
            with self.subTest(data=data):
                self.assertInputError(lambda: self.core.cooperative_backoff(self.contract, data))
        self.assertInputError(lambda: self.core.session_reset(self.contract, {"event": "wipe"}))
        self.assertInputError(lambda: self.core.session_reset(self.contract, {}))

    def test_backoff_is_driven_by_the_contract(self) -> None:
        data = copy.deepcopy(self.contract)
        data["rate_limit_policy"].update(base_seconds=10, max_attempts=1)
        self.assertEqual(self.core.cooperative_backoff(data, {"attempt": 1}),
                         {"retry": False, "wait_seconds": 10})

    def test_redaction_reaches_nested_values(self) -> None:
        source = {"errors": [{"detail": f"rechazada {_fake_key()}"}], "ACCESS_TOKEN": {"value": "fake"}, "n": None}
        original = copy.deepcopy(source)
        result = self.core.redact(self.contract, source)
        self.assertEqual(result, {"errors": [{"detail": f"rechazada {PLACEHOLDER}"}],
                                  "ACCESS_TOKEN": PLACEHOLDER, "n": None})
        self.assertEqual(source, original)


if __name__ == "__main__":
    unittest.main()
