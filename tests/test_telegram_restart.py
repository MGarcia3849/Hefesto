"""Offline restart regressions: a scheduler acknowledgement is not a live gateway."""

import os
import socket
import subprocess
from unittest import mock

from hefesto import telegram_service as service, util
from hefesto.lock import Lock
from tests.helpers import HefestoTestCase


class RestartTests(HefestoTestCase):
    def setUp(self):
        super().setUp()
        self.home = self.tmp / 'service'
        self.enterContext(mock.patch.dict(os.environ, HEFESTO_STATE_DIR=str(self.home)))
        self.now = 0.0
        self.lock = Lock(self.home / 'telegram-gateway.lock', timeout=0)
        self.calls = []
        self.run_count = 0

    def tearDown(self):
        self.lock.release()
        super().tearDown()

    def wait(self, seconds):
        self.now += seconds

    def runner(self, args, **kwargs):
        self.calls.append(args)
        self.assertIs(kwargs['shell'], False)
        if '/Run' in args:
            self.run_count += 1
        return subprocess.CompletedProcess(args, 0, 'OK', '')

    def restart(self, runner=None, wait=None, **kwargs):
        return service.autostart('restart', windows=True, run=runner or self.runner,
                                 wait=wait or self.wait, clock=lambda: self.now,
                                 stop_timeout=1, start_timeout=0.3, **kwargs)

    def test_waits_for_current_step_then_verifies_delayed_start(self):
        self.lock.acquire()

        def wait(seconds):
            self.wait(seconds)
            if self.run_count:
                if not self.lock.held:
                    self.lock.acquire()
            elif self.now >= 0.2:
                self.lock.release()

        code, text = self.restart(wait=wait)
        self.assertEqual(code, 0, text)
        self.assertGreaterEqual(self.now, 0.3)
        self.assertEqual(self.run_count, 1)
        self.assertIn('en marcha', text)
        self.assertFalse((self.home / 'telegram-STOP').exists())

    def test_retries_ignored_run_then_checks_live_lock(self):
        def runner(args, **kwargs):
            result = self.runner(args, **kwargs)
            if self.run_count == 2:
                self.lock.acquire()
            return result

        self.assertEqual(self.restart(runner=runner)[0], 0)
        self.assertEqual(self.run_count, 2)
        self.assertEqual(self.calls[0][1], '/End')

    def test_no_false_success_when_scheduler_accepts_but_nothing_runs(self):
        code, text = self.restart()
        self.assertEqual(code, util.EXIT_UNAVAILABLE)
        self.assertIn('comprobar', text)
        self.assertEqual(self.run_count, 2)

    def test_stop_timeout_keeps_stop_marker_without_starting(self):
        self.lock.acquire()
        code, text = self.restart()
        self.assertEqual(code, util.EXIT_UNAVAILABLE)
        self.assertIn('sigue en marcha', text)
        self.assertEqual(self.calls, [])
        self.assertTrue((self.home / 'telegram-STOP').exists())

    def test_ownerless_busy_lock_is_not_mistaken_for_stopped(self):
        self.lock.path.mkdir(parents=True)
        self.assertEqual(self.restart()[0], util.EXIT_UNAVAILABLE)
        self.assertEqual(self.calls, [])

    def test_orphan_is_recovered_and_start_is_checked(self):
        self.lock.path.mkdir(parents=True)
        util.atomic_write_json(self.lock.owner_file, {'pid': 99999999, 'host': socket.gethostname()})

        def runner(args, **kwargs):
            result = self.runner(args, **kwargs)
            if '/Run' in args:
                self.lock.acquire()
            return result

        self.assertEqual(self.restart(runner=runner)[0], 0)

    def test_failed_start_is_retried_but_never_reported_as_running(self):
        def runner(args, **kwargs):
            result = self.runner(args, **kwargs)
            if '/Run' in args:
                raise OSError('scheduler unavailable')
            return result

        self.assertEqual(self.restart(runner=runner)[0], util.EXIT_UNAVAILABLE)
        self.assertEqual(self.run_count, 2)

    def test_foreign_owner_is_busy_but_not_a_verified_local_gateway(self):
        self.lock.path.mkdir(parents=True)
        util.atomic_write_json(self.lock.owner_file, {'pid': os.getpid(), 'host': 'another-host'})
        self.assertTrue(service._gateway_running(self.lock))
        self.assertFalse(service._gateway_live(self.lock))

