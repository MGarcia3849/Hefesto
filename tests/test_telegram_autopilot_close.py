"""El piloto reanuda el ciclo y cierra tareas mediante una revisión registrada."""

from __future__ import annotations

import json
import subprocess
from unittest import mock

from hefesto import roadmap, state, telegram, telegram_ops, trust, util
from tests.test_telegram import OWNER
from tests.test_telegram_ops import OpsCase
from tests.test_workspaces import GROUP


class AutopilotCloseTests(OpsCase):
    def setUp(self) -> None:
        super().setUp()
        self.calls: list[list[str]] = []
        self.review_output = {'success': True, 'run_id': 'review-1', 'summary': 'VEREDICTO: pass'}
        self.review_code = 0
        self.record_code = 0
        self.done_code = 0
        self.loop_summary = '2 iteraciones sin completar tareas: sin revisión pass'
        current = state.load(self.project)
        current.update(status='IN_PROGRESS', current_task_id='TASK-001')
        state.save(self.project, current)
        util.append_jsonl(self.project / '.hefesto/logs/delegations.jsonl', {
            'event': 'end', 'task_id': 'TASK-001', 'role': 'forge',
            'model_id': 'codex:default', 'provider': 'codex', 'success': True})
        trust.approve_tasks(self.project, {entry['task']: entry['sha256']
                            for entry in telegram_ops.scope('trust', self.ws_project)['verifies']},
                            channel='telegram')

    def cli(self, args, **kwargs):
        self.assertFalse(kwargs['shell'])
        command = args[args.index('-C') + 2:]
        self.calls.append(command)
        code, output = 0, ''
        if command[0] == 'loop':
            output = self.loop_summary
        elif command[:2] == ['run', 'reviewer']:
            code, output = self.review_code, json.dumps(self.review_output)
        elif command[0] == 'review':
            code = self.record_code
            output = 'Revisor del mismo proveedor' if code else 'Revisión registrada'
        elif command[0] == 'done':
            code = self.done_code
            if code:
                output = 'verify falló'
            else:
                roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', 'TASK-001', 'x')
                current = state.load(self.project)
                current.update(status='IDLE', current_task_id=None)
                state.save(self.project, current)
                output = 'TASK-001 completada: verify OK'
        elif command[:2] == ['run', 'core']:
            output = 'Preguntas abiertas: ¿qué título quieres?'
        else:
            self.fail(f'Comando inesperado: {command}')
        return subprocess.CompletedProcess(args, code, output, '')

    def execute_auto(self, step=None):
        op = self.create('auto', instruction='Continúa con el trabajo aprobado')
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        if step:
            self.store.enqueue(approved)
            self.store.recover()
            parent = self.store.get(op['id'])
            child = self.store.get(parent['waiting_for'])
            approved = self.store.approve(child['id'], OWNER, GROUP, 10)
        with mock.patch.object(telegram_ops.subprocess, 'run', side_effect=self.cli), \
                mock.patch.object(telegram_ops.gitops, 'out', return_value='main'), \
                mock.patch.object(telegram_ops.gitops, 'current_branch', return_value='main'):
            return self.store.execute(approved, telegram_ops.default_executor)

    def test_in_progress_closes_without_core_and_uses_actual_author(self) -> None:
        util.append_jsonl(self.project / '.hefesto/logs/delegations.jsonl', {
            'event': 'end', 'task_id': 'TASK-other', 'role': 'runner',
            'model_id': 'gemini:default', 'success': True})
        result = self.execute_auto()
        self.assertEqual(result['status'], 'done')
        self.assertEqual([c[0] for c in self.calls], ['loop', 'run', 'review', 'done'])
        self.assertEqual(self.calls[1][1], 'reviewer')
        self.assertIn('solo lectura', self.calls[1][2])
        self.assertIn('TASK-001', self.calls[1][2])
        self.assertIn('Accept:', self.calls[1][2])
        self.assertEqual(self.calls[2], ['review', 'TASK-001', '--verdict', 'pass', '--run-id',
                                      'review-1', '--author', 'codex:default', '--notes', 'Revisión del piloto'])

    def test_recovered_plan_step_uses_loop(self) -> None:
        result = self.execute_auto(step='plan')
        self.assertEqual(result['status'], 'done')
        self.assertEqual(self.calls[0][0], 'loop')

    def test_missing_independent_reviewer_pauses_setup_with_resume_button(self) -> None:
        self.review_code = 2
        self.review_output = {'success': False, 'summary': 'Revisor no autorizado en este proyecto'}
        result = self.execute_auto()
        self.assertEqual(result['status'], 'paused')
        child = self.store.get(result['waiting_for'])
        self.assertEqual(child['error_class'], 'setup')
        self.assertIn('Para revisar demo necesito un revisor de otro proveedor', child['instruction'])
        self.assertIn('hefesto providers add gemini (o codex)', child['instruction'])
        self.assertIn(str(self.project), child['instruction'])
        self.assertEqual([c[0] for c in self.calls], ['loop', 'run'])
        self.assertEqual(telegram.Gateway._buttons(child)[0]['text'], 'Ya lo he hecho, sigue')

    def test_review_registration_independence_gate_never_calls_done(self) -> None:
        self.record_code = 2
        result = self.execute_auto()
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(result['last_result']['error_class'], 'setup')
        self.assertNotIn('done', [c[0] for c in self.calls])

    def test_unauthorized_reviewer_in_cli_hops_is_setup(self) -> None:
        self.review_code = 3
        self.review_output = {'success': False, 'summary': 'ningún proveedor disponible',
                              'hops': [{'outcome': 'no autorizado en este proyecto'}]}
        result = self.execute_auto()
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(result['last_result']['error_class'], 'setup')
        self.assertIn('hefesto providers add', result['last_result']['summary'])

    def test_setup_continuation_retries_cycle_and_closes(self) -> None:
        self.review_code = 2
        self.review_output = {'success': False, 'summary': 'No hay revisor independiente autorizado'}
        paused = self.execute_auto()
        self.review_code = 0
        self.review_output = {'success': True, 'run_id': 'review-2', 'summary': '**VEREDICTO: pass**'}
        child = self.store.approve(paused['waiting_for'], OWNER, GROUP, 10)
        with mock.patch.object(telegram_ops.subprocess, 'run', side_effect=self.cli), \
                mock.patch.object(telegram_ops.gitops, 'out', return_value='main'), \
                mock.patch.object(telegram_ops.gitops, 'current_branch', return_value='main'):
            completed = self.store.execute(child, telegram_ops.default_executor)
        self.assertEqual(completed['status'], 'done')
        self.assertEqual([c[0] for c in self.calls], ['loop', 'run', 'loop', 'run', 'review', 'done'])

    def test_loop_closing_current_task_continues_with_next_task(self) -> None:
        path = self.project / '.hefesto/ROADMAP.md'
        text = path.read_text(encoding='utf-8')
        task_text = text[text.index('- ['):].replace('TASK-001', 'TASK-002')
        path.write_text(text + '\n' + task_text, encoding='utf-8')
        trust.approve_tasks(self.project, {entry['task']: entry['sha256']
                            for entry in telegram_ops.scope('trust', self.ws_project)['verifies']},
                            channel='telegram')
        original = self.cli

        def cli(args, **kwargs):
            if 'loop' in args and roadmap.load_valid(self.project).get('TASK-001').marker == 'x':
                self.calls.append(args[args.index('-C') + 2:])
                roadmap.set_marker(path, 'TASK-002', 'x')
                return subprocess.CompletedProcess(args, 0, 'TASK-002 completada', '')
            return original(args, **kwargs)

        with mock.patch.object(self, 'cli', side_effect=cli):
            completed = self.execute_auto()
        self.assertEqual(completed['status'], 'done')
        self.assertEqual([c[0] for c in self.calls], ['loop', 'run', 'review', 'done', 'loop'])

    def test_negative_or_ambiguous_review_never_closes(self) -> None:
        for summary in ('VEREDICTO: fail', 'Sin veredicto', 'VEREDICTO: pass\nVEREDICTO: fail'):
            with self.subTest(summary=summary):
                self.review_output['summary'] = summary
                result = self.execute_auto()
                self.assertEqual(result['status'], 'paused')
                self.assertNotIn('done', [c[0] for c in self.calls])
                self.assertFalse(any(c[:2] == ['run', 'core'] for c in self.calls))

    def test_done_verify_failure_pauses_without_claiming_completion(self) -> None:
        self.done_code = 1
        result = self.execute_auto()
        self.assertEqual(result['status'], 'paused')
        self.assertIn('verify falló', result['last_result']['summary'])
        self.assertNotEqual(roadmap.load_valid(self.project).get('TASK-001').marker, 'x')

    def test_new_request_without_tasks_uses_core_to_plan(self) -> None:
        current = state.load(self.project)
        current.update(status='IDLE', current_task_id=None)
        state.save(self.project, current)
        (self.project / '.hefesto/ROADMAP.md').write_text('# ROADMAP\n', encoding='utf-8')
        result = self.execute_auto()
        self.assertEqual(result['status'], 'paused')
        self.assertEqual(self.calls[0][:2], ['run', 'core'])

    def test_implementation_progress_keeps_loop_without_reviewer(self) -> None:
        self.loop_summary = 'Implementación pendiente'
        result = self.execute_auto()
        self.assertEqual(result['status'], 'paused')
        self.assertEqual([c[0] for c in self.calls], ['loop'])
