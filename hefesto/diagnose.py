"""Diagnóstico entre intentos: primero reglas deterministas (0 tokens), después un modelo ligero.

Cuando un `verify` falla, el siguiente intento no debe recibir el error en bruto:
  1. `classify()` decide con evidencias si es del entorno, transitorio, del código o indeterminado.
     - entorno (falta un comando o una dependencia que el cambio no tocó): no cuenta como intento; se para.
     - transitorio (puerto ocupado, red, timeout): se repite el verify sin llamar a ningún modelo.
     - código o indeterminado: se diagnostica.
  2. `explain()` pide a un modelo ligero (`[diagnose] use`) causa, evidencia, qué no repetir y corrección,
     con el resumen del verify y el diff recortados. Un fallo idéntico reutiliza el diagnóstico anterior.
El nombre de la excepción nunca basta: un `ModuleNotFoundError` es del código si el diff añadió ese import.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from hefesto import adapters, config, gitops, log, providers, quota, roadmap, tokens
from hefesto.adapters.base import Call
from hefesto.guard import redact
from hefesto.util import read_jsonl

ENV, TRANSIENT, CODE, UNKNOWN = "entorno", "transitorio", "codigo", "indeterminado"
NOTE_MAX_CHARS = 900

_MISSING_MODULE = re.compile(r"(?:ModuleNotFoundError|ImportError): No module named ['\"]?([\w.]+)")
_CMD_NOT_FOUND = re.compile(r"(?:^|\s)(?:bash: |sh: |/bin/sh: )?(?:line \d+: )?([\w./-]+): (?:command )?not found", re.M)
_PERMISSION = re.compile(r"(?:PermissionError|EACCES|Permission denied)[^'\"\n]*['\"]?([^'\"\n]*)")
_TRANSIENT = re.compile(r"Address already in use|EADDRINUSE|Connection refused|ECONNREFUSED|"
                        r"Temporary failure in name resolution|Could not resolve host|ETIMEDOUT|"
                        r"Resource temporarily unavailable|Connection reset by peer", re.I)
_CODE = re.compile(r"\b(?:SyntaxError|IndentationError|NameError|TypeError|AttributeError|AssertionError|"
                   r"KeyError|ValueError|IndexError)\b|^FAILED |^FAIL:|^ERROR:|error TS\d+|"
                   r"\d+ failed|Tests? failed", re.M)


@dataclass
class Classification:
    kind: str
    reason: str
    evidence: str = ""


def _diff_text(workdir: Path, base: str | None, max_chars: int) -> str:
    if not base:
        return ""
    try:
        text = gitops.git(workdir, "diff", base, "--", ".", ":(exclude).hefesto", check=False).stdout or ""
    except Exception:
        return ""
    return text[:max_chars]


def _added(diff: str) -> str:
    return "\n".join(line for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++"))


def _local_module(workdir: Path, name: str) -> bool:
    top = name.split(".")[0]
    return (workdir / top).is_dir() or (workdir / f"{top}.py").is_file()


def classify(output: str, exit_code: int, workdir: Path, diff: str, changed: list[str]) -> Classification:
    """Clasificación conservadora: solo `entorno` con evidencia de que el cambio no lo causó."""
    added = _added(diff)
    m = _MISSING_MODULE.search(output)
    if m:
        name = m.group(1)
        top = name.split(".")[0]
        if re.search(rf"^\+\s*(?:import|from)\s+{re.escape(top)}\b", added, re.M) or _local_module(workdir, name):
            return Classification(CODE, f"el cambio importa `{name}`, que no se resuelve", m.group(0))
        return Classification(ENV, f"falta la dependencia `{name}` y el cambio no la introdujo", m.group(0))
    m = _CMD_NOT_FOUND.search(output)
    if exit_code == 127 and m:
        cmd = Path(m.group(1)).name
        if any(cmd in Path(p).name for p in changed):
            return Classification(CODE, f"el comando `{cmd}` es un script que cambió la tarea", m.group(0))
        if shutil.which(cmd) is None:
            return Classification(ENV, f"el comando `{cmd}` no está instalado", m.group(0))
    m = _PERMISSION.search(output)
    if m:
        path = m.group(1).strip()
        if path and any(path.endswith(p) or p in path for p in changed):
            return Classification(CODE, "permiso denegado en un fichero que cambió la tarea", m.group(0))
        if path.startswith("/") and not path.startswith(str(workdir)):
            return Classification(ENV, f"permiso denegado fuera del proyecto ({path})", m.group(0))
        return Classification(UNKNOWN, "permiso denegado sin relación clara con el cambio", m.group(0))
    if exit_code == 124 or _TRANSIENT.search(output):
        match = _TRANSIENT.search(output)
        return Classification(TRANSIENT, "fallo transitorio (red, puerto o timeout)",
                              match.group(0) if match else "timeout")
    m = _CODE.search(output)
    if m:
        return Classification(CODE, "fallo de tests, tipos o sintaxis", m.group(0))
    return Classification(UNKNOWN, "sin patrón conocido")


def _fingerprint(task_id: str, summary: str) -> str:
    """Huella estable del fallo: sin números, rutas temporales ni direcciones, para detectar repeticiones."""
    norm = re.sub(r"0x[0-9a-f]+|\d+(?:\.\d+)?", "N", summary.lower())
    norm = re.sub(r"/tmp/\S+|[a-z]:\\\S+", "TMP", norm)
    return hashlib.sha256(f"{task_id}\n{norm}".encode()).hexdigest()[:16]


def _cached(project: Path, key: str) -> str | None:
    for rec in reversed(read_jsonl(log.logs_dir(project) / "diagnoses.jsonl")):
        if rec.get("key") == key and rec.get("note"):
            return str(rec["note"])
    return None


def _prompt(task: roadmap.Task, cls: Classification, summary: str, diff: str) -> str:
    return (
        "Diagnostica en solo lectura por qué falla el verify de una tarea. No modifiques ficheros ni ejecutes nada.\n"
        f"Tarea {task.id}: {task.title}\nCriterio: {task.accept or '-'}\nVerify: {task.verify}\n"
        f"Clasificación previa: {cls.kind} ({cls.reason})\n\n"
        f"## Salida del verify (final)\n{summary}\n\n## Diff de la tarea (recortado)\n{diff or '(sin diff)'}\n\n"
        "Responde SOLO con estas cuatro líneas, sin preámbulo:\n"
        "CAUSA: <causa raíz en una frase>\nEVIDENCIA: <línea o fichero que lo demuestra>\n"
        "NO REPETIR: <qué enfoque no volver a intentar>\nCORRECCIÓN: <cambio concreto a hacer>"
    )


def _ask_model(project: Path, cfg: config.Config, task: roadmap.Task, prompt: str, workdir: Path) -> str | None:
    """Primer modelo disponible de `[diagnose] use`. Un fallo aquí nunca bloquea el ciclo: devuelve None."""
    timeout = int(cfg.get("diagnose", "timeout_seconds", default=240))
    for entry in cfg.get("diagnose", "use", default=[]) or []:
        provider, model = providers.split_entry(entry)
        model_key = providers.entry_model(cfg, entry)
        if provider not in cfg.approved_providers() or not providers.available(cfg, provider, model=model_key)[0]:
            continue
        from hefesto.workflow import new_run_id

        run_id = new_run_id()
        call = Call(role="challenge", prompt=prompt, task_id=task.id, run_id=run_id,
                    model=model or str(cfg.get("adapters", provider, "model", default="") or ""),
                    model_id=providers.model_id(cfg, entry), workdir=workdir, project=project, timeout=timeout)
        result = adapters.get(cfg, provider).run(call)
        quota.record_call(provider)
        tokens.record(project, run_id=run_id, provider=provider, model=call.model_id, role="diagnose",
                      task_id=task.id, success=result.success, error_type=result.error_type,
                      usage=result.usage, duration=result.duration)
        if result.error_type in ("quota", "rate_limit"):
            default = int(cfg.get("quota", "cooldown_default_minutes"))
            until = quota.cooldown_until(result.reset_hint or result.summary, default)
            quota.mark_cooldown(provider, until, result.error_type, result.summary, model=model_key)
            continue
        if result.success and "CAUSA:" in result.summary:
            start = result.summary.index("CAUSA:")
            return redact(result.summary[start:].strip())[:NOTE_MAX_CHARS]
    return None


def analyze_verify(project: Path, cfg: config.Config, task: roadmap.Task, workdir: Path, base: str | None,
                   output: str, exit_code: int, summary: str, use_model: bool = True) -> tuple[Classification, str]:
    """Clasifica el fallo y, si es del código o indeterminado, devuelve una nota de diagnóstico (o "")."""
    diff = _diff_text(workdir, base, int(cfg.get("diagnose", "max_diff_chars", default=6000)))
    changed = [p for p in gitops.changed_paths(workdir, base) if not p.startswith(".hefesto")] if base else []
    cls = classify(output, exit_code, workdir, diff, changed)
    note = ""
    if cls.kind in (CODE, UNKNOWN) and cfg.get("diagnose", "enabled", default=True) and use_model:
        key = _fingerprint(task.id, summary)
        cached = _cached(project, key)
        if cached:
            note = cached + "\n(diagnóstico reutilizado: el mismo fallo ya se vio)"
        else:
            max_summary = int(cfg.get("diagnose", "max_summary_chars", default=3000))
            fresh = _ask_model(project, cfg, task, _prompt(task, cls, summary[-max_summary:], diff), workdir)
            if fresh:
                note = fresh
                log.record(project, "diagnoses", {"key": key, "task_id": task.id, "kind": cls.kind, "note": fresh})
    log.record(project, "classifications", {"task_id": task.id, "kind": cls.kind, "reason": cls.reason,
                                            "evidence": redact(cls.evidence)[:300], "diagnosed": bool(note)})
    return cls, note


def failure_reason(exit_code: int, summary: str, cls: Classification, note: str) -> str:
    """Texto de `last_error`: el diagnóstico primero (es lo que necesita el siguiente intento) y luego la salida."""
    head = f"verify salió con {exit_code} [{cls.kind}: {cls.reason}]"
    if note:
        return f"{head}\n\nDIAGNÓSTICO\n{note}\n\nSALIDA DEL VERIFY\n{summary}"
    return f"{head}:\n{summary}"


def env_message(task_id: str, cls: Classification) -> str:
    return (f"Fallo de entorno en el verify de {task_id} (no cuenta como intento): {cls.reason}. "
            f"Evidencia: {redact(cls.evidence)[:200]}. Corrígelo y relanza; la tarea sigue en curso.")


def as_dict(cls: Classification) -> dict[str, Any]:
    return {"kind": cls.kind, "reason": cls.reason, "evidence": cls.evidence}
