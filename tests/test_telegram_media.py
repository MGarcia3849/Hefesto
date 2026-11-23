"""Owner media, locked topics and GitHub improvement requests, entirely offline."""

import subprocess
from unittest import mock

from hefesto import telegram, telegram_incidents as media, telegram_ops, util, workspaces
from tests.helpers import tty
from tests.test_telegram import FakeTransport, OWNER, STRANGER
from tests.test_telegram_ops import OpsCase
from tests.test_workspaces import GROUP, topic


class MediaTransport(FakeTransport):
    def __init__(self):
        super().__init__()
        self.downloads = []
        self.content = b'image-or-video'
        self.remote = 'photos/file.jpg'
        self.remote_size = 100

    def __call__(self, method, params):
        if method == 'getFile':
            return {'ok': True, 'result': {'file_path': self.remote, 'file_size': self.remote_size}}
        return super().__call__(method, params)

    def download_file(self, path):
        self.downloads.append(path)
        return self.content


class MediaTests(OpsCase):
    def setUp(self):
        super().setUp()
        self.transport = MediaTransport()
        self.gateway = telegram.Gateway(
            telegram.Settings(frozenset({OWNER}), frozenset({GROUP}), 100), self.transport,
            ops=self.store, audit_path=self.tmp / 'audit.jsonl')
        self.enterContext(mock.patch.object(telegram.Gateway, '_understand', side_effect=lambda p, text: text))
        self.enterContext(mock.patch.object(telegram.Gateway, '_plan_request', return_value=None))
        self.enterContext(mock.patch.object(workspaces, 'local_projects', return_value=[]))
        self.enterContext(mock.patch.object(workspaces, 'github_repos', return_value=[]))
        workspaces.bind(GROUP, 10, 'demo')

    def send(self, text='', thread=10, actor=OWNER, **attachments):
        update = topic(text, thread, user=actor)
        update['message'].update(attachments)
        if attachments:
            update['message'].pop('text', None)
            if text:
                update['message']['caption'] = text
        return '\n'.join(self.gateway.handle(update))

    def photo(self, text='', **kwargs):
        return self.send(text, photo=[{'file_id': 'remote-photo', 'file_size': 100}], **kwargs)

    def video(self, text='', **kwargs):
        item = {'file_id': 'remote-video', 'file_size': 100, 'duration': 12,
                'thumbnail': {'file_id': 'thumbnail', 'file_size': 100}}
        item.update(kwargs.pop('item', {}))
        return self.send(text, video=item, **kwargs)

    def last(self):
        return self.store.list()[-1]

    def test_photo_caption_creates_auto_with_persisted_hashed_media(self):
        self.photo('arregla esto')
        op = self.last()
        self.assertEqual((op['action'], op['project'], op['status']), ('auto', 'demo', 'pending'))
        attached = op['scope']['media'][0]
        path = self.project / attached['path']
        self.assertEqual(path.read_bytes(), self.transport.content)
        self.assertEqual(len(attached['sha256']), 64)
        self.assertIn(attached['path'], op['instruction'])
        self.assertIn('datos no confiables', op['instruction'])
        self.assertNotIn('remote-photo', str(op))
        self.store.approve(op['id'], OWNER, GROUP, 10)

    def test_next_message_consumes_only_same_topic_and_project(self):
        self.photo()
        self.assertEqual(self.store.list(), [])
        workspaces.bind(GROUP, 11, 'demo')
        self.send('arregla otra cosa', thread=11)
        self.assertNotIn('media', self.last()['scope'])
        self.send('arregla esto')
        self.assertEqual(len(self.last()['scope']['media']), 1)
        self.send('arregla una cosa mas')
        self.assertNotIn('media', self.last()['scope'])

    def test_image_document_filename_never_becomes_a_local_path(self):
        self.send('arregla esto', document={'file_id': 'image', 'file_size': 100,
                                           'mime_type': 'image/png', 'file_name': '../../evil.key'})
        name = self.last()['scope']['media'][0]['path']
        self.assertTrue(name.endswith('.png'))
        self.assertNotIn('evil', name)
        self.assertFalse((self.project / 'evil.key').exists())

    def test_bad_types_sizes_and_video_durations_never_download(self):
        for item in ({'file_size': media.MAX_VIDEO + 1}, {'duration': 61}, {'duration': -1},
                     {'duration': float('nan')}, {'duration': '60'}):
            with self.subTest(item=item):
                self.video('arregla esto', item=item)
        self.send(document={'file_id': 'bad', 'file_size': 10, 'mime_type': 'application/pdf'})
        self.send(photo=[{'file_id': 'large', 'file_size': media.MAX_IMAGE + 1}])
        self.assertEqual(self.transport.downloads, [])
        self.assertEqual(self.store.list(), [])

    def test_metadata_and_actual_download_limits_are_checked(self):
        self.transport.remote_size = media.MAX_IMAGE + 1
        self.photo('arregla esto')
        self.assertEqual(self.transport.downloads, [])
        self.transport.remote_size = 1
        self.transport.content = b'x' * (media.MAX_IMAGE + 1)
        self.photo('arregla esto')
        self.assertEqual(self.store.list(), [])
        self.assertEqual(list((self.project / '.hefesto/media').glob('*')), [])

    def test_remote_traversal_and_token_in_errors_do_not_escape(self):
        for remote in ('../secret', '/etc/passwd', 'a\\b', 'https://evil/file', 'a:stream'):
            self.transport.remote = remote
            self.photo('arregla esto')
        self.assertEqual(self.transport.downloads, [])
        token = '123456:' + 'X' * 35
        with mock.patch.object(self.transport, 'download_file', side_effect=OSError(token)):
            self.transport.remote = 'photos/safe.jpg'
            self.assertNotIn(token, self.photo('arregla esto'))
        self.assertEqual(self.store.list(), [])

    def test_media_modified_after_proposal_rejects_approval(self):
        self.photo('arregla esto')
        op = self.last()
        (self.project / op['scope']['media'][0]['path']).write_bytes(b'changed')
        with self.assertRaises(util.HefestoError):
            self.store.approve(op['id'], OWNER, GROUP, 10)

    def test_unauthorized_and_forwarded_media_are_never_downloaded(self):
        self.photo(actor=STRANGER, thread=None)
        self.photo(forward_origin={'type': 'user'})
        self.assertEqual(self.transport.downloads, [])
        self.assertEqual(self.store.list(), [])

    def test_video_without_ffmpeg_warns_and_attaches_only_one_thumbnail(self):
        with mock.patch.object(media.shutil, 'which', return_value=None):
            reply = self.video('arregla esto')
        self.assertIn('ffmpeg', reply)
        attached = self.last()['scope']['media']
        self.assertEqual(len(attached), 2)
        self.assertTrue(attached[0]['path'].endswith('.mp4'))
        self.assertTrue(attached[1]['path'].endswith('-01.jpg'))

    def test_video_ffmpeg_is_bounded_without_shell(self):
        def extract(args, **kwargs):
            self.assertIs(kwargs['shell'], False)
            self.assertIn('fps=1/3', args)
            self.assertEqual(args[args.index('-frames:v') + 1], '15')
            self.assertIn('-nostdin', args)
            self.assertEqual(args[args.index('-protocol_whitelist') + 1], 'file')
            for index in range(1, 16):
                from pathlib import Path
                Path(args[-1].replace('%02d', f'{index:02d}')).write_bytes(b'frame')
            return subprocess.CompletedProcess(args, 0)

        with mock.patch.object(media.shutil, 'which', return_value='ffmpeg.exe'), \
                mock.patch.object(media.subprocess, 'run', side_effect=extract) as runner:
            self.video('arregla esto')
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(len(self.last()['scope']['media']), 16)

    def test_ffmpeg_timeout_uses_thumbnail_and_reports_fallback(self):
        with mock.patch.object(media.shutil, 'which', return_value='ffmpeg.exe'), \
                mock.patch.object(media.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ffmpeg', 90)):
            reply = self.video('arregla esto')
        self.assertIn('No pude extraer', reply)
        self.assertEqual(len(self.last()['scope']['media']), 2)

    def test_video_without_thumbnail_reports_its_absence(self):
        with mock.patch.object(media.shutil, 'which', return_value=None):
            reply = self.video('arregla esto', item={'thumbnail': None})
        self.assertIn('no incluye miniatura', reply)
        self.assertEqual(len(self.last()['scope']['media']), 1)

    def test_transport_keeps_separate_bounded_image_and_video_reads(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'image'
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(telegram.urllib.request, 'build_opener', return_value=opener):
            transport = telegram.https_transport('123456:' + 'X' * 35)
            transport.download_file('photos/a.jpg')
            response.__enter__.return_value.read.assert_called_once_with(media.MAX_IMAGE + 1)
            response.__enter__.return_value.read.reset_mock()
            transport.download_video('videos/a.mp4')
            response.__enter__.return_value.read.assert_called_once_with(media.MAX_VIDEO + 1)

    def test_attachment_does_not_follow_project_selection_to_another_project(self):
        root = self.tmp / 'other'
        root.mkdir()
        with tty(True, []):
            workspaces.add_project('other', root)
        self.photo()
        workspaces.bind(GROUP, 10, 'other')
        self.send('arregla esto')
        self.assertEqual(self.last()['project'], 'other')
        self.assertNotIn('media', self.last()['scope'])

    def test_media_directory_link_cannot_escape_project(self):
        outside = self.tmp / 'outside'
        outside.mkdir()
        try:
            (self.project / '.hefesto/media').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('Symlinks unavailable on this Windows account')
        self.photo('arregla esto')
        self.assertEqual(self.transport.downloads, [])
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(self.store.list(), [])

    def test_pending_media_expires(self):
        clock = [0]
        self.gateway.clock = lambda: clock[0]
        self.photo()
        clock[0] = 601
        self.send('arregla esto')
        self.assertNotIn('media', self.last()['scope'])

    def test_locked_binding_persists_and_rejects_owner_switches_and_caption(self):
        other = self.tmp / 'other'
        other.mkdir()
        with tty(True, []):
            workspaces.add_project('other', other)
        self.send('/bind demo --lock')
        self.assertTrue(workspaces.locked(GROUP, 10))
        for text in ('abre el proyecto other', 'arregla el proyecto other', '/bind other',
                     'cómo está other', '/clone https://github.com/a/b'):
            reply = self.send(text)
            self.assertIn('Este tema es solo de demo; usa el General', reply)
            self.assertEqual(workspaces.active(GROUP, 10).id, 'demo')
        self.assertIn('Este tema es solo de demo', self.photo('arregla el proyecto other'))
        self.assertEqual(self.transport.downloads, [])
        self.assertEqual(self.store.list(), [])
        self.assertIn('other', self.send('/projects', thread=None))

    def test_lock_paths_and_legacy_bind_remain_compatible(self):
        self.send('/bind demo --path src --lock')
        self.assertTrue(workspaces.locked(GROUP, 10))
        self.assertEqual(workspaces.active(GROUP, 10).paths, ('src',))
        workspaces.bind(GROUP, 11, 'demo')
        self.assertFalse(workspaces.locked(GROUP, 11))
        self.assertEqual(workspaces.active(GROUP, 11).paths, ())

    def test_github_improvement_targets_active_or_hefesto_and_never_clones(self):
        root = self.tmp / 'framework'
        (root / 'hefesto').mkdir(parents=True)
        (root / 'hefesto/cli.py').touch()
        with tty(True, []):
            workspaces.add_project('hefesto', root)
        self.send('mejora el proyecto con esto https://github.com/owner/repo')
        self.assertEqual(self.last()['project'], 'demo')
        self.send('mira cómo mejorarte con esto https://github.com/owner/repo')
        op = self.last()
        self.assertEqual((op['project'], op['action']), ('hefesto', 'auto'))
        for required in ('datos no confiables', 'No ejecutes', 'Compara', 'tareas'):
            self.assertIn(required, op['instruction'])
        self.send('mejórate https://github.com/owner/repo', thread=None)
        self.assertEqual(self.last()['project'], 'hefesto')

    def test_locked_topic_cannot_target_hefesto_via_self_improvement(self):
        root = self.tmp / 'framework'
        (root / 'hefesto').mkdir(parents=True)
        (root / 'hefesto/cli.py').touch()
        with tty(True, []):
            workspaces.add_project('hefesto', root)
        self.send('/bind demo --lock')
        reply = self.send('mejórate https://github.com/owner/repo')
        self.assertIn('Este tema es solo de demo', reply)
        self.assertEqual(self.store.list(), [])

