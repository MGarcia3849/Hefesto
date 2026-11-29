"""Opt-in pairing and authenticated message primitives for Hefesto Connect.

This module deliberately performs no network discovery or socket operations. A
transport may use the pinned certificates and message verifier below.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import ssl
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from . import util

PROTOCOL = "hefesto-connect/1"
SERVICE_TYPE = "_hefesto._tcp.local."
QR_PREFIX = "hefesto-connect:1:"
MAX_PAYLOAD = 1_048_576
REPLAY_WINDOW = 60
PAIRING_TTL = 300
MAX_ATTEMPTS = 5
SIGNATURE_DOMAIN = b"hefesto-connect/1\n"
NODE_RE = re.compile(r"^[0-9a-f]{32}$")
NONCE_RE = re.compile(r"^[0-9a-f]{32,128}$")
IDENT_RE = re.compile(r"^[a-z][a-z0-9]*([._-][a-z0-9]+)*$")
NETWORKS = tuple(ipaddress.ip_network(x) for x in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "169.254.0.0/16", "::1/128", "fc00::/7", "fe80::/10"))
SHELL_KEYS = {"args", "argv", "cmd", "code", "command", "command_line", "exec", "script", "shell", "shell_command"}
FORBIDDEN_TOOLS = {"shell", "sh", "bash", "zsh", "cmd", "powershell", "pwsh", "python", "node", "wsl"}
OPERATIONS = {"capability.describe", "job.submit", "job.status", "job.cancel"}
ENVELOPE = {"protocol", "node_id", "recipient_id", "credential_version", "timestamp", "nonce", "project", "tool", "operation", "payload", "signature"}
ORDER = ("disabled", "payload_too_large", "malformed", "wrong_recipient", "mutual_auth_required", "certificate_revoked", "unknown_node", "node_revoked", "certificate_mismatch", "credential_revoked", "invalid_signature", "stale_timestamp", "replay", "arbitrary_shell_forbidden", "operation_not_allowed", "scope_denied")


class ConnectError(util.HefestoError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(f"Hefesto Connect: {reason}.")


def _fail(reason: str) -> None:
    raise ConnectError(reason)


def fingerprint(certificate: bytes | None) -> str:
    if not isinstance(certificate, bytes) or not certificate:
        _fail("mutual_auth_required")
    return hashlib.sha256(certificate).hexdigest()


def verify_fingerprint(certificate: bytes, expected: str) -> None:
    if fingerprint(certificate) != expected:
        _fail("fingerprint_mismatch")


def validate_address(host: Any, port: Any) -> tuple[str, int]:
    try:
        if not isinstance(host, str) or not host or host.strip() != host:
            raise ValueError
        address = ipaddress.ip_address(host)
        if not any(address.version == net.version and address in net for net in NETWORKS):
            raise ValueError
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError
    except (ValueError, TypeError):
        _fail("invalid_address")
    return host, port


def sign_message(message: dict[str, Any], credential: str) -> dict[str, Any]:
    body = {k: v for k, v in message.items() if k != "signature"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    try:
        key = bytes.fromhex(credential)
    except (TypeError, ValueError):
        _fail("invalid_signature")
    return {**body, "signature": hmac.new(key, SIGNATURE_DOMAIN + raw, hashlib.sha256).hexdigest()}


def parse_pairing_qr(text: str) -> dict[str, Any]:
    try:
        if not isinstance(text, str) or not text.startswith(QR_PREFIX):
            raise ValueError
        data = json.loads(text[len(QR_PREFIX):], object_pairs_hook=_unique, parse_constant=_bad_constant)
        if not isinstance(data, dict) or set(data) != {"node_id", "host", "port", "fingerprint", "code"}:
            raise ValueError
        if not NODE_RE.fullmatch(data["node_id"]) or not re.fullmatch(r"[0-9a-f]{64}", data["fingerprint"]):
            raise ValueError
        validate_address(data["host"], data["port"])
        if not isinstance(data["code"], str) or len(data["code"]) < 8:
            raise ValueError
        return data
    except (ValueError, TypeError, KeyError, json.JSONDecodeError, ConnectError):
        _fail("malformed")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate")
        result[key] = value
    return result


def _bad_constant(_value: str) -> None:
    raise ValueError("invalid constant")


def tls_context(server: bool, certfile: str, keyfile: str, peer_certificates: list[bytes]) -> ssl.SSLContext:
    if not peer_certificates:
        _fail("mutual_auth_required")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(certfile, keyfile)
    context.load_verify_locations(cadata="\n".join(ssl.DER_cert_to_PEM_cert(c) for c in peer_certificates))
    return context


class ConnectService:
    def __init__(self, directory: str | Path | None = None, clock: Callable[[], float] = time.time):
        self.directory = Path(directory) if directory is not None else util.state_home() / "connect"
        self.path = self.directory / "state.json"
        self.clock = clock

    def _read(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"), object_pairs_hook=_unique, parse_constant=_bad_constant)
            if not isinstance(data, dict) or set(data) != {"enabled", "node_id", "bind", "fingerprint", "nodes", "revoked", "offer", "replay"}:
                raise ValueError
            if type(data["enabled"]) is not bool or not isinstance(data["nodes"], dict) or not isinstance(data["revoked"], list) or not isinstance(data["replay"], dict):
                raise ValueError
            if data["node_id"] is not None and (not isinstance(data["node_id"], str) or not NODE_RE.fullmatch(data["node_id"])):
                raise ValueError
            if data["enabled"]:
                bind = data["bind"]
                if not isinstance(bind, dict) or set(bind) != {"host", "port"}:
                    raise ValueError
                validate_address(bind["host"], bind["port"])
                if data["node_id"] is None or not isinstance(data["fingerprint"], str) or not re.fullmatch(r"[0-9a-f]{64}", data["fingerprint"]):
                    raise ValueError
            for node_id, node in data["nodes"].items():
                if not isinstance(node_id, str) or not NODE_RE.fullmatch(node_id) or not isinstance(node, dict):
                    raise ValueError
                required = {"fingerprint", "scopes", "status", "credential_version", "old_credentials"}
                if not required <= set(node) or set(node) - (required | {"credential"}):
                    raise ValueError
                if not re.fullmatch(r"[0-9a-f]{64}", node["fingerprint"]) or node["status"] not in ("paired", "revoked"):
                    raise ValueError
                if type(node["credential_version"]) is not int or node["credential_version"] < 1 or not isinstance(node["scopes"], list):
                    raise ValueError
                if node["status"] == "paired" and (not isinstance(node.get("credential"), str) or not re.fullmatch(r"[0-9a-f]{64}", node["credential"])):
                    raise ValueError
                if node["status"] == "revoked" and "credential" in node:
                    raise ValueError
            if any(not isinstance(fp, str) or not re.fullmatch(r"[0-9a-f]{64}", fp) for fp in data["revoked"]):
                raise ValueError
            if data["offer"] is not None:
                offer = data["offer"]
                if not isinstance(offer, dict) or set(offer) != {"code_hash", "expires_at", "attempts", "scopes"}:
                    raise ValueError
                if not re.fullmatch(r"[0-9a-f]{64}", offer["code_hash"]) or type(offer["attempts"]) is not int or not 0 <= offer["attempts"] < MAX_ATTEMPTS:
                    raise ValueError
            if any(not isinstance(key, str) or type(value) is not int for key, value in data["replay"].items()):
                raise ValueError
            return data
        except Exception as exc:
            raise ConnectError("state_invalid") from exc

    def _write(self, data: dict[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(prefix=".connect-", dir=self.directory)
        try:
            if os.name != "nt": os.chmod(name, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(data, stream, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(name, self.path)
            if os.name != "nt": os.chmod(self.path, 0o600)
        finally:
            try: os.unlink(name)
            except FileNotFoundError: pass

    def _empty(self) -> dict[str, Any]:
        return {"enabled": False, "node_id": None, "bind": None, "fingerprint": None, "nodes": {}, "revoked": [], "offer": None, "replay": {}}

    def status(self) -> dict[str, Any]:
        data = self._read() or self._empty()
        return {"enabled": data["enabled"], "node_id": data["node_id"], "bind": data["bind"], "fingerprint": data["fingerprint"], "nodes": len(data["nodes"])}

    def nodes(self) -> list[dict[str, Any]]:
        data = self._read() or self._empty()
        return [{"node_id": n, "fingerprint": v["fingerprint"], "scopes": v["scopes"], "status": v["status"], "credential_version": v["credential_version"]} for n, v in sorted(data["nodes"].items())]

    def enable(self, host: str, port: int, certificate: bytes) -> dict[str, Any]:
        validate_address(host, port)
        fp = fingerprint(certificate)
        data = self._read() or self._empty()
        if data["node_id"] is None:
            data["node_id"] = secrets.token_hex(16)
        data.update(enabled=True, bind={"host": host, "port": port}, fingerprint=fp, offer=None)
        self._write(data)
        return self.status()

    def disable(self) -> dict[str, Any]:
        data = self._read() or self._empty()
        data.update(enabled=False, offer=None)
        self._write(data)
        return self.status()

    def announcement(self) -> dict[str, Any]:
        d = self._read() or self._empty()
        if not d["enabled"]: _fail("disabled")
        nid = d["node_id"]
        return {"service_type": SERVICE_TYPE, "instance": f"{nid}.{SERVICE_TYPE}", "port": d["bind"]["port"], "txt": {"proto": "1", "id": nid}}

    def start_pairing(self, scopes: list[dict[str, str]]) -> dict[str, Any]:
        data = self._read() or self._empty()
        if not data["enabled"]: _fail("disabled")
        if not isinstance(scopes, list): _fail("invalid_scope")
        normalized = []
        for scope in scopes:
            if not isinstance(scope, dict) or set(scope) != {"project", "tool", "operation"}: _fail("invalid_scope")
            if any(not isinstance(v, str) or len(v) > 64 or not IDENT_RE.fullmatch(v) for v in scope.values()): _fail("invalid_scope")
            if scope["tool"] in FORBIDDEN_TOOLS or scope["operation"] not in OPERATIONS: _fail("invalid_scope")
            if scope not in normalized: normalized.append(dict(scope))
        code = secrets.token_urlsafe(18)
        offer = {"code_hash": hashlib.sha256(code.encode()).hexdigest(), "expires_at": self.clock() + PAIRING_TTL, "attempts": 0, "scopes": normalized}
        data["offer"] = offer; self._write(data)
        qrdata = {"node_id": data["node_id"], "host": data["bind"]["host"], "port": data["bind"]["port"], "fingerprint": data["fingerprint"], "code": code}
        return {**qrdata, "expires_at": offer["expires_at"], "qr": QR_PREFIX + json.dumps(qrdata, sort_keys=True, separators=(",", ":"), ensure_ascii=False)}

    def complete_pairing(self, code: str, node_id: str, certificate: bytes, expected_fingerprint: str) -> dict[str, Any]:
        data = self._read() or self._empty()
        if not data["enabled"]: _fail("disabled")
        offer = data["offer"]
        digest = hashlib.sha256(code.encode() if isinstance(code, str) else b"").hexdigest()
        if offer is None or not hmac.compare_digest(digest, offer["code_hash"]):
            if offer:
                offer["attempts"] += 1
                if offer["attempts"] >= MAX_ATTEMPTS: data["offer"] = None
                self._write(data)
            _fail("pairing_invalid")
        if self.clock() > offer["expires_at"]:
            data["offer"] = None; self._write(data); _fail("pairing_expired")
        if not isinstance(node_id, str) or not NODE_RE.fullmatch(node_id): _fail("malformed")
        fp = fingerprint(certificate)
        if fp != expected_fingerprint:
            data["offer"] = None; self._write(data); _fail("fingerprint_mismatch")
        if fp in data["revoked"]: _fail("certificate_revoked")
        if node_id == data["node_id"] or node_id in data["nodes"] or any(n["fingerprint"] == fp for n in data["nodes"].values()): _fail("node_exists")
        credential = secrets.token_hex(32)
        data["nodes"][node_id] = {"fingerprint": fp, "scopes": offer["scopes"], "status": "paired", "credential_version": 1, "credential": credential, "old_credentials": []}
        data["offer"] = None; self._write(data)
        return {"node_id": node_id, "credential": credential, "credential_version": 1, "scopes": offer["scopes"]}

    def rotate_credential(self, node_id: str) -> dict[str, Any]:
        d = self._read() or self._empty(); n = d["nodes"].get(node_id)
        if n is None: _fail("unknown_node")
        if n["status"] == "revoked": _fail("node_revoked")
        n["credential_version"] += 1; n["credential"] = secrets.token_hex(32); n["old_credentials"] = []
        self._write(d)
        return {"node_id": node_id, "credential": n["credential"], "credential_version": n["credential_version"]}

    def revoke(self, node_id: str) -> None:
        d = self._read() or self._empty(); n = d["nodes"].get(node_id)
        if n is None: _fail("unknown_node")
        if n["status"] != "revoked":
            n["status"] = "revoked"; n.pop("credential", None); n["old_credentials"] = []
            if n["fingerprint"] not in d["revoked"]: d["revoked"].append(n["fingerprint"])
        self._write(d)

    def forget(self, node_id: str) -> None:
        d = self._read() or self._empty()
        if node_id not in d["nodes"]: _fail("unknown_node")
        del d["nodes"][node_id]; self._write(d)

    def verify_message(self, raw: bytes, peer_certificate: bytes | None) -> dict[str, Any]:
        d = self._read() or self._empty()
        if not d["enabled"]: _fail("disabled")
        if not isinstance(raw, bytes): _fail("malformed")
        if len(raw) > MAX_PAYLOAD: _fail("payload_too_large")
        try:
            msg = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_bad_constant)
            if not isinstance(msg, dict) or set(msg) != ENVELOPE: raise ValueError
            if msg["protocol"] != PROTOCOL or not isinstance(msg["node_id"], str) or not NODE_RE.fullmatch(msg["node_id"]): raise ValueError
            if not isinstance(msg["recipient_id"], str) or not NODE_RE.fullmatch(msg["recipient_id"]): raise ValueError
            if type(msg["credential_version"]) is not int or msg["credential_version"] <= 0 or type(msg["timestamp"]) is not int: raise ValueError
            if not isinstance(msg["nonce"], str) or not NONCE_RE.fullmatch(msg["nonce"]): raise ValueError
            if any(not isinstance(msg[k], str) or len(msg[k]) > 64 or not IDENT_RE.fullmatch(msg[k]) for k in ("project", "tool", "operation")): raise ValueError
            if not isinstance(msg["payload"], dict) or not isinstance(msg["signature"], str) or not re.fullmatch(r"[0-9a-f]{64}", msg["signature"]): raise ValueError
        except Exception:
            _fail("malformed")
        if msg["recipient_id"] != d["node_id"]: _fail("wrong_recipient")
        if not isinstance(peer_certificate, bytes) or not peer_certificate: _fail("mutual_auth_required")
        fp = fingerprint(peer_certificate); node_id = msg["node_id"]; node = d["nodes"].get(node_id)
        if fp in d["revoked"]: _fail("certificate_revoked")
        if node is None: _fail("unknown_node")
        if node["status"] == "revoked": _fail("node_revoked")
        if node["fingerprint"] != fp: _fail("certificate_mismatch")
        if msg["credential_version"] < node["credential_version"]: _fail("credential_revoked")
        credential = node.get("credential")
        expected = hmac.new(bytes.fromhex(credential or "00" * 32), SIGNATURE_DOMAIN + json.dumps({k:v for k,v in msg.items() if k != "signature"}, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), hashlib.sha256).hexdigest()
        if msg["credential_version"] != node["credential_version"] or not hmac.compare_digest(msg["signature"], expected): _fail("invalid_signature")
        now = self.clock()
        if abs(now - msg["timestamp"]) > REPLAY_WINDOW: _fail("stale_timestamp")
        replay_key = node_id + ":" + msg["nonce"]
        if replay_key in d["replay"]: _fail("replay")
        def has_shell(obj: Any) -> bool:
            if isinstance(obj, dict): return bool(SHELL_KEYS.intersection(obj)) or any(has_shell(v) for v in obj.values())
            if isinstance(obj, list): return any(has_shell(v) for v in obj)
            return False
        if msg["tool"] in FORBIDDEN_TOOLS or has_shell(msg["payload"]): _fail("arbitrary_shell_forbidden")
        if msg["operation"] not in OPERATIONS: _fail("operation_not_allowed")
        if not any(all(s.get(k) == msg[k] for k in ("project", "tool", "operation")) for s in node["scopes"]): _fail("scope_denied")
        d["replay"] = {k:v for k,v in d["replay"].items() if v + REPLAY_WINDOW >= now}
        d["replay"][replay_key] = msg["timestamp"]
        self._write(d)
        return {k: v for k, v in msg.items() if k != "signature"}
