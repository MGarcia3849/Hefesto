"""`hefesto loop`: ciclo headless conducido por un orquestador (Claude, Codex o Gemini) con relevo automático.

Cada iteración entrega al orquestador el paso `next` del protocolo; el orquestador trabaja solo a través
de la CLI `hefesto`, así que si se queda sin cuota a mitad, la siguiente iteración la retoma otro
(`--orchestrator auto`) desde `hefesto resume`, sin perder estado ni sumar intentos.
"""

from __future__ import annotations

import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from hefesto import adapters, config, log, progress, providers, quota, roadmap, router, state, sync
from hefesto.adapters.base import Call
from hefesto.util import (
    EXIT_BLOCKED,
    EXIT_INPUT,
    EXIT_OK,
    EXIT_UNAVAILABLE,
    HefestoError,
    now_iso,
    parse_iso,
    read_jsonl,
    utcnow,
)
from hefesto.workflow import new_run_id


def _task_requests_motion(task: roadmap.Task) -> bool:
    text = f"{task.title}\n{task.accept or ''}"
    words = r"(?:animaci[oó]n(?:es)?|efectos?|transici[oó]n(?:es)?|movimiento|confeti|motion|vídeo|video|3d)"
    return bool(re.search(r"(?i)\b" + words + r"\b", text) and not re.search(
        r"(?i)\b(?:sin|evita(?:r)?|quita(?:r)?|elimina(?:r)?|no\s+(?:a[nñ]adas?|incluyas?|uses?|quiero))"
        r"\s+(?:(?:las?|los?|ning[uú]n(?:a|os|as)?|nuev[oa]s?)\s+)?" + words + r"\b", text))

AUTONOMY = """

---
**Modo autónomo (`hefesto loop`).** No hay ningún humano en esta sesión:
- Completa el ciclo de **una sola tarea** y termina. No empieces otra.
- Para leer ficheros usa las herramientas Read, Grep y Glob. En la terminal, un comando por llamada, sin cd encadenado ni tuberías cuando no hagan falta.
- No ejecutes `hefesto trust`, `unblock`, `finish` ni nada que pida confirmación; si hace falta, deja una nota y termina.
- Si `hefesto run` sale con 3 (sin cuota en el rol), `hefesto note "pausa: sin cuota"` y termina.
"""
WAIT_POLL_SECONDS = 5.0
STALL_LIMIT = 2
_sleep = time.sleep
_MAX_TRANSIENT_RETRIES = 2


@dataclass
class LoopResult:
    code: int
    message: str
    completed: int
    iterations: int


def stop_path(project: Path) -> Path:
    return project / ".hefesto" / "STOP"


def request_stop(project: Path) -> Path:
    path = stop_path(project)
    path.write_text(f"STOP solicitado {now_iso()}\n", encoding="utf-8")
    return path


def _done_count(project: Path) -> int:
    return sum(1 for t in roadmap.load_valid(project).tasks if t.marker == "x")


def _fingerprint(project: Path) -> tuple[object, ...]:
    data = state.load(project)
    notes = len(read_jsonl(progress.progress_path(project)))
    return (data["status"], data.get("current_task_id"), data["attempts"], data.get("review") is not None,
            _done_count(project), notes)


def _next_eligible_task(rm: roadmap.Roadmap, eligible_tasks: list[str] | None) -> tuple[roadmap.Task | None, str]:
    if eligible_tasks is None:
        return roadmap.next_task(rm)
    eligible = set(eligible_tasks)
    for task in rm.tasks:
        if task.marker == " " and task.id in eligible and not roadmap.dependencies_done(rm, task):
            return task, "ok"
    return None, "sin tareas elegibles pendientes"


def _pending_role(project: Path, eligible_tasks: list[str] | None = None) -> tuple[str | None, str]:
    """Rol que toca ahora (o None si no hay trabajo) y el motivo."""
    data = state.load(project)
    if data["status"] == "BLOCKED_NEED_ARCHITECT_REVIEW":
        return None, f"{data['current_task_id']} bloqueada: se necesita `hefesto unblock`"
    if data["status"] == "IN_PROGRESS":
        if eligible_tasks is not None and data.get("current_task_id") not in eligible_tasks:
            return None, f"tarea en curso {data.get('current_task_id')} fuera de eligible_tasks"
        return str(data.get("active_role") or "runner"), ""
    task, reason = _next_eligible_task(roadmap.load_valid(project), eligible_tasks)
    return (task.role, "") if task else (None, reason)


def _current_or_next_task(project: Path, eligible_tasks: list[str] | None = None) -> roadmap.Task | None:
    data = state.load(project)
    rm = roadmap.load_valid(project)
    if data["status"] == "IN_PROGRESS":
        return rm.get(data.get("current_task_id") or "")
    return _next_eligible_task(rm, eligible_tasks)[0]


def _deploy_can_wait(report: object, role: str | None) -> bool:
    """Una entrega con el PR hecho y solo el despliegue pendiente no detiene el loop si quedan tareas."""
    return bool(getattr(report, "code", 0)) and getattr(report, "steps", {}).get("pr") == "done" and role is not None


def _needs_llm(cfg: config.Config, task: roadmap.Task | None) -> str | None:
    """Motivo por el que el orquestador python cede esta tarea a un LLM (o None).

    Python coordina lo mecánico; las tareas de interfaz (design pass) y las grandes (hay que dividirlas
    en `plan`) necesitan razonar y se las lleva el primer LLM disponible de `orchestrator.use`."""
    if task is None:
        return None
    kinds = cfg.get("orchestrator", "llm_for_kinds", default=[]) or []
    sizes = cfg.get("orchestrator", "llm_for_sizes", default=[]) or []
    if task.kind in kinds:
        return f"kind {task.kind}"
    size = str(task.fields.get("size", "")).strip()
    if size and size in sizes:
        return f"size {size}"
    return None


def _choose_llm(cfg: config.Config) -> tuple[str, str] | None:
    """Primer orquestador LLM disponible de `orchestrator.use`, saltando `python`.

    Gemini con `agy` no sirve de orquestador: no lee la instrucción por stdin y en headless no puede ejecutar
    comandos (`hefesto start/run/done`); se queda pidiendo el paquete y el loop se atasca."""
    for entry in cfg.get("orchestrator", "use", default=[]) or []:
        name = providers.split_entry(entry)[0]
        if name == "gemini" and _gemini_is_agy(cfg):
            continue
        if name != "python" and providers.available(cfg, name, model=providers.entry_model(cfg, entry))[0]:
            return name, entry
    return None


def _gemini_is_agy(cfg: config.Config) -> bool:
    try:
        adapter = adapters.get(cfg, "gemini")
        binary = adapter.binary()
        return bool(binary) and adapter.is_agy(binary)
    except Exception:
        return False


def _choose(cfg: config.Config, requested: str) -> tuple[str, str] | None:
    entries = cfg.get("orchestrator", "use", default=[]) or []
    if requested != "auto":
        if requested == "python":
            return "python", "python"
        candidates = [e for e in entries if providers.split_entry(e)[0] == requested] or [requested]
        for entry in candidates:
            name = providers.split_entry(entry)[0]
            if name == "python":
                return "python", entry
            if providers.available(cfg, requested, model=providers.entry_model(cfg, entry))[0]:
                return requested, entry
        return None
    for entry in entries:
        name = providers.split_entry(entry)[0]
        if name == "python":
            return "python", entry
        if providers.available(cfg, name, model=providers.entry_model(cfg, entry))[0]:
            return name, entry
    return None


def _sleep_until(project: Path, until: str | None) -> bool:
    """Duerme hasta `until` comprobando STOP. False si no hay hora conocida o se pidió parar."""
    if not until:
        return False
    target = parse_iso(until)
    while utcnow() < target:
        if stop_path(project).exists():
            return False
        time.sleep(min(WAIT_POLL_SECONDS, max(0.05, (target - utcnow()).total_seconds())))
    return True


def _earliest_orchestrator_cooldown(cfg: config.Config, requested: str) -> str | None:
    entries = cfg.get("orchestrator", "use", default=[]) or []
    if requested == "auto":
        candidates = [(providers.split_entry(e)[0], providers.entry_model(cfg, e)) for e in entries
                      if providers.split_entry(e)[0] != "python"]
    else:
        if requested == "python":
            return None
        candidates = [(requested, providers.entry_model(cfg, e)) for e in entries
                      if providers.split_entry(e)[0] == requested] or [(requested, None)]
    times = [quota.provider_state(name, model=model).get("cooldown_until") for name, model in candidates]
    valid = [t for t in times if t]
    return min(valid) if valid else None


def _run_deterministic_step(
    project: Path, cfg: config.Config, loop_id: str, max_turns: int | None = None,
    auto_fix_motion: bool = False, motion_authorized: bool = False,
    eligible_tasks: list[str] | None = None,
) -> LoopResult:
    from hefesto import acceptance, evidence, trust, workflow
    from hefesto.util import atomic_write_json

    if stop_path(project).exists():
        return LoopResult(EXIT_OK, "Parado por .hefesto/STOP (bórralo para volver a lanzar el loop).", 0, 0)

    data = state.load(project)
    rm = roadmap.load_valid(project)

    if data["status"] == "IN_PROGRESS":
        task_id = data["current_task_id"]
        if eligible_tasks is not None and task_id not in eligible_tasks:
            return LoopResult(EXIT_BLOCKED, f"La tarea en curso {task_id} no esta entre las tareas elegibles.", 0, 0)
        task = rm.get(task_id)
        if task is None:
            return LoopResult(EXIT_BLOCKED, f"Tarea {task_id} no encontrada en ROADMAP.", 0, 0)
    elif data["status"] == "BLOCKED_NEED_ARCHITECT_REVIEW":
        return LoopResult(EXIT_BLOCKED, "Circuit breaker: tarea bloqueada; se necesita intervención humana.", 0, 0)
    else:
        task, reason = _next_eligible_task(rm, eligible_tasks)
        if task is None:
            code = EXIT_BLOCKED if "bloqueada" in reason else EXIT_OK
            return LoopResult(code, f"Sin trabajo: {reason}.", 0, 0)
        try:
            data = workflow.start(project, task.id)
        except HefestoError as exc:
            return LoopResult(exc.code, str(exc), 0, 0)
        task_id = task.id

    workdir = Path(data.get("workdir") or project)

    review_rec = data.get("review")
    review_passed = (
        isinstance(review_rec, dict)
        and review_rec.get("verdict") == "pass"
        and review_rec.get("attempt") == data.get("attempts")
    )

    if not review_passed:
        runs = acceptance.runs_for_task(project, data.get("run_id"))
        author_runs = [r for r in runs if r.get("role") in acceptance.AUTHOR_ROLES and r.get("success")]
        last_failure = data.get("last_failure") or {}
        prev_author_count = int(last_failure.get("author_runs", 0))
        need_implementation = len(author_runs) <= prev_author_count

        if need_implementation:
            role = str(data.get("active_role") or task.role)
            from hefesto import approval
            task_auto_fix = bool(auto_fix_motion and task.kind in approval.KINDS
                                 and not _task_requests_motion(task))
            instruction = f"Implementa {task.id}: {task.title}."
            if task.accept:
                instruction += f"\n\nCriterios de aceptación:\n{task.accept}"
            if task.files:
                instruction += f"\n\nFicheros permitidos:\n{', '.join(task.files)}"
            if data.get("last_error"):
                instruction += f"\n\nError previo a corregir:\n{data['last_error']}"

            if motion_authorized and task.kind in approval.KINDS:
                outcome = router.run(project, role, instruction, task_id=task.id, motion_authorized=True)
            elif task_auto_fix:
                outcome = router.run(project, role, instruction, task_id=task.id, auto_fix_motion=True)
            else:
                outcome = router.run(project, role, instruction, task_id=task.id)
            res = outcome.result

            if (outcome.code not in (EXIT_UNAVAILABLE, EXIT_BLOCKED) and res is not None
                    and not res.success and (res.error_type == "timeout" or res.error_class == "transient")):
                backoff = float(cfg.get("limits", "retry_backoff_seconds", default=5) or 5)
                for retry_num in range(1, _MAX_TRANSIENT_RETRIES + 1):
                    if stop_path(project).exists():
                        return LoopResult(EXIT_OK, "Parado por .hefesto/STOP (bórralo para volver a lanzar el loop).", 0, 0)
                    _sleep(min(backoff * retry_num, 5))
                    if stop_path(project).exists():
                        return LoopResult(EXIT_OK, "Parado por .hefesto/STOP (bórralo para volver a lanzar el loop).", 0, 0)
                    if motion_authorized and task.kind in approval.KINDS:
                        outcome = router.run(project, role, instruction, task_id=task.id, motion_authorized=True)
                    elif task_auto_fix:
                        outcome = router.run(project, role, instruction, task_id=task.id, auto_fix_motion=True)
                    else:
                        outcome = router.run(project, role, instruction, task_id=task.id)
                    res = outcome.result
                    if (outcome.code in (EXIT_UNAVAILABLE, EXIT_BLOCKED) or res is None or res.success
                            or not (res.error_type == "timeout" or res.error_class == "transient")):
                        break

            if outcome.code == EXIT_UNAVAILABLE or (res and res.error_type in ("quota", "rate_limit")):
                return LoopResult(EXIT_UNAVAILABLE, res.summary if res else f"Pausa: ningún proveedor del rol `{role}` tiene cuota.", 0, 0)
            if outcome.code == EXIT_BLOCKED or (res and (res.error_type in ("denied_by_policy", "auth") or res.error_class in ("setup", "approval"))):
                return LoopResult(EXIT_BLOCKED, res.summary if res else "Bloqueado por política o permisos.", 0, 0)
            if not res or not res.success:
                reason = res.summary if res else "Fallo en la ejecución del rol"
                code, next_role = workflow.register_failure(project, task.id, reason, source="fail")
                if code == EXIT_BLOCKED or state.load(project)["status"] == "BLOCKED_NEED_ARCHITECT_REVIEW":
                    return LoopResult(EXIT_BLOCKED, "Circuit breaker: tarea bloqueada; se necesita intervención humana.", 0, 0)
                return LoopResult(EXIT_INPUT, f"Fallo en {role}. Rol del siguiente intento: {next_role}", 0, 0)

            data = state.load(project)
            workdir = Path(data.get("workdir") or project)

        if stop_path(project).exists():
            return LoopResult(EXIT_OK, "Parado por .hefesto/STOP (bórralo para volver a lanzar el loop).", 0, 0)

        trusted = trust.status(project, task)
        if trusted != "trusted":
            auto_safe = bool(cfg.get("trust", "auto_safe", default=True))
            extra = cfg.get("trust", "extra_safe_prefixes", default=[])
            if auto_safe and trust.is_safe_verify(task.verify, extra_prefixes=extra):
                tdata = trust.load(project)
                tdata.setdefault("verify", {})[task.id] = {
                    "sha256": trust.verify_hash(task.verify),
                    "approved_at": now_iso(),
                    "auto": True,
                }
                atomic_write_json(trust.trust_path(project), tdata)
                trusted = "trusted"
            else:
                return LoopResult(EXIT_BLOCKED, f"El verify de {task.id} requiere aprobación humana (`hefesto trust`).", 0, 0)

        timeout = int(cfg.get("limits", "verify_timeout_seconds", default=cfg.get("limits", "timeout_seconds", default=300)))
        from hefesto import diagnose
        infra_left = int(cfg.get("diagnose", "infra_retries", default=1))
        while True:
            v_res = evidence.run_verify(project, workdir, task.id, task.verify, timeout, label=f"a{data['attempts'] + 1}")
            if v_res.exit_code == 0:
                break
            cls, note = diagnose.analyze_verify(project, cfg, task, workdir, data.get("task_base"), v_res.output,
                                                v_res.exit_code, v_res.summary, use_model=False)
            if cls.kind == diagnose.TRANSIENT and infra_left > 0:
                infra_left -= 1
                log.event(project, "diagnose", f"{task.id}: {cls.reason}; se repite el verify sin gastar intento")
                _sleep(min(float(cfg.get("limits", "retry_backoff_seconds", default=5) or 5), 5))
                continue
            break
        if v_res.exit_code != 0:
            if cls.kind == diagnose.ENV:
                return LoopResult(EXIT_BLOCKED, diagnose.env_message(task.id, cls), 0, 0)
            cls, note = diagnose.analyze_verify(project, cfg, task, workdir, data.get("task_base"), v_res.output,
                                                v_res.exit_code, v_res.summary)
            code, next_role = workflow.register_failure(
                project, task.id, diagnose.failure_reason(v_res.exit_code, v_res.summary, cls, note), source="verify")
            if code == EXIT_BLOCKED or state.load(project)["status"] == "BLOCKED_NEED_ARCHITECT_REVIEW":
                return LoopResult(EXIT_BLOCKED, "Circuit breaker: tarea bloqueada; se necesita intervención humana.", 0, 0)
            return LoopResult(EXIT_INPUT, f"verify en rojo (exit {v_res.exit_code}). Rol del siguiente intento: {next_role}", 0, 0)

        changed = acceptance.code_changes(workdir, data.get("task_base"))
        if changed:
            review_rec = state.load(project).get("review")
            review_passed = (
                isinstance(review_rec, dict)
                and review_rec.get("verdict") == "pass"
                and review_rec.get("attempt") == state.load(project)["attempts"]
            )
            if not review_passed:
                if stop_path(project).exists():
                    return LoopResult(EXIT_OK, "Parado por .hefesto/STOP (bórralo para volver a lanzar el loop).", 0, 0)

                reviewer_instruction = (
                    f"Revisa en solo lectura {task.id}: {task.title}. Accept: {task.accept or ''}. "
                    "No modifiques ficheros ni ejecutes review, done, finish, push o deploy. "
                    "No uses herramientas de shell ni Bash, no crees artefactos ni plan.md. "
                    "Comprueba el diff y los criterios de aceptación. "
                    "Incluye una sola vez una línea propia con VEREDICTO: pass o VEREDICTO: fail."
                )
                r_outcome = router.run(project, "reviewer", reviewer_instruction, task_id=task.id)
                r_res = r_outcome.result

                if r_outcome.code == EXIT_UNAVAILABLE or (r_res and r_res.error_type in ("quota", "rate_limit")):
                    return LoopResult(EXIT_UNAVAILABLE, "Pausa: ningún revisor disponible con cuota.", 0, 0)
                if r_outcome.code == EXIT_BLOCKED or (r_res and (r_res.error_type in ("denied_by_policy", "auth") or r_res.error_class in ("setup", "approval"))):
                    return LoopResult(EXIT_BLOCKED, r_res.summary if r_res else "Bloqueado por política o permisos.", 0, 0)

                summary = r_res.summary if r_res else ""
                full_text = (getattr(r_res, "text", "") or getattr(r_res, "summary", "") or "") if r_res else ""
                unique_verdicts = {
                    v.lower() for v in re.findall(
                        r'(?im)^\s*VEREDICTO:\s*(pass|fail)\s*$', re.sub(r'[*`]', '', full_text)
                    )
                }
                verdict = next(iter(unique_verdicts)) if len(unique_verdicts) == 1 else "fail"
                run_id = r_outcome.run_id

                try:
                    r_code, r_msg = acceptance.review(
                        project, task.id, verdict, notes=(summary or full_text)[:500], run_id=run_id,
                        reviewer_flag=None, author_flags=[]
                    )
                except HefestoError as exc:
                    if exc.code == EXIT_BLOCKED:
                        return LoopResult(EXIT_BLOCKED, str(exc), 0, 0)
                    r_code, r_msg = exc.code, str(exc)

                if verdict != "pass" or r_code != EXIT_OK:
                    if state.load(project)["status"] == "BLOCKED_NEED_ARCHITECT_REVIEW":
                        return LoopResult(EXIT_BLOCKED, "Circuit breaker: tarea bloqueada; se necesita intervención humana.", 0, 0)
                    return LoopResult(EXIT_INPUT, f"Revisión negativa registrada: {r_msg}", 0, 0)

    if stop_path(project).exists():
        return LoopResult(EXIT_OK, "Parado por .hefesto/STOP (bórralo para volver a lanzar el loop).", 0, 0)

    try:
        d_code, d_msg = acceptance.done(project, task.id)
        if d_code != EXIT_OK:
            if d_code == EXIT_BLOCKED or state.load(project)["status"] == "BLOCKED_NEED_ARCHITECT_REVIEW":
                return LoopResult(EXIT_BLOCKED, d_msg, 0, 0)
            return LoopResult(d_code, d_msg, 0, 0)
        return LoopResult(EXIT_OK, d_msg, 1, 0)
    except HefestoError as exc:
        return LoopResult(exc.code, str(exc), 0, 0)


def run(project: Path, orchestrator: str | None, max_tasks: int | None, max_turns: int | None,
        wait: bool, auto_fix_motion: bool = False, motion_authorized: bool = False,
        eligible_tasks: list[str] | None = None) -> LoopResult:
    cfg = config.load(project)
    requested = orchestrator or str(cfg.get("orchestrator", "default"))
    max_tasks = max_tasks or int(cfg.get("limits", "max_tasks_per_loop"))
    max_turns = max_turns or int(cfg.get("limits", "max_turns_per_task"))
    max_iterations = max_tasks * (int(cfg.get("limits", "max_attempts")) + 3)
    loop_id = new_run_id()
    quota.start_loop(loop_id)
    completed = iterations = stalls = 0
    delivered_this_run: set[str] = set()
    prompt = sync.render_prompt("next") + AUTONOMY
    log.event(project, "loop", f"loop {loop_id} iniciado", orchestrator=requested, max_tasks=max_tasks)
    try:
        while True:
            if stop_path(project).exists():
                return LoopResult(EXIT_OK, "Parado por .hefesto/STOP (bórralo para volver a lanzar el loop).",
                                  completed, iterations)
            cfg = config.load(project)
            role, reason = _pending_role(project, eligible_tasks=eligible_tasks)
            # Deliver a closed phase before moving on to a later pending phase. Delivery is opt-in
            # through persisted, project-local human authorization. A completed record is left
            # alone so a subsequent loop can continue with the next phase.
            from hefesto import delivery
            phase_slugs = list((state.load(project).get("phases") or {}).keys())
            for phase_slug in phase_slugs:
                if phase_slug in delivered_this_run:
                    continue
                closure = delivery.phase_closure(project, phase_slug)
                if not closure.ready or not delivery.is_authorized(project, "pr"):
                    continue
                if delivery.already_integrated(project, closure.branch):
                    delivered_this_run.add(phase_slug)
                    continue
                record_path = delivery.record_path(project, closure.slug)
                record = delivery._read_record(record_path, closure)
                steps = record["steps"]
                target = delivery.load_target(project)
                delivered = steps["pr"].get("status") == "done" and (
                    steps["deploy"].get("status") == "done" or
                    (target is None and steps["deploy"].get("status") == "skipped")
                )
                if not delivered:
                    try:
                        report = delivery.deliver(project, phase_slug)
                    except HefestoError as exc:
                        return LoopResult(exc.code, str(exc), completed, iterations)
                    summary = f"Entrega de fase {closure.slug}: " + ", ".join(
                        f"{key}={value}" for key, value in report.steps.items())
                    if _deploy_can_wait(report, role):
                        # PR hecho y solo falta desplegar: no bloquea las tareas que quedan (p. ej. el despliegue
                        # exige el checkout de esa fase y ahora se trabaja en otra). Se avisa y se sigue.
                        log.event(project, "loop", f"{summary}; despliegue pendiente, el loop sigue con las tareas")
                        print(f"Aviso: {summary}. Despliégala con `hefesto deliver run {closure.slug}` "
                              "cuando su rama esté en la carpeta del proyecto.", file=sys.stderr)
                        delivered_this_run.add(phase_slug)
                        continue
                    if report.code:
                        return LoopResult(report.code, summary, completed, iterations)
                    delivered_this_run.add(phase_slug)
                    continue
            if completed >= max_tasks:
                return LoopResult(EXIT_OK, f"Tope de {max_tasks} tareas alcanzado.", completed, iterations)
            if role is None:
                code = EXIT_BLOCKED if "bloqueada" in reason or "fuera de eligible_tasks" in reason else EXIT_OK
                return LoopResult(code, f"Sin trabajo: {reason}.", completed, iterations)
            if not any(h.outcome.startswith("elegido") for h in router.plan_route(cfg, role, project=project)):
                when = router.earliest_cooldown(cfg, role)
                if wait and _sleep_until(project, when):
                    continue
                return LoopResult(EXIT_UNAVAILABLE, f"Pausa: ningún proveedor del rol `{role}` tiene cuota. "
                                  f"Vuelve a haber hacia {when or 'desconocido'}.", completed, iterations)
            use_python = False
            if requested == "python":
                use_python = True
            else:
                chosen = _choose(cfg, requested)
                if chosen is not None and chosen[0] == "python":
                    use_python = True
                elif requested == "auto" and chosen is None:
                    use_python = True
                elif chosen is None:
                    when = _earliest_orchestrator_cooldown(cfg, requested)
                    if wait and _sleep_until(project, when):
                        continue
                    return LoopResult(EXIT_UNAVAILABLE, f"Pausa: ningún orquestador disponible ({requested}). "
                                      f"Vuelve a haber hacia {when or 'desconocido'}.", completed, iterations)

            hybrid_llm: tuple[str, str] | None = None
            if use_python:
                why = _needs_llm(cfg, _current_or_next_task(project, eligible_tasks))
                if why:
                    hybrid_llm = _choose_llm(cfg)
                    if hybrid_llm:
                        use_python = False
                        log.event(project, "loop", f"python cede la tarea a {hybrid_llm[1]} ({why})")
                    else:
                        log.event(project, "loop", f"sin orquestador LLM disponible para {why}; sigue python")

            iterations += 1
            if iterations > max_iterations:
                return LoopResult(EXIT_INPUT, "Tope de iteraciones alcanzado sin completar las tareas.",
                                  completed, iterations)
            before_done = _done_count(project)

            if use_python:
                before_fp = _fingerprint(project)
                step_res = _run_deterministic_step(project, cfg, loop_id, max_turns=max_turns,
                                                   auto_fix_motion=auto_fix_motion,
                                                   motion_authorized=motion_authorized,
                                                   eligible_tasks=eligible_tasks)
                log.record(project, "loop", {"loop_id": loop_id, "iteration": iterations, "orchestrator": "python",
                                             "run_id": new_run_id(), "success": step_res.code == EXIT_OK,
                                             "error_type": "quota" if step_res.code == EXIT_UNAVAILABLE else None,
                                             "error_class": "approval" if step_res.code == EXIT_BLOCKED else None,
                                             "summary": step_res.message[:300]})
                if step_res.code == EXIT_UNAVAILABLE:
                    when = router.earliest_cooldown(cfg, role)
                    if wait and _sleep_until(project, when):
                        continue
                    return LoopResult(EXIT_UNAVAILABLE, step_res.message, completed, iterations)
                if step_res.code == EXIT_BLOCKED:
                    return LoopResult(EXIT_BLOCKED, step_res.message, completed, iterations)
                advanced = max(0, _done_count(project) - before_done)
                completed += advanced
                if step_res.code == EXIT_OK:
                    stalls = 0
                    if completed >= max_tasks:
                        return LoopResult(EXIT_OK, f"Tope de {max_tasks} tareas alcanzado.", completed, iterations)
                    continue
                if state.load(project)["status"] == "BLOCKED_NEED_ARCHITECT_REVIEW":
                    return LoopResult(EXIT_BLOCKED, "Circuit breaker: tarea bloqueada; se necesita intervención humana.",
                                      completed, iterations)
                after_fp = _fingerprint(project)
                if after_fp == before_fp and not advanced:
                    stalls += 1
                else:
                    stalls = 0
                if stalls >= STALL_LIMIT:
                    return LoopResult(EXIT_OK, f"El orquestador python no avanza ({stalls} iteraciones sin cambios). "
                                      f"Última respuesta: {step_res.message}", completed, iterations)
                continue

            name, entry = hybrid_llm or chosen
            run_id = new_run_id()
            call = Call(role="core", prompt=prompt, task_id=None, run_id=run_id,
                        model=providers.split_entry(entry)[1],
                        model_id=providers.model_id(cfg, entry),
                        workdir=project, project=project,
                        timeout=int(cfg.get("limits", "orchestrator_timeout_seconds")), orchestrator=True,
                        max_turns=max_turns, env={"HEFESTO_ORCHESTRATOR": name, "HEFESTO_LOOP_ID": loop_id})
            result = adapters.get(cfg, name).run(call)
            quota.record_call(name)
            from hefesto import tokens
            tokens.record(project, run_id=run_id, provider=name, model=call.model_id, role=tokens.ORCHESTRATOR_ROLE,
                          task_id=state.load(project).get("current_task_id"), success=result.success,
                          error_type=result.error_type, usage=result.usage, duration=result.duration)
            log.record(project, "loop", {"loop_id": loop_id, "iteration": iterations, "orchestrator": name,
                                         "run_id": run_id, "success": result.success, "error_type": result.error_type,
                                         "error_class": result.error_class, "summary": result.summary[:300]})
            untrusted = re.search(r"(?i)Claude no confía en la carpeta|this workspace has not been trusted",
                                  result.summary)
            if result.error_class == "setup" or untrusted:
                from hefesto.adapters.claude import trust_instructions

                message = (trust_instructions(project) if untrusted and '/exit' not in result.summary
                           else result.summary)
                progress.note(project, message, orchestrator=name)
                return LoopResult(EXIT_BLOCKED, message, completed, iterations)
            if result.error_type in ("quota", "rate_limit", "auth"):
                if result.error_type == "auth":
                    quota.mark_auth_error(name, result.summary)
                else:
                    until = quota.cooldown_until(result.reset_hint or result.summary,
                                                 int(cfg.get("quota", "cooldown_default_minutes")))
                    quota.mark_cooldown(name, until, result.error_type, result.summary,
                                        model=providers.entry_model(cfg, entry))
                progress.note(project, f"relevo automático: {name} sin cuota ({result.error_type}); el estado queda "
                                       "para el siguiente orquestador", orchestrator=name)
                if requested != "auto" and not wait and _choose(cfg, requested) is None:
                    return LoopResult(EXIT_UNAVAILABLE, f"{name} se quedó sin cuota; estado guardado para "
                                      "`hefesto resume`.", completed, iterations)
                continue
            if result.success:
                quota.mark_ok(name, model=providers.entry_model(cfg, entry))
            advanced = max(0, _done_count(project) - before_done)
            completed += advanced
            from hefesto.telegram_ops import decision_request

            if decision_request(result.summary):
                return LoopResult(EXIT_OK, result.summary, completed, iterations)
            if state.load(project)["status"] == "BLOCKED_NEED_ARCHITECT_REVIEW":
                return LoopResult(EXIT_BLOCKED, "Circuit breaker: tarea bloqueada; se necesita intervención humana.",
                                  completed, iterations)
            stalls = stalls + 1 if not advanced else 0
            if stalls >= STALL_LIMIT:
                return LoopResult(EXIT_OK, f"El orquestador {name} no avanza ({stalls} iteraciones sin completar tareas). "
                                  f"Última respuesta: {result.summary}", completed, iterations)
        return LoopResult(EXIT_OK, f"Tope de {max_tasks} tareas alcanzado.", completed, iterations)
    except HefestoError as exc:
        return LoopResult(exc.code, str(exc), completed, iterations)
    finally:
        quota.end_loop()
        log.event(project, "loop", f"loop {loop_id} terminado", completed=completed, iterations=iterations)
