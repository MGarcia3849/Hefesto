"""Declarative tool manifest validation and an isolated in-memory registry."""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from .interfaces import CapabilityRegistry

_LICENSES = {"0BSD", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "BSL-1.0", "CC0-1.0", "ISC",
             "LGPL-2.1-only", "LGPL-2.1-or-later", "LGPL-3.0-only", "LGPL-3.0-or-later", "MIT", "MIT-0",
             "MPL-2.0", "PSF-2.0", "Python-2.0", "Unlicense", "Zlib"}
_RESERVED = {"args", "argv", "cmd", "code", "command", "command_line", "exec", "script", "shell", "shell_command"}
_INTERPRETERS = re.compile(r"^(sh|ash|bash|dash|zsh|ksh|csh|tcsh|fish|cmd|powershell|pwsh|busybox|env|xargs|sudo|wsl|wscript|cscript|mshta|python[0-9.]*|pythonw|py|pypy[0-9.]*|node|nodejs|deno|bun|ruby|perl|php|lua)([.]exe)?$", re.I)
_ROOT_KEYS = {"schema_version", "id", "version", "description", "spdx_license", "platforms", "dependencies", "inputs", "outputs", "network_requirements", "hardware_requirements", "effects", "permissions", "resource_limits", "risk_level", "cancellation", "verification", "allows_arbitrary_shell"}


class ManifestError(ValueError):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _shell_present(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    if "allows_arbitrary_shell" in data and data["allows_arbitrary_shell"] is not False:
        return True
    inputs = data.get("inputs")
    if isinstance(inputs, list) and any(isinstance(item, dict) and isinstance(item.get("name"), str)
                                        and item["name"].lower() in _RESERVED for item in inputs):
        return True
    permissions = data.get("permissions")
    return isinstance(permissions, list) and any(
        isinstance(item, dict) and isinstance(item.get("target"), str) and item["target"].startswith("binary:")
        and _INTERPRETERS.fullmatch(item["target"][7:]) for item in permissions)


def _forbidden_license(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    values = [data.get("spdx_license")] if "spdx_license" in data else []
    deps = data.get("dependencies")
    if isinstance(deps, list):
        values.extend(item.get("spdx_license") for item in deps if isinstance(item, dict) and "spdx_license" in item)
    return any(isinstance(value, str) and value not in _LICENSES for value in values)


def _schema(value: Any) -> bool:
    if not isinstance(value, dict) or set(value) != _ROOT_KEYS:
        return False
    identifier = r"[a-z][a-z0-9]*([._-][a-z0-9]+)*"
    logical = r"[a-z][a-z0-9_.:/-]*"
    text = lambda x: isinstance(x, str) and 1 <= len(x) <= 500
    def obj(item: Any, keys: set[str]) -> bool:
        return isinstance(item, dict) and set(item) == keys
    def strings(items: Any, allowed: set[str], minimum: int = 0, maximum: int | None = None) -> bool:
        return (isinstance(items, list) and minimum <= len(items) and (maximum is None or len(items) <= maximum)
                and len(items) == len(set(items)) and all(isinstance(x, str) and x in allowed for x in items))
    if value["schema_version"] != "0.1.0" or not isinstance(value["id"], str) or len(value["id"]) > 64 or not re.fullmatch(identifier, value["id"]): return False
    if not isinstance(value["version"], str) or len(value["version"]) > 32 or not re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", value["version"]): return False
    if not text(value["description"]) or value["spdx_license"] not in _LICENSES: return False
    if not strings(value["platforms"], {"windows", "linux", "wsl", "macos", "android"}, 1): return False
    dependencies = value["dependencies"]
    if not isinstance(dependencies, list) or len(dependencies) > 64 or len({json.dumps(x, sort_keys=True) for x in dependencies}) != len(dependencies): return False
    for dep in dependencies:
        if not obj(dep, {"name", "kind", "version", "spdx_license"}) or not isinstance(dep["name"], str) or not re.fullmatch(identifier, dep["name"]): return False
        if dep["kind"] not in {"python", "binary", "tool", "android"} or dep["spdx_license"] not in _LICENSES: return False
        if not isinstance(dep["version"], str) or len(dep["version"]) > 64 or not re.fullmatch(r"[0-9]+([.][0-9]+)*([+-][0-9A-Za-z.]+)?", dep["version"]): return False
    def parameters(items: Any, minimum: int) -> bool:
        if not isinstance(items, list) or not minimum <= len(items) <= 64: return False
        names = []
        for item in items:
            if not obj(item, {"name", "type", "required", "description"}) or not isinstance(item["name"], str) or len(item["name"]) > 64 or not re.fullmatch(r"[a-z][a-z0-9_]*", item["name"]): return False
            if item["type"] not in {"string", "integer", "number", "boolean", "object", "array", "artifact"} or type(item["required"]) is not bool or not text(item["description"]): return False
            names.append(item["name"])
        return len(names) == len(set(names)) and len({json.dumps(x, sort_keys=True) for x in items}) == len(items)
    if not parameters(value["inputs"], 0) or not parameters(value["outputs"], 1): return False
    net = value["network_requirements"]
    if not obj(net, {"mode", "hosts"}) or net["mode"] not in {"none", "local", "allowlist"}: return False
    hosts = net["hosts"]
    if not isinstance(hosts, list) or len(hosts) > 32 or len(hosts) != len(set(hosts)): return False
    if any(not isinstance(h, str) or len(h) > 253 or not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?([.][a-z0-9]([a-z0-9-]*[a-z0-9])?)+", h) for h in hosts): return False
    if (net["mode"] == "allowlist") != bool(hosts): return False
    hw = value["hardware_requirements"]
    if not obj(hw, {"min_ram_mb", "min_disk_mb", "gpu", "devices"}): return False
    for key in ("min_ram_mb", "min_disk_mb"):
        if type(hw[key]) is not int or not 0 <= hw[key] <= 1048576: return False
    if hw["gpu"] not in {"none", "optional", "required"} or not strings(hw["devices"], {"bluetooth", "camera", "gps", "microphone", "nfc", "usb"}): return False
    effects_allowed = {"read_only", "filesystem_write", "filesystem_delete", "network_egress", "process_spawn", "device_access", "external_publish", "paid_call"}
    if not strings(value["effects"], effects_allowed, 1) or ("read_only" in value["effects"] and len(value["effects"]) != 1): return False
    permissions = value["permissions"]
    scopes = {"filesystem.read", "filesystem.write", "network.connect", "process.exec", "device.use", "secrets.use"}
    if not isinstance(permissions, list) or len(permissions) > 64 or len({json.dumps(x, sort_keys=True) for x in permissions}) != len(permissions): return False
    for perm in permissions:
        if not obj(perm, {"scope", "target"}) or perm["scope"] not in scopes or not isinstance(perm["target"], str) or len(perm["target"]) > 200 or not re.fullmatch(logical, perm["target"]) or ".." in perm["target"]: return False
        if perm["scope"] == "process.exec" and (not re.fullmatch(r"binary:[a-z0-9][a-z0-9_.-]*", perm["target"]) or _INTERPRETERS.fullmatch(perm["target"][7:])): return False
    limits = value["resource_limits"]
    if not obj(limits, {"timeout_seconds", "max_memory_mb", "max_output_bytes", "max_processes"}): return False
    for key, maximum in (("timeout_seconds", 3600), ("max_memory_mb", 65536), ("max_output_bytes", 104857600), ("max_processes", 32)):
        if type(limits[key]) is not int or not 1 <= limits[key] <= maximum: return False
    if value["risk_level"] not in {"low", "medium", "high", "critical"}: return False
    cancel = value["cancellation"]
    if not obj(cancel, {"mode", "grace_seconds"}) or cancel["mode"] not in {"cooperative", "terminate", "not_supported"} or type(cancel["grace_seconds"]) is not int or not 0 <= cancel["grace_seconds"] <= 60: return False
    verification = value["verification"]
    if not obj(verification, {"method", "reference"}) or verification["method"] not in {"output_schema", "checksum", "contract_test", "human_review"}: return False
    ref = verification["reference"]
    if not isinstance(ref, str) or len(ref) > 200 or not re.fullmatch(logical, ref) or ".." in ref: return False
    if value["allows_arbitrary_shell"] is not False: return False
    effects = value["effects"]
    exec_perm = any(p["scope"] == "process.exec" for p in permissions)
    if ("process_spawn" in effects) != exec_perm: return False
    if ("network_egress" in effects and net["mode"] not in {"local", "allowlist"}) or ("network_egress" not in effects and net["mode"] != "none"): return False
    if set(effects) & {"filesystem_delete", "external_publish", "paid_call"} and value["risk_level"] not in {"high", "critical"}: return False
    return True


def validate_manifest(data: Any) -> dict[str, Any]:
    try:
        shell = _shell_present(data)
        forbidden = _forbidden_license(data)
        if shell: raise ManifestError("unrestricted_shell")
        if forbidden: raise ManifestError("forbidden_license")
        if not _schema(data): raise ManifestError("invalid_schema")
        return copy.deepcopy(data)
    except ManifestError:
        raise
    except Exception as exc:
        raise ManifestError("invalid_schema") from exc


class InMemoryCapabilityRegistry(CapabilityRegistry):
    def __init__(self) -> None:
        self._tools: dict[tuple[str, str], dict[str, Any]] = {}

    def register(self, manifest: dict[str, Any]) -> dict[str, Any]:
        item = validate_manifest(manifest)
        key = (item["id"], item["version"])
        if key in self._tools: raise ManifestError("duplicate_tool")
        self._tools[key] = copy.deepcopy(item)
        return copy.deepcopy(item)

    def get(self, tool_id: str, version: str | None = None) -> dict[str, Any] | None:
        matches = [(v, item) for (i, v), item in self._tools.items() if i == tool_id and (version is None or v == version)]
        if not matches: return None
        return copy.deepcopy(max(matches, key=lambda pair: tuple(int(x) for x in pair[0].split(".")))[1])

    def list_tools(self, platform: str | None = None) -> list[dict[str, Any]]:
        items = [item for item in self._tools.values() if platform is None or platform in item["platforms"]]
        return [copy.deepcopy(item) for item in sorted(items, key=lambda x: (x["id"], tuple(int(p) for p in x["version"].split("."))))]
