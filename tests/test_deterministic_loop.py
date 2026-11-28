"""Tests para el orquestador determinista en Python (TASK-5401).

Cubre:
1. Configuración: admisión de 'python' en ('orchestrator', 'default') y 'orchestrator.use'.
2. Selección de orquestador: `loop._choose`.
3. Ciclo determinista en Python (`loop.run` con 'python' o auto-fallback):
   - start -> router.run(role) -> verify -> router.run('reviewer') -> review -> done.
   - Sin code_changes no llama al revisor.
   - Respeto a .hefesto/STOP.
   - Cuota agotada (EXIT_UNAVAILABLE) no suma intentos.
   - Bloqueo por política (denied_by_policy / EXIT_BLOCKED) para de inmediato.
   - Fallo de implementación o verify rojo escala intentos hasta el circuit breaker.
   - Veredicto fail del revisor escala el intento.
4. Integración con Telegram: `_confirmed_core` y `default_executor`.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from unittest import mock

from hefesto import acceptance, cli, config, evidence, gitops, log, loop, roadmap, router, state, telegram_ops, trust, util, workflow
from hefesto.adapters.base import AdapterResult
from hefesto.router import RunOutcome
from tests.helpers import HefestoTestCase, git, tty
from tests.test_telegram import OWNER
from tests.test_telegram_ops import ok_result
from tests.test_workspaces import GROUP

ROADMAP_CONTENT = """# ROADMAP

## Fase 1 — Funcionalidad
- [ ] TASK-101: Módulo inicial
  - verify: `test -f src/modulo.py`
  - role: runner
  - size: M
  - files: src/modulo.py
  - accept: existe el fichero src/modulo.py
"""


class TestConfigSupport(HefestoTestCase):
    def test_orchestrators_constant_intact(self) -> None:
        self.assertEqual(config.ORCHESTRATORS, ("claude", "codex", "gemini"))

    def test_loop_cli_accepts_python_orchestrator(self) -> None:
        parser = cli.build_parser()
        args = parser.parse_args(["loop", "--orchestrator", "python"])
        self.assertEqual(args.orchestrator, "python")

    def test_orchestrator_default_accepts_python(self) -> None:
        self.init_project()
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "default"), "python")
        cfg = config.load(self.project)
        self.assertEqual(cfg.get("orchestrator", "default"), "python")
        self.assertEqual(config.validate(cfg), [])

    def test_orchestrator_use_accepts_python(self) -> None:
        self.init_project()
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "use"), ["python", "claude"])
        cfg = config.load(self.project)
        self.assertEqual(cfg.get("orchestrator", "use"), ["python", "claude"])
        self.assertEqual(config.validate(cfg), [])

    def test_reviewer_role_in_project_toml(self) -> None:
        proj_toml = config.project_toml_path(Path(__file__).resolve().parent.parent)
        cfg_toml = config._load_toml(proj_toml)
        reviewer_use = cfg_toml.get("roles", {}).get("reviewer", {}).get("use", [])
        self.assertEqual(reviewer_use, ["gemini:gemini-3.8-flash-high", "codex:gpt-6.1-sol", "claude:sonnet"])

    def test_check_independence_respects_per_model_cooldown(self) -> None:
        cfg = config.Config(
            data={
                "roles": {
                    "reviewer": {
                        "use": ["claude:sonnet", "gemini:gemini-3.8-flash-high"],
                    },
                },
                "reviewer": {
                    "tiers": {
                        "gemini:gemini-3.8-flash-medium": 1,
                        "gemini:gemini-3.8-flash-high": 2,
                    },
                },
            },
        )

        def fake_available(cfg_arg, prov, model=None):
            if prov == "claude" and model == "sonnet":
                return False, "en cooldown"
            if model is None:
                return True, "ok"
            return True, "ok"

        with mock.patch("hefesto.providers.available", side_effect=fake_available):
            note = acceptance.check_independence(
                cfg,
                authors=["gemini:gemini-3.8-flash-medium"],
                reviewer="gemini:gemini-3.8-flash-high",
            )

        self.assertIsNotNone(note)
        self.assertIn("mismo proveedor (gemini)", note)
        self.assertIn("gemini:gemini-3.8-flash-high superior a gemini:gemini-3.8-flash-medium", note)


class TestLoopChoose(HefestoTestCase):
    def test_choose_explicit_python(self) -> None:
        self.init_project()
        cfg = config.load(self.project)
        chosen = loop._choose(cfg, "python")
        self.assertEqual(chosen, ("python", "python"))

    def test_choose_auto_picks_python_when_configured(self) -> None:
        self.init_project()
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "use"), ["python"])
        cfg = config.load(self.project)
        chosen = loop._choose(cfg, "auto")
        self.assertEqual(chosen, ("python", "python"))

    def test_choose_auto_returns_none_when_no_orchestrator_available(self) -> None:
        self.init_project()
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "use"), ["claude", "codex"])
        cfg = config.load(self.project)
        with mock.patch("hefesto.providers.available", return_value=(False, "en cooldown")):
            chosen = loop._choose(cfg, "auto")
        self.assertIsNone(chosen)


class DeterministicLoopCase(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_project()
        (self.project / ".hefesto" / "ROADMAP.md").write_text(ROADMAP_CONTENT, encoding="utf-8")
        git(self.project, "add", "-A")
        git(self.project, "commit", "-q", "-m", "roadmap")
        task = roadmap.load_valid(self.project).get("TASK-101")
        trust.approve_tasks(self.project, {task.id: trust.verify_hash(task.verify)}, channel="test")
        plan_patcher = mock.patch.object(
            router,
            "plan_route",
            return_value=[router.Hop("gemini:gemini-3.8-flash-medium", "gemini:gemini-3.8-flash-medium", "elegido")],
        )
        plan_patcher.start()
        self.addCleanup(plan_patcher.stop)

    def _mock_success_runner(self, outcome_summary: str = "Implementado con éxito"):
        def fake_run(proj, role, instruction, task_id=None, **kwargs):
            run_id = workflow.new_run_id()
            success = True
            if role == "runner":
                workdir = proj
                curr = state.load(proj)
                if curr.get("workdir"):
                    workdir = Path(curr["workdir"])
                (workdir / "src").mkdir(parents=True, exist_ok=True)
                (workdir / "src" / "modulo.py").write_text("print('hola')\n", encoding="utf-8")
                res = AdapterResult(True, "codex", "default", outcome_summary, None, "{}", "log.txt")
            elif role == "reviewer":
                res = AdapterResult(True, "gemini", "default", "Revisión conforme.\nVEREDICTO: pass", None, "{}", "log.txt")
            else:
                res = AdapterResult(True, "codex", "default", "OK", None, "{}", "log.txt")
            log.record(proj, "runs", {
                "task_run_id": state.load(proj)["run_id"],
                "run_id": run_id,
                "role": role,
                "model_id": "codex:default" if role != "reviewer" else "gemini:default",
                "success": success,
            })
            return RunOutcome(util.EXIT_OK, run_id, res)
        return fake_run


class TestDeterministicExecution(DeterministicLoopCase):
    def _router_motion_attempt(self, enabled: bool, findings=None, second_gate_fails: bool = False,
                                motion_authorized: bool = False):
        from types import SimpleNamespace
        from hefesto import approval
        from hefesto.util import HefestoError, EXIT_BLOCKED

        task = roadmap.Task("TASK-101", "Página", "~", "Fase 1", 1,
                            {"kind": "web", "files": "web/index.html", "role": "runner"})
        blocked = HefestoError("Movimiento bloqueado en web/index.html (animation); hefesto approval", EXIT_BLOCKED)
        first = AdapterResult(True, "gemini", "model", "hecho", None, {}, "")
        second = AdapterResult(True, "gemini", "model", "corregido", None, {}, "")
        adapter = mock.Mock()
        adapter.run.side_effect = [first, second]
        gate = mock.Mock(side_effect=[blocked, blocked] if second_gate_fails else
                         ([[]] if motion_authorized else [blocked, []]))
        finding = {"path": "web/index.html", "effect": "animation", "evidence": "+ animation: fade"}
        with mock.patch.object(router, "_task_context", return_value=(task, None,
                 {"task_base": "HEAD", "status": "NOT_STARTED"}, self.project, None)), \
             mock.patch.object(router.preflight, "ensure", return_value=(True, "ok")), \
             mock.patch.object(router.packet, "build", side_effect=lambda *args: SimpleNamespace(text=args[3])), \
             mock.patch.object(router.packet, "save", return_value=self.project / "packet.md"), \
             mock.patch.object(router.adapters, "get", return_value=adapter), \
             mock.patch.object(approval, "snapshot_ignored", return_value=frozenset()), \
             mock.patch.object(approval, "gate", gate), \
             mock.patch.object(approval, "motion_findings", return_value=findings if findings is not None else [finding]), \
             mock.patch.object(router, "_record"), mock.patch.object(router.log, "record"), \
             mock.patch.object(router.quota, "record_call") as record_call:
            kwargs = {"auto_fix_motion": enabled}
            if motion_authorized:
                kwargs["motion_authorized"] = True
            outcome = router.run(self.project, "runner", "hazlo", entries=["gemini"], **kwargs)
        return outcome, adapter, gate, record_call

    def test_auto_fix_motion_is_off_by_default(self):
        outcome, adapter, gate, recorded = self._router_motion_attempt(False)
        self.assertEqual(outcome.code, util.EXIT_BLOCKED)
        self.assertEqual(adapter.run.call_count, 1)
        self.assertEqual(recorded.call_count, 1)

    def test_motion_authorized_replaces_static_rule_and_keeps_gate(self):
        from hefesto import approval

        outcome, adapter, gate, _recorded = self._router_motion_attempt(False, findings=[], motion_authorized=True)
        prompt = adapter.run.call_args.args[0].prompt
        self.assertEqual(outcome.code, util.EXIT_OK)
        self.assertNotIn(approval.STATIC_RULE, prompt)
        self.assertIn("El propietario ha autorizado", prompt)
        self.assertIn("prefers-reduced-motion", prompt)
        gate.assert_called_once()

    def test_router_keeps_static_rule_by_default(self):
        from hefesto import approval

        _outcome, adapter, _gate, _recorded = self._router_motion_attempt(False, findings=[])
        self.assertIn(approval.STATIC_RULE, adapter.run.call_args.args[0].prompt)

    def test_auto_fix_motion_retries_once_and_approves_whole_diff(self):
        outcome, adapter, gate, recorded = self._router_motion_attempt(True)
        self.assertEqual(outcome.code, util.EXIT_OK)
        self.assertEqual(outcome.result.summary, "corregido")
        self.assertEqual(adapter.run.call_count, 2)
        self.assertEqual(adapter.run.call_args_list[1].args[0].run_id, outcome.run_id + "-motionfix")
        self.assertIn("<dato_no_confiable>", adapter.run.call_args_list[1].args[0].prompt)
        self.assertEqual(gate.call_count, 2)
        self.assertEqual(recorded.call_count, 2)

    def test_auto_fix_motion_persistent_failure_does_not_retry_again(self):
        outcome, adapter, _gate, _recorded = self._router_motion_attempt(True, second_gate_fails=True)
        self.assertEqual(outcome.code, util.EXIT_BLOCKED)
        self.assertEqual(adapter.run.call_count, 2)
        self.assertIn("intentó retirar automáticamente", outcome.result.summary)

    def test_auto_fix_motion_refuses_findings_outside_declared_files(self):
        finding = {"path": "otro/style.css", "effect": "animation", "evidence": "+ transition: all"}
        outcome, adapter, _gate, _recorded = self._router_motion_attempt(True, findings=[finding])
        self.assertEqual(outcome.code, util.EXIT_BLOCKED)
        self.assertEqual(adapter.run.call_count, 1)

    def _run_with_reviewer_result(self, reviewer_result: AdapterResult):
        def fake_router(proj, role, instruction, task_id=None, **kwargs):
            workdir = Path(state.load(proj).get("workdir") or proj)
            run_id = workflow.new_run_id()
            if role in ("runner", "forge"):
                (workdir / "src").mkdir(parents=True, exist_ok=True)
                (workdir / "src" / "modulo.py").write_text("print('test')\n", encoding="utf-8")
                result = AdapterResult(True, "codex", "default", "OK", None, "{}", "log.txt")
            elif role == "reviewer":
                result = reviewer_result
            else:
                result = AdapterResult(True, "codex", "default", "OK", None, "{}", "log.txt")
            log.record(proj, "runs", {
                "task_run_id": state.load(proj)["run_id"], "run_id": run_id, "role": role,
                "model_id": "gemini:default" if role == "reviewer" else "codex:default", "success": True,
            })
            return RunOutcome(util.EXIT_OK, run_id, result)

        verify_res = evidence.VerifyResult(0, 0.1, "OK", "log.txt")
        with mock.patch.object(router, "run", side_effect=fake_router), \
                mock.patch.object(evidence, "run_verify", return_value=verify_res):
            return loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

    def test_duplicate_pass_verdicts_are_accepted(self) -> None:
        reviewer = AdapterResult(
            True, "gemini", "default", "VEREDICTO: pass\nRevisión conforme.\nVEREDICTO: pass",
            None, "{}", "log.txt",
        )
        res = self._run_with_reviewer_result(reviewer)

        self.assertEqual(res.code, util.EXIT_OK)
        self.assertEqual(res.completed, 1)
        self.assertEqual(roadmap.load_valid(self.project).get("TASK-101").marker, "x")

    def test_inline_markdown_verdicts_are_accepted(self) -> None:
        reviewer = AdapterResult(
            True, "gemini", "default", "`VEREDICTO: pass`\n*`VEREDICTO: pass`*",
            None, "{}", "log.txt",
        )
        res = self._run_with_reviewer_result(reviewer)

        self.assertEqual(res.code, util.EXIT_OK)
        self.assertEqual(res.completed, 1)
        self.assertEqual(roadmap.load_valid(self.project).get("TASK-101").marker, "x")

    def test_contradictory_verdicts_fail_closed(self) -> None:
        reviewer = AdapterResult(
            True, "gemini", "default", "VEREDICTO: pass\nRevisión no conforme.\nVEREDICTO: fail",
            None, "{}", "log.txt",
        )
        res = self._run_with_reviewer_result(reviewer)

        self.assertEqual(res.code, util.EXIT_BLOCKED)
        self.assertEqual(roadmap.load_valid(self.project).get("TASK-101").marker, "!")

    def test_final_verdict_is_read_from_full_reviewer_text(self) -> None:
        full_text = "x" * 1700 + "\nVEREDICTO: pass"
        reviewer = AdapterResult(
            True, "gemini", "default", full_text[:1500], None, "{}", "log.txt", text=full_text,
        )
        res = self._run_with_reviewer_result(reviewer)

        self.assertEqual(res.code, util.EXIT_OK)
        self.assertEqual(res.completed, 1)
        self.assertEqual(roadmap.load_valid(self.project).get("TASK-101").marker, "x")

    def test_role_for_attempt_escalates_visual_to_forge_on_final_attempt(self) -> None:
        self.assertEqual(workflow.role_for_attempt("visual", 3, 3), "forge")
        self.assertEqual(workflow.role_for_attempt("visual", 2, 3), "visual")

    def test_transient_timeout_retries_without_spending_attempt(self) -> None:
        calls: list[str] = []
        successful_runner = self._mock_success_runner()

        def flaky_router(proj, role, instruction, task_id=None, **kwargs):
            calls.append(role)
            if len(calls) <= 2:
                result = AdapterResult(False, "codex", "default", "timeout", "timeout", "{}", "log.txt")
                return RunOutcome(util.EXIT_INPUT, f"timeout-{len(calls)}", result)
            return successful_runner(proj, role, instruction, task_id=task_id, **kwargs)

        verify_res = evidence.VerifyResult(0, 0.1, "OK", "log.txt")
        with mock.patch.object(router, "run", side_effect=flaky_router), \
                mock.patch.object(evidence, "run_verify", return_value=verify_res), \
                mock.patch.object(loop, "_sleep"):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_OK)
        self.assertEqual(res.completed, 1)
        self.assertEqual(calls.count("runner"), 3)
        self.assertEqual(state.load(self.project)["attempts"], 0)

    def test_transient_timeout_capped_at_two_retries(self) -> None:
        calls: list[str] = []

        def always_timeout(proj, role, instruction, task_id=None, **kwargs):
            calls.append(role)
            result = AdapterResult(False, "codex", "default", "timeout", "timeout", "{}", "log.txt")
            return RunOutcome(util.EXIT_INPUT, f"timeout-{len(calls)}", result)

        with mock.patch.object(router, "run", side_effect=always_timeout), mock.patch.object(loop, "_sleep"):
            res = loop._run_deterministic_step(self.project, config.load(self.project), "test-loop")

        self.assertEqual(res.code, util.EXIT_INPUT)
        self.assertEqual(calls, ["runner"] * 3)
        self.assertEqual(state.load(self.project)["attempts"], 1)

    def test_full_deterministic_cycle_success(self) -> None:
        fake_router = self._mock_success_runner()
        verify_res = evidence.VerifyResult(0, 0.1, "OK", "log.txt")

        with mock.patch.object(router, "run", side_effect=fake_router), \
                mock.patch.object(evidence, "run_verify", return_value=verify_res):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_OK)
        self.assertEqual(res.completed, 1)
        task = roadmap.load_valid(self.project).get("TASK-101")
        self.assertEqual(task.marker, "x")
        self.assertEqual(state.load(self.project)["status"], "COMPLETED")

    def test_deterministic_no_code_changes_skips_reviewer(self) -> None:
        def fake_runner_no_change(proj, role, instruction, task_id=None, **kwargs):
            run_id = workflow.new_run_id()
            log.record(proj, "runs", {
                "task_run_id": state.load(proj)["run_id"],
                "run_id": run_id,
                "role": role,
                "model_id": "codex:default" if role != "reviewer" else "gemini:default",
                "success": True,
            })
            res = AdapterResult(True, "codex", "default", "Sin cambios necesarios", None, "{}", "log.txt")
            return RunOutcome(util.EXIT_OK, run_id, res)

        verify_res = evidence.VerifyResult(0, 0.1, "OK", "log.txt")
        roles_called: list[str] = []

        def track_router(proj, role, instruction, task_id=None, **kwargs):
            roles_called.append(role)
            return fake_runner_no_change(proj, role, instruction, task_id=task_id, **kwargs)

        with mock.patch.object(router, "run", side_effect=track_router), \
                mock.patch.object(evidence, "run_verify", return_value=verify_res):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_OK)
        self.assertEqual(res.completed, 1)
        self.assertIn("runner", roles_called)
        self.assertNotIn("reviewer", roles_called)

    def test_stop_file_stops_deterministic_loop(self) -> None:
        loop.request_stop(self.project)
        res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)
        self.assertEqual(res.code, util.EXIT_OK)
        self.assertIn(".hefesto/STOP", res.message)

    def test_quota_exhausted_returns_unavailable_without_summing_attempts(self) -> None:
        def fake_router_quota(proj, role, instruction, task_id=None, **kwargs):
            run_id = "run-quota"
            res = AdapterResult(False, "codex", "default", "Cuota agotada en proveedor", "quota", "{}", "log.txt", error_class="quota")
            return RunOutcome(util.EXIT_UNAVAILABLE, run_id, res)

        with mock.patch.object(router, "run", side_effect=fake_router_quota):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_UNAVAILABLE)
        st = state.load(self.project)
        self.assertEqual(st.get("attempts", 0), 0)

    def test_reviewer_quota_exhausted_returns_unavailable_without_summing_attempts(self) -> None:
        def fake_router(proj, role, instruction, task_id=None, **kwargs):
            workdir = proj
            curr = state.load(proj)
            if curr.get("workdir"):
                workdir = Path(curr["workdir"])
            run_id = workflow.new_run_id()
            if role == "runner":
                (workdir / "src").mkdir(parents=True, exist_ok=True)
                (workdir / "src" / "modulo.py").write_text("print('test')\n", encoding="utf-8")
                log.record(proj, "runs", {
                    "task_run_id": state.load(proj)["run_id"],
                    "run_id": run_id,
                    "role": role,
                    "model_id": "codex:default",
                    "success": True,
                })
                return RunOutcome(util.EXIT_OK, run_id, AdapterResult(True, "codex", "default", "OK", None, "{}", "log.txt"))
            if role == "reviewer":
                res = AdapterResult(False, "gemini", "default", "Revisor sin cuota", "quota", "{}", "log.txt", error_class="quota")
                return RunOutcome(util.EXIT_UNAVAILABLE, run_id, res)
            return RunOutcome(util.EXIT_OK, run_id, AdapterResult(True, "codex", "default", "OK", None, "{}", "log.txt"))

        verify_res = evidence.VerifyResult(0, 0.1, "OK", "log.txt")
        with mock.patch.object(router, "run", side_effect=fake_router), \
                mock.patch.object(evidence, "run_verify", return_value=verify_res):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_UNAVAILABLE)
        st = state.load(self.project)
        self.assertEqual(st.get("attempts", 0), 0)

    def test_denied_by_policy_stops_immediately_with_exit_blocked(self) -> None:
        def fake_router_blocked(proj, role, instruction, task_id=None, **kwargs):
            run_id = "run-blocked"
            res = AdapterResult(False, "codex", "default", "Movimiento bloqueado por política", "denied_by_policy", "{}", "log.txt", error_class="approval")
            return RunOutcome(util.EXIT_BLOCKED, run_id, res)

        calls = []

        def track_router(*args, **kwargs):
            calls.append(args)
            return fake_router_blocked(*args, **kwargs)

        with mock.patch.object(router, "run", side_effect=track_router):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_BLOCKED)
        self.assertEqual(len(calls), 1)

    def test_implementation_failure_escalates_to_circuit_breaker(self) -> None:
        roles_seen: list[str] = []

        def fake_router_fail(proj, role, instruction, task_id=None, **kwargs):
            roles_seen.append(role)
            run_id = workflow.new_run_id()
            log.record(proj, "runs", {
                "task_run_id": state.load(proj)["run_id"],
                "run_id": run_id,
                "role": role,
                "model_id": "codex:default" if role != "reviewer" else "gemini:default",
                "success": False,
            })
            res = AdapterResult(False, "codex", "default", f"Error en rol {role}", None, "{}", "log.txt")
            return RunOutcome(util.EXIT_INPUT, run_id, res)

        config.set_setting(config.project_settings_path(self.project), ("limits", "max_attempts"), 3)

        with mock.patch.object(router, "run", side_effect=fake_router_fail):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_BLOCKED)
        self.assertIn("Circuit breaker", res.message)
        self.assertEqual(roles_seen, ["runner", "runner", "forge"])
        task = roadmap.load_valid(self.project).get("TASK-101")
        self.assertEqual(task.marker, "!")
        st = state.load(self.project)
        self.assertEqual(st["status"], "BLOCKED_NEED_ARCHITECT_REVIEW")

    def test_verify_failure_escalates_attempts(self) -> None:
        def fake_runner(proj, role, instruction, task_id=None, **kwargs):
            run_id = workflow.new_run_id()
            log.record(proj, "runs", {
                "task_run_id": state.load(proj)["run_id"],
                "run_id": run_id,
                "role": role,
                "model_id": "codex:default" if role != "reviewer" else "gemini:default",
                "success": True,
            })
            return RunOutcome(util.EXIT_OK, run_id, AdapterResult(True, "codex", "default", "OK", None, "{}", "log.txt"))

        fail_verify = evidence.VerifyResult(1, 0.1, "tests failed", "log.txt")

        with mock.patch.object(router, "run", side_effect=fake_runner), \
                mock.patch.object(evidence, "run_verify", return_value=fail_verify):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_BLOCKED)
        self.assertIn("Circuit breaker", res.message)
        st = state.load(self.project)
        self.assertEqual(st["attempts"], 3)
        self.assertEqual(st["status"], "BLOCKED_NEED_ARCHITECT_REVIEW")

    def test_reviewer_verdict_fail_escalates_attempt(self) -> None:
        def fake_runner_and_neg_reviewer(proj, role, instruction, task_id=None, **kwargs):
            workdir = proj
            curr = state.load(proj)
            if curr.get("workdir"):
                workdir = Path(curr["workdir"])
            run_id = workflow.new_run_id()
            if role in ("runner", "forge"):
                (workdir / "src").mkdir(parents=True, exist_ok=True)
                (workdir / "src" / "modulo.py").write_text("print('test')\n", encoding="utf-8")
                log.record(proj, "runs", {
                    "task_run_id": state.load(proj)["run_id"],
                    "run_id": run_id,
                    "role": role,
                    "model_id": "codex:default",
                    "success": True,
                })
                return RunOutcome(util.EXIT_OK, run_id, AdapterResult(True, "codex", "default", "OK", None, "{}", "log.txt"))
            if role == "reviewer":
                log.record(proj, "runs", {
                    "task_run_id": state.load(proj)["run_id"],
                    "run_id": run_id,
                    "role": role,
                    "model_id": "gemini:default",
                    "success": True,
                })
                res = AdapterResult(True, "gemini", "default", "Criterios no cumplidos.\nVEREDICTO: fail", None, "{}", "log.txt")
                return RunOutcome(util.EXIT_OK, run_id, res)
            return RunOutcome(util.EXIT_OK, run_id, AdapterResult(True, "codex", "default", "OK", None, "{}", "log.txt"))

        verify_res = evidence.VerifyResult(0, 0.1, "OK", "log.txt")

        with mock.patch.object(router, "run", side_effect=fake_runner_and_neg_reviewer), \
                mock.patch.object(evidence, "run_verify", return_value=verify_res):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_BLOCKED)
        self.assertIn("Circuit breaker", res.message)

    def test_auto_fallback_to_python_when_orchestrator_unavailable_but_role_has_provider(self) -> None:
        fake_router = self._mock_success_runner()
        verify_res = evidence.VerifyResult(0, 0.1, "OK", "log.txt")

        with mock.patch("hefesto.loop._choose", return_value=None), \
                mock.patch.object(router, "run", side_effect=fake_router), \
                mock.patch.object(evidence, "run_verify", return_value=verify_res):
            res = loop.run(self.project, "auto", max_tasks=1, max_turns=6, wait=False)

        self.assertEqual(res.code, util.EXIT_OK)
        self.assertEqual(res.completed, 1)
        task = roadmap.load_valid(self.project).get("TASK-101")
        self.assertEqual(task.marker, "x")


class TestTelegramOpsIntegration(DeterministicLoopCase):
    def setUp(self) -> None:
        super().setUp()
        from hefesto import workspaces
        with tty(True, []):
            self.ws_project = workspaces.add_project("demo", self.project)
        self.store = telegram_ops.Store(clock=lambda: 1000.0)

    def test_pending_role_filters_eligible_tasks(self) -> None:
        self.assertEqual(loop._pending_role(self.project, ["TASK-102"]),
                         (None, "sin tareas elegibles pendientes"))

    def test_run_skips_earlier_ineligible_pending_task(self) -> None:
        roadmap_path = self.project / ".hefesto" / "ROADMAP.md"
        roadmap_path.write_text(
            "# ROADMAP\n\n## Fase 1 — Web\n"
            "- [ ] TASK-101: Diferida\n  - verify: `true`\n  - role: runner\n  - size: S\n  - files: src/101.py\n"
            "- [ ] TASK-102: Elegible\n  - verify: `true`\n  - role: runner\n  - size: S\n  - files: src/102.py\n", encoding="utf-8")
        git(self.project, "add", ".hefesto/ROADMAP.md")
        git(self.project, "commit", "-q", "-m", "two pending tasks")
        task = roadmap.load_valid(self.project).get("TASK-102")
        trust.approve_tasks(self.project, {task.id: trust.verify_hash(task.verify)}, channel="test")

        def fake_router(proj, role, instruction, task_id=None, **kwargs):
            run_id = workflow.new_run_id()
            if role == "runner":
                (proj / "src").mkdir(exist_ok=True)
                (proj / "src" / "102.py").write_text("ok\n", encoding="utf-8")
            result = AdapterResult(True, "codex", "default", "VEREDICTO: pass" if role == "reviewer" else "OK",
                                   None, "{}", "log.txt")
            log.record(proj, "runs", {"task_run_id": state.load(proj)["run_id"], "run_id": run_id,
                                       "role": role, "model_id": "codex:default", "success": True})
            return RunOutcome(util.EXIT_OK, run_id, result)

        with mock.patch.object(router, "run", side_effect=fake_router), \
                mock.patch.object(acceptance, "check_independence", return_value=None):
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False,
                           eligible_tasks=["TASK-102"])
        self.assertEqual(res.code, util.EXIT_OK, res.message)
        rm = roadmap.load_valid(self.project)
        self.assertEqual(rm.get("TASK-101").marker, " ")
        self.assertEqual(rm.get("TASK-102").marker, "x")

    def test_in_progress_ineligible_task_blocks_without_delegating(self) -> None:
        workflow.start(self.project, "TASK-101")
        with mock.patch.object(router, "run") as mock_router:
            res = loop.run(self.project, "python", max_tasks=1, max_turns=6, wait=False,
                           eligible_tasks=["TASK-102"])
        self.assertEqual(res.code, util.EXIT_BLOCKED)
        mock_router.assert_not_called()

    def test_confirmed_core_propagates_eligible_tasks(self) -> None:
        fake_res = loop.LoopResult(util.EXIT_OK, "Completado", 1, 1)
        with mock.patch("hefesto.loop.run", return_value=fake_res) as mock_loop:
            telegram_ops._confirmed_core(self.project, "ejecuta", eligible_tasks=["TASK-102"])
        self.assertEqual(mock_loop.call_args.kwargs["eligible_tasks"], ["TASK-102"])

    def test_confirmed_core_uses_python_when_default_is_python(self) -> None:
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "default"), "python")

        fake_res = loop.LoopResult(util.EXIT_OK, "Completado 1 tarea", 1, 1)
        with mock.patch("hefesto.loop.run", return_value=fake_res) as mock_loop:
            turn = telegram_ops._confirmed_core(self.project, "ejecuta la tarea")

        self.assertTrue(turn["success"])
        self.assertEqual(turn["provider"], "python")
        self.assertEqual(turn["summary"], "Completado 1 tarea")
        self.assertIsNone(turn["error_type"])
        mock_loop.assert_called_once_with(self.project, "python", max_tasks=1, max_turns=6, wait=False,
                                          auto_fix_motion=False)

    def test_confirmed_core_propagates_opt_in_motion_fix(self) -> None:
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "default"), "python")
        fake_res = loop.LoopResult(util.EXIT_OK, "Completado", 1, 1)
        with mock.patch("hefesto.loop.run", return_value=fake_res) as mock_loop:
            telegram_ops._confirmed_core(self.project, "encargo estático confirmado", auto_fix_motion=True)
        mock_loop.assert_called_once_with(self.project, "python", max_tasks=1, max_turns=6, wait=False,
                                          auto_fix_motion=True)

    def test_confirmed_core_propagates_motion_authorization_only_when_true(self) -> None:
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "default"), "python")
        fake_res = loop.LoopResult(util.EXIT_OK, "Completado", 1, 1)
        with mock.patch("hefesto.loop.run", return_value=fake_res) as mock_loop:
            telegram_ops._confirmed_core(self.project, "encargo con animaciones", motion_authorized=True)
        self.assertIs(mock_loop.call_args.kwargs["motion_authorized"], True)
        with mock.patch("hefesto.loop.run", return_value=fake_res) as mock_loop:
            telegram_ops._confirmed_core(self.project, "encargo estático")
        self.assertNotIn("motion_authorized", mock_loop.call_args.kwargs)

    def test_confirmed_core_uses_python_when_no_llm_orchestrator(self) -> None:
        fake_res = loop.LoopResult(util.EXIT_OK, "Completado", 1, 1)
        with mock.patch("hefesto.loop._choose", return_value=None), \
                mock.patch("hefesto.loop.run", return_value=fake_res) as mock_loop:
            turn = telegram_ops._confirmed_core(self.project, "ejecuta la tarea")

        self.assertTrue(turn["success"])
        self.assertEqual(turn["provider"], "python")
        mock_loop.assert_called_once_with(self.project, "python", max_tasks=1, max_turns=6, wait=False,
                                          auto_fix_motion=False)

    def test_confirmed_core_maps_quota_and_approval_errors(self) -> None:
        quota_res = loop.LoopResult(util.EXIT_UNAVAILABLE, "Pausa: sin cuota", 0, 1)
        with mock.patch("hefesto.loop._choose", return_value=None), \
                mock.patch("hefesto.loop.run", return_value=quota_res):
            turn_q = telegram_ops._confirmed_core(self.project, "tarea")
        self.assertFalse(turn_q["success"])
        self.assertEqual(turn_q["error_type"], "quota")
        self.assertEqual(turn_q["error_class"], "quota")

        approval_res = loop.LoopResult(util.EXIT_BLOCKED, "hefesto approval: movimiento sin aprobar", 0, 1)
        with mock.patch("hefesto.loop._choose", return_value=None), \
                mock.patch("hefesto.loop.run", return_value=approval_res):
            turn_a = telegram_ops._confirmed_core(self.project, "tarea")
        self.assertFalse(turn_a["success"])
        self.assertEqual(turn_a["error_type"], "denied_by_policy")
        self.assertEqual(turn_a["error_class"], "approval")

    def test_default_executor_uses_python_loop_on_run_without_orchestrator(self) -> None:
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "default"), "python")
        op = self.store.create("run", self.ws_project, OWNER, GROUP, 10, instruction="ejecuta")
        approved = self.store.approve(op["id"], OWNER, GROUP, 10)
        self.store.execute(approved, lambda call: ok_result())
        # Set running state to test default_executor
        with self.store._lock():
            d = self.store._read()
            d["operations"][op["id"]]["status"] = "running"
            d["approved"][op["id"]] = telegram_ops._digest(d["operations"][op["id"]])
            util.atomic_write_json(self.store.path, d)

        op_running = self.store.get(op["id"])
        op_running["auto_fix_motion"] = True
        fake_turn = {"success": True, "summary": "Ejecutado con python", "error_type": None,
                     "error_class": None, "run_id": "r1", "provider": "python"}

        with mock.patch("hefesto.telegram_ops._confirmed_core", return_value=fake_turn) as mock_core:
            res = telegram_ops.default_executor(op_running)

        self.assertTrue(res["ok"])
        mock_core.assert_called_once_with(self.project, "ejecuta", auto_fix_motion=True)

    def test_default_executor_propagates_motion_authorized(self) -> None:
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "default"), "python")
        op = self.store.create("run", self.ws_project, OWNER, GROUP, 10, instruction="ejecuta")
        approved = self.store.approve(op["id"], OWNER, GROUP, 10)
        self.store.execute(approved, lambda call: ok_result())
        with self.store._lock():
            data = self.store._read()
            data["operations"][op["id"]]["status"] = "running"
            data["approved"][op["id"]] = telegram_ops._digest(data["operations"][op["id"]])
            util.atomic_write_json(self.store.path, data)
        op_running = self.store.get(op["id"])
        op_running["motion_authorized"] = True
        fake_turn = {"success": True, "summary": "Ejecutado", "error_type": None,
                     "error_class": None, "run_id": "r1", "provider": "python"}
        with mock.patch("hefesto.telegram_ops._confirmed_core", return_value=fake_turn) as mock_core:
            telegram_ops.default_executor(op_running)
        self.assertTrue(mock_core.call_args.kwargs["motion_authorized"])

    def test_default_executor_propagates_eligible_tasks(self) -> None:
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "default"), "python")
        op = self.store.create("run", self.ws_project, OWNER, GROUP, 10, instruction="ejecuta")
        approved = self.store.approve(op["id"], OWNER, GROUP, 10)
        self.store.execute(approved, lambda call: ok_result())
        with self.store._lock():
            data = self.store._read()
            data["operations"][op["id"]]["status"] = "running"
            data["operations"][op["id"]]["eligible_tasks"] = ["TASK-102"]
            data["approved"][op["id"]] = telegram_ops._digest(data["operations"][op["id"]])
            util.atomic_write_json(self.store.path, data)
        op_running = self.store.get(op["id"])
        fake_turn = {"success": True, "summary": "Ejecutado", "error_type": None,
                     "error_class": None, "run_id": "r1", "provider": "python"}
        with mock.patch("hefesto.telegram_ops._confirmed_core", return_value=fake_turn) as mock_core:
            telegram_ops.default_executor(op_running)
        self.assertEqual(mock_core.call_args.kwargs["eligible_tasks"], ["TASK-102"])

    def test_animation_approval_tasks_are_deferred_without_running_executor(self) -> None:
        for marker in (" ", "~"):
            with self.subTest(marker=marker):
                (self.project / ".hefesto" / "ROADMAP.md").write_text(
                    "# ROADMAP\n\n## Fase 1 — Web\n"
                    f"- [{marker}] TASK-101: Portada\n"
                    "  - verify: `true`\n  - role: visual\n  - size: S\n"
                    "  - kind: web\n  - files: web/index.html\n"
                    "  - requires_approval: animation\n", encoding="utf-8")
                git(self.project, "add", ".hefesto/ROADMAP.md")
                git(self.project, "commit", "-q", "-m", f"roadmap {marker!r}")
                op = self.store.create("auto", self.ws_project, OWNER, GROUP, 10,
                                       instruction="TASK-101", confirmed_brief="actualiza el sitio de forma estática")
                approved = self.store.approve(op["id"], OWNER, GROUP, 10)
                executor = mock.Mock(return_value=ok_result())
                saved = self.store.execute(approved, executor)
                result = saved["result"]
                self.assertIn("Autorizar animaciones y movimiento en: TASK-101", result["summary"])
                executor.assert_not_called()
                self.assertTrue(any(item["action"] == "auto" and item["status"] == "pending"
                                    and item["scope"].get("confirmed_brief", "").startswith(
                                        "Autorizar animaciones y movimiento en:")
                                    for item in self.store.list()))

    def test_confirmed_motion_request_marks_run_as_authorized(self) -> None:
        roadmap_path = self.project / ".hefesto" / "ROADMAP.md"
        roadmap_path.write_text(
            "# ROADMAP\n\n## Fase 1 — Web\n- [ ] TASK-101: Portada\n"
            "  - verify: `python -m unittest`\n  - role: visual\n  - size: S\n"
            "  - kind: web\n  - files: web/index.html\n", encoding="utf-8")
        git(self.project, "add", ".hefesto/ROADMAP.md")
        git(self.project, "commit", "-q", "-m", "roadmap motion")
        op = self.store.create("auto", self.ws_project, OWNER, GROUP, 10,
                               instruction="TASK-101", confirmed_brief="añade animaciones suaves")
        approved = self.store.approve(op["id"], OWNER, GROUP, 10)
        calls: list[dict] = []

        def execute(call: dict) -> dict:
            calls.append(call)
            if call["action"] == "run":
                roadmap.set_marker(roadmap_path, "TASK-101", "x")
            return ok_result()

        with mock.patch("hefesto.telegram_ops.trust.status", return_value="trusted"):
            saved = self.store.execute(approved, execute)
        self.assertEqual(saved["status"], "done", saved.get("result"))
        self.assertTrue(calls, saved)
        run_call = next((call for call in calls if call["action"] == "run"), saved)
        self.assertIs(run_call.get("motion_authorized"), True)

    def test_default_executor_uses_subprocess_loop_when_orchestrator_is_auto(self) -> None:
        config.set_setting(config.project_settings_path(self.project), ("orchestrator", "default"), "auto")
        op = self.store.create("run", self.ws_project, OWNER, GROUP, 10, instruction="ejecuta")
        approved = self.store.approve(op["id"], OWNER, GROUP, 10)
        self.store.execute(approved, lambda call: ok_result())
        with self.store._lock():
            d = self.store._read()
            d["operations"][op["id"]]["status"] = "running"
            d["approved"][op["id"]] = telegram_ops._digest(d["operations"][op["id"]])
            util.atomic_write_json(self.store.path, d)

        op_running = self.store.get(op["id"])
        called_cmd: list[str] = []
        real_run = subprocess.run

        def fake_run(cmd, *a, **kw):
            if cmd and cmd[0] == sys.executable:
                called_cmd.extend(cmd)
                return subprocess.CompletedProcess(cmd, 0, "Loop finalizado", "")
            return real_run(cmd, *a, **kw)

        with mock.patch("subprocess.run", side_effect=fake_run):
            res = telegram_ops.default_executor(op_running)

        self.assertTrue(res["ok"])
        self.assertIn("-C", called_cmd)
        self.assertIn("loop", called_cmd)
