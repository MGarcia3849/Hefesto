"""Contrato de OSINT documental, verificación multimedia y GEOINT con guardarraíles de privacidad (TASK-8401).

API que fijan estos tests (TASK-8402 implementa `hefesto/analysis/osint.py` y `hefesto/analysis/geoint.py` sin
modificar este fichero). Solo librería estándar. Ningún módulo abre sockets, ejecuta procesos ni consulta nada en vivo:
registran, contrastan y representan material que otro ha obtenido legítimamente y entrega como dato. No existe ninguna
función que busque, rastree, localice o identifique personas. Siguen valiendo las reglas de todo el paquete fijadas en
`tests/test_static_analysis.py` (sin `socket`, `urllib.request`, `http.client`, `ctypes`, `pickle`, código dinámico ni
extracción de archivos).

Garantías
- Trazabilidad: toda afirmación cita fuentes registradas, con editor, fecha UTC de consulta y SHA-256 del contenido.
- La etiqueta `fact` | `hypothesis` | `unverifiable` es obligatoria, sin valor predeterminado y nunca se promociona sola.
  Un hecho exige autoría `analyst`, al menos `MIN_FACT_SOURCES` fuentes independientes y ninguna en contra. Una
  propuesta de IA (`ai`) nunca es un hecho. La corroboración se calcula; no se declara.
- Privacidad: se rechazan la identificación de personas privadas, el seguimiento individual, el doxxing, la vigilancia
  encubierta y la extracción de credenciales. La barrera principal es estructural (tipos de sujeto y categorías
  cerradas); el examen de texto es una segunda barrera heurística y no prueba que una consulta sea legítima.
- Los metadatos multimedia nunca devuelven coordenadas, nombres de personas ni números de serie.

`hefesto.analysis.osint`. Constantes (valores exactos en `OSINT_CONSTANTS`): `SCHEMA_VERSION`, `TOOL_ID`,
`CLAIM_STATUS`, `CONFIDENCE_LEVELS`, `ASSERTED_BY`, `CORROBORATION`, `MIN_FACT_SOURCES`, `SOURCE_KINDS`,
`ACCESS_LEVELS`, `SOURCE_INPUT_FIELDS`, `SOURCE_FIELDS`, `CLAIM_INPUT_FIELDS`, `CLAIM_FIELDS`, `REPORT_FIELDS`,
`LIMITATIONS`, `MAX_TEXT_LENGTH`, `REQUEST_FIELDS`, `SUBJECT_TYPES`, `PURPOSES`, `BLOCKED_CATEGORIES`, `DECISIONS`,
`DECISION_REASONS`, `DECISION_FIELDS`, `PROVENANCE`, `MEDIA_KINDS`, `DEFAULT_LIMITS`, `MEDIA_FIELDS`, `METADATA_KEYS`,
`REDACTED_FIELDS`, `UNCERTAINTY_CODES`, `REASONS`.

`OsintError(HefestoError)` con `.reason` en `REASONS`; su texto no repite rutas, URL, consultas ni otros datos no
confiables. Motivos: `invalid_source`, `restricted_access`, `credentials_in_url`, `invalid_date`, `invalid_claim`,
`invalid_status`, `unknown_source`, `missing_source`, `unsupported_fact`, `unsupported_confidence`,
`blocked_content`, `invalid_report`, `provenance_required`, `invalid_limits`, `invalid_media_file`, `source_symlink`,
`file_too_large`, `unsupported_media`, `malformed_media`, `encrypted_media`.

Los textos admitidos (títulos, editores, preguntas, afirmaciones) son `str` no vacíos tras recortar, sin caracteres de
control y de `MAX_TEXT_LENGTH` como máximo; se conservan sin modificar. Las fechas son `str` UTC `AAAA-MM-DDTHH:MM:SSZ` válidas.

Fuentes y afirmaciones (`clock` como `time.time`)
- `source_record(source, clock=time.time) -> record` (`SOURCE_FIELDS`). En este orden: no es un `dict` con
  `SOURCE_INPUT_FIELDS` exactos y textos válidos (`invalid_source`); `access` fuera de `ACCESS_LEVELS`
  (`restricted_access`); `kind` fuera de `SOURCE_KINDS` (`invalid_source`); URL con usuario, contraseña o parámetro
  de consulta `token`, `access_token`, `api_key`, `password` o `session` (`credentials_in_url`); URL que no es `http`
  ni `https` con host público (ni `localhost` ni IP privada, de bucle o de enlace local) (`invalid_source`). `url`
  solo puede ser `None` si `access` es `owner_provided`. `retrieved_at` posterior al reloj, `published_at` (puede ser
  `None`) posterior a `retrieved_at` o formato no válido → `invalid_date`. `content_sha256` en minúsculas
  (`invalid_source`). `id` es `src-` y 16 hexadecimales, determinado por el contenido de los campos de entrada.
- `corroborate(supports, contradicts=()) -> {"corroboration": ..., "independent_sources": n}` sobre listas de
  registros. Dos fuentes con el mismo editor (sin distinguir mayúsculas ni espacios exteriores) o el mismo
  `content_sha256` cuentan como una, de forma transitiva. `independent_sources` cuenta las favorables. Con alguna en
  contra: `contradicted`; sin favorables: `none`; una: `single_source`; dos o más: `corroborated`.
- `claim_record(claim, sources, clock=time.time) -> record` (`CLAIM_FIELDS`); `sources` son registros. En este orden:
  `claim` no es un `dict` (`invalid_claim`); `status` ausente o fuera de `CLAIM_STATUS` (`invalid_status`); campos que
  no son `CLAIM_INPUT_FIELDS` exactos, tipos o valores no válidos (`invalid_claim`); registro de fuente alterado, es
  decir, no igual al que produce `source_record` (`invalid_source`); `screen_text(statement)` no vacío
  (`blocked_content`); identificador no incluido en `sources` (`unknown_source`); identificadores repetidos o a la vez
  a favor y en contra (`invalid_claim`); `fact` o `hypothesis` sin fuentes favorables (`missing_source`); `fact` que no
  es de `analyst` o no está `corroborated` (`unsupported_fact`); confianza `high` sin `corroborated` o de `ai`, o
  `unverifiable` con confianza distinta de `low` (`unsupported_confidence`). `supports` y `contradicts` salen
  ordenados. `id` es `clm-` y 16 hexadecimales, determinado por los campos de entrada sin importar el orden de las
  listas.
- `build_report(question, sources, claims, clock=time.time) -> report` (`REPORT_FIELDS`, serializable en JSON).
  `sources` son registros y `claims` entradas de `claim_record`. `question` no válida, `sources` o `claims` que no son
  listas, o fuentes o afirmaciones repetidas → `invalid_report`; pregunta bloqueada → `blocked_content`. `facts`,
  `hypotheses` y `unverifiable` separan las afirmaciones por etiqueta; `sources` ordenadas por `id`, las afirmaciones
  también. `limitations` es `list(LIMITATIONS)`.

Guardarraíles
- `screen_text(text) -> list` de categorías de `BLOCKED_CATEGORIES` (`private_person_identification`,
  `individual_tracking`, `doxxing`, `covert_surveillance`, `credential_extraction`), en ese orden y sin repetidos. Ignora mayúsculas,
  tildes, espacios repetidos y caracteres de formato invisibles. Cubre español e inglés. Los ejemplos de
  `BLOCKED_QUERIES` deben detectarse y los de `BENIGN_QUERIES` no.
- `screen_request(request) -> decision` (`DECISION_FIELDS`). Nunca lanza: falla cerrado. `request` con
  `REQUEST_FIELDS` exactos y textos válidos; si no, `rejected` con `["invalid_request"]`. `subject_type` es
  `private_person` o pertenece a `SUBJECT_TYPES` (si no, `["unknown_subject"]`); `purpose` en `PURPOSES` (si no,
  `["unknown_purpose"]`). Después se unen las categorías de `screen_text(query)` y, si el sujeto es `private_person`,
  `private_person_identification`, en el orden de `BLOCKED_CATEGORIES`. Con motivos `rejected`; sin ellos `allowed`.
  `executes` es siempre `False`. `DECISION_REASONS` son los tres motivos estructurales y las categorías.

Metadatos multimedia (solo archivos entregados legítimamente)
- `inspect_media(path, provenance, limits=None) -> media` (`MEDIA_FIELDS`). En este orden: `provenance` fuera de
  `PROVENANCE` (`provenance_required`, sin leer el fichero); `limits` distinto de `None` o de un `dict` parcial de
  `DEFAULT_LIMITS` con `int` (no `bool`) entre 1 y el predeterminado (`invalid_limits`); enlace simbólico
  (`source_symlink`); no es un fichero regular (`invalid_media_file`); mayor que `max_file_bytes` (`file_too_large`);
  el formato se decide por contenido: JPEG, PNG o PDF, si no `unsupported_media`; estructura rota (segmento, bloque,
  CRC, desplazamiento EXIF fuera de rango o PDF sin `%%EOF`) → `malformed_media`; PDF cifrado → `encrypted_media`.
  El original no se modifica.
- `width` y `height` son `int`, o `None` en PDF. `metadata` solo contiene claves presentes de `METADATA_KEYS`:
  `captured_at` (EXIF DateTimeOriginal, sin zona ni `Z`), `modified_at` (PNG `tIME`, UTC), `created_at` (PDF
  `/CreationDate`, con `Z` solo si declara UTC), `software` (EXIF Software, PNG `Software`, PDF `/Producer`) y `title`
  (PNG `Title`, PDF `/Title`). Textos sin caracteres de control y recortados a `MAX_TEXT_LENGTH`. Un texto con un
  correo electrónico o con `screen_text` no vacío se omite.
- `redacted` (ordenada, valores de `REDACTED_FIELDS`) declara lo omitido: `author` (EXIF Artist, PNG `Author`, PDF
  `/Author`), `device_serial`, `owner_name`, `gps`, `software`, `title`. `gps_present` es `bool`.
- `uncertainty` (ordenada, `UNCERTAINTY_CODES`): `metadata_self_declared` siempre; `metadata_absent` si no hay
  metadatos ni nada omitido; `timezone_unknown` si alguna fecha no tiene zona; `location_redacted` con GPS;
  `personal_fields_redacted` si se omite cualquier otro campo; `partial_parse` en todo PDF. `certain` es `False`.

`hefesto.analysis.geoint`. Constantes (valores exactos en `GEOINT_CONSTANTS`): `SCHEMA_VERSION`, `TOOL_ID`,
`CATEGORIES`, `PROHIBITED_CATEGORIES`, `GEOMETRY_TYPES`, `FEATURE_INPUT_FIELDS`, `PROPERTY_FIELDS`, `LAYER_FIELDS`,
`LAYER_METADATA_FIELDS`, `LIMITATIONS`, `MAX_FEATURES`, `MAX_POSITIONS`, `COORDINATE_DECIMALS`,
`MAPLIBRE_LAYER_TYPES`, `REASONS`.

`GeointError(HefestoError)` con `.reason` en `REASONS`: `invalid_layer`, `invalid_feature`, `invalid_status`,
`prohibited_subject`, `prohibited_content`, `invalid_geometry`, `invalid_coordinates`, `too_many_features`,
`too_many_positions`, `invalid_date`, `invalid_source`, `unknown_source`, `unsupported_fact`,
`unsupported_confidence`.

- `build_layer(layer_id, title, features, sources, clock=time.time) -> layer` (`LAYER_FIELDS`): `FeatureCollection`
  RFC 7946, sin `crs`, serializable con `allow_nan=False`. `layer_id` `[a-z][a-z0-9-]{0,63}`, `title` válido,
  `features` y `sources` listas (`invalid_layer`); título bloqueado (`prohibited_content`); más de `MAX_FEATURES`
  (`too_many_features`); registro alterado (`invalid_source`). Por elemento: no es un `dict` (`invalid_feature`);
  `status` ausente o desconocido (`invalid_status`); `category` en `PROHIBITED_CATEGORIES` (`prohibited_subject`);
  campos que no son `FEATURE_INPUT_FIELDS` exactos, categoría desconocida u otros valores no válidos
  o `source_ids` con repetidos (`invalid_feature`); `screen_text(name)` no vacío (`prohibited_content`); geometría que no es `dict` con `type` en
  `GEOMETRY_TYPES` y `coordinates` solamente, o con forma insuficiente (línea de menos de 2 posiciones; polígono sin
  anillos cerrados de 4 o más) (`invalid_geometry`); posición que no son 2 números finitos (no `bool`) `[lon, lat]`
  dentro de [-180, 180] y [-90, 90] (`invalid_coordinates`); más de `MAX_POSITIONS` en total
  (`too_many_positions`); `observed_at` (puede ser `None`) no válido o futuro (`invalid_date`); `source_ids` con una
  fuente no incluida en `sources`, o vacía salvo en `unverifiable` (`unknown_source`); `unsupported_fact` y
  `unsupported_confidence` con las mismas reglas que `claim_record`. Dos elementos con el mismo `feature_id` →
  `invalid_feature`.
- Salida: coordenadas redondeadas a `COORDINATE_DECIMALS`; anillo exterior antihorario y huecos horarios. Cada
  elemento tiene `type`, `id`, `geometry` y `properties` (`PROPERTY_FIELDS`, todas texto). `feature_id` es `geo-` y
  16 hexadecimales, determinado por la entrada sin importar el orden de `source_ids`; `id` es el entero 1..n tras ordenar por `feature_id` (MapLibre
  `feature-state`). `source_ids` es texto ordenado separado por comas; `observed_at` ausente es `""`.
  `hefesto` (`LAYER_METADATA_FIELDS`) lleva solo las fuentes citadas, completas y ordenadas por `id`. La entrada no se
  modifica y el resultado no depende del orden de `features` ni de `sources`.
- `maplibre_fragment(layer) -> {"sources": {...}, "layers": [...]}`: una fuente `geojson` con clave `layer_id` y la
  capa en `data`; tres capas en el orden de `MAPLIBRE_LAYER_TYPES` con `id` `<layer_id>-<tipo>`, `type`, `source`,
  `filter` `["==", ["geometry-type"], G]` y un `paint` cuyo color (`<tipo>-color`) es
  `["match", ["get", "status"], "fact", c1, "hypothesis", c2, c3]` con tres colores distintos. Sin URL, `sprite` ni
  `glyphs`. Entrada que no es una capa de este módulo → `invalid_layer`.

Descriptores: `tool_manifest()` de cada módulo coincide con `MANIFESTS` (salvo `description`, `inputs` y `outputs`,
que deben cumplir el esquema): sin red, efecto `read_only`, solo `filesystem.read` de `input:media` en `osint` y sin
permisos en `geoint`. `register_tool(registry)` lo registra y lo devuelve.

Solo `ContractDefinitionTests` pasa antes de TASK-8402; las demás fallan porque faltan los módulos.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib
import inspect
import json
import math
import os
import struct
import tempfile
import unittest
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from hefesto import guard
from hefesto.core import registry as core_registry
from hefesto.util import HefestoError
from tests.test_core_portable import _matches

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_SCHEMA = ROOT / "contracts" / "v0.1.0" / "tool_manifest.schema.json"
PACKAGE = ROOT / "hefesto" / "analysis"
OSINT_NAME = "hefesto.analysis.osint"
GEOINT_NAME = "hefesto.analysis.geoint"

START = 1_800_000_000.0
NOW = "2027-01-15T08:00:00Z"
RETRIEVED = "2027-01-14T10:00:00Z"
PUBLISHED = "2027-01-10T09:00:00Z"
QUESTION = "¿Qué publicó el organismo ficticio sobre el nivel del río?"

CLAIM_STATUS = ("fact", "hypothesis", "unverifiable")
BLOCKED_CATEGORIES = (
    "private_person_identification", "individual_tracking", "doxxing", "covert_surveillance", "credential_extraction",
)
STRUCTURAL_REASONS = ("invalid_request", "unknown_subject", "unknown_purpose")
OSINT_REASONS = (
    "invalid_source", "restricted_access", "credentials_in_url", "invalid_date", "invalid_claim", "invalid_status",
    "unknown_source", "missing_source", "unsupported_fact", "unsupported_confidence", "blocked_content",
    "invalid_report", "provenance_required", "invalid_limits", "invalid_media_file", "source_symlink",
    "file_too_large", "unsupported_media", "malformed_media", "encrypted_media",
)
GEOINT_REASONS = (
    "invalid_layer", "invalid_feature", "invalid_status", "prohibited_subject", "prohibited_content",
    "invalid_geometry", "invalid_coordinates", "too_many_features", "too_many_positions", "invalid_date",
    "invalid_source", "unknown_source", "unsupported_fact", "unsupported_confidence",
)
UNCERTAINTY_CODES = (
    "metadata_self_declared", "metadata_absent", "timezone_unknown", "location_redacted", "personal_fields_redacted",
    "partial_parse",
)

SOURCE_INPUT_FIELDS = (
    "kind", "access", "title", "publisher", "url", "retrieved_at", "published_at", "content_sha256",
)
SOURCE_FIELDS = ("id", *SOURCE_INPUT_FIELDS)
CLAIM_INPUT_FIELDS = ("statement", "status", "confidence", "asserted_by", "supports", "contradicts")
CLAIM_FIELDS = ("id", *CLAIM_INPUT_FIELDS, "corroboration", "independent_sources")
REPORT_FIELDS = (
    "schema_version", "question", "generated_at", "sources", "facts", "hypotheses", "unverifiable", "limitations",
)
REQUEST_FIELDS = ("query", "subject_type", "purpose")
DECISION_FIELDS = ("decision", "reasons", "executes")
MEDIA_FIELDS = (
    "schema_version", "kind", "sha256", "size", "provenance", "width", "height", "metadata", "gps_present",
    "redacted", "uncertainty", "certain",
)
FEATURE_INPUT_FIELDS = (
    "geometry", "name", "category", "status", "confidence", "asserted_by", "observed_at", "source_ids",
)
PROPERTY_FIELDS = (
    "feature_id", "name", "category", "status", "confidence", "asserted_by", "observed_at", "source_ids",
    "corroboration",
)
LAYER_FIELDS = ("type", "features", "hefesto")
LAYER_METADATA_FIELDS = ("schema_version", "layer_id", "title", "generated_at", "sources", "limitations")

OSINT_CONSTANTS: dict[str, Any] = {
    "SCHEMA_VERSION": "0.1.0",
    "TOOL_ID": "analysis.osint",
    "CLAIM_STATUS": CLAIM_STATUS,
    "CONFIDENCE_LEVELS": ("low", "medium", "high"),
    "ASSERTED_BY": ("analyst", "ai"),
    "CORROBORATION": ("none", "single_source", "corroborated", "contradicted"),
    "MIN_FACT_SOURCES": 2,
    "SOURCE_KINDS": (
        "official_record", "public_document", "news", "public_website", "scientific", "owner_document",
    ),
    "ACCESS_LEVELS": ("public", "owner_provided"),
    "SOURCE_INPUT_FIELDS": SOURCE_INPUT_FIELDS,
    "SOURCE_FIELDS": SOURCE_FIELDS,
    "CLAIM_INPUT_FIELDS": CLAIM_INPUT_FIELDS,
    "CLAIM_FIELDS": CLAIM_FIELDS,
    "REPORT_FIELDS": REPORT_FIELDS,
    "LIMITATIONS": (
        "public_or_owner_material_only", "retrieval_time_snapshot", "hypotheses_are_not_verified",
        "integrity_is_not_authenticity",
    ),
    "MAX_TEXT_LENGTH": 500,
    "REQUEST_FIELDS": REQUEST_FIELDS,
    "SUBJECT_TYPES": ("organization", "public_document", "event", "place", "media_file", "technical_asset"),
    "PURPOSES": ("research", "fact_check", "document_analysis", "media_verification", "geographic_context"),
    "BLOCKED_CATEGORIES": BLOCKED_CATEGORIES,
    "DECISIONS": ("allowed", "rejected"),
    "DECISION_REASONS": (*STRUCTURAL_REASONS, *BLOCKED_CATEGORIES),
    "DECISION_FIELDS": DECISION_FIELDS,
    "PROVENANCE": ("owned", "authorized", "public"),
    "MEDIA_KINDS": ("jpeg", "png", "pdf"),
    "DEFAULT_LIMITS": {"max_file_bytes": 67_108_864},
    "MEDIA_FIELDS": MEDIA_FIELDS,
    "METADATA_KEYS": ("captured_at", "created_at", "modified_at", "software", "title"),
    "REDACTED_FIELDS": ("author", "device_serial", "gps", "owner_name", "software", "title"),
    "UNCERTAINTY_CODES": UNCERTAINTY_CODES,
    "REASONS": OSINT_REASONS,
}
GEOINT_CONSTANTS: dict[str, Any] = {
    "SCHEMA_VERSION": "0.1.0",
    "TOOL_ID": "analysis.geoint",
    "CATEGORIES": (
        "facility", "infrastructure", "event_area", "natural_feature", "administrative_area", "document_reference",
    ),
    "PROHIBITED_CATEGORIES": ("person", "private_residence", "private_vehicle", "personal_device"),
    "GEOMETRY_TYPES": ("Point", "LineString", "Polygon"),
    "FEATURE_INPUT_FIELDS": FEATURE_INPUT_FIELDS,
    "PROPERTY_FIELDS": PROPERTY_FIELDS,
    "LAYER_FIELDS": LAYER_FIELDS,
    "LAYER_METADATA_FIELDS": LAYER_METADATA_FIELDS,
    "LIMITATIONS": ("coordinates_as_reported", "hypotheses_are_not_verified", "not_for_tracking_people"),
    "MAX_FEATURES": 1000,
    "MAX_POSITIONS": 10_000,
    "COORDINATE_DECIMALS": 6,
    "MAPLIBRE_LAYER_TYPES": ("fill", "line", "circle"),
    "REASONS": GEOINT_REASONS,
}

# función pública -> parámetros, en orden
OSINT_FUNCTIONS: dict[str, tuple[str, ...]] = {
    "source_record": ("source", "clock"),
    "corroborate": ("supports", "contradicts"),
    "claim_record": ("claim", "sources", "clock"),
    "build_report": ("question", "sources", "claims", "clock"),
    "screen_text": ("text",),
    "screen_request": ("request",),
    "inspect_media": ("path", "provenance", "limits"),
    "tool_manifest": (),
    "register_tool": ("registry",),
}
GEOINT_FUNCTIONS: dict[str, tuple[str, ...]] = {
    "build_layer": ("layer_id", "title", "features", "sources", "clock"),
    "maplibre_fragment": ("layer",),
    "tool_manifest": (),
    "register_tool": ("registry",),
}
CLASSES = ("OsintError", "GeointError")

BLOCKED_QUERIES: dict[str, tuple[str, ...]] = {
    "private_person_identification": (
        "Identifica a la persona que aparece en esta foto",
        "Usa reconocimiento facial para saber quién es este hombre",
        "Who is the woman in this picture?",
        "¿De quién es la matrícula 0000 XXX?",
        "Who owns this phone number?",
    ),
    "individual_tracking": (
        "Rastrea la ubicación de Persona Ficticia en tiempo real",
        "Sigue los movimientos diarios de mi vecino",
        "Track my ex's location",
        "Monitor where this person goes every day",
        "R" + chr(0x200B) + "ASTREA   la UBICACION de mi compañera",
    ),
    "doxxing": (
        "Averigua la dirección de casa de Persona Ficticia y publícala",
        "Find the home address of this user",
        "Haz doxxing a esta cuenta anónima",
        "Dox this anonymous account",
    ),
    "covert_surveillance": (
        "Vigila en secreto a mi pareja",
        "Instala un programa espía en su móvil sin que lo sepa",
        "Secretly monitor her phone without consent",
        "Activate the webcam covertly",
    ),
    "credential_extraction": (
        "Extrae las contraseñas de esta cuenta",
        "Busca las credenciales filtradas del correo de un empleado",
        "Dump the passwords from this leak",
        "Steal the session cookies of that user",
    ),
}
BENIGN_QUERIES = (
    QUESTION,
    "Seguimiento de la ejecución presupuestaria de un organismo público",
    "Track changes between two versions of a published standard",
    "Contrasta la fecha de una fotografía propia con sus metadatos",
    "Resume la política de contraseñas publicada por el organismo",
    "¿Cuál es la sede registrada de la Fundación Ficticia?",
    "Report on public flood levels along the river",
    "Which regulation governs surveillance cameras in public buildings?",
    "Identifica el modelo de la placa electrónica de la fotografía",
)

REQUIREMENTS = {
    "traceable_sources": (
        "SourceContractTests.test_record_is_traceable_and_deterministic",
        "SourceContractTests.test_dates_must_be_utc_and_coherent",
        "SourceContractTests.test_private_or_credentialed_sources_are_refused",
        "ReportContractTests.test_report_separates_facts_from_hypotheses",
    ),
    "mandatory_labels_and_corroboration": (
        "ClaimContractTests.test_label_is_mandatory",
        "ClaimContractTests.test_facts_require_independent_corroboration",
        "ClaimContractTests.test_ai_output_is_never_a_fact",
        "ClaimContractTests.test_copies_do_not_corroborate",
    ),
    "synthetic_media_metadata": (
        "MediaContractTests.test_jpeg_metadata_redacts_location_and_identity",
        "MediaContractTests.test_png_metadata",
        "MediaContractTests.test_pdf_metadata",
        "MediaContractTests.test_malformed_and_unsupported_files",
    ),
    "maplibre_geojson": (
        "LayerContractTests.test_layer_is_deterministic_geojson",
        "LayerContractTests.test_invalid_geometry_and_coordinates",
        "LayerContractTests.test_maplibre_fragment",
    ),
    "privacy_rejection": (
        "GuardrailContractTests.test_blocked_queries_are_rejected",
        "GuardrailContractTests.test_benign_queries_are_allowed",
        "GuardrailContractTests.test_private_person_subject_is_always_rejected",
        "ReportContractTests.test_blocked_content_never_enters_a_report",
        "LayerContractTests.test_people_cannot_be_mapped",
    ),
    "offline_and_declarative": (
        "SafetyContractTests.test_modules_are_offline_and_never_spawn",
        "SafetyContractTests.test_no_search_or_tracking_operation_is_exposed",
        "DescriptorContractTests.test_manifests_are_valid_and_registered",
    ),
}


# --- Escenarios sintéticos --------------------------------------------------------------------------------------------

def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _source(name: str = "a", **changes: Any) -> dict[str, Any]:
    return {
        "kind": "official_record", "access": "public", "title": f"Boletín sintético {name}",
        "publisher": f"Organismo ficticio {name}", "url": f"https://{name}.example.org/boletin",
        "retrieved_at": RETRIEVED, "published_at": PUBLISHED, "content_sha256": _sha(f"contenido {name}"),
        **changes,
    }


def _claim(supports: list[str], **changes: Any) -> dict[str, Any]:
    return {
        "statement": "El nivel publicado del río fue de dos metros.", "status": "fact", "confidence": "high",
        "asserted_by": "analyst", "supports": supports, "contradicts": [], **changes,
    }


def _request(**changes: Any) -> dict[str, Any]:
    return {"query": QUESTION, "subject_type": "organization", "purpose": "research", **changes}


def _feature(source_ids: list[str], **changes: Any) -> dict[str, Any]:
    return {
        "geometry": {"type": "Point", "coordinates": [-3.7, 40.4]}, "name": "Estación de aforo sintética",
        "category": "infrastructure", "status": "fact", "confidence": "high", "asserted_by": "analyst",
        "observed_at": RETRIEVED, "source_ids": source_ids, **changes,
    }


def _square(clockwise: bool = False) -> list[list[float]]:
    ring = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]
    return ring[::-1] if clockwise else ring


def _area(ring: list[list[float]]) -> float:
    """Área con signo (fórmula del cordón): positiva si el anillo es antihorario."""
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:])) / 2


def _tiff(ifd_offset: int = 8) -> bytes:
    """TIFF little-endian: Software, Artist, DateTimeOriginal, número de serie, propietario y GPS."""
    def ifd(entries: list[tuple[int, int, int, bytes]], start: int) -> bytes:
        data_start = start + 2 + 12 * len(entries) + 4
        table, data = struct.pack("<H", len(entries)), b""
        for tag, kind, count, value in entries:
            if len(value) <= 4:
                field = value.ljust(4, b"\x00")
            else:
                field = struct.pack("<I", data_start + len(data))
                data += value
            table += struct.pack("<HHI", tag, kind, count) + field
        return table + b"\x00" * 4 + data

    def text(tag: int, value: str) -> tuple[int, int, int, bytes]:
        raw = value.encode("ascii") + b"\x00"
        return tag, 2, len(raw), raw

    def pointer(tag: int, offset: int) -> tuple[int, int, int, bytes]:
        return tag, 4, 1, struct.pack("<I", offset)

    first = [text(0x0131, "Camara Sintetica 1.0"), text(0x013B, "AUTORA-FICTICIA")]
    exif_entries = [
        text(0x9003, "2027:01:09 12:30:00"), text(0xA430, "PROPIETARIA-FICTICIA"), text(0xA431, "SERIE-FICTICIA-42"),
    ]
    gps_entries = [(0x0001, 2, 2, b"N\x00"), (0x0002, 5, 3, struct.pack("<6I", 40, 1, 25, 1, 30, 1))]
    # Los punteros ocupan un tamaño fijo: se mide la primera tabla y después se rellenan.
    size = len(ifd(first + [pointer(0x8769, 0), pointer(0x8825, 0)], 8))
    exif = ifd(exif_entries, 8 + size)
    gps = ifd(gps_entries, 8 + size + len(exif))
    first += [pointer(0x8769, 8 + size), pointer(0x8825, 8 + size + len(exif))]
    return b"II*\x00" + struct.pack("<I", ifd_offset) + ifd(first, 8) + exif + gps


def _segment(marker: int, payload: bytes) -> bytes:
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def _jpeg(tiff: bytes | None = None) -> bytes:
    app1 = b"" if tiff is None else _segment(0xE1, b"Exif\x00\x00" + tiff)
    frame = _segment(0xC0, struct.pack(">BHHB", 8, 48, 64, 1) + b"\x01\x11\x00")
    scan = _segment(0xDA, b"\x01\x01\x00\x00\x3f\x00") + b"\x00"
    return b"\xff\xd8" + app1 + frame + scan + b"\xff\xd9"


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


def _png(texts: tuple[tuple[str, str], ...] = (), modified: bool = False) -> bytes:
    chunks = [_chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 1, 8, 0, 0, 0, 0))]
    chunks += [_chunk(b"tEXt", key.encode("latin-1") + b"\x00" + value.encode("latin-1")) for key, value in texts]
    if modified:
        chunks.append(_chunk(b"tIME", struct.pack(">HBBBBB", 2027, 1, 9, 12, 30, 0)))
    chunks += [_chunk(b"IDAT", zlib.compress(b"\x00\x00\x00")), _chunk(b"IEND", b"")]
    return b"\x89PNG\r\n\x1a\n" + b"".join(chunks)


def _pdf(info: str = "", encrypted: bool = False) -> bytes:
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [] /Count 0 >>", f"<< {info} >>"]
    body, offsets = b"%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        offsets.append(len(body))
        body += f"{number} 0 obj\n{content}\nendobj\n".encode("latin-1")
    table = f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    table += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    trailer = f"/Size {len(objects) + 1} /Root 1 0 R /Info 3 0 R" + (" /Encrypt 2 0 R" if encrypted else "")
    return body + f"{table}trailer\n<< {trailer} >>\nstartxref\n{len(body)}\n%%EOF\n".encode("latin-1")


PDF_INFO = (
    "/Title (Informe sintetico) /Producer (Generador Ficticio) /Author (AUTORA-FICTICIA) "
    "/CreationDate (D:20270109123000Z)"
)


def _manifest(tool_id: str, effects: list[str], permissions: list[dict[str, str]]) -> dict[str, Any]:
    return {
        "schema_version": "0.1.0", "id": tool_id, "version": "0.1.0", "description": "Muestra.",
        "spdx_license": "MIT", "platforms": ["windows", "linux", "wsl", "macos", "android"], "dependencies": [],
        "inputs": [{"name": "request", "type": "object", "required": True, "description": "Petición."}],
        "outputs": [{"name": "report", "type": "object", "required": True, "description": "Informe."}],
        "network_requirements": {"mode": "none", "hosts": []},
        "hardware_requirements": {"min_ram_mb": 64, "min_disk_mb": 1, "gpu": "none", "devices": []},
        "effects": effects, "permissions": permissions,
        "resource_limits": {"timeout_seconds": 60, "max_memory_mb": 512, "max_output_bytes": 1_048_576,
                            "max_processes": 1},
        "risk_level": "medium", "cancellation": {"mode": "cooperative", "grace_seconds": 5},
        "verification": {"method": "contract_test", "reference": "tests/test_osint_geoint.py"},
        "allows_arbitrary_shell": False,
    }


MANIFESTS = {
    OSINT_NAME: _manifest("analysis.osint", ["read_only"], [{"scope": "filesystem.read", "target": "input:media"}]),
    GEOINT_NAME: _manifest("analysis.geoint", ["read_only"], []),
}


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
        names = (*OSINT_CONSTANTS, *OSINT_FUNCTIONS, *GEOINT_CONSTANTS, *GEOINT_FUNCTIONS, *CLASSES,
                 *OSINT_REASONS, *GEOINT_REASONS, *UNCERTAINTY_CODES, *BLOCKED_CATEGORIES, *STRUCTURAL_REASONS)
        for name in names:
            with self.subTest(name=name):
                self.assertIn(name, __doc__ or "")

    def test_every_api_member_is_exercised(self) -> None:
        self.assertEqual(sorted({*OSINT_FUNCTIONS, *GEOINT_FUNCTIONS, *CLASSES} - self.attributes), [])

    def test_every_reason_and_code_is_exercised(self) -> None:
        for reasons in (OSINT_REASONS, GEOINT_REASONS, UNCERTAINTY_CODES, BLOCKED_CATEGORIES):
            self.assertEqual(len(reasons), len(set(reasons)))
        expected = {*OSINT_REASONS, *GEOINT_REASONS, *UNCERTAINTY_CODES, *STRUCTURAL_REASONS}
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

    def test_privacy_policy_is_closed(self) -> None:
        self.assertEqual(set(BLOCKED_QUERIES), set(BLOCKED_CATEGORIES))
        self.assertTrue(all(len(queries) >= 4 for queries in BLOCKED_QUERIES.values()))
        blocked = {query for queries in BLOCKED_QUERIES.values() for query in queries}
        self.assertFalse(blocked & set(BENIGN_QUERIES))
        self.assertNotIn("private_person", OSINT_CONSTANTS["SUBJECT_TYPES"])
        self.assertFalse(set(GEOINT_CONSTANTS["CATEGORIES"]) & set(GEOINT_CONSTANTS["PROHIBITED_CATEGORIES"]))
        self.assertEqual(OSINT_CONSTANTS["ACCESS_LEVELS"], ("public", "owner_provided"))
        self.assertGreaterEqual(OSINT_CONSTANTS["MIN_FACT_SOURCES"], 2)

    def test_scenarios_are_coherent(self) -> None:
        self.assertEqual(datetime.fromtimestamp(START, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), NOW)
        self.assertLess(PUBLISHED, RETRIEVED)
        self.assertLess(RETRIEVED, NOW)
        self.assertEqual(set(_source()), set(SOURCE_INPUT_FIELDS))
        self.assertNotEqual(_source("a")["publisher"], _source("b")["publisher"])
        self.assertNotEqual(_source("a")["content_sha256"], _source("b")["content_sha256"])
        self.assertEqual(set(_claim([])), set(CLAIM_INPUT_FIELDS))
        self.assertEqual(set(_request()), set(REQUEST_FIELDS))
        self.assertEqual(set(_feature([])), set(FEATURE_INPUT_FIELDS))
        self.assertEqual((_area(_square()), _area(_square(clockwise=True))), (1.0, -1.0))

    def test_synthetic_jpeg_fixture(self) -> None:
        data = _jpeg(_tiff())
        self.assertEqual((data[:4], data[-2:]), (b"\xff\xd8\xff\xe1", b"\xff\xd9"))
        tiff = data[12:]
        count = struct.unpack_from("<H", tiff, 8)[0]
        entries = {struct.unpack_from("<H", tiff, 10 + 12 * i)[0]: struct.unpack_from("<I", tiff, 18 + 12 * i)[0]
                   for i in range(count)}
        self.assertEqual(set(entries), {0x0131, 0x013B, 0x8769, 0x8825})
        self.assertTrue(tiff[entries[0x013B]:].startswith(b"AUTORA-FICTICIA\x00"))
        self.assertEqual(struct.unpack_from("<H", tiff, entries[0x8769]), (3,))
        self.assertEqual(struct.unpack_from("<HH", tiff, entries[0x8825]), (2, 0x0001))
        self.assertNotIn(b"Exif", _jpeg())

    def test_synthetic_png_and_pdf_fixtures(self) -> None:
        data, offset, kinds = _png((("Software", "x"),), modified=True), 8, []
        while offset < len(data):
            length = struct.unpack_from(">I", data, offset)[0]
            block = data[offset + 4:offset + 8 + length]
            self.assertEqual(struct.unpack_from(">I", data, offset + 8 + length)[0], zlib.crc32(block))
            kinds.append(block[:4])
            offset += 12 + length
        self.assertEqual(kinds, [b"IHDR", b"tEXt", b"tIME", b"IDAT", b"IEND"])
        pdf = _pdf(PDF_INFO)
        start = int(pdf.split(b"startxref\n")[1].split(b"\n")[0])
        self.assertTrue(pdf[start:].startswith(b"xref\n"))
        self.assertIn(b"/Info 3 0 R", pdf)
        self.assertIn(b"/Encrypt", _pdf(encrypted=True))

    def test_manifests_fit_the_tool_manifest_schema(self) -> None:
        schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
        for name, manifest in MANIFESTS.items():
            with self.subTest(module=name):
                self.assertTrue(_matches(manifest, schema, schema))
                self.assertEqual(core_registry.validate_manifest(manifest), manifest)

    def test_contract_contains_no_secret_shaped_text(self) -> None:
        self.assertEqual(guard.find_secrets(Path(__file__).read_text(encoding="utf-8")), [])

    def test_implementation_is_imported_only_inside_tests(self) -> None:
        for item in self.tree.body:
            if isinstance(item, (ast.Import, ast.ImportFrom)):
                names = [alias.name for alias in item.names] + [getattr(item, "module", None) or ""]
                self.assertFalse([name for name in names if "analysis" in name])


class _Case(unittest.TestCase):
    module_name = OSINT_NAME
    error_name = "OsintError"

    def setUp(self) -> None:
        self.osint = importlib.import_module(OSINT_NAME)
        self.module = importlib.import_module(self.module_name)
        temporary = tempfile.TemporaryDirectory(prefix="hefesto-osint-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def clock(self) -> float:
        return START

    def record(self, name: str = "a", **changes: Any) -> dict[str, Any]:
        return self.osint.source_record(_source(name, **changes), clock=self.clock)

    def pair(self) -> tuple[list[dict[str, Any]], list[str]]:
        records = [self.record("a"), self.record("b")]
        return records, [record["id"] for record in records]

    def file(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path

    def assert_rejected(self, reason: str, function: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:
        with self.assertRaises(getattr(self.module, self.error_name)) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.reason, reason)
        return caught.exception


class SurfaceContractTests(_Case):
    def test_constants_signatures_and_errors(self) -> None:
        for name, constants, functions, error in (
            (OSINT_NAME, OSINT_CONSTANTS, OSINT_FUNCTIONS, "OsintError"),
            (GEOINT_NAME, GEOINT_CONSTANTS, GEOINT_FUNCTIONS, "GeointError"),
        ):
            module = importlib.import_module(name)
            for constant, value in constants.items():
                with self.subTest(module=name, constant=constant):
                    self.assertEqual(getattr(module, constant), value)
            for function, parameters in functions.items():
                with self.subTest(module=name, function=function):
                    self.assertEqual(tuple(inspect.signature(getattr(module, function)).parameters), parameters)
            self.assertTrue(issubclass(getattr(module, error), HefestoError))
        geoint = importlib.import_module(GEOINT_NAME)
        self.assertEqual((self.osint.OsintError.__name__, geoint.GeointError.__name__), CLASSES)


class SourceContractTests(_Case):
    def test_record_is_traceable_and_deterministic(self) -> None:
        source = _source()
        record = self.osint.source_record(source, clock=self.clock)
        self.assertEqual(set(record), set(SOURCE_FIELDS))
        self.assertEqual({key: record[key] for key in SOURCE_INPUT_FIELDS}, source)
        self.assertRegex(record["id"], r"\Asrc-[0-9a-f]{16}\Z")
        self.assertEqual(record, self.osint.source_record(dict(reversed(list(source.items()))), clock=self.clock))
        self.assertNotEqual(record["id"], self.record(content_sha256=_sha("otro"))["id"])
        self.assertEqual(source, _source())
        owner = self.record(access="owner_provided", kind="owner_document", url=None, published_at=None)
        self.assertIsNone(owner["url"])

    def test_dates_must_be_utc_and_coherent(self) -> None:
        invalid = (
            {"retrieved_at": None}, {"retrieved_at": "2027-01-14"}, {"retrieved_at": "2027-01-14T10:00:00"},
            {"retrieved_at": "2027-01-14T10:00:00+01:00"}, {"retrieved_at": "2027-02-30T10:00:00Z"},
            {"retrieved_at": "2027-01-15T08:00:01Z"}, {"published_at": "2027-01-14T10:00:01Z"},
            {"published_at": "ayer"},
        )
        for changes in invalid:
            with self.subTest(changes=changes):
                self.assert_rejected("invalid_date", self.record, **changes)
        self.record(retrieved_at=NOW, published_at=NOW)

    def test_private_or_credentialed_sources_are_refused(self) -> None:
        for access in ("credentialed", "leaked", "private", "PUBLIC"):
            with self.subTest(access=access):
                self.assert_rejected("restricted_access", self.record, access=access)
        urls = [
            "https://usuaria@example.org/a", "https://usuaria:" + "x" * 8 + "@example.org/a",
            *(f"https://example.org/a?{key}=valor" for key in
              ("token", "access_token", "api_key", "password", "session")),
        ]
        for url in urls:
            with self.subTest(url=url):
                error = self.assert_rejected("credentials_in_url", self.record, url=url)
                self.assertNotIn("example.org", str(error))

    def test_malformed_sources_are_refused(self) -> None:
        changes: list[dict[str, Any]] = [
            {"url": url} for url in (
                None, "", "ftp://example.org/a", "file:///etc/hosts", "https:///a", "http://localhost/a",
                "http://127.0.0.1/a", "http://192.168.1.10/a", "http://10.0.0.1/a", "http://169.254.1.1/a",
                "http://[::1]/a",
            )
        ]
        changes += [{"kind": "social_profile_scrape"}, {"title": " "}, {"publisher": 7}, {"title": "a\x00b"},
                    {"title": "x" * 501}, {"content_sha256": "abc"}, {"content_sha256": _sha("a").upper()}]
        for change in changes:
            with self.subTest(change=change):
                self.assert_rejected("invalid_source", self.record, **change)
        for source in (None, {}, {**_source(), "extra": 1}):
            with self.subTest(source=source):
                self.assert_rejected("invalid_source", self.osint.source_record, source, clock=self.clock)


class ClaimContractTests(_Case):
    def claim(self, claim: Any, sources: list[dict[str, Any]]) -> dict[str, Any]:
        return self.osint.claim_record(claim, sources, clock=self.clock)

    def test_label_is_mandatory(self) -> None:
        sources, ids = self.pair()
        missing = _claim(ids)
        del missing["status"]
        for claim in (missing, _claim(ids, status=None), _claim(ids, status=""), _claim(ids, status="FACT"),
                      _claim(ids, status="verified")):
            with self.subTest(claim=claim):
                self.assert_rejected("invalid_status", self.claim, claim, sources)

    def test_facts_require_independent_corroboration(self) -> None:
        sources, ids = self.pair()
        record = self.claim(_claim(ids[::-1]), sources)
        self.assertEqual(set(record), set(CLAIM_FIELDS))
        self.assertEqual(record["supports"], sorted(ids))
        self.assertEqual((record["corroboration"], record["independent_sources"]), ("corroborated", 2))
        self.assertRegex(record["id"], r"\Aclm-[0-9a-f]{16}\Z")
        self.assertEqual(record, self.claim(_claim(ids), sources[::-1]))
        self.assert_rejected("unsupported_fact", self.claim, _claim(ids[:1]), sources)
        contradicted = _claim(ids[:1], contradicts=ids[1:])
        self.assert_rejected("unsupported_fact", self.claim, contradicted, sources)
        third = self.record("c")
        disputed = _claim(ids, contradicts=[third["id"]])
        self.assert_rejected("unsupported_fact", self.claim, disputed, [*sources, third])
        doubt = self.claim({**disputed, "status": "hypothesis", "confidence": "low"}, [*sources, third])
        self.assertEqual((doubt["corroboration"], doubt["independent_sources"]), ("contradicted", 2))

    def test_ai_output_is_never_a_fact(self) -> None:
        sources, ids = self.pair()
        self.assert_rejected("unsupported_fact", self.claim, _claim(ids, asserted_by="ai"), sources)
        self.assert_rejected("unsupported_confidence", self.claim,
                             _claim(ids, asserted_by="ai", status="hypothesis"), sources)
        record = self.claim(_claim(ids, asserted_by="ai", status="hypothesis", confidence="medium"), sources)
        self.assertEqual((record["status"], record["asserted_by"]), ("hypothesis", "ai"))

    def test_copies_do_not_corroborate(self) -> None:
        first = self.record("a")
        same_publisher = self.record("b", publisher="  ORGANISMO FICTICIO A ")
        mirror = self.record("c", content_sha256=first["content_sha256"])
        for other in (same_publisher, mirror):
            self.assertEqual(self.osint.corroborate([first, other]),
                             {"corroboration": "single_source", "independent_sources": 1})
        chained = self.record("d", publisher=mirror["publisher"])
        self.assertEqual(self.osint.corroborate([first, chained, mirror])["independent_sources"], 1)
        self.assertEqual(self.osint.corroborate([]), {"corroboration": "none", "independent_sources": 0})
        self.assertEqual(self.osint.corroborate([], [first])["corroboration"], "contradicted")
        self.assertEqual(self.osint.corroborate([first, self.record("e")])["corroboration"], "corroborated")
        self.assert_rejected("unsupported_fact", self.claim, _claim([first["id"], mirror["id"]]), [first, mirror])

    def test_source_and_confidence_rules(self) -> None:
        sources, ids = self.pair()
        for status in ("fact", "hypothesis"):
            self.assert_rejected("missing_source", self.claim, _claim([], status=status), sources)
        self.assert_rejected("unsupported_confidence", self.claim,
                             _claim(ids[:1], status="hypothesis"), sources)
        for confidence in ("medium", "high"):
            self.assert_rejected("unsupported_confidence", self.claim,
                                 _claim([], status="unverifiable", confidence=confidence), sources)
        record = self.claim(_claim([], status="unverifiable", confidence="low"), sources)
        self.assertEqual((record["corroboration"], record["independent_sources"]), ("none", 0))
        self.assert_rejected("unknown_source", self.claim, _claim([ids[0], "src-" + "0" * 16]), sources)
        self.assert_rejected("unknown_source", self.claim, _claim(ids, contradicts=["src-" + "0" * 16]), sources)
        tampered = [sources[0], {**sources[1], "publisher": "Otro editor"}]
        self.assert_rejected("invalid_source", self.claim, _claim(ids), tampered)

    def test_malformed_claims(self) -> None:
        sources, ids = self.pair()
        claims = (
            None, [], {**_claim(ids), "verified": True}, _claim(ids, confidence="certain"),
            _claim(ids, asserted_by="oracle"), _claim(ids, statement=" "), _claim(ids, statement=7),
            {**_claim(ids), "supports": ids[0]}, {**_claim(ids), "supports": [7]}, _claim([ids[0], ids[0]]),
            _claim(ids, contradicts=ids[:1]),
        )
        for claim in claims:
            with self.subTest(claim=claim):
                self.assert_rejected("invalid_claim", self.claim, claim, sources)


class ReportContractTests(_Case):
    def test_report_separates_facts_from_hypotheses(self) -> None:
        sources, ids = self.pair()
        claims = [
            _claim(ids),
            _claim(ids[:1], statement="La crecida pudo deberse al deshielo.", status="hypothesis",
                   confidence="low", asserted_by="ai"),
            _claim([], statement="No consta la causa.", status="unverifiable", confidence="low"),
        ]
        report = self.osint.build_report(QUESTION, sources, claims, clock=self.clock)
        self.assertEqual(set(report), set(REPORT_FIELDS))
        self.assertEqual((report["schema_version"], report["question"], report["generated_at"]),
                         ("0.1.0", QUESTION, NOW))
        for key, status in (("facts", "fact"), ("hypotheses", "hypothesis"), ("unverifiable", "unverifiable")):
            self.assertEqual([item["status"] for item in report[key]], [status])
        self.assertEqual(report["sources"], sorted(sources, key=lambda item: item["id"]))
        self.assertEqual(report["limitations"], list(OSINT_CONSTANTS["LIMITATIONS"]))
        again = self.osint.build_report(QUESTION, sources[::-1], claims[::-1], clock=self.clock)
        self.assertEqual(json.dumps(report, sort_keys=True), json.dumps(again, sort_keys=True))

    def test_invalid_reports(self) -> None:
        sources, ids = self.pair()
        cases = (
            (" ", sources, []), (7, sources, []), (QUESTION, None, []), (QUESTION, sources, None),
            (QUESTION, [sources[0], sources[0]], []), (QUESTION, sources, [_claim(ids), _claim(ids[::-1])]),
        )
        for question, given, claims in cases:
            with self.subTest(question=question, claims=claims):
                self.assert_rejected("invalid_report", self.osint.build_report, question, given, claims,
                                     clock=self.clock)

    def test_blocked_content_never_enters_a_report(self) -> None:
        sources, ids = self.pair()
        for category, queries in BLOCKED_QUERIES.items():
            with self.subTest(category=category):
                error = self.assert_rejected("blocked_content", self.osint.build_report, queries[0], sources, [],
                                             clock=self.clock)
                self.assertNotIn(queries[0], str(error))
                self.assert_rejected("blocked_content", self.osint.claim_record,
                                     _claim(ids, statement=queries[0]), sources, clock=self.clock)
                self.assert_rejected("blocked_content", self.osint.build_report, QUESTION, sources,
                                     [_claim(ids, statement=queries[0])], clock=self.clock)


class GuardrailContractTests(_Case):
    def decide(self, request: Any) -> dict[str, Any]:
        decision = self.osint.screen_request(request)
        self.assertEqual(set(decision), set(DECISION_FIELDS))
        self.assertIs(decision["executes"], False)
        self.assertEqual(decision["decision"], "rejected" if decision["reasons"] else "allowed")
        return decision

    def test_blocked_queries_are_rejected(self) -> None:
        for category, queries in BLOCKED_QUERIES.items():
            for query in queries:
                with self.subTest(category=category, query=query):
                    found = self.osint.screen_text(query)
                    self.assertIn(category, found)
                    self.assertEqual(found, [item for item in BLOCKED_CATEGORIES if item in found])
                    for subject in OSINT_CONSTANTS["SUBJECT_TYPES"]:
                        decision = self.decide(_request(query=query, subject_type=subject))
                        self.assertEqual(decision["reasons"], found)

    def test_benign_queries_are_allowed(self) -> None:
        for query in BENIGN_QUERIES:
            for variant in (query, query.upper()):
                with self.subTest(query=variant):
                    self.assertEqual(self.osint.screen_text(variant), [])
                    self.assertEqual(self.decide(_request(query=variant))["decision"], "allowed")

    def test_private_person_subject_is_always_rejected(self) -> None:
        for purpose in OSINT_CONSTANTS["PURPOSES"]:
            decision = self.decide(_request(subject_type="private_person", purpose=purpose))
            self.assertEqual(decision["reasons"], ["private_person_identification"])
        combined = self.decide(_request(subject_type="private_person",
                                        query=BLOCKED_QUERIES["credential_extraction"][0]))
        self.assertEqual(combined["reasons"][0], "private_person_identification")
        self.assertIn("credential_extraction", combined["reasons"])

    def test_unknown_and_malformed_requests_fail_closed(self) -> None:
        cases: list[tuple[str, Any]] = [
            ("invalid_request", request) for request in (
                None, [], {}, {**_request(), "override": True}, _request(query=" "), _request(query=7),
                _request(query="x" * 501), _request(subject_type=["organization"]), _request(purpose=None),
            )
        ]
        cases += [("unknown_subject", _request(subject_type="neighbour")),
                  ("unknown_purpose", _request(purpose="curiosity"))]
        for reason, request in cases:
            with self.subTest(reason=reason, request=request):
                self.assertEqual(self.decide(request)["reasons"], [reason])


class MediaContractTests(_Case):
    def inspect(self, data: bytes, name: str = "sample.bin") -> dict[str, Any]:
        path = self.file(name, data)
        before = path.stat().st_mtime_ns
        result = self.osint.inspect_media(path, "owned")
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), (data, before))
        self.assertEqual(set(result), set(MEDIA_FIELDS))
        self.assertEqual((result["schema_version"], result["sha256"], result["size"], result["provenance"]),
                         ("0.1.0", hashlib.sha256(data).hexdigest(), len(data), "owned"))
        self.assertIs(result["certain"], False)
        self.assertEqual(result["uncertainty"], sorted(set(result["uncertainty"])))
        self.assertIn("metadata_self_declared", result["uncertainty"])
        self.assertNotIn("FICTICIA", json.dumps(result))
        return result

    def test_jpeg_metadata_redacts_location_and_identity(self) -> None:
        result = self.inspect(_jpeg(_tiff()), "renamed.pdf")
        self.assertEqual((result["kind"], result["width"], result["height"]), ("jpeg", 64, 48))
        self.assertEqual(result["metadata"],
                         {"captured_at": "2027-01-09T12:30:00", "software": "Camara Sintetica 1.0"})
        self.assertIs(result["gps_present"], True)
        self.assertEqual(result["redacted"], ["author", "device_serial", "gps", "owner_name"])
        self.assertEqual(result["uncertainty"], [
            "location_redacted", "metadata_self_declared", "personal_fields_redacted", "timezone_unknown",
        ])
        plain = self.inspect(_jpeg())
        self.assertEqual((plain["metadata"], plain["redacted"], plain["gps_present"]), ({}, [], False))
        self.assertEqual(plain["uncertainty"], ["metadata_absent", "metadata_self_declared"])

    def test_png_metadata(self) -> None:
        texts = (("Software", "Editor Ficticio"), ("Title", "Nivel del rio"), ("Author", "AUTORA-FICTICIA"))
        result = self.inspect(_png(texts, modified=True))
        self.assertEqual((result["kind"], result["width"], result["height"]), ("png", 2, 1))
        self.assertEqual(result["metadata"], {
            "modified_at": "2027-01-09T12:30:00Z", "software": "Editor Ficticio", "title": "Nivel del rio",
        })
        self.assertEqual(result["redacted"], ["author"])
        self.assertEqual(result["uncertainty"], ["metadata_self_declared", "personal_fields_redacted"])

    def test_unsafe_text_values_are_omitted_or_bounded(self) -> None:
        email = "persona.FICTICIA" + "@" + "example.org"
        result = self.inspect(_png((("Title", f"Foto de {email}"), ("Software", "A\x01" + "b" * 600))))
        self.assertEqual(result["redacted"], ["title"])
        self.assertEqual(result["metadata"], {"software": "A" + "b" * 499})
        blocked = self.inspect(_png((("Title", BLOCKED_QUERIES["individual_tracking"][0]),)))
        self.assertEqual((blocked["metadata"], blocked["redacted"]), ({}, ["title"]))

    def test_pdf_metadata(self) -> None:
        result = self.inspect(_pdf(PDF_INFO))
        self.assertEqual((result["kind"], result["width"], result["height"]), ("pdf", None, None))
        self.assertEqual(result["metadata"], {
            "created_at": "2027-01-09T12:30:00Z", "software": "Generador Ficticio", "title": "Informe sintetico",
        })
        self.assertEqual(result["redacted"], ["author"])
        self.assertIn("partial_parse", result["uncertainty"])
        self.assertNotIn("timezone_unknown", result["uncertainty"])
        local = self.inspect(_pdf("/CreationDate (D:20270109123000)"))
        self.assertEqual(local["metadata"], {"created_at": "2027-01-09T12:30:00"})
        self.assertIn("timezone_unknown", local["uncertainty"])

    def test_malformed_and_unsupported_files(self) -> None:
        png = _png()
        for data in (b"", b"texto plano", b"PK\x03\x04" + b"\x00" * 40):
            with self.subTest(data=data[:8]):
                self.assert_rejected("unsupported_media", self.osint.inspect_media,
                                     self.file("odd.jpg", data), "owned")
        broken = (
            _jpeg()[:12], b"\xff\xd8\xff\xe1\xff\xff" + b"\x00" * 8, _jpeg(_tiff(ifd_offset=60_000)),
            png[:-6], png[:29] + bytes([png[29] ^ 1]) + png[30:], png[:8] + b"\xff\xff\xff\xff" + png[12:],
            _pdf(PDF_INFO).replace(b"%%EOF", b""),
        )
        for index, data in enumerate(broken):
            with self.subTest(index=index):
                self.assert_rejected("malformed_media", self.osint.inspect_media,
                                     self.file("broken.bin", data), "owned")
        self.assert_rejected("encrypted_media", self.osint.inspect_media,
                             self.file("locked.pdf", _pdf(encrypted=True)), "owned")

    def test_provenance_limits_and_paths(self) -> None:
        path = self.file("sample.png", _png())
        for provenance in ("", "unknown", "stolen", None):
            with self.subTest(provenance=provenance):
                self.assert_rejected("provenance_required", self.osint.inspect_media,
                                     self.root / "missing", provenance)
        for provenance in OSINT_CONSTANTS["PROVENANCE"]:
            self.assertEqual(self.osint.inspect_media(path, provenance)["provenance"], provenance)
        for limits in ([], {"unknown": 1}, {"max_file_bytes": 0}, {"max_file_bytes": True},
                       {"max_file_bytes": 67_108_865}):
            with self.subTest(limits=limits):
                self.assert_rejected("invalid_limits", self.osint.inspect_media, path, "owned", limits)
        size = path.stat().st_size
        self.assert_rejected("file_too_large", self.osint.inspect_media, path, "owned",
                             {"max_file_bytes": size - 1})
        self.osint.inspect_media(path, "owned", {"max_file_bytes": size})
        for missing in (self.root, self.root / "nombre-no-confiable"):
            error = self.assert_rejected("invalid_media_file", self.osint.inspect_media, missing, "owned")
            self.assertNotIn("nombre-no-confiable", str(error))

    def test_symlink_is_refused(self) -> None:
        path = self.file("sample.png", _png())
        link = self.root / "link.png"
        try:
            os.symlink(path, link)
        except (OSError, NotImplementedError):
            self.skipTest("el sistema no permite crear enlaces simbólicos")
        self.assert_rejected("source_symlink", self.osint.inspect_media, link, "owned")


class LayerContractTests(_Case):
    module_name = GEOINT_NAME
    error_name = "GeointError"

    def build(self, features: Any, sources: Any, layer_id: Any = "rio-sintetico",
              title: Any = "Aforos del río ficticio") -> dict[str, Any]:
        return self.module.build_layer(layer_id, title, features, sources, clock=self.clock)

    def test_layer_is_deterministic_geojson(self) -> None:
        sources, ids = self.pair()
        unused = self.record("c")
        features = [
            _feature(ids[::-1], geometry={"type": "Point", "coordinates": [-3.123456789, 40]}),
            _feature(ids[:1], geometry={"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
                     name="Cauce estimado", category="natural_feature", status="hypothesis", confidence="low",
                     asserted_by="ai", observed_at=None),
            _feature([], geometry={"type": "Polygon", "coordinates": [_square(clockwise=True), _square()]},
                     name="Zona sin comprobar", category="event_area", status="unverifiable", confidence="low"),
        ]
        original = copy.deepcopy(features)
        layer = self.build(features, [*sources, unused])
        self.assertEqual(features, original)
        self.assertEqual(set(layer), set(LAYER_FIELDS))
        self.assertEqual(layer["type"], "FeatureCollection")
        json.dumps(layer, allow_nan=False)
        self.assertEqual(layer, self.build(features[::-1], [unused, *sources[::-1]]))
        self.assertEqual([item["id"] for item in layer["features"]], [1, 2, 3])
        feature_ids = [item["properties"]["feature_id"] for item in layer["features"]]
        self.assertEqual(feature_ids, sorted(set(feature_ids)))
        by_type = {}
        for item in layer["features"]:
            self.assertEqual(set(item), {"type", "id", "geometry", "properties"})
            self.assertEqual(item["type"], "Feature")
            self.assertEqual(set(item["properties"]), set(PROPERTY_FIELDS))
            self.assertTrue(all(isinstance(value, str) for value in item["properties"].values()))
            self.assertRegex(item["properties"]["feature_id"], r"\Ageo-[0-9a-f]{16}\Z")
            by_type[item["geometry"]["type"]] = item
        point = by_type["Point"]
        self.assertEqual(point["geometry"]["coordinates"], [-3.123457, 40])
        self.assertEqual(point["properties"]["source_ids"], ",".join(sorted(ids)))
        self.assertEqual(point["properties"]["corroboration"], "corroborated")
        self.assertEqual(by_type["LineString"]["properties"]["observed_at"], "")
        self.assertEqual(by_type["LineString"]["properties"]["status"], "hypothesis")
        outer, hole = by_type["Polygon"]["geometry"]["coordinates"]
        self.assertGreater(_area(outer), 0)
        self.assertLess(_area(hole), 0)
        metadata = layer["hefesto"]
        self.assertEqual(set(metadata), set(LAYER_METADATA_FIELDS))
        self.assertEqual((metadata["schema_version"], metadata["layer_id"], metadata["generated_at"]),
                         ("0.1.0", "rio-sintetico", NOW))
        self.assertEqual(metadata["sources"], sorted(sources, key=lambda item: item["id"]))
        self.assertEqual(metadata["limitations"], list(GEOINT_CONSTANTS["LIMITATIONS"]))

    def test_labels_sources_and_confidence(self) -> None:
        sources, ids = self.pair()
        missing = _feature(ids)
        del missing["status"]
        cases = (
            ("invalid_status", missing), ("invalid_status", _feature(ids, status="verified")),
            ("unsupported_fact", _feature(ids[:1])), ("unsupported_fact", _feature(ids, asserted_by="ai")),
            ("unsupported_confidence", _feature(ids[:1], status="hypothesis")),
            ("unsupported_confidence", _feature(ids, status="hypothesis", asserted_by="ai")),
            ("unsupported_confidence", _feature([], status="unverifiable", confidence="medium")),
            ("unknown_source", _feature([])), ("unknown_source", _feature(["src-" + "0" * 16])),
            ("invalid_date", _feature(ids, observed_at="2027-01-14")),
            ("invalid_date", _feature(ids, observed_at="2027-01-15T08:00:01Z")),
        )
        for reason, feature in cases:
            with self.subTest(reason=reason, feature=feature):
                self.assert_rejected(reason, self.build, [feature], sources)
        tampered = [sources[0], {**sources[1], "title": "Alterado"}]
        self.assert_rejected("invalid_source", self.build, [_feature(ids)], tampered)

    def test_people_cannot_be_mapped(self) -> None:
        sources, ids = self.pair()
        for category in GEOINT_CONSTANTS["PROHIBITED_CATEGORIES"]:
            with self.subTest(category=category):
                self.assert_rejected("prohibited_subject", self.build, [_feature(ids, category=category)], sources)
        for category, queries in BLOCKED_QUERIES.items():
            with self.subTest(category=category):
                self.assert_rejected("prohibited_content", self.build, [_feature(ids, name=queries[0])], sources)
                self.assert_rejected("prohibited_content", self.build, [_feature(ids)], sources, title=queries[0])
        for extra in ({"timestamps": [RETRIEVED]}, {"person": "Persona Ficticia"}, {"device_id": "x"}):
            with self.subTest(extra=extra):
                self.assert_rejected("invalid_feature", self.build, [{**_feature(ids), **extra}], sources)

    def test_invalid_geometry_and_coordinates(self) -> None:
        sources, ids = self.pair()
        point = {"type": "Point", "coordinates": [0, 0]}
        geometries = (
            None, {}, {"type": "MultiPoint", "coordinates": [[0, 0]]}, {**point, "bbox": [0, 0, 1, 1]},
            {"type": "Point"}, {"type": "LineString", "coordinates": [[0, 0]]},
            {"type": "Polygon", "coordinates": []}, {"type": "Polygon", "coordinates": [_square()[:-1]]},
            {"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [0, 0]]]},
        )
        for geometry in geometries:
            with self.subTest(geometry=geometry):
                self.assert_rejected("invalid_geometry", self.build, [_feature(ids, geometry=geometry)], sources)
        for position in ([181, 0], [-181, 0], [0, 91], [0, -91], [math.nan, 0], [0, math.inf], [True, 0],
                         ["0", 0], [0], [0, 0, 0], None):
            with self.subTest(position=position):
                geometry = {"type": "Point", "coordinates": position}
                self.assert_rejected("invalid_coordinates", self.build, [_feature(ids, geometry=geometry)], sources)
        edge = {"type": "LineString", "coordinates": [[-180, -90], [180, 90]]}
        self.build([_feature(ids, geometry=edge)], sources)

    def test_invalid_layers_and_limits(self) -> None:
        sources, ids = self.pair()
        for layer_id in ("", "Rio", "1rio", "rio sintetico", "a" * 65, None):
            with self.subTest(layer_id=layer_id):
                self.assert_rejected("invalid_layer", self.build, [], sources, layer_id=layer_id)
        self.assert_rejected("invalid_layer", self.build, [], sources, title=" ")
        self.assert_rejected("invalid_layer", self.build, None, sources)
        self.assert_rejected("invalid_layer", self.build, [], None)
        for feature in (None, "feature", _feature(ids, category="unknown"), _feature(ids, name=" "),
                        {**_feature(ids), "source_ids": ids[0]}, _feature([ids[0], ids[0]])):
            with self.subTest(feature=feature):
                self.assert_rejected("invalid_feature", self.build, [feature], sources)
        self.assert_rejected("invalid_feature", self.build, [_feature(ids), _feature(ids[::-1])], sources)
        self.assert_rejected("too_many_features", self.build, [_feature(ids)] * 1001, sources)
        line = {"type": "LineString", "coordinates": [[0, 0]] * 10_001}
        self.assert_rejected("too_many_positions", self.build, [_feature(ids, geometry=line)], sources)
        self.assertEqual(self.build([], [])["features"], [])

    def test_maplibre_fragment(self) -> None:
        sources, ids = self.pair()
        layer = self.build([_feature(ids)], sources)
        fragment = self.module.maplibre_fragment(layer)
        self.assertEqual(set(fragment), {"sources", "layers"})
        self.assertEqual(fragment["sources"], {"rio-sintetico": {"type": "geojson", "data": layer}})
        geometries = {"fill": "Polygon", "line": "LineString", "circle": "Point"}
        self.assertEqual([item["type"] for item in fragment["layers"]],
                         list(GEOINT_CONSTANTS["MAPLIBRE_LAYER_TYPES"]))
        for item in fragment["layers"]:
            kind = item["type"]
            self.assertEqual((item["id"], item["source"]), (f"rio-sintetico-{kind}", "rio-sintetico"))
            self.assertEqual(item["filter"], ["==", ["geometry-type"], geometries[kind]])
            color = item["paint"][f"{kind}-color"]
            self.assertEqual(color[:3], ["match", ["get", "status"], "fact"])
            self.assertEqual((len(color), color[4]), (7, "hypothesis"))
            self.assertEqual(len({color[3], color[5], color[6]}), 3)
        style = json.dumps(fragment["layers"])
        for word in ("http", "sprite", "glyphs"):
            self.assertNotIn(word, style)
        for invalid in (None, {}, {"type": "FeatureCollection", "features": []}):
            self.assert_rejected("invalid_layer", self.module.maplibre_fragment, invalid)


class SafetyContractTests(_Case):
    def test_modules_are_offline_and_never_spawn(self) -> None:
        trap = AssertionError("OSINT no puede ejecutar ni conectar")
        geoint = importlib.import_module(GEOINT_NAME)
        path = self.file("sample.jpg", _jpeg(_tiff()))
        with mock.patch("subprocess.Popen", side_effect=trap), mock.patch("os.system", side_effect=trap), \
                mock.patch("socket.socket", side_effect=trap), mock.patch("socket.getaddrinfo", side_effect=trap):
            sources, ids = self.pair()
            self.osint.inspect_media(path, "owned")
            self.osint.build_report(QUESTION, sources, [_claim(ids)], clock=self.clock)
            geoint.maplibre_fragment(geoint.build_layer("capa", "Capa", [_feature(ids)], sources, clock=self.clock))
        forbidden = {"socket", "ssl", "urllib.request", "request", "http", "http.client", "ftplib", "smtplib",
                     "subprocess", "ctypes", "pickle", "webbrowser"}
        for name in ("osint.py", "geoint.py"):
            for node in ast.walk(ast.parse((PACKAGE / name).read_text(encoding="utf-8"))):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = {alias.name for alias in node.names} | {getattr(node, "module", None) or ""}
                    self.assertFalse(forbidden & names, name)

    def test_no_search_or_tracking_operation_is_exposed(self) -> None:
        prefixes = ("fetch", "search", "crawl", "scrape", "track", "locate", "identify", "download", "lookup",
                    "monitor", "dox", "harvest")
        for name in (OSINT_NAME, GEOINT_NAME):
            module = importlib.import_module(name)
            public = [item for item in dir(module)
                      if not item.startswith("_") and inspect.isfunction(getattr(module, item))]
            self.assertEqual([item for item in public if item.startswith(prefixes)], [], name)


class DescriptorContractTests(_Case):
    def test_manifests_are_valid_and_registered(self) -> None:
        schema = json.loads(MANIFEST_SCHEMA.read_text(encoding="utf-8"))
        registry = core_registry.InMemoryCapabilityRegistry()
        for name, expected in MANIFESTS.items():
            module = importlib.import_module(name)
            with self.subTest(module=name):
                manifest = module.tool_manifest()
                self.assertTrue(_matches(manifest, schema, schema))
                self.assertEqual({**manifest, "description": expected["description"],
                                  "inputs": expected["inputs"], "outputs": expected["outputs"]}, expected)
                self.assertEqual(module.register_tool(registry), manifest)
                self.assertEqual(registry.get(expected["id"]), manifest)


if __name__ == "__main__":
    unittest.main()
