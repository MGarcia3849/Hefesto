"""Piloto remoto: consentimiento, pausas persistentes y despliegue separado."""

from __future__ import annotations

import subprocess
from unittest import mock

from hefesto import roadmap, state, telegram, telegram_ops, trust, workspaces
from hefesto.util import HefestoError
from tests.helpers import git, tty
from tests.test_telegram import FakeTransport, OWNER, STRANGER
from tests.test_telegram_ops import OpsCase, ROADMAP_TEXT, ok_result
from tests.test_workspaces import GROUP, topic


class AutopilotTests(OpsCase):
    def setUp(self) -> None:
        super().setUp()
        workspaces.bind(GROUP, 10, 'demo')
        self.transport = FakeTransport()
        self.actions: list[str] = []
        self.executor = mock.Mock(side_effect=self.simulate)
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), self.transport,
            audit_path=self.tmp / 'auto-audit.jsonl', ops=self.store, executor=self.executor)
        self.addCleanup(self.gateway.close)

    def simulate(self, op: dict) -> dict:
        self.actions.append(op['action'])
        if op['action'] == 'trust':
            trust.approve_tasks(self.project, {e['task']: e['sha256'] for e in op['scope']['verifies']},
                                channel='telegram')
        if op['action'] == 'run':
            pending = [t for t in roadmap.load_valid(self.project).tasks if t.marker != 'x']
            roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', pending[0].id, 'x')
        return ok_result(summary='Tarea comprobada y commit creado', tests='unittest: OK')

    def say(self, text: str) -> str:
        return '\n'.join(self.gateway.handle(topic(text, 10)))

    def decide(self, op: dict, accept: bool = True) -> str:
        message = topic('Propuesta', 10)['message']
        return '\n'.join(self.gateway.handle({'callback_query': {
            'id': 'auto-button', 'from': {'id': OWNER}, 'message': message,
            'data': ('ok:' if accept else 'no:') + op['id']}}))

    def start(self) -> dict:
        op = self.create('auto', instruction='Corrige el calendario y sus pruebas')
        self.decide(op)
        return self.store.get(op['id'])

    def child(self, action: str) -> dict:
        return next(op for op in self.store.list() if op['action'] == action and op['status'] == 'pending')

    def test_work_request_creates_auto_and_explicit_plan_stays_plan(self) -> None:
        self.say('Corrige el calendario')
        self.assertEqual(self.store.list()[-1]['action'], 'auto')
        self.say('/plan revisa el calendario')
        self.assertEqual(self.store.list()[-1]['action'], 'plan')
        self.executor.assert_not_called()

    def test_plan_trust_all_tasks_then_deploy_proposal_with_buttons(self) -> None:
        path = self.project / '.hefesto/ROADMAP.md'
        path.write_text(ROADMAP_TEXT + ROADMAP_TEXT.split('## Fase 1 — Telegram\n')[1].replace('TASK-001', 'TASK-002'),
                        encoding='utf-8')
        auto = self.start()
        self.assertEqual(auto['status'], 'paused')
        self.assertEqual(auto['step'], 'loop')
        self.assertEqual(self.actions, ['plan'])
        approval = self.child('trust')
        self.assertEqual(len(approval['scope']['verifies']), 2)
        self.assertIn('✅ Adelante', str(self.transport.calls))
        reply = self.decide(approval)
        self.assertIn('✅ Todo terminado en demo', reply)
        self.assertIn('Tareas hechas: 2', reply)
        self.assertEqual(self.actions, ['plan', 'trust', 'run', 'run'])
        self.assertEqual(self.store.get(auto['id'])['status'], 'done')
        self.assertEqual(self.child('deploy')['status'], 'pending')
        self.assertIn('🚀 Desplegar', str(self.transport.calls))
        self.assertIn('Ahora no', str(self.transport.calls))

    def test_trust_expiration_pauses_notifies_and_can_be_renewed(self) -> None:
        auto = self.start()
        child = self.child('trust')
        self.now[0] += telegram_ops.DEFAULT_TTL + 1
        self.gateway.poll_once()
        self.assertEqual(self.store.get(child['id'])['status'], 'expired')
        self.assertEqual(self.store.get(auto['id'])['status'], 'paused')
        self.assertIn('ha caducado', str(self.transport.calls))
        self.assertNotIn('run', self.actions)
        self.say('continuar')
        replacement = self.child('trust')
        self.assertNotEqual(child['id'], replacement['id'])
        self.assertIn('Todo terminado', self.decide(replacement))

    def test_trust_is_single_use_and_wrong_actor_cannot_approve(self) -> None:
        self.start()
        child = self.child('trust')
        with self.assertRaises(HefestoError):
            self.store.approve(child['id'], STRANGER, GROUP, 10)
        self.decide(child)
        count = self.executor.call_count
        self.decide(child)
        self.assertEqual(self.executor.call_count, count)

    def test_changed_verify_invalidates_intermediate_approval(self) -> None:
        self.start()
        child = self.child('trust')
        path = self.project / '.hefesto/ROADMAP.md'
        path.write_text(ROADMAP_TEXT.replace('test -f src/calendario.py', 'python -m unittest'), encoding='utf-8')
        with self.assertRaises(HefestoError):
            self.store.approve(child['id'], OWNER, GROUP, 10)
        self.assertNotIn('run', self.actions)

    def test_stop_between_tasks_stops_loop(self) -> None:
        original = self.simulate

        def execute(op: dict) -> dict:
            result = original(op)
            if op['action'] == 'run':
                (self.project / '.hefesto/STOP').touch()
            return result

        self.executor.side_effect = execute
        auto = self.start()
        reply = self.decide(self.child('trust'))
        self.assertIn('STOP', reply)
        self.assertEqual(self.store.get(auto['id'])['status'], 'failed')
        self.assertFalse(any(op['action'] == 'deploy' for op in self.store.list()))

    def test_circuit_breaker_stops_and_notifies(self) -> None:
        original = self.simulate

        def execute(op: dict) -> dict:
            result = original(op)
            if op['action'] == 'run':
                data = state.load(self.project)
                data.update(status='BLOCKED_NEED_ARCHITECT_REVIEW', current_task_id='TASK-001')
                state.save(self.project, data)
            return result

        self.executor.side_effect = execute
        auto = self.start()
        self.assertIn('Circuit breaker', self.decide(self.child('trust')))
        self.assertEqual(self.store.get(auto['id'])['status'], 'failed')
        self.assertFalse(any(op['action'] == 'deploy' for op in self.store.list()))

    def test_deploy_requires_pin_and_its_own_approval(self) -> None:
        with tty(True, []):
            telegram_ops.set_pin('4826')
        self.start()
        self.decide(self.child('trust'))
        deploy = self.child('deploy')
        self.assertIn('PIN', self.decide(deploy))
        self.assertNotIn('deploy', self.actions)
        self.assertIn('PIN no aceptado', self.say('0000'))
        self.assertNotIn('deploy', self.actions)
        self.say('4826')
        self.assertEqual(self.actions[-1], 'deploy')

    def test_now_no_never_deploys(self) -> None:
        self.start()
        self.decide(self.child('trust'))
        deploy = self.child('deploy')
        self.decide(deploy, False)
        self.assertEqual(self.store.get(deploy['id'])['status'], 'rejected')
        self.assertNotIn('deploy', self.actions)

    def test_long_summary_keeps_completion_message(self) -> None:
        done = {'id': 'abc', 'action': 'auto', 'status': 'done', 'project': 'demo',
                'result': ok_result(summary='✅ Todo terminado en demo\n' + 'Detalle. ' * 1000)}
        self.assertTrue(self.gateway._result_text(done).startswith('✅ Todo terminado en demo\n'))

    def test_questions_pause_with_continue_stop_buttons(self) -> None:
        self.executor.side_effect = None
        self.executor.return_value = ok_result(summary='Preguntas abiertas: ¿qué título quieres?')
        auto = self.start()
        self.assertEqual(auto['status'], 'paused')
        self.assertEqual(self.child('continue')['parent'], auto['id'])
        self.assertIn('Seguir', str(self.transport.calls))
        self.assertIn('Parar', str(self.transport.calls))
        self.executor.assert_called_once()

    def test_movement_gate_pauses_without_authorizing_motion(self) -> None:
        original = self.simulate

        def execute(op: dict) -> dict:
            if op['action'] == 'run':
                return ok_result(ok=False, summary='Movimiento sin aprobar: usa hefesto approval')
            return original(op)

        self.executor.side_effect = execute
        auto = self.start()
        self.decide(self.child('trust'))
        self.assertEqual(self.store.get(auto['id'])['status'], 'paused')
        self.assertIn('hefesto approval', self.child('continue')['instruction'])

    def test_no_progress_pauses_instead_of_spinning(self) -> None:
        self.start()
        original = self.simulate
        self.executor.side_effect = lambda op: ok_result() if op['action'] == 'run' else original(op)
        reply = self.decide(self.child('trust'))
        self.assertIn('no avanzó', reply)
        self.assertTrue(any(op['status'] == 'paused' for op in self.store.list()))

    def test_default_executor_uses_core_then_single_task_cli_loops(self) -> None:
        self.gateway.executor = telegram_ops.default_executor
        calls = []

        def cli(args, **kwargs):
            calls.append(args)
            self.assertFalse(kwargs['shell'])
            if 'loop' in args:
                roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', 'TASK-001', 'x')
            return subprocess.CompletedProcess(args, 0, 'Pruebas y commit: OK', '')

        with mock.patch.object(telegram_ops.subprocess, 'run', side_effect=cli):
            # gitops also uses subprocess; replace its observational reads separately.
            with mock.patch.object(telegram_ops.gitops, 'out', return_value='main'), \
                    mock.patch.object(telegram_ops.gitops, 'current_branch', return_value='main'):
                auto = self.start()
                self.decide(self.child('trust'))
        self.assertEqual(self.store.get(auto['id'])['status'], 'done')
        self.assertEqual(calls[0][-4:], ['run', 'core', '--', auto['instruction']])
        self.assertEqual(calls[1][-5:], ['loop', '--max-tasks', '1', '--max-turns', '6'])

    def test_standing_delivery_permission_cannot_deploy_inside_auto_loop(self) -> None:
        self.start()
        with mock.patch.object(telegram_ops.delivery, 'is_authorized', return_value=True):
            reply = self.decide(self.child('trust'))
        self.assertIn('aprobación final', reply)
        self.assertNotIn('run', self.actions)
        self.assertNotIn('deploy', self.actions)

    def test_write_slot_prevents_plan(self) -> None:
        op = self.create('auto')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        with workspaces.write_slot(self.ws_project):
            done = self.store.execute(approved, self.executor)
        self.assertEqual(done['status'], 'failed')
        self.executor.assert_not_called()

    def test_stop_before_approval_never_calls_executor(self) -> None:
        op = self.create('auto')
        (self.project / '.hefesto/STOP').touch()
        self.assertIn('STOP', self.decide(op))
        self.executor.assert_not_called()

    def test_exact_existing_task_reference_does_not_replan(self) -> None:
        op = self.create('auto', instruction='TASK-001')
        self.decide(op)
        self.assertEqual(self.actions, [])
        self.decide(self.child('trust'))
        self.assertEqual(self.actions, ['trust', 'run'])

    def test_new_project_prepares_before_planning(self) -> None:
        folder = self.tmp / 'new-project'
        folder.mkdir()
        git(folder, 'init', '-q', '-b', 'main')
        git(folder, 'commit', '--allow-empty', '-q', '-m', 'initial')
        with tty(True):
            project = workspaces.add_project('new-project', folder)
        op = self.store.create('auto', project, OWNER, GROUP, 10, 'Crea el calendario')
        actions = []

        def execute(call):
            actions.append(call['action'])
            if call['action'] == 'prepare':
                code, out, err = self.run_cli('init', str(folder), '--shared', '--providers', 'gemini,codex')
                self.assertEqual(code, 0, out + err)
            if call['action'] == 'plan':
                (folder / '.hefesto/ROADMAP.md').write_text(ROADMAP_TEXT, encoding='utf-8')
            return ok_result()

        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        result = self.store.execute(approved, execute)
        self.assertEqual(actions, ['prepare', 'plan'])
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(result['step'], 'loop')

    def test_late_worker_cannot_resume_after_recovery(self) -> None:
        original = self.simulate

        def execute(op):
            result = original(op)
            self.store.recover()
            return result

        self.executor.side_effect = execute
        auto = self.start()
        self.assertEqual(auto['status'], 'paused')
        self.assertEqual(self.actions, ['plan'])
        self.assertFalse(any(op['action'] == 'deploy' for op in self.store.list()))

    def test_recovery_is_paused_and_requires_a_fresh_human_decision(self) -> None:
        op = self.create('auto')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        queued = self.store.enqueue(approved)
        self.assertEqual(self.store.recover(), [op['id']])
        self.assertEqual(self.store.get(op['id'])['status'], 'paused')
        self.assertEqual(self.child('continue')['parent'], op['id'])
        with self.assertRaises(HefestoError):
            self.store.execute(queued, self.executor)
        self.executor.assert_not_called()
        self.decide(self.child('continue'))
        self.assertEqual(self.actions, ['plan'])
        self.assertEqual(self.store.get(op['id'])['status'], 'paused')
        self.assertEqual(self.child('trust')['parent'], op['id'])

    def test_background_worker_releases_queue_while_waiting_for_trust(self) -> None:
        self.gateway.background = True
        op = self.create('auto')
        self.assertIn('En marcha', self.decide(op))
        for queue in self.gateway._queues.values():
            queue.join()
        self.assertEqual(self.store.get(op['id'])['status'], 'paused')
        self.decide(self.child('trust'))
        for queue in self.gateway._queues.values():
            queue.join()
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertIn('Todo terminado', str(self.transport.calls))
