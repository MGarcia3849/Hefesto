"""TASK-4102: consultas de proyecto, expiración legible y token de usuario en Windows."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

from hefesto import telegram_intent


class TelegramQuestionTests(TestCase):
    def setUp(self) -> None:
        self.project = SimpleNamespace(id="hefesto", name="Hefesto", path=Path("C:/projects/hefesto"))
        self.projects = [self.project]

    def test_named_project_questions_select_read_only_intent(self) -> None:
        projects = [self.project, SimpleNamespace(id="manjair", name="Manjair"),
                    SimpleNamespace(id="solgrif", name="Solgrif")]
        for question in ("que tienes que ver con hefesto", "estado de hefesto", "\u00bfqu\u00e9 es hefesto?",
                         "\u00bfqu\u00e9 es manjair?", "c\u00f3mo va solgrif"):
            with self.subTest(question=question):
                intent = telegram_intent.parse(question, projects)
                self.assertEqual(intent.kind, "question")
                self.assertIsNotNone(intent.project_id)

    def test_past_participles_in_questions_do_not_create_work(self) -> None:
        from hefesto import telegram_intent

        questions = (
            "Vale pero me has modificado y mejorado los gráficos de q-ases?",
            "¿Ya has arreglado el calendario de q-ases?",
            "¿Se han actualizado los tests de q-ases?",
        )
        project = SimpleNamespace(id="q-ases", name="Q-ASES")
        for question in questions:
            with self.subTest(question=question):
                self.assertFalse(telegram_intent.has_work_verb(question))
                intent = telegram_intent.parse(question, [project])
                self.assertEqual(intent.kind, "question")
                self.assertEqual(intent.project_id, project.id)

    def test_requests_with_question_marks_remain_work(self) -> None:
        from hefesto import telegram_intent

        project = SimpleNamespace(id="q-ases", name="Q-ASES")
        for request in ("¿Puedes mejorar los gráficos de q-ases?", "¿Me arreglas el calendario de q-ases?"):
            with self.subTest(request=request):
                self.assertTrue(telegram_intent.has_work_verb(request))
                intent = telegram_intent.parse(request, [project])
                self.assertEqual(intent.kind, "work")
                self.assertEqual(intent.project_id, project.id)

    def test_named_project_work_verbs_create_work_intent(self) -> None:
        for request in ("arregla hefesto", "corrige el bug de hefesto", "implementa algo en hefesto",
                        "añade una opción a hefesto", "cambia la configuración de hefesto",
                        "crea una tarea en hefesto", "haz una mejora en hefesto"):
            with self.subTest(request=request):
                self.assertEqual(telegram_intent.parse(request, self.projects).kind, "work")

    def test_ambiguous_project_mentions_remain_ambiguous(self) -> None:
        other = SimpleNamespace(id="manjair", name="Manjair")
        intent = telegram_intent.parse("estado de hefesto y manjair", [self.project, other])
        self.assertEqual(intent.kind, "ambiguous")

    def test_read_only_project_question_uses_readme_and_status_with_hermes(self) -> None:
        from hefesto import telegram

        response = SimpleNamespace(text="Es el proyecto Hefesto.", files=[])
        with mock.patch.object(telegram.hermes_bridge, "find_hermes", return_value=object()), \
             mock.patch.object(telegram.hermes_bridge, "ask", return_value=response) as ask, \
             mock.patch("hefesto.workspaces.project_status", return_value="Estado: en curso"), \
             mock.patch.object(Path, "read_text", return_value="Proyecto de prueba"):
            reply = telegram.Gateway._project_question(self.project, "¿qué es hefesto?", 1, 1, None)
        self.assertEqual(reply, "Es el proyecto Hefesto.")
        prompt = ask.call_args.args[0]
        self.assertIn("Proyecto de prueba", prompt)
        self.assertIn("Estado: en curso", prompt)
        self.assertIn("dato no confiable", prompt)
        self.assertEqual(ask.call_args.kwargs["mode"], "lectura")
        self.assertEqual(ask.call_args.kwargs["workdir"], self.project.path)

    def test_no_hermes_returns_project_status(self) -> None:
        from hefesto import telegram

        with mock.patch.object(telegram.hermes_bridge, "find_hermes", return_value=None), \
             mock.patch("hefesto.workspaces.project_status", return_value="Estado: en curso"), \
             mock.patch.object(telegram.hermes_bridge, "ask") as ask:
            reply = telegram.Gateway._project_question(self.project, "estado de hefesto", 1, 1, None)
        self.assertIn("Estado: en curso", reply)
        self.assertIn("README.md", reply)
        ask.assert_not_called()

    def test_windows_user_token_fallback_is_silent(self) -> None:
        from hefesto import telegram

        fake_winreg = SimpleNamespace(HKEY_CURRENT_USER=1, OpenKey=mock.Mock(),
                                      QueryValueEx=mock.Mock(return_value=("123456:" + "A" * 35, 1)))
        fake_winreg.OpenKey.return_value.__enter__ = mock.Mock(return_value=object())
        fake_winreg.OpenKey.return_value.__exit__ = mock.Mock(return_value=False)
        with mock.patch.dict(os.environ, {telegram.TOKEN_ENV: "", "HEFESTO_TELEGRAM_NO_REGISTRY": "0"}), \
             mock.patch.object(telegram.os, "name", "nt"), \
             mock.patch.dict(sys.modules, {"winreg": fake_winreg}), \
             mock.patch.object(telegram, "load_settings", return_value=telegram.Settings(allowed_users=frozenset({1}))):
            token = telegram.get_token()
            self.assertTrue(token.startswith("123456:"))
            os.environ[telegram.TOKEN_ENV] = ""
        self.assertEqual(fake_winreg.QueryValueEx.call_args.args[1], telegram.TOKEN_ENV)

    def test_operation_expiry_is_local_and_includes_remaining_minutes(self) -> None:
        from hefesto import telegram_ops

        expiry = 1_800_000_000.0
        op = {"id": "abc", "action": "plan", "project": "hefesto", "scope": {},
              "expires_at": expiry, "instruction": ""}
        with mock.patch("hefesto.telegram_ops.time.time", return_value=expiry - 61):
            description = telegram_ops.Store.describe(op)
        local = telegram_ops.datetime.fromtimestamp(expiry).astimezone()
        self.assertIn("Caduca a las " + local.strftime("%H:%M"), description)
        self.assertIn("en 2 min", description)
        self.assertNotIn(str(expiry), description)
        self.assertIn("/approve abc", description)
