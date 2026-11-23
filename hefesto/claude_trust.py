"""Confianza de Claude acotada a proyectos registrados y sus worktrees de Hefesto."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

from hefesto import gitops, util, workspaces
from hefesto.lock import Lock
from hefesto.util import EXIT_BLOCKED, HefestoError


def config_path() -> Path:
    # HEFESTO_CLAUDE_CONFIG permite aislar los tests: nunca deben tocar el ~/.claude.json real.
    override = os.environ.get('HEFESTO_CLAUDE_CONFIG', '').strip()
    return Path(override) if override else Path.home() / '.claude.json'


def key(path: Path) -> str:
    value = Path(path).resolve().as_posix()
    return value[0].upper() + value[1:] if os.name == 'nt' and value[1:2] == ':' else value


def _same(left: str, right: str) -> bool:
    if os.name == 'nt':
        return left.replace('\\', '/').rstrip('/').casefold() == right.replace('\\', '/').rstrip('/').casefold()
    return left == right


def _read() -> tuple[dict, bytes]:
    try:
        raw = config_path().read_bytes()
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get('projects', {}), dict):
            raise ValueError
        return data, raw
    except (OSError, ValueError) as exc:
        raise HefestoError('No se puede actualizar la confianza: .claude.json no existe o no es JSON válido. '
                           'Abre Claude una vez; Hefesto no lo crea ni lo repara.', EXIT_BLOCKED) from exc


def _entry_key(data: dict, path: Path) -> str:
    return next((k for k in data.get('projects', {}) if _same(k, key(path))), key(path))


def is_trusted(path: Path) -> bool:
    try:
        data, _ = _read()
        entry = data.get('projects', {}).get(_entry_key(data, path), {})
        return isinstance(entry, dict) and entry.get('hasTrustDialogAccepted') is True
    except HefestoError:
        return False


def _owner(path: Path, removing: bool = False) -> tuple[Path, bool]:
    path = Path(path).resolve()
    root = workspaces.projects_root().resolve()
    if path == Path.home().resolve() or path.parent == path or root.is_relative_to(path):
        raise HefestoError('Confianza rechazada para HOME, raíz o carpeta padre.', EXIT_BLOCKED)
    for project in workspaces.list_projects():
        main = project.path.resolve()
        if not main.is_relative_to(root) or main == root or main == Path.home().resolve():
            continue
        if path == main:
            if removing:
                break
            return main, False
        # worktree_root es la ubicación real del ciclo (state_home, ~/.hefesto por defecto).
        if (path.parent == gitops.worktree_root(main)
                and path.is_relative_to((util.state_home() / 'worktrees').resolve())
                and (path.name.startswith('hefesto__') or path.name == '_finish')):
            if removing and any(isinstance(row, dict) and row.get('action') == 'trust'
                                and isinstance(row.get('path'), str) and _same(row['path'], key(path))
                                and row.get('project') == str(main)
                                for row in util.read_jsonl(util.state_home() / 'claude-trust-audit.jsonl')):
                return main, True
            listed = gitops.out(main, 'worktree', 'list', '--porcelain')
            for record in listed.split('\n\n'):
                lines = record.splitlines()
                if (f'worktree {path.as_posix()}' in lines or any(
                        line.startswith('worktree ') and _same(key(Path(line[9:])), key(path)) for line in lines)):
                    if any(line.startswith('branch refs/heads/hefesto/') for line in lines):
                        return main, True
    raise HefestoError('La carpeta no es un proyecto registrado ni un worktree de Hefesto autorizado.', EXIT_BLOCKED)


def _audit(path: Path, action: str, **fields) -> None:
    try:
        util.append_jsonl(util.state_home() / 'claude-trust-audit.jsonl',
                          {'at': util.now_iso(), 'action': action, 'path': key(path), **fields})
    except OSError:
        sys.stderr.write('Aviso: no se pudo registrar la auditoría de confianza de Claude.\n')


def _backup(raw: bytes) -> None:
    base = config_path().with_name('.claude.json.hefesto-bak')
    for index in (2, 1):
        src = base if index == 1 else Path(str(base) + '.1')
        if src.exists():
            os.replace(src, Path(str(base) + f'.{index}'))
    base.write_bytes(raw)


def _apply(data: dict, path: Path, removing: bool, worktree: bool) -> bool:
    projects = data.setdefault('projects', {})
    entry_key = _entry_key(data, path)
    entry = projects.get(entry_key)
    if entry_key in projects and not isinstance(entry, dict):
        raise HefestoError('Entrada de proyecto inválida en .claude.json; no se repara.', EXIT_BLOCKED)
    if removing:
        if entry is None:
            return False
        managed = entry.get('hefestoManaged') is True
        if 'hasTrustDialogAccepted' not in entry and not managed:
            return False
        if managed:
            entry.pop('hefestoManaged', None)
        entry.pop('hasTrustDialogAccepted', None)
        if managed and not entry:
            projects.pop(entry_key)
    else:
        if entry is None:
            entry = projects[entry_key] = {'hefestoManaged': True} if worktree else {}
        entry['hasTrustDialogAccepted'] = True
    return True


def _change(path: Path, reason: str, removing: bool) -> None:
    main, worktree = _owner(path, removing)
    target = config_path()
    with Lock(util.state_home() / 'claude-trust.lock'):
        _read()  # Validar antes de cualquier copia o escritura.
        for attempt in range(4):
            # Aplicar el cambio sobre una lectura nueva, también tras un bloqueo de Windows.
            data, raw = _read()
            if not _apply(data, path, removing, worktree):
                return
            fd, temporary = tempfile.mkstemp(prefix='.claude-hefesto-', dir=target.parent)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as stream:
                    json.dump(data, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                # Claude no comparte nuestro lock: detectar cambios mientras preparábamos el temporal.
                _, latest = _read()
                if latest != raw:
                    continue
                _backup(raw)
                _, latest = _read()
                if latest != raw:
                    continue
                try:
                    os.replace(temporary, target)
                    break
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.05 * (attempt + 1))
            finally:
                Path(temporary).unlink(missing_ok=True)
        else:
            raise HefestoError('Claude está cambiando su configuración; vuelve a intentar la confianza.', EXIT_BLOCKED)
    _audit(path, 'untrust' if removing else 'trust', reason=reason, project=str(main))


def trust(path: Path, reason: str) -> None:
    try:
        _change(Path(path), reason, False)
    except (HefestoError, OSError) as exc:
        _audit(path, 'trust_failed', reason=reason, error=str(exc))
        if isinstance(exc, HefestoError):
            raise
        raise HefestoError(f'No se pudo guardar la confianza de Claude: {exc}', EXIT_BLOCKED) from exc


def untrust(path: Path) -> None:
    try:
        _change(Path(path), 'worktree retirado', True)
    except (HefestoError, OSError) as exc:
        _audit(path, 'untrust_failed', error=str(exc))
        if isinstance(exc, HefestoError):
            raise
        raise HefestoError(f'No se pudo retirar la confianza de Claude: {exc}', EXIT_BLOCKED) from exc


def try_trust(path: Path, reason: str, *, parent: Path | None = None, removing: bool = False) -> str:
    """Los fallos de setup nunca invalidan un registro o una operación git correcta."""
    if parent is not None and not is_trusted(parent):
        return ''
    try:
        untrust(path) if removing else trust(path, reason)
        return ''
    except (HefestoError, OSError) as exc:
        warning = f'Aviso: confianza de Claude no actualizada: {exc}'
        _audit(path, 'warning', reason=reason, error=str(exc))
        if removing:
            # Al limpiar un worktree que nunca se marcó no hay nada que avisar: solo auditoría.
            return ''
        sys.stderr.write(warning + '\n')
        return warning


def trust_project(path: Path, reason: str) -> None:
    trust(path, reason)
    if not (path / '.git').exists():
        return
    listed = gitops.out(path, 'worktree', 'list', '--porcelain')
    for line in listed.splitlines():
        if line.startswith('worktree '):
            worktree = Path(line[9:])
            if worktree.resolve().parent == gitops.worktree_root(path):
                try_trust(worktree, reason, parent=path)
