"""Registro local de propuestas y aprobaciones humanas para movimiento visual.

La terminal interactiva y la ausencia de variables de agente son condiciones necesarias,
no autenticación robusta. El registro local requiere una copia independiente fuera del
checkout. Los hooks y el sandbox protegen ese respaldo de los agentes conocidos;
un proceso malicioso con los permisos completos de la misma cuenta puede alterar
ambas copias o el propio programa. No se afirma aislamiento frente a esa cuenta.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

from hefesto import gitops, guard, roadmap, util, visual
from hefesto.util import EXIT_BLOCKED, EXIT_INPUT, HefestoError

EFFECTS = ("animation", "video", "motion-graphic", "3d")
KINDS = visual.PASS_KINDS
SERVER_SOURCE_SUFFIXES = {".ts", ".mts", ".cts", ".py", ".go", ".rs", ".java", ".kt", ".rb", ".php",
                          ".sh", ".sql", ".c", ".h", ".cpp", ".cs", ".swift"}
SCOPE_KEYS = ("project", "page", "kind", "effect", "proposal", "sha256")
PROPOSAL_KEYS = ("id", "project", "page", "kind", "effect", "description", "sha256", "at")
APPROVAL_KEYS = ("id", "proposal", "project", "page", "kind", "effect", "sha256", "approved_at",
                 "channel", "revoked_at", "used_for")
FINDING_KEYS = ("path", "effect", "evidence", "fingerprint")
GATE_STAGES = ("design-pass", "delegation", "checkpoint", "finish", "deploy")
AGENT_ENV = ("HEFESTO_ROLE", "CLAUDECODE", "GEMINI_CLI")
MOTION_SKILLS = ("hefesto-skill-motion-system", "game-feel")
STATIC_RULE = ("Mantén el diseño estático; conserva el movimiento existente y no añadas animación, vídeo, "
               "motion graphics ni 3D sin aprobación humana específica.")

_confirmed: ContextVar[dict[str, Any] | None] = ContextVar('confirmed_motion', default=None)


@contextmanager
def _gateway_confirmation(actor: int, reason: str, fingerprint: str, proposal: dict[str, Any]):
    """Process-local authority, never propagated to a delegated agent or CLI."""
    if any(key in os.environ for key in AGENT_ENV) or not actor or not reason or not fingerprint:
        raise HefestoError('Aprobación reservada al gateway del propietario.', EXIT_BLOCKED)
    token = _confirmed.set({'actor': actor, 'reason': reason, 'fingerprint': fingerprint,
                            'proposal': dict(proposal)})
    try:
        yield
    finally:
        _confirmed.reset(token)


def approvals_path(project: Path) -> Path:
    return Path(project) / ".hefesto" / "approvals.json"


def proposals_dir(project: Path) -> Path:
    return Path(project) / ".hefesto" / "proposals"


def project_id(project: Path) -> str:
    return gitops.project_key(Path(project))


def proposal_hash(proposal: dict[str, Any]) -> str:
    payload = {key: proposal[key] for key in ("project", "page", "kind", "effect", "description")}
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _safe_page(project: Path, page: str) -> str:
    if not isinstance(page, str) or not page or "\\" in page or "\x00" in page:
        raise HefestoError("page debe ser una ruta POSIX relativa dentro del proyecto.", EXIT_INPUT)
    rel = PurePosixPath(page)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise HefestoError("page debe ser una ruta POSIX relativa dentro del proyecto.", EXIT_INPUT)
    root = Path(project).resolve()
    target = (root / Path(*rel.parts)).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise HefestoError("page queda fuera del proyecto.", EXIT_INPUT) from exc
    return rel.as_posix()


def propose(project: Path, page: str, kind: str, effect: str, description: str) -> dict[str, Any]:
    page = _safe_page(Path(project), page)
    if kind not in KINDS or effect not in EFFECTS:
        raise HefestoError("kind o effect no válido.", EXIT_INPUT)
    proposal: dict[str, Any] = {"id": "PROP-" + uuid.uuid4().hex[:12].upper(), "project": project_id(project),
                                "page": page, "kind": kind, "effect": effect,
                                "description": guard.redact(str(description)),
                                "sha256": "", "at": util.now_iso()}
    proposal["sha256"] = proposal_hash(proposal)
    util.atomic_write_json(proposals_dir(project) / f"{proposal['id']}.json", proposal)
    return proposal


def load_proposal(project: Path, proposal_id: str) -> dict[str, Any] | None:
    if not re.fullmatch(r"PROP-[A-F0-9]{12}", str(proposal_id)):
        return None
    try:
        data = util.read_json(proposals_dir(project) / f"{proposal_id}.json")
        if not isinstance(data, dict) or not set(PROPOSAL_KEYS) <= data.keys():
            return None
        return data
    except (OSError, ValueError, TypeError):
        return None


def human_channel() -> bool:
    return util.is_tty() and not any(key in os.environ for key in AGENT_ENV)


def _authority_path(project: Path) -> Path:
    """Respaldo independiente: nunca material de autoridad dentro del worktree.

    HEFESTO_HOME es configuración del lanzador fiable, no una credencial. Un
    proceso que controle el lanzador y toda la cuenta queda fuera de la barrera.
    """
    path = (util.hefesto_home() / "visual-approvals" / (project_id(project) + ".json")).resolve()
    roots = [Path(project).resolve()]
    worktrees = gitops.git(project, "worktree", "list", "--porcelain").stdout
    roots.extend(Path(line[9:]).resolve() for line in worktrees.splitlines() if line.startswith("worktree "))
    if any(path.is_relative_to(root) for root in roots):
        raise HefestoError("El respaldo de aprobaciones debe estar fuera de los worktrees.", EXIT_BLOCKED)
    return path


def records(project: Path) -> list[dict[str, Any]]:
    try:
        data = util.read_json(approvals_path(project), {"approvals": []})
        independent = util.read_json(_authority_path(project))
        if not isinstance(independent, dict) or data != independent:
            return []
        values = data.get("approvals") if isinstance(data, dict) else None
        if not isinstance(values, list) or any(not isinstance(x, dict) or not set(APPROVAL_KEYS) <= x.keys()
                                               for x in values):
            return []
        return values
    except (HefestoError, OSError, ValueError, TypeError, AttributeError):
        return []


def _save(project: Path, values: list[dict[str, Any]]) -> None:
    data = {"version": 2, "approvals": values}
    # Actualizar primero la autoridad: cualquier fallo intermedio invalida la copia
    # local anterior, incluidas restauraciones de permisos revocados/consumidos.
    try:
        util.atomic_write_json(_authority_path(project), data)
        util.atomic_write_json(approvals_path(project), data)
    except OSError as exc:
        raise HefestoError("No se pudo guardar el respaldo independiente de aprobaciones.", EXIT_BLOCKED) from exc


def approve(project: Path, proposal_id: str) -> dict[str, Any] | None:
    confirmed = _confirmed.get()
    if any(key in os.environ for key in AGENT_ENV) or (not confirmed and not human_channel()):
        raise HefestoError("La aprobación exige una terminal humana fiable; los agentes no pueden aprobar.", EXIT_BLOCKED)
    proposal = load_proposal(project, proposal_id)
    if proposal is None:
        raise HefestoError(f"Propuesta desconocida: {proposal_id}.", EXIT_INPUT)
    if proposal.get("project") != project_id(project) or proposal.get("sha256") != proposal_hash(proposal):
        raise HefestoError("La propuesta fue alterada o pertenece a otro proyecto; aprobación bloqueada.", EXIT_BLOCKED)
    if confirmed and proposal != confirmed['proposal']:
        raise HefestoError('La propuesta ya no coincide con el hallazgo confirmado.', EXIT_BLOCKED)
    print("Ámbito exacto de aprobación:")
    for key in ("project", "page", "kind", "effect", "id", "sha256", "description"):
        print(f"  {key}: {proposal[key]}")
    if not confirmed and not util.confirm("¿Apruebas esta propuesta?", default=False):
        return None
    result = {"id": "APR-" + uuid.uuid4().hex[:12].upper(), "proposal": proposal["id"],
              **{key: proposal[key] for key in ("project", "page", "kind", "effect", "sha256")},
              "approved_at": util.now_iso(), "channel": "tty", "revoked_at": None, "used_for": []}
    if confirmed:
        result.update(channel='telegram-confirmed', actor=confirmed['actor'], reason=confirmed['reason'],
                      used_for=[confirmed['fingerprint']])
    _save(project, records(project) + [result])
    return result


def active(project: Path) -> list[dict[str, Any]]:
    key = project_id(project)
    found = []
    for record in records(project):
        proposal = load_proposal(project, record.get("proposal", ""))
        if (record.get("project") == key and record.get("revoked_at") is None
                and (record.get("channel") == "tty" or
                     record.get("channel") == "telegram-confirmed" and record.get("actor")
                     and record.get("reason") and record.get("used_for"))
                and isinstance(record.get("used_for"), list)
                and all(isinstance(f, str) for f in record["used_for"]) and proposal
                and proposal.get("sha256") == record.get("sha256") == proposal_hash(proposal)
                and all(record.get(k) == proposal.get(k) for k in ("project", "page", "kind", "effect"))):
            found.append(record)
    return found


def find(project: Path, page: str, kind: str, effect: str, fingerprint: str | None = None) -> dict[str, Any] | None:
    for record in active(project):
        if (record["page"], record["kind"], record["effect"]) != (page, kind, effect):
            continue
        used = record["used_for"]
        if not used or fingerprint is not None and fingerprint in used:
            return record
    return None


def revoke(project: Path, approval_id: str) -> bool:
    values = records(project)
    for record in values:
        if record.get("id") == approval_id and record.get("revoked_at") is None:
            record["revoked_at"] = util.now_iso()
            _save(project, values)
            return True
    return False


def consume(project: Path, approval_id: str, fingerprints: list[str]) -> None:
    values = records(project)
    record = next((r for r in values if r.get("id") == approval_id), None)
    if record is None or record.get("revoked_at") is not None or record not in active(project):
        raise HefestoError("Aprobación revocada o inválida.", EXIT_BLOCKED)
    used = record["used_for"]
    if used and not set(fingerprints) <= set(used):
        raise HefestoError("La aprobación ya se usó para otro cambio.", EXIT_BLOCKED)
    record["used_for"] = list(dict.fromkeys(used + fingerprints))
    _save(project, values)


def _diff_path(value: str) -> str:
    if value.startswith('"'):
        # Git entrecomilla UTF-8 con octales, además de los escapes habituales de JSON.
        value = re.sub(r"(?:\\[0-7]{3})+", lambda m: json.dumps(bytes(
            int(octal, 8) for octal in re.findall(r"\\([0-7]{3})", m.group())).decode("utf-8"))[1:-1], value)
        value = json.loads(value)
    return value.removeprefix("b/")


_MEDIA = {".mp4": "video", ".webm": "video", ".mov": "video", ".avi": "video",
          ".glb": "3d", ".gltf": "3d", ".gif": "motion-graphic", ".webp": "motion-graphic",
          ".lottie": "motion-graphic", ".riv": "motion-graphic"}
_DOCUMENTS = {".md", ".rst", ".py", ".pyc"}
_STATIC_FONTS = {".ttf", ".otf", ".woff", ".woff2"}
_SLASH_COMMENT_SUFFIXES = {".dart", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".scss", ".less",
                          ".java", ".kt", ".swift"}
_DEPENDENCY_CACHES = {"node_modules", ".dart_tool", ".gradle", "Pods", ".venv", "venv",
                      "__pycache__", ".pub-cache", "intermediates", ".transforms", ".cxx", "kotlin",
                      "tmp", ".cache", ".angular", ".turbo", ".parcel-cache",
                      # Cachés internas de `flutter test` (kernels .dill), detectadas en un proyecto piloto.
                      "test_cache", "unit_test_assets", "wrapper"}
_MAX_UNTRACKED_TEXT = 5 * 1024 * 1024


_DART_ANIMATION_PRIMITIVES = (
    re.compile(r"\bAnimationController\b"),
    re.compile(r"\.animate\s*\("),
    re.compile(r"\b(?:animation|transition)\s*:"),
)

# Patterns de animation que no son primitivas Dart. Una línea Dart que los
# combine con una primitiva preexistente no puede consumir la retirada.
_NON_DART_ANIMATION_RE = re.compile(
    r"@(?:-webkit-)?keyframes\b|\brequestAnimationFrame\b|\bframer-motion\b|"
    r"\b(?:gsap|TweenMax|TweenLite|TimelineMax|TimelineLite|anime)\b|"
    r"['\"](?:motion(?:/[^'\"]*)?|@motionone/[^'\"]+)['\"]",
    re.I,
)


def _consume_preexisting_dart_animation(normalized: str, removed: Counter[str]) -> bool:
    """Consume one removed Dart line per animation primitive, only when all match."""
    if _NON_DART_ANIMATION_RE.search(normalized):
        return False
    present = [pattern for pattern in _DART_ANIMATION_PRIMITIVES if pattern.search(normalized)]
    if not present:
        return False

    available = removed.copy()
    matched: list[str] = []
    for pattern in present:
        for candidate, count in available.items():
            if count <= 0 or not pattern.search(candidate):
                continue
            if (pattern is _DART_ANIMATION_PRIMITIVES[0]
                    and re.search(r"\brepeat\b", normalized)
                    and not re.search(r"\brepeat\b", candidate)):
                continue
            available[candidate] -= 1
            matched.append(candidate)
            break
        else:
            return False

    for candidate in matched:
        removed[candidate] -= 1
    return True


def detect_motion(diff_text: str) -> list[dict[str, Any]]:
    """Detecta adiciones; una retirada equivalente solo compensa una adición del mismo fichero."""
    files: dict[str, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            match = re.search(r' ("b/(?:[^"\\]|\\.)*"|b/.*)$', line)
            path = _diff_path(match.group(1)) if match else ""
            current = {"path": path, "added": [], "removed": [], "body": [],
                       "new": False, "binary": False, "deleted": False, "blob": "", "hunk": False}
            files[str(len(files))] = current
        elif current is not None:
            if line.startswith("@@ "):
                current["hunk"] = True
            elif line.startswith("+++ ") and not current["hunk"]:
                path = line[4:].split("\t", 1)[0]
                current["path"] = _diff_path(path)
            elif line.startswith("new file mode "):
                current["new"] = True
            elif line.startswith("deleted file mode "):
                current["deleted"] = True
            elif line.startswith("index "):
                current["blob"] = line.split("..", 1)[-1].split()[0]
            elif line.startswith("Binary files ") or line == "GIT binary patch":
                current["binary"] = True
            elif line.startswith("+") and current["hunk"]:
                current["added"].append(line[1:])
                current["body"].append((True, line[1:]))
            elif line.startswith("-") and current["hunk"]:
                current["removed"].append(line[1:])
            elif line.startswith(" ") and current["hunk"]:
                current["body"].append((False, line[1:]))

    patterns = {
        "animation": r"@(?:-webkit-)?keyframes\b|\b(?:-webkit-)?(?:animation|transition)(?:-[\w-]+)?['\"]?\s*:[^;}]+|"
                     r"\brequestAnimationFrame\b|\.animate\s*\(|\bframer-motion\b|\bAnimationController\b|"
                     r"\b(?:gsap|TweenMax|TweenLite|TimelineMax|TimelineLite|anime)\b|"
                     r"['\"](?:motion(?:/[^'\"]*)?|@motionone/[^'\"]+)['\"]",
        "video": r"<video\b|\.(?:mp4|webm|mov|avi)\b",
        "motion-graphic": r"\blottie[\w-]*\b|<animate(?:Transform|Motion)?\b|\brive\b|['\"]layers['\"]\s*:",
        "3d": r"['\"]three(?:/[^'\"]*)?['\"]|\bthree\.js\b|(?-i:\bTHREE\b)|"
              r"\bgetContext\s*\(\s*['\"]webgl2?['\"]|\.(?:glb|gltf)\b|\bpreserve-3d\b|"
              r"['\"]asset['\"]\s*:\s*\{\s*['\"]version['\"]",
    }
    findings: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in files.values():
        path = entry["path"]
        suffix = PurePosixPath(path).suffix.lower()
        if suffix in _DOCUMENTS or suffix in _STATIC_FONTS or entry["deleted"]:
            continue
        removed = Counter(" ".join(line.split()) for line in entry["removed"])
        body = entry["body"]
        media = suffix in _MEDIA and (entry["new"] or entry["added"] or entry["binary"])
        if media or entry["binary"]:
            body = [(True, f"changed media {path} {entry['blob']}")]
        text = "\n".join(line for _added, line in body)
        # Las declaraciones CSS terminan en ; o en una llave; en Dart, un
        # argumento con nombre termina en coma, paréntesis o fin de línea.
        declaration_end = r"[^;{},)\n]+" if suffix == ".dart" else r"[^;{}]+"
        declaration = (r"\b(?:-webkit-)?(?:animation|transition)(?:-[\w-]+)?['\"]?\s*:\s*("
                       + declaration_end + ")")
        # Enmascarar solo declaraciones enteramente estáticas, no el resto de una
        # lista como `none, spin 1s`. Se conservan offsets para las líneas añadidas.
        candidate = re.sub(
            declaration,
            lambda m: " " * len(m.group()) if all(
                part.strip().lower() in {"none", "initial", "unset", "revert", "inherit", "revert-layer"}
                for part in m.group(1).split(",")) else m.group(), text, flags=re.I)
        file_patterns = dict(patterns)
        if suffix == ".dart":
            file_patterns["animation"] = file_patterns["animation"].replace(
                r"['\"]?\s*:[^;}]+", r"['\"]?\s*:[^;{},)\n]+")
        else:
            file_patterns["animation"] = file_patterns["animation"].replace(r"['\"]?\s*:[^;}]+",
                                                                              r"['\"]?\s*:[^;{}]+")
        spans = {effect: [m.span() for m in re.finditer(pattern, candidate, re.I)]
                 for effect, pattern in file_patterns.items()}
        # Un recurso Lottie/glTF ya presente puede añadir fotogramas o mallas sin
        # volver a añadir su cabecera. Evaluar también el contexto del recurso.
        resource_effect = ("motion-graphic" if suffix == ".json" and re.search(r'"layers"\s*:', text)
                           and re.search(r'"(?:fr|ip|op)"\s*:', text) else
                           "3d" if re.search(r'"asset"\s*:\s*\{\s*"version"\s*:', text) else None)
        offset = 0
        for added, line in body:
            start, end = offset, offset + len(line)
            offset = end + 1
            normalized = " ".join(line.split())
            if not added:
                continue
            if suffix in _SLASH_COMMENT_SUFFIXES and line.lstrip().startswith("//"):
                continue
            if removed[normalized]:
                removed[normalized] -= 1
                continue
            effects = [_MEDIA.get(suffix, "motion-graphic")] if media or entry["binary"] else [
                effect for effect, matches in spans.items() if any(a < end and b > start for a, b in matches)]
            if resource_effect and resource_effect not in effects:
                effects.append(resource_effect)
            if suffix == ".dart" and effects == ["animation"]:
                if _consume_preexisting_dart_animation(normalized, removed):
                    continue
            for effect in effects:
                fingerprint = hashlib.sha256(f"{path}\0{effect}\0{normalized}".encode("utf-8")).hexdigest()
                if fingerprint not in seen:
                    seen.add(fingerprint)
                    findings.append({"path": path, "effect": effect, "evidence": guard.redact(line.strip()),
                                     "fingerprint": fingerprint})
    return findings


def _extended_path(path: Path, *, force: bool = False) -> Path:
    """Usa rutas extendidas antes de consultar o resolver rutas largas en Windows."""
    absolute = os.path.abspath(path)
    if os.name == "nt" and (force or len(absolute) >= 260) and not absolute.startswith("\\\\?\\"):
        absolute = ("\\\\?\\UNC\\" + absolute[2:] if absolute.startswith("\\\\")
                    else "\\\\?\\" + absolute)
    return Path(absolute)


def snapshot_ignored(workdir: Path) -> frozenset[tuple[str, int, int]]:
    """Metadatos previos sin abrir contenido ni seguir enlaces no versionados."""
    paths = gitops.git(workdir, "ls-files", "--others", "--ignored", "--exclude-standard", "-z")
    entries = set()
    root = _extended_path(workdir, force=True)
    for path in filter(None, paths.stdout.split("\0")):
        if PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts or Path(path).is_absolute():
            raise HefestoError(guard.redact(f"Movimiento: ruta fuera del checkout: {path}"), EXIT_BLOCKED)
        target = _extended_path(root / path)
        try:
            if gitops._is_link(target) or gitops._has_link_ancestor(target, root):
                continue
            stat = os.stat(target)
        except FileNotFoundError:
            logging.getLogger(__name__).warning("Movimiento: fichero desaparecido omitido: %s", guard.redact(path))
            continue
        entries.add((path, stat.st_size, stat.st_mtime_ns))
    return frozenset(entries)


def motion_baseline_path(project: Path, task_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise ValueError("Identificador de tarea inválido para la baseline de movimiento")
    return project / ".hefesto" / "logs" / "motion-baseline" / f"{task_id}.json"


def save_motion_baseline(project: Path, workdir: Path, task_id: str) -> None:
    """Instantánea opcional al arrancar; un fallo nunca conserva una baseline anterior."""
    try:
        path = motion_baseline_path(project, task_id)
        path.unlink(missing_ok=True)
        entries = snapshot_ignored(workdir)
        util.atomic_write_json(path, sorted(entries))
    except (HefestoError, OSError, ValueError, TypeError):
        logging.getLogger(__name__).warning("Movimiento: baseline no disponible para %s", task_id)


def load_motion_baseline(project: Path, task_id: str) -> frozenset[tuple[str, int, int]] | None:
    """El fichero de logs no es fiable: cualquier entrada inválida descarta todo."""
    try:
        entries = util.read_json(motion_baseline_path(project, task_id))
        if not isinstance(entries, list):
            return None
        result = set()
        for entry in entries:
            if not isinstance(entry, list) or len(entry) != 3:
                return None
            path, size, mtime = entry
            if (not isinstance(path, str) or not path or "\\" in path or ":" in path or "\0" in path
                    or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts
                    or PurePosixPath(path).as_posix() != path
                    or type(size) is not int or size < 0 or type(mtime) is not int):
                return None
            result.add((path, size, mtime))
        return frozenset(result)
    except (OSError, ValueError, TypeError):
        return None


def motion_findings(project: Path, workdir: Path, base: str, stage: str, *,
                    preexisting: frozenset[tuple[str, int, int]] | None = None,
                    check_ignored: bool = True, skip_ignored: bool = False) -> list[dict[str, Any]]:
    if stage not in GATE_STAGES:
        raise HefestoError(f"Etapa de movimiento desconocida: {stage}.", EXIT_INPUT)
    path = "<git o registro>"
    try:
        if stage == "design-pass" and not workdir.exists():
            workdir = project
        if not base:
            raise ValueError("falta la base del diff")
        managed_links = gitops.managed_worktree_links(project, workdir)
        # Primero nombres: nunca abrir secretos ni seguir enlaces fuera del checkout.
        changed = gitops.git(workdir, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", base, "--")
        staged = gitops.git(workdir, "diff", "--no-ext-diff", "--no-renames", "--cached",
                            "--name-only", "-z", base, "--")
        # Solo se eximen cachés de dependencias/herramientas que git realmente ignora.
        # Tareas que no son de interfaz: las salidas ignoradas del build no son su trabajo (hasta deploy).
        others_args = (("ls-files", "--others", "-z") if check_ignored and not skip_ignored else
                       ("ls-files", "--others", "--exclude-standard", "-z"))
        others = gitops.git(workdir, *others_args)
        ignored_result = gitops.git(workdir, "ls-files", "--others", "--ignored", "--exclude-standard", "-z")
        ignored = set(filter(None, ignored_result.stdout.split("\0")))
        untracked = set(filter(None, others.stdout.split("\0")))
        tracked = set(filter(None, changed.stdout.split("\0"))) | set(filter(None, staged.stdout.split("\0")))
        untracked -= tracked
        paths = tracked | untracked
        findings = []
        skipped_links = []
        root = _extended_path(workdir, force=True)
        for path in sorted(paths):
            parts = PurePosixPath(path).parts
            if PurePosixPath(path).is_absolute() or ".." in parts or Path(path).is_absolute():
                raise ValueError(f"ruta fuera del checkout: {path}")
            if path in untracked and path in ignored and _DEPENDENCY_CACHES.intersection(parts[:-1]):
                continue
            if (PurePosixPath(path).suffix.lower() in _DOCUMENTS
                    or PurePosixPath(path).suffix.lower() in _STATIC_FONTS
                    or path.startswith(".hefesto/")
                    or guard.is_protected(path)
                    or any(part.startswith((".env", "id_")) for part in PurePosixPath(path).parts)):
                continue
            target = _extended_path(root / path)
            # Comprobar enlaces antes de resolver: un enlace no versionado puede
            # apuntar fuera del checkout, estar roto o formar un ciclo.
            linked = gitops._is_link(target) or gitops._has_link_ancestor(target, root)
            if path in untracked and (linked or any(
                    path == rel or path.startswith(rel + "/") for rel in managed_links)):
                skipped_links.append(path)
                continue
            resolved = target.resolve()
            if not resolved.is_relative_to(root.resolve()):
                raise ValueError(f"ruta fuera del checkout: {path}")
            if (linked
                    or guard.is_protected(resolved.relative_to(root.resolve()).as_posix())):
                raise ValueError(f"recurso enlazado o protegido: {path}")
            if path in untracked:
                try:
                    if stage in ("delegation", "checkpoint") and preexisting is not None and path in ignored:
                        stat = os.stat(target)
                        if (path, stat.st_size, stat.st_mtime_ns) in preexisting:
                            continue
                    raw = target.read_bytes()
                except FileNotFoundError:
                    logging.getLogger(__name__).warning(
                        "Movimiento: no versionado desaparecido omitido: %s", guard.redact(path))
                    try:
                        from hefesto import log
                        log.event(project, "motion", "Movimiento: no versionado desaparecido omitido")
                    except OSError:
                        pass
                    continue
                blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
                before, after = json.dumps("a/" + path), json.dumps("b/" + path)
                header = (f"diff --git {before} {after}\nnew file mode 100644\n"
                          f"index {'0' * 40}..{blob}\n+++ {after}\n")
                if target.suffix.lower() in _MEDIA or len(raw) > _MAX_UNTRACKED_TEXT or b"\0" in raw:
                    diff = header + f"Binary files /dev/null and b/{path} differ\n"
                else:
                    diff = header + "@@ -0,0 +1 @@\n" + "\n".join(
                        "+" + line for line in raw.decode("utf-8", errors="replace").splitlines())
            else:
                diff = gitops.git(workdir, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                                  "--no-color", "--full-index", "-U1000000", base, "--", path).stdout
            findings.extend(detect_motion(diff))
            if path not in untracked:
                staged_diff = gitops.git(workdir, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                                         "--no-color", "--full-index", "-U1000000", "--cached", base, "--", path).stdout
                findings.extend(detect_motion(staged_diff))
        if skipped_links:
            try:
                from hefesto import log
                log.event(project, "motion", f"Omitidos {len(skipped_links)} enlaces no versionados "
                          f"(omitido: {guard.redact(skipped_links[0])})")
            except OSError:
                pass
        findings = list({f["fingerprint"]: f for f in findings}.values())
        if skip_ignored:
            # Código de servidor fuera de una ruta de interfaz: mencionar `.mp4` o una transición no es movimiento.
            findings = [f for f in findings if not (
                PurePosixPath(f["path"]).suffix.lower() in SERVER_SOURCE_SUFFIXES
                and roadmap._file_kind(f["path"]) not in KINDS)]
        return findings
    except (HefestoError, OSError, ValueError, TypeError, KeyError) as exc:
        if isinstance(exc, HefestoError) and exc.code == EXIT_BLOCKED:
            raise
        raise HefestoError(guard.redact(f"No se puede verificar el movimiento en {path} "
                                       f"({type(exc).__name__}: {exc}); ") +
                           "revisa `hefesto approval` antes de continuar.", EXIT_BLOCKED) from exc


def _approved(project: Path, finding: dict[str, Any], kinds: set[str]) -> dict[str, Any] | None:
    """Solo app/web admiten aprobaciones: una tarea que no es de interfaz busca en esos tipos."""
    search = [k for k in kinds if k in KINDS] or list(KINDS)
    return next((match for approval_kind in search
                 if (match := find(project, finding["path"], approval_kind, finding["effect"],
                                   finding["fingerprint"])) is not None), None)


def _blocked(finding: dict[str, Any], kinds: set[str]) -> HefestoError:
    hint = ""
    if not set(kinds) & set(KINDS):
        hint = (f" La tarea es de tipo {', '.join(sorted(kinds))}; para poder aprobar el movimiento debe "
                "declararse 'kind: app' o 'kind: web'.")
    return HefestoError(f"Movimiento bloqueado en {finding['path']} ({finding['effect']}); "
                        f"requiere aprobación específica con `hefesto approval`.{hint}", EXIT_BLOCKED)


def motion_allowed(project: Path) -> bool:
    """Excepción explícita de movimiento, limitada a la configuración del proyecto.

    Solo lee este valor: validar aquí toda la configuración rompía el despliegue de un proyecto con
    `delivery.command` (que valida su propio cargador), y un valor que no sea exactamente `allow` nunca
    levanta la barrera.
    """
    from hefesto import config

    return config.load(project, validate_layers=False).get("visual", "motion") == "allow"


def gate(project: Path, workdir: Path, base: str, kind: str, stage: str, consume: bool = False, *,
         preexisting: frozenset[tuple[str, int, int]] | None = None,
         tasks: list[Any] | None = None, check_ignored: bool = True) -> list[dict[str, Any]]:
    if motion_allowed(project):
        return []
    findings = motion_findings(project, workdir, base, stage, preexisting=preexisting,
                               check_ignored=check_ignored,
                               skip_ignored=kind not in KINDS and stage != "deploy")
    covered: dict[str, list[str]] = {}
    for finding in findings:
        owner_kinds = set()
        if tasks is not None:
            path = finding["path"].replace("\\", "/")
            owner_kinds = {task.kind for task in tasks
                           if gitops._in_scope(path, [str(file).replace("\\", "/") for file in task.files])}
            if owner_kinds and kind not in owner_kinds:
                continue
        kinds = owner_kinds if owner_kinds else {kind}
        record = _approved(project, finding, kinds)
        if record is None:
            raise _blocked(finding, kinds)
        covered.setdefault(record["id"], []).append(finding["fingerprint"])
    if consume:
        for approval_id, fingerprints in covered.items():
            globals()["consume"](project, approval_id, fingerprints)
    return findings


def gate_tasks(project: Path, workdir: Path, base: str, tasks: list[Any], stage: str, consume: bool = False, *,
               preexisting: frozenset[tuple[str, int, int]] | None = None) -> list[dict[str, Any]]:
    """Comprueba cada hallazgo con el kind de la tarea que declara su ruta."""
    if motion_allowed(project):
        return []
    task_kinds = {task.kind for task in tasks} or {"code"}
    findings = motion_findings(project, workdir, base, stage, preexisting=preexisting,
                               skip_ignored=not task_kinds & set(KINDS) and stage != "deploy")
    covered: dict[str, list[str]] = {}
    for finding in findings:
        path = finding["path"].replace("\\", "/")
        applicable = {task.kind for task in tasks
                      if gitops._in_scope(path, [str(file).replace("\\", "/") for file in task.files])}
        kinds = applicable or task_kinds
        record = _approved(project, finding, kinds)
        if record is None:
            raise _blocked(finding, kinds)
        covered.setdefault(record["id"], []).append(finding["fingerprint"])
    if consume:
        for approval_id, fingerprints in covered.items():
            globals()["consume"](project, approval_id, fingerprints)
    return findings


def skill_allowed(project: Path, task: Any, skill_name: str) -> bool:
    if motion_allowed(project):
        return True
    return skill_name.casefold() not in MOTION_SKILLS or task is not None and any(
        record["page"] in task.files and record["kind"] == task.kind for record in active(project))
