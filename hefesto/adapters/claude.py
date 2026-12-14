"""Claude Code en modo headless: `claude -p --output-format stream-json --verbose`, prompt por stdin."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from hefesto import claude_trust, gitops, util
from hefesto.adapters.base import ORCHESTRATOR_SHELL, Adapter, AdapterResult, Call, last_json_object, loads_or_none
from hefesto.adapters.claude_permissions import EDIT_ROLES, READ_COMMANDS, allowed_tools


def trust_instructions(workdir: Path) -> str:
    return (f"Claude no confía en la carpeta {workdir}. Abre una terminal en {workdir}, ejecuta claude, "
            "responde Sí a la pregunta de confianza y sal con /exit.")


def _environment_block(stdout: str, stderr: str) -> bool:
    text = stdout + "\n" + stderr
    if re.search(r"this workspace has not been trusted", text, re.I):
        return True
    # Count tool failures, not mentions in the final explanation or the task prompt.
    bash_ids: set[str] = set()
    denied = 0
    for line in stdout.splitlines():
        event = loads_or_none(line)
        if not isinstance(event, dict):
            continue
        message = event.get("message")
        content = message.get("content", []) if isinstance(message, dict) else event.get("content", [])
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == "Bash":
                bash_ids.add(str(block.get("id")))
            if (block.get("type") == "tool_result" and str(block.get("tool_use_id")) in bash_ids
                    and re.search(r"requires approval", str(block.get("content", "")), re.I)):
                denied += 1
    return denied >= 2


def _find_claude_result(stdout: str) -> dict[str, Any] | None:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line:
            continue
        obj = loads_or_none(line)
        if isinstance(obj, dict) and obj.get("type") == "result":
            return obj
    obj = last_json_object(stdout)
    if isinstance(obj, dict):
        return obj
    return None


class ClaudeAdapter(Adapter):
    provider = "claude"
    patterns = {
        "auth": re.compile(r"invalid api key|please run /login|not logged in|oauth token (?:has )?expired|"
                           r"authentication_error|\b401\b", re.I),
        "quota": re.compile(r"usage limit|hit your (?:usage )?limit|limit (?:will )?reset|out of (?:extra )?usage|"
                            r"weekly limit|session limit", re.I),
        "rate_limit": re.compile(r"\b429\b|rate[_ ]?limit|overloaded|\b529\b", re.I),
    }

    def command(self, binary: str, call: Call) -> list[str]:
        argv = [binary, "-p", "--output-format", "stream-json", "--verbose"]
        if call.model and call.model != "default":
            argv += ["--model", call.model]
        argv += ["--permission-mode", "plan" if call.read_only else "acceptEdits"]
        additional_directory = None
        if call.orchestrator:
            additional_directory = gitops.worktree_root(call.project)
            commands = dict.fromkeys((*ORCHESTRATOR_SHELL, *READ_COMMANDS))
            argv += ["--allowedTools", " ".join(f"Bash({c}:*)" for c in commands)]
            if call.max_turns:
                argv += ["--max-turns", str(call.max_turns)]
        elif not call.read_only:
            argv += ["--allowedTools", " ".join(allowed_tools(call.role or "runner", call.workdir))]
            worktrees = (util.state_home() / "worktrees").resolve()
            workdir = call.workdir.resolve()
            if ((call.role or "runner") in EDIT_ROLES and workdir != worktrees
                    and workdir.is_relative_to(worktrees) and workdir != call.project.resolve()):
                additional_directory = call.project.resolve()
        if additional_directory is not None:
            additional_directory = additional_directory.resolve()
            forbidden = {Path.home().resolve(), util.state_home().resolve(), Path(additional_directory.anchor)}
            if additional_directory not in forbidden:
                if call.orchestrator:
                    additional_directory.mkdir(parents=True, exist_ok=True)
                argv += ["--add-dir", str(additional_directory)]
        return argv

    def parse(self, stdout: str, stderr: str, returncode: int, call: Call) -> AdapterResult:
        data = _find_claude_result(stdout)
        text = f"{stdout}\n{stderr}"
        if _environment_block(stdout, stderr):
            trusted = claude_trust.is_trusted(call.workdir)
            summary = ("Claude ignoró los permisos del proyecto aunque la carpeta es de confianza"
                       if trusted else trust_instructions(call.workdir))
            result = self.result(call, False, summary, "denied_by_policy",
                                 _usage(data or {}), call.extra.get("log_path", ""))
            result.error_class = "internal" if trusted else "setup"
            return result
        if not isinstance(data, dict) or "result" not in data and "is_error" not in data:
            return self.failure_from_text(call, text, returncode)
        summary = str(data.get("result") or "")
        if data.get("is_error") or returncode != 0 or data.get("subtype") not in (None, "success"):
            failure = self.failure_from_text(call, summary + "\n" + stderr, returncode or 1)
            return failure if failure.error_type else self.result(call, False, summary or failure.summary, None,
                                                                  _usage(data), call.extra.get("log_path", ""))
        return self.result(call, True, summary, None, _usage(data), call.extra.get("log_path", ""))


def _usage(data: dict[str, object]) -> dict[str, object] | str:
    """Tokens de la sesión. `input_tokens` excluye la caché: la lectura y la escritura de caché van aparte,
    porque en sesiones agénticas son la mayor parte de la entrada y cuentan para la cuota."""
    usage = data.get("usage")
    if isinstance(usage, dict) and ("input_tokens" in usage or "output_tokens" in usage):
        out: dict[str, object] = {"input_tokens": usage.get("input_tokens", "unknown"),
                                  "output_tokens": usage.get("output_tokens", "unknown")}
        for src, dst in (("cache_read_input_tokens", "cache_read_tokens"),
                         ("cache_creation_input_tokens", "cache_write_tokens")):
            if isinstance(usage.get(src), int):
                out[dst] = usage[src]
        if isinstance(data.get("num_turns"), int):
            out["turns"] = data["num_turns"]
        if isinstance(data.get("total_cost_usd"), (int, float)):
            out["cost_usd"] = data["total_cost_usd"]
        return out
    return "unknown"
