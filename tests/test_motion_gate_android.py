"""Regresiones Android/Flutter: rutas largas y salidas previas (TASK-4601)."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from hefesto import approval, config, state
from hefesto.util import EXIT_BLOCKED, HefestoError
from tests.helpers import HefestoTestCase, git
from tests.test_visual import PRODUCT_READY, _VisualCase

MOTION = "@keyframes pulse { from { opacity: 0 } to { opacity: 1 } }\n"
INTERNALS = ("intermediates", ".transforms", ".cxx", "kotlin", "tmp", ".cache", ".angular",
             ".turbo", ".parcel-cache", "test_cache", "unit_test_assets")


class AndroidMotionGateTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.project.mkdir()
        git(self.project, "init", "-q")
        self.write(".gitignore", "build/\ndist/\n")
        self.write("src/main.css", "body { color: black }\n")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "base")
        self.base = git(self.project, "rev-parse", "HEAD")

    def write(self, rel: str, content: str) -> Path:
        path = self.project / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def gate(self, stage: str = "checkpoint", **kwargs: object) -> list[dict]:
        return approval.gate(self.project, self.project, self.base, "web", stage, **kwargs)

    def assert_blocked(self, rel: str, stage: str = "checkpoint", **kwargs: object) -> None:
        with self.assertRaises(HefestoError) as ctx:
            self.gate(stage, **kwargs)
        self.assertEqual(ctx.exception.code, EXIT_BLOCKED)
        self.assertIn(rel, str(ctx.exception))

    @unittest.skipUnless(os.name == "nt", "Rutas extendidas de Windows")
    def test_long_path_is_read_with_extended_prefix(self) -> None:
        git(self.project, "config", "core.longpaths", "true")
        rel = "/".join(["src"] + ["long_component" * 3] * 7 + ["static.css"])
        target = Path("\\\\?\\" + str(self.project / rel))
        target.parent.mkdir(parents=True)
        target.write_text("body { color: black }\n", encoding="utf-8")

        def cleanup() -> None:
            target.unlink(missing_ok=True)
            for parent in list(target.parents)[:7]:
                parent.rmdir()

        self.assertGreater(len(str(self.project / rel)), 260)
        read_bytes = Path.read_bytes
        reads = []

        def read(path: Path) -> bytes:
            reads.append(str(path))
            return read_bytes(path)

        try:
            with mock.patch.object(Path, "read_bytes", read):
                self.assertEqual(self.gate(), [])
            self.assertIn(str(target), reads)
        finally:
            cleanup()

    def test_disappearing_untracked_file_is_logged_and_omitted(self) -> None:
        self.write("src/gone.css", MOTION)
        with mock.patch.object(Path, "read_bytes", side_effect=FileNotFoundError("gone")):
            with self.assertLogs("hefesto.approval", level="WARNING") as logs:
                self.assertEqual(self.gate(), [])
        self.assertIn("src/gone.css", "\n".join(logs.output))
        self.assertIn("omitido", "\n".join(logs.output))

    def test_ignored_tool_internals_are_not_read(self) -> None:
        for name in INTERNALS:
            for suffix in ("dex", "class"):
                self.write(f"build/app/{name}/binary.{suffix}", "").write_bytes(b"\0binary")
        with mock.patch.object(Path, "read_bytes", side_effect=AssertionError("interno abierto")):
            self.assertEqual(self.gate(), [])

    def test_tool_directories_are_checked_when_not_ignored_or_tracked(self) -> None:
        for name in INTERNALS:
            with self.subTest(name=name):
                rel = f"src/{name}/animation.css"
                path = self.write(rel, MOTION)
                self.assert_blocked(rel)
                path.unlink()
        rel = "build/app/intermediates/tracked.css"
        self.write(rel, "body {}\n")
        git(self.project, "add", "-f", rel)
        git(self.project, "commit", "-q", "-m", "tracked internal")
        self.base = git(self.project, "rev-parse", "HEAD")
        self.write(rel, MOTION)
        self.assert_blocked(rel)

    def test_ignored_outputs_are_checked_at_every_stage(self) -> None:
        for directory in ("dist", "build/web", "build/app/outputs"):
            rel = f"{directory}/main.js"
            path = self.write(rel, MOTION)
            for stage in approval.GATE_STAGES:
                with self.subTest(directory=directory, stage=stage):
                    self.assert_blocked(rel, stage)
            path.unlink()

    def test_preexisting_output_only_exempts_delegation_and_checkpoint(self) -> None:
        rel = "dist/main.js"
        path = self.write(rel, MOTION)
        before = approval.snapshot_ignored(self.project)
        stat = path.stat()
        self.assertIn((rel, stat.st_size, stat.st_mtime_ns), before)
        self.assertEqual(self.gate("delegation", preexisting=before), [])
        self.assertEqual(self.gate("checkpoint", preexisting=before), [])
        for stage in approval.GATE_STAGES:
            if stage not in ("delegation", "checkpoint"):
                self.assert_blocked(rel, stage, preexisting=before)
        self.assert_blocked(rel, "delegation")

    def test_changed_size_or_mtime_is_checked_during_delegation(self) -> None:
        rel = "dist/main.js"
        path = self.write(rel, MOTION)
        before = approval.snapshot_ignored(self.project)
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assert_blocked(rel, "delegation", preexisting=before)
        path.write_text(MOTION + "body {}\n", encoding="utf-8")
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assert_blocked(rel, "delegation", preexisting=before)

    def test_new_ignored_and_unignored_files_are_not_exempt(self) -> None:
        before = approval.snapshot_ignored(self.project)
        rel = "dist/new.js"
        self.write(rel, MOTION)
        self.assert_blocked(rel, "delegation", preexisting=before)
        (self.project / rel).unlink()
        rel = "src/new.css"
        path = self.write(rel, MOTION)
        stat = path.stat()
        self.assert_blocked(rel, "delegation", preexisting=frozenset({(rel, stat.st_size, stat.st_mtime_ns)}))

    def test_snapshot_tolerates_disappearing_file(self) -> None:
        path = self.write("dist/gone.js", MOTION)
        real_stat = os.stat

        def stat(target: object, *args: object, **kwargs: object) -> os.stat_result:
            if Path(target).name == path.name:
                raise FileNotFoundError("gone")
            return real_stat(target, *args, **kwargs)

        with mock.patch.object(os, "stat", side_effect=stat):
            with self.assertLogs("hefesto.approval", level="WARNING"):
                self.assertEqual(approval.snapshot_ignored(self.project), frozenset())

    def test_read_error_names_path_and_cause(self) -> None:
        self.write("src/denied.css", "body {}")
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError("denied")):
            with self.assertRaises(HefestoError) as ctx:
                self.gate()
        self.assertEqual(ctx.exception.code, EXIT_BLOCKED)
        self.assertIn("src/denied.css", str(ctx.exception))
        self.assertIn("PermissionError", str(ctx.exception))


class TaskMotionBaselineTests(_VisualCase):
    def setUp(self) -> None:
        super().setUp()
        from tests.test_addon_approval import ROADMAP_ONE

        self.prepare(ROADMAP_ONE)
        (self.project / "PRODUCT.md").write_text(PRODUCT_READY, encoding="utf-8")
        (self.project / ".gitignore").write_text("build/\ndist/\n", encoding="utf-8")
        config.set_setting(config.project_settings_path(self.project), ("execution", "isolation"), "branch")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "baseline setup")
        self.output = self.project / "build/web/main.dart.js"
        self.output.parent.mkdir(parents=True)
        self.output.write_text(MOTION, encoding="utf-8")
        self.baseline = approval.motion_baseline_path(self.project, "TASK-001")

    def start_task(self) -> None:
        code, out, err = self.cli("start", "TASK-001")
        self.assertEqual(code, 0, out + err)
        self.write("web/index.html", "<main>hola</main>\n")
        code, out, err = self.cli("review", "TASK-001", "--verdict", "pass", "--author", "gemini",
                                  "--reviewer", "claude:sonnet")
        self.assertEqual(code, 0, out + err)

    def assert_done(self, expected: int) -> None:
        code, out, err = self.cli("done", "TASK-001")
        self.assertEqual(code, expected, out + err)
        if expected == EXIT_BLOCKED:
            self.assertIn("build/web/main.dart.js", out + err)

    def test_start_baseline_exempts_checkpoint_but_not_publication(self) -> None:
        self.start_task()
        stat = self.output.stat()
        self.assertIn(["build/web/main.dart.js", stat.st_size, stat.st_mtime_ns],
                      json.loads(self.baseline.read_text(encoding="utf-8")))
        base = state.load(self.project)["task_base"]
        self.assert_done(0)
        before = approval.load_motion_baseline(self.project, "TASK-001")
        for stage in ("design-pass", "finish", "deploy"):
            with self.subTest(stage=stage), self.assertRaises(HefestoError) as ctx:
                approval.gate(self.project, self.workdir(), base, "web", stage, preexisting=before)
            self.assertEqual(ctx.exception.code, EXIT_BLOCKED)

    def test_recovered_checkpoint_loads_baseline(self) -> None:
        from hefesto import gitops

        self.start_task()
        task = self.task()
        commit = gitops.checkpoint(self.project, self.workdir(), self.cfg(), task,
                                  f"hefesto({task.id}): {task.title} [verified]")
        self.assertEqual(gitops.verified_checkpoint(self.workdir(), task,
                                                   state.load(self.project)["task_base"]), commit)
        self.assert_done(0)

    def test_output_changed_during_task_blocks_checkpoint(self) -> None:
        self.start_task()
        self.output.write_text(MOTION + "body {}\n", encoding="utf-8")
        self.assert_done(EXIT_BLOCKED)

    def test_recovered_checkpoint_still_blocks_changed_output(self) -> None:
        from hefesto import gitops

        self.start_task()
        task = self.task()
        gitops.checkpoint(self.project, self.workdir(), self.cfg(), task,
                          f"hefesto({task.id}): {task.title} [verified]")
        self.output.write_text(MOTION + "body {}\n", encoding="utf-8")
        self.assert_done(EXIT_BLOCKED)

    def test_changed_mtime_alone_blocks_checkpoint(self) -> None:
        self.start_task()
        stat = self.output.stat()
        os.utime(self.output, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        self.assert_done(EXIT_BLOCKED)

    def test_invalid_baseline_is_ignored_by_checkpoint(self) -> None:
        self.start_task()
        stat = self.output.stat()
        valid = ["build/web/main.dart.js", stat.st_size, stat.st_mtime_ns]
        invalid = ("{broken", {}, [valid, ["../outside.js", 1, 1]],
                   [valid, ["/absolute.js", 1, 1]], [valid, ["C:/outside.js", 1, 1]],
                   [valid, ["..\\outside.js", 1, 1]], [valid, ["dist/a.js", True, 1]],
                   [valid, ["dist/a.js", 1, "mtime"]], [valid, ["dist/a.js", -1, 1]],
                   [valid, ["dist/a.js", 1]], [valid, "bad entry"])
        for value in invalid:
            with self.subTest(value=value):
                self.baseline.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
                self.assertIsNone(approval.load_motion_baseline(self.project, "TASK-001"))
                self.assert_done(EXIT_BLOCKED)
        self.baseline.unlink()
        self.assert_done(EXIT_BLOCKED)

    def test_snapshot_failure_discards_stale_baseline_and_checks_all(self) -> None:
        stat = self.output.stat()
        self.baseline.parent.mkdir(parents=True, exist_ok=True)
        self.baseline.write_text(json.dumps([["build/web/main.dart.js", stat.st_size, stat.st_mtime_ns]]),
                                 encoding="utf-8")
        with mock.patch.object(approval, "snapshot_ignored", side_effect=OSError("snapshot unavailable")):
            self.start_task()
        self.assertFalse(self.baseline.exists())
        self.assert_done(EXIT_BLOCKED)

    def test_baseline_write_failure_does_not_abort_start(self) -> None:
        real_write = approval.util.atomic_write_json

        def save(path: Path, data: object) -> None:
            if path == self.baseline:
                raise PermissionError("baseline unavailable")
            real_write(path, data)

        with mock.patch.object(approval.util, "atomic_write_json", side_effect=save):
            self.start_task()
        self.assertFalse(self.baseline.exists())
        self.assert_done(EXIT_BLOCKED)


class AndroidRouterTests(_VisualCase):
    def test_snapshot_precedes_adapter_and_only_unchanged_output_is_exempt(self) -> None:
        from tests.test_addon_approval import ROADMAP_ONE

        self.use_fakes("gemini", "codex")
        self.prepare(ROADMAP_ONE)
        (self.project / "PRODUCT.md").write_text(PRODUCT_READY, encoding="utf-8")
        (self.project / ".gitignore").write_text("dist/\n", encoding="utf-8")
        config.set_setting(config.project_settings_path(self.project), ("roles", "visual", "use"), ["gemini"])
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "visual setup")
        code, out, err = self.cli("start", "TASK-001")
        self.assertEqual(code, 0, out + err)
        workdir = Path(state.load(self.project).get("workdir") or self.project)
        output = workdir / "dist/main.js"
        output.parent.mkdir(parents=True)
        output.write_text(MOTION, encoding="utf-8")
        scenario = self.tmp / "scenario.json"
        os.environ["HEFESTO_FAKE_SCENARIO"] = str(scenario)
        scenario.write_text(json.dumps({"*": {"mode": "ok", "summary": "static",
                                               "write": {"web/index.html": "<main>static</main>"}}}), encoding="utf-8")
        code, out, err = self.cli("run", "visual", "Portada estatica")
        self.assertEqual(code, 0, out + err)
        scenario.write_text(json.dumps({"*": {"mode": "ok", "summary": "changed",
                                               "write": {"dist/main.js": MOTION + "body {}"}}}), encoding="utf-8")
        code, out, err = self.cli("run", "visual", "Actualiza portada")
        self.assertEqual(code, EXIT_BLOCKED, out + err)
        self.assertIn("dist/main.js", out + err)
