"""Offline startup, shutdown, terminal and NAS storage regressions."""
import asyncio
import errno
from pathlib import Path
import shlex
import signal
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

with patch.object(sys, 'argv', ['trmd-tests']):
    from module import path_tool
    from module.downloader import TelegramRestrictedMediaDownloader as Downloader
    from module.stdio import StatisticalTable
    from module.util import get_message_by_link
    from module.web import Web


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        self.addCleanup(self.loop.close)
        self.d = Downloader.__new__(Downloader)
        self.d.loop = self.loop
        self.d.app = MagicMock()
        self.d.app.client = SimpleNamespace(
            start=AsyncMock(), stop=AsyncMock(), disconnect=AsyncMock(),
            is_connected=True, is_initialized=True)
        self.d.pb = MagicMock()
        self.d.background_tasks = set()
        self.d.background_changed = asyncio.Event()
        self.d.uploader = self.d.bot = None
        self.enterContext(patch('module.downloader.console', is_terminal=False))

    def test_partial_start_disconnects_and_returns_failure_to_systemd(self):
        client = self.d.app.client
        client.is_initialized = False
        client.start.side_effect = TimeoutError()
        with self.assertLogs('rich', level='ERROR'), self.assertRaises(SystemExit) as error:
            self.d.run()
        self.assertNotEqual(error.exception.code, 0)
        client.disconnect.assert_awaited_once()
        client.stop.assert_not_awaited()
        self.d.app.process_shutdown.assert_not_called()

    def test_failed_bot_start_cleans_up_both_clients(self):
        self.d.app.bot_token = 'test'
        self.d.is_bot_running = False
        self.d.bot = SimpleNamespace(stop=AsyncMock(), is_connected=True, is_initialized=True)
        self.d.start_bot = AsyncMock(return_value='bot failed')
        with patch('module.downloader.get_my_id', AsyncMock(return_value=1)), \
                patch('module.downloader.pyrogram.Client'), self.assertLogs('rich', level='ERROR'), \
                self.assertRaises(SystemExit):
            self.d.run()
        self.d.bot.stop.assert_awaited_once()
        self.d.app.client.stop.assert_awaited_once()

    @unittest.skipIf(sys.platform == 'win32', 'Unix signal handlers')
    def test_sigterm_drains_workers_without_triggering_machine_shutdown(self):
        self.d.app.bot_token = None
        self.d.app.links = []
        self.d.is_bot_running = True
        self.d.running_log = {False}
        handlers = {}
        stopped = []

        async def worker():
            try:
                await asyncio.Event().wait()
            finally:
                stopped.append(True)

        async def login(client):
            self.d.create_background_task(worker())
            self.loop.call_soon(handlers[signal.SIGTERM])
            return 1

        with patch.object(self.loop, 'add_signal_handler', side_effect=handlers.__setitem__), \
                patch('module.downloader.get_my_id', login):
            self.d.run()
        self.assertEqual(stopped, [True])
        self.assertFalse(self.d.background_tasks)
        self.d.app.client.stop.assert_awaited_once()
        self.d.app.process_shutdown.assert_not_called()
        self.d.app.ctrl_c.assert_not_called()

    def test_standalone_or_single_message_skips_album_lookup(self):
        for group, single in ((None, False), (123, True)):
            msg = SimpleNamespace(media_group_id=group, get_media_group=AsyncMock())
            client = SimpleNamespace(get_messages=AsyncMock(return_value=msg))
            result = self.loop.run_until_complete(get_message_by_link(client, 'https://t.me/sample/1', single))
            self.assertIs(result['message'], msg)
            msg.get_media_group.assert_not_called()

    def test_printing_errors_does_not_count_failed_members_as_downloaded(self):
        record = dict(file_name={'ok'}, complete_num=1, member_num=2, error_msg={'missing': 'failed'})
        self.assertTrue(StatisticalTable.print_link_table({'link': record}, only_export=True))
        self.assertEqual(record['file_name'], {'ok'})

    def test_terminal_reconnect_and_exit(self):
        web = Web.__new__(Web)
        web.platform, web.port, web.main_file = 'Linux', 2921, 'main.py'
        web.ttyd_path, web.tmux_path = '/bin/ttyd', '/bin/tmux'
        web.ip, web.protocol = 'localhost', 'http'
        web.username, web.password = 'user', 'test-secret'
        argv = ['/app with spaces/TRMD', '--config', "/media/one's dir/config.yaml"]
        with patch('module.web.get_subprocess_args', return_value=argv), \
                patch('module.web.PanelTable'), patch('module.web.subprocess.Popen') as popen, \
                self.assertLogs('rich', level='INFO') as logs:
            popen.return_value.wait.return_value = 0
            web.run_session()
            cmd = popen.call_args.args[0]
            self.assertNotIn('send-keys', cmd)
            self.assertIn('exec ' + shlex.join(argv), cmd)
            popen.return_value.wait.assert_called_once()
            popen.return_value.wait.return_value = 1
            with self.assertRaises(RuntimeError):
                web.run_once()
        self.assertNotIn(web.password, str(logs.output))


class StorageTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source = root / 'test.bin'
        self.source.write_bytes(b'complete')
        self.dest = root / 'saved'
        self.target = self.dest / self.source.name
        publish = path_tool._publish_file

        def separate_volumes(source, target):
            if Path(source) == self.source:
                raise OSError(errno.EXDEV, 'different devices')
            publish(source, target)
        self.enterContext(patch.object(path_tool, '_publish_file', separate_volumes))

    def move(self):
        return path_tool.move_to_save_directory(str(self.source), str(self.dest))['e_code']

    def test_cross_volume_write_failure_can_retry_without_partial_destination(self):
        def fail(source, staging):
            Path(staging).write_bytes(b'part')
            raise OSError(errno.ENOSPC, 'disk full')
        with patch.object(path_tool.shutil, 'copy2', fail):
            self.assertTrue(self.move())
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertEqual(self.source.read_bytes(), b'complete')
        self.assertIsNone(self.move())
        self.assertEqual(self.target.read_bytes(), b'complete')
        self.assertFalse(self.source.exists())

    def test_concurrent_destination_is_never_replaced(self):
        def competing_copy(source, staging):
            Path(staging).write_bytes(Path(source).read_bytes())
            self.target.write_bytes(b'keep')
        with patch.object(path_tool.shutil, 'copy2', competing_copy):
            self.assertTrue(self.move())
        self.assertEqual(self.target.read_bytes(), b'keep')
        self.assertEqual(self.source.read_bytes(), b'complete')
        self.assertEqual(list(self.dest.iterdir()), [self.target])
