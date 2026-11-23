"""Narración de puestos y latido del agente activo en Telegram."""

from __future__ import annotations

import json
import os

from unittest import mock

from hefesto import telegram_progress as progress
from tests.helpers import HefestoTestCase


class CompanyNarrationTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.init_project()
        self.home = self.project / '.hefesto'
        self.active = self.home / 'logs' / 'active'
        self.active.mkdir(parents=True)
        self.log = self.home / 'logs' / 'runs' / 'run.log'
        self.log.parent.mkdir(parents=True)
        self.log.write_text('', encoding='utf-8')
        self.now = [100.0]
        self.tracker = progress.Tracker(self.project, 100, lambda: self.now[0])

    def record(self, **values) -> None:
        (self.active / 'run-1.json').write_text(json.dumps({
            'run_id': 'run-1', 'pid': 321, 'role': 'visual', 'provider': 'claude',
            'model_id': 'claude:sonnet', 'task_id': 'TASK-013',
            'log_path': '.hefesto/logs/runs/run.log', **values,
        }), encoding='utf-8')
        os.utime(self.log, (100, 100))

    def test_active_process_is_named_and_heartbeat_reports_idle(self) -> None:
        self.record()
        with mock.patch('hefesto.telegram_progress.lock.pid_alive', return_value=True):
            self.assertIn('🟢 Trabajando · el diseñador gráfico (Claude Sonnet) · TASK-013',
                          self.tracker.company_status(100, 0, 'TASK-013'))
            self.now[0] = 401
            self.assertIn('🟡 Sin actividad desde hace 5 min (el agente sigue vivo)',
                          self.tracker.company_status(401, 301, 'TASK-013'))

    def test_dead_process_is_reported_as_recoverable_agent_stop(self) -> None:
        self.record()
        with mock.patch('hefesto.telegram_progress.lock.pid_alive', return_value=False):
            text = self.tracker.company_status(100, 0, 'TASK-013')
        self.assertEqual(text, '🔴 El agente se ha detenido · TASK-013 · agent_stopped')

    def test_model_labels_cover_supported_provider_families(self) -> None:
        cases = [('claude', 'claude:opus', 'Claude Opus'), ('gemini', 'gemini-2.5-flash', 'Gemini Flash'),
                 ('codex', 'codex-luna', 'Codex Luna'), ('codex', 'codex-sol', 'Codex Sol')]
        for provider, model, expected in cases:
            with self.subTest(model=model):
                self.assertEqual(progress._model_name(provider, model), expected)

    def test_completed_status_replaces_live_heartbeat(self) -> None:
        self.tracker.completed = True
        self.assertEqual(self.tracker.company_status(820, 720, 'TASK-013'), '✅ Terminado en 12 min')
