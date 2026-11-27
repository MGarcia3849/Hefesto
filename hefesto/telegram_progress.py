"""Seguimiento de operaciones de Telegram a partir de los registros de Hefesto."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Callable

from hefesto import activity, config, guard, lock


_ABSOLUTE_PATH = re.compile(r"(?<![\w])(?:[A-Za-z]:[\\/]|/)(?:[^\s<>\"']+[\\/]?)+")

_ROLES = {'core': 'planificador', 'runner': 'desarrollador', 'forge': 'especialista',
          'visual': 'diseñador gráfico', 'reviewer': 'revisor', 'orchestrator': 'jefe de proyecto',
          'hermes': 'asistente'}


def _model_name(provider: str, model: str) -> str:
    value = model.casefold()
    if ':' in value:
        value = value.split(':', 1)[1]
    if provider == 'claude':
        tier = next((name for name in ('opus', 'sonnet', 'haiku') if name in value), '')
        return 'Claude ' + tier.title() if tier else 'Claude'
    if provider == 'gemini':
        return 'Gemini Flash' if 'flash' in value else 'Gemini'
    if provider == 'codex':
        tier = next((name for name in ('luna', 'sol') if name in value), '')
        return 'Codex ' + tier.title() if tier else 'Codex'
    return provider.title() if provider else 'modelo desconocido'


def _readable_paths(text: str, project: Path | None) -> str:
    def replace(match: re.Match[str]) -> str:
        raw = match.group(0).rstrip('.,;:)')
        path = Path(raw)
        normalized = raw.replace('\\', '/').casefold()
        if '/.claude/projects/' in normalized and '/memory' in normalized:
            value = 'memoria de Claude'
        elif project is not None:
            try:
                value = path.resolve().relative_to(project.resolve()).as_posix()
            except (OSError, ValueError):
                value = path.name or raw
        else:
            value = path.name or raw
        return value + match.group(0)[len(raw):]
    return _ABSOLUTE_PATH.sub(replace, text)


def readable(value: object, project: Path | None = None) -> str:
    """Turn CLI JSON envelopes into prose, redacting before any clipping."""
    text = guard.redact(str(value))
    try:
        data = json.loads(text)
    except ValueError:
        # CLI diagnostics may precede or follow a pretty-printed result envelope.
        for match in re.finditer(r'(?m)^\s*[{\[]', text):
            try:
                data, end = json.JSONDecoder().raw_decode(text[match.start():].lstrip())
            except ValueError:
                continue
            start = match.start() + len(text[match.start():]) - len(text[match.start():].lstrip())
            return (text[:start] + readable(json.dumps(data, ensure_ascii=False), project)
                    + readable(text[start + end:], project))
        return text
    if isinstance(data, list):
        return '\n'.join(readable(json.dumps(item, ensure_ascii=False), project) for item in data)
    if not isinstance(data, dict):
        return str(data)
    lines = []
    if 'success' in data:
        lines.append('Ejecución completada.' if data['success'] is True else 'La ejecución falló.')
    detail = data.get('summary') or data.get('error') or data.get('response') or data.get('text')
    if detail:
        lines.append(readable(json.dumps(detail, ensure_ascii=False), project) if isinstance(detail, (dict, list))
                     else readable(detail, project))
    actor = ' / '.join(str(data[k]) for k in ('provider', 'model') if data.get(k))
    if actor:
        lines.append('Agente: ' + actor + '.')
    duration = data.get('duration_seconds', data.get('duration'))
    if duration is not None:
        lines.append(f'Duración: {duration} s.')
    return guard.redact('\n'.join(lines) or 'Resultado recibido sin resumen legible.')


def render(lines: list[str], elapsed: float, project: str = 'Hefesto', action: str = 'operación') -> str:
    """Redacta antes de recortar para no partir un secreto y conservar su sufijo."""
    header = guard.redact(f'⏳ {project} · {action} ({max(0, int(elapsed // 60))} min)')[:300]
    body = guard.redact('\n'.join(lines))
    return header + '\n' + body[-(3500 - len(header) - 1):]


class Tracker:
    def __init__(self, project_path: Path, started_at: float,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.project = Path(project_path)
        self.started_at, self.clock = started_at, clock
        self.home = self.project / '.hefesto'
        self.adopted = self.home.is_dir()
        self.offsets: dict[Path, int] = {}
        log = self.home / 'logs/delegations.jsonl'
        try:
            self.offsets[log] = log.stat().st_size
        except OSError:
            pass
        # Existing packet/run logs belong to earlier work; only narrate additions after this tracker starts.
        self.packet_seen: set[Path] = set()
        self.run_tools: dict[Path, int] = {}
        self.last_tool: dict[Path, str] = {}
        self.tool_reads: dict[Path, dict[str, int]] = {}
        self.active_seen: dict[str, float] = {}
        self.last_activity: dict[Path, float] = {}
        self.active_log_stamp: dict[str, tuple[int, int]] = {}
        self.active_state: dict[str, object] = {}
        self.completed = False
        self.staff: dict[str, str] = {}
        self.staff_providers: dict[str, str] = {}
        self.op_worker = 'Hefesto'
        try:
            self.packet_seen.update(p for p in (self.home / 'logs/packets').glob('*.md')
                                    if p.is_file() and not p.is_symlink())
            self.run_tools.update({p: p.stat().st_size for p in (self.home / 'logs/runs').glob('*.log')
                                   if p.is_file() and not p.is_symlink()})
        except OSError:
            pass
        self.stale_active: set[tuple[str, int]] = set()
        folder = activity.active_dir(self.project)
        try:
            for path in folder.glob('*.json'):
                try:
                    if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
                        continue
                    data = json.loads(path.read_text(encoding='utf-8'))
                    if isinstance(data, dict):
                        pid = data.get('pid')
                        if isinstance(pid, int) and not isinstance(pid, bool) and not lock.pid_alive(pid):
                            self.stale_active.add((path.name, pid))
                except (OSError, ValueError, TypeError, json.JSONDecodeError):
                    continue
        except OSError:
            pass
        self.markers = self._markers()
        self.verifies = self._verifies()
        self.workdir = self._workdir()
        self.base = self._git('rev-parse', '--verify', 'HEAD')
        self.branch = self._git('branch', '--show-current')
        self.commits: set[str] = set()

    @property
    def elapsed(self) -> float:
        return max(0, self.clock() - self.started_at)

    def _text(self, path: Path) -> str:
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(self.home.resolve()):
                return ''
            return path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            return ''

    def _workdir(self) -> Path:
        try:
            data = json.loads(self._text(self.home / 'state.json'))
            return Path(data.get('workdir') or self.project)
        except (ValueError, TypeError, AttributeError):
            return self.project

    def _git(self, *args: str) -> str:
        try:
            proc = subprocess.run(['git', *args], cwd=self.workdir, shell=False, capture_output=True,
                                  text=True, encoding='utf-8', errors='replace', timeout=3)
            return proc.stdout.strip() if proc.returncode == 0 else ''
        except (OSError, subprocess.TimeoutExpired):
            return ''

    def _markers(self) -> dict[str, str]:
        return {task: marker for marker, task in re.findall(
            r'^\s*- \[([ ~x!])\]\s+(TASK-[\w-]+):', self._text(self.home / 'ROADMAP.md'), re.M)}

    def _verifies(self) -> dict[Path, str]:
        results = {}
        for path in sorted((self.home / 'logs/verify').glob('*.log')):
            # The result is written in the first two lines, before the command output.
            try:
                if path.is_symlink() or not path.resolve().is_relative_to(self.home.resolve()):
                    continue
                with path.open(encoding='utf-8', errors='replace') as stream:
                    header = stream.readline(8192) + stream.readline(8192)
            except OSError:
                continue
            match = re.search(r'^\[exit (\d+),', header, re.M)
            if match:
                results[path] = match[1]
        return results

    def _delegations(self) -> list[str]:
        path = self.home / 'logs/delegations.jsonl'
        lines = []
        try:
            if path.is_symlink() or not path.resolve().is_relative_to(self.home.resolve()):
                return lines
            with path.open('rb') as stream:
                offset = self.offsets.get(path, 0)
                stream.seek(0, 2)
                stream.seek(offset if offset <= stream.tell() else 0)
                while True:
                    raw = stream.readline()
                    if not raw.endswith(b'\n'):
                        break  # Retry an incomplete record on the next poll.
                    self.offsets[path] = stream.tell()
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    role = {'core': 'Core', 'runner': 'Runner', 'forge': 'Forge',
                            'reviewer': 'Revisor', 'visual': 'Visual'}.get(event.get('role'), 'Agente')
                    model = str(event.get('model_id') or event.get('provider') or '?')
                    provider = event.get('provider')
                    if provider and ':' not in model:
                        model = f'{provider}:{model}'
                    actor = f'{role} ({model})'
                    role_key = str(event.get('role') or '')
                    provider_key, _, model_key = model.partition(':')
                    self.staff[role_key] = f'{_ROLES.get(role_key, "agente")} ({_model_name(provider_key, model_key or model)})'
                    self.staff_providers[role_key] = provider_key
                    task = str(event.get('task_id') or event.get('task') or '')
                    task_suffix = f' {task}' if re.fullmatch(r'TASK-[\w-]+', task) else ''
                    if event.get('event') == 'start':
                        lines.append(f'⏳ {actor} trabajando…')
                        lines.append(f'📨 Hefesto pasa {task or "el encargo"} al {_ROLES.get(role_key, "agente")} ({_model_name(provider_key, model_key or model)})')
                        distribution = ', '.join(sorted(set(self.staff.values())))
                        if distribution:
                            lines.append('👥 Reparto entre puestos: ' + distribution)
                        if role_key == 'reviewer':
                            try:
                                cfg = config.load(self.project)
                                authors = {provider for role_name, provider in self.staff_providers.items()
                                           if role_name != 'reviewer'}
                                choices = [item for item in cfg.role_chain('reviewer')
                                           if item.split(':', 1)[0] not in authors
                                           and item.split(':', 1)[0] in cfg.approved_providers()]
                                if not choices:
                                    lines.append('⚠️ No hay revisor autorizado de otro proveedor; ejecuta `hefesto providers add gemini` (o `codex`) y reanuda.')
                            except Exception:
                                pass
                    elif event.get('event') == 'end':
                        if event.get('success') is True:
                            lines.append(f'✓ {actor} terminó')
                            if task_suffix:
                                lines.append(f'✓ {self._natural_role(str(event.get("role") or ""))} terminó{task_suffix}')
                        else:
                            error_class = event.get('error_class') or 'desconocido'
                            detail = readable(event.get('detail') or '').strip()
                            lines.append(f"✗ {actor} falló ({error_class}): {detail[:220]}" if detail else
                                         f"✗ {actor} falló ({error_class})")
        except OSError:
            pass
        return lines

    @staticmethod
    def _natural_role(role: str) -> str:
        return {'core': 'El planificador', 'runner': 'El desarrollador', 'forge': 'El especialista',
                'visual': 'El diseñador', 'reviewer': 'El revisor'}.get(role, 'El agente')

    def active(self) -> dict[str, object] | None:
        """Lee únicamente metadatos del registro active y comprueba el PID con el lock portable."""
        folder = activity.active_dir(self.project)
        try:
            entries = sorted(folder.glob('*.json'), key=lambda item: item.stat().st_mtime, reverse=True)
        except OSError:
            return None
        for path in entries:
            try:
                if path.is_symlink() or not path.resolve().is_relative_to(folder.resolve()):
                    continue
                data = json.loads(path.read_text(encoding='utf-8'))
                if not isinstance(data, dict):
                    continue
                pid = data.get('pid')
                if not isinstance(pid, int) or isinstance(pid, bool):
                    continue
                if (path.name, pid) in self.stale_active:
                    continue
                key = str(data.get('run_id') or path.stem)
                self.active_seen.setdefault(key, self.clock())
                log_path = activity.resolve_log_path(self.project, data.get('log_path', ''))
                try:
                    stat = log_path.stat()
                    stamp = (stat.st_mtime_ns, stat.st_size)
                except OSError:
                    stamp = (0, 0)
                if self.active_log_stamp.get(key) != stamp:
                    self.active_log_stamp[key] = stamp
                    self.last_activity[key] = self.clock()
                else:
                    self.last_activity.setdefault(key, self.active_seen[key])
                result = dict(data)
                result['_alive'] = lock.pid_alive(pid)
                result['_key'] = key
                result['_last_activity'] = self.last_activity[key]
                return result
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
        return None

    def company_status(self, now: float, elapsed: float, task: str) -> str:
        if self.completed:
            return f'✅ Terminado en {int(elapsed // 60)} min'
        active = self.active()
        if active:
            role = str(active.get('role') or '')
            provider = str(active.get('provider') or '')
            model = str(active.get('model_id') or '')
            if ':' in model:
                provider, model = model.split(':', 1)
            who = f"el {_ROLES.get(role, 'agente')} ({_model_name(provider, model)})"
            self.active_state = active
            if not active.get('_alive'):
                return f'🔴 El agente se ha detenido · {task} · agent_stopped'
            idle = max(0, now - float(active.get('_last_activity', now)))
            if idle >= 300:
                return f'🟡 Sin actividad desde hace {int(idle // 60)} min (el agente sigue vivo) · {who} · {task}'
            return f'🟢 Trabajando · {who} · {task} · {int(elapsed // 60)} min · última acción hace {int(idle)} s'
        return f'🟢 trabajando · {self.op_worker} · {task} · {int(max(0, elapsed))} s'

    def _packets(self) -> list[str]:
        lines: list[str] = []
        folder = self.home / 'logs/packets'
        try:
            for path in sorted(folder.glob('*.md')):
                if path.is_symlink() or not path.resolve().is_relative_to(self.home.resolve()):
                    continue
                if path in self.packet_seen:
                    continue
                self.packet_seen.add(path)
                content = self._text(path)
                role_match = re.search(r'-(core|runner|forge|visual|reviewer)-', path.name)
                role = self._natural_role(role_match.group(1) if role_match else '')
                task_match = re.search(r'TASK-\d+', path.name)
                task = f" {task_match.group(0)}" if task_match else ''
                lines.append(f'📦 {role} prepara{task}')
                skills: list[str] = []
                in_skills = False
                for raw in content.splitlines():
                    heading = re.match(r'^#{1,2}\s+(.+)', raw)
                    if heading:
                        in_skills = 'skill' in heading.group(1).casefold()
                        continue
                    if in_skills:
                        named = re.match(r'^###\s+([\w.-]+)(?:\s+\(|$)', raw)
                        listed = re.match(r'^\s*[-*]\s+(?:`([\w.-]+)`|([\w.-]+))\s*$', raw)
                        candidate = named.group(1) if named else (
                            (listed.group(1) or listed.group(2)) if listed else '')
                        if (candidate and candidate.casefold() not in {
                                'sigue', 'criterio', 'motivo', 'diagramas', 'product.md', 'design.md'}
                                and candidate not in skills):
                            skills.append(candidate[:100])
                if skills:
                    lines.append('🧩 Skills cargadas: ' + ', '.join(skills[:12]))
                design = []
                for name in ('DESIGN.md', 'PRODUCT.md'):
                    if re.search(rf'(?i)(?:^|[/` ]){re.escape(name)}(?:$|[/` ])', content):
                        design.append(name)
                if re.search(r'(?i)\b(tokens? de diseño|design tokens|tokens\.json)\b', content):
                    design.append('tokens')
                if design:
                    lines.append('🎨 Sistema de diseño cargado: ' + ', '.join(dict.fromkeys(design)))
        except OSError:
            pass
        return lines

    def _run_tools(self) -> list[str]:
        lines: list[str] = []
        folder = self.home / 'logs/runs'
        try:
            for path in sorted(folder.glob('*.log')):
                if path.is_symlink() or not path.resolve().is_relative_to(self.home.resolve()):
                    continue
                offset = self.run_tools.get(path, 0)
                try:
                    with path.open('rb') as stream:
                        stream.seek(0, 2)
                        size = stream.tell()
                        if offset > size:
                            offset = 0
                        stream.seek(offset)
                        while True:
                            raw = stream.readline()
                            if not raw.endswith(b'\n'):
                                break
                            self.run_tools[path] = stream.tell()
                            try:
                                event = json.loads(raw)
                            except (ValueError, UnicodeError):
                                continue
                            if not isinstance(event, dict):
                                continue
                            tool = event.get('tool_name') or event.get('name')
                            data = event.get('tool_input') or event.get('input') or {}
                            message = event.get('message')
                            if isinstance(message, dict) and isinstance(message.get('content'), list):
                                for block in message['content']:
                                    if isinstance(block, dict) and block.get('type') == 'tool_use':
                                        tool = block.get('name')
                                        data = block.get('input') or {}
                                        break
                            if event.get('type') == 'tool_use':
                                tool = event.get('name') or tool
                            if not isinstance(tool, str):
                                continue
                            key = tool.casefold()
                            route = ''
                            if isinstance(data, dict):
                                route = next((str(data[k]) for k in ('file_path', 'path', 'pattern')
                                              if isinstance(data.get(k), str)), '')
                            if key in ('read', 'grep', 'glob'):
                                category, label = key, '🔎 Leyendo'
                            elif key in ('edit', 'write'):
                                category, label = key, '✏️ Editando'
                            elif key == 'bash':
                                command = str(data.get('command', '')) if isinstance(data, dict) else ''
                                category = 'bash-test' if re.search(r'\b(test|pytest|unittest|flutter\s+test)\b', command, re.I) else 'bash-command'
                                label = '🧪 Ejecutando pruebas' if category == 'bash-test' else '⚙️ Ejecutando un comando'
                            else:
                                continue
                            if key in ('read', 'grep', 'glob', 'edit', 'write') and route:
                                route = _readable_paths(route, self.project)
                            if key in ('read', 'grep', 'glob') and route:
                                folder_name = Path(route.replace('\\', '/')).parent.as_posix()
                                counts = self.tool_reads.setdefault(path, {})
                                counts[folder_name] = counts.get(folder_name, 0) + 1
                                if counts[folder_name] == 2:
                                    lines.append(f'🔎 El diseñador lee 2 ficheros de {folder_name}')
                                    continue
                                if counts[folder_name] > 2:
                                    continue
                            if self.last_tool.get(path) == category:
                                continue
                            self.last_tool[path] = category
                            action = {'read': 'lee', 'grep': 'busca', 'glob': 'busca', 'edit': 'edita',
                                      'write': 'crea'}.get(key)
                            if action and route:
                                emoji = '🔎' if key in ('read', 'grep', 'glob') else '✏️'
                                verb = 'busca' if key in ('grep', 'glob') else action
                                lines.append((f'{emoji} {label.removeprefix("🔎 ").removeprefix("✏️ ")} {route} · El diseñador {verb} {route}')[:300])
                            elif key == 'bash':
                                command = str(data.get('command', '')) if isinstance(data, dict) else ''
                                tool = next((name for name in ('git', 'flutter', 'npm') if re.search(rf'\b{name}\b', command)), 'comando')
                                lines.append(f'{label}: {tool}')
                            else:
                                lines.append((label + (' ' + route if route else ''))[:240])
                except OSError:
                    continue
        except OSError:
            pass
        return lines

    def poll(self) -> list[str]:
        lines = []
        if not self.adopted and self.home.is_dir():
            lines.append('✓ Hefesto preparado (adopt)')
            self.adopted = True
        self.workdir = self._workdir()
        branch = self._git('branch', '--show-current')
        if branch and branch != self.branch:
            lines.append(f'✓ Rama creada o activada: {branch}')
            self.branch = branch
        lines.extend(self._delegations())
        lines.extend(self._packets())
        lines.extend(self._run_tools())
        markers = self._markers()
        for task, marker in markers.items():
            if marker != self.markers.get(task) and marker in '~x!':
                lines.append(f"{ {'~': '⏳', 'x': '✓', '!': '✗'}[marker]} {task} "
                             + {'~': 'en curso', 'x': 'hecha', '!': 'bloqueada'}[marker])
        self.markers = markers
        verifies = self._verifies()
        for path, code in verifies.items():
            if self.verifies.get(path) != code:
                lines.append(f"{'✓' if code == '0' else '✗'} Verify {path.stem}: exit {code}")
        self.verifies = verifies
        args = ('log', '--reverse', '--oneline', f'{self.base}..HEAD') if self.base else (
            'log', '--reverse', '--oneline', 'HEAD')
        for commit in self._git(*args).splitlines():
            sha = commit.split(' ', 1)[0]
            if sha not in self.commits:
                lines.append('✓ Commit ' + commit)
                self.commits.add(sha)
        return [guard.redact(line) for line in lines]


class Message:
    """One progress message, with a throttled fallback for transports without message IDs."""

    def __init__(self, op: dict, transport: Callable, clock: Callable[[], float],
                 sanitize: Callable[[str], str] = guard.redact) -> None:
        self.op, self.transport, self.clock, self.sanitize = op, transport, clock, sanitize
        self.started = clock()
        self.last_sent = float('-inf')
        self.message_id: int | None = None
        self.lines: deque[str] = deque(maxlen=100)
        self._last_text = ''
        self._retry_count = 1
        self._worker = 'Hefesto'
        root = op['scope'].get('project_path') or op['scope'].get('destination')
        self.tracker = Tracker(Path(root), self.started, clock) if root else None
        self.lines.append('⏳ Hermes trabajando…' if op['action'] == 'assist' else '⏳ Preparando operación…')
        if root:
            self.lines.append('📂 Cargando proyecto ' + self.sanitize(op.get('project') or Path(root).name))
        if op['action'] in ('auto', 'plan'):
            self.lines.append('🛠 Llamando al orquestador de Hefesto')
        editor = op['scope'].get('editor')
        if editor in ('studio', 'android-studio', 'android_studio'):
            self.lines.append('🖥 Abriendo Android Studio…')
        elif editor in ('vscode', 'vs-code', 'code'):
            self.lines.append('🖥 Abriendo VS Code…')

    def update(self, result: dict | None = None) -> None:
        if self.tracker:
            updates = self.tracker.poll()
            for line in updates:
                actor = re.match(r'⏳\s+(Core|Runner|Forge|Revisor|Visual)\s+\(', line)
                if actor:
                    self._worker = actor.group(1)
                if line not in self.lines:
                    if 'falló' in line and self._retry_count < 3:
                        self._retry_count += 1
                        self.lines.append(f'🔁 Reintento {self._retry_count}/3 con el especialista')
                    self.lines.append(line)
        if result is not None:
            if self.tracker:
                self.tracker.completed = bool(result.get('ok'))
            self.lines.append(f"⏸ {self.op['action']} pausado" if result.get('paused') else
                              f"{'✓' if result['ok'] else '✗'} {self.op['action']} terminado")
            if result.get('ok'):
                self.lines.append(f'✅ Terminado en {int(max(0, self.clock() - self.started) // 60)} min')
            if self.op['action'] != 'auto':
                self.lines.append(readable(result['summary']))
        now = self.clock()
        if now - self.last_sent < (5 if self.message_id is not None else 20):
            if result is None or self.message_id is None:
                return
        # The channel sanitizer also removes the exact bot token, before any truncation.
        text = render([self.sanitize(line) for line in self.lines], now - self.started,
                      self.sanitize(self.op['project'] or 'asistencia general'), self.op['action'])
        who = self.sanitize(self.op.get('worker') or self._worker)
        task = self.op.get('task_id') or self.op.get('scope', {}).get('task')
        if not task and self.tracker:
            try:
                task = json.loads(self.tracker._text(self.tracker.home / 'state.json')).get('current_task_id')
            except (ValueError, TypeError, AttributeError):
                task = None
        task = self.sanitize(task or self.op.get('action') or 'encargo')
        if self.tracker:
            self.tracker.op_worker = who
            status = self.tracker.company_status(now, now - self.started, task)
            if not isinstance(status, str):
                status = f'🟢 trabajando · {who} · {task} · {int(max(0, now - self.started))} s'
        else:
            status = f'🟢 trabajando · {who} · {task} · {int(max(0, now - self.started))} s'
        text = text.split('\n', 1)[0] + '\n' + status + '\n' + text.split('\n', 1)[1]
        if text == self._last_text:
            return
        params = {'chat_id': self.op['chat'], 'text': text}
        method = 'sendMessage'
        if self.message_id is not None:
            params['message_id'] = self.message_id
            method = 'editMessageText'
        elif self.op['thread'] is not None:
            params['message_thread_id'] = self.op['thread']
        # A failed notification must never cancel an approved operation.
        self.last_sent = now
        try:
            response = self.transport(method, params)
            self._last_text = text
            data = response.get('result', response) if isinstance(response, dict) else {}
            if isinstance(data, dict) and type(data.get('message_id')) is int:
                self.message_id = data['message_id']
        except Exception:
            pass
