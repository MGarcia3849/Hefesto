from __future__ import annotations

import json
from unittest import mock

from hefesto import telegram, telegram_ops, telegram_progress, workspaces
from tests.helpers import HefestoTestCase
from tests.test_telegram import FakeTransport, OWNER, STRANGER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic


class QuietTelegramTests(HefestoTestCase):
    def test_progress_has_one_status_header_and_edits_without_duplicate_text(self) -> None:
        now = [0.0]
        calls = []

        def transport(method, params):
            calls.append((method, dict(params)))
            return {'ok': True, 'result': {'message_id': 44}}

        op = {'scope': {}, 'action': 'run', 'project': 'demo', 'chat': GROUP, 'thread': 10,
              'task_id': 'TASK-5103'}
        message = telegram_progress.Message(op, transport, lambda: now[0])
        message.update()
        now[0] = 5
        message.update()
        self.assertEqual([method for method, _ in calls], ['sendMessage', 'editMessageText'])
        self.assertIn('🟢 trabajando · Hefesto · TASK-5103 · 5 s', calls[-1][1]['text'])
        message.update()
        self.assertEqual(len(calls), 2)

    def test_confirmed_final_is_a_readable_task_summary_without_operation_ids(self) -> None:
        done = {
            'id': 'OP-secret', 'action': 'auto', 'project': 'demo', 'status': 'done',
            'scope': {'confirmed_brief': 'Implementa la función'},
            'result': {'ok': True, 'branch': 'hefesto/fase-51', 'files': ['a.py'],
                      'diff': 'abc123 commit de ejemplo', 'tests': '2 tests OK',
                      'summary': 'TASK-1: completada\nTarea lista\n🚀 ¿Despliego?\n/approve OP-secret'},
        }
        text = telegram.Gateway._result_text(done)
        self.assertIn('✅ Encargo completado', text)
        self.assertIn('Tarea lista', text)
        self.assertIn('Pruebas: 2 tests OK', text)
        self.assertIn('Commits: abc123', text)
        self.assertIn('¿Despliego?', text)
        self.assertNotIn('OP-secret', text)
        self.assertNotIn('/approve', text)

    def test_result_text_failed_shows_cross_instead_of_check(self) -> None:
        for confirmed in (True, False):
            with self.subTest(confirmed=confirmed):
                done = {
                    'id': 'a1b2c3d4e5f6',
                    'action': 'auto',
                    'project': 'demo',
                    'status': 'failed',
                    'scope': {'confirmed_brief': 'brief'} if confirmed else {},
                    'result': {'ok': False, 'branch': 'hefesto/fase-51', 'files': ['a.py'],
                               'diff': '', 'tests': 'No ejecutadas',
                               'summary': 'Error en la ejecución'},
                }
                text = telegram.Gateway._result_text(done)
                self.assertIn('❌ Encargo falló', text)
                self.assertNotIn('✅ Encargo falló', text)

    def test_auto_summary_discards_repeated_technical_blocks_and_pauses(self) -> None:
        for status in ('done', 'paused'):
            with self.subTest(status=status):
                noise = ('06a475b6e94d: pausada\nRama: hefesto/fase-51\nFicheros: a.py\n'
                         'Diff: detalle\nPruebas: No ejecutadas\n⏸ Piloto pausado. Falta permiso\n')
                done = {'id': 'a1b2c3d4e5f6', 'action': 'auto', 'project': 'demo',
                        'status': status, 'scope': {},
                        'result': ok_result(summary=noise * 3 + 'TASK-1: tarea lista\n🚀 ¿Despliego?',
                                            tests='No ejecutadas', diff='abc123 tarea lista')}
                text = telegram.Gateway._result_text(done)
                for unwanted in ('06a475b6e94d', 'Rama:', 'Ficheros:', 'Diff:', 'No ejecutadas'):
                    self.assertNotIn(unwanted, text)
                self.assertEqual(text.count('⏸ Piloto pausado'), int(status == 'paused'))
                self.assertEqual(text.count('Falta permiso'), 1)
                self.assertEqual(text.count('TASK-1: tarea lista'), 1)
                self.assertTrue(text.endswith('🚀 ¿Despliego?'))

    def test_internal_repair_does_not_publish_another_final_summary(self) -> None:
        done = {'id': 'a1b2c3d4e5f6', 'repair_of': '06a475b6e94d', 'action': 'auto',
                'project': 'hefesto', 'status': 'done', 'scope': {},
                'result': ok_result(summary='Gate reparado')}
        self.assertEqual(telegram.Gateway._result_text(done), '')

    def test_retries_and_final_stay_inside_the_same_live_message(self) -> None:
        now = [0.0]
        transport = mock.Mock(return_value={'result': {'message_id': 44}})
        op = {'scope': {}, 'action': 'auto', 'project': 'demo', 'chat': GROUP, 'thread': 10}
        message = telegram_progress.Message(op, transport, lambda: now[0])
        message.tracker = mock.Mock()
        message.tracker.poll.side_effect = [[], ['✗ Runner (codex:model) falló (test)'], []]
        message.update()
        now[0] = 5
        message.update()
        self.assertIn('🔁 Reintento 2/3 con el especialista', transport.call_args.args[1]['text'])
        message.update(ok_result(summary='RESUMEN FINAL\n/approve 06a475b6e94d'))
        self.assertEqual([call.args[0] for call in transport.call_args_list],
                         ['sendMessage', 'editMessageText', 'editMessageText'])
        self.assertNotIn('RESUMEN FINAL', transport.call_args.args[1]['text'])
        self.assertNotIn('/approve', transport.call_args.args[1]['text'])

    def test_packet_skills_only_include_explicit_names(self) -> None:
        self.init_project()
        tracker = telegram_progress.Tracker(self.project, 0)
        folder = self.project / '.hefesto/logs/packets'
        folder.mkdir(parents=True, exist_ok=True)
        for index, heading in enumerate(('# Skills', '## Skills que aplican')):
            (folder / f'TASK-00{index}-runner-test.md').write_text(
                heading + '\n### python-testing (catálogo)\n'
                'Sigue las reglas de `PRODUCT.md`.\nCriterio de calidad.\nMotivo explicado.\n'
                'Diagramas útiles.\n- `hefesto-skill-frontend-taste`\n* verification-loop\n'
                '- DESIGN.md\n- PRODUCT.md\n- Sigue estas reglas\n'
                '## Ficheros de la tarea\n- accidental-skill\n', encoding='utf-8')
        skill_lines = [line for line in tracker._packets() if line.startswith('🧩')]
        self.assertEqual(skill_lines, ['🧩 Skills cargadas: python-testing, '
                                      'hefesto-skill-frontend-taste, verification-loop'] * 2)


class QuietGatewayTests(OpsCase):
    def setUp(self) -> None:
        super().setUp()
        workspaces.bind(GROUP, 10, 'demo')
        self.transport = FakeTransport()
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), self.transport,
            ops=self.store, audit_path=self.tmp / 'quiet-audit.jsonl')
        self.addCleanup(self.gateway.close)

    def test_repeated_pause_expires_previous_continue_child(self) -> None:
        parent = self.create('auto')
        first_result = self.store._pause_auto(parent, self.ws_project, 'continue', 'Falta permiso')
        first_id = self.store.get(parent['id'])['waiting_for']
        second_result = self.store._pause_auto(parent, self.ws_project, 'continue', 'Sigue pendiente')
        second_id = self.store.get(parent['id'])['waiting_for']
        self.assertNotEqual(first_id, second_id)
        self.assertEqual(self.store.get(first_id)['status'], 'expired')
        self.assertEqual(self.store.get(second_id)['status'], 'pending')
        self.assertIn('Piloto pausado', first_result['summary'])
        self.assertIn('Piloto pausado', second_result['summary'])

    def test_expiring_continuations_preserves_repairs_and_incidents(self) -> None:
        rows = {}
        for op_id in ('old', 'repair', 'incident'):
            rows[op_id] = {'id': op_id, 'action': 'continue', 'project': self.ws_project.id,
                           'actor': OWNER, 'chat': GROUP, 'thread': 10, 'status': 'pending',
                           'scope': {}}
        rows['repair']['repair_of'] = 'parent'
        rows['incident']['scope']['incident'] = {'number': 1}
        data = {'operations': rows, 'approved': {op_id: 'digest' for op_id in rows}}
        telegram_ops.Store._expire_stale_pending(data, OWNER, GROUP, 10, self.ws_project.id, 'keep')
        self.assertEqual(rows['old']['status'], 'expired')
        self.assertEqual(rows['repair']['status'], 'pending')
        self.assertEqual(rows['incident']['status'], 'pending')
        self.assertNotIn('old', data['approved'])
        self.assertIn('repair', data['approved'])
        self.assertIn('incident', data['approved'])

    def test_go_approves_latest_of_multiple_continue_operations(self) -> None:
        first = self.create('continue', 'Primera continuación')
        self.now[0] += 1
        latest = self.create('continue', 'Última continuación')
        with mock.patch.object(self.gateway, '_decision', return_value='aprobada') as decision:
            reply = self.gateway._go_request('continua con demo', OWNER, GROUP, 10, 'supergroup')
        self.assertEqual(reply, 'aprobada')
        decision.assert_called_once_with(latest['id'], True, OWNER, GROUP, 10, 'supergroup')
        self.assertEqual(self.store.get(first['id'])['status'], 'expired')
        self.assertEqual(self.store.get(latest['id'])['status'], 'pending')

    def test_natural_project_control_commands_do_not_send_hermes_starter(self) -> None:
        for index, text in enumerate(('Continua con q-ases', 'dale con q-ases'), 1):
            with self.subTest(text=text):
                self.transport.calls.clear()
                self.gateway.handle(topic(text, 10, update_id=100 + index))
                sent = [params.get('text', '') for method, params in self.transport.calls if method == 'sendMessage']
                self.assertFalse(any('Consultando a Hermes' in value for value in sent), sent)

    def test_progress_shows_redacted_approval_detail(self) -> None:
        tracker = telegram_progress.Tracker(self.project, 0)
        path = self.project / '.hefesto/logs/delegations.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'event': 'end', 'role': 'runner', 'provider': 'codex',
                                    'model_id': 'model', 'success': False, 'error_class': 'approval',
                                    'detail': 'Permiso denegado para modificar src/app.py'}) + '\n',
                        encoding='utf-8')
        lines = tracker._delegations()
        self.assertTrue(any('falló (approval): Permiso denegado' in line for line in lines), lines)

    def test_dec_callback_is_answered_before_processing_choice(self) -> None:
        op_id = 'a' * 12
        saved = {'id': op_id, 'actor': OWNER, 'chat': GROUP, 'thread': 10, 'status': 'pending',
                 'scope': {}, 'decision_request': {'options': ['Sí', 'No']}}
        order = []
        original = self.gateway.transport

        def transport(method, params):
            if method == 'answerCallbackQuery':
                order.append('callback')
            return original(method, params)

        self.gateway.transport = transport
        with mock.patch.object(self.store, 'get', return_value=saved), \
             mock.patch.object(self.store, 'check_pending', return_value=saved), \
             mock.patch.object(self.gateway, '_decision_access', return_value=False), \
             mock.patch.object(self.gateway, '_answer_choice', side_effect=lambda *a, **k: order.append('choice') or 'Hecho'):
            self.gateway.handle({'callback_query': {'id': 'dec-order', 'from': {'id': OWNER},
                'message': topic('Propuesta', 10)['message'], 'data': f'dec:{op_id}:0'}})
        self.assertEqual(order, ['callback', 'choice'])
        self.assertEqual(sum(method == 'answerCallbackQuery' for method, _ in self.transport.calls), 1)

    def test_fix_callback_is_answered_before_correcting_brief(self) -> None:
        op_id = 'b' * 12
        saved = {'id': op_id, 'actor': OWNER, 'chat': GROUP, 'thread': 10, 'status': 'pending',
                 'scope': {'confirmed_brief': 'brief'}}
        order = []
        original = self.gateway.transport

        def transport(method, params):
            if method == 'answerCallbackQuery':
                order.append('callback')
            return original(method, params)

        self.gateway.transport = transport
        with mock.patch.object(self.store, 'get', return_value=saved), \
             mock.patch.object(self.gateway, '_decision_access', return_value=False), \
             mock.patch.object(self.gateway, '_correct_brief', side_effect=lambda *a: order.append('fix') or 'Corrige'):
            self.gateway.handle({'callback_query': {'id': 'fix-order', 'from': {'id': OWNER},
                'message': topic('Propuesta', 10)['message'], 'data': f'fix:{op_id}'}})
        self.assertEqual(order, ['callback', 'fix'])
        self.assertEqual(sum(method == 'answerCallbackQuery' for method, _ in self.transport.calls), 1)

    def test_ok_callback_is_answered_before_sync_decision_without_redundant_edit(self) -> None:
        op = self.create('auto')
        self.gateway.background = True
        order = []
        original = self.gateway.transport

        def transport(method, params):
            if method == 'answerCallbackQuery':
                order.append('callback')
            return original(method, params)

        self.gateway.transport = transport

        def decide(*_args):
            order.append('decision')
            return '⏳ En marcha: auto en demo.'

        with mock.patch.object(self.gateway, '_decision', side_effect=decide):
            self.gateway.handle({'callback_query': {'id': 'ok-order', 'from': {'id': OWNER},
                'message': topic('Propuesta', 10)['message'], 'data': 'ok:' + op['id']}})
        self.assertEqual(order, ['callback', 'decision'])
        edits = [params for method, params in self.transport.calls if method == 'editMessageText']
        self.assertEqual(len(edits), 1)
        self.assertTrue(edits[0]['text'].startswith('⏳ Lanzando'))

    def test_continue_uses_generic_scope_but_preserves_pause_reason(self) -> None:
        op = self.create('auto')
        reason = 'Error externo: dependencia ausente'
        result = self.store._pause_auto(op, self.ws_project, 'continue', reason)
        child = self.store.get(self.store.get(op['id'])['waiting_for'])
        self.assertEqual(child['instruction'], 'Revisa el estado y aprueba para continuar.')
        self.assertNotIn(reason, self.store.describe(child))
        self.assertIn(reason, result['summary'])
        self.assertNotIn(child['id'], self.gateway._describe(child))
        self.assertNotIn('/approve', self.gateway._describe(child))

    def test_pause_preserves_decision_before_selecting_child_instruction(self) -> None:
        op = self.create('auto')
        reason = '¿Seguimos?\n- **Sí**\n- **No**'
        self.store._pause_auto(op, self.ws_project, 'continue', reason)
        child = self.store.get(self.store.get(op['id'])['waiting_for'])
        self.assertEqual(child['instruction'], reason)
        self.assertEqual(child['decision_request']['options'], ['Sí', 'No'])

    def test_stalled_pause_keeps_generic_scope_even_when_reason_mentions_approval(self) -> None:
        op = self.create('auto')
        reason = '2 iteraciones sin completar tareas; falta hefesto approval'
        self.store._pause_auto(op, self.ws_project, 'continue', reason)
        child = self.store.get(self.store.get(op['id'])['waiting_for'])
        self.assertEqual(child['instruction'], 'Revisa el estado y aprueba para continuar.')

    def test_setup_pause_keeps_actionable_instruction(self) -> None:
        op = self.create('auto')
        reason = 'Falta un revisor independiente; configura el proveedor y reanuda.'
        self.store._pause_auto(op, self.ws_project, 'continue', reason, keep_instruction=True)
        child = self.store.get(self.store.get(op['id'])['waiting_for'])
        self.assertEqual(child['instruction'], reason)

    def test_direct_movement_approval_pause_keeps_actionable_instruction(self) -> None:
        op = self.create('auto')
        reason = 'Movimiento bloqueado: ejecuta hefesto approval para autorizar la tarea.'
        self.store._pause_auto(op, self.ws_project, 'continue', reason, keep_instruction=True)
        child = self.store.get(self.store.get(op['id'])['waiting_for'])
        self.assertEqual(child['instruction'], reason)

    def test_describe_is_quiet_and_details_are_owner_only_and_scoped(self) -> None:
        op = self.create('auto')
        raw = self.store.describe(op)
        self.assertIn(op['id'], raw)
        self.assertIn('/approve', raw)
        text = self.gateway._describe(op)
        for unwanted in (op['id'], '/approve', '[operación]'):
            self.assertNotIn(unwanted, text)
        reply = '\n'.join(self.gateway.handle(topic('/detalles', 10)))
        for expected in (op['id'], '/approve ' + op['id'], 'Rama:', 'Ficheros:', 'Diff:'):
            self.assertIn(expected, reply)
        self.assertNotIn(op['id'], self.gateway._details(STRANGER, GROUP, 10))
        self.assertNotIn(op['id'], self.gateway._details(OWNER, GROUP, 11))

    def test_gateway_deduplicates_notifications_and_results_per_operation(self) -> None:
        first = self.create('run')
        second = self.create('run')
        for op in (first, first, second):
            self.gateway._notify_operation(op, 'Acción terminada')
        self.assertEqual(len(self.transport.calls), 2)
        done = {**first, 'status': 'done', 'result': ok_result()}
        text = self.gateway._result_text(done)
        with mock.patch.object(self.store, 'execute', return_value=done):
            self.assertEqual(self.gateway._execute_operation(first)['_telegram_result_text'], text)
            self.assertEqual(self.gateway._execute_operation(first)['_telegram_result_text'], '')
        self.gateway._notify_operation(first, text)
        self.assertEqual(len(self.transport.calls), 2)

    def test_callback_with_followup_sends_only_one_final_summary(self) -> None:
        op = self.create('auto')
        done = {**op, 'status': 'done', 'result': ok_result(summary='TASK-1: completada\n🚀 ¿Despliego?')}
        original = topic('Propuesta', 10)['message']
        original['from'] = {'id': 123456, 'is_bot': True}
        def execute(*_args):
            self.create('run')
            return done

        with mock.patch.object(self.store, 'execute', side_effect=execute):
            self.gateway.handle({'callback_query': {'id': 'quiet-callback', 'from': {'id': OWNER},
                                                    'message': original, 'data': 'ok:' + op['id']}})
        finals = [params['text'] for method, params in self.transport.calls
                  if method in ('sendMessage', 'editMessageText') and 'Encargo completado' in params['text']]
        self.assertEqual(len(finals), 1)
        self.assertTrue(any(params.get('reply_markup', {}).get('inline_keyboard')
                            for method, params in self.transport.calls if method == 'sendMessage'))

    def test_continuation_reuses_live_message_and_embeds_repair_notifications(self) -> None:
        op = self.create('auto')
        self.store._pause_auto(op, self.ws_project, 'continue', 'Falta una dependencia')
        child = self.store.get(self.store.get(op['id'])['waiting_for'])
        calls = []

        def transport(method, params):
            calls.append((method, dict(params)))
            return {'result': {'message_id': 44}}

        self.gateway.transport = transport
        self.gateway.progress_wait = lambda *_args: True
        results = [{**op, 'status': 'paused', 'step': 'awaiting_self_repair',
                    'result': ok_result(ok=False)},
                   {**op, 'status': 'done', 'result': ok_result()}]
        with mock.patch.object(self.gateway, '_execute_operation', side_effect=results):
            self.gateway._execute_with_progress(op)
            self.gateway._notify_operation(child, '🔁 Reintento 2/3 con el especialista')
            self.gateway._execute_with_progress(child)
        self.assertEqual([method for method, _ in calls].count('sendMessage'), 1)
        self.assertIn('🔁 Reintento 2/3 con el especialista', calls[-1][1]['text'])
        self.assertEqual(calls[-1][1]['message_id'], 44)

    def test_unconfirmed_auto_output_hides_raw_operation_id_and_approval_command(self) -> None:
        done = {
            'id': 'a1b2c3d4e5f6', 'action': 'auto', 'project': 'demo', 'status': 'done',
            'scope': {},
            'result': {'ok': True, 'branch': 'hefesto/fase-51', 'files': ['a.py'],
                       'diff': 'abc123 commit', 'tests': '2 tests OK',
                       'summary': 'Hecho a1b2c3d4e5f6\n/approve a1b2c3d4e5f6'},
        }
        text = telegram.Gateway._result_text(done)
        self.assertNotIn('a1b2c3d4e5f6', text)
        self.assertNotIn('/approve', text)
        self.assertIn('Pruebas: 2 tests OK', text)

    def test_auto_confirmed_brief_quota_stops_immediately_without_repairs(self) -> None:
        op = self.create('auto', confirmed_brief='Alcance confirmado')
        self.store.approve(op['id'], OWNER, GROUP, 10)
        executor_calls = []
        notifications = []

        def fake_executor(call):
            executor_calls.append(call)
            return {'ok': False, 'branch': 'main', 'files': [], 'diff': '', 'tests': '',
                    'summary': 'Pausa: ningún orquestador disponible (auto).'}

        def notify(msg):
            notifications.append(msg)

        res = self.store.execute(op, fake_executor, notify=notify)
        self.assertEqual(len(executor_calls), 1)
        self.assertFalse(any('Lo corrijo' in n for n in notifications))
        self.assertEqual(res['status'], 'paused')
        self.assertEqual(self.store.get(op['id'])['status'], 'paused')

    def test_default_executor_tags_quota_error(self) -> None:
        import subprocess
        import sys
        from hefesto import config, telegram_ops, util
        op = self.create('run')
        self.store.approve(op['id'], OWNER, GROUP, 10)
        running_op = self.store.enqueue(op)

        real_run = subprocess.run
        proc_unavailable = mock.Mock(returncode=util.EXIT_UNAVAILABLE, stdout='', stderr='Pausa sin cuota')

        def side_effect_unavailable(*args, **kwargs):
            if args and isinstance(args[0], (list, tuple)) and len(args[0]) > 0 and args[0][0] == sys.executable:
                return proc_unavailable
            return real_run(*args, **kwargs)

        with mock.patch('hefesto.loop._choose', return_value=('claude', 'claude')), \
             mock.patch('subprocess.run', side_effect=side_effect_unavailable):
            res = telegram_ops.default_executor(running_op)
            self.assertFalse(res['ok'])
            self.assertEqual(res.get('error_class'), 'quota')
            self.assertEqual(res.get('error_type'), 'quota')

        proc_text = mock.Mock(returncode=1, stdout='ningún orquestador disponible', stderr='')

        def side_effect_text(*args, **kwargs):
            if args and isinstance(args[0], (list, tuple)) and len(args[0]) > 0 and args[0][0] == sys.executable:
                return proc_text
            return real_run(*args, **kwargs)

        with mock.patch('hefesto.loop._choose', return_value=('claude', 'claude')), \
             mock.patch('subprocess.run', side_effect=side_effect_text):
            res2 = telegram_ops.default_executor(running_op)
            self.assertFalse(res2['ok'])
            self.assertEqual(res2.get('error_class'), 'quota')
            self.assertEqual(res2.get('error_type'), 'quota')
