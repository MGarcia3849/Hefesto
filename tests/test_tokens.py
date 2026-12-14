"""`hefesto tokens`: registro normalizado, coste, recomendaciones y --apply/--revert."""

from __future__ import annotations

import json

from hefesto import config, tokens
from hefesto.adapters import claude as claude_adapter
from hefesto.adapters import codex as codex_adapter
from hefesto.util import read_jsonl
from tests.helpers import HefestoTestCase


def _rec(role: str, model: str, ok: bool = True, inp: int = 1000, out: int = 100, task: str = "TASK-1",
         **extra: object) -> dict[str, object]:
    return {"run_id": f"{role}-{model}-{task}-{len(extra)}", "task_id": task, "provider": model.split(":")[0],
            "model": model, "role": role, "duration": 1.0, "result": "success" if ok else "timeout",
            "input_tokens": inp, "output_tokens": out, "at": "2026-12-01T10:00:00+00:00", **extra}


class TokensTest(HefestoTestCase):
    def write_usage(self, records: list[dict[str, object]]) -> None:
        path = self.project / ".hefesto" / "logs" / "usage.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")

    def set_prices(self, prices: dict[str, tuple[float, float]]) -> None:
        path = config.project_settings_path(self.project)
        config.set_setting(path, ("tokens", "price_input"), {k: v[0] for k, v in prices.items()})
        config.set_setting(path, ("tokens", "price_output"), {k: v[1] for k, v in prices.items()})

    def test_claude_usage_keeps_cache_and_turns(self) -> None:
        data = {"usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 9000,
                          "cache_creation_input_tokens": 700}, "num_turns": 7, "total_cost_usd": 0.42}
        self.assertEqual(claude_adapter._usage(data), {"input_tokens": 10, "output_tokens": 5,
                                                       "cache_read_tokens": 9000, "cache_write_tokens": 700,
                                                       "turns": 7, "cost_usd": 0.42})

    def test_codex_separates_cached_input(self) -> None:
        self.init_project()
        stdout = "\n".join(json.dumps(e) for e in [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "hecho"}},
            {"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50}},
        ])
        call = codex_adapter.Call(role="runner", prompt="x", task_id=None, run_id="r1", model="",
                                  workdir=self.project, project=self.project)
        result = codex_adapter.CodexAdapter(config.load(self.project)).parse(stdout, "", 0, call)
        self.assertEqual(result.usage, {"input_tokens": 200, "output_tokens": 50, "cache_read_tokens": 800})

    def test_record_and_cost(self) -> None:
        self.init_project()
        tokens.record(self.project, run_id="r1", provider="codex", model="codex:luna", role="runner",
                      task_id="TASK-1", success=True, error_type=None,
                      usage={"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_tokens": 1_000_000},
                      duration=1.0, chain_pos=1, attempt=2)
        rec = read_jsonl(self.project / ".hefesto" / "logs" / "usage.jsonl")[-1]
        self.assertEqual((rec["task_id"], rec["chain_pos"], rec["attempt"]), ("TASK-1", 1, 2))
        self.set_prices({"codex:luna": (1.0, 2.0)})
        cost, source = tokens.cost_of(rec, tokens.Prices.from_config(config.load(self.project)))
        self.assertEqual(source, "price")
        self.assertAlmostEqual(cost, 1.0 + 2.0 + 0.1)

    def test_cli_cost_used_when_no_price(self) -> None:
        cost, source = tokens.cost_of(_rec("orchestrator", "claude:opus", cost_usd=1.5),
                                      tokens.Prices({}, {}, 0.1, 1.25))
        self.assertEqual((cost, source), (1.5, "cli"))

    def test_orchestrator_share_flagged(self) -> None:
        self.init_project()
        self.write_usage([_rec("orchestrator", "claude:opus", cost_usd=2.0) for _ in range(5)]
                         + [_rec("runner", "codex:luna", cost_usd=0.01) for _ in range(5)])
        report = tokens.build(self.project)
        self.assertTrue(report["orchestrator_logged"])
        self.assertIn("orquestador consume", report["recommendations"][0]["title"])

    def test_cheaper_model_with_same_success_is_promoted_and_applied(self) -> None:
        self.init_project()
        path = config.project_settings_path(self.project)
        config.set_setting(path, ("roles", "reviewer", "use"), ["claude:sonnet", "codex:sol"])
        self.write_usage([_rec("reviewer", "claude:sonnet", cost_usd=0.5, task=f"T{i}") for i in range(6)]
                         + [_rec("reviewer", "codex:sol", cost_usd=0.1, task=f"T{i}") for i in range(6)])
        report = tokens.build(self.project)
        changes = [r["change"] for r in report["recommendations"] if r.get("change")]
        self.assertEqual(changes, [{"key": "roles.reviewer.use", "value": ["codex:sol", "claude:sonnet"]}])
        self.assertEqual(tokens.apply_changes(self.project, report), ["roles.reviewer.use"])
        self.assertEqual(config.load(self.project).role_chain("reviewer"), ["codex:sol", "claude:sonnet"])
        self.assertEqual(tokens.revert_changes(self.project), ["roles.reviewer.use"])
        self.assertNotIn("tokens_applied", config.read_settings(path))
        # --revert recupera lo que el usuario tenía, no lo borra.
        self.assertEqual(config.load(self.project).role_chain("reviewer"), ["claude:sonnet", "codex:sol"])

    def test_cheaper_but_worse_model_not_promoted(self) -> None:
        self.init_project()
        config.set_setting(config.project_settings_path(self.project), ("roles", "reviewer", "use"),
                           ["claude:sonnet", "codex:sol"])
        self.write_usage([_rec("reviewer", "claude:sonnet", cost_usd=0.5, task=f"T{i}") for i in range(10)]
                         + [_rec("reviewer", "codex:sol", ok=i < 6, cost_usd=0.1, task=f"T{i}") for i in range(10)])
        report = tokens.build(self.project)
        self.assertFalse([r for r in report["recommendations"] if r.get("change")])

    def test_cli_text_json_and_html(self) -> None:
        self.init_project()
        self.write_usage([_rec("runner", "codex:luna", cost_usd=0.01) for _ in range(3)])
        code, out, _err = self.cli("tokens", "--html", str(self.tmp / "t.html"))
        self.assertEqual(code, 0)
        self.assertIn("Consumo de tokens", out)
        self.assertIn("<!DOCTYPE html>", (self.tmp / "t.html").read_text(encoding="utf-8"))
        code, out, _err = self.cli("tokens", "--json", "--since", "30d")
        self.assertEqual(code, 0)
        json.loads(out)

    def test_defaults_validate(self) -> None:
        self.init_project()
        self.assertEqual(config.validate(config.load(self.project)), [])

    def test_parse_since(self) -> None:
        from datetime import datetime, timezone
        now = datetime(2026, 12, 8, tzinfo=timezone.utc)
        self.assertEqual(tokens.parse_since("2d", now), datetime(2026, 12, 6, tzinfo=timezone.utc))
        self.assertIsNone(tokens.parse_since(None))
        with self.assertRaises(ValueError):
            tokens.parse_since("ayer")


if __name__ == "__main__":
    import unittest
    unittest.main()

