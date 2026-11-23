"""Ephemeral CLI login bridge. Raw CLI output and input never leave this module."""

from __future__ import annotations

import os
import codecs
import re
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from hefesto import config, preflight, providers, quota
from hefesto.adapters.base import _terminate_tree
from hefesto.util import HefestoError

LOGIN_TIMEOUT_SECONDS = 600
DOMAINS = {
    'codex': ('openai.com', 'chatgpt.com'),
    'gemini': ('google.com', 'accounts.google.com'),
    'claude': ('anthropic.com', 'claude.ai', 'claude.com'),
}
LABELS = {'codex': 'Codex', 'gemini': 'Gemini', 'claude': 'Claude'}
_URL = re.compile(r'https?://[^\s<>"\x1b]+')
_DEVICE = re.compile(r'(?i)(?:device\s+code|user\s+code|código(?:\s+de\s+dispositivo)?|code)'
                     r'\s*[:=]\s*([A-Z0-9]{3,8}(?:-[A-Z0-9]{3,8})+)\b')
_NAMED_DEVICE = re.compile(r'(?i)(?:device\s+code|user\s+code|one-time\s+code|código\s+de\s+dispositivo)'
                           r'\s*[:=]\s*([A-Z0-9-]{4,32})\b')
_ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
_INPUT = re.compile(r'(?i)(?:paste|enter|pega|introduce)[^\n]{0,90}(?:code|código)')


def validate_url(provider: str, url: str) -> bool:
    if provider not in DOMAINS or any(ord(c) < 33 or ord(c) > 126 for c in url) or '\\' in url:
        return False
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ''
        return (parsed.scheme == 'https' and parsed.username is None and parsed.password is None
                and parsed.port in (None, 443)
                and any(host == domain or host.endswith('.' + domain) for domain in DOMAINS[provider])
                and all(re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?', label)
                        for label in host.split('.')))
    except ValueError:
        return False


def login_command(provider: str, project: Path) -> tuple[list[str], dict[str, str]]:
    if provider not in DOMAINS:
        raise HefestoError('Proveedor de login no permitido.')
    manual = (f'{LABELS[provider]} no admite este inicio de sesión sin navegador. '
              f'En una terminal del PC ejecuta {provider}'
              + (' login' if provider == 'codex' else ' auth login' if provider == 'claude' else '')
              + f', completa el inicio de sesión y ejecuta hefesto providers reset {provider}.')
    binary = providers.binary_for(config.load(project), provider)
    if not binary:
        raise HefestoError(f'Falta el CLI de {LABELS[provider]}. Instálalo en el PC. ' + manual)
    args = ['login'] if provider == 'codex' else ['auth', 'login'] if provider == 'claude' else []
    env = dict(os.environ, NO_BROWSER='1')
    try:
        help_result = subprocess.run([binary, *args, '--help'], shell=False, cwd=project,
                                     capture_output=True, timeout=8, env=env,
                                     text=True, encoding='utf-8', errors='replace')
    except (OSError, subprocess.TimeoutExpired):
        raise HefestoError(manual) from None
    help_text = help_result.stdout + help_result.stderr
    if help_result.returncode:
        raise HefestoError(manual)
    if provider == 'codex' and '--device-auth' in help_text:
        args += ['--device-auth']
    elif provider == 'gemini' and ('Gemini CLI' in help_text or 'NO_BROWSER' in help_text):
        # NO_BROWSER selects Google's URL + stdin-code flow, not API-key login.
        if '--prompt-interactive' in help_text:
            # Force interactive authentication even with piped stdin; leave the CLI after login.
            args += ['--prompt-interactive', '/quit']
        if '--screen-reader' in help_text:
            args += ['--screen-reader']
    elif provider == 'claude' and '--no-browser' in help_text:
        args += ['--no-browser']
    elif provider == 'claude' and re.search(r'(?i)paste.*code|code.*stdin', help_text):
        env['BROWSER'] = 'echo'
    else:
        # Do not guess a flag or launch a browser when a version cannot advertise this flow.
        raise HefestoError(manual)
    return [binary, *args], env


def confirm_session(provider: str, project: Path) -> bool:
    # Probe directly: ensure()/check_all() short-circuit on the stale auth_error we're repairing.
    record = preflight.probe(project, config.load(project), provider)
    if not record.get('ok'):
        return False
    quota.reset(provider)
    return True


class LoginSession:
    def __init__(self, provider: str, project: Path,
                 publish: Callable[[str, str | None, bool], None],
                 finished: Callable[[bool, str], None]) -> None:
        self.provider, self.project = provider, project
        self.publish, self.finished = publish, finished
        self.waiting = threading.Event()
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._timer: threading.Timer | None = None
        self.expired = False
        self._cancelled = False
        self._submitted = False

    def start(self) -> None:
        command, env = login_command(self.provider, self.project)
        try:
            self._process = subprocess.Popen(command, shell=False, cwd=self.project, env=env,
                                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.STDOUT, bufsize=0,
                                             start_new_session=os.name != 'nt')
        except OSError:
            raise HefestoError('No se pudo iniciar el CLI de login en el PC.') from None
        self._timer = threading.Timer(LOGIN_TIMEOUT_SECONDS, self._expire)
        self._timer.daemon = True
        self._timer.start()
        threading.Thread(target=self._read, daemon=True, name='hefesto-provider-login').start()

    def _expire(self) -> None:
        self.expired = True
        self.cancel()

    def cancel(self) -> None:
        self._cancelled = True
        self.waiting.clear()
        if self._process is not None and self._process.poll() is None:
            _terminate_tree(self._process)

    def submit(self, code: str) -> None:
        with self._lock:
            if not self.waiting.is_set() or self.done.is_set() or self._cancelled:
                raise HefestoError('El inicio de sesión ya no espera un código.')
            if not code or len(code) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in code):
                raise HefestoError('Código de inicio de sesión no válido.')
            self.waiting.clear()
            self._submitted = True
            try:
                self._process.stdin.write((code + '\n').encode('utf-8'))
                self._process.stdin.flush()
                self._process.stdin.close()
            except (OSError, ValueError):
                raise HefestoError('El proceso de login ya no acepta el código.') from None

    def _read(self) -> None:
        buffer, url, device = '', '', None
        announced = None
        prompt_seen = False
        decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
        ok = False
        try:
            while True:
                chunk = self._process.stdout.read(1)
                if not chunk:
                    break
                if self._submitted:
                    # Some CLIs echo stdin. Never parse or relay anything after the private answer.
                    continue
                buffer = _ANSI.sub('', buffer + decoder.decode(chunk))[-8192:]
                # Parse complete URLs only (including prompts that do not end with a newline).
                if chunk in (b'\n', b'\r', b' ', b'\t'):
                    for candidate in _URL.findall(buffer):
                        candidate = candidate.rstrip(').,')
                        if validate_url(self.provider, candidate):
                            url = candidate
                    match = _NAMED_DEVICE.search(buffer) or _DEVICE.search(buffer)
                    if match:
                        device = match[1]
                    elif re.fullmatch(r'\s*[A-Z0-9]{4}-[A-Z0-9]{4}\s+', buffer):
                        device = buffer.strip()
                if url and not prompt_seen and _INPUT.search(buffer):
                    prompt_seen = True
                    self.waiting.set()
                state = (url, device, self.waiting.is_set())
                if url and state != announced:
                    self.publish(*state)
                    announced = state
                if chunk in (b'\n', b'\r'):
                    buffer = ''
            ok = self._process.wait() == 0 and bool(url) and not self._cancelled
            if ok:
                ok = confirm_session(self.provider, self.project)
        except Exception:
            # Neither subprocess exceptions nor output may be included in notifications/logs.
            self.cancel()
        finally:
            self.waiting.clear()
            if self._timer:
                self._timer.cancel()
            self.cancel()
            self._process.wait()
            for stream in (self._process.stdin, self._process.stdout):
                if stream:
                    stream.close()
            manual = ('gemini y selecciona Iniciar sesión con Google' if self.provider == 'gemini'
                      else 'claude auth login' if self.provider == 'claude' else 'codex login')
            reason = ('El inicio de sesión ha caducado (10 minutos).' if self.expired else
                      f'No se pudo comprobar la sesión. En el PC ejecuta {manual}; '
                      f'después ejecuta hefesto providers reset {self.provider}.' if not ok else '')
            try:
                self.finished(ok and not self.expired, reason)
            finally:
                self.done.set()
