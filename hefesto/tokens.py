"""Consumo de tokens: registro normalizado, informe y recomendaciones para optimizar el gasto y el uso de modelos.

`hefesto tokens` responde a tres preguntas con los registros de `.hefesto/logs/` y las evidencias:
  1. ¿Dónde se van los tokens? (proveedor, modelo, rol, tarea; orquestador incluido)
  2. ¿Qué parte es desperdicio? (llamadas fallidas, intentos descartados, relevos por cuota)
  3. ¿Qué cambio concreto lo reduce sin perder calidad? (cadenas de roles por coste por éxito, avisos)

El coste se expresa en «USD equivalentes de API», solo como medida relativa del gasto de cuota:
las suscripciones no cobran por token, pero sus límites siguen aproximadamente el precio de cada modelo.
"""

from __future__ import annotations

import html
import json
import re
import statistics
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from hefesto import config, evidence, log, providers
from hefesto.util import read_jsonl

TOKEN_KEYS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "thinking_tokens")
EXTRA_KEYS = ("turns", "cost_usd")
IMPLEMENTER_ROLES = ("core", "runner", "forge", "visual")
ORCHESTRATOR_ROLE = "orchestrator"
# Precio neutro (USD por millón) cuando un modelo no tiene precio configurado ni lo informa su CLI.
FALLBACK_PRICE = (1.0, 5.0)


# ---------------------------------------------------------------- registro

def usage_record(*, run_id: str, provider: str, model: str, role: str, task_id: str | None, success: bool,
                 error_type: str | None, usage: Any, duration: float, chain_pos: int | None = None,
                 attempt: int | None = None) -> dict[str, Any]:
    """Registro de `usage.jsonl`. Mantiene los campos históricos y añade los que necesita el informe."""
    u = usage if isinstance(usage, dict) else {}
    rec: dict[str, Any] = {
        "run_id": run_id, "task_id": task_id, "provider": provider, "model": model, "role": role,
        "duration": duration, "result": "success" if success else (error_type or "failure"),
        "input_tokens": u.get("input_tokens", "unknown"), "output_tokens": u.get("output_tokens", "unknown"),
    }
    for key in TOKEN_KEYS[2:] + EXTRA_KEYS:
        if isinstance(u.get(key), (int, float)) and not isinstance(u.get(key), bool):
            rec[key] = u[key]
    if chain_pos is not None:
        rec["chain_pos"] = chain_pos
    if attempt is not None:
        rec["attempt"] = attempt
    return rec


def record(project: Path, **fields: Any) -> None:
    log.record(project, "usage", usage_record(**fields))


# ---------------------------------------------------------------- precios

@dataclass
class Prices:
    inputs: dict[str, float]
    outputs: dict[str, float]
    cache_read_factor: float
    cache_write_factor: float

    @classmethod
    def from_config(cls, cfg: config.Config) -> "Prices":
        return cls(inputs=dict(cfg.get("tokens", "price_input", default={}) or {}),
                   outputs=dict(cfg.get("tokens", "price_output", default={}) or {}),
                   cache_read_factor=float(cfg.get("tokens", "cache_read_factor", default=0.1)),
                   cache_write_factor=float(cfg.get("tokens", "cache_write_factor", default=1.25)))

    def lookup(self, model: str) -> tuple[float, float] | None:
        """Precio por millón (entrada, salida): id exacto, sin nivel de razonamiento, o del proveedor."""
        candidates = [model]
        provider, _, rest = model.partition(":")
        if rest.count(":") == 1:
            candidates.append(f"{provider}:{rest.split(':', 1)[0]}")
        candidates.append(provider)
        for key in candidates:
            if key in self.inputs and key in self.outputs:
                return float(self.inputs[key]), float(self.outputs[key])
        return None


def _num(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def measured(rec: dict[str, Any]) -> bool:
    return any(isinstance(rec.get(k), int) and not isinstance(rec.get(k), bool) for k in TOKEN_KEYS)


def cost_of(rec: dict[str, Any], prices: Prices) -> tuple[float, str]:
    """Coste equivalente y su fuente: `price` (configurado), `cli` (lo informa la CLI) o `fallback`."""
    price = prices.lookup(str(rec.get("model") or rec.get("provider") or ""))
    if price is None and isinstance(rec.get("cost_usd"), (int, float)):
        return float(rec["cost_usd"]), "cli"
    p_in, p_out = price or FALLBACK_PRICE
    tokens = (_num(rec.get("input_tokens")) * p_in
              + _num(rec.get("cache_read_tokens")) * p_in * prices.cache_read_factor
              + _num(rec.get("cache_write_tokens")) * p_in * prices.cache_write_factor
              + (_num(rec.get("output_tokens")) + _num(rec.get("thinking_tokens"))) * p_out)
    return tokens / 1_000_000, "price" if price else "fallback"


# ---------------------------------------------------------------- agregación

@dataclass
class Bucket:
    calls: int = 0
    ok: int = 0
    unmeasured: int = 0
    cost: float = 0.0
    tokens: dict[str, int] = field(default_factory=lambda: dict.fromkeys(TOKEN_KEYS, 0))
    turns: list[int] = field(default_factory=list)
    unpriced: int = 0
    fallbacks: int = 0

    def add(self, rec: dict[str, Any], cost: float, source: str) -> None:
        self.calls += 1
        self.ok += rec.get("result") == "success"
        if not measured(rec):
            self.unmeasured += 1
        for key in TOKEN_KEYS:
            self.tokens[key] += _num(rec.get(key))
        if isinstance(rec.get("turns"), int):
            self.turns.append(rec["turns"])
        self.cost += cost
        self.unpriced += source == "fallback" and measured(rec)
        self.fallbacks += _num(rec.get("chain_pos")) > 0

    @property
    def success_rate(self) -> float:
        return self.ok / self.calls if self.calls else 0.0

    @property
    def cost_per_success(self) -> float | None:
        return self.cost / self.ok if self.ok else None

    def as_dict(self) -> dict[str, Any]:
        return {"calls": self.calls, "ok": self.ok, "success_rate": round(self.success_rate, 3),
                "cost": round(self.cost, 4), "cost_per_success": None if self.cost_per_success is None
                else round(self.cost_per_success, 4), "tokens": self.tokens, "unmeasured": self.unmeasured,
                "unpriced": self.unpriced, "fallbacks": self.fallbacks,
                "avg_turns": round(statistics.mean(self.turns), 1) if self.turns else None}


@dataclass
class Recommendation:
    severity: str                      # alta | media | baja
    title: str
    detail: str
    saving: float = 0.0                # ahorro estimado en el periodo (USD equivalentes)
    change: tuple[tuple[str, ...], list[str]] | None = None   # ajuste aplicable con --apply

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"severity": self.severity, "title": self.title, "detail": self.detail,
                                "saving": round(self.saving, 4)}
        if self.change:
            data["change"] = {"key": ".".join(self.change[0]), "value": self.change[1]}
        return data


def parse_since(text: str | None, now: datetime | None = None) -> datetime | None:
    if not text:
        return None
    now = now or datetime.now(timezone.utc)
    match = re.fullmatch(r"(\d+)\s*([hdw])", text.strip().lower())
    if match:
        n, unit = int(match.group(1)), match.group(2)
        return now - {"h": timedelta(hours=n), "d": timedelta(days=n), "w": timedelta(weeks=n)}[unit]
    parsed = datetime.fromisoformat(text.strip())
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _at(rec: dict[str, Any]) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(rec.get("at", "")).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def load_records(project: Path, since: datetime | None = None) -> list[dict[str, Any]]:
    logs = log.logs_dir(project)
    records = read_jsonl(logs / "usage.jsonl")
    task_of_run = {r.get("run_id"): r.get("task_id") for r in read_jsonl(logs / "runs.jsonl") if r.get("run_id")}
    out = []
    for rec in records:
        when = _at(rec)
        if since and when and when < since:
            continue
        if not rec.get("task_id") and rec.get("run_id") in task_of_run:
            rec = {**rec, "task_id": task_of_run[rec["run_id"]]}
        out.append(rec)
    return out


def _evidence_by_task(project: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for _path, data in evidence.load_all(project):
        if data.get("task_id"):
            out[str(data["task_id"])] = data
    return out


def build(project: Path, cfg: config.Config | None = None, since: datetime | None = None) -> dict[str, Any]:
    cfg = cfg or config.load(project)
    prices = Prices.from_config(cfg)
    records = load_records(project, since)
    evid = _evidence_by_task(project)

    total = Bucket()
    by: dict[str, dict[str, Bucket]] = {"provider": {}, "model": {}, "role": {}, "role_model": {}, "task": {}}
    failed_cost = 0.0
    failed_types: dict[str, int] = {}
    discarded_cost = 0.0
    implementer_cost = 0.0
    for rec in records:
        cost, source = cost_of(rec, prices)
        role = str(rec.get("role") or "?")
        model = str(rec.get("model") or rec.get("provider") or "?")
        keys = {"provider": str(rec.get("provider") or "?"), "model": model, "role": role,
                "role_model": f"{role}|{model}", "task": str(rec.get("task_id") or "")}
        total.add(rec, cost, source)
        for dim, key in keys.items():
            if dim == "task" and not key:
                continue
            by[dim].setdefault(key, Bucket()).add(rec, cost, source)
        if rec.get("result") != "success":
            failed_cost += cost
            failed_types[str(rec.get("result"))] = failed_types.get(str(rec.get("result")), 0) + 1
        if role in IMPLEMENTER_ROLES:
            implementer_cost += cost
        task_ev = evid.get(str(rec.get("task_id") or ""))
        if (role in IMPLEMENTER_ROLES and task_ev and isinstance(rec.get("attempt"), int) and isinstance(task_ev.get("attempts"), int)
                and rec["attempt"] < task_ev["attempts"]):
            discarded_cost += cost

    authors: dict[str, dict[str, int]] = {}
    for data in evid.values():
        review = data.get("review") or {}
        first_try = int(data.get("attempts") or 1) <= 1
        for author in review.get("authors") or []:
            stats = authors.setdefault(str(author), {"tasks": 0, "first_try": 0, "attempts": 0})
            stats["tasks"] += 1
            stats["first_try"] += first_try
            stats["attempts"] += int(data.get("attempts") or 1)

    report = {
        "period": {"since": since.isoformat() if since else None, "records": len(records),
                   "first": min((str(r["at"]) for r in records if r.get("at")), default=None),
                   "last": max((str(r["at"]) for r in records if r.get("at")), default=None)},
        "total": total.as_dict(),
        "waste": {"failed_calls_cost": round(failed_cost, 4), "failed_types": failed_types,
                  "discarded_attempts_cost": round(discarded_cost, 4),
                  "implementer_cost": round(implementer_cost, 4)},
        "by": {dim: {k: b.as_dict() for k, b in sorted(group.items(), key=lambda kv: -kv[1].cost)}
               for dim, group in by.items()},
        "authors": {k: {**v, "first_try_rate": round(v["first_try"] / v["tasks"], 3)}
                    for k, v in sorted(authors.items(), key=lambda kv: -kv[1]["tasks"])},
        "orchestrator_logged": ORCHESTRATOR_ROLE in by["role"],
    }
    report["recommendations"] = [r.as_dict() for r in recommend(report, cfg)]
    return report


# ---------------------------------------------------------------- recomendaciones

def _chain_mids(cfg: config.Config, role: str) -> list[tuple[str, str]]:
    return [(entry, providers.model_id(cfg, entry)) for entry in cfg.role_chain(role)]


def recommend(report: dict[str, Any], cfg: config.Config) -> list[Recommendation]:
    recs: list[Recommendation] = []
    min_calls = int(cfg.get("tokens", "min_calls", default=5))
    tolerance = float(cfg.get("tokens", "success_tolerance", default=0.10))
    share_warn = float(cfg.get("tokens", "orchestrator_share_warn", default=0.30))
    total_cost = report["total"]["cost"] or 0.0
    by_role = report["by"]["role"]
    by_rm = report["by"]["role_model"]
    authors = report["authors"]

    if not report["total"]["calls"]:
        return [Recommendation("baja", "Sin datos todavía",
                               "No hay registros en .hefesto/logs/usage.jsonl para el periodo pedido.")]

    # 1. Peso del orquestador.
    orch = by_role.get(ORCHESTRATOR_ROLE)
    if not report["orchestrator_logged"]:
        recs.append(Recommendation(
            "media", "El orquestador no tiene consumo registrado",
            "Los registros son anteriores a esta versión o se usa el orquestador python. Si el loop usa un LLM, "
            "su gasto no estaba medido: vuelve a mirar el informe tras unos días."))
    elif total_cost and orch["cost"] / total_cost >= share_warn:
        share = orch["cost"] / total_cost
        models = [k.split("|", 1)[1] for k, v in by_rm.items() if k.startswith(f"{ORCHESTRATOR_ROLE}|")]
        recs.append(Recommendation(
            "alta", f"El orquestador consume el {share:.0%} del total",
            f"Modelos: {', '.join(models)}. Coordinar no escribe código: usa `hefesto loop --orchestrator python` "
            "para el camino normal, o un modelo más barato en `orchestrator.use` y deja el caro para `plan`.",
            saving=orch["cost"] * 0.7))
        if orch.get("avg_turns") and orch["avg_turns"] >= 0.8 * int(cfg.get("limits", "max_turns_per_task")):
            recs.append(Recommendation(
                "media", f"El orquestador roza el tope de turnos ({orch['avg_turns']} de media)",
                "Cada turno reenvía todo el contexto. Revisa qué lee el paso `next` (DECISIONS/LEARNINGS completos) "
                "y si repite comandos de estado."))

    # 2. Orden de cada cadena por coste por éxito, sin bajar la tasa de éxito.
    for role in sorted({k.split("|", 1)[0] for k in by_rm} - {ORCHESTRATOR_ROLE}):
        chain = _chain_mids(cfg, role)
        if len(chain) < 2:
            continue
        stats = {mid: by_rm.get(f"{role}|{mid}") for _entry, mid in chain}
        known = {mid: s for mid, s in stats.items() if s and s["calls"] >= min_calls and s["cost_per_success"]}
        if len(known) < 2:
            continue

        def quality(mid: str) -> float:
            rate = known[mid]["success_rate"]
            if role in IMPLEMENTER_ROLES and mid in authors and authors[mid]["tasks"] >= min_calls:
                rate = min(rate, authors[mid]["first_try_rate"] + tolerance)
            return rate

        best = max(quality(mid) for mid in known)
        eligible = sorted((mid for mid in known if quality(mid) >= best - tolerance),
                          key=lambda mid: known[mid]["cost_per_success"])
        current = [mid for _e, mid in chain if mid in known]
        new_order = eligible + [mid for mid in current if mid not in eligible]
        if new_order != current and new_order[0] != current[0]:
            entry_of = {mid: entry for entry, mid in chain}
            new_chain = [entry_of[m] for m in new_order] + [e for e, m in chain if m not in known]
            first, cheaper = known[current[0]], known[new_order[0]]
            saving = max(0.0, (first["cost_per_success"] - cheaper["cost_per_success"]) * first["ok"])
            recs.append(Recommendation(
                "alta" if saving > 0.1 * max(total_cost, 1e-9) else "media",
                f"Reordenar `roles.{role}`: {new_order[0]} antes que {current[0]}",
                f"{new_order[0]}: {cheaper['success_rate']:.0%} de éxito a {cheaper['cost_per_success']:.3f} por éxito; "
                f"{current[0]}: {first['success_rate']:.0%} a {first['cost_per_success']:.3f}. "
                f"Tasa de éxito equivalente (margen {tolerance:.0%}) con menos gasto. Compruébalo unos días: "
                "--revert lo deshace.",
                saving=saving, change=(("roles", role, "use"), new_chain)))
        for mid, s in known.items():
            if s["success_rate"] < 0.5:
                recs.append(Recommendation(
                    "media", f"{mid} falla mucho como {role} ({s['success_rate']:.0%} de éxito)",
                    "Cada fallo es un intento perdido y otro modelo repite el trabajo: muévelo al final de la cadena "
                    "o quítalo de este rol.", saving=s["cost"] * (1 - s["success_rate"])))

    # 3. Relevos: el primero de la cadena no está disponible.
    for role, s in by_role.items():
        if role != ORCHESTRATOR_ROLE and s["calls"] >= min_calls and s["fallbacks"] / s["calls"] > 0.3:
            first = (_chain_mids(cfg, role) or [("", "?")])[0][1]
            recs.append(Recommendation(
                "media", f"`{role}` usa un modelo de relevo el {s['fallbacks'] / s['calls']:.0%} de las veces",
                f"El primero de la cadena ({first}) se salta por cuota, cooldown o fallo. Revisa su "
                "`max_calls_per_provider_per_loop` o reordena: hoy el trabajo cae en modelos que no elegiste."))

    # 4. Claude orquesta y además trabaja: compite por su propia cuota.
    orch_default = str(cfg.get("orchestrator", "default"))
    if orch_default == "claude":
        claude_work = {r: v for r, v in report["by"]["role_model"].items()
                       if v["calls"] and r.split("|", 1)[1].startswith("claude:") and not r.startswith(ORCHESTRATOR_ROLE)}
        claude_total = report["by"]["provider"].get("claude", {}).get("cost", 0.0)
        work_cost = sum(v["cost"] for v in claude_work.values())
        if claude_total and work_cost / claude_total > 0.3:
            top = max(claude_work.items(), key=lambda kv: kv[1]["cost"])[0].replace("|", " con ")
            recs.append(Recommendation(
                "media", f"Las delegaciones a Claude son el {work_cost / claude_total:.0%} del gasto de Claude",
                f"Claude también orquesta y comparte la cuota semanal. La que más pesa: {top}. "
                "Pasa esos roles a Codex o Gemini y deja Claude para coordinar y para lo visual.",
                saving=work_cost * 0.5))

    # 5. Desperdicio.
    waste = report["waste"]
    if waste["implementer_cost"] and waste["discarded_attempts_cost"] / waste["implementer_cost"] > 0.25:
        recs.append(Recommendation(
            "alta", f"El {waste['discarded_attempts_cost'] / waste['implementer_cost']:.0%} de la implementación "
                    "se tira en intentos descartados",
            "Los reintentos reciben el error en bruto. Un diagnóstico corto entre intentos (qué falló y qué cambiar) "
            "o tareas más pequeñas evitan repetir el trabajo.", saving=waste["discarded_attempts_cost"] * 0.5))
    if total_cost and waste["failed_calls_cost"] / total_cost > 0.10:
        kinds = ", ".join(f"{k} ×{v}" for k, v in sorted(waste["failed_types"].items(), key=lambda kv: -kv[1])[:3])
        recs.append(Recommendation(
            "media", f"Las llamadas fallidas cuestan el {waste['failed_calls_cost'] / total_cost:.0%}",
            f"Tipos más frecuentes: {kinds}. Los timeouts y salidas inválidas gastan tokens sin dejar trabajo útil.",
            saving=waste["failed_calls_cost"] * 0.5))

    # 6. Tareas desproporcionadas.
    tasks = report["by"]["task"]
    costs = [v["cost"] for v in tasks.values() if v["cost"] > 0]
    if len(costs) >= 5:
        median = statistics.median(costs)
        heavy = [(k, v["cost"]) for k, v in tasks.items() if median and v["cost"] > 3 * median][:5]
        if heavy:
            recs.append(Recommendation(
                "baja", f"{len(heavy)} tareas cuestan más de 3 veces la mediana",
                ", ".join(f"{k} ({c / median:.1f}×)" for k, c in heavy)
                + ". Suelen ser tareas grandes o mal acotadas: divídelas en `plan` o ajusta sus `files`."))

    # 7. Calidad de los datos.
    total = report["total"]
    if total["unpriced"]:
        unpriced = [k for k, v in report["by"]["model"].items() if v["unpriced"]]
        recs.append(Recommendation(
            "baja", "Modelos sin precio configurado",
            f"{', '.join(unpriced)} usan un precio neutro (1/5 USD por millón). Defínelos en "
            "`[tokens.price_input]` y `[tokens.price_output]` para comparar bien."))
    if total["calls"] and total["unmeasured"] / total["calls"] > 0.2:
        recs.append(Recommendation(
            "baja", f"El {total['unmeasured'] / total['calls']:.0%} de las llamadas no informa de tokens",
            "Esas llamadas cuentan como coste 0 y el informe las infravalora."))

    order = {"alta": 0, "media": 1, "baja": 2}
    return sorted(recs, key=lambda r: (order[r.severity], -r.saving))


# ---------------------------------------------------------------- aplicar

def _get_setting(data: dict[str, Any], keys: tuple[str, ...]) -> Any:
    node: Any = data.get("config", {})
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return None
        node = node[key]
    return node


def apply_changes(project: Path, report: dict[str, Any]) -> list[str]:
    """Escribe en `.hefesto/settings.json` las cadenas recomendadas (nunca TOML) y guarda el valor anterior."""
    path = config.project_settings_path(project)
    previous: dict[str, Any] = dict(config.read_settings(path).get("tokens_applied") or {})
    applied: list[str] = []
    for rec in report["recommendations"]:
        change = rec.get("change")
        if not change:
            continue
        keys = tuple(change["key"].split("."))
        if change["key"] not in previous:
            previous[change["key"]] = _get_setting(config.read_settings(path), keys)
        config.set_setting(path, keys, change["value"])
        applied.append(change["key"])
    if applied:
        data = config.read_settings(path)
        data["tokens_applied"] = previous
        config.write_settings(path, data)
    return applied


def revert_changes(project: Path) -> list[str]:
    """Devuelve cada clave aplicada a su valor anterior (o la quita si no existía)."""
    path = config.project_settings_path(project)
    previous = config.read_settings(path).get("tokens_applied") or {}
    if isinstance(previous, list):        # formato antiguo: solo claves
        previous = dict.fromkeys(previous)
    for key, value in previous.items():
        config.set_setting(path, tuple(key.split(".")), value)
    data = config.read_settings(path)
    data.pop("tokens_applied", None)
    if isinstance(data.get("config"), dict):
        data["config"] = _prune(data["config"])
    config.write_settings(path, data)
    return list(previous)


def _prune(node: dict[str, Any]) -> dict[str, Any]:
    """Quita las tablas vacías que deja --revert en settings.json."""
    out: dict[str, Any] = {}
    for key, value in node.items():
        if isinstance(value, dict):
            value = _prune(value)
            if not value:
                continue
        out[key] = value
    return out


# ---------------------------------------------------------------- salida

def _fmt_tokens(n: int) -> str:
    return f"{n / 1e6:.2f}M" if n >= 1e6 else f"{n / 1e3:.1f}k" if n >= 1e3 else str(n)


def _bar(part: float, total: float, width: int = 20) -> str:
    filled = round(width * part / total) if total else 0
    return "█" * filled + "·" * (width - filled)


def render_text(report: dict[str, Any], top: int = 8) -> str:
    total = report["total"]
    cost = total["cost"] or 0.0
    t = total["tokens"]
    period = report["period"]
    lines = [
        f"Consumo de tokens · {period['records']} llamadas"
        + (f" · {period['first'][:10]} → {period['last'][:10]}" if period["first"] else ""),
        f"Total: {cost:.2f} USD eq. · entrada {_fmt_tokens(t['input_tokens'])} · caché leída "
        f"{_fmt_tokens(t['cache_read_tokens'])} · caché escrita {_fmt_tokens(t['cache_write_tokens'])} · "
        f"salida {_fmt_tokens(t['output_tokens'] + t['thinking_tokens'])} · éxito {total['success_rate']:.0%}",
        "",
    ]
    for dim, title in (("provider", "Por proveedor"), ("role", "Por rol"), ("model", "Por modelo")):
        lines.append(title)
        for key, b in list(report["by"][dim].items())[:top]:
            share = b["cost"] / cost if cost else 0
            cps = f"{b['cost_per_success']:.3f}/éxito" if b["cost_per_success"] is not None else "sin éxitos"
            lines.append(f"  {key:<34} {_bar(b['cost'], cost)} {share:>4.0%}  {b['calls']:>4} llamadas  "
                         f"{b['success_rate']:>4.0%} ok  {cps}")
        lines.append("")
    lines.append("Tareas más caras")
    for key, b in list(report["by"]["task"].items())[:5]:
        lines.append(f"  {key:<12} {b['cost']:.3f}  {b['calls']} llamadas")
    waste = report["waste"]
    lines += ["", "Desperdicio",
              f"  llamadas fallidas: {waste['failed_calls_cost']:.3f}  ·  intentos descartados: "
              f"{waste['discarded_attempts_cost']:.3f}", "", "Recomendaciones"]
    for i, rec in enumerate(report["recommendations"], 1):
        saving = f"  (ahorro est. {rec['saving']:.2f})" if rec["saving"] else ""
        lines.append(f"  {i}. [{rec['severity']}] {rec['title']}{saving}")
        lines.append(f"     {rec['detail']}")
        if rec.get("change"):
            lines.append(f"     → {rec['change']['key']} = {json.dumps(rec['change']['value'])}  (aplicable con --apply)")
    return "\n".join(lines)


def render_html(report: dict[str, Any]) -> str:
    """Página autocontenida (sin red) con barras por dimensión y las recomendaciones."""
    cost = report["total"]["cost"] or 0.0
    esc = html.escape

    def table(dim: str, title: str) -> str:
        rows = []
        for key, b in list(report["by"][dim].items())[:12]:
            share = 100 * b["cost"] / cost if cost else 0
            cps = f"{b['cost_per_success']:.3f}" if b["cost_per_success"] is not None else "—"
            rows.append(f"<tr><td>{esc(key)}</td><td class=bar><span style='width:{share:.1f}%'></span></td>"
                        f"<td>{share:.0f}%</td><td>{b['calls']}</td><td>{b['success_rate']:.0%}</td><td>{cps}</td></tr>")
        return (f"<h2>{esc(title)}</h2><table><tr><th></th><th>gasto</th><th>%</th><th>llamadas</th>"
                f"<th>éxito</th><th>coste/éxito</th></tr>{''.join(rows)}</table>")

    recs = "".join(
        f"<li class={esc(r['severity'])}><b>{esc(r['title'])}</b>"
        + (f" <em>ahorro est. {r['saving']:.2f}</em>" if r["saving"] else "")
        + f"<p>{esc(r['detail'])}</p>"
        + (f"<code>{esc(r['change']['key'])} = {esc(json.dumps(r['change']['value']))}</code>" if r.get("change") else "")
        + "</li>" for r in report["recommendations"])
    t = report["total"]
    return f"""<!DOCTYPE html><html lang=es><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>Hefesto · consumo de tokens</title><style>
body{{font:15px/1.45 system-ui,sans-serif;max-width:920px;margin:2rem auto;padding:0 1rem;color:#1d1d1f}}
@media(prefers-color-scheme:dark){{body{{background:#161618;color:#eee}}td.bar{{background:#2a2a2e!important}}}}
table{{width:100%;border-collapse:collapse;margin-bottom:1.5rem}}td,th{{padding:.3rem .4rem;text-align:left;font-size:.9em}}
td.bar{{width:35%;background:#eee;border-radius:3px}}td.bar span{{display:block;height:.8em;background:#d4622a;border-radius:3px}}
li{{margin-bottom:1rem}}li.alta b{{color:#c0392b}}li.media b{{color:#b9770e}}code{{font-size:.85em}}em{{color:#2e8b57}}
</style><h1>Consumo de tokens</h1>
<p>{report['period']['records']} llamadas · {cost:.2f} USD equivalentes · éxito {t['success_rate']:.0%}</p>
<h2>Recomendaciones</h2><ol>{recs}</ol>
{table('role', 'Por rol')}{table('model', 'Por modelo')}{table('provider', 'Por proveedor')}{table('task', 'Por tarea')}
</html>"""
