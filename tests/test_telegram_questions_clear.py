"""Regresiones de preguntas y respuestas legibles del piloto en Telegram."""

from types import SimpleNamespace
from unittest import mock

from hefesto import telegram, telegram_intent, telegram_ops, workspaces
from hefesto.util import HefestoError
from tests.test_telegram import FakeTransport, OWNER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic
from tests.helpers import tty


COMPLETED = ('Ejecución completada.\nHe cerrado TASK-001: el verify flutter test --exclude-tags contract '
             'termina con 0 y los 63 tests pasan. No he tocado lib/ (git diff lib/ sale vacío).\n'
             'Qué me encontré: los dos ficheros de test ya llegaban modificados…')
QUESTION = ('Lo que necesito que decidas: ¿el diseño nuevo del resumen final es el bueno?\n'
            '- **Sí** → los tests están desfasados…\n- **No** → es una regresión…')


class ClearQuestionsTests(OpsCase):
    def setUp(self):
        super().setUp()
        workspaces.bind(GROUP, 10, 'demo')
        self.transport = FakeTransport()
        self.executor = mock.Mock(return_value=ok_result(summary=QUESTION))
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), self.transport,
            audit_path=self.tmp / 'questions-audit.jsonl', ops=self.store, executor=self.executor)
        self.addCleanup(self.gateway.close)

    def start(self):
        op = self.create('auto', instruction='Revisa el resumen')
        parent = self.store.execute(self.store.approve(op['id'], OWNER, GROUP, 10), self.executor)
        self.assertEqual(parent['status'], 'paused')
        return self.store.get(parent['waiting_for'])

    def say(self, text):
        return '\n'.join(self.gateway.handle(topic(text, 10)))

    def button(self, child, index):
        return '\n'.join(self.gateway.handle({'callback_query': {
            'id': 'clear-choice', 'from': {'id': OWNER}, 'message': topic('', 10)['message'],
            'data': f"dec:{child['id']}:{index}"}}))

    def test_completion_and_incomplete_requests_never_become_decisions(self):
        for summary in (COMPLETED, 'Necesito que decidas', '¿Seguimos?',
                        'Decide si seguimos.\nSí → continuar\nNo → parar',
                        '¿Seguimos?\nSí → continuar', 'Sí → continuar\nNo → parar',
                        '¿Qué me encontré?\nSí pasaron los tests\nNo he tocado lib/',
                        '¿Seguimos?\nSí → continuar\nSi → seguir'):
            with self.subTest(summary=summary):
                self.assertIsNone(telegram_ops.decision_request(summary))

    def test_conditional_si_bullets_in_a_report_are_not_options(self):
        # Regresión real de un proyecto piloto (2026-11-21): «Si el móvil…» y «Si queda guardado…» son condicionales.
        report = ("Ejecución completada.\nLa TASK-001 está terminada: `flutter test --exclude-tags contract` sale con 0.\n\n"
                  "**Cómo quedan los tests:**\n- **`test/board_end_carousel_test.dart`** (5 tests):\n"
                  "  - Si el móvil pide estadísticas, el tablero se queda en JORNADA.\n"
                  "  - Si queda guardado `game` al terminar, el tablero muestra el resumen.\n"
                  "  - No se desmonta la vista de resumen.\n")
        self.assertIsNone(telegram_ops.decision_request(report))
        self.assertIsNone(telegram_ops.decision_request(report + "\n¿Seguimos con TASK-002?"))

    def test_progress_questions_return_project_status_without_hermes(self):
        project = workspaces.active(GROUP, 10)
        expected = workspaces.project_status(project)
        for question in ('Como vas?', '¿Cómo vas?', 'cómo va', 'cómo lo llevas', 'como lo llevas',
                         'cómo llevas esto', 'como llevas esto'):
            with self.subTest(question=question):
                self.transport.calls.clear()
                self.executor.reset_mock()
                reply = self.say(question)
                self.assertTrue(reply.startswith(expected))
                self.executor.assert_not_called()
                sends = [params for method, params in self.transport.calls if method == 'sendMessage']
                self.assertEqual(len(sends), 1)
                self.assertNotIn('Consultando a Hermes…', sends[0]['text'])
                self.assertEqual(sends[0]['chat_id'], GROUP)
                self.assertEqual(sends[0]['message_thread_id'], 10)

    def test_phase_questions_are_immediate_and_compact_status_keeps_prefix(self):
        project = workspaces.active(GROUP, 10)
        self.add_mi_app()
        path = project.path / '.hefesto' / 'ROADMAP.md'
        path.write_text(path.read_text(encoding='utf-8').replace(
            '  - verify:', '  - accept: La persona verá un botón azul que abre el calendario.\n  - verify:'),
            encoding='utf-8')
        for question in ('qué va a hacer en cada fase', 'qué queda en mi-app', 'fases de mi-app'):
            with self.subTest(question=question):
                self.transport.calls.clear()
                reply = self.say(question)
                self.assertIn('TASK-001', reply)
                self.assertIn('botón azul', reply)
                self.executor.assert_not_called()
                sends = [p for method, p in self.transport.calls if method == 'sendMessage']
                self.assertEqual(len(sends), 1)
        expected = workspaces.project_status(project)
        reply = self.say('cómo vas')
        self.assertTrue(reply.startswith(expected))
        self.assertIn('Fases:', reply)

    def test_phase_queries_respect_locked_project_binding(self):
        self.add_mi_app()
        workspaces.bind(GROUP, 10, 'demo', locked=True)
        self.assertEqual(self.say('fases de mi-app'), 'Este tema es solo de demo; usa el General')
        self.executor.assert_not_called()

    def test_phase_formatter_counts_all_states_and_animation(self):
        project = workspaces.active(GROUP, 10)
        (project.path / '.hefesto' / 'ROADMAP.md').write_text('''# ROADMAP
## Fase 1 — Lista
- [x] TASK-101: Guardar lista
  - accept: La lista queda visible.
  - verify: `python -m unittest`
  - files: src/
  - role: runner
  - size: S
## Fase 2 — Botón
- [~] TASK-102: Añadir botón
  - accept: Aparece un botón azul.
  - verify: `python -m unittest`
  - files: src/
  - role: runner
  - size: S
## Fase 3 — Animación
- [ ] TASK-103: Animar entrada
  - accept: El panel entra suavemente.
  - requires_approval: animation
  - verify: `python -m unittest`
  - files: src/
  - role: runner
  - size: S
## Fase 4 — Bloqueo
- [!] TASK-104: Revisar bloqueo
  - accept: Se muestra el aviso.
  - verify: `python -m unittest`
  - files: src/
  - role: runner
  - size: S
''', encoding='utf-8')
        compact = workspaces.format_phases(project)
        detailed = workspaces.format_phases(project, detailed=True)
        self.assertIn('Fases: 1/4 hechas · 3 por terminar', compact)
        self.assertIn('✅', compact)
        self.assertIn('🔄', compact)
        self.assertIn('⬜', compact)
        self.assertIn('⛔', compact)
        self.assertIn('TASK-104', detailed)
        self.assertIn('🎞️ incluye animación', detailed)

    def test_human_status_aliases_omit_provider_diagnostics(self):
        for question in ('Pero como va?', 'como va esto', 'que tal', 'que tal va'):
            with self.subTest(question=question):
                reply = self.say(question)
                self.assertTrue(reply.startswith(workspaces.project_status(workspaces.active(GROUP, 10))))
                self.assertNotIn('Proveedor', reply)

    def test_owner_can_propose_and_approve_unblock(self):
        from hefesto import state
        import os
        os.environ.pop('HEFESTO_ROLE', None)
        data = state.load(self.project)
        data = state.transition(data, 'IN_PROGRESS')
        data['current_task_id'] = 'TASK-001'
        data['attempts'] = 1
        data = state.transition(data, 'BLOCKED_NEED_ARCHITECT_REVIEW')
        state.save(self.project, data)
        task = self.store.create('unblock', self.ws_project, OWNER, GROUP, 10,
                                 instruction='Revisado con el propietario')
        self.assertIn('Desbloquear TASK-001 en demo', self.store.describe(task))
        approved = self.store.approve(task['id'], OWNER, GROUP, 10)
        result = self.store.execute(approved, telegram_ops.default_executor)
        self.assertEqual(result['status'], 'done', result)
        self.assertEqual(state.load(self.project)['status'], 'IDLE')
        self.assertIn('Desbloqueo de TASK-001', (self.project / '.hefesto' / 'DECISIONS.md').read_text(encoding='utf-8'))

    def block_demo(self):
        from hefesto import state
        data = state.load(self.project)
        if data.get('status') == 'BLOCKED_NEED_ARCHITECT_REVIEW':
            data['status'] = 'IDLE'
        data = state.transition(data, 'IN_PROGRESS')
        data['current_task_id'] = 'TASK-001'
        data['attempts'] = 1
        state.save(self.project, state.transition(data, 'BLOCKED_NEED_ARCHITECT_REVIEW'))

    def test_unblock_commands_and_natural_language_resume_auto(self):
        import os
        from hefesto import state
        os.environ.pop('HEFESTO_ROLE', None)
        self.add_mi_app()
        for phrase, resume in (('/unblock revisado', False), ('desbloquea', False),
                               ('desbloquea mi-app', False), ('desbloquea mi-app y sigue', True)):
            with self.subTest(phrase=phrase):
                self.block_demo()
                workspaces.select(GROUP, 'demo')
                reply = self.say(phrase)
                op = next(o for o in self.store.list() if o['action'] == 'unblock' and o['status'] == 'pending')
                self.assertEqual(bool(op['scope'].get('resume')), resume)
                self.assertIn('desbloquear', reply.lower())
                self._approve_unblock(op)
                self.assertEqual(state.load(self.project)['status'], 'IDLE')
                self.assertIn('Desbloqueo de TASK-001', (self.project / '.hefesto' / 'DECISIONS.md').read_text(encoding='utf-8'))
                if resume:
                    self.assertTrue(any(o['action'] == 'auto' and o['project'] == op['project']
                                        for o in self.store.list()))

    def test_dale_con_blocked_project_proposes_resuming_unblock(self):
        import os
        os.environ.pop('HEFESTO_ROLE', None)
        self.block_demo()
        self.add_mi_app()
        reply = self.say('dale con mi-app')
        op = next(o for o in self.store.list() if o['action'] == 'unblock' and o['status'] == 'pending')
        self.assertTrue(op['scope']['resume'])
        self.assertIn('desbloquear', reply.lower())
        self._approve_unblock(op)
        self.assertTrue(any(o['action'] == 'auto' and o['project'] == 'mi-app' for o in self.store.list()))

    def test_resume_unblock_runs_confirmed_roadmap_task_without_plan_or_trust_pause(self):
        import os
        from hefesto import roadmap, state

        os.environ.pop('HEFESTO_ROLE', None)
        (self.project / 'pyproject.toml').write_text('[project]\nname = "demo"\n', encoding='utf-8')
        (self.project / '.hefesto' / 'ROADMAP.md').write_text(
            (self.project / '.hefesto' / 'ROADMAP.md').read_text(encoding='utf-8').replace(
                'test -f src/calendario.py', 'python -m unittest'), encoding='utf-8')
        self.block_demo()
        unblock = self.store.create('unblock', self.ws_project, OWNER, GROUP, 10,
                                    instruction='Revisado con el propietario', resume=True)
        actions = []

        def execute(op):
            actions.append(op['action'])
            if op['action'] == 'unblock':
                return telegram_ops.default_executor(op)
            if op['action'] == 'run':
                roadmap.set_marker(self.project / '.hefesto' / 'ROADMAP.md', 'TASK-001', 'x')
            return ok_result(summary='Tarea comprobada', tests='unittest: OK')

        self.gateway.executor = execute
        self.gateway.background = False
        approved = self.store.approve(unblock['id'], OWNER, GROUP, 10)
        result = self.gateway._execute_operation(approved)

        continuation = next(op for op in self.store.list() if op['action'] == 'auto')
        self.assertEqual(continuation['instruction'], 'TASK-001')
        self.assertEqual(continuation['scope']['confirmed_brief'],
                         '• Continuar el ROADMAP de demo tras desbloquear TASK-001')
        self.assertEqual(actions, ['unblock', 'run'], self.store.get(continuation['id']))
        self.assertEqual(self.store.get(continuation['id'])['status'], 'done')
        self.assertEqual(result['status'], 'done', result)
        self.assertNotEqual(self.store.get(continuation['id']).get('step'), 'trust')
        self.assertEqual(state.load(self.project)['status'], 'IDLE')

    def _approve_unblock(self, op):
        import os
        os.environ.pop('HEFESTO_ROLE', None)
        approved = self.store.approve(op['id'], OWNER, GROUP, 10)
        self.gateway.executor = telegram_ops.default_executor
        self.gateway.background = True
        self.gateway._enqueue = mock.Mock()
        result = self.gateway._execute_operation(approved)
        self.assertEqual(result['status'], 'done', result)
        if op['scope'].get('resume'):
            self.gateway._enqueue.assert_called_once()

    def test_collaborator_cannot_propose_or_approve_unblock(self):
        import os
        os.environ.pop('HEFESTO_ROLE', None)
        self.block_demo()
        with tty(True, []):
            workspaces.add_user(222, 'demo', name='colaborador')
        replies = []
        for phrase in ('/unblock', 'desbloquea', 'dale'):
            replies.append(' '.join(self.gateway.handle(topic(phrase, 10, user=222))))
        self.assertTrue(any('propietario' in text.lower() for text in replies))
        self.assertFalse(any(o['action'] == 'unblock' for o in self.store.list()))
        op = self.store.create('unblock', self.ws_project, OWNER, GROUP, 10,
                               instruction='nota', resume=True)
        with self.assertRaises(HefestoError):
            self.gateway._decision_access(op, 222, GROUP, 10)

    def test_locked_topic_refuses_named_unblock_and_dale_target(self):
        self.block_demo()
        self.add_mi_app()
        workspaces.bind(GROUP, 10, 'demo', locked=True)
        for phrase in ('desbloquea mi-app', 'dale con mi-app'):
            with self.subTest(phrase=phrase):
                reply = self.say(phrase)
                self.assertEqual(reply, 'Este tema es solo de demo; usa el General')
        self.assertFalse(any(o['action'] == 'unblock' for o in self.store.list()))

    def test_blocked_status_prefers_human_readable_error_history(self):
        from hefesto import state
        data = state.load(self.project)
        data = state.transition(data, 'IN_PROGRESS')
        data['current_task_id'] = 'TASK-001'
        data = state.transition(data, 'BLOCKED_NEED_ARCHITECT_REVIEW')
        data['last_failure'] = {'source': 'verify', 'attempt': 2, 'at': '2026-11-25'}
        data['error_history'] = ['verify salio con 1: error de compilacion']
        state.save(self.project, data)

        text = workspaces.project_status(self.ws_project)

        self.assertIn('Motivo: verify salio con 1: error de compilacion', text)
        self.assertNotIn('{', text)

    def add_project_multi(self, pid: str, name: str):
        folder = self.tmp / pid
        folder.mkdir(parents=True, exist_ok=True)
        with tty(True, []):
            return workspaces.add_project(pid, folder, name=name)

    def add_mi_app(self):
        with tty(True, []):
            return workspaces.add_project('mi-app', self.project, name='MI APP')

    def test_multiterm_projects_intent_recognition(self):
        self.add_project_multi('mi-tienda-online', 'Mi Tienda Online')
        self.add_project_multi('club-padel', 'Club Pádel')
        self.add_project_multi('mi-app', 'MI APP')
        projects = workspaces.list_projects()
        folders = [SimpleNamespace(name='otra-carpeta-local')]

        # (a) telegram_intent.parse reconoce los proyectos multipalabra
        res1 = telegram_intent.parse('Como llevas el proyecto mi tienda online?', projects, folders=folders)
        self.assertEqual(res1.kind, 'question')
        self.assertEqual(res1.project_id, 'mi-tienda-online')

        res2 = telegram_intent.parse('Arregla el login en el proyecto club padel', projects, folders=folders)
        self.assertEqual(res2.kind, 'work')
        self.assertEqual(res2.project_id, 'club-padel')

        res3 = telegram_intent.parse('Como llevas el proyecto mi app?', projects, folders=folders)
        self.assertEqual(res3.kind, 'question')
        self.assertEqual(res3.project_id, 'mi-app')

        # Carpetas locales multipalabra escritas con espacios
        res_folder = telegram_intent.parse('Abre el proyecto otra carpeta local', projects, folders=folders)
        self.assertEqual(res_folder.kind, 'unregistered')
        self.assertEqual(telegram_intent.project_key(res_folder.requested_name), telegram_intent.project_key('otra-carpeta-local'))

        res_folder_phrase = telegram_intent.parse('haz algo en otra carpeta local', projects, folders=folders)
        self.assertEqual(res_folder_phrase.kind, 'unregistered')
        self.assertEqual(res_folder_phrase.requested_name, 'otra-carpeta-local')

        # Sigue devolviendo unregistered para un proyecto inexistente
        res_none = telegram_intent.parse('Como llevas el proyecto inexistente?', projects, folders=folders, strict=True)
        self.assertEqual(res_none.kind, 'unregistered')

    def test_multiterm_projects_gateway_instant_status_and_lock(self):
        # (b) Gateway responde al instante sin despertar a Hermes para proyectos multipalabra y respeta --lock
        p_tienda = self.add_project_multi('mi-tienda-online', 'Mi Tienda Online')
        p_club = self.add_project_multi('club-padel', 'Club Pádel')
        p_miapp = self.add_project_multi('mi-app', 'MI APP')

        cases = (
            ('Como llevas el proyecto mi tienda online?', p_tienda),
            ('¿Cómo vas con club padel?', p_club),
            ('¿Qué tal va mi app?', p_miapp),
        )
        for question, project in cases:
            with self.subTest(question=question):
                self.transport.calls.clear()
                self.executor.reset_mock()
                reply = self.say(question)
                expected = workspaces.project_status(project)
                self.assertTrue(reply.startswith(expected))
                self.executor.assert_not_called()
                sends = [params for method, params in self.transport.calls if method == 'sendMessage']
                self.assertEqual(len(sends), 1)
                self.assertNotIn('Consultando a Hermes…', sends[0]['text'])

        # Respeta --lock
        workspaces.bind(GROUP, 10, 'demo', locked=True)
        reply = self.say('Como llevas el proyecto mi tienda online?')
        self.assertEqual(reply, 'Este tema es solo de demo; usa el General')
        self.executor.assert_not_called()

    def test_named_progress_questions_match_project_key_without_hermes(self):
        project = self.add_mi_app()
        expected = workspaces.project_status(project)
        for question in ('Como va mi app?', 'estado de mi-app', 'estado del proyecto MI APP'):
            with self.subTest(question=question):
                self.transport.calls.clear()
                self.executor.reset_mock()
                reply = self.say(question)
                self.assertTrue(reply.startswith(expected))
                self.executor.assert_not_called()
                sends = [params for method, params in self.transport.calls if method == 'sendMessage']
                self.assertEqual(len(sends), 1)
                self.assertNotIn('Consultando a Hermes…', sends[0]['text'])

    def test_named_progress_in_locked_topic_refuses_other_project(self):
        self.add_mi_app()
        workspaces.bind(GROUP, 10, 'demo', locked=True)
        reply = self.say('Como va mi app?')
        self.assertEqual(reply, 'Este tema es solo de demo; usa el General')
        self.executor.assert_not_called()

    def test_unregistered_generic_progress_question_keeps_hermes_flow(self):
        self.transport.calls.clear()
        self.say('¿Cómo va mi proyecto?')
        sends = [params for method, params in self.transport.calls if method == 'sendMessage']
        self.assertTrue(any(params['text'] == '💭 Consultando a Hermes…' for params in sends))

    def test_explicit_inline_choice_names_two_recognized_options(self):
        request = telegram_ops.decision_request('Decide: ¿nuevo o anterior?')
        self.assertEqual(request['options'], ['nuevo', 'anterior'])
        self.assertEqual(telegram_ops.decision_choice(request, 'anterior'), 'anterior')
        self.assertIsNone(telegram_ops.decision_request('Decide: ¿seguimos?'))

    def test_real_question_has_complete_plain_options_and_mobile_buttons(self):
        child = self.start()
        reply = self.say('No veo bien las opciones')
        self.assertTrue(reply.startswith('❓ Necesito que decidas\n'))
        self.assertIn('¿El diseño nuevo del resumen final es el bueno?', reply)
        self.assertIn('1️⃣ Sí: los tests están desfasados…', reply)
        self.assertIn('2️⃣ No: es una regresión…', reply)
        self.assertNotIn('**', reply)
        self.assertNotIn('|', reply)
        params = self.transport.calls[-1][1]
        rows = params['reply_markup']['inline_keyboard']
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(len(row) == 1 for row in rows))
        self.assertTrue(all(len(row[0]['text']) <= 30 for row in rows))
        self.assertTrue(rows[0][0]['text'].startswith('1️⃣ Sí, '))
        self.assertEqual(rows[-1][0]['text'], '✍️ Otra cosa')
        self.assertNotIn('user_decision', self.store.get(child['id']))

    def test_complaints_and_questions_do_not_resume_core(self):
        child = self.start()
        for text in ('No veo bien las opciones', 'A ver las opciones que me das no se ven bien',
                     'no entiendo', 'qué opciones', '?'):
            with self.subTest(text=text):
                self.assertIn('1️⃣ Sí:', self.say(text))
                self.assertNotIn('user_decision', self.store.get(child['id']))
                self.executor.assert_called_once()

    def test_number_short_label_and_full_option_choose_canonical_option(self):
        for answer in ('1', 'sí', 'SI', 'Sí: los tests están desfasados…', '2', 'no'):
            with self.subTest(answer=answer):
                self.executor.return_value = ok_result(summary=QUESTION)
                child = self.start()
                self.executor.return_value = ok_result()
                self.say(answer)
                option = 1 if answer in ('2', 'no') else 0
                self.assertEqual(self.store.get(child['id'])['user_decision'],
                                 child['decision_request']['options'][option])

    def test_custom_answer_is_confirmed_before_execution(self):
        child = self.start()
        self.assertIn('Escribe tu decisión', self.button(child, 2))
        self.assertIn('¿Confirmas esta decisión?', self.say('Revisa primero los colores'))
        self.executor.assert_called_once()
        self.assertNotIn('user_decision', self.store.get(child['id']))
        self.executor.return_value = ok_result()
        self.button(child, 3)
        self.assertEqual(self.store.get(child['id'])['user_decision'], 'Revisa primero los colores')

    def test_store_refuses_unconfirmed_custom_text_and_complaints(self):
        child = self.start()
        for text in ('No veo bien las opciones', 'Revisa los colores'):
            with self.subTest(text=text), self.assertRaises(HefestoError):
                self.store.answer_decision(child['id'], text, OWNER, GROUP, 10)

    def test_complaint_during_custom_confirmation_returns_to_options(self):
        child = self.start()
        self.say('Revisa primero los colores')
        self.assertIn('1️⃣ Sí:', self.say('No entiendo las opciones'))
        self.executor.assert_called_once()
        self.assertFalse(self.store.get(child['id']).get('decision_draft'))
        self.assertEqual(len(self.transport.calls[-1][1]['reply_markup']['inline_keyboard']), 3)

    def test_changed_draft_requires_a_new_confirmation(self):
        child = self.start()
        self.say('Revisa primero los colores')
        self.assertIn('Escribe tu decisión', self.button(child, 4))
        self.say('Revisa primero los textos')
        self.executor.assert_called_once()
        self.executor.return_value = ok_result()
        self.say('confirmo')
        self.assertEqual(self.store.get(child['id'])['user_decision'], 'Revisa primero los textos')

    def test_initial_question_is_a_separate_message(self):
        op = self.create('auto', instruction='Revisa el resumen')
        self.say('/approve ' + op['id'])
        messages = [params for method, params in self.transport.calls if method == 'sendMessage']
        questions = [p for p in messages if p['text'].startswith('❓ Necesito que decidas\n')]
        self.assertEqual(len(questions), 1)
        self.assertIn('2️⃣ No: es una regresión…', questions[0]['text'])
        self.assertNotIn('Rama:', questions[0]['text'])
        self.assertTrue(all(len(row) == 1 for row in questions[0]['reply_markup']['inline_keyboard']))

    def test_background_question_is_a_separate_message_with_mobile_buttons(self):
        self.gateway.background = True
        op = self.create('auto', instruction='Revisa el resumen')
        self.say('/approve ' + op['id'])
        self.gateway.close()
        questions = [params for method, params in self.transport.calls if method == 'sendMessage'
                     and params['text'].startswith('❓ Necesito que decidas\n')]
        self.assertEqual(len(questions), 1)
        self.assertIn('2️⃣ No: es una regresión…', questions[0]['text'])
        self.assertTrue(all(len(row) == 1 for row in questions[0]['reply_markup']['inline_keyboard']))

    def test_long_question_and_option_preserve_whole_words(self):
        question = '¿' + 'El resumen completo sigue siendo correcto y legible. ' * 10 + 'Seguimos?'
        consequence = 'La consecuencia completa debe quedar disponible para la decisión del propietario'
        request = telegram_ops.decision_request(question + '\nSí → ' + consequence + '\nNo → parar')
        self.assertEqual(request['question'], question)
        self.assertEqual(request['options'][0], 'Sí: ' + consequence)
