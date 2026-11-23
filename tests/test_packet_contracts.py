"""Paquete de contratos seleccionados para la tarea actual."""

from __future__ import annotations

from pathlib import Path

from hefesto import config, packet, roadmap
from tests.helpers import HefestoTestCase


def _roadmap(text: str, root: Path) -> roadmap.Roadmap:
    path = root / "ROADMAP.md"
    path.write_text(text, encoding="utf-8")
    return roadmap.parse(path)


class PacketContractTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_project()

    def test_excludes_unrelated_transitive_contract_and_keeps_task_file(self) -> None:
        rm = _roadmap("""# ROADMAP
## Fase 1 — X
- [x] TASK-001: Base
  - verify: `true`
  - files: src/
  - role: runner
  - contract: tests/test_large.py
- [x] TASK-002: Intermedia
  - verify: `true`
  - files: src/
  - role: runner
  - depends_on: TASK-001
- [ ] TASK-003: Actual
  - verify: `true`
  - files: src/feature.py
  - role: runner
  - depends_on: TASK-002
""", self.tmp)
        contract = self.project / "tests" / "test_large.py"
        contract.parent.mkdir(parents=True, exist_ok=True)
        contract.write_text("# " + "x" * 60_000, encoding="utf-8")
        own_file = self.project / "src" / "feature.py"
        own_file.parent.mkdir(parents=True, exist_ok=True)
        own_file.write_text("def feature(): return 1\n", encoding="utf-8")
        task = rm.get("TASK-003")

        self.assertEqual(rm.contract_paths(task), ["tests/test_large.py"])
        self.assertEqual(packet._relevant_contracts(rm, task), [])
        built = packet.build(self.project, config.load(None), "runner", "implementa", task, rm, None,
                             "codex:default", self.project)
        self.assertIn("src/feature.py", built.text)
        self.assertNotIn("tests/test_large.py", built.text)

    def test_includes_direct_dependency_contract(self) -> None:
        rm = _roadmap("""# ROADMAP
## Fase 1 — X
- [x] TASK-001: Base
  - verify: `true`
  - files: src/
  - role: runner
  - contract: tests/test_direct.py
- [ ] TASK-002: Actual
  - verify: `true`
  - files: src/
  - role: runner
  - depends_on: TASK-001
""", self.tmp)
        self.assertEqual(packet._relevant_contracts(rm, rm.get("TASK-002")), ["tests/test_direct.py"])

    def test_includes_transitive_contract_named_exactly_in_verify(self) -> None:
        rm = _roadmap("""# ROADMAP
## Fase 1 — X
- [x] TASK-001: Base
  - verify: `true`
  - files: src/
  - role: runner
  - contract: tests/test_old_contract.py
- [x] TASK-002: Intermedia
  - verify: `true`
  - files: src/
  - role: runner
  - depends_on: TASK-001
- [ ] TASK-003: Actual
  - verify: `python -m unittest tests.test_old_contract`
  - files: src/
  - role: runner
  - depends_on: TASK-002
""", self.tmp)
        self.assertEqual(packet._relevant_contracts(rm, rm.get("TASK-003")),
                         ["tests/test_old_contract.py"])

    def test_verify_prefix_does_not_match_contract_stem(self) -> None:
        rm = _roadmap("""# ROADMAP
## Fase 1 — X
- [x] TASK-001: Base
  - verify: `true`
  - files: src/
  - role: runner
  - contract: tests/test_old_contract.py
- [x] TASK-002: Intermedia
  - verify: `true`
  - files: src/
  - role: runner
  - depends_on: TASK-001
- [ ] TASK-003: Actual
  - verify: `python -m unittest tests.test_old_contract_extra`
  - files: src/
  - role: runner
  - depends_on: TASK-002
""", self.tmp)
        self.assertEqual(packet._relevant_contracts(rm, rm.get("TASK-003")), [])

    def test_includes_own_contract_and_keeps_transitive_guard_list(self) -> None:
        rm = _roadmap("""# ROADMAP
## Fase 1 — X
- [x] TASK-001: Base
  - verify: `true`
  - files: src/
  - role: runner
  - contract: tests/test_old_contract.py
- [x] TASK-002: Intermedia
  - verify: `true`
  - files: src/
  - role: runner
  - depends_on: TASK-001
- [ ] TASK-003: Actual
  - verify: `true`
  - files: src/
  - role: runner
  - depends_on: TASK-002
  - contract: tests/test_own.py
""", self.tmp)
        task = rm.get("TASK-003")
        self.assertEqual(packet._relevant_contracts(rm, task), ["tests/test_own.py"])
        self.assertEqual(rm.contract_paths(task), ["tests/test_old_contract.py"])

    def test_memory_entries_tolerate_non_utf8_bytes(self) -> None:
        rm = _roadmap("""# ROADMAP
## Fase 1 — X
- [ ] TASK-004: Memoria packet
  - verify: `true`
  - files: hefesto/packet.py
  - role: runner
""", self.tmp)
        memory_dir = self.project / ".hefesto"
        (memory_dir / "DECISIONS.md").write_bytes(
            b"# Decisiones\n\n## Decision packet\nTexto de decision \x97 cp1252.\n")
        (memory_dir / "LEARNINGS.md").write_bytes(
            b"# Lecciones\n\n- TASK-004 packet.py: aprendizaje \x97 cp1252.\n")
        built = packet.build(self.project, config.load(None), "runner", "implementa", rm.get("TASK-004"),
                             rm, None, "codex:default", self.project)
        self.assertIn("Texto de decision", built.text)
        self.assertIn("aprendizaje", built.text)
