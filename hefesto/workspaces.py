"""Registro local de proyectos y asociaciones de chats/temas, fuera del repositorio."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from hefesto import state, util
from hefesto.lock import Lock
from hefesto.util import EXIT_BLOCKED, EXIT_INPUT, HefestoError

CAPABILITIES = ("read", "write")
EDITORS = ("vscode", "studio")
_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    path: Path
    capabilities: tuple[str, ...] = CAPABILITIES
    paths: tuple[str, ...] = ()


def validate_paths(project: Project, paths) -> tuple[str, ...]:
    if not isinstance(paths, (list, tuple)) or any(not isinstance(p, str) or not p for p in paths):
        raise HefestoError('Rutas no válidas.', EXIT_INPUT)
    return tuple(dict.fromkeys(inside(project, p).relative_to(project.path.resolve()).as_posix() for p in paths))


def path_allowed(project: Project, path: str, paths: tuple[str, ...]) -> bool:
    target = inside(project, path)
    return not paths or any(target.is_relative_to(inside(project, p)) for p in paths)


def restrict(project: Project, paths) -> Project:
    limits = validate_paths(project, paths)
    if project.paths and limits:
        limits = tuple(p for p in (*project.paths, *limits)
                       if path_allowed(project, p, project.paths) and path_allowed(project, p, tuple(paths)))
        if not limits:
            raise HefestoError('No hay rutas compartidas autorizadas.', EXIT_BLOCKED)
    return Project(project.id, project.name, project.path, project.capabilities, limits or project.paths)


def users_path() -> Path:
    return util.hefesto_home() / 'telegram-users.json'


def list_users() -> list[dict]:
    try:
        rows = json.loads(users_path().read_text(encoding='utf-8'))
        if not isinstance(rows, list):
            raise ValueError
        for row in rows:
            if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= 0
                    or row.get('role') != 'colaborador' or not isinstance(row.get('name'), str)):
                raise ValueError
            _validate_id(row['project'])
            if not isinstance(row.get('paths'), list) or any(not isinstance(p, str) for p in row['paths']):
                raise ValueError
        return rows
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError):
        raise HefestoError('Registro de colaboradores ilegible.', EXIT_BLOCKED) from None


def add_user(user_id: int, project_id: str, paths=(), name: str = '', role: str = 'colaborador') -> None:
    util.require_tty('hefesto telegram users add')
    if type(user_id) is not int or user_id <= 0 or role != 'colaborador':
        raise HefestoError('ID o rol inválido.', EXIT_INPUT)
    project = resolve(project_id)
    limits = validate_paths(project, paths)
    with Lock(users_path().with_suffix('.lock')):
        rows = [r for r in list_users() if (r['id'], r['project']) != (user_id, project_id)]
        rows.append(dict(id=user_id, name=name, role=role, project=project_id, paths=list(limits)))
        util.atomic_write_json(users_path(), rows)
        util.append_jsonl(util.state_home() / 'telegram-audit.jsonl', {
            'at': util.now_iso(), 'command': 'users add', 'actor': 'tty', 'user': user_id,
            'role': role, 'project': project_id, 'paths': list(limits), 'result': 'ok'})


def remove_user(user_id: int, project_id: str | None = None) -> None:
    util.require_tty('hefesto telegram users remove')
    with Lock(users_path().with_suffix('.lock')):
        util.atomic_write_json(users_path(), [r for r in list_users() if not (
            r['id'] == user_id and (project_id is None or r['project'] == project_id))])
        util.append_jsonl(util.state_home() / 'telegram-audit.jsonl', {
            'at': util.now_iso(), 'command': 'users remove', 'actor': 'tty', 'user': user_id,
            'role': 'colaborador', 'project': project_id, 'result': 'ok'})


def registry_path() -> Path:
    return util.hefesto_home() / "projects.toml"


def bindings_path() -> Path:
    return util.state_home() / "telegram-bindings.json"


def _validate_id(project_id: str) -> None:
    if not isinstance(project_id, str) or _ID.fullmatch(project_id) is None:
        raise HefestoError("ID de proyecto inválido.", EXIT_INPUT)


def _directory(path: Path) -> Path:
    try:
        # Comprobar antes de resolve: también se rechazan ancestros enlazados.
        if any(part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction())
               for part in (path, *path.parents)):
            raise ValueError
        resolved = path.resolve(strict=True)
        if not resolved.is_dir():
            raise ValueError
        return resolved
    except (OSError, ValueError, RuntimeError):
        raise HefestoError("La ruta del proyecto debe ser un directorio existente sin enlaces.", EXIT_INPUT) from None


def list_projects() -> list[Project]:
    try:
        data = tomllib.loads(registry_path().read_text(encoding="utf-8"))
        rows = data.get("project", [])
        if not isinstance(rows, list):
            raise ValueError
        projects = []
        for row in rows:
            _validate_id(row["id"])
            caps = row["capabilities"]
            if (not isinstance(row["name"], str) or not isinstance(row["path"], str)
                    or not Path(row["path"]).is_absolute() or not isinstance(caps, list)
                    or any(cap not in CAPABILITIES for cap in caps)
                    or any(p.id == row["id"] for p in projects)):
                raise ValueError
            projects.append(Project(row["id"], row["name"], Path(row["path"]), tuple(caps)))
        return projects
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError):
        raise HefestoError("No se puede leer el registro de proyectos.", EXIT_INPUT) from None


def _save_projects(projects: list[Project], settings: dict[str, str] | None = None) -> None:
    def quote(value: str) -> str:
        # JSON comparte los escapes de cadenas básicas TOML; DEL requiere escape adicional.
        return json.dumps(value, ensure_ascii=False).replace(chr(127), "\\u007f")

    blocks = ["\n".join(("[[project]]", f"id = {quote(p.id)}", f"name = {quote(p.name)}",
                         f"path = {quote(str(p.path))}",
                         "capabilities = [" + ", ".join(quote(c) for c in p.capabilities) + "]"))
              for p in projects]
    settings = _settings() if settings is None else settings
    header = '\n'.join(f'{key} = {quote(value)}' for key, value in settings.items())
    util.atomic_write_text(registry_path(), header + "\n\n" + "\n\n".join(blocks) + "\n")


def add_project(project_id: str, path: Path | str, name: str | None = None,
                capabilities: tuple[str, ...] = CAPABILITIES) -> Project:
    util.require_tty("hefesto projects add")
    _validate_id(project_id)
    if any(cap not in CAPABILITIES for cap in capabilities) or (name is not None and not isinstance(name, str)):
        raise HefestoError("Nombre o capacidades inválidos.", EXIT_INPUT)
    project = Project(project_id, name if name is not None else project_id, _directory(Path(path)),
                      tuple(dict.fromkeys(capabilities)))
    with Lock(registry_path().with_suffix(".lock")):
        projects = list_projects()
        if any(p.id == project_id for p in projects):
            raise HefestoError("El ID de proyecto ya está registrado.", EXIT_INPUT)
        _save_projects([*projects, project])
    from hefesto import claude_trust
    claude_trust.try_trust(project.path, 'registro aprobado en terminal')
    return project


def remove_project(project_id: str) -> None:
    util.require_tty("hefesto projects remove")
    _validate_id(project_id)
    with Lock(registry_path().with_suffix(".lock")):
        projects = list_projects()
        if not any(p.id == project_id for p in projects):
            raise HefestoError("Proyecto desconocido.", EXIT_INPUT)
        _save_projects([p for p in projects if p.id != project_id])


def resolve(project_id: str) -> Project:
    _validate_id(project_id)
    for project in list_projects():
        if project.id == project_id:
            return Project(project.id, project.name, _directory(project.path), project.capabilities)
    raise HefestoError("Proyecto desconocido.", EXIT_INPUT)


def inside(project: Project, rel: str) -> Path:
    try:
        relative = Path(rel)
        windows = PureWindowsPath(rel)
        if (relative.is_absolute() or windows.drive or windows.root
                or ".." in relative.parts or ".." in windows.parts):
            raise ValueError
        root = _directory(project.path)
        target = (root / relative).resolve()
        if not target.is_relative_to(root):
            raise ValueError
        return target
    except (OSError, ValueError, RuntimeError, HefestoError):
        # No incluir rutas, argumentos ni nombres suministrados en la auditoría.
        util.append_jsonl(util.state_home() / "telegram-audit.jsonl",
                          {"at": util.now_iso(), "command": "inside", "result": "denied"})
        raise HefestoError("Ruta fuera del proyecto o no permitida.", EXIT_BLOCKED) from None


def _bindings() -> dict:
    try:
        data = json.loads(bindings_path().read_text(encoding="utf-8"))
        if not isinstance(data, dict) or any(not (isinstance(v, str) or (
                isinstance(v, dict) and isinstance(v.get('project'), str)
                and isinstance(v.get('paths'), list))) for v in data.values()):
            raise ValueError
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise HefestoError("No se pueden leer las asociaciones de Telegram.", EXIT_INPUT) from None


def _key(chat_id: int, thread_id: int | None) -> str:
    if type(chat_id) is not int or (thread_id is not None and (type(thread_id) is not int or thread_id <= 0)):
        raise HefestoError("Chat o tema inválido.", EXIT_INPUT)
    return f"{chat_id}:{thread_id if thread_id is not None else 'general'}"


def bind(chat_id: int, thread_id: int | None, project_id: str, paths=(), *, locked: bool = False) -> None:
    project = resolve(project_id)
    limits = validate_paths(project, paths)
    key = _key(chat_id, thread_id)
    with Lock(bindings_path().with_suffix(".lock")):
        data = _bindings()
        data[key] = ({'project': project.id, 'paths': list(limits), 'locked': locked}
                     if locked else {'project': project.id, 'paths': list(limits)} if limits else project.id)
        util.atomic_write_json(bindings_path(), data)


def locked(chat_id: int, thread_id: int | None) -> bool:
    binding = _bindings().get(_key(chat_id, thread_id))
    return thread_id is not None and isinstance(binding, dict) and binding.get('locked') is True


def unbind(chat_id: int, thread_id: int | None) -> None:
    key = _key(chat_id, thread_id)
    with Lock(bindings_path().with_suffix(".lock")):
        data = _bindings()
        data.pop(key, None)
        util.atomic_write_json(bindings_path(), data)


def select(chat_id: int, project_id: str) -> None:
    bind(chat_id, None, project_id)


def active(chat_id: int, thread_id: int | None) -> Project | None:
    binding = _bindings().get(_key(chat_id, thread_id))
    if binding is None:
        return None
    if isinstance(binding, str):
        return resolve(binding)
    return restrict(resolve(binding['project']), binding['paths'])


def close(chat_id: int, thread_id: int | None) -> None:
    unbind(chat_id, thread_id)


def write_slot(project: Project) -> Lock:
    _validate_id(project.id)
    return Lock(util.state_home() / "telegram-locks" / project.id, timeout=0)


def project_status(project: Project) -> str:
    root = _directory(project.path)

    def git(*args: str) -> str:
        try:
            result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True,
                                    encoding="utf-8", errors="replace", timeout=10, shell=False)
            return result.stdout.strip() if result.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""

    branch = git("branch", "--show-current") or "sin rama"
    changes = len(git("status", "--porcelain").splitlines())
    task = "sin estado Hefesto"
    lines = [f"{project.id} — {project.name}", f"Rama: {branch}", f"Cambios sin confirmar: {changes}"]
    if (root / ".hefesto").is_dir():
        try:
            data = state.load(root)
            task = f"{data['status']} {data.get('current_task_id') or ''}".strip()
            if data.get('branch') and data['branch'] != branch:
                lines[1] += f" (Hefesto: {data['branch']})"
            tid = data.get('current_task_id')
            title = ''
            board = None
            if (root / '.hefesto' / 'ROADMAP.md').is_file():
                try:
                    from hefesto import roadmap
                    board = roadmap.load_valid(root)
                    title = board.get(tid).title if tid and board.get(tid) else ''
                    tasks = board.tasks
                    done = sum(t.marker == 'x' for t in tasks)
                    blocked = sum(t.marker == '!' for t in tasks)
                    in_prog = sum(t.marker == '~' for t in tasks)
                    pending = sum(t.marker == ' ' for t in tasks)
                    progress = f'Progreso: {done}/{len(tasks)} hechas'
                    if blocked: progress += f' · {blocked} bloqueada(s)'
                    if in_prog: progress += f' · {in_prog} en curso'
                    if pending: progress += f' · {pending} pendientes'
                    lines.append(progress)
                except (HefestoError, OSError, ValueError):
                    pass
            if data['status'] == 'BLOCKED_NEED_ARCHITECT_REVIEW' and tid:
                lines.append(f'Bloqueada: {tid}' + (f' — {title}' if title else ''))
                history = data.get('error_history')
                failure = None
                if isinstance(history, list) and history:
                    latest = history[-1]
                    if isinstance(latest, dict):
                        failure = latest.get('error') or latest.get('message')
                    else:
                        failure = str(latest)
                if not failure:
                    latest = data.get('last_failure')
                    if isinstance(latest, str):
                        failure = latest
                    elif isinstance(latest, dict):
                        failure = latest.get('error') or latest.get('message')
                        if not failure:
                            details = []
                            if latest.get('source'):
                                details.append(str(latest['source']))
                            if latest.get('attempt') is not None:
                                details.append(f"intento {latest['attempt']}")
                            failure = ', '.join(details)
                if failure:
                    from hefesto import guard
                    reason = ' '.join(guard.redact(str(failure)).split())[:280]
                    lines.append('Motivo: ' + reason)
                lines.append(f'Para desbloquearla desde Telegram di «desbloquea {project.id}» (o «desbloquea»).')
            elif data['status'] == 'IN_PROGRESS' and tid:
                lines.append(f'En curso: {tid}' + (f' — {title}' if title else ''))
            elif data['status'] == 'IDLE' and board:
                next_task = next((t for t in board.tasks if t.marker == ' '), None)
                if next_task: lines.append(f'Siguiente: {next_task.id} — {next_task.title}')
            elif data['status'] == 'COMPLETED':
                lines.append('✅ Todas las tareas completadas.')
        except (HefestoError, OSError):
            task = "estado Hefesto no disponible"
    lines.insert(3, f'Hefesto: {task}')
    return '\n'.join(lines)


def _phase_description(task) -> str:
    from hefesto import guard

    value = task.accept or task.scope
    value = ' '.join(guard.redact(value).split())
    if len(value) > 220:
        value = value[:221].rsplit(' ', 1)[0].rstrip(' ,;:.') + '…'
    if 'animation' in task.requires_approval and 'animaci' not in value.casefold():
        value = (value + ' (🎞️ incluye animación)').strip()
    return value


def format_phases(project: Project, *, detailed: bool = False) -> str:
    from hefesto import roadmap

    try:
        board = roadmap.load_valid(project.path)
    except (HefestoError, OSError, ValueError):
        return ''
    if not board.tasks:
        return ''
    groups = [(phase, [task for task in board.tasks if task.phase == phase])
              for phase in dict.fromkeys(task.phase for task in board.tasks)]
    done_phases = sum(bool(tasks) and all(task.marker == 'x' for task in tasks) for _, tasks in groups)
    total, remaining = len(groups), len(groups) - done_phases
    done_tasks = sum(task.marker == 'x' for task in board.tasks)
    if detailed:
        lines = [f'📋 Fases de {project.id}: {done_phases}/{total} hechas · {remaining} por terminar '
                 f'({done_tasks}/{len(board.tasks)} tareas)']
        show = groups
        if total > 10 and len(board.tasks) > 30:
            completed = [i for i, (_, tasks) in enumerate(groups) if all(t.marker == 'x' for t in tasks)]
            collapse = completed[:-3]
            if collapse:
                lines.append(f'✅ {len(collapse)} fases anteriores completadas '
                             f'({sum(len(groups[i][1]) for i in collapse)} tareas)')
                show = [item for i, item in enumerate(groups) if i not in collapse]
        for phase, tasks in show:
            phase_done = all(task.marker == 'x' for task in tasks)
            icon = '⛔' if any(t.marker == '!' for t in tasks) else '✅' if phase_done else (
                '🔄' if any(t.marker == '~' for t in tasks) or any(t.marker == 'x' for t in tasks) else '⬜')
            lines.append(f'{icon} {phase}')
            for task in tasks:
                icon = {'x': '✅', '~': '🔄', '!': '⛔', ' ': '⬜'}[task.marker]
                lines.append(f'  {icon} {task.id}: {task.title}')
                desc = _phase_description(task)
                if task.marker != 'x' and desc:
                    lines.append(f'     ↳ {desc}')
        lines.append('✏️ Si quieres cambiar, añadir o quitar algo en alguna fase, dímelo aquí mismo y ajusto el plan.')
        return '\n'.join(lines)
    header = (f'✅ Todas las fases terminadas ({total}/{total})' if remaining == 0 else
              f'Fases: {done_phases}/{total} hechas · {remaining} por terminar')
    lines = [header]
    show = groups
    if total > 8:
        completed = [i for i, (_, tasks) in enumerate(groups) if all(t.marker == 'x' for t in tasks)]
        collapse = completed[:-2]
        if collapse:
            lines.append(f'✅ {len(collapse)} fases anteriores completadas')
            show = [item for i, item in enumerate(groups) if i not in collapse]
    for phase, tasks in show:
        phase_done = all(task.marker == 'x' for task in tasks)
        icon = '⛔' if any(t.marker == '!' for t in tasks) else '✅' if phase_done else (
            '🔄' if any(t.marker == '~' for t in tasks) or any(t.marker == 'x' for t in tasks) else '⬜')
        active = next((t for t in tasks if t.marker in ('~', '!')), None)
        lines.append(f'{icon} {phase} — {sum(t.marker == "x" for t in tasks)}/{len(tasks)} tareas'
                     + (f'; {active.id}: {active.title}' if active else ''))
    if remaining:
        lines.append('Di «qué va a hacer en cada fase» (o /tasks) para ver el detalle y cambiar algo si quieres.')
    return '\n'.join(lines)


def has_desktop() -> bool:
    ssh = bool(os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_CLIENT"))
    wsl = bool(os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP")
               or "microsoft" in platform.release().lower())
    if wsl:
        return bool(os.environ.get("WSL_INTERACTIVE") and os.environ.get("DISPLAY"))
    if sys.platform == "win32":
        return not ssh
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
                or (sys.platform == "darwin" and not ssh))


def open_in_vscode(project: Project) -> tuple[bool, str]:
    return open_in_editor(project, "vscode")


def _settings() -> dict[str, str]:
    try:
        data = tomllib.loads(registry_path().read_text(encoding="utf-8"))
        result = {k: data[k] for k in ('root', 'studio', 'vscode', 'github_owner') if k in data}
        if any(not isinstance(v, str) for v in result.values()):
            raise ValueError
        return result
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise HefestoError("Configuración de proyectos ilegible.", EXIT_INPUT) from None


def _set_setting(key: str, value: str) -> None:
    with Lock(registry_path().with_suffix('.lock')):
        projects = list_projects()
        settings = _settings()
        settings[key] = value
        # Mantiene las tablas de proyectos y las claves de configuración de este registro.
        _save_projects(projects, settings)


def set_projects_root(path: Path | str) -> None:
    util.require_tty('hefesto projects root')
    _set_setting('root', str(_directory(Path(path))))


def projects_root() -> Path:
    value = _settings().get('root')
    if not value or not Path(value).is_absolute():
        raise HefestoError('Configura la raíz desde terminal: hefesto projects root RUTA.', EXIT_INPUT)
    return _directory(Path(value))


def local_projects() -> list[Path]:
    """Subcarpetas candidatas; una raíz aún no configurada no impide conversar."""
    if not _settings().get('root'):
        return []
    return [p for p in projects_root().iterdir() if p.is_dir() and not p.is_symlink()
            and not (hasattr(p, 'is_junction') and p.is_junction())]


def register_target(path: Path) -> Project:
    from hefesto import telegram_intent

    root = projects_root()
    folder = _directory(path)
    if folder.parent != root or (hasattr(path, 'is_junction') and path.is_junction()):
        raise HefestoError('El proyecto debe estar dentro de la raíz y sin enlaces.', EXIT_BLOCKED)
    project_id = re.sub(r'[^a-z0-9]+', '-', telegram_intent.normalize(folder.name)).strip('-')[:32].rstrip('-')
    _validate_id(project_id)
    if any(p.id == project_id or p.path.resolve() == folder for p in list_projects()):
        raise HefestoError('El proyecto ya está registrado.', EXIT_INPUT)
    return Project(project_id, folder.name, folder)


def _register_folder(project: Project, operation: dict, store) -> Project:
    """Registro sin TTY únicamente durante la operación aprobada correspondiente."""
    from hefesto import telegram_ops

    saved = store.get(operation['id'])
    target = register_target(project.path)
    if (saved != operation or saved['status'] != 'running' or saved['action'] != 'register'
            or store._expired(saved)
            or telegram_ops._digest(saved['scope']) != saved['scope_sha256']
            or saved['scope'] != {'destination': str(target.path), 'instruction': saved['instruction'],
                                  'editor': saved['scope'].get('editor')}
            or target != project or saved['project'] != target.id):
        raise HefestoError('No hay operación de registro aprobada en ejecución.', EXIT_BLOCKED)
    with Lock(registry_path().with_suffix('.lock')):
        target = register_target(project.path)
        _save_projects([*list_projects(), target])
    from hefesto import claude_trust
    claude_trust.try_trust(target.path, 'registro aprobado en Telegram')
    return target


def set_github_owner(owner: str) -> None:
    """Configuración local por terminal, persistida en projects.toml."""
    util.require_tty('configurar propietario GitHub')
    if re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})', owner) is None:
        raise HefestoError('Propietario GitHub inválido.', EXIT_INPUT)
    _set_setting('github_owner', owner)


def github_owner() -> str | None:
    """Propietario de GitHub configurado con `hefesto projects owner`, o None."""
    return _settings().get('github_owner') or None


def github_repos(runner=None) -> list[dict]:
    owner = _settings().get('github_owner')
    if not owner:
        return []
    if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', owner) is None:
        raise HefestoError('Propietario GitHub inválido.', EXIT_INPUT)
    try:
        result = (runner or subprocess.run)(['gh', 'repo', 'list', owner, '--json', 'name,url', '--limit', '200'],
                                            shell=False, capture_output=True, text=True, timeout=30)
        rows = json.loads(result.stdout) if result.returncode == 0 else None
        if not isinstance(rows, list) or any(not isinstance(r, dict) or not isinstance(r.get('name'), str)
                                              or not isinstance(r.get('url'), str) for r in rows):
            raise ValueError
        for row in rows:
            github_url(row['url'])
        return rows
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise HefestoError('No se pudieron consultar los repositorios de GitHub.', EXIT_INPUT) from None


def github_url(url: str) -> tuple[str, str]:
    match = re.fullmatch(r'https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/'
                         r'([A-Za-z0-9][A-Za-z0-9._-]{0,99})', url)
    if not match:
        raise HefestoError('Solo se acepta https://github.com/propietario/repo(.git), sin credenciales.', EXIT_INPUT)
    owner, name = match.groups()
    name = name.removesuffix('.git')
    if not name or name.endswith(('.', ' ')) or name.lower().split('.')[0] in (
            'con', 'prn', 'aux', 'nul', *(f'com{i}' for i in range(1, 10)), *(f'lpt{i}' for i in range(1, 10))):
        raise HefestoError('Nombre de repositorio no permitido.', EXIT_INPUT)
    return owner, name


def clone_target(url: str) -> Project:
    _, name = github_url(url)
    root = projects_root()
    destination = root / name
    project_id = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:32].rstrip('-')
    _validate_id(project_id)
    if destination.exists() or destination.is_symlink() or any(p.id == project_id for p in list_projects()):
        raise HefestoError('El destino o ID de proyecto ya existe; no se sobrescribe.', EXIT_INPUT)
    return Project(project_id, name, destination)


def _register_clone(project: Project, operation: dict, store) -> Project:
    """Solo una operación clone aprobada, en ejecución y con alcance intacto registra sin TTY."""
    from hefesto import telegram_ops
    saved = store.get(operation['id'])
    if (saved != operation or saved['status'] != 'running' or saved['action'] != 'clone'
            or store._expired(saved)
            or telegram_ops._digest(saved['scope']) != saved['scope_sha256']
            or str(project.path) != saved['scope']['destination'] or project.id != saved['project']):
        raise HefestoError('No hay operación de clonado aprobada en ejecución.', EXIT_BLOCKED)
    registered = Project(project.id, project.name, _directory(project.path))
    if registered.path.parent != projects_root():
        raise HefestoError('La raíz de proyectos ha cambiado.', EXIT_BLOCKED)
    with Lock(registry_path().with_suffix('.lock')):
        projects = list_projects()
        if any(p.id == registered.id for p in projects):
            raise HefestoError('ID ya registrado.', EXIT_INPUT)
        _save_projects([*projects, registered])
    from hefesto import claude_trust
    claude_trust.try_trust(registered.path, 'clonado aprobado en Telegram')
    return registered


def find_editor(editor: str) -> str | None:
    if editor not in EDITORS:
        raise HefestoError('Editor desconocido. Usa vscode o studio.', EXIT_INPUT)
    configured = _settings().get(editor)
    if configured:
        return str(Path(configured)) if Path(configured).is_file() else None
    for command in (('code',) if editor == 'vscode' else ('studio64.exe', 'studio64', 'studio')):
        found = shutil.which(command)
        if found:
            return found
    if editor == 'studio':
        for base, suffix in (('ProgramFiles', 'Android/Android Studio/bin/studio64.exe'),
                             ('LOCALAPPDATA', 'Programs/Android Studio/bin/studio64.exe')):
            if os.environ.get(base):
                path = Path(os.environ[base]) / suffix
                if path.is_file():
                    return str(path)
    return None


def open_in_editor(project: Project, editor: str) -> tuple[bool, str]:
    root = _directory(project.path)
    code = find_editor(editor)
    label = 'Android Studio' if editor == 'studio' else 'VS Code'
    if not has_desktop() or not code:
        return False, f'{label} no se ha abierto: hace falta un escritorio y el lanzador instalado o configurado.'
    try:
        subprocess.Popen([code, str(root)], shell=False)
    except OSError:
        return False, f'No se pudo abrir {label}.'
    return True, f'Proyecto abierto en {label}.'
