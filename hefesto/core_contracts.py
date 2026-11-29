"""Pure, offline validation and decisions for portable provider contracts."""

from __future__ import annotations

import json
import hashlib
import re
from pathlib import Path
from typing import Any

from .util import EXIT_INPUT, FRAMEWORK_ROOT, HefestoError

CONTRACT_VERSION = "0.1.0"
CONTRACT_DIR = FRAMEWORK_ROOT / "contracts" / f"v{CONTRACT_VERSION}"
_CONTRACT_ID = "hefesto.cloud_provider"
_MODES = {"cloud_autonomous", "pc_boosted", "offline_no_ai"}
_AUTH = {"pc_authorized_cli", "official_api_key_keystore", "official_oauth"}
_FORBIDDEN = {"cookie_scraping", "third_party_token_copy", "client_impersonation", "billing_bypass", "unbudgeted_paid_api"}
_SENSITIVE = {"authorization", "api_key", "access_token", "refresh_token", "id_token", "client_secret", "password", "cookie", "set-cookie"}
_SUITE_NAMES = {"runtime_mode", "auth", "budget", "backoff", "session_reset", "redaction", "compatibility"}
_SEMVER = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\Z")


def _bundle_error() -> None:
    raise HefestoError("Bundle de contratos no válido.", EXIT_INPUT)


def _bundle_files(bundle_dir: str | Path) -> dict[str, str]:
    """Return hashes of bundle JSON documents, refusing unsafe paths and links."""
    root = Path(bundle_dir).resolve()
    if not root.is_dir():
        _bundle_error()
    hashes: dict[str, str] = {}
    try:
        for path in sorted(root.rglob("*.json")):
            if path.name == "manifest.json":
                continue
            # Reject symlinks even when their current target remains inside the bundle.
            relative = path.relative_to(root)
            if path.is_symlink() or any((root / part).is_symlink() for part in relative.parts):
                _bundle_error()
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root) or not resolved.is_file():
                _bundle_error()
            name = relative.as_posix()
            if name.startswith("/") or ".." in relative.parts:
                _bundle_error()
            hashes[name] = hashlib.sha256(resolved.read_bytes()).hexdigest()
    except (OSError, ValueError, RuntimeError):
        _bundle_error()
    return hashes


def build_manifest(bundle_dir: str | Path, core_version: str = CONTRACT_VERSION,
                   source_repo: str = "MGarcia3849/Hefesto",
                   pinned_baseline_tag: str = "v2.7-stable-pre-3.0") -> dict[str, Any]:
    """Build deterministic metadata and SHA-256 hashes for JSON contracts."""
    if not isinstance(core_version, str) or _SEMVER.fullmatch(core_version) is None:
        _bundle_error()
    if not isinstance(source_repo, str) or not source_repo or not isinstance(pinned_baseline_tag, str) or not pinned_baseline_tag:
        _bundle_error()
    files = _bundle_files(bundle_dir)
    if not files:
        _bundle_error()
    return {"core_version": core_version, "source_repo": source_repo,
            "pinned_baseline_tag": pinned_baseline_tag, "files": files}


def verify_bundle(bundle_dir: str | Path) -> dict[str, Any]:
    """Validate bundle manifest, strict SemVer, file set and content hashes."""
    root = Path(bundle_dir).resolve()
    manifest_path = root / "manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        _bundle_error()
    manifest = _read_json(manifest_path)
    required = {"core_version", "source_repo", "pinned_baseline_tag", "files"}
    if not isinstance(manifest, dict) or set(manifest) != required:
        _bundle_error()
    version = manifest.get("core_version")
    if not isinstance(version, str) or _SEMVER.fullmatch(version) is None:
        _bundle_error()
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        _bundle_error()
    for name, digest in files.items():
        if (not isinstance(name, str) or not name or "\\" in name or name.startswith("/")
                or any(part in ("", ".", "..") for part in name.split("/"))
                or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None):
            _bundle_error()
        candidate = root.joinpath(*name.split("/"))
        try:
            if any((root.joinpath(*name.split("/")[:i])).is_symlink() for i in range(1, len(name.split("/")) + 1)):
                _bundle_error()
            resolved = candidate.resolve(strict=True)
            if not resolved.is_relative_to(root) or not resolved.is_file():
                _bundle_error()
            actual = hashlib.sha256(resolved.read_bytes()).hexdigest()
        except (OSError, ValueError, RuntimeError):
            _bundle_error()
        if actual != digest:
            _bundle_error()
    if set(files) != set(_bundle_files(root)):
        _bundle_error()
    return manifest


def _fail() -> None:
    raise HefestoError("Definición de contrato o vectores no válida.", EXIT_INPUT)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail()
        result[key] = value
    return result


def _read_json(path: str | Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except HefestoError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError):
        _fail()


def validate_contract(data: Any) -> dict[str, Any]:
    keys = {"contract", "schema_version", "consumers", "platforms", "runtime_modes", "runtime_mode_policy", "allowed_auth_methods", "auth_policy", "forbidden_practices", "budget_policy", "token_sync_across_nodes", "rate_limit_policy", "session_reset", "secret_redaction", "compatibility"}
    if not isinstance(data, dict) or set(data) != keys or data.get("contract") != _CONTRACT_ID or data.get("schema_version") != CONTRACT_VERSION:
        _fail()
    try:
        modes = {m["id"]: m for m in data["runtime_modes"]}
        methods = {m["id"]: m for m in data["allowed_auth_methods"]}
        forbidden = {m["id"] for m in data["forbidden_practices"]}
        if set(modes) != _MODES or set(methods) != _AUTH or forbidden != _FORBIDDEN:
            _fail()
        if modes["pc_boosted"].get("requires_pc") is not True or modes["cloud_autonomous"].get("requires_pc") is not False:
            _fail()
        if set(data["runtime_mode_policy"]["evaluation_order"]) != _MODES or "pc_authorized_cli" in data["runtime_mode_policy"]["cloud_autonomous_auth_methods"] or set(data["runtime_mode_policy"]["cloud_autonomous_auth_methods"]) != _AUTH - {"pc_authorized_cli"}:
            _fail()
        if methods["pc_authorized_cli"].get("requires_pc") is not True or methods["pc_authorized_cli"].get("platforms") != ["pc"]:
            _fail()
        if methods["official_api_key_keystore"].get("platforms") != ["android"] or methods["official_api_key_keystore"].get("credential_storage") != ["android_keystore"]:
            _fail()
        if data["auth_policy"]["credential_storage_by_platform"].get("android") != ["android_keystore"]:
            _fail()
        budget = data["budget_policy"]
        if budget.get("default_paid_calls_enabled") is not False or budget.get("requires_explicit_authorization") is not True or budget.get("requires_monthly_limit") is not True:
            _fail()
        if data["token_sync_across_nodes"] is not False:
            _fail()
        rate = data["rate_limit_policy"]
        if rate.get("cooperative") is not True or rate.get("honor_retry_after") is not True:
            _fail()
        if any(type(rate.get(k)) is not int or rate[k] <= 0 for k in ("base_seconds", "factor", "max_backoff_seconds", "max_attempts")):
            _fail()
        reset = data["session_reset"]
        if reset["invariants"] != {"preserve_budget_ledger": True, "preserve_cooldown": True} or set(reset["events"]) != {"user_reset", "auth_expired", "auth_revoked", "user_logout"}:
            _fail()
        redaction = data["secret_redaction"]
        if not _SENSITIVE <= {str(k).lower() for k in redaction["sensitive_keys"]} or not redaction["text_patterns"]:
            _fail()
        ids: set[str] = set()
        for item in redaction["text_patterns"]:
            if not isinstance(item.get("id"), str) or item["id"] in ids or not isinstance(item.get("regex"), str):
                _fail()
            ids.add(item["id"])
            re.compile(item["regex"])
        if redaction.get("placeholder") != "[REDACTED]":
            _fail()
    except (KeyError, TypeError, AttributeError, re.error):
        _fail()
    return data


def load_contract(path: str | Path | None = None) -> dict[str, Any]:
    return validate_contract(_read_json(path or CONTRACT_DIR / "provider_contract.json"))


def decide_runtime_mode(contract: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    policy = contract["runtime_mode_policy"]
    modes = {item["id"]: item for item in contract["runtime_modes"]}
    if inputs.get("pc_node_connected") is True and inputs.get("pc_provider_ready") is True:
        mode, reason = "pc_boosted", policy["reasons"]["pc_boosted"]
    elif (inputs.get("internet_online") is True and inputs.get("android_provider_ready") is True
          and inputs.get("android_auth_method") in policy["cloud_autonomous_auth_methods"]):
        mode, reason = "cloud_autonomous", policy["reasons"]["cloud_autonomous"]
    else:
        mode = "offline_no_ai"
        reason = policy["reasons"]["offline_without_internet" if inputs.get("internet_online") is not True else "offline_with_internet"]
    item = modes[mode]
    return {"mode": mode, "label": item["label"], "requires_pc": item["requires_pc"], "reason": reason}


def check_auth(contract: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    policy = contract["auth_policy"]
    methods = {m["id"]: m for m in contract["allowed_auth_methods"]}
    method, platform = inputs.get("method"), inputs.get("platform")
    if method in {p["id"] for p in contract["forbidden_practices"]}:
        reason = "forbidden_practice"
    elif method not in methods:
        reason = "unknown_method"
    elif platform not in methods[method]["platforms"]:
        reason = "platform_not_supported"
    elif methods[method].get("requires_official_support") is True and inputs.get("official_support_verified") is not True:
        reason = "official_support_unverified"
    elif (inputs.get("credential_storage") not in methods[method]["credential_storage"]
          or inputs.get("credential_storage") not in policy["credential_storage_by_platform"].get(platform, [])):
        reason = "insecure_storage"
    else:
        reason = "ok"
    return {"allowed": reason == "ok", "reason": reason}


def check_paid_call(contract: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    policy = contract["budget_policy"]
    billing = inputs.get("billing")
    if billing not in policy["billing_types"]:
        reason = "unknown_billing"
    elif billing != "paid_api":
        reason = "not_paid"
    elif inputs.get("paid_calls_enabled") is not True:
        reason = "paid_calls_disabled"
    elif inputs.get("human_authorized") is not True:
        reason = "missing_authorization"
    else:
        limit, spent, cost = (inputs.get(k) for k in ("monthly_limit_cents", "spent_cents", "estimated_cost_cents"))
        if type(limit) is not int or limit <= 0:
            reason = "missing_budget_limit"
        elif type(spent) is not int or spent < 0:
            reason = "unknown_spend"
        elif type(cost) is not int or cost <= 0:
            reason = "invalid_cost"
        elif spent + cost > limit:
            reason = "budget_exceeded"
        else:
            reason = "ok"
    return {"allowed": reason in {"not_paid", "ok"}, "reason": reason}


def cooperative_backoff(contract: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    attempt = inputs.get("attempt")
    if type(attempt) is not int or attempt < 1:
        _fail()
    waits = []
    for key in ("retry_after_seconds", "shared_cooldown_remaining_seconds"):
        value = inputs.get(key)
        if value is not None and (type(value) is not int or value < 0):
            _fail()
        waits.append(value or 0)
    policy = contract["rate_limit_policy"]
    own = min(policy["max_backoff_seconds"], policy["base_seconds"] * policy["factor"] ** (attempt - 1))
    return {"retry": attempt < policy["max_attempts"], "wait_seconds": max(own, *waits)}


def session_reset(contract: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    try:
        return {**contract["session_reset"]["events"][inputs.get("event")], **contract["session_reset"]["invariants"]}
    except (KeyError, TypeError):
        _fail()


def redact(contract: dict[str, Any], value: Any) -> Any:
    policy = contract["secret_redaction"]
    if isinstance(value, str):
        for pattern in policy["text_patterns"]:
            value = re.sub(pattern["regex"], policy["placeholder"], value)
        return value
    if isinstance(value, dict):
        sensitive = {key.lower() for key in policy["sensitive_keys"]}
        return {key: policy["placeholder"] if isinstance(key, str) and key.lower() in sensitive else redact(contract, item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(contract, item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(contract, item) for item in value)
    return value


def check_compatibility(contract: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    components = contract["compatibility"]["components"]
    component, version = inputs.get("component"), inputs.get("contract_version")
    if component not in components:
        reason = "unknown_component"
    elif not isinstance(version, str) or re.fullmatch(r"\d+\.\d+\.\d+", version) is None:
        reason = "not_exact_version"
    elif version not in components[component]:
        reason = "unsupported_version"
    else:
        reason = "ok"
    return {"compatible": reason == "ok", "reason": reason}


def _redaction_vector(contract: dict[str, Any], inputs: dict[str, Any]) -> dict[str, Any]:
    if "text_parts" in inputs:
        return {"text": redact(contract, "".join(inputs["text_parts"]))}
    return {"object": redact(contract, inputs["object"])}


SUITES = {
    "runtime_mode": decide_runtime_mode,
    "auth": check_auth,
    "budget": check_paid_call,
    "backoff": cooperative_backoff,
    "session_reset": session_reset,
    "redaction": _redaction_vector,
    "compatibility": check_compatibility,
}


def validate_vectors(contract: dict[str, Any], vectors: Any) -> dict[str, Any]:
    validate_contract(contract)
    if not isinstance(vectors, dict) or set(vectors) != {"contract", "schema_version", "vectors"} or vectors.get("contract") != _CONTRACT_ID or vectors.get("schema_version") != CONTRACT_VERSION:
        _fail()
    suites = vectors.get("vectors")
    if not isinstance(suites, dict) or set(suites) != _SUITE_NAMES:
        _fail()
    ids: set[str] = set()
    try:
        for name, items in suites.items():
            if not isinstance(items, list) or not items:
                _fail()
            for item in items:
                if not isinstance(item, dict) or set(item) != {"id", "input", "expected"} or not isinstance(item["id"], str) or not item["id"] or item["id"] in ids or not isinstance(item["input"], dict) or not isinstance(item["expected"], dict):
                    _fail()
                ids.add(item["id"])
                expected = item["expected"]
                actual = _redaction_vector(contract, item["input"]) if name == "redaction" else SUITES[name](contract, item["input"])
                if actual != expected:
                    _fail()
    except HefestoError:
        _fail()
    except (KeyError, TypeError, ValueError, OverflowError, re.error):
        _fail()
    return vectors


def load_vectors(path: str | Path | None = None, contract: dict[str, Any] | None = None) -> dict[str, Any]:
    current = validate_contract(contract) if contract is not None else load_contract()
    return validate_vectors(current, _read_json(path or CONTRACT_DIR / "provider_vectors.json"))
