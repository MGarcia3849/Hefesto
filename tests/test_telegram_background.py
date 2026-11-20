"""Background approvals acknowledge first, persist state and notify the original conversation."""

from __future__ import annotations

import threading
from unittest import mock

from hefesto import hermes_bridge, telegram, telegram_ops, workspaces
from tests.helpers import tty
from tests.test_telegram import FakeTransport, OWNER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic


class BackgroundTests(OpsCase):
    def setUp(self) -> None:
        super().setUp()
        workspaces.bind(GROUP, 10, 'demo')
        self.entered = threading.Event()
        self.release = threading.Event()
        self.transport = FakeTransport()

        def execute(op: dict) -> dict:
            self.entered.set()
            if not self.release.wait(10):
                raise RuntimeError('Test executor timed out')
            return ok_result()

        self.executor = mock.Mock(side_effect=execute)
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), self.transport,
            status=lambda: 'Estado global', audit_path=self.tmp / 'background-audit.jsonl',
            ops=self.store, executor=self.executor, background=True)
        self.addCleanup(self.gateway.close)
        self.addCleanup(self.release.set)

    def say(self, text: str, thread: int = 10) -> str:
        return '\n'.join(self.gateway.handle(topic(text, thread)))

    def button(self, op: dict) -> str:
        message = topic('Propuesta', 10)['message']
        return '\n'.join(self.gateway.handle({'callback_query': {
            'id': 'background-button', 'from': {'id': OWNER}, 'message': message,
            'data': 'ok:' + op['id']}}))

    def finish(self) -> None:
        self.release.set()
        self.gateway.close()

    def test_approval_returns_before_executor_and_gateway_answers_other_messages(self) -> None:
        op = self.create()
        returned = threading.Event()
        replies = []

        def approve() -> None:
            replies.append(self.say('/approve ' + op['id']))
            returned.set()

        handler = threading.Thread(target=approve, daemon=True)
        handler.start()
        try:
            self.assertTrue(returned.wait(2), 'Approval waited for the executor')
            self.assertIn('⏳ En marcha: plan en demo.', replies[0])
            self.assertTrue(self.entered.wait(2))
            self.assertEqual(self.store.get(op['id'])['status'], 'running')
            self.assertIn('/status', self.say('/help'))
            self.assertFalse(any('completada' in text for text in self.transport.sent()))
        finally:
            self.release.set()
            handler.join(3)
        self.gateway.close()
        results = [p for method, p in self.transport.calls if method == 'sendMessage'
                   and 'completada' in p['text']]
        self.assertEqual(len(results), 1)
        self.assertEqual((results[0]['chat_id'], results[0]['message_thread_id']), (GROUP, 10))
        self.assertIn('hecho', results[0]['text'])
        self.assertEqual(self.store.get(op['id'])['status'], 'done')

    def test_button_sends_new_result_and_edits_original_after_acknowledgement(self) -> None:
        op = self.create()
        self.assertIn('En marcha', self.button(op))
        self.finish()
        edits = [p for method, p in self.transport.calls if method == 'editMessageText']
        self.assertIn('En marcha', edits[0]['text'])
        self.assertIn('completada', edits[-1]['text'])
        self.assertEqual(edits[0]['message_id'], edits[-1]['message_id'])
        self.assertTrue(any('completada' in text for text in self.transport.sent()))

    def test_natural_approval_uses_background_executor(self) -> None:
        op = self.create()
        self.assertIn('En marcha', self.say('sí'))
        self.finish()
        self.assertEqual(self.store.get(op['id'])['status'], 'done')

    def test_fast_button_result_cannot_be_overwritten_by_acknowledgement(self) -> None:
        self.executor.side_effect = None
        self.executor.return_value = ok_result()
        self.button(self.create())
        self.finish()
        texts = [params['text'] for method, params in self.transport.calls
                 if method in ('sendMessage', 'editMessageText')]
        self.assertIn('En marcha', texts[0])
        self.assertIn('completada', texts[-1])

    def test_button_pin_keeps_original_message_for_completion(self) -> None:
        with tty(True, []):
            telegram_ops.set_pin('4826')
        op = self.create('push', instruction='')
        self.assertIn('PIN', self.button(op))
        self.assertIn('En marcha', self.say('4826'))
        self.finish()
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertTrue(any(method == 'editMessageText' and 'completada' in params['text']
                            for method, params in self.transport.calls))

    def test_executor_failure_notifies_and_worker_accepts_another_job(self) -> None:
        self.executor.side_effect = RuntimeError('fallo controlado')
        first = self.create()
        self.say('/approve ' + first['id'])
        for jobs in self.gateway._queues.values():
            jobs.join()
        self.assertEqual(self.store.get(first['id'])['status'], 'failed')
        self.assertTrue(any('falló' in text and 'fallo controlado' in text for text in self.transport.sent()))
        self.executor.side_effect = None
        self.executor.return_value = ok_result()
        second = self.create()
        self.say('/approve ' + second['id'])
        self.finish()
        self.assertEqual(self.store.get(second['id'])['status'], 'done')

    def test_status_and_general_question_include_running_action_project_and_start(self) -> None:
        op = self.create()
        self.say('/approve ' + op['id'])
        for text in ('/status', '¿cómo va?'):
            reply = self.say(text)
            self.assertIn('plan en demo', reply)
            self.assertIn('inicio:', reply)
        workspaces.unbind(GROUP, 10)
        self.assertIn('plan en demo', self.say('¿cómo va?'))

    def test_same_project_jobs_are_serial_and_queued_state_is_persisted(self) -> None:
        first, second = self.create(), self.create()
        self.say('/approve ' + first['id'])
        self.assertTrue(self.entered.wait(2))
        self.say('/approve ' + second['id'])
        self.assertEqual(self.executor.call_count, 1)
        self.assertEqual(self.store.get(second['id'])['status'], 'running')
        self.finish()
        self.assertEqual([call.args[0]['id'] for call in self.executor.call_args_list],
                         [first['id'], second['id']])
        self.assertTrue(all(self.store.get(op['id'])['status'] == 'done' for op in (first, second)))
        self.assertTrue(all(not worker.is_alive() for worker in self.gateway._workers))

    def test_restart_recovery_fails_running_and_queued_jobs_without_late_success(self) -> None:
        first, second = self.create(), self.create()
        self.say('/approve ' + first['id'])
        self.assertTrue(self.entered.wait(2))
        self.say('/approve ' + second['id'])
        restarted = telegram_ops.Store(self.store.path, clock=lambda: self.now[0])
        self.assertEqual(set(restarted.recover()), {first['id'], second['id']})
        self.finish()
        self.assertTrue(all(restarted.get(op['id'])['status'] == 'failed' for op in (first, second)))
        self.assertEqual(self.executor.call_count, 1)

    def test_live_run_enables_background_and_closes_gateway(self) -> None:
        self.gateway.background = False
        with mock.patch.object(telegram, '_run_locked', return_value=0):
            self.assertEqual(telegram.run(self.gateway), 0)
        self.assertTrue(self.gateway.background)
        self.assertTrue(self.gateway._closed)

    def test_different_projects_can_run_concurrently(self) -> None:
        folder = self.tmp / 'other'
        folder.mkdir()
        with tty(True):
            other = workspaces.add_project('other', folder)
        workspaces.bind(GROUP, 20, other.id)
        second_entered = threading.Event()

        def execute(op: dict) -> dict:
            (self.entered if op['project'] == 'demo' else second_entered).set()
            self.release.wait(10)
            return ok_result()

        self.executor.side_effect = execute
        first = self.create()
        second = self.store.create('plan', other, OWNER, GROUP, 20, 'arregla')
        self.say('/approve ' + first['id'])
        self.assertTrue(self.entered.wait(2))
        self.say('/approve ' + second['id'], thread=20)
        self.assertTrue(second_entered.wait(2), 'Another project was blocked by the first queue')
        self.finish()
        self.assertEqual(self.executor.call_count, 2)

    def test_background_execution_still_respects_external_write_slot(self) -> None:
        op = self.create()
        with workspaces.write_slot(self.ws_project):
            self.assertIn('En marcha', self.say('/approve ' + op['id']))
            self.finish()
        self.executor.assert_not_called()
        self.assertEqual(self.store.get(op['id'])['status'], 'failed')
        self.assertTrue(any('falló' in text for text in self.transport.sent()))

    def test_general_assistance_has_a_background_queue_without_project(self) -> None:
        op = self.store.create_assist('Escribe el documento aprobado dentro de Oficina', OWNER, GROUP, 10)
        with mock.patch.object(hermes_bridge, 'ask', return_value=hermes_bridge.Result(True, 'listo', [], 0)):
            self.assertIn('En marcha: assist en asistencia general', self.say('/approve ' + op['id']))
            self.finish()
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertTrue(any('listo' in text for text in self.transport.sent()))

    def test_repeated_approval_does_not_enqueue_twice(self) -> None:
        op = self.create()
        self.say('/approve ' + op['id'])
        self.assertNotIn('En marcha', self.say('/approve ' + op['id']))
        self.finish()
        self.executor.assert_called_once()

    def test_register_result_uses_registered_wording_in_tests(self) -> None:
        folder = self.tmp / 'repos' / 'nuevo'
        folder.mkdir(parents=True)
        with tty(True):
            workspaces.set_projects_root(folder.parent)
        op = self.store.create_register(folder, OWNER, GROUP, 10)
        self.assertIn('En marcha', self.say('/approve ' + op['id']))
        self.finish()
        result = self.store.get(op['id'])['result']
        self.assertTrue(result['ok'], result)
        self.assertIn('registrado', result['tests'])
        self.assertNotIn('clonado', result['tests'])
