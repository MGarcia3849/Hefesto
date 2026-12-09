"""Orquestador híbrido: python coordina y cede a un LLM las tareas de interfaz y las grandes; `#siempre` fija memoria."""

from __future__ import annotations

from unittest import mock

from hefesto import config, loop, packet, roadmap
from tests.helpers import HefestoTestCase


def _task(kind: str = "code", size: str = "S") -> roadmap.Task:
    files = {"app": "src/app/page.component.ts", "web": "web/index.html"}.get(kind, "hefesto/x.py")
    return roadmap.Task(id="TASK-1", title="Algo", marker=" ", phase="Fase 1", line=1,
                        fields={"kind": kind, "size": size, "files": files})


class HybridTests(HefestoTestCase):
    def test_defaults_cede_interface_and_large_tasks(self) -> None:
        self.init_project()
        cfg = config.load(self.project)
        self.assertEqual(loop._needs_llm(cfg, _task("app")), "kind app")
        self.assertEqual(loop._needs_llm(cfg, _task("code", "L")), "size L")
        self.assertIsNone(loop._needs_llm(cfg, _task("code", "M")))
        self.assertIsNone(loop._needs_llm(cfg, None))

    def test_choose_llm_skips_python_and_unavailable(self) -> None:
        self.init_project()
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "use"),
                           ["python", "claude:sonnet", "codex"])
        cfg = config.load(self.project)
        with mock.patch("hefesto.providers.available",
                        side_effect=lambda _c, name, model=None: (name == "codex", "")):
            self.assertEqual(loop._choose_llm(cfg), ("codex", "codex"))
        with mock.patch("hefesto.providers.available", return_value=(False, "sin cuota")):
            self.assertIsNone(loop._choose_llm(cfg))

    def test_choose_llm_skips_gemini_with_agy(self) -> None:
        self.init_project()
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "use"),
                           ["python", "gemini", "codex"])
        cfg = config.load(self.project)
        with mock.patch("hefesto.providers.available", return_value=(True, "")):
            with mock.patch.object(loop, "_gemini_is_agy", return_value=True):
                self.assertEqual(loop._choose_llm(cfg), ("codex", "codex"))
            with mock.patch.object(loop, "_gemini_is_agy", return_value=False):
                self.assertEqual(loop._choose_llm(cfg), ("gemini", "gemini"))

    def test_hybrid_keys_validate(self) -> None:
        self.init_project()
        path = config.project_settings_path(self.project)
        config.set_setting(path, ("orchestrator", "llm_for_kinds"), ["app"])
        config.set_setting(path, ("orchestrator", "llm_for_sizes"), [])
        self.assertEqual(config.validate(config.load(self.project)), [])


class PinnedMemoryTests(HefestoTestCase):
    def test_siempre_entry_reaches_unrelated_tasks(self) -> None:
        self.init_project()
        (self.project / ".hefesto" / "DECISIONS.md").write_text(
            "# Decisiones\n\n## 2026-12-08 — Nunca push sin confirmación #siempre\n\nRegla de seguridad.\n\n"
            "## 2026-12-01 — Algo de impresoras\n\nSin relación.\n", encoding="utf-8")
        texts = [t for _s, t in packet._memory_entries(self.project, _task())]
        self.assertEqual(len(texts), 1)
        self.assertIn("Nunca push", texts[0])

    def test_siempre_only_counts_in_title(self) -> None:
        self.init_project()
        (self.project / ".hefesto" / "DECISIONS.md").write_text(
            "# Decisiones\n\n## 2026-12-01 — Impresoras\n\nEsto no es #siempre en el título.\n", encoding="utf-8")
        self.assertEqual(packet._memory_entries(self.project, _task()), [])


if __name__ == "__main__":
    import unittest
    unittest.main()
