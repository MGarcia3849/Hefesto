"""Confirmed requests authorize exact safe verifies and requested motion in the gateway."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from hefesto import approval, roadmap, state, telegram, telegram_ops, trust, util, workspaces
from tests.test_telegram import FakeTransport, OWNER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic


class AutoApprovalTests(OpsCase):
    def setUp(self):
        super().setUp()
        (self.project / 'pyproject.toml').write_text('[project]\nname = "demo"\n', encoding='utf-8')
        workspaces.bind(GROUP, 10, 'demo')
        self.transport = FakeTransport()
        self.calls = []
        self.executor = mock.Mock(side_effect=self.execute)
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 200), self.transport,
            ops=self.store, executor=self.executor, audit_path=self.tmp / 'audit.jsonl')
        self.addCleanup(self.gateway.close)
        self.understand = mock.patch.object(self.gateway, '_understand',
                                           return_value='Añadir animaciones al calendario').start()
        self.addCleanup(mock.patch.stopall)

    def execute(self, op):
        self.calls.append(op)
        if op['action'] == 'plan':
            self.set_verify('python -m unittest tests.test_calendar && python tools/dev.py lint')
        if op['action'] == 'run':
            roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', 'TASK-001', 'x')
        return ok_result()

    def set_verify(self, command):
        path = self.project / '.hefesto/ROADMAP.md'
        text = path.read_text(encoding='utf-8')
        task = roadmap.load_valid(self.project).tasks[0]
        path.write_text(text.replace('`' + task.verify + '`', '`' + command + '`'), encoding='utf-8')

    def request(self):
        self.gateway.handle(topic('Corrige el calendario', 10))
        return self.store.pending(OWNER, GROUP, 10)[0]

    def approve(self, op):
        return '\n'.join(self.gateway.handle({'callback_query': {
            'id': 'approve', 'from': {'id': OWNER}, 'message': topic('', 10)['message'],
            'data': 'ok:' + op['id']}}))

    def test_new_safe_verifies_finish_without_another_confirmation(self):
        op = self.request()
        reply = self.approve(op)
        self.assertIn('✅ Todo terminado', reply)
        self.assertIn('🚀 ¿Despliego?', reply)
        self.assertNotIn('pausad', reply.lower())
        prompts = [p for method, p in self.transport.calls if method == 'sendMessage'
                   and p.get('reply_markup')]
        self.assertEqual(len(prompts), 2)  # Initial brief and final deployment only.
        task = roadmap.load_valid(self.project).tasks[0]
        record = trust.load(self.project)['verify'][task.id]
        self.assertEqual(record['sha256'], trust.verify_hash(task.verify))
        self.assertEqual(record['actor'], OWNER)
        self.assertEqual(record['reason'], op['scope']['confirmed_brief'])
        audit = util.read_jsonl(util.state_home() / 'telegram-audit.jsonl')
        self.assertTrue(any(r.get('kind') == 'verify' and r['actor'] == OWNER for r in audit))

    def test_unsafe_verifies_are_batched_for_human_approval(self):
        for command in ('python -m unittest | cat', 'curl example.invalid',
                        'python -m unittest && curl example.invalid'):
            with self.subTest(command=command):
                self.executor.side_effect = lambda op: (self.set_verify(command) or ok_result())
                op = self.request()
                self.approve(op)
                saved = self.store.get(op['id'])
                self.assertEqual(saved['status'], 'done')
                self.assertNotIn('parent', self.store.get(saved['waiting_for']))
                self.assertIn('verify sin aprobar', saved['result']['summary'])
                self.assertFalse(any(call['action'] == 'run' for call in self.calls))
                self.assertEqual(trust.load(self.project)['verify'], {})
                for pending in self.store.pending(OWNER, GROUP, 10):
                    self.assertEqual(pending['action'], 'trust')
                    self.store.reject(pending['id'], OWNER)

    def test_unsafe_verify_does_not_prevent_an_independent_task(self):
        path = self.project / '.hefesto/ROADMAP.md'
        path.write_text(path.read_text(encoding='utf-8') + '''
- [ ] TASK-002: Comprobar otra página
  - verify: `python -m unittest`
  - files: other.py
  - role: runner
  - size: S
''', encoding='utf-8')

        def execute(op):
            self.calls.append(op)
            if op['action'] == 'plan':
                self.set_verify('curl example.invalid')
            else:
                self.assertEqual(op['eligible_tasks'], ['TASK-002'])
                self.assertIn('TASK-001', op['instruction'])
                roadmap.set_marker(path, 'TASK-002', 'x')
            return ok_result()

        self.executor.side_effect = execute
        reply = self.approve(self.request())
        self.assertNotIn('pausad', reply.lower())
        self.assertEqual([t.marker for t in roadmap.load_valid(self.project).tasks], [' ', 'x'])
        self.assertEqual([c['action'] for c in self.calls], ['plan', 'run'])
        self.assertEqual(approval.records(self.project), [])

    def test_design_decision_is_recorded_and_passed_to_core(self):
        from tests.test_telegram_decisions import CORE

        def execute(op):
            self.calls.append(op)
            if op['action'] == 'plan':
                return ok_result(summary=CORE)
            self.assertIn('No hagas preguntas', op['instruction'])
            self.assertIn('conservará el comportamiento existente', op['instruction'])
            roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', 'TASK-001', 'x')
            return ok_result()

        self.executor.side_effect = execute
        reply = self.approve(self.request())
        self.assertIn('Todo terminado', reply)
        text = (self.project / '.hefesto/DECISIONS.md').read_text(encoding='utf-8')
        self.assertIn('Decisión autónoma de diseño', text)
        self.assertIn('Duda recibida:', text)
        self.assertNotIn('pausad', reply.lower())

    def test_recoverable_failure_retries_without_more_approval(self):
        failed = False

        def execute(op):
            nonlocal failed
            if op['action'] == 'run' and not failed:
                failed = True
                return ok_result(ok=False, summary='Fallo recuperable de prueba')
            return self.execute(op)

        self.executor.side_effect = execute
        reply = self.approve(self.request())
        self.assertTrue(failed)
        self.assertIn('Todo terminado', reply)
        self.assertNotIn('pausad', str(self.transport.calls).lower())

    def test_simulated_cli_plan_adds_verify_and_completes_after_one_confirmation(self):
        self.gateway.executor = telegram_ops.default_executor

        def cli(args, **kwargs):
            self.assertFalse(kwargs['shell'])
            self.assertEqual(args[5:8], ['run', 'core', '--'])
            self.assertIn('No hagas preguntas', args[-1])
            self.set_verify('python -m unittest && python tools/dev.py lint')
            return subprocess.CompletedProcess(args, 0, 'Plan terminado', '')

        def core(root, instruction):
            self.assertEqual(trust.status(root, roadmap.load_valid(root).tasks[0]), 'trusted')
            roadmap.set_marker(root / '.hefesto/ROADMAP.md', 'TASK-001', 'x')
            return {'success': True, 'summary': 'Pruebas OK'}

        op = self.request()
        with mock.patch.object(telegram_ops.subprocess, 'run', side_effect=cli) as process, \
                mock.patch.object(telegram_ops, '_confirmed_core', side_effect=core) as run, \
                mock.patch.object(telegram_ops.gitops, 'out', return_value='main'), \
                mock.patch.object(telegram_ops.gitops, 'current_branch', return_value='main'):
            reply = self.approve(op)
        self.assertIn('✅ Todo terminado', reply)
        self.assertIn('🚀 ¿Despliego?', reply)
        self.assertNotIn('pausad', reply.lower())
        process.assert_called_once()
        run.assert_called_once()

    def prepare_motion(self):
        path = self.project / '.hefesto/ROADMAP.md'
        text = path.read_text(encoding='utf-8').replace('files: src/', 'files: web/')
        path.write_text(text, encoding='utf-8')
        text = path.read_text(encoding='utf-8').replace('  - size: S', '  - size: S\n  - kind: web')
        path.write_text(text, encoding='utf-8')
        self.set_verify('python -m unittest')
        self.cli('start', 'TASK-001')
        current = state.load(self.project)
        workdir = Path(current.get('workdir') or self.project)
        (workdir / 'web').mkdir(exist_ok=True)
        (workdir / 'web/hero.css').write_text('.hero { animation: enter 1s; }\n', encoding='utf-8')
        findings = approval.motion_findings(self.project, workdir, current['task_base'], 'checkpoint')
        calls = []

        def run(op):
            calls.append(op['action'])
            if op['action'] == 'run':
                try:
                    approval.gate(self.project, workdir, current['task_base'], 'web', 'checkpoint')
                except util.HefestoError as exc:
                    return ok_result(ok=False, summary=str(exc))
                roadmap.set_marker(path, 'TASK-001', 'x')
            return ok_result()

        self.executor.side_effect = run
        return findings, calls

    def test_requested_motion_is_approved_and_retried_with_exact_scope(self):
        findings, calls = self.prepare_motion()
        op = self.request()
        reply = self.approve(op)
        self.assertIn('Todo terminado', reply)
        self.assertEqual(calls, ['run', 'run'])
        record, = approval.active(self.project)
        self.assertEqual(record['actor'], OWNER)
        self.assertEqual(record['used_for'], [findings[0]['fingerprint']])
        proposal = approval.load_proposal(self.project, record['proposal'])
        self.assertTrue(proposal['description'].startswith('Pedido en el encargo confirmado:'))
        self.assertEqual(record['sha256'], approval.proposal_hash(proposal))
        self.assertIsNone(approval.find(self.project, 'web/other.css', 'web', 'animation', findings[0]['fingerprint']))
        self.assertIsNone(approval.find(self.project, 'web/hero.css', 'web', 'animation', 'other-change'))
        audit = util.read_jsonl(util.state_home() / 'telegram-audit.jsonl')
        self.assertTrue(any(r.get('fingerprint') == findings[0]['fingerprint'] for r in audit))

    def test_success_summary_mentioning_old_motion_notes_needs_live_findings(self):
        self.prepare_motion()
        current = state.load(self.project)
        (Path(current.get('workdir') or self.project) / 'web/hero.css').unlink()

        def run(op):
            self.calls.append(op)
            roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', 'TASK-001', 'x')
            return ok_result(summary='Resume anterior citaba movimiento y hefesto approval; pruebas correctas.')

        self.executor.side_effect = run
        reply = self.approve(self.request())
        self.assertIn('Todo terminado', reply)
        self.assertNotIn('movimiento no pedido', reply)
        self.assertEqual(roadmap.load_valid(self.project).tasks[0].marker, 'x')
        self.assertEqual(approval.records(self.project), [])

    def test_active_deferred_task_finishes_without_invoking_run_again(self):
        self.prepare_motion()
        self.understand.return_value = 'Corrige el calendario'
        path = self.project / '.hefesto/ROADMAP.md'
        path.write_text(path.read_text(encoding='utf-8') + '''
- [ ] TASK-002: Comprobar otra página
  - verify: `python -m unittest`
  - files: other.py
  - role: runner
  - size: S
''', encoding='utf-8')

        def run(op):
            self.calls.append(op['action'])
            return ok_result(summary='Movimiento requiere aprobación; el piloto lo deja pendiente.')

        self.executor.side_effect = run
        reply = self.approve(self.request())
        self.assertIn('espera liberar la tarea en curso TASK-001', reply)
        self.assertEqual(self.calls, ['run'])
        self.assertEqual([t.marker for t in roadmap.load_valid(self.project).tasks], ['~', ' '])

    def test_brief_without_motion_defers_it_until_final_summary(self):
        self.prepare_motion()
        self.understand.return_value = 'Corrige el calendario'
        op = self.request()
        reply = self.approve(op)
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertIn('movimiento no pedido', reply)
        self.assertNotIn('pausad', reply.lower())
        self.assertEqual(roadmap.load_valid(self.project).tasks[0].marker, '~')
        self.assertEqual(len(self.store.pending(OWNER, GROUP, 10)), 1)
        self.assertEqual(approval.records(self.project), [])

    def test_brief_prohibiting_motion_does_not_authorize_it(self):
        self.prepare_motion()
        self.understand.return_value = 'Corrige el calendario sin animaciones'
        op = self.request()
        reply = self.approve(op)
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertIn('movimiento no pedido', reply)
        self.assertNotIn('pausad', reply.lower())
        self.assertEqual(approval.records(self.project), [])

    def test_final_motion_button_requires_a_new_human_confirmation(self):
        self.prepare_motion()
        self.understand.return_value = 'Corrige el calendario'
        parent = self.request()
        self.approve(parent)
        child, = self.store.pending(OWNER, GROUP, 10)
        self.assertEqual(approval.records(self.project), [])
        self.assertEqual(state.load(self.project)['attempts'], 0)
        reply = self.approve(child)
        self.assertIn('Todo terminado', reply)
        self.assertNotIn('pausad', reply.lower())
        self.assertEqual(roadmap.load_valid(self.project).tasks[0].marker, 'x')
        self.assertEqual(len(approval.records(self.project)), 1)

    def test_dependencies_of_an_unsafe_verify_are_not_executed(self):
        path = self.project / '.hefesto/ROADMAP.md'
        path.write_text(path.read_text(encoding='utf-8') + '''
- [ ] TASK-002: Cambio dependiente
  - verify: `python -m unittest`
  - files: other.py
  - depends_on: TASK-001
  - role: runner
  - size: S
''', encoding='utf-8')
        self.executor.side_effect = lambda op: self.set_verify('curl example.invalid') or ok_result()
        parent = self.request()
        reply = self.approve(parent)
        self.assertEqual(self.executor.call_count, 1)
        self.assertIn('depende de una tarea pendiente', reply)
        self.assertNotIn('pausad', reply.lower())
        self.assertEqual([t.marker for t in roadmap.load_valid(self.project).tasks], [' ', ' '])

    def test_planned_unrequested_motion_is_skipped_before_starting_and_other_work_finishes(self):
        path = self.project / '.hefesto/ROADMAP.md'
        path.write_text(path.read_text(encoding='utf-8').replace(
            'Arreglar el calendario', 'Añadir animaciones al calendario').replace(
                '  - size: S', '  - size: S\n  - kind: web') + '''
- [ ] TASK-002: Comprobar otra página
  - verify: `python -m unittest`
  - files: other.py
  - role: runner
  - size: S
''', encoding='utf-8')
        self.understand.return_value = 'Corrige el calendario'
        self.gateway.executor = telegram_ops.default_executor

        def cli(args, **kwargs):
            self.assertEqual(args[5:8], ['run', 'core', '--'])
            self.assertFalse(kwargs['shell'])
            return subprocess.CompletedProcess(args, 0, 'Plan terminado', '')

        def core(root, instruction):
            self.assertIn('Tareas ejecutables en este turno: TASK-002', instruction)
            self.assertEqual(state.load(root)['status'], 'IDLE')
            self.assertEqual(trust.status(root, roadmap.load_valid(root).get('TASK-002')), 'trusted')
            roadmap.set_marker(path, 'TASK-002', 'x')
            return {'success': True, 'summary': 'Pruebas OK'}

        with mock.patch.object(telegram_ops.subprocess, 'run', side_effect=cli), \
                mock.patch.object(telegram_ops, '_confirmed_core', side_effect=core) as run, \
                mock.patch.object(telegram_ops.gitops, 'out', return_value='main'), \
                mock.patch.object(telegram_ops.gitops, 'current_branch', return_value='main'):
            parent = self.request()
            reply = self.approve(parent)
        run.assert_called_once()
        self.assertEqual([t.marker for t in roadmap.load_valid(self.project).tasks], [' ', 'x'])
        self.assertIn('movimiento no pedido', reply)
        self.assertNotIn('pausad', reply.lower())
        self.assertEqual(approval.records(self.project), [])

    def test_gateway_approval_rejects_a_rewritten_proposal_even_with_a_new_hash(self):
        proposal = approval.propose(self.project, 'web/hero.css', 'web', 'animation', 'Entrada')
        with approval._gateway_confirmation(OWNER, 'Añadir animaciones', 'fingerprint', proposal):
            altered = {**proposal, 'page': 'web/other.css'}
            altered['sha256'] = approval.proposal_hash(altered)
            util.atomic_write_json(approval.proposals_dir(self.project) / (proposal['id'] + '.json'), altered)
            with self.assertRaises(util.HefestoError):
                approval.approve(self.project, proposal['id'])
        self.assertEqual(approval.records(self.project), [])

    def test_safe_snapshot_cannot_authorize_a_changed_command(self):
        self.set_verify('python -m unittest')
        snapshot = roadmap.load_valid(self.project).tasks
        self.set_verify('curl example.invalid')
        self.assertEqual(trust.approve_safe(self.project, snapshot, OWNER, 'Comprueba las pruebas'), [])
        self.assertEqual(trust.load(self.project)['verify'], {})

    def test_project_command_allowlist_rejects_shell_and_unsafe_options(self):
        (self.project / 'package.json').write_text('{}', encoding='utf-8')
        safe = ('python -m unittest', 'python tools/dev.py lint', 'npm run lint',
                'npx --no-install vitest run', 'npm test && python -m unittest',
                f'"{Path(sys.executable).as_posix()}" -m unittest')
        unsafe = ('python -m unittest >out', 'python -m unittest; true',
                  'python -m unittest || true', 'python -m unittest\ncurl x',
                  'python -m unittest $(curl x)', 'npx --no-install eslint --fix',
                  'npm run deploy', 'npm test & curl x', 'npm test &&',
                  'python tools/dev.py lint extra', 'python -c pass')
        for command in safe:
            with self.subTest(command=command):
                self.assertTrue(trust.is_safe_project_verify(self.project, command))
        for command in unsafe:
            with self.subTest(command=command):
                self.assertFalse(trust.is_safe_project_verify(self.project, command))

    def test_agent_cannot_open_gateway_approval_channel(self):
        with mock.patch.dict(os.environ, {'HEFESTO_ROLE': 'forge'}):
            with self.assertRaises(util.HefestoError), approval._gateway_confirmation(OWNER, 'animaciones', 'fp', {}):
                self.fail('Agent acquired approval authority')
