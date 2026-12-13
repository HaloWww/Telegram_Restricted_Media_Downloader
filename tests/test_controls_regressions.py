"""Exercise command and upload scheduling offline, without Telegram sessions."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

with patch.object(sys, 'argv', ['trmd-tests']):
    from pyrogram import raw
    from module.bot import Bot
    from module.client import TelegramRestrictedMediaDownloaderSession as Session
    from module.enums import UploadStatus
    from module.stdio import ProgressBar
    from module.task import UploadTask
    from module.uploader import TelegramUploader


class ControlTests(unittest.IsolatedAsyncioTestCase):
    async def test_large_range_uses_one_editable_bot_message(self):
        bot = Bot.__new__(Bot)
        msg = SimpleNamespace(text='/download https://t.me/example 1 5000', id=1, from_user=SimpleNamespace(id=9))
        client = SimpleNamespace(send_message=AsyncMock())
        result = await bot.get_download_link_from_bot(client, msg)
        self.assertEqual(len(result['right_link']), 5000)
        client.send_message.assert_awaited_once()
        self.assertIn('5000', client.send_message.await_args.kwargs['text'])

    async def test_callback_does_not_wait_for_telegram_acknowledgement(self):
        controller = Bot.__new__(Bot)
        controller.background_tasks = set()
        controller.background_changed = asyncio.Event()
        gate = asyncio.Event()
        callback = SimpleNamespace(answer=gate.wait, data='cancel:123')
        try:
            data = await asyncio.wait_for(controller.callback_data(None, callback), 0.2)
            self.assertEqual(data, 'cancel:123')
        finally:
            gate.set()
            await asyncio.gather(*controller.background_tasks)

    async def test_failed_rpc_stops_at_budget_and_allows_recovery(self):
        session = Session.__new__(Session)
        session.is_started = asyncio.Event()
        session.is_started.set()
        session.send = AsyncMock(side_effect=TimeoutError('offline'))
        query = raw.functions.Ping(ping_id=1)
        with self.assertRaisesRegex(TimeoutError, 'offline'):
            await asyncio.wait_for(session.invoke(query, retries=2, retry_delay=0), 0.2)
        self.assertEqual(session.send.await_count, 2)
        session.send.side_effect = [ConnectionError(), 'recovered']
        self.assertEqual(await session.invoke(query, retries=2, retry_delay=0), 'recovered')

    async def test_stalled_socket_write_times_out_and_releases_pending_result(self):
        session = Session.__new__(Session)
        session.results = {}
        session.msg_factory = SimpleNamespace(create=AsyncMock(return_value=SimpleNamespace(msg_id=12)))
        session.client = SimpleNamespace(loop=asyncio.get_running_loop())
        session.connection = SimpleNamespace(send=lambda _: asyncio.Event().wait(),
                                             protocol=SimpleNamespace(crypto_executor=None))
        session.salt, session.session_id, session.auth_key, session.auth_key_id = 0, 0, b'', 0
        with patch('module.client.mtproto.pack', return_value=b'payload'):
            async with asyncio.timeout(1):
                with self.assertRaises(TimeoutError):
                    await session.send(SimpleNamespace(), timeout=0.01)
        self.assertFalse(session.results)

    async def test_scan_uploads_recursive_relative_paths_with_bounded_fanout(self):
        bot = Bot.__new__(Bot)
        bot.application = SimpleNamespace(max_upload_task=2)
        bot.user = bot.bot = client = SimpleNamespace(send_message=AsyncMock())
        recorded = []
        active = maximum = 0

        async def upload(**kwargs):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            recorded.append(kwargs['message'].text)
            await asyncio.sleep(0)
            active -= 1

        bot.get_upload_link_from_bot = upload
        with tempfile.TemporaryDirectory(dir='.') as root, \
                patch('module.bot.get_valid_chat_id', AsyncMock(return_value=5)):
            relative = Path(root).resolve().relative_to(Path.cwd().resolve())
            (relative / 'sub dir').mkdir()
            paths = [relative / 'sub dir' / f'{i}.txt' for i in range(7)]
            for path in paths:
                path.write_text('x')
            msg = SimpleNamespace(text=f'/upload_r {relative} me', id=1, from_user=SimpleNamespace(id=7))
            await Bot.get_upload_link_from_bot(bot, client, msg)
            self.assertCountEqual(recorded, [f'/upload {path} me' for path in paths])
            self.assertEqual(maximum, 2)


class UploadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for mock in (patch.object(UploadTask, 'TASKS', set()),
                     patch.object(UploadTask, 'NOTIFY', None),
                     patch.object(UploadTask, 'DIRECTORY_NAME', str(self.root)),
                     patch('module.uploader.MetaData.print_current_task_num'),
                     patch('module.task.console.log')):
            mock.start()
            self.addCleanup(mock.stop)
        self.tasks = []

        def spawn(coro):
            task = asyncio.create_task(coro)
            self.tasks.append(task)
            return task

        self.media_session = SimpleNamespace(invoke=AsyncMock(return_value=True))
        self.updates = raw.types.Updates(updates=[], users=[], chats=[], date=0, seq=1)
        self.client = SimpleNamespace(
            me=SimpleNamespace(is_premium=False), invoke=AsyncMock(return_value=self.updates),
            resolve_peer=AsyncMock(side_effect=lambda x: x),
            rnd_id=MagicMock(return_value=11), executor=None, guess_mime_type=lambda _: 'application/octet-stream',
            get_session=AsyncMock(return_value=self.media_session))
        self.downloads = {}
        self.upload = TelegramUploader(SimpleNamespace(
            app=SimpleNamespace(client=self.client, max_upload_task=2, max_upload_retries=1),
            pending_download_tasks=self.downloads, active_download_tasks={},
            loop=asyncio.get_running_loop(), pb=SimpleNamespace(progress=MagicMock(), upload=ProgressBar.upload),
            create_background_task=spawn, done_notice=None, my_id=1))
        self.upload.get_input_media_document = AsyncMock(side_effect=lambda **kw: kw['file'].name)

    async def asyncTearDown(self):
        await self.upload.stop()
        await asyncio.gather(*self.tasks)

    def new_task(self, name='source.bin', data=b'hello'):
        path = self.root / name
        path.write_bytes(data)
        return UploadTask(None, str(path), 42, len(data), [], UploadStatus.PENDING, with_delete=True)

    async def test_failed_send_keeps_local_file(self):
        task = self.new_task()
        self.client.invoke.side_effect = RuntimeError('not permitted')
        with self.assertLogs('rich', level='ERROR'):
            await self.upload.create_upload_task(2, task)
        self.client.invoke.assert_awaited_once()
        self.assertEqual(task.status, UploadStatus.FAILURE)
        self.assertEqual(Path(task.file_path).read_bytes(), b'hello')
        self.assertEqual(self.upload.current_task_num, 0)

    async def test_success_deletes_only_after_confirmation(self):
        task = self.new_task()
        entered, release = asyncio.Event(), asyncio.Event()

        async def send(*args, **kwargs):
            entered.set()
            await release.wait()
            return self.updates

        self.client.invoke.side_effect = send
        future = asyncio.create_task(self.upload.create_upload_task(2, task))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertTrue(Path(task.file_path).exists())
        finally:
            release.set()
            await future
        self.assertEqual(task.status, UploadStatus.SENT)
        self.assertFalse(Path(task.file_path).exists())

    async def test_unexpected_reply_preserves_source_and_notifies_only_requester(self):
        task = self.new_task()
        task.request_user_id = 9
        self.upload.done_notice = AsyncMock()
        self.client.invoke.return_value = None
        with self.assertLogs('rich', level='ERROR'):
            await self.upload.create_upload_task(2, task)
        await asyncio.gather(*self.tasks)
        self.assertEqual(task.status, UploadStatus.FAILURE)
        self.assertTrue(Path(task.file_path).exists())
        self.upload.done_notice.assert_awaited_once()
        self.assertEqual(self.upload.done_notice.await_args.kwargs['chat_id'], 9)

    async def test_failed_part_is_not_marked_complete_on_disk(self):
        data = b'a' * (UploadTask.PART_SIZE + 1)
        task = self.new_task(data=data)
        self.media_session.invoke.side_effect = [True, False]
        with self.assertLogs('rich', level='ERROR'):
            await self.upload.create_upload_task(2, task)
        self.assertEqual(task.status, UploadStatus.FAILURE)
        self.assertEqual(json.loads(Path(task.upload_manager_path).read_text())['file_part'], [0])
        self.media_session.invoke.side_effect = [True]
        await self.upload.create_upload_task(2, self.new_task(data=data))
        self.assertEqual([call.args[0].file_part for call in self.media_session.invoke.await_args_list], [0, 1, 1])

    async def test_groups_are_isolated_even_for_identical_message_ids(self):
        self.downloads['unrelated'] = {'upload_group': (3, 99)}
        for chat in (1, 2):
            for msg in (9, 8):
                path = self.root / f'{chat}-{msg}.txt'
                path.write_text('x')
                self.upload.download_upload(dict(
                    link=chat, message_id=msg, media_group_id=42, file_size=1, send_as_media_group=True),
                    str(path))
        await asyncio.gather(*self.tasks)
        await asyncio.wait_for(asyncio.gather(*self.tasks), 3)
        self.assertEqual(self.client.invoke.await_count, 2)
        for call in self.client.invoke.await_args_list:
            query = call.args[0]
            self.assertIsInstance(query, raw.functions.messages.SendMultiMedia)
            self.assertEqual([m.media for m in query.multi_media], [f'{query.peer}-{i}.txt' for i in (8, 9)])
        self.assertTrue(all(t.status == UploadStatus.SENT for t in UploadTask.TASKS))
