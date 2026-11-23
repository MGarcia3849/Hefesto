"""TASK-5105: real piped fake CLIs and private Telegram login integration."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from unittest import mock

from hefesto import provider_login as login, telegram, telegram_ops
from hefesto.util import HefestoError
from tests.helpers import HefestoTestCase
from tests.test_telegram import FakeTransport, OWNER, STRANGER, GROUP, message
from tests.test_telegram_ops import OpsCase, ok_result

URL = 'https://auth.openai.com/device'
DEVICE = 'ABCD-EFGH'
ANSWER = 'private-auth-answer-123'


def callback(nonce, actor=OWNER, chat=OWNER, kind='private', **extra):
    return {'callback_query': {'id': 'callback', 'from': {'id': actor}, 'data': 'login:' + nonce,
                              'message': {'message_id': 20, 'chat': {'id': chat, 'type': kind}, **extra}}}


class LoginTests(HefestoTestCase):
    def fake_command(self, provider='codex', hang=False):
        script = self.tmp / 'fake_login.py'
        url = {'codex': URL, 'gemini': 'https://accounts.google.com/o/oauth2/auth',
               'claude': 'https://claude.ai/oauth/authorize'}[provider]
        script.write_text(
            'import sys, time\n'
            'print("secret_token=DO-NOT-RELAY", flush=True)\n'
            f'print({url!r}, flush=True)\n'
            f'print("Device code: {DEVICE}", flush=True)\n'
            'print("Paste code: ", end="", flush=True)\n'
            + ('time.sleep(60)\n' if hang else
               f'answer = input()\nprint(answer, flush=True)\nsys.exit(0 if answer == {ANSWER!r} else 2)\n'),
            encoding='utf-8')
        return [sys.executable, str(script)], dict(os.environ)

    def test_url_allowlist(self):
        for provider, domains in login.DOMAINS.items():
            for domain in domains:
                self.assertTrue(login.validate_url(provider, 'https://' + domain + '/auth'))
                self.assertTrue(login.validate_url(provider, 'https://login.' + domain + '/auth'))
                for url in ('http://' + domain, 'https://' + domain + '.evil.com/auth',
                            'https://user:pass@' + domain, 'https://' + domain + ':444/',
                            'https://' + domain + '\\@evil.com', 'https://' + domain + '\n',
                            'https://.' + domain, 'https://' + domain + '.'):
                    self.assertFalse(login.validate_url(provider, url), url)
        self.assertFalse(login.validate_url('unknown', URL))
        self.assertFalse(login.validate_url('claude', URL))
        self.assertFalse(login.validate_url('codex', 'https://%61uth.openai.com'))

    def test_help_selects_only_advertised_options(self):
        cases = [('codex', '--device-auth', ['login', '--device-auth']),
                 ('gemini', 'Gemini CLI --screen-reader --prompt-interactive',
                  ['--prompt-interactive', '/quit', '--screen-reader']),
                 ('claude', 'paste code from stdin', ['auth', 'login'])]
        for provider, help_text, args in cases:
            with self.subTest(provider=provider), mock.patch.object(login.providers, 'binary_for', return_value='cli'), \
                    mock.patch.object(login.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, help_text, '')) as run:
                command, env = login.login_command(provider, self.tmp)
                self.assertEqual(command, ['cli', *args])
                self.assertFalse(run.call_args.kwargs['shell'])
                self.assertLessEqual(run.call_args.kwargs['timeout'], 10)
                self.assertEqual(run.call_args.args[0][-1], '--help')
                self.assertEqual(env['NO_BROWSER'], '1')

    def test_missing_or_unsupported_cli_has_manual_steps(self):
        with mock.patch.object(login.providers, 'binary_for', return_value=None):
            with self.assertRaisesRegex(HefestoError, 'Falta el CLI'):
                login.login_command('codex', self.tmp)
        with mock.patch.object(login.providers, 'binary_for', return_value='cli'), \
                mock.patch.object(login.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'browser only', '')):
            with self.assertRaisesRegex(HefestoError, 'En una terminal del PC'):
                login.login_command('claude', self.tmp)
        with self.assertRaises(HefestoError):
            login.login_command('evil', self.tmp)

    def test_piped_clis_only_publish_url_device_and_prompt(self):
        for provider in login.DOMAINS:
            with self.subTest(provider=provider):
                events, result = [], []
                waiting, finished = threading.Event(), threading.Event()

                def publish(url, code, wants_input):
                    events.append((url, code, wants_input))
                    if wants_input:
                        waiting.set()

                def complete(ok, reason):
                    result.append((ok, reason))
                    finished.set()

                session = login.LoginSession(provider, self.tmp, publish, complete)
                with mock.patch.object(login, 'login_command', return_value=self.fake_command(provider)), \
                        mock.patch.object(login, 'confirm_session', return_value=True) as confirm:
                    session.start()
                    self.addCleanup(session.cancel)
                    self.assertTrue(waiting.wait(4))
                    self.assertEqual(events[-1][1], DEVICE)
                    session.submit(ANSWER)
                    self.assertTrue(finished.wait(4))
                    self.assertEqual(result, [(True, '')])
                    confirm.assert_called_once_with(provider, self.tmp)
                    self.assertNotIn(ANSWER, str(events))
                    self.assertNotIn('DO-NOT-RELAY', str(events))

    def test_ten_minute_deadline_kills_process(self):
        self.assertEqual(login.LOGIN_TIMEOUT_SECONDS, 600)
        finished = threading.Event()
        session = login.LoginSession('codex', self.tmp, lambda *_: None, lambda *_: finished.set())
        timer_type = threading.Timer
        deadlines = []

        def timer(seconds, function):
            deadlines.append(seconds)
            return timer_type(0.15, function)

        with mock.patch.object(login, 'login_command', return_value=self.fake_command(hang=True)), \
                mock.patch.object(login.threading, 'Timer', side_effect=timer), \
                mock.patch.object(login, 'confirm_session') as confirm:
            session.start()
            self.addCleanup(session.cancel)
            self.assertTrue(finished.wait(4))
            self.assertEqual(deadlines, [600])
            self.assertTrue(session.expired)
            self.assertIsNotNone(session._process.poll())
            confirm.assert_not_called()

    def test_preflight_then_reset_only_on_success(self):
        for ok in (False, True):
            with mock.patch.object(login.preflight, 'probe', return_value={'ok': ok}) as probe, \
                    mock.patch.object(login.quota, 'reset') as reset:
                self.assertEqual(login.confirm_session('codex', self.tmp), ok)
                probe.assert_called_once()
                self.assertEqual(reset.call_count, int(ok))

    def test_invalid_url_and_nonzero_exit_never_announce_success(self):
        for url, exit_code in (('https://openai.com.evil.com/auth', 0), (URL, 1)):
            script = self.tmp / 'bad_login.py'
            script.write_text(f'import sys\nprint({url!r}, flush=True)\nsys.exit({exit_code})\n', encoding='utf-8')
            result, published = [], []
            session = login.LoginSession('codex', self.tmp, lambda *args: published.append(args),
                                          lambda *args: result.append(args))
            with mock.patch.object(login, 'login_command', return_value=([sys.executable, str(script)], dict(os.environ))), \
                    mock.patch.object(login, 'confirm_session') as confirm:
                session.start()
                self.addCleanup(session.cancel)
                self.assertTrue(session.done.wait(4))
                confirm.assert_not_called()
                self.assertFalse(result[0][0])
                if not login.validate_url('codex', url):
                    self.assertEqual(published, [])


class LoginGatewayTests(HefestoTestCase):
    fake_command = LoginTests.fake_command
    def setUp(self):
        super().setUp()
        self.transport = FakeTransport()
        self.gateway = telegram.Gateway(telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100),
                                        self.transport, audit_path=self.tmp / 'audit.jsonl')
        self.addCleanup(self.gateway.close)

    def propose(self):
        self.gateway.handle(message('inicia sesión en codex'))
        return next(iter(self.gateway._login_proposals))

    def test_only_owner_private_without_thread_can_propose_or_approve(self):
        for update in (message('inicia sesión en codex', user=STRANGER),
                       message('inicia sesión en codex', chat=GROUP, chat_type='group'),
                       message('inicia sesión en codex', message_thread_id=10),
                       message('inicia sesión en codex', chat=STRANGER),
                       message('inicia sesión en codex', forward_origin={})):
            self.gateway.handle(update)
            self.assertEqual(self.gateway._login_proposals, {})
        nonce = self.propose()
        with mock.patch.object(login.LoginSession, 'start') as start:
            for update in (callback(nonce, STRANGER, STRANGER), callback(nonce, chat=GROUP, kind='group'),
                           callback(nonce, message_thread_id=10), callback('invalid')):
                self.gateway.handle(update)
            start.assert_not_called()
        self.assertIn(nonce, self.gateway._login_proposals)
        proposal = next(p for _, p in self.transport.calls if p.get('text', '').startswith('🔑'))
        self.assertEqual(proposal['chat_id'], OWNER)
        self.assertEqual(proposal['reply_markup']['inline_keyboard'][0][0]['text'], '✅')

    def test_code_deleted_and_no_secrets_in_any_persistent_output(self):
        nonce = self.propose()
        completed = threading.Event()
        real_confirm = login.confirm_session

        def confirm(*args):
            completed.set()
            return real_confirm(*args)

        with mock.patch.object(login, 'login_command', return_value=self.fake_command()), \
                mock.patch.object(login.preflight, 'probe', return_value={'ok': True}) as probe, \
                mock.patch.object(login.quota, 'reset') as reset, \
                mock.patch.object(login, 'confirm_session', side_effect=confirm):
            self.gateway.handle(callback(nonce))
            session = self.gateway._login_sessions[OWNER]
            self.assertTrue(session.waiting.wait(4))
            self.gateway.handle(message(ANSWER, update_id=50))
            self.assertTrue(session.done.wait(4))
            self.assertTrue(completed.is_set())
            probe.assert_called_once()
            reset.assert_called_once_with('codex')
            self.assertIn(('deleteMessage', {'chat_id': OWNER, 'message_id': 50}), self.transport.calls)
            self.assertIn('✅ Sesión de Codex renovada', self.transport.sent())
        for path in self.tmp.rglob('*.json*'):
            data = path.read_text(encoding='utf-8')
            for secret in (ANSWER, DEVICE, 'DO-NOT-RELAY'):
                self.assertNotIn(secret, data, str(path))
        self.assertNotIn(ANSWER, json.dumps(self.transport.calls))
        self.assertTrue(any(p.get('reply_markup', {}).get('inline_keyboard', [[]])[0][0].get('url') == URL
                            for method, p in self.transport.calls if method == 'sendMessage' and 'reply_markup' in p))

    def test_foreign_or_group_input_never_reaches_stdin(self):
        session = mock.Mock()
        session.waiting.is_set.return_value = True
        self.gateway._login_sessions[OWNER] = session
        for update in (message(ANSWER, user=STRANGER), message(ANSWER, chat=GROUP, chat_type='group'),
                       message(ANSWER, message_thread_id=10), message(ANSWER, forward_origin={})):
            self.gateway.handle(update)
        session.submit.assert_not_called()

    def test_delete_failure_cancels_without_delivering_or_auditing_answer(self):
        session = mock.Mock()
        session.waiting.is_set.return_value = True
        self.gateway._login_sessions[OWNER] = session

        def transport(method, params):
            if method == 'deleteMessage':
                raise HefestoError('Telegram no pudo borrar el mensaje')
            return self.transport(method, params)

        self.gateway.transport = transport
        self.gateway.handle(message(ANSWER))
        session.submit.assert_not_called()
        session.cancel.assert_called_once()
        self.assertNotIn(ANSWER, str(self.transport.calls))
        self.assertFalse(self.gateway.audit_path.exists())

    def test_repeat_approval_cannot_launch_a_second_process(self):
        nonce = self.propose()
        with mock.patch.object(login.LoginSession, 'start') as start:
            self.gateway.handle(callback(nonce))
            self.gateway.handle(callback(nonce))
            start.assert_called_once()


class LoginResumeTests(OpsCase):
    def test_auth_failure_proposes_private_login_and_resumes_original_approval(self):
        transport = FakeTransport()
        executor = mock.Mock(side_effect=[ok_result(ok=False, error_type='auth', provider='codex',
                                                    summary='codex not logged in'), ok_result()])
        gateway = telegram.Gateway(telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100),
                                   transport, ops=self.store, executor=executor, audit_path=self.tmp / 'audit.jsonl')
        self.addCleanup(gateway.close)
        op = self.create('plan')
        approved = self.store.approve(op['id'], OWNER, op['chat'], op['thread'])
        gateway._execute_operation(approved)
        nonce = next(iter(gateway._login_proposals))
        self.assertTrue(all(p['chat_id'] == OWNER for _, p in transport.calls if p.get('text', '').startswith('🔑')))
        with mock.patch.object(login.LoginSession, 'start'):
            gateway.handle(callback(nonce))
        gateway._login_sessions[OWNER].finished(True, '')
        self.assertEqual(executor.call_count, 2)
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertIn('✅ Sesión de Codex renovada', transport.sent())
        with self.assertRaises(HefestoError):
            self.store.resume_login(op['id'], 'codex', OWNER)

    def test_auth_detection_includes_router_skips(self):
        for result in ({'provider': 'gemini', 'error_type': 'auth'},
                       {'summary': 'gemini: inicia sesión'}, {'summary': 'gemini login expired'},
                       {'summary': 'router salta gemini por auth'},
                       {'skipped': [{'provider': 'gemini', 'error_class': 'auth'}]}):
            self.assertEqual(telegram_ops.auth_providers(result), ['gemini'])

    def test_auth_pauses_confirmed_pilot_before_repair(self):
        op = self.store.create('auto', self.ws_project, OWNER, OWNER, None, 'arregla el calendario',
                               confirmed_brief='arregla el calendario')
        approved = self.store.approve(op['id'], OWNER, OWNER, None)
        executor = mock.Mock(return_value=ok_result(ok=False, error_type='auth', provider='gemini',
                                                   summary='not logged in'))
        done = self.store.execute(approved, executor)
        self.assertEqual(done['status'], 'paused')
        self.assertEqual(done['result']['login_providers'], ['gemini'])
        executor.assert_called_once()
        self.assertNotIn('waiting_for', done)
        with self.assertRaises(HefestoError):
            self.store.resume_login(op['id'], 'gemini', STRANGER)
        resumed = self.store.resume_login(op['id'], 'gemini', OWNER)
        self.assertEqual(resumed['status'], 'running')
