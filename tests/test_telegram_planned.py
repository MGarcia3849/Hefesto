"""Plans are visible, replaceable and bound to a single scoped approval."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock

from hefesto import adapters, roadmap, router, skill_select, telegram, telegram_ops, workspaces
from hefesto.util import HefestoError
from tests.test_telegram import FakeTransport, OWNER, STRANGER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic


ADDITIONS = """## Fase 2 — Cambios solicitados
- [ ] TASK-002: Diseñar el calendario
  - accept: La persona verá el calendario con botones azules para avanzar de mes.
  - verify: `python -m unittest tests.test_calendar`
  - files: src/calendar.py
  - role: visual
  - size: S
- [ ] TASK-003: Implementar el calendario
  - accept: El botón anterior también permitirá volver al mes previo.
  - verify: `python -m unittest tests.test_calendar`
  - files: src/calendar.py
  - role: runner
  - depends_on: TASK-002
  - size: S
"""


class PlannedTests(OpsCase):
    def setUp(self):
        super().setUp()
        (self.project / 'pyproject.toml').write_text('[project]\nname = "demo"\n', encoding='utf-8')
        workspaces.bind(GROUP, 10, 'demo')
        self.transport = FakeTransport()
        self.executor = mock.Mock(side_effect=self.execute)
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER, OWNER + 1}), frozenset({GROUP}), 200),
            self.transport, ops=self.store, executor=self.executor, audit_path=self.tmp / 'audit.jsonl')
        self.addCleanup(self.gateway.close)
        self.adapter = mock.Mock()
        self.adapter.run.return_value = SimpleNamespace(success=True, summary=json.dumps({'additions': ADDITIONS}))
        self.adapter_patch = mock.patch.object(adapters, 'get', return_value=self.adapter)
        self.adapter_patch.start()
        self.addCleanup(mock.patch.stopall)
        self.route = mock.patch.object(router, 'plan_route', side_effect=self.routing).start()
        self.skills = mock.patch.object(skill_select, 'select', return_value=[
            SimpleNamespace(name='calendar-skill')]).start()
        self.understand = mock.patch.object(self.gateway, '_understand', return_value='• Encargo pequeño').start()
        self.original = (self.project / '.hefesto/ROADMAP.md').read_text(encoding='utf-8')

    @staticmethod
    def routing(cfg, role, authors, **kwargs):
        entry = 'claude:sonnet' if role == 'visual' else 'codex:gpt-6-luna'
        return [router.Hop(entry, entry, 'elegido')]

    def execute(self, op):
        self.assertEqual(op['action'], 'run')
        self.assertIn('No hagas preguntas', op['instruction'])
        self.assertNotIn('TASK-001', op['eligible_tasks'])
        task_id = op['eligible_tasks'][0]
        roadmap.set_marker(self.project / '.hefesto/ROADMAP.md', task_id, 'x')
        return ok_result()

    def say(self, text):
        return '\n'.join(self.gateway.handle(topic(text, 10)))

    def request(self):
        self.say('Corrige el calendario')
        return self.store.pending(OWNER, GROUP, 10)[0]

    def button(self, op, choice='ok', actor=OWNER, thread=10, chat=GROUP):
        message = topic('', thread)['message']
        message['chat']['id'] = chat
        return '\n'.join(self.gateway.handle({'callback_query': {
            'id': 'plan-button', 'from': {'id': actor}, 'message': message,
            'data': choice + ':' + op['id']}}))

    def test_plan_lists_tasks_effective_models_skills_checks_and_buttons(self):
        op = self.request()
        messages = [p for method, p in self.transport.calls if method == 'sendMessage'
                    and p['text'].startswith('📋 Estos son los cambios planificados')]
        self.assertEqual(len(messages), 1)
        text = messages[0]['text']
        for expected in ('1. Diseñar el calendario', '2. Implementar el calendario',
                         'diseñador gráfico (Claude Sonnet)', 'desarrollador (Codex Luna)',
                         'skills: calendar-skill', 'Comprobación:', 'tests.test_calendar'):
            self.assertIn(expected, text)
        self.assertIn('📌 Fase 2', text)
        self.assertIn('↳ Qué hará:', text)
        self.assertIn('castellano sencillo y natural', self.adapter.run.call_args.args[0].prompt)
        tasks_reply = self.say('/tasks')
        self.assertIn('TASK-002', tasks_reply)
        self.assertIn('botones azules', tasks_reply)
        self.assertEqual([row[0]['text'] for row in messages[0]['reply_markup']['inline_keyboard']],
                         ['✅ Adelante', '✏️ Corregir'])
        self.assertEqual(len(op['scope']['planned_changes']['tasks']), 2)
        self.assertTrue(self.adapter.run.call_args.args[0].read_only)
        self.executor.assert_not_called()
        self.understand.assert_not_called()

    def test_correction_replaces_previous_tasks_three_times(self):
        op = self.request()
        for number in range(3):
            self.assertIn('Escribe la corrección', self.button(op, 'fix'))
            additions = ADDITIONS.replace('calendario', f'calendario revisión {number}')
            self.adapter.run.return_value.summary = json.dumps({'additions': additions})
            self.say(f'Solo cambia la vista mensual {number}')
            old = op
            op = self.store.pending(OWNER, GROUP, 10)[0]
            self.assertEqual(self.store.get(old['id'])['status'], 'rejected')
            self.assertEqual(op['brief_revision'], number + 1)
            self.assertEqual(len(roadmap.load_valid(self.project).tasks), 3)
            self.assertIn('Solo cambia la vista mensual', self.adapter.run.call_args.args[0].prompt)
        self.assertIn('tres veces', self.button(op, 'fix'))
        self.assertEqual(self.adapter.run.call_count, 4)
        self.executor.assert_not_called()

    def test_accept_executes_all_new_tasks_without_planning_or_extra_questions(self):
        op = self.request()
        self.transport.calls.clear()
        reply = self.button(op)
        self.assertIn('✅ Todo terminado', reply)
        self.assertEqual(self.store.get(op['id'])['status'], 'done')
        self.assertEqual(self.executor.call_count, 2)
        self.assertEqual(self.adapter.run.call_count, 1)
        self.assertEqual(roadmap.load_valid(self.project).get('TASK-001').marker, ' ')
        prompts = [p for method, p in self.transport.calls if method == 'sendMessage' and p.get('reply_markup')]
        self.assertEqual(len(prompts), 1)
        self.assertEqual(prompts[0]['reply_markup']['inline_keyboard'][0][0]['text'], '🚀 Desplegar')

    def test_natural_approval_accepts_plan(self):
        op = self.request()
        self.assertIn('✅ Todo terminado', self.say('1'))
        self.assertEqual(self.store.get(op['id'])['status'], 'done')

    def test_no_new_tasks_falls_back_to_understanding(self):
        self.adapter.run.return_value.summary = '{"additions": ""}'
        reply = self.say('Corrige el calendario')
        self.assertIn('📝 Esto es lo que he entendido', reply)
        self.understand.assert_called_once()
        self.executor.assert_not_called()
        self.assertEqual((self.project / '.hefesto/ROADMAP.md').read_text(encoding='utf-8'), self.original)

    def test_reject_removes_unapproved_tasks(self):
        op = self.request()
        self.button(op, 'no')
        self.assertEqual(self.store.get(op['id'])['status'], 'rejected')
        self.assertEqual((self.project / '.hefesto/ROADMAP.md').read_text(encoding='utf-8'), self.original)
        self.executor.assert_not_called()

    def test_new_request_replaces_pending_plan(self):
        old = self.request()
        replacement = self.request()
        self.assertNotEqual(old['id'], replacement['id'])
        self.assertEqual(self.store.get(old['id'])['status'], 'rejected')
        self.assertEqual(len(roadmap.load_valid(self.project).tasks), 3)

    def test_correction_preserves_intervening_roadmap_changes(self):
        op = self.request()
        self.button(op, 'fix')
        path = self.project / '.hefesto/ROADMAP.md'
        current = path.read_text(encoding='utf-8') + '\nComentario posterior\n'
        path.write_text(current, encoding='utf-8')
        self.assertIn('ROADMAP ha cambiado', self.say('Solo cambia el título'))
        self.assertEqual(path.read_text(encoding='utf-8'), current)
        self.assertEqual(self.adapter.run.call_count, 1)

    def test_no_roadmap_falls_back_without_core(self):
        (self.project / '.hefesto/ROADMAP.md').unlink()
        self.assertIn('📝 Esto es lo que he entendido', self.say('Corrige el calendario'))
        self.adapter.run.assert_not_called()

    def test_foreign_actor_chat_and_topic_cannot_change_or_accept(self):
        op = self.request()
        for actor, thread, chat in ((STRANGER, 10, GROUP), (OWNER + 1, 10, GROUP),
                                    (OWNER, 11, GROUP), (OWNER, 10, GROUP - 1)):
            self.button(op, 'fix', actor, thread, chat)
            self.button(op, 'ok', actor, thread, chat)
        self.assertFalse(self.gateway._brief_edits)
        self.assertEqual(self.store.get(op['id'])['status'], 'pending')
        self.executor.assert_not_called()

    def test_plan_is_bound_to_digest(self):
        op = self.request()
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        approved['scope']['planned_changes']['tasks'][0]['title'] = 'Otro alcance'
        with self.assertRaises(HefestoError):
            self.store.execute(approved, self.executor)
        self.executor.assert_not_called()

    def test_changed_roadmap_blocks_approval_and_correction(self):
        op = self.request()
        path = self.project / '.hefesto/ROADMAP.md'
        path.write_text(path.read_text(encoding='utf-8').replace('Diseñar', 'Eliminar'), encoding='utf-8')
        self.assertIn('plan ha cambiado', self.button(op))
        self.assertIn('plan ha cambiado', self.button(op, 'fix'))
        self.executor.assert_not_called()

    def test_invalid_plan_does_not_write_or_propose(self):
        self.adapter.run.return_value.summary = json.dumps({'additions': ADDITIONS.replace('TASK-002', 'TASK-001')})
        self.assertIn('plan inválido', self.say('Corrige el calendario'))
        self.assertEqual((self.project / '.hefesto/ROADMAP.md').read_text(encoding='utf-8'), self.original)
        self.assertFalse(self.store.pending(OWNER, GROUP, 10))

    def test_project_write_slot_blocks_planning(self):
        with workspaces.write_slot(workspaces.resolve('demo')):
            self.say('Corrige el calendario')
        self.adapter.run.assert_not_called()
        self.assertFalse(self.store.pending(OWNER, GROUP, 10))

    def test_scoped_project_cannot_plan_files_outside_its_paths(self):
        project = workspaces.restrict(workspaces.resolve('demo'), ('docs/',))
        with self.assertRaisesRegex(HefestoError, 'rutas autorizadas'):
            self.gateway._plan_request(project, 'Corrige el calendario')
        self.assertEqual((self.project / '.hefesto/ROADMAP.md').read_text(encoding='utf-8'), self.original)
