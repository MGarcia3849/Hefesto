"""TASK-4505: órdenes breves deterministas y conversación sin comandos manuales."""

import subprocess
import tempfile
from pathlib import Path
from unittest import TestCase, mock

from hefesto import hermes_bridge as bridge, telegram, telegram_intent, workspaces
from tests.helpers import tty
from tests.test_telegram import FakeTransport, OWNER, STRANGER, message
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP


class GoIntentTests(TestCase):
    def test_short_orders_and_typoes(self):
        for text in ('Pues dale coño', 'enga', 'termina la tarea', 'sigue con ello', 'dale caño',
                     'venga', 'venga coño', 'adelante', 'hazlo', 'continúa', 'empieza', 'arranca',
                     'ponte con ello', 'termínalo', 'acábalo', 'termina las tareas', 'ejecuta',
                     'ejecútalo', 'lánzalo', 'tira', 'a por ello', 'por favor dale', 'dale por favor',
                     'sigue ahora', 'siguee', '¡Dale!'):
            with self.subTest(text=text):
                self.assertEqual(telegram_intent.go_command(text), ('go', None))

    def test_task_reference_preserves_identifier(self):
        self.assertEqual(telegram_intent.go_command('termina TASK-005'), ('go', 'TASK-005'))

    def test_questions_greetings_and_long_text_are_not_orders(self):
        for text in ('hola', '¿qué tal?', 'dale?', 'como sigue', 'que termina',
                     'dale y cambia el proyecto para que tenga login', 'arregla el calendario',
                     'termina TASK-005 y TASK-006', 'por favor', '', 'dale con otro'):
            with self.subTest(text=text):
                self.assertIsNone(telegram_intent.go_command(text))

    def test_hermes_commands_are_rewritten_and_other_sentences_survive(self):
        text = 'Estoy listo. Envía /project demo y luego /run.\nRevisa /approve ID\nSigo aquí.'
        reply = bridge.rewrite_commands(text)
        self.assertIn(bridge.GO_HINT, reply)
        self.assertIn('Estoy listo.', reply)
        self.assertIn('Sigo aquí.', reply)
        for command in ('/run', '/project', '/approve', '/plan', '/bind'):
            self.assertNotIn(command, bridge.rewrite_commands('Envía ' + command))
        self.assertEqual(bridge.rewrite_commands('Hola, ¿qué tal?'), 'Hola, ¿qué tal?')

    def test_soul_explains_execution_and_never_requests_gateway_commands(self):
        for mode in bridge.MODES:
            self.assertIn(bridge.CONVERSATION_RULE, bridge.soul_text(mode))
            self.assertIn(bridge.GO_HINT, bridge.soul_text(mode))

    def test_apply_profile_rewrites_existing_soul(self):
        with tempfile.TemporaryDirectory() as folder:
            profiles = Path(folder)
            name = bridge.PROFILES['lectura']
            (profiles / name).mkdir()
            soul = profiles / name / 'SOUL.md'
            soul.write_text('Identidad antigua', encoding='utf-8')
            with (mock.patch.object(bridge, '_profiles_dir', return_value=profiles),
                  mock.patch.object(bridge, 'find_hermes', return_value='hermes'),
                  mock.patch.object(bridge, '_primary_model', return_value={}),
                  mock.patch.object(bridge, '_hermes_cli', return_value=subprocess.CompletedProcess(
                      [], 0, stdout=name, stderr=''))):
                bridge.apply_profile(name, bridge.profile_settings('lectura'))
            self.assertEqual(soul.read_text(encoding='utf-8'), bridge.soul_text('lectura'))

    def test_conversation_rule_is_sent_to_hermes(self):
        with tempfile.TemporaryDirectory() as folder:
            with (mock.patch.object(bridge, 'find_hermes', return_value='hermes'),
                  mock.patch.object(bridge, '_snapshot', return_value={}),
                  mock.patch.object(bridge.subprocess, 'run', return_value=subprocess.CompletedProcess(
                      [], 0, stdout='{"type":"result","text":"Hola","exit_code":0}', stderr='')) as run):
                bridge.ask('hola', workdir=Path(folder), timeout=1)
            self.assertIn(bridge.CONVERSATION_RULE, run.call_args.kwargs['input'])
            self.assertTrue(run.call_args.kwargs['input'].endswith('hola'))


class GoGatewayTests(OpsCase):
    def setUp(self):
        super().setUp()
        workspaces.bind(GROUP, 10, 'demo')
        workspaces.select(OWNER, 'demo')
        self.transport = FakeTransport()
        self.executor = mock.Mock(return_value=ok_result())
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 200), self.transport,
            ops=self.store, executor=self.executor, audit_path=self.tmp / 'go-audit.jsonl')
        self.addCleanup(self.gateway.close)
        self.ask = mock.patch.object(bridge, 'ask', side_effect=AssertionError('No debe llamar a Hermes')).start()
        self.addCleanup(mock.patch.stopall)

    def say(self, text, actor=OWNER, chat=GROUP, thread=10):
        return '\n'.join(self.gateway.handle(message(
            text, user=actor, chat=chat, chat_type='private' if chat == actor else 'supergroup',
            message_thread_id=thread)))

    def test_orders_create_auto_instantly_with_buttons(self):
        for text in ('Pues dale coño', 'enga', 'termina la tarea', 'sigue con ello', 'dale caño'):
            with self.subTest(text=text):
                reply = self.say(text)
                op = self.store.list()[-1]
                self.assertEqual(op['action'], 'auto')
                self.assertEqual(op['scope']['instruction'], 'Continuar el ROADMAP de demo hasta terminarlo')
                self.assertIn('Adelante', reply)
                self.assertIn('ok:' + op['id'], str(self.transport.calls[-1]))
                self.store.reject(op['id'], OWNER)
        self.executor.assert_not_called()
        self.ask.assert_not_called()

    def test_orders_approve_pending_operation(self):
        for text in ('Pues dale coño', 'enga', 'termina la tarea', 'sigue con ello', 'dale caño'):
            with self.subTest(text=text):
                op = self.create('run')
                self.say(text)
                self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertEqual(self.executor.call_count, 5)

    def test_task_limit_is_bound_in_scope(self):
        self.say('termina TASK-005')
        op = self.store.list()[-1]
        self.assertEqual(op['action'], 'auto')
        self.assertEqual(op['instruction'], 'Terminar TASK-005')
        self.assertEqual(op['scope']['instruction'], 'Terminar TASK-005')

    def test_missing_project_asks_without_hermes(self):
        workspaces.unbind(GROUP, 10)
        self.assertIn('¿En qué proyecto?', self.say('dale'))
        self.assertEqual(self.store.list(), [])

    def test_named_registered_project_is_selected(self):
        workspaces.unbind(GROUP, 10)
        self.say('dale con demo')
        self.assertEqual(workspaces.active(GROUP, 10).id, 'demo')
        self.assertEqual(self.store.list()[-1]['project'], 'demo')

    def test_named_question_does_not_become_order(self):
        self.assertIsNone(self.gateway._go_request('¿dale con demo?', OWNER, GROUP, 10, 'supergroup'))
        self.assertEqual(self.store.list(), [])

    def test_unknown_named_project_never_uses_active_project(self):
        self.assertIn('No encuentro', self.say('sigue con desconocido'))
        self.assertEqual(self.store.list(), [])

    def test_private_selected_project_works(self):
        self.assertIn('Adelante', self.say('enga', chat=OWNER, thread=None))
        self.assertEqual(self.store.list()[-1]['chat'], OWNER)

    def test_wrong_actor_and_topic_do_not_approve(self):
        op = self.create('run')
        workspaces.bind(GROUP, 20, 'demo')
        self.say('dale', thread=20)
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')
        with mock.patch.object(self.gateway, '_report_incident', return_value='Incidencia'):
            self.say('dale', actor=STRANGER)
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')
        self.executor.assert_not_called()

    def test_collaborator_uses_restricted_paths(self):
        (self.project / 'src').mkdir(exist_ok=True)
        with tty(True):
            workspaces.add_user(222, 'demo', ['src'])
        self.say('dale', actor=222)
        op = self.store.list()[-1]
        self.assertEqual(op['scope']['paths'], ['src'])
        self.store.reject(op['id'], 222)
        op = self.store.create('run', workspaces.restrict(self.ws_project, ['src']), 222, GROUP, 10, 'cambio')
        self.say('Pues dale coño', actor=222)
        self.assertEqual(self.store.get(op['id'])['status'], 'done')

    def test_multiple_pending_operations_require_buttons(self):
        first, second = self.create('run'), self.create('plan')
        self.assertIn('¿Cuál operación?', self.say('dale'))
        self.assertEqual(self.store.get(first['id'])['status'], 'pending')
        self.assertEqual(self.store.get(second['id'])['status'], 'pending')
        self.executor.assert_not_called()

    def test_pin_operation_still_requires_pin(self):
        op = self.create('push')
        self.assertIn('PIN', self.say('dale'))
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')
        self.executor.assert_not_called()

    def test_conversation_prompt_and_response_filter(self):
        self.ask.side_effect = None
        self.ask.return_value = bridge.Result(True, 'Envía /project demo y luego /run.', [], 0)
        with mock.patch.object(bridge, 'find_hermes', return_value='hermes'):
            self.assertIn(bridge.GO_HINT, self.say('hola'))
            self.assertIn(bridge.CONVERSATION_RULE, self.ask.call_args.args[0])
            self.assertIn(bridge.GO_HINT, self.gateway._conversation('hola', OWNER, OWNER, None))
            self.ask.assert_called_with('hola', mode='lectura')
