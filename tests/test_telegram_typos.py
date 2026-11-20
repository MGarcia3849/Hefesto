"""TASK-4303: erratas reales del usuario al abrir un proyecto y encargar cambios."""

from __future__ import annotations

from hefesto import telegram_intent as intent, workspaces as ws
from tests.helpers import HefestoTestCase, tty

PHRASE = "Abre q-ases en android stiduo y majoramelo gráficamente y a ver que nas se puede mejorar?"


class OpenWithTyposTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.tmp / "repos"
        (self.root / "Q-ASES").mkdir(parents=True)
        (self.root / "hefesto").mkdir()
        with tty(True):
            ws.set_projects_root(self.root)
            ws.add_project("hefesto", self.root / "hefesto")

    def parse(self, text: str) -> intent.Intent:
        return intent.parse(text, ws.list_projects(), folders=ws.local_projects(), strict=True)

    def test_users_phrase_finds_the_folder_editor_and_request(self) -> None:
        found = self.parse(PHRASE)
        self.assertEqual(found.kind, "unregistered")
        self.assertEqual(intent.project_key(found.requested_name or ""), "qases")
        self.assertEqual(found.editor, "studio")
        self.assertIn("majoramelo", found.instruction)
        self.assertIsNone(found.project_id, "nunca el proyecto activo")

    def test_editor_typos_are_recognized(self) -> None:
        for text, editor in (("android stiduo", "studio"), ("andriod studio", "studio"), ("estudio", "studio"),
                             ("Android Studio", "studio"), ("vsc", "vscode"), ("vs cdoe", "vscode"),
                             ("visual studio code", "vscode"), ("visual", "vscode")):
            with self.subTest(text=text):
                self.assertEqual(intent.editor_from(text), editor)
        for text in ("la cocina", "word", "mañana"):
            with self.subTest(text=text):
                self.assertIsNone(intent.editor_from(text))

    def test_request_after_y_keeps_any_verb(self) -> None:
        found = self.parse("abre hefesto en vsc y ponle un modo oscuro")
        self.assertEqual((found.project_id, found.editor), ("hefesto", "vscode"))
        self.assertEqual(found.instruction, "ponle un modo oscuro")

    def test_open_without_editor_or_request(self) -> None:
        found = self.parse("abre hefesto")
        self.assertEqual(found.project_id, "hefesto")
        self.assertEqual(found.instruction, "")
