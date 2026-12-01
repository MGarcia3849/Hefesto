"""Contrato de los adaptadores BLE/USB/NFC/IoT local y de los paneles declarativos (TASK-8101).

API que fijan estos tests (TASK-8102 implementa `hefesto/devices/panels.py`, `ble.py` e `iot.py` sin modificar este
fichero y regenera `contracts/v0.1.0/manifest.json`; hasta entonces `test_contracts_release` falla porque el bundle
tiene un esquema sin registrar). Solo librería estándar. Los módulos no abren sockets, no lanzan procesos y no importan
`bleak` ni `paho`: todo el hardware llega por transportes inyectados; en los tests son simulados.

Garantías
- Solo dispositivos propios o autorizados y perfiles técnicos `verified`, versionados, con evidencia y compatibles
  (transporte, modelo, firmware y plataforma). La versión es siempre exacta.
- Solo acciones benignas declaradas en el perfil. Nunca hay emparejamiento forzado ni captura de tráfico ajeno.
- Escribir exige confirmación explícita de esa operación y una autorización viva, acotada a dispositivo, perfil,
  versión, acciones, tiempo y número de usos. Una escritura rechazada no toca el dispositivo ni los secretos.
- Los secretos son referencias opacas: nunca credenciales en claro en conexiones, resultados ni errores.
- Un panel es solo datos: lista blanca de widgets, sin código dinámico, scripts, eval, shell ni marcado.

`hefesto.devices.panels`
Constantes (valores exactos en `CONSTANTS`): `SCHEMA_VERSION`, `WIDGETS`, `WIDGET_RULES`, `PANEL_POLICY`,
`TRANSPORTS`, `PLATFORMS`, `ACCESS`, `VALUE_KINDS`, `SAFETY_CLASSES`, `PROFILE_STATUS`, `EVIDENCE_KINDS`,
`FORBIDDEN_TOKENS`, `FORBIDDEN_KEYS`, `MAX_WIDGETS`, `MAX_PANEL_BYTES`, `MAX_GRANT_TTL`, `MAX_GRANT_USES`,
`PROFILE_FIELDS`, `COMPATIBILITY_FIELDS`, `EVIDENCE_FIELDS`, `ACTION_FIELDS`, `DEVICE_FIELDS`, `GRANT_SPEC_FIELDS`,
`GRANT_FIELDS`, `PANEL_FIELDS`, `PROFILE_REF_FIELDS`, `WIDGET_FIELDS`, `BOUND_FIELDS`, `RESULT_FIELDS`, `REASONS`.

`DeviceControlError(HefestoError)` con `.reason` en `REASONS`; lo usan los tres módulos. Su texto no incluye entradas
ni secretos y, si envuelve un fallo externo, se lanza con `from None`. Motivos: `invalid_profile`, `missing_evidence`,
`duplicate_profile`, `unknown_profile`, `profile_not_verified`, `unsafe_action`, `invalid_device`,
`device_not_authorized`, `incompatible_device`, `unknown_action`, `not_readable`, `not_writable`, `invalid_value`,
`confirmation_required`, `approval_required`, `invalid_grant`, `authorization_required`, `authorization_expired`,
`authorization_revoked`, `authorization_exhausted`, `out_of_scope`, `permission_denied`, `invalid_connection`,
`invalid_endpoint`, `plaintext_credentials`, `invalid_secret_ref`, `secret_unavailable`, `transport_unavailable`,
`transport_failed`, `invalid_reading`, `invalid_panel`, `dynamic_code`, `widget_not_allowed`, `widget_mismatch`,
`bounds_exceeded`, `unknown_widget`.

Perfil (`PROFILE_FIELDS`): `profile_id` (identificador como en el esquema), `version` SemVer estricta, `transport` en
`TRANSPORTS`, `status` en `PROFILE_STATUS`, `compatibility` (`COMPATIBILITY_FIELDS`: listas no vacías; `platforms`
dentro de `PLATFORMS`), `evidence` (lista de `EVIDENCE_FIELDS`: `kind` en `EVIDENCE_KINDS`, `reference` de 1 a 200
caracteres sin secretos según `hefesto.guard`, `sha256` de 64 hexadecimales en minúsculas, `reviewed_by` no vacío,
`reviewed_at` número positivo) y `actions` (lista no vacía, nombres `action` únicos).
Acción (`ACTION_FIELDS`): `action` identificador, `label` texto plano, `access` en `ACCESS`, `kind` en `VALUE_KINDS`
(`trigger` solo de escritura), `target` (`[a-z0-9][a-z0-9_.:/-]{0,127}` sin `..`; sin comodines), `safety` en
`SAFETY_CLASSES`; `minimum`, `maximum`, `step` son enteros con `minimum < maximum` y `step >= 1` si `kind` es
`integer`, y `None` en los demás. `safety` ajena a `SAFETY_CLASSES` o un nombre con un segmento (separado por `.`, `_`
o `-`) en `FORBIDDEN_TOKENS` → `unsafe_action`; cualquier otro defecto → `invalid_profile`.

`ProfileCatalog()` (en memoria; entrega y guarda copias)
- `add(profile) -> profile`: valida; `status` `verified` sin evidencia → `missing_evidence`; el par id y versión ya
  presente → `duplicate_profile`. Un `draft` sin evidencia se admite, pero no sirve para operar.
- `get(profile_id, version) -> profile`: versión exacta o `unknown_profile`.
- `require_verified(profile_id, version, device) -> profile`, en este orden: `device` sin `DEVICE_FIELDS` exactos o con
  `device_id` fuera de `dev-` y 16 hexadecimales → `invalid_device`; `ownership` distinto de `owned`/`authorized` →
  `device_not_authorized`; `unknown_profile`; `profile_not_verified`; transporte, `model`, `firmware` o `platform` no
  cubiertos → `incompatible_device`.
- `revoke(profile_id, version)`: pasa a `revoked` (`unknown_profile`).

`WriteAuthority(clock=time.time)`: autorizaciones de escritura con estado; una autorización fabricada o de otra
instancia no existe.
- `grant(spec) -> grant`: `spec` con `GRANT_SPEC_FIELDS` exactos; `approved_by` texto no vacío (`approval_required`);
  `device_id` válido, `actions` lista no vacía, sin repetidos ni comodines, `ttl_seconds` entero en
  [1, `MAX_GRANT_TTL`] y `max_uses` entero en [1, `MAX_GRANT_USES`] (`invalid_grant`). Devuelve `GRANT_FIELDS`.
- `consume(grant_id, device_id, profile_id, profile_version, action)`: gasta un uso. `None` o desconocida →
  `authorization_required`; `authorization_revoked`; `authorization_expired` (vigente mientras
  `ahora <= expires_at`); otro dispositivo, perfil, versión o acción → `out_of_scope` (no gasta);
  `authorization_exhausted`.
- `revoke(grant_id)`: desconocida → `authorization_required`.

Paneles (`contracts/v0.1.0/control_panel.schema.json`; la implementación aplica las mismas reglas sin dependencias)
- `validate_panel(panel, catalog, device) -> copia`. Una clave de `FORBIDDEN_KEYS` a cualquier profundidad,
  `allow_dynamic_code` presente y distinto de `False`, un identificador con un token prohibido o un texto con marcado,
  plantilla o `javascript:` → `dynamic_code`; `type` fuera de `WIDGETS` → `widget_not_allowed`; otro incumplimiento del
  esquema o `widget_id` repetido → `invalid_panel`. Después `require_verified` (sus motivos); `device_id` distinto del
  dispositivo → `out_of_scope`; acción ajena al perfil → `unknown_action`; `access` o `kind` distintos de
  `WIDGET_RULES[type]` → `widget_mismatch`; deslizador que no cumpla
  `min_perfil <= minimum < maximum <= max_perfil`, `step` múltiplo del paso del perfil, `minimum` sobre la rejilla del
  perfil y `maximum - minimum` múltiplo de `step` → `bounds_exceeded`.
- `parse_panel(text, catalog, device) -> panel`: `str` JSON de `MAX_PANEL_BYTES` como máximo, sin claves duplicadas ni
  constantes no finitas (`invalid_panel`); después `validate_panel`.
- `generate_panel(catalog, device, profile_id, profile_version, title) -> panel`: determinista, un widget por acción en
  el orden del perfil (`widget_id` = `action`, `label` y límites del perfil); el resultado supera `validate_panel`.
- `run_widget(panel, widget_id, adapter, catalog, device, value=None, grant_id=None, confirmed=False) -> result`:
  valida el panel antes de nada; `unknown_widget`; un widget de lectura con `value` → `invalid_value`; un deslizador
  fuera de los límites o del paso del panel → `invalid_value` sin gastar la autorización; delega en `adapter.read` o
  `adapter.write`. Un panel nunca concede autorización ni confirma por sí mismo.

Operaciones de los adaptadores. Resultado `RESULT_FIELDS`. Orden de lectura: `require_verified`; transporte del
dispositivo ajeno al adaptador (`incompatible_device`); `unknown_action`; `not_readable`; recursos del adaptador;
transporte. Orden de escritura: `require_verified`; adaptador; `unknown_action`; `not_writable`; valor
(`invalid_value`: `boolean` exige `bool`; `integer` un `int`, no `bool`, dentro de límites y paso; `trigger` `None`);
`confirmed is True` (`confirmation_required`); conexión y transporte disponibles (IoT); `consume`; permiso (BLE) o
secreto (IoT); transporte. Una lectura fuera del tipo o de los límites → `invalid_reading`. Cualquier excepción del
transporte → `transport_failed`.

`hefesto.devices.ble`
Constantes: `TRANSPORT`, `PERMISSION`, `BACKEND`, `FORBIDDEN_OPERATIONS`.
- `BleTransport` (protocolo `runtime_checkable`): solo `read(device_id, target)` y `write(device_id, target, value)`.
- `PermissionBroker` (protocolo): `request(permission, purpose) -> bool`; solo `True` concede. Se pide just-in-time,
  antes de cada operación ya validada (`purpose` = `read:acción` o `write:acción`), nunca al construir
  (`permission_denied`).
- `BleAdapter(catalog, authority, transport, permissions, clock=time.time)`:
  `read(device, profile_id, profile_version, action)` y
  `write(device, profile_id, profile_version, action, value, grant_id=None, confirmed=False)`.
- `backend_status(find_spec=importlib.util.find_spec) -> {"backend": BACKEND, "available": bool}` sin importar nada;
  `ImportError` cuenta como no disponible.

`hefesto.devices.iot`
Constantes: `IOT_TRANSPORTS`, `NETWORK_SCHEMES`, `LOOPBACK_NETWORKS`, `LOCAL_SUFFIX`, `CONNECTION_FIELDS`,
`SECRET_REF_PATTERN`, `CREDENTIAL_KEYS`, y `BACKEND`.
- `IotTransport` (protocolo): `read(device_id, target, endpoint, credential)` y
  `write(device_id, target, value, endpoint, credential)`.
- `SecretResolver` (protocolo): `resolve(secret_ref) -> str`; solo se llama justo antes del transporte.
- `IotAdapter(catalog, authority, transports, secrets, clock=time.time)`: `transports` es `{transporte: IotTransport}`;
  `read` y `write` como en BLE.
- `register(device_id, connection) -> copia`: una clave de `CREDENTIAL_KEYS` o usuario en la URL →
  `plaintext_credentials`; otros campos que no sean `CONNECTION_FIELDS`, `device_id` no válido o transporte fuera de
  `IOT_TRANSPORTS` → `invalid_connection`; `secret_ref` que no sea `None` ni cumpla `SECRET_REF_PATTERN` completo →
  `invalid_secret_ref`. `usb` y `nfc` exigen `endpoint` `None`; `mqtt` y `official_api` el esquema cifrado de
  `NETWORK_SCHEMES`, host local (IP en `discovery.ALLOWED_NETWORKS` o `LOOPBACK_NETWORKS`, o nombre terminado en
  `LOCAL_SUFFIX`), sin consulta ni fragmento (`invalid_endpoint`).
- Recursos: dispositivo sin conexión o de otro transporte → `invalid_connection`; sin transporte inyectado →
  `transport_unavailable`; fallo o respuesta vacía del resolutor → `secret_unavailable`.
- `backend_status(find_spec=importlib.util.find_spec)`: igual que en BLE.

Solo `ContractDefinitionTests` pasa antes de TASK-8102; las demás fallan porque faltan los tres módulos.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from hefesto import connect, core_contracts, guard
from hefesto.util import HefestoError
from tests.test_core_portable import SUPPORTED_KEYWORDS, _matches, _subschemas

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "contracts" / "v0.1.0"
PANEL_SCHEMA = BUNDLE / "control_panel.schema.json"

START = 1_800_000_000.0
VERSION = "1.0.0"
MODEL = "Example Lab Sensor 1"
FIRMWARE = "1.2.0"
OWNER = "propietaria"
# Credencial sintética: se compone para que no parezca un secreto real.
FAKE_CREDENTIAL = "credencial-" + "ficticia"

WIDGETS = ("status_badge", "metric_readout", "toggle_button", "action_button", "slider_bounded")
WIDGET_RULES = {
    "status_badge": ("read", "boolean"),
    "metric_readout": ("read", "integer"),
    "toggle_button": ("write", "boolean"),
    "action_button": ("write", "trigger"),
    "slider_bounded": ("write", "integer"),
}
PANEL_POLICY = {"allow_dynamic_code": False, "require_verified_profile": True, "require_write_confirmation": True}
TRANSPORTS = ("ble", "usb", "nfc", "mqtt", "official_api")
IOT_TRANSPORTS = ("usb", "nfc", "mqtt", "official_api")
FORBIDDEN_TOKENS = ("args", "argv", "cmd", "code", "command", "eval", "exec", "script", "shell")
FORBIDDEN_KEYS = (
    "args", "argv", "cmd", "code", "command", "command_line", "eval", "exec", "script", "shell", "shell_command",
    "html", "javascript", "on_click", "onclick", "expression", "template", "src", "href", "url",
)
CREDENTIAL_KEYS = (
    "password", "passwd", "token", "api_key", "access_token", "client_secret", "username", "private_key",
)
PROFILE_FIELDS = ("profile_id", "version", "transport", "status", "compatibility", "evidence", "actions")
COMPATIBILITY_FIELDS = ("models", "firmware", "platforms")
EVIDENCE_FIELDS = ("kind", "reference", "sha256", "reviewed_by", "reviewed_at")
ACTION_FIELDS = ("action", "label", "access", "kind", "target", "safety", "minimum", "maximum", "step")
DEVICE_FIELDS = ("device_id", "transport", "model", "firmware", "platform", "ownership")
GRANT_SPEC_FIELDS = (
    "device_id", "profile_id", "profile_version", "actions", "approved_by", "ttl_seconds", "max_uses",
)
GRANT_FIELDS = (
    "grant_id", "device_id", "profile_id", "profile_version", "actions", "approved_by", "max_uses", "granted_at",
    "expires_at",
)
PANEL_FIELDS = (
    "schema_version", "panel_id", "title", "device_id", "profile", "allow_dynamic_code", "require_verified_profile",
    "require_write_confirmation", "widgets",
)
PROFILE_REF_FIELDS = ("profile_id", "version")
WIDGET_FIELDS = ("widget_id", "type", "label", "action")
BOUND_FIELDS = ("minimum", "maximum", "step")
RESULT_FIELDS = ("device_id", "profile_id", "profile_version", "action", "access", "value", "observed_at")
CONNECTION_FIELDS = ("transport", "endpoint", "secret_ref")
REASONS = (
    "invalid_profile", "missing_evidence", "duplicate_profile", "unknown_profile", "profile_not_verified",
    "unsafe_action", "invalid_device", "device_not_authorized", "incompatible_device", "unknown_action",
    "not_readable", "not_writable", "invalid_value", "confirmation_required", "approval_required", "invalid_grant",
    "authorization_required", "authorization_expired", "authorization_revoked", "authorization_exhausted",
    "out_of_scope", "permission_denied", "invalid_connection", "invalid_endpoint", "plaintext_credentials",
    "invalid_secret_ref", "secret_unavailable", "transport_unavailable", "transport_failed", "invalid_reading",
    "invalid_panel", "dynamic_code", "widget_not_allowed", "widget_mismatch", "bounds_exceeded", "unknown_widget",
)

CONSTANTS: dict[str, dict[str, Any]] = {
    "panels": {
        "SCHEMA_VERSION": "0.1.0",
        "WIDGETS": WIDGETS,
        "WIDGET_RULES": WIDGET_RULES,
        "PANEL_POLICY": PANEL_POLICY,
        "TRANSPORTS": TRANSPORTS,
        "PLATFORMS": ("windows", "linux", "android"),
        "ACCESS": ("read", "write"),
        "VALUE_KINDS": ("boolean", "integer", "trigger"),
        "SAFETY_CLASSES": ("benign",),
        "PROFILE_STATUS": ("draft", "verified", "revoked"),
        "EVIDENCE_KINDS": ("official_documentation", "vendor_specification", "lab_test"),
        "FORBIDDEN_TOKENS": FORBIDDEN_TOKENS,
        "FORBIDDEN_KEYS": FORBIDDEN_KEYS,
        "MAX_WIDGETS": 32,
        "MAX_PANEL_BYTES": 65_536,
        "MAX_GRANT_TTL": 3_600,
        "MAX_GRANT_USES": 100,
        "PROFILE_FIELDS": PROFILE_FIELDS,
        "COMPATIBILITY_FIELDS": COMPATIBILITY_FIELDS,
        "EVIDENCE_FIELDS": EVIDENCE_FIELDS,
        "ACTION_FIELDS": ACTION_FIELDS,
        "DEVICE_FIELDS": DEVICE_FIELDS,
        "GRANT_SPEC_FIELDS": GRANT_SPEC_FIELDS,
        "GRANT_FIELDS": GRANT_FIELDS,
        "PANEL_FIELDS": PANEL_FIELDS,
        "PROFILE_REF_FIELDS": PROFILE_REF_FIELDS,
        "WIDGET_FIELDS": WIDGET_FIELDS,
        "BOUND_FIELDS": BOUND_FIELDS,
        "RESULT_FIELDS": RESULT_FIELDS,
        "REASONS": REASONS,
    },
    "ble": {
        "TRANSPORT": "ble",
        "PERMISSION": "bluetooth.connect",
        "BACKEND": "bleak",
        "FORBIDDEN_OPERATIONS": ("pair", "unpair", "bond", "sniff", "scan_all", "capture"),
    },
    "iot": {
        "IOT_TRANSPORTS": IOT_TRANSPORTS,
        "NETWORK_SCHEMES": {"mqtt": "mqtts", "official_api": "https"},
        "LOOPBACK_NETWORKS": ("127.0.0.0/8", "::1/128"),
        "LOCAL_SUFFIX": ".local",
        "CONNECTION_FIELDS": CONNECTION_FIELDS,
        "SECRET_REF_PATTERN": r"secret://[a-z][a-z0-9]*([._-][a-z0-9]+)*",
        "CREDENTIAL_KEYS": CREDENTIAL_KEYS,
        "BACKEND": "paho",
    },
}
FUNCTIONS: dict[str, dict[str, tuple[str, ...]]] = {
    "panels": {
        "validate_panel": ("panel", "catalog", "device"),
        "parse_panel": ("text", "catalog", "device"),
        "generate_panel": ("catalog", "device", "profile_id", "profile_version", "title"),
        "run_widget": (
            "panel", "widget_id", "adapter", "catalog", "device", "value", "grant_id", "confirmed",
        ),
    },
    "ble": {"backend_status": ("find_spec",)},
    "iot": {"backend_status": ("find_spec",)},
}
_READ = ("device", "profile_id", "profile_version", "action")
_WRITE = ("device", "profile_id", "profile_version", "action", "value", "grant_id", "confirmed")
# módulo -> clase -> método -> parámetros (sin `self`)
API: dict[str, dict[str, dict[str, tuple[str, ...]]]] = {
    "panels": {
        "ProfileCatalog": {
            "__init__": (),
            "add": ("profile",),
            "get": ("profile_id", "version"),
            "require_verified": ("profile_id", "version", "device"),
            "revoke": ("profile_id", "version"),
        },
        "WriteAuthority": {
            "__init__": ("clock",),
            "grant": ("spec",),
            "consume": ("grant_id", "device_id", "profile_id", "profile_version", "action"),
            "revoke": ("grant_id",),
        },
    },
    "ble": {
        "BleTransport": {"read": ("device_id", "target"), "write": ("device_id", "target", "value")},
        "PermissionBroker": {"request": ("permission", "purpose")},
        "BleAdapter": {
            "__init__": ("catalog", "authority", "transport", "permissions", "clock"),
            "read": _READ,
            "write": _WRITE,
        },
    },
    "iot": {
        "IotTransport": {
            "read": ("device_id", "target", "endpoint", "credential"),
            "write": ("device_id", "target", "value", "endpoint", "credential"),
        },
        "SecretResolver": {"resolve": ("secret_ref",)},
        "IotAdapter": {
            "__init__": ("catalog", "authority", "transports", "secrets", "clock"),
            "register": ("device_id", "connection"),
            "read": _READ,
            "write": _WRITE,
        },
    },
}

# requisito del encargo -> pruebas que lo fijan
REQUIREMENTS: dict[str, tuple[str, ...]] = {
    "benign_ble": (
        "BleContractTests.test_benign_read_asks_permission_just_in_time",
        "BleContractTests.test_denied_permission_blocks_the_operation",
        "BleContractTests.test_never_pairs_or_captures",
    ),
    "local_iot_secrets": (
        "IotContractTests.test_local_reads_use_opaque_secrets",
        "IotContractTests.test_plaintext_credentials_are_rejected",
        "IotContractTests.test_only_local_encrypted_endpoints",
        "IotContractTests.test_transport_errors_never_leak_the_credential",
    ),
    "authorized_writes": (
        "AuthorizationContractTests.test_human_approval_is_mandatory",
        "AuthorizationContractTests.test_consume_enforces_scope_uses_and_expiry",
        "BleContractTests.test_unauthorized_writes_never_touch_the_device",
        "IotContractTests.test_rejected_writes_touch_neither_secrets_nor_device",
    ),
    "verified_profiles": (
        "ProfileContractTests.test_verified_profile_is_versioned_and_copied",
        "ProfileContractTests.test_verification_needs_evidence",
        "ProfileContractTests.test_compatibility_is_enforced",
    ),
    "declarative_panels": (
        "PanelContractTests.test_scripts_are_rejected",
        "PanelContractTests.test_unknown_widgets_are_rejected",
        "PanelContractTests.test_actions_and_widgets_match_the_profile",
        "PanelContractTests.test_generator_builds_a_valid_deterministic_panel",
    ),
}


def _device_id(transport: str) -> str:
    return f"dev-{TRANSPORTS.index(transport) + 1:016x}"


def _device(transport: str = "ble", **changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "device_id": _device_id(transport), "transport": transport, "model": MODEL, "firmware": FIRMWARE,
        "platform": "linux", "ownership": "owned",
    }
    data.update(changes)
    return data


def _action(name: str, label: str, access: str, kind: str, **changes: Any) -> dict[str, Any]:
    numeric = kind == "integer"
    data: dict[str, Any] = {
        "action": name, "label": label, "access": access, "kind": kind, "target": f"lab/{name}", "safety": "benign",
        "minimum": 0 if numeric else None, "maximum": 100 if numeric else None,
        "step": (5 if access == "write" else 1) if numeric else None,
    }
    data.update(changes)
    return data


def _actions() -> list[dict[str, Any]]:
    return [
        _action("state", "Estado", "read", "boolean"),
        _action("level", "Nivel", "read", "integer"),
        _action("power", "Encendido", "write", "boolean"),
        _action("identify", "Identificar", "write", "trigger"),
        _action("brightness", "Brillo", "write", "integer"),
    ]


def _evidence(**changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "kind": "lab_test", "reference": "docs/lab/sensor-report", "sha256": "a" * 64, "reviewed_by": OWNER,
        "reviewed_at": START,
    }
    data.update(changes)
    return data


def _profile(transport: str = "ble", **changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "profile_id": f"lab.sensor.{transport}", "version": VERSION, "transport": transport, "status": "verified",
        "compatibility": {"models": [MODEL], "firmware": [FIRMWARE], "platforms": ["windows", "linux", "android"]},
        "evidence": [_evidence()], "actions": _actions(),
    }
    data.update(changes)
    return data


def _with_action(index: int, **changes: Any) -> dict[str, Any]:
    data = _profile()
    data["actions"][index].update(changes)
    return data


def _grant_spec(transport: str = "ble", **changes: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "device_id": _device_id(transport), "profile_id": f"lab.sensor.{transport}", "profile_version": VERSION,
        "actions": ["power", "identify", "brightness"], "approved_by": OWNER, "ttl_seconds": 600, "max_uses": 10,
    }
    data.update(changes)
    return data


def _connection(transport: str, **changes: Any) -> dict[str, Any]:
    endpoint = {"mqtt": "mqtts://192.168.50.10:8883", "official_api": "https://hub.local/api"}.get(transport)
    secret_ref = {"mqtt": "secret://lab.mqtt", "official_api": "secret://lab.hub"}.get(transport)
    data: dict[str, Any] = {"transport": transport, "endpoint": endpoint, "secret_ref": secret_ref}
    data.update(changes)
    return data


def _panel(transport: str = "ble") -> dict[str, Any]:
    widgets = []
    for widget_type, action in zip(WIDGETS, _actions()):
        widget: dict[str, Any] = {
            "widget_id": action["action"], "type": widget_type, "label": action["label"], "action": action["action"],
        }
        if widget_type == "slider_bounded":
            widget.update({name: action[name] for name in BOUND_FIELDS})
        widgets.append(widget)
    return {
        "schema_version": "0.1.0", "panel_id": "panel.lab", "title": "Sensor de laboratorio",
        "device_id": _device_id(transport),
        "profile": {"profile_id": f"lab.sensor.{transport}", "version": VERSION},
        **PANEL_POLICY, "widgets": widgets,
    }


def _changed(path: tuple[Any, ...], value: Any) -> dict[str, Any]:
    data = _panel()
    target: Any = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return data


def _removed(path: tuple[Any, ...]) -> dict[str, Any]:
    data = _panel()
    target: Any = data
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    return data


def _invalid_panels() -> list[tuple[str, str, Any]]:
    """`(nombre, motivo esperado, panel)`: el esquema y `validate_panel` deben rechazar todos."""
    vectors: list[tuple[str, str, Any]] = []

    def add(name: str, reason: str, panel: Any) -> None:
        vectors.append((name, reason, panel))

    code, widget, shape = "dynamic_code", "widget_not_allowed", "invalid_panel"
    for key in FORBIDDEN_KEYS:
        add(f"clave {key}", code, _changed((key,), "alert(1)"))
        add(f"clave {key} en widget", code, _changed(("widgets", 0, key), "alert(1)"))
        add(f"clave {key} en perfil", code, _changed(("profile", key), "alert(1)"))
    for value in (True, 0, "false", None):
        add(f"allow_dynamic_code={value!r}", code, _changed(("allow_dynamic_code",), value))
    for text in ("<script>alert(1)</script>", "${shell}", "{{ value }}", "javascript:alert(1)", "JavaScript :x",
                 "`id`", "a\\x41", "dos\nlíneas"):
        add(f"título {text!r}", code, _changed(("title",), text))
        add(f"etiqueta {text!r}", code, _changed(("widgets", 0, "label"), text))
    for name in ("eval", "exec", "shell.run", "run-script", "send_command"):
        add(f"acción {name}", code, _changed(("widgets", 3, "action"), name))
        add(f"widget_id {name}", code, _changed(("widgets", 3, "widget_id"), name))

    for kind in ("iframe", "web_view", "custom", "html", "Toggle_Button", ""):
        add(f"widget {kind!r}", widget, _changed(("widgets", 0, "type"), kind))

    for field in PANEL_FIELDS:
        add(f"falta {field}", shape, _removed((field,)))
    for field in WIDGET_FIELDS:
        if field != "type":
            add(f"widget sin {field}", shape, _removed(("widgets", 0, field)))
    for field in BOUND_FIELDS:
        add(f"deslizador sin {field}", shape, _removed(("widgets", 4, field)))
        add(f"widget con {field}", shape, _changed(("widgets", 0, field), 1))
    for value in (None, [], "panel", 7):
        add(f"no es objeto: {value!r}", shape, value)
    add("schema_version", shape, _changed(("schema_version",), "0.2.0"))
    add("campo desconocido", shape, _changed(("theme",), "dark"))
    for flag in ("require_verified_profile", "require_write_confirmation"):
        add(f"{flag}=False", shape, _changed((flag,), False))
    add("sin widgets", shape, _changed(("widgets",), []))
    add("widgets no lista", shape, _changed(("widgets",), "todos"))
    add("demasiados widgets", shape, _changed(
        ("widgets",), [{**_panel()["widgets"][0], "widget_id": f"w{index}"} for index in range(33)]))
    add("título vacío", shape, _changed(("title",), ""))
    add("etiqueta larga", shape, _changed(("widgets", 0, "label"), "a" * 81))
    for value in ("Panel Lab", "../x", "a" * 65):
        add(f"panel_id {value[:12]!r}", shape, _changed(("panel_id",), value))
    add("device_id", shape, _changed(("device_id",), "../x"))
    add("versión abierta", shape, _changed(("profile", "version"), "latest"))
    add("perfil nulo", shape, _changed(("profile",), None))
    add("referencia ampliada", shape, _changed(("profile", "latest"), True))
    for value in (1.5, True, "5", 0):
        add(f"step={value!r}", shape, _changed(("widgets", 4, "step"), value))
    add("límite enorme", shape, _changed(("widgets", 4, "maximum"), 10 ** 9))
    return vectors


class _Link:
    """Enlace BLE simulado: anota las operaciones y delata cualquier intento de emparejar o capturar."""

    def __init__(self, readings: dict[str, Any] | None = None, failing: bool = False) -> None:
        self.readings = {"lab/state": True, "lab/level": 42} if readings is None else readings
        self.failing = failing
        self.calls: list[tuple[Any, ...]] = []
        self.forbidden: list[str] = []

    def read(self, device_id: str, target: str) -> Any:
        self.calls.append(("read", device_id, target))
        if self.failing:
            raise OSError("fallo simulado")
        return self.readings[target]

    def write(self, device_id: str, target: str, value: Any) -> None:
        self.calls.append(("write", device_id, target, value))
        if self.failing:
            raise OSError("fallo simulado")

    def _trap(self, name: str) -> None:
        self.forbidden.append(name)
        raise AssertionError(f"operación prohibida: {name}")

    def pair(self, *args: Any) -> None:
        self._trap("pair")

    def unpair(self, *args: Any) -> None:
        self._trap("unpair")

    def bond(self, *args: Any) -> None:
        self._trap("bond")

    def sniff(self, *args: Any) -> None:
        self._trap("sniff")

    def scan_all(self, *args: Any) -> None:
        self._trap("scan_all")

    def capture(self, *args: Any) -> None:
        self._trap("capture")


class _Broker:
    def __init__(self, answer: Any = True) -> None:
        self.answer = answer
        self.requests: list[tuple[str, str]] = []

    def request(self, permission: str, purpose: str) -> Any:
        self.requests.append((permission, purpose))
        return self.answer


class _IotLink:
    def __init__(self, readings: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.readings = {"lab/state": True, "lab/level": 42} if readings is None else readings
        self.error = error
        self.calls: list[tuple[Any, ...]] = []

    def read(self, device_id: str, target: str, endpoint: str | None, credential: str | None) -> Any:
        self.calls.append(("read", device_id, target, endpoint, credential))
        if self.error:
            raise self.error
        return self.readings[target]

    def write(self, device_id: str, target: str, value: Any, endpoint: str | None, credential: str | None) -> None:
        self.calls.append(("write", device_id, target, value, endpoint, credential))
        if self.error:
            raise self.error


class _Vault:
    def __init__(self, answer: str | None = FAKE_CREDENTIAL, error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.resolved: list[str] = []

    def resolve(self, secret_ref: str) -> str | None:
        self.resolved.append(secret_ref)
        if self.error:
            raise self.error
        return self.answer


class ContractDefinitionTests(unittest.TestCase):
    """Esquema y coherencia del contrato: no necesita implementación."""

    schema: dict[str, Any]
    attributes: set[str]
    strings: set[str]
    tree: ast.Module

    @classmethod
    def setUpClass(cls) -> None:
        cls.schema = json.loads(PANEL_SCHEMA.read_text(encoding="utf-8"))
        cls.tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        cls.attributes, cls.strings = set(), set()
        for item in cls.tree.body:
            if not isinstance(item, ast.ClassDef) or item.name == "ContractDefinitionTests":
                continue
            if item.name != "_Case" and not item.name.endswith("ContractTests"):
                continue
            for child in ast.walk(item):
                if isinstance(child, ast.Attribute):
                    cls.attributes.add(child.attr)
                elif isinstance(child, ast.Constant) and isinstance(child.value, str):
                    cls.strings.add(child.value)

    def accepts(self, data: Any) -> bool:
        return _matches(data, self.schema, self.schema)

    def test_schema_identity_and_policy(self) -> None:
        self.assertEqual(self.schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
        self.assertEqual(self.schema["$id"], "urn:hefesto:contracts:0.1.0:control_panel")
        properties = self.schema["properties"]
        self.assertEqual(properties["schema_version"], {"const": "0.1.0"})
        for flag, value in PANEL_POLICY.items():
            with self.subTest(flag=flag):
                self.assertEqual(set(properties[flag]), {"const"})
                self.assertIs(properties[flag]["const"], value)
        self.assertEqual(set(self.schema["required"]), set(PANEL_FIELDS))
        self.assertEqual(set(properties), set(PANEL_FIELDS))
        self.assertEqual(properties["widgets"]["maxItems"], CONSTANTS["panels"]["MAX_WIDGETS"])

    def test_widget_allowlist_is_exact(self) -> None:
        widget = self.schema["$defs"]["widget"]
        self.assertEqual(widget["properties"]["type"], {"enum": list(WIDGETS)})
        self.assertEqual(tuple(WIDGET_RULES), WIDGETS)
        self.assertEqual(set(widget["properties"]), {*WIDGET_FIELDS, *BOUND_FIELDS})
        self.assertEqual(set(widget["required"]), set(WIDGET_FIELDS))

    def test_objects_are_closed_and_keywords_supported(self) -> None:
        objects = [item for item in _subschemas(self.schema) if item.get("type") == "object"]
        self.assertEqual(len(objects), 3)
        for item in objects:
            with self.subTest(properties=sorted(item["properties"])):
                self.assertIs(item.get("additionalProperties"), False)
                optional = set(item["properties"]) - set(item["required"])
                self.assertIn(optional, (set(), set(BOUND_FIELDS)))
        for item in _subschemas(self.schema):
            self.assertLessEqual(set(item), SUPPORTED_KEYWORDS)
            if "pattern" in item:
                re.compile(item["pattern"])

    def test_scripts_eval_and_shell_cannot_be_declared(self) -> None:
        pattern = "(^|[._-])(" + "|".join(FORBIDDEN_TOKENS) + ")($|[._-])"
        self.assertEqual(self.schema["$defs"]["identifier"]["not"], {"pattern": pattern})
        self.assertLessEqual(connect.SHELL_KEYS, set(FORBIDDEN_KEYS))
        self.assertLessEqual({"eval", "script", "shell"}, set(FORBIDDEN_TOKENS))
        for item in _subschemas(self.schema):
            self.assertFalse(set(item.get("properties", {})) & set(FORBIDDEN_KEYS))

    def test_valid_panels_are_accepted(self) -> None:
        for transport in TRANSPORTS:
            with self.subTest(transport=transport):
                self.assertTrue(self.accepts(_panel(transport)))
        read_only = _changed(("widgets",), _panel()["widgets"][:2])
        self.assertTrue(self.accepts(read_only))
        legitimate = _changed(("widgets", 0, "widget_id"), "barcode.reader")
        self.assertTrue(self.accepts(legitimate))

    def test_invalid_panels_are_rejected(self) -> None:
        for name, reason, panel in _invalid_panels():
            with self.subTest(vector=name):
                self.assertIn(reason, REASONS)
                self.assertFalse(self.accepts(panel))

    def test_fixtures_follow_the_contract(self) -> None:
        self.assertEqual(set(_device()), set(DEVICE_FIELDS))
        self.assertEqual(set(_profile()), set(PROFILE_FIELDS))
        self.assertEqual(set(_profile()["compatibility"]), set(COMPATIBILITY_FIELDS))
        self.assertEqual(set(_evidence()), set(EVIDENCE_FIELDS))
        self.assertEqual(set(_grant_spec()), set(GRANT_SPEC_FIELDS))
        self.assertEqual(set(_panel()), set(PANEL_FIELDS))
        self.assertEqual(set(_panel()["profile"]), set(PROFILE_REF_FIELDS))
        actions = {action["action"]: action for action in _actions()}
        for action in actions.values():
            self.assertEqual(set(action), set(ACTION_FIELDS))
        for widget in _panel()["widgets"]:
            action = actions[widget["action"]]
            self.assertEqual((action["access"], action["kind"]), WIDGET_RULES[widget["type"]])
        for transport in IOT_TRANSPORTS:
            self.assertEqual(set(_connection(transport)), set(CONNECTION_FIELDS))
        self.assertEqual(len({_device_id(transport) for transport in TRANSPORTS}), len(TRANSPORTS))

    def test_contract_files_contain_no_secret_shaped_text(self) -> None:
        for path in (PANEL_SCHEMA, Path(__file__)):
            with self.subTest(file=path.name):
                self.assertEqual(guard.find_secrets(path.read_text(encoding="utf-8")), [])

    def test_docstring_documents_the_whole_api(self) -> None:
        names = ["DeviceControlError", *REASONS]
        for module in CONSTANTS:
            names += [*CONSTANTS[module], *FUNCTIONS[module], *API[module]]
            names += [method for methods in API[module].values() for method in methods if method != "__init__"]
        for name in names:
            with self.subTest(name=name):
                self.assertIn(name, __doc__ or "")

    def test_every_api_member_is_exercised(self) -> None:
        names: list[str] = ["DeviceControlError"]
        for module in API:
            names += [*FUNCTIONS[module], *API[module]]
            names += [method for methods in API[module].values() for method in methods if method != "__init__"]
        self.assertEqual(sorted(set(names) - self.attributes), [])

    def test_every_rejection_reason_is_exercised(self) -> None:
        self.assertEqual(len(REASONS), len(set(REASONS)))
        self.assertEqual(sorted(set(REASONS) - self.strings), [])

    def test_every_requirement_has_tests(self) -> None:
        self.assertEqual(set(REQUIREMENTS), {
            "benign_ble", "local_iot_secrets", "authorized_writes", "verified_profiles", "declarative_panels",
        })
        for key, references in REQUIREMENTS.items():
            self.assertTrue(references, key)
            for reference in references:
                class_name, method = reference.split(".")
                with self.subTest(requirement=key, test=reference):
                    self.assertTrue(method.startswith("test_"))
                    self.assertTrue(issubclass(globals()[class_name], unittest.TestCase))
                    self.assertTrue(callable(getattr(globals()[class_name], method, None)))

    def test_implementation_is_imported_only_inside_tests(self) -> None:
        for item in self.tree.body:
            if isinstance(item, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in item.names] + [getattr(item, "module", None) or ""]
                self.assertFalse([name for name in names if "devices" in name])


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.panels = importlib.import_module("hefesto.devices.panels")
        self.ble = importlib.import_module("hefesto.devices.ble")
        self.iot = importlib.import_module("hefesto.devices.iot")
        self.now = START

    def clock(self) -> float:
        return self.now

    def catalog(self) -> Any:
        catalog = self.panels.ProfileCatalog()
        for transport in TRANSPORTS:
            catalog.add(_profile(transport))
        return catalog

    def authority(self) -> Any:
        return self.panels.WriteAuthority(clock=self.clock)

    def grant(self, authority: Any, transport: str = "ble", **changes: Any) -> str:
        return authority.grant(_grant_spec(transport, **changes))["grant_id"]

    def ble_rig(self, link: _Link | None = None, broker: _Broker | None = None) -> SimpleNamespace:
        catalog, authority = self.catalog(), self.authority()
        link, broker = link or _Link(), broker or _Broker()
        adapter = self.ble.BleAdapter(catalog, authority, link, broker, clock=self.clock)
        return SimpleNamespace(catalog=catalog, authority=authority, link=link, broker=broker, adapter=adapter)

    def iot_rig(self, register: bool = True, links: dict[str, _IotLink] | None = None,
                vault: _Vault | None = None) -> SimpleNamespace:
        catalog, authority = self.catalog(), self.authority()
        links = {transport: _IotLink() for transport in IOT_TRANSPORTS} if links is None else links
        vault = vault or _Vault()
        adapter = self.iot.IotAdapter(catalog, authority, links, vault, clock=self.clock)
        if register:
            for transport in IOT_TRANSPORTS:
                adapter.register(_device_id(transport), _connection(transport))
        return SimpleNamespace(catalog=catalog, authority=authority, links=links, vault=vault, adapter=adapter)

    def read(self, rig: SimpleNamespace, action: str, transport: str = "ble", **device: Any) -> Any:
        return rig.adapter.read(_device(transport, **device), f"lab.sensor.{transport}", VERSION, action)

    def write(self, rig: SimpleNamespace, action: str, value: Any, transport: str = "ble", **options: Any) -> Any:
        return rig.adapter.write(
            _device(transport), f"lab.sensor.{transport}", VERSION, action, value, **options,
        )

    def result(self, transport: str, action: str, access: str, value: Any) -> dict[str, Any]:
        return {
            "device_id": _device_id(transport), "profile_id": f"lab.sensor.{transport}", "profile_version": VERSION,
            "action": action, "access": access, "value": value, "observed_at": self.now,
        }

    def assert_rejected(self, reason: str, function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        with self.assertRaises(self.panels.DeviceControlError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception


class SurfaceContractTests(_Case):
    def test_constants_and_signatures(self) -> None:
        self.assertTrue(issubclass(self.panels.DeviceControlError, HefestoError))
        for module_name in CONSTANTS:
            module = getattr(self, module_name)
            for name, value in CONSTANTS[module_name].items():
                with self.subTest(constant=f"{module_name}.{name}"):
                    self.assertEqual(getattr(module, name), value)
            for name, parameters in FUNCTIONS[module_name].items():
                with self.subTest(function=f"{module_name}.{name}"):
                    self.assertEqual(tuple(inspect.signature(getattr(module, name)).parameters), parameters)
            for class_name, methods in API[module_name].items():
                for method, parameters in methods.items():
                    with self.subTest(member=f"{module_name}.{class_name}.{method}"):
                        function = getattr(getattr(module, class_name), method)
                        self.assertEqual(tuple(inspect.signature(function).parameters)[1:], parameters)

    def test_writes_are_never_confirmed_by_default(self) -> None:
        for function in (self.ble.BleAdapter.write, self.iot.IotAdapter.write, self.panels.run_widget):
            with self.subTest(function=function.__qualname__):
                parameters = inspect.signature(function).parameters
                self.assertIsNone(parameters["grant_id"].default)
                self.assertIs(parameters["confirmed"].default, False)

    def test_protocols_are_structural(self) -> None:
        cases = (
            (self.ble.BleTransport, _Link()),
            (self.ble.PermissionBroker, _Broker()),
            (self.iot.IotTransport, _IotLink()),
            (self.iot.SecretResolver, _Vault()),
        )
        for protocol, fake in cases:
            with self.subTest(protocol=protocol.__name__):
                self.assertIsInstance(fake, protocol)
                self.assertNotIsInstance(object(), protocol)
        self.assertTrue(callable(self.ble.PermissionBroker.request))
        self.assertTrue(callable(self.iot.SecretResolver.resolve))

    def test_modules_cannot_execute_or_open_the_network(self) -> None:
        forbidden = ("subprocess", "socket", "ssl", "ctypes", "pickle", "marshal", "bleak", "paho", "http",
                     "urllib.request")
        for module in (self.panels, self.ble, self.iot):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            imported: set[str] = set()
            for item in ast.walk(tree):
                if isinstance(item, ast.Import):
                    imported.update(alias.name for alias in item.names)
                elif isinstance(item, ast.ImportFrom):
                    imported.add(item.module or "")
                    imported.update(f"{item.module or ''}.{alias.name}" for alias in item.names)
                elif isinstance(item, ast.Name):
                    self.assertNotIn(item.id, {"__import__", "eval", "exec", "compile"})
                elif isinstance(item, ast.Attribute):
                    self.assertNotIn(item.attr, {"import_module", "system", "popen"})
            for name in imported:
                with self.subTest(module=module.__name__, imported=name):
                    self.assertFalse([item for item in forbidden if name == item or name.startswith(item + ".")])

    def test_backend_detection_is_optional(self) -> None:
        for module, backend in ((self.ble, "bleak"), (self.iot, "paho")):
            asked: list[str] = []

            def missing(name: str) -> None:
                asked.append(name)

            def broken(name: str) -> None:
                raise ModuleNotFoundError(name)

            with self.subTest(backend=backend):
                self.assertEqual(module.backend_status(find_spec=missing), {"backend": backend, "available": False})
                self.assertEqual(asked, [backend])
                self.assertEqual(
                    module.backend_status(find_spec=lambda name: object()),
                    {"backend": backend, "available": True},
                )
                self.assertEqual(module.backend_status(find_spec=broken), {"backend": backend, "available": False})

    def test_schema_is_part_of_the_bundle(self) -> None:
        self.assertIn("control_panel.schema.json", core_contracts.verify_bundle(BUNDLE)["files"])


class ProfileContractTests(_Case):
    def test_verified_profile_is_versioned_and_copied(self) -> None:
        catalog = self.panels.ProfileCatalog()
        source = _profile()
        stored = catalog.add(source)
        self.assertEqual(stored, _profile())
        source["actions"].clear()
        stored["status"] = "draft"
        catalog.get("lab.sensor.ble", VERSION)["evidence"].clear()
        self.assertEqual(catalog.get("lab.sensor.ble", VERSION), _profile())
        self.assertEqual(catalog.require_verified("lab.sensor.ble", VERSION, _device()), _profile())
        authorized = _device(ownership="authorized")
        self.assertEqual(catalog.require_verified("lab.sensor.ble", VERSION, authorized), _profile())

    def test_versions_are_exact_and_unique(self) -> None:
        catalog = self.panels.ProfileCatalog()
        catalog.add(_profile())
        catalog.add(_profile(version="1.1.0"))
        self.assertEqual(catalog.get("lab.sensor.ble", VERSION)["version"], VERSION)
        self.assert_rejected("duplicate_profile", catalog.add, _profile())
        for profile_id, version in (("lab.sensor.ble", "2.0.0"), ("lab.sensor.ble", "latest"), ("otro", VERSION)):
            with self.subTest(profile=profile_id, version=version):
                self.assert_rejected("unknown_profile", catalog.get, profile_id, version)

    def test_verification_needs_evidence(self) -> None:
        catalog = self.panels.ProfileCatalog()
        self.assert_rejected("missing_evidence", catalog.add, _profile(evidence=[]))
        catalog.add(_profile(status="draft", evidence=[]))
        self.assert_rejected("profile_not_verified", catalog.require_verified, "lab.sensor.ble", VERSION, _device())

    def test_revoked_profile_stops_working(self) -> None:
        catalog = self.catalog()
        catalog.revoke("lab.sensor.ble", VERSION)
        self.assertEqual(catalog.get("lab.sensor.ble", VERSION)["status"], "revoked")
        self.assert_rejected("profile_not_verified", catalog.require_verified, "lab.sensor.ble", VERSION, _device())
        self.assert_rejected("unknown_profile", catalog.revoke, "lab.sensor.ble", "9.9.9")

    def test_compatibility_is_enforced(self) -> None:
        catalog = self.catalog()
        check = catalog.require_verified
        for changes in ({"model": "Otro modelo"}, {"firmware": "9.0.0"}, {"platform": "macos"},
                        {"transport": "usb"}):
            with self.subTest(changes=changes):
                self.assert_rejected(
                    "incompatible_device", check, "lab.sensor.ble", VERSION, _device(**changes),
                )
        for ownership in ("third_party", "", None):
            with self.subTest(ownership=ownership):
                self.assert_rejected(
                    "device_not_authorized", check, "lab.sensor.ble", VERSION, _device(ownership=ownership),
                )
        for device in (None, {}, {**_device(), "extra": 1}, _device(device_id="../x")):
            with self.subTest(device=device):
                self.assert_rejected("invalid_device", check, "lab.sensor.ble", VERSION, device)

    def test_malformed_profiles_are_rejected(self) -> None:
        compatibility = _profile()["compatibility"]
        leaked = "ghp_" + "a" * 36
        cases: list[Any] = [
            None,
            {**_profile(), "notes": "x"},
            _profile(profile_id="../x"),
            _profile(version="1.0"),
            _profile(version="latest"),
            _profile(status="trusted"),
            _profile(transport="zigbee"),
            _profile(compatibility={**compatibility, "models": []}),
            _profile(compatibility={**compatibility, "platforms": ["ios"]}),
            _profile(evidence=[_evidence(kind="rumor")]),
            _profile(evidence=[_evidence(sha256="z" * 64)]),
            _profile(evidence=[_evidence(reviewed_by="")]),
            _profile(evidence=[_evidence(reviewed_at=0)]),
            _profile(evidence=[_evidence(reference=leaked)]),
            _profile(evidence=[{**_evidence(), "extra": 1}]),
            _profile(actions=[]),
            _profile(actions=[_actions()[0], _actions()[0]]),
            _with_action(0, access="admin"),
            _with_action(0, kind="string"),
            _with_action(0, kind="trigger"),
            _with_action(0, minimum=0, maximum=1, step=1),
            _with_action(0, label="<b>Estado</b>"),
            _with_action(0, target="lab/#"),
            _with_action(0, target="lab/+"),
            _with_action(0, target="lab/../otro"),
            _with_action(1, minimum=None),
            _with_action(1, minimum=100),
            _with_action(4, step=0),
            _with_action(0, script="x"),
        ]
        for index, profile in enumerate(cases):
            with self.subTest(case=index):
                error = self.assert_rejected("invalid_profile", self.panels.ProfileCatalog().add, profile)
                self.assertNotIn(leaked, str(error))

    def test_only_benign_actions_are_accepted(self) -> None:
        for changes in ({"safety": "hazardous"}, {"action": "shell"}, {"action": "device.exec"}):
            with self.subTest(changes=changes):
                self.assert_rejected(
                    "unsafe_action", self.panels.ProfileCatalog().add, _with_action(2, **changes),
                )


class AuthorizationContractTests(_Case):
    def test_grant_is_explicit_and_bounded(self) -> None:
        authority = self.authority()
        grant = authority.grant(_grant_spec())
        self.assertEqual(set(grant), set(GRANT_FIELDS))
        self.assertEqual((grant["granted_at"], grant["expires_at"]), (START, START + 600))
        self.assertEqual((grant["approved_by"], grant["max_uses"]), (OWNER, 10))
        self.assertNotEqual(authority.grant(_grant_spec())["grant_id"], grant["grant_id"])

    def test_human_approval_is_mandatory(self) -> None:
        for approved_by in ("", "   ", None, True):
            with self.subTest(approved_by=approved_by):
                self.assert_rejected(
                    "approval_required", self.authority().grant, _grant_spec(approved_by=approved_by),
                )

    def test_malformed_grants_are_rejected(self) -> None:
        missing = _grant_spec()
        del missing["ttl_seconds"]
        cases: list[Any] = [None, missing, _grant_spec(scope="*"), _grant_spec(device_id="*")]
        cases += [_grant_spec(ttl_seconds=value) for value in (0, True, 1.5, "600", 3_601)]
        cases += [_grant_spec(max_uses=value) for value in (0, True, None, 101)]
        cases += [_grant_spec(actions=value) for value in ([], ["power", "power"], ["*"], "power", None)]
        for index, spec in enumerate(cases):
            with self.subTest(case=index):
                self.assert_rejected("invalid_grant", self.authority().grant, spec)

    def test_consume_enforces_scope_uses_and_expiry(self) -> None:
        authority = self.authority()
        device = _device_id("ble")
        valid = (device, "lab.sensor.ble", VERSION, "power")
        grant = self.grant(authority, actions=["power"], max_uses=2)
        authority.consume(grant, *valid)
        for scope in (
            (_device_id("usb"), "lab.sensor.ble", VERSION, "power"),
            (device, "lab.sensor.usb", VERSION, "power"),
            (device, "lab.sensor.ble", "1.1.0", "power"),
            (device, "lab.sensor.ble", VERSION, "identify"),
        ):
            with self.subTest(scope=scope):
                self.assert_rejected("out_of_scope", authority.consume, grant, *scope)
        authority.consume(grant, *valid)
        self.assert_rejected("authorization_exhausted", authority.consume, grant, *valid)
        timed = self.grant(authority)
        self.now = START + 600
        authority.consume(timed, *valid)
        self.now += 1
        self.assert_rejected("authorization_expired", authority.consume, timed, *valid)
        revoked = self.grant(authority)
        authority.revoke(revoked)
        self.assert_rejected("authorization_revoked", authority.consume, revoked, *valid)

    def test_unknown_and_foreign_grants_do_not_exist(self) -> None:
        authority = self.authority()
        valid = (_device_id("ble"), "lab.sensor.ble", VERSION, "power")
        foreign = self.grant(self.authority())
        for grant_id in (None, "", "grant-inventado", 7, foreign):
            with self.subTest(grant_id=grant_id):
                self.assert_rejected("authorization_required", authority.consume, grant_id, *valid)
        self.assert_rejected("authorization_required", authority.revoke, "grant-inventado")

    def test_returned_grant_cannot_widen_the_scope(self) -> None:
        authority = self.authority()
        grant = authority.grant(_grant_spec(actions=["power"]))
        grant["actions"].append("identify")
        grant["expires_at"] += 10_000
        self.assert_rejected(
            "out_of_scope", authority.consume, grant["grant_id"], _device_id("ble"), "lab.sensor.ble", VERSION,
            "identify",
        )
        self.now = START + 601
        self.assert_rejected(
            "authorization_expired", authority.consume, grant["grant_id"], _device_id("ble"), "lab.sensor.ble",
            VERSION, "power",
        )


class BleContractTests(_Case):
    def test_benign_read_asks_permission_just_in_time(self) -> None:
        rig = self.ble_rig()
        self.assertEqual(rig.broker.requests, [])
        result = self.read(rig, "level")
        self.assertEqual(set(result), set(RESULT_FIELDS))
        self.assertEqual(result, self.result("ble", "level", "read", 42))
        self.assertEqual(rig.broker.requests, [("bluetooth.connect", "read:level")])
        self.assertIs(self.read(rig, "state")["value"], True)
        self.assertEqual(len(rig.broker.requests), 2)
        self.assertEqual(rig.link.calls, [
            ("read", _device_id("ble"), "lab/level"), ("read", _device_id("ble"), "lab/state"),
        ])

    def test_denied_permission_blocks_the_operation(self) -> None:
        for answer in (False, None, "yes", 1):
            rig = self.ble_rig(broker=_Broker(answer))
            grant = self.grant(rig.authority)
            with self.subTest(answer=answer):
                self.assert_rejected("permission_denied", self.read, rig, "level")
                self.assert_rejected(
                    "permission_denied", self.write, rig, "power", True, grant_id=grant, confirmed=True,
                )
                self.assertEqual(rig.link.calls, [])

    def test_authorized_write(self) -> None:
        rig = self.ble_rig()
        grant = self.grant(rig.authority)
        for action, value in (("power", True), ("identify", None), ("brightness", 55)):
            with self.subTest(action=action):
                result = self.write(rig, action, value, grant_id=grant, confirmed=True)
                self.assertEqual(result, self.result("ble", action, "write", value))
                self.assertEqual(rig.link.calls[-1], ("write", _device_id("ble"), f"lab/{action}", value))
                self.assertEqual(rig.broker.requests[-1], ("bluetooth.connect", f"write:{action}"))

    def test_unauthorized_writes_never_touch_the_device(self) -> None:
        rig = self.ble_rig()
        grant = self.grant(rig.authority)
        narrow = self.grant(rig.authority, actions=["identify"])
        revoked = self.grant(rig.authority)
        rig.authority.revoke(revoked)
        cases: tuple[tuple[str, dict[str, Any]], ...] = (
            ("confirmation_required", {}),
            ("confirmation_required", {"grant_id": grant}),
            ("confirmation_required", {"grant_id": grant, "confirmed": "yes"}),
            ("confirmation_required", {"grant_id": grant, "confirmed": 1}),
            ("authorization_required", {"confirmed": True}),
            ("authorization_required", {"confirmed": True, "grant_id": "grant-inventado"}),
            ("out_of_scope", {"confirmed": True, "grant_id": narrow}),
            ("authorization_revoked", {"confirmed": True, "grant_id": revoked}),
        )
        for reason, options in cases:
            with self.subTest(reason=reason, options=sorted(options)):
                self.assert_rejected(reason, self.write, rig, "power", True, **options)
        self.now = START + 601
        self.assert_rejected(
            "authorization_expired", self.write, rig, "power", True, grant_id=grant, confirmed=True,
        )
        self.assertEqual((rig.link.calls, rig.broker.requests), ([], []))

    def test_exhausted_grant_stops_writing(self) -> None:
        rig = self.ble_rig()
        grant = self.grant(rig.authority, max_uses=1)
        self.write(rig, "power", True, grant_id=grant, confirmed=True)
        self.assert_rejected(
            "authorization_exhausted", self.write, rig, "power", False, grant_id=grant, confirmed=True,
        )
        self.assertEqual(len(rig.link.calls), 1)

    def test_invalid_values_do_not_burn_the_grant(self) -> None:
        rig = self.ble_rig()
        grant = self.grant(rig.authority, max_uses=1)
        cases = [("brightness", value) for value in (101, -5, 57, True, "50", 50.0, None)]
        cases += [("power", 1), ("power", "on"), ("power", None), ("identify", True), ("identify", "reboot")]
        for action, value in cases:
            with self.subTest(action=action, value=value):
                self.assert_rejected(
                    "invalid_value", self.write, rig, action, value, grant_id=grant, confirmed=True,
                )
        self.assertEqual(rig.link.calls, [])
        self.write(rig, "brightness", 100, grant_id=grant, confirmed=True)
        self.assertEqual(len(rig.link.calls), 1)

    def test_actions_come_from_the_profile(self) -> None:
        rig = self.ble_rig()
        grant = self.grant(rig.authority)
        self.assert_rejected("unknown_action", self.read, rig, "reboot")
        self.assert_rejected("unknown_action", self.write, rig, "reboot", None, grant_id=grant, confirmed=True)
        self.assert_rejected("not_readable", self.read, rig, "power")
        self.assert_rejected("not_writable", self.write, rig, "level", 5, grant_id=grant, confirmed=True)
        self.assertEqual((rig.link.calls, rig.broker.requests), ([], []))

    def test_unverified_profile_or_foreign_device_is_blocked(self) -> None:
        rig = self.ble_rig()
        grant = self.grant(rig.authority)
        self.assert_rejected("device_not_authorized", self.read, rig, "level", ownership="third_party")
        self.assert_rejected("incompatible_device", self.read, rig, "level", "mqtt")
        rig.catalog.revoke("lab.sensor.ble", VERSION)
        self.assert_rejected("profile_not_verified", self.read, rig, "level")
        self.assert_rejected(
            "profile_not_verified", self.write, rig, "power", True, grant_id=grant, confirmed=True,
        )
        self.assertEqual((rig.link.calls, rig.broker.requests), ([], []))

    def test_device_values_are_validated(self) -> None:
        for action, value in (("level", 1_000), ("level", -1), ("level", "42"), ("level", True), ("level", 4.5),
                              ("state", 1), ("state", "<script>")):
            rig = self.ble_rig(link=_Link({f"lab/{action}": value}))
            with self.subTest(action=action, value=value):
                self.assert_rejected("invalid_reading", self.read, rig, action)

    def test_transport_errors_are_contained(self) -> None:
        rig = self.ble_rig(link=_Link(failing=True))
        grant = self.grant(rig.authority)
        for call, args, options in (
            (self.read, (rig, "level"), {}),
            (self.write, (rig, "power", True), {"grant_id": grant, "confirmed": True}),
        ):
            error = self.assert_rejected("transport_failed", call, *args, **options)
            self.assertNotIn("simulado", str(error))
            self.assertIsNone(error.__cause__)
            self.assertTrue(error.__suppress_context__)

    def test_never_pairs_or_captures(self) -> None:
        rig = self.ble_rig()
        self.read(rig, "level")
        self.write(rig, "power", True, grant_id=self.grant(rig.authority), confirmed=True)
        self.assertEqual(rig.link.forbidden, [])
        tree = ast.parse(Path(self.ble.__file__).read_text(encoding="utf-8"))
        used = {item.attr for item in ast.walk(tree) if isinstance(item, ast.Attribute)}
        used |= {item.name for item in ast.walk(tree) if isinstance(item, ast.FunctionDef)}
        self.assertFalse(used & set(self.ble.FORBIDDEN_OPERATIONS))


class IotContractTests(_Case):
    def test_local_reads_use_opaque_secrets(self) -> None:
        for transport in IOT_TRANSPORTS:
            rig = self.iot_rig()
            connection = _connection(transport)
            with self.subTest(transport=transport):
                self.assertEqual(rig.vault.resolved, [])
                result = self.read(rig, "level", transport)
                self.assertEqual(result, self.result(transport, "level", "read", 42))
                secret_ref = connection["secret_ref"]
                self.assertEqual(rig.vault.resolved, [secret_ref] if secret_ref else [])
                self.assertEqual(rig.links[transport].calls, [(
                    "read", _device_id(transport), "lab/level", connection["endpoint"],
                    FAKE_CREDENTIAL if secret_ref else None,
                )])
                self.assertNotIn(FAKE_CREDENTIAL, json.dumps(result))

    def test_authorized_write_per_transport(self) -> None:
        for transport in IOT_TRANSPORTS:
            rig = self.iot_rig()
            connection = _connection(transport)
            grant = self.grant(rig.authority, transport)
            with self.subTest(transport=transport):
                result = self.write(rig, "brightness", 25, transport, grant_id=grant, confirmed=True)
                self.assertEqual(result, self.result(transport, "brightness", "write", 25))
                self.assertEqual(rig.links[transport].calls, [(
                    "write", _device_id(transport), "lab/brightness", 25, connection["endpoint"],
                    FAKE_CREDENTIAL if connection["secret_ref"] else None,
                )])

    def test_rejected_writes_touch_neither_secrets_nor_device(self) -> None:
        rig = self.iot_rig()
        grant = self.grant(rig.authority, "mqtt")
        other = self.grant(rig.authority, "usb")
        for reason, value, options in (
            ("confirmation_required", True, {"grant_id": grant}),
            ("authorization_required", True, {"confirmed": True}),
            ("out_of_scope", True, {"confirmed": True, "grant_id": other}),
            ("invalid_value", "on", {"confirmed": True, "grant_id": grant}),
        ):
            with self.subTest(reason=reason):
                self.assert_rejected(reason, self.write, rig, "power", value, "mqtt", **options)
        self.assertEqual(rig.vault.resolved, [])
        self.assertEqual(rig.links["mqtt"].calls, [])

    def test_plaintext_credentials_are_rejected(self) -> None:
        rig = self.iot_rig(register=False)
        device = _device_id("mqtt")
        for key in CREDENTIAL_KEYS:
            with self.subTest(key=key):
                error = self.assert_rejected(
                    "plaintext_credentials", rig.adapter.register, device,
                    {**_connection("mqtt"), key: FAKE_CREDENTIAL},
                )
                self.assertNotIn(FAKE_CREDENTIAL, str(error))
        for endpoint in ("mqtts://persona" + ":clave@192.168.50.10:8883", "mqtts://persona" + "@broker.local"):
            with self.subTest(endpoint=endpoint):
                self.assert_rejected(
                    "plaintext_credentials", rig.adapter.register, device, _connection("mqtt", endpoint=endpoint),
                )
        for secret_ref in (FAKE_CREDENTIAL, "secret://", "secret://../x", "env:CLAVE", "secret://a\n", 7):
            with self.subTest(secret_ref=secret_ref):
                error = self.assert_rejected(
                    "invalid_secret_ref", rig.adapter.register, device,
                    _connection("mqtt", secret_ref=secret_ref),
                )
                self.assertNotIn(FAKE_CREDENTIAL, str(error))

    def test_only_local_encrypted_endpoints(self) -> None:
        rig = self.iot_rig(register=False)
        cases: dict[str, tuple[Any, ...]] = {
            "mqtt": (
                None, "", "mqtt://192.168.50.10:1883", "https://192.168.50.10", "mqtts://8.8.8.8:8883",
                "mqtts://broker.example.com", "mqtts://192.168.50.10.example.com", "mqtts://broker.local.example.com",
                "mqtts://192.168.50.10:99999", "mqtts://192.168.50.10:8883?clave=x",
                "mqtts://192.168.50.10:8883#x", 7,
            ),
            "official_api": ("http://hub.local/api", "https://api.example.com", "https://[2001:4860::1]/api"),
            "usb": ("https://hub.local/api",),
            "nfc": ("mqtts://192.168.50.10",),
        }
        for transport, endpoints in cases.items():
            for endpoint in endpoints:
                with self.subTest(transport=transport, endpoint=endpoint):
                    self.assert_rejected(
                        "invalid_endpoint", rig.adapter.register, _device_id(transport),
                        _connection(transport, endpoint=endpoint),
                    )
        for transport, endpoint in (
            ("mqtt", "mqtts://127.0.0.1:8883"), ("mqtt", "mqtts://[fd00:50::10]:8883"),
            ("mqtt", "mqtts://broker.local"), ("official_api", "https://10.0.0.5/api"),
        ):
            with self.subTest(valid=endpoint):
                connection = _connection(transport, endpoint=endpoint)
                self.assertEqual(rig.adapter.register(_device_id(transport), connection), connection)

    def test_malformed_connections_are_rejected(self) -> None:
        rig = self.iot_rig(register=False)
        missing = _connection("mqtt")
        del missing["secret_ref"]
        for connection in (None, missing, {**_connection("mqtt"), "transport": "ble"},
                           {**_connection("mqtt"), "transport": "zigbee"}, {**_connection("mqtt"), "script": "x"}):
            with self.subTest(connection=connection):
                self.assert_rejected(
                    "invalid_connection", rig.adapter.register, _device_id("mqtt"), connection,
                )
        self.assert_rejected("invalid_connection", rig.adapter.register, "dev-x", _connection("mqtt"))

    def test_registered_connection_is_copied(self) -> None:
        rig = self.iot_rig(register=False)
        connection = _connection("mqtt", secret_ref=None)
        stored = rig.adapter.register(_device_id("mqtt"), connection)
        connection["endpoint"] = "mqtts://8.8.8.8:8883"
        stored["endpoint"] = "mqtts://8.8.4.4:8883"
        self.read(rig, "level", "mqtt")
        self.assertEqual(rig.links["mqtt"].calls[0][3], "mqtts://192.168.50.10:8883")
        self.assertEqual(rig.vault.resolved, [])

    def test_missing_resources_are_reported(self) -> None:
        rig = self.iot_rig(register=False)
        self.assert_rejected("invalid_connection", self.read, rig, "level", "mqtt")
        rig.adapter.register(_device_id("usb"), _connection("mqtt"))
        self.assert_rejected("invalid_connection", self.read, rig, "level", "usb")
        bare = self.iot_rig(links={})
        grant = self.grant(bare.authority, "mqtt", max_uses=1)
        self.assert_rejected("transport_unavailable", self.read, bare, "level", "mqtt")
        self.assert_rejected(
            "transport_unavailable", self.write, bare, "power", True, "mqtt", grant_id=grant, confirmed=True,
        )
        bare.authority.consume(grant, _device_id("mqtt"), "lab.sensor.mqtt", VERSION, "power")
        self.assertEqual(bare.vault.resolved, [])
        for vault in (_Vault(error=KeyError(FAKE_CREDENTIAL)), _Vault(answer=None), _Vault(answer="")):
            broken = self.iot_rig(vault=vault)
            with self.subTest(answer=vault.answer):
                error = self.assert_rejected("secret_unavailable", self.read, broken, "level", "mqtt")
                self.assertNotIn(FAKE_CREDENTIAL, str(error))
                self.assertEqual(broken.links["mqtt"].calls, [])

    def test_profiles_and_actions_are_enforced(self) -> None:
        rig = self.iot_rig()
        self.assert_rejected("incompatible_device", self.read, rig, "level", "ble")
        self.assert_rejected("device_not_authorized", self.read, rig, "level", "mqtt", ownership="third_party")
        self.assert_rejected("unknown_action", self.read, rig, "reboot", "mqtt")
        self.assert_rejected("not_readable", self.read, rig, "power", "mqtt")
        self.assert_rejected("not_writable", self.write, rig, "level", 5, "mqtt", confirmed=True)
        rig.catalog.revoke("lab.sensor.mqtt", VERSION)
        self.assert_rejected("profile_not_verified", self.read, rig, "level", "mqtt")
        self.assertEqual((rig.vault.resolved, rig.links["mqtt"].calls), ([], []))

    def test_readings_are_validated(self) -> None:
        links = {"mqtt": _IotLink({"lab/level": FAKE_CREDENTIAL})}
        rig = self.iot_rig(links=links)
        error = self.assert_rejected("invalid_reading", self.read, rig, "level", "mqtt")
        self.assertNotIn(FAKE_CREDENTIAL, str(error))

    def test_transport_errors_never_leak_the_credential(self) -> None:
        links = {"mqtt": _IotLink(error=OSError(FAKE_CREDENTIAL))}
        rig = self.iot_rig(links=links)
        error = self.assert_rejected("transport_failed", self.read, rig, "level", "mqtt")
        self.assertNotIn(FAKE_CREDENTIAL, str(error))
        self.assertIsNone(error.__cause__)
        self.assertTrue(error.__suppress_context__)


class PanelContractTests(_Case):
    def check(self, reason: str, panel: Any, **device: Any) -> Any:
        return self.assert_rejected(reason, self.panels.validate_panel, panel, self.catalog(), _device(**device))

    def test_valid_panel_is_accepted_without_side_effects(self) -> None:
        panel = _panel()
        validated = self.panels.validate_panel(panel, self.catalog(), _device())
        self.assertEqual(validated, _panel())
        validated["widgets"].clear()
        self.assertEqual(panel, _panel())

    def test_every_schema_violation_has_a_reason(self) -> None:
        catalog = self.catalog()
        for name, reason, panel in _invalid_panels():
            with self.subTest(vector=name):
                self.assert_rejected(reason, self.panels.validate_panel, panel, catalog, _device())

    def test_scripts_are_rejected(self) -> None:
        self.check("dynamic_code", {**_panel(), "script": "alert(1)"})
        self.check("dynamic_code", _changed(("widgets", 2, "on_click"), "rm"))
        self.check("dynamic_code", _changed(("allow_dynamic_code",), True))
        self.check("dynamic_code", _changed(("widgets", 3, "action"), "eval"))
        self.check("dynamic_code", _changed(("widgets", 0, "label"), "<img src=x>"))
        self.check("dynamic_code", _changed(("widgets", 0, "options"), [{"deep": {"shell": "id"}}]))

    def test_unknown_widgets_are_rejected(self) -> None:
        self.check("widget_not_allowed", _changed(("widgets", 0, "type"), "iframe"))

    def test_panel_needs_a_verified_compatible_profile(self) -> None:
        self.check("unknown_profile", _changed(("profile", "version"), "9.9.9"))
        self.check("incompatible_device", _panel(), firmware="9.0.0")
        self.check("device_not_authorized", _panel(), ownership="third_party")
        self.check("out_of_scope", _changed(("device_id",), _device_id("usb")))
        draft = self.panels.ProfileCatalog()
        draft.add(_profile(status="draft"))
        self.assert_rejected("profile_not_verified", self.panels.validate_panel, _panel(), draft, _device())

    def test_actions_and_widgets_match_the_profile(self) -> None:
        self.check("unknown_action", _changed(("widgets", 3, "action"), "reboot"))
        for index, action in ((2, "level"), (0, "power"), (3, "power"), (1, "state"), (1, "brightness")):
            with self.subTest(widget=index, action=action):
                self.check("widget_mismatch", _changed(("widgets", index, "action"), action))
        self.check("invalid_panel", _changed(("widgets", 1, "widget_id"), "state"))

    def test_slider_stays_within_the_profile(self) -> None:
        def slider(minimum: int, maximum: int, step: int) -> dict[str, Any]:
            panel = _panel()
            panel["widgets"][4].update(minimum=minimum, maximum=maximum, step=step)
            return panel

        for bounds in ((-5, 100, 5), (0, 105, 5), (0, 100, 1), (3, 53, 5), (50, 50, 5), (60, 10, 5), (0, 100, 30)):
            with self.subTest(bounds=bounds):
                self.check("bounds_exceeded", slider(*bounds))
        narrow = slider(10, 50, 10)
        self.assertEqual(self.panels.validate_panel(narrow, self.catalog(), _device()), narrow)

    def test_parse_panel_is_strict(self) -> None:
        catalog = self.catalog()
        text = json.dumps(_panel())
        self.assertEqual(self.panels.parse_panel(text, catalog, _device()), _panel())
        cases: tuple[Any, ...] = (
            None, b"{}", "", "{", "[" * 60_000,
            '{"allow_dynamic_code": true, ' + text[1:],
            text.replace('"step": 5', '"step": NaN'),
            " " * CONSTANTS["panels"]["MAX_PANEL_BYTES"] + text,
        )
        for index, case in enumerate(cases):
            with self.subTest(case=index):
                self.assert_rejected("invalid_panel", self.panels.parse_panel, case, catalog, _device())
        self.assert_rejected(
            "dynamic_code", self.panels.parse_panel, json.dumps({**_panel(), "script": "x"}), catalog, _device(),
        )

    def test_generator_builds_a_valid_deterministic_panel(self) -> None:
        catalog = self.catalog()
        schema = json.loads(PANEL_SCHEMA.read_text(encoding="utf-8"))
        for transport in TRANSPORTS:
            args = (catalog, _device(transport), f"lab.sensor.{transport}", VERSION, "Sensor de laboratorio")
            with self.subTest(transport=transport):
                panel = self.panels.generate_panel(*args)
                self.assertTrue(_matches(panel, schema, schema))
                self.assertEqual(self.panels.validate_panel(panel, catalog, _device(transport)), panel)
                self.assertEqual({**panel, "panel_id": "panel.lab"}, _panel(transport))
                self.assertEqual(self.panels.generate_panel(*args), panel)

    def test_generator_rejects_unsafe_input(self) -> None:
        self.assert_rejected(
            "dynamic_code", self.panels.generate_panel, self.catalog(), _device(), "lab.sensor.ble", VERSION,
            "<script>",
        )
        draft = self.panels.ProfileCatalog()
        draft.add(_profile(status="draft"))
        self.assert_rejected(
            "profile_not_verified", self.panels.generate_panel, draft, _device(), "lab.sensor.ble", VERSION, "Panel",
        )

    def run_widget(self, rig: SimpleNamespace, widget_id: str, panel: Any = None, transport: str = "ble",
                   **options: Any) -> Any:
        return self.panels.run_widget(
            _panel(transport) if panel is None else panel, widget_id, rig.adapter, rig.catalog, _device(transport),
            **options,
        )

    def test_run_widget_goes_through_the_adapter(self) -> None:
        rig = self.ble_rig()
        self.assertEqual(self.run_widget(rig, "level"), self.result("ble", "level", "read", 42))
        self.assert_rejected("confirmation_required", self.run_widget, rig, "power", value=True)
        self.assert_rejected("authorization_required", self.run_widget, rig, "power", value=True, confirmed=True)
        grant = self.grant(rig.authority)
        result = self.run_widget(rig, "power", value=True, grant_id=grant, confirmed=True)
        self.assertEqual(result, self.result("ble", "power", "write", True))
        other = self.iot_rig()
        self.assertEqual(
            self.run_widget(other, "level", transport="mqtt"), self.result("mqtt", "level", "read", 42),
        )

    def test_run_widget_honors_panel_limits(self) -> None:
        rig = self.ble_rig()
        panel = _panel()
        panel["widgets"][4].update(minimum=10, maximum=50, step=10)
        grant = self.grant(rig.authority, max_uses=1)
        for value in (0, 15, 60, None, "20"):
            with self.subTest(value=value):
                self.assert_rejected(
                    "invalid_value", self.run_widget, rig, "brightness", panel, value=value, grant_id=grant,
                    confirmed=True,
                )
        self.assert_rejected("invalid_value", self.run_widget, rig, "level", value=1)
        self.assertEqual(rig.link.calls, [])
        result = self.run_widget(rig, "brightness", panel, value=20, grant_id=grant, confirmed=True)
        self.assertEqual(result["value"], 20)

    def test_run_widget_validates_the_panel_first(self) -> None:
        rig = self.ble_rig()
        self.assert_rejected("unknown_widget", self.run_widget, rig, "reboot")
        self.assert_rejected("dynamic_code", self.run_widget, rig, "level", {**_panel(), "script": "x"})
        self.assertEqual((rig.link.calls, rig.broker.requests), ([], []))


if __name__ == "__main__":
    unittest.main()
