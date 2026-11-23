"""Decisiones humanas del piloto: pausa, identidad, caducidad y continuación."""

from __future__ import annotations

import contextlib
import io
from unittest import mock

from hefesto import config, loop, telegram, telegram_ops, trust, workspaces
from hefesto.adapters.claude import ClaudeAdapter
from hefesto.adapters.base import Call
from hefesto.util import HefestoError
from tests.helpers import git, tty
from tests.test_telegram import FakeTransport, OWNER, STRANGER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic

CORE = ('Lo que necesito que decidas: ¿el diseño nuevo es el bueno?\n'
        'Sí → continúa con el diseño nuevo\nNo → conserva el diseño anterior')


class DecisionTests(OpsCase):
    def setUp(self):
        super().setUp()
        workspaces.bind(GROUP, 10, 'demo')
        self.transport = FakeTransport()
        self.executor = mock.Mock(return_value=ok_result(summary=CORE))
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), self.transport,
            audit_path=self.tmp / 'decision-audit.jsonl', ops=self.store, executor=self.executor)
        self.addCleanup(self.gateway.close)

    def button(self, op, index, actor=OWNER, thread=10):
        return '\n'.join(self.gateway.handle({'callback_query': {
            'id': 'decision-button', 'from': {'id': actor}, 'message': topic('', thread)['message'],
            'data': f"dec:{op['id']}:{index}"}}))

    def start_decision(self, actor=OWNER):
        op = self.create('auto', instruction='Revisa el diseño', actor=actor)
        approved = self.store.approve(op['id'], actor, GROUP, 10)
        parent = self.store.execute(approved, self.executor)
        self.assertEqual(parent['status'], 'paused')
        self.assertEqual(parent.get('repairs', 0), 0)
        child = self.store.get(parent['waiting_for'])
        self.assertEqual(child['decision_request']['question'], '¿El diseño nuevo es el bueno?')
        return parent, child

    def test_detector_real_core_inline_markdown_and_options(self):
        for text in (CORE, CORE.replace('\n', ' '), CORE.replace('Sí →', '- **Sí** →').replace('No →', '- **No** →')):
            with self.subTest(text=text):
                request = telegram_ops.decision_request(text)
                self.assertEqual(len(request['options']), 2)
                self.assertLessEqual(len(request['question']), 400)
                self.assertEqual(request['options'], ['Sí: continúa con el diseño nuevo',
                                                       'No: conserva el diseño anterior'])
        self.assertIsNone(telegram_ops.decision_request('Comprobaciones correctas; tarea terminada.'))
        self.assertIsNone(telegram_ops.decision_request('Sin tareas completadas; esperando al usuario.'))
        self.assertIsNone(telegram_ops.decision_request('¿Diseño nuevo o anterior?'))
        self.assertEqual(telegram_ops.decision_request('¿Seguimos?\n- **Sí**\n- **No**')['options'],
                         ['Sí', 'No'])
        request = telegram_ops.decision_request('¿Seguimos?\n| Ruta | Estado |\n'
                                                '- Opción A: continuar\n- Opción B: parar')
        self.assertNotIn('|', request['question'])
        self.assertEqual(len(request['options']), 2)

    def test_plan_pauses_once_with_two_choices_and_free_text(self):
        self.executor.return_value = ok_result(summary=CORE, tests='| Prueba | Estado |', diff='detalle' * 1000)
        parent, child = self.start_decision()
        self.executor.assert_called_once()
        buttons = self.gateway._buttons(child)
        self.assertEqual(len(buttons), 3)
        self.assertEqual(buttons[-1]['text'], '✍️ Otra cosa')
        self.assertTrue(all(b['callback_data'].startswith(f"dec:{child['id']}:") for b in buttons))
        self.assertNotIn('Alcance:', parent['result']['summary'])
        self.assertNotIn('|', self.gateway._result_text(parent))
        self.assertLess(len(self.gateway._result_text(parent)), 600)
        with self.assertRaises(HefestoError):
            self.store.approve(child['id'], OWNER, GROUP, 10)

    def assert_continued(self, parent, child, answer):
        call = self.executor.call_args[0][0]
        self.assertEqual(call['action'], 'plan')
        self.assertIn('Decisión del propietario: ' + answer, call['instruction'])
        self.assertIn('Regístrala en .hefesto/DECISIONS.md y continúa el ROADMAP.', call['instruction'])
        self.assertEqual(self.store.get(child['id'])['user_decision'], answer)
        self.assertIn(answer, self.store.get(parent['id'])['decisions'])

    def test_button_records_choice_and_runs_approved_continuation_once(self):
        parent, child = self.start_decision()
        self.executor.return_value = ok_result()
        self.button(child, 0)
        self.assert_continued(parent, child, child['decision_request']['options'][0])
        count = self.executor.call_count
        self.button(child, 0)
        self.assertEqual(self.executor.call_count, count)

    def test_other_choice_requests_text_then_records_it(self):
        parent, child = self.start_decision()
        self.assertIn('Escribe tu decisión', self.button(child, 2))
        self.executor.assert_called_once()
        self.executor.return_value = ok_result()
        self.gateway.handle(topic('Mantén el diseño anterior y revisa los colores', 10))
        self.executor.assert_called_once()
        self.gateway.handle(topic('confirmo', 10))
        self.assert_continued(parent, child, 'Mantén el diseño anterior y revisa los colores')

    def test_free_text_without_other_button_requires_confirmation(self):
        parent, child = self.start_decision()
        self.executor.return_value = ok_result()
        self.gateway.handle(topic('Prefiero la propuesta anterior', 10))
        self.executor.assert_called_once()
        self.gateway.handle(topic('confirmo', 10))
        self.assert_continued(parent, child, 'Prefiero la propuesta anterior')

    def test_reporter_other_topic_and_expiration_cannot_decide(self):
        _, child = self.start_decision()
        self.button(child, 0, STRANGER)
        self.button(child, 0, thread=11)
        self.assertNotIn('user_decision', self.store.get(child['id']))
        self.executor.assert_called_once()
        self.now[0] += telegram_ops.DEFAULT_TTL + 1
        self.button(child, 0)
        self.assertNotIn('user_decision', self.store.get(child['id']))
        self.executor.assert_called_once()

    def test_project_collaborator_can_select_with_button(self):
        _, child = self.start_decision()
        with tty(True):
            workspaces.add_user(STRANGER, 'demo')
        self.executor.return_value = ok_result()
        self.button(child, 1, STRANGER)
        self.assertEqual(self.store.get(child['id'])['user_decision'], child['decision_request']['options'][1])

    def test_collaborator_free_text_takes_precedence_over_continue_intent(self):
        with tty(True):
            workspaces.add_user(STRANGER, 'demo')
        parent, child = self.start_decision(STRANGER)
        self.executor.return_value = ok_result()
        update = topic('continuar', 10)
        update['message']['from']['id'] = STRANGER
        self.gateway.handle(update)
        self.executor.assert_called_once()
        update['message']['text'] = 'confirmo'
        self.gateway.handle(update)
        self.assert_continued(parent, child, 'continuar')

    def test_decision_after_loop_or_repair_pauses_without_further_retries(self):
        trust.approve_tasks(self.project, {t.id: trust.verify_hash(t.verify)
                                          for t in telegram_ops.roadmap.load_valid(self.project).tasks},
                            channel='telegram')
        for repair in (False, True):
            with self.subTest(repair=repair):
                self.executor.reset_mock()
                results = [ok_result(), ok_result(summary=CORE)]
                if repair:
                    results.insert(1, ok_result(ok=False, summary='Fallo de dependencia', error_type='dependency'))
                self.executor.side_effect = results
                op = self.create('auto', instruction='Revisa el diseño')
                parent = self.store.execute(self.store.approve(op['id'], OWNER, GROUP, 10), self.executor)
                self.assertEqual(parent['status'], 'paused')
                self.assertEqual(parent.get('repairs', 0), int(repair))
                self.assertEqual(self.executor.call_count, len(results))
                self.assertIn('decision_request', self.store.get(parent['waiting_for']))

    def test_loop_stops_after_two_empty_iterations_even_with_state_changes(self):
        result = ClaudeAdapter(config.load(self.project)).result(
            Call('core', '', None, 'decision-loop', '', self.project, self.project),
            True, 'Último resumen sin tareas completadas', None, None, '')
        adapter = mock.Mock()
        adapter.run.return_value = result
        with mock.patch.object(loop, '_choose', return_value=('claude', 'claude')), \
                mock.patch.object(loop.router, 'plan_route', return_value=[mock.Mock(outcome='elegido')]), \
                mock.patch.object(loop.adapters, 'get', return_value=adapter), \
                mock.patch.object(loop, '_fingerprint', side_effect=range(20)):
            report = loop.run(self.project, 'auto', 1, 1, False)
        self.assertEqual(report.iterations, 2)
        self.assertEqual(adapter.run.call_count, 2)
        self.assertEqual(report.completed, 0)
        self.assertIn(result.summary, report.message)

    def test_visible_summary_filters_parenthetic_warning_and_approval_format(self):
        op = self.create()
        self.assertIn(f"o escribe: /approve {op['id']}", self.store.describe(op))
        text = self.gateway._result_text({**op, 'status': 'done', 'result': ok_result(
            summary='(Omitidos 9 enlaces no versionados (omitido: cache))\nResumen útil',
            tests='Omitidos 9 enlaces no versionados (omitido: cache)\nPruebas OK')})
        self.assertNotIn('Omitidos', text)
        self.assertIn('Resumen útil', text)

    def test_copied_parenthesis_keeps_approval_single_use(self):
        op = self.create('run')
        approved = self.store.approve(op['id'] + ')', OWNER, GROUP, 10)
        executor = mock.Mock(return_value=ok_result())
        done = self.store.execute(approved, executor)
        self.assertEqual(done['status'], 'done')
        executor.assert_called_once()
        with self.assertRaises(HefestoError):
            self.store.approve(op['id'] + ')', OWNER, GROUP, 10)

    def test_expired_decision_renews_question_instead_of_generic_continuation(self):
        parent, child = self.start_decision()
        self.now[0] += telegram_ops.DEFAULT_TTL + 1
        renewed = self.store.continue_auto(self.store.get(parent['id']))
        self.assertNotEqual(child['id'], renewed['id'])
        self.assertEqual(child['decision_request'], renewed['decision_request'])
        self.executor.assert_called_once()

    def test_loop_decision_returns_immediately(self):
        result = ClaudeAdapter(config.load(self.project)).result(
            Call('core', '', None, 'decision-loop', '', self.project, self.project),
            True, CORE, None, None, '')
        adapter = mock.Mock()
        adapter.run.return_value = result
        with mock.patch.object(loop, '_choose', return_value=('claude', 'claude')), \
                mock.patch.object(loop.router, 'plan_route', return_value=[mock.Mock(outcome='elegido')]), \
                mock.patch.object(loop.adapters, 'get', return_value=adapter):
            report = loop.run(self.project, 'auto', 1, 1, False)
        self.assertEqual(report.iterations, 1)
        self.assertEqual(report.code, 0)
        self.assertIn(CORE, report.message)

    def test_stalled_loop_pauses_pilot_without_repair(self):
        trust.approve_tasks(self.project, {t.id: trust.verify_hash(t.verify)
                                          for t in telegram_ops.roadmap.load_valid(self.project).tasks},
                            channel='telegram')
        self.executor.side_effect = [ok_result(), ok_result(
            summary='El orquestador no avanza (2 iteraciones sin completar tareas). Última respuesta: detalle')]
        op = self.create('auto')
        parent = self.store.execute(self.store.approve(op['id'], OWNER, GROUP, 10), self.executor)
        self.assertEqual(parent['status'], 'paused')
        self.assertEqual(parent.get('repairs', 0), 0)
        self.assertIn('detalle', parent['result']['summary'])
        self.assertEqual(self.executor.call_count, 2)

    def test_skipped_links_only_go_to_log(self):
        from hefesto import approval

        stderr = io.StringIO()
        cache = self.project / 'cache.css'
        cache.write_text('irrelevant', encoding='utf-8')
        with mock.patch.object(approval.gitops, '_is_link', side_effect=lambda p: p.name == 'cache.css'), \
                contextlib.redirect_stderr(stderr), mock.patch('hefesto.log.event') as event:
            self.assertEqual(approval.gate(self.project, self.project,
                                          git(self.project, 'rev-parse', 'HEAD'), 'web', 'delegation'), [])
        self.assertTrue(any('Omitidos' in str(call) for call in event.call_args_list))
        self.assertEqual(stderr.getvalue(), '')
