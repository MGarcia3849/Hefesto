"""Regresiones del gate con dependencias, enlaces y texto no UTF-8 (TASK-4401)."""

from __future__ import annotations

import os
from pathlib import Path
from unittest import mock

from hefesto import approval, gitops
from hefesto.util import EXIT_BLOCKED, HefestoError
from tests.helpers import HefestoTestCase, git

MOTION = "@keyframes pulse { from { opacity: 0 } to { opacity: 1 } }\n"
DEPENDENCY_CACHES = ("node_modules", ".dart_tool", ".gradle", "Pods", ".venv", "venv",
                     "__pycache__", ".pub-cache")
PUBLISHABLE_OUTPUTS = ("build", "dist", ".next", "coverage")


class MotionGateRobustTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.project.mkdir()
        git(self.project, "init", "-q")
        self.write("src/tracked.css", "body { color: black }\n")
        self.write(".gitignore", "".join(f"{name}/\n" for name in DEPENDENCY_CACHES + PUBLISHABLE_OUTPUTS)
                   + "ignored/\n")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "base")
        self.base = git(self.project, "rev-parse", "HEAD")

    def write(self, rel: str, text: str) -> Path:
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def gate(self) -> list[dict]:
        return approval.gate(self.project, self.project, self.base, "web", "checkpoint")

    def assert_motion_blocked(self, rel: str, effect: str = "animation") -> None:
        with self.assertRaises(HefestoError) as ctx:
            self.gate()
        self.assertEqual(ctx.exception.code, EXIT_BLOCKED)
        self.assertIn(rel, str(ctx.exception))
        self.assertIn(effect, str(ctx.exception))
        self.assertIn("hefesto approval", str(ctx.exception))

    def dir_link(self, target: Path, rel: str) -> Path:
        link = self.project / rel
        link.parent.mkdir(parents=True, exist_ok=True)
        gitops._create_dir_link(target, link)
        self.addCleanup(gitops._unlink_only, link)
        return link

    def test_ignored_dependency_caches_are_omitted(self) -> None:
        for name in DEPENDENCY_CACHES:
            self.write(f"functions/{name}/package/animation.css", MOTION)
        # La omisión ocurre antes de abrir los recursos generados.
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("no leer dependencias")):
            self.assertEqual(self.gate(), [])

    def test_unignored_code_in_generated_directory_still_blocks(self) -> None:
        self.write(".gitignore", "")
        for name in DEPENDENCY_CACHES + PUBLISHABLE_OUTPUTS:
            with self.subTest(directory=name):
                path = self.write(f"{name}/animation.css", MOTION)
                self.assert_motion_blocked(path.relative_to(self.project).as_posix())
                path.unlink()

    def test_untracked_own_code_still_blocks(self) -> None:
        self.write("src/new.css", MOTION)
        self.assert_motion_blocked("src/new.css")

    def test_ignored_own_code_still_blocks(self) -> None:
        self.write("ignored/new.css", MOTION)
        self.assert_motion_blocked("ignored/new.css")

    def test_ignored_dist_animation_still_blocks(self) -> None:
        path = self.write("dist/animation.css", MOTION)
        self.assert_motion_blocked(path.relative_to(self.project).as_posix())

    def test_tracked_animation_in_ignored_build_still_blocks(self) -> None:
        self.write("build/tracked.css", "body { color: black }\n")
        git(self.project, "add", "-f", "build/tracked.css")
        git(self.project, "commit", "-q", "-m", "tracked build")
        self.base = git(self.project, "rev-parse", "HEAD")
        self.write("build/tracked.css", MOTION)
        self.assert_motion_blocked("build/tracked.css")

    def test_tracked_and_staged_motion_still_blocks(self) -> None:
        self.write("src/tracked.css", MOTION)
        self.assert_motion_blocked("src/tracked.css")
        git(self.project, "add", "src/tracked.css")
        self.write("src/tracked.css", "body { color: black }\n")
        self.assert_motion_blocked("src/tracked.css")

    def test_untracked_directory_link_outside_checkout_is_reported_and_skipped(self) -> None:
        external = self.tmp / "animations"
        external.mkdir()
        (external / "animated.css").write_text(MOTION, encoding="utf-8")
        self.dir_link(external, ".claude/skills/animations")
        with mock.patch("hefesto.log.event") as event:
            self.assertEqual(self.gate(), [])
        self.assertTrue(any(call.args[1] == "motion" and "omitido" in str(call).lower()
                            and ".claude/skills/animations" in str(call)
                            for call in event.call_args_list))

    def test_untracked_broken_link_is_reported_and_skipped(self) -> None:
        link = self.project / "broken.css"
        try:
            os.symlink(self.tmp / "missing.css", link)
        except OSError as exc:
            self.skipTest(f"El sistema no permite crear symlinks: {exc}")
        with mock.patch("hefesto.log.event") as event:
            self.assertEqual(self.gate(), [])
        self.assertTrue(any(call.args[1] == "motion" and "omitido" in str(call).lower()
                            and "broken.css" in str(call) for call in event.call_args_list))

    def test_tracked_file_with_link_ancestor_still_aborts(self) -> None:
        (self.project / "src/tracked.css").unlink()
        (self.project / "src").rmdir()
        external = self.tmp / "external"
        external.mkdir()
        (external / "tracked.css").write_text(MOTION, encoding="utf-8")
        self.dir_link(external, "src")
        with self.assertRaises(HefestoError) as ctx:
            self.gate()
        self.assertEqual(ctx.exception.code, EXIT_BLOCKED)

    def test_latin1_text_is_read_with_replacement_and_motion_is_detected(self) -> None:
        path = self.write("src/latin.css", "")
        path.write_bytes("/* café */\nbody { color: black }\n".encode("latin-1"))
        self.assertEqual(self.gate(), [])
        path.write_bytes(("/* café */\n" + MOTION).encode("latin-1"))
        self.assert_motion_blocked("src/latin.css")

    def test_text_larger_than_five_mb_is_treated_as_binary(self) -> None:
        path = self.write("src/large.css", "")
        path.write_bytes(b"x" * (5 * 1024 * 1024 + 1))
        self.assert_motion_blocked("src/large.css", "motion-graphic")

    def test_path_outside_checkout_still_aborts(self) -> None:
        external = self.tmp / "outside.css"
        external.write_text(MOTION, encoding="utf-8")
        real_git = gitops.git

        def git_with_bad_path(cwd: Path, *args: str, **kwargs: object) -> object:
            result = real_git(cwd, *args, **kwargs)
            if args == ("ls-files", "--others", "-z"):
                result.stdout += "../outside.css\0"
            return result

        with mock.patch.object(gitops, "git", side_effect=git_with_bad_path):
            with self.assertRaises(HefestoError) as ctx:
                self.gate()
        self.assertEqual(ctx.exception.code, EXIT_BLOCKED)
