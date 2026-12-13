"""Offline regressions for the download scheduler, using the existing fake client."""
import asyncio
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from weakref import WeakValueDictionary

if __package__:
    from . import test_concurrency as fixtures
else:
    import test_concurrency as fixtures

from pyrogram.errors import BotMethodInvalid, FileReferenceExpired
from module.enums import BotCallbackText, DownloadStatus, DownloadType, LinkType
from module.task import DownloadTask


class DownloadRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.case = fixtures.ConcurrencyTests()
        await self.case.asyncSetUp()
        self.addAsyncCleanup(self.case.asyncTearDown)
        self.d = self.case.d
        self.d.download_path_locks = WeakValueDictionary()
        self.d.app.client = SimpleNamespace()

    async def test_batch_limits_lookups_cancel_waiter_and_only_edits_once(self):
        gate = asyncio.Event()
        lookups = []
        links = {f'https://t.me/channel/{i}' for i in range(12)}

        async def resolve(link, **kwargs):
            lookups.append(link)
            await gate.wait()
            n = int(link.rsplit('/', 1)[-1])
            return dict(link_type=LinkType.SINGLE, chat_id=2, message=self.case.message(n), member_num=1)

        async def download(file_name, **kwargs):
            Path(file_name).write_bytes(b'abcdefgh')
            return file_name

        self.d.resume_download = download
        self.d.safe_edit_message = AsyncMock()
        meta = dict(right_link=links.copy(), invalid_link=set(), last_bot_message=SimpleNamespace(id=3))
        with patch('module.bot.Bot.get_download_link_from_bot', AsyncMock(return_value=meta)), \
                patch('module.downloader.get_message_by_link', resolve):
            request = asyncio.create_task(self.d.get_download_link_from_bot(
                SimpleNamespace(), self.case.message(99)))
            try:
                await self.case.until(lambda: len(lookups) >= 2)
                self.assertEqual(len(lookups), 2)
                pending = self.d.pending_download_tasks
                self.assertEqual(len(pending), len(links))
                last = next(reversed(pending))
                cancelled = pending[last]['link']
                await self.d._TelegramRestrictedMediaDownloader__cancel_active_download_task(
                    self.case.callback(), last)
            finally:
                gate.set()
                await request
            await self.case.drain()
        self.assertNotIn(cancelled, lookups)
        self.assertEqual(DownloadTask.COMPLETE_LINK, links - {cancelled})
        self.assertFalse(self.d.bot_task_link)
        self.assertFalse(self.d.download_path_locks)
        self.d.safe_edit_message.assert_awaited_once()

    async def test_interactive_video_prompt_does_not_hold_up_document(self):
        entered, release = threading.Event(), threading.Event()
        started = asyncio.Event()
        self.d.app.download_type.append(DownloadType.VIDEO)
        video = self.case.message(1)
        video.document, video.video = None, SimpleNamespace(file_size=8)

        def metadata(message, **kwargs):
            if message.id == 1:
                entered.set()
                release.wait(3)
            return self.case.media_meta(message, **kwargs)

        async def download(message, file_name, **kwargs):
            if message.id == 2:
                started.set()
            Path(file_name).write_bytes(b'abcdefgh')
            return file_name

        self.d.resume_download = download
        self.d.get_media_meta = metadata
        await self.d.create_download_task(video)
        try:
            await self.case.until(entered.is_set)
            await self.d.create_download_task(self.case.message(2))
            await asyncio.wait_for(started.wait(), 1)
        finally:
            release.set()
        await self.case.drain()

    async def test_single_retry_does_not_expand_album_or_leak_group_coroutine(self):
        link = 'https://t.me/channel/6'
        member = self.case.message(6)
        member.media_group_id = 101
        first = dict(link_type=LinkType.SINGLE, chat_id=2, message=member, member_num=1)
        second = dict(link_type=LinkType.GROUP, chat_id=2,
                      message=[member, self.case.message(7)], member_num=2)
        resolved = AsyncMock(side_effect=[first, second])
        attempts = []

        async def download(message, file_name, **kwargs):
            attempts.append(message.id)
            if len(attempts) == 2:
                Path(file_name).write_bytes(b'abcdefgh')
            return file_name

        self.d.resume_download = download
        self.d.uploader = MagicMock()
        opts = {'send_as_media_group': True, 'link': 'target'}
        with patch('module.downloader.get_message_by_link', resolved):
            await self.d.create_download_task(
                link, single_link=True, with_upload=opts, request_message=self.case.message(33, user=3))
            await self.case.drain()
        self.assertEqual(attempts, [6, 6])
        resolved.assert_awaited_once()
        self.assertIn(link, DownloadTask.COMPLETE_LINK)
        self.d.uploader.download_upload.assert_called_once_with(
            with_upload=dict(opts, message_id=6, media_group_id=101, file_size=8, request_user_id=3),
            file_path=str(self.case.root / 'saved' / '6.bin'))

    async def test_repeated_expired_reference_returns_control_to_retry_budget(self):
        message = self.case.message(3)
        for memory in (True, False):
            with self.subTest(memory=memory):
                async def stream_media(**kwargs):
                    if client.get_messages.await_count > 1:
                        self.fail('Expired reference loop exceeded the refresh budget')
                    raise FileReferenceExpired()
                    yield

                client = SimpleNamespace(get_messages=AsyncMock(return_value=message),
                                         stream_media=stream_media)
                method = self.d.memory_download if memory else self.d.resume_download
                with self.assertRaises(FileReferenceExpired):
                    await method(message, str(self.case.root / 'file'), download_client=client)
                client.get_messages.assert_awaited_once()

    async def test_memory_save_race_keeps_existing_file(self):
        target = self.case.root / 'shared.bin'

        async def stream_media(**kwargs):
            yield b'abcdefgh'

        def competing_open(*args):
            target.write_bytes(b'external')
            return open(*args)

        with patch('module.downloader.open', competing_open, create=True):
            await self.d.memory_download(self.case.message(1), str(target),
                                         download_client=SimpleNamespace(stream_media=stream_media))
        self.assertEqual(target.read_bytes(), b'external')

    async def test_invalid_bot_method_preserves_other_sessions_and_releases_link(self):
        link = 'https://t.me/channel/7'
        self.d.bot_task_link.add(link)
        self.d.app.DIRECTORY_NAME = str(self.case.root)
        session = self.case.root / 'sessions' / 'another.session'
        session.parent.mkdir()
        session.write_bytes(b'fake')
        with patch('module.downloader.get_message_by_link', AsyncMock(side_effect=BotMethodInvalid())), \
                self.assertLogs('rich', 'ERROR'):
            result = await self.d.create_download_task(link)
        self.assertEqual(result['status'], DownloadStatus.FAILURE)
        self.assertEqual(session.read_bytes(), b'fake')
        self.assertNotIn(link, self.d.bot_task_link)

    async def test_non_flood_error_during_text_forward_does_not_spin(self):
        self.d.check_type = lambda message: True
        self.d.app.client.send_message = AsyncMock(side_effect=[RuntimeError('forbidden'), None])
        with self.assertRaisesRegex(RuntimeError, 'forbidden'):
            await self.d.forward(None, SimpleNamespace(text='fixture'), 1, 2, 3, 'target')
        self.d.app.client.send_message.assert_awaited_once()

    async def test_report_export_uses_snapshot_and_does_not_block_progress(self):
        entered, release = threading.Event(), threading.Event()
        DownloadTask('link', LinkType.SINGLE, 2, 1, {'one'}, {'two': 'error'})
        observed = []

        def export(link_info, **kwargs):
            entered.set()
            release.wait(2)
            observed.append(link_info['link'])
            return True

        self.d.app.print_link_table = export
        callback = self.case.callback(user=1)
        callback.message.edit_reply_markup = AsyncMock()
        with patch('module.bot.Bot.callback_data', AsyncMock(return_value=BotCallbackText.EXPORT_LINK_TABLE)):
            report = asyncio.create_task(self.d.callback_data(None, callback))
            try:
                await self.case.until(entered.is_set)
                self.assertFalse(report.done())
                DownloadTask.get('link', 'file_name').add('two')
                DownloadTask.get('link', 'error_msg').clear()
                client = SimpleNamespace(send_message=AsyncMock())
                await asyncio.wait_for(self.d.download_tasks(client, self.case.message(99)), 0.5)
            finally:
                release.set()
                await report
        self.assertEqual(observed[0]['file_name'], {'one'})
        self.assertEqual(observed[0]['error_msg'], {'two': 'error'})


if __name__ == '__main__':
    unittest.main()
