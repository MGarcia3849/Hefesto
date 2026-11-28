"""Sincronización de ramas de fases en modo phase."""

from __future__ import annotations

from pathlib import Path
from unittest import mock

from hefesto import acceptance, config, gitops, roadmap
from hefesto.adapters.claude_permissions import allowed_tools
from hefesto.util import EXIT_CONFLICT, HefestoError
from tests.helpers import HefestoTestCase, git
from tests.test_finish_chain import FinishChainTests


ROADMAP = """# ROADMAP

## Fase 1 — Primera
- [x] TASK-001: Base
  - verify: `true`
  - files: src/
  - role: runner
  - size: S

## Fase 2 — Posterior
- [ ] TASK-002: Siguiente
  - verify: `true`
  - files: src/
  - role: runner
  - depends_on: TASK-001
  - size: S
"""


class PhaseBranchSyncTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_project()
        (self.project / ".hefesto/ROADMAP.md").write_text(ROADMAP, encoding="utf-8")
        git(self.project, "add", ".hefesto/ROADMAP.md")
        git(self.project, "commit", "-q", "-m", "roadmap")
        self.rm = roadmap.parse_text(ROADMAP)
        self.task = self.rm.get("TASK-002")
        self.cfg = config.load(self.project)
        self.old = "hefesto/fase-1-primera"
        self.branch = "hefesto/fase-2-posterior"
        git(self.project, "branch", self.old)
        git(self.project, "branch", self.branch)
        git(self.project, "checkout", "-q", self.branch)
        self.phases = {
            "fase-1-primera": {"branch": self.old},
            "fase-2-posterior": {"branch": self.branch},
        }

    def prior_commit(self, path: str, content: str, message: str = "late prior") -> None:
        git(self.project, "checkout", "-q", self.old)
        target = self.project / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        git(self.project, "add", path)
        git(self.project, "commit", "-q", "-m", message)
        git(self.project, "checkout", "-q", self.branch)

    def sync(self) -> None:
        gitops._sync_prior_phase_branches(self.project, self.project, self.cfg, self.rm, self.task,
                                          self.phases, self.branch)

    def test_late_phase_commit_is_merged(self) -> None:
        self.prior_commit("src/late.py", "late = True\n")
        self.sync()
        self.assertEqual((self.project / "src/late.py").read_text(), "late = True\n")
        self.assertEqual(git(self.project, "merge-base", "--is-ancestor", self.old, "HEAD", check=False), "")

    def test_control_conflict_is_resolved_automatically(self) -> None:
        git(self.project, "checkout", "-q", self.branch)
        p = self.project / ".hefesto/DECISIONS.md"
        p.write_text("current control\n", encoding="utf-8")
        git(self.project, "add", ".hefesto/DECISIONS.md")
        git(self.project, "commit", "-q", "-m", "current control")
        self.prior_commit(".hefesto/DECISIONS.md", "incoming control\n")
        self.sync()
        self.assertEqual((self.project / ".hefesto/DECISIONS.md").read_text(), "incoming control\n")
        self.assertEqual(git(self.project, "status", "--porcelain"), "")

    def test_real_conflict_aborts_merge_without_touching_worktree(self) -> None:
        p = self.project / "src/shared.py"
        p.parent.mkdir(parents=True)
        p.write_text("base\n", encoding="utf-8")
        git(self.project, "add", "src/shared.py")
        git(self.project, "commit", "-q", "-m", "shared base")
        self.prior_commit("src/shared.py", "from prior\n")
        git(self.project, "checkout", "-q", self.branch)
        p.write_text("from current\n", encoding="utf-8")
        git(self.project, "add", "src/shared.py")
        git(self.project, "commit", "-q", "-m", "current")
        with self.assertRaises(HefestoError) as ctx:
            self.sync()
        self.assertEqual(ctx.exception.code, EXIT_CONFLICT)
        self.assertEqual(git(self.project, "status", "--porcelain"), "")
        self.assertEqual(p.read_text(), "from current\n")

    def test_dirty_code_blocks_sync_and_claude_gets_read_only_git_commands(self) -> None:
        self.prior_commit("src/late.py", "late\n")
        p = self.project / "src/uncommitted.py"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("mine\n", encoding="utf-8")
        with self.assertRaises(HefestoError) as ctx:
            self.sync()
        self.assertEqual(ctx.exception.code, EXIT_CONFLICT)
        tools = allowed_tools("runner", self.project)
        self.assertIn("Bash(git rev-parse:*)", tools)
        self.assertIn("Bash(git merge-base:*)", tools)

    def test_finish_skips_rebase_only_when_main_has_not_advanced(self) -> None:
        helper = FinishChainTests()
        helper.setUp()
        try:
            helper.prepare(count=2)
            with mock.patch("hefesto.acceptance.gitops.git", wraps=gitops.git) as git_call:
                code, out, err = helper.finish()
            self.assertEqual(code, 0, out + err)
            self.assertFalse(any(call.args[1:2] == ("rebase",) for call in git_call.call_args_list))
        finally:
            helper.tearDown()

    def test_finish_rebases_when_main_has_advanced(self) -> None:
        helper = FinishChainTests()
        helper.setUp()
        try:
            helper.prepare(count=2)
            side = helper.tmp / "main-update"
            git(helper.project, "worktree", "add", "-q", str(side), helper.main)
            (side / "main-update.txt").write_text("new main commit\n", encoding="utf-8")
            git(side, "add", "main-update.txt")
            git(side, "commit", "-q", "-m", "advance main")
            gitops.remove_worktree(helper.project, side)
            with mock.patch("hefesto.acceptance.gitops.git", wraps=gitops.git) as git_call:
                code, out, err = helper.finish()
            self.assertEqual(code, 0, out + err)
            self.assertTrue(any(call.args[1:2] == ("rebase",) for call in git_call.call_args_list))
        finally:
            helper.tearDown()
