"""Intérprete determinista: los mensajes son datos, nunca comandos ejecutables."""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field

_REQUEST = re.compile(r'^\s*(abre|abrir|ábreme|abreme|arregla|cambia|haz)\s+(?:el\s+)?proyecto\s+(.+?)\s*$', re.I)
_OPEN = re.compile(r'^\s*(abre|abrir|ábreme|abreme)\s+(?:(?:el\s+)?proyecto\s+)?(.+?)\s*$', re.I)
_NAMED = re.compile(r'\b(?:(?:el|del)\s+proyecto|proyecto|en)\s+([\w-]+)', re.I)
_NON_PROJECT_NAMES = frozenset(('el', 'la', 'que', 'android', 'studio', 'vscode', 'word', 'excel',
                                'powerpoint', 'pdf', 'correo', 'gmail', 'outlook', 'telegram',
                                'google', 'internet', 'web', 'github', 'repositorios', 'mcp'))
_GENERAL = re.compile(r'\b(redact\w*|escrib\w*|informe|word|excel|correo|email|mail|contest\w*|'
                      r'respond\w*|busc\w*|resum\w*|calendario|archivos?|carpetas?|descarg\w*|'
                      r'presentacion(?:es)?|powerpoint|pptx?|docx?|xlsx?|pdf|documentos?|'
                      r'examen(?:es)?|apuntes?|temario|'
                      r'diapositiv\w*|cancion\w*|music\w*|mp3|audio|youtube|spotify|playlist)\b')
_GENERAL_VERB = re.compile(r'\b(redact\w*|escrib\w*|contest\w*|respond\w*|busc\w*|resum\w*|descarg\w*)\b')
_EFFECT = re.compile(r'\b(envi\w*|mand\w*|borr\w*|elimin\w*|muev\w*|mov\w*|instal\w*|'
                     r'ejecut\w*|public\w*|compr\w*|contest\w*|respond\w*|descarg\w*)\b')
_PROJECT = re.compile(r'\b(proyecto|repositorio|hefesto|roadmap|commit|git|codigo|bug|fallo)\b|'
                      r'/(?:deploy|run|finish|push)\b|^(?:corrige|arregla)\b')
_WORK = re.compile(r'\b(arregla\w*|corrige\w*|implementa\w*|anade\w*|agrega\w*|cambia\w*|'
                    r'crea\w*|haz\w*|mejora\w*|refactoriza\w*|elimina\w*|actualiza\w*|'
                    # 2026-11-21: «quiero un revíselo visual… y mira a ver por qué el tablero tarda» no se entendía.
                    # Solo formas verbales (imperativo, infinitivo, subjuntivo y enclíticos), nunca sustantivos
                    # como «revisión», «análisis», «investigación» u «optimización».
                    r'revis(?:a|ar|ad|e|es|en)(?:lo|la|los|las|me|nos|selo)?|reviselo|'
                    r'mira(?:r)?(?:lo|la|los|las|me)?|'
                    r'(?:analiz|investig|optimiz|diagnostic|redisen|aceler|depur)'
                    r'(?:a|ar|ad|e|es|en)(?:lo|la|los|las|me)?|'
                    r'compru[e]b(?:a|e|es|en)(?:lo|la|los|las)?|comprobar(?:lo|la)?)\b', re.I)
_QUESTION_START = re.compile(r'^(?:que|como|cual|quien|donde|estado|explica|cuentame|dime)\b')
_QUESTION_PHRASE = re.compile(r'\b(?:que tienes que ver|que es|como va|en que estado)\b')
_PAST_PARTICIPLE = re.compile(r'\b\w+(?:ad[oa]s?|id[oa]s?)\b', re.I)


def _actionable_text(text: str) -> str:
    normalized = normalize(text)
    if '?' in text or '¿' in text:
        normalized = _PAST_PARTICIPLE.sub('', normalized)
    return normalized


def is_project_request(text: str) -> bool:
    return isinstance(text, str) and _REQUEST.match(text) is not None


def has_work_verb(text: str) -> bool:
    """True si el texto pide trabajo o efectos (arregla, añade, implementa, envía, ejecuta…).

    Los saludos y las preguntas no lo hacen. Los verbos de efecto cuentan como encargo para que nunca se
    respondan sin más: acaban en una operación que exige aprobación.
    """
    if not isinstance(text, str):
        return False
    normalized = _actionable_text(text)
    return bool(_WORK.search(normalized) or _EFFECT.search(normalized))


_EDITOR_NAMES = {"android studio": "studio", "studio": "studio", "estudio": "studio", "android": "studio",
                 "vscode": "vscode", "vs code": "vscode", "vsc": "vscode", "visual studio code": "vscode",
                 "visual studio": "vscode", "visual": "vscode", "code": "vscode"}


def editor_from(text: str) -> str | None:
    """Editor pedido tolerando erratas («android stiduo», «andriod studio», «vs cdoe»); None si no lo es."""
    wanted = normalize(text)
    if wanted in _EDITOR_NAMES:
        return _EDITOR_NAMES[wanted]
    close = difflib.get_close_matches(wanted, list(_EDITOR_NAMES), n=1, cutoff=0.75)
    return _EDITOR_NAMES[close[0]] if close else None


def normalize(text: str) -> str:
    text = ''.join(c for c in unicodedata.normalize('NFD', text.casefold())
                   if unicodedata.category(c) != 'Mn')
    return re.sub(r'[\s_-]+', ' ', text).strip()


def project_key(text: str) -> str:
    return normalize(text).replace(' ', '')


def _matches_project_name(normalized_text: str, name: str) -> bool:
    norm = normalize(name)
    return bool(norm and re.search(r'(?<!\w)' + re.escape(norm) + r'(?!\w)', normalized_text))


def go_command(text: str) -> tuple[str, str | None] | None:
    """Reconoce únicamente órdenes breves de continuar; nunca preguntas ni encargos libres."""
    if not isinstance(text, str) or any(c in text for c in '¿?'):
        return None
    plain = ''.join(c for c in unicodedata.normalize('NFD', text.casefold())
                    if unicodedata.category(c) != 'Mn')
    tasks = re.findall(r'\btask-\d+\b', plain)
    plain = re.sub(r'\btask-\d+\b', '', plain)
    words = re.findall(r'\w+', plain)
    if not words or len(words) + len(tasks) > 6 or len(tasks) > 1:
        return None
    if set(words) & {'que', 'como', 'cual', 'quien', 'donde', 'cuando', 'hola'}:
        return None
    fillers = {'pues', 'venga', 'va', 'vale', 'ya', 'cono', 'cano', 'joder', 'hostia', 'tio',
               'porfa', 'ahora'}
    while len(words) > 1:
        if words[:2] == ['por', 'favor']:
            words = words[2:]
        elif words[-2:] == ['por', 'favor']:
            words = words[:-2]
        elif words[-1] in fillers:
            words = words[:-1]
        elif words[0] in fillers:
            words = words[1:]
        else:
            break
    commands = ('dale', 'enga', 'venga', 'adelante', 'hazlo', 'sigue', 'sigue con ello', 'continua',
                'empieza', 'arranca', 'ponte', 'ponte con ello', 'termina', 'terminalo', 'acaba',
                'acabalo', 'termina la tarea', 'termina las tareas', 'ejecuta', 'ejecutalo', 'lanzalo',
                'tira', 'a por ello')
    for command in commands:
        expected = command.split()
        if len(words) == len(expected) and all(
                a == b or bool(difflib.get_close_matches(a, [b], n=1, cutoff=0.8))
                for a, b in zip(words, expected)):
            return 'go', tasks[0].upper() if tasks else None
    return None


@dataclass(frozen=True)
class Intent:
    kind: str = 'unknown'
    project_id: str | None = None
    repo_url: str | None = None
    editor: str | None = None
    instruction: str = ''
    options: list[str] = field(default_factory=list)
    requested_name: str | None = None


def parse(text: str, projects: list, repos: list[dict] | None = None, folders: list | None = None,
          *, strict: bool = False) -> Intent:
    if not isinstance(text, str):
        return Intent()
    match = _REQUEST.match(text) or _OPEN.match(text)
    if not match:
        normalized = normalize(text)
        known = {project_key(n) for p in projects for n in (p.id, p.name)}
        known.update(project_key(p.name) for p in folders or [])
        known.update(project_key(r['name']) for r in repos or [])
        raw_known = [n for p in projects for n in (p.id, p.name)] + [p.name for p in folders or []] + [r['name'] for r in repos or []]
        seen_norm: set[str] = set()
        known_names: list[str] = []
        for n in sorted(raw_known, key=lambda x: len(normalize(x)), reverse=True):
            norm = normalize(n)
            if norm and norm not in seen_norm:
                seen_norm.add(norm)
                known_names.append(n)
        reference_candidate = None
        for ref in _NAMED.finditer(text):
            tail = re.split(r'[?!.,;:\n]', text[ref.start(1):], maxsplit=1)[0]
            tail_norm = normalize(tail)
            candidate = ref[1]
            for n in known_names:
                norm = normalize(n)
                if tail_norm == norm or tail_norm.startswith(norm + ' '):
                    candidate = n
                    break
            if ref[0].lower().startswith('en ') and (
                normalize(candidate) in _NON_PROJECT_NAMES or project_key(candidate) not in known
            ):
                continue
            reference_candidate = candidate
            break
        if reference_candidate is not None:
            found = parse('haz el proyecto ' + reference_candidate, projects, repos, folders, strict=strict)
            # Los registrados conservan la clasificación de encargo/pregunta de abajo.
            if not found.project_id:
                return Intent(found.kind, found.project_id, found.repo_url, found.editor, text.strip(),
                              found.options, found.requested_name)
        # Un nombre local/remoto presente en la frase tiene prioridad sobre el proyecto activo.
        registered = {project_key(n) for p in projects for n in (p.id, p.name)}
        for name in [*(p.name for p in folders or []), *(r['name'] for r in repos or [])]:
            if project_key(name) in registered:
                continue
            if _matches_project_name(normalized, name):
                found = parse('haz el proyecto ' + name, projects, repos, folders, strict=strict)
                return Intent(found.kind, found.project_id, found.repo_url, found.editor, text.strip(),
                              found.options, found.requested_name)
    if not match:
        named = [p for p in projects if any(_matches_project_name(normalized, n) for n in (p.id, p.name))]
        if len(named) > 1:
            return Intent('ambiguous', options=[p.id for p in named])
        if named:
            action_text = _actionable_text(text)
            question = (text.strip().startswith('¿') or text.strip().endswith('?')
                        or bool(_QUESTION_START.search(normalized)) or bool(_QUESTION_PHRASE.search(normalized)))
            actionable = (_WORK.search(action_text) or _EFFECT.search(action_text)
                          or (_GENERAL_VERB.search(action_text) if question else _GENERAL.search(normalized)))
            if actionable:
                return Intent('work', project_id=named[0].id, instruction=text.strip())
            return (Intent('question', project_id=named[0].id, instruction=text.strip())
                    if question else Intent())
        if _PROJECT.search(normalized):
            return Intent()
        if _GENERAL.search(normalized) or _EFFECT.search(normalized):
            return Intent('general_action' if _EFFECT.search(normalized) else 'general',
                          instruction=text.strip())
        return Intent()
    verb, rest = match.groups()
    opening = normalize(verb) in ('abre', 'abrir', 'abreme')
    # «abre X [en EDITOR] y ENCARGO»: el encargo empieza en el primer « y », aunque su verbo tenga erratas.
    parts = re.split(r'\s+y\s+', rest, maxsplit=1, flags=re.I)
    name = parts[0]
    instruction = parts[1].strip() if len(parts) == 2 else ('' if opening else text.strip())
    editor = None
    editor_match = re.search(r'\s+en\s+(.+?)\s*$', name, re.I)
    if editor_match:
        guessed = editor_from(editor_match[1])
        if guessed:
            editor = guessed
            name = name[:editor_match.start()]
    wanted = normalize(name)
    if not wanted:
        return Intent()

    key = project_key
    exact_projects = [p for p in projects if key(name) in (key(p.id), key(p.name))]
    local_folders = [p for p in folders or [] if key(name) == key(p.name)]
    exact_repos = [r for r in repos or [] if key(name) == key(r['name'])]
    if not exact_projects and local_folders:
        if len(local_folders) > 1:
            return Intent('ambiguous', options=[p.name for p in local_folders])
        return Intent('unregistered', editor=editor or ('vscode' if opening else None),
                      instruction=instruction, requested_name=name.strip())
    if not exact_projects and exact_repos:
        if len(exact_repos) > 1:
            return Intent('ambiguous', options=[r['name'] for r in exact_repos])
        return Intent('clone_and_work' if instruction else 'clone', repo_url=exact_repos[0]['url'],
                      editor=editor or ('vscode' if opening else None), instruction=instruction,
                      requested_name=name.strip())

    def candidates(rows: list, local: bool) -> list:
        def names(row: object) -> list[str]:
            return [normalize(row.id), normalize(row.name)] if local else [normalize(row['name'])]
        exact = [row for row in rows if key(name) in [key(n) for n in names(row)]]
        if exact:
            return exact
        similar = [row for row in rows if any(n.startswith(wanted + ' ') or
                   difflib.SequenceMatcher(None, wanted, n).ratio() >= .86 for n in names(row))]
        return similar if not strict or len(similar) > 1 else []

    for rows, local in ((projects, True), (repos or [], False)):
        found = candidates(rows, local)
        if len(found) > 1:
            return Intent('ambiguous', options=[p.id if local else p['name'] for p in found])
        if found:
            row = found[0]
            kind = ('open_and_work' if opening and instruction else 'open' if opening else 'work') if local else (
                'clone_and_work' if instruction else 'clone')
            return Intent(kind, row.id if local else None, None if local else row['url'],
                          editor or ('vscode' if opening else None), instruction)
    return Intent('unregistered' if strict else 'unknown', requested_name=name.strip(),
                  editor=editor or ('vscode' if opening else None),
                  instruction=instruction)
