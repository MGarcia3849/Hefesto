"""Confianza exacta, conservación de configuración y ciclo de worktrees."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

from hefesto import claude_trust as ct, gitops, util, workspaces as ws
from hefesto.util import HefestoError
from tests.helpers import HefestoTestCase, git, tty


class RealConfigIsolationTests(HefestoTestCase):
    """Regresión: las suites que registran proyectos escribían en el ~/.claude.json real."""

    def test_every_test_points_claude_config_to_a_temporary_file(self):
        self.assertTrue(ct.config_path().resolve().is_relative_to(self.tmp.resolve()))
        self.assertNotEqual(ct.config_path().resolve(), (Path.home() / '.claude.json').resolve())


class _TrustCase(HefestoTestCase):
    def setUp(self):
        super().setUp()
        self.user_home = self.tmp / 'user'
        self.user_home.mkdir()
        patch = mock.patch.object(ct, 'config_path', return_value=self.user_home / '.claude.json')
        patch.start()
        self.addCleanup(patch.stop)
        self.root = self.tmp / 'repos'
        self.root.mkdir()
        self.project = self.root / 'demo'
        self.project.mkdir()
        self.original = {'other': {'nested': [1, 2]}, 'projects': {'elsewhere': {'tools': ['x']}}}
        self.write(self.original)
        with tty(True):
            ws.set_projects_root(self.root)
            ws.add_project('demo', self.project)

    def write(self, data):
        ct.config_path().write_text(json.dumps(data), encoding='utf-8')

    def read(self):
        return json.loads(ct.config_path().read_text(encoding='utf-8'))

    def worktree(self, name='hefesto__phase'):
        git(self.project, 'init', '-q')
        git(self.project, 'commit', '--allow-empty', '-qm', 'initial')
        path = gitops.worktree_root(self.project) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        git(self.project, 'worktree', 'add', '-qb', 'hefesto/' + name, str(path))
        return path


class ClaudeTrustTests(_TrustCase):
    def test_registration_changes_only_exact_folder_and_backs_up(self):
        self.assertTrue(ct.is_trusted(self.project))
        data = self.read()
        self.assertEqual(data['other'], self.original['other'])
        self.assertEqual(data['projects']['elsewhere'], self.original['projects']['elsewhere'])
        self.assertEqual(set(data['projects']), {'elsewhere', ct.key(self.project)})
        backup = ct.config_path().with_name('.claude.json.hefesto-bak')
        self.assertEqual(json.loads(backup.read_text()), self.original)

    def test_rotates_at_most_three_backups(self):
        for index in range(5):
            ct.trust(self.project, str(index))
        self.assertEqual(len(list(self.user_home.glob('.claude.json.hefesto-bak*'))), 3)

    def test_invalid_or_missing_config_is_never_repaired(self):
        for content in ('{bad', '[]', '{"projects": []}'):
            ct.config_path().write_text(content)
            with self.assertRaises(HefestoError):
                ct.trust(self.project, 'test')
            self.assertEqual(ct.config_path().read_text(), content)
        ct.config_path().unlink()
        with self.assertRaises(HefestoError):
            ct.trust(self.project, 'test')
        self.assertFalse(ct.config_path().exists())

    def test_rejects_home_root_parent_outside_and_unregistered_child(self):
        for path in (Path.home(), Path(self.project.anchor), self.root, self.root.parent,
                     self.project / 'child', self.tmp / 'external'):
            with self.subTest(path=path), self.assertRaises(HefestoError):
                ct.trust(path, 'test')

    def test_preserves_existing_entry_and_rereads_concurrent_change(self):
        original_read = ct._read
        calls = []

        def read():
            calls.append(True)
            if len(calls) == 2:
                self.write({'concurrent': 7, 'projects': {ct.key(self.project): {'tools': ['new']}}})
            return original_read()

        with mock.patch.object(ct, '_read', side_effect=read):
            ct.trust(self.project, 'test')
        self.assertEqual(self.read()['concurrent'], 7)
        self.assertEqual(self.read()['projects'][ct.key(self.project)]['tools'], ['new'])

    def test_permission_error_retries_atomic_replace(self):
        original_replace = os.replace
        failures = []

        def replace(source, target):
            if Path(target) == ct.config_path() and not failures:
                failures.append(True)
                raise PermissionError('busy')
            return original_replace(source, target)

        with mock.patch.object(ct.os, 'replace', side_effect=replace), mock.patch.object(ct.time, 'sleep'):
            ct.trust(self.project, 'retry')
        self.assertTrue(ct.is_trusted(self.project))
        self.assertEqual(list(self.user_home.glob('.claude-hefesto-*')), [])

    def test_worktree_inherits_and_remove_cleans_entry(self):
        path = self.worktree()
        gitops.link_worktree(self.project, path, [])
        self.assertTrue(ct.is_trusted(path))
        self.assertTrue(self.read()['projects'][ct.key(path)]['hefestoManaged'])
        self.assertEqual(gitops.remove_worktree(self.project, path).returncode, 0)
        self.assertNotIn(ct.key(path), self.read()['projects'])
        self.assertTrue(ct.is_trusted(self.project))

    def test_untrusted_main_does_not_grant_worktree_trust(self):
        self.write(self.original)
        path = self.worktree()
        gitops.link_worktree(self.project, path, [])
        self.assertFalse(ct.is_trusted(path))

    def test_untrust_preserves_claude_fields_and_rejects_main(self):
        path = self.worktree()
        self.write({'projects': {ct.key(path): {'tools': [3], 'hasTrustDialogAccepted': True}}})
        ct.untrust(path)
        self.assertEqual(self.read()['projects'][ct.key(path)], {'tools': [3]})
        with self.assertRaises(HefestoError):
            ct.untrust(self.project)

    def test_rejects_fake_worktree_even_in_managed_directory(self):
        path = gitops.worktree_root(self.project) / 'hefesto__fake'
        path.mkdir(parents=True)
        git(self.project, 'init', '-q')
        with self.assertRaises(HefestoError):
            ct.trust(path, 'fake')
        self.write({'projects': {ct.key(path): {'hasTrustDialogAccepted': True}}})
        with self.assertRaises(HefestoError):
            ct.untrust(path)

    def test_finish_worktree_is_trusted_and_cleanup_retires_it(self):
        from hefesto import acceptance
        path = self.worktree('_finish')
        gitops.link_worktree(self.project, path, [])
        self.assertTrue(ct.is_trusted(path))
        acceptance._cleanup_temp_finish(self.project, path, 'hefesto/_finish')
        self.assertFalse(ct.is_trusted(path))
        self.assertNotIn(ct.key(path), self.read()['projects'])

    def test_existing_empty_claude_entry_is_preserved_on_untrust(self):
        path = self.worktree()
        self.write({'projects': {ct.key(path): {'hasTrustDialogAccepted': True}}})
        ct.untrust(path)
        self.assertEqual(self.read()['projects'][ct.key(path)], {})

    def test_windows_case_matches_existing_key(self):
        if os.name != 'nt':
            self.skipTest('Windows')
        existing_key = ct.key(self.project).upper()
        self.write({'projects': {existing_key: {'hasTrustDialogAccepted': True, 'tools': [1]}}})
        self.assertTrue(ct.is_trusted(self.project))
        ct.trust(self.project, 'case')
        self.assertEqual(list(self.read()['projects']), [existing_key])

    def test_change_during_temporary_write_is_merged(self):
        original_read = ct._read
        calls = []

        def read():
            calls.append(True)
            if len(calls) == 3:
                data = self.read()
                data['from_claude'] = [1, 2]
                self.write(data)
            return original_read()

        with mock.patch.object(ct, '_read', side_effect=read):
            ct.trust(self.project, 'concurrent')
        self.assertEqual(self.read()['from_claude'], [1, 2])
        self.assertTrue(ct.is_trusted(self.project))

    def test_change_during_backup_is_merged_before_replace(self):
        backup = ct._backup
        calls = []

        def concurrent_backup(raw):
            backup(raw)
            if not calls:
                calls.append(True)
                data = self.read()
                data['during_backup'] = True
                self.write(data)

        with mock.patch.object(ct, '_backup', side_effect=concurrent_backup):
            ct.trust(self.project, 'concurrent backup')
        self.assertTrue(self.read()['during_backup'])

    def test_projects_trust_requires_tty_and_covers_existing_worktrees(self):
        path = self.worktree()
        self.write(self.original)
        code, _, _ = self.run_cli('projects', 'trust', 'demo')
        self.assertEqual(code, util.EXIT_BLOCKED)
        self.assertFalse(ct.is_trusted(self.project))
        code, out, err = self.run_cli('projects', 'trust', '--all', tty_value=True)
        self.assertEqual(code, 0, out + err)
        self.assertTrue(ct.is_trusted(path))

    def test_failed_auto_trust_does_not_abort_registration_and_is_audited(self):
        ct.config_path().write_text('{bad')
        other = self.root / 'other'
        other.mkdir()
        with tty(True):
            registered = ws.add_project('other', other)
        self.assertEqual(registered.path, other.resolve())
        self.assertIn('warning', (util.state_home() / 'claude-trust-audit.jsonl').read_text())


class TelegramTrustTests(_TrustCase):
    def test_approved_register_and_clone_grant_exact_trust(self):
        from hefesto import telegram_ops
        from tests.test_telegram import OWNER
        folder = self.root / 'new'
        folder.mkdir()
        store = telegram_ops.Store()
        op = store.create_register(folder, OWNER, OWNER)
        approved = store.approve(op['id'], OWNER, OWNER)
        done = store.execute(approved, mock.Mock())
        self.assertEqual(done['status'], 'done')
        self.assertTrue(ct.is_trusted(folder))
        op = store.create_clone('https://github.com/example/remote', OWNER, OWNER)
        approved = store.approve(op['id'], OWNER, OWNER)
        with mock.patch.object(telegram_ops.subprocess, 'run', return_value=mock.Mock(returncode=0)):
            done = store.execute(approved, mock.Mock())
        self.assertEqual(done['status'], 'done')
        self.assertTrue(ct.is_trusted(self.root / 'remote'))
        self.assertFalse(ct.is_trusted(self.root))

    def gateway(self):
        from hefesto import telegram, telegram_ops
        from tests.test_telegram import FakeTransport, OWNER
        ws.select(OWNER, 'demo')
        return telegram.Gateway(telegram.Settings(frozenset({OWNER})), FakeTransport(), ops=telegram_ops.Store())

    def test_owner_button_and_approved_continuation(self):
        from tests.test_telegram import OWNER
        gateway = self.gateway()
        op = gateway.ops.create('continue', ws.resolve('demo'), OWNER, OWNER)
        op['claude_untrusted'] = True
        data = gateway.ops._read()
        data['operations'][op['id']] = op
        util.atomic_write_json(gateway.ops.path, data)
        self.assertEqual(gateway._owner_buttons(op)[0]['text'], 'Confiar y seguir')
        with mock.patch.object(ct, 'trust_project') as trusted, \
                mock.patch.object(gateway, '_operation_command', return_value='approved') as execute:
            self.assertEqual(gateway._decision(op['id'], True, OWNER, OWNER, None, 'private'), 'approved')
        trusted.assert_called_once()
        execute.assert_called_once()

    def test_collaborator_cannot_grant_claude_trust(self):
        from tests.test_telegram import OWNER, STRANGER
        gateway = self.gateway()
        op = {'id': 'a' * 12, 'actor': STRANGER, 'project': 'demo', 'claude_untrusted': True,
              'action': 'continue', 'scope': {}, 'error_class': 'setup'}
        self.assertNotEqual(gateway._owner_buttons(op)[0]['text'], 'Confiar y seguir')
        with mock.patch.object(gateway, '_decision_access', return_value=True), \
                mock.patch.object(gateway.ops, 'get', return_value=op), \
                mock.patch.object(gateway.ops, 'check_pending', return_value=op), \
                mock.patch.object(ct, 'trust_project') as trusted:
            with self.assertRaises(HefestoError):
                gateway._decision(op['id'], True, STRANGER, OWNER, None, 'private')
        trusted.assert_not_called()
