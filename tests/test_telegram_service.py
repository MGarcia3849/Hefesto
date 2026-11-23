"""Arranque automático: pruebas offline, nunca registran tareas reales."""

from __future__ import annotations

import io
import os
import subprocess
import xml.etree.ElementTree as ET
from unittest import mock

from hefesto import telegram, telegram_service as service, util
from hefesto.lock import Lock
from tests.helpers import HefestoTestCase, tty

TOKEN = "123456:" + "S" * 35


class TelegramServiceTests(HefestoTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.home = self.tmp / "estado con espacios"
        self.launcher = self.tmp / "hefesto.cmd"
        self.launcher.write_text("@echo off\n", encoding="utf-8")
        self.runner = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "OK\n", ""))
        self.enterContext(mock.patch.dict(os.environ, {
            "HEFESTO_STATE_DIR": str(self.home), "USERNAME": "persona", "USERDOMAIN": "EQUIPO",
            telegram.TOKEN_ENV: TOKEN,
        }))
        for key in service.AGENT_ENV:
            os.environ.pop(key, None)
        self.enterContext(mock.patch.object(service.shutil, "which", return_value=str(self.launcher)))
        self.check = self.enterContext(mock.patch.object(telegram, "check", return_value=(True, "OK")))

    def call(self, action: str) -> tuple[int, str]:
        return service.autostart(action, windows=True, run=self.runner, directory=self.tmp)

    def enable(self) -> tuple[int, str]:
        with tty(True):
            return self.call("enable")

    def test_xml_and_launchers_have_desktop_restart_and_no_token(self) -> None:
        self.assertEqual(self.enable()[0], 0)
        raw = (self.home / "telegram-autostart.xml").read_bytes()
        self.assertIn(raw[:2], (b"\xff\xfe", b"\xfe\xff"))
        root = ET.fromstring(raw)
        self.assertEqual(root.attrib["version"], "1.2")
        ns = {"t": service.NS}
        expected = {
            "Triggers/LogonTrigger/UserId": "EQUIPO\\persona",
            "Triggers/LogonTrigger/Enabled": "true",
            "Principals/Principal/UserId": "EQUIPO\\persona",
            "Principals/Principal/LogonType": "InteractiveToken",
            "Principals/Principal/RunLevel": "LeastPrivilege",
            "Settings/MultipleInstancesPolicy": "IgnoreNew",
            "Settings/DisallowStartIfOnBatteries": "false",
            "Settings/StopIfGoingOnBatteries": "false",
            "Settings/ExecutionTimeLimit": "PT0S", "Settings/Hidden": "true",
            "Settings/RestartOnFailure/Interval": "PT1M", "Settings/RestartOnFailure/Count": "999",
            "Actions/Exec/WorkingDirectory": str(self.tmp.resolve()),
        }
        for path, value in expected.items():
            with self.subTest(path=path):
                self.assertEqual(root.findtext("/".join("t:" + part for part in path.split("/")), namespaces=ns), value)
        vbs = (self.home / "telegram-autostart.vbs").read_text(encoding="utf-16")
        self.assertIn("WScript.Quit sh.Run", vbs)
        self.assertIn(", 0, True)", vbs)
        worker = (self.home / "telegram-autostart.py").read_text(encoding="utf-8")
        compile(worker, "worker", "exec")
        self.assertIn("run_logged", worker)
        for content in (raw.decode("utf-16"), vbs, worker):
            self.assertNotIn(TOKEN, content)
            self.assertNotIn(telegram.TOKEN_ENV, content)
        self.assertEqual(self.runner.call_args.args[0], ["schtasks", "/Create", "/TN", service.TASK_NAME,
                                                        "/XML", str(self.home.resolve() / "telegram-autostart.xml"), "/F"])
        self.assertIs(self.runner.call_args.kwargs["shell"], False)

    def test_enable_requires_tty_and_refuses_agents(self) -> None:
        with tty(False), self.assertRaises(util.HefestoError) as ctx:
            self.call("enable")
        self.assertEqual(ctx.exception.code, util.EXIT_BLOCKED)
        for key in service.AGENT_ENV:
            with mock.patch.dict(os.environ, {key: ""}), tty(True):
                with self.assertRaises(util.HefestoError):
                    self.call("enable")
        self.runner.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_cmd_launcher_metacharacters_are_rejected(self) -> None:
        launcher = self.tmp / "hefesto&otra.cmd"
        launcher.touch()
        with mock.patch.object(service.shutil, "which", return_value=str(launcher)):
            with self.assertRaises(util.HefestoError):
                self.enable()
        self.runner.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_enable_requires_check_before_writing(self) -> None:
        self.check.return_value = False, "falta configuración"
        self.assertEqual(self.enable(), (util.EXIT_INPUT, "falta configuración"))
        self.runner.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_unsafe_paths_rejected_before_writing(self) -> None:
        for suffix in ('a"b', "a%b", "a!b", "a\nb"):
            with self.subTest(suffix=suffix), mock.patch.object(service.sys, "executable", suffix):
                with self.assertRaises(util.HefestoError):
                    self.enable()
        self.runner.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_repository_launcher_fallback(self) -> None:
        with mock.patch.object(service.shutil, "which", return_value=None):
            self.assertEqual(self.enable()[0], 0)
        self.assertIn("hefesto.cmd", (self.home / "telegram-autostart.py").read_text(encoding="utf-8"))

    def test_disable_start_and_status_exact_commands_without_check(self) -> None:
        expected = {"disable": ["/Delete", "/TN", service.TASK_NAME, "/F"],
                    "start": ["/Run", "/TN", service.TASK_NAME],
                    "status": ["/Query", "/TN", service.TASK_NAME, "/FO", "LIST", "/V"]}
        for action, args in expected.items():
            with self.subTest(action=action):
                self.assertEqual(self.call(action)[0], 0)
                self.assertEqual(self.runner.call_args.args[0], ["schtasks", *args])
                self.assertIs(self.runner.call_args.kwargs["shell"], False)
        self.check.assert_not_called()

    def test_status_shows_state_last_run_and_redacted_tail(self) -> None:
        self.home.mkdir()
        (self.home / "telegram-gateway.log").write_text("omitida\n" * 25 + TOKEN + "\n", encoding="utf-8")
        self.runner.return_value.stdout = "Estado: En ejecución\nÚltima ejecución: hoy\n" + TOKEN
        code, text = self.call("status")
        self.assertEqual(code, 0)
        self.assertIn("En ejecución", text)
        self.assertIn("Última ejecución", text)
        self.assertNotIn(TOKEN, text)
        self.assertEqual(text.count("omitida"), 19)

    def test_failures_and_absent_task_are_reported(self) -> None:
        self.runner.return_value = subprocess.CompletedProcess([], 1, "", "No existe " + TOKEN)
        code, text = self.call("status")
        self.assertEqual(code, util.EXIT_INPUT)
        self.assertIn("puede no estar registrada", text)
        self.assertNotIn(TOKEN, text)
        for error in (OSError("fallo"), subprocess.TimeoutExpired("schtasks", 30)):
            self.runner.side_effect = error
            self.assertEqual(self.call("start")[0], util.EXIT_UNAVAILABLE)

    def test_other_platforms_do_not_run_or_write(self) -> None:
        for action in ("enable", "disable", "start", "status"):
            code, text = service.autostart(action, windows=False, run=self.runner)
            self.assertEqual(code, util.EXIT_UNAVAILABLE)
            self.assertIn("solo está implementado en Windows", text)
        self.runner.assert_not_called()
        self.assertFalse(self.home.exists())

    def test_log_filters_child_output_and_propagates_failure(self) -> None:
        process = mock.MagicMock()
        process.stdout = io.StringIO("mensaje " + TOKEN + "\nerror\n")
        process.wait.return_value = 7
        process.__enter__.return_value = process
        log = self.tmp / "gateway.log"
        with mock.patch.object(service.subprocess, "Popen", return_value=process) as popen:
            self.assertEqual(service.run_logged(str(self.launcher), str(self.tmp), str(log)), 7)
        self.assertNotIn(TOKEN, log.read_text(encoding="utf-8"))
        self.assertIn("error", log.read_text(encoding="utf-8"))
        self.assertEqual(popen.call_args.args[0], [str(self.launcher), "telegram", "run"])
        self.assertIs(popen.call_args.kwargs["shell"], False)

    def test_supervise_relaunches_after_network_failures_until_clean_exit_or_stop(self) -> None:
        # Regresión 2026-11-21: tras cortes de red el gateway salía con 1 y el bot quedaba apagado.
        codes = iter([1, 1, 0])
        runs, waits = [], []
        log = self.tmp / "gateway.log"
        code = service.supervise("cmd", str(self.tmp), str(log),
                                 run_once=lambda *a: runs.append(a) or next(codes), wait=waits.append)
        self.assertEqual((code, len(runs)), (0, 3))
        self.assertEqual(waits, [15.0, 30.0])
        self.assertIn("lo relanzo", log.read_text(encoding="utf-8"))
        stop = util.state_home() / "telegram-STOP"
        stop.parent.mkdir(parents=True, exist_ok=True)
        stop.write_text("", encoding="utf-8")
        runs.clear()
        self.assertEqual(service.supervise("cmd", str(self.tmp), str(log),
                                           run_once=lambda *a: runs.append(a) or 1, wait=waits.append), 1)
        self.assertEqual(len(runs), 1)

    def test_cli_routes_all_actions_without_gateway_check(self) -> None:
        self.init_project()
        with mock.patch.object(service, "autostart", return_value=(0, "servicio")) as handler:
            for action in ("enable", "disable", "status", "start", "stop", "restart"):
                code, out, err = self.cli("telegram", "autostart", action)
                self.assertEqual(code, 0, out + err)
                self.assertIn("servicio", out)
                self.assertEqual(handler.call_args.args, (action,))
        self.check.assert_not_called()

    def test_status_reports_gateway_pid_and_count(self) -> None:
        lock = Lock(self.home / "telegram-gateway.lock", timeout=0)
        lock.acquire()
        try:
            code, text = self.call("status")
        finally:
            lock.release()
        self.assertEqual(code, 0)
        self.assertIn("Gateways en marcha: 1", text)
        self.assertIn(f"PID: {os.getpid()}", text)

    def test_stop_waits_for_gateway_lock_to_be_released(self) -> None:
        lock = Lock(self.home / "telegram-gateway.lock", timeout=0)
        lock.acquire()
        waits: list[float] = []

        def release_after_wait(delay: float) -> None:
            waits.append(delay)
            lock.release()

        code, text = service.autostart("stop", windows=True, run=self.runner,
                                       wait=release_after_wait, clock=lambda: 0, stop_timeout=2)
        self.assertEqual(code, 0)
        self.assertIn("Gateway parado", text)
        self.assertTrue(waits)
        self.assertFalse((self.home / "telegram-STOP").exists())
        self.runner.assert_not_called()

    def test_restart_ends_the_task_before_running_it_again(self) -> None:
        lock = Lock(self.home / "telegram-gateway.lock", timeout=0)

        def run_task(command: list[str], **kwargs: object) -> subprocess.CompletedProcess:
            if command == ["schtasks", "/Run", "/TN", service.TASK_NAME]:
                lock.acquire()
            return subprocess.CompletedProcess(command, 0, "OK\n", "")

        self.runner.side_effect = run_task
        try:
            code, text = service.autostart("restart", windows=True, run=self.runner,
                                           wait=lambda delay: None, clock=lambda: 0, stop_timeout=1)
        finally:
            lock.release()
        self.assertEqual(code, 0, text)
        calls = [c.args[0] for c in self.runner.call_args_list]
        self.assertEqual(calls[0], ["schtasks", "/End", "/TN", service.TASK_NAME])
        self.assertEqual(calls[1], ["schtasks", "/Run", "/TN", service.TASK_NAME])
        for call in self.runner.call_args_list:
            self.assertFalse(call.kwargs.get("shell", False))

    def test_restart_does_not_launch_if_gateway_does_not_stop(self) -> None:
        lock = Lock(self.home / "telegram-gateway.lock", timeout=0)
        lock.acquire()
        now = [0.0]
        code, text = service.autostart("restart", windows=True, run=self.runner,
                                       wait=lambda delay: now.__setitem__(0, now[0] + delay),
                                       clock=lambda: now[0], stop_timeout=0.2)
        lock.release()
        self.assertEqual(code, util.EXIT_UNAVAILABLE)
        self.assertIn("sigue en marcha", text)
        self.runner.assert_not_called()

    def test_run_refuses_a_second_gateway_before_telegram_access(self) -> None:
        lock = Lock(self.home / "telegram-gateway.lock", timeout=0)
        lock.acquire()
        try:
            with mock.patch.object(telegram, "get_token", side_effect=AssertionError("no debe consultar Telegram")):
                code = telegram.run(mock.Mock())
        finally:
            lock.release()
        self.assertNotEqual(code, 0)

    def test_orphan_gateway_lock_is_recovered(self) -> None:
        import socket

        path = self.home / "telegram-gateway.lock"
        path.mkdir(parents=True)
        (path / "owner").write_text('{"pid": 99999999, "host": "' + socket.gethostname() +
                                    '", "token": "dead"}', encoding="utf-8")
        with mock.patch("hefesto.lock.pid_alive", return_value=False):
            code, text = self.call("status")
        self.assertEqual(code, 0)
        self.assertIn("Gateways en marcha: 0", text)
        self.assertFalse(path.exists())
