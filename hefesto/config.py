"""Configuración en capas: TOML por defecto → TOML global → settings global → TOML del proyecto → settings del proyecto.

Hefesto lee TOML (lo edita el usuario) y escribe solo `settings.json`, nunca TOML.
"""

from __future__ import annotations

import copy
import math
import re
import tomllib
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hefesto import __version__
from hefesto.util import (
    EXIT_INPUT,
    FRAMEWORK_ROOT,
    HefestoError,
    atomic_write_json,
    hefesto_home,
    read_json,
)

ROLES = ("core", "runner", "forge", "visual", "reviewer")
PROVIDERS = ("claude", "codex", "gemini", "local")
EXTERNAL_PROVIDERS = ("codex", "gemini", "local")
ORCHESTRATORS = ("claude", "codex", "gemini")

# Tablas cuyas claves son libres (nombres de modelo o de proveedor); el valor debe ser del tipo indicado.
FREE_TABLES: dict[tuple[str, ...], type] = {
    ("quota", "max_calls_per_provider_per_loop"): int,
    ("quota", "near_limit_tokens"): int,
    ("limits", "max_parallel_per_model"): int,
    ("limits", "packet_max_tokens"): int,
    ("reviewer", "tiers"): int,
    ("tokens", "price_input"): float,
    ("tokens", "price_output"): float,
}

ENUMS: dict[tuple[str, ...], tuple[str, ...]] = {
    ("orchestrator", "default"): ORCHESTRATORS + ("auto", "python"),
    ("adapters", "gemini", "binary"): ("auto", "gemini", "agy"),
    ("limits", "stop_policy"): ("finish_running", "cancel_running"),
    ("execution", "branch_mode"): ("phase", "task"),
    ("execution", "isolation"): ("auto", "branch", "worktree"),
    ("execution", "finish_strategy"): ("squash", "merge"),
    ("visual", "detect_fail_on"): ("warning", "error"),
    ("visual", "motion"): ("static", "allow"),
    ("security", "predeploy"): ("warn", "block", "off"),
}

POSITIVE_INTS: tuple[tuple[str, ...], ...] = (
    ("hermes", "timeout_seconds"),
    ("replica", "max_pages"),
    ("limits", "max_parallel_tasks"),
    ("limits", "max_attempts"),
    ("limits", "max_tasks_per_loop"),
    ("limits", "max_turns_per_task"),
    ("limits", "timeout_seconds"),
    ("limits", "verify_timeout_seconds"),
    ("limits", "orchestrator_timeout_seconds"),
    ("limits", "reviewer_diff_max_chars"),
    ("quota", "cooldown_default_minutes"),
    ("quota", "probe_max_age_minutes"),
    ("guard", "max_file_mb"),
    ("packs_context", "query_budget"),
    ("visual", "start_timeout"),
    ("delivery", "max_deploy_attempts"),
)

DEFAULTS_PATH = FRAMEWORK_ROOT / "hefesto.toml"
TELEGRAM_DEFAULTS = {"approval_ttl_minutes": 0, "pin_ttl_minutes": 30}


def global_toml_path() -> Path:
    return hefesto_home() / "hefesto.toml"


def global_settings_path() -> Path:
    return hefesto_home() / "settings.json"


def project_toml_path(project: Path) -> Path:
    return project / ".hefesto" / "hefesto.toml"


def project_settings_path(project: Path) -> Path:
    return project / ".hefesto" / "settings.json"


@dataclass
class Layer:
    name: str
    path: Path
    data: dict[str, Any]


@dataclass
class Config:
    data: dict[str, Any]
    layers: list[Layer] = field(default_factory=list)
    project: Path | None = None
    settings: dict[str, Any] = field(default_factory=dict)

    def get(self, *keys: str, default: Any = None) -> Any:
        node: Any = self.data
        for key in keys:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    def role_chain(self, role: str) -> list[str]:
        return list(self.get("roles", role, "use", default=[]))

    def approved_providers(self) -> list[str]:
        """Proveedores externos autorizados en este proyecto. Claude siempre lo está."""
        return ["claude"] + [p for p in self.settings.get("approved_external_providers", []) if p in EXTERNAL_PROVIDERS]

    def origin(self, *keys: str) -> str:
        found = "default"
        for layer in self.layers:
            node: Any = layer.data
            ok = True
            for key in keys:
                if not isinstance(node, dict) or key not in node:
                    ok = False
                    break
                node = node[key]
            if ok:
                found = layer.name
        return found


def _load_toml(path: Path) -> dict[str, Any]:
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as exc:
        raise HefestoError(f"TOML mal formado en {path}: {exc}", EXIT_INPUT) from exc


def _load_settings(path: Path) -> dict[str, Any]:
    import json

    try:
        data = read_json(path, default={})
    except json.JSONDecodeError as exc:
        raise HefestoError(f"JSON mal formado en {path}: {exc}", EXIT_INPUT) from exc
    if not isinstance(data, dict):
        raise HefestoError(f"{path} debe contener un objeto JSON.", EXIT_INPUT)
    return data


def deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def load(project: Path | None = None, validate_layers: bool = True) -> Config:
    layers: list[Layer] = [Layer("default", DEFAULTS_PATH, _load_toml(DEFAULTS_PATH))]
    gtoml = global_toml_path()
    if gtoml.exists() and gtoml.resolve() != DEFAULTS_PATH.resolve():
        layers.append(Layer("global", gtoml, _load_toml(gtoml)))
    gsettings = _load_settings(global_settings_path())
    if gsettings.get("config"):
        layers.append(Layer("global-settings", global_settings_path(), gsettings["config"]))
    psettings: dict[str, Any] = {}
    if project is not None:
        ptoml = project_toml_path(project)
        if ptoml.exists():
            layers.append(Layer("project", ptoml, _load_toml(ptoml)))
        psettings = _load_settings(project_settings_path(project))
        if psettings.get("config"):
            layers.append(Layer("project-settings", project_settings_path(project), psettings["config"]))
    data: dict[str, Any] = {"telegram": dict(TELEGRAM_DEFAULTS)}
    for layer in layers:
        data = deep_merge(data, layer.data)
    cfg = Config(data=data, layers=layers, project=project, settings=psettings)
    if validate_layers:
        errors = validate(cfg)
        effort_errors_found = effort_errors(cfg)
        blocking_errors = [error for error in errors if error not in effort_errors_found]
        if blocking_errors:
            raise HefestoError("Configuración inválida:\n  - " + "\n  - ".join(blocking_errors), EXIT_INPUT)
    return cfg


def _check_unknown(node: dict[str, Any], schema: dict[str, Any], prefix: tuple[str, ...], errors: list[str], where: str) -> None:
    for key, value in node.items():
        path = prefix + (key,)
        dotted = ".".join(path)
        if prefix in FREE_TABLES:
            expected = FREE_TABLES[prefix]
            accepted = (int, float) if expected is float else expected
            if not isinstance(value, accepted) or isinstance(value, bool):
                errors.append(f"{where}: {dotted} debe ser {expected.__name__}")
            elif expected is int and value < 0:
                errors.append(f"{where}: {dotted} no puede ser negativo")
            continue
        if path in FREE_TABLES:
            if not isinstance(value, dict):
                errors.append(f"{where}: {dotted} debe ser una tabla")
            else:
                _check_unknown(value, {}, path, errors, where)
            continue
        if key not in schema:
            errors.append(f"{where}: clave desconocida `{dotted}`")
            continue
        ref = schema[key]
        if isinstance(ref, dict):
            if not isinstance(value, dict):
                errors.append(f"{where}: `{dotted}` debe ser una tabla")
            else:
                _check_unknown(value, ref, path, errors, where)
        elif isinstance(ref, bool):
            if not isinstance(value, bool):
                errors.append(f"{where}: `{dotted}` debe ser booleano")
        elif isinstance(ref, (int, float)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                errors.append(f"{where}: `{dotted}` debe ser numérico")
            elif value < 0:
                errors.append(f"{where}: `{dotted}` no puede ser negativo")
        elif isinstance(ref, str):
            if not isinstance(value, str):
                errors.append(f"{where}: `{dotted}` debe ser texto")
        elif isinstance(ref, list):
            if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
                errors.append(f"{where}: `{dotted}` debe ser una lista de textos")


def _chain_errors(chain: Any, label: str) -> list[str]:
    errors: list[str] = []
    if not isinstance(chain, list) or not chain:
        return [f"{label} debe ser una lista no vacía"]
    for entry in chain:
        if not isinstance(entry, str) or not entry.strip():
            errors.append(f"{label}: entrada inválida {entry!r}")
            continue
        provider = entry.split(":", 1)[0]
        allowed = PROVIDERS + (("python",) if label == "orchestrator.use" else ())
        if provider not in allowed:
            errors.append(f"{label}: proveedor desconocido `{provider}` en `{entry}`")
    return errors


def effort_errors(cfg: Config) -> list[str]:
    """Find unknown Codex reasoning levels without blocking config loading."""
    from hefesto.providers import EFFORTS

    errors: list[str] = []
    chains = [cfg.get("roles", role, "use", default=[]) for role in ROLES]
    chains.append(cfg.get("orchestrator", "use", default=[]))
    chains.append(cfg.get("diagnose", "use", default=[]))
    for chain in chains:
        if not isinstance(chain, list):
            continue
        for entry in chain:
            if not isinstance(entry, str):
                continue
            parts = entry.split(":")
            if len(parts) == 3 and parts[0].strip() == "codex" and parts[2].strip() not in EFFORTS:
                effort = parts[2].strip()
                errors.append(f"entrada `{entry}` tiene nivel de razonamiento desconocido `{effort}`; "
                              f"valores válidos: {', '.join(EFFORTS)}")
    return errors


def validate(cfg: Config) -> list[str]:
    errors: list[str] = []

    schema = _load_toml(DEFAULTS_PATH)
    schema["telegram"] = dict(TELEGRAM_DEFAULTS)
    schema.setdefault("quota", {})
    for layer in cfg.layers[1:]:
        _check_unknown(layer.data, schema, (), errors, str(layer.path))
    data = cfg.data
    telegram = data.get("telegram", {})
    if not isinstance(telegram, dict):
        errors.append("telegram debe ser una tabla")
    else:
        for key, default in TELEGRAM_DEFAULTS.items():
            value = telegram.get(key, default)
            if type(value) is not int or value < (1 if key == "pin_ttl_minutes" else 0):
                errors.append(f"telegram.{key} debe ser un entero "
                              + ("positivo" if key == "pin_ttl_minutes" else "no negativo"))
    hermes = data.get("hermes", {})
    if not isinstance(hermes, dict):
        errors.append("hermes debe ser una tabla")
    elif not isinstance(hermes.get("office_dir", ""), str):
        errors.append("hermes.office_dir debe ser texto")
    if data.get("schema_version") != 1:
        errors.append("schema_version debe ser 1")
    security = data.get("security", {})
    if not isinstance(security, dict):
        errors.append("security debe ser una tabla")
    else:
        selected_profile = security.get("profile", "default")
        if not isinstance(selected_profile, str) or not selected_profile.strip():
            errors.append("security.profile debe ser un nombre de perfil")
        profile_table = security.get("profiles", {})
        if not isinstance(profile_table, dict):
            errors.append("security.profiles debe ser una tabla")
        else:
            for name, profile in profile_table.items():
                if not isinstance(profile, dict):
                    errors.append(f"security.profiles.{name} debe ser una tabla")
                    continue
                for key in ("rules", "adapters", "collections", "frameworks"):
                    values = profile.get(key)
                    if values is not None and (not isinstance(values, list) or not all(isinstance(v, str) and v for v in values)):
                        errors.append(f"security.profiles.{name}.{key} debe ser una lista de textos")
                if "synthetic_only" in profile and not isinstance(profile["synthetic_only"], bool):
                    errors.append(f"security.profiles.{name}.synthetic_only debe ser booleano")
                if "description" in profile and not isinstance(profile["description"], str):
                    errors.append(f"security.profiles.{name}.description debe ser texto")
    for role in ROLES:
        errors += _chain_errors(cfg.get("roles", role, "use"), f"roles.{role}.use")
    errors += _chain_errors(cfg.get("orchestrator", "use"), "orchestrator.use")
    if cfg.get("diagnose", "use", default=[]):
        errors += _chain_errors(cfg.get("diagnose", "use"), "diagnose.use")
    for entry in cfg.get("orchestrator", "use", default=[]) or []:
        if (
            isinstance(entry, str)
            and entry.split(":", 1)[0] not in ORCHESTRATORS
            and entry.split(":", 1)[0] != "python"
        ):
            errors.append(f"orchestrator.use: `{entry}` no puede orquestar")
    for keys, allowed in ENUMS.items():
        value = cfg.get(*keys)
        if value not in allowed:
            errors.append(f"{'.'.join(keys)} = {value!r}; valores válidos: {', '.join(allowed)}")
    for keys in POSITIVE_INTS:
        value = cfg.get(*keys)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            errors.append(f"{'.'.join(keys)} debe ser un entero ≥ 1")
    retries = cfg.get("limits", "transient_retries")
    if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
        errors.append("limits.transient_retries debe ser un entero ≥ 0")
    backoff = cfg.get("limits", "retry_backoff_seconds")
    if (isinstance(backoff, bool) or not isinstance(backoff, (int, float))
            or not math.isfinite(backoff) or backoff < 0):
        errors.append("limits.retry_backoff_seconds debe ser un número finito ≥ 0")
    threshold = cfg.get("quota", "near_limit_threshold")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold <= 1:
        errors.append("quota.near_limit_threshold debe estar en (0, 1]")
    if not isinstance(cfg.get("quota", "adaptive_caps", default=False), bool):
        errors.append("quota.adaptive_caps debe ser booleano")
    if cfg.get("research", "token") is not None:
        errors.append("research.token no se admite; configura research.token_env con el nombre de una variable de entorno")
    token_env = cfg.get("research", "token_env", default="ODYSSEUS_TOKEN")
    if not isinstance(token_env, str) or not token_env or token_env.startswith("ody_"):
        errors.append("research.token_env debe ser el nombre de una variable de entorno, no un token")
    research_url = cfg.get("research", "base_url", default="")
    if not isinstance(research_url, str):
        errors.append("research.base_url debe ser una URL HTTP o HTTPS")
    elif research_url:
        parsed_research_url = urllib.parse.urlsplit(research_url)
        if (parsed_research_url.scheme not in ("http", "https") or not parsed_research_url.netloc
                or parsed_research_url.username or parsed_research_url.password):
            errors.append("research.base_url debe ser una URL HTTP o HTTPS sin credenciales")
    if cfg.get("adapters", "local", "enabled"):
        if not cfg.get("adapters", "local", "base_url"):
            errors.append("adapters.local está activo pero falta base_url")
        if not cfg.get("adapters", "local", "model"):
            errors.append("adapters.local está activo pero falta model")
    for role in ROLES:
        chain = cfg.get("roles", role, "use") or []
        enabled = [e for e in chain if isinstance(e, str) and cfg.get("adapters", e.split(":", 1)[0], "enabled")]
        if chain and not enabled:
            errors.append(f"roles.{role}.use no tiene ningún adaptador habilitado")
    approved = cfg.settings.get("approved_external_providers", [])
    if not isinstance(approved, list) or any(p not in EXTERNAL_PROVIDERS for p in approved):
        errors.append(f"settings.approved_external_providers solo admite {', '.join(EXTERNAL_PROVIDERS)}")
    if not isinstance(cfg.get("trust", "auto_safe", default=True), bool):
        errors.append("trust.auto_safe debe ser booleano")
    extra = cfg.get("trust", "extra_safe_prefixes", default=[])
    if not isinstance(extra, list) or not all(isinstance(x, str) for x in extra):
        errors.append("trust.extra_safe_prefixes debe ser una lista de textos")
    wt_links = cfg.get("execution", "worktree_links", default=[])
    if not isinstance(wt_links, list) or not all(isinstance(x, str) for x in wt_links):
        errors.append("execution.worktree_links debe ser una lista de textos")
    else:
        for entry in wt_links:
            parts = [p for p in entry.replace("\\", "/").strip("/").split("/") if p]
            if (not entry.strip() or entry.startswith(("/", "\\"))
                    or (len(entry) > 1 and entry[1] == ":") or Path(entry).is_absolute()
                    or not parts or any(p.casefold() in (".", "..", ".git", ".hefesto") for p in parts)):
                errors.append(
                    f"execution.worktree_links: ruta inválida o insegura `{entry}` "
                    "(debe ser relativa, sin `..`, `.git` ni `.hefesto`)"
                )
    npm_version = cfg.get("skills_sources", "npm_version")
    if not isinstance(npm_version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", npm_version):
        errors.append("skills_sources.npm_version debe ser exactamente X.Y.Z (solo dígitos y puntos)")
    trusted = cfg.get("skills_sources", "trusted_owners")
    if trusted is not None and (not isinstance(trusted, list) or not all(isinstance(x, str) for x in trusted)):
        errors.append("skills_sources.trusted_owners debe ser una lista de textos")
    git_base = cfg.get("skills_sources", "git_base")
    if git_base is not None and not isinstance(git_base, str):
        errors.append("skills_sources.git_base debe ser texto")
    sel_enabled = cfg.get("skills_selection", "enabled", default=True)
    if not isinstance(sel_enabled, bool):
        errors.append("skills_selection.enabled debe ser booleano")
    for key in ("max_skills", "min_score", "max_chars_per_skill"):
        val = cfg.get("skills_selection", key)
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 0):
            errors.append(f"skills_selection.{key} debe ser un entero ≥ 0")
    for key in ("user_roots", "exclude"):
        val = cfg.get("skills_selection", key)
        if val is not None and (not isinstance(val, list) or not all(isinstance(x, str) for x in val)):
            errors.append(f"skills_selection.{key} debe ser una lista de textos")
    auto_enabled = cfg.get("skills_auto", "enabled", default=True)
    if not isinstance(auto_enabled, bool):
        errors.append("skills_auto.enabled debe ser booleano")
    for key in ("min_installs", "min_stars", "max_per_task", "good_score", "search_ttl_hours"):
        val = cfg.get("skills_auto", key)
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 0):
            errors.append(f"skills_auto.{key} debe ser un entero ≥ 0")
    routing_history = cfg.get("routing", "history", default=False)
    if not isinstance(routing_history, bool):
        errors.append("routing.history debe ser booleano")
    min_samples = cfg.get("routing", "min_samples", default=5)
    if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 1:
        errors.append("routing.min_samples debe ser un entero ≥ 1")
    notify_enabled = cfg.get("notify", "enabled", default=False)
    if not isinstance(notify_enabled, bool):
        errors.append("notify.enabled debe ser booleano")
    for key, default in (("timeout_seconds", 60), ("max_output_chars", 20000)):
        value = cfg.get("web_guidance", key, default=default)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            errors.append(f"web_guidance.{key} debe ser un entero ≥ 1")
    max_images = cfg.get("visual", "max_images")
    if isinstance(max_images, bool) or not isinstance(max_images, int) or max_images < 0:
        errors.append("visual.max_images debe ser un entero ≥ 0")
    viewports = cfg.get("visual", "viewports")
    if isinstance(viewports, list):
        if not viewports or any(not isinstance(v, str) or not re.fullmatch(r"[1-9][0-9]*x[1-9][0-9]*", v)
                                for v in viewports):
            errors.append("visual.viewports debe contener tamaños WxH positivos")
    routes = cfg.get("visual", "routes")
    if isinstance(routes, list):
        if not routes or any(not isinstance(r, str) or not r.startswith("/") or r.startswith("//")
                             or any(c in r for c in "\r\n\x00") for r in routes):
            errors.append("visual.routes debe contener rutas que empiecen por /")
    command = cfg.get("visual", "start_command")
    if isinstance(command, list) and any(not isinstance(a, str) or not a or "\x00" in a for a in command):
        errors.append("visual.start_command debe ser argv sin argumentos vacíos ni NUL")
    for key, pattern in (("impeccable_version", r"[0-9]+\.[0-9]+\.[0-9]+"),
                         ("design_refs_commit", r"[0-9a-fA-F]{40}")):
        value = cfg.get("visual", key)
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            errors.append(f"visual.{key} debe fijar una versión exacta")
    return errors + effort_errors(cfg)


def flatten(data: dict[str, Any], prefix: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], Any]]:
    out: list[tuple[tuple[str, ...], Any]] = []
    for key, value in data.items():
        path = prefix + (key,)
        if isinstance(value, dict) and path not in FREE_TABLES:
            out += flatten(value, path)
        else:
            out.append((path, value))
    return out


# ---------------------------------------------------------------------------
# settings.json: lo único que Hefesto escribe.

def read_settings(path: Path) -> dict[str, Any]:
    data = _load_settings(path)
    data.setdefault("schema_version", 1)
    return data


def write_settings(path: Path, data: dict[str, Any]) -> None:
    atomic_write_json(path, data)


def init_project_settings(project: Path) -> dict[str, Any]:
    path = project_settings_path(project)
    data = read_settings(path)
    data.setdefault("hefesto_version", __version__)
    data.setdefault("approved_external_providers", [])
    write_settings(path, data)
    return data


def set_setting(path: Path, keys: tuple[str, ...], value: Any) -> None:
    """Fija `config.<keys>` en un settings.json (o lo elimina si value es None)."""
    data = read_settings(path)
    node = data.setdefault("config", {})
    for key in keys[:-1]:
        node = node.setdefault(key, {})
    if value is None:
        node.pop(keys[-1], None)
    else:
        node[keys[-1]] = value
    write_settings(path, data)


def autonomy() -> dict:
    """Consentimiento global independiente de la configuración de los proyectos."""
    try:
        data = read_json(hefesto_home() / "autonomy.json")
        return data if isinstance(data, dict) and type(data.get('self_repair')) is bool else {}
    except (OSError, ValueError, TypeError):
        return {}
