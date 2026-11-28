from __future__ import annotations

from pathlib import Path
from unittest import mock

from hefesto import state
from tests.helpers import HefestoTestCase, tty
from tests.test_telegram_ops import GROUP, OWNER, OpsCase, ops
from tests.test_visual import _VisualCase, PRODUCT_READY


MIXED_ROADMAP = """# ROADMAP

## Fase 1 — Mixta
- [ ] TASK-001: Interfaz
  - verify: `true`
  - files: app/
  - role: visual
  - size: S
  - kind: app
- [ ] TASK-002: Servicio
  - verify: `true`
  - files: backend/
  - role: runner
  - size: S
  - kind: backend
"""


class MixedApprovalGateTests(_VisualCase):
    def prepare_mixed(self) -> None:
        from tests.helpers import git

        self.init_project()
        (self.project / ".hefesto" / "ROADMAP.md").write_text(MIXED_ROADMAP, encoding="utf-8")
        (self.project / "PRODUCT.md").write_text(PRODUCT_READY, encoding="utf-8")
        (self.project / "app").mkdir()
        (self.project / "app" / "main.css").write_text(".x { color: red; }\n", encoding="utf-8")
        (self.project / "backend").mkdir()
        (self.project / "backend" / "api.py").write_text("pass\n", encoding="utf-8")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "preparar fase mixta")
        code, out, err = self.cli("trust", tty_value=True, answers=["s"])
        self.assertEqual(code, 0, out + err)

    def approve_app_motion(self) -> None:
        from hefesto import approval

        proposal = approval.propose(self.project, "app/main.css", "app", "animation", "Animación aprobada")
        with tty(True, ["s"]):
            self.assertIsNotNone(approval.approve(self.project, proposal["id"]))

    def complete_task(self, task_id: str, write) -> None:
        code, out, err = self.cli("start", task_id)
        self.assertEqual(code, 0, out + err)
        write()
        code, out, err = self.cli("review", task_id, "--verdict", "pass", "--author", "gemini",
                                  "--reviewer", "claude:sonnet")
        self.assertEqual(code, 0, out + err)
        code, out, err = self.cli("done", task_id)
        self.assertEqual(code, 0, out + err)

    def test_gate_tasks_uses_path_kind_and_blocks_wrong_or_missing_approval(self) -> None:
        from hefesto import approval, roadmap
        from hefesto.util import HefestoError

        self.prepare_mixed()
        base = __import__("tests.helpers", fromlist=["git"]).git(self.project, "rev-parse", "HEAD")
        tasks = roadmap.load_valid(self.project).tasks
        self.approve_app_motion()
        (self.project / "app" / "main.css").write_text(".x { animation: pulse 1s; }\n", encoding="utf-8")
        self.assertEqual(len(approval.gate_tasks(self.project, self.project, base, tasks, "finish")), 1)
        with self.assertRaises(HefestoError):
            approval.gate_tasks(self.project, self.project, base,
                                [type(tasks[0])(**{**vars(tasks[0]), "fields": {**tasks[0].fields, "kind": "web"}}),
                                 tasks[1]], "finish")
        (self.project / ".hefesto" / "approvals.json").unlink()
        with self.assertRaises(HefestoError):
            approval.gate_tasks(self.project, self.project, base, tasks, "finish")

    def test_gate_shared_path_uses_approving_owner_kind(self) -> None:
        from hefesto import approval, roadmap
        from tests.helpers import git

        self.prepare_mixed()
        base = git(self.project, "rev-parse", "HEAD")
        tasks = roadmap.load_valid(self.project).tasks
        app_task, backend_task = tasks
        app_task.fields["files"] = "test/score_change_motion_test.dart"
        backend_task.fields["files"] = "test/"
        target = self.project / "test" / "score_change_motion_test.dart"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("void main() {}\n", encoding="utf-8")
        proposal = approval.propose(self.project, target.relative_to(self.project).as_posix(), "app",
                                    "animation", "Animación aprobada para test")
        with tty(True, ["s"]):
            self.assertIsNotNone(approval.approve(self.project, proposal["id"]))
        target.write_text("void main() { final x = AnimationController(vsync: this); }\n", encoding="utf-8")

        for kind in {task.kind for task in tasks}:
            self.assertEqual(len(approval.gate(self.project, self.project, base, kind, "finish", tasks=tasks)), 1)

    def test_finish_accepts_app_motion_in_mixed_phase_without_backend_approval(self) -> None:
        self.prepare_mixed()
        self.approve_app_motion()
        self.complete_task("TASK-001", lambda: self.write("app/main.css", ".x { animation: pulse 1s; }\n"))
        self.complete_task("TASK-002", lambda: self.write("backend/api.py", "pass\n"))
        code, out, err = self.cli("finish", tty_value=True, answers=["s"])
        self.assertEqual(code, 0, out + err)


class FlutterPredeployTests(HefestoTestCase):
    def test_skips_flutter_and_web_build_directories(self) -> None:
        from hefesto import predeploy

        self.init_project()
        for directory in ("build", ".dart_tool", ".gradle", ".pub-cache", "dist", ".next"):
            path = self.project / directory
            path.mkdir()
            (path / "secret.py").write_text("while True: fetch('/x')\n", encoding="utf-8")
        names = [name for name, _ in predeploy._files(self.project)]
        self.assertFalse(any(name.startswith(("build/", ".dart_tool/", ".gradle/", ".pub-cache/", "dist/", ".next/"))
                             for name in names))

    def test_stat_oserror_is_ignored(self) -> None:
        from hefesto import predeploy

        self.init_project()
        victim = self.project / "source.py"
        victim.write_text("print('ok')\n", encoding="utf-8")
        real_stat = Path.stat

        def failing_stat(path: Path, *args, **kwargs):
            if path == victim:
                raise OSError("simulated MAX_PATH")
            return real_stat(path, *args, **kwargs)

        empty_scan = {"findings": []}
        with mock.patch.object(Path, "stat", failing_stat), \
                mock.patch("hefesto.security.scan", return_value=empty_scan), \
                mock.patch("hefesto.security.exceptions", return_value=[]):
            report = predeploy.run(self.project)
            names = {entry[0] for entry in predeploy._files(self.project)}
        self.assertNotIn("source.py", names)
        self.assertIn(report["verdict"], predeploy.VERDICTS)


class TelegramCompletedDeployTests(OpsCase):
    def prepare_completed_main(self, completed: bool) -> None:
        from hefesto import evidence

        roadmap_path = self.project / ".hefesto" / "ROADMAP.md"
        roadmap_path.write_text(roadmap_path.read_text(encoding="utf-8").replace("[ ] TASK-001", "[x] TASK-001"),
                                encoding="utf-8")
        evidence.write(self.project, {"task_id": "TASK-001"})
        data = state.load(self.project)
        data["status"] = "COMPLETED" if completed else "IDLE"
        from hefesto import config, gitops

        main = gitops.main_branch(self.project, config.load(self.project))
        data["branch"] = main
        data["phases"] = {}
        state.save(self.project, data)
        target = self.project / ".hefesto" / "deploy.toml"
        target.write_text('[target]\nname="test"\nenvironment="test"\ncommand=["true"]\n', encoding="utf-8")

    def approved_deploy(self) -> dict:
        with tty(True, []):
            ops().set_pin("4826")
        operation = self.store.create("deploy", self.ws_project, OWNER, GROUP, 10, instruction="")
        return self.store.approve(operation["id"], OWNER, GROUP, 10, pin="4826")

    def test_deploy_from_telegram_after_finish_on_completed_main(self) -> None:
        from hefesto import delivery

        self.prepare_completed_main(completed=True)
        approved = self.approved_deploy()
        closure = delivery.phase_closure(self.project)
        self.assertTrue(closure.ready, closure.pending)
        self.assertEqual(closure.branch, state.load(self.project)["branch"])
        result = delivery.DeployResult(True, 0, "done")
        with mock.patch("hefesto.delivery.deploy", return_value=result) as deploy:
            executed = self.store.execute(approved, ops().default_executor)
        self.assertEqual(executed["status"], "done", executed)
        deploy.assert_called_once_with(self.project, phase=mock.ANY, approved_operation=approved["id"])

    def test_deploy_remains_blocked_on_main_without_completed_state(self) -> None:
        from hefesto import delivery
        from hefesto.util import HefestoError

        self.prepare_completed_main(completed=False)
        approved = self.approved_deploy()
        with mock.patch("hefesto.delivery.deploy") as deploy, self.assertRaises(HefestoError):
            ops().default_executor(approved)
        deploy.assert_not_called()

    def test_completed_main_deploy_ignores_flutter_build_and_gradle_wrapper_artifacts(self) -> None:
        from hefesto import delivery
        from tests.helpers import git

        self.prepare_completed_main(completed=True)
        (self.project / ".hefesto" / "deploy.toml").write_text(
            '[target]\nname="test"\nenvironment="test"\ncommand=["python","-c","pass"]\n',
            encoding="utf-8")
        (self.project / ".gitignore").write_text(
            "build/web/\nandroid/gradle/wrapper/gradle-wrapper.jar\n", encoding="utf-8")
        git(self.project, "add", ".gitignore")
        git(self.project, "commit", "-q", "-m", "ignorar artefactos Flutter y Gradle")
        web_output = self.project / "build" / "web" / "main.dart.js"
        wrapper = self.project / "android" / "gradle" / "wrapper" / "gradle-wrapper.jar"
        web_output.parent.mkdir(parents=True)
        wrapper.parent.mkdir(parents=True)
        web_output.write_text("AnimationController animation: spin", encoding="utf-8")
        wrapper.write_bytes(b"AnimationController animation: spin")
        delivery.authorize(self.project, "deploy", yes=True)

        result = delivery.deploy(self.project)

        self.assertTrue(result.ok, result)

    def test_completed_main_deploy_still_blocks_versioned_and_nonignored_motion(self) -> None:
        from hefesto import approval, delivery
        from hefesto.util import HefestoError
        from tests.helpers import git

        self.prepare_completed_main(completed=True)
        base = git(self.project, "rev-parse", "HEAD")
        motion = self.project / "web" / "motion.css"
        motion.parent.mkdir(exist_ok=True)
        motion.write_text(".x { animation: spin 1s; }\n", encoding="utf-8")
        delivery.authorize(self.project, "deploy", yes=True)
        # A nonignored untracked source remains covered by the gate.
        with self.assertRaises(HefestoError):
            approval.gate(self.project, self.project, base, "web", "deploy", check_ignored=False)
        with self.assertRaises(HefestoError):
            delivery.deploy(self.project)
        # Staging the same motion source exercises the versioned diff path too.
        git(self.project, "add", str(motion))
        with self.assertRaises(HefestoError):
            delivery.deploy(self.project)

    def test_game_skills_catalog_and_game_feel_approval_gate(self) -> None:
        from hefesto import approval, roadmap, skill_catalog

        entries = skill_catalog.load()
        expected = {
            "game-ui-ux": ("skills/disciplines/game-ui-ux", ("core", "visual", "reviewer")),
            "game-feel": ("skills/disciplines/game-feel", ("visual",)),
            "audio-design": ("skills/disciplines/audio-design", ("runner", "visual")),
        }
        for name, (path, roles) in expected.items():
            with self.subTest(skill=name):
                self.assertEqual(entries[name].source, "gamedev-skills/awesome-gamedev-agent-skills")
                self.assertEqual(entries[name].commit, "c6ca6c41c839b68319ffc08430b99ab768debc32")
                self.assertEqual(entries[name].path, path)
                self.assertEqual(entries[name].license, "Apache-2.0")
                self.assertEqual(entries[name].roles, roles)
                self.assertEqual(entries[name].kinds, ("app", "web"))

        task = roadmap.parse_text("""# ROADMAP

## Fase 1 — Juego
- [ ] TASK-001: Ajustar respuesta
  - verify: `true`
  - files: web/game.css
  - role: visual
  - size: S
  - kind: web
""").get("TASK-001")
        self.assertFalse(approval.skill_allowed(self.project, task, "game-feel"))
        proposal = approval.propose(self.project, "web/game.css", "web", "animation", "Ajustar game feel")
        with tty(True, ["s"]):
            approval.approve(self.project, proposal["id"])
        self.assertTrue(approval.skill_allowed(self.project, task, "game-feel"))
