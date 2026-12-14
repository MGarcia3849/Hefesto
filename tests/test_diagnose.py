"""Diagnóstico entre intentos: clasificación con evidencias, caché de fallos idénticos y nota en last_error."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from hefesto import config, diagnose, roadmap
from hefesto.util import read_jsonl
from tests.helpers import HefestoTestCase

ADD_IMPORT = "diff --git a/app.py b/app.py\n+++ b/app.py\n@@ -0,0 +1 @@\n+import requests\n"


def _task() -> roadmap.Task:
    return roadmap.Task(id="TASK-1", title="Calcula totales", marker="~", phase="Fase 1", line=1,
                        fields={"verify": "`python -m unittest`", "files": "app.py", "accept": "suma bien"})


class ClassifyTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.wd = self.tmp / "wd"
        self.wd.mkdir()

    def test_missing_module_added_by_the_change_is_code(self) -> None:
        cls = diagnose.classify("ModuleNotFoundError: No module named 'requests'", 1, self.wd, ADD_IMPORT, ["app.py"])
        self.assertEqual(cls.kind, diagnose.CODE)

    def test_missing_module_not_touched_by_the_change_is_environment(self) -> None:
        cls = diagnose.classify("ModuleNotFoundError: No module named 'yaml'", 1, self.wd, ADD_IMPORT, ["app.py"])
        self.assertEqual(cls.kind, diagnose.ENV)

    def test_missing_local_module_is_code(self) -> None:
        (self.wd / "mipaquete").mkdir()
        cls = diagnose.classify("ModuleNotFoundError: No module named 'mipaquete.sub'", 1, self.wd, "", [])
        self.assertEqual(cls.kind, diagnose.CODE)

    def test_command_not_found_is_environment_unless_the_task_changed_it(self) -> None:
        out = "bash: line 1: herramienta-inexistente-xyz: command not found"
        self.assertEqual(diagnose.classify(out, 127, self.wd, "", []).kind, diagnose.ENV)
        self.assertEqual(diagnose.classify(out, 127, self.wd, "", ["bin/herramienta-inexistente-xyz"]).kind,
                         diagnose.CODE)

    def test_port_in_use_and_timeout_are_transient(self) -> None:
        self.assertEqual(diagnose.classify("OSError: Address already in use", 1, self.wd, "", []).kind,
                         diagnose.TRANSIENT)
        self.assertEqual(diagnose.classify("", 124, self.wd, "", []).kind, diagnose.TRANSIENT)

    def test_permission_on_changed_file_is_code(self) -> None:
        out = "PermissionError: [Errno 13] Permission denied: 'app.py'"
        self.assertEqual(diagnose.classify(out, 1, self.wd, "", ["app.py"]).kind, diagnose.CODE)
        out = "PermissionError: [Errno 13] Permission denied: '/etc/shadow'"
        self.assertEqual(diagnose.classify(out, 1, self.wd, "", ["app.py"]).kind, diagnose.ENV)

    def test_assertion_is_code_and_unknown_otherwise(self) -> None:
        self.assertEqual(diagnose.classify("AssertionError: 3 != 4", 1, self.wd, "", []).kind, diagnose.CODE)
        self.assertEqual(diagnose.classify("algo raro", 1, self.wd, "", []).kind, diagnose.UNKNOWN)


class AnalyzeTests(HefestoTestCase):
    def test_model_note_cached_for_identical_failures(self) -> None:
        self.init_project()
        cfg = config.load(self.project)
        note = "CAUSA: suma mal\nEVIDENCIA: test_total\nNO REPETIR: redondear\nCORRECCIÓN: usar Decimal"
        with mock.patch("hefesto.diagnose._ask_model", return_value=note) as ask:
            _c, first = diagnose.analyze_verify(self.project, cfg, _task(), self.project, None,
                                                "AssertionError: 3 != 4", 1, "AssertionError: 3 != 4 (run 17)")
            _c, second = diagnose.analyze_verify(self.project, cfg, _task(), self.project, None,
                                                 "AssertionError: 3 != 4", 1, "AssertionError: 3 != 4 (run 18)")
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(first, note)
        self.assertIn("reutilizado", second)
        reason = diagnose.failure_reason(1, "salida", _c, first)
        self.assertTrue(reason.index("DIAGNÓSTICO") < reason.index("SALIDA DEL VERIFY"))

    def test_environment_and_disabled_do_not_call_a_model(self) -> None:
        self.init_project()
        cfg = config.load(self.project)
        with mock.patch("hefesto.diagnose._ask_model") as ask:
            cls, note = diagnose.analyze_verify(self.project, cfg, _task(), self.project, None,
                                                "ModuleNotFoundError: No module named 'yaml'", 1, "x")
            self.assertEqual((cls.kind, note), (diagnose.ENV, ""))
            config.set_setting(config.project_settings_path(self.project), ("diagnose", "enabled"), False)
            cls, note = diagnose.analyze_verify(self.project, config.load(self.project), _task(), self.project,
                                                None, "AssertionError", 1, "x")
            self.assertEqual(note, "")
        ask.assert_not_called()
        kinds = [r["kind"] for r in read_jsonl(self.project / ".hefesto" / "logs" / "classifications.jsonl")]
        self.assertEqual(kinds, [diagnose.ENV, diagnose.CODE])

    def test_model_answer_without_format_is_ignored(self) -> None:
        self.init_project()
        cfg = config.load(self.project)
        config.set_setting(config.project_settings_path(self.project), ("diagnose", "use"), ["codex"])
        cfg = config.load(self.project)
        fake = mock.Mock(success=True, summary="No sé.", error_type=None, usage="unknown", duration=1.0)
        with mock.patch("hefesto.providers.available", return_value=(True, "")), \
                mock.patch.object(config.Config, "approved_providers", return_value=["claude", "codex"]), \
                mock.patch("hefesto.adapters.get") as get:
            get.return_value.run.return_value = fake
            self.assertIsNone(diagnose._ask_model(self.project, cfg, _task(), "p", self.project))
        usage = read_jsonl(self.project / ".hefesto" / "logs" / "usage.jsonl")
        self.assertEqual(usage[-1]["role"], "diagnose")

    def test_defaults_validate(self) -> None:
        self.init_project()
        self.assertEqual(config.validate(config.load(self.project)), [])



ROADMAP_ENV = ("# ROADMAP\n\n## Fase 1 — Núcleo\n- [ ] TASK-001: Suma\n"
               "  - verify: `python -c \"import paquete_que_no_existe_xyz\"`\n  - files: src/\n  - role: runner\n  - size: S\n")
ROADMAP_CODE = ("# ROADMAP\n\n## Fase 1 — Núcleo\n- [ ] TASK-001: Suma\n"
                "  - verify: `python -c \"assert 1 == 2, 'total mal'\"`\n  - files: src/\n  - role: runner\n  - size: S\n")


class DoneIntegrationTests(HefestoTestCase):
    def prepare(self, roadmap_text: str) -> None:
        from tests.helpers import git
        from hefesto import state

        self.init_project()
        (self.project / ".hefesto" / "ROADMAP.md").write_text(roadmap_text, encoding="utf-8")
        git(self.project, "add", ".hefesto/ROADMAP.md")
        git(self.project, "commit", "-q", "-m", "roadmap")
        self.assertEqual(self.cli("trust", tty_value=True, answers=["s"])[0], 0)
        self.assertEqual(self.cli("start", "TASK-001")[0], 0)
        workdir = Path(state.load(self.project).get("workdir") or self.project)
        (workdir / "src").mkdir(exist_ok=True)
        (workdir / "src" / "suma.py").write_text("x = 1\n", encoding="utf-8")
        code, out, err = self.cli("review", "TASK-001", "--verdict", "pass", "--author", "gemini",
                                  "--reviewer", "claude:sonnet")
        self.assertEqual(code, 0, out + err)

    def test_environment_failure_does_not_spend_an_attempt(self) -> None:
        from hefesto import state

        self.prepare(ROADMAP_ENV)
        code, out, err = self.cli("done", "TASK-001")
        self.assertEqual(code, 2, out + err)
        self.assertIn("no cuenta como intento", out + err)
        data = state.load(self.project)
        self.assertEqual((data["attempts"], data["status"]), (0, "IN_PROGRESS"))

    def test_code_failure_gets_the_diagnosis_in_last_error(self) -> None:
        from hefesto import state

        self.prepare(ROADMAP_CODE)
        note = "CAUSA: total mal\nEVIDENCIA: assert\nNO REPETIR: x\nCORRECCIÓN: y"
        with mock.patch("hefesto.diagnose._ask_model", return_value=note):
            code, out, err = self.cli("done", "TASK-001")
        self.assertNotEqual(code, 0)
        self.assertIn("DIAGNÓSTICO", out + err)
        data = state.load(self.project)
        self.assertEqual(data["attempts"], 1)
        self.assertIn("CAUSA: total mal", data["last_error"])
        self.assertIn("[codigo:", data["last_error"])
