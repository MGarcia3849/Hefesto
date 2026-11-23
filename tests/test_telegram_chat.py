"""TASK-4301: con un proyecto activo, el texto libre solo crea un plan cuando pide trabajo."""

from __future__ import annotations

from unittest import mock

from hefesto import hermes_bridge as bridge, telegram, telegram_intent, telegram_ops as ops, workspaces
from tests.helpers import HefestoTestCase, git, tty
from tests.test_telegram import FakeTransport, OWNER, message


class ActiveProjectChatTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        repo = self.tmp / "repos" / "demo"
        repo.mkdir(parents=True)
        git(repo, "init", "-q")
        (repo / "README.md").write_text("# Demo\n\nProyecto de prueba.\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "inicial")
        with tty(True, []):
            workspaces.add_project("demo", repo)
        workspaces.select(OWNER, "demo")  # el chat privado ya tiene un proyecto activo
        self.addCleanup(mock.patch.stopall)
        self.ask = mock.patch.object(bridge, "ask", return_value=bridge.Result(True, "¡Hola! ¿En qué te ayudo?",
                                                                               [], 0)).start()
        mock.patch.object(bridge, "find_hermes", return_value="hermes").start()
        self.store = ops.Store()
        self.gateway = telegram.Gateway(telegram.Settings(frozenset([OWNER])), FakeTransport(), ops=self.store,
                                        audit_path=self.tmp / "audit.jsonl")

    def send(self, text: str, update_id: int = 1) -> str:
        return "\n".join(self.gateway.handle(message(text, update_id=update_id)))

    def test_greeting_with_active_project_does_not_create_a_plan(self) -> None:
        reply = self.send("Hola")
        self.assertEqual(self.store.list(), [])
        self.ask.assert_called_once()
        self.assertEqual(self.ask.call_args.kwargs.get("mode"), "lectura")
        self.assertIn("¿En qué te ayudo?", reply)

    def test_small_talk_and_questions_never_create_operations(self) -> None:
        for i, text in enumerate(("buenas tardes", "¿qué tal vas?", "qué puedes hacer", "gracias"), 1):
            with self.subTest(text=text):
                self.send(text, update_id=i)
        self.assertEqual(self.store.list(), [])

    def test_work_requests_still_propose_a_plan(self) -> None:
        reply = self.send("añade al README una línea con la fecha de hoy")
        operations = self.store.list()
        self.assertEqual([o["action"] for o in operations], ["auto"])
        self.assertEqual(operations[0]['status'], 'pending')
        self.assertIn("Adelante", reply)
        # Botones uno por fila (TASK-5001/5102): se comprueban todas las filas.
        rows = self.gateway.transport.calls[-1][1]['reply_markup']['inline_keyboard']
        # El encargo se presenta como resumen «Esto es lo que he entendido»: Adelante o Corregir.
        self.assertEqual([b['callback_data'] for row in rows for b in row],
                         ['ok:' + operations[0]['id'], 'fix:' + operations[0]['id']])

    def test_work_verb_detection(self) -> None:
        for text in ("arregla el calendario", "Añade un botón", "implementa el login", "haz una prueba"):
            with self.subTest(text=text):
                self.assertTrue(telegram_intent.has_work_verb(text))
        for text in ("Hola", "¿qué tal?", "gracias", "qué es esto"):
            with self.subTest(text=text):
                self.assertFalse(telegram_intent.has_work_verb(text))
