"""Operaciones de Telegram: consentimiento acotado, persistencia y ejecución única."""

from __future__ import annotations

import hashlib
import hmac
import json
import inspect
import contextlib
import math
import os
import re
import secrets
import subprocess
import sys
import time
import textwrap
import unicodedata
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
SELF_REPAIR_WAIT_SECONDS = 1800
SELF_REPAIR_POLL_SECONDS = 5
SELF_REPAIR_COOLDOWN_SECONDS = 3600
_sleep = time.sleep


class _AutoPaused(Exception):
    def __init__(self, result: dict) -> None:
        super().__init__(result['summary'])
        self.result = result


_QUOTA_TEXT_RE = re.compile(r'(?i)ning[uú]n orquestador disponible|ning[uú]n proveedor[^\n]*tiene cuota|\bsin cuota\b')


def _is_quota_result(result: dict) -> bool:
    return (result.get('error_class') == 'quota'
            or result.get('error_type') in ('quota', 'rate_limit')
            or bool(_QUOTA_TEXT_RE.search(str(result.get('summary') or ''))))


def decision_request(summary: str) -> dict | None:
    """Recognize an explicit human choice without consulting a model."""
    text = guard.redact(readable(summary))
    lines = [re.sub(r'[*`#_]', '', line).strip(' -\t') for line in text.splitlines()
             if line.strip() and '|' not in line and not re.search(r'(?i)Omitidos \d+ enlaces', line)]
    clean = '\n'.join(lines)
    clean = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', clean)
    clean = re.sub(r'(?i)\s+(?=(?:sí|si|no|opción\s+[A-Z0-9]+)\s*(?:→|->))', '\n', clean)
    question = re.search(r'¿[^?]+\?', clean)
    if not question:
        return None
    pattern = r'(?im)^(sí|si|no|opción[ \t]+[A-Z0-9]+)\b[ \t]*(?:(?:→|->|:|[—–-])[ \t]*(.*)|$)'
    options = []
    for match in re.finditer(pattern, clean[question.end():]):
        label = match[1] + (': ' + match[2] if match[2] else '')
        if decision_key(match[1]) not in [decision_key(option.split(':', 1)[0]) for option in options]:
            options.append(label)
    # A compact explicit choice also names its options: "Decide: ¿nuevo o anterior?".
    if not options and re.search(r'(?i)(?:decide|necesito que decidas)\s*:\s*$', clean[:question.start()]):
        alternatives = [part.strip() for part in re.split(r'\s+o\s+', question[0][1:-1])]
        if len(alternatives) == 2 and all(0 < len(part.split()) <= 4 for part in alternatives):
            options = alternatives if decision_key(alternatives[0]) != decision_key(alternatives[1]) else []
    if len(options) < 2:
        return None
    prompt = ' '.join(question[0].split())
    prompt = prompt[:1] + prompt[1:2].upper() + prompt[2:]
    return {'question': prompt, 'options': options[:8]}


def decision_number(index: int) -> str:
    return str(index + 1) + '\ufe0f\u20e3'


def decision_key(text: str) -> str:
    return ''.join(c for c in unicodedata.normalize('NFKD', text.casefold())
                   if not unicodedata.combining(c)).strip()


def decision_choice(request: dict, text: str) -> str | None:
    """Resolve a number, the complete option or its unambiguous short name."""
    key = decision_key(text)
    matches = [option for index, option in enumerate(request['options'])
               if key in (str(index + 1), decision_key(option), decision_key(option.split(':', 1)[0]))]
    return matches[0] if len(matches) == 1 else None


def decision_doubt(text: str) -> bool:
    return bool(re.search(r'no veo|no (?:lo )?entiendo|(?:que|cuales).*opciones|'
                          r'opciones.*(?:no se ven|no veo)|[¿?]', decision_key(text)))


def decision_text(request: dict) -> str:
    options = '\n'.join(f'{decision_number(i)} {textwrap.shorten(option, 180, placeholder="…")}'
                        for i, option in enumerate(request['options']))
    return ('❓ Necesito que decidas\n' + request['question'] + '\n\n' + options
            + '\n\nPulsa una opción o escribe su número. Para otra decisión, pulsa ✍️ Otra cosa.')


def internal_failure(result: dict) -> bool:
    """Atribuye el fallo al orquestador, sin confundir permisos o tests del proyecto."""
    kinds = {str(result.get(key, '')).lower() for key in ('error_type', 'error_class')}
    if kinds & {'setup', 'auth', 'quota', 'rate_limit', 'authentication'}:
        return False
    text = '\n'.join(str(result.get(key) or '') for key in ('summary', 'error'))
    if re.search(r'(?i)traceback[\s\S]*(?<![\w.-])hefesto[\\/][\w.-]+\.py', text):
        return True
    if re.search(r'(?i)No se puede verificar el movimiento|Operación desconocida', text):
        return True
    if re.search(r'(?i)Movimiento bloqueado en[^\n]*[\\/\s]'
                 r'(?:build|\.dart_tool|node_modules|test_cache|intermediates|dist|\.cache|'
                 r'\.gradle|\.next|coverage|out|target|\.pytest_cache|__pycache__)(?:[\\/\s:]|$)', text):
        return True
    exceptions = {'keyerror', 'typeerror', 'attributeerror', 'runtimeerror', 'indexerror'}
    return bool(kinds & (exceptions | {'internal', 'orchestrator'}) or re.search(
        r'(?i)hefesto[^\n]*(?:KeyError|TypeError|AttributeError|excepción inesperada)|'
        r'(?:sin progreso|sin completar tareas)[^\n]*(?:entorno de Hefesto|orquestador)', text))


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


def auth_providers(result: dict) -> list[str]:
    """Recognize authentication failures and router skips without exposing raw output."""
    names = ('claude', 'codex', 'gemini')
    text = ' '.join(str(result.get(key, '')) for key in ('summary', 'error', 'reason'))
    auth = (result.get('error_type') == 'auth' or result.get('error_class') == 'auth'
            or re.search(r'(?i)inicia sesi[oó]n|login expired|not logged in|\bauth(?:entication|_error)?\b|'
                         r'error de autenticaci[oó]n', text))
    found = list(dict.fromkeys(p for p in result.get('login_providers', []) if p in names))
    if auth:
        provider = str(result.get('provider') or result.get('model_id') or '').split(':')[0]
        found += [p for p in names if p not in found and (p == provider or re.search(r'\b' + p + r'\b', text, re.I))]
        if not found:
            from hefesto import quota

            found = [p for p in names if quota.provider_state(p).get('status') == 'auth_error']
    for key in ('skipped', 'skipped_providers', 'attempts', 'delegations'):
        rows = result.get(key, [])
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    found += [p for p in auth_providers(row) if p not in found]
    return found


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
    if action == 'unblock':
        data = state.load(root)
        if data.get('status') != 'BLOCKED_NEED_ARCHITECT_REVIEW' or not data.get('current_task_id'):
            raise HefestoError('No hay ninguna tarea bloqueada en este proyecto.', util.EXIT_CONFLICT)
        return {'task': data['current_task_id'], 'instruction': instruction or 'Desbloqueada por el propietario desde Telegram'}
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
        self.pin_ttl = 30 * 60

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
        # Permite copiar el ID desde la alternativa parentética de Telegram.
        op_id = op_id.rstrip(')')
        if op_id not in data["operations"]:
            raise HefestoError("Operación desconocida.", EXIT_BLOCKED)
        return data["operations"][op_id]

    def get(self, op_id: str) -> dict:
        return self._get(self._read(), op_id)

    def list(self) -> list[dict]:
        return list(self._read()["operations"].values())

    scope = staticmethod(scope)

    def _expired(self, op: dict) -> bool:
        return op['expires_at'] is not None and self.clock() >= op['expires_at']

    @staticmethod
    def _ttl(op: dict) -> int | None:
        return None if op['expires_at'] is None else int(op['expires_at'] - op['created_at'])

    @staticmethod
    def _expires(now: float, ttl: int | None) -> float | None:
        if ttl is not None and (type(ttl) is not int or ttl < 0):
            raise HefestoError('La caducidad debe ser un entero no negativo o None.', EXIT_INPUT)
        return now + ttl if ttl else None

    @staticmethod
    def _insert(data: dict, op: dict, supersede: bool = False) -> None:
        # Replacing a proposal revokes any approval that has not started execution.
        for previous in data['operations'].values():
            if (supersede and previous['status'] == 'pending' and all(previous[key] == op[key]
                    for key in ('action', 'project', 'chat', 'thread', 'scope_sha256'))):
                previous.update(status='rejected', result={'summary': 'Sustituida por ' + op['id']})
                data['approved'].pop(previous['id'], None)
        data['operations'][op['id']] = op

    @staticmethod
    def _expire_stale_pending(data: dict, actor: int, chat: int, thread: int | None,
                              project_id: str | None, keep_id: str | None,
                              actions: tuple[str, ...] = ('continue',), parent_id: str | None = None) -> None:
        for previous in data['operations'].values():
            same_parent = parent_id is not None and previous.get('parent') == parent_id
            if (previous['id'] == keep_id or previous.get('status') != 'pending'
                    or (previous.get('action') not in actions and not same_parent)
                    or (previous.get('actor'), previous.get('chat'), previous.get('thread'),
                        previous.get('project')) != (actor, chat, thread, project_id)
                    or previous.get('repair_of') or previous.get('scope', {}).get('incident')):
                continue
            previous.update(status='expired', result={'summary': 'Sustituida por una operación más reciente'})
            data['approved'].pop(previous['id'], None)

    def create_assist(self, instruction: str, actor: int, chat: int, thread: int | None = None,
                      *, ttl: int | None = DEFAULT_TTL, supersede: bool = False) -> dict:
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
                                   _digest(exact), now, self._expires(now, ttl), 'pending', None)))
            self._insert(data, op, supersede)
            util.atomic_write_json(self.path, data)
        return op

    def create_clone(self, url: str, actor: int, chat: int, thread: int | None = None,
                     instruction: str = '', editor: str | None = None,
                     *, ttl: int | None = DEFAULT_TTL, supersede: bool = False) -> dict:
        return self._create_project_operation('clone', url, actor, chat, thread, instruction, editor, ttl, supersede)

    def create_register(self, path: Path, actor: int, chat: int, thread: int | None = None,
                        instruction: str = '', editor: str | None = None,
                        *, ttl: int | None = DEFAULT_TTL, supersede: bool = False) -> dict:
        return self._create_project_operation('register', path, actor, chat, thread, instruction, editor, ttl, supersede)

    def _create_project_operation(self, action: str, target: str | Path, actor: int, chat: int,
                                  thread: int | None, instruction: str, editor: str | None,
                                  ttl: int | None, supersede: bool) -> dict:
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
                                   _digest(exact), now, self._expires(now, ttl), 'pending', None)))
            self._insert(data, op, supersede)
            util.atomic_write_json(self.path, data)
        return op

    def create(self, action: str, project: workspaces.Project, actor: int, chat: int,
               thread: int | None = None, instruction: str = "", *, incident: dict | None = None,
               ttl: int | None = DEFAULT_TTL, supersede: bool = False,
               confirmed_brief: str = '', brief_revision: int = 0,
               planned_changes: dict | None = None, media: list[str] | None = None,
               resume: bool = False, debate: dict | None = None,
               expire_stale_pending: bool = False, expire_parent_id: str | None = None) -> dict:
        limits = project.paths
        project = workspaces.restrict(workspaces.resolve(project.id), limits)
        bound = workspaces.active(chat, thread)
        if incident is None and bound is not None and bound.id == project.id:
            project = workspaces.restrict(project, bound.paths)
        if "write" not in project.capabilities:
            raise HefestoError("Proyecto sin permiso de escritura.", EXIT_BLOCKED)
        exact = scope(action, project, instruction)
        if resume:
            if action != 'unblock':
                raise HefestoError('La continuación solo puede acompañar a unblock.', EXIT_INPUT)
            exact['resume'] = True
        if media:
            if action != 'auto':
                raise HefestoError('Los adjuntos requieren una operación auto.', EXIT_INPUT)
            exact['media'] = _media_scope(project, media)
        if confirmed_brief:
            if action != 'auto':
                raise HefestoError('El resumen confirmado requiere un piloto.', EXIT_INPUT)
            exact['confirmed_brief'] = confirmed_brief
        if debate is not None:
            if action != 'auto' or not confirmed_brief:
                raise HefestoError('El debate requiere una operaci\u00f3n auto con resumen confirmado.', EXIT_INPUT)
            self._validate_debate(debate)
            exact['debate'] = dict(debate)
        if planned_changes:
            if action != 'auto' or not confirmed_brief:
                raise HefestoError('El plan requiere un encargo confirmado.', EXIT_INPUT)
            exact['planned_changes'] = planned_changes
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
                                   _digest(exact), now, self._expires(now, ttl), "pending", None)))
            if expire_stale_pending and action not in ('repair_of', 'incident') and not exact.get('incident'):
                self._expire_stale_pending(data, actor, chat, thread, project.id, op_id,
                                           parent_id=expire_parent_id)
            if confirmed_brief:
                op['brief_revision'] = brief_revision
            self._insert(data, op, supersede)
            util.atomic_write_json(self.path, data)
        return op

    @staticmethod
    def describe(op: dict) -> str:
        if op['action'] == 'unblock':
            text = f"🔓 Desbloquear {op['scope']['task']} en {op['project']}"
            if op['scope'].get('resume'):
                text += ' y continuar el ROADMAP'
            return (text + f"\nPulsa ✅ Adelante o ❌ Cancelar, o responde sí/no.\n"
                    f"También puedes aprobar con /approve {op['id']}")
        if op['action'] == 'auto' and op['scope'].get('confirmed_brief'):
            debate = op['scope'].get('debate')
            if debate:
                project = guard.redact(str(op.get('project') or 'proyecto'))
                participants = ', '.join(guard.redact(str(x)) for x in debate['participants']) or 'sin datos'
                skipped = '\nExpertos omitidos por cuota: ' + ', '.join(
                    guard.redact(str(x.get('provider', 'experto'))) for x in debate['skipped']) if debate['skipped'] else ''
                nuances = ('\n\nMatices para el propietario:\n' + guard.redact(debate['nuances'])) if debate['nuances'] else ''
                minutes = ('\nActa: ' + guard.redact(debate['markdown_path'])) if debate.get('markdown_path') else ''
                return guard.redact(
                    f"🧠 Plan final consensuado — {project}\n"
                    f"Expertos participantes: {participants}\nRondas: {debate['rounds']}\n"
                    f"Consenso: {debate['consensus']}{skipped}\n\n"
                    f"Plan final:\n{op['scope']['confirmed_brief']}{nuances}{minutes}\n\n"
                    f"Pulsa ✅ Aceptar, ✏️ Cambiar o ❌ Rechazar.\n/approve {op['id']}"
                )
            if op['scope'].get('planned_changes'):
                return ('📋 Estos son los cambios planificados\n'
                        + guard.redact(op['scope']['planned_changes']['summary'])
                        + '\n\nPulsa ✅ Adelante o ✏️ Corregir.'
                        + '\nAl aprobar, completaré todas estas tareas sin más preguntas.'
                        + f"\nTambién puedes aprobar con /approve {op['id']}")
            text = ('📝 Esto es lo que he entendido\n' + guard.redact(op['scope']['confirmed_brief'])
                    + '\n\nPulsa ✅ Adelante o ✏️ Corregir.'
                    + '\nAl aprobar, planificaré y completaré este encargo.'
                    + f"\nTambién puedes aprobar con /approve {op['id']}")
            if re.search(r'(?i)anim|movimiento|efectos?|transici[oó]n|confeti', op['scope']['confirmed_brief']):
                text += ('\nEl movimiento requiere permiso expreso: al confirmar el encargo '
                         'autorizas el movimiento que has solicitado en él.')
            return text
        expiry = 'Sin caducidad'
        if op['expires_at'] is not None:
            expires = (datetime(1970, 1, 1, tzinfo=timezone.utc)
                       + timedelta(seconds=op['expires_at'])).astimezone()
            remaining = max(0, math.ceil((op['expires_at'] - time.time()) / 60))
            expiry = f"Caduca a las {expires.strftime('%H:%M')} (en {remaining} min)"
        if op.get('decision_request'):
            return decision_text(op['decision_request']) + '\n' + expiry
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
                f"{expiry}\n"
                "Pulsa ✅ Adelante o ❌ Cancelar, o responde sí/no."
                + ("\nAl aprobar te pediré el PIN." if needs_pin(op) else ""))
        if any(word in op["instruction"].lower() for word in ("anim", "movimiento", "vídeo", "video", "motion", "3d")):
            text += "\nEl movimiento requiere permiso expreso; esta operación no lo autoriza."
        if op['action'] == 'auto':
            text += '\nPiloto automático: preparar, planificar y ejecutar el ROADMAP; después proponer desplegar con PIN.'
        project_path = op['scope'].get('project_path')
        if op['action'] in ('plan', 'auto') and project_path and not (Path(project_path) / '.hefesto').is_dir():
            text += '\nAl aprobar se preparará Hefesto en el proyecto (modo compartido). Guarda los cambios antes.'
        text += f"\no escribe: /approve {op['id']}" + (" PIN" if needs_pin(op) else "")
        return guard.redact(text)

    @staticmethod
    def _validate_debate(debate: dict) -> None:
        required = {'debate_id', 'rounds', 'consensus', 'participants', 'skipped', 'nuances',
                    'markdown_path', 'topic'}
        if (not isinstance(debate, dict) or set(debate) != required
                or not isinstance(debate['debate_id'], str) or not debate['debate_id']
                or type(debate['rounds']) is not int or not 1 <= debate['rounds'] <= 3
                or debate['consensus'] not in ('unanimous', 'majority')
                or not isinstance(debate['participants'], list)
                or not all(isinstance(value, str) for value in debate['participants'])
                or not isinstance(debate['skipped'], list)
                or not all(isinstance(value, dict) and isinstance(value.get('provider'), str)
                           and isinstance(value.get('reason'), str) for value in debate['skipped'])
                or not isinstance(debate['nuances'], str) or not isinstance(debate['topic'], str)
                or (debate['markdown_path'] is not None and not isinstance(debate['markdown_path'], str))):
            raise HefestoError('Metadatos de debate no v\u00e1lidos.', EXIT_INPUT)

    def _validate(self, op: dict) -> workspaces.Project | None:
        if op.get('parent'):
            parent = self.get(op['parent'])
            if parent['scope'].get('incident'):
                self._validate(parent)
        if op['action'] == 'assist':
            if (self._expired(op) or op['project'] is not None
                    or op['scope'] != {'instruction': op['instruction']}
                    or _digest(op['scope']) != op['scope_sha256']):
                raise HefestoError('El alcance de assist ha cambiado o ha caducado.', EXIT_BLOCKED)
            return None
        if op['action'] in ('clone', 'register'):
            project = (workspaces.clone_target(op['scope']['url']) if op['action'] == 'clone' else
                       workspaces.register_target(Path(op['scope']['destination'])))
            if (self._expired(op) or _digest(op['scope']) != op['scope_sha256']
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
        if self._expired(op) and not (op['action'] == 'auto' and op['status'] == 'running'):
            raise HefestoError("Operación caducada.", EXIT_BLOCKED)
        expected = scope(op['action'], project, op['instruction'])
        if op['action'] == 'unblock' and op['scope'].get('resume'):
            expected['resume'] = True
        if op['scope'].get('media'):
            if op['action'] != 'auto':
                raise HefestoError('Adjuntos fuera de una operación auto.', EXIT_BLOCKED)
            expected['media'] = _media_scope(project, [item['path'] for item in op['scope']['media']])
        if op['action'] == 'auto' and op['scope'].get('confirmed_brief'):
            expected['confirmed_brief'] = op['scope']['confirmed_brief']
            plan = op['scope'].get('planned_changes')
            if plan:
                expected['planned_changes'] = plan
                current_tasks = roadmap.load_valid(project.path).by_id()
                for item in plan['tasks']:
                    task = current_tasks.get(item['id'])
                    if (task is None or task.title != item['title'] or task.phase != item['phase']
                            or task.fields != item['fields']
                            or (op['status'] == 'pending' and task.marker != ' ')):
                        raise HefestoError('El plan ha cambiado; crea otra propuesta.', EXIT_BLOCKED)
        if op['scope'].get('debate') is not None:
            if op['action'] != 'auto' or not op['scope'].get('confirmed_brief'):
                raise HefestoError('El debate requiere una operaci\u00f3n auto.', EXIT_BLOCKED)
            self._validate_debate(op['scope']['debate'])
            expected['debate'] = op['scope']['debate']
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
        op_id = op_id.rstrip(')')
        with self._lock():
            data = self._read()
            op = self._get(data, op_id)
            if (((actor != op['actor'] and not authorized) or (chat, thread) != (op['chat'], op['thread']))
                    or op['status'] != 'pending' or op_id in data['approved']):
                raise HefestoError('Operación no permitida.', EXIT_BLOCKED)
            if self._expired(op):
                op['status'] = 'expired'
                util.atomic_write_json(self.path, data)
                raise HefestoError('Operación caducada.', EXIT_BLOCKED)
            self._validate(op)
            return op

    def pending(self, actor: int, chat: int, thread: int | None = None) -> list[dict]:
        return [op for op in self.list()
                if (op['actor'], op['chat'], op['thread']) == (actor, chat, thread)
                and op['status'] == 'pending' and not self._expired(op)]

    def expire_stale_pending(self, actor: int, chat: int, thread: int | None,
                             project_id: str, keep_id: str) -> None:
        with self._lock():
            data = self._read()
            self._expire_stale_pending(data, actor, chat, thread, project_id, keep_id)
            util.atomic_write_json(self.path, data)

    def approve(self, op_id: str, actor: int, chat: int, thread: int | None = None,
                pin: str | None = None, *, authorized: bool = False) -> dict:
        op_id = op_id.rstrip(')')
        with self._lock():
            data = self._read()
            op = self._get(data, op_id)
            if ((actor != op['actor'] and not authorized) or (chat, thread) != (op['chat'], op['thread']) or
                    op["status"] != "pending" or op_id in data["approved"]):
                raise HefestoError("Aprobación no permitida.", EXIT_BLOCKED)
            if self._expired(op):
                op["status"] = "expired"
                util.atomic_write_json(self.path, data)
                raise HefestoError("Operación caducada.", EXIT_BLOCKED)
            self._validate(op)
            if op.get('decision_request') and not op.get('user_decision'):
                raise HefestoError('Elige una opción o escribe tu decisión.', EXIT_BLOCKED)
            if needs_pin(op) and not check_pin(pin):
                raise HefestoError("Se necesita un PIN válido.", EXIT_BLOCKED)
            if 'incident' in op['scope']:
                project = workspaces.restrict(workspaces.resolve(op['project']), op['scope'].get('paths', ()))
                telegram_incidents.validate(op, project).claim(op['scope']['incident']['number'], 'aprobada', op_id)
            data["approved"][op_id] = _digest(op)
            util.atomic_write_json(self.path, data)
            return op

    def reject(self, op_id: str, actor: int, *, authorized: bool = False) -> dict:
        op_id = op_id.rstrip(')')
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
            with self._execution_slot(saved, project):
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
        except _AutoPaused as exc:
            result = exc.result
        except Exception as exc:
            result = dict(zip(RESULT_KEYS, (False, "", [], "", "", guard.redact(str(exc)))))
            if not isinstance(exc, HefestoError):
                result['error_type'] = type(exc).__name__
                result['error_class'] = 'internal'
            pause = self.request_self_repair(self.get(saved['id']), result) if saved['action'] == 'auto' else None
            if pause:
                result = pause
            elif not saved['scope'].get('paths') and saved['action'] == 'auto' and not saved.get('repair_of') and ('Circuit breaker' in str(exc)
                                             or self.get(saved['id']).get('repairs', 0) >= AUTO_MAX_REPAIRS):
                proj = workspaces.resolve(saved['project'])
                blocked = None
                if 'Circuit breaker' in str(exc) and proj is not None and (proj.path / '.hefesto').is_dir():
                    try:
                        current = state.load(proj.path)
                    except (HefestoError, OSError, ValueError):
                        current = None
                    if current and current.get('status') == 'BLOCKED_NEED_ARCHITECT_REVIEW' and current.get('current_task_id'):
                        blocked = current
                if blocked:
                    retry = self.create('unblock', proj, saved['actor'], saved['chat'], saved['thread'],
                                        'Desbloqueada por el propietario desde Telegram', resume=True,
                                        supersede=True, ttl=self._ttl(saved))
                else:
                    retry = self.create('auto', proj, saved['actor'], saved['chat'],
                                        saved['thread'], saved['instruction'], ttl=self._ttl(saved))
                with self._lock():
                    data = self._read()
                    data['operations'][retry['id']]['retry_of'] = saved['id']
                    util.atomic_write_json(self.path, data)
                reason = ''
                if blocked:
                    history = blocked.get('error_history')
                    latest = history[-1] if isinstance(history, list) and history else None
                    if isinstance(latest, dict):
                        reason = latest.get('error') or latest.get('message') or ''
                    elif isinstance(latest, str):
                        reason = latest
                    if not reason:
                        failure = blocked.get('last_failure')
                        if isinstance(failure, str):
                            reason = failure
                        elif isinstance(failure, dict):
                            reason = failure.get('error') or failure.get('message') or ''
                    reason = guard.redact(str(reason)).replace('\r', ' ').replace('\n', ' ').strip()[:280]
                result['summary'] = ('❌ No he podido corregirlo solo: ' + readable(str(exc))
                                     + ('\nMotivo: ' + readable(reason) if reason else '')
                                     + '\n' + self.describe(retry))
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

    @contextlib.contextmanager
    def _execution_slot(self, op: dict, project: workspaces.Project | None):
        if not op.get('repair_of') or project is None:
            with workspaces.write_slot(project) if project is not None else contextlib.nullcontext():
                yield
            return
        deadline = self.clock() + SELF_REPAIR_WAIT_SECONDS
        while True:
            self._validate(self.get(op['id']))
            current = state.load(project.path)
            slot = workspaces.write_slot(project)
            if current['status'] in ('IDLE', 'COMPLETED'):
                try:
                    slot.acquire()
                except HefestoError as exc:
                    if exc.code != util.EXIT_CONFLICT:
                        raise
                else:
                    # Keep the reservation after checking: probing then releasing races another worker.
                    try:
                        current = state.load(project.path)
                        if current['status'] in ('IDLE', 'COMPLETED'):
                            yield
                            return
                    finally:
                        slot.release()
            if self.clock() >= deadline:
                busy = current.get('current_task_id') or 'otra operación'
                raise _AutoPaused({**_result(False, f'Hefesto está ocupado con {busy}; reparo cuando termine'),
                                   'paused': True})
            _sleep(min(SELF_REPAIR_POLL_SECONDS, max(0, deadline - self.clock())))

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

    def request_self_repair(self, op: dict, result: dict) -> dict | None:
        if op.get('repair_of') or not internal_failure(result):
            return None
        project = next((p for p in workspaces.list_projects()
                        if (p.path / 'hefesto/cli.py').is_file()
                        and (p.path / 'hefesto/telegram.py').is_file()), None)
        if project is None:
            return None
        # Serialize reservations as well as executions across all project workers.
        with Lock(self.path.with_suffix('.selfrepair.lock')):
            original = self.get(op['id'])
            error = guard.redact(str(result.get('summary', '')) + '\n' + str(result.get('error', '')))
            fingerprint = _digest([decision_key(op['project']), ' '.join(decision_key(error).split())])
            if any(item.get('repair_fingerprint') == fingerprint
                   and self.clock() - item['created_at'] < SELF_REPAIR_COOLDOWN_SECONDS
                   for item in self.list()):
                return self._pause_auto(op, workspaces.resolve(op['project']), 'continue',
                                        'Este error ya lanzó una autorreparación en la última hora.')
            if original.get('self_repairs', 0) >= 2:
                return self._pause_auto(op, workspaces.resolve(op['project']), 'continue',
                                        'Límite de dos autorreparaciones alcanzado.')
            if any(item.get('repair_of') and item['status'] in ('pending', 'running', 'paused')
                   for item in self.list()):
                return self._pause_auto(op, workspaces.resolve(op['project']), 'continue',
                                        'Ya hay una autorreparación de Hefesto en curso.')
            error = error[:1500]
            instruction = (f'Autorreparación de Hefesto. Error en el proyecto {op["project"]}, '
                           f'operación {op["id"]}, run {result.get("run_id", "desconocido")}: {error}. '
                           'Añade al ROADMAP una tarea mínima que corrija la causa con su test de regresión, '
                           'sin modificar tests de contrato, sin debilitar la seguridad ni los gates, y complétala. '
                           'Usa el ciclo normal plan, run, review, done con verify en una rama hefesto/*. '
                           'Trabaja únicamente la tarea nueva que has creado; nunca falles, revises ni cierres '
                           'tareas preexistentes o creadas por otro orquestador. '
                           'No ejecutes finish, push ni deploy.')
            child = self.create('auto', project, op['actor'], op['chat'], op['thread'], instruction, ttl=0,
                                confirmed_brief=('• ' + instruction if op['scope'].get('confirmed_brief') else ''))
            with self._lock():
                data = self._read()
                child = data['operations'][child['id']]
                child['repair_of'] = op['id']
                child['repair_fingerprint'] = fingerprint
                parent = data['operations'][op['id']]
                parent.update(step='awaiting_self_repair', repair_step=parent.get('repair_step', parent.get('step', 'plan')),
                              waiting_for=child['id'], self_repairs=parent.get('self_repairs', 0) + 1)
                util.atomic_write_json(self.path, data)
            automatic = bool(op['scope'].get('confirmed_brief')) or config.autonomy().get('self_repair') is True
            if automatic:
                child = self.approve(child['id'], child['actor'], child['chat'], child['thread'])
            self._repair_audit(child, 'approved' if automatic else 'proposed')
            return {**_result(False, '🔧 El fallo es de Hefesto, lo arreglo yo\n' + self.describe(child)),
                    'paused': True}

    def retry_self_repair(self, failed: dict) -> dict | None:
        with Lock(self.path.with_suffix('.selfrepair.lock')):
            parent = self.get(failed['repair_of'])
            if parent.get('waiting_for') != failed['id']:
                return None
            if failed.get('repair_fingerprint') and any(
                    item.get('repair_fingerprint') == failed['repair_fingerprint']
                    and self.clock() - item['created_at'] < SELF_REPAIR_COOLDOWN_SECONDS
                    for item in self.list()):
                self._pause_auto(parent, workspaces.resolve(parent['project']), 'continue',
                                 'Este error ya lanzó una autorreparación en la última hora.')
                return self.get(self.get(parent['id'])['waiting_for'])
            if parent.get('self_repairs', 0) >= 2 or any(
                    item.get('repair_of') and item['status'] in ('pending', 'running', 'paused')
                    for item in self.list()):
                self._pause_auto(parent, workspaces.resolve(parent['project']), 'continue',
                                 'Límite de dos autorreparaciones alcanzado. Revisa el error para continuar.')
                return self.get(self.get(parent['id'])['waiting_for'])
            retry = self.create('auto', workspaces.resolve(failed['project']), failed['actor'],
                                failed['chat'], failed['thread'], failed['instruction'], ttl=0)
            with self._lock():
                data = self._read()
                retry = data['operations'][retry['id']]
                retry.update(repair_of=parent['id'], retry_of=failed['id'])
                if failed.get('repair_fingerprint'):
                    retry['repair_fingerprint'] = failed['repair_fingerprint']
                data['operations'][parent['id']].update(waiting_for=retry['id'],
                                                       self_repairs=parent.get('self_repairs', 0) + 1)
                util.atomic_write_json(self.path, data)
            self._repair_audit(retry, 'retry_proposed')
            return retry

    @staticmethod
    def _repair_audit(op: dict, event: str) -> None:
        util.append_jsonl(util.state_home() / 'telegram-audit.jsonl',
                          {'at': util.now_iso(), 'actor': 'hefesto-autonomy', 'event': event,
                           'operation': op['id'], 'original': op.get('repair_of')})

    def resume_self_repairs(self) -> list[dict]:
        resumed = []
        with self._lock():
            data = self._read()
            for parent in data['operations'].values():
                child = data['operations'].get(parent.get('waiting_for'), {})
                if (parent['status'] == 'paused' and parent.get('step') == 'awaiting_self_repair'
                        and child.get('status') == 'done' and child.get('repair_of') == parent['id']):
                    parent.update(status='pending', step=parent.get('repair_step', 'loop'), waiting_for=None)
                    data['approved'][parent['id']] = _digest(parent)
                    resumed.append(dict(parent))
            util.atomic_write_json(self.path, data)
        for parent in resumed:
            self._repair_audit(parent, 'resumed')
        return resumed

    def resume_login(self, op_id: str, provider: str, actor: int) -> dict:
        """Reuse the original approval only after a matching authentication pause."""
        with self._lock():
            data = self._read()
            saved = self._get(data, op_id)
            if (saved['actor'] != actor or saved['status'] not in ('failed', 'paused')
                    or provider not in auth_providers(saved.get('result') or {})):
                raise HefestoError('La operación no espera este inicio de sesión.')
            candidate = {**saved, 'status': 'running'}
            self._validate(candidate)
            saved.update(status='running', result=None)
            data['approved'][op_id] = _digest(saved)
            util.atomic_write_json(self.path, data)
            return dict(saved)

    def _auto_update(self, op_id: str, **values: Any) -> dict:
        with self._lock():
            data = self._read()
            op = self._get(data, op_id)
            if op['status'] != 'running':
                raise HefestoError('Piloto interrumpido; requiere reanudación humana.', EXIT_BLOCKED)
            op.update(values)
            util.atomic_write_json(self.path, data)
            return dict(op)

    def _pause_auto(self, op: dict, project: workspaces.Project, action: str, reason: str,
                    *, keep_instruction: bool = False) -> dict:
        request = decision_request(reason)
        child_instruction = reason if (request or keep_instruction or action != 'continue') else (
            'Revisa el estado y aprueba para continuar.')
        child = self.create(action, project, op['actor'], op['chat'], op['thread'], child_instruction,
                            ttl=self._ttl(op), expire_stale_pending=True, expire_parent_id=op['id'])
        with self._lock():
            data = self._read()
            data['operations'][child['id']]['parent'] = op['id']
            if request:
                data['operations'][child['id']]['decision_request'] = request
            previous = self._get(data, op['id']).get('last_result') or {}
            if previous.get('error_class') == 'setup':
                data['operations'][child['id']]['error_class'] = 'setup'
            if previous.get('claude_untrusted'):
                data['operations'][child['id']]['claude_untrusted'] = True
            self._get(data, op['id'])['waiting_for'] = child['id']
            util.atomic_write_json(self.path, data)
        previous = self.get(op['id']).get('last_result') or _result(False, '')
        child = self.get(child['id'])
        if child.get('decision_request'):
            return {**_result(False, '⏸ ' + self.describe(child)), 'paused': True}
        return {**previous, 'ok': False, 'paused': True,
                'summary': previous['summary'][-1000:] + '\n⏸ Piloto pausado. ' + reason + '\n' + self.describe(child)}

    def answer_decision(self, op_id: str, answer: str, actor: int, chat: int,
                        thread: int | None, *, authorized: bool = False, confirmed: bool = False) -> dict:
        op_id = op_id.rstrip(')')
        pending = self.check_pending(op_id, actor, chat, thread, authorized=authorized)
        answer = guard.redact(answer.strip())[:2000]
        if not pending.get('decision_request') or pending.get('user_decision') or not answer:
            raise HefestoError('Falta una decisión pendiente o una respuesta.', EXIT_BLOCKED)
        choice = decision_choice(pending['decision_request'], answer)
        if not choice and (not confirmed or pending.get('decision_draft') != answer or decision_doubt(answer)):
            raise HefestoError('Elige una opción o confirma tu decisión personalizada.', EXIT_BLOCKED)
        answer = choice or answer
        with self._lock():
            data = self._read()
            saved = self._get(data, op_id)
            if saved != pending or op_id in data['approved'] or self._expired(saved):
                raise HefestoError('La decisión ha cambiado o ha caducado.', EXIT_BLOCKED)
            saved['user_decision'] = answer
            saved['instruction'] = (f'Decisión del propietario: {answer}. '
                                    'Regístrala en .hefesto/DECISIONS.md y continúa el ROADMAP.')
            project = workspaces.restrict(workspaces.resolve(saved['project']), saved['scope'].get('paths', ()))
            saved['scope'] = scope('continue', project, saved['instruction'])
            saved['scope_sha256'] = _digest(saved['scope'])
            util.atomic_write_json(self.path, data)
            return dict(saved)

    def draft_decision(self, op_id: str, actor: int, chat: int, thread: int | None,
                       text: str = '', *, authorized: bool = False) -> dict:
        """Keep a custom answer pending until the same conversation confirms it."""
        pending = self.check_pending(op_id, actor, chat, thread, authorized=authorized)
        if not pending.get('decision_request') or pending.get('user_decision'):
            raise HefestoError('Falta una decisión pendiente.', EXIT_BLOCKED)
        with self._lock():
            data = self._read()
            saved = self._get(data, op_id)
            if saved != pending or self._expired(saved) or op_id in data['approved']:
                raise HefestoError('La decisión ha cambiado o ha caducado.', EXIT_BLOCKED)
            saved['decision_draft'] = guard.redact(text.strip())[:2000]
            util.atomic_write_json(self.path, data)
            return dict(saved)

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
            if stored.get('user_decision'):
                parent['instruction'] += '\n\n' + stored['instruction']
                parent['scope']['instruction'] = parent['instruction']
                parent['scope_sha256'] = _digest(parent['scope'])
                parent['step'] = 'plan'
                parent.setdefault('decisions', []).append(stored['user_decision'])
            data['approved'][parent['id']] = _digest(parent)
            util.atomic_write_json(self.path, data)
            return dict(parent)

    def expire_auto_decisions(self) -> list[dict]:
        """Expire pending decisions once; callers notify the original conversation."""
        expired = []
        with self._lock():
            data = self._read()
            for child in data['operations'].values():
                if child.get('parent') and child['status'] == 'pending' and self._expired(child):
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
        if waiting and waiting['status'] == 'pending' and not self._expired(waiting):
            return waiting
        if waiting and waiting.get('decision_request'):
            self._pause_auto(op, project, 'continue', waiting['instruction'])
            return self.get(self.get(op['id'])['waiting_for'])
        action = 'trust' if (project.path / '.hefesto').is_dir() and scope('trust', project)['verifies'] else 'continue'
        self._pause_auto(op, project, action, 'Revisa el estado y aprueba para continuar el piloto.')
        return self.get(self.get(op['id'])['waiting_for'])

    def _execute_auto(self, op: dict, executor: Callable[[dict], dict],
                      notify: Callable[[str], None] | None = None) -> dict:
        project = workspaces.restrict(workspaces.resolve(op['project']), op['scope'].get('paths', ()))
        root = project.path
        confirmed = bool(op['scope'].get('confirmed_brief'))
        plan = op['scope'].get('planned_changes')
        planned_ids = {item['id'] for item in plan['tasks']} if plan else None
        deferred: dict[str, str] = {}

        def defer(task_id: str, reason: str) -> None:
            reason = guard.redact(reason)
            previous = deferred.get(task_id, '')
            deferred[task_id] = previous + '; ' + reason if previous and reason not in previous else previous or reason
            self._auto_update(op['id'], deferred=dict(deferred))

        def finish_deferred(tasks: list[roadmap.Task]) -> dict:
            # Permissions are offered only after all executable work has finished.
            saved = self.get(op['id'])
            history = saved.get('history', [])
            latest = saved.get('last_result') or {}
            result = _result(True, f'Tareas hechas: {sum(t.marker == "x" for t in tasks)}\n'
                             + 'Trabajo ejecutable terminado. Pendientes de aprobación:\n'
                             + '\n'.join(f'{key}: {value}' for key, value in deferred.items()))
            result['tests'] = '\n'.join(r['tests'][-300:] for r in history)[-1500:] or latest.get('tests', '')
            result['files'] = latest.get('files', [])
            result['branch'] = latest.get('branch') or gitops.current_branch(root)
            result['diff'] = latest.get('diff') or gitops.out(root, 'log', '-5', '--oneline')
            if any('verify sin aprobar' in reason for reason in deferred.values()):
                child = self.create('trust', project, op['actor'], op['chat'], op['thread'],
                                    'Aprobar verificaciones pendientes del resumen final', ttl=self._ttl(op),
                                    expire_stale_pending=True)
                # Retain the legacy proposal reference without pausing or linking a resume.
                self._auto_update(op['id'], waiting_for=child['id'])
                result['summary'] += '\n' + self.describe(child)
            motion = [t for t in tasks if 'movimiento no pedido' in deferred.get(t.id, '')]
            if motion:
                brief = 'Autorizar animaciones y movimiento en: ' + ', '.join(
                    f'{t.id} ({", ".join(t.files)})' for t in motion)
                child = self.create('auto', project, op['actor'], op['chat'], op['thread'],
                                    op['instruction'], ttl=self._ttl(op), confirmed_brief=brief,
                                    expire_stale_pending=True)
                result['summary'] += '\n' + self.describe(child)
            return result

        def audit_approval(kind: str, **details: Any) -> None:
            util.append_jsonl(util.state_home() / 'telegram-audit.jsonl',
                              {'at': util.now_iso(), 'event': 'auto_approval', 'kind': kind,
                               'operation': op['id'], 'actor': op['actor'], **details})

        def requests_motion(text: str) -> bool:
            words = r'(?:animaci[oó]n(?:es)?|efectos?|transici[oó]n(?:es)?|movimiento|confeti)'
            return bool(re.search(r'(?i)\b' + words + r'\b', text) and not re.search(
                r'(?i)\b(?:sin|evita(?:r)?|quita(?:r)?|elimina(?:r)?|no\s+(?:a[nñ]adas?|incluyas?|uses?|quiero))'
                r'\s+(?:(?:las?|los?|ning[uú]n(?:a|os|as)?|nuev[oa]s?)\s+)?' + words + r'\b', text))

        def approve_motion() -> bool:
            from hefesto import approval

            brief = op['scope'].get('confirmed_brief', '')
            if not confirmed or not requests_motion(brief):
                return False
            check()
            current = state.load(root)
            task = roadmap.load_valid(root).get(current.get('current_task_id'))
            if task is None or task.kind not in approval.KINDS:
                return False
            workdir = Path(current.get('workdir') or root)
            findings = approval.motion_findings(root, workdir, current.get('task_base') or 'HEAD',
                                                'checkpoint', preexisting=approval.load_motion_baseline(root, task.id))
            changed = False
            for finding in findings:
                path, effect, fingerprint = (finding[key] for key in ('path', 'effect', 'fingerprint'))
                if (not workspaces.path_allowed(project, path, task.files)
                        or not workspaces.path_allowed(project, path, project.paths)):
                    continue
                if approval.find(root, path, task.kind, effect, fingerprint):
                    continue
                description = 'Pedido en el encargo confirmado: ' + ' '.join(brief.split())[:240]
                proposal = approval.propose(root, path, task.kind, effect, description)
                with approval._gateway_confirmation(op['actor'], brief, fingerprint, proposal):
                    record = approval.approve(root, proposal['id'])
                audit_approval('motion', path=path, effect=effect, fingerprint=fingerprint,
                               approval=record['id'], sha256=record['sha256'])
                changed = True
            return changed

        def needs_decision(summary: str) -> bool:
            return bool(decision_request(summary)) and (not confirmed or bool(re.search(
                r'(?i)borr\w*|eliminar\s+datos|despleg\w*|deploy|public\w*|producci[oó]n|'
                r'contraseñas?|datos\s+de\s+usuarios|push|fuera\s+del\s+alcance|ampliar\s+el\s+alcance', summary)))

        def check() -> None:
            current = self.get(op['id'])
            if current['status'] != 'running':
                raise HefestoError('Piloto interrumpido; requiere reanudación humana.', EXIT_BLOCKED)
            self._validate(current)
            if op.get('repair_of') and current.get('repair_tasks') is not None:
                active = state.load(root).get('current_task_id')
                if active and active not in current['repair_tasks']:
                    raise _AutoPaused({**_result(False, f'Hefesto está ocupado con {active}; reparo cuando termine'),
                                       'paused': True})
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
            if action == 'run' and confirmed and not requests_motion(op['scope']['confirmed_brief']):
                call['auto_fix_motion'] = True
            elif action == 'run' and confirmed and requests_motion(op['scope']['confirmed_brief']):
                call['motion_authorized'] = True
            if op.get('repair_of'):
                call['instruction'] += ('\nAñade y trabaja únicamente tu propia tarea nueva. Nunca falles, '
                                        'revises ni cierres tareas preexistentes o de otro orquestador.')
            if confirmed:
                call['confirmed_brief'] = True
                call['instruction'] += ('\nAlcance confirmado:\n' + op['scope']['confirmed_brief']
                    + '\nEl propietario ya confirmó este alcance. No hagas preguntas: decide con tu mejor '
                    'criterio, registra la decisión en .hefesto/DECISIONS.md y sigue. Solo pregunta si hace '
                    'falta borrar datos, desplegar, publicar o salir del alcance.')
                if deferred and action == 'run':
                    call['instruction'] += ('\nNo ejecutes ni marques como completadas las tareas aplazadas: '
                                            + ', '.join(deferred)
                                            + '. Ejecuta solo tareas independientes con verify aprobado.')
                    current_roadmap = roadmap.load_valid(root)
                    call['eligible_tasks'] = [t.id for t in current_roadmap.tasks
                                              if t.marker != 'x' and t.id not in deferred
                                              and not roadmap.dependencies_done(current_roadmap, t)]
                    call['instruction'] += '\nTareas ejecutables en este turno: ' + ', '.join(call['eligible_tasks'])
            if planned_ids is not None and action == 'run':
                current_roadmap = roadmap.load_valid(root)
                call['eligible_tasks'] = [t.id for t in current_roadmap.tasks
                                          if t.id in planned_ids and t.marker != 'x' and t.id not in deferred
                                          and not roadmap.dependencies_done(current_roadmap, t)]
                if not call['eligible_tasks']:
                    raise HefestoError('El plan espera dependencias fuera del alcance aprobado.', EXIT_BLOCKED)
                call['instruction'] += ('\nEjecuta exclusivamente las tareas del plan aprobado: '
                                        + ', '.join(call['eligible_tasks'])
                                        + '. No planifiques ni añadas tareas nuevas.')
            if op.get('repair_of') and call.get('repair_tasks') is not None and action == 'run':
                allowed = call['repair_tasks']
                call['eligible_tasks'] = [key for key in call.get('eligible_tasks', allowed) if key in allowed]
                call['instruction'] += '\nEjecuta exclusivamente estas tareas nuevas: ' + ', '.join(call['eligible_tasks'])
            before_plan = ({t.id for t in roadmap.load_valid(root).tasks}
                           if op.get('repair_of') and action == 'plan' else None)
            call['scope'] = scope(action, project, call['instruction'])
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
            if before_plan is not None:
                added = [t.id for t in roadmap.load_valid(root).tasks if t.id not in before_plan]
                if added:
                    owned = self.get(op['id']).get('repair_tasks', [])
                    self._auto_update(op['id'], repair_tasks=list(dict.fromkeys(owned + added)))
            if not isinstance(result, dict) or not set(RESULT_KEYS) <= result.keys():
                raise HefestoError('Resultado del ejecutor inválido.', EXIT_BLOCKED)
            try:
                envelope = json.loads(result['summary'])
            except (ValueError, TypeError):
                envelope = {}
            if isinstance(envelope, dict):
                for key in ('error_type', 'error_class', 'error', 'run_id', 'provider', 'model_id'):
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
            login = auth_providers(result)
            if login and not result['ok']:
                raise _AutoPaused({**result, 'paused': True, 'login_providers': login})
            if result.get('review_pending') and not confirmed:
                raise _AutoPaused(self._pause_auto(
                    op, project, 'continue', result['summary'],
                    keep_instruction=result.get('error_class') == 'setup'))
            stalled = action == 'run' and re.search(r'\b2 iteraciones sin completar tareas\b', result['summary'])
            repair_pause = self.request_self_repair(self.get(op['id']), result) if not result['ok'] or stalled else None
            if repair_pause:
                raise _AutoPaused(repair_pause)
            if needs_decision(result['summary']):
                raise _AutoPaused(self._pause_auto(op, project, 'continue', result['summary']))
            request = decision_request(result['summary']) if confirmed else None
            if request:
                from hefesto import workflow

                body = ('Encargo confirmado: ' + op['scope']['confirmed_brief']
                        + '\nDuda recibida: ' + request['question']
                        + '\nDecisión: el equipo resolverá con su mejor criterio dentro del alcance aprobado; '
                        'conservará el comportamiento existente cuando no haya evidencia para cambiarlo.')
                workflow.append_decision(root, 'Decisión autónoma de diseño', guard.redact(body))
                # Carry the recorded resolution into the next Core turn, including plan retries.
                op['instruction'] += '\n' + body
            if not confirmed and action == 'run' and re.search(r'\b2 iteraciones sin completar tareas\b', result['summary']):
                raise _AutoPaused(self._pause_auto(op, project, 'continue', result['summary']))
            if not result['ok'] and _is_quota_result(result):
                result['ok'] = False
                result['error_class'] = 'quota'
                result.setdefault('error_type', 'quota')
                self._auto_update(op['id'], last_result=result)
                raise _AutoPaused(self._pause_auto(op, project, 'continue', result['summary']))
            external = (result.get('error_class') in ('setup', 'auth', 'quota')
                        or result.get('error_type') in ('auth', 'quota', 'rate_limit'))
            untrusted = re.search(r'(?i)Claude no confía en la carpeta|this workspace has not been trusted',
                                  result['summary'])
            if (external or untrusted) and not confirmed:
                if untrusted:
                    from hefesto.adapters.claude import trust_instructions

                    result['error_class'] = 'setup'
                    result['claude_untrusted'] = True
                    if '/exit' not in result['summary']:
                        result['summary'] = trust_instructions(root)
                result['ok'] = False
                self._auto_update(op['id'], last_result=result)
                paused = self._pause_auto(op, project, 'continue', result['summary'],
                                          keep_instruction=result.get('error_class') == 'setup')
                raise _AutoPaused(paused)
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
        if planned_ids is not None:
            step = 'loop'
            self._auto_update(op['id'], step=step)
        if (not op.get('repair_of') and step == 'plan' and (root / '.hefesto').is_dir()
                and state.load(root)['status'] == 'IN_PROGRESS'):
            step = 'loop'
            self._auto_update(op['id'], step=step)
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
            planned = not op.get('repair_of') and any(
                op['instruction'].strip().casefold() in (t.id.casefold(), t.title.casefold()) for t in tasks)
            if not planned:
                result = retry_step('plan')
                if not result['ok']:
                    raise HefestoError(result['summary'], EXIT_BLOCKED)
                self._auto_update(op['id'], step='loop')
                if not confirmed and (result.get('questions') or re.search(r'(?im)^.*(?:preguntas? (?:abiertas?|pendientes?)|necesito.*\?).*$', result['summary'])):
                    return self._pause_auto(op, project, 'continue', result['summary'],
                                            keep_instruction=result.get('error_class') == 'setup')
            self._auto_update(op['id'], step='loop')
        while True:
            check()
            tasks = roadmap.load_valid(root).tasks
            if planned_ids is not None:
                active = state.load(root).get('current_task_id')
                if active and active not in planned_ids:
                    raise HefestoError('Hay una tarea en curso fuera del plan aprobado.', EXIT_BLOCKED)
                tasks = [t for t in tasks if t.id in planned_ids]
            owned = self.get(op['id']).get('repair_tasks') if op.get('repair_of') else None
            if owned is not None:
                tasks = [t for t in tasks if t.id in owned]
            if any(t.marker == '!' for t in tasks):
                raise HefestoError('Circuit breaker: tarea bloqueada en el ROADMAP; requiere intervención humana.', EXIT_BLOCKED)
            pending = [t for t in tasks if t.marker != 'x']
            if confirmed:
                deferred = {key: reason for key, reason in deferred.items()
                            if any(t.id == key for t in pending)}
                if not requests_motion(op['scope']['confirmed_brief']):
                    active_scopes = None
                    if any(task.kind in ('web', 'app') and task.marker == '~'
                           and 'animation' in task.requires_approval for task in pending):
                        from hefesto import approval

                        active_scopes = {(record.get('kind'), record.get('page'))
                                         for record in approval.active(root)
                                         if record.get('effect') == 'animation'}
                    for task in pending:
                        pending_motion = (task.kind in ('web', 'app') and task.marker == ' '
                                          and (requests_motion(task.title)
                                               or 'animation' in task.requires_approval))
                        resumed_unapproved_animation = (
                            task.kind in ('web', 'app') and task.marker == '~'
                            and 'animation' in task.requires_approval
                            and not any((task.kind, page) in (active_scopes or set()) for page in task.files))
                        if pending_motion or resumed_unapproved_animation:
                            defer(task.id, 'movimiento no pedido')
            if not pending:
                done = sum(t.marker == 'x' for t in tasks)
                history = self.get(op['id']).get('history', [])
                result = _result(True, f'✅ Todo terminado en {project.id}\nTareas hechas: {done}\n'
                                 + '\n'.join(r['summary'][-700:] for r in history)[-3000:])
                result['tests'] = '\n'.join(r['tests'][-300:] for r in history)[-1500:]
                result['diff'] = gitops.out(root, 'log', '-5', '--oneline')
                result['branch'] = gitops.current_branch(root)
                if op.get('repair_of'):
                    if not result['branch'].startswith('hefesto/'):
                        raise HefestoError('La autorreparación debe quedar en el checkout hefesto/*.', EXIT_BLOCKED)
                    return result
                try:
                    deploy = self.create('deploy', project, op['actor'], op['chat'], op['thread'],
                                         'Propuesta final del piloto', ttl=self.pin_ttl)
                    if confirmed or op['scope'].get('incident'):
                        result['summary'] += '\n🚀 ¿Despliego?'
                    result['summary'] += '\n' + self.describe(deploy)
                except HefestoError:
                    result['summary'] += '\nConfigura un destino antes de solicitar el despliegue.'
                return result
            def untrusted() -> bool:
                if op.get('repair_of') or planned_ids is not None:
                    return any(t.verify and trust.status(root, t) != 'trusted' for t in pending)
                return bool(scope('trust', project)['verifies'])

            if untrusted():
                if confirmed:
                    check()
                    approved = trust.approve_safe(root, pending, op['actor'], op['scope']['confirmed_brief'])
                    for task in pending:
                        if task.id in approved:
                            audit_approval('verify', task=task.id, sha256=trust.verify_hash(task.verify))
                if untrusted():
                    if not confirmed:
                        return self._pause_auto(op, project, 'trust', 'Aprueba los comandos verify nuevos para seguir.')
                    for task in pending:
                        if task.verify and trust.status(root, task) != 'trusted':
                            defer(task.id, 'verify sin aprobar')
            if confirmed and deferred:
                # A dependency on deferred work is deferred too, never executed out of order.
                changed = True
                while changed:
                    changed = False
                    for task in pending:
                        if task.id not in deferred and any(dep in deferred for dep in task.depends_on):
                            defer(task.id, 'depende de una tarea pendiente de aprobación')
                            changed = True
                active = state.load(root).get('current_task_id')
                if active in deferred:
                    for task in pending:
                        if task.id not in deferred:
                            defer(task.id, 'espera liberar la tarea en curso ' + active)
                    return finish_deferred(tasks)
                if not any(t.id not in deferred for t in pending):
                    return finish_deferred(tasks)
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
            motion_blocked = re.search(r'(?i)movimiento|hefesto approval', result['summary'])
            if result.get('ok') is True and motion_blocked:
                from hefesto import approval

                current = state.load(root)
                task = roadmap.load_valid(root).get(current.get('current_task_id'))
                findings = (approval.motion_findings(
                    root, Path(current.get('workdir') or root), current.get('task_base') or 'HEAD',
                    'checkpoint', preexisting=approval.load_motion_baseline(root, task.id))
                    if task is not None and task.kind in approval.KINDS else [])
                if not findings:
                    # A successful summary can quote old resume notes mentioning movement;
                    # only live findings should defer a task.
                    permission_needed = None
                    motion_blocked = None
            if motion_blocked and (not environment_gate or permission_needed):
                if approve_motion():
                    continue
                if permission_needed or re.search(r'(?i)movimiento.*bloquead', result['summary']):
                    if not confirmed:
                        return self._pause_auto(op, project, 'continue', result['summary'],
                                                keep_instruction=True)
                    task_id = state.load(root).get('current_task_id')
                    if task_id is None:
                        raise HefestoError('No se puede identificar la tarea con movimiento pendiente.', EXIT_BLOCKED)
                    if task_id in deferred:
                        # The serial CLI cannot switch away from an active task. Do not spin,
                        # discard its work, or consume task failures for a missing permission.
                        for task in roadmap.load_valid(root).tasks:
                            if task.marker != 'x' and task.id not in deferred:
                                defer(task.id, 'espera liberar la tarea en curso ' + task_id)
                        return finish_deferred(roadmap.load_valid(root).tasks)
                    defer(task_id, 'movimiento no pedido')
                    continue
            if ((not confirmed and (result.get('questions') or permission_needed))
                    or (not confirmed and not environment_gate and re.search(r'(?i)movimiento.*bloquead', result['summary']))):
                return self._pause_auto(op, project, 'continue', result['summary'],
                                        keep_instruction=bool(permission_needed))
            if not result['ok']:
                repair(result, 'run')
                continue
            after = _auto_fingerprint(root)
            if before == after and confirmed:
                repair(_result(False, 'El ciclo no avanzó; decide con tu mejor criterio y continúa.'), 'run')
                continue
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
        from hefesto import claude_trust
        if not claude_trust.is_trusted(project.path):
            summary += '\nAviso: no se pudo actualizar la confianza de Claude. Revisa .claude.json y usa hefesto projects trust.'
        if op['scope']['editor']:
            summary += '\n' + workspaces.open_in_editor(project, op['scope']['editor'])[1]
        if op['instruction']:
            followup = self.create('auto', project, op['actor'], op['chat'], op['thread'], op['instruction'], ttl=self._ttl(op))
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


def _media_scope(project: workspaces.Project, paths: list[str]) -> list[dict]:
    result = []
    if len(paths) > 40:
        raise HefestoError('Demasiados adjuntos.', EXIT_BLOCKED)
    for name in paths:
        if re.fullmatch(r'\.hefesto/media/[a-f0-9]{32}(?:-\d{2})?\.(jpg|png|webp|mp4)', name) is None:
            raise HefestoError('Ruta de adjunto no permitida.', EXIT_BLOCKED)
        path = workspaces.inside(project, name)
        if not path.is_file() or path.stat().st_size > telegram_incidents.MAX_VIDEO:
            raise HefestoError('Adjunto inexistente o demasiado grande.', EXIT_BLOCKED)
        result.append({'path': name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
    return result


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


def _confirmed_core(root: Path, instruction: str, auto_fix_motion: bool = False,
                    motion_authorized: bool = False, eligible_tasks: list[str] | None = None) -> dict:
    """One orchestrator turn, retaining the loop's provider selection and permissions."""
    from hefesto import adapters, loop, providers, quota, sync
    from hefesto.adapters.base import Call
    from hefesto.workflow import new_run_id

    cfg = config.load(root)
    if motion_authorized or eligible_tasks is not None or cfg.get('orchestrator', 'default') == 'python' or loop._choose(cfg, 'auto') is None:
        loop_kwargs = {'auto_fix_motion': auto_fix_motion}
        if motion_authorized:
            loop_kwargs['motion_authorized'] = True
        if eligible_tasks is not None:
            loop_kwargs['eligible_tasks'] = eligible_tasks
        loop_res = loop.run(root, 'python', max_tasks=1, max_turns=6, wait=False, **loop_kwargs)
        success = loop_res.code == util.EXIT_OK
        error_type = None
        error_class = None
        if not success:
            if loop_res.code == util.EXIT_UNAVAILABLE or 'sin cuota' in loop_res.message.lower() or 'cuota' in loop_res.message.lower():
                error_type = 'quota'
                error_class = 'quota'
            elif (
                'denied_by_policy' in loop_res.message
                or 'hefesto approval' in loop_res.message.lower()
                or 'aprobación' in loop_res.message.lower()
                or 'movimiento' in loop_res.message.lower()
                or loop_res.code == util.EXIT_BLOCKED
            ):
                error_type = 'denied_by_policy'
                error_class = 'approval'
            else:
                error_type = 'failure'
                error_class = 'task'
        return {
            'success': success,
            'summary': loop_res.message,
            'error_type': error_type,
            'error_class': error_class,
            'run_id': new_run_id(),
            'provider': 'python',
        }
    selected = loop._choose(cfg, 'auto')
    if selected is None:
        return {'success': False, 'summary': 'No hay orquestador disponible.',
                'error_type': 'quota', 'error_class': 'quota'}
    provider, entry = selected
    call = Call(role='core', prompt=sync.render_prompt('next') + loop.AUTONOMY + '\n' + instruction,
                task_id=None, run_id=new_run_id(), model=providers.entry_model(cfg, entry),
                model_id=providers.model_id(cfg, entry), workdir=root, project=root,
                timeout=int(cfg.get('limits', 'orchestrator_timeout_seconds')),
                orchestrator=True, max_turns=6, env={'HEFESTO_ORCHESTRATOR': provider})
    result = adapters.get(cfg, provider).run(call)
    quota.record_call(provider)
    if result.error_type == 'auth':
        quota.mark_auth_error(provider, result.summary)
    elif result.error_type in ('quota', 'rate_limit'):
        until = quota.cooldown_until(result.reset_hint or result.summary,
                                     int(cfg.get('quota', 'cooldown_default_minutes')))
        quota.mark_cooldown(provider, until, result.error_type, result.summary,
                            model=providers.entry_model(cfg, entry))
    elif result.success:
        quota.mark_ok(provider, model=providers.entry_model(cfg, entry))
    return {**result.to_dict(), 'run_id': call.run_id, 'provider': provider}


def default_executor(op: dict) -> dict:
    from hefesto import acceptance

    project = workspaces.resolve(op["project"])
    root = project.path
    action = op["action"]
    if op["status"] != "running" or _digest(op["scope"]) != op["scope_sha256"]:
        raise HefestoError("Operación sin ejecutar aprobada.", EXIT_BLOCKED)
    summary, tests, ok = "", "No ejecutadas (operación administrativa).", True
    metadata: dict = {}
    if action == 'unblock':
        if os.environ.get('HEFESTO_ROLE'):
            raise HefestoError('unblock solo puede ejecutarse fuera de HEFESTO_ROLE.', EXIT_BLOCKED)
        from hefesto import workflow
        summary = workflow.unblock(root, op['scope']['task'], op['scope']['instruction'], yes=True)
        return _result(True, str(summary) or 'Tarea desbloqueada.') | {'tests': 'Desbloqueo aprobado por el propietario.'}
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
        from hefesto import claude_trust
        trust_warning = claude_trust.try_trust(root, 'adopción aprobada en Telegram')
        if action == 'prepare':
            return _result(True, 'Hefesto preparado en modo compartido.' + ('\n' + trust_warning if trust_warning else ''))
    slug, info = _phase(root)
    branch = info["branch"]
    workdir = Path(info.get("workdir") or root)
    current = state.load(root)
    completed_main_deploy = (action == 'deploy' and not (current.get('phases') or {})
                             and current.get('status') == 'COMPLETED'
                             and branch == gitops.main_branch(root, config.load(root)))
    if action in ('finish', 'push', 'deploy') and not branch.startswith("hefesto/") and not completed_main_deploy:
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
        if action == 'run' and op.get('repair_of') and op.get('repair_tasks') is not None:
            active = state.load(root).get('current_task_id')
            if active and active not in op['repair_tasks']:
                raise HefestoError('La autorreparación no puede ejecutar una tarea ajena: ' + active, EXIT_BLOCKED)
        if action == 'run' and op.get('repair_of') and not op.get('repair_tasks'):
            raise HefestoError('La autorreparación debe crear su propia tarea antes de ejecutarla.', EXIT_BLOCKED)
        cfg_exec = config.load(root)
        returncode = None
        if action == 'run' and (op.get('confirmed_brief') or op.get('eligible_tasks') is not None
                                or cfg_exec.get('orchestrator', 'default') == 'python'):
            core = _confirmed_core
            injected = getattr(core, 'side_effect', None)
            core_kwargs = {'auto_fix_motion': bool(op.get('auto_fix_motion'))}
            if op.get('motion_authorized'):
                core_kwargs['motion_authorized'] = True
            if op.get('eligible_tasks') is not None:
                core_kwargs['eligible_tasks'] = op['eligible_tasks']
            if callable(injected):
                try:
                    inspect.signature(injected).bind(root, instruction, **core_kwargs)
                except (TypeError, ValueError):
                    turn = core(root, instruction)
                else:
                    turn = core(root, instruction, **core_kwargs)
            else:
                turn = core(root, instruction, **core_kwargs)
            ok = turn['success']
            output = guard.redact(json.dumps(turn, ensure_ascii=False))
        else:
            proc = subprocess.run([sys.executable, "-m", "hefesto", "-C", str(root), *args], cwd=workdir,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=3600, shell=False)
            returncode = proc.returncode
            ok = proc.returncode == 0
            output = guard.redact(proc.stdout + proc.stderr)
        try:
            envelope = json.loads(output)
        except ValueError:
            envelope = {}
        if isinstance(envelope, dict):
            metadata = {key: envelope[key] for key in ('error_type', 'error_class', 'error', 'run_id', 'provider', 'model_id')
                        if envelope.get(key)}
            if envelope.get('success') is False:
                ok = False
        if not ok and (returncode == util.EXIT_UNAVAILABLE or _QUOTA_TEXT_RE.search(output)):
            metadata.setdefault('error_class', 'quota')
            metadata.setdefault('error_type', 'quota')
        summary = readable(output)[-6000:]
        if action == 'run':
            closure = _pilot_close_task(root, workdir, project.id, summary,
                                        eligible_tasks=(op.get('repair_tasks', []) if op.get('repair_of')
                                                        else op.get('eligible_tasks')))
            if closure is not None:
                ok = closure.pop('ok')
                summary = closure.pop('summary')
                metadata = closure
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
        result = delivery.deploy(root, phase=slug or None, approved_operation=op["id"])
        ok = result.ok
        summary = result.status
        tests = f"Gates y despliegue: exit {result.exit_code}"
    else:
        raise HefestoError("Operación desconocida.", EXIT_INPUT)
    return {**dict(zip(RESULT_KEYS, (ok, branch, files, diff, tests, summary))), **metadata}


def _pilot_close_task(root: Path, workdir: Path, project: str, summary: str,
                     *, eligible_tasks: list[str] | None = None) -> dict | None:
    """Finish a stalled task through the CLI, retaining its review and verify gates."""
    current = state.load(root)
    if eligible_tasks is not None and current.get('current_task_id') not in eligible_tasks:
        return None
    if (root / '.hefesto/STOP').exists() or current.get('status') != 'IN_PROGRESS' or not re.search(
            r'(?:sin|no tiene) revisi[oó]n\s+`?pass`?|revisor.*mismo proveedor|no autorizado en este proyecto',
            summary, re.I | re.S):
        return None
    task = roadmap.load_valid(root).get(current.get('current_task_id'))
    if task is None:
        return None

    def pending(message: str, *, setup: bool = False) -> dict:
        if setup:
            message = (f'Para revisar {project} necesito un revisor de otro proveedor. '
                       f'En una terminal: cd "{root}" y hefesto providers add gemini (o codex).')
        return {'ok': False, 'summary': message, 'review_pending': True,
                **({'error_class': 'setup'} if setup else {})}

    def cli(args: list[str]) -> tuple[bool, str, dict]:
        proc = subprocess.run([sys.executable, '-m', 'hefesto', '-C', str(root), *args], cwd=workdir,
                              capture_output=True, text=True, encoding='utf-8', errors='replace',
                              timeout=3600, shell=False)
        output = guard.redact(proc.stdout + proc.stderr)
        try:
            envelope = json.loads(output)
        except ValueError:
            envelope = {}
        if not isinstance(envelope, dict):
            envelope = {}
        return proc.returncode == 0 and envelope.get('success') is not False, readable(output), envelope

    def independent(message: str) -> bool:
        return bool(re.search(r'independen|mismo proveedor|no autorizado en este proyecto', message, re.I))

    delegations = util.read_jsonl(root / '.hefesto/logs/delegations.jsonl')
    author = next((row.get('model_id') or row.get('provider') for row in reversed(delegations)
                   if row.get('task_id') == task.id and row.get('role') in ('runner', 'forge', 'visual')
                   and row.get('event') == 'end'), None)
    if not author:
        return pending(f'No consta el autor de la última delegación de código de {task.id}; revisa sus logs.')
    instruction = (f'Revisa en solo lectura {task.id}: {task.title}. Accept: {task.accept}. '
                   'No modifiques ficheros ni ejecutes review, done, finish, push o deploy. '
                   'Comprueba el diff y los criterios de aceptación. Termina con VEREDICTO: pass o VEREDICTO: fail.')
    success, output, envelope = cli(['run', 'reviewer', instruction, '--task', task.id])
    if not success:
        return pending(output, setup=independent(output + json.dumps(envelope, ensure_ascii=False)))
    verdicts = re.findall(r'(?im)^\s*VEREDICTO:\s*(pass|fail)\s*$',
                          re.sub(r'[*`]', '', str(envelope.get('summary', output))))
    run_id = envelope.get('run_id')
    if len(verdicts) != 1 or not run_id:
        return pending(f'La revisión de {task.id} no contiene un veredicto inequívoco y un run_id.\n{output}')
    verdict = verdicts[0].lower()
    success, output, _ = cli(['review', task.id, '--verdict', verdict, '--run-id', str(run_id),
                              '--author', author, '--notes', 'Revisión del piloto'])
    if not success or verdict != 'pass':
        return pending(output, setup=independent(output))
    success, output, _ = cli(['done', task.id])
    if not success:
        return pending(output, setup=independent(output))
    return {'ok': True, 'summary': output}
