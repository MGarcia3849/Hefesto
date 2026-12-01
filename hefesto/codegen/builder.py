"""Offline project generator. Generated artifacts are declarative and never execute builds."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any

from hefesto import guard
from hefesto.devices.panels import DeviceControlError, ProfileCatalog
from hefesto.util import HefestoError

SCHEMA_VERSION = GENERATOR_VERSION = "0.1.0"
TOOL_ID = "codegen.app"
MANIFEST_NAME = "hefesto-manifest.json"
TEMPLATES = ("python_controller", "kotlin_declarative")
TEMPLATE_FILES = {"python_controller": ("README.md", "controller.py", "profile.json"), "kotlin_declarative": ("README.md", "app/build.gradle.kts", "app/src/main/AndroidManifest.xml", "app/src/main/assets/profile.json", "app/src/main/java/{package}/MainActivity.kt", "build.gradle.kts", "settings.gradle.kts")}
OPTION_FIELDS = ("template", "app_id", "app_name", "version")
MAX_APP_ID_LENGTH, MAX_APP_NAME_LENGTH = 100, 50
PROJECT_FIELDS = ("template", "app_id", "files", "manifest", "manifest_sha256")
MANIFEST_FIELDS = ("schema_version", "generator_version", "template", "app_id", "app_version", "profile", "files", "policy")
FILE_FIELDS = ("path", "size", "sha256")
ARTIFACT_POLICY = {"signed": False, "includes_signing_keys": False, "includes_secrets": False, "auto_install": False, "requires_native_install_confirmation": True}
PROFILE_DOCUMENT_FIELDS = ("schema_version", "app", "profile", "transport", "compatibility", "evidence", "actions")
REASONS = ("invalid_options", "unknown_template", "unsafe_identifier", "unsafe_text", "invalid_profile", "missing_evidence", "unsafe_action", "unknown_profile", "profile_not_verified", "invalid_device", "device_not_authorized", "incompatible_device", "secret_detected", "invalid_project", "unsafe_path", "forbidden_artifact", "integrity_mismatch", "invalid_destination", "destination_not_empty", "invalid_toolchain", "invalid_platform", "invalid_pc")
FORBIDDEN_SUFFIXES = (".apk", ".aab", ".jks", ".keystore", ".p12", ".pfx", ".pem", ".key")
EXPORT_FIELDS = ("destination", "manifest_path", "manifest_sha256", "files", "installed")
TOOLCHAIN_FIELDS = ("components", "complete", "missing")
COMPONENTS = ("java", "javac", "gradle", "android_sdk")
COMPONENT_FIELDS = ("available", "path")
SDK_VARIABLES = ("ANDROID_HOME", "ANDROID_SDK_ROOT")
SDK_DIRECTORIES = ("platforms", "build-tools")
REQUIRED_COMPONENTS = {"python_controller": (), "kotlin_declarative": COMPONENTS}
PLATFORMS = ("windows", "linux", "android")
PC_PLATFORMS = ("windows", "linux")
PC_OWNERSHIP = ("owned", "authorized")
PC_FIELDS = ("node_id", "platform", "ownership", "authorized", "components")
BUILD_MODES = ("no_build_required", "local", "delegate_pc", "blocked")
BUILD_STEPS = {"no_build_required": ("verify_manifest",), "local": ("verify_manifest", "confirm_build", "compile_debug", "confirm_native_install"), "delegate_pc": ("verify_manifest", "confirm_delegation", "transfer_project", "verify_manifest_on_pc", "compile_debug", "return_artifact", "verify_artifact_hash", "confirm_native_install"), "blocked": ()}
BLOCK_REASONS = ("toolchain_incomplete", "no_authorized_pc")
PLAN_FIELDS = ("mode", "manifest_sha256", "platform", "missing", "reasons", "delegate", "steps", "executes", "requires_confirmation", "install")
DELEGATE_FIELDS = ("node_id", "platform")
INSTALL_POLICY = {"automatic": False, "requires_native_confirmation": True}
NATIVE_METHOD = "android_package_installer"
CONFIRMATION_FIELDS = ("artifact_sha256", "method", "confirmed_by", "confirmed")
INSTALL_DECISIONS = ("blocked", "eligible_native_prompt")
INSTALL_REASONS = ("invalid_artifact", "missing_confirmation", "artifact_mismatch", "non_native_confirmation")
INSTALL_FIELDS = ("decision", "reasons", "executes", "automatic", "requires_native_confirmation")

class CodegenError(HefestoError):
    def __init__(self, reason: str):
        self.reason = reason if isinstance(reason, str) and reason in REASONS else "invalid_project"
        super().__init__(f"Code generation: {self.reason}.")

def _fail(reason: str) -> None:
    raise CodegenError(reason)

def canonical_json(value: Any) -> bytes:
    try:
        return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                           allow_nan=False) + "\n").encode("ascii")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        _fail("invalid_project")

_APP_ID = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){1,5}\Z")
_SEMVER = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
_PROFILE_ID = re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*\Z")
_RESERVED = set("abstract assert boolean break byte case catch char class const continue default do double else enum extends final finally float for goto if implements import instanceof int interface long native new package private protected public return short static strictfp super switch synchronized this throw throws transient try void volatile while true false null var val fun object companion when is in as typealias typeof by catch constructor delegate dynamic field file finally get import init param property receiver set setparam actual annotation crossinline data expect external infix inline inner internal noinline open operator out override private protected public reified sealed suspend tailrec vararg".split())
_WINDOWS = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1,10)), *(f"lpt{i}" for i in range(1,10))}

def _safe_id(value: Any) -> bool:
    return isinstance(value, str) and len(value) <= MAX_APP_ID_LENGTH and bool(_APP_ID.fullmatch(value)) and not any(p.lower() in _RESERVED or p.lower() in _WINDOWS for p in value.split("."))

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def _has_secrets(value: Any) -> bool:
    """Scan original strings, including keys, before JSON escaping hides boundaries."""
    pending = [value]
    seen = set()
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            if guard.find_secrets(item):
                return True
        elif isinstance(item, (dict, list, tuple)) and id(item) not in seen:
            seen.add(id(item))
            if isinstance(item, dict):
                pending.extend(item.keys())
                pending.extend(item.values())
            else:
                pending.extend(item)
    return False


def _text_has_secrets(text: str) -> bool:
    if _has_secrets(text):
        return True
    # Exported JSON is untrusted too: inspect decoded strings, not just escapes.
    try:
        document = json.loads(text)
    except (ValueError, RecursionError):
        return False
    return _has_secrets(document)


def generate_project(catalog: Any, device: Any, profile_id: str, profile_version: str, options: Any) -> dict[str, Any]:
    if not isinstance(options, dict) or set(options) != set(OPTION_FIELDS): _fail("invalid_options")
    template = options.get("template")
    if not isinstance(template, str) or template not in TEMPLATES: _fail("unknown_template")
    app_id, name, version = options.get("app_id"), options.get("app_name"), options.get("version")
    if not _safe_id(app_id): _fail("unsafe_identifier")
    if not isinstance(name, str) or len(name) > MAX_APP_NAME_LENGTH or not name or not name[0].isalnum() or not name[-1].isalnum() or any(not (c.isalnum() or c in " ._-") for c in name): _fail("unsafe_text")
    if not isinstance(version, str) or not _SEMVER.fullmatch(version): _fail("invalid_options")
    try: profile = catalog.require_verified(profile_id, profile_version, device)
    except DeviceControlError as exc:
        reason = exc.reason if exc.reason in ("unknown_profile", "profile_not_verified", "invalid_device", "device_not_authorized", "incompatible_device") else "invalid_profile"
        _fail(reason)
    except Exception: _fail("invalid_profile")
    _validate_profile(profile)
    if profile["profile_id"] != profile_id or profile["version"] != profile_version:
        _fail("invalid_profile")
    if _has_secrets(options):
        _fail("secret_detected")
    compat = profile["compatibility"]
    profdoc = {"schema_version": SCHEMA_VERSION, "app": {"id": app_id, "name": name, "version": version}, "profile": {"profile_id": profile["profile_id"], "version": profile["version"]}, "transport": profile["transport"], "compatibility": {k: sorted(compat[k]) for k in ("models", "firmware", "platforms")}, "evidence": sorted(({"kind": e["kind"], "sha256": e["sha256"]} for e in profile["evidence"]), key=lambda x:(x["sha256"],x["kind"])), "actions": sorted(copy.deepcopy(profile["actions"]), key=lambda x:x["action"])}
    profile_text = canonical_json(profdoc).decode("ascii")
    readme = f"# {name}\n\nGenerated declarative project `{app_id}` (version {version}).\n\nNo signing keys or installable binaries are included. Android installation, if built separately, requires confirmation in the native installer.\n"
    files = {"README.md": readme}
    profile_path = "profile.json" if template == "python_controller" else "app/src/main/assets/profile.json"
    files[profile_path] = profile_text
    if template == "python_controller":
        files["controller.py"] = '"""Inert controller skeleton; profile actions are data."""\nfrom __future__ import annotations\nimport argparse\nimport json\nfrom pathlib import Path\nfrom typing import Any\n\ndef load_profile(path: str | Path = "profile.json") -> dict[str, Any]:\n    return json.loads(Path(path).read_text(encoding="utf-8"))\n\ndef plan(profile: dict[str, Any]) -> list[dict[str, Any]]:\n    return list(profile.get("actions", []))\n\nif __name__ == "__main__":\n    parser = argparse.ArgumentParser()\n    parser.add_argument("--profile", default="profile.json")\n    args = parser.parse_args()\n    print(json.dumps(plan(load_profile(args.profile)), ensure_ascii=True, sort_keys=True))\n'
    else:
        pkg = app_id.replace(".", "/")
        files.update({"app/build.gradle.kts": f"plugins {{\n    id(\"com.android.application\") version \"8.7.3\"\n    kotlin(\"android\") version \"2.0.21\"\n}}\n\nandroid {{\n    namespace = \"{app_id}\"\n    compileSdk = 35\n    defaultConfig {{ applicationId = \"{app_id}\"; minSdk = 23; targetSdk = 35 }}\n}}\n", "app/src/main/AndroidManifest.xml": f'<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application android:label="{_xml(name)}"><activity android:name=".MainActivity" android:exported="true"><intent-filter><action android:name="android.intent.action.MAIN"/><category android:name="android.intent.category.LAUNCHER"/></intent-filter></activity></application></manifest>\n', f"app/src/main/java/{pkg}/MainActivity.kt": f"package {app_id}\n\nimport android.app.Activity\nimport android.os.Bundle\n\nclass MainActivity : Activity() {{\n    override fun onCreate(savedInstanceState: Bundle?) {{\n        super.onCreate(savedInstanceState)\n    }}\n}}\n", "build.gradle.kts": "plugins { }\n", "settings.gradle.kts": 'pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }\ndependencyResolutionManagement { repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS); repositories { google(); mavenCentral() } }\nrootProject.name = "GeneratedApp"\ninclude(":app")\n'})
    files = dict(sorted(files.items()))
    for text in files.values():
        if guard.find_secrets(text): _fail("secret_detected")
    manifest = {"schema_version": SCHEMA_VERSION, "generator_version": GENERATOR_VERSION, "template": template, "app_id": app_id, "app_version": version, "profile": {"profile_id": profile["profile_id"], "version": profile["version"]}, "files": [{"path": p, "size": len(v.encode("utf-8")), "sha256": _sha(v.encode("utf-8"))} for p,v in sorted(files.items())], "policy": copy.deepcopy(ARTIFACT_POLICY)}
    return {"template": template, "app_id": app_id, "files": files, "manifest": manifest, "manifest_sha256": _sha(canonical_json(manifest))}

def _xml(s: str) -> str:
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "&apos;")

def _validate_profile(p: Any) -> None:
    # Reuse the catalog's complete schema and semantic validator. Adding to a
    # fresh catalog also ensures the untrusted catalog's returned object is not
    # trusted merely because require_verified returned it.
    try:
        catalog = ProfileCatalog()
        catalog.add(p)
    except DeviceControlError as exc:
        if exc.reason == "unsafe_action":
            _fail("unsafe_action")
        if exc.reason == "missing_evidence":
            _fail("missing_evidence")
        _fail("invalid_profile")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        _fail("invalid_profile")
    if p["status"] != "verified":
        _fail("profile_not_verified")
    if _has_secrets(p):
        _fail("secret_detected")
    try:
        canonical_json(p)
    except CodegenError:
        _fail("invalid_profile")

def _validate_project(project: Any) -> None:
    if not isinstance(project,dict) or set(project)!=set(PROJECT_FIELDS) or not isinstance(project.get("files"),dict) or not isinstance(project.get("manifest"),dict): _fail("invalid_project")
    template=project.get("template"); app=project.get("app_id"); m=project["manifest"]
    if not isinstance(template,str) or template not in TEMPLATES or not _safe_id(app) or set(m)!=set(MANIFEST_FIELDS) or m.get("template")!=template or m.get("app_id")!=app: _fail("invalid_project")
    _validate_manifest(m)
    paths=list(project["files"])
    if any(not isinstance(p,str) or not isinstance(t,str) or "\r" in t for p,t in project["files"].items()): _fail("invalid_project")
    norm=[]
    for path in paths:
        parts=path.split("/")
        if not path or "\\" in path or ":" in path or any(x in ("", ".", "..") for x in parts) or any(ord(c)<32 or ord(c)==127 for c in path) or any(x.endswith(("."," ")) or x.split(".")[0].lower() in _WINDOWS for x in parts) or path.lower()==MANIFEST_NAME.lower(): _fail("unsafe_path")
        folded=path.casefold()
        if folded in norm or any(folded.startswith(x+"/") or x.startswith(folded+"/") for x in norm): _fail("unsafe_path")
        norm.append(folded)
    for path in paths:
        if path.lower().endswith(FORBIDDEN_SUFFIXES) or guard.is_protected(path): _fail("forbidden_artifact")
    entries=[]
    try:
        for p,t in sorted(project["files"].items()):
            data=t.encode("utf-8", errors="strict"); entries.append({"path":p,"size":len(data),"sha256":_sha(data)})
    except (UnicodeError, TypeError, ValueError):
        _fail("invalid_project")
    _validate_file_entries(m["files"])
    if not isinstance(project["manifest_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", project["manifest_sha256"]): _fail("integrity_mismatch")
    if m.get("files")!=entries or project.get("manifest_sha256")!=_sha(canonical_json(m)): _fail("integrity_mismatch")
    expected=tuple(p.replace("{package}",app.replace(".","/")) for p in TEMPLATE_FILES[template])
    if set(paths)!=set(expected): _fail("invalid_project")
    if any(_text_has_secrets(t) for t in project["files"].values()) or _has_secrets(m) or _has_secrets(paths): _fail("secret_detected")

def _validate_manifest(manifest: Any) -> None:
    if not isinstance(manifest, dict) or set(manifest) != set(MANIFEST_FIELDS):
        _fail("invalid_project")
    profile = manifest.get("profile")
    policy = manifest.get("policy")
    if (manifest.get("schema_version") != SCHEMA_VERSION
            or manifest.get("generator_version") != GENERATOR_VERSION
            or manifest.get("template") not in TEMPLATES
            or not _safe_id(manifest.get("app_id"))
            or not isinstance(manifest.get("app_version"), str)
            or not _SEMVER.fullmatch(manifest["app_version"])
            or not isinstance(profile, dict) or set(profile) != {"profile_id", "version"}
            or not isinstance(profile.get("profile_id"), str)
            or not isinstance(profile.get("version"), str)
            or not _PROFILE_ID.fullmatch(profile.get("profile_id", ""))
            or not _SEMVER.fullmatch(profile.get("version", ""))
            or not isinstance(policy, dict) or set(policy) != set(ARTIFACT_POLICY)
            or any(policy[key] is not value for key, value in ARTIFACT_POLICY.items())):
        _fail("invalid_project")


def _validate_file_entries(entries: Any) -> None:
    """Manifest records belong to the integrity stage, after path validation."""
    if not isinstance(entries, list):
        _fail("integrity_mismatch")
    paths: list[str] = []
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != set(FILE_FIELDS)
                or not isinstance(entry.get("path"), str)
                or type(entry.get("size")) is not int or entry["size"] < 0
                or not isinstance(entry.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])):
            _fail("integrity_mismatch")
        paths.append(entry["path"])
    if paths != sorted(paths) or len(paths) != len(set(paths)):
        _fail("integrity_mismatch")

def _is_link(path: Path) -> bool:
    # Junctions on Windows redirect traversal just like symbolic links.
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def _destination(destination: Any, must_exist: bool = False) -> Path:
    try:
        dest = Path(destination)
        if "\0" in str(dest):
            _fail("invalid_destination")
        for path in (dest, *dest.parents):
            if _is_link(path):
                _fail("invalid_destination")
            try:
                mode = path.stat().st_mode
            except FileNotFoundError:
                if path == dest and must_exist:
                    _fail("invalid_destination")
                continue
            if not stat.S_ISDIR(mode):
                _fail("invalid_destination")
        return dest
    except (OSError, ValueError, TypeError, RuntimeError):
        _fail("invalid_destination")


def export_project(project: Any, destination: Any) -> dict[str, Any]:
    _validate_project(project)
    dest = _destination(destination)
    try:
        if dest.exists() and any(dest.iterdir()):
            _fail("destination_not_empty")
        dest.mkdir(parents=True, exist_ok=True)
        _destination(dest, must_exist=True)
        payloads = {path: text.encode("utf-8") for path, text in project["files"].items()}
        payloads[MANIFEST_NAME] = canonical_json(project["manifest"])
        for path, data in sorted(payloads.items()):
            target = dest.joinpath(*path.split("/"))
            _destination(target.parent)
            target.parent.mkdir(parents=True, exist_ok=True)
            _destination(target.parent, must_exist=True)
            # Exclusive creation refuses preexisting files, including dangling links.
            with target.open("xb") as stream:
                stream.write(data)
        return {"destination": str(dest.resolve()), "manifest_path": str((dest / MANIFEST_NAME).resolve()),
                "manifest_sha256": project["manifest_sha256"], "files": sorted(project["files"]),
                "installed": False}
    except FileExistsError:
        _fail("destination_not_empty")
    except (OSError, ValueError, TypeError, RuntimeError):
        _fail("invalid_destination")

def verify_export(destination: Any, expected_sha256: str) -> str:
    dest = _destination(destination, must_exist=True)
    try:
        mp=dest/MANIFEST_NAME
        if _is_link(mp) or not stat.S_ISREG(mp.lstat().st_mode): _fail("integrity_mismatch")
        raw=mp.read_bytes()
        manifest=json.loads(raw.decode("ascii"), object_pairs_hook=_unique_pairs,
                            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
        actual=_sha(raw)
        if actual!=expected_sha256 or raw != canonical_json(manifest): _fail("integrity_mismatch")
        try:
            _validate_manifest(manifest)
            _validate_file_entries(manifest["files"])
        except CodegenError:
            _fail("integrity_mismatch")
        if guard.find_secrets(raw.decode("ascii")): _fail("integrity_mismatch")
        expected={e["path"]:e for e in manifest["files"]}
        found = {}
        directories = [dest]
        while directories:
            for path in directories.pop().iterdir():
                if _is_link(path): _fail("integrity_mismatch")
                mode = path.lstat().st_mode
                if stat.S_ISDIR(mode):
                    directories.append(path)
                elif stat.S_ISREG(mode):
                    if path != mp:
                        found[path.relative_to(dest).as_posix()] = path
                else:
                    _fail("integrity_mismatch")
        if set(found)!=set(expected): _fail("integrity_mismatch")
        for name,path in found.items():
            data=path.read_bytes(); e=expected[name]
            if len(data)!=e["size"] or _sha(data)!=e["sha256"]: _fail("integrity_mismatch")
        exported = {name: path.read_bytes().decode("utf-8", errors="strict") for name, path in found.items()}
        try:
            _validate_project({"template": manifest["template"], "app_id": manifest["app_id"],
                               "files": exported, "manifest": manifest, "manifest_sha256": actual})
        except (CodegenError, UnicodeError, TypeError, ValueError):
            _fail("integrity_mismatch")
        return actual
    except CodegenError: raise
    except Exception: _fail("integrity_mismatch")

def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result

def detect_toolchain(which: Any=shutil.which, environ: Any=None) -> dict[str, Any]:
    env=os.environ if environ is None else environ; components={}
    for name in COMPONENTS[:3]:
        try: path=which(name)
        except OSError: path=None
        if not isinstance(path,str) or not os.path.isabs(path): path=None
        components[name]={"available":path is not None,"path":path}
    sdk=None
    for var in SDK_VARIABLES:
        value=env.get(var)
        if isinstance(value,str) and os.path.isabs(value):
            base=Path(value)
            try:
                if base.is_dir() and all((base/d).is_dir() and any(x.is_dir() for x in (base/d).iterdir()) for d in SDK_DIRECTORIES): sdk=value; break
            except (OSError, ValueError):
                continue
    components["android_sdk"]={"available":sdk is not None,"path":sdk}
    missing=[x for x in COMPONENTS if not components[x]["available"]]
    return {"components":components,"complete":not missing,"missing":missing}

def _toolchain_valid(tc: Any) -> bool:
    if not isinstance(tc,dict) or set(tc)!=set(TOOLCHAIN_FIELDS) or not isinstance(tc["components"],dict) or set(tc["components"])!=set(COMPONENTS): return False
    missing=[]
    for name in COMPONENTS:
        c=tc["components"][name]
        if not isinstance(c,dict) or set(c)!=set(COMPONENT_FIELDS) or type(c["available"]) is not bool: return False
        p=c["path"]
        if c["available"] and (not isinstance(p,str) or not os.path.isabs(p)): return False
        if not c["available"] and p is not None: return False
        if not c["available"]: missing.append(name)
    return tc["missing"]==missing and type(tc["complete"]) is bool and tc["complete"] == (not missing)

def plan_build(project: Any, toolchain: Any, platform: Any, authorized_pcs: Any=()) -> dict[str, Any]:
    _validate_project(project)
    if not _toolchain_valid(toolchain): _fail("invalid_toolchain")
    if platform not in PLATFORMS: _fail("invalid_platform")
    if not isinstance(authorized_pcs,(list,tuple)): _fail("invalid_pc")
    pcs=[]
    for pc in authorized_pcs:
        if not isinstance(pc,dict) or set(pc)!=set(PC_FIELDS) or not isinstance(pc["node_id"],str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}",pc["node_id"]) or not isinstance(pc["platform"],str) or not isinstance(pc["ownership"],str) or type(pc["authorized"]) is not bool or not isinstance(pc["components"],list) or any(not isinstance(x,str) or x not in COMPONENTS for x in pc["components"]): _fail("invalid_pc")
        pcs.append(pc)
    req=REQUIRED_COMPONENTS[project["template"]]; missing=[x for x in req if not toolchain["components"][x]["available"]]
    delegate=None; reasons=[]
    if not req: mode="no_build_required"
    elif not missing: mode="local"
    else:
        eligible=[p for p in pcs if p["authorized"] and p["ownership"] in PC_OWNERSHIP and p["platform"] in PC_PLATFORMS and set(req)<=set(p["components"])]
        if eligible:
            selected=min(eligible,key=lambda x:x["node_id"]); mode="delegate_pc"; delegate={"node_id":selected["node_id"],"platform":selected["platform"]}; reasons=["toolchain_incomplete"]
        else: mode="blocked"; reasons=list(BLOCK_REASONS)
    return {"mode":mode,"manifest_sha256":project["manifest_sha256"],"platform":platform,"missing":missing,"reasons":reasons,"delegate":delegate,"steps":BUILD_STEPS[mode],"executes":False,"requires_confirmation":True,"install":copy.deepcopy(INSTALL_POLICY)}

def evaluate_install(artifact_sha256: Any, confirmation: Any=None) -> dict[str, Any]:
    reasons=[]
    if not isinstance(artifact_sha256,str) or not re.fullmatch(r"[0-9a-f]{64}",artifact_sha256): reasons=["invalid_artifact"]
    elif not isinstance(confirmation,dict) or set(confirmation)!=set(CONFIRMATION_FIELDS) or confirmation.get("confirmed") is not True or not isinstance(confirmation.get("confirmed_by"),str) or not confirmation["confirmed_by"].strip(): reasons=["missing_confirmation"]
    else:
        if confirmation.get("artifact_sha256")!=artifact_sha256: reasons.append("artifact_mismatch")
        if confirmation.get("method")!=NATIVE_METHOD: reasons.append("non_native_confirmation")
    return {"decision":"eligible_native_prompt" if not reasons else "blocked","reasons":reasons,"executes":False,"automatic":False,"requires_native_confirmation":True}

def tool_manifest() -> dict[str, Any]:
    return {"schema_version":"0.1.0","id":TOOL_ID,"version":"0.1.0","description":"Genera proyectos declarativos reproducibles sin compilar ni instalar.","spdx_license":"MIT","platforms":["android","linux","windows"],"dependencies":[],"inputs":[],"outputs":[{"name":"project","type":"artifact","required":True,"description":"Proyecto."}],"network_requirements":{"mode":"none","hosts":[]},"hardware_requirements":{"min_ram_mb":64,"min_disk_mb":1,"gpu":"none","devices":[]},"effects":["filesystem_write"],"permissions":[{"scope":"filesystem.write","target":"workspace:codegen"}],"resource_limits":{"timeout_seconds":60,"max_memory_mb":256,"max_output_bytes":1048576,"max_processes":1},"risk_level":"low","cancellation":{"mode":"cooperative","grace_seconds":5},"verification":{"method":"contract_test","reference":"tests/test_app_codegen.py"},"allows_arbitrary_shell":False}

def register_tool(registry: Any) -> dict[str, Any]:
    return registry.register(tool_manifest())

