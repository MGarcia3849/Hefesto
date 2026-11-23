"""Autorreparación interna con ejecutores y servicio sin red."""
from __future__ import annotations

import os
import threading
from unittest import mock

from hefesto import config, roadmap, state, telegram, telegram_ops, telegram_service, trust, util, workspaces
from tests.helpers import git
from tests.test_telegram import FakeTransport, OWNER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP


INTERNAL = ok_result(ok=False, summary='No se puede verificar el movimiento: ruta demasiado larga')


class SelfrepairTests(OpsCase):
    def setUp(self):
        super().setUp()
        # A separate registered checkout represents the running Hefesto installation.
        self.framework = self.tmp / 'framework'
        self.assertEqual(self.run_cli('init', str(self.framework), '--shared')[0], 0)
        (self.framework / 'hefesto').mkdir()
        for name in ('cli.py', 'telegram.py'):
            (self.framework / 'hefesto' / name).write_text('# framework\n', encoding='utf-8')
        with mock.patch('hefesto.util.is_tty', return_value=True):
            workspaces.add_project('hefesto', self.framework)
        self.transport = FakeTransport()
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), self.transport,
            ops=self.store, executor=mock.Mock(return_value=INTERNAL))
        self.addCleanup(self.gateway.close)

    def start(self, automatic=False):
        util.atomic_write_json(util.hefesto_home() / 'autonomy.json', {'self_repair': automatic})
        op = self.create('auto', instruction='Corrige el calendario')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        return self.store.execute(approved, mock.Mock(return_value=INTERNAL))

    def test_classification(self):
        positive = [INTERNAL, ok_result(summary='Traceback (most recent call last):\n File "hefesto\\approval.py"'),
                    ok_result(summary='Traceback\n File "/src/hefesto/approval.py"'),
                    ok_result(summary='Movimiento bloqueado en web/build/test_cache/main.js: animation'),
                    ok_result(summary='Operación desconocida'), ok_result(error_type='KeyError'),
                    ok_result(summary='2 iteraciones sin completar tareas por el entorno de Hefesto')]
        negative = [ok_result(ok=False, summary='FAILED tests/test_calendar.py: AssertionError'),
                    ok_result(ok=False, summary='Movimiento bloqueado en web/main.css: animation'),
                    {**INTERNAL, 'error_class': 'setup'}, {**INTERNAL, 'error_type': 'auth'},
                    {**INTERNAL, 'error_class': 'quota'}]
        for result in positive:
            with self.subTest(result=result):
                self.assertTrue(telegram_ops.internal_failure(result))
        for result in negative:
            with self.subTest(result=result):
                self.assertFalse(telegram_ops.internal_failure(result))

    def test_off_offers_unapproved_repair_and_pauses_original(self):
        parent = self.start()
        self.assertEqual((parent['status'], parent['step']), ('paused', 'awaiting_self_repair'))
        child = self.store.get(parent['waiting_for'])
        self.assertEqual(child['project'], 'hefesto')
        self.assertNotIn(child['id'], self.store._read()['approved'])
        self.assertEqual([b['text'] for b in telegram.Gateway._buttons(child)], ['🔧 Arréglalo', 'Parar'])
        self.assertIn(parent['id'], child['instruction'])
        self.assertIn('sin modificar tests de contrato', child['instruction'])
        self.assertIn('No ejecutes finish, push ni deploy', child['instruction'])

    def test_on_approves_without_button_and_audits(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        self.assertIn(child['id'], self.store._read()['approved'])
        audit = util.read_jsonl(util.state_home() / 'telegram-audit.jsonl')
        self.assertTrue(any(row.get('actor') == 'hefesto-autonomy' and row['event'] == 'approved' for row in audit))

    def test_repair_does_not_recursively_repair_itself(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        self.assertIsNone(self.store.request_self_repair(child, INTERNAL))
        self.assertEqual(len([op for op in self.store.list() if op.get('repair_of')]), 1)

    def test_repair_uses_normal_plan_and_loop_without_delivery(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        git(self.framework, 'checkout', '-b', 'hefesto/repair')
        git(self.framework, 'add', 'hefesto/cli.py', 'hefesto/telegram.py')
        git(self.framework, 'commit', '-q', '-m', 'framework fixture')
        target = self.framework / '.hefesto/ROADMAP.md'
        target.write_text((self.project / '.hefesto/ROADMAP.md').read_text(encoding='utf-8'), encoding='utf-8')
        trust.approve_tasks(self.framework, {t.id: trust.verify_hash(t.verify)
                                           for t in roadmap.load_valid(self.framework).tasks}, channel='telegram')
        actions = []

        def execute(op):
            actions.append(op['action'])
            self.assertEqual(op['project'], 'hefesto')
            if op['action'] == 'run':
                roadmap.set_marker(target, 'TASK-001', 'x')
            return ok_result()

        done = self.store.execute(child, execute)
        self.assertEqual(done['status'], 'done', done.get('result'))
        self.assertEqual(actions, ['plan', 'run'])
        self.assertEqual(done['result']['branch'], 'hefesto/repair')
        self.assertFalse(any(op['action'] in ('deploy', 'finish', 'push') for op in self.store.list()))

    def test_redacts_and_bounds_error_instruction(self):
        op = self.create('auto', instruction='Corrige el calendario')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        error = {**INTERNAL, 'summary': INTERNAL['summary'] + ' api_key=sk-' + 'a' * 40 + ' x' * 2000}
        parent = self.store.execute(approved, mock.Mock(return_value=error))
        child = self.store.get(parent['waiting_for'])
        self.assertNotIn('sk-' + 'a' * 40, child['instruction'])
        self.assertLess(len(child['instruction']), 2200)

    def test_unexpected_orchestrator_exception_requests_repair(self):
        op = self.create('auto', instruction='Corrige el calendario')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        with mock.patch.object(self.store, '_execute_auto', side_effect=ValueError('Estado interno inválido')):
            parent = self.store.execute(approved, mock.Mock())
        self.assertEqual(parent['step'], 'awaiting_self_repair')
        self.assertEqual(parent['status'], 'paused')

    def test_gateway_launches_automatic_child(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        with mock.patch.object(self.store, 'execute', return_value=parent), \
                mock.patch.object(self.gateway, '_execute_operation', wraps=self.gateway._execute_operation) as execute:
            # The nested execution is observed without running a real repair or restarting.
            with mock.patch.object(self.store, 'get', wraps=self.store.get):
                def result(op, *args):
                    return parent if op['id'] == parent['id'] else {**child, 'status': 'paused'}
                self.store.execute.side_effect = result
                self.gateway._execute_operation(parent)
            self.assertEqual(execute.call_args_list[1].args[0]['id'], child['id'])

    def test_success_restarts_and_resumes_once_after_startup(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        done = {**child, 'status': 'done', 'result': ok_result(summary='Gate corregido')}
        with self.store._lock():
            data = self.store._read()
            data['operations'][child['id']] = done
            util.atomic_write_json(self.store.path, data)
        restarted = threading.Event()
        with mock.patch.object(self.store, 'execute', return_value=done), \
                mock.patch.object(telegram_service, 'restart', side_effect=lambda: (restarted.set() or 0, 'OK')):
            self.gateway._execute_operation(child)
            self.assertTrue(restarted.wait(3))
        self.assertEqual(self.store.get(parent['id'])['status'], 'paused')
        with mock.patch.object(self.gateway, '_execute_operation') as execute:
            self.gateway.resume_self_repairs()
            self.assertEqual(execute.call_args.args[0]['id'], parent['id'])
            self.assertEqual(execute.call_args.args[0]['step'], 'plan')
            self.gateway.resume_self_repairs()
            self.assertEqual(execute.call_count, 1)

    def test_failed_repair_cooldown_then_retry_and_limit_two(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        failed = self.store.execute(child, mock.Mock(return_value=ok_result(ok=False, summary='No corregido')))
        self.assertEqual(failed['status'], 'failed')
        with mock.patch.object(self.store, '_pause_auto', wraps=self.store._pause_auto):
            paused = self.store.retry_self_repair(failed)
        self.assertEqual(paused['action'], 'continue')
        self.assertEqual(len([op for op in self.store.list() if op.get('repair_of')]), 1)
        # A human may retry after the cooldown; restore the original repair relationship.
        with self.store._lock():
            data = self.store._read()
            data['operations'][parent['id']]['waiting_for'] = child['id']
            util.atomic_write_json(self.store.path, data)
        self.now[0] += telegram_ops.SELF_REPAIR_COOLDOWN_SECONDS
        retry = self.store.retry_self_repair(failed)
        self.assertEqual([b['text'] for b in telegram.Gateway._buttons(retry)], ['Reintentar', 'Parar'])
        self.assertNotIn(retry['id'], self.store._read()['approved'])
        approved = self.store.approve(retry['id'], OWNER, GROUP, 10)
        failed = self.store.execute(approved, mock.Mock(return_value=ok_result(ok=False, summary='No corregido')))
        normal = self.store.retry_self_repair(failed)
        self.assertEqual(normal['action'], 'continue')
        self.assertEqual(self.store.get(parent['id'])['self_repairs'], 2)
        self.assertEqual(len([op for op in self.store.list() if op.get('repair_of')]), 2)

    def test_waits_for_in_progress_then_keeps_free_slot(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        load = state.load
        busy = {**load(self.framework), 'status': 'IN_PROGRESS', 'current_task_id': 'TASK-5104'}
        snapshot = dict(busy)
        project = workspaces.resolve('hefesto')

        def sleep(seconds):
            self.assertEqual(busy, snapshot)
            execute.assert_not_called()
            self.now[0] += seconds
            busy.update(status='IDLE', current_task_id=None)

        def run(*args):
            with self.assertRaises(util.HefestoError):
                with workspaces.write_slot(project):
                    self.fail('The repair must hold its reservation')
            return ok_result()

        with mock.patch.object(state, 'load', side_effect=lambda root: busy if root == self.framework else load(root)), \
                mock.patch.object(telegram_ops, '_sleep', side_effect=sleep) as pause, \
                mock.patch.object(self.store, '_execute_auto', side_effect=run) as execute:
            done = self.store.execute(child, mock.Mock())
        self.assertEqual(done['status'], 'done', done['result'])
        pause.assert_called_once_with(telegram_ops.SELF_REPAIR_POLL_SECONDS)
        execute.assert_called_once()

    def test_waits_for_write_slot_then_continues(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        slot = workspaces.write_slot(workspaces.resolve('hefesto'))
        slot.acquire()
        self.addCleanup(slot.release)

        def sleep(seconds):
            execute.assert_not_called()
            self.now[0] += seconds
            slot.release()

        with mock.patch.object(telegram_ops, '_sleep', side_effect=sleep) as pause, \
                mock.patch.object(self.store, '_execute_auto', return_value=ok_result()) as execute:
            done = self.store.execute(child, mock.Mock())
        self.assertEqual(done['status'], 'done', done['result'])
        pause.assert_called_once_with(telegram_ops.SELF_REPAIR_POLL_SECONDS)

    def test_busy_timeout_pauses_without_retries_or_touching_foreign_task(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        load = state.load
        busy = {**load(self.framework), 'status': 'IN_PROGRESS', 'current_task_id': 'TASK-5104'}
        snapshot = dict(busy)
        count = len(self.store.list())
        start = self.now[0]
        with mock.patch.object(state, 'load', side_effect=lambda root: busy if root == self.framework else load(root)), \
                mock.patch.object(telegram_ops, '_sleep', side_effect=lambda seconds: self.now.__setitem__(0, self.now[0] + seconds)), \
                mock.patch.object(self.gateway, 'executor') as execute, \
                mock.patch.object(self.store, 'retry_self_repair') as retry:
            done = self.gateway._execute_operation(child)
        self.assertEqual(done['status'], 'paused', done['result'])
        self.assertEqual(done['result']['summary'], 'Hefesto está ocupado con TASK-5104; reparo cuando termine')
        self.assertEqual(self.now[0] - start, 1800)
        self.assertEqual(busy, snapshot)
        self.assertEqual(len(self.store.list()), count)
        execute.assert_not_called()
        retry.assert_not_called()
        self.assertEqual(self.store.resume_self_repairs(), [])

    def test_slot_timeout_pauses_and_preserves_other_operation_lock(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        with workspaces.write_slot(workspaces.resolve('hefesto')) as slot, \
                mock.patch.object(telegram_ops, '_sleep', side_effect=lambda seconds: self.now.__setitem__(0, self.now[0] + seconds)):
            executor = mock.Mock()
            done = self.store.execute(child, executor)
            self.assertTrue(slot.held)
        self.assertEqual(done['status'], 'paused')
        self.assertEqual(done['result']['summary'], 'Hefesto está ocupado con otra operación; reparo cuando termine')
        executor.assert_not_called()

    def test_repair_runs_only_tasks_added_by_plan(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        git(self.framework, 'checkout', '-b', 'hefesto/repair')
        git(self.framework, 'add', 'hefesto/cli.py', 'hefesto/telegram.py')
        git(self.framework, 'commit', '-q', '-m', 'framework fixture')
        target = self.framework / '.hefesto/ROADMAP.md'
        original = (self.project / '.hefesto/ROADMAP.md').read_text(encoding='utf-8')
        target.write_text(original, encoding='utf-8')
        actions = []

        def execute(op):
            actions.append(op['action'])
            self.assertIn('Nunca falles', op['instruction'])
            if op['action'] == 'plan':
                added = original[original.index('- [ ] TASK-001:'):].replace('TASK-001', 'TASK-002')
                target.write_text(original + '\n' + added, encoding='utf-8')
                trust.approve_tasks(self.framework, {'TASK-002': trust.verify_hash(
                    roadmap.load_valid(self.framework).get('TASK-002').verify)}, channel='telegram')
            else:
                self.assertEqual(op['eligible_tasks'], ['TASK-002'])
                roadmap.set_marker(target, 'TASK-002', 'x')
            return ok_result()

        done = self.store.execute(child, execute)
        self.assertEqual(done['status'], 'done', done['result'])
        self.assertEqual(actions, ['plan', 'run'])
        self.assertEqual(roadmap.load_valid(self.framework).get('TASK-001').marker, ' ')
        self.assertEqual(done['repair_tasks'], ['TASK-002'])

    def test_close_task_never_reviews_or_closes_foreign_task(self):
        current = {'status': 'IN_PROGRESS', 'current_task_id': 'TASK-5104'}
        with mock.patch.object(state, 'load', return_value=current), \
                mock.patch.object(telegram_ops.subprocess, 'run') as cli:
            result = telegram_ops._pilot_close_task(self.framework, self.framework, 'hefesto',
                                                    'sin revisión pass', eligible_tasks=['TASK-002'])
        self.assertIsNone(result)
        cli.assert_not_called()

    def test_default_executor_refuses_foreign_active_task_before_run(self):
        parent = self.start(True)
        child = self.store.get(parent['waiting_for'])
        op = {**child, 'status': 'running', 'action': 'run', 'repair_tasks': ['TASK-002'],
              'eligible_tasks': ['TASK-002']}
        current = {'status': 'IN_PROGRESS', 'current_task_id': 'TASK-5104'}
        with mock.patch.object(telegram_ops, '_phase', return_value=('', {'branch': 'hefesto/repair'})), \
                mock.patch.object(telegram_ops.gitops, 'out', return_value=''), \
                mock.patch.object(state, 'load', return_value=current), \
                mock.patch.object(telegram_ops.subprocess, 'run') as cli, \
                mock.patch.object(telegram_ops, '_confirmed_core') as core:
            with self.assertRaisesRegex(util.HefestoError, 'tarea ajena'):
                telegram_ops.default_executor(op)
        cli.assert_not_called()
        core.assert_not_called()

    def test_cooldown_survives_store_reload_and_normalizes_error(self):
        first = self.start(True)
        repair = self.store.get(first['waiting_for'])
        with self.store._lock():
            data = self.store._read()
            data['operations'][repair['id']]['status'] = 'done'
            util.atomic_write_json(self.store.path, data)
        self.store = telegram_ops.Store(self.store.path, clock=lambda: self.now[0])
        self.now[0] += 3599
        op = self.create('auto')
        pause = self.store.request_self_repair(op, {**INTERNAL, 'summary': INTERNAL['summary'].upper() + '  \n'})
        self.assertTrue(pause['paused'])
        self.assertEqual(len([op for op in self.store.list() if op.get('repair_of')]), 1)
        self.now[0] += 1
        self.assertTrue(self.store.request_self_repair(self.create('auto'), INTERNAL)['paused'])
        self.assertEqual(len([op for op in self.store.list() if op.get('repair_of')]), 2)

    def test_distinct_error_can_launch_repair_within_hour(self):
        parent = self.start(True)
        with self.store._lock():
            data = self.store._read()
            data['operations'][parent['waiting_for']]['status'] = 'done'
            util.atomic_write_json(self.store.path, data)
        self.store.request_self_repair(self.create('auto'), {**INTERNAL, 'summary': 'Operación desconocida'})
        self.assertEqual(len([op for op in self.store.list() if op.get('repair_of')]), 2)

    def test_only_one_active_repair(self):
        first = self.start(True)
        second = self.start(True)
        self.assertEqual(len([op for op in self.store.list() if op.get('repair_of')]), 1)
        self.assertNotEqual(first['waiting_for'], second['waiting_for'])
        self.assertEqual(self.store.get(second['waiting_for'])['action'], 'continue')

    def test_missing_framework_uses_existing_selfheal(self):
        with mock.patch.object(workspaces, 'list_projects', return_value=[self.ws_project]):
            parent = self.start(True)
        self.assertEqual(parent['status'], 'failed')
        self.assertFalse(any(op.get('repair_of') for op in self.store.list()))

    def test_autonomy_requires_human_terminal(self):
        self.assertNotEqual(self.cli('telegram', 'autonomy', 'on')[0], 0)
        self.assertFalse(config.autonomy())
        self.assertEqual(self.cli('telegram', 'autonomy', 'on', tty_value=True)[0], 0)
        self.assertTrue(config.autonomy()['self_repair'])
        self.assertNotEqual(self.cli('telegram', 'autonomy', 'off')[0], 0)
        with mock.patch.dict(os.environ, {'HEFESTO_ROLE': 'forge'}):
            self.assertNotEqual(self.cli('telegram', 'autonomy', 'on', tty_value=True)[0], 0)
        self.assertEqual(self.cli('telegram', 'autonomy', 'off', tty_value=True)[0], 0)
        self.assertFalse(config.autonomy()['self_repair'])
        self.assertEqual(self.cli('telegram', 'autonomy', 'status')[0], 0)

    def test_restart_helper_survives_gateway(self):
        with mock.patch.object(telegram_service.subprocess, 'Popen') as spawn:
            self.assertEqual(telegram_service.restart()[0], 0)
        self.assertIn('autostart("restart")', spawn.call_args.args[0][-1])
        self.assertFalse(spawn.call_args.kwargs.get('shell', False))
