"""Una confirmación del alcance, decisiones autónomas y entrega separada."""

from __future__ import annotations

import subprocess
import threading
from types import SimpleNamespace
from unittest import mock

from hefesto import adapters, loop, roadmap, router, telegram, telegram_ops, trust, workspaces
from hefesto.adapters.base import AdapterResult
from hefesto.util import HefestoError
from tests.test_telegram import FakeTransport, OWNER, STRANGER
from tests.test_telegram_decisions import CORE
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic

BRIEF = '• Corregir el calendario.\n• Conservar los demás módulos.\n• Comprobar sus pruebas.'


class AutonomyTests(OpsCase):
    def setUp(self):
        super().setUp()
        workspaces.bind(GROUP, 10, 'demo')
        task = roadmap.load_valid(self.project).tasks[0]
        trust.approve_tasks(self.project, {task.id: trust.verify_hash(task.verify)}, channel='telegram')
        self.transport = FakeTransport()
        self.calls = []
        self.executor = mock.Mock(side_effect=self.execute)
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 200), self.transport,
            ops=self.store, executor=self.executor, audit_path=self.tmp / 'autonomy-audit.jsonl')
        self.addCleanup(self.gateway.close)
        self.understand = mock.patch.object(self.gateway, '_understand', return_value=BRIEF).start()
        self.addCleanup(mock.patch.stopall)

    def execute(self, op):
        self.calls.append(op)
        if op['action'] == 'run':
            roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', 'TASK-001', 'x')
        return ok_result()

    def say(self, text):
        return '\n'.join(self.gateway.handle(topic(text, 10)))

    def button(self, op, choice='ok', actor=OWNER, thread=10):
        return '\n'.join(self.gateway.handle({'callback_query': {
            'id': 'brief-button', 'from': {'id': actor}, 'message': topic('', thread)['message'],
            'data': choice + ':' + op['id']}}))

    def request(self):
        self.say('Corrige el calendario')
        return self.store.pending(OWNER, GROUP, 10)[0]

    def keyboards(self):
        return [p['reply_markup']['inline_keyboard'] for method, p in self.transport.calls
                if method == 'sendMessage' and p.get('reply_markup')]

    def test_request_has_one_summary_and_two_separate_buttons_without_execution(self):
        op = self.request()
        messages = [p['text'] for method, p in self.transport.calls if method == 'sendMessage']
        summaries = [m for m in messages if m.startswith('📝 Esto es lo que he entendido')]
        self.assertEqual(len(summaries), 1)
        self.assertIn(BRIEF, summaries[0])
        self.assertEqual([[b['text'] for b in row] for row in self.keyboards()[0]],
                         [['✅ Adelante'], ['✏️ Corregir']])
        self.assertEqual(op['scope']['confirmed_brief'], BRIEF)
        self.executor.assert_not_called()

    def test_correction_rewrites_and_revokes_old_summary(self):
        op = self.request()
        self.assertIn('Escribe la corrección', self.button(op, 'fix'))
        self.say('Solo cambia la vista mensual')
        replacement = self.store.pending(OWNER, GROUP, 10)[0]
        self.assertEqual(self.store.get(op['id'])['status'], 'rejected')
        self.assertIn('Solo cambia la vista mensual', replacement['instruction'])
        self.assertEqual(replacement['brief_revision'], 1)
        self.assertIn('Solo cambia la vista mensual', self.understand.call_args.args[1])
        self.button(op)
        self.executor.assert_not_called()

    def test_corrections_are_limited_to_three_rounds(self):
        op = self.request()
        for revision in range(3):
            self.button(op, 'fix')
            self.say(f'Conserva además el detalle {revision}')
            op = self.store.pending(OWNER, GROUP, 10)[0]
        self.assertIn('tres veces', self.button(op, 'fix'))
        self.assertEqual(self.understand.call_count, 4)
        self.executor.assert_not_called()

    def test_confirmation_runs_to_completion_with_only_final_deploy_buttons(self):
        op = self.request()
        self.transport.calls.clear()
        reply = self.button(op)
        self.assertIn('✅ Todo terminado', reply)
        self.assertIn('🚀 ¿Despliego?', reply)
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertEqual(len(self.keyboards()), 1)
        self.assertEqual(self.keyboards()[0][0][0]['text'], '🚀 Desplegar')
        for call in self.calls:
            self.assertIn('El propietario ya confirmó este alcance. No hagas preguntas', call['instruction'])
            self.assertIn('.hefesto/DECISIONS.md', call['instruction'])
            self.assertIn(BRIEF, call['instruction'])

    def test_natural_yes_and_number_approve_the_summary(self):
        for answer in ('dale', 'sí', '1'):
            with self.subTest(answer=answer):
                op = self.request()
                self.assertIn('Todo terminado', self.say(answer))
                self.assertEqual(self.store.get(op['id'])['status'], 'done')
                for pending in self.store.pending(OWNER, GROUP, 10):
                    self.store.reject(pending['id'], OWNER)

    def test_design_decision_is_ignored_and_execution_continues(self):
        original = self.execute
        self.executor.side_effect = lambda op: ok_result(summary=CORE) if op['action'] == 'plan' else original(op)
        op = self.request()
        reply = self.button(op)
        self.assertIn('Todo terminado', reply)
        self.assertNotIn('Necesito que decidas', reply)
        self.assertFalse(any(item.get('decision_request') for item in self.store.list()))

    def test_sensitive_decision_still_asks(self):
        self.executor.side_effect = lambda op: ok_result(summary=CORE.replace(
            '¿el diseño nuevo es el bueno?', '¿quieres desplegar en producción?'))
        op = self.request()
        self.button(op)
        saved = self.store.get(op['id'])
        self.assertEqual(saved['status'], 'paused')
        self.assertIn('desplegar', self.store.get(saved['waiting_for'])['decision_request']['question'])
        self.executor.assert_called_once()

    def test_recoverable_failure_retries_without_paused_message(self):
        original = self.execute
        failed = False

        def execute(op):
            nonlocal failed
            if op['action'] == 'run' and not failed:
                failed = True
                return ok_result(ok=False, summary='Fallo de prueba recuperable')
            return original(op)

        self.executor.side_effect = execute
        reply = self.button(self.request())
        self.assertIn('Todo terminado', reply)
        self.assertNotIn('pausad', str(self.transport.calls).lower())

    def test_other_actor_or_topic_cannot_correct_or_approve(self):
        op = self.request()
        self.button(op, 'fix', STRANGER)
        self.button(op, 'fix', thread=11)
        self.button(op, actor=STRANGER)
        self.assertFalse(self.gateway._brief_edits)
        self.executor.assert_not_called()

    def test_brief_is_bound_to_approval_digest(self):
        op = self.request()
        op = self.store.approve(op['id'], OWNER, GROUP, 10)
        op['scope']['confirmed_brief'] = 'Otro alcance'
        with self.assertRaises(HefestoError):
            self.store.execute(op, self.executor)
        self.executor.assert_not_called()

    def test_live_understanding_runs_in_background(self):
        entered, release = threading.Event(), threading.Event()

        def understand(*args):
            entered.set()
            release.wait(5)
            return BRIEF

        self.understand.side_effect = understand
        self.gateway.background = True
        try:
            self.say('Corrige el calendario')
            self.assertTrue(entered.wait(2))
            self.executor.assert_not_called()
        finally:
            release.set()
            self.gateway.close()
        self.assertEqual(len(self.keyboards()), 1)

    def test_default_executor_sends_confirmed_scope_to_every_core_step(self):
        self.gateway.executor = telegram_ops.default_executor
        cli_calls = []

        def cli(args, **kwargs):
            cli_calls.append(args)
            self.assertFalse(kwargs['shell'])
            self.assertEqual(args[5:8], ['run', 'core', '--'])
            self.assertIn('No hagas preguntas', args[-1])
            return subprocess.CompletedProcess(args, 0, 'Pruebas: OK', '')

        def core(call):
            self.assertTrue(call.orchestrator)
            self.assertIn('No hagas preguntas', call.prompt)
            self.assertIn(BRIEF, call.prompt)
            roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', 'TASK-001', 'x')
            return AdapterResult(True, 'codex', 'default', 'Pruebas: OK', None, 'unknown', '')

        adapter = mock.Mock()
        adapter.run.side_effect = core
        op = self.request()
        with mock.patch.object(telegram_ops.subprocess, 'run', side_effect=cli), \
                mock.patch.object(telegram_ops.gitops, 'out', return_value='main'), \
                mock.patch.object(telegram_ops.gitops, 'current_branch', return_value='main'), \
                mock.patch.object(loop, '_choose', return_value=('codex', 'codex')), \
                mock.patch.object(adapters, 'get', return_value=adapter):
            reply = self.button(op)
        self.assertIn('Todo terminado', reply)
        self.assertEqual(len(cli_calls), 1)
        adapter.run.assert_called_once()


class UnderstandingTests(OpsCase):
    def test_core_chain_uses_read_only_adapter_and_project_context(self):
        (self.project / 'PRODUCT.md').write_text('Producto calendario', encoding='utf-8')
        (self.project / 'DESIGN.md').write_text('Diseño actual', encoding='utf-8')
        project = workspaces.resolve('demo')
        adapter = mock.Mock()
        adapter.run.return_value = SimpleNamespace(success=True, summary='ENTENDIDO:\n' + BRIEF)
        hop = router.Hop('codex', 'codex:default', 'elegido: prueba')
        with mock.patch.object(router, 'plan_route', return_value=[hop]) as route, \
                mock.patch.object(adapters, 'get', return_value=adapter):
            self.assertEqual(telegram.Gateway._understand(project, 'Corrige el calendario'), BRIEF)
        self.assertEqual(route.call_args.args[1], 'core')
        call = adapter.run.call_args.args[0]
        self.assertTrue(call.read_only)
        self.assertFalse(call.orchestrator)
        for text in ('Producto calendario', 'Diseño actual', 'TASK-001', 'ENTENDIDO:'):
            self.assertIn(text, call.prompt)

    def test_unavailable_core_and_malformed_summary_fall_back_to_request(self):
        project = workspaces.resolve('demo')
        with mock.patch.object(router, 'plan_route', return_value=[]):
            self.assertEqual(telegram.Gateway._understand(project, 'Corrige el calendario'),
                             '• Corrige el calendario')
        adapter = mock.Mock()
        adapter.run.return_value = SimpleNamespace(success=True, summary='¿Qué quieres hacer?')
        with mock.patch.object(router, 'plan_route', return_value=[
                router.Hop('codex', 'codex:default', 'elegido')]), \
                mock.patch.object(adapters, 'get', return_value=adapter):
            self.assertEqual(telegram.Gateway._understand(project, 'Corrige el calendario'),
                             '• Corrige el calendario')
