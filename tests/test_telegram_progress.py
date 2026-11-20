"""Progreso incremental, transporte sin red y reloj controlado para TASK-4305."""

from __future__ import annotations

import json
import threading
from unittest import mock

from hefesto import telegram, telegram_progress as progress
from tests.helpers import HefestoTestCase, git
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_telegram import OWNER
from tests.test_workspaces import GROUP, topic

SECRET = 'ghp_' + 'S' * 36


class TrackerTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_project()
        self.home = self.project / '.hefesto'
        self.log = self.home / 'logs/delegations.jsonl'
        self.log.parent.mkdir(exist_ok=True)
        self.now = [0.0]
        self.tracker = progress.Tracker(self.project, 0, lambda: self.now[0])

    def event(self, **kw) -> None:
        with self.log.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'role': 'core', 'model_id': 'claude:opus', **kw}) + '\n')

    def test_delegation_start_end_and_error_class(self) -> None:
        self.event(event='start')
        self.event(event='end', success=True)
        self.event(event='end', role='reviewer', success=False, error_class='approval')
        lines = self.tracker.poll()
        self.assertIn('⏳ Core (claude:opus) trabajando…', lines)
        self.assertIn('✓ Core (claude:opus) terminó', lines)
        self.assertIn('✗ Revisor (claude:opus) falló (approval)', lines)
        self.assertEqual(self.tracker.poll(), [])

    def test_ignores_history_and_waits_for_complete_record(self) -> None:
        self.event(event='start')
        tracker = progress.Tracker(self.project, 0)
        with self.log.open('ab') as stream:
            stream.write(b'{"event":"end","success":true')
        self.assertEqual(tracker.poll(), [])
        with self.log.open('ab') as stream:
            stream.write(b'}\nnot json\n[]\n')
        self.assertEqual(len(tracker.poll()), 1)
        self.assertEqual(tracker.poll(), [])

    def test_truncated_log_and_redaction(self) -> None:
        self.event(event='start', model_id=SECRET)
        self.assertNotIn(SECRET, '\n'.join(self.tracker.poll()))
        self.log.write_text('{}\n', encoding='utf-8')
        self.assertEqual(self.tracker.poll(), [])
        self.event(event='end', success=False, error_class='quota')
        self.assertIn('quota', '\n'.join(self.tracker.poll()))

    def test_marker_transitions(self) -> None:
        path = self.home / 'ROADMAP.md'
        for marker, label in (('~', 'en curso'), ('x', 'hecha'), ('!', 'bloqueada')):
            path.write_text(f'- [{marker}] TASK-003: ejemplo\n', encoding='utf-8')
            self.assertIn(f'TASK-003 {label}', '\n'.join(self.tracker.poll()))
            self.assertEqual(self.tracker.poll(), [])

    def test_adoption_after_tracker_creation(self) -> None:
        folder = self.tmp / 'new'
        folder.mkdir()
        tracker = progress.Tracker(folder, 0)
        (folder / '.hefesto').mkdir()
        self.assertIn('✓ Hefesto preparado (adopt)', tracker.poll())
        self.assertEqual(tracker.poll(), [])

    def test_new_branch_and_commits(self) -> None:
        git(self.project, 'checkout', '-b', 'hefesto/progress-test')
        git(self.project, 'commit', '--allow-empty', '-m', 'hefesto(TASK-003): ejemplo')
        lines = '\n'.join(self.tracker.poll())
        self.assertIn('Rama creada o activada: hefesto/progress-test', lines)
        self.assertRegex(lines, r'✓ Commit [a-f0-9]+ hefesto\(TASK-003\): ejemplo')
        self.assertEqual(self.tracker.poll(), [])

    def test_follows_workdir_from_state(self) -> None:
        folder = self.tmp / 'worktree'
        git(self.project, 'worktree', 'add', '-b', 'hefesto/progress-worktree', str(folder))
        # Simulated project state, not the repository's orchestration state.
        (self.home / 'state.json').write_text(json.dumps({'workdir': str(folder)}), encoding='utf-8')
        git(folder, 'commit', '--allow-empty', '-m', 'desde worktree')
        self.assertIn('desde worktree', '\n'.join(self.tracker.poll()))

    def test_verify_results_and_clock(self) -> None:
        folder = self.home / 'logs/verify'
        folder.mkdir()
        (folder / 'TASK-003-a.log').write_text('$ true\n[exit 0, 1.2s]\nOK', encoding='utf-8')
        (folder / 'TASK-004-a.log').write_text('$ false\n[exit 1, 1.2s]\nFAIL', encoding='utf-8')
        lines = '\n'.join(self.tracker.poll())
        self.assertIn('✓ Verify TASK-003-a: exit 0', lines)
        self.assertIn('✗ Verify TASK-004-a: exit 1', lines)
        self.now[0] = 125
        self.assertEqual(self.tracker.elapsed, 125)
        self.assertEqual(self.tracker.poll(), [])

    def test_render_retains_tail_and_redacts_before_truncation(self) -> None:
        text = progress.render(['viejo'] + ['x' * 100] * 60 + [SECRET, 'último'], 125, 'demo', 'plan')
        self.assertLessEqual(len(text), 3500)
        self.assertTrue(text.startswith('⏳ demo · plan (2 min)'))
        self.assertTrue(text.endswith('último'))
        self.assertNotIn('viejo', text)
        self.assertNotIn(SECRET, text)
        self.assertIn('[REDACTED]', text)


class MessageTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = [0.0]
        self.calls = []
        self.op = {'scope': {}, 'action': 'assist', 'project': None, 'chat': GROUP, 'thread': 10}

    def transport(self, method, params):
        self.calls.append((self.now[0], method, params))
        return {'ok': True, 'result': {'message_id': 123}}

    def test_edits_same_message_at_most_every_five_seconds(self) -> None:
        message = progress.Message(self.op, self.transport, lambda: self.now[0])
        for value in (0, 1, 4.9, 5, 9, 10):
            self.now[0] = value
            message.update()
        self.assertEqual([c[0] for c in self.calls], [0, 5, 10])
        self.assertEqual([c[1] for c in self.calls], ['sendMessage', 'editMessageText', 'editMessageText'])
        self.assertTrue(all(c[2]['message_id'] == 123 for c in self.calls[1:]))
        message.update(ok_result(summary='Preguntas del Core: ' + SECRET))
        self.assertIn('✓ assist terminado', self.calls[-1][2]['text'])
        self.assertNotIn(SECRET, self.calls[-1][2]['text'])

    def test_missing_id_falls_back_at_twenty_seconds(self) -> None:
        def transport(method, params):
            self.calls.append((self.now[0], method, params))
            return {'ok': True}

        message = progress.Message(self.op, transport, lambda: self.now[0])
        for value in (0, 5, 19, 20, 21, 40):
            self.now[0] = value
            message.update()
        message.update(ok_result())
        self.assertEqual([c[0] for c in self.calls], [0, 20, 40])
        self.assertTrue(all(c[1] == 'sendMessage' for c in self.calls))

    def test_transport_failure_is_observational(self) -> None:
        message = progress.Message(self.op, mock.Mock(side_effect=OSError('offline')), lambda: 0)
        message.update()
        message.update(ok_result(ok=False))


class WorkerTests(OpsCase):
    def test_worker_progress_and_final_include_agent_summary(self) -> None:
        now = [0.0]
        calls = []
        polled = threading.Event()

        def transport(method, params):
            calls.append((method, dict(params)))
            return {'ok': True, 'result': {'message_id': 900}}

        def wait(stop, seconds):
            if not polled.is_set():
                now[0] += seconds
                polled.set()
                return False
            return stop.wait(10)

        def execute(op):
            self.assertTrue(polled.wait(2))
            return ok_result(summary='¿Qué alcance quieres? ' + 'contexto ' * 200 + SECRET)

        gateway = telegram.Gateway(telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100),
                                  transport, ops=self.store, executor=execute, background=True,
                                  clock=lambda: now[0], progress_wait=wait,
                                  audit_path=self.tmp / 'audit.jsonl')
        self.addCleanup(gateway.close)
        from hefesto import workspaces
        workspaces.bind(GROUP, 10, 'demo')
        op = self.create()
        gateway.handle(topic('/approve ' + op['id'], 10))
        gateway.close()
        edits = [p for m, p in calls if m == 'editMessageText']
        self.assertTrue(edits)
        self.assertTrue(all(p['message_id'] == 900 for p in edits))
        self.assertIn('✓ plan terminado', edits[-1]['text'])
        finals = [p['text'] for m, p in calls if m == 'sendMessage' and 'completada' in p['text']]
        self.assertEqual(len(finals), 1)
        self.assertIn('¿Qué alcance quieres?', finals[0])
        self.assertNotIn(SECRET, str(calls))
