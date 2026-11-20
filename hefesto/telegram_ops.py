"""Operaciones de Telegram: consentimiento acotado, persistencia y ejecución única."""

from __future__ import annotations

import hashlib
import hmac
import json
import contextlib
import math
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from hefesto import config, delivery, gitops, guard, roadmap, state, trust, util, workspaces, telegram_incidents
from hefesto.lock import Lock
from hefesto.telegram_progress import readable
from hefesto.util import EXIT_BLOCKED, EXIT_INPUT, HefestoError

ACTIONS = ("plan", "run", "trust", "finish", "push", "deploy")
PIN_ACTIONS = ("push", "deploy")
STATUSES = ("pending", "running", "done", "failed", "rejected", "expired")
DEFAULT_TTL = 300
OP_KEYS = ("id", "action", "project", "instruction", "actor", "chat", "thread", "scope", "scope_sha256",
           "created_at", "expires_at", "status", "result")
RESULT_KEYS = ("ok", "branch", "files", "diff", "tests", "summary")
PIN_ITERATIONS = 600_000
AUTO_MAX_REPAIRS = 3


def error_explanation(result: dict) -> str:
    labels = {'verify': 'fallaron las comprobaciones', 'dependency': 'falta una dependencia',
              'missing_binary': 'falta una herramienta', 'timeout': 'se agotó el tiempo de espera',
              'gate': 'falló una comprobación del entorno', 'task': 'falló la tarea',
              'quota': 'el proveedor agotó su cuota', 'auth': 'falló la autenticación'}
    kind = str(result.get('error_type') or result.get('error_class') or '')
    detail = ' '.join(readable(result.get('summary') or result.get('error') or '').split())[:450]
    return (labels.get(kind, 'no se pudo completar el paso') + (': ' + detail if detail else '')).rstrip('. ')


def ops_path() -> Path:
    return util.state_home() / "telegram-ops.json"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def needs_pin(op: dict) -> bool:
    if op['action'] != 'assist':
        return op['action'] in PIN_ACTIONS
    from hefesto import hermes_bridge, telegram_intent

    text = telegram_intent.normalize(op['instruction'])
    if re.search(r'\b(contest\w*|respond\w*|envi\w*|mand\w*|smtp)\b', text):
        return True
    # Cualquier ruta externa o ambigua exige PIN, aunque también se mencione Oficina.
    root = hermes_bridge.office_dir()
    paths = re.findall(r'(?:[a-zA-Z]:[\\/]|/|\.\.[\\/]|~[\\/])[^\s\"<>|]+', op['instruction'])
    for value in paths:
        path = Path(value.rstrip('.,;:)'))
        if not path.is_absolute() or not path.resolve().is_relative_to(root):
            return True
    if re.search(r'\b(fuera|extern\w*|escritorio|desktop|documentos|documents|sistema|home)\b', text):
        return True
    # Sin destino explícito no se presupone que una modificación quede dentro de Oficina.
    return 'oficina' not in text


def set_pin(pin: str) -> None:
    util.require_tty("hefesto telegram pin")
    if not isinstance(pin, str) or not pin.isascii() or not pin.isdigit() or len(pin) < 4:
        raise HefestoError("El PIN debe contener al menos cuatro dígitos.", EXIT_INPUT)
    salt = secrets.token_hex(32)
    hashed = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), PIN_ITERATIONS).hex()
    util.atomic_write_json(util.hefesto_home() / "telegram-pin.json",
                           {"salt": salt, "iterations": PIN_ITERATIONS, "sha256": hashed})


def check_pin(pin: str | None) -> bool:
    if not isinstance(pin, str):
        return False
    try:
        data = json.loads((util.hefesto_home() / "telegram-pin.json").read_text(encoding="utf-8"))
        iterations = data["iterations"]
        if type(iterations) is not int or not 100_000 <= iterations <= 2_000_000:
            return False
        hashed = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(data["salt"]), iterations).hex()
        return hmac.compare_digest(hashed, data["sha256"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _phase(project: Path) -> tuple[str, dict]:
    from hefesto import acceptance
    data = state.load(project)
    if not data.get("phases"):
        return "", {"branch": data.get("branch") or gitops.current_branch(project)}
    return acceptance._phase_info(project, data, roadmap.load_valid(project), None)


def scope(action: str, project: workspaces.Project, instruction: str = "") -> dict:
    """Vincula el alcance también a la ubicación registrada del proyecto."""
    if action == 'assist':
        return {'instruction': instruction}
    exact = _action_scope(action, project, instruction)
    if project.paths:
        exact['paths'] = list(workspaces.validate_paths(project, project.paths))
    return {**exact, "project_path": str(project.path.resolve())} if exact else {}


def _action_scope(action: str, project: workspaces.Project, instruction: str = "") -> dict:
    root = project.path
    if action in ("plan", "run", "auto", "continue", "prepare"):
        return {"instruction": instruction}
    if action == "trust":
        return {"verifies": [{"task": t.id, "verify": t.verify, "sha256": trust.verify_hash(t.verify)}
                             for t in roadmap.load_valid(root).tasks
                             if t.verify and trust.status(root, t) != "trusted"]}
    if action in ("finish", "push"):
        slug, info = _phase(root)
        if action == "finish":
            return {"phase": slug, "branch": info["branch"], "main": gitops.main_branch(root, config.load(root))}
        return {"phase": slug, "branch": info["branch"], "remote": "origin"}
    if action == "deploy":
        target = delivery.load_target(root)
        return {"target": target.name, "fingerprint": delivery.target_fingerprint(target)} if target else {}
    raise HefestoError("Operación desconocida.", EXIT_INPUT)


class Store:
    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path) if path is not None else ops_path()
        self.clock = clock

    def _lock(self) -> Lock:
        return Lock(self.path.with_suffix(".lock"))

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not isinstance(data["operations"], dict) or not isinstance(data["approved"], dict):
                raise ValueError
            return data
        except FileNotFoundError:
            return {"operations": {}, "approved": {}}
        except (OSError, ValueError, KeyError, TypeError):
            raise HefestoError("Registro de operaciones ilegible.", EXIT_BLOCKED) from None

    @staticmethod
    def _get(data: dict, op_id: str) -> dict:
        if op_id not in data["operations"]:
            raise HefestoError("Operación desconocida.", EXIT_BLOCKED)
        return data["operations"][op_id]

    def get(self, op_id: str) -> dict:
        return self._get(self._read(), op_id)

    def list(self) -> list[dict]:
        return list(self._read()["operations"].values())

    scope = staticmethod(scope)

    def create_assist(self, instruction: str, actor: int, chat: int, thread: int | None = None) -> dict:
        if not isinstance(instruction, str) or not instruction.strip():
            raise HefestoError('Falta la instrucción de assist.', EXIT_INPUT)
        exact = {'instruction': instruction}
        now = self.clock()
        with self._lock():
            data = self._read()
            op_id = secrets.token_hex(6)
            while op_id in data['operations']:
                op_id = secrets.token_hex(6)
            op = dict(zip(OP_KEYS, (op_id, 'assist', None, instruction, actor, chat, thread, exact,
                                   _digest(exact), now, now + DEFAULT_TTL, 'pending', None)))
            data['operations'][op_id] = op
            util.atomic_write_json(self.path, data)
        return op

    def create_clone(self, url: str, actor: int, chat: int, thread: int | None = None,
                     instruction: str = '', editor: str | None = None) -> dict:
        return self._create_project_operation('clone', url, actor, chat, thread, instruction, editor)

    def create_register(self, path: Path, actor: int, chat: int, thread: int | None = None,
                        instruction: str = '', editor: str | None = None) -> dict:
        return self._create_project_operation('register', path, actor, chat, thread, instruction, editor)

    def _create_project_operation(self, action: str, target: str | Path, actor: int, chat: int,
                                  thread: int | None, instruction: str, editor: str | None) -> dict:
        if editor is not None and editor not in workspaces.EDITORS:
            raise HefestoError('Editor desconocido.', EXIT_INPUT)
        project = workspaces.clone_target(target) if action == 'clone' else workspaces.register_target(Path(target))
        exact = {'destination': str(project.path), 'instruction': instruction, 'editor': editor}
        if action == 'clone':
            exact['url'] = target
        now = self.clock()
        with self._lock():
            data = self._read()
            op_id = secrets.token_hex(6)
            while op_id in data['operations']:
                op_id = secrets.token_hex(6)
            op = dict(zip(OP_KEYS, (op_id, action, project.id, instruction, actor, chat, thread, exact,
                                   _digest(exact), now, now + DEFAULT_TTL, 'pending', None)))
            data['operations'][op_id] = op
            util.atomic_write_json(self.path, data)
        return op

    def create(self, action: str, project: workspaces.Project, actor: int, chat: int,
               thread: int | None = None, instruction: str = "", *, incident: dict | None = None) -> dict:
        limits = project.paths
        project = workspaces.restrict(workspaces.resolve(project.id), limits)
        bound = workspaces.active(chat, thread)
        if incident is None and bound is not None and bound.id == project.id:
            project = workspaces.restrict(project, bound.paths)
        if "write" not in project.capabilities:
            raise HefestoError("Proyecto sin permiso de escritura.", EXIT_BLOCKED)
        exact = scope(action, project, instruction)
        if incident is not None:
            if action != 'auto' or chat != actor or thread is not None:
                raise HefestoError('La incidencia requiere aprobación privada.', EXIT_BLOCKED)
            exact['incident'] = {'number': incident['number'], 'sha256': telegram_incidents.proposal_hash(incident)}
        now = self.clock()
        with self._lock():
            data = self._read()
            op_id = secrets.token_hex(6)
            while op_id in data["operations"]:
                op_id = secrets.token_hex(6)
            op = dict(zip(OP_KEYS, (op_id, action, project.id, instruction, actor, chat, thread, exact,
                                   _digest(exact), now, now + DEFAULT_TTL, "pending", None)))
            if incident is not None:
                op['expires_at'] = now + telegram_incidents.APPROVAL_TTL
            data["operations"][op_id] = op
            util.atomic_write_json(self.path, data)
        return op

    @staticmethod
    def describe(op: dict) -> str:
        expires = (datetime(1970, 1, 1, tzinfo=timezone.utc)
                   + timedelta(seconds=op['expires_at'])).astimezone()
        remaining = max(0, math.ceil((op['expires_at'] - time.time()) / 60))
        labels = {'instruction': 'Encargo', 'project_path': 'Proyecto', 'verifies': 'Comprobaciones',
                  'task': 'Tarea', 'verify': 'Comando', 'sha256': 'Huella', 'branch': 'Rama',
                  'phase': 'Fase', 'target': 'Destino', 'fingerprint': 'Huella', 'remote': 'Remoto'}

        def describe_scope(value: Any) -> str:
            if isinstance(value, dict):
                return '; '.join(labels.get(k, k) + ': ' + describe_scope(v) for k, v in value.items())
            if isinstance(value, list):
                return '\n'.join(describe_scope(item) for item in value)
            return readable(value)

        text = (f"{op['id']} — {op['action']} — {op['project']}\n"
                f"Alcance: {guard.redact(describe_scope(op['scope']))}\n"
                f"Caduca a las {expires.strftime('%H:%M')} (en {remaining} min)\n"
                "Pulsa ✅ Adelante o ❌ Cancelar, o responde sí/no.\n"
                + ("Al aprobar te pediré el PIN.\n" if needs_pin(op) else "")
                + f"Alternativa: /approve {op['id']}" + (" PIN" if needs_pin(op) else ""))
        if any(word in op["instruction"].lower() for word in ("anim", "movimiento", "vídeo", "video", "motion", "3d")):
            text += "\nEl movimiento requiere permiso expreso; esta operación no lo autoriza."
        if op['action'] == 'auto':
            text += '\nPiloto automático: preparar, planificar y ejecutar el ROADMAP; después proponer desplegar con PIN.'
        project_path = op['scope'].get('project_path')
        if op['action'] in ('plan', 'auto') and project_path and not (Path(project_path) / '.hefesto').is_dir():
            text += '\nAl aprobar se preparará Hefesto en el proyecto (modo compartido). Guarda los cambios antes.'
        return guard.redact(text)

    def _validate(self, op: dict) -> workspaces.Project | None:
        if op.get('parent'):
            parent = self.get(op['parent'])
            if parent['scope'].get('incident'):
                self._validate(parent)
        if op['action'] == 'assist':
            if (self.clock() >= op['expires_at'] or op['project'] is not None
                    or op['scope'] != {'instruction': op['instruction']}
                    or _digest(op['scope']) != op['scope_sha256']):
                raise HefestoError('El alcance de assist ha cambiado o ha caducado.', EXIT_BLOCKED)
            return None
        if op['action'] in ('clone', 'register'):
            project = (workspaces.clone_target(op['scope']['url']) if op['action'] == 'clone' else
                       workspaces.register_target(Path(op['scope']['destination'])))
            if (self.clock() >= op['expires_at'] or _digest(op['scope']) != op['scope_sha256']
                    or op['scope']['destination'] != str(project.path) or op['project'] != project.id
                    or op['instruction'] != op['scope']['instruction']
                    or op['scope']['editor'] not in (*workspaces.EDITORS, None)):
                raise HefestoError('El alcance de clonado ha cambiado o ha caducado.', EXIT_BLOCKED)
            return project
        project = workspaces.resolve(op["project"])
        project = workspaces.restrict(project, op['scope'].get('paths', ()))
        bound = workspaces.active(op['chat'], op['thread'])
        if 'incident' not in op['scope'] and bound is not None and bound.id == project.id and bound.paths:
            if not project.paths or any(not workspaces.path_allowed(project, p, bound.paths) for p in project.paths):
                raise HefestoError('Las rutas autorizadas han cambiado.', EXIT_BLOCKED)
        if "write" not in project.capabilities or workspaces.inside(project, ".hefesto/STOP").exists():
            raise HefestoError("STOP o proyecto sin permiso de escritura.", EXIT_BLOCKED)
        if self.clock() >= op["expires_at"] and not (op['action'] == 'auto' and op['status'] == 'running'):
            raise HefestoError("Operación caducada.", EXIT_BLOCKED)
        expected = scope(op['action'], project, op['instruction'])
        if 'incident' in op['scope']:
            if op['action'] != 'auto' or op['chat'] != op['actor'] or op['thread'] is not None:
                raise HefestoError('La incidencia requiere aprobación privada.', EXIT_BLOCKED)
            telegram_incidents.validate(op, project)
            expected['incident'] = op['scope']['incident']
        if (_digest(op["scope"]) != op["scope_sha256"] or
                _digest(expected) != op["scope_sha256"]):
            raise HefestoError("El alcance ha cambiado; crea otra operación.", EXIT_BLOCKED)
        return project

    def check_pending(self, op_id: str, actor: int, chat: int, thread: int | None = None,
                      *, authorized: bool = False) -> dict:
        """Validate a conversational decision without granting approval or bypassing the PIN."""
        with self._lock():
            data = self._read()
            op = self._get(data, op_id)
            if (((actor != op['actor'] and not authorized) or (chat, thread) != (op['chat'], op['thread']))
                    or op['status'] != 'pending' or op_id in data['approved']):
                raise HefestoError('Operación no permitida.', EXIT_BLOCKED)
            if self.clock() >= op['expires_at']:
                op['status'] = 'expired'
                util.atomic_write_json(self.path, data)
                raise HefestoError('Operación caducada.', EXIT_BLOCKED)
            self._validate(op)
            return op

    def pending(self, actor: int, chat: int, thread: int | None = None) -> list[dict]:
        return [op for op in self.list()
                if (op['actor'], op['chat'], op['thread']) == (actor, chat, thread)
                and op['status'] == 'pending' and self.clock() < op['expires_at']]

    def approve(self, op_id: str, actor: int, chat: int, thread: int | None = None,
                pin: str | None = None, *, authorized: bool = False) -> dict:
        with self._lock():
            data = self._read()
            op = self._get(data, op_id)
            if ((actor != op['actor'] and not authorized) or (chat, thread) != (op['chat'], op['thread']) or
                    op["status"] != "pending" or op_id in data["approved"]):
                raise HefestoError("Aprobación no permitida.", EXIT_BLOCKED)
            if self.clock() >= op["expires_at"]:
                op["status"] = "expired"
                util.atomic_write_json(self.path, data)
                raise HefestoError("Operación caducada.", EXIT_BLOCKED)
            self._validate(op)
            if needs_pin(op) and not check_pin(pin):
                raise HefestoError("Se necesita un PIN válido.", EXIT_BLOCKED)
            if 'incident' in op['scope']:
                project = workspaces.restrict(workspaces.resolve(op['project']), op['scope'].get('paths', ()))
                telegram_incidents.validate(op, project).claim(op['scope']['incident']['number'], 'aprobada', op_id)
            data["approved"][op_id] = _digest(op)
            util.atomic_write_json(self.path, data)
            return op

    def reject(self, op_id: str, actor: int, *, authorized: bool = False) -> dict:
        with self._lock():
            data = self._read()
            op = self._get(data, op_id)
            if (actor != op["actor"] and not authorized) or op["status"] != "pending":
                raise HefestoError("No se puede rechazar esta operación.", EXIT_BLOCKED)
            if 'incident' in op['scope']:
                project = workspaces.restrict(workspaces.resolve(op['project']), op['scope'].get('paths', ()))
                self._validate(op)
                telegram_incidents.validate(op, project).claim(op['scope']['incident']['number'], 'rechazada', op_id)
            op["status"] = "rejected"
            data["approved"].pop(op_id, None)
            util.atomic_write_json(self.path, data)
            return op

    def enqueue(self, op: dict) -> dict:
        """Persist an approved job before handing it to a background worker."""
        with self._lock():
            data = self._read()
            saved = self._get(data, op['id'])
            if (saved != op or saved['status'] != 'pending'
                    or data['approved'].get(op['id']) != _digest(saved)):
                raise HefestoError('Operación sin aprobación o ya encolada.', EXIT_BLOCKED)
            saved.update(status='running', started_at=self.clock())
            data['approved'][op['id']] = _digest(saved)
            util.atomic_write_json(self.path, data)
            return saved

    def execute(self, op: dict, executor: Callable[[dict], dict],
                notify: Callable[[str], None] | None = None) -> dict:
        with self._lock():
            data = self._read()
            saved = self._get(data, op["id"])
            if (saved != op or saved["status"] not in ("pending", "running") or
                    data["approved"].get(op["id"]) != _digest(saved)):
                raise HefestoError("Operación sin aprobación o ya ejecutada.", EXIT_BLOCKED)
            saved["status"] = "running"
            saved.setdefault('started_at', self.clock())
            data["approved"].pop(op["id"])
            util.atomic_write_json(self.path, data)
        try:
            project = self._validate(saved)
            with workspaces.write_slot(project) if project is not None else contextlib.nullcontext():
                self._validate(saved)
                baseline_op = saved
                if saved.get('parent'):
                    parent = self.get(saved['parent'])
                    if parent['scope'].get('incident'):
                        baseline_op = {**saved, 'scope': {**saved['scope'], 'incident': parent['scope']['incident']}}
                baseline = self._path_baseline(baseline_op)
                if saved['action'] == 'assist':
                    result = self._execute_assist(dict(saved))
                else:
                    if saved['action'] in ('clone', 'register'):
                        result = self._execute_project(dict(saved))
                    else:
                        result = (self._execute_auto(dict(saved), executor, notify) if saved['action'] == 'auto'
                                  else _result(True, 'Continuación aprobada.') if saved['action'] == 'continue'
                                  else executor(dict(saved)))
                if not isinstance(result, dict) or not set(RESULT_KEYS) <= result.keys():
                    raise HefestoError("Resultado del ejecutor inválido.", EXIT_BLOCKED)
                self._check_paths(saved, baseline)
        except Exception as exc:
            result = dict(zip(RESULT_KEYS, (False, "", [], "", "", guard.redact(str(exc)))))
            if not saved['scope'].get('paths') and saved['action'] == 'auto' and ('Circuit breaker' in str(exc)
                                             or self.get(saved['id']).get('repairs', 0) >= AUTO_MAX_REPAIRS):
                retry = self.create('auto', workspaces.resolve(saved['project']), saved['actor'],
                                    saved['chat'], saved['thread'], saved['instruction'])
                with self._lock():
                    data = self._read()
                    data['operations'][retry['id']]['retry_of'] = saved['id']
                    util.atomic_write_json(self.path, data)
                result['summary'] = '❌ No he podido corregirlo solo: ' + readable(str(exc)) + '\n' + self.describe(retry)
        result = {**result, **{key: readable(result[key]) for key in ('summary', 'tests', 'diff')}}
        with self._lock():
            data = self._read()
            saved = self._get(data, op["id"])
            if saved['status'] != 'running':
                return saved  # Recovery must not be overwritten by a late worker.
            saved.update(status=('paused' if result.get('paused') else
                                 'done' if result["ok"] is True else 'failed'), result=result)
            util.atomic_write_json(self.path, data)
        if saved.get('parent') and result['ok'] is True:
            parent = self.resume_auto(saved)
            if parent:
                return self.execute(parent, executor, notify)
        return saved

    @staticmethod
    def _path_baseline(op: dict) -> tuple[Path, str, dict[str, str]] | None:
        if not op['scope'].get('paths'):
            return None
        project = workspaces.resolve(op['project'])
        root = project.path
        workdir = Path(state.load(root).get('workdir') or root) if (root / '.hefesto').is_dir() else root
        artifacts = {}
        if op['scope'].get('incident'):
            for record in telegram_incidents.Store(project).list():
                for name in [f'{record["number"]}.json', *record['images']]:
                    path = '.hefesto/incidents/' + name
                    artifacts[path] = hashlib.sha256(workspaces.inside(project, path).read_bytes()).hexdigest()
        return workdir, gitops.out(workdir, 'rev-parse', 'HEAD'), artifacts

    @staticmethod
    def _check_paths(op: dict, baseline: tuple[Path, str, dict[str, str]] | None) -> None:
        if baseline is None:
            return
        root, base, artifacts = baseline
        project = workspaces.resolve(op['project'])
        for path, expected in artifacts.items():
            if hashlib.sha256(workspaces.inside(project, path).read_bytes()).hexdigest() != expected:
                raise HefestoError('La operación ha modificado el registro de su incidencia.', EXIT_BLOCKED)
        current = Path(state.load(project.path).get('workdir') or project.path) if (
            project.path / '.hefesto').is_dir() else root
        for folder in dict.fromkeys((root, current)):
            checkout = workspaces.Project(project.id, project.name, folder, project.capabilities)
            files = gitops.git(folder, 'diff', '--no-renames', '--name-only', '-z', base).stdout.split('\0')
            files += gitops.git(folder, 'ls-files', '--others', '--exclude-standard', '-z').stdout.split('\0')
            for path in filter(None, files):
                if path in artifacts and hashlib.sha256(workspaces.inside(checkout, path).read_bytes()).hexdigest() == artifacts[path]:
                    continue  # Gateway records are outside the work scope, and must remain byte-identical.
                if not workspaces.path_allowed(checkout, path, tuple(op['scope']['paths'])):
                    raise HefestoError('La operación ha tocado ficheros fuera de las rutas autorizadas: '
                                       + path, EXIT_BLOCKED)

    def _auto_update(self, op_id: str, **values: Any) -> dict:
        with self._lock():
            data = self._read()
            op = self._get(data, op_id)
            if op['status'] != 'running':
                raise HefestoError('Piloto interrumpido; requiere reanudación humana.', EXIT_BLOCKED)
            op.update(values)
            util.atomic_write_json(self.path, data)
            return dict(op)

    def _pause_auto(self, op: dict, project: workspaces.Project, action: str, reason: str) -> dict:
        child = self.create(action, project, op['actor'], op['chat'], op['thread'], reason)
        with self._lock():
            data = self._read()
            data['operations'][child['id']]['parent'] = op['id']
            self._get(data, op['id'])['waiting_for'] = child['id']
            util.atomic_write_json(self.path, data)
        previous = self.get(op['id']).get('last_result') or _result(False, '')
        return {**previous, 'ok': False, 'paused': True,
                'summary': previous['summary'][-1000:] + '\n⏸ Piloto pausado. ' + reason + '\n' + self.describe(child)}

    def resume_auto(self, child: dict) -> dict | None:
        """Consume a completed intermediate decision without reusing its approval."""
        with self._lock():
            data = self._read()
            stored = self._get(data, child['id'])
            parent = self._get(data, stored['parent'])
            if (stored['status'] != 'done' or parent['status'] != 'paused'
                    or parent.get('waiting_for') != stored['id']):
                return None
            parent.update(status='running', waiting_for=None)
            data['approved'][parent['id']] = _digest(parent)
            util.atomic_write_json(self.path, data)
            return dict(parent)

    def expire_auto_decisions(self) -> list[dict]:
        """Expire pending decisions once; callers notify the original conversation."""
        expired = []
        with self._lock():
            data = self._read()
            for child in data['operations'].values():
                if child.get('parent') and child['status'] == 'pending' and self.clock() >= child['expires_at']:
                    child['status'] = 'expired'
                    data['approved'].pop(child['id'], None)
                    expired.append(dict(child))
            util.atomic_write_json(self.path, data)
        return expired

    def continue_auto(self, op: dict) -> dict:
        if op['action'] != 'auto' or op['status'] != 'paused':
            raise HefestoError('El piloto no está pausado.', EXIT_BLOCKED)
        project = workspaces.restrict(workspaces.resolve(op['project']), op['scope'].get('paths', ()))
        waiting = self.get(op['waiting_for']) if op.get('waiting_for') else None
        if waiting and waiting['status'] == 'pending' and self.clock() < waiting['expires_at']:
            return waiting
        action = 'trust' if (project.path / '.hefesto').is_dir() and scope('trust', project)['verifies'] else 'continue'
        self._pause_auto(op, project, action, 'Revisa el estado y aprueba para continuar el piloto.')
        return self.get(self.get(op['id'])['waiting_for'])

    def _execute_auto(self, op: dict, executor: Callable[[dict], dict],
                      notify: Callable[[str], None] | None = None) -> dict:
        project = workspaces.restrict(workspaces.resolve(op['project']), op['scope'].get('paths', ()))
        root = project.path

        def check() -> None:
            current = self.get(op['id'])
            if current['status'] != 'running':
                raise HefestoError('Piloto interrumpido; requiere reanudación humana.', EXIT_BLOCKED)
            self._validate(current)
            if ((root / '.hefesto').is_dir()
                    and state.load(root)['status'] == 'BLOCKED_NEED_ARCHITECT_REVIEW'):
                raise HefestoError('Circuit breaker: tarea bloqueada; requiere hefesto unblock humano.', EXIT_BLOCKED)

        def invoke(action: str) -> dict:
            check()
            if action == 'run' and delivery.is_authorized(root, 'pr'):
                # loop can deliver authorized phases before choosing its next task. Remote auto
                # must never inherit a standing delivery/deploy authorization.
                raise HefestoError('El loop tiene entrega automática autorizada. Revoca authorize pr antes '
                                   'de continuar; el piloto exige una aprobación final de despliegue con PIN.', EXIT_BLOCKED)
            call = {**self.get(op['id']), 'action': action}
            call['instruction'] = op['instruction']
            call['scope'] = scope(action, project, op['instruction'])
            if op['scope'].get('incident'):
                call['scope']['incident'] = op['scope']['incident']
            call['scope_sha256'] = _digest(call['scope'])
            baseline = self._path_baseline(call)
            try:
                result = executor(call)
            except Exception as exc:
                result = {**_result(False, str(exc)), 'error_type': type(exc).__name__,
                          'error_class': 'environment'}
            self._check_paths(call, baseline)
            if not isinstance(result, dict) or not set(RESULT_KEYS) <= result.keys():
                raise HefestoError('Resultado del ejecutor inválido.', EXIT_BLOCKED)
            try:
                envelope = json.loads(result['summary'])
            except (ValueError, TypeError):
                envelope = {}
            if isinstance(envelope, dict):
                for key in ('error_type', 'error_class'):
                    if envelope.get(key):
                        result.setdefault(key, envelope[key])
                if envelope.get('success') is False:
                    result['ok'] = False
            result.update({key: readable(result[key]) for key in ('summary', 'tests', 'diff')})
            if action == 'run' and notify and op['scope'].get('incident'):
                try:
                    notify('🧪 Pruebas de la incidencia comprobadas.' if result['ok'] else '🧪 Pruebas: revisando el resultado.')
                except Exception:
                    pass  # Progress cannot interrupt the pilot or trigger a second execution.
            self._auto_update(op['id'], last_result=result)
            return result

        def repair(result: dict, action: str) -> None:
            check()
            used = self.get(op['id']).get('repairs', 0)
            if used >= AUTO_MAX_REPAIRS:
                raise HefestoError(error_explanation(result), EXIT_BLOCKED)
            used += 1
            explanation = error_explanation(result)
            self._auto_update(op['id'], repairs=used)
            if notify:
                try:
                    notify(f'⚠️ Error detectado: {explanation}. Lo corrijo (intento {used} de {AUTO_MAX_REPAIRS})')
                except Exception:
                    pass  # Notifications cannot cancel an approved correction.
            environment = action != 'run' or re.search(
                r'(?i)environment|planning|dependency|dependenc|missing_binary|verify|gate|entorno',
                str(result.get('error_type', '')) + ' ' + str(result.get('error_class', ''))
                + ' ' + result['summary'])
            if environment:
                instruction = (f'Encargo ya aprobado: {op["instruction"]}\nError redactado: {explanation}\n'
                               'Diagnostica y aplica una corrección acotada del entorno o planificación. '
                               'No amplíes el alcance ni cambies contratos, permisos o aprobaciones. '
                               'No ejecutes deploy, push, finish ni acciones irreversibles. '
                               'Conserva la barrera de movimiento y el escalado propio de Hefesto.')
                check()
                # A plan invokes precisely `hefesto -C RUTA run core -- INSTRUCCION`.
                original = op['instruction']
                op['instruction'] = instruction
                try:
                    diagnostic = invoke('plan')
                finally:
                    op['instruction'] = original
                if not diagnostic['ok']:
                    repair(diagnostic, 'plan')

        def retry_step(action: str) -> dict:
            result = invoke(action)
            while not result['ok']:
                repair(result, action)
                result = invoke(action)
            return result

        step = op.get('step', 'plan' if (root / '.hefesto').is_dir() else 'prepare')
        if step == 'prepare':
            self._auto_update(op['id'], step='prepare')
            result = retry_step('prepare')
            if not result['ok']:
                raise HefestoError(result['summary'], EXIT_BLOCKED)
            self._auto_update(op['id'], step='plan')
            step = 'plan'
        if step == 'plan':
            self._auto_update(op['id'], step='plan')
            # Only an exact task reference or title establishes that this request is already planned.
            tasks = roadmap.load_valid(root).tasks if (root / '.hefesto/ROADMAP.md').is_file() else []
            planned = any(op['instruction'].strip().casefold() in (t.id.casefold(), t.title.casefold()) for t in tasks)
            if not planned:
                result = retry_step('plan')
                if not result['ok']:
                    raise HefestoError(result['summary'], EXIT_BLOCKED)
                self._auto_update(op['id'], step='loop')
                if result.get('questions') or re.search(r'(?im)^.*(?:preguntas? (?:abiertas?|pendientes?)|necesito.*\?).*$', result['summary']):
                    return self._pause_auto(op, project, 'continue', result['summary'])
            self._auto_update(op['id'], step='loop')
        while True:
            check()
            tasks = roadmap.load_valid(root).tasks
            if any(t.marker == '!' for t in tasks):
                raise HefestoError('Circuit breaker: tarea bloqueada en el ROADMAP; requiere intervención humana.', EXIT_BLOCKED)
            pending = [t for t in tasks if t.marker != 'x']
            if not pending:
                done = sum(t.marker == 'x' for t in tasks)
                history = self.get(op['id']).get('history', [])
                result = _result(True, f'✅ Todo terminado en {project.id}\nTareas hechas: {done}\n'
                                 + '\n'.join(r['summary'][-700:] for r in history)[-3000:])
                result['tests'] = '\n'.join(r['tests'][-300:] for r in history)[-1500:]
                result['diff'] = gitops.out(root, 'log', '-5', '--oneline')
                result['branch'] = gitops.current_branch(root)
                try:
                    deploy = self.create('deploy', project, op['actor'], op['chat'], op['thread'],
                                         'Propuesta final del piloto')
                    if op['scope'].get('incident'):
                        result['summary'] += '\n🚀 ¿Despliego?'
                    result['summary'] += '\n' + self.describe(deploy)
                except HefestoError:
                    result['summary'] += '\nConfigura un destino antes de solicitar el despliegue.'
                return result
            if scope('trust', project)['verifies']:
                return self._pause_auto(op, project, 'trust', 'Aprueba los comandos verify nuevos para seguir.')
            before = _auto_fingerprint(root)
            result = invoke('run')
            history = self.get(op['id']).get('history', [])
            self._auto_update(op['id'], history=(history + [result])[-100:])
            check()
            environment_gate = (result.get('error_class') == 'environment'
                                and result.get('error_type') == 'gate')
            permission_needed = re.search(
                r'(?i)movimiento.*(?:sin aprobar|requiere)|hefesto approval|preguntas? (?:abiertas?|pendientes?)',
                result['summary'])
            if (result.get('questions') or permission_needed
                    or (not environment_gate and re.search(r'(?i)movimiento.*bloquead', result['summary']))):
                return self._pause_auto(op, project, 'continue', result['summary'])
            if not result['ok']:
                repair(result, 'run')
                continue
            after = _auto_fingerprint(root)
            if before == after:
                return self._pause_auto(op, project, 'continue', 'El ciclo no avanzó. Revisa el estado antes de seguir.')

    def _execute_assist(self, op: dict) -> dict:
        from hefesto import hermes_bridge

        if op['status'] != 'running' or self.get(op['id']) != op:
            raise HefestoError('Assist sin aprobación en ejecución.', EXIT_BLOCKED)
        self._validate(op)
        result = hermes_bridge.ask(op['instruction'], mode='accion', approved_operation=op['id'])
        return dict(zip(RESULT_KEYS, (result.ok, '', [str(p) for p in result.files], '',
                                     'No ejecutadas (asistencia).', guard.redact(result.text))))

    def _execute_clone(self, op: dict) -> dict:
        return self._execute_project(op)

    def _execute_project(self, op: dict) -> dict:
        if op['status'] != 'running' or self.get(op['id']) != op:
            raise HefestoError('Clonado sin aprobación en ejecución.', EXIT_BLOCKED)
        project = self._validate(op)
        if op['action'] == 'clone':
            # Reserva exclusiva: ni siquiera un directorio vacío existente se reutiliza.
            project.path.mkdir(exist_ok=False)
            try:
                proc = subprocess.run(['git', 'clone', '--', op['scope']['url'], str(project.path)],
                                      cwd=project.path.parent, shell=False, capture_output=True,
                                      text=True, timeout=300)
            except (OSError, subprocess.TimeoutExpired):
                raise HefestoError('No se pudo clonar: git o la red no están disponibles.', EXIT_INPUT) from None
            if proc.returncode != 0:
                raise HefestoError('git clone falló; el proyecto no se ha registrado. Revisa la red y el destino.', EXIT_INPUT)
            project = workspaces._register_clone(project, op, self)
        else:
            project = workspaces._register_folder(project, op, self)
        workspaces.bind(op['chat'], op['thread'], project.id)
        summary = f'Clonado y registrado: {project.id}.' if op['action'] == 'clone' else f'Registrado: {project.id}.'
        if op['scope']['editor']:
            summary += '\n' + workspaces.open_in_editor(project, op['scope']['editor'])[1]
        if op['instruction']:
            followup = self.create('auto', project, op['actor'], op['chat'], op['thread'], op['instruction'])
            summary += '\nEncargo pendiente de aprobación:\n' + self.describe(followup)
        tests = 'No ejecutadas (clonado).' if op['action'] == 'clone' else 'No ejecutadas (registrado).'
        return dict(zip(RESULT_KEYS, (True, '', [], '', tests, summary)))

    def recover(self) -> list[str]:
        with self._lock():
            data = self._read()
            recovered = []
            for op in data["operations"].values():
                if op["status"] == "running":
                    data['approved'].pop(op['id'], None)
                    op.update(status='paused' if op['action'] == 'auto' else 'failed',
                              result=_result(False, '⏸ Interrumpida; reanudación humana necesaria.'))
                    recovered.append(op["id"])
            util.atomic_write_json(self.path, data)
        for op_id in recovered:
            op = self.get(op_id)
            if op['action'] == 'auto':
                self._pause_auto(op, workspaces.resolve(op['project']), 'continue',
                                 'Reinicio: comprueba el último paso antes de seguir.')
        return recovered


def _result(ok: bool, summary: str) -> dict:
    return dict(zip(RESULT_KEYS, (ok, '', [], '', '', guard.redact(summary))))


def _auto_fingerprint(root: Path) -> tuple:
    current = state.load(root)
    return ([(t.id, t.marker) for t in roadmap.load_valid(root).tasks],
            current['status'], current.get('current_task_id'), current['attempts'], current.get('review'))


def verify_running(project_root: Path, op_id: str, action: str) -> dict:
    """Prueba de aprobación para las barreras de finish y deploy.

    Un parámetro no basta: la operación debe existir en el almacén, estar en curso (aprobada y no consumida por
    otra ejecución), ser de esta acción y de este proyecto, y su alcance no puede haber cambiado.
    """
    op = Store().get(op_id)
    project = workspaces.resolve(op["project"])
    if (op["status"] != "running" or op["action"] != action
            or project.path.resolve() != Path(project_root).resolve()
            or _digest(op["scope"]) != op["scope_sha256"]
            or _digest(scope(action, project, op["instruction"])) != op["scope_sha256"]):
        raise HefestoError("No hay una operación de Telegram aprobada y en curso para esta acción.", EXIT_BLOCKED)
    return op


def default_executor(op: dict) -> dict:
    from hefesto import acceptance

    project = workspaces.resolve(op["project"])
    root = project.path
    action = op["action"]
    if op["status"] != "running" or _digest(op["scope"]) != op["scope_sha256"]:
        raise HefestoError("Operación sin ejecutar aprobada.", EXIT_BLOCKED)
    summary, tests, ok = "", "No ejecutadas (operación administrativa).", True
    metadata: dict = {}
    if action == 'prepare' or (action == 'plan' and not (root / '.hefesto').is_dir()):
        initialized = (root / '.hefesto').is_dir()
        if not initialized and gitops.out(root, 'status', '--porcelain').strip():
            raise HefestoError('Guarda los cambios sin confirmar antes de preparar Hefesto.', EXIT_BLOCKED)
        # adopt no tiene -C ni --shared. init fija install_mode, que adopt conserva.
        commands = ([] if initialized else [['init', str(root), '--shared']]) + [['adopt', str(root)]]
        for args in commands:
            proc = subprocess.run([sys.executable, '-m', 'hefesto', *args], cwd=root,
                                  capture_output=True, text=True, encoding='utf-8', errors='replace',
                                  timeout=300, shell=False)
            if proc.returncode != 0:
                raise HefestoError('No se pudo preparar Hefesto: ' + guard.redact(proc.stdout + proc.stderr), EXIT_BLOCKED)
        if action == 'prepare':
            return _result(True, 'Hefesto preparado en modo compartido.')
    slug, info = _phase(root)
    branch = info["branch"]
    workdir = Path(info.get("workdir") or root)
    if action in ('finish', 'push', 'deploy') and not branch.startswith("hefesto/"):
        raise HefestoError("La rama debe ser hefesto/*.", EXIT_BLOCKED)
    # Finish puede retirar la rama y su worktree; captura el diff antes de integrarla.
    base = gitops.out(workdir, "rev-parse", "HEAD")
    diff_base = (gitops.main_branch(root, config.load(root)) if action in ("finish", "push", "deploy") else base)
    files = gitops.out(workdir, "diff", "--name-only", diff_base).splitlines()
    diff = gitops.out(workdir, "diff", "--stat", diff_base)
    util.append_jsonl(root / ".hefesto/logs/telegram.jsonl",
                      {"at": util.now_iso(), "operation": op["id"], "action": action, "channel": "telegram"})
    if action == "trust":
        expected = {entry["task"]: entry["sha256"] for entry in op["scope"]["verifies"]}
        approved = trust.approve_tasks(root, expected, channel="telegram")
        ok = set(approved) == set(expected)
        summary = "Verifies aprobados: " + ", ".join(approved)
    elif action in ("plan", "run"):
        instruction = op['instruction']
        if op['scope'].get('paths'):
            instruction += '\nLimita todos los cambios a estas rutas relativas: ' + ', '.join(op['scope']['paths'])
        args = (["run", "core", "--", instruction] if action == "plan" else
                ["loop", "--max-tasks", "1", "--max-turns", "6"])
        proc = subprocess.run([sys.executable, "-m", "hefesto", "-C", str(root), *args], cwd=workdir,
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=3600, shell=False)
        ok = proc.returncode == 0
        output = guard.redact(proc.stdout + proc.stderr)
        try:
            envelope = json.loads(output)
        except ValueError:
            envelope = {}
        if isinstance(envelope, dict):
            metadata = {key: envelope[key] for key in ('error_type', 'error_class') if envelope.get(key)}
            if envelope.get('success') is False:
                ok = False
        summary = readable(output)[-6000:]
        tests = summary if action == "run" else "No ejecutadas (planificación)."
        current = state.load(root)
        branch = current.get("branch") or branch
        workdir = Path(current.get("workdir") or workdir)
        files = gitops.out(workdir, "diff", "--name-only", base).splitlines()
        diff = gitops.out(workdir, "diff", "--stat", base)
    elif action in ("finish", "push"):
        code, summary = acceptance.finish(root, slug or None, pr=action == "push", yes=True,
                                          approved_operation=op["id"])
        ok = code == 0
        tests = summary
    elif action == "deploy":
        result = delivery.deploy(root, approved_operation=op["id"])
        ok = result.ok
        summary = result.status
        tests = f"Gates y despliegue: exit {result.exit_code}"
    else:
        raise HefestoError("Operación desconocida.", EXIT_INPUT)
    return {**dict(zip(RESULT_KEYS, (ok, branch, files, diff, tests, summary))), **metadata}
