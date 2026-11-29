"""Contrato del descubrimiento de dispositivos y del inventario de red autorizado (TASK-8001).

API que fijan estos tests (TASK-8002 implementa `hefesto/devices/discovery.py` sin modificar este fichero). Solo
librería estándar. El módulo es lógica pura y estado duradero: no abre sockets, no lanza procesos, no resuelve nombres
ni sigue URLs. Todo dato de red llega por un transporte inyectado; en los tests son fixtures sin red.

Garantías
- Solo redes propias o autorizadas, privadas o de enlace local (`ALLOWED_NETWORKS`), acotadas (`MIN_PREFIX`) y
  conectadas directamente al equipo. La autorización es explícita, con responsable humano y caducidad.
- Solo descubrimiento estándar y pasivo o anunciado (`METHODS`). No hay escaneo de puertos, sigilo, suplantación ni
  evasión de autenticación (`FORBIDDEN_MODES`).
- Todo lo anunciado por un tercero se puede falsificar: la confianza es graduada y explicada con evidencias, nunca una
  certeza (`CERTAINTY_POSSIBLE = False`, `certain` siempre `False`). Una MAC, una IP o un OUI, solos o juntos, nunca
  pasan de `low` ni dan un modelo.
- No se guardan nombres de instancia o de host, URLs, identificadores UUID, claves TXT ajenas a `TXT_ALLOWLIST`,
  credenciales ni datos de equipos fuera del ámbito.

Constantes de módulo (valores exactos en `CONSTANTS`): `METHODS`, `FORBIDDEN_MODES`, `OWNERSHIP`, `ALLOWED_NETWORKS`,
`MIN_PREFIX`, `MAX_TTL`, `EVIDENCE_SOURCES`, `EVIDENCE_WEIGHTS`, `MODEL_KINDS`, `IDENTITY_SOURCES`, `LEVELS`,
`MEDIUM_THRESHOLD`, `HIGH_THRESHOLD`, `MIN_IDENTITY_SOURCES`, `MAX_SCORE`, `CERTAINTY_POSSIBLE`, `TXT_ALLOWLIST`,
`MAX_VALUE_LENGTH`, `MAX_RECORD_BYTES`, `REASONS`, `TOOL_ID`, `AUTHORIZATION_SPEC_FIELDS`, `AUTHORIZATION_FIELDS`,
`MDNS_FIELDS`, `SSDP_FIELDS`, `ANNOUNCED_FIELDS`, `NEIGHBOR_FIELDS`, `OBSERVATION_FIELDS`, `EVIDENCE_FIELDS`,
`ASSESSMENT_FIELDS`, `DEVICE_FIELDS`, `DISCOVERY_FIELDS`, `EXPORT_FIELDS`.

`DiscoveryError(HefestoError)` con `.reason` en `REASONS`; su texto nunca incluye las entradas recibidas.

Autorización
- `authorize_network(spec, local_networks, clock=time.time) -> authorization`. `spec` con exactamente
  `AUTHORIZATION_SPEC_FIELDS` (otra clave, p. ej. `ports`, o `ttl_seconds` que no sea un entero en [1, `MAX_TTL`] →
  `invalid_authorization`). `approved_by` no vacío y `ownership` en `OWNERSHIP` (`approval_required`). `cidr`: red
  IPv4/IPv6 en texto, sin bits de host (`invalid_network`), contenida en `ALLOWED_NETWORKS` (`public_network`), con
  prefijo mínimo `MIN_PREFIX[versión]` (`network_too_broad`) y contenida en una de `local_networks`, las redes del
  equipo que entrega el llamante (`network_not_local`). `methods`: lista no vacía y sin repetidos; un elemento de
  `FORBIDDEN_MODES` → `forbidden_mode`; otro ajeno a `METHODS` → `unknown_method`.
  El resultado tiene `AUTHORIZATION_FIELDS`; `authorization_id` depende del contenido: cualquier alteración posterior
  se detecta (`invalid_authorization`). No es una firma ni sustituye a la aprobación humana.
- `check_scope(authorization, address, method, clock=time.time) -> str` (dirección normalizada):
  `invalid_authorization`, `authorization_expired` (vigente mientras `ahora <= expires_at`), `forbidden_mode`,
  `unknown_method`, `out_of_scope` (método no concedido, dirección fuera del `cidr` o que no es una IP).

Parsers puros (no comprueban el ámbito; entrada con campos o tipos distintos → `invalid_record`). Devuelven
`OBSERVATION_FIELDS`: `method`, `addresses`, `mac` (o `None`) y `evidence`, una lista de `EVIDENCE_FIELDS` (`kind`,
`source`, `value`). Siempre hay una evidencia `ip_address` por dirección. Los valores pierden los caracteres de
control, se recortan a `MAX_VALUE_LENGTH` y, si parecen un secreto (`hefesto.guard`), la evidencia se omite.
- `parse_mdns(record)`: registro DNS-SD resuelto (`MDNS_FIELDS`), `service_type` del tipo `_nombre._tcp.local.` o
  `_udp`, `addresses` no vacía, `port` en [1, 65535], `txt` texto→texto. Las claves TXT se comparan sin mayúsculas y
  solo cuentan las de `TXT_ALLOWLIST` (`mdns_model`, `mdns_vendor`).
- `parse_ssdp(record)`: `SSDP_FIELDS`; `payload` HTTPU de respuesta `HTTP/1.1 200 OK` o aviso `NOTIFY * HTTP/1.1` con
  `ST` o `NT`, de `MAX_RECORD_BYTES` como máximo. Da `ssdp_device_type` (salvo valores `uuid:`) y `ssdp_server`.
  `LOCATION` y `USN` se descartan: nunca se descargan ni se guardan.
- `parse_announced_service(record)`: `ANNOUNCED_FIELDS`; `service` según `connect.IDENT_RE`, `model` texto o `None`.
- `parse_neighbor(record)`: entrada de la tabla de vecinos del sistema (`NEIGHBOR_FIELDS`); la MAC admite `:` o `-` y
  se normaliza en minúsculas con `:`.
- `parse_oui(text) -> {"00005e": organización}`: líneas `(hex)` del registro público IEEE; sin ninguna válida →
  `invalid_registry`.
- `lookup_vendor(mac, registry) -> str | None`: `None` si no consta o la MAC es local (aleatoria) o de grupo.

Confianza: `assess(evidence) -> assessment` (`ASSESSMENT_FIELDS`: `level`, `score`, `sources`, `vendor`, `model`,
`conflicts`, `certain`). Evidencia mal formada, de tipo desconocido o con `source` distinta de
`EVIDENCE_SOURCES[kind]` → `invalid_record`.
- `score = min(MAX_SCORE, suma de EVIDENCE_WEIGHTS de los kind distintos)`.
- `high`: `score >= HIGH_THRESHOLD` y al menos `MIN_IDENTITY_SOURCES` fuentes de `IDENTITY_SOURCES`; `medium`:
  `score >= MEDIUM_THRESHOLD` y al menos una; si no, `low`.
- `model` solo sale de `MODEL_KINDS`. Dos modelos distintos (sin distinguir mayúsculas) → `conflicts == ["model"]`,
  `model` `None` y `level` `low`. `vendor`: el anunciado (`mdns_vendor`) antes que el del OUI. `sources`: ordenadas.

Descubrimiento
- `DiscoveryTransport` (protocolo `runtime_checkable`): `query(method, cidr) -> iterable de registros` del método.
- `discover(authorization, transport, oui=None, clock=time.time) -> result` (`DISCOVERY_FIELDS`: `authorization_id`,
  `cidr`, `observed_at`, `devices`, `rejected`). Valida la autorización antes de tocar el transporte y consulta solo
  sus métodos. De cada registro conserva las direcciones dentro del `cidr`; si no queda ninguna → `rejected`
  `{"method", "reason": "out_of_scope"}`, sin datos del equipo ajeno. Registro mal formado → `invalid_record`;
  excepción del transporte → `transport_failed`; en ambos casos continúa. Correlaciona por dirección, añade
  `oui_vendor` si `oui` (de `parse_oui`) lo conoce y el resultado es determinista (no depende del orden).
- Cada dispositivo tiene `DEVICE_FIELDS`: `device_id` (`dev-` y 16 hexadecimales, estable para la misma MAC o, sin
  ella, la misma dirección), `addresses`, `mac`, `evidence`, `assessment`, `first_seen`, `last_seen`.

`Inventory(directory, clock=time.time)`: estado duradero (escritura atómica, se relee en cada operación); estado
corrupto → `state_invalid` sin sobrescribirlo.
- `merge(result) -> [dispositivos]` (todo el inventario, en orden estable): valida campos exactos, formato de
  `device_id`, direcciones dentro del `cidr` privado y evidencias sin secretos; si no, `invalid_inventory` sin guardar
  nada. Recalcula siempre la confianza (ignora la recibida), une evidencias sin repetirlas y conserva `first_seen`.
  La misma MAC conserva la identidad aunque cambie de dirección (`addresses` es la última observada); dos MAC
  distintas nunca se fusionan aunque compartan dirección.
- `devices() -> [dispositivo]`, `device(device_id)` y `remove(device_id)` (`unknown_device`).
- `export() -> dict` JSON (`EXPORT_FIELDS`: `schema_version` `"0.1.0"`, `generated_at`, `devices`), determinista.

Herramienta declarativa
- `tool_manifest() -> dict`: copia nueva del descriptor `TOOL_ID`, igual a `EXPECTED_MANIFEST` salvo `description`;
  cumple `contracts/v0.1.0/tool_manifest.schema.json` y `allows_arbitrary_shell` es `False`.
- `register_tool(registry) -> dict`: lo registra en un `CapabilityRegistry` de `hefesto.core`.

Solo `ContractDefinitionTests` pasa antes de TASK-8002; las demás fallan porque falta `hefesto.devices`.
"""

from __future__ import annotations

import ast
import copy
import importlib
import inspect
import ipaddress
import itertools
import json
import re
import socket
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from hefesto import connect, guard
from hefesto.core import CapabilityRegistry, InMemoryCapabilityRegistry, ManifestError, validate_manifest
from hefesto.util import HefestoError
from tests.test_core_portable import SCHEMA_FILE, _matches

START = 1_800_000_000.0
LOCAL = "192.168.50.0/24"
LOCAL6 = "fd00:50::/64"
LOCAL_NETWORKS = [LOCAL, LOCAL6]
PRINTER, PLUG, TV = "192.168.50.20", "192.168.50.30", "192.168.50.40"
OUTSIDE = "192.168.99.7"
# Rango de documentación (RFC 7042) y variantes local y de grupo.
MAC_A, MAC_B = "00:00:5e:00:53:20", "00:00:5e:00:53:30"
MAC_LOCAL, MAC_GROUP = "02:00:5e:00:53:01", "01:00:5e:00:53:01"
VENDOR = "Example Documentation Vendor"
MODEL = "Example LaserWriter 9"
OUI_TEXT = "\n".join((
    "OUI/MA-L                                                    Organization",
    "company_id                                                  Organization",
    "",
    f"00-00-5E   (hex)\t\t{VENDOR}",
    f"00005E     (base 16)\t\t{VENDOR}",
    "\t\t\t\tCalle Inventada 1",
    "",
    "AC-DE-48   (hex)\t\tExample Private Vendor",
    "ZZ-ZZ-ZZ   (hex)\t\tEntrada inválida",
))
# datos que jamás deben guardarse ni exportarse
PRIVATE_MARKERS = (
    "Persona Ejemplo", "persona-portatil", "despacho privado", "adminurl", "description.xml", "9f1c2d3e",
    "clave-wifi-ficticia",
)

METHODS = ("mdns", "ssdp", "announced_service", "neighbor_table")
FORBIDDEN_MODES = ("port_scan", "aggressive", "stealth", "brute_force", "auth_bypass", "arp_spoof")
ALLOWED_NETWORKS = (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10",
)
EVIDENCE_SOURCES = {
    "ip_address": "network", "mac_address": "network", "oui_vendor": "oui", "mdns_service": "mdns",
    "mdns_model": "mdns", "mdns_vendor": "mdns", "ssdp_device_type": "ssdp", "ssdp_server": "ssdp",
    "announced_service": "announced", "announced_model": "announced",
}
EVIDENCE_WEIGHTS = {
    "ip_address": 0, "mac_address": 5, "oui_vendor": 15, "mdns_service": 25, "mdns_model": 35, "mdns_vendor": 10,
    "ssdp_device_type": 25, "ssdp_server": 10, "announced_service": 15, "announced_model": 25,
}
REASONS = (
    "invalid_authorization", "approval_required", "invalid_network", "public_network", "network_too_broad",
    "network_not_local", "forbidden_mode", "unknown_method", "authorization_expired", "out_of_scope",
    "invalid_record", "invalid_registry", "transport_failed", "invalid_inventory", "unknown_device", "state_invalid",
)
AUTHORIZATION_SPEC_FIELDS = ("cidr", "ownership", "approved_by", "ttl_seconds", "methods")
AUTHORIZATION_FIELDS = (
    "authorization_id", "cidr", "ownership", "approved_by", "methods", "granted_at", "expires_at",
)
MDNS_FIELDS = ("service_type", "instance", "host", "addresses", "port", "txt")
SSDP_FIELDS = ("address", "payload")
ANNOUNCED_FIELDS = ("address", "service", "port", "model")
NEIGHBOR_FIELDS = ("address", "mac")
OBSERVATION_FIELDS = ("method", "addresses", "mac", "evidence")
EVIDENCE_FIELDS = ("kind", "source", "value")
ASSESSMENT_FIELDS = ("level", "score", "sources", "vendor", "model", "conflicts", "certain")
DEVICE_FIELDS = ("device_id", "addresses", "mac", "evidence", "assessment", "first_seen", "last_seen")
DISCOVERY_FIELDS = ("authorization_id", "cidr", "observed_at", "devices", "rejected")
EXPORT_FIELDS = ("schema_version", "generated_at", "devices")
TOOL_ID = "devices.discovery"
CONSTANTS: dict[str, Any] = {
    "METHODS": METHODS,
    "FORBIDDEN_MODES": FORBIDDEN_MODES,
    "OWNERSHIP": ("owned", "authorized"),
    "ALLOWED_NETWORKS": ALLOWED_NETWORKS,
    "MIN_PREFIX": {4: 16, 6: 64},
    "MAX_TTL": 86_400,
    "EVIDENCE_SOURCES": EVIDENCE_SOURCES,
    "EVIDENCE_WEIGHTS": EVIDENCE_WEIGHTS,
    "MODEL_KINDS": ("mdns_model", "announced_model"),
    "IDENTITY_SOURCES": ("mdns", "ssdp", "announced"),
    "LEVELS": ("low", "medium", "high"),
    "MEDIUM_THRESHOLD": 40,
    "HIGH_THRESHOLD": 70,
    "MIN_IDENTITY_SOURCES": 2,
    "MAX_SCORE": 95,
    "CERTAINTY_POSSIBLE": False,
    "TXT_ALLOWLIST": {"mdns_model": ("model", "md", "ty"), "mdns_vendor": ("manufacturer", "usb_mfg")},
    "MAX_VALUE_LENGTH": 128,
    "MAX_RECORD_BYTES": 4096,
    "REASONS": REASONS,
    "TOOL_ID": TOOL_ID,
    "AUTHORIZATION_SPEC_FIELDS": AUTHORIZATION_SPEC_FIELDS,
    "AUTHORIZATION_FIELDS": AUTHORIZATION_FIELDS,
    "MDNS_FIELDS": MDNS_FIELDS,
    "SSDP_FIELDS": SSDP_FIELDS,
    "ANNOUNCED_FIELDS": ANNOUNCED_FIELDS,
    "NEIGHBOR_FIELDS": NEIGHBOR_FIELDS,
    "OBSERVATION_FIELDS": OBSERVATION_FIELDS,
    "EVIDENCE_FIELDS": EVIDENCE_FIELDS,
    "ASSESSMENT_FIELDS": ASSESSMENT_FIELDS,
    "DEVICE_FIELDS": DEVICE_FIELDS,
    "DISCOVERY_FIELDS": DISCOVERY_FIELDS,
    "EXPORT_FIELDS": EXPORT_FIELDS,
}
FUNCTIONS: dict[str, tuple[str, ...]] = {
    "authorize_network": ("spec", "local_networks", "clock"),
    "check_scope": ("authorization", "address", "method", "clock"),
    "parse_mdns": ("record",),
    "parse_ssdp": ("record",),
    "parse_announced_service": ("record",),
    "parse_neighbor": ("record",),
    "parse_oui": ("text",),
    "lookup_vendor": ("mac", "registry"),
    "assess": ("evidence",),
    "discover": ("authorization", "transport", "oui", "clock"),
    "tool_manifest": (),
    "register_tool": ("registry",),
}
# clase -> método -> parámetros (sin `self`)
API: dict[str, dict[str, tuple[str, ...]]] = {
    "DiscoveryTransport": {"query": ("method", "cidr")},
    "Inventory": {
        "__init__": ("directory", "clock"),
        "merge": ("result",),
        "devices": (),
        "device": ("device_id",),
        "remove": ("device_id",),
        "export": (),
    },
}

EXPECTED_MANIFEST: dict[str, Any] = {
    "schema_version": "0.1.0",
    "id": TOOL_ID,
    "version": "0.1.0",
    "description": "Descubre dispositivos anunciados en una red local autorizada y actualiza su inventario.",
    "spdx_license": "MIT",
    "platforms": ["windows", "linux"],
    "dependencies": [],
    "inputs": [
        {"name": "authorization", "type": "object", "required": True, "description": "Autorización de red vigente."},
    ],
    "outputs": [
        {"name": "inventory", "type": "object", "required": True, "description": "Inventario con evidencias."},
    ],
    "network_requirements": {"mode": "local", "hosts": []},
    "hardware_requirements": {"min_ram_mb": 64, "min_disk_mb": 1, "gpu": "none", "devices": []},
    "effects": ["network_egress", "filesystem_write"],
    "permissions": [
        {"scope": "network.connect", "target": "lan.authorized"},
        {"scope": "filesystem.write", "target": "workspace"},
    ],
    "resource_limits": {"timeout_seconds": 60, "max_memory_mb": 128, "max_output_bytes": 1048576, "max_processes": 1},
    "risk_level": "medium",
    "cancellation": {"mode": "cooperative", "grace_seconds": 5},
    "verification": {"method": "contract_test", "reference": "tests/test_device_discovery.py"},
    "allows_arbitrary_shell": False,
}

# requisito del encargo -> pruebas que lo fijan
REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "explicit_authorization": (
        "AuthorizationContractTests.test_public_and_foreign_networks_are_rejected",
        "AuthorizationContractTests.test_aggressive_and_evasive_modes_are_rejected",
        "AuthorizationContractTests.test_human_approval_is_mandatory",
        "DiscoveryContractTests.test_invalid_authorization_never_touches_the_transport",
        "DiscoveryContractTests.test_out_of_scope_devices_leave_no_trace",
    ),
    "offline_parsers": (
        "ParserContractTests.test_mdns_record",
        "ParserContractTests.test_ssdp_response_and_notify",
        "ParserContractTests.test_public_oui_registry",
        "DiscoveryContractTests.test_discovery_uses_no_real_network",
    ),
    "graded_confidence": (
        "ConfidenceContractTests.test_addresses_alone_are_never_conclusive",
        "ConfidenceContractTests.test_high_needs_independent_sources",
        "ConfidenceContractTests.test_every_combination_respects_the_rules",
        "ConfidenceContractTests.test_conflicting_models_lower_confidence",
    ),
    "safe_inventory_export": (
        "InventoryContractTests.test_inventory_survives_restart",
        "InventoryContractTests.test_export_is_structured_and_deterministic",
        "InventoryContractTests.test_private_data_is_never_stored_or_exported",
        "InventoryContractTests.test_corrupt_state_is_not_overwritten",
    ),
    "declarative_tool": (
        "ManifestContractTests.test_manifest_matches_the_contract",
        "ManifestContractTests.test_registers_in_the_capability_registry",
    ),
}


def _spec(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "cidr": LOCAL, "ownership": "owned", "approved_by": "propietaria", "ttl_seconds": 600,
        "methods": list(METHODS),
    }
    data.update(changes)
    return data


def _mdns(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "service_type": "_ipp._tcp.local.",
        "instance": "Impresora de Persona Ejemplo._ipp._tcp.local.",
        "host": "persona-portatil.local.",
        "addresses": [PRINTER],
        "port": 631,
        "txt": {
            "ty": MODEL, "usb_MFG": "Example Devices", "note": "despacho privado",
            "adminurl": f"http://{PRINTER}/admin", "psk": "clave-wifi-ficticia",
        },
    }
    data.update(changes)
    return data


def _ssdp(address: str = PRINTER, start: str = "HTTP/1.1 200 OK",
          headers: dict[str, str] | None = None) -> dict[str, Any]:
    if headers is None:
        headers = {
            "CACHE-CONTROL": "max-age=1800",
            "LOCATION": f"http://{address}:8080/description.xml",
            "SERVER": "ExampleOS/1.0 UPnP/1.1 ExamplePrint/9",
            "ST": "urn:schemas-upnp-org:device:Printer:1",
            "USN": "uuid:9f1c2d3e-0000-4000-8000-000000000001::urn:schemas-upnp-org:device:Printer:1",
        }
    lines = [start, *(f"{name}: {value}" for name, value in headers.items()), "", ""]
    return {"address": address, "payload": "\r\n".join(lines)}


def _announced(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"address": TV, "service": "media.renderer", "port": 8009, "model": "Example TV 4"}
    data.update(changes)
    return data


def _neighbor(address: str = PRINTER, mac: str = MAC_A) -> dict[str, Any]:
    return {"address": address, "mac": mac}


def _records() -> dict[str, list[Any]]:
    return {
        "mdns": [_mdns()],
        "ssdp": [_ssdp()],
        "announced_service": [_announced()],
        "neighbor_table": [_neighbor(), _neighbor(PLUG, MAC_B)],
    }


def _evidence(kind: str, value: str = "valor") -> dict[str, str]:
    return {"kind": kind, "source": EVIDENCE_SOURCES[kind], "value": value}


class _Transport:
    """Transporte offline: entrega fixtures y anota cada consulta."""

    def __init__(self, records: dict[str, list[Any]] | None = None, failing: tuple[str, ...] = ()) -> None:
        self.records = _records() if records is None else records
        self.failing = failing
        self.calls: list[tuple[str, str]] = []

    def query(self, method: str, cidr: str) -> list[Any]:
        self.calls.append((method, cidr))
        if method in self.failing:
            raise OSError(f"fallo simulado en {OUTSIDE}")
        return copy.deepcopy(self.records.get(method, []))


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

    def test_docstring_documents_the_whole_api(self) -> None:
        names = [*CONSTANTS, *FUNCTIONS, *API, *REASONS, "DiscoveryError"]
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

    def test_every_requirement_has_tests(self) -> None:
        self.assertEqual(set(REQUIREMENTS), {
            "explicit_authorization", "offline_parsers", "graded_confidence", "safe_inventory_export",
            "declarative_tool",
        })
        for key, references in REQUIREMENTS.items():
            self.assertTrue(references, key)
            for reference in references:
                class_name, method = reference.split(".")
                with self.subTest(requirement=key, test=reference):
                    self.assertTrue(method.startswith("test_"))
                    self.assertTrue(issubclass(globals()[class_name], unittest.TestCase))
                    self.assertTrue(callable(getattr(globals()[class_name], method, None)))

    def test_addresses_alone_cannot_reach_confidence(self) -> None:
        self.assertEqual(set(EVIDENCE_WEIGHTS), set(EVIDENCE_SOURCES))
        identity = CONSTANTS["IDENTITY_SOURCES"]
        passive = sum(weight for kind, weight in EVIDENCE_WEIGHTS.items() if EVIDENCE_SOURCES[kind] not in identity)
        self.assertLess(passive, CONSTANTS["MEDIUM_THRESHOLD"])
        self.assertNotIn("network", identity)
        self.assertNotIn("oui", identity)
        self.assertGreaterEqual(CONSTANTS["MIN_IDENTITY_SOURCES"], 2)
        self.assertLess(CONSTANTS["MAX_SCORE"], 100)
        self.assertIs(CONSTANTS["CERTAINTY_POSSIBLE"], False)
        for kind in CONSTANTS["MODEL_KINDS"]:
            self.assertIn(EVIDENCE_SOURCES[kind], identity)

    def test_scope_is_private_and_never_aggressive(self) -> None:
        self.assertFalse(set(METHODS) & set(FORBIDDEN_MODES))
        for text in ALLOWED_NETWORKS:
            network = ipaddress.ip_network(text)
            with self.subTest(network=text):
                self.assertIn(network, connect.NETWORKS)
                self.assertFalse(network.is_global)
        for text in LOCAL_NETWORKS:
            network = ipaddress.ip_network(text)
            self.assertGreaterEqual(network.prefixlen, CONSTANTS["MIN_PREFIX"][network.version])

    def test_fixtures_follow_the_contract_and_are_synthetic(self) -> None:
        self.assertEqual(set(_spec()), set(AUTHORIZATION_SPEC_FIELDS))
        self.assertEqual(set(_mdns()), set(MDNS_FIELDS))
        self.assertEqual(set(_ssdp()), set(SSDP_FIELDS))
        self.assertEqual(set(_announced()), set(ANNOUNCED_FIELDS))
        self.assertEqual(set(_neighbor()), set(NEIGHBOR_FIELDS))
        self.assertEqual(set(_records()), set(METHODS))
        for mac in (MAC_A, MAC_B):
            self.assertTrue(mac.startswith("00:00:5e:00:53:"))
        for address in (PRINTER, PLUG, TV):
            self.assertIn(ipaddress.ip_address(address), ipaddress.ip_network(LOCAL))
        self.assertNotIn(ipaddress.ip_address(OUTSIDE), ipaddress.ip_network(LOCAL))
        self.assertEqual(guard.find_secrets(Path(__file__).read_text(encoding="utf-8")), [])

    def test_expected_manifest_is_valid_for_the_core(self) -> None:
        schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
        self.assertTrue(_matches(EXPECTED_MANIFEST, schema, schema))
        self.assertEqual(validate_manifest(EXPECTED_MANIFEST), EXPECTED_MANIFEST)
        self.assertIs(EXPECTED_MANIFEST["allows_arbitrary_shell"], False)
        self.assertNotIn("process_spawn", EXPECTED_MANIFEST["effects"])

    def test_implementation_is_imported_only_inside_tests(self) -> None:
        for item in self.tree.body:
            if isinstance(item, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in item.names] + [getattr(item, "module", None) or ""]
                self.assertFalse([name for name in names if "devices" in name])


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.module = importlib.import_module("hefesto.devices.discovery")
        self.now = START

    def clock(self) -> float:
        return self.now

    def authorization(self, **changes: Any) -> dict[str, Any]:
        return self.module.authorize_network(_spec(**changes), LOCAL_NETWORKS, clock=self.clock)

    def run_discovery(self, records: dict[str, list[Any]] | None = None, **changes: Any) -> dict[str, Any]:
        return self.module.discover(
            self.authorization(**changes), _Transport(records), oui=self.module.parse_oui(OUI_TEXT), clock=self.clock,
        )

    def assert_rejected(self, reasons: str | tuple[str, ...], function: Callable[..., Any], *args: Any,
                        **kwargs: Any) -> Any:
        with self.assertRaises(self.module.DiscoveryError) as caught:
            function(*args, **kwargs)
        self.assertIn(caught.exception.reason, (reasons,) if isinstance(reasons, str) else reasons)
        return caught.exception

    def by_address(self, devices: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        return {address: device for device in devices for address in device["addresses"]}

    def kinds(self, item: dict[str, Any]) -> set[str]:
        return {evidence["kind"] for evidence in item["evidence"]}

    def values(self, item: dict[str, Any], kind: str) -> list[str]:
        return [evidence["value"] for evidence in item["evidence"] if evidence["kind"] == kind]


class SurfaceContractTests(_Case):
    def test_constants_and_signatures(self) -> None:
        self.assertTrue(issubclass(self.module.DiscoveryError, HefestoError))
        for name, value in CONSTANTS.items():
            with self.subTest(constant=name):
                self.assertEqual(getattr(self.module, name), value)
        for name, parameters in FUNCTIONS.items():
            with self.subTest(function=name):
                self.assertEqual(tuple(inspect.signature(getattr(self.module, name)).parameters), parameters)
        for class_name, methods in API.items():
            for method, parameters in methods.items():
                with self.subTest(member=f"{class_name}.{method}"):
                    function = getattr(getattr(self.module, class_name), method)
                    self.assertEqual(tuple(inspect.signature(function).parameters)[1:], parameters)

    def test_transport_is_structural(self) -> None:
        protocol = self.module.DiscoveryTransport
        self.assertTrue(callable(protocol.query))
        self.assertIsInstance(_Transport(), protocol)
        self.assertNotIsInstance(object(), protocol)

    def test_module_cannot_scan_or_execute(self) -> None:
        tree = ast.parse(Path(self.module.__file__).read_text(encoding="utf-8"))
        imported: set[str] = set()
        for item in ast.walk(tree):
            if isinstance(item, ast.Import):
                imported.update(part for alias in item.names for part in alias.name.split("."))
            elif isinstance(item, ast.ImportFrom):
                imported.update((item.module or "").split("."))
                imported.update(alias.name for alias in item.names)
            elif isinstance(item, ast.Name):
                self.assertNotIn(item.id, {"__import__", "eval", "exec"})
        forbidden = {
            "socket", "subprocess", "urllib", "http", "ftplib", "telnetlib", "asyncio", "ctypes", "scapy", "nmap",
        }
        self.assertFalse(imported & forbidden)


class AuthorizationContractTests(_Case):
    def reject(self, reasons: str | tuple[str, ...], spec: Any, local: list[str] | None = None) -> Any:
        return self.assert_rejected(
            reasons, self.module.authorize_network, spec, LOCAL_NETWORKS if local is None else local, clock=self.clock,
        )

    def test_explicit_grant(self) -> None:
        grant = self.authorization()
        self.assertEqual(set(grant), set(AUTHORIZATION_FIELDS))
        self.assertEqual(grant["cidr"], LOCAL)
        self.assertEqual(grant["methods"], list(METHODS))
        self.assertEqual((grant["granted_at"], grant["expires_at"]), (START, START + 600))
        self.assertEqual(grant["approved_by"], "propietaria")
        self.assertEqual(json.loads(json.dumps(grant)), grant)
        self.assertEqual(self.authorization(cidr=LOCAL6)["cidr"], LOCAL6)
        self.assertEqual(self.authorization(cidr="192.168.50.0/28")["cidr"], "192.168.50.0/28")
        self.assertEqual(self.authorization(ownership="authorized")["ownership"], "authorized")

    def test_public_and_foreign_networks_are_rejected(self) -> None:
        for cidr in ("8.8.8.0/24", "203.0.113.0/24", "0.0.0.0/0", "::/0", "2001:4860::/64", "100.64.0.0/24"):
            with self.subTest(cidr=cidr):
                self.reject("public_network", _spec(cidr=cidr), [cidr])
        for cidr in ("192.168.99.0/24", "10.1.2.0/24", "192.168.0.0/16", "fd00:99::/64"):
            with self.subTest(cidr=cidr):
                self.reject("network_not_local", _spec(cidr=cidr))
        self.reject("network_not_local", _spec(), [])

    def test_scope_must_be_a_bounded_network(self) -> None:
        for cidr in ("10.0.0.0/8", "172.16.0.0/12", "fd00::/48"):
            with self.subTest(cidr=cidr):
                self.reject("network_too_broad", _spec(cidr=cidr), [cidr])
        for cidr in (PRINTER + "/24", "red-secreta-xyz", "", None, 7, ["192.168.50.0/24"]):
            with self.subTest(cidr=cidr):
                error = self.reject("invalid_network", _spec(cidr=cidr))
                self.assertNotIn("red-secreta-xyz", str(error))

    def test_aggressive_and_evasive_modes_are_rejected(self) -> None:
        for mode in FORBIDDEN_MODES:
            with self.subTest(mode=mode):
                self.reject("forbidden_mode", _spec(methods=["mdns", mode]))
        self.reject("unknown_method", _spec(methods=["snmp_walk"]))
        for methods in ([], ["mdns", "mdns"], "mdns", None):
            with self.subTest(methods=methods):
                self.reject("invalid_authorization", _spec(methods=methods))
        for extra in ("ports", "port_range", "credentials", "intensity"):
            with self.subTest(extra=extra):
                self.reject("invalid_authorization", _spec(**{extra: "1-65535"}))

    def test_human_approval_is_mandatory(self) -> None:
        for approved_by in ("", "   ", None, True):
            with self.subTest(approved_by=approved_by):
                self.reject("approval_required", _spec(approved_by=approved_by))
        for ownership in ("third_party", "unknown", "", None):
            with self.subTest(ownership=ownership):
                self.reject("approval_required", _spec(ownership=ownership))
        for ttl in (0, -1, True, 1.5, "600", CONSTANTS["MAX_TTL"] + 1):
            with self.subTest(ttl=ttl):
                self.reject("invalid_authorization", _spec(ttl_seconds=ttl))
        missing = _spec()
        del missing["ttl_seconds"]
        self.reject("invalid_authorization", missing)
        self.reject("invalid_authorization", None)

    def test_check_scope(self) -> None:
        grant = self.authorization(methods=["mdns"])
        check = self.module.check_scope
        self.assertEqual(check(grant, PRINTER, "mdns", clock=self.clock), PRINTER)
        for address in (OUTSIDE, "8.8.8.8", "impresora.local", "", None):
            with self.subTest(address=address):
                self.assert_rejected("out_of_scope", check, grant, address, "mdns", clock=self.clock)
        self.assert_rejected("out_of_scope", check, grant, PRINTER, "ssdp", clock=self.clock)
        self.assert_rejected("forbidden_mode", check, grant, PRINTER, "port_scan", clock=self.clock)
        self.assert_rejected("unknown_method", check, grant, PRINTER, "snmp_walk", clock=self.clock)
        self.now = grant["expires_at"]
        self.assertEqual(check(grant, PRINTER, "mdns", clock=self.clock), PRINTER)
        self.now += 1
        self.assert_rejected("authorization_expired", check, grant, PRINTER, "mdns", clock=self.clock)

    def test_altered_authorization_is_detected(self) -> None:
        grant = self.authorization(methods=["mdns"])
        changes = {
            "cidr": "192.168.99.0/24", "methods": ["mdns", "ssdp"], "expires_at": grant["expires_at"] + 10_000,
            "approved_by": "otra persona",
        }
        for key, value in changes.items():
            with self.subTest(field=key):
                self.assert_rejected(
                    "invalid_authorization", self.module.check_scope, {**grant, key: value}, PRINTER, "mdns",
                    clock=self.clock,
                )


class ParserContractTests(_Case):
    def assert_observation(self, observation: dict[str, Any], method: str, addresses: list[str]) -> None:
        self.assertEqual(set(observation), set(OBSERVATION_FIELDS))
        self.assertEqual(observation["method"], method)
        self.assertEqual(observation["addresses"], addresses)
        self.assertEqual(sorted(self.values(observation, "ip_address")), sorted(addresses))
        for item in observation["evidence"]:
            self.assertEqual(set(item), set(EVIDENCE_FIELDS))
            self.assertEqual(item["source"], EVIDENCE_SOURCES[item["kind"]])

    def test_mdns_record(self) -> None:
        record = _mdns()
        observation = self.module.parse_mdns(record)
        self.assertEqual(record, _mdns())
        self.assert_observation(observation, "mdns", [PRINTER])
        self.assertIsNone(observation["mac"])
        self.assertEqual(self.kinds(observation), {"ip_address", "mdns_service", "mdns_model", "mdns_vendor"})
        self.assertEqual(self.values(observation, "mdns_service"), ["_ipp._tcp.local."])
        self.assertEqual(self.values(observation, "mdns_model"), [MODEL])
        self.assertEqual(self.values(observation, "mdns_vendor"), ["Example Devices"])
        text = json.dumps(observation, ensure_ascii=False)
        for marker in PRIVATE_MARKERS:
            self.assertNotIn(marker, text)
        bare = self.module.parse_mdns(_mdns(txt={}, service_type="_sleep-proxy._udp.local."))
        self.assertEqual(self.kinds(bare), {"ip_address", "mdns_service"})

    def test_ssdp_response_and_notify(self) -> None:
        observation = self.module.parse_ssdp(_ssdp())
        self.assert_observation(observation, "ssdp", [PRINTER])
        self.assertEqual(self.kinds(observation), {"ip_address", "ssdp_device_type", "ssdp_server"})
        self.assertEqual(self.values(observation, "ssdp_device_type"), ["urn:schemas-upnp-org:device:Printer:1"])
        text = json.dumps(observation)
        for marker in ("description.xml", "9f1c2d3e", "8080"):
            self.assertNotIn(marker, text)
        notify = _ssdp(TV, "NOTIFY * HTTP/1.1", {"nt": "urn:schemas-upnp-org:device:MediaRenderer:1"})
        self.assertEqual(
            self.values(self.module.parse_ssdp(notify), "ssdp_device_type"),
            ["urn:schemas-upnp-org:device:MediaRenderer:1"],
        )
        anonymous = _ssdp(TV, headers={"ST": "uuid:9f1c2d3e-0000-4000-8000-000000000002"})
        self.assertEqual(self.kinds(self.module.parse_ssdp(anonymous)), {"ip_address"})

    def test_announced_service_and_neighbor(self) -> None:
        observation = self.module.parse_announced_service(_announced())
        self.assert_observation(observation, "announced_service", [TV])
        self.assertEqual(self.values(observation, "announced_service"), ["media.renderer"])
        self.assertEqual(self.values(observation, "announced_model"), ["Example TV 4"])
        without = self.module.parse_announced_service(_announced(model=None))
        self.assertEqual(self.kinds(without), {"ip_address", "announced_service"})
        neighbor = self.module.parse_neighbor(_neighbor(mac="00-00-5E-00-53-20"))
        self.assert_observation(neighbor, "neighbor_table", [PRINTER])
        self.assertEqual(neighbor["mac"], MAC_A)
        self.assertEqual(self.kinds(neighbor), {"ip_address", "mac_address"})

    def test_malformed_records_are_rejected(self) -> None:
        cases: list[tuple[str, Any]] = [
            ("parse_mdns", None),
            ("parse_mdns", {**_mdns(), "password": "x"}),
            ("parse_mdns", _mdns(addresses=[])),
            ("parse_mdns", _mdns(addresses=["impresora.local"])),
            ("parse_mdns", _mdns(service_type="_ipp._tcp.example.com.")),
            ("parse_mdns", _mdns(port=0)),
            ("parse_mdns", _mdns(port=True)),
            ("parse_mdns", _mdns(txt={"ty": 7})),
            ("parse_ssdp", "HTTP/1.1 200 OK"),
            ("parse_ssdp", _ssdp(start="M-SEARCH * HTTP/1.1")),
            ("parse_ssdp", _ssdp(start="basura")),
            ("parse_ssdp", _ssdp(headers={"SERVER": "sin tipo"})),
            ("parse_ssdp", _ssdp(headers={"ST": "a" * CONSTANTS["MAX_RECORD_BYTES"]})),
            ("parse_ssdp", {"address": PRINTER, "payload": b"HTTP/1.1 200 OK"}),
            ("parse_announced_service", _announced(service="rm -rf /")),
            ("parse_announced_service", _announced(address="tv.local")),
            ("parse_announced_service", _announced(model=4)),
            ("parse_neighbor", _neighbor(mac="no-es-una-mac")),
            ("parse_neighbor", _neighbor(mac="00:00:5e:00:53")),
            ("parse_neighbor", {"address": PRINTER}),
        ]
        for name, record in cases:
            with self.subTest(parser=name, record=str(record)[:80]):
                self.assert_rejected("invalid_record", getattr(self.module, name), record)

    def test_hostile_values_are_sanitized(self) -> None:
        noisy = self.module.parse_mdns(_mdns(txt={"ty": "Modelo\x1b[31m\r\n\x00 Rojo" + "x" * 500}))
        (value,) = self.values(noisy, "mdns_model")
        self.assertLessEqual(len(value), CONSTANTS["MAX_VALUE_LENGTH"])
        self.assertIsNone(re.search(r"[\x00-\x1f\x7f]", value))
        secret = "ghp_" + "a" * 36
        leaked = self.module.parse_mdns(_mdns(txt={"ty": secret}))
        self.assertNotIn("mdns_model", self.kinds(leaked))
        self.assertNotIn(secret, json.dumps(leaked))

    def test_public_oui_registry(self) -> None:
        registry = self.module.parse_oui(OUI_TEXT)
        self.assertEqual(registry, {"00005e": VENDOR, "acde48": "Example Private Vendor"})
        lookup = self.module.lookup_vendor
        self.assertEqual(lookup(MAC_A, registry), VENDOR)
        self.assertEqual(lookup("AC-DE-48-00-00-01", registry), "Example Private Vendor")
        self.assertIsNone(lookup("00:00:00:00:00:01", registry))
        for mac in (MAC_LOCAL, MAC_GROUP):
            with self.subTest(mac=mac):
                prefix = mac.replace(":", "")[:6]
                self.assertIsNone(lookup(mac, {**registry, prefix: "Nunca atribuible"}))
        self.assert_rejected("invalid_record", lookup, "nada", registry)
        for text in ("", "sin entradas válidas", None):
            with self.subTest(text=text):
                self.assert_rejected("invalid_registry", self.module.parse_oui, text)


class ConfidenceContractTests(_Case):
    def assess(self, *kinds: str) -> dict[str, Any]:
        return self.module.assess([_evidence(kind) for kind in kinds])

    def test_assessment_is_explicit(self) -> None:
        empty = self.module.assess([])
        self.assertEqual(set(empty), set(ASSESSMENT_FIELDS))
        self.assertEqual(empty, {
            "level": "low", "score": 0, "sources": [], "vendor": None, "model": None, "conflicts": [],
            "certain": False,
        })
        result = self.assess("ssdp_server", "mdns_service", "mac_address")
        self.assertEqual(result["score"], 40)
        self.assertEqual(result["sources"], ["mdns", "network", "ssdp"])

    def test_addresses_alone_are_never_conclusive(self) -> None:
        for kinds, score in (
            (("ip_address",), 0), (("mac_address",), 5), (("ip_address", "mac_address"), 5),
            (("ip_address", "mac_address", "oui_vendor"), 20),
        ):
            with self.subTest(kinds=kinds):
                result = self.assess(*kinds)
                self.assertEqual((result["level"], result["score"]), ("low", score))
                self.assertIsNone(result["model"])
                self.assertIs(result["certain"], False)
        many = [_evidence("mac_address", f"00:00:5e:00:53:{index:02x}") for index in range(40)]
        self.assertEqual(self.module.assess(many)["score"], 5)

    def test_one_source_never_reaches_high(self) -> None:
        result = self.assess(
            "ip_address", "mac_address", "oui_vendor", "mdns_service", "mdns_model", "mdns_vendor",
        )
        self.assertEqual((result["level"], result["score"]), ("medium", 90))
        self.assertEqual(self.assess("mdns_service")["level"], "low")

    def test_high_needs_independent_sources(self) -> None:
        result = self.assess("mdns_service", "mdns_model", "ssdp_device_type")
        self.assertEqual((result["level"], result["score"]), ("high", 85))
        self.assertIs(result["certain"], False)
        self.assertEqual(self.assess("mdns_service", "ssdp_server")["level"], "low")
        self.assertEqual(self.assess("mdns_service", "announced_service")["level"], "medium")
        everything = self.assess(*EVIDENCE_WEIGHTS)
        self.assertEqual((everything["level"], everything["score"]), ("high", CONSTANTS["MAX_SCORE"]))
        self.assertIs(everything["certain"], False)

    def test_every_combination_respects_the_rules(self) -> None:
        identity = set(CONSTANTS["IDENTITY_SOURCES"])
        for size in range(len(EVIDENCE_WEIGHTS) + 1):
            for kinds in itertools.combinations(EVIDENCE_WEIGHTS, size):
                result = self.assess(*kinds)
                score = min(CONSTANTS["MAX_SCORE"], sum(EVIDENCE_WEIGHTS[kind] for kind in kinds))
                sources = {EVIDENCE_SOURCES[kind] for kind in kinds} & identity
                if score >= CONSTANTS["HIGH_THRESHOLD"] and len(sources) >= CONSTANTS["MIN_IDENTITY_SOURCES"]:
                    level = "high"
                elif score >= CONSTANTS["MEDIUM_THRESHOLD"] and sources:
                    level = "medium"
                else:
                    level = "low"
                self.assertEqual((result["level"], result["score"]), (level, score), kinds)
                self.assertIs(result["certain"], False)
                if not set(kinds) & set(CONSTANTS["MODEL_KINDS"]):
                    self.assertIsNone(result["model"])

    def test_conflicting_models_lower_confidence(self) -> None:
        base = [_evidence("mdns_service"), _evidence("ssdp_device_type")]
        agreed = self.module.assess(
            base + [_evidence("mdns_model", "Example TV 4"), _evidence("announced_model", "EXAMPLE TV 4")],
        )
        self.assertEqual((agreed["level"], agreed["conflicts"]), ("high", []))
        self.assertEqual((agreed["model"] or "").casefold(), "example tv 4")
        for second in ("announced_model", "mdns_model"):
            with self.subTest(second=second):
                clash = self.module.assess(
                    base + [_evidence("mdns_model", "Example TV 4"), _evidence(second, "Example Printer 1")],
                )
                self.assertEqual((clash["level"], clash["model"], clash["conflicts"]), ("low", None, ["model"]))

    def test_vendor_preference(self) -> None:
        oui = _evidence("oui_vendor", "Fabricante del chip")
        self.assertEqual(self.module.assess([oui])["vendor"], "Fabricante del chip")
        announced = _evidence("mdns_vendor", "Marca anunciada")
        for evidence in ([oui, announced], [announced, oui]):
            result = self.module.assess(evidence)
            self.assertEqual((result["vendor"], result["conflicts"]), ("Marca anunciada", []))

    def test_forged_evidence_is_rejected(self) -> None:
        good = _evidence("mac_address")
        for evidence in (
            None, "mac_address", [None], [{**good, "kind": "certeza"}], [{**good, "source": "mdns"}],
            [{**good, "weight": 100}], [{**good, "value": 1}], [{"kind": "mac_address"}],
        ):
            with self.subTest(evidence=evidence):
                self.assert_rejected("invalid_record", self.module.assess, evidence)


class DiscoveryContractTests(_Case):
    def test_correlates_evidence_per_device(self) -> None:
        result = self.run_discovery()
        self.assertEqual(set(result), set(DISCOVERY_FIELDS))
        self.assertEqual((result["cidr"], result["observed_at"], result["rejected"]), (LOCAL, START, []))
        devices = self.by_address(result["devices"])
        self.assertEqual(set(devices), {PRINTER, PLUG, TV})
        self.assertEqual(len(result["devices"]), 3)
        for device in result["devices"]:
            self.assertEqual(set(device), set(DEVICE_FIELDS))
            self.assertRegex(device["device_id"], r"^dev-[0-9a-f]{16}$")
            self.assertEqual(device["assessment"], self.module.assess(device["evidence"]))
            self.assertEqual((device["first_seen"], device["last_seen"]), (START, START))
        printer = devices[PRINTER]
        self.assertEqual(printer["mac"], MAC_A)
        self.assertEqual(self.values(printer, "oui_vendor"), [VENDOR])
        self.assertEqual(
            (printer["assessment"]["level"], printer["assessment"]["model"], printer["assessment"]["score"]),
            ("high", MODEL, CONSTANTS["MAX_SCORE"]),
        )
        plug = devices[PLUG]["assessment"]
        self.assertEqual((plug["level"], plug["model"], plug["vendor"]), ("low", None, VENDOR))
        television = devices[TV]
        self.assertIsNone(television["mac"])
        self.assertEqual(television["assessment"]["level"], "medium")

    def test_queries_only_granted_methods(self) -> None:
        transport = _Transport()
        result = self.module.discover(self.authorization(methods=["mdns"]), transport, clock=self.clock)
        self.assertEqual(transport.calls, [("mdns", LOCAL)])
        self.assertEqual([device["addresses"] for device in result["devices"]], [[PRINTER]])
        self.assertNotIn("oui_vendor", self.kinds(result["devices"][0]))

    def test_discovery_uses_no_real_network(self) -> None:
        blocked = AssertionError("el descubrimiento no puede abrir la red")
        with mock.patch.object(socket, "socket", side_effect=blocked), \
                mock.patch.object(socket, "create_connection", side_effect=blocked), \
                mock.patch.object(socket, "getaddrinfo", side_effect=blocked):
            self.assertEqual(len(self.run_discovery()["devices"]), 3)

    def test_result_is_deterministic(self) -> None:
        records = _records()
        reordered = {method: list(reversed(items)) for method, items in reversed(list(records.items()))}
        first = self.run_discovery(records)
        second = self.run_discovery(reordered, methods=list(reversed(METHODS)))
        self.assertEqual(first["devices"], second["devices"])

    def test_invalid_authorization_never_touches_the_transport(self) -> None:
        grant = self.authorization()
        cases = (
            ("invalid_authorization", None),
            ("invalid_authorization", {}),
            ("invalid_authorization", {**grant, "cidr": "192.168.99.0/24"}),
            (("invalid_authorization", "public_network"), {**grant, "cidr": "8.8.8.0/24"}),
            (("invalid_authorization", "forbidden_mode"), {**grant, "methods": ["port_scan"]}),
        )
        for reasons, authorization in cases:
            transport = _Transport()
            with self.subTest(authorization=authorization):
                self.assert_rejected(reasons, self.module.discover, authorization, transport, clock=self.clock)
                self.assertEqual(transport.calls, [])
        self.now = grant["expires_at"] + 1
        transport = _Transport()
        self.assert_rejected("authorization_expired", self.module.discover, grant, transport, clock=self.clock)
        self.assertEqual(transport.calls, [])

    def test_out_of_scope_devices_leave_no_trace(self) -> None:
        records = {
            "mdns": [_mdns(addresses=[OUTSIDE, "8.8.8.8"]), _mdns(addresses=[OUTSIDE, PRINTER])],
            "neighbor_table": [_neighbor(OUTSIDE, MAC_B)],
        }
        result = self.run_discovery(records)
        self.assertEqual([device["addresses"] for device in result["devices"]], [[PRINTER]])
        self.assertEqual(
            sorted(result["rejected"], key=lambda item: item["method"]),
            [{"method": "mdns", "reason": "out_of_scope"}, {"method": "neighbor_table", "reason": "out_of_scope"}],
        )
        text = json.dumps(result)
        for marker in (OUTSIDE, "8.8.8.8", MAC_B):
            self.assertNotIn(marker, text)

    def test_bad_records_and_failures_do_not_abort(self) -> None:
        records = _records()
        records["mdns"] = [{"basura": OUTSIDE}, None, _mdns()]
        transport = _Transport(records, failing=("ssdp",))
        result = self.module.discover(self.authorization(), transport, clock=self.clock)
        self.assertEqual({device["addresses"][0] for device in result["devices"]}, {PRINTER, PLUG, TV})
        self.assertEqual(
            sorted((item["method"], item["reason"]) for item in result["rejected"]),
            [("mdns", "invalid_record"), ("mdns", "invalid_record"), ("ssdp", "transport_failed")],
        )
        self.assertNotIn(OUTSIDE, json.dumps(result))


class InventoryContractTests(_Case):
    def setUp(self) -> None:
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "inventory"

    def inventory(self) -> Any:
        """Cada llamada es una instancia nueva sobre el mismo directorio (equivale a reiniciar)."""
        return self.module.Inventory(self.directory, clock=self.clock)

    def files(self) -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in self.directory.rglob("*") if path.is_file()}

    def test_inventory_survives_restart(self) -> None:
        self.assertEqual(self.inventory().devices(), [])
        result = self.run_discovery()
        merged = self.inventory().merge(result)
        self.assertEqual(self.inventory().devices(), merged)
        self.assertEqual(len(merged), 3)
        first = merged[0]
        self.assertEqual(self.inventory().device(first["device_id"]), first)
        self.inventory().device(first["device_id"])["evidence"].clear()
        self.assertEqual(self.inventory().device(first["device_id"]), first)

    def test_repeated_observation_keeps_history(self) -> None:
        first = self.inventory().merge(self.run_discovery())
        self.now += 120
        second = self.inventory().merge(self.run_discovery())
        self.assertEqual([item["device_id"] for item in first], [item["device_id"] for item in second])
        for before, after in zip(first, second):
            self.assertEqual((after["first_seen"], after["last_seen"]), (START, START + 120))
            self.assertEqual(after["evidence"], before["evidence"])

    def test_identity_follows_the_mac_not_the_address(self) -> None:
        (before,) = self.inventory().merge(self.run_discovery({"neighbor_table": [_neighbor()]}))
        (after,) = self.inventory().merge(self.run_discovery({"neighbor_table": [_neighbor(TV, MAC_A)]}))
        self.assertEqual((after["device_id"], after["addresses"]), (before["device_id"], [TV]))

    def test_reused_address_never_mixes_devices(self) -> None:
        self.inventory().merge(self.run_discovery({"neighbor_table": [_neighbor()], "mdns": [_mdns()]}))
        devices = self.inventory().merge(self.run_discovery({
            "neighbor_table": [_neighbor(PRINTER, MAC_B)], "ssdp": [_ssdp()],
        }))
        self.assertEqual(len(devices), 2)
        by_mac = {device["mac"]: device for device in devices}
        self.assertEqual(set(by_mac), {MAC_A, MAC_B})
        self.assertNotIn("mdns_model", self.kinds(by_mac[MAC_B]))
        self.assertNotIn("ssdp_server", self.kinds(by_mac[MAC_A]))

    def test_confidence_is_recalculated(self) -> None:
        result = self.run_discovery({"neighbor_table": [_neighbor()]})
        result["devices"][0]["assessment"] = {
            "level": "high", "score": 95, "sources": ["mdns", "ssdp"], "vendor": "Falso", "model": "Falso",
            "conflicts": [], "certain": True,
        }
        (device,) = self.inventory().merge(result)
        self.assertEqual(device["assessment"], self.module.assess(device["evidence"]))
        self.assertEqual((device["assessment"]["level"], device["assessment"]["model"]), ("low", None))

    def test_export_is_structured_and_deterministic(self) -> None:
        merged = self.inventory().merge(self.run_discovery())
        self.now += 5
        exported = self.inventory().export()
        self.assertEqual(set(exported), set(EXPORT_FIELDS))
        self.assertEqual((exported["schema_version"], exported["generated_at"]), ("0.1.0", START + 5))
        self.assertEqual(exported["devices"], merged)
        self.assertEqual(json.loads(json.dumps(exported, allow_nan=False)), exported)
        self.assertEqual(self.inventory().export(), exported)

    def test_private_data_is_never_stored_or_exported(self) -> None:
        records = _records()
        records["mdns"].append(_mdns(addresses=[OUTSIDE]))
        self.inventory().merge(self.run_discovery(records))
        texts = [json.dumps(self.inventory().export(), ensure_ascii=False)]
        texts += [content.decode("utf-8") for content in self.files().values()]
        self.assertGreater(len(texts), 1)
        for text in texts:
            for marker in (*PRIVATE_MARKERS, OUTSIDE):
                self.assertNotIn(marker, text)
            self.assertEqual(guard.find_secrets(text), [])

    def test_unsafe_input_is_not_stored(self) -> None:
        result = self.run_discovery({"neighbor_table": [_neighbor()]})

        def changed(mutate: Callable[[dict[str, Any]], Any]) -> dict[str, Any]:
            data = copy.deepcopy(result)
            mutate(data)
            return data

        secret = "ghp_" + "b" * 36
        cases = (
            None,
            changed(lambda data: data.update(password="x")),
            changed(lambda data: data.update(cidr="8.8.8.0/24")),
            changed(lambda data: data["devices"][0].update(password="x")),
            changed(lambda data: data["devices"][0].update(addresses=["8.8.8.8"])),
            changed(lambda data: data["devices"][0].update(addresses=[OUTSIDE])),
            changed(lambda data: data["devices"][0].update(device_id="../escape")),
            changed(lambda data: data["devices"][0]["evidence"].append(
                {"kind": "certeza", "source": "network", "value": "x"})),
            changed(lambda data: data["devices"][0]["evidence"].append(_evidence("mdns_model", secret))),
        )
        for index, data in enumerate(cases):
            with self.subTest(case=index):
                self.assert_rejected("invalid_inventory", self.inventory().merge, data)
                self.assertEqual(self.inventory().devices(), [])

    def test_remove_and_unknown_device(self) -> None:
        merged = self.inventory().merge(self.run_discovery())
        gone = merged[0]["device_id"]
        self.inventory().remove(gone)
        self.assertEqual(self.inventory().devices(), merged[1:])
        for device_id in (gone, "dev-0000000000000000", "../escape", ""):
            with self.subTest(device_id=device_id):
                self.assert_rejected("unknown_device", self.inventory().device, device_id)
                self.assert_rejected("unknown_device", self.inventory().remove, device_id)

    def test_corrupt_state_is_not_overwritten(self) -> None:
        result = self.run_discovery()
        self.inventory().merge(result)
        self.assertTrue(self.files())
        for path in self.files():
            path.write_bytes(b"{corrupto")
        damaged = self.files()
        for call, args in (("devices", ()), ("export", ()), ("merge", (result,))):
            with self.subTest(call=call):
                self.assert_rejected("state_invalid", getattr(self.inventory(), call), *args)
        self.assertEqual(self.files(), damaged)


class ManifestContractTests(_Case):
    def test_manifest_matches_the_contract(self) -> None:
        manifest = self.module.tool_manifest()
        schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
        self.assertTrue(_matches(manifest, schema, schema))
        self.assertEqual(validate_manifest(manifest), manifest)
        self.assertIs(manifest["allows_arbitrary_shell"], False)
        self.assertEqual({**manifest, "description": ""}, {**EXPECTED_MANIFEST, "description": ""})
        manifest["effects"].append("paid_call")
        self.assertNotIn("paid_call", self.module.tool_manifest()["effects"])

    def test_registers_in_the_capability_registry(self) -> None:
        registry = InMemoryCapabilityRegistry()
        self.assertIsInstance(registry, CapabilityRegistry)
        stored = self.module.register_tool(registry)
        self.assertEqual(stored, self.module.tool_manifest())
        self.assertEqual(registry.get(TOOL_ID), stored)
        self.assertEqual([item["id"] for item in registry.list_tools("linux")], [TOOL_ID])
        with self.assertRaises(ManifestError) as caught:
            self.module.register_tool(registry)
        self.assertEqual(caught.exception.reason, "duplicate_tool")


if __name__ == "__main__":
    unittest.main()
