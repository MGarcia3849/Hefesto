"""Bloqueos externos: confianza de Claude, pausa y diagnóstico sin cambiar permisos."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

from hefesto import claude_trust, cli, config, loop, roadmap, router, trust, workspaces
from hefesto.adapters.base import Call, validate_result
from hefesto.adapters.claude import ClaudeAdapter
from tests.helpers import HefestoTestCase, tty
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_telegram import OWNER
from tests.test_workspaces import GROUP
from tests.test_reliability import DelegationCase

WARNING = ('Ignoring 115 permissions.allow entries from .claude/settings.local.json: '
           'this workspace has not been trusted. Run Claude Code interactively here once '
           'and accept the trust dialog, or set projects[...].hasTrustDialogAccepted')
SUCCESS = json.dumps({'type': 'result', 'result': 'Listo', 'subtype': 'success'})


class EnvironmentTests(HefestoTestCase):
    def setUp(self):
        super().setUp()
        self.adapter = ClaudeAdapter(config.load(None))
        self.call = Call('forge', 'implementa', None, 'env-test', '', self.project, self.project)

    def test_trusted_warning_is_internal_and_can_request_selfrepair(self):
        from hefesto.telegram_ops import internal_failure

        for stdout, stderr in ((SUCCESS, WARNING), (WARNING + '\n' + SUCCESS, '')):
            with self.subTest(stdout=stdout), mock.patch.object(claude_trust, 'is_trusted', return_value=True) as trusted:
                result = self.adapter.parse(stdout, stderr, 0, self.call)
            trusted.assert_called_once_with(self.call.workdir)
            self.assertFalse(result.success)
            self.assertEqual(result.error_class, 'internal')
            self.assertEqual(result.summary,
                             'Claude ignoró los permisos del proyecto aunque la carpeta es de confianza')
            self.assertNotIn('/exit', result.summary)
            self.assertEqual(validate_result(result.to_dict()), [])
            self.assertTrue(internal_failure(result.to_dict()))

    def test_repeated_bash_approvals_in_trusted_workdir_are_internal(self):
        events = []
        for index in range(2):
            events.extend([
                {'message': {'content': [{'type': 'tool_use', 'id': str(index), 'name': 'Bash'}]}},
                {'message': {'content': [{'type': 'tool_result', 'tool_use_id': str(index),
                                          'content': 'This command requires approval'}]}},
            ])
        stream = '\n'.join(json.dumps(event) for event in events)
        with mock.patch.object(claude_trust, 'is_trusted', return_value=True):
            result = self.adapter.parse(stream + '\n' + SUCCESS, '', 0, self.call)
        self.assertEqual(result.error_class, 'internal')

    def test_untrusted_warning_overrides_success_in_either_stream(self):
        for stdout, stderr in ((SUCCESS, WARNING), (WARNING + '\n' + SUCCESS, ''),
                               (json.dumps({'type': 'system', 'message': WARNING}), '')):
            with self.subTest(stdout=stdout, stderr=stderr):
                result = self.adapter.parse(stdout, stderr, 0, self.call)
                self.assertFalse(result.success)
                self.assertEqual(result.error_class, 'setup')
                self.assertEqual(result.to_dict()['error_class'], 'setup')
                self.assertIn(str(self.project), result.summary)
                self.assertIn('/exit', result.summary)
                self.assertEqual(validate_result(result.to_dict()), [])

    def test_repeated_bash_approvals_are_setup_failure(self):
        events = []
        for index in range(2):
            events.extend([
                {'message': {'content': [{'type': 'tool_use', 'id': str(index), 'name': 'Bash'}]}},
                {'message': {'content': [{'type': 'tool_result', 'tool_use_id': str(index),
                                          'content': 'This command requires approval'}]}},
            ])
        stream = '\n'.join(json.dumps(event) for event in events)
        self.assertEqual(self.adapter.parse(stream + '\n' + SUCCESS, '', 0, self.call).error_class,
                         'setup')
        self.assertTrue(self.adapter.parse(SUCCESS, 'Bash requires approval', 0, self.call).success)

    def test_doctor_checks_registered_projects_read_only(self):
        self.project.mkdir()
        with tty(True):
            workspaces.add_project('demo', self.project)
        trust_file = self.tmp / '.claude.json'
        for content, warns in (('', True), ('{invalid', True), ('[]', True),
                               (json.dumps({'projects': {str(self.project):
                                                        {'hasTrustDialogAccepted': False}}}), True),
                               (json.dumps({'projects': {str(self.project):
                                                        {'hasTrustDialogAccepted': True}}}), False)):
            with self.subTest(content=content), mock.patch.object(Path, 'home', return_value=self.tmp):
                if content:
                    trust_file.write_text(content, encoding='utf-8')
                elif trust_file.exists():
                    trust_file.unlink()
                before = trust_file.read_bytes() if trust_file.exists() else None
                checks = cli._claude_trust_checks()
                self.assertEqual(bool(checks), warns)
                self.assertEqual(trust_file.read_bytes() if trust_file.exists() else None, before)
                with mock.patch.object(cli.doctor, 'run_checks', return_value=[cli.doctor.Check('ok', 'test', 'OK')]):
                    _, out, _ = self.run_cli('doctor')
                self.assertEqual('Claude no confía' in out, warns)

    def test_doctor_normalizes_windows_paths(self):
        self.project.mkdir()
        with tty(True):
            workspaces.add_project('demo', self.project)
        path = str(self.project).replace('\\', '/').upper() + '/'
        (self.tmp / '.claude.json').write_text(json.dumps({
            'projects': {path: {'hasTrustDialogAccepted': True}}}), encoding='utf-8')
        with mock.patch.object(Path, 'home', return_value=self.tmp), mock.patch.object(cli.util, 'IS_WINDOWS', True):
            self.assertEqual(cli._claude_trust_checks(), [])


class PilotEnvironmentTests(OpsCase):
    def test_external_blocks_pause_without_retry_at_plan_and_run(self):
        trust.approve_tasks(self.project, {t.id: trust.verify_hash(t.verify)
                                          for t in roadmap.load_valid(self.project).tasks}, channel='telegram')
        for step in ('plan', 'run'):
            for kind in ('setup', 'auth', 'quota', 'type:auth', 'type:quota', 'type:rate_limit'):
                with self.subTest(step=step, kind=kind):
                    op = self.create('auto', instruction='Corrige el calendario')
                    approved = self.store.approve(op['id'], OWNER, GROUP, 10)
                    calls = []

                    def execute(call):
                        calls.append(call['action'])
                        metadata = {'error_type' if kind.startswith('type:') else 'error_class': kind.split(':')[-1]}
                        return (ok_result(ok=False, summary='Resuelve el bloqueo externo', **metadata)
                                if call['action'] == step else ok_result())

                    done = self.store.execute(approved, execute)
                    self.assertEqual(done['status'], 'paused')
                    self.assertEqual(calls, ['plan'] if step == 'plan' else ['plan', 'run'])
                    self.assertEqual(done.get('repairs', 0), 0)
                    child = self.store.get(done['waiting_for'])
                    self.assertEqual(child['action'], 'continue')
                    self.assertEqual(child['status'], 'pending')
                    self.assertNotIn(child['id'], self.store._read()['approved'])
                    if kind == 'setup':
                        from hefesto.telegram import Gateway

                        self.assertEqual([b['text'] for b in Gateway._buttons(child)],
                                         ['Ya lo he hecho, sigue', 'Parar'])

    def test_loop_stops_on_first_setup_or_untrusted_summary(self):
        for kind, summary in (('setup', 'Corrige la configuración local'), (None, WARNING)):
            with self.subTest(kind=kind):
                result = ClaudeAdapter(config.load(self.project)).result(
                    Call('core', '', None, 'setup-loop', '', self.project, self.project),
                    False, summary, None, 'unknown', '')
                result.error_class = kind
                adapter = mock.Mock()
                adapter.run.return_value = result
                with mock.patch.object(loop, '_choose', return_value=('claude', 'claude')), \
                        mock.patch.object(router, 'plan_route', return_value=[mock.Mock(outcome='elegido')]), \
                        mock.patch.object(loop.adapters, 'get', return_value=adapter):
                    report = loop.run(self.project, 'auto', 1, 1, False)
                self.assertNotEqual(report.code, 0)
                self.assertEqual(report.iterations, 1)
                adapter.run.assert_called_once()
                self.assertIn('/exit' if kind is None else summary, report.message)

    def test_raw_untrusted_summary_pauses_with_actionable_text(self):
        from hefesto.telegram import Gateway

        op = self.create('auto', instruction='Corrige el calendario')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        executor = mock.Mock(return_value=ok_result(ok=False, summary=WARNING))
        done = self.store.execute(approved, executor)
        self.assertEqual(done['status'], 'paused')
        executor.assert_called_once()
        self.assertEqual(done['result']['error_class'], 'setup')
        self.assertIn(str(self.project), done['result']['summary'])
        self.assertIn('/exit', done['result']['summary'])
        child = self.store.get(done['waiting_for'])
        self.assertEqual([b['text'] for b in Gateway._buttons(child)], ['Ya lo he hecho, sigue', 'Parar'])
        self.assertEqual(self.store.continue_auto(done)['id'], child['id'])


class RouterSetupTests(DelegationCase):
    def test_adapter_setup_class_is_preserved_without_retry(self):
        self.configure({('limits', 'transient_retries'): 2})
        adapter = mock.Mock()
        adapter.run.return_value = ClaudeAdapter(config.load(self.project)).parse(
            SUCCESS, WARNING, 0, Call('runner', '', None, 'setup-run', '', self.project, self.project))
        with mock.patch.object(router.adapters, 'get', return_value=adapter), mock.patch.object(router, '_sleep') as sleep:
            code, out, err = self.cli('run', 'runner', 'implementa')
        self.assertNotEqual(code, 0, out + err)
        self.assertEqual(self.delegation_ends()[-1]['error_class'], 'setup')
        adapter.run.assert_called_once()
        sleep.assert_not_called()
