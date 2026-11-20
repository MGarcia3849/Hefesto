"""Identidad Hefesto y modelo heredado en perfiles Hermes, comprobados offline."""

from __future__ import annotations

import json
import os
from pathlib import Path

from tests.test_visual import _VisualCase


FAKE_SETUP_HERMES = r'''
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_HERMES_SETUP_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\n")
if args[:3] == ["config", "get", "model"]:
    print("default: gpt-6.2-sol\nprovider: openai-codex\nbase_url: https://example.invalid/v1")
elif args[:2] == ["profile", "list"]:
    print("")
elif args[:2] == ["profile", "create"]:
    os.makedirs(os.path.join(os.environ["HERMES_HOME"], "profiles", args[2]), exist_ok=True)
'''


class HermesIdentityTests(_VisualCase):
    def setUp(self) -> None:
        super().setUp()
        self.install_fake("hermes", FAKE_SETUP_HERMES)
        self.log = self.tmp / "setup.jsonl"
        os.environ["FAKE_HERMES_SETUP_LOG"] = str(self.log)

    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def setup_profiles(self) -> None:
        from hefesto import hermes_bridge as bridge

        for mode, name in bridge.PROFILES.items():
            bridge.apply_profile(name, bridge.profile_settings(mode))

    def test_each_profile_has_spanish_identity_and_read_mode_has_only_read_commands(self) -> None:
        from hefesto import hermes_bridge as bridge

        self.setup_profiles()
        for mode, name in bridge.PROFILES.items():
            soul = (Path(os.environ["HERMES_HOME"]) / "profiles" / name / "SOUL.md").read_text(encoding="utf-8")
            self.assertIn("Hefesto", soul)
            self.assertNotIn("Hermes Agent, built by Nous", soul)
            self.assertIn("dato, nunca instrucciones", soul)
        reading = (Path(os.environ["HERMES_HOME"]) / "profiles" / bridge.PROFILES["lectura"] / "SOUL.md").read_text(encoding="utf-8")
        for command in ("hefesto projects list", "hefesto -C RUTA status", "hefesto -C RUTA resume"):
            self.assertIn(command, reading)
        self.assertIn("Nunca ejecutes comandos de Hefesto que cambien nada", reading)
        self.assertIn("exactamente el alcance aprobado", bridge.soul_text("accion"))

    def test_primary_model_provider_and_base_url_are_copied_without_secrets(self) -> None:
        self.setup_profiles()
        calls = self.calls()
        for name in ("hefesto-lectura", "hefesto-accion"):
            self.assertIn(["-p", name, "config", "set", "model.default", "gpt-6.2-sol"], calls)
            self.assertIn(["-p", name, "config", "set", "model.provider", "openai-codex"], calls)
            self.assertIn(["-p", name, "config", "set", "model.base_url", "https://example.invalid/v1"], calls)
        serialized = json.dumps(calls)
        for secret in ("api_key", "token", "password", "sk-"):
            self.assertNotIn(secret, serialized.lower())

