"""TASK-4302: nombres externos al registro y preparación aprobada de proyectos."""

from __future__ import annotations

import subprocess
from unittest import mock

from hefesto import telegram, telegram_intent as intent, telegram_ops as ops, workspaces as ws
from hefesto.util import HefestoError
from tests.helpers import HefestoTestCase, git, tty
from tests.test_telegram import FakeTransport, OWNER, STRANGER, message


class NamedProjectsTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.tmp / 'repos'
        self.folder = self.root / 'Q-ASES'
        self.folder.mkdir(parents=True)
        self.active = self.root / 'hefesto'
        self.active.mkdir()
        with tty(True):
            ws.set_projects_root(self.root)
            ws.add_project('hefesto', self.active)
        ws.select(OWNER, 'hefesto')
        self.store = ops.Store()
        self.transport = FakeTransport()
        self.executor = mock.Mock()
        self.gateway = telegram.Gateway(telegram.Settings(frozenset({OWNER}), rate_per_minute=100),
                                       self.transport, ops=self.store, executor=self.executor)

    def send(self, text: str) -> str:
        return '\n'.join(self.gateway.handle(message(text)))

    def test_local_name_registers_only_after_approval_and_proposes_plan(self) -> None:
        reply = self.send('Abre q-ases en android studio y mejóramelo gráficamente')
        op, = self.store.list()
        self.assertEqual((op['action'], op['project'], op['scope']['editor']), ('register', 'q-ases', 'studio'))
        self.assertEqual(op['scope']['destination'], str(self.folder.resolve()))
        self.assertIn('Adelante', reply)
        buttons = self.transport.calls[-1][1]['reply_markup']['inline_keyboard'][0]
        self.assertEqual([b['callback_data'] for b in buttons], ['ok:' + op['id'], 'no:' + op['id']])
        self.assertEqual([p.id for p in ws.list_projects()], ['hefesto'])
        with mock.patch.object(ws, 'open_in_editor', return_value=(True, 'Abierto')) as opened:
            self.assertIn('completada', self.send('/approve ' + op['id']))
        opened.assert_called_once_with(ws.resolve('q-ases'), 'studio')
        plan, = [o for o in self.store.list() if o['action'] == 'auto']
        self.assertEqual((plan['project'], plan['status'], plan['instruction']),
                         ('q-ases', 'pending', 'mejóramelo gráficamente'))
        self.executor.assert_not_called()
        with self.assertRaises(HefestoError):
            self.store.execute(op, self.executor)

    def test_references_and_implicit_folder_name_never_target_active(self) -> None:
        for text in ('mejora en q_ases', 'mejora el proyecto qases', 'mejora del proyecto Q-ASES',
                     'mejora Q-ASES'):
            with self.subTest(text=text):
                found = intent.parse(text, ws.list_projects(), folders=ws.local_projects())
                self.assertEqual(found.kind, 'unregistered')
                self.assertEqual(found.instruction, text)

    def test_registered_project_questions_remain_questions(self) -> None:
        for text in ('qué es hefesto', 'cómo va el proyecto hefesto'):
            with self.subTest(text=text):
                found = intent.parse(text, ws.list_projects(), folders=ws.local_projects(), strict=True)
                self.assertEqual((found.kind, found.project_id), ('question', 'hefesto'))

    def test_missing_name_asks_instead_of_using_active(self) -> None:
        with mock.patch.object(ws, 'github_repos', return_value=[]):
            reply = self.send('mejora el proyecto desconocido')
        self.assertIn('Opciones', reply)
        self.assertEqual(self.store.list(), [])
        self.assertEqual(ws.active(OWNER, None).id, 'hefesto')

    def test_preposition_without_known_project_keeps_general_requests(self) -> None:
        for name in ('Word', 'Excel', 'PowerPoint', 'PDF', 'correo', 'Gmail', 'Outlook',
                     'Telegram', 'Google', 'internet', 'la web', 'un formato nuevo'):
            text = 'redacta un informe en ' + name
            with self.subTest(text=text):
                found = intent.parse(text, ws.list_projects(), folders=ws.local_projects(), strict=True)
                self.assertEqual((found.kind, found.requested_name), ('general', None))

    def test_general_work_for_registered_project_is_a_plan_request(self) -> None:
        text = 'redacta un informe del proyecto hefesto'
        found = intent.parse(text, ws.list_projects(), folders=ws.local_projects(), strict=True)
        self.assertEqual((found.kind, found.project_id, found.instruction), ('work', 'hefesto', text))

    def test_remote_name_clones_instead_of_using_active(self) -> None:
        with mock.patch.object(ws, 'github_repos', return_value=[
                {'name': 'remoto', 'url': 'https://github.com/example/remoto'}]):
            self.send('abre remoto en studio y mejora el tema')
        op, = self.store.list()
        self.assertEqual((op['action'], op['project']), ('clone', 'remoto'))

    def test_unknown_and_similar_names_are_not_resolved_to_active(self) -> None:
        for name in ('hefesto-nuevo', 'hefestoo'):
            with self.subTest(name=name), mock.patch.object(ws, 'github_repos', return_value=[]):
                reply = self.send('abre ' + name + ' y mejora el tema')
                self.assertIn('Opciones', reply)
        self.assertEqual(self.store.list(), [])
        found = intent.parse('abre desconocido', ws.list_projects(), strict=True)
        self.assertEqual((found.kind, found.requested_name), ('unregistered', 'desconocido'))

    def test_implicit_remote_name_precedes_general_action(self) -> None:
        with mock.patch.object(ws, 'github_repos', return_value=[
                {'name': 'remoto', 'url': 'https://github.com/example/remoto'}]):
            self.send('busca mejoras para remoto')
        op, = self.store.list()
        self.assertEqual((op['action'], op['project']), ('clone', 'remoto'))

    def test_registration_is_scoped_expiring_and_single_use(self) -> None:
        store = ops.Store(clock=lambda: 1000)
        op = store.create_register(self.folder, OWNER, OWNER)
        project = ws.register_target(self.folder)
        with self.assertRaises(HefestoError):
            ws._register_folder(project, op, store)
        with self.assertRaises(HefestoError):
            store.approve(op['id'], STRANGER, OWNER)
        store.clock = lambda: 1000 + ops.DEFAULT_TTL
        with self.assertRaises(HefestoError):
            store.approve(op['id'], OWNER, OWNER)
        op = self.store.create_register(self.folder, OWNER, OWNER)
        approved = self.store.approve(op['id'], OWNER, OWNER)
        other = self.tmp / 'other'
        other.mkdir()
        with tty(True):
            ws.set_projects_root(other)
        self.assertEqual(self.store.execute(approved, self.executor)['status'], 'failed')
        self.assertEqual([p.id for p in ws.list_projects()], ['hefesto'])

    def test_registration_rejects_outside_paths_and_links(self) -> None:
        with self.assertRaises(HefestoError):
            self.store.create_register(self.tmp, OWNER, OWNER)
        with mock.patch.object(type(self.folder), 'is_symlink', return_value=True):
            with self.assertRaises(HefestoError):
                self.store.create_register(self.folder, OWNER, OWNER)


class AdoptProjectTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.project.mkdir()
        git(self.project, 'init', '-q', '-b', 'main')
        git(self.project, 'commit', '--allow-empty', '-q', '-m', 'initial')
        with tty(True):
            self.ws = ws.add_project('demo', self.project)
        self.store = ops.Store()

    def execute(self) -> dict:
        op = self.store.create('plan', self.ws, OWNER, OWNER, instruction='mejora el tema')
        return self.store.execute(self.store.approve(op['id'], OWNER, OWNER), ops.default_executor)

    def test_description_explains_adoption(self) -> None:
        op = self.store.create('plan', self.ws, OWNER, OWNER)
        self.assertIn('Al aprobar se preparará Hefesto en el proyecto', self.store.describe(op))

    def test_dirty_repository_fails_before_any_write_or_adopt(self) -> None:
        (self.project / 'new.txt').write_text('pending', encoding='utf-8')
        with mock.patch.object(ops.subprocess, 'run') as run, \
                mock.patch.object(ops.gitops, 'out', return_value='?? new.txt'):
            done = self.execute()
        self.assertEqual(done['status'], 'failed')
        self.assertIn('Guarda los cambios', done['result']['summary'])
        run.assert_not_called()
        self.assertFalse((self.project / '.hefesto').exists())

    def test_clean_repository_prepares_shared_adopts_then_plans_on_main(self) -> None:
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            self.assertIs(kwargs['shell'], False)
            return subprocess.CompletedProcess(argv, 0, '', '')

        with mock.patch.object(ops.subprocess, 'run', side_effect=run), \
                mock.patch.object(ops.gitops, 'out', return_value=''), \
                mock.patch.object(ops, '_phase', return_value=('', {'branch': 'main'})), \
                mock.patch.object(ops.state, 'load', return_value={}):
            done = self.execute()
        self.assertEqual(done['status'], 'done', done)
        self.assertEqual(calls[0][3:], ['init', str(self.project), '--shared'])
        self.assertEqual(calls[1][3:], ['adopt', str(self.project)])
        self.assertEqual(calls[2][3:], ['-C', str(self.project), 'run', 'core', '--', 'mejora el tema'])

    def test_initialized_plan_and_run_accept_main(self) -> None:
        (self.project / '.hefesto').mkdir()
        for action in ('plan', 'run'):
            with self.subTest(action=action), \
                    mock.patch.object(ops.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')), \
                    mock.patch.object(ops.gitops, 'out', return_value=''), \
                    mock.patch.object(ops, '_phase', return_value=('', {'branch': 'main'})), \
                    mock.patch.object(ops.state, 'load', return_value={}):
                op = self.store.create(action, self.ws, OWNER, OWNER)
                done = self.store.execute(self.store.approve(op['id'], OWNER, OWNER), ops.default_executor)
                self.assertEqual(done['status'], 'done', done)
