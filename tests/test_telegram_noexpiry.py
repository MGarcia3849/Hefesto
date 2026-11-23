"""TASK-4901: gateway lifetimes, persistent decisions and replacement proposals."""

from __future__ import annotations

from unittest import mock

from hefesto import config, telegram, telegram_ops, workspaces
from hefesto.util import HefestoError
from tests.helpers import tty
from tests.test_telegram import FakeTransport, OWNER, STRANGER
from tests.test_telegram_ops import OpsCase, ok_result
from tests.test_workspaces import GROUP, topic


class NoExpiryTests(OpsCase):
    def setUp(self) -> None:
        super().setUp()
        workspaces.bind(GROUP, 10, self.ws_project.id)
        self.gateway = self.make_gateway()

    def make_gateway(self, **settings):
        gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100, **settings),
            FakeTransport(), ops=self.store, executor=mock.Mock(return_value=ok_result()),
            audit_path=self.tmp / 'noexpiry-audit.jsonl')
        self.addCleanup(gateway.close)
        return gateway

    def propose(self, command='/plan revisa el calendario', gateway=None):
        replies = (gateway or self.gateway).handle(topic(command, 10))
        self.assertTrue(replies)
        return self.store.list()[-1]

    def test_store_default_still_expires_after_300_seconds(self):
        op = self.create()
        self.assertEqual(op['expires_at'], self.now[0] + 300)
        self.now[0] += 300
        with self.assertRaises(HefestoError):
            self.store.approve(op['id'], OWNER, GROUP, 10)

    def test_none_and_zero_survive_days_and_remain_single_use(self):
        for ttl in (None, 0):
            with self.subTest(ttl=ttl):
                op = self.create(ttl=ttl)
                self.assertIsNone(op['expires_at'])
                self.now[0] += 90 * 86400
                restarted = telegram_ops.Store(self.store.path, clock=lambda: self.now[0])
                self.assertEqual(restarted.check_pending(op['id'], OWNER, GROUP, 10), op)
                self.assertIn(op, restarted.pending(OWNER, GROUP, 10))
                executor = mock.Mock(return_value=ok_result())
                approved = restarted.approve(op['id'], OWNER, GROUP, 10)
                with self.assertRaises(HefestoError):
                    restarted.approve(op['id'], OWNER, GROUP, 10)
                self.assertEqual(restarted.execute(approved, executor)['status'], 'done')
                with self.assertRaises(HefestoError):
                    restarted.execute(approved, executor)
                executor.assert_called_once()

    def test_noexpiry_still_checks_identity_scope_and_stop(self):
        op = self.create(ttl=None)
        self.now[0] += 10 * 86400
        for actor, chat, thread in ((STRANGER, GROUP, 10), (OWNER, OWNER, 10), (OWNER, GROUP, 20)):
            with self.assertRaises(HefestoError):
                self.store.check_pending(op['id'], actor, chat, thread)
        (self.project / '.hefesto/STOP').touch()
        with self.assertRaises(HefestoError):
            self.store.approve(op['id'], OWNER, GROUP, 10)
        (self.project / '.hefesto/STOP').unlink()
        op = self.create('trust', ttl=0)
        path = self.project / '.hefesto/ROADMAP.md'
        path.write_text(path.read_text(encoding='utf-8').replace('test -f', 'test -d'), encoding='utf-8')
        with self.assertRaises(HefestoError):
            self.store.approve(op['id'], OWNER, GROUP, 10)

    def test_gateway_defaults_to_noexpiry_and_describes_it(self):
        op = self.propose()
        self.assertIsNone(op['expires_at'])
        self.assertIn('Sin caducidad', self.store.describe(op))
        self.assertNotIn('Caduca a las', self.store.describe(op))

    def test_gateway_explicit_approval_ttl(self):
        op = self.propose(gateway=self.make_gateway(approval_ttl_minutes=5))
        self.assertEqual(op['expires_at'], self.now[0] + 300)
        self.now[0] += 300
        with self.assertRaises(HefestoError):
            self.store.approve(op['id'], OWNER, GROUP, 10)

    def test_push_and_deploy_require_pin_and_expire_at_30_minutes(self):
        for action in ('push', 'deploy'):
            with self.subTest(action=action):
                op = self.propose('/' + action)
                self.assertEqual(op['action'], action)
                self.assertEqual(op['expires_at'], self.now[0] + 1800)
                with mock.patch.object(telegram_ops, 'check_pin', return_value=False):
                    with self.assertRaisesRegex(HefestoError, 'PIN'):
                        self.store.approve(op['id'], OWNER, GROUP, 10)
                self.now[0] += 1800
                with mock.patch.object(telegram_ops, 'check_pin', return_value=True):
                    with self.assertRaises(HefestoError):
                        self.store.approve(op['id'], OWNER, GROUP, 10, pin='1234')
                self.assertEqual(self.store.get(op['id'])['status'], 'expired')

    def test_pin_ttl_is_configurable(self):
        op = self.propose('/push', self.make_gateway(pin_ttl_minutes=7))
        self.assertEqual(op['expires_at'], self.now[0] + 420)

    def test_new_proposal_revokes_old_pending_approval(self):
        old = self.create(ttl=0, supersede=True)
        approved = self.store.approve(old['id'], OWNER, GROUP, 10)
        different = [self.create('run', ttl=0), self.create(chat=OWNER, ttl=0),
                     self.create(thread=11, ttl=0), self.create(instruction='otro alcance', ttl=0)]
        new = self.create(actor=STRANGER, ttl=0, supersede=True)
        replaced = self.store.get(old['id'])
        self.assertEqual(replaced['status'], 'rejected')
        self.assertEqual(replaced['result'], {'summary': 'Sustituida por ' + new['id']})
        with self.assertRaises(HefestoError):
            self.store.approve(old['id'], OWNER, GROUP, 10)
        with self.assertRaises(HefestoError):
            self.store.execute(approved, mock.Mock())
        self.assertTrue(all(self.store.get(op['id'])['status'] == 'pending' for op in different))

    def test_gateway_replaces_matching_proposal_with_configured_expiry(self):
        for minutes in (0, 5):
            with self.subTest(minutes=minutes):
                gateway = self.make_gateway(approval_ttl_minutes=minutes)
                old = self.propose(gateway=gateway)
                different = self.propose('/plan otro alcance', gateway)
                new = self.propose(gateway=gateway)
                self.assertEqual(self.store.get(old['id'])['status'], 'rejected')
                self.assertEqual(self.store.get(different['id'])['status'], 'pending')
                self.assertEqual(self.store.get(new['id'])['status'], 'pending')

    def test_store_default_keeps_independent_identical_operations(self):
        first, second = self.create(), self.create()
        self.assertEqual(self.store.get(first['id'])['status'], 'pending')
        self.assertEqual(self.store.get(second['id'])['status'], 'pending')

    def test_assist_register_and_clone_accept_noexpiry(self):
        root = self.tmp / 'projects'
        root.mkdir()
        folder = root / 'local'
        folder.mkdir()
        with tty(True):
            workspaces.set_projects_root(root)
        operations = [self.store.create_assist('redacta en Oficina', OWNER, OWNER, ttl=None),
                      self.store.create_register(folder, OWNER, OWNER, ttl=0),
                      self.store.create_clone('https://github.com/example/remote', OWNER, OWNER, ttl=None)]
        self.now[0] += 40 * 86400
        for op in operations:
            self.assertIsNone(op['expires_at'])
            self.assertEqual(self.store.check_pending(op['id'], OWNER, OWNER), op)

    def test_pilot_decisions_inherit_noexpiry_and_can_be_answered_after_days(self):
        op = self.propose('Corrige el calendario')
        # Tras la confirmación única (TASK-5102) solo se preguntan las decisiones sensibles.
        executor = mock.Mock(return_value=ok_result(summary='Decide: ¿publicar nuevo o anterior?'))
        parent = self.store.execute(self.store.approve(op['id'], OWNER, GROUP, 10), executor)
        self.assertEqual(parent['status'], 'paused')
        child = self.store.get(parent['waiting_for'])
        self.assertIsNone(child['expires_at'])
        self.assertIn('Sin caducidad', self.store.describe(child))
        self.now[0] += 30 * 86400
        self.assertEqual(self.store.expire_auto_decisions(), [])
        self.assertEqual(self.store.continue_auto(parent)['id'], child['id'])
        answered = self.store.answer_decision(child['id'], 'anterior', OWNER, GROUP, 10)
        self.assertEqual(answered['user_decision'], 'anterior')
        self.store.approve(child['id'], OWNER, GROUP, 10)

    def test_pilot_trust_inherits_noexpiry(self):
        op = self.propose('Corrige el calendario')
        parent = self.store.execute(self.store.approve(op['id'], OWNER, GROUP, 10),
                                    mock.Mock(return_value=ok_result()))
        child = self.store.get(parent['waiting_for'])
        self.assertEqual(child['action'], 'trust')
        self.now[0] += 90 * 86400
        self.assertIsNone(child['expires_at'])
        self.store.approve(child['id'], OWNER, GROUP, 10)

    def test_configuration_defaults_global_and_gateway_table(self):
        self.assertEqual(config.load().get('telegram'), config.TELEGRAM_DEFAULTS)
        config.set_setting(config.global_settings_path(), ('telegram', 'approval_ttl_minutes'), 8)
        config.set_setting(config.global_settings_path(), ('telegram', 'pin_ttl_minutes'), 12)
        settings = telegram.load_settings()
        self.assertEqual((settings.approval_ttl_minutes, settings.pin_ttl_minutes), (8, 12))
        telegram.settings_path().write_text(
            'allowed_users = [111]\n[telegram]\napproval_ttl_minutes = 0\npin_ttl_minutes = 9\n',
            encoding='utf-8')
        settings = telegram.load_settings()
        self.assertEqual(settings.allowed_users, frozenset({OWNER}))
        self.assertEqual((settings.approval_ttl_minutes, settings.pin_ttl_minutes), (0, 9))

    def test_invalid_ttl_settings_are_rejected(self):
        for key, values in (('approval_ttl_minutes', (-1, True, 1.5, '5')),
                            ('pin_ttl_minutes', (0, -1, True, 1.5, '30'))):
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(HefestoError):
                    telegram.Settings(**{key: value})
