"""Desktop-only bridges from portable interfaces to existing Hefesto modules."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from hefesto import evidence, providers
from hefesto.adapters.base import Call


class DesktopProvider:
    def __init__(self, cfg: Any, provider_id: str, adapter: Any = None) -> None:
        self.cfg = cfg
        self.provider_id = provider_id
        if adapter is None:
            from hefesto.adapters import get
            adapter = get(cfg, provider_id)
        self.adapter = adapter

    def describe(self) -> dict[str, Any]:
        return {"id": self.provider_id}

    def availability(self, model: str | None = None) -> tuple[bool, str]:
        return providers.available(self.cfg, self.provider_id, model)

    def invoke(self, request: dict[str, Any]) -> dict[str, Any]:
        keys = {"role", "prompt", "task_id", "run_id", "model", "workdir", "project", "timeout"}
        if not isinstance(request, dict) or set(request) - keys:
            raise ValueError("La petición contiene claves no portables.")
        call = Call(role=request["role"], prompt=request["prompt"], task_id=request["task_id"],
                    run_id=request["run_id"], model=request["model"], workdir=Path(request["workdir"]),
                    project=Path(request["project"]), timeout=request["timeout"], orchestrator=False, env={})
        return self.adapter.run(call).to_dict()


class DesktopEvidenceStore:
    def __init__(self, project: Path) -> None:
        self.project = project

    def append(self, record: dict[str, Any]) -> dict[str, Any]:
        return evidence.write(self.project, record)[1]

    def latest(self, task_id: str) -> dict[str, Any] | None:
        result = evidence.latest_evidence(self.project, task_id)
        return result[1] if result else None

    def verify(self, head: dict[str, Any] | None = None) -> list[str]:
        return evidence.verify_chain(self.project, head)
