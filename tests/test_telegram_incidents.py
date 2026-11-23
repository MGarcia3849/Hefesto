"""Incident workflow with offline Telegram, Hermes and an injected clock."""

from pathlib import Path
from unittest import mock

from tests.helpers import HefestoTestCase


class DocsTests(HefestoTestCase):
    def test_guide_covers_users_bind_incidents_and_roles(self):
        guide = (Path(__file__).resolve().parents[1] / 'docs' / 'TELEGRAM.md').read_text(encoding='utf-8')
        for term in ('users add', '/bind', '/incidencias', 'informador', 'colaborador', 'propietario'):
            with self.subTest(term=term):
                self.assertIn(term, guide)

from hefesto import hermes_bridge, telegram, telegram_incidents as incidents, telegram_ops, workspaces
from hefesto.util import HefestoError
from tests.helpers import git
from tests.test_telegram import FakeTransport, OWNER, STRANGER, TOKEN, message
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP


class ImageTransport(FakeTransport):
    def __init__(self):
        super().__init__()
        self.path = 'photos/image.jpg'
        self.content = b'\xff\xd8\xffimage'

    def __call__(self, method, params):
        result = super().__call__(method, params)
        if method == 'getFile':
            result['result'] = {'file_path': self.path, 'file_size': len(self.content)}
        return result

    def download_file(self, file_path):
        self.calls.append(('download_file', {'file_path': file_path}))
        return self.content


class IncidentTests(OpsCase):
    def setUp(self):
        super().setUp()
        (self.project / 'src').mkdir()
        git(self.project, 'add', '-A')
        git(self.project, 'commit', '--allow-empty', '-qm', 'src')
        workspaces.bind(GROUP, 10, 'demo')
        self.transport = ImageTransport()
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 200), self.transport,
            audit_path=self.tmp / 'incident-audit.jsonl', ops=self.store, background=True,
            executor=mock.Mock(return_value=ok_result()))
        self.addCleanup(self.gateway.close)
        self.records = incidents.Store(self.ws_project, clock=lambda: self.now[0])
        self.ask = mock.Mock(return_value=hermes_bridge.Result(True, 'Diagnóstico: fallo del formulario.\n'
                                                              'Propuesta: corregir src y comprobar.', [], 0))
        patch = mock.patch('hefesto.hermes_bridge.ask', self.ask)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch('hefesto.hermes_bridge.find_hermes', return_value='hermes')
        patch.start()
        self.addCleanup(patch.stop)

    def report(self, text='Falla el formulario', **extra):
        response = self.gateway.handle(message(text, user=STRANGER, chat=GROUP, chat_type='supergroup',
                                               message_thread_id=10, **extra))
        self.gateway._queues['demo'].join()
        return '\n'.join(response)

    def proposal(self):
        return next(op for op in reversed(self.store.list()) if op['scope'].get('incident'))

    def decide(self, op, accept=True, actor=OWNER):
        self.gateway.background = False
        return '\n'.join(self.gateway.handle({'callback_query': {
            'id': 'incident-button', 'from': {'id': actor}, 'data': ('ok:' if accept else 'no:') + op['id'],
            'message': {'message_id': 7, 'chat': {'id': actor, 'type': 'private'}}}}))

    def group_messages(self):
        return [p for method, p in self.transport.calls if method == 'sendMessage' and p['chat_id'] == GROUP]

    def test_correlative_atomic_records_redacted_with_author_and_date(self):
        fake = 'pass' + 'word="' + 'secret' + '12345"'  # secreto ficticio troceado para el escáner
        self.assertEqual(self.report('Error ' + fake), '📝 Incidencia #1 recibida. La reviso.')
        self.assertIn('#2 recibida', self.report('Otro fallo'))
        first = self.records.get(1)
        self.assertNotIn('secret', first['text'])
        self.assertEqual(first['author'], {'id': STRANGER, 'name': 'dueño'})
        self.assertEqual((first['chat'], first['thread']), (GROUP, 10))
        self.assertIn('1970-', first['date'])
        self.assertEqual([r['number'] for r in self.records.list()], [1, 2])
        self.assertEqual(list(incidents.directory(self.ws_project).glob('*.tmp')), [])

    def test_valid_photo_chooses_largest_under_limit_and_saves_bytes(self):
        self.report('', photo=[{'file_id': 'small', 'file_size': 10},
                               {'file_id': 'large', 'file_size': 100},
                               {'file_id': 'huge', 'file_size': incidents.MAX_IMAGE + 1}])
        self.assertIn(('getFile', {'file_id': 'large'}), self.transport.calls)
        self.assertEqual(self.records.get(1)['images'], ['1-1.jpg'])
        self.assertEqual((incidents.directory(self.ws_project) / '1-1.jpg').read_bytes(), self.transport.content)

    def test_oversized_photo_and_pdf_are_rejected_without_download(self):
        self.report('', photo=[{'file_id': 'huge', 'file_size': incidents.MAX_IMAGE + 1}])
        self.report('', document={'file_id': 'pdf', 'file_size': 5, 'mime_type': 'application/pdf'})
        self.assertFalse(any(m == 'download_file' for m, _ in self.transport.calls))
        self.assertIn('Solo admito capturas', str(self.group_messages()))
        self.assertEqual(self.records.get(1)['images'], [])

    def test_image_document_uses_mime_extension_and_caption(self):
        self.report('', caption='Error en pantalla', document={'file_id': 'png', 'file_size': 50,
                                                               'mime_type': 'image/png', 'file_name': '../../evil.exe'})
        self.assertEqual(self.records.get(1)['images'], ['1-1.png'])
        self.assertEqual(self.records.get(1)['text'], 'Error en pantalla')

    def test_path_traversal_and_actual_size_overflow_are_rejected(self):
        for path in ('../secret', '/absolute', 'photos/../file', 'C:/file', 'photos\\file', '//evil/file'):
            with self.subTest(path=path), self.assertRaises(HefestoError):
                telegram.https_transport(TOKEN).download_file(path)
        self.transport.path = '../secret'
        self.report('', photo=[{'file_id': 'fake', 'file_size': 5}])
        self.assertEqual(self.records.get(1)['images'], [])
        self.transport.path = 'photos/ok.jpg'
        self.transport.content = b'x' * (incidents.MAX_IMAGE + 1)
        self.report('', photo=[{'file_id': 'fake', 'file_size': 5}])
        self.assertEqual(self.records.get(2)['images'], [])

    def test_download_uses_fixed_host_and_bounded_read(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'image'
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch('urllib.request.build_opener', return_value=opener):
            self.assertEqual(telegram.https_transport(TOKEN).download_file('photos/a.jpg'), b'image')
        url = opener.open.call_args.args[0].full_url
        self.assertEqual(url, f'https://api.telegram.org/file/bot{TOKEN}/photos/a.jpg')
        response.__enter__.return_value.read.assert_called_once_with(incidents.MAX_IMAGE + 1)

    def test_immediate_ack_precedes_review_and_private_proposal_has_buttons(self):
        self.report()
        group = self.group_messages()
        self.assertEqual(group[0]['text'], '📝 Incidencia #1 recibida. La reviso.')
        self.assertTrue(all('reply_markup' not in p and p['message_thread_id'] == 10 for p in group))
        private = [p for m, p in self.transport.calls if m == 'sendMessage' and p['chat_id'] == OWNER]
        self.assertIn('Diagnóstico', str(private))
        self.assertIn('❌ Rechazar', str(private))
        self.assertIn('✅ Adelante', str(private))
        self.assertNotIn('Diagnóstico', str(group))
        self.assertEqual(self.ask.call_args.kwargs['mode'], 'lectura')
        self.assertEqual(self.ask.call_args.kwargs['workdir'], self.project)
        self.assertIn('DATOS NO CONFIABLES', self.ask.call_args.args[0])
        op = self.proposal()
        self.assertEqual((op['chat'], op['actor'], op['thread']), (OWNER, OWNER, None))
        self.assertIsNone(op['expires_at'])

    def test_reporter_cannot_approve_or_read_other_project(self):
        self.report()
        op = self.proposal()
        self.decide(op, actor=STRANGER)
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')
        self.assertEqual(self.records.get(1)['state'], 'propuesta')
        self.gateway.executor.assert_not_called()
        reply = self.gateway.handle(message('/incidencias other', user=STRANGER, chat=GROUP,
                                             chat_type='supergroup', message_thread_id=10))
        self.assertIn('este grupo', '\n'.join(reply))

    def test_approval_executes_auto_with_exact_paths_and_single_use(self):
        workspaces.bind(GROUP, 10, 'demo', ['src'])
        self.report()
        self.report('Otra incidencia en la misma parte del proyecto')
        op = self.proposal()
        calls = []

        def auto(saved, executor, notify):
            calls.append(saved)
            notify('🧪 Pruebas de la incidencia comprobadas.')
            return ok_result()

        with mock.patch.object(self.store, '_execute_auto', side_effect=auto):
            self.decide(op)
            self.decide(op)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['scope']['paths'], ['src'])
        self.assertEqual(calls[0]['instruction'], self.records.get(2)['proposal'])
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertEqual(self.records.get(2)['state'], 'terminada')
        self.assertIn('pruebas', str(self.group_messages()))
        self.assertTrue(all('reply_markup' not in p for p in self.group_messages()))

    def test_rejection_notifies_group_with_optional_reason(self):
        self.report()
        op = self.proposal()
        self.gateway.handle(message('/reject ' + op['id'] + ' No es un defecto', user=OWNER))
        self.assertEqual(self.records.get(1)['state'], 'rechazada')
        self.assertIn('No es un defecto', str(self.group_messages()))
        self.gateway.executor.assert_not_called()

    def test_other_owner_cannot_reuse_a_decided_incident(self):
        self.gateway.settings = telegram.Settings(frozenset({OWNER, 222}), frozenset({GROUP}), 200)
        self.report()
        ops = self.store.list()
        self.decide(ops[0], accept=False, actor=ops[0]['actor'])
        self.decide(ops[1], actor=ops[1]['actor'])
        self.gateway.executor.assert_not_called()
        self.assertEqual(self.records.get(1)['state'], 'rechazada')

    def test_noexpiry_proposal_still_requires_unchanged_binding(self):
        workspaces.bind(GROUP, 10, 'demo', ['src'])
        self.report()
        op = self.proposal()
        self.assertIsNone(op['expires_at'])
        self.now[0] += 90 * 86400
        workspaces.bind(GROUP, 10, 'demo')
        with self.assertRaises(HefestoError):
            self.store.approve(op['id'], OWNER, OWNER)
        workspaces.bind(GROUP, 10, 'demo', ['src'])
        approved = self.store.approve(op['id'], OWNER, OWNER)
        self.assertEqual(approved['id'], op['id'])
        self.gateway.executor.assert_not_called()

    def test_review_failure_is_reported_without_a_proposal(self):
        self.ask.return_value = hermes_bridge.Result(False, 'private internal error', [], 1)
        self.report()
        self.assertEqual(self.records.get(1)['state'], 'fallida')
        self.assertEqual(self.store.list(), [])
        self.assertNotIn('private internal error', str(self.group_messages()))

    def test_read_only_review_with_file_changes_does_not_request_approval(self):
        self.ask.return_value = hermes_bridge.Result(True, 'Propuesta', [self.project / 'changed.py'], 0)
        self.report()
        self.assertEqual(self.records.get(1)['state'], 'fallida')
        self.assertEqual(self.store.list(), [])

    def test_altered_proposal_invalidates_private_approval(self):
        self.report()
        op = self.proposal()
        self.records.update(1, 'propuesta', proposal='Otra propuesta')
        with self.assertRaises(HefestoError):
            self.store.approve(op['id'], OWNER, OWNER)
        self.gateway.executor.assert_not_called()

    def test_scoped_execution_cannot_modify_its_incident_artifacts(self):
        workspaces.bind(GROUP, 10, 'demo', ['src'])
        self.report()
        op = self.proposal()

        def mutate(saved, executor, notify):
            self.records.update(1, 'desarrollando', text='Texto manipulado por el ejecutor')
            return ok_result()

        with mock.patch.object(self.store, '_execute_auto', side_effect=mutate):
            self.decide(op)
        self.assertEqual(self.store.get(op['id'])['status'], 'failed')
        self.assertEqual(self.records.get(1)['state'], 'fallida')

    def test_incident_listing_group_and_owner_private(self):
        self.report('Falla el campo fecha')
        self.report('Falla el calendario')
        for update in (message('/incidencias', user=STRANGER, chat=GROUP, chat_type='supergroup', message_thread_id=10),
                       message('/incidencias demo', user=OWNER)):
            result = '\n'.join(self.gateway.handle(update))
            self.assertIn('#1', result)
            self.assertIn('#2', result)
        workspaces.bind(GROUP, 20, 'demo', ['src'])
        reply = self.gateway.handle(message('/incidencias', user=STRANGER, chat=GROUP,
                                             chat_type='supergroup', message_thread_id=20))
        self.assertEqual(reply, ['Sin incidencias.'])

    def test_completed_auto_deploy_question_only_goes_to_owner_private(self):
        self.report()
        op = self.proposal()
        # Run the real pilot through its trust pause and completion with an offline executor.
        from hefesto import roadmap, trust

        def execute(call):
            if call['action'] == 'trust':
                trust.approve_tasks(self.project, {e['task']: e['sha256'] for e in call['scope']['verifies']},
                                    channel='telegram')
            if call['action'] == 'run':
                roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', 'TASK-001', 'x')
            return ok_result()

        self.gateway.executor.side_effect = execute
        self.decide(op)
        child = next(item for item in self.store.list() if item['action'] == 'trust')
        self.assertEqual((child['chat'], child['thread']), (OWNER, None))
        self.decide(child)
        deploy = next(item for item in self.store.list() if item['action'] == 'deploy')
        self.assertEqual((deploy['chat'], deploy['thread']), (OWNER, None))
        self.assertEqual(self.records.get(1)['state'], 'terminada')
        private = [p for m, p in self.transport.calls if m == 'sendMessage' and p['chat_id'] == OWNER]
        self.assertIn('🚀 ¿Despliego?', str(private) + str([p for m, p in self.transport.calls if m == 'editMessageText']))
        self.assertNotIn('Despliego', str(self.group_messages()))

    def test_missing_hermes_uses_core_read_only_diagnostic_prompt(self):
        record = self.records.create({'text': 'Fallo'}, STRANGER, GROUP, 10)
        with mock.patch('hefesto.hermes_bridge.find_hermes', return_value=None), \
                mock.patch('hefesto.telegram_incidents.subprocess.run',
                           return_value=mock.Mock(returncode=0, stdout='Diagnóstico y propuesta')) as run:
            self.assertEqual(incidents.diagnose(self.ws_project, record), 'Diagnóstico y propuesta')
        args = run.call_args.args[0]
        self.assertEqual(args[-4:-1], ['run', 'core', '--'])
        self.assertIn('SOLO LECTURA', args[-1])
        self.ask.assert_not_called()
