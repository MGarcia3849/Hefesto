"""Regresiones de salida limpia de Telegram para TASK-4702."""

from __future__ import annotations

import json
from pathlib import Path

from hefesto import telegram, telegram_progress
from tests.helpers import HefestoTestCase
from tests.test_telegram_ops import OpsCase


class CleanResultTests(HefestoTestCase):
    def test_operation_result_omits_empty_fields_internal_warnings_and_duplicate_lines(self) -> None:
        done = {
            'id': 'OP-1', 'action': 'run', 'project': 'demo', 'status': 'done',
            'result': {
                'ok': True, 'branch': '', 'files': [], 'diff': '', 'tests': '',
                'summary': ('Movimiento: enlace no versionado omitido: cache/link\n'
                            'Omitidos 46 enlaces no versionados (omitido: cache/link)\n'
                            'Resumen útil\nResumen útil\n'
                            'Movimiento: no versionado desaparecido: cache/gone\n'),
            },
        }
        text = telegram.Gateway._result_text(done)
        for empty in ('Rama:', 'Ficheros:', 'Diff:', 'Pruebas:', 'Movimiento:', 'Omitidos 46'):
            self.assertNotIn(empty, text)
        self.assertEqual(text.count('Resumen útil'), 1)

    def test_approval_description_has_buttons_yes_no_and_discreet_text_alternative(self) -> None:
        case = OpsCase(methodName='setUp')
        case.setUp()
        try:
            op = case.create()
            text = case.store.describe(op)
            self.assertIn('Adelante', text)
            self.assertIn('sí/no', text)
            self.assertNotIn('Comando de aprobación', text)
            self.assertIn(f'o escribe: /approve {op["id"]}', text.splitlines()[-1])
            self.assertIn(op['id'], text)
        finally:
            case.tearDown()

    def test_progress_paths_are_relative_or_abbreviated(self) -> None:
        root = self.tmp / 'project'
        root.mkdir()
        inside = root / 'lib' / 'x.dart'
        self.assertEqual(telegram_progress._readable_paths(str(inside), root), 'lib/x.dart')
        outside = self.tmp / 'secret' / 'notes.txt'
        self.assertEqual(telegram_progress._readable_paths(str(outside), root), 'notes.txt')
        memory = Path.home() / '.claude' / 'projects' / 'demo' / 'memory' / 'MEMORY.md'
        self.assertEqual(telegram_progress._readable_paths(str(memory), root), 'memoria de Claude')
        self.assertEqual(telegram_progress.readable(str(inside), root), str(inside))

    def test_settings_keep_edit_denies_and_remove_write_denies(self) -> None:
        for path in (Path('.claude/settings.json'), Path('templates/project/.claude/settings.json')):
            with self.subTest(path=path):
                data = json.loads(path.read_text(encoding='utf-8'))
                deny = data['permissions']['deny']
                self.assertIn('Edit(./.hefesto/state.json)', deny)
                self.assertIn('Edit(./.hefesto/trust.json)', deny)
                self.assertFalse(any(item.startswith('Write(./.hefesto/') for item in deny))
