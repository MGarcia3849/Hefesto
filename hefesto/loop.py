"""`hefesto loop`: ciclo headless conducido por un orquestador (Claude, Codex o Gemini) con relevo automático.

Cada iteración entrega al orquestador el paso `next` del protocolo; el orquestador trabaja solo a través
de la CLI `hefesto`, así que si se queda sin cuota a mitad, la siguiente iteración la retoma otro
(`--orchestrator auto`) desde `hefesto resume`, sin perder estado ni sumar intentos.
"""

from __future__ import annotations

import re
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


def _pending_role(project: Path) -> tuple[str | None, str]:
    """Rol que toca ahora (o None si no hay trabajo) y el motivo."""
    data = state.load(project)
    if data["status"] == "BLOCKED_NEED_ARCHITECT_REVIEW":
        return None, f"{data['current_task_id']} bloqueada: se necesita `hefesto unblock`"
    if data["status"] == "IN_PROGRESS":
        return str(data.get("active_role") or "runner"), ""
    task, reason = roadmap.next_task(roadmap.load_valid(project))
    return (task.role, "") if task else (None, reason)


def _choose(cfg: config.Config, requested: str) -> tuple[str, str] | None:
    entries = cfg.get("orchestrator", "use", default=[]) or []
    if requested != "auto":
        candidates = [e for e in entries if providers.split_entry(e)[0] == requested] or [requested]
        for entry in candidates:
            if providers.available(cfg, requested, model=providers.entry_model(cfg, entry))[0]:
                return requested, entry
        return None
    for entry in entries:
        name = providers.split_entry(entry)[0]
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
        candidates = [(providers.split_entry(e)[0], providers.entry_model(cfg, e)) for e in entries]
    else:
        candidates = [(requested, providers.entry_model(cfg, e)) for e in entries
                      if providers.split_entry(e)[0] == requested] or [(requested, None)]
    times = [quota.provider_state(name, model=model).get("cooldown_until") for name, model in candidates]
    valid = [t for t in times if t]
    return min(valid) if valid else None


def run(project: Path, orchestrator: str | None, max_tasks: int | None, max_turns: int | None,
        wait: bool) -> LoopResult:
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
            role, reason = _pending_role(project)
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
                    if report.code:
                        return LoopResult(report.code, f"Entrega de fase {closure.slug}: " +
                                          ", ".join(f"{key}={value}" for key, value in report.steps.items()),
                                          completed, iterations)
                    delivered_this_run.add(phase_slug)
                    continue
            if completed >= max_tasks:
                return LoopResult(EXIT_OK, f"Tope de {max_tasks} tareas alcanzado.", completed, iterations)
            if role is None:
                code = EXIT_BLOCKED if "bloqueada" in reason else EXIT_OK
                return LoopResult(code, f"Sin trabajo: {reason}.", completed, iterations)
            if not any(h.outcome == "elegido" for h in router.plan_route(cfg, role)):
                when = router.earliest_cooldown(cfg, role)
                if wait and _sleep_until(project, when):
                    continue
                return LoopResult(EXIT_UNAVAILABLE, f"Pausa: ningún proveedor del rol `{role}` tiene cuota. "
                                  f"Vuelve a haber hacia {when or 'desconocido'}.", completed, iterations)
            chosen = _choose(cfg, requested)
            if chosen is None:
                when = _earliest_orchestrator_cooldown(cfg, requested)
                if wait and _sleep_until(project, when):
                    continue
                return LoopResult(EXIT_UNAVAILABLE, f"Pausa: ningún orquestador disponible ({requested}). "
                                  f"Vuelve a haber hacia {when or 'desconocido'}.", completed, iterations)
            name, entry = chosen
            iterations += 1
            if iterations > max_iterations:
                return LoopResult(EXIT_INPUT, "Tope de iteraciones alcanzado sin completar las tareas.",
                                  completed, iterations)
            before_done = _done_count(project)
            run_id = new_run_id()
            call = Call(role="core", prompt=prompt, task_id=None, run_id=run_id,
                        model=providers.split_entry(entry)[1],
                        model_id=providers.model_id(cfg, entry),
                        workdir=project, project=project,
                        timeout=int(cfg.get("limits", "orchestrator_timeout_seconds")), orchestrator=True,
                        max_turns=max_turns, env={"HEFESTO_ORCHESTRATOR": name, "HEFESTO_LOOP_ID": loop_id})
            result = adapters.get(cfg, name).run(call)
            quota.record_call(name)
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
