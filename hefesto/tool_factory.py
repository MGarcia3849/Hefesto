"""Fábrica local de propuestas de herramientas; nunca instala ni ejecuta código.

La autoridad es una copia independiente protegida por los hooks y el sandbox del
lanzador. No ofrece aislamiento frente a un proceso con control total de la cuenta.
HEFESTO_HOME debe proceder de la configuración fiable del lanzador.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Any, Callable

from hefesto import approval, util
from hefesto.util import HefestoError

SCHEMA_VERSION = 1
TOOL_ID = "hefesto.tool_factory"
STATUSES = ("proposed", "audited", "rejected", "approved")
ALLOWED_LICENSES = ("MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "MPL-2.0")
FORBIDDEN_CAPABILITIES = {
    "offensive": ("exploit_development", "malware_generation", "credential_theft", "ransomware"),
    "evasion": ("edr_evasion", "antivirus_bypass", "log_tampering", "detection_evasion"),
    "surveillance": ("covert_tracking", "mass_surveillance", "stalkerware", "face_identification"),
}
KNOWN_PERMISSIONS = ("fs.read", "fs.write.workdir", "text.parse", "image.read")
SANDBOX = {"network": False, "subprocess": False, "filesystem": "workdir", "install": "manual"}
PROPOSAL_FIELDS = ("name", "version", "license", "provenance", "description", "permissions", "capabilities",
                   "dependencies", "code", "install", "inherits_permissions")
RECORD_FIELDS = ("id", "status", "proposal", "proposed_at")
AUDIT_FIELDS = ("id", "ok", "findings", "license", "version_pinned", "provenance", "audited_at")
CONTRACT_FIELDS = ("schema_version", "tool_id", "name", "version", "license", "provenance", "permissions",
                   "capabilities", "sandbox", "sbom_sha256", "requires_approval", "created_at")
APPROVAL_FIELDS = ("tool_id", "contract_sha256", "permissions", "approver", "channel", "approved_at")
FINDING_REASONS = ("missing_license", "incompatible_license", "missing_provenance", "unpinned_version",
                   "forbidden_capability", "auto_install", "remote_code_unreviewed", "permission_inheritance")
REASONS = ("invalid_proposal", "unknown_tool", "not_audited", "missing_contract", "not_human",
           "permission_not_requested", "tampered_record")


class ToolFactoryError(HefestoError):
    """Error controlado de la fábrica."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _stamp(clock: Callable[[], float]) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tool_dir(store: Path, tool_id: str) -> Path:
    if not isinstance(tool_id, str) or not re.fullmatch(r"tool-[0-9a-f]{16}", tool_id):
        raise ToolFactoryError("unknown_tool")
    return Path(store) / tool_id


def _read(store: Path, tool_id: str, filename: str) -> Any:
    folder = tool_dir(store, tool_id)
    path = folder / filename
    if not path.is_file():
        raise ToolFactoryError("unknown_tool")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as exc:
        raise ToolFactoryError("tampered_record") from exc


def _write(folder: Path, filename: str, value: Any) -> None:
    util.atomic_write_json(folder / filename, value)


def _checkout_roots(start: Path) -> set[Path]:
    """Read only Git location metadata, without invoking Git or executing hooks."""
    roots: set[Path] = set()
    for candidate in (start, *start.parents):
        marker = candidate / ".git"
        if not marker.exists():
            continue
        roots.add(candidate)
        gitdir = marker
        if marker.is_file():
            text = marker.read_text(encoding="utf-8").strip()
            if not text.startswith("gitdir: "):
                raise ToolFactoryError("tampered_record")
            gitdir = (candidate / text[8:]).resolve()
        common = gitdir
        if (gitdir / "commondir").is_file():
            common = (gitdir / (gitdir / "commondir").read_text(encoding="utf-8").strip()).resolve()
        if common.name == ".git":
            roots.add(common.parent.resolve())
        # Each linked checkout has a back pointer to its .git file.
        for pointer in (common / "worktrees").glob("*/gitdir"):
            roots.add(Path(pointer.read_text(encoding="utf-8").strip()).resolve().parent)
        break
    return roots


def _authority_path(store: Path) -> Path:
    """Independent local copy outside the store and project worktree."""
    try:
        root = Path(store).resolve()
        project = root.parent.parent if root.parent.name == ".hefesto" else root
        project_id = hashlib.sha256(str(project).casefold().encode("utf-8")).hexdigest()[:16]
        path = (util.hefesto_home() / "visual-approvals" / f"tool-{project_id}.json").resolve()
        roots = {root} | _checkout_roots(root) | _checkout_roots(Path.cwd().resolve())
        if any(path.is_relative_to(checkout) for checkout in roots):
            raise ToolFactoryError("tampered_record")
        return path
    except (OSError, ValueError, RuntimeError) as exc:
        raise ToolFactoryError("tampered_record") from exc


def _approval_authority(store: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(_authority_path(store).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, TypeError, AttributeError, HefestoError):
        return None


def _save_approval_authority(store: Path, tool_id: str, value: dict[str, Any]) -> None:
    if not approval.human_channel():
        raise ToolFactoryError("not_human")
    path = _authority_path(store)
    entries = _approval_authority(store) or {"version": 1, "approvals": {}}
    approvals = entries.get("approvals")
    if entries.get("version") != 1 or not isinstance(approvals, dict):
        approvals = {}
        entries = {"version": 1, "approvals": approvals}
    approvals[tool_id] = copy.deepcopy(value)
    try:
        util.atomic_write_json(path, entries)
    except OSError as exc:
        raise ToolFactoryError("tampered_record") from exc


def _valid_proposal(value: Any) -> bool:
    if not isinstance(value, dict) or tuple(value) != PROPOSAL_FIELDS:
        return False
    if not isinstance(value["name"], str) or not value["name"] or re.search(r"[\r\n\x00-\x1f]", value["name"]):
        return False
    if not isinstance(value["version"], str) or not value["version"]:
        return False
    if not isinstance(value["license"], str) or not isinstance(value["provenance"], str):
        return False
    if not isinstance(value["description"], str):
        return False
    if not isinstance(value["permissions"], list) or not all(isinstance(x, str) for x in value["permissions"]):
        return False
    if not isinstance(value["capabilities"], list) or not all(isinstance(x, str) for x in value["capabilities"]):
        return False
    if not isinstance(value["dependencies"], list) or not all(
            isinstance(d, dict) and tuple(d) == ("name", "version", "license")
            and all(isinstance(d[k], str) for k in ("name", "version", "license")) for d in value["dependencies"]):
        return False
    code = value["code"]
    if not isinstance(code, dict) or tuple(code) != ("kind", "reviewed", "sha256") \
            or not isinstance(code["kind"], str) or not isinstance(code["reviewed"], bool) \
            or not isinstance(code["sha256"], str):
        return False
    if not isinstance(value["install"], dict) or tuple(value["install"]) != ("mode",) \
            or not isinstance(value["install"]["mode"], str):
        return False
    return isinstance(value["inherits_permissions"], bool)


def propose(store: Path, proposal: dict[str, Any], clock: Callable[[], float] = time.time) -> dict[str, Any]:
    if not _valid_proposal(proposal):
        raise ToolFactoryError("invalid_proposal")
    snapshot = copy.deepcopy(proposal)
    tool_id = "tool-" + _sha(snapshot)[:16]
    folder = tool_dir(store, tool_id)
    if folder.exists():
        if _read(store, tool_id, "proposal.json") != snapshot:
            raise ToolFactoryError("tampered_record")
        existing, _ = _record(store, tool_id)
        if existing.get("status") == "rejected":
            existing["status"] = "proposed"
            _write(folder, "record.json", existing)
        return copy.deepcopy(existing)
    record = dict(zip(RECORD_FIELDS, (tool_id, "proposed", snapshot, _stamp(clock))))
    folder.mkdir(parents=True, exist_ok=True)
    _write(folder, "proposal.json", snapshot)
    _write(folder, "record.json", record)
    return copy.deepcopy(record)


def _record(store: Path, tool_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    record = _read(store, tool_id, "record.json")
    proposal = _read(store, tool_id, "proposal.json")
    if not isinstance(record, dict) or tuple(record) != RECORD_FIELDS or record.get("id") != tool_id \
            or not _valid_proposal(proposal) or record.get("status") not in STATUSES \
            or record.get("proposal") != proposal or "tool-" + _sha(proposal)[:16] != tool_id:
        raise ToolFactoryError("tampered_record")
    return record, proposal


def _audit_proposal(tool_id: str, proposal: dict[str, Any], timestamp: str) -> dict[str, Any]:
    """Pure policy evaluation; persisted reports never confer authority."""
    findings: set[str] = set()
    def license_finding(value: Any) -> None:
        if value in ("", "NOASSERTION"):
            findings.add("missing_license")
        elif value not in ALLOWED_LICENSES:
            findings.add("incompatible_license")
    license_finding(proposal["license"])
    for dependency in proposal["dependencies"]:
        license_finding(dependency["license"])
        if not re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", dependency["version"]):
            findings.add("unpinned_version")
    if not proposal["provenance"].strip(): findings.add("missing_provenance")
    pinned = bool(re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", proposal["version"]))
    if not pinned: findings.add("unpinned_version")
    forbidden = {item for group in FORBIDDEN_CAPABILITIES.values() for item in group}
    if forbidden.intersection(proposal["capabilities"]): findings.add("forbidden_capability")
    if proposal["install"]["mode"] != "manual": findings.add("auto_install")
    code = proposal["code"]
    if code["kind"] not in ("local", "remote") or code["reviewed"] is not True \
            or not re.fullmatch(r"[0-9a-fA-F]{64}", code["sha256"]):
        findings.add("remote_code_unreviewed")
    forbidden_keys = {re.sub(r"[^a-z0-9]", "", item.strip().lower()) for group in FORBIDDEN_CAPABILITIES.values()
                      for item in group}
    normalized = [unicodedata.normalize("NFKC", item).casefold() for item in proposal["capabilities"]]
    capability_keys = {re.sub(r"[^a-z0-9]", "", item) for item in normalized}
    if forbidden_keys & capability_keys or any(
            not re.fullmatch(r"[a-z][a-z0-9_]*", item) or item != original
            for item, original in zip(normalized, proposal["capabilities"])):
        findings.add("forbidden_capability")
    if proposal["inherits_permissions"] or any(
            permission != permission.strip() or permission not in KNOWN_PERMISSIONS
            for permission in proposal["permissions"]):
        findings.add("permission_inheritance")
    ordered = sorted(findings)
    report = dict(zip(AUDIT_FIELDS, (tool_id, not ordered, ordered, proposal["license"], pinned,
                                    proposal["provenance"], timestamp)))
    return report


def audit(store: Path, tool_id: str, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    record, proposal = _record(store, tool_id)
    report = _audit_proposal(tool_id, proposal, _stamp(clock))
    record["status"] = "audited" if report["ok"] else "rejected"
    _write(tool_dir(store, tool_id), "record.json", record)
    _write(tool_dir(store, tool_id), "audit.json", report)
    (tool_dir(store, tool_id) / "approval.json").unlink(missing_ok=True)
    return report


def _passing(store: Path, tool_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    record, proposal = _record(store, tool_id)
    if not (tool_dir(store, tool_id) / "audit.json").is_file() or record.get("status") not in ("audited", "approved"):
        raise ToolFactoryError("not_audited")
    report = _read(store, tool_id, "audit.json")
    if not isinstance(report, dict) or tuple(report) != AUDIT_FIELDS \
            or not isinstance(report.get("audited_at"), str):
        raise ToolFactoryError("not_audited")
    calculated = _audit_proposal(tool_id, proposal, report["audited_at"])
    if not calculated["ok"] or calculated != report:
        raise ToolFactoryError("not_audited")
    return record, proposal, report


def build_sbom(store: Path, tool_id: str, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    _, proposal, _ = _passing(store, tool_id)
    components = [{"type": "library", "name": d["name"], "version": d["version"],
                   "licenses": [{"license": {"id": d["license"]}}]} for d in proposal["dependencies"]]
    sbom = {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "serialNumber": "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, tool_id)),
            "metadata": {"timestamp": _stamp(clock), "component": {"type": "application", "name": proposal["name"],
                          "version": proposal["version"], "licenses": [{"license": {"id": proposal["license"]}}]}},
            "components": components}
    _write(tool_dir(store, tool_id), "sbom.json", sbom)
    return copy.deepcopy(sbom)


def build_contract(store: Path, tool_id: str, clock: Callable[[], float] = time.time) -> dict[str, Any]:
    _, proposal, _ = _passing(store, tool_id)
    sbom = build_sbom(store, tool_id, clock=clock)
    contract = dict(zip(CONTRACT_FIELDS, (SCHEMA_VERSION, tool_id, proposal["name"], proposal["version"],
        proposal["license"], proposal["provenance"], copy.deepcopy(proposal["permissions"]),
        copy.deepcopy(proposal["capabilities"]), copy.deepcopy(SANDBOX), _sha(sbom), True, _stamp(clock))))
    _write(tool_dir(store, tool_id), "contract.json", contract)
    return copy.deepcopy(contract)


def _validated_artifacts(store: Path, tool_id: str, proposal: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    contract = _read(store, tool_id, "contract.json")
    sbom = _read(store, tool_id, "sbom.json")
    if not isinstance(contract, dict) or tuple(contract) != CONTRACT_FIELDS:
        raise ToolFactoryError("tampered_record")
    if not isinstance(sbom, dict) or sbom.get("bomFormat") != "CycloneDX" or sbom.get("specVersion") != "1.5":
        raise ToolFactoryError("tampered_record")
    if not isinstance(sbom.get("metadata"), dict) or not _valid_timestamp(sbom["metadata"].get("timestamp")) \
            or not _valid_timestamp(contract.get("created_at")):
        raise ToolFactoryError("tampered_record")
    expected_sbom = {
        "bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
        "serialNumber": "urn:uuid:" + str(uuid.uuid5(uuid.NAMESPACE_URL, tool_id)),
        "metadata": {"timestamp": sbom.get("metadata", {}).get("timestamp"), "component": {
            "type": "application", "name": proposal["name"], "version": proposal["version"],
            "licenses": [{"license": {"id": proposal["license"]}}]}},
        "components": [{"type": "library", "name": d["name"], "version": d["version"],
                        "licenses": [{"license": {"id": d["license"]}}]} for d in proposal["dependencies"]],
    }
    if _canonical(sbom) != _canonical(expected_sbom):
        raise ToolFactoryError("tampered_record")
    expected_contract = dict(zip(CONTRACT_FIELDS, (SCHEMA_VERSION, tool_id, proposal["name"], proposal["version"],
        proposal["license"], proposal["provenance"], proposal["permissions"], proposal["capabilities"],
        SANDBOX, _sha(sbom), True, contract.get("created_at"))))
    if _canonical(contract) != _canonical(expected_contract):
        raise ToolFactoryError("tampered_record")
    return contract, sbom


def _valid_timestamp(value: Any) -> bool:
    from datetime import datetime
    if not isinstance(value, str):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
        return True
    except ValueError:
        return False


def _valid_approver(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 200 and value == value.strip() \
        and all(unicodedata.category(char)[0] != "C" for char in value)


def _valid_permissions(value: Any, requested: list[str]) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item in requested
                                         and item in KNOWN_PERMISSIONS for item in value)


def approve(store: Path, tool_id: str, permissions: list[str], approver: str,
            clock: Callable[[], float] = time.time) -> dict[str, Any]:
    if not approval.human_channel(): raise ToolFactoryError("not_human")
    if not _valid_approver(approver):
        raise ToolFactoryError("not_human")
    _, proposal, _ = _passing(store, tool_id)
    if not (tool_dir(store, tool_id) / "contract.json").is_file() or not (tool_dir(store, tool_id) / "sbom.json").is_file():
        raise ToolFactoryError("missing_contract")
    contract, _ = _validated_artifacts(store, tool_id, proposal)
    if not _valid_permissions(permissions, proposal["permissions"]):
        raise ToolFactoryError("permission_not_requested")
    channel = "human"
    record = dict(zip(APPROVAL_FIELDS, (tool_id, hashlib.sha256(_canonical(contract)).hexdigest(),
        list(dict.fromkeys(permissions)), approver, channel, _stamp(clock))))
    _save_approval_authority(store, tool_id, record)
    _write(tool_dir(store, tool_id), "approval.json", record)
    stored = _read(store, tool_id, "record.json")
    stored["status"] = "approved"
    _write(tool_dir(store, tool_id), "record.json", stored)
    return copy.deepcopy(record)


def is_approved(store: Path, tool_id: str) -> bool:
    try:
        record, proposal, _ = _passing(store, tool_id)
        approval_record = _read(store, tool_id, "approval.json")
        contract, _ = _validated_artifacts(store, tool_id, proposal)
        authority = _approval_authority(store)
        authoritative = authority.get("approvals", {}).get(tool_id) if authority else None
        if not isinstance(approval_record, dict) or tuple(approval_record) != APPROVAL_FIELDS \
                or not _valid_approver(approval_record.get("approver")) \
                or not _valid_timestamp(approval_record.get("approved_at")) \
                or not _valid_permissions(approval_record.get("permissions"), proposal["permissions"]):
            return False
        digest = hashlib.sha256(_canonical(contract)).hexdigest()
        return record["status"] == "approved" and approval_record["tool_id"] == tool_id \
            and approval_record["channel"] == "human" and approval_record["contract_sha256"] == digest \
            and set(approval_record["permissions"]) <= set(proposal["permissions"]) \
            and authoritative == approval_record and authority.get("version") == 1
    except (ToolFactoryError, KeyError, TypeError, AttributeError):
        return False


def effective_permissions(store: Path, tool_id: str) -> list:
    if not is_approved(store, tool_id): return []
    return list(_read(store, tool_id, "approval.json")["permissions"])


def status(store: Path, tool_id: str) -> str:
    try:
        record, _ = _record(store, tool_id)
    except ToolFactoryError as exc:
        if exc.reason == "tampered_record": return "rejected"
        raise
    if record.get("status") == "approved" and not is_approved(store, tool_id):
        return "audited" if (tool_dir(store, tool_id) / "audit.json").exists() else "proposed"
    return record["status"]
