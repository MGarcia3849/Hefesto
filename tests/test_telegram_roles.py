"""TASK-4501: autorización por ID y confinamiento de operaciones por proyecto y rutas."""

from unittest import mock

from hefesto import telegram, telegram_ops, workspaces, util
from tests.helpers import git, tty
from tests.test_telegram import FakeTransport, OWNER, STRANGER, message
from tests.test_workspaces import WorkspaceCase, GROUP


COLLABORATOR = 222


class RoleTests(WorkspaceCase):
    def setUp(self):
        super().setUp()
        self.add('alpha', self.alpha)
        self.add('beta', self.beta)
        (self.alpha / 'src').mkdir()
        (self.alpha / 'src/a.txt').write_text('original', encoding='utf-8')
        git(self.alpha, 'add', '-A')
        git(self.alpha, 'commit', '-qm', 'src')
        self.transport = FakeTransport()
        self.store = telegram_ops.Store()
        self.executor = mock.Mock(return_value=self.result())
        self.gw = telegram.Gateway(telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 200),
                                  self.transport, ops=self.store, executor=self.executor,
                                  audit_path=self.tmp / 'audit.jsonl')
        workspaces.bind(GROUP, 10, 'alpha')

    @staticmethod
    def result():
        return dict(ok=True, branch='hefesto/test', files=[], diff='', tests='ok', summary='hecho')

    def send(self, text, actor=STRANGER, thread=10, chat=GROUP, **extra):
        return '\n'.join(self.gw.handle(message(text, user=actor, chat=chat, chat_type='supergroup',
                                                message_thread_id=thread, **extra)))

    def grant(self, paths=()):
        with tty(True):
            workspaces.add_user(COLLABORATOR, 'alpha', paths, name='Nombre informativo')

    def button(self, op, actor):
        return '\n'.join(self.gw.handle({'callback_query': {
            'id': 'button-id', 'from': {'id': actor, 'username': 'owner'}, 'data': 'ok:' + op['id'],
            'message': {'message_id': 90, 'chat': {'id': GROUP, 'type': 'supergroup'},
                        'message_thread_id': 10}}}))

    def test_reporter_text_and_photo_acknowledged_without_work_or_hermes(self):
        with mock.patch('hefesto.hermes_bridge.ask') as ask:
            self.assertIn('Gracias, lo registro como incidencia', self.send('Hay un error'))
            self.assertIn('Gracias, lo registro como incidencia', self.send('', photo=[{'file_id': 'fake'}]))
            self.send('Envía un correo con Hermes')
            ask.assert_not_called()
        self.assertEqual(self.store.list(), [])
        rows = util.read_jsonl(self.tmp / 'audit.jsonl')
        self.assertEqual(rows[-1]['role'], 'reporter')
        self.assertEqual(rows[-1]['actor'], STRANGER)
        self.assertEqual(rows[-1]['result'], 'incident')

    def test_reporter_cannot_run_bind_select_or_approve(self):
        op = self.store.create('run', workspaces.resolve('alpha'), OWNER, GROUP, 10, 'cambio')
        for text in ('/run', '/bind beta', '/project beta', '/projects', '/deploy', '/approve ' + op['id']):
            self.assertIn('informador', self.send(text))
        self.assertIn('informador', self.button(op, STRANGER))
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')
        self.assertEqual(workspaces.active(GROUP, 10).id, 'alpha')
        self.executor.assert_not_called()

    def test_reporter_status_only_for_bound_project_and_unknown_group_denied(self):
        self.assertIn('alpha', self.send('/status'))
        self.assertEqual(self.send('/status', chat=-999), 'No autorizado.')
        self.assertEqual(self.send('/status', thread=20), 'No autorizado.')
        self.assertEqual(self.send('/status', actor=OWNER, chat=-999), 'No autorizado.')

    def test_owner_is_numeric_identity_never_group_admin(self):
        self.send('/bind beta', sender_chat={'id': GROUP}, is_admin=True)
        self.assertEqual(workspaces.active(GROUP, 10).id, 'alpha')
        self.send('/bind beta', actor=OWNER)
        self.assertEqual(workspaces.active(GROUP, 10).id, 'beta')

    def test_bind_supports_group_scope_and_validates_paths(self):
        self.assertIn('seleccionado', self.send('/bind alpha --path src', actor=OWNER, thread=None))
        self.assertEqual(workspaces.active(GROUP, None).paths, ('src',))
        self.assertIn('alpha', self.send('/status', thread=None))
        for path in ('../beta', '/tmp', 'C:\\outside'):
            self.send('/bind alpha --path ' + path, actor=OWNER)
            self.assertEqual(workspaces.active(GROUP, 10).paths, ())

    def test_collaborator_project_paths_and_no_general_hermes(self):
        self.grant(['src'])
        with mock.patch('hefesto.hermes_bridge.ask') as ask:
            self.send('Consulta el correo', actor=COLLABORATOR)
            self.send('/bind beta', actor=COLLABORATOR)
            self.send('/deploy', actor=COLLABORATOR)
            ask.assert_not_called()
        self.assertEqual(self.store.list(), [])
        self.send('/run corregir src', actor=COLLABORATOR)
        op = self.store.list()[-1]
        self.assertEqual(op['project'], 'alpha')
        self.assertEqual(op['scope']['paths'], ['src'])
        workspaces.bind(GROUP, 20, 'beta')
        self.send('/run', actor=COLLABORATOR, thread=20)
        self.send('cambia el proyecto beta', actor=COLLABORATOR)
        self.assertEqual(len(self.store.list()), 1)

    def test_collaborator_cannot_approve_broader_scope_or_other_project(self):
        self.grant(['src'])
        op = self.store.create('run', workspaces.resolve('alpha'), OWNER, GROUP, 10, 'cambio')
        self.send('/approve ' + op['id'], actor=COLLABORATOR)
        self.button(op, COLLABORATOR)
        self.executor.assert_not_called()
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')

    def test_collaborator_free_text_change_uses_bound_project_and_paths(self):
        self.grant(['src'])
        self.send('Corrige el bug del formulario', actor=COLLABORATOR)
        op = self.store.list()[-1]
        self.assertEqual(op['action'], 'auto')
        self.assertEqual(op['project'], 'alpha')
        self.assertEqual(op['scope']['paths'], ['src'])

    def test_collaborator_and_owner_can_approve_project_operation_by_id(self):
        self.grant(['src'])
        workspaces.bind(GROUP, 10, 'alpha', ['src'])
        op = self.store.create('run', workspaces.active(GROUP, 10), OWNER, GROUP, 10, 'cambio')
        self.button(op, COLLABORATOR)
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertEqual(self.executor.call_count, 1)
        self.send('/run cambio', actor=COLLABORATOR)
        op = self.store.list()[-1]
        self.send('/approve ' + op['id'], actor=OWNER)
        self.assertEqual(self.store.get(op['id'])['status'], 'done')

    def test_users_cli_requires_tty_and_roundtrips(self):
        args = ('telegram', 'users', 'add', str(COLLABORATOR), '--role', 'colaborador', '--project', 'alpha',
                '--path', 'src')
        code, out, err = self.cli(*args)
        self.assertNotEqual(code, 0, out + err)
        self.assertEqual(workspaces.list_users(), [])
        code, out, err = self.cli(*args, tty_value=True)
        self.assertEqual(code, 0, out + err)
        code, out, err = self.cli('telegram', 'users', 'list', tty_value=True)
        self.assertEqual(code, 0, out + err)
        self.assertIn(str(COLLABORATOR), out)
        code, out, err = self.cli('telegram', 'users', 'remove', str(COLLABORATOR), tty_value=True)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(workspaces.list_users(), [])

    def scoped_execution(self, mutate):
        workspaces.bind(GROUP, 10, 'alpha', ['src'])
        op = self.store.create('run', workspaces.active(GROUP, 10), OWNER, GROUP, 10, 'cambio')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)

        def execute(_op):
            mutate()
            return self.result()

        return self.store.execute(approved, execute)

    def test_diff_outside_scope_fails_even_when_executor_claims_success(self):
        done = self.scoped_execution(lambda: (self.alpha / 'README.md').write_text('fuera', encoding='utf-8'))
        self.assertEqual(done['status'], 'failed')
        self.assertIn('fuera de las rutas', done['result']['summary'])

    def test_untracked_outside_scope_fails(self):
        done = self.scoped_execution(lambda: (self.alpha / 'new.txt').write_text('fuera', encoding='utf-8'))
        self.assertEqual(done['status'], 'failed')

    def test_diff_preserves_leading_spaces_in_paths(self):
        def mutate():
            folder = self.alpha / ' src'
            folder.mkdir()
            (folder / 'a.txt').write_text('fuera', encoding='utf-8')
        self.assertEqual(self.scoped_execution(mutate)['status'], 'failed')

    def test_committed_outside_scope_fails(self):
        def mutate():
            (self.alpha / 'README.md').write_text('fuera', encoding='utf-8')
            git(self.alpha, 'add', '-A')
            git(self.alpha, 'commit', '-qm', 'fuera')
        self.assertEqual(self.scoped_execution(mutate)['status'], 'failed')

    def test_changes_inside_scope_pass(self):
        done = self.scoped_execution(lambda: (self.alpha / 'src/a.txt').write_text('dentro', encoding='utf-8'))
        self.assertEqual(done['status'], 'done')

    def test_binding_and_grant_paths_intersect_without_widening(self):
        self.grant(['src/a.txt'])
        workspaces.bind(GROUP, 10, 'alpha', ['src'])
        self.send('/run cambio', actor=COLLABORATOR)
        self.assertEqual(self.store.list()[-1]['scope']['paths'], ['src/a.txt'])

    def test_disjoint_binding_and_grant_deny_work(self):
        self.grant(['README.md'])
        workspaces.bind(GROUP, 10, 'alpha', ['src'])
        self.send('/run cambio', actor=COLLABORATOR)
        self.assertEqual(self.store.list(), [])

    def test_auto_stops_at_first_scope_violation_without_repair_or_retry(self):
        workspaces.bind(GROUP, 10, 'alpha', ['src'])
        op = self.store.create('auto', workspaces.active(GROUP, 10), OWNER, GROUP, 10, 'cambio')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)

        def mutate(_op):
            (self.alpha / 'README.md').write_text('fuera', encoding='utf-8')
            return self.result()

        execute = mock.Mock(side_effect=mutate)
        done = self.store.execute(approved, execute)
        self.assertEqual(done['status'], 'failed')
        self.assertIn('fuera de las rutas', done['result']['summary'])
        execute.assert_called_once()
        self.assertEqual(len(self.store.list()), 1)

    def test_collaborator_can_select_assigned_project_in_private_only(self):
        self.grant(['src'])
        workspaces.select(COLLABORATOR, 'beta')
        reply = self.gw.handle(message('/project alpha', user=COLLABORATOR))
        self.assertIn('seleccionado', '\n'.join(reply))
        self.assertEqual(workspaces.active(COLLABORATOR, None).id, 'alpha')
        self.gw.handle(message('/project beta', user=COLLABORATOR))
        self.assertEqual(workspaces.active(COLLABORATOR, None).id, 'alpha')

    def test_empty_path_flag_cannot_remove_existing_scope(self):
        workspaces.bind(GROUP, 10, 'alpha', ['src'])
        for argument in ('--path', '--path --path', '--path src --path'):
            self.send('/bind alpha ' + argument, actor=OWNER)
            self.assertEqual(workspaces.active(GROUP, 10).paths, ('src',))

    def test_corrupt_users_registry_fails_closed(self):
        workspaces.users_path().write_text('{corrupto', encoding='utf-8')
        self.assertEqual(self.send('/run', actor=COLLABORATOR), 'No autorizado.')

