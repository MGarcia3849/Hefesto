"""Autocorrección acotada y resultados legibles con ejecutores sin red."""

from __future__ import annotations

import json
import subprocess
from unittest import mock

from hefesto import roadmap, state, telegram, telegram_ops, telegram_progress, trust, workspaces
from tests.test_telegram import FakeTransport, OWNER
from tests import test_telegram_autopilot
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP


class SelfhealTests(OpsCase):
    def run_auto(self, executor, notify=None):
        op = self.create('auto', instruction='Corrige el calendario')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        return self.store.execute(approved, executor, notify)

    def approve_verifies(self):
        trust.approve_tasks(self.project, {t.id: trust.verify_hash(t.verify)
                                          for t in roadmap.load_valid(self.project).tasks}, channel='telegram')

    def finish_task(self):
        roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', 'TASK-001', 'x')

    def test_plan_failure_calls_core_with_bounded_redacted_diagnostic(self):
        calls, notices = [], []

        def execute(op):
            calls.append(op)
            return ok_result(ok=False, summary='No se pudo planificar') if len(calls) == 1 else ok_result()

        done = self.run_auto(execute, notices.append)
        self.assertEqual(done['status'], 'paused')
        self.assertEqual([c['action'] for c in calls], ['plan', 'plan', 'plan'])
        self.assertIn('No amplíes el alcance', calls[1]['instruction'])
        self.assertIn('No se pudo planificar', calls[1]['instruction'])
        self.assertIn('No ejecutes deploy, push, finish', calls[1]['instruction'])
        self.assertEqual(calls[2]['instruction'], calls[0]['instruction'])
        self.assertIn('⚠️ Error detectado:', notices[0])
        self.assertIn('Lo corrijo (intento 1 de 3)', notices[0])

    def test_task_failure_continues_loop_without_replacing_escalation(self):
        self.approve_verifies()
        calls = []

        def execute(op):
            calls.append(op['action'])
            if calls == ['plan', 'run']:
                return {**ok_result(ok=False, summary='Falló la implementación'), 'error_class': 'task'}
            if op['action'] == 'run':
                self.finish_task()
            return ok_result()

        done = self.run_auto(execute)
        self.assertEqual(done['status'], 'done')
        self.assertEqual(calls, ['plan', 'run', 'run'])
        self.assertEqual(done['repairs'], 1)

    def test_environment_failure_diagnoses_with_core_then_retries_loop(self):
        self.approve_verifies()
        calls = []

        def execute(op):
            calls.append(op['action'])
            if calls == ['plan', 'run']:
                return {**ok_result(ok=False, summary='Dependencia no instalada'), 'error_type': 'dependency'}
            if op['action'] == 'run':
                self.finish_task()
            return ok_result()

        self.assertEqual(self.run_auto(execute)['status'], 'done')
        self.assertEqual(calls, ['plan', 'run', 'plan', 'run'])

    def test_three_corrections_exhaust_budget_and_offer_new_unapproved_operation(self):
        notices = []
        executor = mock.Mock(return_value=ok_result(ok=False, summary='Falta una dependencia'))
        done = self.run_auto(executor, notices.append)
        self.assertEqual(done['status'], 'failed')
        self.assertEqual(executor.call_count, 4)
        self.assertEqual(len(notices), 3)
        self.assertIn('intento 3 de 3', notices[-1])
        self.assertIn('❌ No he podido corregirlo solo:', done['result']['summary'])
        retry = next(op for op in self.store.list() if op.get('retry_of') == done['id'])
        self.assertEqual(retry['status'], 'pending')
        self.assertEqual(retry['instruction'], done['instruction'])
        self.assertEqual([b['text'] for b in telegram.Gateway._buttons(retry)], ['Reintentar', 'Parar'])
        self.assertNotIn(retry['id'], self.store._read()['approved'])

    def test_environment_movement_gate_repairs_without_granting_permission(self):
        self.approve_verifies()
        calls = []

        def execute(op):
            calls.append(op['action'])
            if calls == ['plan', 'run']:
                return {**ok_result(ok=False, summary='Gate de movimiento bloqueado por error de git'),
                        'error_type': 'gate', 'error_class': 'environment'}
            if op['action'] == 'plan' and len(calls) > 1:
                self.assertIn('Conserva la barrera de movimiento', op['instruction'])
                self.assertIn('ni cambies contratos, permisos o aprobaciones', op['instruction'])
            if op['action'] == 'run':
                self.finish_task()
            return ok_result()

        self.assertEqual(self.run_auto(execute)['status'], 'done')
        self.assertEqual(calls, ['plan', 'run', 'plan', 'run'])

    def test_circuit_breaker_offers_buttons_without_retrying(self):
        self.approve_verifies()
        calls = []

        def execute(op):
            calls.append(op['action'])
            if op['action'] == 'run':
                current = state.load(self.project)
                current['status'] = 'BLOCKED_NEED_ARCHITECT_REVIEW'
                current['current_task_id'] = 'TASK-001'
                state.save(self.project, current)
            return ok_result(ok=False) if op['action'] == 'run' else ok_result()

        done = self.run_auto(execute)
        self.assertEqual(calls, ['plan', 'run'])
        self.assertIn('No he podido corregirlo solo', done['result']['summary'])
        self.assertTrue(any(op.get('retry_of') == done['id'] for op in self.store.list()))

    def test_circuit_breaker_creates_owner_unblock_with_redacted_reason(self):
        op = self.create('auto', instruction='Corrige el calendario')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        secret = 'AKIA' + '1234567890ABCDEF'

        def execute(_op):
            current = state.load(self.project)
            current.update(status='BLOCKED_NEED_ARCHITECT_REVIEW', current_task_id='TASK-001',
                           error_history=[{'error': f'Fallo confirmado\n{secret}'}])
            state.save(self.project, current)
            raise telegram_ops.HefestoError('Circuit breaker: tarea bloqueada', telegram_ops.EXIT_BLOCKED)

        done = self.store.execute(approved, execute)
        retry = next(item for item in self.store.list() if item.get('retry_of') == done['id'])
        self.assertEqual(retry['action'], 'unblock')
        self.assertTrue(retry['scope']['resume'])
        self.assertIn('Motivo: Fallo confirmado [REDACTED]', done['result']['summary'])
        self.assertNotIn(secret, done['result']['summary'])
        self.assertEqual([button['text'] for button in telegram.Gateway._buttons(retry)],
                         ['🔓 Desbloquear y seguir', '❌ Cancelar'])

    def test_deploy_push_and_finish_are_never_retried(self):
        for action in ('deploy', 'push', 'finish'):
            with self.subTest(action=action):
                op = self.create(action)
                with mock.patch.object(telegram_ops, 'check_pin', return_value=True):
                    approved = self.store.approve(op['id'], OWNER, GROUP, 10, pin='4826')
                executor = mock.Mock(return_value=ok_result(ok=False, summary='Error de entorno'))
                self.assertEqual(self.store.execute(approved, executor)['status'], 'failed')
                executor.assert_called_once()

    def test_json_result_is_prose_and_preserves_agent_final_text(self):
        summary = json.dumps({'success': False, 'summary': 'He corregido el calendario.\nPruebas: OK',
                              'provider': 'codex', 'model': 'default', 'duration_seconds': 12})
        result = ok_result(summary=summary, tests=summary)
        done = {'id': 'abc', 'project': 'demo', 'action': 'run', 'status': 'failed', 'result': result}
        text = telegram.Gateway._result_text(done)
        self.assertNotIn('{', text)
        self.assertIn('La ejecución falló.', text)
        self.assertIn('He corregido el calendario.\nPruebas: OK', text)
        self.assertIn('codex / default', text)
        self.assertIn('12 s', text)
        self.assertNotIn('{', self.store.describe(self.create('auto')))

    def test_mixed_pretty_json_is_also_readable(self):
        output = 'Diagnóstico:\n' + json.dumps({'success': True, 'summary': 'Listo'}, indent=2) + '\nFin'
        text = telegram_progress.readable(output)
        self.assertNotIn('{', text)
        self.assertIn('Listo', text)
        self.assertIn('Fin', text)

    def test_default_core_command_includes_diagnostic(self):
        op = self.create('plan', instruction='Diagnostica el error sin ampliar el alcance')
        op['status'] = 'running'
        with mock.patch.object(telegram_ops.subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, '{"success": true, "summary": "Corregido"}', '')) as run, \
                mock.patch.object(telegram_ops.gitops, 'out', return_value='main'):
            telegram_ops.default_executor(op)
        self.assertEqual(run.call_args.args[0][-4:], ['run', 'core', '--', op['instruction']])
        self.assertFalse(run.call_args.kwargs['shell'])


class SelfhealGatewayTests(OpsCase):
    def setUp(self):
        super().setUp()
        workspaces.bind(GROUP, 10, 'demo')
        self.transport = FakeTransport()
        self.actions = []
        self.executor = mock.Mock(side_effect=self.simulate)
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), self.transport,
            audit_path=self.tmp / 'auto-audit.jsonl', ops=self.store, executor=self.executor)
        self.addCleanup(self.gateway.close)

    simulate = test_telegram_autopilot.AutopilotTests.simulate
    start = test_telegram_autopilot.AutopilotTests.start
    decide = test_telegram_autopilot.AutopilotTests.decide

    def test_notifications_reach_original_topic(self):
        original = self.simulate
        count = 0

        def execute(op):
            nonlocal count
            count += 1
            return ok_result(ok=False, summary='Fallo de planificación') if count == 1 else original(op)

        self.executor.side_effect = execute
        self.start()
        notices = [params for method, params in self.transport.calls
                   if method == 'sendMessage' and '⚠️ Error detectado:' in params.get('text', '')]
        self.assertTrue(notices)
        self.assertEqual(notices[0]['message_thread_id'], 10)
        self.assertEqual(notices[0]['chat_id'], GROUP)
