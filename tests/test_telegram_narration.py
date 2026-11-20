"""Narración de paquetes, herramientas y acuses inmediatos para Telegram."""

from __future__ import annotations

import json
import threading
from unittest import mock
from hefesto import telegram, telegram_progress
from tests.helpers import HefestoTestCase
from tests.test_telegram import FakeTransport, OWNER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic


class NarrationTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_project()
        self.home = self.project / '.hefesto'
        self.packets = self.home / 'logs' / 'packets'
        self.runs = self.home / 'logs' / 'runs'
        self.packets.mkdir(parents=True)
        self.runs.mkdir(parents=True)
        self.now = [0.0]
        self.tracker = telegram_progress.Tracker(self.project, 0, lambda: self.now[0])

    def test_new_packet_names_skills_and_design_context_once(self) -> None:
        packet = self.packets / 'TASK-005-visual-abc123.md'
        packet.write_text('# Skills\n- `hefesto-skill-frontend-taste`\n\n'
                          'Incluye `PRODUCT.md`, `DESIGN.md` y tokens de diseño.\n', encoding='utf-8')
        lines = '\n'.join(self.tracker.poll())
        self.assertIn('📦 El diseñador prepara TASK-005', lines)
        self.assertIn('hefesto-skill-frontend-taste', lines)
        self.assertIn('🎨 Sistema de diseño cargado: DESIGN.md, PRODUCT.md, tokens', lines)
        self.assertEqual(self.tracker.poll(), [])

    def test_run_stream_json_tools_are_incremental_and_never_include_content(self) -> None:
        log = self.runs / 'run-claude.log'
        log.write_text('$ claude -p\n--- stdout ---\n', encoding='utf-8')
        self.tracker.run_tools.clear()
        read = {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'name': 'Read', 'input': {'file_path': 'src/main.py'}}]}}
        edit = {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'name': 'Edit', 'input': {'file_path': 'src/main.py',
                                                            'new_string': 'PRIVATE CONTENT'}}]}}
        bash = {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'name': 'Bash', 'input': {'command': 'python -m unittest'}}]}}
        with log.open('a', encoding='utf-8') as stream:
            stream.write('\n'.join(json.dumps(item) for item in (read, read, edit, bash)) + '\n')
            stream.write('not json\n')
        lines = '\n'.join(self.tracker.poll())
        self.assertEqual(lines.count('🔎 Leyendo src/main.py'), 1)
        self.assertIn('✏️ Editando src/main.py', lines)
        self.assertIn('🧪 Ejecutando pruebas', lines)
        self.assertNotIn('PRIVATE CONTENT', lines)
        self.assertEqual(self.tracker.poll(), [])

    def test_delegation_completion_mentions_natural_role_and_task(self) -> None:
        path = self.home / 'logs' / 'delegations.jsonl'
        path.write_text('', encoding='utf-8')
        self.tracker.offsets[path] = 0
        with path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'event': 'end', 'role': 'visual', 'task_id': 'TASK-005',
                                     'success': True}) + '\n')
        self.assertIn('✓ El diseñador terminó TASK-005', '\n'.join(self.tracker.poll()))


class ImmediateTelegramTests(OpsCase):
    def test_button_ack_and_start_edit_precede_execution(self) -> None:
        from hefesto import workspaces

        workspaces.bind(GROUP, 10, 'demo')
        transport = FakeTransport()
        order = []

        def execute(op):
            order.append('execute')
            return ok_result()

        gateway = telegram.Gateway(telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100),
                                   transport, ops=self.store, executor=execute)
        self.addCleanup(gateway.close)
        op = self.create('auto')
        original = topic('Propuesta', 10)['message']
        original['from'] = {'id': 123456, 'is_bot': True}
        transport.calls.clear()
        original_transport = gateway.transport

        def record(method, params):
            if method in ('answerCallbackQuery', 'editMessageText'):
                order.append(method)
            return original_transport(method, params)

        gateway.transport = record
        gateway.handle({'callback_query': {'id': 'callback-fast', 'from': {'id': OWNER}, 'message': original,
                                           'data': 'ok:' + op['id']}})
        self.assertLess(order.index('answerCallbackQuery'), order.index('execute'))
        self.assertLess(order.index('editMessageText'), order.index('execute'))
        self.assertIn('Lanzando el orquestador', transport.calls[1][1]['text'])

    def test_text_starts_typing_and_sends_first_status(self) -> None:
        transport = FakeTransport()
        gateway = telegram.Gateway(telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), transport,
                                   ops=self.store, executor=lambda _op: ok_result())
        self.addCleanup(gateway.close)
        gateway.handle(topic('¿Cómo va mi proyecto?', 10))
        methods = [method for method, _params in transport.calls]
        self.assertEqual(methods[:2], ['sendChatAction', 'sendMessage'])
        self.assertEqual(transport.calls[0][1]['action'], 'typing')
        self.assertEqual(transport.calls[1][1]['text'], '💭 Consultando a Hermes…')

    def test_hermes_reply_runs_in_background_and_uses_a_new_message(self) -> None:
        from hefesto import hermes_bridge, workspaces

        workspaces.bind(GROUP, 10, 'demo')
        transport = FakeTransport()
        gateway = telegram.Gateway(telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), transport,
                                   ops=self.store, background=True)
        self.addCleanup(gateway.close)
        started, release = threading.Event(), threading.Event()

        def answer(*_args, **_kwargs):
            started.set()
            release.wait(2)
            return 'Hermes terminó.'

        with mock.patch.object(hermes_bridge, 'find_hermes', return_value=object()), \
             mock.patch.object(gateway, '_project_question', side_effect=answer):
            gateway.handle(topic('¿Qué hace este proyecto?', 10))
            self.assertTrue(started.wait(1))
            self.assertFalse(any(params.get('text') == 'Hermes terminó.' for method, params in transport.calls
                                 if method == 'sendMessage'))
            release.set()
            for worker in gateway._workers:
                worker.join(2)
        self.assertTrue(any(params.get('text') == 'Hermes terminó.' for method, params in transport.calls
                            if method == 'sendMessage'))

