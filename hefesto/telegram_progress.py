"""Seguimiento de operaciones de Telegram a partir de los registros de Hefesto."""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections import deque
from pathlib import Path
from typing import Callable

from hefesto import guard


def readable(value: object) -> str:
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
            return (text[:start] + readable(json.dumps(data, ensure_ascii=False))
                    + readable(text[start + end:]))
        return text
    if isinstance(data, list):
        return '\n'.join(readable(json.dumps(item, ensure_ascii=False)) for item in data)
    if not isinstance(data, dict):
        return str(data)
    lines = []
    if 'success' in data:
        lines.append('Ejecución completada.' if data['success'] is True else 'La ejecución falló.')
    detail = data.get('summary') or data.get('error') or data.get('response') or data.get('text')
    if detail:
        lines.append(readable(json.dumps(detail, ensure_ascii=False)) if isinstance(detail, (dict, list))
                     else readable(detail))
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
        try:
            self.packet_seen.update(p for p in (self.home / 'logs/packets').glob('*.md')
                                    if p.is_file() and not p.is_symlink())
            self.run_tools.update({p: p.stat().st_size for p in (self.home / 'logs/runs').glob('*.log')
                                   if p.is_file() and not p.is_symlink()})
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
                    task = str(event.get('task_id') or event.get('task') or '')
                    task_suffix = f' {task}' if re.fullmatch(r'TASK-[\w-]+', task) else ''
                    if event.get('event') == 'start':
                        lines.append(f'⏳ {actor} trabajando…')
                    elif event.get('event') == 'end':
                        if event.get('success') is True:
                            lines.append(f'✓ {actor} terminó')
                            if task_suffix:
                                lines.append(f'✓ {self._natural_role(str(event.get("role") or ""))} terminó{task_suffix}')
                        else:
                            lines.append(f"✗ {actor} falló ({event.get('error_class') or 'desconocido'})")
        except OSError:
            pass
        return lines

    @staticmethod
    def _natural_role(role: str) -> str:
        return {'core': 'El planificador', 'runner': 'El desarrollador', 'forge': 'El especialista',
                'visual': 'El diseñador', 'reviewer': 'El revisor'}.get(role, 'El agente')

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
                task_match = re.search(r'TASK-[\w-]+', path.name)
                task = f" {task_match.group(0)}" if task_match else ''
                lines.append(f'📦 {role} prepara{task}')
                skills: list[str] = []
                in_skills = False
                for raw in content.splitlines():
                    heading = re.match(r'^#{1,4}\s+(.+)', raw)
                    if heading:
                        in_skills = 'skill' in heading.group(1).casefold()
                        continue
                    if in_skills:
                        for name in re.findall(r'(?:`([^`]+)`|(?:^|[-*]\s+)([\w.-]+))', raw):
                            candidate = name[0] or name[1]
                            if candidate and candidate not in skills:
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
                            if self.last_tool.get(path) == category:
                                continue
                            self.last_tool[path] = category
                            lines.append((label + (' ' + route if route and key != 'bash' else ''))[:240])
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
            self.lines.extend(self.tracker.poll())
        if result is not None:
            self.lines.append(f"⏸ {self.op['action']} pausado" if result.get('paused') else
                              f"{'✓' if result['ok'] else '✗'} {self.op['action']} terminado")
            self.lines.append(readable(result['summary']))
        now = self.clock()
        if now - self.last_sent < (5 if self.message_id is not None else 20):
            if result is None or self.message_id is None:
                return
        # The channel sanitizer also removes the exact bot token, before any truncation.
        text = render([self.sanitize(line) for line in self.lines], now - self.started,
                      self.sanitize(self.op['project'] or 'asistencia general'), self.op['action'])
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
            data = response.get('result', response) if isinstance(response, dict) else {}
            if isinstance(data, dict) and type(data.get('message_id')) is int:
                self.message_id = data['message_id']
        except Exception:
            pass
