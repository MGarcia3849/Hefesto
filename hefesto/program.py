"""Offline coordinator for a pinned, multi-repository program manifest."""
from __future__ import annotations

import json
import math
import re
import tomllib
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from hefesto import guard, util
from hefesto.util import EXIT_BLOCKED, EXIT_CONFLICT, EXIT_INPUT, HefestoError

SCHEMA_VERSION = 1
MANIFEST_PATH = "docs/program/program.toml"
MANIFEST_KEYS = ("schema_version", "id", "title", "repos", "tasks")
REPO_KEYS = ("remote", "base_ref", "pinned_core_version")
TASK_KEYS = ("id", "repo", "title", "depends_on", "scope", "out_of_scope", "budget", "requires_approval", "requires_hardware")
BUDGET_KEYS = ("max_attempts", "max_minutes", "max_cost_eur")
TASK_STATUSES = ("pending", "running", "done", "failed")
BLOCK_REASONS = ("failed", "dependency", "approval", "hardware")
BATCH_KEYS = ("ready", "running", "blocked")
STATE_KEYS = ("schema_version", "program", "tasks")
TASK_STATE_KEYS = ("repo", "status", "attempts", "run_id", "evidence", "failures")
FAILURE_KEYS = ("run_id", "error", "transient")
EVIDENCE_KEYS = ("run_id", "repo", "base_ref", "pinned_core_version", "summary", "artifacts", "recorded_at")
_SEMVER = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?\Z")
_TASK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")

def _err(message: str, code: int = EXIT_INPUT) -> None:
    raise HefestoError(message, code)

def _keys(obj: Any, expected: tuple[str, ...], label: str, optional: tuple[str, ...] = ()) -> None:
    if not isinstance(obj, dict) or set(obj) - set(expected) or set(expected) - set(obj) - set(optional):
        _err(f"{label}: claves desconocidas o ausentes")

def _secret(value: Any) -> bool:
    return bool(guard.find_secrets(value)) if isinstance(value, str) else False

def validate_manifest(data: dict[str, Any]) -> dict[str, Any]:
    _keys(data, MANIFEST_KEYS, "manifest")
    if type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION: _err("schema_version inválido")
    if not isinstance(data["id"], str) or not _TASK_ID.fullmatch(data["id"]): _err("id inválido")
    for k in ("id", "title"):
        if not isinstance(data[k], str) or not data[k].strip(): _err(f"{k} inválido")
        if _secret(data[k]): _err("secreto detectado", EXIT_BLOCKED)
    if not isinstance(data["repos"], dict) or not data["repos"]: _err("repos debe contener al menos uno")
    repos = {}
    for name, raw in data["repos"].items():
        if not isinstance(name, str) or not name.strip(): _err("nombre de repo inválido")
        _keys(raw, REPO_KEYS, f"repo {name}")
        remote, base, version = raw["remote"], raw["base_ref"], raw["pinned_core_version"]
        if not isinstance(remote, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", remote): _err("remote inválido")
        if not isinstance(base, str) or not (re.fullmatch(r"[0-9a-f]{40}", base) or (base.startswith("v") and _SEMVER.fullmatch(base[1:]))): _err(f"base_ref inválido en {name}")
        if not isinstance(version, str) or not _SEMVER.fullmatch(version): _err(f"pinned_core_version inválido en {name}")
        repos[name] = dict(zip(REPO_KEYS, (remote, base, version)))
    if not isinstance(data["tasks"], list) or not data["tasks"]: _err("tasks debe contener al menos una tarea")
    tasks=[]; ids=set()
    for raw in data["tasks"]:
        _keys(raw, TASK_KEYS, "task", ("depends_on", "requires_hardware"))
        t={k:raw[k] for k in TASK_KEYS if k in raw}
        for k in ("depends_on", "requires_hardware"): t.setdefault(k, [])
        if not isinstance(t["id"],str) or not _TASK_ID.fullmatch(t["id"]) or t["id"] in ids: _err("id de tarea inválido o duplicado")
        ids.add(t["id"])
        if t["repo"] not in repos: _err(f"repo desconocido en {t['id']}")
        for k in ("title","scope","out_of_scope"):
            if not isinstance(t[k],str) or not t[k].strip(): _err(f"{k} inválido en {t['id']}")
            if _secret(t[k]): _err("secreto detectado",EXIT_BLOCKED)
        if type(t["requires_approval"]) is not bool: _err("requires_approval inválido")
        for k in ("depends_on","requires_hardware"):
            if not isinstance(t[k],list) or any(not isinstance(x,str) or not x for x in t[k]) or len(set(t[k]))!=len(t[k]): _err(f"{k} inválido")
        if not isinstance(t["budget"],dict): _err("budget inválido")
        _keys(t["budget"],BUDGET_KEYS,"budget")
        b=t["budget"]
        if any(type(b[k]) is not int or b[k]<1 for k in ("max_attempts","max_minutes")): _err("budget entero inválido")
        cost=b["max_cost_eur"]
        if isinstance(cost,bool) or not isinstance(cost,(int,float)) or not math.isfinite(cost) or cost<0: _err("max_cost_eur inválido")
        if cost>0 and not t["requires_approval"]: _err("coste requiere requires_approval")
        t["budget"]={k:b[k] for k in BUDGET_KEYS}; tasks.append({k:t[k] for k in TASK_KEYS})
    byid={t["id"]:t for t in tasks}
    for t in tasks:
        for d in t["depends_on"]:
            if d not in byid: _err(f"dependencia inexistente: {d}")
    visiting=[]; seen=set()
    def visit(i):
        if i in visiting: _err("ciclo: " + " -> ".join(visiting[visiting.index(i):]+[i]))
        if i in seen:return
        visiting.append(i)
        for d in byid[i]["depends_on"]: visit(d)
        visiting.pop(); seen.add(i)
    for i in byid: visit(i)
    return {"schema_version":SCHEMA_VERSION,"id":data["id"],"title":data["title"],"repos":repos,"tasks":tasks}

def load_manifest(path: str | Path) -> dict[str, Any]:
    try: return validate_manifest(tomllib.loads(Path(path).read_text(encoding="utf-8")))
    except HefestoError: raise
    except (OSError, tomllib.TOMLDecodeError) as e: _err(f"manifiesto inválido: {e}")

def state_path(project: str | Path) -> Path: return Path(project)/".hefesto"/"program"/"state.json"
def report_path(project: str | Path) -> Path: return Path(project)/".hefesto"/"program"/"report.md"

def _empty(t): return {"repo":t["repo"],"status":"pending","attempts":0,"run_id":None,"evidence":None,"failures":[]}

def load_state(project: str | Path, manifest: dict[str,Any]) -> dict[str,Any]:
    path=state_path(project); base={"schema_version":SCHEMA_VERSION,"program":manifest["id"],"tasks":{}}
    try: raw=json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError: raw=None
    except (OSError,json.JSONDecodeError): _err("estado JSON corrupto")
    if raw is None: raw=base
    if not isinstance(raw,dict) or set(raw)!=set(STATE_KEYS) or raw.get("schema_version")!=SCHEMA_VERSION: _err("estado inválido")
    if raw["program"]!=manifest["id"]: _err("estado de otro programa",EXIT_CONFLICT)
    if not isinstance(raw["tasks"],dict): _err("estado inválido")
    tasks={}
    known={t["id"]:t for t in manifest["tasks"]}
    for i,t in known.items():
        rec=raw["tasks"].get(i)
        if rec is None: tasks[i]=_empty(t); continue
        if not isinstance(rec,dict) or set(rec)!=set(TASK_STATE_KEYS) or rec.get("status") not in TASK_STATUSES: _err("registro de estado inválido")
        if rec["repo"]!=t["repo"]: _err(f"repo cambiado en {i}",EXIT_CONFLICT)
        encoded=json.dumps(rec,ensure_ascii=False)
        if _secret(encoded): _err("secreto detectado en estado",EXIT_BLOCKED)
        for pathval in _artifact_values(rec):
            try: _validate_artifact(pathval)
            except HefestoError as exc:
                if "ruta de artifact" in str(exc): _err("ruta no permitida en estado", EXIT_BLOCKED)
                raise
        tasks[i]=rec
    if set(raw["tasks"])-set(known): _err("estado contiene tareas desconocidas")
    return {"schema_version":SCHEMA_VERSION,"program":manifest["id"],"tasks":tasks}

def _artifact_values(rec):
    ev=rec.get("evidence")
    if isinstance(ev,dict) and isinstance(ev.get("artifacts"),list): return ev["artifacts"]
    return []

def next_batch(manifest,state,*,hardware=(),approved=()):
    tasks={t["id"]:t for t in manifest["tasks"]}; ready=[]; running=[]; blocked={}; hw=set(hardware); ap=set(approved)
    for t in manifest["tasks"]:
        i=t["id"]; s=state["tasks"][i]; status=s["status"]
        if status=="running":running.append(i); continue
        if status in ("done",):continue
        deps=[state["tasks"][d]["status"] for d in t["depends_on"]]
        reason="failed" if status=="failed" else "dependency" if any(x in ("failed","pending","running") for x in deps) else "approval" if t["requires_approval"] and i not in ap else "hardware" if not set(t["requires_hardware"])<=hw else None
        if reason:blocked[i]=reason
        else:ready.append(i)
    return {"ready":ready,"running":running,"blocked":blocked}

def _task(manifest,id):
    t=next((x for x in manifest["tasks"] if x["id"]==id),None)
    if t is None:_err(f"tarea desconocida: {id}")
    return t
def _run(run_id):
    if not isinstance(run_id,str) or not run_id.strip():_err("run_id vacío")
    if _secret(run_id):_err("secreto detectado",EXIT_BLOCKED)
def _save(project,m,state): util.atomic_write_json(state_path(project),state)

def start_task(project,manifest,task_id,run_id,*,hardware=(),approved=()):
    _run(run_id); t=_task(manifest,task_id); s=load_state(project,manifest); r=s["tasks"][task_id]
    if r["status"] in ("running","done"):
        if r["run_id"]==run_id:return r
        if any(f["run_id"]==run_id for f in r["failures"]):_err("run_id ya falló",EXIT_CONFLICT)
        _err("tarea ya iniciada",EXIT_CONFLICT)
    if any(f["run_id"]==run_id for f in r["failures"]):_err("run_id ya falló",EXIT_CONFLICT)
    if r["status"]=="failed":_err("tarea fallida",EXIT_BLOCKED)
    if task_id not in next_batch(manifest,s,hardware=hardware,approved=approved)["ready"]:_err("tarea bloqueada",EXIT_BLOCKED)
    r.update(status="running",attempts=r["attempts"]+1,run_id=run_id); _save(project,manifest,s); return r

def _validate_artifact(p):
    if not isinstance(p,str) or not p or p.startswith(("/","~")) or re.match(r"^[A-Za-z]:",p) or ".." in p.replace("\\","/").split("/"):_err("ruta de artifact inválida")
    normalized=p.replace("\\","/")
    if any(x.startswith(".env") or x.endswith((".pem",".key")) or x.startswith("id_") for x in normalized.split("/")):_err("ruta sensible",EXIT_BLOCKED)

def complete_task(project,manifest,task_id,run_id,evidence):
    _run(run_id); t=_task(manifest,task_id)
    if not isinstance(evidence,dict) or set(evidence)!={"summary","artifacts"} or not isinstance(evidence["summary"],str) or not evidence["summary"].strip() or not isinstance(evidence["artifacts"],list):_err("evidence inválida")
    if _secret(json.dumps(evidence,ensure_ascii=False)):_err("secreto detectado",EXIT_BLOCKED)
    for p in evidence["artifacts"]:_validate_artifact(p)
    s=load_state(project,manifest); r=s["tasks"][task_id]
    if r["status"]=="done" and r["run_id"]==run_id:
        if {k:r["evidence"][k] for k in evidence}==evidence:return r
        _err("evidencia distinta",EXIT_CONFLICT)
    if r["status"]!="running" or r["run_id"]!=run_id:_err("run no está en curso",EXIT_CONFLICT)
    repo=manifest["repos"][t["repo"]]; r.update(status="done",evidence={"run_id":run_id,"repo":t["repo"],"base_ref":repo["base_ref"],"pinned_core_version":repo["pinned_core_version"],**evidence,"recorded_at":datetime.now(timezone.utc).isoformat()})
    _save(project,manifest,s); return r

def fail_task(project,manifest,task_id,run_id,error,*,transient):
    _run(run_id); _task(manifest,task_id)
    if not isinstance(error,str) or not error or type(transient)is not bool:_err("fallo inválido")
    if _secret(error):_err("secreto detectado",EXIT_BLOCKED)
    s=load_state(project,manifest); r=s["tasks"][task_id]; failure={"run_id":run_id,"error":error,"transient":transient}
    for old in r["failures"]:
        if old["run_id"]==run_id:
            if old==failure:return r
            _err("run_id con otro fallo",EXIT_CONFLICT)
    if r["status"]!="running" or r["run_id"]!=run_id:_err("run no está en curso",EXIT_CONFLICT)
    r["failures"].append(failure); r["status"]="pending" if transient and r["attempts"]<next(t for t in manifest["tasks"] if t["id"]==task_id)["budget"]["max_attempts"] else "failed"; r["run_id"]=None
    _save(project,manifest,s); return r

def render_report(manifest,state,*,hardware=(),approved=()):
    batch=next_batch(manifest,state,hardware=hardware,approved=()); lines=[f"# {manifest['title']}","",f"Programa: `{manifest['id']}`","","## Repositorios"]
    for n,r in manifest["repos"].items():lines.append(f"- **{n}** — `{r['remote']}` · `{r['base_ref']}` · core `{r['pinned_core_version']}`")
    lines += ["","## Tareas"]
    for t in manifest["tasks"]:
        i=t["id"]; status=state["tasks"][i]["status"]; reason=batch["blocked"].get(i)
        if t["requires_approval"] and i not in set(approved) and status=="pending":reason="approval"
        lines.append(f"- **{i}** ({t['repo']}): {status}"+(f" — bloqueada: {reason}" if reason else ""))
    return "\n".join(lines)+"\n"

def sync_report(project,manifest,*,hardware=(),approved=()):
    state=load_state(project,manifest); path=report_path(project); util.atomic_write_text(path,render_report(manifest,state,hardware=hardware,approved=approved)); return path
