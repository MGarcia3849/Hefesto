"""Conversational approvals use the same operation gates as explicit commands, entirely offline."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from hefesto import telegram, telegram_ops, util, workspaces
from tests.helpers import tty
from tests.test_telegram import FakeTransport, OWNER, STRANGER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic


class ButtonTests(OpsCase):
    def setUp(self) -> None:
        super().setUp()
        workspaces.bind(GROUP, 10, 'demo')
        self.transport = FakeTransport()
        self.executor = mock.Mock(return_value=ok_result())
        self.audit = self.tmp / 'buttons-audit.jsonl'
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER, STRANGER}), frozenset({GROUP}), 100),
            self.transport, clock=lambda: self.now[0], audit_path=self.audit,
            ops=self.store, executor=self.executor)

    def say(self, text: str, thread: int = 10, user: int = OWNER) -> str:
        return '\n'.join(self.gateway.handle(topic(text, thread, user=user)))

    def button(self, op: dict, choice: str = 'ok', user: int = OWNER,
               thread: int = 10, data: object = None) -> str:
        original = topic('Propuesta', thread)['message']
        original['from'] = {'id': 123456, 'is_bot': True}
        return '\n'.join(self.gateway.handle({'update_id': 2, 'callback_query': {
            'id': 'callback-2', 'from': {'id': user}, 'message': original,
            'data': data if data is not None else choice + ':' + op['id']}}))

    def pin_operation(self) -> dict:
        with tty(True, []):
            telegram_ops.set_pin('4826')
        return self.create('push', instruction='')

    def test_proposal_has_buttons_and_text_alternative(self) -> None:
        reply = self.say('/run')
        op = self.store.list()[0]
        params = self.transport.calls[-1][1]
        self.assertEqual(params['reply_markup'], {'inline_keyboard': [[
            {'text': '✅ Adelante', 'callback_data': 'ok:' + op['id']},
            {'text': '❌ Cancelar', 'callback_data': 'no:' + op['id']}]]})
        self.assertIn('responde sí/no', reply)
        self.assertIn('/approve', reply)

    def test_callback_executes_once_answers_and_edits(self) -> None:
        op = self.create()
        self.assertIn('completada', self.button(op))
        self.button(op)
        self.executor.assert_called_once()
        edits = [p for method, p in self.transport.calls if method == 'editMessageText']
        self.assertEqual(edits[0]['reply_markup'], {'inline_keyboard': []})
        self.assertTrue(any(m == 'answerCallbackQuery' for m, _ in self.transport.calls))
        self.assertEqual(util.read_jsonl(self.audit)[0]['command'], 'button')

    def test_cancel_rejects_without_execution(self) -> None:
        op = self.create()
        self.assertIn('rechazada', self.button(op, 'no'))
        self.assertEqual(self.store.get(op['id'])['status'], 'rejected')
        self.executor.assert_not_called()

    def test_other_authorized_user_cannot_decide_or_edit(self) -> None:
        op = self.create()
        self.button(op, user=STRANGER)
        self.button(op, 'no', user=STRANGER)
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')
        self.executor.assert_not_called()
        self.assertFalse(any(m == 'editMessageText' for m, _ in self.transport.calls))

    def test_unauthorized_user_is_denied(self) -> None:
        self.button(self.create(), user=888)
        self.executor.assert_not_called()

    def test_wrong_topic_and_chat_are_denied(self) -> None:
        op = self.create()
        self.button(op, thread=20)
        original = topic('Propuesta', 10)['message']
        original['chat']['id'] = GROUP - 1
        self.gateway.handle({'callback_query': {'id': 'other-chat', 'from': {'id': OWNER},
                                              'message': original, 'data': 'ok:' + op['id']}})
        self.executor.assert_not_called()

    def test_expired_callback_does_not_execute_or_reject(self) -> None:
        op = self.create()
        self.now[0] += 301
        self.button(op)
        self.button(op, 'no')
        self.executor.assert_not_called()
        self.assertEqual(self.store.get(op['id'])['status'], 'expired')

    def test_scope_change_and_stop_block_buttons(self) -> None:
        op = self.create('trust')
        path = self.project / '.hefesto' / 'ROADMAP.md'
        path.write_text(path.read_text(encoding='utf-8').replace('test -f', 'test -d'), encoding='utf-8')
        self.button(op)
        op2 = self.create()
        (self.project / '.hefesto' / 'STOP').write_text('STOP', encoding='utf-8')
        self.button(op2)
        self.executor.assert_not_called()

    def test_malformed_callbacks_have_no_effect(self) -> None:
        op = self.create()
        for data in ('other:' + op['id'], 'ok:', 'ok:' + op['id'] + ' extra', 42, {}):
            with self.subTest(data=data):
                self.button(op, data=data)
        self.executor.assert_not_called()
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')

    def test_short_affirmations_approve(self) -> None:
        for text in ('sí', 'si', 'vale', 'ok', 'adelante', 'hazlo', 'dale', 'venga', 'de acuerdo', ' SÍ '):
            with self.subTest(text=text):
                op = self.create()
                self.say(text)
                self.assertEqual(self.store.get(op['id'])['status'], 'done')

    def test_short_negations_reject(self) -> None:
        for text in ('no', 'cancela', 'cancelar', 'déjalo', 'dejalo', 'para'):
            with self.subTest(text=text):
                op = self.create()
                self.say(text)
                self.assertEqual(self.store.get(op['id'])['status'], 'rejected')
        self.executor.assert_not_called()

    def test_multiple_pending_asks_with_buttons(self) -> None:
        self.say('/plan Revisa el calendario')
        first = self.store.list()[-1]
        self.say('/plan Revisa el formulario')
        second = self.store.list()[-1]
        reply = self.say('sí')
        self.assertIn('¿Cuál operación?', reply)
        keyboard = self.transport.calls[-1][1]['reply_markup']['inline_keyboard']
        self.assertEqual({row[0]['callback_data'] for row in keyboard},
                         {'ok:' + first['id'], 'ok:' + second['id']})
        self.executor.assert_not_called()

    def test_long_sentence_does_not_approve(self) -> None:
        op = self.create()
        with mock.patch.object(self.gateway, '_operation_command', return_value='Conversación'):
            self.say('sí pero antes explica el cambio')
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')
        self.executor.assert_not_called()

    def test_no_pending_uses_normal_conversation(self) -> None:
        with mock.patch.object(self.gateway, '_operation_command', return_value='Conversación') as normal:
            self.assertEqual(self.say('sí'), 'Conversación')
        normal.assert_called_once()

    def test_pending_filter_uses_actor_topic_and_expiry(self) -> None:
        self.gateway.settings = telegram.Settings(
            frozenset({OWNER, STRANGER}), frozenset({GROUP}), 100, approval_ttl_minutes=5)
        self.say('/plan Revisa el calendario')
        expired = self.store.list()[-1]
        self.now[0] += 301
        other = self.create(actor=STRANGER)
        another_topic = self.create(thread=20)
        self.say('/plan Revisa el formulario')
        target = self.store.list()[-1]
        self.say('sí')
        self.assertEqual(self.store.get(target['id'])['status'], 'done')
        for op in (expired, other, another_topic):
            self.assertEqual(self.store.get(op['id'])['status'], 'pending')

    def test_pin_requested_consumed_deleted_and_never_audited(self) -> None:
        op = self.pin_operation()
        self.assertIn('Escribe tu PIN', self.button(op))
        self.executor.assert_not_called()
        self.assertIn('completada', self.say('4826'))
        self.executor.assert_called_once()
        deletes = [p for m, p in self.transport.calls if m == 'deleteMessage']
        self.assertEqual(deletes, [{'chat_id': GROUP, 'message_id': 1}])
        self.assertNotIn('4826', self.audit.read_text(encoding='utf-8'))
        self.assertEqual(util.read_jsonl(self.audit)[-1]['command'], 'pin')

    def test_yes_can_request_pin(self) -> None:
        self.pin_operation()
        self.assertIn('Escribe tu PIN', self.say('sí'))
        self.say('4826')
        self.executor.assert_called_once()

    def test_wrong_pin_retries_up_to_three(self) -> None:
        op = self.pin_operation()
        self.button(op)
        self.assertIn('no aceptado', self.say('0000'))
        self.button(op)  # does not reset retry count
        self.say('0000')
        self.assertIn('3 intentos', self.say('0000'))
        self.assertEqual(self.gateway._pin_pending, {})
        self.executor.assert_not_called()
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')

    def test_wrong_pin_then_correct_pin_executes(self) -> None:
        self.button(self.pin_operation())
        self.say('0000')
        self.executor.assert_not_called()
        self.say('4826')
        self.executor.assert_called_once()

    def test_expired_pin_is_deleted_and_does_not_reach_conversation(self) -> None:
        self.button(self.pin_operation())
        self.now[0] += 301
        with mock.patch.object(self.gateway, '_operation_command') as normal:
            self.assertIn('caducado', self.say('4826'))
        normal.assert_not_called()
        self.executor.assert_not_called()
        self.assertNotIn('4826', self.audit.read_text(encoding='utf-8'))

    def test_pin_bound_to_user_and_topic(self) -> None:
        self.button(self.pin_operation())
        with mock.patch.object(self.gateway, '_operation_command', return_value='Conversación'):
            self.say('4826', user=STRANGER)
            self.say('4826', thread=20)
        self.executor.assert_not_called()
        self.say('4826')
        self.executor.assert_called_once()

    def test_delete_failure_does_not_prevent_approval(self) -> None:
        self.button(self.pin_operation())
        original = self.gateway.transport

        def transport(method, params):
            if method == 'deleteMessage':
                raise util.HefestoError('No se puede borrar')
            return original(method, params)

        self.gateway.transport = transport
        self.say('4826')
        self.executor.assert_called_once()

    def test_poll_requests_callbacks_and_transport_only_allows_five_methods(self) -> None:
        self.gateway.poll_once()
        self.assertEqual(self.transport.calls[0][1]['allowed_updates'], ['message', 'callback_query'])
        call = telegram.https_transport('123456:' + 'T' * 35)
        with mock.patch('urllib.request.urlopen') as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b'{"ok": true}'
            for method in ('getUpdates', 'sendMessage', 'answerCallbackQuery', 'editMessageText', 'deleteMessage'):
                call(method, {})
            with self.assertRaises(util.HefestoError):
                call('sendDocument', {})
            self.assertEqual(urlopen.call_count, 5)


class DocsTests(OpsCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_telegram_and_hermes_guides_cover_conversational_approval_and_read_only_profile(self) -> None:
        telegram_guide = (self.ROOT / 'docs' / 'TELEGRAM.md').read_text(encoding='utf-8')
        hermes_guide = (self.ROOT / 'docs' / 'HERMES.md').read_text(encoding='utf-8')
        for phrase in ('Adelante', 'Cancelar', 'sí', 'PIN', 'autostart restart'):
            with self.subTest(guide='telegram', phrase=phrase):
                self.assertIn(phrase, telegram_guide)
        self.assertTrue('Soy Hefesto' in telegram_guide or 'identidad' in telegram_guide)
        self.assertIn('SOUL.md', hermes_guide)
        self.assertIn('solo lectura', hermes_guide)
