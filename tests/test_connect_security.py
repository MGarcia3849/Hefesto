"""Contrato de seguridad de Hefesto Connect (TASK-7801).

API que fijan estos tests (TASK-7802 la implementa sin modificar este fichero). Solo librería estándar. Los valores
(límites, listas y orden de comprobación) salen de `contracts/v0.1.0/connect_protocol.json`. TASK-7802 también
regenera `contracts/v0.1.0/manifest.json`: hasta entonces la integridad del bundle (`test_contracts_release`) falla.

`hefesto/connect.py` es lógica y estado: no abre sockets, no publica mDNS y no genera certificados X.509. El
certificado son bytes DER opacos (la capa TLS los valida) y la huella es su SHA-256 en 64 hex minúsculos.

Funciones de módulo
- `ConnectError(HefestoError)` con `.reason` (`verification_order` u `other_rejections`). Su texto nunca contiene
  credenciales ni códigos de emparejamiento.
- `fingerprint(certificate) -> str`; certificado vacío o `None` → `mutual_auth_required`.
- `verify_fingerprint(certificate, expected) -> None`: igualdad exacta (sin truncar, recortar ni normalizar); si no,
  `fingerprint_mismatch`.
- `validate_address(host, port) -> (host, port)`: solo IP literal dentro de `bind.allowed_networks` y puerto entero en
  `[min_port, max_port]`; si no, `invalid_address`. Vale para el bind y para la dirección manual de otro nodo.
- `sign_message(message, credential) -> dict`: copia con `signature` = HMAC-SHA256 (clave `bytes.fromhex(credential)`)
  de `signature_domain` + JSON canónico (`sort_keys`, separadores `,` `:`, `ensure_ascii=False`, UTF-8) del mensaje
  sin `signature`.
- `parse_pairing_qr(text) -> dict`: el QR es `qr_prefix` + objeto JSON con exactamente `qr_fields`; cualquier otra
  forma (también truncada) → `malformed`.
- `tls_context(server, certfile, keyfile, peer_certificates) -> ssl.SSLContext`: TLS 1.3 mínimo, `CERT_REQUIRED`,
  confianza solo en los certificados emparejados (`cadata=`), nunca en los del sistema; sin pares →
  `mutual_auth_required`.

`ConnectService(directory=None, clock=time.time)`; `directory` por defecto `util.state_home() / "connect"`. Todo el
estado vive ahí, se relee en cada operación (varias instancias y reinicios ven lo mismo) y en POSIX es 0600. Estado
ilegible o corrupto → `state_invalid` (fallar cerrado: nunca se reinicia ni se pierden revocaciones).
- `status() -> {"enabled", "node_id", "bind", "fingerprint", "nodes"}`; sin estado previo, ni consultar ni rechazar
  por `disabled` escribe nada.
- `enable(host, port, certificate) -> status`: único modo de activar; sin host por defecto. `node_id` aleatorio, estable.
- `disable() -> status`: conserva nodos y revocaciones y anula la oferta de emparejamiento pendiente.
- `announcement() -> {"service_type", "instance": "<node_id>.<service_type>", "port", "txt": {"proto": "1", "id"}}`.
- `start_pairing(scopes) -> {"node_id", "host", "port", "fingerprint", "code", "expires_at", "qr"}`. Una sola oferta
  vigente; el código no se guarda en claro. Alcances exactos `{"project", "tool", "operation"}`, sin comodines, solo
  operaciones del contrato y nunca herramientas de `shell_guard.forbidden_tools`; si no, `invalid_scope`.
- `complete_pairing(code, node_id, certificate, expected_fingerprint) -> {"node_id", "credential",
  "credential_version", "scopes"}`. `expected_fingerprint` es la huella que verificó la persona. Código erróneo, usado o
  sin oferta → `pairing_invalid` (a los `max_attempts` fallos se anula la oferta); caducado (`ahora > expires_at`) →
  `pairing_expired`; huella distinta → `fingerprint_mismatch` y la oferta se anula; `node_id` mal formado →
  `malformed`; certificado revocado → `certificate_revoked` (antes que `node_exists`); `node_id` ya registrado o
  propio, o certificado ya emparejado → `node_exists`. La credencial (hex) solo se entrega aquí y en
  `rotate_credential`.
- `nodes() -> [{"node_id", "fingerprint", "scopes", "status": "paired" | "revoked", "credential_version"}]`.
- `rotate_credential(node_id) -> {"node_id", "credential", "credential_version"}`: la anterior deja de valer al momento.
- `revoke(node_id)` (idempotente): destruye la credencial y veta la huella para siempre. `forget(node_id)`: borra sin
  levantar ningún veto. Nodo desconocido → `unknown_node` (rotar uno revocado → `node_revoked`). Ambos funcionan con el
  servicio desactivado.
- `verify_message(raw: bytes, peer_certificate: bytes | None) -> dict` (el mensaje sin `signature`). Comprueba en el
  orden de `verification_order`. JSON estricto (objeto, campos exactos, sin claves repetidas ni `NaN`): `protocol`
  exacto; `node_id` y `recipient_id` según `node_id_pattern`; `credential_version` entero positivo; `timestamp`
  entero; `nonce` según `nonce_pattern`; `project`, `tool` y `operation` según el patrón de identificador; `payload`
  objeto; `signature` 64 hex. Las claves prohibidas se buscan a cualquier profundidad del `payload`. El
  `nonce` se consume solo tras validar firma y fecha (`abs(ahora - timestamp) <= replay_window_seconds`) y se recuerda
  mientras esa fecha pueda aceptarse.

CLI `hefesto connect status [--json] | enable --host H --port P --cert FICHERO_PEM | disable |
pair [--allow PROYECTO:HERRAMIENTA:OPERACIÓN]... [--json] | nodes [--json] | revoke NODO [--forget]` (con `--forget`,
revoca y después olvida). `enable` y `pair`
amplían acceso: exigen terminal humana (`util.require_tty`) y se bloquean (salida 2) con cualquiera de `AGENT_ENV`; no
piden confirmación por `input()`. `disable` y `revoke` restringen y están siempre disponibles. Entrada no válida → 1.

Solo `ContractDefinitionTests` pasa antes de TASK-7802; las demás fallan porque falta `hefesto.connect`.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import importlib
import io
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from hefesto import guard

ROOT = Path(__file__).resolve().parent.parent
CONTRACT_FILE = ROOT / "contracts" / "v0.1.0" / "connect_protocol.json"

MAX_PAYLOAD = 1048576
WINDOW = 60
PAIRING_TTL = 300
MAX_ATTEMPTS = 5
START = 1_800_000_000.0
HOST, PORT = "192.168.1.20", 47615
LOCAL_CERT = b"\x30\x82hefesto-test-certificate-local"
PEER_CERT = b"\x30\x82hefesto-test-certificate-peer"
OTHER_CERT = b"\x30\x82hefesto-test-certificate-other"
ROGUE_CERT = b"\x30\x82hefesto-test-certificate-rogue"
PEER, OTHER, ROGUE = "a1" * 16, "b2" * 16, "c3" * 16
SCOPE = {"project": "alpha", "tool": "text.stats", "operation": "job.submit"}
AGENT_ENV = ("HEFESTO_ROLE", "CLAUDECODE", "GEMINI_CLI", "CODEX_THREAD_ID")
ALLOWED_NETWORKS = (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "::1/128", "fc00::/7",
    "fe80::/10",
)
SHELL_KEYS = ("args", "argv", "cmd", "code", "command", "command_line", "exec", "script", "shell", "shell_command")
OPERATIONS = ("capability.describe", "job.submit", "job.status", "job.cancel")
VERIFICATION_ORDER = (
    "disabled", "payload_too_large", "malformed", "wrong_recipient", "mutual_auth_required", "certificate_revoked",
    "unknown_node", "node_revoked", "certificate_mismatch", "credential_revoked", "invalid_signature",
    "stale_timestamp", "replay", "arbitrary_shell_forbidden", "operation_not_allowed", "scope_denied",
)
# escenario obligatorio -> pruebas que lo fijan
SCENARIOS: dict[str, tuple[str, ...]] = {
    "authorized_message": ("MessageContractTests.test_authorized_message_is_accepted",),
    "disabled_by_default": (
        "ServiceContractTests.test_disabled_by_default",
        "MessageContractTests.test_disabled_service_rejects_everything",
    ),
    "explicit_private_bind": (
        "AddressContractTests.test_public_unspecified_and_names_are_rejected",
        "ServiceContractTests.test_enable_opens_no_sockets",
    ),
    "minimal_announcement": ("ServiceContractTests.test_announcement_is_minimal",),
    "fingerprint_pairing": (
        "PairingContractTests.test_pairing_with_verified_fingerprint",
        "PairingContractTests.test_fingerprint_mismatch_cancels_the_offer",
    ),
    "mutual_authentication": (
        "MessageContractTests.test_peer_certificate_is_mandatory_and_pinned",
        "TlsContractTests.test_context_requires_mutual_tls",
    ),
    "rogue_node": ("MessageContractTests.test_rogue_node_is_rejected",),
    "revoked_certificate": ("RevocationContractTests.test_revoked_certificate_is_rejected_forever",),
    "credential_rotation": ("RevocationContractTests.test_rotation_invalidates_the_previous_credential",),
    "replayed_nonce": ("ReplayContractTests.test_repeated_nonce_is_rejected_across_instances",),
    "expired_timestamp": ("ReplayContractTests.test_timestamp_window",),
    "oversized_payload": ("MessageContractTests.test_payload_size_limit",),
    "insufficient_scope": ("MessageContractTests.test_scope_must_match_exactly",),
    "arbitrary_remote_shell": ("MessageContractTests.test_arbitrary_remote_shell_is_rejected",),
    "revoke_and_forget": ("RevocationContractTests.test_revoke_and_forget",),
    "cli_subcommands": ("CliContractTests.test_full_cycle",),
}


def _reference_signature(message: dict[str, Any], credential: str) -> str:
    body = {key: value for key, value in message.items() if key != "signature"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hmac.new(bytes.fromhex(credential), b"hefesto-connect/1\n" + canonical, hashlib.sha256).hexdigest()


def _encode(message: dict[str, Any]) -> bytes:
    return json.dumps(message, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("clave repetida")
    return dict(pairs)


def _files(directory: Path) -> list[Path]:
    return [path for path in directory.rglob("*") if path.is_file()]


class ContractDefinitionTests(unittest.TestCase):
    """Datos del contrato y pruebas declaradas: no necesitan implementación."""

    contract: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        cls.contract = json.loads(CONTRACT_FILE.read_text(encoding="utf-8"), object_pairs_hook=_unique)

    def test_identity_and_closed_set_of_keys(self) -> None:
        self.assertEqual(set(self.contract), {
            "contract", "schema_version", "protocol", "enabled_by_default", "service_type", "announcement",
            "manual_address_fallback", "require_pairing_fingerprint", "require_mutual_auth",
            "allow_insecure_fallback", "allow_arbitrary_remote_shell", "allow_internet_exposure",
            "max_payload_bytes", "replay_window_seconds", "bind", "transport", "identity", "pairing",
            "envelope_fields", "authorization", "operations", "shell_guard", "verification_order",
            "other_rejections", "required_scenarios",
        })
        self.assertEqual(self.contract["contract"], "hefesto.connect")
        self.assertEqual(self.contract["schema_version"], "0.1.0")
        self.assertEqual(self.contract["protocol"], "hefesto-connect/1")

    def test_security_flags_are_strict_booleans(self) -> None:
        expected = {
            "enabled_by_default": False, "manual_address_fallback": True, "require_pairing_fingerprint": True,
            "require_mutual_auth": True, "allow_insecure_fallback": False, "allow_arbitrary_remote_shell": False,
            "allow_internet_exposure": False,
        }
        for key, value in expected.items():
            with self.subTest(flag=key):
                self.assertIs(self.contract[key], value)

    def test_limits(self) -> None:
        for key, value in (("max_payload_bytes", MAX_PAYLOAD), ("replay_window_seconds", WINDOW)):
            with self.subTest(limit=key):
                self.assertIs(type(self.contract[key]), int)
                self.assertEqual(self.contract[key], value)

    def test_discovery_announces_no_private_data_and_grants_no_trust(self) -> None:
        self.assertEqual(self.contract["service_type"], "_hefesto._tcp.local.")
        self.assertEqual(self.contract["announcement"], {
            "fields": ["service_type", "instance", "port", "txt"], "txt_fields": ["proto", "id"],
            "grants_trust": False,
        })

    def test_bind_is_explicit_and_never_public(self) -> None:
        bind = self.contract["bind"]
        self.assertIsNone(bind["default_host"])
        self.assertEqual((bind["min_port"], bind["max_port"]), (1024, 65535))
        self.assertEqual(tuple(bind["allowed_networks"]), ALLOWED_NETWORKS)
        for text in bind["allowed_networks"]:
            network = ipaddress.ip_network(text)
            with self.subTest(network=text):
                self.assertFalse(network.is_global)
                self.assertGreater(network.prefixlen, 0)

    def test_transport_identity_and_pairing(self) -> None:
        self.assertEqual(self.contract["transport"], {
            "tls_min_version": "TLSv1.3", "client_certificate_required": True, "trust_system_certificates": False,
        })
        identity = self.contract["identity"]
        self.assertEqual(identity["fingerprint_algorithm"], "sha256")
        self.assertEqual(identity["signature_algorithm"], "hmac-sha256")
        self.assertEqual(identity["signature_domain"], "hefesto-connect/1\n")
        self.assertEqual(identity["credential_bytes"], 32)
        for name in ("node_id_pattern", "nonce_pattern"):
            re.compile(identity[name])
        for node_id in (PEER, OTHER, ROGUE):
            self.assertRegex(node_id, identity["node_id_pattern"])
        self.assertEqual(self.contract["pairing"], {
            "qr_prefix": "hefesto-connect:1:",
            "qr_fields": ["node_id", "host", "port", "fingerprint", "code"],
            "min_code_chars": 8, "code_ttl_seconds": PAIRING_TTL, "max_attempts": MAX_ATTEMPTS, "single_use": True,
            "default_scopes": [],
        })

    def test_authorization_and_versioned_operations(self) -> None:
        authorization = self.contract["authorization"]
        self.assertEqual(authorization["default"], "deny")
        self.assertEqual(authorization["scope_fields"], ["project", "tool", "operation"])
        self.assertIs(authorization["wildcards_allowed"], False)
        self.assertEqual(authorization["identifier_max_length"], 64)
        for value in SCOPE.values():
            self.assertRegex(value, authorization["identifier_pattern"])
        operations = self.contract["operations"]
        self.assertEqual(tuple(item["name"] for item in operations), OPERATIONS)
        for item in operations:
            with self.subTest(operation=item["name"]):
                self.assertEqual(set(item), {"name", "version"})
                self.assertRegex(item["version"], r"^(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}\Z")
                self.assertNotRegex(item["name"], r"shell|exec|command|script")

    def test_envelope_and_shell_guard(self) -> None:
        self.assertEqual(self.contract["envelope_fields"], [
            "protocol", "node_id", "recipient_id", "credential_version", "timestamp", "nonce", "project", "tool",
            "operation", "payload", "signature",
        ])
        shell = self.contract["shell_guard"]
        self.assertEqual(tuple(shell["forbidden_payload_keys"]), SHELL_KEYS)
        self.assertLessEqual({"shell", "sh", "bash", "cmd", "powershell", "pwsh"}, set(shell["forbidden_tools"]))

    def test_rejection_reasons(self) -> None:
        self.assertEqual(tuple(self.contract["verification_order"]), VERIFICATION_ORDER)
        other = self.contract["other_rejections"]
        self.assertEqual(set(other), {
            "invalid_address", "invalid_scope", "pairing_invalid", "pairing_expired", "fingerprint_mismatch",
            "node_exists", "state_invalid",
        })
        self.assertFalse(set(other) & set(VERIFICATION_ORDER))

    def test_every_required_scenario_has_a_test(self) -> None:
        self.assertEqual(sorted(self.contract["required_scenarios"]), sorted(SCENARIOS))
        for scenario, tests in SCENARIOS.items():
            for reference in tests:
                class_name, method = reference.split(".")
                with self.subTest(scenario=scenario, test=reference):
                    self.assertTrue(callable(getattr(globals()[class_name], method, None)))

    def test_contract_contains_no_secret_shaped_text(self) -> None:
        self.assertEqual(guard.find_secrets(CONTRACT_FILE.read_text(encoding="utf-8")), [])


class _ConnectCase(unittest.TestCase):
    def setUp(self) -> None:
        self.connect = importlib.import_module("hefesto.connect")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.directory = self.tmp / "connect"
        self.now = START
        self.counter = 0
        self.service = self.new_service()

    def new_service(self) -> Any:
        return self.connect.ConnectService(self.directory, clock=lambda: self.now)

    def enable(self) -> dict[str, Any]:
        return self.service.enable(HOST, PORT, LOCAL_CERT)

    def pair(self, node_id: str = PEER, certificate: bytes = PEER_CERT,
             scopes: list[dict[str, str]] | None = None) -> dict[str, Any]:
        offer = self.service.start_pairing([SCOPE] if scopes is None else scopes)
        return self.service.complete_pairing(offer["code"], node_id, certificate, self.connect.fingerprint(certificate))

    def message(self, **changes: Any) -> dict[str, Any]:
        self.counter += 1
        data: dict[str, Any] = {
            "protocol": "hefesto-connect/1", "node_id": PEER,
            "recipient_id": self.service.status()["node_id"], "credential_version": 1, "timestamp": int(self.now),
            "nonce": f"{self.counter:032x}", **SCOPE, "payload": {"document": "informe"},
        }
        data.update(changes)
        return data

    def wire(self, credential: str, **changes: Any) -> bytes:
        return _encode(self.connect.sign_message(self.message(**changes), credential))

    def assert_rejected(self, reason: str, function: Callable[..., Any], *args: Any) -> Any:
        with self.assertRaises(self.connect.ConnectError) as caught:
            function(*args)
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception


class AddressContractTests(_ConnectCase):
    def test_loopback_and_private_literals_are_accepted(self) -> None:
        for host in ("127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.20", "169.254.10.1", "::1", "fd00::5",
                     "fe80::1"):
            with self.subTest(host=host):
                self.assertEqual(self.connect.validate_address(host, PORT), (host, PORT))

    def test_public_unspecified_and_names_are_rejected(self) -> None:
        for host in ("", "0.0.0.0", "::", "0", "8.8.8.8", "1.1.1.1", "172.32.0.1", "100.64.0.1", "192.0.2.1",
                     "224.0.0.251", "255.255.255.255", "::ffff:192.168.1.20", "2001:4860:4860::8888", "localhost",
                     "node.example.com", "192.168.1.0/24", " 127.0.0.1", None, 2130706433):
            with self.subTest(host=host):
                self.assert_rejected("invalid_address", self.connect.validate_address, host, PORT)
                self.assert_rejected("invalid_address", self.service.enable, host, PORT, LOCAL_CERT)
        self.assertIs(self.service.status()["enabled"], False)

    def test_ports_are_bounded_integers(self) -> None:
        for port in (None, True, "47615", 0, -1, 80, 1023, 65536, 47615.0):
            with self.subTest(port=port):
                self.assert_rejected("invalid_address", self.connect.validate_address, HOST, port)
        for port in (1024, 65535):
            self.assertEqual(self.connect.validate_address(HOST, port), (HOST, port))


class ServiceContractTests(_ConnectCase):
    def test_disabled_by_default(self) -> None:
        self.assertEqual(self.service.status(),
                         {"enabled": False, "node_id": None, "bind": None, "fingerprint": None, "nodes": 0})
        self.assertEqual(self.service.nodes(), [])
        self.assert_rejected("disabled", self.service.announcement)
        self.assert_rejected("disabled", self.service.start_pairing, [SCOPE])
        self.assert_rejected("disabled", self.service.complete_pairing, "00000000", PEER, PEER_CERT,
                             hashlib.sha256(PEER_CERT).hexdigest())
        self.assertEqual(_files(self.directory), [])

    def test_enable_is_explicit_persistent_and_reversible(self) -> None:
        with self.assertRaises(TypeError):
            self.service.enable()
        self.assert_rejected("mutual_auth_required", self.service.enable, HOST, PORT, b"")
        status = self.enable()
        self.assertIs(status["enabled"], True)
        self.assertEqual(status["bind"], {"host": HOST, "port": PORT})
        self.assertEqual(status["fingerprint"], hashlib.sha256(LOCAL_CERT).hexdigest())
        self.assertRegex(status["node_id"], r"^[0-9a-f]{32}\Z")
        self.assertEqual(self.new_service().status(), status)
        self.assertIs(self.service.disable()["enabled"], False)
        self.assertIs(self.new_service().status()["enabled"], False)
        self.assertEqual(self.enable()["node_id"], status["node_id"])

    def test_node_ids_are_random(self) -> None:
        other = self.connect.ConnectService(self.tmp / "second", clock=lambda: self.now)
        self.assertNotEqual(self.enable()["node_id"], other.enable(HOST, PORT, LOCAL_CERT)["node_id"])

    def test_enable_opens_no_sockets(self) -> None:
        forbidden = AssertionError("Connect no debe abrir sockets al activarse")
        with mock.patch.object(socket.socket, "bind", side_effect=forbidden) as bind, \
                mock.patch.object(socket.socket, "listen", side_effect=forbidden) as listen, \
                mock.patch.object(socket.socket, "connect", side_effect=forbidden) as connect:
            self.enable()
            self.service.announcement()
            self.pair()
        for call in (bind, listen, connect):
            call.assert_not_called()

    def test_announcement_is_minimal(self) -> None:
        node_id = self.enable()["node_id"]
        offer = self.service.start_pairing([SCOPE])
        announcement = self.service.announcement()
        self.assertEqual(announcement, {
            "service_type": "_hefesto._tcp.local.", "instance": f"{node_id}._hefesto._tcp.local.", "port": PORT,
            "txt": {"proto": "1", "id": node_id},
        })
        text = json.dumps(announcement)
        for private in (offer["code"], offer["fingerprint"], SCOPE["project"], HOST):
            self.assertNotIn(private, text)

    def test_corrupt_state_fails_closed(self) -> None:
        self.enable()
        credential = self.pair()["credential"]
        raw = self.wire(credential)
        files = _files(self.directory)
        self.assertTrue(files)
        for path in files:
            path.write_bytes(b"{corrupto")
        service = self.new_service()
        self.assert_rejected("state_invalid", service.status)
        self.assert_rejected("state_invalid", service.enable, HOST, PORT, LOCAL_CERT)
        self.assert_rejected("state_invalid", service.verify_message, raw, PEER_CERT)
        for path in files:
            self.assertEqual(path.read_bytes(), b"{corrupto")

    @unittest.skipIf(os.name == "nt", "permisos POSIX")
    def test_state_files_are_private(self) -> None:
        self.enable()
        self.service.verify_message(self.wire(self.pair()["credential"]), PEER_CERT)
        for path in _files(self.directory):
            with self.subTest(file=path.name):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)


class PairingContractTests(_ConnectCase):
    def setUp(self) -> None:
        super().setUp()
        self.node_id = self.enable()["node_id"]
        self.peer_print = hashlib.sha256(PEER_CERT).hexdigest()

    def complete(self, code: str, node_id: str = PEER, certificate: bytes = PEER_CERT,
                 expected: str | None = None) -> Any:
        expected = hashlib.sha256(certificate).hexdigest() if expected is None else expected
        return self.service.complete_pairing(code, node_id, certificate, expected)

    def test_fingerprint_is_exact_sha256(self) -> None:
        self.assertEqual(self.connect.fingerprint(PEER_CERT), self.peer_print)
        self.assertIsNone(self.connect.verify_fingerprint(PEER_CERT, self.peer_print))
        for expected in (None, "", self.peer_print[:-1], self.peer_print[:16], self.peer_print + "0",
                         self.peer_print.upper(), f" {self.peer_print}", hashlib.sha256(ROGUE_CERT).hexdigest(),
                         "ñ" * 64):
            with self.subTest(expected=expected):
                self.assert_rejected("fingerprint_mismatch", self.connect.verify_fingerprint, PEER_CERT, expected)
        for certificate in (None, b""):
            self.assert_rejected("mutual_auth_required", self.connect.fingerprint, certificate)

    def test_offer_and_qr(self) -> None:
        offer = self.service.start_pairing([SCOPE])
        self.assertEqual(set(offer), {"node_id", "host", "port", "fingerprint", "code", "expires_at", "qr"})
        self.assertEqual((offer["node_id"], offer["host"], offer["port"]), (self.node_id, HOST, PORT))
        self.assertEqual(offer["fingerprint"], hashlib.sha256(LOCAL_CERT).hexdigest())
        self.assertEqual(offer["expires_at"], START + PAIRING_TTL)
        self.assertGreaterEqual(len(offer["code"]), 8)
        self.assertTrue(offer["qr"].startswith("hefesto-connect:1:"))
        parsed = self.connect.parse_pairing_qr(offer["qr"])
        self.assertEqual(parsed, {key: offer[key] for key in ("node_id", "host", "port", "fingerprint", "code")})
        self.assertEqual(json.loads(offer["qr"].removeprefix("hefesto-connect:1:")), parsed)
        for text in ("", "hefesto-connect:1:", "hefesto-connect:2:" + offer["qr"][18:], "https://example.com",
                     offer["qr"][:-3], None):
            with self.subTest(qr=text):
                self.assert_rejected("malformed", self.connect.parse_pairing_qr, text)
        second = self.service.start_pairing([SCOPE])
        self.assertNotEqual(second["code"], offer["code"])
        self.assert_rejected("pairing_invalid", self.complete, offer["code"])

    def test_code_is_not_stored_in_clear(self) -> None:
        code = self.service.start_pairing([SCOPE])["code"]
        for path in _files(self.directory):
            self.assertNotIn(code.encode("utf-8"), path.read_bytes())

    def test_pairing_with_verified_fingerprint(self) -> None:
        offer = self.service.start_pairing([SCOPE])
        result = self.complete(offer["code"])
        self.assertEqual(set(result), {"node_id", "credential", "credential_version", "scopes"})
        self.assertEqual((result["node_id"], result["credential_version"], result["scopes"]), (PEER, 1, [SCOPE]))
        self.assertRegex(result["credential"], r"^[0-9a-f]{64}\Z")
        listed = [{"node_id": PEER, "fingerprint": self.peer_print, "scopes": [SCOPE], "status": "paired",
                   "credential_version": 1}]
        self.assertEqual(self.new_service().nodes(), listed)
        self.assertEqual(self.service.status()["nodes"], 1)
        public = json.dumps([self.service.status(), self.service.nodes(), self.service.announcement()])
        self.assertNotIn(result["credential"], public)
        self.assert_rejected("pairing_invalid", self.complete, offer["code"], OTHER, OTHER_CERT)
        second = self.pair(OTHER, OTHER_CERT)
        self.assertNotEqual(second["credential"], result["credential"])

    def test_fingerprint_mismatch_cancels_the_offer(self) -> None:
        offer = self.service.start_pairing([SCOPE])
        error = self.assert_rejected("fingerprint_mismatch", self.complete, offer["code"], PEER, ROGUE_CERT,
                                     self.peer_print)
        self.assertNotIn(offer["code"], str(error))
        self.assert_rejected("pairing_invalid", self.complete, offer["code"])
        self.assertEqual(self.service.nodes(), [])

    def test_wrong_missing_and_expired_codes(self) -> None:
        self.assert_rejected("pairing_invalid", self.complete, "00000000")
        offer = self.service.start_pairing([SCOPE])
        for code in ("", offer["code"][:-1], offer["code"] + "0", "ñ" * 8):
            with self.subTest(code=code):
                self.assert_rejected("pairing_invalid", self.complete, code)
        self.now = START + PAIRING_TTL + 1
        self.assert_rejected("pairing_expired", self.complete, offer["code"])
        self.assertEqual(self.service.nodes(), [])

    def test_attempts_are_limited_across_instances(self) -> None:
        offer = self.service.start_pairing([SCOPE])
        for _ in range(MAX_ATTEMPTS):
            self.service = self.new_service()
            self.assert_rejected("pairing_invalid", self.complete, "!" * 8)
        self.assert_rejected("pairing_invalid", self.complete, offer["code"])

    def test_disable_cancels_the_pending_offer(self) -> None:
        offer = self.service.start_pairing([SCOPE])
        self.service.disable()
        self.assert_rejected("disabled", self.complete, offer["code"])
        self.enable()
        self.assert_rejected("pairing_invalid", self.complete, offer["code"])

    def test_identities_cannot_be_taken_over(self) -> None:
        self.pair()
        for node_id, certificate in ((PEER, ROGUE_CERT), (ROGUE, PEER_CERT), (self.node_id, ROGUE_CERT)):
            with self.subTest(node_id=node_id):
                code = self.service.start_pairing([SCOPE])["code"]
                self.assert_rejected("node_exists", self.complete, code, node_id, certificate)
        for node_id in ("", "../x", "A1" * 16, "a1" * 17, PEER + "\n", None):
            with self.subTest(node_id=node_id):
                code = self.service.start_pairing([SCOPE])["code"]
                self.assert_rejected("malformed", self.complete, code, node_id, OTHER_CERT)
        self.assertEqual([node["fingerprint"] for node in self.service.nodes()], [self.peer_print])

    def test_invalid_scopes_are_rejected(self) -> None:
        invalid: list[Any] = [None, "alpha:text.stats:job.submit", [None], [{}], [{**SCOPE, "extra": "x"}]]
        for field in SCOPE:
            for value in ("*", "", "Alpha", "a/b", "../x", "a" * 65, "alpha\n", None):
                invalid.append([{**SCOPE, field: value}])
        invalid.append([{**SCOPE, "operation": "shell.exec"}])
        invalid.append([{**SCOPE, "operation": "job.unknown"}])
        invalid.extend([{**SCOPE, "tool": tool}] for tool in ("shell", "bash", "cmd", "powershell", "python"))
        for scopes in invalid:
            with self.subTest(scopes=scopes):
                self.assert_rejected("invalid_scope", self.service.start_pairing, scopes)


class MessageContractTests(_ConnectCase):
    def setUp(self) -> None:
        super().setUp()
        self.node_id = self.enable()["node_id"]
        self.credential = self.pair()["credential"]

    def verify(self, raw: bytes, certificate: bytes | None = PEER_CERT) -> Any:
        return self.service.verify_message(raw, certificate)

    def test_signature_follows_the_reference_algorithm(self) -> None:
        message = self.message(payload={"texto": "año"})
        original = json.loads(json.dumps(message))
        signed = self.connect.sign_message(message, self.credential)
        self.assertEqual(message, original)
        self.assertEqual(signed, {**message, "signature": _reference_signature(message, self.credential)})

    def test_authorized_message_is_accepted(self) -> None:
        message = self.message()
        raw = _encode(self.connect.sign_message(message, self.credential))
        self.assertEqual(self.verify(raw), message)
        other_order = self.connect.sign_message(self.message(), self.credential)
        spaced = json.dumps(dict(reversed(list(other_order.items()))), indent=2).encode("utf-8")
        self.assertEqual(self.verify(spaced)["nonce"], other_order["nonce"])

    def test_disabled_service_rejects_everything(self) -> None:
        raw = self.wire(self.credential)
        self.service.disable()
        self.assert_rejected("disabled", self.verify, raw)
        self.assert_rejected("disabled", self.verify, b"x" * (MAX_PAYLOAD + 1), None)

    def test_rogue_node_is_rejected(self) -> None:
        forged = os.urandom(32).hex()
        self.assert_rejected("unknown_node", self.verify, self.wire(forged, node_id=ROGUE), ROGUE_CERT)
        self.assert_rejected("unknown_node", self.verify, self.wire(self.credential, node_id=ROGUE), ROGUE_CERT)
        self.assert_rejected("certificate_mismatch", self.verify, self.wire(forged), ROGUE_CERT)
        self.assert_rejected("invalid_signature", self.verify, self.wire(forged))

    def test_peer_certificate_is_mandatory_and_pinned(self) -> None:
        raw = self.wire(self.credential)
        for certificate in (None, b""):
            self.assert_rejected("mutual_auth_required", self.verify, raw, certificate)
        self.pair(OTHER, OTHER_CERT)
        self.assert_rejected("certificate_mismatch", self.verify, raw, OTHER_CERT)
        self.assertEqual(self.verify(raw)["node_id"], PEER)

    def test_tampering_invalidates_the_signature(self) -> None:
        signed = self.connect.sign_message(self.message(), self.credential)
        changes = {
            "project": "beta", "tool": "media.probe", "operation": "job.cancel", "payload": {"document": "otro"},
            "timestamp": signed["timestamp"] + 1, "nonce": "f" * 32, "signature": "0" * 64,
        }
        for field, value in changes.items():
            with self.subTest(field=field):
                self.assert_rejected("invalid_signature", self.verify, _encode({**signed, field: value}))
        self.assertEqual(self.verify(_encode(signed))["nonce"], signed["nonce"])

    def test_message_for_another_node_is_rejected(self) -> None:
        self.assert_rejected("wrong_recipient", self.verify, self.wire(self.credential, recipient_id=OTHER))

    def test_malformed_messages_are_rejected(self) -> None:
        signed = self.connect.sign_message(self.message(), self.credential)
        text = _encode(signed).decode("utf-8")
        vectors: list[bytes] = [
            b"", b"{", b"[]", b"null", b"\xff\xfe", b"[" * 100_000, (text + text).encode("utf-8"),
            ('{"operation":"job.cancel",' + text[1:]).encode("utf-8"),
            text.replace('"informe"', "NaN").encode("utf-8"),
        ]
        for field in signed:
            vectors.append(_encode({key: value for key, value in signed.items() if key != field}))
        invalid = {
            "protocol": "hefesto-connect/0", "node_id": "../x", "recipient_id": 1, "credential_version": True,
            "timestamp": str(signed["timestamp"]), "nonce": "abc", "project": "*", "tool": None,
            "operation": ["job.submit"], "payload": "rm -rf", "signature": "ñ" * 64, "extra": 1,
        }
        vectors.extend(_encode({**signed, field: value}) for field, value in invalid.items())
        for index, raw in enumerate(vectors):
            with self.subTest(index=index, raw=raw[:80]):
                self.assert_rejected("malformed", self.verify, raw)

    def test_payload_size_limit(self) -> None:
        base = self.message(payload={"data": ""})
        overhead = len(_encode(self.connect.sign_message(base, self.credential)))
        exact = {**base, "payload": {"data": "a" * (MAX_PAYLOAD - overhead)}}
        raw = _encode(self.connect.sign_message(exact, self.credential))
        self.assertEqual(len(raw), MAX_PAYLOAD)
        self.assert_rejected("payload_too_large", self.verify, raw + b" ")
        self.assert_rejected("payload_too_large", self.verify, b"x" * (MAX_PAYLOAD + 1), None)
        self.assertEqual(self.verify(raw)["nonce"], base["nonce"])

    def test_scope_must_match_exactly(self) -> None:
        for change in ({"project": "beta"}, {"tool": "media.probe"}, {"operation": "job.cancel"},
                       {"project": "alpha.sub"}):
            with self.subTest(change=change):
                self.assert_rejected("scope_denied", self.verify, self.wire(self.credential, **change))

    def test_scopes_are_not_combined(self) -> None:
        second = {"project": "beta", "tool": "media.probe", "operation": "job.status"}
        credential = self.pair(OTHER, OTHER_CERT, [SCOPE, second])["credential"]
        for scope in (SCOPE, second):
            self.verify(self.wire(credential, node_id=OTHER, **scope), OTHER_CERT)
        mixed = self.wire(credential, node_id=OTHER, **{**SCOPE, "project": "beta"})
        self.assert_rejected("scope_denied", self.verify, mixed, OTHER_CERT)

    def test_pairing_without_scopes_grants_nothing(self) -> None:
        credential = self.pair(OTHER, OTHER_CERT, [])["credential"]
        for operation in OPERATIONS:
            raw = self.wire(credential, node_id=OTHER, operation=operation)
            with self.subTest(operation=operation):
                self.assert_rejected("scope_denied", self.verify, raw, OTHER_CERT)

    def test_arbitrary_remote_shell_is_rejected(self) -> None:
        for key in SHELL_KEYS:
            for payload in ({key: "whoami"}, {"job": [{"options": {key: ["whoami"]}}]}):
                with self.subTest(payload=payload):
                    raw = self.wire(self.credential, payload=payload)
                    self.assert_rejected("arbitrary_shell_forbidden", self.verify, raw)
        for tool in ("shell", "sh", "bash", "cmd", "powershell", "pwsh", "python", "node", "wsl"):
            with self.subTest(tool=tool):
                raw = self.wire(self.credential, tool=tool)
                self.assert_rejected("arbitrary_shell_forbidden", self.verify, raw)
        for operation in ("shell.exec", "process.run", "job.exec", "node.shell"):
            with self.subTest(operation=operation):
                raw = self.wire(self.credential, operation=operation, payload={})
                self.assert_rejected("operation_not_allowed", self.verify, raw)

    def test_errors_do_not_leak_the_credential(self) -> None:
        for raw in (self.wire(self.credential, project="beta"), self.wire(self.credential, payload={"cmd": "x"})):
            with self.assertRaises(self.connect.ConnectError) as caught:
                self.verify(raw)
            self.assertNotIn(self.credential, f"{caught.exception} {caught.exception!r}")


class ReplayContractTests(_ConnectCase):
    def setUp(self) -> None:
        super().setUp()
        self.enable()
        self.credential = self.pair()["credential"]

    def test_repeated_nonce_is_rejected_across_instances(self) -> None:
        earlier = self.new_service()
        raw = self.wire(self.credential)
        self.service.verify_message(raw, PEER_CERT)
        for service in (self.service, earlier, self.new_service()):
            self.assert_rejected("replay", service.verify_message, raw, PEER_CERT)
        self.now += 1
        reused = self.wire(self.credential, nonce=json.loads(raw)["nonce"])
        self.assert_rejected("replay", self.service.verify_message, reused, PEER_CERT)

    def test_timestamp_window(self) -> None:
        for offset in (-WINDOW, WINDOW):
            with self.subTest(offset=offset):
                raw = self.wire(self.credential, timestamp=int(self.now) + offset)
                self.service.verify_message(raw, PEER_CERT)
        for offset in (-WINDOW - 1, WINDOW + 1, -86400, 10 ** 30):
            with self.subTest(offset=offset):
                raw = self.wire(self.credential, timestamp=int(self.now) + offset)
                self.assert_rejected("stale_timestamp", self.service.verify_message, raw, PEER_CERT)

    def test_nonce_is_remembered_while_its_timestamp_is_acceptable(self) -> None:
        raw = self.wire(self.credential, timestamp=int(START) + WINDOW)
        self.service.verify_message(raw, PEER_CERT)
        self.now = START + 2 * WINDOW
        self.service.verify_message(self.wire(self.credential), PEER_CERT)
        self.assert_rejected("replay", self.new_service().verify_message, raw, PEER_CERT)
        self.now += 1
        self.assert_rejected("stale_timestamp", self.service.verify_message, raw, PEER_CERT)

    def test_replay_survives_disable_and_enable(self) -> None:
        raw = self.wire(self.credential)
        self.service.verify_message(raw, PEER_CERT)
        self.service.disable()
        self.enable()
        self.assert_rejected("replay", self.service.verify_message, raw, PEER_CERT)

    def test_unauthenticated_or_stale_messages_do_not_consume_nonces(self) -> None:
        nonce = "e" * 32
        forged = self.wire(os.urandom(32).hex(), nonce=nonce)
        self.assert_rejected("invalid_signature", self.service.verify_message, forged, PEER_CERT)
        stale = self.wire(self.credential, nonce=nonce, timestamp=int(self.now) - WINDOW - 1)
        self.assert_rejected("stale_timestamp", self.service.verify_message, stale, PEER_CERT)
        self.service.verify_message(self.wire(self.credential, nonce=nonce), PEER_CERT)


class RevocationContractTests(_ConnectCase):
    def setUp(self) -> None:
        super().setUp()
        self.enable()
        self.credential = self.pair()["credential"]

    def test_revoked_certificate_is_rejected_forever(self) -> None:
        self.service.revoke(PEER)
        service = self.new_service()
        self.assert_rejected("certificate_revoked", service.verify_message, self.wire(self.credential), PEER_CERT)
        disguised = self.wire(self.credential, node_id=ROGUE)
        self.assert_rejected("certificate_revoked", service.verify_message, disguised, PEER_CERT)
        self.assert_rejected("node_revoked", service.verify_message, self.wire(self.credential), ROGUE_CERT)
        for forget in (False, True):
            if forget:
                self.service.forget(PEER)
            for node_id in (PEER, ROGUE) if forget else (ROGUE,):
                with self.subTest(forgotten=forget, node_id=node_id):
                    code = self.service.start_pairing([SCOPE])["code"]
                    self.assert_rejected("certificate_revoked", self.service.complete_pairing, code, node_id,
                                         PEER_CERT, self.connect.fingerprint(PEER_CERT))

    def test_revoke_and_forget(self) -> None:
        other = self.pair(OTHER, OTHER_CERT)["credential"]
        self.service.revoke(PEER)
        states = {node["node_id"]: node["status"] for node in self.new_service().nodes()}
        self.assertEqual(states, {PEER: "revoked", OTHER: "paired"})
        for path in _files(self.directory):
            self.assertNotIn(self.credential.encode("ascii"), path.read_bytes())
        self.service.verify_message(self.wire(other, node_id=OTHER), OTHER_CERT)
        self.assert_rejected("node_revoked", self.service.rotate_credential, PEER)
        self.service.forget(PEER)
        self.assertEqual([node["node_id"] for node in self.service.nodes()], [OTHER])
        self.assert_rejected("certificate_revoked", self.service.verify_message, self.wire(self.credential),
                             PEER_CERT)
        self.service.forget(OTHER)
        self.assertEqual(self.service.status()["nodes"], 0)
        self.assert_rejected("unknown_node", self.service.verify_message, self.wire(other, node_id=OTHER), OTHER_CERT)
        self.assertNotEqual(self.pair(OTHER, OTHER_CERT)["credential"], other)

    def test_unknown_nodes_cannot_be_managed(self) -> None:
        for method in (self.service.revoke, self.service.forget, self.service.rotate_credential):
            with self.subTest(method=method.__name__):
                self.assert_rejected("unknown_node", method, ROGUE)

    def test_revocation_works_while_disabled(self) -> None:
        self.service.disable()
        self.service.revoke(PEER)
        self.enable()
        self.assert_rejected("certificate_revoked", self.service.verify_message, self.wire(self.credential),
                             PEER_CERT)

    def test_rotation_invalidates_the_previous_credential(self) -> None:
        old = self.wire(self.credential)
        rotated = self.service.rotate_credential(PEER)
        self.assertEqual(set(rotated), {"node_id", "credential", "credential_version"})
        self.assertEqual((rotated["node_id"], rotated["credential_version"]), (PEER, 2))
        self.assertNotEqual(rotated["credential"], self.credential)
        service = self.new_service()
        self.assert_rejected("credential_revoked", service.verify_message, old, PEER_CERT)
        forged = self.wire(self.credential, credential_version=2)
        self.assert_rejected("invalid_signature", service.verify_message, forged, PEER_CERT)
        future = self.wire(rotated["credential"], credential_version=3)
        self.assert_rejected("invalid_signature", service.verify_message, future, PEER_CERT)
        service.verify_message(self.wire(rotated["credential"], credential_version=2), PEER_CERT)
        for path in _files(self.directory):
            self.assertNotIn(self.credential.encode("ascii"), path.read_bytes())


class TlsContractTests(_ConnectCase):
    def test_context_requires_mutual_tls(self) -> None:
        for server in (True, False):
            with self.subTest(server=server), \
                    mock.patch.object(ssl.SSLContext, "load_cert_chain") as chain, \
                    mock.patch.object(ssl.SSLContext, "load_verify_locations") as trust, \
                    mock.patch.object(ssl.SSLContext, "load_default_certs") as system, \
                    mock.patch.object(ssl.SSLContext, "set_default_verify_paths") as paths:
                context = self.connect.tls_context(server, "local.crt", "local.pem", [PEER_CERT])
                self.assertIsInstance(context, ssl.SSLContext)
                self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
                self.assertEqual(context.minimum_version, ssl.TLSVersion.TLSv1_3)
                expected = ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT
                self.assertEqual(context.protocol, expected)
                chain.assert_called_once()
                self.assertTrue(trust.called)
                for call in trust.call_args_list:
                    self.assertEqual((call.args, set(call.kwargs)), ((), {"cadata"}))
                system.assert_not_called()
                paths.assert_not_called()

    def test_no_context_without_paired_peers(self) -> None:
        for server in (True, False):
            with self.subTest(server=server):
                self.assert_rejected("mutual_auth_required", self.connect.tls_context, server, "local.crt",
                                     "local.pem", [])


class CliContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.connect = importlib.import_module("hefesto.connect")
        self.cli_module = importlib.import_module("hefesto.cli")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        patcher = mock.patch.dict(os.environ, {"HEFESTO_STATE_DIR": str(self.tmp / "state"),
                                               "HEFESTO_HOME": str(self.tmp / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in AGENT_ENV:
            os.environ.pop(key, None)
        self.cert = self.tmp / "node.crt"
        self.cert.write_text(ssl.DER_cert_to_PEM_cert(LOCAL_CERT), encoding="ascii")
        self.enable_args = ("enable", "--host", HOST, "--port", str(PORT), "--cert", str(self.cert))

    def cli(self, *args: str, tty: bool = True) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("hefesto.util.is_tty", return_value=tty), \
                mock.patch("builtins.input", side_effect=AssertionError("sin confirmación por input()")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.cli_module.main(["connect", *args])
        return code, out.getvalue(), err.getvalue()

    def ok(self, *args: str) -> str:
        code, out, err = self.cli(*args)
        self.assertEqual(code, 0, out + err)
        return out

    def status(self) -> dict[str, Any]:
        return json.loads(self.ok("status", "--json"))

    def test_status_is_disabled_by_default(self) -> None:
        self.assertIs(self.status()["enabled"], False)
        self.ok("status")
        self.assertEqual(_files(self.tmp / "state"), [])

    def test_full_cycle(self) -> None:
        self.ok(*self.enable_args)
        status = self.status()
        self.assertIs(status["enabled"], True)
        self.assertEqual(status["fingerprint"], hashlib.sha256(LOCAL_CERT).hexdigest())
        self.assertTrue((self.tmp / "state" / "connect").is_dir())
        offer = json.loads(self.ok("pair", "--allow", "alpha:text.stats:job.submit", "--json"))
        service = self.connect.ConnectService()
        paired = service.complete_pairing(offer["code"], PEER, PEER_CERT, hashlib.sha256(PEER_CERT).hexdigest())
        self.assertEqual(paired["scopes"], [SCOPE])
        listed = self.ok("nodes", "--json")
        self.assertEqual([(node["node_id"], node["status"]) for node in json.loads(listed)], [(PEER, "paired")])
        for text in (listed, self.ok("nodes"), self.ok("status"), self.ok("status", "--json")):
            self.assertNotIn(paired["credential"], text)
        self.assertIn(PEER, self.ok("nodes"))
        self.ok("revoke", PEER)
        self.assertEqual(json.loads(self.ok("nodes", "--json"))[0]["status"], "revoked")
        self.ok("revoke", PEER, "--forget")
        self.assertEqual(json.loads(self.ok("nodes", "--json")), [])
        self.ok("disable")
        self.assertIs(self.status()["enabled"], False)

    def test_pair_shows_what_the_human_must_verify(self) -> None:
        self.ok(*self.enable_args)
        out = self.ok("pair")
        self.assertIn(hashlib.sha256(LOCAL_CERT).hexdigest(), out)
        self.assertIn("hefesto-connect:1:", out)

    def test_expanding_access_requires_a_human_terminal(self) -> None:
        code, _, _ = self.cli(*self.enable_args, tty=False)
        self.assertEqual(code, 2)
        for key in AGENT_ENV:
            with self.subTest(env=key), mock.patch.dict(os.environ, {key: "1"}):
                self.assertEqual(self.cli(*self.enable_args)[0], 2)
        self.assertIs(self.status()["enabled"], False)
        self.ok(*self.enable_args)
        self.assertEqual(self.cli("pair", tty=False)[0], 2)
        for key in AGENT_ENV:
            with self.subTest(env=key), mock.patch.dict(os.environ, {key: "1"}):
                self.assertEqual(self.cli("pair")[0], 2)

    def test_restricting_access_is_always_available(self) -> None:
        self.ok(*self.enable_args)
        service = self.connect.ConnectService()
        offer = service.start_pairing([])
        service.complete_pairing(offer["code"], PEER, PEER_CERT, hashlib.sha256(PEER_CERT).hexdigest())
        with mock.patch.dict(os.environ, {"HEFESTO_ROLE": "runner"}):
            self.assertEqual(self.cli("revoke", PEER, tty=False)[0], 0)
            self.assertEqual(self.cli("disable", tty=False)[0], 0)
        self.assertIs(self.status()["enabled"], False)

    def test_invalid_input_fails_without_side_effects(self) -> None:
        self.assertEqual(self.cli("enable", "--host", "0.0.0.0", "--port", str(PORT), "--cert", str(self.cert))[0], 1)
        self.assertEqual(self.cli(*self.enable_args[:-1], str(self.tmp / "missing.crt"))[0], 1)
        broken = self.tmp / "broken.crt"
        broken.write_text("no es un certificado", encoding="utf-8")
        self.assertEqual(self.cli(*self.enable_args[:-1], str(broken))[0], 1)
        with self.assertRaises(SystemExit):
            self.cli("enable", "--port", str(PORT), "--cert", str(self.cert))
        self.assertIs(self.status()["enabled"], False)
        self.assertEqual(self.cli("revoke", ROGUE)[0], 1)
        self.ok(*self.enable_args)
        for allow in ("alpha", "alpha:text.stats", "*:text.stats:job.submit", "alpha:bash:job.submit"):
            with self.subTest(allow=allow):
                self.assertEqual(self.cli("pair", "--allow", allow)[0], 1)


if __name__ == "__main__":
    unittest.main()
